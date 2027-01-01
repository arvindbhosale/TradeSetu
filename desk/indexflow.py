"""Index stocks flow: which of the Nifty 50 (or Sensex) stocks are being bought or sold, and how many index points
each one is adding or taking away.

The index is worked out only from its stocks' prices, so a heavy stock moves it only through its own price. Two
things are measured for every member stock:

- **Points added to the index.** For an index weighted by free-float market cap this is exact:
  ``points = index previous close × weight at the previous close × the stock's change since its previous close``.
  The points of all members add up to the index move. The page shows the gap between the two as a check on the
  weights.
- **Buying or selling (estimate).** The broker's stream sends about one update a second (last price, the day's
  volume, best bid and offer), not each trade. The volume added since the last update is counted as Buy when it
  traded at or above the offer seen just before, Sell at or below the bid, else by the price move
  (see :mod:`desk.orderflow`). It is a lean, not an exact count.

Weights come from NSE's free-float market cap for each member (one call a day). Weights are kept with the price
each stock had when they were read, and moved with the price to every later previous close, so a missed NSE call
costs little. The user can type their own list and weights instead (after an index change, for example).

Recording runs by itself on every trading day between 09:00 and 15:35 while the desk runs with a broker's live
stream. Per day it keeps, in ``<desk home>/indexflow/<day>/``:

- ``minutes.jsonl``: one line a minute, each member stock (open, high, low, close, bought and sold quantity and
  value, pending buy and sell quantity), the index and its future;
- ``seconds.csv``: one line a second per index: index price, future price, the future's running Buy − Sell
  quantity, points from the stocks, the weighted Buy/Sell lean of the stocks and their net value;
- ``meta.json``: the weights, previous closes and futures contracts used that day.
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import logging
import re
import shutil
import threading
import time as clock
from datetime import date, datetime, time
from pathlib import Path

from . import market
from .orderflow import split_move, split_quote

logger = logging.getLogger(__name__)

INDEXES = {
    "NIFTY": {"label": "Nifty 50", "key": "NSE:NIFTY 50", "nse": "NIFTY 50", "future": "NIFTY"},
    "SENSEX": {"label": "Sensex", "key": "BSE:SENSEX", "nse": None, "future": "SENSEX"},
}
WATCH_FROM, WATCH_UNTIL = time(9, 0), time(15, 35)
REFRESH_FROM = time(8, 0)                 # weights are read from NSE once a day from this time
RETRY_SECONDS = 30 * 60
OPEN_MINUTE = market.OPEN.hour * 60 + market.OPEN.minute
CLOSE_MINUTE = market.CLOSE.hour * 60 + market.CLOSE.minute
SYMBOL = re.compile(r"^[A-Z0-9&\-]{1,20}$")
DEFAULTS = Path(__file__).with_name("indexflow_default.json")
WINDOW_DEFAULT, LEAN_DEFAULT, BAND_DEFAULT = 15, 20.0, 0.05
MIN_VALUE_CR = 1.0                        # a stock needs this much traded value (₹ crore) in the window for a flag
MAX_EXPORT_DAYS, MAX_SECONDS_DAYS = 10, 3
SECONDS_HEAD = ["time", "index", "index_price", "future_price", "future_buy_minus_sell_qty", "points_from_stocks",
                "stocks_lean_pct", "stocks_net_value_cr"]

# One stock minute: open, high, low, close, bought qty, sold qty, bought ₹, sold ₹, pending buy qty, pending sell qty.
OP, HI, LO, CL, BQ, SQ, BV, SV, PB, PS = range(10)


class IndexFlowError(ValueError):
    pass


def minute_of(moment: datetime) -> int:
    return moment.hour * 60 + moment.minute


def hhmm(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def clean_symbol(text: str) -> str:
    s = str(text or "").strip().upper()
    for prefix in ("NSE:", "BSE:"):
        if s.startswith(prefix):
            s = s[len(prefix):]
    return s[:-3] if s.endswith(".NS") or s.endswith(".BO") else s


def effective_weights(stocks: dict, prev: dict) -> dict[str, float]:
    """Weights (fractions adding to 1) at the previous close: each stored weight moved by the stock's price since
    the weights were read (``stocks``: {symbol: [weight %, price then or None]}; ``prev``: previous closes)."""
    raw = {}
    for sym, (pct, price) in stocks.items():
        p = prev.get(sym)
        raw[sym] = float(pct) * (p / price if p and price else 1.0)
    total = sum(raw.values())
    return {s: v / total for s, v in raw.items()} if total > 0 else {}


def parse_nse_rows(answer) -> list[dict]:
    """The stock rows of NSE's index answer (new ``marketWatchApi`` shape or the older ``equity-stockIndices``)."""
    data = answer
    for _ in range(3):
        if isinstance(data, dict):
            data = data.get("data")
    rows = []
    for row in data if isinstance(data, list) else []:
        if not isinstance(row, dict) or row.get("priority") not in (0, "0", None):
            continue
        sym = clean_symbol(row.get("symbol"))
        try:
            ffmc, last, prev = float(row.get("ffmc") or 0), float(row.get("lastPrice") or 0), float(row.get("previousClose") or 0)
        except (TypeError, ValueError):
            continue
        if SYMBOL.match(sym) and ffmc > 0 and last > 0:
            rows.append({"symbol": sym, "ffmc": ffmc, "last": last, "prev": prev,
                         "updated": str(row.get("lastUpdateTime") or "")[:10]})
    return rows


def weights_from_rows(rows: list[dict], members: list[str] | None, today: date, intraday: bool) -> tuple[dict, str]:
    """{symbol: [weight %, price]} and the close they belong to. NSE's market cap is at the last price: before the
    session that is the last close; during or after it, the market cap is moved back to the previous close."""
    pick = [r for r in rows if members is None or r["symbol"] in members]
    stamp = max((r["updated"] for r in pick), default="")
    same_day = stamp == today.isoformat() and intraday
    out, total = {}, 0.0
    for r in pick:
        if same_day and r["prev"] > 0:
            cap, price = r["ffmc"] * r["prev"] / r["last"], r["prev"]
        else:
            cap, price = r["ffmc"], r["last"]
        out[r["symbol"]] = [cap, price]
        total += cap
    if total <= 0:
        return {}, ""
    as_of = f"close before {today.isoformat()}" if same_day else (stamp or today.isoformat())
    return {s: [round(v[0] / total * 100, 4), v[1]] for s, v in out.items()}, as_of


# -- weights ----------------------------------------------------------------------------------------------------------

class Weights:
    """Each index's member list and weights: from NSE (the default) or typed by the user."""

    def __init__(self, path: Path, nse=None, bse_members=None, now=market.now_ist):
        self.path, self.nse, self.bse_members, self._now = Path(path), nse, bse_members, now
        self._lock = threading.RLock()
        self._data: dict = {}
        self._tried: dict[str, float] = {}
        self._busy = False
        with contextlib.suppress(OSError, ValueError):
            stored = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(stored, dict):
                self._data = stored
        defaults = {}
        with contextlib.suppress(OSError, ValueError):
            defaults = json.loads(DEFAULTS.read_text(encoding="utf-8"))
        for name in INDEXES:
            if not isinstance(self._data.get(name), dict) or not self._data[name].get("stocks"):
                self._data[name] = {"mode": "exchange", "stocks": defaults.get(name, {}),
                                    "source": "Built-in list (" + defaults.get("source", "NSE") + ")",
                                    "as_of": defaults.get("as_of", ""), "checked": "", "error": ""}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._data, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def get(self, name: str) -> dict:
        with self._lock:
            entry = self._data.get(name) or {}
            return json.loads(json.dumps(entry))

    def members(self, name: str) -> list[str]:
        return sorted(self.get(name).get("stocks", {}))

    def set_own(self, name: str, rows) -> dict:
        """The user's own list: ``rows`` is [{"symbol", "weight"}] or text lines "SYMBOL weight"."""
        if name not in INDEXES:
            raise IndexFlowError("Pick Nifty 50 or Sensex.")
        if isinstance(rows, str):
            parsed = []
            for line in rows.splitlines():
                parts = line.replace(",", " ").replace("\t", " ").split()
                if not parts:
                    continue
                if len(parts) != 2:
                    raise IndexFlowError(f"Write one stock a line as SYMBOL WEIGHT, e.g. HDFCBANK 11.3 (not \"{line.strip()}\").")
                parsed.append({"symbol": parts[0], "weight": parts[1]})
            rows = parsed
        old = self.get(name).get("stocks", {})
        stocks = {}
        for row in rows or []:
            sym = clean_symbol(row.get("symbol"))
            if not SYMBOL.match(sym):
                raise IndexFlowError(f"\"{row.get('symbol')}\" is not an NSE symbol.")
            try:
                weight = float(str(row.get("weight")).strip().rstrip("%"))
            except ValueError as exc:
                raise IndexFlowError(f"The weight of {sym} must be a number.") from exc
            if not 0 < weight <= 100:
                raise IndexFlowError(f"The weight of {sym} must be above 0 and at most 100.")
            if sym in stocks:
                raise IndexFlowError(f"{sym} is listed twice.")
            # A stock already known keeps the price its weight was read at only if the weight is unchanged.
            same = sym in old and abs(float(old[sym][0]) - weight) < 1e-9
            stocks[sym] = [weight, old[sym][1] if same else None]
        if len(stocks) < 2:
            raise IndexFlowError("List at least 2 stocks.")
        if len(stocks) > 100:
            raise IndexFlowError("List at most 100 stocks.")
        with self._lock:
            self._data[name] = {"mode": "own", "stocks": stocks, "source": "Your own list",
                                "as_of": self._now().strftime("%Y-%m-%d"), "checked": "", "error": ""}
            self._save()
        return self.get(name)

    def use_exchange(self, name: str) -> dict:
        if name not in INDEXES:
            raise IndexFlowError("Pick Nifty 50 or Sensex.")
        with self._lock:
            self._data[name]["mode"] = "exchange"
            self._data[name]["checked"] = ""
            self._save()
        self.refresh(force=True)
        return self.get(name)

    def due(self) -> bool:
        now = self._now()
        if now.time() < REFRESH_FROM:
            return False
        today = now.strftime("%Y-%m-%d")
        with self._lock:
            return any(e.get("mode") == "exchange" and e.get("checked") != today
                       and clock.time() - self._tried.get(n, 0) > RETRY_SECONDS for n, e in self._data.items())

    def refresh_later(self) -> None:
        if self._busy or not self.due():
            return
        self._busy = True

        def run():
            try:
                self.refresh()
            finally:
                self._busy = False

        threading.Thread(target=run, name="desk-index-weights", daemon=True).start()

    def refresh(self, force: bool = False) -> None:
        """Read every exchange-mode index's weights from NSE (Sensex members from BSE's list when the desk has it)."""
        if self.nse is None:
            return
        now = self._now()
        today = now.strftime("%Y-%m-%d")
        intraday = market.is_trading_day(now) and now.time() >= market.OPEN
        cache: dict[str, list[dict]] = {}

        def rows_of(index_name: str) -> list[dict]:
            if index_name not in cache:
                answer = None
                try:
                    answer = self.nse.json("NextApi/apiClient/marketWatchApi",
                                           {"functionName": "getIndicesData", "symbol": index_name})
                    rows = parse_nse_rows(answer)
                except Exception:  # noqa: BLE001 - the older address next
                    rows = []
                if not rows:
                    rows = parse_nse_rows(self.nse.json("equity-stockIndices", {"index": index_name}))
                cache[index_name] = rows
            return cache[index_name]

        for name, info in INDEXES.items():
            with self._lock:
                entry = self._data[name]
                if entry.get("mode") != "exchange" or (entry.get("checked") == today and not force):
                    continue
                self._tried[name] = clock.time()
            try:
                if info["nse"]:
                    stocks, as_of = weights_from_rows(rows_of(info["nse"]), None, now.date(), intraday)
                    if len(stocks) < 40:
                        raise IndexFlowError(f"NSE listed only {len(stocks)} stocks for {info['label']}.")
                    source = "NSE free-float market cap"
                else:
                    members = None
                    with contextlib.suppress(Exception):
                        got = {clean_symbol(s) for s in (self.bse_members() if self.bse_members else [])}
                        members = got if 25 <= len(got) <= 35 else None
                    members = members or set(entry.get("stocks") or {})
                    rows = rows_of("NIFTY 50")
                    have = {r["symbol"] for r in rows}
                    if members - have:
                        rows = rows + [r for r in rows_of("NIFTY 100") if r["symbol"] not in have]
                    stocks, as_of = weights_from_rows(rows, members, now.date(), intraday)
                    missing = sorted(members - set(stocks))
                    if missing:
                        raise IndexFlowError("NSE has no market cap for " + ", ".join(missing) + ".")
                    source = "NSE free-float market cap of BSE's Sensex members (BSE's own figures may differ a little)"
                with self._lock:
                    self._data[name].update(stocks=stocks, source=source, as_of=as_of, checked=today, error="")
                    self._save()
            except Exception as exc:  # noqa: BLE001 - keep the last good list and say why
                with self._lock:
                    self._data[name]["error"] = f"Could not read the weights from NSE ({str(exc)[:160]}). Using the last list."
                    self._save()


# -- the recorder -------------------------------------------------------------------------------------------------------

class IndexFlow:
    """Records each index's member stocks, the index and its future from the live stream, and builds the view."""

    def __init__(self, stream, weights: Weights, future_of, folder: Path, now=market.now_ist):
        self.stream, self.weights, self.future_of = stream, weights, future_of
        self.folder = Path(folder)
        self._now = now
        self._lock = threading.RLock()
        self.prefs = {"on": True, "indexes": list(INDEXES), "keep_days": 0}
        with contextlib.suppress(OSError, ValueError):
            stored = json.loads((self.folder / "prefs.json").read_text(encoding="utf-8"))
            if isinstance(stored, dict):
                self.prefs["on"] = bool(stored.get("on", True))
                picked = [n for n in stored.get("indexes", []) if n in INDEXES]
                self.prefs["indexes"] = picked if "indexes" in stored else list(INDEXES)
                self.prefs["keep_days"] = max(0, min(3650, int(stored.get("keep_days", 0) or 0)))
        self._listener = None
        self._keys: dict[str, tuple[str, str]] = {}        # stream key -> ("s", symbol) / ("i", index) / ("f", index)
        self._futures: dict[str, dict] = {}                 # index -> contract
        self._day = ""
        self._reset_day("")
        self._why = ""
        self._pruned = ""
        if stream is not None:
            stream.on_tick(self.on_tick)

    # -- prefs -------------------------------------------------------------------------------------------------------
    def set_prefs(self, payload: dict) -> dict:
        with self._lock:
            if "on" in payload:
                self.prefs["on"] = bool(payload["on"])
            if "indexes" in payload:
                self.prefs["indexes"] = [n for n in INDEXES if n in (payload.get("indexes") or [])]
            if "keep_days" in payload:
                try:
                    self.prefs["keep_days"] = max(0, min(3650, int(payload["keep_days"])))
                except (TypeError, ValueError) as exc:
                    raise IndexFlowError("Keep days must be a whole number (0 = keep every day).") from exc
            self.folder.mkdir(parents=True, exist_ok=True)
            (self.folder / "prefs.json").write_text(json.dumps(self.prefs, indent=1), encoding="utf-8")
        with contextlib.suppress(Exception):
            self.tick()
        return dict(self.prefs)

    # -- day state ---------------------------------------------------------------------------------------------------
    def _reset_day(self, day: str) -> None:
        self._day = day
        self._last: dict[str, dict] = {}          # stream key -> the previous update
        self._prev: dict[str, float] = {}         # symbol / "#NIFTY" -> previous close
        self._ltp: dict[str, float] = {}          # symbol / "#NIFTY" / "~NIFTY" -> last price
        self._cum: dict[str, list[float]] = {}    # symbol / "~NIFTY" -> [bought qty, sold qty, bought ₹, sold ₹]
        self._bucket: dict | None = None
        self._second = -1
        self._meta_text = ""
        self._eff: dict[str, dict[str, float]] = {}
        self._eff_n: dict[str, int] = {}

    def _folder(self, day: str) -> Path:
        return self.folder / day

    # -- the stream --------------------------------------------------------------------------------------------------
    def tick(self) -> None:
        """The desk's 20-second clock: weights once a day, follow the right instruments in market hours, flush."""
        now = self._now()
        if self.prefs["on"]:
            self.weights.refresh_later()
        live = self.prefs["on"] and market.is_trading_day(now) and WATCH_FROM <= now.time() <= WATCH_UNTIL
        if live:
            self._listen(now.date())
        elif self._listener is not None:
            with contextlib.suppress(Exception):
                self._listener.close()
            self._listener = None
            with self._lock:
                self._keys = {}
        with self._lock:
            if self._bucket is not None and minute_of(now) > self._bucket["m"] or (
                    self._bucket is not None and now.strftime("%Y-%m-%d") != self._day):
                self._flush()
        if self._pruned != now.strftime("%Y-%m-%d"):
            self._pruned = now.strftime("%Y-%m-%d")
            self.prune(now.date())

    def put_away(self) -> None:
        """Switched off: follow nothing, and write the minute in hand."""
        with self._lock:
            self._keys = {}
            self._flush()

    def _listen(self, day: date) -> None:
        if self.stream is None:
            return
        keys: dict[str, tuple[str, str]] = {}
        problems, futures = [], {}
        for name in self.prefs["indexes"]:
            info = INDEXES[name]
            keys[info["key"]] = ("i", name)
            for sym in self.weights.members(name):
                keys[f"NSE:{sym}"] = ("s", sym)
            try:
                c = self.future_of(info["future"], day)
                futures[name] = c
                keys[f"{c['exchange']}:{c['tradingsymbol']}".upper()] = ("f", name)
            except Exception as exc:  # noqa: BLE001 - the stocks are recorded without the future
                problems.append(f"{info['label']} future: {exc}")
        with self._lock:
            self._keys, self._futures = keys, futures
            self._why = " ".join(problems)
        if self._listener is None:
            self._listener = self.stream.listen(sorted(keys))
        else:
            self._listener.set_keys(sorted(keys))

    def on_tick(self, key: str, tick: dict) -> None:
        what = self._keys.get(key)
        if what is not None:
            self.record(key, what, tick, self._now())

    def record(self, key: str, what: tuple[str, str], tick: dict, at: datetime) -> None:
        price = tick.get("ltp")
        if not price or price <= 0 or not market.is_trading_day(at):
            return
        minute = minute_of(at)
        if minute < OPEN_MINUTE or minute > CLOSE_MINUTE:
            return
        kind, name = what
        day = at.strftime("%Y-%m-%d")
        with self._lock:
            if day != self._day:
                if self._bucket is not None:
                    self._flush()
                self._reset_day(day)
            if self._bucket is not None and minute > self._bucket["m"]:
                self._flush()
            if self._bucket is None:
                self._bucket = {"m": minute, "s": {}, "i": {}, "f": {}}
            sec = at.hour * 3600 + at.minute * 60 + at.second
            if sec != self._second:
                if self._second >= 0:
                    self._snapshot()
                self._second = sec
            ref = name if kind == "s" else ("#" if kind == "i" else "~") + name
            close = tick.get("close")
            if close and close > 0 and kind != "f":
                self._prev[ref] = float(close)
            self._ltp[ref] = float(price)
            if kind == "i":
                row = self._bucket["i"].get(name)
                if row is None:
                    self._bucket["i"][name] = [price, price, price, price]
                else:
                    row[1], row[2], row[3] = max(row[1], price), min(row[2], price), price
            else:
                self._trade(key, ref, kind, name, tick, price)

    def _trade(self, key: str, ref: str, kind: str, name: str, tick: dict, price: float) -> None:
        bucket = self._bucket["s" if kind == "s" else "f"]
        row = bucket.get(name)
        if row is None:
            row = bucket[name] = [price, price, price, price, 0, 0, 0, 0, None, None]
        else:
            row[HI], row[LO], row[CL] = max(row[HI], price), min(row[LO], price), price
        if tick.get("buy_qty") is not None:
            row[PB], row[PS] = tick.get("buy_qty"), tick.get("sell_qty")
        volume = tick.get("volume")
        last = self._last.get(key)
        bid, ask = tick.get("bid"), tick.get("ask")
        move = 1 if last and price > last["price"] else -1 if last and price < last["price"] else (last or {}).get("move", 0)
        self._last[key] = {"volume": volume, "price": price, "bid": bid, "ask": ask, "move": move}
        if last is None or volume is None or last.get("volume") is None:
            return
        added = volume - last["volume"]
        if added <= 0:
            return
        share = split_quote(price, last.get("bid"), last.get("ask"))
        if share is None:
            share = split_quote(price, bid, ask)
        if share is None:
            share = split_move(move)
        bought, sold = added * share, added * (1 - share)
        row[BQ] += bought
        row[SQ] += sold
        row[BV] += bought * price
        row[SV] += sold * price
        cum = self._cum.setdefault(ref, [0.0, 0.0, 0.0, 0.0])
        cum[0] += bought
        cum[1] += sold
        cum[2] += bought * price
        cum[3] += sold * price

    def _weights_now(self, name: str) -> dict[str, float]:
        """Today's weights at the previous close, worked out again whenever another previous close arrives."""
        n = len(self._prev)
        if self._eff_n.get(name) != n or name not in self._eff:
            self._eff[name] = effective_weights(self.weights.get(name).get("stocks", {}), self._prev)
            self._eff_n[name] = n
        return self._eff[name]

    def _snapshot(self) -> None:
        """One line a second per index: the state at the end of the second just finished."""
        stamp = hhmm(self._second // 60) + f":{self._second % 60:02d}"
        lines = []
        for name in self.prefs["indexes"]:
            idx = self._ltp.get("#" + name)
            if idx is None:
                continue
            w = self._weights_now(name)
            prev_idx = self._prev.get("#" + name)
            points = lean = net = 0.0
            for sym, wt in w.items():
                p, pc = self._ltp.get(sym), self._prev.get(sym)
                if p and pc and prev_idx:
                    points += prev_idx * wt * (p / pc - 1)
                c = self._cum.get(sym)
                if c and c[2] + c[3] > 0:
                    lean += wt * (c[2] - c[3]) / (c[2] + c[3])
                    net += c[2] - c[3]
            fut = self._cum.get("~" + name)
            lines.append([stamp, name, idx, self._ltp.get("~" + name, ""),
                          round(fut[0] - fut[1]) if fut else "", round(points, 2), round(lean * 100, 2), round(net / 1e7, 3)])
        if not lines:
            return
        path = self._folder(self._day) / "seconds.csv"
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fresh = not path.exists()
            with path.open("a", encoding="utf-8", newline="") as fh:
                writer = csv.writer(fh)
                if fresh:
                    writer.writerow(SECONDS_HEAD)
                writer.writerows(lines)
        except OSError:
            logger.exception("index flow: seconds not saved")

    def _flush(self) -> None:
        """Write the finished minute (and the day's facts when they changed)."""
        bucket, self._bucket = self._bucket, None
        if bucket is None or not self._day:
            return
        folder = self._folder(self._day)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            line = {"t": hhmm(bucket["m"]), "s": {k: [round(x, 2) if isinstance(x, float) else x for x in v]
                                                   for k, v in bucket["s"].items()},
                    "i": bucket["i"], "f": {k: [round(x, 2) if isinstance(x, float) else x for x in v]
                                            for k, v in bucket["f"].items()}}
            with (folder / "minutes.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(line, separators=(",", ":")) + "\n")
            meta = {"day": self._day, "prev": self._prev, "indexes": {}}
            for name in self.prefs["indexes"]:
                entry = self.weights.get(name)
                c = self._futures.get(name) or {}
                meta["indexes"][name] = {"stocks": entry.get("stocks", {}), "source": entry.get("source"),
                                         "as_of": entry.get("as_of"), "mode": entry.get("mode"),
                                         "future": f"{c.get('exchange', '')}:{c.get('tradingsymbol', '')}".upper() if c else None,
                                         "lot_size": int(c.get("lot_size") or 1) if c else None}
            text = json.dumps(meta, separators=(",", ":"))
            if text != self._meta_text:
                tmp = folder / "meta.tmp"
                tmp.write_text(text, encoding="utf-8")
                tmp.replace(folder / "meta.json")
                self._meta_text = text
        except OSError:
            logger.exception("index flow: minute not saved")

    def prune(self, today: date) -> None:
        keep = self.prefs["keep_days"]
        if not keep or not self.folder.exists():
            return
        days = sorted(p for p in self.folder.iterdir() if p.is_dir() and len(p.name) == 10)
        for old in days[:-keep] if len(days) > keep else []:
            if old.name < today.isoformat():
                shutil.rmtree(old, ignore_errors=True)

    def days(self) -> list[str]:
        if not self.folder.exists():
            return []
        return sorted((p.name for p in self.folder.iterdir() if (p / "minutes.jsonl").exists()), reverse=True)

    # -- reading a day back ------------------------------------------------------------------------------------------
    def load_day(self, day: str) -> tuple[dict, list[dict]]:
        """(meta, minutes) for a day; today's unfinished minute is added from memory."""
        folder = self._folder(day)
        meta: dict = {}
        with contextlib.suppress(OSError, ValueError):
            meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        minutes = []
        with contextlib.suppress(OSError), (folder / "minutes.jsonl").open(encoding="utf-8") as fh:
            for line in fh:
                with contextlib.suppress(ValueError):
                    minutes.append(json.loads(line))
        with self._lock:
            if day == self._day:
                prev = dict(self._prev)
                if not meta:
                    meta = {"day": day, "prev": prev, "indexes": {
                        n: {**self.weights.get(n), "future": None, "lot_size": None} for n in self.prefs["indexes"]}}
                meta["prev"] = {**meta.get("prev", {}), **prev}
                if self._bucket is not None:
                    b = self._bucket
                    minutes.append({"t": hhmm(b["m"]), "s": json.loads(json.dumps(b["s"])), "i": json.loads(json.dumps(b["i"])),
                                    "f": json.loads(json.dumps(b["f"]))})
        return meta, minutes

    def load_seconds(self, day: str) -> list[list[str]]:
        with contextlib.suppress(OSError), (self._folder(day) / "seconds.csv").open(encoding="utf-8", newline="") as fh:
            return list(csv.reader(fh))[1:]
        return []

    # -- the view ----------------------------------------------------------------------------------------------------
    def status(self) -> dict:
        stream = self.stream.status() if self.stream is not None else {"state": "off", "reason": "No live stream."}
        return {"prefs": dict(self.prefs), "problem": self._why, "stream": stream,
                "recording": bool(self._listener is not None and self._keys), "instruments": len(self._keys),
                "days": self.days()}

    def build(self, name: str = "NIFTY", day: str | None = None, window: int = WINDOW_DEFAULT,
              lean: float = LEAN_DEFAULT, band: float = BAND_DEFAULT) -> dict:
        name = (name or "NIFTY").strip().upper()
        if name not in INDEXES:
            raise IndexFlowError("Pick Nifty 50 or Sensex.")
        window = max(1, min(120, int(window)))
        lean = max(1.0, min(90.0, float(lean)))
        band = max(0.0, min(2.0, float(band)))
        now = self._now()
        from .oimap import session_day

        picked = session_day(now).isoformat()
        if day:
            try:
                picked = date.fromisoformat(day).isoformat()
            except ValueError as exc:
                raise IndexFlowError("Day must be a date like 2026-12-21.") from exc
        live = picked == now.strftime("%Y-%m-%d") and market.is_trading_day(now) and market.OPEN <= now.time() <= market.CLOSE
        meta, minutes = self.load_day(picked)
        if name not in (meta.get("indexes") or {}):
            # Not recorded that day: show the list and weights in use now, without prices.
            meta.setdefault("indexes", {})[name] = {**self.weights.get(name), "future": None, "lot_size": None}
        view = summarise(name, meta, minutes, window, lean, band)
        entry = self.weights.get(name)
        stream = self.stream.status() if self.stream is not None else {"state": "off", "reason": ""}
        notes = []
        if not minutes:
            if picked == now.strftime("%Y-%m-%d") or picked == session_day(now).isoformat():
                if stream.get("state") != "live":
                    notes.append(stream.get("reason") or "The broker's live stream is not running.")
                notes.append("Nothing recorded yet for this day. Recording starts by itself when the desk runs with a "
                             "broker's live stream in market hours (09:15 to 15:30).")
            else:
                notes.append("Nothing was recorded on that day.")
        if not self.prefs["on"]:
            notes.append("Recording is switched off (Advanced).")
        elif name not in self.prefs["indexes"]:
            notes.append(f"{INDEXES[name]['label']} is not being recorded (Advanced).")
        if self._why:
            notes.append(self._why)
        if entry.get("error"):
            notes.append(entry["error"])
        return {**view, "name": name, "label": INDEXES[name]["label"], "day": picked, "live": live,
                "window": window, "lean": lean, "band": band, "stream": stream,
                "weights": {"mode": entry.get("mode"), "source": entry.get("source"), "as_of": entry.get("as_of"),
                            "checked": entry.get("checked"), "count": len(entry.get("stocks", {}))},
                "prefs": dict(self.prefs), "days": self.days(), "notes": notes, "at": now.strftime("%Y-%m-%d %H:%M:%S")}


def _ffill(minutes: list[dict], group: str, key: str, at: int) -> float | None:
    for m in reversed(minutes[:at + 1]):
        row = m.get(group, {}).get(key)
        if row:
            return row[3]
    return None


def summarise(name: str, meta: dict, minutes: list[dict], window: int, lean_pct: float, band: float) -> dict:
    """Per stock and per minute numbers for one index on one day."""
    info = (meta.get("indexes") or {}).get(name) or {}
    prev = meta.get("prev") or {}
    weights = effective_weights(info.get("stocks") or {}, prev)
    prev_idx = prev.get("#" + name)
    n = len(minutes)
    # Running totals per stock, the last price, and the price at the start of the window.
    last_price: dict[str, float] = {}
    cum: dict[str, list[float]] = {s: [0.0, 0.0, 0.0, 0.0] for s in weights}
    win: dict[str, list[float]] = {s: [0.0, 0.0, 0.0, 0.0] for s in weights}
    pend: dict[str, tuple] = {}
    start_at = max(0, n - window)
    win_start_price: dict[str, float] = {}
    series = []
    idx_last = fut_last = None
    fut_cum = fut_win = 0.0
    fut_start = None
    for i, m in enumerate(minutes):
        for sym, row in (m.get("s") or {}).items():
            if sym not in weights:
                continue
            if i == start_at and sym not in win_start_price:
                win_start_price[sym] = last_price.get(sym, row[OP])
            last_price[sym] = row[CL]
            c = cum[sym]
            for j, k in enumerate((BQ, SQ, BV, SV)):
                c[j] += row[k] or 0
                if i >= start_at:
                    win[sym][j] += row[k] or 0
            if row[PB] is not None:
                pend[sym] = (row[PB], row[PS])
        if i == start_at:
            for sym in weights:
                if sym not in win_start_price and sym in last_price:
                    win_start_price[sym] = last_price[sym]
        irow = (m.get("i") or {}).get(name)
        if irow:
            idx_last = irow[3]
        frow = (m.get("f") or {}).get(name)
        if frow:
            if i >= start_at and fut_start is None:
                fut_start = fut_last if fut_last is not None else frow[OP]
            fut_last = frow[CL]
            fut_cum += (frow[BQ] or 0) - (frow[SQ] or 0)
            if i >= start_at:
                fut_win += (frow[BQ] or 0) - (frow[SQ] or 0)
        points = lean = net = 0.0
        for sym, wt in weights.items():
            p, pc = last_price.get(sym), prev.get(sym)
            if p and pc and prev_idx:
                points += prev_idx * wt * (p / pc - 1)
            c = cum[sym]
            if c[2] + c[3] > 0:
                lean += wt * (c[2] - c[3]) / (c[2] + c[3])
                net += c[2] - c[3]
        series.append({"t": m["t"], "index": idx_last, "future": fut_last,
                       "index_points": round(idx_last - prev_idx, 2) if idx_last and prev_idx else None,
                       "stock_points": round(points, 2) if prev_idx else None, "lean": round(lean * 100, 2),
                       "net_cr": round(net / 1e7, 2), "future_delta": round(fut_cum)})
    idx_idx = prev.get("#" + name)
    lot = info.get("lot_size") or 1
    rows = []
    for sym, wt in weights.items():
        p, pc = last_price.get(sym), prev.get(sym)
        change = (p / pc - 1) * 100 if p and pc else None
        c, wv = cum[sym], win[sym]
        day_lean = (c[2] - c[3]) / (c[2] + c[3]) * 100 if c[2] + c[3] > 0 else None
        win_lean = (wv[2] - wv[3]) / (wv[2] + wv[3]) * 100 if wv[2] + wv[3] > 0 else None
        ws = win_start_price.get(sym)
        win_change = (p / ws - 1) * 100 if p and ws else None
        flag = ""
        if win_lean is not None and win_change is not None and (wv[2] + wv[3]) / 1e7 >= MIN_VALUE_CR:
            if win_lean <= -lean_pct and win_change >= -band:
                flag = "selling absorbed"
            elif win_lean >= lean_pct and win_change <= band:
                flag = "buying absorbed"
        pb, ps = pend.get(sym, (None, None))
        rows.append({"symbol": sym, "weight": round(wt * 100, 3), "price": p, "prev": pc,
                     "change_pct": round(change, 3) if change is not None else None,
                     "points": round(idx_idx * wt * change / 100, 2) if change is not None and idx_idx else None,
                     "bought_cr": round(c[2] / 1e7, 3), "sold_cr": round(c[3] / 1e7, 3), "net_cr": round((c[2] - c[3]) / 1e7, 3),
                     "lean": round(day_lean, 1) if day_lean is not None else None,
                     "win_lean": round(win_lean, 1) if win_lean is not None else None,
                     "win_change_pct": round(win_change, 3) if win_change is not None else None,
                     "win_value_cr": round((wv[2] + wv[3]) / 1e7, 3),
                     "pending_buy": pb, "pending_sell": ps,
                     "pending_lean": round((pb - ps) / (pb + ps) * 100, 1) if pb is not None and ps is not None and pb + ps > 0 else None,
                     "flag": flag})
    rows.sort(key=lambda r: -abs(r["points"] or 0))
    last = series[-1] if series else {}
    first_win = series[start_at - 1] if start_at > 0 and len(series) >= start_at else (series[0] if series else {})
    win_lean_total = 0.0
    for sym, wt in weights.items():
        wv = win[sym]
        if wv[2] + wv[3] > 0:
            win_lean_total += wt * (wv[2] - wv[3]) / (wv[2] + wv[3])
    fut_move = (fut_last - fut_start) if fut_last is not None and fut_start is not None else None
    totals = {
        "index": idx_last, "prev": prev_idx,
        "index_points": last.get("index_points"), "stock_points": last.get("stock_points"),
        "gap": round(last["index_points"] - last["stock_points"], 2)
        if last.get("index_points") is not None and last.get("stock_points") is not None else None,
        "lean": last.get("lean"), "win_lean": round(win_lean_total * 100, 2), "net_cr": last.get("net_cr"),
        "future": fut_last, "future_lots": round(fut_cum / lot, 1) if fut_last is not None else None,
        "future_win_lots": round(fut_win / lot, 1) if fut_last is not None else None,
        "future_win_move": round(fut_move, 2) if fut_move is not None else None,
        "index_win_points": round(last["index_points"] - first_win["index_points"], 2)
        if last.get("index_points") is not None and first_win.get("index_points") is not None else None,
        "lot_size": lot, "future_name": info.get("future"),
        "covered_weight": round(sum(wt for s, wt in weights.items() if s in last_price) * 100, 1),
    }
    totals["agree"] = agreement(totals, lean_pct)
    return {"rows": rows, "series": series, "totals": totals,
            "flags": [r for r in rows if r["flag"]], "weights_source": info.get("source"), "weights_as_of": info.get("as_of")}


def agreement(t: dict, lean_pct: float) -> str:
    """Plain words on whether the future's buying and the stocks' buying point the same way in the window."""
    fut, stocks = t.get("future_win_lots"), t.get("win_lean")
    if fut is None or stocks is None:
        return ""
    weak = lean_pct / 4
    if abs(stocks) < weak:
        return "Stocks show no clear lean in the window."
    side = "buying" if stocks > 0 else "selling"
    if fut == 0:
        return f"Stocks lean to {side}; the future is flat."
    if (fut > 0) == (stocks > 0):
        return f"Agree: the future and the stocks both lean to {side}."
    return (f"Disagree: the future leans to {'buying' if fut > 0 else 'selling'} but the stocks lean to {side}. "
            "The stocks are what move the index.")


# -- Excel ----------------------------------------------------------------------------------------------------------

def workbook(flow: IndexFlow, name: str, start: str, end: str, app_name: str = "TradeSetu") -> bytes:
    """Every recorded day from ``start`` to ``end`` for one index: minutes, stocks by minute, day summary, seconds
    (up to MAX_SECONDS_DAYS days) and weights."""
    from openpyxl import Workbook
    from openpyxl.cell import WriteOnlyCell
    from openpyxl.styles import Font

    name = (name or "NIFTY").upper()
    if name not in INDEXES:
        raise IndexFlowError("Pick Nifty 50 or Sensex.")
    try:
        d0, d1 = date.fromisoformat(start), date.fromisoformat(end or start)
    except ValueError as exc:
        raise IndexFlowError("Days must be dates like 2026-12-21.") from exc
    if d1 < d0:
        d0, d1 = d1, d0
    days = sorted(d for d in flow.days() if d0.isoformat() <= d <= d1.isoformat())
    if not days:
        raise IndexFlowError("Nothing was recorded on those days.")
    if len(days) > MAX_EXPORT_DAYS:
        raise IndexFlowError(f"Pick at most {MAX_EXPORT_DAYS} recorded days in one file (you picked {len(days)}).")
    wb = Workbook(write_only=True)
    bold = Font(bold=True)

    def sheet(title, head):
        ws = wb.create_sheet(title)
        cells = []
        for text in head:
            cell = WriteOnlyCell(ws, value=text)
            cell.font = bold
            cells.append(cell)
        ws.append(cells)
        return ws

    label = INDEXES[name]["label"]
    about = wb.create_sheet("About")
    for line in [
        [f"{app_name}: {label} stocks flow, {days[0]} to {days[-1]}"],
        ["Points = index previous close × weight × the stock's change since its previous close. The stocks' points add up to the index move; Gap shows what they miss."],
        ["Bought / Sold are ESTIMATES from the broker's stream (about one update a second): new volume at or above the offer counts as bought, at or below the bid as sold, else by the price move."],
        ["Lean % = (bought − sold) ÷ (bought + sold) × 100, by traded value. Stocks lean % = each stock's lean × its weight, added up."],
        ["Pending buy / sell = quantity waiting in the order book (easy to fake with orders that get cancelled)."],
        ["Times are IST. A minute row holds what traded from that minute's start to its end."],
        [f"Seconds sheet: one row a second per index, only when the file has at most {MAX_SECONDS_DAYS} days."],
    ]:
        about.append(line)
    ms = sheet("Minutes", ["Day", "Time", "Index", "Index points vs prev close", "Points from stocks", "Gap",
                           "Future", "Future bought − sold (lots, running)", "Stocks lean % (running)",
                           "Stocks net bought ₹ cr (running)"])
    ss = sheet("Stocks by minute", ["Day", "Time", "Symbol", "Weight %", "Open", "High", "Low", "Close", "Change % vs prev close",
                                    "Points", "Bought qty", "Sold qty", "Bought ₹ cr", "Sold ₹ cr", "Net ₹ cr",
                                    "Pending buy qty", "Pending sell qty"])
    ds = sheet("Day summary", ["Day", "Symbol", "Weight %", "Prev close", "Close", "Change %", "Points",
                               "Bought ₹ cr", "Sold ₹ cr", "Net ₹ cr", "Lean %"])
    fs = sheet("Future by minute", ["Day", "Time", "Contract", "Open", "High", "Low", "Close", "Bought qty", "Sold qty",
                                    "Bought − sold (lots)", "Pending buy qty", "Pending sell qty"])
    ws_w = sheet("Weights", ["Day", "Symbol", "Weight % at prev close", "Prev close", "Source", "Weights read at"])
    sec_rows = []
    for d in days:
        meta, minutes = flow.load_day(d)
        view = summarise(name, meta, minutes, WINDOW_DEFAULT, LEAN_DEFAULT, BAND_DEFAULT)
        info = (meta.get("indexes") or {}).get(name) or {}
        prev = meta.get("prev") or {}
        weights = effective_weights(info.get("stocks") or {}, prev)
        prev_idx = prev.get("#" + name)
        lot = info.get("lot_size") or 1
        for row in view["series"]:
            gap = round(row["index_points"] - row["stock_points"], 2) \
                if row["index_points"] is not None and row["stock_points"] is not None else None
            ms.append([d, row["t"], row["index"], row["index_points"], row["stock_points"], gap, row["future"],
                       round(row["future_delta"] / lot, 1) if row["future"] is not None else None, row["lean"], row["net_cr"]])
        for m in minutes:
            for sym in sorted(m.get("s") or {}):
                if sym not in weights:
                    continue
                r = m["s"][sym]
                pc = prev.get(sym)
                ch = (r[CL] / pc - 1) * 100 if pc else None
                ss.append([d, m["t"], sym, round(weights[sym] * 100, 3), r[OP], r[HI], r[LO], r[CL],
                           round(ch, 3) if ch is not None else None,
                           round(prev_idx * weights[sym] * ch / 100, 2) if ch is not None and prev_idx else None,
                           round(r[BQ]), round(r[SQ]), round(r[BV] / 1e7, 4), round(r[SV] / 1e7, 4),
                           round((r[BV] - r[SV]) / 1e7, 4), r[PB], r[PS]])
            frow = (m.get("f") or {}).get(name)
            if frow:
                fs.append([d, m["t"], info.get("future"), frow[OP], frow[HI], frow[LO], frow[CL], round(frow[BQ]), round(frow[SQ]),
                           round((frow[BQ] - frow[SQ]) / lot, 2), frow[PB], frow[PS]])
        for r in sorted(view["rows"], key=lambda x: -x["weight"]):
            ds.append([d, r["symbol"], r["weight"], r["prev"], r["price"], r["change_pct"], r["points"],
                       r["bought_cr"], r["sold_cr"], r["net_cr"], r["lean"]])
            ws_w.append([d, r["symbol"], r["weight"], r["prev"], info.get("source"), info.get("as_of")])
        if len(days) <= MAX_SECONDS_DAYS:
            sec_rows += [[d, *row] for row in flow.load_seconds(d) if len(row) > 1 and row[1] == name]
    if len(days) <= MAX_SECONDS_DAYS:
        sc = sheet("Seconds", ["Day", "Time", "Index", "Index price", "Future price", "Future bought − sold qty (running)",
                               "Points from stocks", "Stocks lean %", "Stocks net bought ₹ cr"])
        for row in sec_rows:
            sc.append([row[0], row[1], row[2], *[_num(x) for x in row[3:]]])
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _num(text):
    if text in ("", None):
        return None
    try:
        return float(text)
    except ValueError:
        return text


__all__ = ["IndexFlow", "IndexFlowError", "Weights", "INDEXES", "summarise", "workbook", "effective_weights",
           "parse_nse_rows", "weights_from_rows"]
