"""Option chain history: NSE's daily F&O bhavcopy for index options, and live chain snapshots from the broker.

Brokers keep no candles for expired option contracts, so the option strategy
backtest used to model every premium. This module keeps real ones:

- **NSE bhavcopy** (end of day). NSE publishes one file per trading day with
  every F&O contract's open, high, low, close, settlement price, open interest
  and contracts traded. Two formats: until July 2024
  ``content/historical/DERIVATIVES/<YYYY>/<MON>/fo<DD><MON><YYYY>bhav.csv.zip``;
  from 8 July 2024 the UDiFF file ``content/fo/BhavCopy_NSE_FO_0_0_0_<YYYYMMDD>_F_0000.csv.zip``.
  ``import_range`` downloads a period day by day, keeps the index options and
  futures of the chosen underlyings (strikes within ``band_pct`` of the near
  future, expiries within ``max_days``) and records each day's outcome, so a
  run that stops resumes where it left off. A missing file (404) on a past
  weekday is a holiday; NSE refusing (403) is an error and is never stored as
  data. NSE blocks many cloud addresses: run it on your own computer, or set
  ``DESK_EXCHANGE_PROXY`` (the client in ``nse.py`` sends every request
  through it).
- **Live snapshots** (intraday, from the day it is switched on). ``Recorder``
  saves every listed expiry of the chosen indices from the broker during the
  session (the near ones each minute, later ones in turn every few minutes):
  last price, bid, ask, open interest, volume and IV.

Everything lives in one SQLite file, ``option_history.db`` in the desk's home
folder. Prices are stored in paise, strikes in paise, dates as YYYYMMDD
integers and snapshot times as YYYYMMDDHHMM (IST).

Command line (from your own computer, or a server with the proxy set)::

    python -m desk.chainhistory import --from 2016-01-01 --to 2026-11-20 --underlyings NIFTY,BANKNIFTY,FINNIFTY
    python -m desk.chainhistory status
"""

from __future__ import annotations

import argparse
import csv
import io
import logging
import sqlite3
import threading
import time
import zipfile
from collections import OrderedDict
from datetime import date, datetime, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)

ARCHIVE = "https://nsearchives.nseindia.com"
UDIFF_FROM = date(2024, 7, 8)          # NSE's first UDiFF-only F&O bhavcopy
DEFAULT_UNDERLYINGS = ("NIFTY", "BANKNIFTY", "FINNIFTY")
INDEX_OPTIONS = ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50")   # NSE index options
# Saturday sessions NSE held as full trading days (Union Budget days, and 20 January 2024). A wrong guess costs one 404.
SPECIAL_SESSIONS = frozenset({date(2020, 2, 1), date(2024, 1, 20), date(2025, 2, 1)})
STOP_AFTER_ERRORS = 5                  # consecutive refusals before an import gives up (blocked address)
MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
RECENT_DAYS = 3                        # a 404 this recent may only mean "not published yet": tried again later

SCHEMA = """
CREATE TABLE IF NOT EXISTS opt (u TEXT, d INTEGER, e INTEGER, k INTEGER, t TEXT, o INTEGER, h INTEGER, l INTEGER,
    c INTEGER, s INTEGER, oi INTEGER, v INTEGER, PRIMARY KEY (u, d, e, k, t)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS fut (u TEXT, d INTEGER, e INTEGER, o INTEGER, h INTEGER, l INTEGER, c INTEGER,
    oi INTEGER, PRIMARY KEY (u, d, e)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS days (d INTEGER PRIMARY KEY, status TEXT, source TEXT, rows INTEGER, note TEXT, at TEXT);
CREATE TABLE IF NOT EXISTS snap (u TEXT, ts INTEGER, e INTEGER, k INTEGER, t TEXT, ltp INTEGER, bid INTEGER,
    ask INTEGER, oi INTEGER, v INTEGER, iv REAL, spot INTEGER, PRIMARY KEY (u, ts, e, k, t)) WITHOUT ROWID;
"""


class Blocked(RuntimeError):
    """NSE refused the downloads: the address is blocked or the network is down."""


def paise(value) -> int:
    text = str(value).strip() if value is not None else ""
    if not text or text in ("-", "nan"):
        return 0
    return int(round(float(text) * 100))


def ymd(day: date) -> int:
    return day.year * 10000 + day.month * 100 + day.day


def from_ymd(value: int) -> date:
    return date(value // 10000, value // 100 % 100, value % 100)


def urls(day: date) -> list[tuple[str, str]]:
    """The bhavcopy addresses for ``day``, the format NSE used then first."""
    mon = MONTHS[day.month - 1]
    old = f"{ARCHIVE}/content/historical/DERIVATIVES/{day:%Y}/{mon}/fo{day:%d}{mon}{day:%Y}bhav.csv.zip"
    new = f"{ARCHIVE}/content/fo/BhavCopy_NSE_FO_0_0_0_{day:%Y%m%d}_F_0000.csv.zip"
    pair = [("udiff", new), ("old", old)]
    return pair if day >= UDIFF_FROM else pair[::-1]


def _csv_text(raw: bytes) -> str:
    if raw[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = [n for n in archive.namelist() if n.lower().endswith(".csv")]
            if not names:
                raise ValueError("the zip holds no CSV")
            raw = archive.read(names[0])
    return raw.decode("utf-8-sig", errors="replace")


def _expiry(text: str) -> int:
    text = text.strip()
    for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%B-%Y", "%d%b%Y"):
        try:
            return ymd(datetime.strptime(text, fmt).date())
        except ValueError:
            continue
    raise ValueError(f"unknown date {text!r}")


def parse(raw: bytes, underlyings, band_pct: float = 15.0, max_days: int = 100) -> dict:
    """One bhavcopy (zip or CSV, either format) to ``{"day", "format", "opt": [...], "fut": [...]}``.

    Option rows: (u, d, e, k, t, o, h, l, c, s, oi, v), prices and strikes in paise. Kept: the index options of
    ``underlyings`` whose expiry is within ``max_days``, whose strike is within ``band_pct`` of the near future and
    that traded or had open interest that day (a strike with neither has only a theoretical price).
    """
    text = _csv_text(raw)
    reader = csv.reader(io.StringIO(text))
    header = [h.strip() for h in next(reader, [])]
    col = {name: i for i, name in enumerate(header)}
    wanted = {u.upper() for u in underlyings}
    if "FinInstrmTp" in col:
        fmt = "udiff"
        f = {"kind": "FinInstrmTp", "sym": "TckrSymb", "exp": "XpryDt", "strike": "StrkPric", "type": "OptnTp",
             "o": "OpnPric", "h": "HghPric", "l": "LwPric", "c": "ClsPric", "s": "SttlmPric", "oi": "OpnIntrst",
             "v": "TtlTradgVol", "day": "TradDt"}
        option_kinds, future_kinds = {"IDO"}, {"IDF"}
    elif "INSTRUMENT" in col:
        fmt = "old"
        f = {"kind": "INSTRUMENT", "sym": "SYMBOL", "exp": "EXPIRY_DT", "strike": "STRIKE_PR", "type": "OPTION_TYP",
             "o": "OPEN", "h": "HIGH", "l": "LOW", "c": "CLOSE", "s": "SETTLE_PR", "oi": "OPEN_INT", "v": "CONTRACTS",
             "day": "TIMESTAMP"}
        option_kinds, future_kinds = {"OPTIDX"}, {"FUTIDX"}
    else:
        raise ValueError("not an NSE F&O bhavcopy (unknown columns)")
    missing = [name for name in f.values() if name not in col]
    if missing:
        raise ValueError(f"bhavcopy lacks columns {', '.join(missing)}")
    idx = {key: col[name] for key, name in f.items()}
    width = max(idx.values()) + 1
    options, futures, day = [], [], None
    for row in reader:
        if len(row) < width:
            continue
        kind, sym = row[idx["kind"]].strip(), row[idx["sym"]].strip().upper()
        if sym not in wanted or kind not in option_kinds | future_kinds:
            continue
        if day is None:
            day = _expiry(row[idx["day"]])
        expiry = _expiry(row[idx["exp"]])
        if kind in future_kinds:
            futures.append((sym, day, expiry, paise(row[idx["o"]]), paise(row[idx["h"]]), paise(row[idx["l"]]),
                            paise(row[idx["c"]]), int(float(row[idx["oi"]] or 0))))
            continue
        kind_text = row[idx["type"]].strip().upper()
        if kind_text not in ("CE", "PE"):
            continue
        options.append((sym, day, expiry, paise(row[idx["strike"]]), kind_text, paise(row[idx["o"]]), paise(row[idx["h"]]),
                        paise(row[idx["l"]]), paise(row[idx["c"]]), paise(row[idx["s"]]),
                        int(float(row[idx["oi"]] or 0)), int(float(row[idx["v"]] or 0))))
    if day is None:
        return {"day": None, "format": fmt, "opt": [], "fut": []}
    near = {}
    for u, _, _e, _, _, _, c, _ in sorted(futures, key=lambda r: r[2]):
        if c > 0:
            near.setdefault(u, c)
    last = ymd(from_ymd(day) + timedelta(days=max_days))
    kept = []
    for r in options:
        if r[2] > last or r[2] < day or (r[10] == 0 and r[11] == 0):     # no trade and no open interest: no price
            continue
        ref = near.get(r[0])
        if ref and abs(r[3] - ref) > ref * band_pct / 100:
            continue
        kept.append(r)
    return {"day": day, "format": fmt, "opt": kept, "fut": futures}


def _http_status(exc: Exception) -> int | None:
    response = getattr(exc, "response", None)
    return getattr(response, "status_code", None)


class ChainHistory:
    """The SQLite store: imports, coverage and lookups. Thread-safe."""

    def __init__(self, path: Path | str, client=None, now=None):
        self.path = Path(path)
        self._client = client
        self._now = now or datetime.now
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        self._cache: OrderedDict = OrderedDict()
        self.job: dict = {"running": False}
        self._stop = threading.Event()

    # -- storage --------------------------------------------------------------------------------------------------

    def _conn(self) -> sqlite3.Connection:
        if self._db is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._db = sqlite3.connect(self.path, check_same_thread=False)
            self._db.executescript(SCHEMA)
            self._db.execute("PRAGMA journal_mode=WAL")
        return self._db

    def exists(self) -> bool:
        return self.path.exists()

    def store(self, parsed: dict, source: str) -> int:
        with self._lock:
            db = self._conn()
            with db:
                db.executemany("INSERT OR REPLACE INTO opt VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", parsed["opt"])
                db.executemany("INSERT OR REPLACE INTO fut VALUES (?,?,?,?,?,?,?,?)", parsed["fut"])
                db.execute("INSERT OR REPLACE INTO days VALUES (?,?,?,?,?,?)",
                           (parsed["day"], "ok", source, len(parsed["opt"]), "", self._now().isoformat(timespec="seconds")))
            self._cache.clear()
        return len(parsed["opt"])

    def _mark(self, day: date, status: str, note: str = "") -> None:
        with self._lock:
            db = self._conn()
            with db:
                db.execute("INSERT OR REPLACE INTO days VALUES (?,?,?,?,?,?)",
                           (ymd(day), status, "", 0, note[:300], self._now().isoformat(timespec="seconds")))

    def done_days(self) -> dict[int, str]:
        with self._lock:
            return dict(self._conn().execute("SELECT d, status FROM days"))

    # -- import ---------------------------------------------------------------------------------------------------

    @property
    def client(self):
        if self._client is None:
            from .nse import NseClient
            self._client = NseClient(gap=1.0, timeout=60.0)
        return self._client

    def _download(self, url: str) -> bytes | None:
        """The file, or None when NSE has none (404). Anything else raises."""
        try:
            return self.client.file(url)
        except Exception as exc:  # noqa: BLE001 - sorted below
            if _http_status(exc) == 404 or isinstance(exc, FileNotFoundError):
                return None
            raise

    def import_day(self, day: date, underlyings=DEFAULT_UNDERLYINGS, band_pct: float = 15.0, max_days: int = 100) -> str:
        """Fetch and store one day. Returns "ok", "none" (no file: a holiday) or "pending" (too recent to tell)."""
        for source, url in urls(day):
            raw = self._download(url)
            if raw is None:
                continue
            parsed = parse(raw, underlyings, band_pct, max_days)
            if parsed["day"] is None:
                raise ValueError(f"{source} bhavcopy for {day} has none of {', '.join(underlyings)}")
            if parsed["day"] != ymd(day):
                raise ValueError(f"the {day} bhavcopy is dated {from_ymd(parsed['day'])}")
            self.store(parsed, source)
            return "ok"
        if (self._now().date() - day).days <= RECENT_DAYS:
            return "pending"
        self._mark(day, "none", "NSE has no bhavcopy for this day (holiday)")
        return "none"

    @staticmethod
    def sessions(start: date, end: date) -> list[date]:
        out, day = [], start
        while day <= end:
            if day.weekday() < 5 or day in SPECIAL_SESSIONS:
                out.append(day)
            day += timedelta(days=1)
        return out

    def import_range(self, start: date, end: date, underlyings=DEFAULT_UNDERLYINGS, band_pct: float = 15.0,
                     max_days: int = 100, retry_errors: bool = True, progress=None) -> dict:
        """Import every weekday from ``start`` to ``end`` not yet done. Stops after ``STOP_AFTER_ERRORS`` refusals
        in a row (raises ``Blocked``) or when ``stop()`` is called."""
        self._stop.clear()
        done = self.done_days()
        todo = [d for d in self.sessions(start, end)
                if done.get(ymd(d)) not in ("ok", "none") and (retry_errors or done.get(ymd(d)) != "error")]
        counts = {"ok": 0, "none": 0, "pending": 0, "error": 0, "todo": len(todo), "skipped": 0}
        streak, last_error = 0, ""
        for n, day in enumerate(todo, 1):
            if self._stop.is_set():
                counts["stopped"] = True
                break
            try:
                outcome = self.import_day(day, underlyings, band_pct, max_days)
                counts[outcome] += 1
                streak = 0
            except Exception as exc:  # noqa: BLE001 - recorded per day; a run of them means a block
                last_error = f"{type(exc).__name__}: {str(exc)[:200]}"
                status = _http_status(exc)
                self._mark(day, "error", last_error)
                counts["error"] += 1
                # A bad file is that day's problem; refusals and network failures in a row mean we are blocked.
                if not isinstance(exc, (ValueError, zipfile.BadZipFile)) or status in (401, 403):
                    streak += 1
                if streak >= STOP_AFTER_ERRORS:
                    raise Blocked(f"NSE refused {streak} days in a row (last: {last_error}). NSE blocks many cloud "
                                  "and data-centre addresses: run the import on your own computer, or set "
                                  "DESK_EXCHANGE_PROXY to a proxy on an Indian home connection.") from exc
            if progress:
                progress(n, len(todo), day, counts)
        counts["last_error"] = last_error
        return counts

    def stop(self) -> None:
        self._stop.set()

    def start_import(self, start: date, end: date, underlyings=DEFAULT_UNDERLYINGS, **kwargs) -> dict:
        """Run ``import_range`` on a background thread; ``job`` shows its progress."""
        with self._lock:
            if self.job.get("running"):
                raise ValueError("An import is already running.")
            self.job = {"running": True, "start": start.isoformat(), "end": end.isoformat(),
                        "underlyings": list(underlyings), "done": 0, "total": None, "day": None, "counts": {},
                        "error": None, "started": self._now().isoformat(timespec="seconds"), "finished": None}

        def progress(n, total, day, counts):
            self.job.update(done=n, total=total, day=day.isoformat(), counts=dict(counts))

        def run():
            try:
                counts = self.import_range(start, end, underlyings, progress=progress, **kwargs)
                self.job.update(counts=counts)
            except Exception as exc:  # noqa: BLE001 - shown on the page
                logger.warning("option history import stopped: %s", exc)
                self.job.update(error=str(exc))
            finally:
                self.job.update(running=False, finished=self._now().isoformat(timespec="seconds"))

        threading.Thread(target=run, name="chain-history-import", daemon=True).start()
        return self.job

    # -- coverage -------------------------------------------------------------------------------------------------

    def status(self) -> dict:
        if not self.exists():
            return {"underlyings": [], "days": {}, "snapshots": [], "size_mb": 0.0, "job": self.job}
        with self._lock:
            db = self._conn()
            cover = [{"underlying": u, "first": str(from_ymd(a)), "last": str(from_ymd(b)), "days": n, "rows": r}
                     for u, a, b, n, r in db.execute(
                         "SELECT u, MIN(d), MAX(d), COUNT(DISTINCT d), COUNT(*) FROM opt GROUP BY u ORDER BY u")]
            days = dict(db.execute("SELECT status, COUNT(*) FROM days GROUP BY status"))
            errors = [{"day": str(from_ymd(d)), "note": note} for d, note in
                      db.execute("SELECT d, note FROM days WHERE status='error' ORDER BY d DESC LIMIT 5")]
            # Each step below is one index lookup; a GROUP BY would read every saved price (millions of rows a
            # month) while holding the lock the recorder needs.
            names = [u for (u,) in db.execute(
                "WITH RECURSIVE n(u) AS (SELECT MIN(u) FROM snap UNION ALL "
                "SELECT (SELECT MIN(u) FROM snap WHERE u > n.u) FROM n WHERE n.u IS NOT NULL) "
                "SELECT u FROM n WHERE u IS NOT NULL")]
            snaps = []
            for u in names:
                a, b, n = db.execute(
                    "WITH RECURSIVE t(ts) AS (SELECT MIN(ts) FROM snap WHERE u=:u UNION ALL "
                    "SELECT (SELECT MIN(ts) FROM snap WHERE u=:u AND ts > t.ts) FROM t WHERE t.ts IS NOT NULL) "
                    "SELECT MIN(ts), MAX(ts), COUNT(ts) FROM t", {"u": u}).fetchone()
                snaps.append({"underlying": u, "first": _stamp_text(a), "last": _stamp_text(b), "snapshots": n})
        size = sum(p.stat().st_size for p in self.path.parent.glob(self.path.name + "*") if p.is_file())
        return {"underlyings": cover, "days": days, "errors": errors, "snapshots": snaps,
                "size_mb": round(size / 2**20, 1), "job": self.job}

    def covers(self, underlying: str, start: date, end: date) -> int:
        """Trading days of ``underlying`` stored between ``start`` and ``end``."""
        if not self.exists():
            return 0
        with self._lock:
            row = self._conn().execute("SELECT COUNT(DISTINCT d) FROM opt WHERE u=? AND d BETWEEN ? AND ?",
                                       (underlying, ymd(start), ymd(end))).fetchone()
            snaps = self._conn().execute("SELECT COUNT(*) FROM snap WHERE u=? AND ts BETWEEN ? AND ?",
                                         (underlying, ymd(start) * 10000, ymd(end) * 10000 + 2359)).fetchone()
        return int(row[0] or 0) + (1 if snaps and snaps[0] else 0)

    # -- lookups for the backtest ---------------------------------------------------------------------------------

    def _day(self, underlying: str, day: int) -> dict:
        key = ("eod", underlying, day)
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
            rows = self._conn().execute("SELECT e, k, t, o, h, l, c, s, oi, v FROM opt WHERE u=? AND d=?",
                                        (underlying, day)).fetchall()
            value = {(r[0], r[1], r[2]): r[3:] for r in rows}
            self._cache[key] = value
            while len(self._cache) > 64:
                self._cache.popitem(last=False)
            return value

    def expiries(self, underlying: str, day: date) -> list[date]:
        """Every expiry NSE listed for ``underlying`` on ``day`` (within the stored band), soonest first."""
        return [from_ymd(e) for e in sorted({e for e, _, _ in self._day(underlying, ymd(day))})]

    def eod(self, underlying: str, day: date, expiry: date, strike: float, kind: str) -> dict | None:
        """The day's bhavcopy row in rupees: open, high, low, close, settle, oi, volume (contracts)."""
        row = self._day(underlying, ymd(day)).get((ymd(expiry), int(round(strike * 100)), kind))
        if row is None:
            return None
        first, high, low, close, settle, oi, volume = row
        return {"open": first / 100, "high": high / 100, "low": low / 100, "close": close / 100, "settle": settle / 100,
                "oi": oi, "volume": volume}

    def _snaps(self, underlying: str, day: int, expiry: int) -> dict:
        """One expiry's recorded prices of one day, by (strike in paise, CE/PE): [(HHMM, rupees)], oldest first."""
        key = ("snap", underlying, day, expiry)
        with self._lock:
            if key in self._cache:
                return self._cache[key]
            rows = self._conn().execute(
                "SELECT ts, k, t, ltp, bid, ask, oi, v FROM snap WHERE u=? AND ts BETWEEN ? AND ? AND e=?",
                (underlying, day * 10000, day * 10000 + 2359, expiry)).fetchall()
            out: dict = {}
            for ts, k, t, ltp, bid, ask, oi, volume in rows:
                price = fair_price(ltp, bid, ask, oi, volume)
                if price:
                    out.setdefault((k, t), []).append((ts % 10000, price / 100))
            for series in out.values():
                series.sort()
            self._cache[key] = out
            while len(self._cache) > 64:
                self._cache.popitem(last=False)
            return out

    def has_snapshots(self, underlying: str, day: date) -> bool:
        """Whether any live price of ``underlying`` was recorded on ``day``."""
        if not self.exists():
            return False
        with self._lock:
            return self._conn().execute("SELECT 1 FROM snap WHERE u=? AND ts BETWEEN ? AND ? LIMIT 1",
                                        (underlying, ymd(day) * 10000, ymd(day) * 10000 + 2359)).fetchone() is not None

    def snapshot(self, underlying: str, moment: datetime, expiry: date, strike: float, kind: str,
                 within_minutes: int = 10) -> float | None:
        """The last recorded price at or before ``moment`` (IST wall clock), if no older than ``within_minutes``."""
        series = self._snaps(underlying, ymd(moment.date()), ymd(expiry)).get((int(round(strike * 100)), kind))
        if not series:
            return None
        hhmm = moment.hour * 100 + moment.minute
        best = None
        for at, price in series:
            if at > hhmm:
                break
            best = (at, price)
        if best is None:
            return None
        gap = (hhmm // 100 * 60 + hhmm % 100) - (best[0] // 100 * 60 + best[0] % 100)
        return best[1] if gap <= within_minutes else None

    def oi_snapshots(self, underlying: str, day: date, expiry: str) -> list[tuple]:
        """(time YYYYMMDDHHMM, strike in paise, CE/PE, open interest) of one day's recorded snapshots, oldest first."""
        if not self.exists():
            return []
        d = ymd(day)
        with self._lock:
            return self._conn().execute(
                "SELECT ts, k, t, oi FROM snap WHERE u=? AND e=? AND ts BETWEEN ? AND ? ORDER BY ts",
                (underlying, int(expiry.replace("-", "")), d * 10000, d * 10000 + 2359)).fetchall()

    # -- live snapshots -------------------------------------------------------------------------------------------

    def record(self, underlying: str, moment: datetime, expiry: str, chain: dict) -> int:
        """Store one ``options.build_chain`` result taken at ``moment`` (IST)."""
        ts = int(moment.strftime("%Y%m%d%H%M"))
        e = int(expiry.replace("-", ""))
        spot = paise(chain.get("spot"))
        rows = []
        for line in chain.get("rows") or []:
            for kind in ("CE", "PE"):
                x = line.get(kind)
                if not x or not x.get("ltp"):
                    continue
                rows.append((underlying, ts, e, paise(line["strike"]), kind, paise(x["ltp"]), paise(x.get("bid")),
                             paise(x.get("ask")), int(x.get("oi") or 0), int(x.get("volume") or 0), x.get("iv"), spot))
        with self._lock:
            db = self._conn()
            with db:
                db.executemany("INSERT OR REPLACE INTO snap VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            self._cache.pop(("snap", underlying, ts // 10000, e), None)
        return len(rows)

    def prune_snapshots(self, before: date) -> int:
        """Delete the saved minute prices of days before ``before``; how many rows went."""
        cutoff = ymd(before) * 10000
        with self._lock:
            db = self._conn()
            with db:
                gone = db.execute("DELETE FROM snap WHERE ts < ?", (cutoff,)).rowcount
            self._cache.clear()
        return int(gone or 0)

    def snapshot_rows(self, underlying: str, day: date) -> list[dict]:
        """Every saved minute price of one index on one day, oldest first, in rupees."""
        lo = ymd(day) * 10000
        with self._lock:
            rows = self._conn().execute(
                "SELECT ts, e, k, t, ltp, bid, ask, oi, v, iv, spot FROM snap WHERE u=? AND ts BETWEEN ? AND ? "
                "ORDER BY ts, e, k, t", (underlying, lo, lo + 2359)).fetchall()
        rupees = lambda x: None if x is None else x / 100  # noqa: E731
        return [{"time": _stamp_text(ts), "expiry": f"{str(e)[:4]}-{str(e)[4:6]}-{str(e)[6:]}", "strike": k / 100,
                 "type": t, "price": rupees(ltp), "bid": rupees(bid), "ask": rupees(ask), "oi": oi, "volume": v,
                 "iv": iv, "index": rupees(spot)} for ts, e, k, t, ltp, bid, ask, oi, v, iv, spot in rows]


def fair_price(ltp: int | None, bid: int | None, ask: int | None, oi: int | None, volume: int | None) -> float | None:
    """The price a recorded quote is good for (same unit as given), or None when it says nothing about that minute.

    A far expiry may not trade for days, and its last price is then days old. A last price outside the bid and ask,
    or one with no trade today, gives way to the middle of the two when they are close together; otherwise the
    minute has no real price and the caller models it. A quote with nothing but a last price is taken as it is."""
    if not ltp:
        return None
    if bid and ask and ask >= bid:
        if volume and bid <= ltp <= ask:
            return ltp
        middle = (bid + ask) / 2
        if ask - bid <= max(0.1 * middle, 100):          # 10% apart, or ₹1 on a cheap option
            return middle
        return None
    return ltp if volume or not (bid or ask or oi) else None


def _stamp_text(ts: int | None) -> str | None:
    if not ts:
        return None
    text = str(ts)
    return f"{text[:4]}-{text[4:6]}-{text[6:8]} {text[8:10]}:{text[10:12]}"


class Recorder:
    """Save the live option chain of each index in the ``chain_recorder`` setting every ``chain_recorder_minutes``
    (1 by default) while the market is open and a broker is connected: every listed expiry, ATM ± 20 strikes.

    The near two expiries and the month's expiry are saved each time. The later ones take turns, the longest unsaved
    first, so each is saved within ``chain_recorder_far_minutes`` (5 by default) without a burst of quote calls that
    would crowd out the algos' own. When the broker is slow only one later expiry is saved per round, and when it
    refuses, the later ones pause for ``PAUSE_MINUTES``.

    It runs on its own thread (``start``), so slow quote calls never hold up algo exits; one index failing does not
    stop the others. ``chain_recorder_keep_days`` (0 = always) drops older minutes once a day."""

    WIDTH = 20
    EXPIRIES = 2
    POLL_SECONDS = 5
    SLOW_SECONDS = 15.0          # near expiries taking longer than this: the broker is holding the desk back
    PAUSE_MINUTES = 5

    def __init__(self, history: ChainHistory, kite, derivatives, settings, now=None):
        from . import market
        self.history, self.kite, self.derivatives, self.settings = history, kite, derivatives, settings
        self._now = now or market.now_ist
        self._next: dict[str, datetime] = {}
        self._pruned: str | None = None
        self._far_saved: dict[tuple[str, str], datetime] = {}     # (index, expiry) -> last turn
        self._far_paused: dict[str, tuple[datetime, str]] = {}    # index -> (until, why)
        self.last: dict[str, dict] = {}
        self.state = "starting"
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()

        def loop():
            while not self._stop.wait(self.POLL_SECONDS):
                try:
                    self.tick()
                except Exception:  # noqa: BLE001 - the recorder must keep running
                    logger.exception("option price recorder failed")

        self._thread = threading.Thread(target=loop, name="desk-option-recorder", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def expiries(self, contracts: list[dict], today: str) -> list[str]:
        """The near ``EXPIRIES`` expiries and the monthly one (the last expiry in the nearest expiry's month)."""
        listed = sorted({c["expiry"] for c in contracts if c["expiry"] >= today})
        if not listed:
            return []
        monthly = max(e for e in listed if e[:7] == listed[0][:7])
        return sorted(set(listed[: self.EXPIRIES]) | {monthly})

    def far_turn(self, underlying: str, far: list[str], slow: bool = False) -> list[str]:
        """The later expiries to save this round: the longest unsaved, enough that all are saved in time."""
        if not far:
            return []
        minutes = int(self.settings.get("chain_recorder_minutes") or 1)
        within = max(int(self.settings.get("chain_recorder_far_minutes") or 5), minutes)
        rounds = within // minutes
        count = 1 if slow else -(-len(far) // rounds)
        never = datetime.min
        def age(expiry: str):
            at = self._far_saved.get((underlying, expiry))
            return (at.replace(tzinfo=None) if at else never, expiry)
        return sorted(sorted(far, key=age)[:count])

    def tick(self) -> None:
        from . import market
        underlyings = self.settings.get("chain_recorder") or []
        now = self._now()
        if not underlyings:
            self.state = "off"
            return
        if not market.is_trading_day(now) or not (market.OPEN <= now.time() <= market.CLOSE):
            self.state = "closed"
            if now.time() > market.CLOSE:
                self._prune(now)
            return
        if not self.kite.connected or "get_quotes" not in self.kite.tools:
            self.state = "no-broker"
            return
        self.state = "recording"
        minutes = int(self.settings.get("chain_recorder_minutes") or 1)
        for underlying in underlyings:
            due = self._next.get(underlying)
            if due is not None and now < due:
                continue
            start = now.replace(second=0, microsecond=0)
            self._next[underlying] = start + timedelta(minutes=minutes)
            try:
                self._record(underlying, now)
            except Exception as exc:  # noqa: BLE001 - one index failing must not stop the others
                logger.warning("option prices for %s not saved: %s", underlying, exc)
                self.last[underlying] = {"at": now.strftime("%Y-%m-%d %H:%M"), "rows": 0,
                                         "error": f"{type(exc).__name__}: {exc}"[:200]}

    def _record(self, underlying: str, now: datetime) -> None:
        from . import options as opt
        contracts = self.derivatives.contracts(underlying)
        if not contracts:
            raise ValueError("no option contracts listed for it yet")
        today = now.strftime("%Y-%m-%d")
        near = self.expiries(contracts, today)
        spot_name = opt.SPOT[underlying]
        spot = self.kite.ltp([spot_name]).get(spot_name)
        if not spot or not near:
            raise ValueError("the broker gave no index price")
        began = time.monotonic()
        stored = self._save(underlying, contracts, near, spot, now)
        slow = time.monotonic() - began > self.SLOW_SECONDS
        listed = sorted({c["expiry"] for c in contracts if c["expiry"] >= today})
        last = {"at": now.strftime("%Y-%m-%d %H:%M"), "rows": stored, "expiries": len(listed)}
        self.last[underlying] = last

        until, why = self._far_paused.get(underlying, (None, ""))
        if until is not None and now < until:
            last["later_error"] = why
            return
        turn = self.far_turn(underlying, [e for e in listed if e not in near], slow)
        if not turn:
            return
        for expiry in turn:                 # a refused one goes to the back, so it cannot hold up the others
            self._far_saved[(underlying, expiry)] = now
        try:
            last["rows"] = stored + self._save(underlying, contracts, turn, spot, now)
            self._far_paused.pop(underlying, None)
        except Exception as exc:  # noqa: BLE001 - the near expiries are saved; the later ones wait
            logger.warning("later option expiries of %s not saved: %s", underlying, exc)
            why = f"{type(exc).__name__}: {exc}"[:200]
            self._far_paused[underlying] = (now + timedelta(minutes=self.PAUSE_MINUTES), why)
            last["later_error"] = why

    def _save(self, underlying: str, contracts: list[dict], expiries: list[str], spot: float, now: datetime) -> int:
        from . import options as opt
        wanted = []
        for expiry in expiries:
            near = sorted({c["strike"] for c in contracts if c["expiry"] == expiry},
                          key=lambda k: abs(k - spot))[: 2 * self.WIDTH + 1]
            wanted += [f"{c['exchange']}:{c['tradingsymbol']}" for c in contracts
                       if c["expiry"] == expiry and c["strike"] in near]
        quotes: dict = {}
        for begin in range(0, len(wanted), 500):
            quotes.update(self.kite.quotes(wanted[begin:begin + 500]))
        stored = 0
        for expiry in expiries:
            chain = opt.build_chain(contracts, quotes, spot, expiry, now, self.WIDTH)
            stored += self.history.record(underlying, now, expiry, chain)
        return stored

    def _prune(self, now: datetime) -> None:
        keep = int(self.settings.get("chain_recorder_keep_days") or 0)
        today = now.strftime("%Y-%m-%d")
        if keep <= 0 or self._pruned == today:
            return
        self._pruned = today
        self.history.prune_snapshots((now - timedelta(days=keep)).date())


# -- command line ----------------------------------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> None:
    from .settings import home

    parser = argparse.ArgumentParser(prog="python -m desk.chainhistory", description="NSE index option history")
    parser.add_argument("--db", default=None, help="SQLite file (default: option_history.db in the desk home)")
    sub = parser.add_subparsers(dest="command", required=True)
    imp = sub.add_parser("import", help="download NSE F&O bhavcopies for a period (resumes where it stopped)")
    imp.add_argument("--from", dest="start", required=True, help="first day, YYYY-MM-DD")
    imp.add_argument("--to", dest="end", default=None, help="last day, YYYY-MM-DD (default: yesterday)")
    imp.add_argument("--underlyings", default=",".join(DEFAULT_UNDERLYINGS))
    imp.add_argument("--band", type=float, default=15.0, help="keep strikes within this %% of the near future")
    imp.add_argument("--max-days", type=int, default=100, help="keep expiries up to this many days away")
    sub.add_parser("status", help="what is stored")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    store = ChainHistory(args.db or home() / "option_history.db")
    if args.command == "status":
        import json
        print(json.dumps(store.status(), indent=2))
        return
    start = date.fromisoformat(args.start)
    end = date.fromisoformat(args.end) if args.end else date.today() - timedelta(days=1)
    underlyings = [u.strip().upper() for u in args.underlyings.split(",") if u.strip()]

    def progress(n, total, day, counts):
        if n % 20 == 0 or n == total:
            print(f"{n}/{total} {day}  stored {counts['ok']}, holidays {counts['none']}, errors {counts['error']}", flush=True)

    try:
        counts = store.import_range(start, end, underlyings, args.band, args.max_days, progress=progress)
    except Blocked as exc:
        raise SystemExit(str(exc)) from None
    print(f"Done: {counts['ok']} days stored, {counts['none']} holidays, {counts['error']} errors"
          + (f" (last: {counts['last_error']})" if counts["error"] else ""))


if __name__ == "__main__":
    main()
