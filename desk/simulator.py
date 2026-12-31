"""Option simulator: an index option chain at any past minute, positions built from it, and their payoff.

Pick an index, a day and a time; the chain shows each strike's price at that minute. Buy or sell from the chain,
step the clock (a minute to a day at a time) and watch the positions' prices, P&L and payoff move, close some lots,
add legs at later times and in other expiries (calendars, diagonals). Nothing here places an order.

Prices, best first, and each one says where it came from:

- **Real (1-minute history)**: index option candles downloaded once into ``sim_history.db`` (``SimHistory``) from the
  free NIFTY / SENSEX 1-minute set on GitHub (rolling ATM ± 10 strikes of the nearest weekly expiry; NIFTY from
  Nov 2021, SENSEX from Jan 2024). Each price is the close of the minute that ended at the chosen time (09:15 shows
  the first trade), so nothing from after that minute leaks in.
- **Real (Kite)**: minute candles of contracts Kite still lists (live and recent expiries), for the legs held and
  a few strikes around the money.
- **Recorded**: the desk's own chain recorder snapshots (``chainhistory``), at most 10 minutes old.
- **Bhavcopy**: NSE's day close, at 15:29 and later, when that day was imported.
- **Model**: Black-Scholes at the volatility the real prices of that minute imply (a smile across the strikes that
  have one, flat beyond); else that expiry's previous-day bhavcopy smile moved by India VIX; else India VIX's
  previous close on a term structure (``term_vol``) with a put skew (``skew``). Model prices have no event crush
  and no spread: the chain marks them.

Times are IST minutes from 09:15 to 15:29 on trading days; 15:29 shows the close.
"""

from __future__ import annotations

import contextlib
import gzip
import io
import json
import math
import sqlite3
import tarfile
import threading
import time as clock
import uuid
import zlib
from collections import OrderedDict
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from .charges import DEFAULT_SCHEDULE, futures_charges, order_charges
from .options import (
    LOT_DEFAULT,
    RATE,
    SPOT,
    STRIKE_STEP,
    bs_delta,
    bs_greeks,
    bs_price,
    implied_vol,
)
from .simstrategies import (
    MAX_DISTANCE,
    MAX_STRIKES,
    RR_MAX,
    RR_MIN,
    STRATEGIES,
    Table,
    clean_basis,
    pick,
)
from .spanmargin import position_margin

OPEN_MIN, LAST_MIN = 9 * 60 + 15, 15 * 60 + 29
STEPS = {"-1m": -1, "-5m": -5, "-15m": -15, "-30m": -30, "-2h": -120,
         "+1m": 1, "+5m": 5, "+15m": 15, "+30m": 30, "+2h": 120}
DAY_STEPS = ("sod", "eod", "prev_day", "next_day")
WIDTH_DEFAULT, WIDTH_MAX = 15, 40
KITE_STRIKES = 3                   # strikes either side of the money read from Kite on a chain (3 a second limit)
STALE_MINUTES = 10                 # a real price older than this at the chosen minute is not used
MAX_LEGS = 20
# Model volatility for an expiry with no real prices (calendar-day clock, checked against traded NIFTY prices):
# the at-the-money volatility is about India VIX a week out and VIX_MONTH x VIX a month out (VIX also counts the
# wings, so a month-out ATM option trades below it); in between, and from the nearest expiry with real prices to a
# month, the total variance (vol² x time) runs in a straight line. Puts below the index carry more, calls above
# less: vol x (1 - SKEW x sqrt(7 days / time to expiry) x ln(strike / index)).
VIX_WEEK, VIX_MONTH = 1.0, 0.87
SKEW = 5.0
DONOR_MIN_DAYS = 1.0               # a nearest real expiry closer than this (expiry day) says nothing about later ones
TABLE_CLOSES = 9                   # days between today and the day before expiry shown in the profit table at most
TABLE_ROWS = 16                    # index levels in the profit table, about
MTM_MAX_POINTS = 1500             # points on the P&L-over-time chart at most
WEEKLY_UNDERLYINGS = ("NIFTY", "SENSEX")
MONTHLY_ONLY_FROM = date(2024, 11, 20)   # other indices lost their weekly expiries
DATA_URL = "https://github.com/Ved-Aghera-15/dhan-nifty-sensex-options-1min/releases/download/data-v1/dhan_rolling_{year}.tar"
DATA_YEARS = {"NIFTY": tuple(range(2021, 2027)), "SENSEX": tuple(range(2024, 2027))}
SAVED_MAX = 200
STRATEGY_ROUNDS = 4                # times a ready-made strategy's strikes are searched again after Kite's prices come in
STRATEGY_NEAR = 0.1                # a ratio further than 10% from the one asked for is said to be missed


def _years(moment: pd.Timestamp, expiry: date) -> float:
    end = pd.Timestamp(expiry) + pd.Timedelta(hours=15, minutes=30)
    return max((end - moment).total_seconds(), 0.0) / (365 * 86400)


def exchange_of(underlying: str) -> str:
    return "BFO" if underlying in ("SENSEX", "BANKEX") else "NFO"


def order_fee(kind: str, side: str, qty: int, price: float, exchange: str) -> float:
    """Brokerage, taxes and exchange fees of one order (``side`` BUY or SELL) at today's rates."""
    if price <= 0 or qty <= 0:
        return 0.0
    if kind == "FUT":
        return futures_charges(side, qty, price, exchange).total
    return order_charges(side, qty, price, "NRML", exchange).total


def exercise_fee(kind: str, sign: int, qty: int, price: float) -> float:
    """A lot held to its own expiry sends no order; a bought option in the money pays STT on its intrinsic value."""
    return price * qty * DEFAULT_SCHEDULE.options_stt_sell_pct if sign > 0 and kind != "FUT" else 0.0


def table_moments(moment: pd.Timestamp, end: date, holidays) -> list[pd.Timestamp]:
    """The columns of the profit table: now, each trading day's close (a spread of them when the expiry is far), the
    day before expiry and the expiry day also at the open, 12:30 on the expiry day, and the expiry itself (15:30)."""
    def on(day: date, minute: int) -> pd.Timestamp:
        return pd.Timestamp(day) + pd.Timedelta(minutes=minute)

    days, day = [], next_trading(moment.date(), holidays)
    while day < end:
        days.append(day)
        day = next_trading(day, holidays)
    out = [moment]
    if moment.date() < end:
        out.append(on(moment.date(), LAST_MIN))
    closes = days[:-1]
    if len(closes) > TABLE_CLOSES:
        closes = [closes[round(i * (len(closes) - 1) / (TABLE_CLOSES - 1))] for i in range(TABLE_CLOSES)]
    out += [on(d, LAST_MIN) for d in closes]
    if days:
        out += [on(days[-1], OPEN_MIN), on(days[-1], LAST_MIN)]
    out += [on(end, OPEN_MIN), on(end, 12 * 60 + 30)]
    last = on(end, LAST_MIN + 1)
    return [moment] + [x for x in out[1:] if moment < x < last] + [last]


def table_levels(spot: float, move: float, strikes, step: float) -> list[float]:
    """Round index levels for the profit table, highest first, with the index's own level among them. They cover 1.6
    expected moves (``move``, in points) and every strike within 3."""
    near = [k for k in strikes if abs(k - spot) <= 3 * move]
    low = min([spot - 1.6 * move] + [k - step for k in near])
    high = max([spot + 1.6 * move] + [k + step for k in near])
    gap = next((step * k for k in (1, 2, 4, 5, 10, 20, 40, 50, 100) if (high - low) / (step * k) <= TABLE_ROWS), step * 200)
    first, last = math.floor(low / gap), math.ceil(high / gap)
    levels = {float(i * gap) for i in range(first, last + 1) if i > 0 and abs(i * gap - spot) > 0.01}
    return sorted(levels | {round(spot, 2)}, reverse=True)


def hhmm(minute: int) -> int:
    return (minute // 60) * 100 + minute % 60


def minute_of(stamp: pd.Timestamp) -> int:
    return stamp.hour * 60 + stamp.minute


def is_trading(day: date, holidays) -> bool:
    return day.weekday() < 5 and day.isoformat() not in holidays


def prev_trading(day: date, holidays) -> date:
    day -= timedelta(days=1)
    while not is_trading(day, holidays):
        day -= timedelta(days=1)
    return day


def next_trading(day: date, holidays) -> date:
    day += timedelta(days=1)
    while not is_trading(day, holidays):
        day += timedelta(days=1)
    return day


def parse_at(text, now: datetime | None = None) -> pd.Timestamp:
    """``YYYY-MM-DDTHH:MM`` (IST) as a minute stamp."""
    try:
        stamp = pd.Timestamp(str(text))
    except (ValueError, TypeError):
        raise ValueError("Choose a date and time, like 2026-05-29T15:16.") from None
    if stamp.tzinfo is not None:
        stamp = stamp.tz_convert("Asia/Kolkata").tz_localize(None)
    return stamp.floor("min")


def snap(moment: pd.Timestamp, holidays, now: pd.Timestamp) -> pd.Timestamp:
    """The nearest trading minute at or before ``moment`` (a weekend or holiday goes back to the last close), never
    after now."""
    moment = min(moment, now.floor("min"))
    day = moment.date()
    minute = minute_of(moment)
    if not is_trading(day, holidays) or minute < OPEN_MIN:
        day = day if is_trading(day, holidays) and minute >= OPEN_MIN else prev_trading(day, holidays)
        minute = LAST_MIN
    minute = min(max(minute, OPEN_MIN), LAST_MIN)
    return pd.Timestamp(day) + pd.Timedelta(minutes=minute)


def step_moment(moment: pd.Timestamp, step: str, holidays, now: pd.Timestamp) -> pd.Timestamp:
    """Move the clock: minutes stay inside the day (stopping at 09:15 and 15:29); days keep the time of day."""
    day, minute = moment.date(), minute_of(moment)
    if step in STEPS:
        minute = min(max(minute + STEPS[step], OPEN_MIN), LAST_MIN)
    elif step == "sod":
        minute = OPEN_MIN
    elif step == "eod":
        minute = LAST_MIN
    elif step == "prev_day":
        day = prev_trading(day, holidays)
    elif step == "next_day":
        day = next_trading(day, holidays)
    elif step:
        raise ValueError(f"step must be one of {', '.join(list(STEPS) + list(DAY_STEPS))}")
    return snap(pd.Timestamp(day) + pd.Timedelta(minutes=minute), holidays, now)


def weekly_listed(underlying: str, day: date) -> bool:
    return underlying in WEEKLY_UNDERLYINGS or day < MONTHLY_ONLY_FROM


def listed_expiries(underlying: str, moment: pd.Timestamp, holidays, weeks: int = 5, months: int = 3) -> list[date]:
    """Expiries trading at ``moment`` by the exchange's rules: the next ``weeks`` weeklies and ``months`` monthlies."""
    from .optstrat import expiry_after
    out: set[date] = set()
    start = pd.Timestamp(moment.date())
    if weekly_listed(underlying, moment.date()):
        at = start
        for _ in range(weeks):
            stamp = expiry_after(underlying, at, "weekly", 0.0, holidays)
            out.add(stamp.date())
            at = pd.Timestamp(stamp.date() + timedelta(days=1))
    at = start
    for _ in range(months):
        stamp = expiry_after(underlying, at, "monthly", 0.0, holidays)
        out.add(stamp.date())
        at = pd.Timestamp(stamp.date() + timedelta(days=1))
    return sorted(out)


# ---------------------------------------------------------------- 1-minute history (downloaded once)


SLOTS = LAST_MIN - OPEN_MIN + 2          # 09:15 (the open) and the close of every minute to 15:30


def slot_of(minute: int) -> int:
    return minute - OPEN_MIN


class SimHistory:
    """Real 1-minute index option prices kept in SQLite: one row a strike a day, holding that day's closes, IVs and
    OIs as compressed arrays (slot 0 = the 09:15 open, slot k = the close of the minute ending k minutes later)."""

    def __init__(self, path: Path | str, opener=None, now=None):
        self.path = Path(path)
        self._open_url = opener or self._urlopen
        self._now = now or datetime.now
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._days: OrderedDict = OrderedDict()
        self.job: dict = {"running": False}

    def _conn(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=30)
        conn.executescript(
            "CREATE TABLE IF NOT EXISTS opt (und TEXT, day INT, expiry INT, strike INT, kind INT, close BLOB, iv BLOB,"
            " oi BLOB, PRIMARY KEY (und, day, expiry, strike, kind)) WITHOUT ROWID;"
            "CREATE TABLE IF NOT EXISTS spot (und TEXT, day INT, price BLOB, PRIMARY KEY (und, day)) WITHOUT ROWID;"
            "CREATE TABLE IF NOT EXISTS days (und TEXT, day INT, expiry INT, rows INT, PRIMARY KEY (und, day))"
            " WITHOUT ROWID;")
        return conn

    @staticmethod
    def _urlopen(url: str):
        import urllib.request
        return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=60)

    # ---- reading a day file

    @staticmethod
    def parse(raw: bytes, expiry_for) -> dict:
        """One file (gzip JSON of rolling ATM-relative series) as arrays per day:
        {day: {"expiry": date, "opt": {(strike, kind): (close, iv, oi)}, "spot": array}} (paise, IV × 100, OI).

        A lone spike (a close more than 30% off the median of its two neighbours, which agree) becomes that median.
        """
        doc = json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)
        out: dict = {}
        for name, s in (doc.get("series") or {}).items():
            kind = 0 if name.upper().endswith("CALL") else 1 if name.upper().endswith("PUT") else None
            stamps = s.get("timestamp") or []
            if kind is None or not stamps:
                continue
            n = len(stamps)
            cols = {c: (s.get(c) if len(s.get(c) or []) == n else [None] * n)
                    for c in ("open", "close", "strike", "spot", "iv", "oi")}
            close = [float(x) if x else 0.0 for x in cols["close"]]
            for i in range(1, n - 1):
                if cols["strike"][i - 1] == cols["strike"][i] == cols["strike"][i + 1]:
                    mid = sorted((close[i - 1], close[i], close[i + 1]))[1]
                    if mid > 0 and abs(close[i] - mid) > 0.3 * mid and abs(close[i - 1] - close[i + 1]) < 0.3 * mid:
                        close[i] = mid
            for i in range(n):
                strike = cols["strike"][i]
                if not strike or close[i] <= 0:
                    continue
                stamp = datetime.fromtimestamp(int(stamps[i]), UTC).replace(tzinfo=None) + timedelta(hours=5, minutes=30)
                start = stamp.hour * 60 + stamp.minute
                if start < OPEN_MIN or start > LAST_MIN:
                    continue
                day = stamp.date()
                bucket = out.get(day)
                if bucket is None:
                    bucket = out[day] = {"expiry": expiry_for(day), "opt": {}, "spot": np.zeros(SLOTS, np.int64)}
                key = (int(round(float(strike))), kind)
                arrays = bucket["opt"].get(key)
                if arrays is None:
                    arrays = bucket["opt"][key] = tuple(np.zeros(SLOTS, np.int64) for _ in range(3))
                slot = slot_of(start) + 1
                iv, oi = cols["iv"][i], cols["oi"][i]
                arrays[0][slot] = int(round(close[i] * 100))
                arrays[1][slot] = int(round(float(iv) * 100)) if iv else 0
                arrays[2][slot] = int(oi or 0)
                if start == OPEN_MIN and cols["open"][i]:
                    arrays[0][0], arrays[1][0], arrays[2][0] = int(round(float(cols["open"][i]) * 100)), arrays[1][slot], arrays[2][slot]
                spot = cols["spot"][i]
                if spot:
                    bucket["spot"][slot] = int(round(float(spot) * 100))
        for bucket in out.values():
            spot = bucket["spot"]
            if not spot[0]:
                first = np.flatnonzero(spot)
                if first.size:
                    spot[0] = spot[first[0]]    # the file has no 09:15 index open: the first minute's level stands in
        return out

    @staticmethod
    def _pack(values: np.ndarray, dtype) -> bytes:
        return zlib.compress(values.astype(dtype).tobytes(), 6)

    @staticmethod
    def _unpack(blob: bytes, dtype) -> np.ndarray:
        return np.frombuffer(zlib.decompress(blob), dtype=dtype).astype(np.int64)

    def store(self, underlying: str, parsed: dict) -> int:
        count = 0
        with self._lock, self._conn() as conn:
            for day, bucket in parsed.items():
                if not bucket["opt"]:
                    continue
                d, e = int(day.strftime("%Y%m%d")), int(bucket["expiry"].strftime("%Y%m%d"))
                conn.executemany("INSERT OR REPLACE INTO opt VALUES (?,?,?,?,?,?,?,?)", [
                    (underlying, d, e, strike, kind, self._pack(c, "<i4"), self._pack(v, "<i4"), self._pack(o, "<i8"))
                    for (strike, kind), (c, v, o) in bucket["opt"].items()])
                conn.execute("INSERT OR REPLACE INTO spot VALUES (?,?,?)", (underlying, d, self._pack(bucket["spot"], "<i4")))
                conn.execute("INSERT OR REPLACE INTO days VALUES (?,?,?,?)", (underlying, d, e, len(bucket["opt"])))
                count += 1
            self._days.clear()
        return count

    def fix_expiries(self, underlying: str) -> None:
        """An expiry the rules put on a holiday moved to the trading day before: the last day stored for it."""
        with self._lock, self._conn() as conn:
            pairs = conn.execute("SELECT expiry, MAX(day) FROM days WHERE und=? GROUP BY expiry", (underlying,)).fetchall()
            last = conn.execute("SELECT MAX(day) FROM days WHERE und=?", (underlying,)).fetchone()[0] or 0
            for expiry, latest in pairs:
                if latest < expiry <= last:
                    conn.execute("UPDATE opt SET expiry=? WHERE und=? AND expiry=?", (latest, underlying, expiry))
                    conn.execute("UPDATE days SET expiry=? WHERE und=? AND expiry=?", (latest, underlying, expiry))
            self._days.clear()

    # ---- download job

    def import_year(self, year: int, underlyings, expiry_for, progress=None) -> dict:
        counts = dict.fromkeys(underlyings, 0)
        with self._conn() as conn:
            have = {(u, d) for u, d in conn.execute("SELECT und, day FROM days")}
        response = self._open_url(DATA_URL.format(year=year))
        headers = getattr(response, "headers", None)
        total = int(headers.get("Content-Length") or 0) if headers is not None else 0
        reader = _Counting(response)
        with tarfile.open(fileobj=reader, mode="r|") as tar:
            for member in tar:
                if self._stop.is_set():
                    break
                name = member.name.rsplit("/", 1)[-1]
                if not member.isfile() or not name.endswith(".json.gz") or "/rolling/" not in "/" + member.name:
                    continue
                und, _, rest = name.partition("_")
                if und not in underlyings or "M1" in rest:
                    continue
                handle = tar.extractfile(member)
                if handle is None:
                    continue
                try:
                    parsed = self.parse(handle.read(), lambda day, u=und: expiry_for(u, day))
                except (ValueError, KeyError, OSError, EOFError):
                    continue
                fresh = {d: b for d, b in parsed.items() if (und, int(d.strftime("%Y%m%d"))) not in have}
                counts[und] += self.store(und, fresh)
                if progress:
                    progress(year, reader.read_bytes, total, name)
        for und in underlyings:
            self.fix_expiries(und)
        return counts

    def start_import(self, years: list[int], underlyings: list[str], expiry_for) -> dict:
        with self._lock:
            if self.job.get("running"):
                raise ValueError("A download is already running.")
            self._stop.clear()
            self.job = {"running": True, "years": years, "underlyings": underlyings, "year": None, "done_bytes": 0,
                        "total_bytes": 0, "file": "", "days": 0, "error": None, "started": self._now().isoformat(timespec="seconds")}

        def progress(year, done, total, name):
            self.job.update(year=year, done_bytes=done, total_bytes=total, file=name)

        def run():
            try:
                for year in years:
                    if self._stop.is_set():
                        break
                    self.job["year"] = year
                    counts = self.import_year(year, underlyings, expiry_for, progress)
                    self.job["days"] += sum(counts.values())
            except Exception as exc:          # noqa: BLE001 - shown to the user, the thread must not die silently
                self.job["error"] = f"Download stopped: {exc}"
            finally:
                self.job["running"] = False
                self.job["stopped"] = self._stop.is_set()

        threading.Thread(target=run, daemon=True, name="sim-history").start()
        return self.job

    def stop(self) -> None:
        self._stop.set()

    def status(self) -> dict:
        out = {}
        if self.path.exists():
            with self._conn() as conn:
                for und, n, first, last in conn.execute("SELECT und, COUNT(*), MIN(day), MAX(day) FROM days GROUP BY und"):
                    out[und] = {"days": n, "first": _iso(first), "last": _iso(last)}
        size = self.path.stat().st_size if self.path.exists() else 0
        return {"stored": out, "size_mb": round(size / 1e6, 1), "job": dict(self.job),
                "years": {k: list(v) for k, v in DATA_YEARS.items()}}

    # ---- queries

    def _day_row(self, underlying: str, day: date):
        if not self.path.exists():
            return None
        with self._conn() as conn:
            return conn.execute("SELECT expiry FROM days WHERE und=? AND day=?",
                                (underlying, int(day.strftime("%Y%m%d")))).fetchone()

    def has_day(self, underlying: str, day: date) -> bool:
        return self._day_row(underlying, day) is not None

    def expiry_on(self, underlying: str, day: date) -> date | None:
        row = self._day_row(underlying, day)
        return _date(row[0]) if row else None

    def covers(self, underlying: str, start: date, end: date) -> int:
        """Days of ``underlying`` stored from ``start`` to ``end``."""
        if not self.path.exists():
            return 0
        with self._conn() as conn:
            return conn.execute("SELECT COUNT(*) FROM days WHERE und=? AND day BETWEEN ? AND ?",
                                (underlying, int(start.strftime("%Y%m%d")), int(end.strftime("%Y%m%d")))).fetchone()[0]

    def closes(self, underlying: str, day: date, expiry: date, strike: float, kind: str):
        """One option's prices of a day in paise, a slot a minute from 09:15 (0 where there is none), or None."""
        arrays = self._arrays(underlying, day, expiry).get((float(strike), kind))
        return arrays[0] if arrays else None

    def spot_day(self, underlying: str, day: date) -> list[tuple[int, float]]:
        if not self.path.exists():
            return []
        with self._conn() as conn:
            row = conn.execute("SELECT price FROM spot WHERE und=? AND day=?",
                               (underlying, int(day.strftime("%Y%m%d")))).fetchone()
        if not row:
            return []
        values = self._unpack(row[0], "<i4")
        return [(hhmm(OPEN_MIN + k), float(v) / 100) for k, v in enumerate(values) if v > 0]

    def _arrays(self, underlying: str, day: date, expiry: date) -> dict:
        key = (underlying, day, expiry)
        with self._lock:
            hit = self._days.get(key)
            if hit is not None:
                self._days.move_to_end(key)
                return hit
        out = {}
        if self.path.exists():
            with self._conn() as conn:
                rows = conn.execute("SELECT strike, kind, close, iv, oi FROM opt WHERE und=? AND day=? AND expiry=?",
                                    (underlying, int(day.strftime("%Y%m%d")), int(expiry.strftime("%Y%m%d")))).fetchall()
            for strike, kind, c, v, o in rows:
                out[(float(strike), "CE" if kind == 0 else "PE")] = (self._unpack(c, "<i4"), self._unpack(v, "<i4"),
                                                                     self._unpack(o, "<i8"))
        with self._lock:
            self._days[key] = out
            while len(self._days) > 24:
                self._days.popitem(last=False)
        return out

    def minute(self, underlying: str, day: date, expiry: date, at: int) -> dict:
        """{(strike, "CE"/"PE"): {"price", "iv", "oi", "oi_open", "hhmm"}}: each strike's newest price at or before
        ``at`` (HHMM), at most ``STALE_MINUTES`` old; ``oi_open`` is the strike's first OI of the day."""
        slot = slot_of(_minutes(at))
        if slot < 0:
            return {}
        out = {}
        low = max(slot - STALE_MINUTES, 0)
        for key, (close, iv, oi) in self._arrays(underlying, day, expiry).items():
            seen = np.flatnonzero(close[low:slot + 1])
            if not seen.size:
                continue
            k = low + int(seen[-1])
            opened = np.flatnonzero(oi[:slot + 1])
            out[key] = {"price": float(close[k]) / 100, "iv": float(iv[k]) / 100 if iv[k] else None, "oi": int(oi[k]) or None,
                        "oi_open": int(oi[opened[0]]) if opened.size else None, "hhmm": hhmm(OPEN_MIN + k)}
        return out


class _Counting(io.RawIOBase):
    """A response read through, counting bytes for the progress bar."""

    def __init__(self, response):
        self.response, self.read_bytes = response, 0

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        chunk = self.response.read(len(buffer))
        n = len(chunk)
        buffer[:n] = chunk
        self.read_bytes += n
        return n

    def read(self, size=-1):
        chunk = self.response.read(size) if size is not None and size >= 0 else self.response.read()
        self.read_bytes += len(chunk)
        return chunk


def _iso(d: int | None) -> str | None:
    return None if not d else f"{d // 10000:04d}-{d // 100 % 100:02d}-{d % 100:02d}"


def _date(d: int) -> date:
    return date(d // 10000, d // 100 % 100, d % 100)


def _minutes(h: int) -> int:
    return (h // 100) * 60 + h % 100


# ---------------------------------------------------------------- saved simulations


class SimStore:
    """Saved simulations (legs, time, notes) in one JSON file."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self._lock = threading.Lock()

    def all(self) -> list[dict]:
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return rows if isinstance(rows, list) else []

    def save(self, item: dict) -> dict:
        name = str(item.get("name") or "").strip()[:80]
        if not name:
            raise ValueError("Give the simulation a name.")
        legs = item.get("legs")
        if not isinstance(legs, list) or not legs:
            raise ValueError("Add at least one position before saving.")
        check_legs(legs)
        entry = {"id": str(item.get("id") or uuid.uuid4().hex[:12]), "name": name,
                 "underlying": str(item.get("underlying") or "NIFTY").upper(), "at": str(item.get("at") or ""),
                 "legs": legs, "lot_size": int(item.get("lot_size") or 0) or None,
                 "multiplier": int(item.get("multiplier") or 1), "notes": str(item.get("notes") or "")[:4000],
                 "saved": datetime.now().isoformat(timespec="seconds")}
        with self._lock:
            rows = [r for r in self.all() if r.get("id") != entry["id"]]
            rows.insert(0, entry)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(rows[:SAVED_MAX], indent=1), encoding="utf-8")
        return entry

    def delete(self, item_id: str) -> bool:
        with self._lock:
            rows = self.all()
            keep = [r for r in rows if r.get("id") != item_id]
            if len(keep) == len(rows):
                return False
            self.path.write_text(json.dumps(keep, indent=1), encoding="utf-8")
        return True


# ---------------------------------------------------------------- legs


def check_legs(raw) -> list[dict]:
    """Positions as sent by the page: side B/S, lots, CE/PE/FUT, strike, expiry, entry price and time, exits."""
    if not isinstance(raw, list):
        raise ValueError("legs must be a list")
    if len(raw) > MAX_LEGS:
        raise ValueError(f"At most {MAX_LEGS} positions.")
    out = []
    for n, g in enumerate(raw, 1):
        if not isinstance(g, dict):
            raise ValueError(f"Position {n} is not readable.")
        side = str(g.get("side", "")).upper()[:1]
        kind = str(g.get("kind", "")).upper()
        if side not in ("B", "S") or kind not in ("CE", "PE", "FUT"):
            raise ValueError(f"Position {n}: side must be B or S and type CE, PE or FUT.")
        lots = _int(g.get("lots"), f"Position {n}: lots")
        if not 1 <= lots <= 500:
            raise ValueError(f"Position {n}: lots must be 1 to 500.")
        strike = float(g.get("strike") or 0)
        if kind != "FUT" and strike <= 0:
            raise ValueError(f"Position {n}: strike must be above zero.")
        try:
            expiry = date.fromisoformat(str(g.get("expiry")))
        except ValueError:
            raise ValueError(f"Position {n}: expiry must be a date like 2026-06-30.") from None
        entry = float(g.get("entry") or 0)
        if entry < 0:
            raise ValueError(f"Position {n}: entry price cannot be below zero.")
        entry_at = parse_at(g.get("entry_at"))
        exits, closed = [], 0
        for x in g.get("exits") or []:
            q = _int(x.get("lots"), f"Position {n}: exit lots")
            if q < 1:
                raise ValueError(f"Position {n}: exit lots must be 1 or more.")
            exits.append({"lots": q, "price": float(x.get("price") or 0), "at": parse_at(x.get("at"))})
            closed += q
        if closed > lots:
            raise ValueError(f"Position {n}: more lots closed than bought or sold.")
        out.append({"id": str(g.get("id") or n), "side": side, "sign": 1 if side == "B" else -1, "lots": lots,
                    "kind": kind, "strike": strike if kind != "FUT" else 0.0, "expiry": expiry, "entry": entry,
                    "entry_at": entry_at, "exits": exits, "on": g.get("on", True) is not False})
    return out


def _int(value, what: str) -> int:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{what} must be a whole number.") from None
    if number != int(number):
        raise ValueError(f"{what} must be a whole number.")
    return int(number)


# ---------------------------------------------------------------- the simulator



# P&L moves smaller than this (rupees) are rounding noise: legs that cancel (a buy and a sell of the same option) or no
# open legs at the chosen minute give a flat line, and a flat line has no breakevens.
FLAT_RUPEES = 0.5


def find_breakevens(grid: list[float], curve: list[float]) -> list[float]:
    """Spots where the expiry P&L crosses or touches zero. A stretch that sits at zero gives its two ends, once."""
    if not curve or max(curve) - min(curve) < FLAT_RUPEES:
        return []
    out: list[float] = []

    def add(x: float) -> None:
        if not out or abs(out[-1] - x) > 1e-6:
            out.append(x)

    zero = [abs(p) < 1e-6 for p in curve]
    for i in range(len(grid) - 1):
        a, b, pa, pb = grid[i], grid[i + 1], curve[i], curve[i + 1]
        if zero[i]:
            # Edge of a stretch at zero: where it starts and where it ends.
            if i == 0 or not zero[i - 1] or not zero[i + 1]:
                add(a)
        elif not zero[i + 1] and pa * pb < 0:
            add(a + (b - a) * (-pa) / (pb - pa))
    if zero[-1] and not zero[-2]:
        add(grid[-1])
    return out


def term_vol(vix: float, years: float, donor_vol: float | None = None, donor_years: float = 0.0) -> float:
    """At-the-money model volatility ``years`` out (see VIX_WEEK). ``donor_vol`` is the at-the-money volatility of the
    nearest expiry with real prices, ``donor_years`` out; it is left out when that expiry is less than a day away."""
    week, month = 7 / 365, 30 / 365
    points = [(week, VIX_WEEK * vix), (month, VIX_MONTH * vix)]
    if donor_vol and donor_years >= DONOR_MIN_DAYS / 365:
        points = [(donor_years, donor_vol)] + [x for x in points if x[0] > donor_years]
    if years <= points[0][0]:
        return points[0][1]
    for (t0, v0), (t1, v1) in zip(points, points[1:], strict=False):
        if years <= t1:
            var = v0 * v0 * t0 + (v1 * v1 * t1 - v0 * v0 * t0) * (years - t0) / (t1 - t0)
            return math.sqrt(max(var, 1e-8) / years)
    return points[-1][1]


def skew(strike: float, spot: float | None, years: float) -> float:
    """Model volatility at ``strike`` over at-the-money: puts below the index dearer, calls above cheaper; steeper
    for near expiries. Between 0.75 and 1.8."""
    if not spot or strike <= 0 or years <= 0:
        return 1.0
    tilt = SKEW * math.sqrt((7 / 365) / max(years, 1 / 365))
    return min(max(1 - min(tilt, 10.0) * math.log(strike / spot), 0.75), 1.8)

class Simulator:
    """Chain and positions at a past minute. ``spot_source(underlying, day)`` returns that day's minute candles
    (DataFrame with open/close, index = candle start, IST) and a label, or ``(None, "")``; ``vix(day)`` returns India
    VIX's close on the trading day before ``day`` (a fraction) or None; ``holidays()`` the exchange holidays as ISO
    dates."""

    def __init__(self, history: SimHistory, chain_history=None, kite=None, derivatives=None, spot_source=None,
                 vix=None, holidays=None, now=None, margin_pct: float = 0.0):
        self.history, self.chain_history, self.kite, self.derivatives = history, chain_history, kite, derivatives
        self.spot_source = spot_source or (lambda u, d: (None, ""))
        self.vix = vix or (lambda d: None)
        self.holidays = holidays or (lambda: frozenset())
        self.now = now or (lambda: pd.Timestamp(datetime.now()))
        self.margin_pct = margin_pct
        self._spots: OrderedDict = OrderedDict()
        self._kite_days: OrderedDict = OrderedDict()
        self._closes: OrderedDict = OrderedDict()
        self._lock = threading.Lock()

    # ---- index level

    def spot_day(self, underlying: str, day: date) -> tuple[dict, str]:
        """{HHMM: index level at that minute} for one day (close of the minute that ended then; 09:15 the open)."""
        key = (underlying, day)
        with self._lock:
            hit = self._spots.get(key)
        if hit and (hit[2] or clock.time() - hit[3] < 60):
            return hit[0], hit[1]
        levels, label = {}, ""
        stored = self.history.spot_day(underlying, day)
        if len(stored) > 200:
            levels, label = dict(stored), "1-minute history"
        else:
            frame, label = self.spot_source(underlying, day)
            if frame is not None and not frame.empty:
                frame = frame[[x.date() == day for x in frame.index]]
                step = max(int(round((frame.index[1] - frame.index[0]).total_seconds() / 60)), 1) if len(frame) > 1 else 1
                opens = frame["Open"] if "Open" in frame else frame["open"]
                closes = frame["Close"] if "Close" in frame else frame["close"]
                for stamp, first, last in zip(frame.index, opens, closes, strict=True):
                    start = minute_of(stamp)
                    if start == OPEN_MIN:
                        levels[hhmm(OPEN_MIN)] = float(first)
                    levels[hhmm(min(start + step, LAST_MIN + 1))] = float(last)
        done = day < self.now().date()
        with self._lock:
            self._spots[key] = (levels, label, done, clock.time())
            while len(self._spots) > 64:
                self._spots.popitem(last=False)
        return levels, label

    def spot_at(self, underlying: str, moment: pd.Timestamp) -> tuple[float | None, str]:
        levels, label = self.spot_day(underlying, moment.date())
        at = hhmm(minute_of(moment))
        best = None
        for h in sorted(levels):
            if h <= at:
                best = levels[h]
        if best is None and levels and minute_of(moment) >= OPEN_MIN:
            best = levels[min(levels)]
        return best, label

    # ---- Kite candles of listed contracts

    def _contract(self, underlying: str, expiry: date, strike: float, kind: str) -> str | None:
        if self.derivatives is None:
            return None
        try:
            rows = self.derivatives.chain(underlying) if kind == "FUT" else self.derivatives.contracts(underlying)
        except Exception:                    # noqa: BLE001 - no list means no Kite prices, not an error
            return None
        iso = expiry.isoformat()
        for c in rows:
            if c.get("expiry") == iso and c.get("type") == kind and (kind == "FUT" or float(c.get("strike") or 0) == strike):
                return f"{c['exchange']}:{c['tradingsymbol']}"
        return None

    def _kite_ready(self) -> bool:
        return bool(self.kite is not None and getattr(self.kite, "connected", False)
                    and "get_historical_data" in getattr(self.kite, "tools", {}))

    def _kite_day(self, instrument: str, day: date) -> dict:
        key = (instrument, day)
        with self._lock:
            hit = self._kite_days.get(key)
        if hit and (hit[1] or clock.time() - hit[2] < 60):
            return hit[0]
        levels: dict = {}
        try:
            rows = self.kite.candles(instrument, "1m", datetime.combine(day, datetime.min.time()).replace(hour=9, minute=15),
                                     datetime.combine(day, datetime.min.time()).replace(hour=15, minute=30)) or []
        except Exception:                    # noqa: BLE001 - Kite refusing one contract leaves the model price
            rows = []
        for r in rows:
            stamp = pd.Timestamp(str(r["date"]))
            if stamp.tzinfo is not None:
                stamp = stamp.tz_convert("Asia/Kolkata").tz_localize(None)
            start = minute_of(stamp)
            if start == OPEN_MIN:
                levels[hhmm(OPEN_MIN)] = float(r["open"])
            levels[hhmm(start + 1)] = float(r["close"])
        done = day < self.now().date()
        with self._lock:
            self._kite_days[key] = (levels, done, clock.time())
            while len(self._kite_days) > 400:
                self._kite_days.popitem(last=False)
        return levels

    def _kite_price(self, underlying, moment, expiry, strike, kind) -> tuple[float, int] | None:
        if not self._kite_ready():
            return None
        instrument = self._contract(underlying, expiry, strike, kind)
        if not instrument:
            return None
        levels = self._kite_day(instrument, moment.date())
        at = hhmm(minute_of(moment))
        found = [h for h in levels if h <= at and _minutes(h) >= _minutes(at) - STALE_MINUTES]
        if not found:
            return None
        h = max(found)
        return levels[h], h

    # ---- one minute of one expiry

    def frame(self, underlying: str, moment: pd.Timestamp, expiry: date, spot: float, kite_strikes=()) -> dict:
        """Real prices of one expiry at ``moment`` and the volatility smile they imply (for the model)."""
        day, at = moment.date(), hhmm(minute_of(moment))
        real: dict = {}
        for key, row in self.history.minute(underlying, day, expiry, at).items():
            real[key] = {**row, "src": "real"}
        for strike in kite_strikes:
            for kind in ("CE", "PE"):
                if (strike, kind) in real:
                    continue
                got = self._kite_price(underlying, moment, expiry, strike, kind)
                if got:
                    real[(strike, kind)] = {"price": got[0], "iv": None, "oi": None, "oi_open": None, "hhmm": got[1], "src": "kite"}
        years = _years(moment, expiry)
        smile: dict = {}
        for (strike, kind), row in real.items():
            # The volatility our own pricing gives the real price (so model strikes line up with real ones); the
            # stored IV only when the price is below its intrinsic value.
            iv = implied_vol(row["price"], spot, strike, years, kind) if years > 0 else None
            if iv is None and row.get("iv"):
                iv = row["iv"] / 100
            # The out-of-the-money side carries the cleaner volatility; keep it where both sides have one.
            otm = (kind == "CE" and strike >= spot) or (kind == "PE" and strike <= spot)
            if iv and 0.02 <= iv <= 3 and (strike not in smile or otm):
                smile[strike] = iv
        return {"real": real, "smile": dict(sorted(smile.items())), "years": years, "spot": spot}

    def _fallbacks(self, underlying, moment, frames: dict, spot: float, base: float) -> dict:
        """The model at-the-money volatility of each expiry with no real price, from India VIX (``base``) and the
        at-the-money volatility of the nearest expiry that has real prices (loaded when needed) by ``term_vol``.
        An expiry with real prices keeps ``base`` (its own smile prices it)."""
        step = STRIKE_STEP.get(underlying, 50)
        atm = round(spot / step) * step
        real = {e: f for e, f in frames.items() if f["smile"]}
        if len(real) < len(frames) and not real:
            nearest = self.history.expiry_on(underlying, moment.date())
            if nearest and nearest not in frames:
                f = self.frame(underlying, moment, nearest, spot)
                if f["smile"]:
                    real[nearest] = f
        out = {}
        for expiry, f in frames.items():
            if not f["smile"]:
                # This expiry's own prices at the previous close (NSE bhavcopy), when stored: its smile, moved by
                # India VIX's change since, beats borrowing another expiry's volatility.
                closing = self.close_smile(underlying, moment, expiry)
                if closing:
                    f["smile"], f["from_close"] = closing, True
            if f["smile"]:
                out[expiry] = base
                continue
            donor = min(real, key=lambda e: abs((e - expiry).days)) if real else None
            donor_vol = self.sigma(real[donor], atm, base) if donor else None
            donor_years = real[donor]["years"] if donor else 0.0
            out[expiry] = term_vol(base, f["years"], donor_vol, donor_years)
        return out

    def close_smile(self, underlying: str, moment: pd.Timestamp, expiry: date) -> dict:
        """{strike: volatility} from ``expiry``'s closing prices on the trading day before ``moment`` (bhavcopy,
        out-of-the-money side, ATM ± 12 strikes), scaled by India VIX's move from that close to the one before
        ``moment``'s day. Empty when fewer than 3 strikes have a usable close."""
        if self.chain_history is None:
            return {}
        holidays = self.holidays()
        prev = prev_trading(moment.date(), holidays)
        key = (underlying, prev, expiry)
        with self._lock:
            if key in self._closes:
                return self._closes[key]
        smile: dict = {}
        close_at = pd.Timestamp(prev) + pd.Timedelta(minutes=LAST_MIN)
        spot, _ = self.spot_at(underlying, close_at)
        years = _years(pd.Timestamp(prev) + pd.Timedelta(hours=15, minutes=30), expiry)
        if spot and years > 0:
            step = STRIKE_STEP.get(underlying, 50)
            atm = round(spot / step) * step
            for i in range(-12, 13):
                strike = atm + i * step
                kind = "CE" if strike >= spot else "PE"
                try:
                    row = self.chain_history.eod(underlying, prev, expiry, strike, kind)
                except Exception:          # noqa: BLE001 - no table is no prices
                    row = None
                if not row:
                    continue
                price = row["close"] if row.get("volume") and row.get("close") else row.get("settle")
                iv = implied_vol(price, spot, strike, years, kind) if price else None
                if iv and 0.02 <= iv <= 3:
                    smile[float(strike)] = iv
            then, now = self.vix(prev), self.vix(moment.date())
            move = min(max(now / then, 0.7), 1.5) if then and now else 1.0
            smile = {k: v * move for k, v in sorted(smile.items())} if len(smile) >= 3 else {}
        with self._lock:
            self._closes[key] = smile
            while len(self._closes) > 200:
                self._closes.popitem(last=False)
        return smile

    def base_vol(self, moment: pd.Timestamp) -> tuple[float, str]:
        vix = self.vix(moment.date())
        if vix and vix > 0:
            return vix, "India VIX (previous close)"
        return 0.14, "14% (no India VIX)"

    def sigma(self, frame: dict, strike: float, fallback: float) -> float:
        smile = frame["smile"]
        if not smile:
            return fallback * skew(strike, frame.get("spot"), frame.get("years", 0.0))
        keys = list(smile)
        if strike <= keys[0]:
            return smile[keys[0]]
        if strike >= keys[-1]:
            return smile[keys[-1]]
        for a, b in zip(keys, keys[1:], strict=False):
            if a <= strike <= b:
                return smile[a] + (smile[b] - smile[a]) * (strike - a) / (b - a)
        return fallback

    def price(self, underlying, moment, expiry, strike, kind, spot, frame, fallback) -> dict:
        """One contract's price at ``moment``: {"price", "src", "iv", "hhmm"}."""
        years = frame["years"]
        if kind == "FUT":
            got = self._kite_price(underlying, moment, expiry, 0.0, "FUT")
            if got:
                return {"price": got[0], "src": "kite", "iv": None, "hhmm": got[1]}
            return {"price": spot * math.exp(RATE * years), "src": "model", "iv": None, "hhmm": None}
        if years <= 0:
            return {"price": max(spot - strike, 0.0) if kind == "CE" else max(strike - spot, 0.0), "src": "expired",
                    "iv": None, "hhmm": None}
        row = frame["real"].get((strike, kind))
        if row is None and kind in ("CE", "PE"):
            got = self._kite_price(underlying, moment, expiry, strike, kind) if frame.get("kite_legs") else None
            if got:
                row = {"price": got[0], "hhmm": got[1], "src": "kite"}
        if row is not None:
            iv = implied_vol(row["price"], spot, strike, years, kind)
            return {"price": row["price"], "src": row["src"], "iv": iv or self.sigma(frame, strike, fallback), "hhmm": row["hhmm"]}
        if self.chain_history is not None:
            try:
                recorded = self.chain_history.snapshot(underlying, moment.to_pydatetime(), expiry, strike, kind)
            except Exception:              # noqa: BLE001 - a missing table is no recording
                recorded = None
            if recorded:
                iv = implied_vol(recorded, spot, strike, years, kind)
                return {"price": recorded, "src": "recorded", "iv": iv or fallback, "hhmm": None}
            if minute_of(moment) >= LAST_MIN:
                try:
                    eod = self.chain_history.eod(underlying, moment.date(), expiry, strike, kind)
                except Exception:          # noqa: BLE001
                    eod = None
                if eod:
                    close = eod["close"] if eod.get("volume") and eod.get("close") else eod.get("settle")
                    if close:
                        return {"price": close, "src": "bhavcopy", "iv": implied_vol(close, spot, strike, years, kind) or fallback,
                                "hhmm": None}
        vol = self.sigma(frame, strike, fallback)
        return {"price": max(bs_price(spot, strike, years, vol, kind), 0.05), "src": "model", "iv": vol, "hhmm": None}

    # ---- the chain

    def expiries(self, underlying: str, moment: pd.Timestamp) -> list[date]:
        holidays = self.holidays()
        day = moment.date()
        days: set[date] = set()
        if self.chain_history is not None:
            try:
                days = {d for d in self.chain_history.expiries(underlying, day) if d >= day}
            except Exception:            # noqa: BLE001
                days = set()
        if not days:
            days = set(listed_expiries(underlying, moment, holidays))
            if self._kite_ready() and self.derivatives is not None and day >= self.now().date() - timedelta(days=7):
                with contextlib.suppress(Exception):
                    days |= {date.fromisoformat(c["expiry"]) for c in self.derivatives.contracts(underlying)
                             if c.get("expiry") and c["expiry"] >= day.isoformat()}
        stored = self.history.expiry_on(underlying, day)
        if stored and stored not in days:
            # The stored prices know the real weekly expiry (a holiday moves it): it replaces the rule's date that week.
            days = {d for d in days if not _same_week(d, stored)} | {stored}
        return sorted(d for d in days if d >= day)[:9]

    def chain(self, underlying: str, at, step: str = "", expiry: str | None = None, width: int = WIDTH_DEFAULT,
              atm_mode: str = "spot") -> dict:
        underlying = underlying.upper()
        if underlying not in SPOT:
            raise ValueError(f"underlying must be one of {', '.join(SPOT)}")
        if atm_mode not in ("spot", "fut", "synth"):
            raise ValueError("ATM must be spot, fut or synth")
        width = max(5, min(int(width), WIDTH_MAX))
        holidays = self.holidays()
        now = self.now()
        moment = step_moment(snap(parse_at(at), holidays, now), step, holidays, now)
        spot, spot_label = self.spot_at(underlying, moment)
        if not spot:
            raise ValueError(f"No {underlying} prices for {moment:%d %b %Y}. Log in to Kite (index minute candles from 2015), "
                             "or download the 1-minute history below.")
        levels, _ = self.spot_day(underlying, moment.date())
        day_open = levels.get(hhmm(OPEN_MIN)) or (levels[min(levels)] if levels else None)
        prev_levels, _ = self.spot_day(underlying, prev_trading(moment.date(), holidays))
        prev_close = prev_levels[max(prev_levels)] if prev_levels else None
        expiries = self.expiries(underlying, moment)
        if not expiries:
            raise ValueError("No expiries found for that day.")
        chosen = date.fromisoformat(expiry) if expiry else expiries[0]
        if chosen not in expiries:
            chosen = min(expiries, key=lambda d: abs((d - chosen).days))
        step_size = STRIKE_STEP.get(underlying, 50)
        fallback, vol_label = self.base_vol(moment)
        atm_spot = round(spot / step_size) * step_size
        kite_strikes = [atm_spot + i * step_size for i in range(-KITE_STRIKES, KITE_STRIKES + 1)]
        frame = self.frame(underlying, moment, chosen, spot, kite_strikes)
        if not frame["smile"]:
            borrowed = self._fallbacks(underlying, moment, {chosen: frame}, spot, fallback)[chosen]
            if frame.get("from_close"):
                vol_label = "this expiry's previous closing prices, moved with India VIX"
            elif borrowed != fallback:
                fallback, vol_label = borrowed, "India VIX and the nearest expiry with real prices (term structure)"
        monthly = [d for d in expiries if _is_monthly(d, expiries)]
        fut_expiry = monthly[0] if monthly else expiries[-1]
        fut = self.price(underlying, moment, fut_expiry, 0.0, "FUT", spot, {"years": _years(moment, fut_expiry), "real": {}}, fallback)
        ce0 = self.price(underlying, moment, chosen, atm_spot, "CE", spot, frame, fallback)
        pe0 = self.price(underlying, moment, chosen, atm_spot, "PE", spot, frame, fallback)
        synth = atm_spot + ce0["price"] - pe0["price"]
        base = {"spot": spot, "fut": fut["price"], "synth": synth}[atm_mode]
        atm = round(base / step_size) * step_size
        years = frame["years"]
        rows = []
        for i in range(-width, width + 1):
            strike = float(atm + i * step_size)
            if strike <= 0:
                continue
            row = {"strike": strike, "atm": i == 0}
            for kind in ("CE", "PE"):
                p = self.price(underlying, moment, chosen, strike, kind, spot, frame, fallback)
                real = frame["real"].get((strike, kind)) or {}
                delta = bs_delta(spot, strike, years, p["iv"], kind) if p["iv"] and years > 0 else None
                row[kind] = {"ltp": round(p["price"], 2), "src": p["src"], "delta": None if delta is None else round(delta, 2),
                             "iv": None if not p["iv"] else round(p["iv"] * 100, 1),
                             "at": None if p["hhmm"] is None or p["hhmm"] == hhmm(minute_of(moment)) else _clock(p["hhmm"]),
                             "oi": real.get("oi"), "oi_chg": (real["oi"] - real["oi_open"]) if real.get("oi") and real.get("oi_open") else None}
            otm = row["CE"] if strike >= spot else row["PE"]
            row["iv"] = otm["iv"]
            rows.append(row)
        oi_ce = sum(r["CE"]["oi"] or 0 for r in rows)
        oi_pe = sum(r["PE"]["oi"] or 0 for r in rows)
        oi_ce_chg = sum(r["CE"]["oi_chg"] or 0 for r in rows)
        oi_pe_chg = sum(r["PE"]["oi_chg"] or 0 for r in rows)
        max_pain = None
        if oi_ce and oi_pe:
            pain = {r["strike"]: sum((max(r["strike"] - x["strike"], 0) * (x["CE"]["oi"] or 0)
                                      + max(x["strike"] - r["strike"], 0) * (x["PE"]["oi"] or 0)) for x in rows) for r in rows}
            max_pain = min(pain, key=pain.get)
        atm_row = next((r for r in rows if r["atm"]), rows[len(rows) // 2])
        sources = sorted({r[k]["src"] for r in rows for k in ("CE", "PE")})
        today = now.date()
        return {
            "underlying": underlying, "at": moment.strftime("%Y-%m-%dT%H:%M"), "day": moment.strftime("%a, %d %b %Y"),
            "spot": round(spot, 2), "spot_source": spot_label, "day_open": None if day_open is None else round(day_open, 2),
            "prev_close": None if prev_close is None else round(prev_close, 2),
            "fut": round(fut["price"], 2), "fut_source": fut["src"], "fut_expiry": fut_expiry.isoformat(),
            "synth": round(synth, 2), "expiry": chosen.isoformat(), "atm": atm, "atm_mode": atm_mode, "step": step_size,
            "expiries": [{"date": d.isoformat(), "dte": (d - moment.date()).days, "label": _expiry_label(d, expiries)}
                         for d in expiries],
            "atm_iv": atm_row["iv"], "straddle": round(atm_row["CE"]["ltp"] + atm_row["PE"]["ltp"], 2),
            "pcr": round(oi_pe / oi_ce, 2) if oi_ce else None, "oi_ce": oi_ce or None, "oi_pe": oi_pe or None,
            "oi_ce_chg": oi_ce_chg or None, "oi_pe_chg": oi_pe_chg or None, "max_pain": max_pain, "rows": rows,
            "sources": sources, "volatility": vol_label,
            "lot_size": self.lot_size(underlying), "is_today": moment.date() == today,
            "history_day": self.history.has_day(underlying, moment.date()),
        }

    def lot_size(self, underlying: str) -> int:
        if self.derivatives is not None:
            try:
                rows = self.derivatives.contracts(underlying)
                if rows:
                    return int(rows[0]["lot_size"])
            except Exception:            # noqa: BLE001
                pass
        return LOT_DEFAULT.get(underlying, 50)

    # ---- positions

    def _value_legs(self, underlying, moment, legs, spot, fallback, kite=True) -> list[dict]:
        frames: dict = {}
        for expiry in sorted({g["expiry"] for g in legs}):
            frames[expiry] = self.frame(underlying, moment, expiry, spot)
            frames[expiry]["kite_legs"] = kite
        fallbacks = self._fallbacks(underlying, moment, frames, spot, fallback)
        out = []
        for g in legs:
            g = dict(g)
            entered = g["entry_at"] <= moment
            closed = sum(x["lots"] for x in g["exits"] if x["at"] <= moment)
            g["closed"], g["open"] = closed, (g["lots"] - closed) if entered else 0
            g["entered"] = entered
            frame = frames[g["expiry"]]
            fallback = fallbacks[g["expiry"]]
            if frame["years"] <= 0 and g["kind"] != "FUT":
                settle, _ = self.spot_at(underlying, pd.Timestamp(g["expiry"]) + pd.Timedelta(minutes=LAST_MIN))
                s = settle or spot
                p = {"price": max(s - g["strike"], 0.0) if g["kind"] == "CE" else max(g["strike"] - s, 0.0),
                     "src": "expired", "iv": None, "hhmm": None}
            else:
                p = self.price(underlying, moment, g["expiry"], g["strike"], g["kind"], spot, frame, fallback)
            g["ltp"], g["src"], g["iv"], g["years"] = p["price"], p["src"], p["iv"], frame["years"]
            out.append(g)
        return out

    def analyse(self, underlying: str, at, legs, target_at=None, iv_change: float = 0.0, spot_change: float = 0.0,
                lot_size: int | None = None, multiplier: int = 1, points: int = 241, iv_crush: float = 4.0,
                risk_basis: dict | None = None, day_table: bool = False) -> dict:
        underlying = underlying.upper()
        if underlying not in SPOT:
            raise ValueError(f"underlying must be one of {', '.join(SPOT)}")
        basis = clean_basis(risk_basis)
        holidays, now = self.holidays(), self.now()
        moment = snap(parse_at(at), holidays, now)
        legs = check_legs(legs)
        lot = int(lot_size or self.lot_size(underlying))
        mult = max(1, min(int(multiplier or 1), 100))
        if lot < 1:
            raise ValueError("Lot size must be 1 or more.")
        spot, _ = self.spot_at(underlying, moment)
        if not spot:
            raise ValueError(f"No {underlying} prices for {moment:%d %b %Y}.")
        fallback, _ = self.base_vol(moment)
        valued = self._value_legs(underlying, moment, [g for g in legs if g["on"]], spot, fallback)
        unit = lot * mult
        realised = sum(g["sign"] * (x["price"] - g["entry"]) * x["lots"] * unit
                       for g in valued for x in g["exits"] if g["entered"] and x["at"] <= moment)
        live = [g for g in valued if g["open"] > 0]
        unrealised = sum(g["sign"] * (g["ltp"] - g["entry"]) * g["open"] * unit for g in live)
        target = snap(parse_at(target_at), holidays, pd.Timestamp.max.floor("min")) if target_at else moment
        target = max(target, moment)
        dvol = float(iv_change or 0) / 100
        ref = spot + float(spot_change or 0)
        open_options = [g for g in live if g["kind"] != "FUT" and g["years"] > 0]
        near = min((g["expiry"] for g in open_options), default=None)
        t_near = _years(moment, near) if near else 0.0
        atm_vol = None
        if open_options:
            nearest = min(open_options, key=lambda g: (g["expiry"], abs(g["strike"] - spot)))
            atm_vol = nearest["iv"]
        atm_vol = atm_vol or fallback

        def vol_of(g, extra: float = 0.0):
            return max((g["iv"] or fallback) + dvol + extra, 0.01)

        def worth(g, s, when: pd.Timestamp | None, at_near: bool, extra: float | None = 0.0) -> float:
            if g["kind"] == "FUT":
                # The futures' own premium over the index (its basis) at the chosen minute decays to nothing at expiry.
                years = max(g["years"] - t_near, 0.0) if at_near else _years(when, g["expiry"])
                basis = g["ltp"] - spot * math.exp(RATE * g["years"])
                return s * math.exp(RATE * years) + basis * (years / g["years"] if g["years"] > 0 else 0.0)
            years = max(g["years"] - t_near, 0.0) if at_near else _years(when, g["expiry"])
            if years <= 0 or extra is None:      # expired, or "no time value left": intrinsic only
                return max(s - g["strike"], 0.0) if g["kind"] == "CE" else max(g["strike"] - s, 0.0)
            return bs_price(s, g["strike"], years, vol_of(g, extra), g["kind"])

        def pnl(s: float, when, at_near: bool, extra: float | None = 0.0) -> float:
            return realised + sum(g["sign"] * (worth(g, s, when, at_near, extra) - g["entry"]) * g["open"] * unit for g in live)

        def by_day() -> dict | None:
            """P&L for index levels (rows) at moments up to the first expiry (columns), at the changed IV, with the
            charges of the whole trade (orders sent so far and closing what is open there) kept apart."""
            running = [g for g in live if g["years"] > 0]
            if not running:
                return None
            end = min(g["expiry"] for g in (open_options or running))
            moments = table_moments(moment, end, holidays)
            exchange, buy, sell = exchange_of(underlying), "BUY", "SELL"
            paid = sum(order_fee(g["kind"], buy if g["sign"] > 0 else sell, g["lots"] * unit, g["entry"], exchange)
                       + sum(order_fee(g["kind"], sell if g["sign"] > 0 else buy, x["lots"] * unit, x["price"], exchange)
                             for x in g["exits"] if x["at"] <= moment) for g in valued if g["entered"])
            ends = [atm_vol * math.sqrt(max((when - moment).total_seconds(), 0.0) / (365 * 86400)) for when in moments]
            levels = table_levels(spot, spot * max(ends[-1], 0.003), [g["strike"] for g in live if g["kind"] != "FUT"],
                                  STRIKE_STEP.get(underlying, 50))
            rows = []
            for s in levels:
                money, fees = [], []
                for j, when in enumerate(moments):
                    final = j == len(moments) - 1
                    total, cost = realised, paid
                    for g in live:
                        value, qty = worth(g, s, when, final and bool(near)), g["open"] * unit
                        total += g["sign"] * (value - g["entry"]) * qty
                        cost += (exercise_fee(g["kind"], g["sign"], qty, value) if g["years"] <= 0 or (final and g["expiry"] == end)
                                 else order_fee(g["kind"], sell if g["sign"] > 0 else buy, qty, value, exchange))
                    money.append(round(total, 2))
                    fees.append(round(cost, 2))
                rows.append({"spot": s, "pnl": money, "charges": fees})
            return {"columns": [{"at": when.strftime("%Y-%m-%dT%H:%M"), "low": round(spot * math.exp(-sd), 2),
                                 "high": round(spot * math.exp(sd), 2)} for when, sd in zip(moments, ends, strict=True)], "rows": rows}

        strikes = sorted({g["strike"] for g in live if g["kind"] != "FUT"})
        horizon = max(t_near, 1 / 365)
        reach = max(4 * spot * atm_vol * math.sqrt(horizon), 0.03 * spot, 2 * STRIKE_STEP.get(underlying, 50))
        low = max(min(strikes + [spot]) - reach, 1.0)
        high = max(strikes + [spot]) + reach
        grid = sorted(set(np.linspace(low, high, points).round(2).tolist()) | set(strikes) | {round(spot, 2)})
        expiry_curve = [pnl(s, None, True) for s in grid] if live else [realised] * len(grid)
        target_curve = [pnl(s, target, False) for s in grid] if live else [realised] * len(grid)
        breakevens = find_breakevens(grid, expiry_curve)
        flat = max(expiry_curve) - min(expiry_curve) < FLAT_RUPEES
        max_profit = max_loss = None
        unlimited_profit = unlimited_loss = False
        max_profit_at = None                   # "zero" / "far": the best result only comes at an extreme index level
        if live:
            far_up = high * 4
            slope = (pnl(far_up, None, True) - pnl(far_up * 0.99, None, True)) / (far_up * 0.01)
            unlimited_profit, unlimited_loss = slope > 1e-3 * unit, slope < -1e-3 * unit
            finite = expiry_curve + [pnl(0.01, None, True), pnl(far_up, None, True)]
            max_profit = None if unlimited_profit else max(finite)
            max_loss = None if unlimited_loss else min(finite)
            if max_profit is not None and max_profit > max(expiry_curve) + FLAT_RUPEES:
                max_profit_at = "zero" if finite[-2] >= finite[-1] else "far"
        # Max loss is fixed only when nothing outlives the first expiry. Legs that do (a calendar, a diagonal) are
        # still worth time value on that day, priced at today's IV, so the floor moves with IV. Stress it.
        crush = min(max(float(iv_crush or 0), 0.0), 30.0)
        outlives = [g for g in open_options if g["expiry"] > near] if near else []
        iv_risk = {"fixed": not outlives, "crush_pts": crush}
        if outlives and max_loss is not None:
            extremes = [0.01, high * 4]

            def floor(extra: float | None) -> float:
                return min(pnl(s, None, True, extra) for s in grid + extremes)

            down, up = (floor(-crush / 100), floor(crush / 100)) if crush else (max_loss, max_loss)
            no_time = floor(None)                  # the later legs keep only their intrinsic value
            worst = min(max_loss, down, up)
            iv_risk.update(max_loss_iv_down=round(down, 2), max_loss_iv_up=round(up, 2),
                           max_loss_no_time_value=round(no_time, 2), worst=round(worst, 2),
                           legs=sorted({g["expiry"].isoformat() for g in outlives}))
        pop = None
        if live and t_near > 0 and not flat:
            sd = atm_vol * math.sqrt(t_near)
            mu = math.log(spot) + (RATE - atm_vol * atm_vol / 2) * t_near

            def below(x):
                return 0.0 if x <= 0 else 0.5 * (1 + math.erf((math.log(x) - mu) / (sd * math.sqrt(2))))

            edges = [0.0] + breakevens + [math.inf]
            total = 0.0
            for a, b in zip(edges, edges[1:], strict=False):
                mid = (a + b) / 2 if b != math.inf else max(a * 1.5, high * 1.5)
                if pnl(max(mid, 0.01), None, True) > 0:
                    total += (1.0 if b == math.inf else below(b)) - below(a)
            pop = round(total * 100, 2)
        t_band = max(_years(moment, near) if near else 0.0, _years(moment, target.date()) if target > moment else 0.0)
        sigma_levels = []
        if t_band > 0:
            sd = atm_vol * math.sqrt(t_band)
            sigma_levels = [{"k": k, "level": round(spot * math.exp(k * sd), 2)} for k in (-2, -1, 1, 2)]
        greeks_legs = []
        totals = dict.fromkeys(("delta", "gamma", "theta", "vega"), 0.0)
        for g in valued:
            if g["kind"] == "FUT":
                gk = {"delta": 1.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0}
            else:
                gk = bs_greeks(spot, g["strike"], g["years"], g["iv"] or fallback, g["kind"])
            q = g["sign"] * g["open"] * unit
            row = {k: round(gk[k] * q, 2) for k in totals}
            for k in totals:
                totals[k] += row[k]
            greeks_legs.append({"id": g["id"], "per_unit": {k: round(gk[k], 4) for k in totals}, **row})
        margin_legs = [{"action": g["sign"], "type": g["kind"], "strike": g["strike"], "ratio": g["open"], "entry": g["ltp"],
                        "years": _years(moment, g["expiry"])} for g in live]
        parts = position_margin(margin_legs, spot, unit, self.margin_pct, underlying)
        margin = parts["total"]
        net = sum(-g["sign"] * g["entry"] * g["open"] * unit for g in live)
        current = realised + unrealised
        projected = pnl(ref, target, False) if live else realised
        # The base for every %: the Est. margin shown in the panel (for a buy-only position that is the premium
        # paid). Not net premium, which for a hedged position can be a few rupees (₹19 net showed P&L 4,000%).
        invested = margin or abs(net) or 1.0
        rr = None
        # Risk : reward uses the best result the index can plausibly reach by the near expiry (±3 standard
        # deviations, at least ±3%), not one that needs it to fall to zero.
        band = max(3 * atm_vol * math.sqrt(max(t_near, 1 / 365)), 0.03)
        likely = [p for s, p in zip(grid, expiry_curve, strict=True) if spot * math.exp(-band) <= s <= spot * math.exp(band)]
        max_profit_likely = max(likely) if live and likely else max_profit
        if flat:
            max_profit = max_loss = max_profit_likely = max_profit_at = None
            iv_risk = {"fixed": iv_risk["fixed"], "crush_pts": crush}
        if "worst" in iv_risk:                     # same base as Max loss %, so the two percentages compare
            iv_risk["worst_pct"] = round(iv_risk["worst"] / invested * 100, 1)
        if max_profit is not None and max_loss is not None and max_loss < 0 and max_profit_likely is not None:
            rr = round(max(max_profit_likely, 0.0) / -max_loss, 2)
        # With no fixed limit on the loss or the profit there is no true ratio: count it within a move of the index,
        # or against the person's own stoploss (see simstrategies).
        rr_counted = None
        if basis and live and t_near > 0 and not flat:
            sd_near = atm_vol * math.sqrt(t_near)
            ends = [spot * math.exp(-basis["move"] * sd_near), spot * math.exp(basis["move"] * sd_near)]
            inside = [pnl(s, None, True) for s in ends + [k for k in strikes if ends[0] < k < ends[1]]]
            if basis["kind"] == "stop" and basis["open_risk"]:
                risk = basis["amount"]
            else:
                risk = -min(inside) if basis["open_risk"] or max_loss is None else -max_loss
            best = max(inside)
            rr_counted = {**basis, "low": round(ends[0], 2), "high": round(ends[1], 2), "profit": round(best, 2),
                          "loss": round(risk, 2), "rr": round(best / risk, 2) if best > 0 and risk > 0 else None}
        legs_out = []
        for g in valued:
            delta = None
            if g["kind"] == "FUT":
                delta = 1.0
            elif g["iv"] and g["years"] > 0:
                delta = bs_delta(spot, g["strike"], g["years"], g["iv"], g["kind"])
            legs_out.append({
                "id": g["id"], "ltp": round(g["ltp"], 2), "src": g["src"], "iv": None if not g["iv"] else round(g["iv"] * 100, 1),
                "delta": None if delta is None else round(delta, 2), "open": g["open"], "closed": g["closed"],
                "entered": g["entered"], "qty": g["open"] * unit,
                "pnl": round(g["sign"] * (g["ltp"] - g["entry"]) * g["open"] * unit
                             + sum(g["sign"] * (x["price"] - g["entry"]) * x["lots"] * unit for x in g["exits"] if x["at"] <= moment), 2),
                "booked": round(sum(g["sign"] * (x["price"] - g["entry"]) * x["lots"] * unit for x in g["exits"] if x["at"] <= moment), 2)})
        table = []
        step_size = STRIKE_STEP.get(underlying, 50)
        centre = round(ref / step_size) * step_size
        for i in range(-10, 11):
            s = centre + i * step_size * 2
            if s > 0:
                table.append({"spot": s, "target": round(pnl(s, target, False), 2) if live else round(realised, 2),
                              "expiry": round(pnl(s, None, True), 2) if live else round(realised, 2)})
        return {
            "underlying": underlying, "at": moment.strftime("%Y-%m-%dT%H:%M"), "target_at": target.strftime("%Y-%m-%dT%H:%M"),
            "spot": round(spot, 2), "ref_spot": round(ref, 2), "lot_size": lot, "multiplier": mult,
            "near_expiry": None if near is None else near.isoformat(),
            "pnl": round(current, 2), "pnl_pct": round(current / invested * 100, 2), "booked": round(realised, 2),
            "projected": round(projected, 2),
            "max_profit": None if max_profit is None else round(max_profit, 2),
            "max_loss": None if max_loss is None else round(max_loss, 2),
            "max_profit_at": max_profit_at, "invested": round(invested, 2),
            "max_profit_likely": None if max_profit_likely is None or unlimited_profit else round(max_profit_likely, 2),
            "likely_range": [round(spot * math.exp(-band), 2), round(spot * math.exp(band), 2)] if live else None,
            "max_profit_pct": None if max_profit is None else round(max_profit / invested * 100, 1),
            "max_loss_pct": None if max_loss is None else round(max_loss / invested * 100, 1),
            "unlimited_profit": unlimited_profit, "unlimited_loss": unlimited_loss, "rr": rr, "pop": pop,
            "rr_counted": rr_counted,
            "net": round(net, 2), "credit": net > 0, "margin": round(margin, 2),
            "margin_parts": {k: round(parts[k], 2) for k in ("span", "exposure", "premium")},
            "breakevens": [round(b, 2) for b in breakevens], "flat": flat, "sigma": sigma_levels, "atm_iv": round(atm_vol * 100, 2),
            "payoff": [{"spot": s, "expiry": round(e, 2), "target": round(t, 2)}
                       for s, e, t in zip(grid, expiry_curve, target_curve, strict=True)],
            "legs": legs_out, "greeks": {"legs": greeks_legs, "total": {k: round(v, 2) for k, v in totals.items()}},
            "target_table": table,
            "model_legs": sum(1 for g in valued if g["src"] == "model"),
            "iv_risk": iv_risk,
            "day_table": by_day() if day_table and live and not flat else None,
        }

    # ---- ready-made strategies

    def _strategy_table(self, underlying: str, moment: pd.Timestamp, expiry: date, spot: float, atm: float) -> Table:
        """Every strike the picker may use, priced as the chain prices them."""
        step = STRIKE_STEP.get(underlying, 50)
        fallback, _ = self.base_vol(moment)
        centre = round(spot / step) * step
        frame = self.frame(underlying, moment, expiry, spot, [centre + i * step for i in range(-KITE_STRIKES, KITE_STRIKES + 1)])
        if frame["years"] <= 0:
            raise ValueError("This expiry is over at this minute. Pick a later expiry.")
        fallback = self._fallbacks(underlying, moment, {expiry: frame}, spot, fallback)[expiry]
        # A far expiry's expected move spans many strikes: use every 2nd, 4th or 10th so the picker still reaches past it.
        expected = spot * self.sigma(frame, atm, fallback) * math.sqrt(frame["years"])
        every = next((m for m in (1, 2, 4) if 2.2 * expected <= MAX_DISTANCE * step * m), 10)
        price = {k: np.full(2 * MAX_STRIKES + 1, np.nan) for k in ("CE", "PE")}
        iv = {k: np.full(2 * MAX_STRIKES + 1, np.nan) for k in ("CE", "PE")}
        for i in range(-MAX_STRIKES, MAX_STRIKES + 1):
            strike = float(atm + i * step * every)
            if strike <= 0:
                continue
            for kind in ("CE", "PE"):
                p = self.price(underlying, moment, expiry, strike, kind, spot, frame, fallback)
                if p["price"] and p["price"] > 0:
                    price[kind][i + MAX_STRIKES] = round(p["price"], 2)
                    iv[kind][i + MAX_STRIKES] = p["iv"] or fallback
        return Table(float(atm), float(step * every), spot, frame["years"], price, iv).clean()

    def build_strategy(self, underlying: str, at, expiry: str, strategy: str, rr: float | None = None, basis: dict | None = None,
                       atm: float | None = None, lot_size: int | None = None, multiplier: int = 1, params: dict | None = None) -> dict:
        """The legs of a ready-made strategy at ``at``, with strikes chosen for a risk : reward of 1 : ``rr``.

        The strikes are searched on the chain's prices; the chosen legs are then priced as positions are (Kite's own
        price of each contract when it is connected) and, if a price moved, searched again with it."""
        underlying = underlying.upper()
        if underlying not in SPOT:
            raise ValueError(f"underlying must be one of {', '.join(SPOT)}")
        plan = STRATEGIES.get(strategy)
        if plan is None:
            raise ValueError("Unknown strategy.")
        if rr is not None and not RR_MIN <= rr <= RR_MAX:
            raise ValueError(f"Risk : reward must be 1 : {RR_MIN:g} to 1 : {RR_MAX:g}.")
        basis = clean_basis(basis) or {"kind": "move", "move": 2.0, "amount": 0.0}
        basis = {**basis, "open_risk": plan.open_risk} if plan.open_risk or plan.open_reward else None
        if basis and not plan.open_risk:
            basis["kind"] = "move"
        if params is not None:
            if not isinstance(params, dict) or set(params) != set(plan.params):
                raise ValueError("Those strikes do not belong to this strategy.")
            params = {k: _int(v, "Strike distance") for k, v in params.items()}
            if any(not plan.params[k][0] <= v <= MAX_DISTANCE for k, v in params.items()):
                raise ValueError("Those strikes are too far from the index.")
        moment = snap(parse_at(at), self.holidays(), self.now())
        spot, _ = self.spot_at(underlying, moment)
        if not spot:
            raise ValueError(f"No {underlying} prices for {moment:%d %b %Y}.")
        try:
            chosen = date.fromisoformat(str(expiry))
        except ValueError:
            raise ValueError("Pick an expiry.") from None
        if chosen not in self.expiries(underlying, moment):
            raise ValueError("That expiry is not listed on this day. Pick one from the chain.")
        step = STRIKE_STEP.get(underlying, 50)
        centre = round(spot / step) * step
        if atm and abs(atm - spot) <= 0.05 * spot:          # the chain's ATM (spot, futures or synthetic futures)
            centre = round(atm / step) * step
        lot = int(lot_size or self.lot_size(underlying))
        mult = max(1, min(int(multiplier or 1), 100))
        if lot < 1:
            raise ValueError("Lot size must be 1 or more.")
        table = self._strategy_table(underlying, moment, chosen, spot, centre)
        fallback, _ = self.base_vol(moment)
        tried: dict = {}
        found = None
        for _ in range(STRATEGY_ROUNDS):
            got = pick(plan, table, rr, basis, lot * mult, params)
            if got is None:
                break
            found = got
            key = tuple(got["best"]["params"].items())
            if key in tried:
                break
            legs = [{**g, "id": str(i), "sign": 1 if g["side"] == "B" else -1, "expiry": chosen, "entry": g["price"],
                     "entry_at": moment, "exits": [], "on": True} for i, g in enumerate(got["best"]["legs"])]
            moved = False
            for g, v in zip(legs, self._value_legs(underlying, moment, legs, spot, fallback), strict=True):
                g["entry"] = round(v["ltp"], 2)
                if abs(g["entry"] - g["price"]) > 0.005:
                    moved = True
                    table.price[g["kind"]][g["offset"] + MAX_STRIKES] = g["entry"]
                    if v["iv"]:
                        table.iv[g["kind"]][g["offset"] + MAX_STRIKES] = v["iv"]
            tried[key] = (got, legs)
            if not moved:
                break
        if not tried or found is None:
            raise ValueError(f"No {plan.name} strikes have both a possible profit and a possible loss at these prices"
                             + (". Try a bigger move, a later expiry or an earlier time." if basis else ". Try a later expiry or an earlier time."))
        best = None
        for got, legs in tried.values():
            sent = [{"id": uuid.uuid4().hex[:8], "side": g["side"], "lots": g["lots"], "kind": g["kind"], "strike": g["strike"],
                     "expiry": chosen.isoformat(), "entry": g["entry"], "entry_at": moment.strftime("%Y-%m-%dT%H:%M"), "exits": [],
                     "on": True} for g in legs]
            r = self.analyse(underlying, moment.strftime("%Y-%m-%dT%H:%M"), sent, lot_size=lot, multiplier=mult, risk_basis=basis)
            reached = r["rr_counted"]["rr"] if basis and r["rr_counted"] else r["rr"]
            miss = abs(math.log(reached / rr)) if rr and reached else math.inf if rr else 0.0
            if best is None or miss < best["miss"]:
                best = {"miss": miss, "legs": sent, "rr": reached, "pop": r["pop"], "got": got}
        others = [{"params": o["params"], "rr": o["rr"], "pop": o["pop"],
                   "strikes": [f"{'+' if g['side'] == 'B' else '-'}{g['lots']} {g['strike']:.0f} {g['kind']}" for g in o["legs"]]}
                  for o in best["got"]["others"]]
        close = not rr or best["miss"] <= math.log(1 + STRATEGY_NEAR)
        note = ""
        if not close:
            shown = "no ratio" if not best["rr"] else f"1 : {best['rr']:g}"
            note = (f"{plan.name} always uses the at-the-money strike, so its ratio cannot be chosen. It is {shown} here."
                    if not plan.params else f"1 : {rr:g} is not possible at these prices. The closest is {shown}.")
            if plan.open_risk and basis["kind"] == "move" and best["rr"] and best["rr"] < rr:
                note += " Count the loss at your own stoploss to reach a higher one."
        return {"strategy": plan.key, "name": plan.name, "asked": rr, "rr": best["rr"], "pop": best["pop"], "basis": basis,
                "met": close, "note": note, "legs": best["legs"], "others": others, "params": best["got"]["best"]["params"]}

    def mtm(self, underlying: str, at, legs, lot_size: int | None = None, multiplier: int = 1, points: int = 150,
            step: int = 0) -> dict:
        """The position's P&L from its first entry to ``at``, at up to ``points`` evenly spaced trading minutes, or
        every ``step`` minutes (1 to 60) when given, at most ``MTM_MAX_POINTS`` of them."""
        underlying = underlying.upper()
        holidays, now = self.holidays(), self.now()
        moment = snap(parse_at(at), holidays, now)
        legs = [g for g in check_legs(legs) if g["on"]]
        if not legs:
            return {"points": []}
        unit = int(lot_size or self.lot_size(underlying)) * max(1, min(int(multiplier or 1), 100))
        start = min(g["entry_at"] for g in legs)
        if start >= moment:
            return {"points": []}
        minutes = []
        day = start.date()
        while day <= moment.date() and len(minutes) < 20000:
            if is_trading(day, holidays):
                first = minute_of(start) if day == start.date() else OPEN_MIN
                last = minute_of(moment) if day == moment.date() else LAST_MIN
                minutes += [pd.Timestamp(day) + pd.Timedelta(minutes=m) for m in range(first, last + 1)]
            day += timedelta(days=1)
        step = max(0, min(int(step or 0), 60))
        every = max(step, math.ceil(len(minutes) / MTM_MAX_POINTS)) if step else max(1, math.ceil(len(minutes) / points))
        chosen = minutes[::every]
        if chosen[-1] != minutes[-1]:
            chosen.append(minutes[-1])
        out = []
        for stamp in chosen:
            spot, _ = self.spot_at(underlying, stamp)
            if not spot:
                continue
            fallback, _ = self.base_vol(stamp)
            valued = self._value_legs(underlying, stamp, legs, spot, fallback, kite=True)
            total = sum(g["sign"] * (x["price"] - g["entry"]) * x["lots"] * unit
                        for g in valued for x in g["exits"] if g["entered"] and x["at"] <= stamp)
            total += sum(g["sign"] * (g["ltp"] - g["entry"]) * g["open"] * unit for g in valued if g["open"] > 0)
            out.append({"at": stamp.strftime("%Y-%m-%dT%H:%M"), "pnl": round(total, 2), "spot": round(spot, 2)})
        return {"points": out, "every": every}

    def straddle(self, underlying: str, at, step: int = 5, expiry: str | None = None) -> dict:
        """The at-the-money straddle (call + put at the strike nearest the index) through the chosen day, from the
        open to ``at``, every ``step`` minutes. The strike follows the index, so this is the rolling straddle."""
        underlying = underlying.upper()
        if underlying not in SPOT:
            raise ValueError(f"underlying must be one of {', '.join(SPOT)}")
        holidays, now = self.holidays(), self.now()
        moment = snap(parse_at(at), holidays, now)
        step = max(1, min(int(step or 5), 60))
        listed = self.expiries(underlying, moment)
        chosen = date.fromisoformat(expiry) if expiry else (listed[0] if listed else None)
        if chosen is None:
            raise ValueError(f"No {underlying} expiry found for {moment:%d %b %Y}.")
        if chosen < moment.date():
            raise ValueError("That expiry is over on the chosen day.")
        gap = STRIKE_STEP.get(underlying, 50)
        day = pd.Timestamp(moment.date())
        opened = (day + pd.Timedelta(minutes=OPEN_MIN)).strftime("%Y-%m-%dT%H:%M")
        out = []
        for m in range(OPEN_MIN, minute_of(moment) + 1, step):
            stamp = day + pd.Timedelta(minutes=m)
            spot, _ = self.spot_at(underlying, stamp)
            if not spot:
                continue
            atm = round(spot / gap) * gap
            legs = check_legs([{"id": k, "side": "B", "lots": 1, "kind": k, "strike": atm, "expiry": chosen.isoformat(),
                                "entry": 0, "entry_at": opened} for k in ("CE", "PE")])
            fallback, _ = self.base_vol(stamp)
            ce, pe = self._value_legs(underlying, stamp, legs, spot, fallback, kite=True)
            out.append({"at": stamp.strftime("%Y-%m-%dT%H:%M"), "spot": round(spot, 2), "strike": atm,
                        "ce": round(ce["ltp"], 2), "pe": round(pe["ltp"], 2), "straddle": round(ce["ltp"] + pe["ltp"], 2),
                        "model": ce["src"] == "model" or pe["src"] == "model"})
        return {"underlying": underlying, "expiry": chosen.isoformat(), "every": step, "points": out}

    def as_strategy(self, underlying: str, legs) -> dict:
        """The simulator's positions as an option strategy for Backtest and Algos: each strike as steps from the
        at-the-money strike at the first entry minute, the expiry as "this one / N ahead" (weekly or monthly) and
        "the expiry after" for a second expiry, the entry time of the first position and the exit time of the last."""
        underlying = underlying.upper()
        if underlying not in SPOT:
            raise ValueError(f"underlying must be one of {', '.join(SPOT)}")
        legs = [g for g in check_legs(legs) if g["on"]]
        if not legs:
            raise ValueError("Add a position first.")
        holidays, now = self.holidays(), self.now()
        start = snap(min(g["entry_at"] for g in legs), holidays, now)
        spot, _ = self.spot_at(underlying, start)
        if not spot:
            raise ValueError(f"No {underlying} prices for {start:%d %b %Y %H:%M}.")
        gap = STRIKE_STEP.get(underlying, 50)
        atm = round(spot / gap) * gap
        listed = self.expiries(underlying, start)
        options = [g for g in legs if g["kind"] != "FUT"]
        dates = sorted({g["expiry"] for g in options})
        notes = []
        if len(dates) > 2:
            raise ValueError("A backtest can trade two expiries at most (the chosen one and the one after). "
                             "Your positions use " + ", ".join(f"{d:%d %b}" for d in dates) + ".")
        weekly_ok = underlying in ("NIFTY", "SENSEX")
        monthly = [d for d in listed if _is_monthly(d, listed)]
        kind, ahead = ("weekly" if weekly_ok else "monthly"), 0
        if dates:
            near = dates[0]
            if weekly_ok and near in listed and near != listed[0] and near in monthly and monthly.index(near) <= 3:
                kind, ahead = "monthly", monthly.index(near)
            elif weekly_ok and near in listed and listed.index(near) <= 3:
                kind, ahead = "weekly", listed.index(near)
            elif near in monthly and monthly.index(near) <= 3:
                kind, ahead = "monthly", monthly.index(near)
            else:
                raise ValueError(f"The {near:%d %b} expiry is too far out: a backtest picks this expiry or up to 3 "
                                 f"{'weekly or monthly' if weekly_ok else 'monthly'} expiries ahead.")
            if len(dates) == 2:
                series = listed if kind == "weekly" else monthly
                after = series[series.index(near) + 1] if series.index(near) + 1 < len(series) else None
                if dates[1] != after:
                    raise ValueError(f"The second expiry ({dates[1]:%d %b}) must be the {kind} expiry right after "
                                     f"{near:%d %b}{f' ({after:%d %b})' if after else ''} for a backtest.")
        out = []
        for g in legs:
            strikes = 0 if g["kind"] == "FUT" else int(round((g["strike"] - atm) / gap))
            out.append({"side": "BUY" if g["sign"] > 0 else "SELL", "type": g["kind"], "strikes": strikes, "lots": g["lots"],
                        "expiry": "far" if g["kind"] != "FUT" and len(dates) == 2 and g["expiry"] == dates[1] else "near"})
        common = math.gcd(*[x["lots"] for x in out])
        for x in out:
            x["lots"] //= common
        if any(x["lots"] > 10 for x in out):
            raise ValueError("A backtest leg can have at most 10 lots for each lot of the strategy. Use fewer lots on the "
                             "biggest position, or the same lots on every position.")
        if any(abs(x["strikes"]) > 60 for x in out):
            raise ValueError("A strike is more than 60 strikes from the money: a backtest cannot use it.")
        if any(g["entry_at"].date() != start.date() for g in legs):
            notes.append("Your positions start on different days: the backtest enters all of them together.")
        later = sorted({g["entry_at"] for g in legs})
        if len(later) > 1:
            notes.append("Your positions start at different minutes: the backtest enters all of them at "
                         f"{start:%H:%M} (Leg settings can give a leg its own entry time).")
        exits = [x["at"] for g in legs for x in g["exits"]]
        closed = all(sum(x["lots"] for x in g["exits"]) == g["lots"] for g in legs)
        last = max(exits) if exits and closed else None
        same_day = last is not None and last.date() == start.date()
        exit_time = last.strftime("%H:%M") if same_day else "15:15"
        if not same_day:
            notes.append("Exit time is set to 15:15 (intraday). Pick Positional to hold to expiry instead.")
        notes.append("A backtest picks strikes from the at-the-money strike each day, not the exact strikes you used: "
                     f"on {start:%d %b} at {start:%H:%M} the index was {spot:,.2f} and ATM {atm:,.0f}.")
        return {"underlying": underlying, "legs": out, "lots": common, "expiry_kind": kind, "expiry_ahead": ahead,
                "entry_time": start.strftime("%H:%M"), "exit_time": exit_time, "mode": "intraday",
                "atm": atm, "spot": round(spot, 2), "at": start.strftime("%Y-%m-%dT%H:%M"), "notes": notes}


def _clock(h: int) -> str:
    return f"{h // 100:02d}:{h % 100:02d}"


def _same_week(a: date, b: date) -> bool:
    return a.isocalendar()[:2] == b.isocalendar()[:2]


def _is_monthly(d: date, expiries: list[date]) -> bool:
    """The last expiry of its month among those listed (and no later one that month by the weekly rule)."""
    same = [x for x in expiries if (x.year, x.month) == (d.year, d.month)]
    return d == max(same) and (d + timedelta(days=7)).month != d.month


def _expiry_label(d: date, expiries: list[date]) -> str:
    monthly = [x for x in expiries if _is_monthly(x, expiries)]
    if monthly and d == monthly[0]:
        return "CM"
    if len(monthly) > 1 and d == monthly[1]:
        return "NM"
    if d == expiries[0]:
        return "NW" if d not in monthly else "CM"
    return ""
