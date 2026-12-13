"""Profit and loss from the desk's own fills.

Every confirmed fill is written to a ledger: paper fills as they happen, live
fills from Kite's trade book for orders this desk placed. P&L is worked out
from that ledger by average cost, per account (paper or live), per source (a
named algo, the scanner, or manual) and per stock.

Trades placed outside the desk (in the broker's own app, or by another device)
are read from the broker's trade book too, under the source ``outside``, and
older ones can be loaded from a broker tradebook file (``tradebook.py``). The
order a triggered live GTT sends is booked under the source that placed the
GTT. The broker's own console stays the authority for the live account.
"""

from __future__ import annotations

import contextlib
import json
import threading
from collections import defaultdict
from pathlib import Path

from . import market, mcx
from .charges import (
    PARTS,
    breakdowns,
    commodity_charges,
    futures_charges,
    order_charges,
    same_day_delivery_charges,
)
from .settings import home


def trade_key(mode: str, source: str, exchange: str, symbol: str, opened_at: str) -> str:
    """Names one trade: a position from the fill that opened it until it is flat again. Partial exits share it."""
    return f"{mode}|{source}|{exchange}|{symbol}|{opened_at}"


def settle(fills: list[dict]) -> list[dict]:
    """The fills with delivery (CNC) share charges corrected for the day's netting: a quantity bought and sold the
    same day pays intraday rates, not delivery ones. Only charges this desk estimated at delivery rates are changed,
    so a fill recorded with other charges keeps them."""
    corrected = same_day_delivery_charges(fills)
    out = []
    for fill, charge in zip(fills, corrected, strict=True):
        if charge is not None and charge != fill.get("charges"):
            with contextlib.suppress(ValueError, KeyError, TypeError):
                estimate = order_charges(fill["side"], fill["quantity"], fill["price"], "CNC", fill["exchange"]).total
                if abs(float(fill.get("charges") or 0) - estimate) < 0.011:
                    fill = {**fill, "charges": charge, "delivery_charges": fill.get("charges")}
        out.append(fill)
    # Each fill's charges split into brokerage, STT, exchange fees, stamp duty, GST and DP (``parts``, unrounded).
    return [{**fill, "parts": parts} for fill, parts in zip(out, breakdowns(out), strict=True)]


def round_parts(parts: dict, total: float) -> dict:
    """The parts of a charge rounded to paise, any rounding left over put on the largest, so they add up to it."""
    out = {k: round(parts.get(k, 0.0), 2) for k in PARTS}
    if any(out.values()):
        biggest = max(out, key=lambda k: abs(out[k]))
        out[biggest] = round(out[biggest] + round(total, 2) - round(sum(out.values()), 2), 2)
    return out


class Ledger:
    def __init__(self, path: Path | None = None, now=market.now_ist):
        self.path = path or home() / "fills.jsonl"
        self._now = now
        self._lock = threading.RLock()
        self._seen: set[str] = set()
        # The file read and parsed, and each account's walk, kept until the file changes: the P&L screens, the
        # journal, the loss limit and the open-P&L sampler all read the same ledger many times a minute.
        self._parsed: tuple[tuple, list[dict]] | None = None
        self._walks: dict[str, tuple[tuple, tuple]] = {}
        for fill in self.fills():
            if fill.get("trade_id"):
                self._seen.add(str(fill["trade_id"]))

    def add(self, mode: str, source: str, exchange: str, tradingsymbol: str, side: str, quantity: int,
            price: float, product: str = "CNC", charges: float | None = None, trade_id: str | None = None,
            time_ist: str | None = None, short: bool = False, origin: str | None = None) -> bool:
        """Record one fill. A ``trade_id`` already recorded is ignored. ``short`` marks an intraday short sale of
        shares, which opens a position below zero like an F&O sale. ``origin`` says where a fill the desk did not
        place came from (``broker`` for the day's trade book, ``file`` for an imported tradebook)."""
        if quantity <= 0 or price <= 0:
            return False
        with self._lock:
            if trade_id is not None:
                if str(trade_id) in self._seen:
                    return False
                self._seen.add(str(trade_id))
            factor = 1.0
            if exchange == mcx.EXCHANGE:
                try:
                    factor = mcx.multiplier(exchange, tradingsymbol)
                except ValueError:
                    return False
            if charges is None:
                with contextlib.suppress(ValueError):
                    if exchange == mcx.EXCHANGE:
                        charges = commodity_charges(side, quantity, price, factor, not tradingsymbol.endswith("FUT")).total
                    elif exchange in ("NFO", "BFO") and tradingsymbol.endswith("FUT"):
                        charges = futures_charges(side, quantity, price, exchange).total
                    else:
                        charges = order_charges(side, quantity, price, product if product in ("CNC", "MIS") else "CNC",
                                                exchange).total
            entry = {"time_ist": time_ist or self._now().strftime("%Y-%m-%d %H:%M:%S"), "mode": mode,
                     "source": source or "manual", "exchange": exchange, "tradingsymbol": tradingsymbol,
                     "side": side, "quantity": int(quantity), "price": round(float(price), 2), "product": product,
                     "charges": round(float(charges or 0), 2), "trade_id": trade_id}
            if short:
                entry["short"] = True
            if origin:
                entry["origin"] = origin
            if factor != 1.0:
                entry["multiplier"] = factor      # MCX: quantity is in lots; rupees = price x lots x multiplier
            with open(self.path, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry) + "\n")
            return True

    def _signature(self) -> tuple | None:
        """What changes whenever the file does: fills are only ever appended, so its size grows with each one."""
        try:
            st = self.path.stat()
        except OSError:
            return None
        return (st.st_ino, st.st_size, st.st_mtime_ns)

    def _parse(self) -> tuple[tuple | None, list[dict]]:
        with self._lock:
            signature = self._signature()
            if signature is None:
                return None, []
            if self._parsed and self._parsed[0] == signature:
                return self._parsed
            try:
                lines = self.path.read_text(encoding="utf-8").splitlines()
            except OSError:
                return None, []
            out = []
            for line in lines:
                with contextlib.suppress(json.JSONDecodeError):
                    out.append(json.loads(line))
            # Read again after the read: a fill written while reading makes this copy stale, so it is not kept.
            if self._signature() == signature:
                self._parsed = (signature, out)
            return signature, out

    def fills(self) -> list[dict]:
        """Every fill, oldest first as written. Each call gets its own copies, so a caller may change them."""
        return [dict(fill) for fill in self._parse()[1]]

    def seen(self, trade_id) -> bool:
        """Whether a fill with this ``trade_id`` is recorded."""
        with self._lock:
            return str(trade_id) in self._seen

    def open_by_source(self, mode: str, exchange: str, tradingsymbol: str) -> dict[str, int]:
        """The signed quantity of one instrument each source (algo, chart order, manual) still holds in ``mode``, from
        its fills: bought less sold, below zero for a short. Sources that are flat are left out."""
        out: dict[str, int] = defaultdict(int)
        for fill in self.fills():
            if fill.get("mode") == mode and fill.get("exchange") == exchange and fill.get("tradingsymbol") == tradingsymbol:
                out[str(fill.get("source") or "manual")] += int(fill.get("quantity") or 0) * (1 if fill.get("side") == "BUY" else -1)
        return {source: quantity for source, quantity in out.items() if quantity}

    # -- reports -------------------------------------------------------------

    def _walk(self, mode: str) -> tuple[dict, dict, dict, list]:
        """Every fill of one account by average cost: the books (per source and instrument), the per-source
        totals, realized P&L by day, and the closed trades. Worked out once per change of the file; callers read
        the result and must not change it (``closed_trades`` hands out copies)."""
        with self._lock:
            signature, fills = self._parse()
            kept = self._walks.get(mode)
            if signature is not None and kept and kept[0] == signature:
                return kept[1]
            result = self._walk_fills(mode, fills)
            if signature is not None:
                self._walks[mode] = (signature, result)
            return result

    def _walk_fills(self, mode: str, fills: list[dict]) -> tuple[dict, dict, dict, list]:
        books: dict[tuple, dict] = {}
        sources: dict[str, dict] = defaultdict(lambda: {"realized": 0.0, "charges": 0.0, "trades": 0, "wins": 0,
                                                        "fills": 0, "turnover": 0.0})
        days: dict[str, float] = defaultdict(float)
        closed = []
        for fill in settle(sorted((f for f in fills if f.get("mode") == mode), key=lambda f: f["time_ist"])):
            # A chart order's exits (its GTT, stoploss or target order) close the position its manual entry opened.
            source = "manual" if str(fill["source"]).startswith("chart:") else fill["source"]
            day = fill["time_ist"][:10]
            key = (source, fill["exchange"], fill["tradingsymbol"])
            factor = fill.get("multiplier") or 1
            book = books.setdefault(key, {"quantity": 0, "cost": 0.0, "opened": day, "opened_at": fill["time_ist"],
                                          "factor": factor, "realized": 0.0, "raw": 0.0,
                                          "charges": 0.0, "bought": 0, "buy_value": 0.0, "sold": 0, "sell_value": 0.0,
                                          "fills": [], "entries": [], "parts": dict.fromkeys(PARTS, 0.0)})
            lots = fill["quantity"]
            if fill["side"] == "BUY":
                book["bought"] += lots
                book["buy_value"] += lots * fill["price"]
            else:
                book["sold"] += lots
                book["sell_value"] += lots * fill["price"]
            book["charges"] += fill["charges"]
            book["fills"].append({"time_ist": fill["time_ist"], "side": fill["side"], "quantity": lots,
                                  "price": fill["price"], "charges": fill["charges"]})
            stats = sources[source]
            stats["fills"] += 1
            stats["charges"] += fill["charges"]
            stats["turnover"] += fill["quantity"] * fill["price"] * factor
            # A book is signed: above zero long, below zero short (F&O, or an intraday short sale of shares marked
            # ``short``; any other sale of shares the desk never recorded buying is not the desk's trade). ``cost`` is the quantity times the average entry price,
            # with entry charges in it, so it is negative for a short: the proceeds less the sell charges.
            # MCX quantities are lots; the book counts price units (lots x multiplier) so every sum below is rupees.
            quantity, price, charge = fill["quantity"] * factor, fill["price"], fill["charges"]
            buying = fill["side"] == "BUY"
            held = book["quantity"]
            closing = min(quantity, -held if buying else held) if (held < 0 if buying else held > 0) else 0
            if closing:
                average = book["cost"] / held
                entry = book["raw"] / held                  # the average entry price, charges left out
                part = charge * closing / quantity
                profit = (average - price) * closing - part if buying else (price - average) * closing - part
                # The entry charges of the quantity closed, and this fill's share of its own, part by part.
                share = closing / abs(held)
                parts = {k: book["parts"][k] * share + fill["parts"][k] * closing / quantity for k in PARTS}
                book["parts"] = {k: v * (1 - share) for k, v in book["parts"].items()}
                book["quantity"] = held + closing if buying else held - closing
                book["cost"] = average * book["quantity"]
                book["raw"] = entry * book["quantity"]
                stats["realized"] += profit
                book["realized"] += profit
                stats["trades"] += 1
                stats["wins"] += profit > 0
                days[day] += profit
                closed.append({"time_ist": fill["time_ist"], "source": source, "symbol": fill["tradingsymbol"],
                               "exchange": fill["exchange"], "opened_at": book["opened_at"],
                               "key": trade_key(mode, source, fill["exchange"], fill["tradingsymbol"], book["opened_at"]),
                               **({"multiplier": factor} if factor != 1 else {}),
                               "quantity": round(closing / factor, 6) if factor != 1 else closing, "side": "SHORT" if buying else "LONG",
                               "buy_price": round(price if buying else entry, 2),
                               "sell_price": round(entry if buying else price, 2),
                               "charges": round(abs(average - entry) * closing + part, 2),
                               **round_parts(parts, abs(average - entry) * closing + part),
                               "pnl": round(profit, 2),
                               "return_pct": round(profit / (closing * average) * 100, 2) if average else 0.0,
                               "entries": list(book["entries"])})
            rest = quantity - closing
            if rest and (buying or fill["exchange"] in ("NFO", "BFO", "MCX") or fill.get("short")):
                if book["quantity"] == 0:
                    book["opened"], book["opened_at"], book["entries"] = day, fill["time_ist"], []
                # Each fill that opens or adds to the position: a trade with adds lists every one.
                if book["entries"] and book["entries"][-1]["time"] == fill["time_ist"]:
                    last = book["entries"][-1]
                    last["price"] = round((last["price"] * last["quantity"] + price * rest) / (last["quantity"] + rest), 2)
                    last["quantity"] += rest
                else:
                    book["entries"].append({"time": fill["time_ist"], "quantity": rest, "price": round(price, 2)})
                part = charge * rest / quantity
                for k in PARTS:
                    book["parts"][k] += fill["parts"][k] * rest / quantity
                book["quantity"] += rest if buying else -rest
                book["cost"] += rest * price + part if buying else -(rest * price - part)
                book["raw"] += rest * price if buying else -rest * price
        return books, sources, days, closed

    def report(self, mode: str, price_of=None, prices_of=None) -> dict:
        """Everything the P&L screen shows for one account. Open positions are priced by ``price_of`` (one
        instrument at a time) or ``prices_of`` (a list of instruments at once, answering a dict)."""
        today = self._now().strftime("%Y-%m-%d")
        books, sources, days, closed = self._walk(mode)
        if prices_of:
            batch = prices_of([f"{exchange}:{symbol}" for (_, exchange, symbol), book in books.items()
                               if book["quantity"]]) or {}
            price_of = batch.get
        open_rows, unrealized, unrealized_today = [], 0.0, 0.0
        for (source, exchange, symbol), book in books.items():
            if not book["quantity"]:
                continue
            average = book["cost"] / book["quantity"]
            last = price_of(f"{exchange}:{symbol}") if price_of else None
            gain = (last - average) * book["quantity"] if last else None       # signed quantity: a short gains on a fall
            if gain is not None:
                unrealized += gain
                if book["opened"] == today:
                    unrealized_today += gain
            lots = book["quantity"] / book["factor"]
            open_rows.append({"source": source, "symbol": symbol, "exchange": exchange,
                              "quantity": int(round(lots)) if book["factor"] != 1 else book["quantity"],
                              "average": round(average, 2), "last": last, "unrealized": None if gain is None else round(gain, 2),
                              "opened": book["opened"], "opened_at": book["opened_at"],
                              "key": trade_key(mode, source, exchange, symbol, book["opened_at"])})

        curve, running, peak, drawdown = [], 0.0, 0.0, 0.0
        for day in sorted(days):
            running += days[day]
            peak = max(peak, running)
            drawdown = min(drawdown, running - peak)
            curve.append({"time": day, "value": round(running, 2), "day": round(days[day], 2)})
        realized = sum(s["realized"] for s in sources.values())
        wins = sum(s["wins"] for s in sources.values())
        trades = sum(s["trades"] for s in sources.values())
        best = max(days.values()) if days else None
        worst = min(days.values()) if days else None
        return {
            "mode": mode, "today": today,
            "realized": round(realized, 2), "unrealized": round(unrealized, 2),
            "today_realized": round(days.get(today, 0.0), 2), "today_unrealized": round(unrealized_today, 2),
            "today_total": round(days.get(today, 0.0) + unrealized_today, 2),
            "charges": round(sum(s["charges"] for s in sources.values()), 2),
            "trades": trades, "win_rate": round(wins / trades * 100, 1) if trades else None,
            "max_drawdown": round(drawdown, 2), "best_day": None if best is None else round(best, 2),
            "worst_day": None if worst is None else round(worst, 2),
            "sources": [{"source": name, "realized": round(s["realized"], 2), "charges": round(s["charges"], 2),
                         "trades": s["trades"], "fills": s["fills"],
                         "win_rate": round(s["wins"] / s["trades"] * 100, 1) if s["trades"] else None,
                         "open": sum(abs(r["quantity"]) for r in open_rows if r["source"] == name),
                         "unrealized": round(sum(r["unrealized"] or 0 for r in open_rows if r["source"] == name), 2)}
                        for name, s in sorted(sources.items(), key=lambda item: -item[1]["realized"])],
            "curve": curve, "open": open_rows, "closed": list(reversed(closed[-200:])),
        }

    def closed_trades(self, mode: str) -> list[dict]:
        """Every closed trade of one account, oldest first (the P&L screen shows the latest 200)."""
        return [dict(row) for row in self._walk(mode)[3]]

    def legs(self, source: str, price_of=None, modes: tuple[str, ...] = ("paper", "live")) -> list[dict]:
        """One row per instrument a source (an algo) traded: what it bought and sold at, its booked and open
        profit and loss, and whether it is still held. Realized P&L is after charges; open P&L is not."""
        rows = []
        for mode in modes:
            books = self._walk(mode)[0]
            for (src, exchange, symbol), book in books.items():
                if src != source:
                    continue
                factor, held = book["factor"], book["quantity"]
                average = book["cost"] / held if held else None
                last = price_of(f"{exchange}:{symbol}") if price_of and held else None
                open_pnl = (last - average) * held if held and last else None
                rows.append({
                    "mode": mode, "exchange": exchange, "symbol": symbol,
                    "status": "Active" if held else "Closed",
                    "bought": book["bought"], "buy_price": round(book["buy_value"] / book["bought"], 2) if book["bought"] else None,
                    "sold": book["sold"], "sell_price": round(book["sell_value"] / book["sold"], 2) if book["sold"] else None,
                    "open_quantity": int(round(held / factor)) if factor != 1 else held,
                    "open_price": round(average, 2) if average is not None else None, "last": last,
                    "realized": round(book["realized"], 2),
                    "unrealized": 0.0 if not held else None if open_pnl is None else round(open_pnl, 2),
                    "charges": round(book["charges"], 2), "opened": book["opened"],
                    "opened_at": book["opened_at"],
                    "closed_at": None if held or not book["fills"] else book["fills"][-1]["time_ist"],
                    "fills": book["fills"][-100:]})
        rows.sort(key=lambda r: r["fills"][-1]["time_ist"] if r["fills"] else "", reverse=True)
        rows.sort(key=lambda r: r["status"] != "Active")          # held first, then the latest closed
        return rows
