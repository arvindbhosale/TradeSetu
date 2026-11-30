"""Option OI map: open interest of every strike of one expiry, through the day (or over the last few days).

India has no public liquidation levels (no automatic liquidation price, no account leverage), so this shows the
next best thing a trader can see: where option writers have built positions. A strike with the most calls open is
often a ceiling (call sellers defend it), the one with the most puts a floor.

Data, best first:

- **Kite candles with open interest** (``oi=1`` on Kite's historical API, the paid historical add-on). One request
  per contract: ATM ± 10 strikes is 42 requests, about 15 seconds at Kite's 3 a second, then only the new candles.
- **Recorded snapshots** (``chainhistory.Recorder``, Settings → option chain recorder) when Kite has no candles.
- The newest column (``live``) is one quote call for every contract, refreshed at most every ``LIVE_SECONDS``.

Strikes are picked around the price now (or the day's last price for a past day). Open interest is in shares
(contracts × lot size), as Kite gives it.
"""

from __future__ import annotations

import threading
import time as clock
from collections import OrderedDict
from datetime import date, datetime, timedelta

from . import market
from .kite import KiteError

STEPS = {"5m": 5, "15m": 15, "30m": 30, "1d": 375}
WIDTH_DEFAULT, WIDTH_MAX = 10, 25
DAYS_DEFAULT, DAYS_MAX = 10, 30           # columns when each column is a day
LIVE_SECONDS = 20
CACHE_ENTRIES = 4000


def spot_instrument(name: str, exchange: str = "NFO") -> str:
    from .options import SPOT
    return SPOT.get(name) or f"{'BSE' if exchange == 'BFO' else 'NSE'}:{name}"


def session_day(now: datetime) -> date:
    """Today once the market has opened on a trading day, else the last trading day before."""
    day = now.date()
    if market.is_trading_day(now) and now.time() >= market.OPEN:
        return day
    for _ in range(15):
        day -= timedelta(days=1)
        if market.is_trading_day(datetime.combine(day, market.OPEN)):
            return day
    return day


def bucket_stamp(moment: datetime, minutes: int) -> str:
    """The start of the ``minutes``-long candle (counted from 09:15) that ``moment`` falls in."""
    start = market.OPEN.hour * 60 + market.OPEN.minute
    at = moment.hour * 60 + moment.minute
    bucket = start + max(0, (at - start) // minutes) * minutes
    return f"{moment:%Y-%m-%d} {bucket // 60:02d}:{bucket % 60:02d}"


def _stamp(row: dict) -> str:
    text = str(row.get("date") or "")
    return text[:16].replace("T", " ")        # "YYYY-MM-DD HH:MM" (Kite's IST timestamps)


def levels(strikes: list[float], ce: list[list], pe: list[list]) -> list[dict]:
    """For each column: the strike with the most calls open and the one with the most puts (None when empty)."""
    out = []
    columns = len(ce[0]) if ce else 0
    for i in range(columns):
        best_c = max(((ce[j][i], strikes[j]) for j in range(len(strikes)) if ce[j][i] is not None), default=None)
        best_p = max(((pe[j][i], strikes[j]) for j in range(len(strikes)) if pe[j][i] is not None), default=None)
        out.append({"calls": best_c[1] if best_c and best_c[0] > 0 else None,
                    "puts": best_p[1] if best_p and best_p[0] > 0 else None})
    return out


def summary(strikes: list[float], ce: list[list], pe: list[list], marks: list[dict]) -> dict:
    """Resistance (most calls) and support (most puts) in the last column, their change since the first column,
    calls and puts in total and where support and resistance stood in the first column."""
    if not strikes or not marks:
        return {}

    def last(series):
        return next((v for v in reversed(series) if v is not None), None)

    def first(series):
        return next((v for v in series if v is not None), None)

    filled = [i for i, m in enumerate(marks) if m["calls"] is not None or m["puts"] is not None]
    if not filled:
        return {}
    end, begin = marks[filled[-1]], marks[filled[0]]
    out: dict = {"resistance": end["calls"], "support": end["puts"],
                 "resistance_first": begin["calls"], "support_first": begin["puts"]}
    for key, side, table in (("resistance", "calls", ce), ("support", "puts", pe)):
        strike = end[side]
        if strike is not None:
            row = table[strikes.index(strike)]
            now, was = last(row), first(row)
            out[key + "_oi"] = now
            out[key + "_change"] = None if now is None or was is None else now - was
    totals = {}
    for side, table in (("calls", ce), ("puts", pe)):
        now = sum(v for v in (last(r) for r in table) if v is not None)
        was = sum(v for v in (first(r) for r in table) if v is not None)
        totals[side] = now
        totals[side + "_change"] = now - was
    out.update(totals)
    out["puts_per_call"] = round(totals["puts"] / totals["calls"], 2) if totals["calls"] else None
    return out


class OIMap:
    def __init__(self, kite, derivatives, history=None, now=None, clock_now=None):
        self.kite, self.derivatives, self.history = kite, derivatives, history
        self._now = now or market.now_ist
        self._clock = clock_now or clock.time
        self._lock = threading.Lock()
        self._cache: OrderedDict = OrderedDict()     # (instrument, step, first day, last day) -> (filled until, rows)
        self._live: dict = {}                        # frozenset(instruments) -> (at, quotes)

    # -- Kite ---------------------------------------------------------------------------------------------------------

    def _candles(self, instrument: str, step: str, start: date, end: date, live: bool) -> list[dict]:
        """Candles with open interest, kept: a past period for good; today's until a new candle has closed."""
        now = self._now()
        key = (instrument, step, start, end)
        if live:
            minutes = STEPS[step]
            since_open = (now.hour * 60 + now.minute) - (market.OPEN.hour * 60 + market.OPEN.minute)
            done = max(0, since_open // minutes)       # candles closed so far
        else:
            done = -1
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None and cached[0] == done:
                self._cache.move_to_end(key)
                return cached[1]
        begin = datetime.combine(start, market.OPEN)
        finish = datetime.combine(end, market.CLOSE)
        rows = self.kite.candles(instrument, step, begin, finish, oi=True) or []
        with self._lock:
            self._cache[key] = (done, rows)
            while len(self._cache) > CACHE_ENTRIES:
                self._cache.popitem(last=False)
        return rows

    def _quotes(self, instruments: list[str]) -> dict:
        key = frozenset(instruments)
        with self._lock:
            cached = self._live.get(key)
            if cached and self._clock() - cached[0] < LIVE_SECONDS:
                return cached[1]
        quotes = self.kite.quotes(instruments)
        with self._lock:
            self._live = {key: (self._clock(), quotes)}
        return quotes

    # -- the map ------------------------------------------------------------------------------------------------------

    def contracts(self, name: str) -> list[dict]:
        rows = [c for c in self.derivatives.chain(name) if c.get("type") in ("CE", "PE") and c.get("strike")]
        if not rows:
            raise KiteError(f"{name} has no options in Kite's list.")
        return rows

    def build(self, name: str, expiry: str | None = None, step: str = "15m", width: int = WIDTH_DEFAULT,
              days: int = DAYS_DEFAULT, day: str | None = None) -> dict:
        name = (name or "").strip().upper()
        if step not in STEPS:
            raise ValueError("Each column must be 5m, 15m, 30m or 1d.")
        width = max(2, min(int(width), WIDTH_MAX))
        days = max(2, min(int(days), DAYS_MAX))
        if not self.kite.connected:
            raise KiteError("Connect Kite on the Trade tab: open interest comes from Kite.")
        contracts = self.contracts(name)
        expiries = sorted({c["expiry"] for c in contracts})
        expiry = expiry if expiry in expiries else expiries[0]
        mine = [c for c in contracts if c["expiry"] == expiry]
        lot = mine[0].get("lot_size") or 1
        exchange = mine[0].get("exchange") or "NFO"
        now = self._now()
        today = now.date()
        last_day = session_day(now)
        if day:
            picked = date.fromisoformat(day)
            if picked > last_day:
                raise ValueError("That day has not traded yet.")
            last_day = picked
        live = last_day == today and market.is_trading_day(now) and market.OPEN <= now.time() <= market.CLOSE
        first_day = last_day
        if step == "1d":
            first_day = last_day - timedelta(days=int(days * 1.6) + 6)
        spot_name = spot_instrument(name, exchange)

        spot_rows = []
        notes = []
        try:
            spot_rows = self._candles(spot_name, step, first_day, last_day, live)
        except Exception as exc:  # noqa: BLE001 - the map still shows without the price line
            notes.append(f"No price candles for {spot_name}: {exc}")
        spot_now = None
        if live:
            try:
                spot_now = self.kite.ltp([spot_name]).get(spot_name)
            except Exception:  # noqa: BLE001
                spot_now = None
        if spot_now is None and spot_rows:
            spot_now = float(spot_rows[-1]["close"])
        if spot_now is None:
            raise KiteError(f"Kite gave no price for {spot_name}.")

        strikes_all = sorted({float(c["strike"]) for c in mine})
        near = sorted(sorted(strikes_all, key=lambda k: abs(k - spot_now))[: 2 * width + 1])
        by_key = {(float(c["strike"]), c["type"]): c for c in mine}
        source = "Kite candles"
        series: dict[tuple, dict[str, float]] = {}
        failed = None
        for strike in near:
            for kind in ("CE", "PE"):
                c = by_key.get((strike, kind))
                if c is None:
                    continue
                inst = f"{c['exchange']}:{c['tradingsymbol']}"
                try:
                    rows = self._candles(inst, step, first_day, last_day, live)
                except Exception as exc:  # noqa: BLE001 - one failure means Kite cannot serve candles: use snapshots
                    failed = str(exc)
                    break
                series[(strike, kind)] = {_stamp(r): float(r["oi"]) for r in rows if r.get("oi") is not None}
            if failed:
                break
        if failed:
            series, source = self._from_snapshots(name, expiry, near, last_day, step), "recorded snapshots"
            if not series:
                raise KiteError("Kite gave no option candles (" + failed + "). Its historical data add-on is needed, "
                                "or switch on the option chain recorder in Settings for this underlying; the map then "
                                "fills from the recorder's snapshots.")
            notes.append("Kite gave no option candles, so this uses the option chain recorder's snapshots.")

        stamps = sorted({s for values in series.values() for s in values})
        if step == "1d":
            stamps = stamps[-days:]
        spot_by = {_stamp(r): float(r["close"]) for r in spot_rows}

        live_column = None
        if live:
            insts = {f"{by_key[k]['exchange']}:{by_key[k]['tradingsymbol']}": k for k in by_key if k[0] in near}
            try:
                quotes = self._quotes(sorted(insts))
            except Exception as exc:  # noqa: BLE001
                quotes = {}
                notes.append(f"Live open interest not read: {exc}")
            if quotes:
                stamp = now.strftime("%Y-%m-%d %H:%M") if step == "1d" else bucket_stamp(now, STEPS[step])
                for inst, k in insts.items():
                    q = quotes.get(inst) or {}
                    if q.get("oi") is not None:
                        series.setdefault(k, {})[stamp] = float(q["oi"])
                if step == "1d":
                    stamps = [s for s in stamps if s[:10] != stamp[:10]][-(days - 1):] + [stamp]
                elif stamp not in stamps:
                    stamps.append(stamp)
                spot_by[stamp] = float(spot_now)
                live_column = stamp

        strikes = list(reversed(near))          # highest strike first, as the map draws it
        ce = [[series.get((k, "CE"), {}).get(s) for s in stamps] for k in strikes]
        pe = [[series.get((k, "PE"), {}).get(s) for s in stamps] for k in strikes]
        spot_line = [spot_by.get(s) for s in stamps]
        if step == "1d":
            by_day = {s[:10]: v for s, v in spot_by.items()}
            spot_line = [by_day.get(s[:10]) for s in stamps]
        marks = levels(strikes, ce, pe)
        return {"name": name, "exchange": exchange, "expiry": expiry, "expiries": expiries, "lot_size": lot,
                "step": step, "day": last_day.isoformat(), "live": live, "live_column": live_column,
                "source": source, "notes": notes, "spot": spot_now, "spot_name": spot_name,
                "times": stamps, "strikes": strikes, "ce": ce, "pe": pe, "spot_line": spot_line, "levels": marks,
                "summary": summary(strikes, ce, pe, marks), "at": now.strftime("%Y-%m-%d %H:%M:%S")}

    def _from_snapshots(self, name: str, expiry: str, strikes: list[float], day: date, step: str) -> dict:
        """Open interest from the option chain recorder's snapshots, one value per column (the last in it)."""
        if self.history is None or step == "1d":
            return {}
        try:
            rows = self.history.oi_snapshots(name, day, expiry)
        except Exception:  # noqa: BLE001 - no recorder file yet
            return {}
        minutes = STEPS[step]
        wanted = {round(k * 100) for k in strikes}
        out: dict = {}
        for ts, strike_paise, kind, oi in rows:
            if strike_paise not in wanted:
                continue
            stamp = bucket_stamp(datetime.strptime(str(ts), "%Y%m%d%H%M"), minutes)
            out.setdefault((strike_paise / 100, kind), {})[stamp] = float(oi)
        return out
