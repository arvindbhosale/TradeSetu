"""Manual backtests on the Option Simulator: trades a person replayed one by one, kept in named backtests, and the
results of each over the period it covers.

A trade is frozen when it is added. Lots still open are closed at the simulator clock's minute, every fill keeps its
price, its time and where the price came from (real, Kite, NSE close, model, or typed by the person), and charges are
worked out per order at today's rates. Prices downloaded later never change a result already recorded.

Results are in the order trades closed. Trades closing at the same minute are one step on the P&L curve, because their
order is not known. Drawdown is measured on closed trades: a loss a trade was sitting on before it recovered is not in
it. Percentages are of the estimated margin, and for the whole backtest of the largest margin needed at one time, so
trades held together need the sum of their margins.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
import uuid
from datetime import datetime
from pathlib import Path

import pandas as pd

from .charges import DEFAULT_SCHEDULE, futures_charges, order_charges
from .options import SPOT, bs_delta
from .simulator import LAST_MIN, Simulator, _years, check_legs, parse_at
from .spanmargin import position_margin

TESTS_MAX = 50
TRADES_MAX = 1000                    # in one backtest
FEW_TRADES = 30                      # below this the win rate says little
STAMP = "%Y-%m-%dT%H:%M"
MODEL = "model"


def _exchange(underlying: str) -> str:
    return "BFO" if underlying in ("SENSEX", "BANKEX") else "NFO"


def _fee(kind: str, side: str, qty: int, price: float, exchange: str) -> float:
    if price <= 0:
        return 0.0
    if kind == "FUT":
        return futures_charges(side, qty, price, exchange).total
    return order_charges(side, qty, price, "NRML", exchange).total


def record(sim: Simulator, underlying: str, at, legs, lot_size=None, multiplier: int = 1) -> dict:
    """The positions as one finished trade: open lots closed at ``at``, with P&L, charges and margin."""
    underlying = str(underlying).upper()
    if underlying not in SPOT:
        raise ValueError(f"underlying must be one of {', '.join(SPOT)}")
    sent = [g for g in legs if isinstance(g, dict) and g.get("on", True) is not False] if isinstance(legs, list) else legs
    legs = check_legs(sent)
    keep = ("id", "side", "lots", "kind", "strike", "expiry", "entry", "entry_at", "exits")
    sent = [{k: g[k] for k in keep if k in g} | {"on": True} for g in sent]
    if not legs:
        raise ValueError("Add at least one position first.")
    moment = parse_at(at)
    unit = int(lot_size or sim.lot_size(underlying)) * max(1, min(int(multiplier or 1), 100))
    if unit < 1:
        raise ValueError("Lot size must be 1 or more.")
    values: dict = {}

    def valued(stamp: pd.Timestamp) -> list[dict] | None:
        """Every leg's price at a minute, or None when the index has no price then."""
        if stamp not in values:
            spot, _ = sim.spot_at(underlying, stamp)
            values[stamp] = None if not spot else (spot, sim._value_legs(underlying, stamp, legs, spot, sim.base_vol(stamp)[0]))
        return values[stamp] and values[stamp][1]

    def source(i: int, stamp: pd.Timestamp, price: float) -> str:
        rows = valued(stamp)
        if rows is None:
            return "typed"
        return rows[i]["src"] if abs(rows[i]["ltp"] - price) <= max(0.051, 0.005 * price) else "typed"

    exchange, rows = _exchange(underlying), []
    for i, g in enumerate(legs):
        end = pd.Timestamp(g["expiry"]) + pd.Timedelta(minutes=LAST_MIN)
        if g["entry_at"] > end:
            raise ValueError(f"Position {i + 1} was entered after its expiry.")
        exits = [dict(x) for x in g["exits"]]
        if any(x["at"] < g["entry_at"] for x in exits):
            raise ValueError(f"Position {i + 1} has lots closed before it was entered.")
        left = g["lots"] - sum(x["lots"] for x in exits)
        if left:
            if g["entry_at"] > moment:
                raise ValueError("The clock is before one of the entries. Move it to when the trade ended.")
            now = valued(moment)
            if now is None:
                raise ValueError(f"No {underlying} prices for {moment:%d %b %Y}.")
            price = now[i]["ltp"]
            if g["kind"] == "FUT" and moment > end:            # settled at the index close of its expiry day
                price = sim.spot_at(underlying, end)[0] or price
            exits.append({"lots": left, "price": round(price, 2), "at": moment})
        pnl, side = 0.0, "BUY" if g["sign"] > 0 else "SELL"
        fees = _fee(g["kind"], side, g["lots"] * unit, g["entry"], exchange)
        fills = []
        for x in exits:
            settled, qty = x["at"] > end, x["lots"] * unit
            pnl += g["sign"] * (x["price"] - g["entry"]) * qty
            if not settled:
                fees += _fee(g["kind"], "SELL" if g["sign"] > 0 else "BUY", qty, x["price"], exchange)
            elif g["sign"] > 0 and g["kind"] != "FUT":     # exercised: no order, STT on the intrinsic value
                fees += x["price"] * qty * DEFAULT_SCHEDULE.options_stt_sell_pct
            stamp = min(x["at"], end)
            fills.append({"lots": x["lots"], "price": round(x["price"], 2), "at": stamp.strftime(STAMP),
                          "src": "expired" if settled else source(i, stamp, x["price"])})
        fills.sort(key=lambda x: x["at"])
        then, delta = valued(g["entry_at"]), 1.0 if g["kind"] == "FUT" else None
        if then and g["kind"] != "FUT" and then[i]["iv"] and then[i]["years"] > 0:
            delta = bs_delta(values[g["entry_at"]][0], g["strike"], then[i]["years"], then[i]["iv"], g["kind"])
        out = sum(x["price"] * x["lots"] for x in fills) / g["lots"]
        points = g["sign"] * (out - g["entry"])
        rows.append({"side": g["side"], "lots": g["lots"], "kind": g["kind"], "strike": g["strike"],
                     "expiry": g["expiry"].isoformat(), "entry": g["entry"], "entry_at": g["entry_at"].strftime(STAMP),
                     "entry_src": source(i, g["entry_at"], g["entry"]), "exits": fills, "exit": round(out, 2),
                     "exit_at": fills[-1]["at"], "points": round(points, 2),
                     "pct": round(points / g["entry"] * 100, 1) if g["entry"] else None,
                     "delta": None if delta is None else round(delta * g["sign"], 2),
                     "pnl": round(pnl, 2), "charges": round(fees, 2)})
    opened, closed = min(r["entry_at"] for r in rows), max(r["exit_at"] for r in rows)
    if closed <= opened:
        raise ValueError("This trade was opened at this same minute. Move the clock to when it ended, then add it.")
    margin = 0.0
    for stamp in sorted({g["entry_at"] for g in legs}):
        held = [{"action": g["sign"], "type": g["kind"], "strike": g["strike"], "entry": g["entry"],
                 "ratio": g["lots"] - sum(x["lots"] for x in g["exits"] if x["at"] <= stamp), "years": _years(stamp, g["expiry"])}
                for g in legs if g["entry_at"] <= stamp and pd.Timestamp(g["expiry"]) + pd.Timedelta(minutes=LAST_MIN) >= stamp]
        held = [x for x in held if x["ratio"] > 0]
        spot = values[stamp][0] if values.get(stamp) else None
        if held and spot:
            margin = max(margin, position_margin(held, spot, unit, sim.margin_pct, underlying)["total"])
    return {"underlying": underlying, "at": max(moment, parse_at(opened)).strftime(STAMP), "lot_size": int(lot_size or sim.lot_size(underlying)),
            "multiplier": max(1, min(int(multiplier or 1), 100)), "legs": sent, "opened": opened, "closed": closed,
            "rows": rows, "pnl": round(sum(r["pnl"] for r in rows), 2), "charges": round(sum(r["charges"] for r in rows), 2),
            "margin": round(margin, 2),
            "model": any(r["entry_src"] == MODEL or any(x["src"] == MODEL for x in r["exits"]) for r in rows)}


def _key(trade: dict) -> str:
    """What makes two trades the same one: the index, the size and every fill."""
    legs = sorted((r["side"], r["lots"], r["kind"], r["strike"], r["expiry"], r["entry"], r["entry_at"],
                   tuple((x["lots"], x["price"], x["at"]) for x in r["exits"])) for r in trade["rows"])
    return repr((trade["underlying"], trade["lot_size"], trade["multiplier"], legs))


class SimTests:
    """The named backtests and their trades, in one JSON file."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self._lock = threading.Lock()

    def _read(self) -> list[dict]:
        try:
            doc = json.loads(self.path.read_text(encoding="utf-8"))
            return doc["tests"]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, KeyError, TypeError):
            # Never treated as empty: the next save would wipe trades the person may still recover.
            raise ValueError(f"The saved backtests ({self.path.name}) could not be read. Nothing was changed.") from None

    def _write(self, tests: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            tmp.write_text(json.dumps({"version": 1, "tests": tests}, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, self.path)
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)

    @staticmethod
    def _find(rows: list[dict], item_id: str, what: str) -> dict:
        for x in rows:
            if x["id"] == item_id:
                return x
        raise KeyError(f"That {what} is no longer there.")

    @staticmethod
    def _name(tests: list[dict], name, own: str = "") -> str:
        name = str(name or "").strip()[:80]
        if not name:
            raise ValueError("Give the backtest a name.")
        if any(t["name"].lower() == name.lower() and t["id"] != own for t in tests):
            raise ValueError(f"You already have a backtest called “{name}”.")
        return name

    @staticmethod
    def _room(test: dict, trade: dict, own: str = "") -> None:
        if len(test["trades"]) >= TRADES_MAX and not own:
            raise ValueError(f"A backtest holds at most {TRADES_MAX} trades.")
        key = _key(trade)
        if any(t["id"] != own and _key(t) == key for t in test["trades"]):
            raise ValueError(f"This exact trade is already in “{test['name']}”.")

    def list(self) -> list[dict]:
        return [{"id": t["id"], "name": t["name"], **brief(t["trades"])} for t in self._read()]

    def get(self, test_id: str) -> dict:
        return self._find(self._read(), test_id, "backtest")

    def create(self, name) -> dict:
        with self._lock:
            tests = self._read()
            if len(tests) >= TESTS_MAX:
                raise ValueError(f"At most {TESTS_MAX} backtests. Delete one first.")
            test = {"id": uuid.uuid4().hex[:12], "name": self._name(tests, name),
                    "created": datetime.now().isoformat(timespec="seconds"), "trades": []}
            tests.insert(0, test)
            self._write(tests)
        return test

    def rename(self, test_id: str, name) -> dict:
        with self._lock:
            tests = self._read()
            test = self._find(tests, test_id, "backtest")
            test["name"] = self._name(tests, name, test_id)
            self._write(tests)
        return test

    def delete(self, test_id: str) -> None:
        with self._lock:
            tests = self._read()
            tests.remove(self._find(tests, test_id, "backtest"))
            self._write(tests)

    def put_trade(self, test_id: str, trade: dict, name="", notes="", trade_id: str = "") -> dict:
        """Add a recorded trade, or put it in place of ``trade_id``."""
        with self._lock:
            tests = self._read()
            test = self._find(tests, test_id, "backtest")
            old = self._find(test["trades"], trade_id, "trade") if trade_id else None
            self._room(test, trade, trade_id)
            entry = {**trade, "id": trade_id or uuid.uuid4().hex[:12], "name": str(name or "").strip()[:80],
                     "notes": str(notes or "")[:4000]}
            if old:
                test["trades"][test["trades"].index(old)] = entry
            else:
                test["trades"].append(entry)
            self._write(tests)
        return entry

    def change_trade(self, test_id: str, trade_id: str, name=None, notes=None, move_to=None, copy_to=None) -> dict:
        with self._lock:
            tests = self._read()
            test = self._find(tests, test_id, "backtest")
            trade = self._find(test["trades"], trade_id, "trade")
            if name is not None:
                trade["name"] = str(name).strip()[:80]
            if notes is not None:
                trade["notes"] = str(notes)[:4000]
            if move_to or copy_to:
                other = self._find(tests, str(move_to or copy_to), "backtest")
                self._room(other, trade)
                other["trades"].append({**trade, "id": uuid.uuid4().hex[:12]} if copy_to else trade)
                if move_to:
                    test["trades"].remove(trade)
            self._write(tests)
        return trade

    def delete_trade(self, test_id: str, trade_id: str) -> None:
        with self._lock:
            tests = self._read()
            test = self._find(tests, test_id, "backtest")
            test["trades"].remove(self._find(test["trades"], trade_id, "trade"))
            self._write(tests)


# ---------------------------------------------------------------- results


def _net(trade: dict, charges: bool) -> float:
    return round(trade["pnl"] - (trade["charges"] if charges else 0.0), 2)


def _pct(value: float, base: float) -> float | None:
    return round(value / base * 100, 2) if base > 0 else None


def brief(trades: list[dict], charges: bool = True) -> dict:
    nets = [_net(t, charges) for t in trades]
    return {"trades": len(nets), "pnl": round(sum(nets), 2),
            "won_pct": round(sum(n > 0 for n in nets) / len(nets) * 100, 1) if nets else None}


def peak_margin(trades: list[dict]) -> float:
    """The largest margin held at one time. A trade that closes at the minute another opens frees its margin first."""
    events = sorted([(t["opened"], 1, t["margin"]) for t in trades] + [(t["closed"], 0, -t["margin"]) for t in trades])
    held = peak = 0.0
    for _, _, change in events:
        held += change
        peak = max(peak, held)
    return round(peak, 2)


def _runs(nets: list[float]) -> tuple[int, int]:
    """Longest runs of winning and of losing trades. A trade at exactly zero ends both."""
    best, run, last = {1: 0, -1: 0}, 0, 0
    for n in nets:
        sign = (n > 0) - (n < 0)
        run = run + 1 if sign and sign == last else 1
        last = sign
        if sign:
            best[sign] = max(best[sign], run)
    return best[1], best[-1]


def results(trades: list[dict], charges: bool = True) -> dict:
    """Everything the results page shows for one backtest."""
    trades = sorted(trades, key=lambda t: (t["closed"], t["opened"]))
    rows = [{**t, "net": _net(t, charges), "net_pct": _pct(_net(t, charges), t["margin"])} for t in trades]
    out: dict = {"after_charges": charges, "trades": rows, "stats": None, "curve": [], "months": [], "notes": []}
    if not rows:
        return out
    nets = [r["net"] for r in rows]
    wins, losses = [n for n in nets if n > 0], [n for n in nets if n < 0]
    total, peak = sum(nets), peak_margin(rows)

    steps: dict[str, dict] = {}
    for r in rows:
        x = steps.setdefault(r["closed"], {"at": r["closed"], "pnl": 0.0, "trades": 0})
        x["pnl"] += r["net"]
        x["trades"] += 1
    level = high = 0.0
    start = high_at = min(r["opened"] for r in rows)
    fall = {"amount": 0.0, "from": None, "to": None}
    curve = [{"at": start, "total": 0.0, "pnl": 0.0, "trades": 0, "drawdown": 0.0}]
    for x in steps.values():
        level += x["pnl"]
        if level >= high:
            high, high_at = level, x["at"]
        if level - high < fall["amount"]:
            fall = {"amount": level - high, "from": high_at, "to": x["at"]}
        curve.append({"at": x["at"], "total": round(level, 2), "pnl": round(x["pnl"], 2), "trades": x["trades"],
                      "drawdown": round(level - high, 2)})

    months: dict[str, dict] = {}
    for r in rows:
        m = months.setdefault(r["closed"][:7], {"month": r["closed"][:7], "trades": 0, "won": 0, "pnl": 0.0})
        m["trades"] += 1
        m["won"] += r["net"] > 0
        m["pnl"] = round(m["pnl"] + r["net"], 2)

    run_won, run_lost = _runs(nets)
    avg_win = sum(wins) / len(wins) if wins else None
    avg_loss = sum(losses) / len(losses) if losses else None
    held = [(pd.Timestamp(r["closed"]) - pd.Timestamp(r["opened"])).total_seconds() / 86400 for r in rows]
    out["stats"] = {
        "trades": len(rows), "from": start, "to": rows[-1]["closed"], "pnl": round(total, 2),
        "charges": round(sum(r["charges"] for r in rows), 2), "margin": peak, "return_pct": _pct(total, peak),
        "average": round(total / len(rows), 2), "best": max(nets), "worst": min(nets),
        "won": len(wins), "lost": len(losses), "flat": len(rows) - len(wins) - len(losses),
        "won_pct": round(len(wins) / len(rows) * 100, 1), "lost_pct": round(len(losses) / len(rows) * 100, 1),
        "average_win": None if avg_win is None else round(avg_win, 2),
        "average_loss": None if avg_loss is None else round(avg_loss, 2),
        "win_loss": round(avg_win / -avg_loss, 2) if wins and losses else None,
        "profit_factor": round(sum(wins) / -sum(losses), 2) if wins and losses else None,
        "drawdown": round(fall["amount"], 2), "drawdown_pct": _pct(fall["amount"], peak),
        "drawdown_from": fall["from"], "drawdown_to": fall["to"],
        "longest_win": run_won, "longest_loss": run_lost, "days_held": round(sum(held) / len(held), 1)}
    out["curve"], out["months"] = curve, list(months.values())
    out["notes"] = _notes(rows, total)
    return out


def _rupees(v: float) -> str:
    """₹1,20,060: thousands, then lakhs and crores in twos."""
    digits = f"{abs(v):.0f}"
    head, tail = digits[:-3], digits[-3:]
    while head:
        head, tail = head[:-2], f"{head[-2:]},{tail}"
    return ("−₹" if v < 0 and digits != "0" else "₹") + tail


def _notes(rows: list[dict], total: float) -> list[str]:
    """What could make the totals misleading, in plain words."""
    notes = []
    if len(rows) < FEW_TRADES:
        notes.append(f"Only {len(rows)} trade{'s' if len(rows) > 1 else ''}: too few to judge a strategy. Luck alone can give this result. Aim for {FEW_TRADES} or more.")
    model = [r for r in rows if r["model"]]
    if len(model) == len(rows):
        notes.append("Every trade uses model prices (worked out from the index, not traded). Treat the result as a guide. Download the "
                     "1-minute history for real NIFTY and SENSEX prices.")
    elif model:
        part = sum(r["net"] for r in model)
        notes.append(f"{len(model)} of {len(rows)} trades use model prices (worked out, not traded). They make {_rupees(part)} of the "
                     f"{_rupees(total)}; the trades on real prices make {_rupees(total - part)}.")
    best = max(r["net"] for r in rows)
    if len(rows) >= 5 and total > 0 and best > total / 2:
        notes.append(f"One trade made {_rupees(best)} of the {_rupees(total)}. Without it the result is {_rupees(total - best)}.")
    if len({(r["lot_size"], r["multiplier"], max(g["lots"] for g in r["rows"])) for r in rows}) > 1:
        notes.append("Trades differ in size, so larger ones count for more in the averages and the drawdown.")
    if any(r["margin"] <= 0 for r in rows):
        notes.append("Some trades have no margin estimate (no index price at entry). They are left out of the margin used for the percentages.")
    return notes


# ---------------------------------------------------------------- Excel


SOURCES = {"real": "1-minute history", "kite": "Kite", "recorded": "Recorded", "bhavcopy": "NSE close", "model": "Model",
           "expired": "Settled at expiry", "typed": "Typed"}


def contract(row: dict) -> str:
    day = datetime.fromisoformat(row["expiry"]).strftime("%d %b %y")
    return f"FUT {day}" if row["kind"] == "FUT" else f"{row['strike']:g} {row['kind']} {day}"


def workbook(test: dict, charges: bool = True, app_name: str = "TradeSetu") -> bytes:
    import io

    from openpyxl import Workbook

    from .xlsxexport import Col, _sheet, _stamp
    r = results(test["trades"], charges)
    s, basis = r["stats"], "after charges" if charges else "before charges"
    sub = f"{app_name} · manual backtest · {basis} · made {_stamp()} IST"
    wb = Workbook()
    ws = wb.active
    ws.title = "Results"
    lines = []
    if s:
        day = lambda t: datetime.fromisoformat(t).strftime("%d %b %Y") if t else ""     # noqa: E731
        lines = [("Backtest period", f"{day(s['from'])} to {day(s['to'])}"), ("Total trades", s["trades"]), ("Total profit/loss (₹)", s["pnl"]),
                 ("Largest margin used at one time (₹, estimate)", s["margin"]), ("Return on that margin (%)", s["return_pct"]),
                 ("Average per trade (₹)", s["average"]), ("Best trade (₹)", s["best"]), ("Worst trade (₹)", s["worst"]),
                 ("Trades won", s["won"]), ("Trades won (%)", s["won_pct"]), ("Trades lost", s["lost"]), ("Trades lost (%)", s["lost_pct"]),
                 ("Average winning trade (₹)", s["average_win"]), ("Average losing trade (₹)", s["average_loss"]),
                 ("Average win ÷ average loss", s["win_loss"]), ("Profit factor (all wins ÷ all losses)", s["profit_factor"]),
                 ("Maximum drawdown, closed trades (₹)", s["drawdown"]), ("Maximum drawdown (% of margin)", s["drawdown_pct"]),
                 ("Drawdown from", day(s["drawdown_from"])), ("Drawdown to", day(s["drawdown_to"])),
                 ("Longest winning run (trades)", s["longest_win"]), ("Longest losing run (trades)", s["longest_loss"]),
                 ("Average days held", s["days_held"]), ("Charges (₹, estimate)", s["charges"])]
        lines += [("Note", n) for n in r["notes"]]
    _sheet(ws, test["name"], sub, [Col("a", "Result", width=44, get=lambda x: x[0]), Col("b", "Value", width=30, get=lambda x: x[1])],
           lines, totals=False, empty="No trades in this backtest yet.")
    ws["A1"].data_type = "s"             # the person's own name for it, never a formula
    trades = [Col("opened", "Opened (IST)", "time", 21), Col("closed", "Closed (IST)", "time", 21), Col("name", "Name", width=24),
              Col("underlying", "Index", width=12), Col("pnl", "Before charges", "money", 15, True, tone="pnl"),
              Col("charges", "Charges", "money", 12, True), Col("net", f"Profit/Loss ({basis})", "money", 17, True, tone="pnl"),
              Col("margin", "Est. margin", "money", 15), Col("net_pct", "Return on margin", "pct", 11, tone="pnl"),
              Col("model", "Model prices", width=10, get=lambda x: "Yes" if x["model"] else ""), Col("notes", "Notes", width=40)]
    _sheet(wb.create_sheet("Trades"), "Trades", sub, trades, r["trades"], empty="No trades yet.")
    legs = [{**g, "trade": n, "trade_name": t["name"]} for n, t in enumerate(r["trades"], 1) for g in t["rows"]]
    _sheet(wb.create_sheet("Positions"), "Positions of every trade", sub, [
        Col("trade", "Trade", "int", 8), Col("trade_name", "Name", width=24),
        Col("side", "Side", width=8, get=lambda g: "Buy" if g["side"] == "B" else "Sell", tone="side"), Col("lots", "Lots", "int", 7),
        Col("contract", "Contract", width=22, get=contract), Col("entry_at", "Entered", "time", 21), Col("entry", "Entry price", "price", 12),
        Col("entry_src", "Entry price from", width=17, get=lambda g: SOURCES.get(g["entry_src"], g["entry_src"])),
        Col("exit_at", "Last exit", "time", 21), Col("exit", "Average exit price", "price", 12),
        Col("exit_src", "Exit price from", width=17, get=lambda g: ", ".join(sorted({SOURCES.get(x["src"], x["src"]) for x in g["exits"]}))),
        Col("delta", "Delta at entry", "ratio", 9), Col("pnl", "Before charges", "money", 15, True, tone="pnl"),
        Col("charges", "Charges", "money", 12, True)], legs, empty="No trades yet.")
    _sheet(wb.create_sheet("Months"), "Month by month (by closing date)", sub, [
        Col("month", "Month", width=12), Col("trades", "Trades", "int", 9, True), Col("won", "Won", "int", 9, True),
        Col("pnl", "Profit/Loss", "money", 16, True, tone="pnl")], r["months"], empty="No trades yet.")
    wb.properties.creator, wb.properties.title = app_name, test["name"]
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
