"""Order flow (estimate): footprint candles, buy/sell imbalances and buyers/sellers zones for futures.

A footprint candle shows, for each price inside the candle, how much was bought and how much was sold there. The
exchange knows which side started each trade; Kite does not pass that on. Kite's stream sends about one update a
second per instrument (last price, the day's total volume, the best 5 bids and offers), not each trade. So the desk
**estimates** the split and every screen says so:

- Each update, the volume added since the last update is put at the last traded price.
- It counts as **Buy** when that price is at or above the offer seen just before (a buyer paid the offer), and as
  **Sell** at or below the bid. In between, the side nearer the price wins. With no bid and offer, the price move
  decides (up = Buy, down = Sell, unchanged = the last move), and with no move at all it is split half and half.
- A second method, "price move only", is recorded alongside and can be picked under Advanced.

When a second holds several trades at different prices, all of its volume lands on the last price, so 1-minute
footprints on fast moves are less exact than 5-minute ones.

There is no history: Kite has no past footprints. The desk records while it runs (and Kite is logged in through
Kite Connect, which is what opens the stream), for the index futures in its list (NIFTY and BANKNIFTY at first;
opening another one adds it). Each day is kept in ``<desk home>/orderflow/<day>/<name>.json`` for ``KEEP_DAYS``.

"Continuous" futures: the near month until ``roll_days`` days before its expiry, then the next month. The roll
happens at a day boundary (each recorded day belongs to one contract), so a chart never mixes two contracts.
"""

from __future__ import annotations

import contextlib
import json
import logging
import shutil
import threading
import time as clock
from datetime import date, datetime, time
from pathlib import Path

from . import market
from .kite import KiteError

logger = logging.getLogger(__name__)

TIMEFRAMES = (1, 3, 5, 15)                    # candle minutes
NAMES_DEFAULT = ["NIFTY", "BANKNIFTY"]
MAX_NAMES = 6                                 # instruments recorded at once
ROLL_DAYS_DEFAULT, ROLL_DAYS_MAX = 3, 10
KEEP_DAYS = 10
PAUSE_SECONDS = 10                            # no update for this long during the session counts as a pause
WATCH_FROM, WATCH_UNTIL = time(9, 0), time(15, 35)
NICE_STEPS = (0.05, 0.1, 0.2, 0.25, 0.5, 1, 2, 2.5, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000)
OPEN_MINUTE = market.OPEN.hour * 60 + market.OPEN.minute
CLOSE_MINUTE = market.CLOSE.hour * 60 + market.CLOSE.minute


class OrderFlowError(ValueError):
    pass


# -- the split ------------------------------------------------------------------------------------------------------

def split_quote(price: float, bid: float | None, ask: float | None) -> float | None:
    """The Buy share (0..1) of a trade at ``price`` against a bid and offer; None when they cannot tell."""
    if ask and ask > 0 and price >= ask:
        return 1.0
    if bid and bid > 0 and price <= bid:
        return 0.0
    if bid and ask and bid > 0 and ask > bid:
        mid = (bid + ask) / 2
        if price > mid:
            return 1.0
        if price < mid:
            return 0.0
    return None


def split_move(move: int) -> float:
    """The Buy share by the last price move: up = Buy, down = Sell, none yet = half each."""
    return 1.0 if move > 0 else 0.0 if move < 0 else 0.5


def minute_of(moment: datetime) -> int:
    return moment.hour * 60 + moment.minute


def hhmm(minute: int) -> str:
    return f"{minute // 60:02d}:{minute % 60:02d}"


def nice_step(raw: float, tick: float) -> float:
    """The smallest round row size at least ``raw`` and at least one tick (a multiple of the tick)."""
    for step in NICE_STEPS:
        if step >= raw and step >= tick - 1e-9 and abs(step / tick - round(step / tick)) < 1e-6:
            return step
    return NICE_STEPS[-1]


# -- turning recorded minutes into footprint candles ----------------------------------------------------------------

def candles_from(minutes: dict, tf: int) -> list[dict]:
    """Recorded minutes ({"HH:MM": {o,h,l,c,rows}}) grouped into ``tf``-minute candles counted from 09:15. Rows
    stay at exact prices (paise keys) here."""
    out: dict[int, dict] = {}
    for stamp in sorted(minutes):
        m = minutes[stamp]
        hh, mm = stamp.split(":")
        start = OPEN_MINUTE + max(0, (int(hh) * 60 + int(mm) - OPEN_MINUTE) // tf) * tf
        c = out.get(start)
        if c is None:
            c = out[start] = {"t": hhmm(start), "o": m["o"], "h": m["h"], "l": m["l"], "c": m["c"], "rows": {}}
        else:
            c["h"], c["l"], c["c"] = max(c["h"], m["h"]), min(c["l"], m["l"]), m["c"]
        for price, vals in m["rows"].items():
            row = c["rows"].setdefault(int(price), [0.0, 0.0, 0.0, 0.0])
            for i in range(4):
                row[i] += vals[i]
    return [out[k] for k in sorted(out)]


def footprint(candles: list[dict], step: float, divisor: float, method: str, ratio: float, min_size: float | None,
              stack: int, zone_end: str) -> dict:
    """Rows of ``step`` points per candle with Sell/Buy, the strong rows, the most traded price, delta, running
    delta, buyers/sellers zones and the day's volume at each price.

    A row is strong buying when its Buy is at least ``ratio`` times the Sell one row lower (the diagonal, as order
    flow tools compare: buyers lifting the offer against sellers hitting the bid just under it), and at least
    ``min_size``. Strong selling: Sell at least ``ratio`` times the Buy one row higher. ``stack`` strong rows next to
    each other make a zone, which lasts until a later candle trades through it (``zone_end`` "touch") or closes
    through it ("close")."""
    bi, si = (0, 1) if method != "move" else (2, 3)
    unit = round(step * 100)                   # rows in paise
    built = []
    for c in candles:
        rows: dict[int, list[float]] = {}
        for price, vals in c["rows"].items():
            at = (price // unit) * unit
            row = rows.setdefault(at, [0.0, 0.0])
            row[0] += vals[si] / divisor
            row[1] += vals[bi] / divisor
        built.append((c, rows))
    sizes = sorted(s + b for _, rows in built for s, b in rows.values() if s + b > 0)
    if min_size is None:
        min_size = max(1.0, round(sizes[len(sizes) // 2] * 0.5)) if sizes else 1.0
    out_candles, all_flags, profile, cum = [], [], {}, 0.0
    for c, rows in built:
        flags = {}
        for at, (sell, buy) in rows.items():
            below, above = rows.get(at - unit), rows.get(at + unit)
            f = 0
            if below is not None and buy >= min_size and buy >= ratio * below[0]:
                f |= 1
            if above is not None and sell >= min_size and sell >= ratio * above[1]:
                f |= 2
            flags[at] = f
            p = profile.setdefault(at, [0.0, 0.0])
            p[0] += sell
            p[1] += buy
        volume = sum(s + b for s, b in rows.values())
        delta = sum(b - s for s, b in rows.values())
        cum += delta
        all_flags.append(flags)
        poc = max(rows, key=lambda k: (rows[k][0] + rows[k][1], -k)) if rows else None
        out_candles.append({
            "t": c["t"], "o": c["o"], "h": c["h"], "l": c["l"], "c": c["c"],
            "rows": [[at / 100, round(rows[at][0], 1), round(rows[at][1], 1), flags[at]] for at in sorted(rows, reverse=True)],
            "volume": round(volume, 1), "delta": round(delta, 1), "cum": round(cum, 1),
            "poc": poc / 100 if poc is not None else None,
        })
    zones = []
    for i, (_c, rows) in enumerate(built):
        for bit, kind in ((1, "buyers"), (2, "sellers")):
            run: list[int] = []
            for at in sorted(rows) + [None]:
                hit = at is not None and all_flags[i][at] & bit
                if hit and (not run or at == run[-1] + unit):
                    run.append(at)
                    continue
                if len(run) >= stack:
                    lo, hi = run[0] / 100, (run[-1] + unit) / 100
                    end = None
                    for j in range(i + 1, len(out_candles)):
                        q = out_candles[j]
                        if kind == "buyers" and (q["c"] < lo if zone_end == "close" else q["l"] < lo):
                            end = j
                            break
                        if kind == "sellers" and (q["c"] > hi if zone_end == "close" else q["h"] > hi):
                            end = j
                            break
                    zones.append({"kind": kind, "lo": lo, "hi": hi, "start": i, "end": end,
                                  "since": out_candles[i]["t"], "ended": out_candles[end]["t"] if end is not None else None})
                run = [at] if hit else []
    return {"candles": out_candles, "zones": zones, "min_size": min_size,
            "profile": [[at / 100, round(v[0], 1), round(v[1], 1)] for at, v in sorted(profile.items(), reverse=True)]}


# -- the recorder ---------------------------------------------------------------------------------------------------

class OrderFlow:
    """Records the futures in its list from Kite's stream and builds footprints from what it recorded."""

    def __init__(self, stream, derivatives, folder: Path, now=market.now_ist, wall=clock.time):
        self.stream, self.derivatives = stream, derivatives
        self.folder = Path(folder)
        self._now, self._wall = now, wall
        self._lock = threading.RLock()
        self.prefs = {"names": list(NAMES_DEFAULT), "roll_days": ROLL_DAYS_DEFAULT}
        with contextlib.suppress(OSError, ValueError):
            stored = json.loads((self.folder / "orderflow.json").read_text(encoding="utf-8"))
            if isinstance(stored, dict):
                names = [str(n).upper() for n in stored.get("names", []) if str(n).strip()][:MAX_NAMES]
                self.prefs["names"] = names or list(NAMES_DEFAULT)
                self.prefs["roll_days"] = max(0, min(ROLL_DAYS_MAX, int(stored.get("roll_days", ROLL_DAYS_DEFAULT))))
        self._books: dict[tuple[str, str], dict] = {}        # (day, name) -> the day's recording
        self._last: dict[tuple[str, str], dict] = {}         # (day, name) -> the previous update (not saved)
        self._dirty: set[tuple[str, str]] = set()
        self._recording: dict[str, tuple[str, dict]] = {}    # stream key -> (name, contract)
        self._listener = None
        self._why = ""
        self._pruned = ""
        if stream is not None:
            stream.on_tick(self.on_tick)

    # -- prefs ----------------------------------------------------------------------------------------------------
    def _save_prefs(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "orderflow.json").write_text(json.dumps(self.prefs, indent=1), encoding="utf-8")

    def set_roll_days(self, days: int) -> None:
        with self._lock:
            self.prefs["roll_days"] = max(0, min(ROLL_DAYS_MAX, int(days)))
            self._save_prefs()

    def watch(self, name: str) -> None:
        """Add ``name`` to the recorded list (newest first; the oldest drops off past ``MAX_NAMES``)."""
        name = name.strip().upper()
        with self._lock:
            if name in self.prefs["names"]:
                return
            self.prefs["names"] = [name, *self.prefs["names"]][:MAX_NAMES]
            self._save_prefs()
        with contextlib.suppress(Exception):
            self._listen()

    def unwatch(self, name: str) -> None:
        name = name.strip().upper()
        with self._lock:
            self.prefs["names"] = [n for n in self.prefs["names"] if n != name]
            self._save_prefs()
        with contextlib.suppress(Exception):
            self._listen()

    # -- contracts ------------------------------------------------------------------------------------------------
    def contract(self, name: str, day: date) -> dict:
        """The future recorded for ``name`` on ``day``: the near month until ``roll_days`` days before its expiry."""
        futures = sorted((c for c in self.derivatives.chain(name) if c.get("type") == "FUT"), key=lambda c: c["expiry"])
        futures = [c for c in futures if c["expiry"] >= day.isoformat()]
        if not futures:
            raise OrderFlowError(f"{name} has no live futures in Kite's list.")
        roll = self.prefs["roll_days"]
        for c in futures:
            left = (date.fromisoformat(c["expiry"]) - day).days
            if left > roll or (roll == 0 and left >= 0):
                return c
        return futures[-1]

    # -- the stream -----------------------------------------------------------------------------------------------
    def tick(self) -> None:
        """The desk's 20-second clock: follow the right contracts during the session, save, drop old days."""
        now = self._now()
        if market.is_trading_day(now) and WATCH_FROM <= now.time() <= WATCH_UNTIL:
            self._listen()
        elif self._listener is not None:
            with contextlib.suppress(Exception):
                self._listener.close()
            self._listener = None
        self.save()
        if self._pruned != now.strftime("%Y-%m-%d"):
            self._pruned = now.strftime("%Y-%m-%d")
            self.prune(now.date())

    def put_away(self) -> None:
        """Switched off: follow nothing, and write what was recorded."""
        with self._lock:
            self._recording = {}
        self.save()

    def _listen(self) -> None:
        if self.stream is None:
            return
        day = self._now().date()
        wanted: dict[str, tuple[str, dict]] = {}
        problems = []
        for name in list(self.prefs["names"]):
            try:
                c = self.contract(name, day)
            except (KiteError, OrderFlowError) as exc:
                problems.append(str(exc))
                continue
            wanted[f"{c['exchange']}:{c['tradingsymbol']}".upper()] = (name, c)
        with self._lock:
            self._recording = wanted
            self._why = " ".join(problems)
        if self._listener is None:
            self._listener = self.stream.listen(sorted(wanted))
        else:
            self._listener.set_keys(sorted(wanted))

    def on_tick(self, key: str, tick: dict) -> None:
        entry = self._recording.get(key)
        if entry is not None:
            self.record(entry[0], entry[1], tick, self._now())

    def record(self, name: str, contract: dict, tick: dict, at: datetime) -> None:
        """One stream update: the volume added since the last update goes to the last price as Buy or Sell."""
        volume, price = tick.get("volume"), tick.get("ltp")
        if volume is None or not price or price <= 0:
            return
        minute = minute_of(at)
        if minute > CLOSE_MINUTE or not market.is_trading_day(at):
            return
        minute = max(minute, OPEN_MINUTE)
        day = at.strftime("%Y-%m-%d")
        key = (day, name)
        bid, ask = tick.get("bid"), tick.get("ask")
        with self._lock:
            book = self._book(day, name, create=True, contract=contract)
            if book["contract"] != f"{contract['exchange']}:{contract['tradingsymbol']}".upper():
                return                                         # the day belongs to the contract it started with
            last = self._last.get(key)
            stamp = at.timestamp()
            self._last[key] = {"volume": volume, "price": price, "bid": bid, "ask": ask, "at": stamp,
                               "move": (1 if last and price > last["price"] else -1 if last and price < last["price"]
                                        else (last or {}).get("move", 0))}
            book["updates"] += 1
            book["last"] = at.strftime("%H:%M:%S")
            book["price"] = price
            book["started"] = book["started"] or at.strftime("%H:%M:%S")
            if last is not None and stamp - last["at"] > PAUSE_SECONDS and minute_of(at) > OPEN_MINUTE:
                book["pauses"] += 1
                book["paused_seconds"] += round(stamp - last["at"])
            if last is None:
                return                                         # the first update only sets the starting volume
            added = volume - last["volume"]
            if added <= 0:
                return
            by_quote = split_quote(price, last.get("bid"), last.get("ask"))
            if by_quote is None:
                by_quote = split_quote(price, bid, ask)
            move = self._last[key]["move"]
            by_move = split_move(move)
            if by_quote is None:
                by_quote = by_move
            m = book["minutes"].get(hhmm(minute))
            if m is None:
                m = book["minutes"][hhmm(minute)] = {"o": price, "h": price, "l": price, "c": price, "rows": {}}
            m["h"], m["l"], m["c"] = max(m["h"], price), min(m["l"], price), price
            row = m["rows"].setdefault(str(round(price * 100)), [0, 0, 0, 0])
            row[0] += added * by_quote
            row[1] += added * (1 - by_quote)
            row[2] += added * by_move
            row[3] += added * (1 - by_move)
            self._dirty.add(key)

    # -- storage --------------------------------------------------------------------------------------------------
    def _path(self, day: str, name: str) -> Path:
        return self.folder / day / f"{name}.json"

    def _book(self, day: str, name: str, create: bool = False, contract: dict | None = None) -> dict | None:
        key = (day, name)
        book = self._books.get(key)
        if book is None:
            with contextlib.suppress(OSError, ValueError):
                book = json.loads(self._path(day, name).read_text(encoding="utf-8"))
            if book is None and create and contract is not None:
                book = {"name": name, "day": day, "contract": f"{contract['exchange']}:{contract['tradingsymbol']}".upper(),
                        "expiry": contract.get("expiry"), "lot_size": int(contract.get("lot_size") or 1),
                        "tick_size": float(contract.get("tick_size") or 0.05), "started": None, "last": None,
                        "price": None, "updates": 0, "pauses": 0, "paused_seconds": 0, "minutes": {}}
            if book is not None:
                self._books[key] = book
        return book

    def save(self) -> None:
        with self._lock:
            dirty, self._dirty = self._dirty, set()
            texts = {key: json.dumps(self._books[key], separators=(",", ":")) for key in dirty if key in self._books}
            today = self._now().strftime("%Y-%m-%d")
            for key in [k for k in self._books if k[0] != today and k not in dirty]:
                self._books.pop(key, None)                     # past days are read back from disk when asked
        for (day, name), text in texts.items():
            path = self._path(day, name)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(path)

    def prune(self, today: date) -> None:
        if not self.folder.exists():
            return
        days = sorted(p for p in self.folder.iterdir() if p.is_dir() and len(p.name) == 10)
        for old in days[:-KEEP_DAYS] if len(days) > KEEP_DAYS else []:
            if old.name < today.isoformat():
                shutil.rmtree(old, ignore_errors=True)

    def days(self, name: str) -> list[str]:
        if not self.folder.exists():
            return []
        return sorted((p.name for p in self.folder.iterdir() if (p / f"{name}.json").exists()), reverse=True)

    # -- the view -------------------------------------------------------------------------------------------------
    def status(self) -> dict:
        stream = self.stream.status() if self.stream is not None else {"state": "off", "reason": "No live stream."}
        return {"names": list(self.prefs["names"]), "roll_days": self.prefs["roll_days"],
                "recording": sorted({n for n, _ in self._recording.values()}), "problem": self._why,
                "stream": stream}

    def build(self, name: str = "NIFTY", tf: int = 5, step: float = 0, ratio: float = 3.0, stack: int = 3,
              min_size: float = 0, zone_end: str = "touch", method: str = "quote", unit: str = "lots",
              day: str | None = None) -> dict:
        name = (name or "").strip().upper()
        if not name:
            raise OrderFlowError("Pick an index or a stock future.")
        if int(tf) not in TIMEFRAMES:
            raise OrderFlowError("Each candle must be 1, 3, 5 or 15 minutes.")
        tf = int(tf)
        ratio = max(1.5, min(10.0, float(ratio)))
        stack = max(2, min(10, int(stack)))
        zone_end = "close" if zone_end == "close" else "touch"
        method = "move" if method == "move" else "quote"
        unit = "quantity" if unit == "quantity" else "lots"
        now = self._now()
        from .oimap import session_day

        today = session_day(now)
        picked = today
        if day:
            try:
                picked = date.fromisoformat(day)
            except ValueError as exc:
                raise OrderFlowError("Day must be a date like 2026-12-01.") from exc
        live = picked == now.date() and market.is_trading_day(now) and market.OPEN <= now.time() <= market.CLOSE
        if picked == now.date() and name not in self.prefs["names"]:
            self.watch(name)
        with self._lock:
            book = self._book(picked.isoformat(), name)
            book = json.loads(json.dumps(book)) if book is not None else None
        contract = None
        if book is None:
            with contextlib.suppress(KiteError, OrderFlowError, Exception):
                c = self.contract(name, now.date())
                contract = {"contract": f"{c['exchange']}:{c['tradingsymbol']}".upper(), "expiry": c.get("expiry"),
                            "lot_size": int(c.get("lot_size") or 1), "tick_size": float(c.get("tick_size") or 0.05)}
        info = book or contract or {}
        lot = int(info.get("lot_size") or 1)
        tick = float(info.get("tick_size") or 0.05)
        candles = candles_from(book["minutes"], tf) if book else []
        auto_step = not step or float(step) <= 0
        if auto_step:
            ranges = sorted(c["h"] - c["l"] for c in candles if c["h"] > c["l"])
            typical = ranges[len(ranges) // 2] if ranges else 0
            step = nice_step(typical / 6 if typical else tick * 20, tick)
        else:
            step = max(tick, round(float(step) / tick) * tick)
        divisor = lot if unit == "lots" else 1
        fp = footprint(candles, float(step), divisor, method, ratio, (float(min_size) or None) if min_size else None,
                       stack, zone_end)
        stream = self.stream.status() if self.stream is not None else {"state": "off", "reason": ""}
        notes = []
        if not candles:
            if picked == now.date() or picked == today:
                if stream.get("state") != "live":
                    notes.append(stream.get("reason") or "Kite's live stream is not running.")
                notes.append("Nothing recorded yet for this day. Recording starts when the stream is live during "
                             "market hours (09:15 to 15:30); there is no history before that.")
            else:
                notes.append("Nothing was recorded on that day.")
        if self._why:
            notes.append(self._why)
        return {
            "name": name, "day": picked.isoformat(), "live": live, "tf": tf, "step": step, "auto_step": auto_step,
            "unit": unit, "method": method, "ratio": ratio, "stack": stack, "zone_end": zone_end,
            "min_size": fp["min_size"], "auto_min": not min_size, "lot_size": lot, "tick_size": tick,
            "contract": info.get("contract"), "expiry": info.get("expiry"), "price": (book or {}).get("price"),
            "started": (book or {}).get("started"), "last": (book or {}).get("last"),
            "updates": (book or {}).get("updates", 0), "pauses": (book or {}).get("pauses", 0),
            "paused_seconds": (book or {}).get("paused_seconds", 0), "recording": name in self.prefs["names"],
            "roll_days": self.prefs["roll_days"], "stream": stream, "days": self.days(name),
            "candles": fp["candles"], "zones": fp["zones"], "profile": fp["profile"], "notes": notes,
            "at": now.strftime("%Y-%m-%d %H:%M:%S"),
        }


__all__ = ["OrderFlow", "OrderFlowError", "candles_from", "footprint", "split_quote", "split_move", "nice_step",
           "TIMEFRAMES"]
