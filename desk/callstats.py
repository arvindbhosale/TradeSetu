"""Counts every request the desk sends to the broker: by kind (orders, prices, candles, account), by the part of
the desk that sent it, and the ones the broker refused as too many (HTTP 429).

This only watches; it never delays or blocks a call. The numbers show whether the desk comes near a broker's
rate limits on a real trading day before anything is built to hold calls back.

Counting happens where the HTTP request is sent (``RestBroker.request``, ``KiteDirect.request``, ``KiteMCP.call``),
so one screen call that the broker answers in several requests (candles in chunks, 50 quotes at a time) counts
each request. The kind comes from the method that started the call (:func:`kind`), the part of the desk from the
thread that runs it.
"""

from __future__ import annotations

import contextlib
import functools
import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
KEEP_DAYS = 14                # daily files kept in <home>/broker-calls
SAVE_SECONDS = 60             # the day's file is written at most this often
RECENT_REFUSALS = 20          # last "too many requests" answers kept with their time and message

KINDS = {"orders": "Orders (place, change, cancel)", "quotes": "Prices (quotes, last price)",
         "candles": "Candles (chart and algo history)", "account": "Account (positions, order book, funds)",
         "other": "Other"}

# Broker methods and Kite tool names -> kind.
METHOD_KINDS = {
    "place_order": "orders", "modify_order": "orders", "cancel_order": "orders",
    "place_gtt": "orders", "modify_gtt": "orders", "delete_gtt": "orders",
    "place_gtt_order": "orders", "modify_gtt_order": "orders", "delete_gtt_order": "orders",
    "quotes": "quotes", "ltp": "quotes", "get_quotes": "quotes", "get_ltp": "quotes", "get_ohlc": "quotes",
    "candles": "candles", "get_historical_data": "candles",
    "positions": "account", "orders": "account", "holdings": "account", "margins": "account", "trades": "account",
    "gtts": "account", "profile": "account", "basket_margins": "account",
    "get_positions": "account", "get_orders": "account", "get_holdings": "account", "get_margins": "account",
    "get_trades": "account", "get_gtts": "account", "get_profile": "account", "get_basket_margins": "account",
}

# Thread name (prefix) -> the part of the desk shown to the user.
FEATURES = (
    ("desk-algos", "Algos"), ("pro-scalper", "Pro Scalper"), ("desk-option-recorder", "Option price recorder"),
    ("chain-history-import", "Option history import"), ("chart-orders", "Chart orders"),
    ("overnight-buy", "Overnight buying"), ("gtt-", "Desk-kept GTTs"), ("desk-indices", "Index board"),
    ("indices-kick", "Index board"), ("desk-sectors", "Sectors"), ("desk-structure", "Structure tracker"),
    ("desk-price-alerts", "Price alerts"), ("desk-supervisor", "AI supervisor"), ("desk-telegram", "Telegram"),
    ("kite-stream", "Live stream"), ("kite-connect", "Sign-in"), ("sim-history", "Option simulator"),
    ("desk-financials", "Financials"), ("desk-fundamentals", "Fundamentals"), ("desk-order-wins", "Order Wins"),
    ("AnyIO worker", "Screens and charts"), ("desk-server", "Screens and charts"), ("MainThread", "Start-up"),
)

_local = threading.local()


def feature_of(thread_name: str) -> str:
    for prefix, label in FEATURES:
        if thread_name.startswith(prefix):
            return label
    match = re.match(r"Thread-\d+ \((\w+)\)", thread_name)       # an unnamed thread: its function's name
    return (match.group(1) if match else thread_name)[:40] or "Other"


def current_kind() -> str | None:
    return getattr(_local, "kind", None)


@contextlib.contextmanager
def kind(name: str | None):
    """Mark the requests sent inside as ``name``. The outermost mark wins: ``ltp`` built on ``quotes`` stays
    "quotes", and a place_order that reads the order book first counts that read as "orders"."""
    if not name or current_kind():
        yield
        return
    _local.kind = name
    try:
        yield
    finally:
        _local.kind = None


def kind_of(method: str, args: tuple = ()) -> str | None:
    """The kind of a broker method, or of the tool a ``call(tool, ...)`` names."""
    if method == "call" and args:
        return METHOD_KINDS.get(str(args[0]), "other")
    return METHOD_KINDS.get(method)


def track_methods(cls) -> None:
    """Wrap the broker methods ``cls`` itself defines so the requests they send are counted under their kind."""
    for name, value in list(vars(cls).items()):
        if not callable(value) or getattr(value, "_counted", False):
            continue
        if name == "call":
            def make_call(fn):
                @functools.wraps(fn)
                def wrapper(self, tool, *args, **kwargs):
                    with kind(METHOD_KINDS.get(str(tool), "other")):
                        return fn(self, tool, *args, **kwargs)
                return wrapper
            wrapped = make_call(value)
        elif name in METHOD_KINDS:
            def make(fn, kind_name):
                @functools.wraps(fn)
                def wrapper(self, *args, **kwargs):
                    with kind(kind_name):
                        return fn(self, *args, **kwargs)
                return wrapper
            wrapped = make(value, METHOD_KINDS[name])
        else:
            continue
        wrapped._counted = True
        setattr(cls, name, wrapped)


class CallStats:
    """Today's broker requests, in memory, saved once a minute to ``<folder>/<YYYY-MM-DD>.json``."""

    def __init__(self, folder: Path | None = None, clock=time.time):
        self._folder = folder
        self._clock = clock
        self._lock = threading.Lock()
        self._saved_at = 0.0
        self._day = ""
        self._reset(self._today())

    # -- recording ---------------------------------------------------------

    def record(self, broker: str, status: int, seconds: float = 0.0, kind_name: str | None = None,
               message: str = "") -> None:
        """One request sent to ``broker``; ``status`` is its HTTP status (0 when it got no answer)."""
        try:
            self._record(broker or "broker", int(status or 0), float(seconds or 0.0),
                         kind_name or current_kind() or "other", message)
        except Exception:  # noqa: BLE001 - counting must never break a broker call
            logger.exception("broker call count failed")

    def _record(self, broker: str, status: int, seconds: float, kind_name: str, message: str) -> None:
        now = self._clock()
        stamp = datetime.fromtimestamp(now, IST)
        day, minute, second = stamp.strftime("%Y-%m-%d"), stamp.strftime("%H:%M"), int(now)
        feature = feature_of(threading.current_thread().name)
        limited = status == 429 or "too many request" in message.lower()
        finished = None
        with self._lock:
            if day != self._day:
                finished = self._export()
                self._reset(day)
            if not self._loaded:
                self._load()
            k = self._kinds.setdefault(broker, {}).setdefault(kind_name, _blank())
            k["calls"] += 1
            k["ms"] += seconds * 1000.0
            k["minutes"][minute] = k["minutes"].get(minute, 0) + 1
            if k["_second"] == second:
                k["_in_second"] += 1
            else:
                k["_second"], k["_in_second"] = second, 1
            if k["_in_second"] > k["peak_second"]:
                k["peak_second"], k["peak_second_at"] = k["_in_second"], stamp.strftime("%H:%M:%S")
            if status == 0 or (status >= 400 and not limited):
                k["failed"] += 1
            by = self._features.setdefault(broker, {}).setdefault(feature, {})
            by[kind_name] = by.get(kind_name, 0) + 1
            if limited:
                k["limited"] += 1
                self._refusals.append({"at": stamp.strftime("%H:%M:%S"), "broker": broker, "kind": kind_name,
                                       "feature": feature, "message": message[:200]})
                del self._refusals[:-RECENT_REFUSALS]
            due = now - self._saved_at >= SAVE_SECONDS
            if due:
                self._saved_at = now
                today = self._export()
        if finished:
            self._write(finished)
        if due:
            self._write(today)

    # -- reading -----------------------------------------------------------

    def snapshot(self) -> dict:
        """Today's numbers for the Settings page."""
        now = self._clock()
        stamp = datetime.fromtimestamp(now, IST)
        this_minute = stamp.strftime("%H:%M")
        last_minute = (stamp - timedelta(minutes=1)).strftime("%H:%M")
        with self._lock:
            if not self._loaded and stamp.strftime("%Y-%m-%d") == self._day:
                self._load()
            data = self._export() if stamp.strftime("%Y-%m-%d") == self._day else _empty(stamp.strftime("%Y-%m-%d"))
        rows = []
        for broker, kinds in data["kinds"].items():
            for name, k in kinds.items():
                minutes = k["minutes"]
                peak = max(minutes.items(), key=lambda kv: kv[1], default=("", 0))
                rows.append({"broker": broker, "kind": name, "label": KINDS.get(name, name), "today": k["calls"],
                             "this_minute": minutes.get(this_minute, 0), "last_minute": minutes.get(last_minute, 0),
                             "peak_minute": peak[1], "peak_minute_at": peak[0], "peak_second": k["peak_second"],
                             "peak_second_at": k["peak_second_at"], "limited": k["limited"], "failed": k["failed"],
                             "avg_ms": round(k["ms"] / k["calls"]) if k["calls"] else 0})
        order = list(KINDS)
        rows.sort(key=lambda r: (r["broker"], order.index(r["kind"]) if r["kind"] in order else 99))
        features = [{"broker": broker, "feature": feature, "calls": sum(by.values()), "kinds": dict(by)}
                    for broker, feats in data["features"].items() for feature, by in feats.items()]
        features.sort(key=lambda f: -f["calls"])
        return {"day": data["day"], "rows": rows, "features": features, "refusals": list(reversed(data["refusals"])),
                "since": data["since"]}

    def flush(self) -> None:
        with self._lock:
            self._saved_at = self._clock()
            today = self._export()
        self._write(today)

    # -- internals ---------------------------------------------------------

    def _today(self) -> str:
        return datetime.fromtimestamp(self._clock(), IST).strftime("%Y-%m-%d")

    def _reset(self, day: str) -> None:
        self._day = day
        self._since = datetime.fromtimestamp(self._clock(), IST).strftime("%H:%M:%S")
        self._kinds: dict = {}
        self._features: dict = {}
        self._refusals: list = []
        self._loaded = False

    def _load(self) -> None:
        """Carry on from the day's saved file after a restart (read once, on the first call of the day)."""
        self._loaded = True
        try:
            path = self._folder_path() / f"{self._day}.json"
            if not path.exists():
                return
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            logger.exception("could not read saved broker call counts")
            return
        if not isinstance(saved, dict) or saved.get("day") != self._day:
            return
        for broker, kinds in (saved.get("kinds") or {}).items():
            for name, k in (kinds or {}).items():
                into = self._kinds.setdefault(broker, {}).setdefault(name, _blank())
                for key in ("calls", "limited", "failed", "ms"):
                    into[key] += k.get(key) or 0
                for minute, n in (k.get("minutes") or {}).items():
                    into["minutes"][minute] = into["minutes"].get(minute, 0) + int(n)
                if (k.get("peak_second") or 0) > into["peak_second"]:
                    into["peak_second"], into["peak_second_at"] = k["peak_second"], k.get("peak_second_at", "")
        for broker, feats in (saved.get("features") or {}).items():
            for feature, by in (feats or {}).items():
                into = self._features.setdefault(broker, {}).setdefault(feature, {})
                for name, n in (by or {}).items():
                    into[name] = into.get(name, 0) + int(n)
        self._refusals[:0] = list(saved.get("refusals") or [])[-RECENT_REFUSALS:]
        del self._refusals[:-RECENT_REFUSALS]
        self._since = saved.get("since") or self._since

    def _export(self) -> dict:
        kinds = {b: {n: {key: (dict(v) if isinstance(v, dict) else v) for key, v in k.items() if not key.startswith("_")}
                     for n, k in ks.items()} for b, ks in self._kinds.items()}
        features = {b: {f: dict(by) for f, by in fs.items()} for b, fs in self._features.items()}
        return {"day": self._day, "since": self._since, "kinds": kinds, "features": features,
                "refusals": list(self._refusals)}

    def _folder_path(self) -> Path:
        if self._folder is None:
            from .settings import home

            self._folder = home() / "broker-calls"
        return self._folder

    def _write(self, data: dict) -> None:
        if not data.get("kinds"):
            return
        try:
            folder = self._folder_path()
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"{data['day']}.json"
            temp = path.with_suffix(".tmp")
            temp.write_text(json.dumps(data, indent=1, sort_keys=True), encoding="utf-8")
            temp.replace(path)
            cutoff = (datetime.strptime(data["day"], "%Y-%m-%d") - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
            for old in folder.glob("????-??-??.json"):
                if old.stem < cutoff:
                    old.unlink(missing_ok=True)
        except OSError:
            logger.exception("could not save broker call counts")


def _blank() -> dict:
    return {"calls": 0, "limited": 0, "failed": 0, "ms": 0.0, "minutes": {}, "peak_second": 0,
            "peak_second_at": "", "_second": -1, "_in_second": 0}


def _empty(day: str) -> dict:
    return {"day": day, "since": "", "kinds": {}, "features": {}, "refusals": []}


STATS = CallStats()


def record(broker: str, status: int, seconds: float = 0.0, kind_name: str | None = None, message: str = "") -> None:
    STATS.record(broker, status, seconds, kind_name, message)
