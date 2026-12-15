"""Overfitting checks for a backtest: would random entries have done as well, does the profit hold in both halves of
the period, and how many settings the result leans on (for strategies from the builder)."""

from __future__ import annotations

import numpy as np
import pandas as pd


def random_entries(bars: pd.DataFrame, trades: list[dict], runs: int = 500, seed: int = 7) -> dict | None:
    """The strategy's average trade against ``runs`` sets of random trades: the same number of trades, each held as
    many candles as one of the strategy's and on the same side, entered on random candles at the open. Both are
    before charges. Returns the share of random sets the strategy beat, or None with too few trades."""
    closed = [t for t in trades if not t.get("open") and t.get("exit_date")]
    if len(closed) < 10 or len(bars) < 60:
        return None
    fmt = "%Y-%m-%d %H:%M" if bool((bars.index != bars.index.normalize()).any()) else "%Y-%m-%d"
    where = {stamp: i for i, stamp in enumerate(bars.index.strftime(fmt))}
    opens = bars["Open"].to_numpy(float)
    held, sides, own = [], [], []
    for t in closed:
        a, b = where.get(t["entry_date"]), where.get(t["exit_date"])
        if a is None or b is None or b < a or not t.get("entry_price"):
            continue
        side = -1 if t.get("side") == "SHORT" else 1
        held.append(max(b - a, 1))
        sides.append(side)
        own.append(side * (t["exit_price"] / t["entry_price"] - 1))
    if len(own) < 10:
        return None
    held_a, sides_a = np.array(held), np.array(sides)
    rng = np.random.default_rng(seed)
    top = len(opens) - 1 - held_a                         # last entry candle each holding time allows
    if (top <= 0).any():
        return None
    entries = (rng.random((runs, len(held_a))) * top).astype(int)
    exits = entries + held_a
    rand = (sides_a * (opens[exits] / opens[entries] - 1)).mean(axis=1)
    mine = float(np.mean(own))
    beat = float((mine > rand).mean() * 100)
    return {"runs": runs, "trades": len(own), "beat_pct": round(beat, 1), "own_avg_pct": round(mine * 100, 3),
            "random_avg_pct": round(float(np.median(rand)) * 100, 3)}


def halves(trades: list[dict]) -> dict | None:
    """Profit of the closed trades in the first and second half of the period (by entry)."""
    closed = [t for t in trades if not t.get("open")]
    if len(closed) < 10:
        return None
    ordered = sorted(closed, key=lambda t: t["entry_date"])
    mid = len(ordered) // 2
    first, second = sum(t["pnl"] for t in ordered[:mid]), sum(t["pnl"] for t in ordered[mid:])
    return {"first": round(first, 2), "second": round(second, 2), "split": ordered[mid]["entry_date"][:10],
            "uneven": (first > 0) != (second > 0)}


def settings_count(spec: dict | None) -> int:
    """Rules and numbers a builder strategy has: each is a choice the result may have been fitted to."""
    if not spec:
        return 0
    count = 0

    def side(s):
        nonlocal count
        if not isinstance(s, dict):
            return
        count += len(s.get("params") or {}) + sum(1 for k in ("ago", "times", "plus", "plus_atr", "tf") if s.get(k))
        if "value" in s:
            count += 1

    def group(g):
        nonlocal count
        for r in (g or {}).get("rules", []):
            if "rules" in r:
                group(r)
                continue
            count += 1 + (1 if r.get("when") else 0) + (1 if r.get("within") else 0)
            side(r.get("left"))
            side(r.get("right"))

    for key in ("entry", "exit", "short_entry", "short_exit"):
        group(spec.get(key))
    plan = spec.get("plan") or {}
    for key in ("entry", "stop", "target"):
        part = plan.get(key) or {}
        count += 1 if part.get("value") else 0
        for k in ("level", "short_level"):
            side(part.get(k))
    count += sum(1 for k in ("to_cost_r", "max_trades_day", "max_losses_day") if plan.get(k))
    return count


def check(bars: pd.DataFrame, result: dict, spec: dict | None = None) -> dict:
    out: dict = {}
    with np.errstate(all="ignore"):
        rand = random_entries(bars, result.get("trades") or [])
    if rand:
        out["random_entries"] = rand
    split = halves(result.get("trades") or [])
    if split:
        out["halves"] = split
    if spec:
        n = settings_count(spec)
        trades = len([t for t in result.get("trades") or [] if not t.get("open")])
        out["settings"] = {"count": n, "trades": trades, "few": trades < 10 * max(n, 1)}
    return out
