"""Sharpe and Calmar of a paper or live algo from its own daily results, beside those of the backtest it came from.

The daily result is worked out from three records. A trade with a P&L line (``algopnl``) counts each day's change at the
day's last point, so an open position's ups and downs are in it. A trade closed before that line existed counts its
booked result on the day it closed. Crypto algos keep their running total for each day. Only finished days count, in
the algo's present mode, and only days it was running or holding something.

The backtest's figures are on its capital with its size (lots, or the rupees put into a position). The algo's results are
read on the same capital for each unit of size, so the two compare whatever the budget or lots are now.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from datetime import timedelta

import pandas as pd

from . import market
from .backtest import MIN_TRADES, TRADING_DAYS, BacktestParams, _curve_stats

logger = logging.getLogger(__name__)
MIN_DAYS = 60                 # finished days before a ratio is shown
CRYPTO_DAYS = 365             # crypto trades every day of the year
UNPRICED_SHARE = 0.05         # held days without a recorded price allowed in the days counted
CACHE_SECONDS = 600
SIZE_KEY = {"stock": "budget", "fno": "lots", "delta": "budget"}
# Edits that leave the strategy what it was: everything else makes its backtest one of other settings.
SAME_STRATEGY = {"name", "mode", "budget", "lots", "limit_buffer_pct", "max_spread_pct", "spread_cost_pct", "margin_pct",
                 "be_alert", "be_near"}


def snapshot(raw) -> dict | None:
    """The backtest an algo was created from, as the page sends it; None when it is not usable."""
    if not isinstance(raw, dict):
        return None

    def number(key, low=-1e12):
        value = raw.get(key)
        good = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and low <= value <= 1e12
        return float(value) if good else None

    out = {k: number(k) for k in ("sharpe", "calmar", "cagr_pct", "max_drawdown_pct")}
    out.update(capital=number("capital", 1), size=number("size", 0.01), trades=int(number("trades", 0) or 0),
               start=str(raw.get("start") or "")[:10], end=str(raw.get("end") or "")[:10], short=bool(raw.get("short")))
    return out if out["capital"] and out["size"] and out["max_drawdown_pct"] is not None else None


def mark_edit(algo: dict, changed, now) -> None:
    """Remember the day an edit made the algo trade by other rules than its earlier results and its backtest."""
    if set(changed) - SAME_STRATEGY:
        algo["rules_changed"] = now.strftime("%Y-%m-%d")


def capital_of(kind: str, algo: dict) -> tuple[float | None, str]:
    """The capital the algo's results are measured on, at its present size, and where the figure is from."""
    size, bt = float(algo.get(SIZE_KEY[kind]) or 0), algo.get("backtest")
    if bt and size:
        return bt["capital"] * size / bt["size"], "the backtest's capital, for this size"
    if kind != "fno":
        return size or None, "the budget"
    seen = [(h["margin"], h.get("lots") or size) for h in algo.get("history") or [] if h.get("margin")]
    book = algo.get("book")
    if book and book.get("margin"):
        seen.append((book["margin"], book.get("lots_open") or size))
    if not seen or not size:
        return None, ""
    return max(margin / lots for margin, lots in seen) * size, "the largest margin of its trades"


def _day(text: str):
    return pd.Timestamp(text[:10]).date()


def _days(first: str, last: str, every: bool) -> list[str]:
    """The trading days from ``first`` to ``last``, both included (``every``: calendar days)."""
    day, end, out = _day(first), _day(last), []
    while day <= end:
        text = day.isoformat()
        if every or (day.weekday() < 5 and text not in market.HOLIDAYS):
            out.append(text)
        day += timedelta(days=1)
    return out


def _within(at: str, line: dict) -> bool:
    return line["opened"][:16] <= at[:16] <= (line["closed"] or "9999")[:16]


def daily(kind: str, algo: dict, record: dict, fills: list[dict], closed: list[dict], today: str,
          usd: float = 1.0) -> dict:
    """The algo's result of each finished day at its present size: ``days`` [(day, pnl)], ``trades``, ``unpriced``
    (held days with no recorded price) and ``from_later`` (earlier days left out for want of prices). ``usd``: rupees
    for a dollar, for crypto."""
    size, mode, yesterday = float(algo.get(SIZE_KEY[kind]) or 0), algo["mode"], (_day(today) - timedelta(days=1)).isoformat()
    ran = {d: r for d, r in record["ran"].items() if r["mode"] == mode and d < today}
    first_size = ran[min(ran)]["size"] if ran else size
    pnl: dict[str, float] = {}
    unpriced: set[str] = set()
    trades: list[str] = []                      # the day each trade closed

    def add(day: str, amount: float) -> None:
        if day < today:
            was = (ran.get(day) or {}).get("size") or first_size
            pnl[day] = pnl.get(day, 0.0) + (amount * size / was if was else amount)

    if kind == "delta":
        before = 0.0
        for day in sorted(d for d in record["ran"] if d < today):      # the total runs on over a change of mode
            row = record["ran"][day]
            if row["total"] is None:
                continue
            if row["mode"] == mode:
                add(day, (row["total"] - before) * usd)
            before = row["total"]
        trades = [t["closed"][:10] for t in algo.get("trades") or []]
    else:
        since = algo.get("created") or ""
        fills = [f for f in fills if f["time_ist"] >= since]            # an older algo may have had the same name
        lines = []
        for line in record["lines"]:
            modes = {f["mode"] for f in fills if _within(f["time_ist"], line)}
            if modes and mode not in modes:
                continue
            lines.append(line)
            before = 0.0
            for day in sorted(line["days"]):
                add(day, line["days"][day] - before)
                before = line["days"][day]
            unpriced |= set(_days(line["opened"], (line["closed"] or yesterday), False)) - set(line["days"])
            if line["closed"]:
                trades.append(line["closed"][:10])
        for row in closed:
            if row["time_ist"] < since or any(_within(row["time_ist"], line) for line in lines):
                continue
            add(row["time_ist"][:10], row["pnl"])
            unpriced |= set(_days(row["opened_at"], row["time_ist"], False)[:-1])
        trades += [at[:10] for at in {r["opened_at"][:16]: r["time_ist"] for r in closed if r["time_ist"] >= since
                                      and not any(_within(r["time_ist"], line) for line in lines)}.values()]
    unpriced = {d for d in unpriced if d < today}
    known = set(pnl) | set(ran) | unpriced
    if not known:
        return {"days": [], "trades": 0, "unpriced": 0, "from_later": False}
    # Which days the algo ran is recorded from the first ``ran`` day on; before it every trading day counts.
    if kind != "delta":
        start, mark = min(known), min(ran, default=today)
        if start < mark:
            known |= {d for d in _days(start, yesterday, False) if d < mark}
    axis = sorted(known)
    # A held day without a price hides the falls of that day. Start late enough for them to be few, on a day whose
    # result is its own and not the change since the last price before a gap.
    later, missing = None, 0
    for i in range(len(axis) - 1, -1, -1):
        missing += axis[i] in unpriced
        if missing <= UNPRICED_SHARE * (len(axis) - i) and (i == 0 or axis[i - 1] not in unpriced):
            later = i
    kept = axis[later:] if later is not None else []
    return {"days": [(d, pnl.get(d, 0.0)) for d in kept], "trades": sum(1 for d in trades if kept and d >= kept[0] and d < today),
            "unpriced": sum(d in unpriced for d in kept), "from_later": bool(later) or later is None}


def ratios(days: list[tuple[str, float]], capital: float, safe_rate_pct: float, year: int = TRADING_DAYS) -> dict:
    """Sharpe, Calmar, yearly return and worst fall of daily results on ``capital``, as the backtest works them out.
    ``sharpe_range``: where the Sharpe of the same strategy lies 19 times in 20, given so few days."""
    values = [capital]
    for _, amount in days:
        values.append(values[-1] + amount)
    # The days run on without the weeks the algo was stopped, so a year is a year of running.
    index = (pd.date_range(end=days[-1][0], periods=len(values)) if year == CRYPTO_DAYS
             else pd.bdate_range(end=pd.Timestamp(days[-1][0]) + pd.offsets.BDay(0), periods=len(values)))
    stats = _curve_stats(pd.Series(values, index=index), BacktestParams(capital=capital, risk_free_rate_pct=safe_rate_pct), year)
    out = {k: stats[k] for k in ("sharpe", "calmar", "cagr_pct", "max_drawdown_pct", "total_return_pct")}
    if out["sharpe"] is not None:
        a_day = out["sharpe"] / math.sqrt(year)
        wide = 1.96 * math.sqrt((1 + a_day ** 2 / 2) / len(days)) * math.sqrt(year)
        out["sharpe_range"] = [round(out["sharpe"] - wide, 1), round(out["sharpe"] + wide, 1)]
    return out


class AlgoRatios:
    def __init__(self, pnl_log, ledger, settings, now=market.now_ist):
        self.pnl_log, self.ledger, self.settings, self._now = pnl_log, ledger, settings, now
        self._lock = threading.Lock()
        self._cache: dict[tuple, tuple[float, dict]] = {}

    def attach(self, kind: str, algos: list[dict]) -> list[dict]:
        """Add ``ratios`` to each algo of a list; an algo whose figures fail goes without them."""
        shared: dict = {}
        for algo in algos:
            try:
                algo["ratios"] = self.view(kind, algo, shared)
            except Exception:  # noqa: BLE001 - the list of algos must open whatever is wrong with a statistic
                logger.exception("the ratios of %s could not be worked out", algo.get("name"))
        return algos

    def view(self, kind: str, algo: dict, shared: dict | None = None) -> dict:
        capital, basis = capital_of(kind, algo)
        rate = float(self.settings.get("risk_free_rate_pct"))
        today = self._now().strftime("%Y-%m-%d")
        key = (kind, algo["id"], today, algo["mode"], algo.get(SIZE_KEY[kind]), capital, rate)
        with self._lock:
            hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
            own = hit[1]
        else:
            own = self._work_out(kind, algo, capital, rate, today, {} if shared is None else shared)
            with self._lock:
                self._cache = {k: v for k, v in self._cache.items() if k[:2] != key[:2]}
                self._cache[key] = (time.monotonic(), own)
        bt = algo.get("backtest")
        changed = algo.get("rules_changed")
        out = {**own, "min_days": MIN_DAYS, "min_trades": MIN_TRADES, "capital": capital and round(capital, 2), "basis": basis,
               "safe_rate_pct": rate, "backtest": bt, "rules_changed": changed}
        if bt and not changed and own.get("max_drawdown_pct") is not None:
            out["deeper_fall"] = own["max_drawdown_pct"] < bt["max_drawdown_pct"]
            if own["ready"] and own.get("sharpe_range") and bt["sharpe"] is not None:
                low, high = own["sharpe_range"]
                out["against"] = "worse" if bt["sharpe"] > high else "better" if bt["sharpe"] < low else "same"
        return out

    def _work_out(self, kind: str, algo: dict, capital: float | None, rate: float, today: str, shared: dict) -> dict:
        fills, closed = [], []
        if kind != "delta":
            source, mode = f"{'algo' if kind == 'stock' else 'fno'}:{algo['name']}", algo["mode"]
            if "fills" not in shared:
                shared["fills"] = self.ledger.fills()
            if mode not in shared:
                shared[mode] = self.ledger.closed_trades(mode)
            fills = [f for f in shared["fills"] if f["source"] == source]
            closed = [r for r in shared[mode] if r["source"] == source]
        found = daily(kind, algo, self.pnl_log.days(f"{kind}:{algo['id']}"), fills, closed, today,
                      float((self.settings.get("delta_exchange") or {}).get("inr_rate") or 85.0) if kind == "delta" else 1.0)
        days = found.pop("days")
        out = {**found, "days": len(days), "first": days[0][0] if days else None, "last": days[-1][0] if days else None,
               "ready": len(days) >= MIN_DAYS and bool(capital)}
        if days and capital:
            stats = ratios(days, capital, rate, CRYPTO_DAYS if kind == "delta" else TRADING_DAYS)
            if not out["ready"]:                       # too few days: only what happened, nothing stretched to a year
                stats = {k: stats[k] for k in ("max_drawdown_pct", "total_return_pct")}
            out.update(stats)
        return out
