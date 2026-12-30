"""The profit and loss of every algo trade, minute by minute, from its entry to its close.

One point a minute while the position is open and its market trades, and a last one with the booked result when it
closes. A point is the P&L of the whole trade: open legs at their price then, plus what is already booked, less the
charges paid so far (the figure the algo's own stoploss and target watch). The price of the index or stock is kept
beside it. Kept in ``algo_pnl.db``, so a restart or an update carries on the same line; nothing is recorded while the
desk is off.

F&O algos hand in the figure they just worked out (``FnoAlgoEngine._watch``); a stopped algo that still holds legs, and
stock algos, are sampled once a minute with the prices the open P&L recorder (``openpeaks``) has just read, so this
asks the broker for nothing extra.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path

from . import market

logger = logging.getLogger(__name__)
KEEP_DAYS = 400                  # a closed trade's line is dropped after this
GAP_MINUTES = 10                 # no point for longer than this within a day: the desk was not recording
STAMP = "%Y-%m-%d %H:%M"

SCHEMA = """
CREATE TABLE IF NOT EXISTS trades(
  id INTEGER PRIMARY KEY, source TEXT NOT NULL, key TEXT NOT NULL, opened TEXT NOT NULL, closed TEXT, reason TEXT,
  UNIQUE(source, key));
CREATE TABLE IF NOT EXISTS points(
  trade INTEGER NOT NULL, at TEXT NOT NULL, pnl REAL NOT NULL, price REAL, PRIMARY KEY(trade, at)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ran(
  source TEXT NOT NULL, day TEXT NOT NULL, mode TEXT NOT NULL, size REAL NOT NULL, total REAL,
  PRIMARY KEY(source, day)) WITHOUT ROWID;
"""


def thin(points: list[dict], limit: int) -> list[dict]:
    """At most about ``limit`` points, keeping the highest and lowest of each stretch so no peak is lost, the first
    and the last. A break in the recording stays marked on the next point kept."""
    if len(points) <= limit:
        return points
    size = -(-len(points) // max(limit // 2, 1))
    keep = {0, len(points) - 1}
    for start in range(0, len(points), size):
        part = range(start, min(start + size, len(points)))
        keep |= {max(part, key=lambda i: points[i]["pnl"]), min(part, key=lambda i: points[i]["pnl"])}
    out, gap = [], False
    for i, point in enumerate(points):
        gap = gap or bool(point.get("gap"))
        if i in keep:
            out.append({**point, "gap": True} if gap else point)
            gap = False
    return out


class AlgoPnl:
    def __init__(self, path: Path, now=market.now_ist):
        self.path, self._now = Path(path), now
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        self._last: dict[tuple[str, str], str] = {}         # the minute last written for a trade
        self._ran: dict[str, tuple] = {}                    # what was last written about an algo's day

    def _open(self) -> sqlite3.Connection:
        if self._db is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
            db.executescript(SCHEMA)
            self._db = db
        return self._db

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db = None

    # -- recording: a failure here is logged and never reaches the trade ----------------------------------------------

    def due(self, source: str, key: str) -> bool:
        """Whether this minute's point of a trade is still to be written."""
        with self._lock:
            return self._last.get((source, key)) != self._now().strftime(STAMP)

    def record(self, source: str, key: str, pnl: float, price: float | None = None, opened: str | None = None) -> bool:
        """One point of an open trade, at most one a minute. ``key`` names the trade within its algo."""
        at = self._now().strftime(STAMP)
        with self._lock:
            if self._last.get((source, key)) == at:
                return False
            try:
                with self._open() as db:
                    db.execute("INSERT OR IGNORE INTO trades(source, key, opened) VALUES(?, ?, ?)",
                               (source, key, (opened or key)[:16]))
                    db.execute("INSERT OR REPLACE INTO points(trade, at, pnl, price) SELECT id, ?, ?, ? FROM trades "
                               "WHERE source = ? AND key = ? AND closed IS NULL",
                               (at, round(float(pnl), 2), price, source, key))
            except (sqlite3.Error, OSError):
                logger.exception("the P&L of %s was not recorded", source)
                return False
            self._last[(source, key)] = at
            return True

    def finish(self, source: str, key: str, pnl: float | None = None, reason: str = "", closed: str | None = None) -> None:
        """The trade closed: its booked result is the last point. ``pnl`` None when it is not known (legs cleared by
        hand). A trade with no recorded point is left out."""
        now = self._now()
        at = (closed or now.strftime(STAMP))[:16]
        with self._lock:
            self._last.pop((source, key), None)
            try:
                with self._open() as db:
                    row = db.execute("SELECT id FROM trades WHERE source = ? AND key = ? AND closed IS NULL",
                                     (source, key)).fetchone()
                    if row is None:
                        return
                    if pnl is not None:
                        db.execute("DELETE FROM points WHERE trade = ? AND at > ?", (row["id"], at))
                        db.execute("INSERT INTO points(trade, at, pnl) VALUES(?, ?, ?) "
                                   "ON CONFLICT(trade, at) DO UPDATE SET pnl = excluded.pnl",
                                   (row["id"], at, round(float(pnl), 2)))
                    db.execute("UPDATE trades SET closed = ?, reason = ? WHERE id = ?", (at, reason, row["id"]))
                    old = (now - timedelta(days=KEEP_DAYS)).strftime(STAMP)
                    db.execute("DELETE FROM points WHERE trade IN (SELECT id FROM trades WHERE closed < ?)", (old,))
                    db.execute("DELETE FROM trades WHERE closed < ?", (old,))
            except (sqlite3.Error, OSError):
                logger.exception("the close of %s was not recorded", source)

    def ran(self, source: str, mode: str, size: float, total: float | None = None) -> None:
        """The algo was running, or holding something, today: what its yearly figures count as a day. ``size``: its
        budget or lots. ``total``: its P&L in dollars since it was created, for crypto algos, which have no line."""
        now = self._now()
        day, row = now.strftime("%Y-%m-%d"), (now.strftime(STAMP if total is not None else "%Y-%m-%d"), mode, size)
        with self._lock:
            if self._ran.get(source) == row:
                return
            try:
                with self._open() as db:
                    db.execute("INSERT OR REPLACE INTO ran(source, day, mode, size, total) VALUES(?, ?, ?, ?, ?)",
                               (source, day, mode, float(size), None if total is None else round(float(total), 2)))
            except (sqlite3.Error, OSError):
                logger.exception("the day of %s was not recorded", source)
                return
            self._ran[source] = row

    def days(self, source: str) -> dict:
        """``lines``: each trade with its P&L at the end of every recorded day. ``ran``: the days the algo ran."""
        with self._lock:
            db = self._open()
            lines = {r["id"]: {"opened": r["opened"], "closed": r["closed"], "days": {}} for r in db.execute(
                "SELECT id, opened, closed FROM trades WHERE source = ? ORDER BY opened, id", (source,))}
            for r in db.execute("SELECT p.trade, substr(p.at, 1, 10) AS day, p.pnl, MAX(p.at) FROM points p JOIN trades t "
                                "ON t.id = p.trade WHERE t.source = ? GROUP BY p.trade, substr(p.at, 1, 10)", (source,)):
                lines[r["trade"]]["days"][r["day"]] = r["pnl"]
            ran = {r["day"]: {"mode": r["mode"], "size": r["size"], "total": r["total"]}
                   for r in db.execute("SELECT day, mode, size, total FROM ran WHERE source = ?", (source,))}
        return {"lines": list(lines.values()), "ran": ran}

    def finish_open(self, source: str, reason: str) -> None:
        for key in self._unfinished(source, None):
            self.finish(source, key, None, reason)

    def forget(self, source: str) -> None:
        """The algo was deleted: its lines go with it."""
        with self._lock:
            self._last = {k: v for k, v in self._last.items() if k[0] != source}
            self._ran.pop(source, None)
            try:
                with self._open() as db:
                    db.execute("DELETE FROM points WHERE trade IN (SELECT id FROM trades WHERE source = ?)", (source,))
                    db.execute("DELETE FROM trades WHERE source = ?", (source,))
                    db.execute("DELETE FROM ran WHERE source = ?", (source,))
            except (sqlite3.Error, OSError):
                logger.exception("the P&L lines of %s were not deleted", source)

    # -- stock algos ----------------------------------------------------------------------------------------------------

    def sample_stocks(self, algos: list[dict], ledger, mode: str, price_of) -> None:
        """One point for each stock algo of ``mode`` holding shares, and the booked result of any that has sold."""
        for algo in (a for a in algos if a["mode"] == mode):
            source = f"stock:{algo['id']}"
            if algo.get("enabled") or algo["position"]:
                self.ran(source, mode, algo.get("budget") or 0)
            legs = ledger.legs(f"algo:{algo['name']}", price_of, (mode,))
            leg = next((g for g in legs if g["status"] == "Active"), None)
            if leg and not algo["position"]:
                continue                     # sold, but the fill is not in the journal yet; or cleared by hand
            key = leg["opened_at"] if leg else None
            for waiting in self._unfinished(source, key):
                fills = [f for g in legs for f in g["fills"] if f["time_ist"] >= waiting and (not key or f["time_ist"] < key)]
                shut = fills and sum(f["quantity"] * (1 if f["side"] == "BUY" else -1) for f in fills) == 0
                self.finish(source, waiting, _cash(fills) if shut else None, "sold", fills[-1]["time_ist"] if fills else None)
            if leg and leg["last"] and market.OPEN <= self._now().time() <= market.CLOSE:
                fills = [f for f in leg["fills"] if f["time_ist"] >= key]
                self.record(source, key, _cash(fills) + leg["open_quantity"] * leg["last"], leg["last"])

    def _unfinished(self, source: str, key: str | None) -> list[str]:
        with self._lock:
            try:
                rows = self._open().execute("SELECT key FROM trades WHERE source = ? AND closed IS NULL AND key IS NOT ?",
                                            (source, key)).fetchall()
            except (sqlite3.Error, OSError):
                logger.exception("the P&L lines of %s could not be read", source)
                return []
        return [r["key"] for r in rows]

    # -- reading --------------------------------------------------------------------------------------------------------

    def view(self, source: str, key: str | None = None, limit: int = 600) -> dict:
        """One trade's line (the latest when ``key`` is None) and the list of trades it can be switched to."""
        with self._lock:
            db = self._open()
            trades = [dict(r) for r in db.execute(
                "SELECT id, key, opened, closed, reason FROM trades WHERE source = ? ORDER BY opened DESC, id DESC", (source,))]
            trade = next((t for t in trades if key is None or t["key"] == key), None)
            rows = db.execute("SELECT at, pnl, price FROM points WHERE trade = ? ORDER BY at", (trade["id"],)).fetchall() \
                if trade else []
        points, days, before = [], [], None
        for i, row in enumerate(rows):
            point = {"i": i, "at": row["at"], "pnl": row["pnl"], "price": row["price"]}
            day = row["at"][:10]
            if before and before["at"][:10] == day and (datetime.strptime(row["at"], STAMP)
                                                        - datetime.strptime(before["at"], STAMP)) > timedelta(minutes=GAP_MINUTES):
                point["gap"] = True
            if not days or days[-1]["day"] != day:
                days.append({"day": day, "start": i, "high": row["pnl"], "low": row["pnl"],
                             "from": days[-1]["end"] if days else 0.0})
            last = days[-1]
            last.update(high=max(last["high"], row["pnl"]), low=min(last["low"], row["pnl"]), end=row["pnl"])
            points.append(point)
            before = point
        for row in days:
            row["change"] = round(row["end"] - row.pop("from"), 2)
        for t in trades:
            t.pop("id")

        def extreme(pick):
            best = pick(points, key=lambda p: p["pnl"], default=None)
            return best and {"at": best["at"], "pnl": best["pnl"]}

        return {"trades": trades, "trade": trade, "points": thin(points, limit), "count": len(points), "days": days,
                "high": extreme(max), "low": extreme(min), "last": points[-1] if points else None}

    def running(self, source: str, key: str | None) -> dict | None:
        """The open trade's line for the list of algos, short; None before its first point."""
        if not key:
            return None
        found = self.view(source, key, limit=200)
        return {k: found[k] for k in ("points", "count", "days", "high", "low", "last", "trade")} if found["points"] else None


def _cash(fills: list[dict]) -> float:
    """What these fills brought in less what they paid out, charges off."""
    return sum(f["quantity"] * f["price"] * (1 if f["side"] == "SELL" else -1) - f["charges"] for f in fills)
