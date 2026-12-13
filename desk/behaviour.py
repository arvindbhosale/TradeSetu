"""Habits that cost money, measured from your own closed trades with plain rules (no AI, no made-up scores).

Each check names the trades it found and what they made or lost, after charges, so every figure can be traced to
the journal. A check over fewer than ``results.MIN_TRADES`` trades says so: a few trades show a habit, not its cost.

- Bigger size after losses: a trade opened after 2 or more losses in a row, at 1.5 times your usual size or more
  (usual = the median of your trades of the same kind: shares, options or futures bought, sold, commodities).
- Quick trade after a loss: opened within 15 minutes of a losing trade's close, the same day.
- Too many trades in a day: the 6th and later trades opened on a day.
- Trading after the loss limit: opened after the day's booked loss reached the daily loss limit in Settings.
- Holding losers longer than winners: the median time a loser was held against a winner.
- Profit given back: the best open profit a trade reached (sampled each minute while the desk runs) against what
  it closed at.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import datetime, timedelta

LOSSES_IN_A_ROW = 2
BIG_SIZE = 1.5
QUICK_MINUTES = 15
BUSY_AFTER = 5
HOLD_RATIO = 1.5
GAVE_BACK_MIN = 500.0         # a trade counts as "was in profit" from this open profit (₹)


def _when(text) -> datetime | None:
    try:
        return datetime.strptime(str(text), "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None


def _kind(trade: dict) -> str:
    exchange, symbol, side = trade.get("exchange"), str(trade.get("symbol") or ""), trade.get("side")
    if exchange == "MCX":
        return "Commodity"
    if exchange in ("NFO", "BFO"):
        what = "Futures" if symbol.endswith("FUT") else "Options"
        return f"{what} {'bought' if side == 'LONG' else 'sold'}"
    return "Shares"


def _sum(trades: list[dict]) -> float:
    return round(sum(t["pnl"] for t in trades), 2)


def _avg(trades: list[dict]) -> float | None:
    return round(sum(t["pnl"] for t in trades) / len(trades), 2) if trades else None


def _rs(value: float | None) -> str:
    if value is None:
        return "–"
    return ("+" if value > 0 else "−" if value < 0 else "") + f"₹{abs(value):,.0f}"


def _minutes(minutes: float) -> str:
    if minutes < 90:
        return f"{minutes:.0f} min"
    if minutes < 60 * 24:
        return f"{minutes / 60:.1f} hours"
    return f"{minutes / 60 / 24:.1f} days"


def _check(key: str, title: str, flagged: list[dict], others: list[dict], text: str, **extra) -> dict:
    pnl = _sum(flagged)
    return {"key": key, "title": title, "found": bool(flagged), "trades": len(flagged), "pnl": pnl,
            "avg": _avg(flagged), "others_avg": _avg(others), "cost": round(-pnl, 2) if pnl < 0 else 0.0,
            "keys": [t["key"] for t in flagged][:200], "text": text, **extra}


def _compare(flagged: list[dict], others: list[dict]) -> str:
    return (f"{len(flagged)} trade{'s' if len(flagged) != 1 else ''}, {_rs(_sum(flagged))} in all, {_rs(_avg(flagged))} "
            f"a trade against {_rs(_avg(others))} for your other trades.")


def bigger_after_losses(trades: list[dict]) -> dict:
    sizes: dict[str, list[float]] = defaultdict(list)
    for t in trades:
        if t.get("value"):
            sizes[_kind(t)].append(t["value"])
    usual = {kind: statistics.median(v) for kind, v in sizes.items() if v}
    closes = sorted(((_when(t["closed_at"]), t["pnl"]) for t in trades if _when(t["closed_at"])), key=lambda x: x[0])
    flagged, others = [], []
    for t in trades:
        opened = _when(t["opened_at"])
        streak = 0
        for _closed, pnl in reversed([c for c in closes if opened and c[0] <= opened]):
            if pnl > 0:
                break
            streak += 1
        normal = usual.get(_kind(t))
        big = bool(normal and t.get("value") and t["value"] >= BIG_SIZE * normal)
        (flagged if streak >= LOSSES_IN_A_ROW and big else others).append(t)
    text = (f"After {LOSSES_IN_A_ROW} or more losses in a row you traded {BIG_SIZE:g}× your usual size or more: "
            + _compare(flagged, others)) if flagged else (
        f"No trade after {LOSSES_IN_A_ROW} or more losses in a row was {BIG_SIZE:g}× your usual size or more.")
    return _check("bigger_after_losses", "Bigger size after losses", flagged, others, text,
                  usual={k: round(v, 2) for k, v in usual.items()})


def quick_after_loss(trades: list[dict]) -> dict:
    losses = sorted(_when(t["closed_at"]) for t in trades if t["pnl"] <= 0 and _when(t["closed_at"]))
    flagged, others = [], []
    for t in trades:
        opened = _when(t["opened_at"])
        quick = bool(opened) and any(c <= opened <= c + timedelta(minutes=QUICK_MINUTES) and c.date() == opened.date()
                                     for c in losses)
        (flagged if quick else others).append(t)
    text = (f"Opened within {QUICK_MINUTES} minutes of closing a loss: " + _compare(flagged, others)) if flagged else (
        f"No trade was opened within {QUICK_MINUTES} minutes of closing a loss.")
    return _check("quick_after_loss", "Quick trade after a loss", flagged, others, text)


def too_many(trades: list[dict]) -> dict:
    by_day: dict[str, list[dict]] = defaultdict(list)
    for t in sorted(trades, key=lambda t: t["opened_at"] or ""):
        by_day[str(t["opened_at"])[:10]].append(t)
    flagged = [t for day in by_day.values() for t in day[BUSY_AFTER:]]
    others = [t for day in by_day.values() for t in day[:BUSY_AFTER]]
    buckets = (("1 to 2 trades", 1, 2), ("3 to 5 trades", 3, 5), ("6 to 10 trades", 6, 10), ("11 or more", 11, 10 ** 9))
    days = []
    for name, low, high in buckets:
        totals = [sum(t["pnl"] for t in day) for day in by_day.values() if low <= len(day) <= high]
        if totals:
            days.append({"name": name, "days": len(totals), "avg_day": round(sum(totals) / len(totals), 2),
                         "total": round(sum(totals), 2)})
    busy = sum(1 for day in by_day.values() if len(day) > BUSY_AFTER)
    text = (f"On {busy} day{'s' if busy != 1 else ''} you took more than {BUSY_AFTER} trades. The trades after the "
            f"{BUSY_AFTER}th of a day: " + _compare(flagged, others)) if flagged else (
        f"You never took more than {BUSY_AFTER} trades in a day.")
    return _check("too_many", "Too many trades in a day", flagged, others, text, days=days)


def after_loss_limit(trades: list[dict], limit: float) -> dict:
    if not limit:
        return {"key": "after_loss_limit", "title": "Trading after the loss limit", "found": False, "trades": 0,
                "pnl": 0.0, "avg": None, "others_avg": None, "cost": 0.0, "keys": [], "off": True,
                "text": "No daily loss limit is set, so this cannot be checked. Set one in Settings."}
    by_day: dict[str, list[dict]] = defaultdict(list)
    for t in trades:
        by_day[str(t["closed_at"])[:10]].append(t)
    hit: dict[str, datetime] = {}
    for day, closed in by_day.items():
        running = 0.0
        for t in sorted(closed, key=lambda t: t["closed_at"]):
            running += t["pnl"]
            if running <= -limit:
                hit[day] = _when(t["closed_at"])
                break
    flagged, others = [], []
    for t in trades:
        opened = _when(t["opened_at"])
        at = hit.get(str(t["opened_at"])[:10])
        (flagged if at and opened and opened > at else others).append(t)
    text = (f"Your booked loss reached the ₹{limit:,.0f} limit on {len(hit)} day{'s' if len(hit) != 1 else ''}, and you "
            f"kept trading: " + _compare(flagged, others)) if flagged else (
        f"You stopped for the day each time the booked loss reached ₹{limit:,.0f}." if hit else
        f"Your booked loss never reached the ₹{limit:,.0f} limit in a day.")
    return _check("after_loss_limit", "Trading after the loss limit", flagged, others, text, limit_days=len(hit))


def held_losers(trades: list[dict]) -> dict:
    def held(t):
        opened, closed = _when(t["opened_at"]), _when(t["closed_at"])
        return (closed - opened).total_seconds() / 60 if opened and closed else None

    wins = [m for t in trades if t["pnl"] > 0 and (m := held(t)) is not None]
    losses = [m for t in trades if t["pnl"] <= 0 and (m := held(t)) is not None]
    out = {"key": "held_losers", "title": "Holding losers longer than winners", "trades": 0, "pnl": 0.0, "avg": None,
           "others_avg": None, "cost": 0.0, "keys": [], "found": False,
           "win_minutes": round(statistics.median(wins), 1) if wins else None,
           "loss_minutes": round(statistics.median(losses), 1) if losses else None}
    if not wins or not losses:
        return {**out, "text": "Needs both winning and losing trades."}
    w, lo = out["win_minutes"], out["loss_minutes"]
    if lo >= HOLD_RATIO * max(w, 1):
        flagged = [t for t in trades if t["pnl"] <= 0 and (held(t) or 0) > w]
        others = [t for t in trades if t not in flagged]
        return {**_check("held_losers", out["title"], flagged, others, ""), **{k: out[k] for k in ("win_minutes", "loss_minutes")},
                "text": f"You held a loser {_minutes(lo)} and a winner {_minutes(w)} (medians). The {len(flagged)} losers "
                        f"held longer than a usual winner lost {_rs(_sum(flagged))}."}
    return {**out, "text": f"You held a loser {_minutes(lo)} and a winner {_minutes(w)} (medians): no sign of hoping "
                           f"losers come back."}


def gave_back(trades: list[dict]) -> dict:
    seen = [t for t in trades if t.get("best_open") is not None]
    flagged = [t for t in seen if t["best_open"] >= GAVE_BACK_MIN and t["pnl"] <= 0]
    others = [t for t in trades if t not in flagged]
    given = round(sum(max(t["best_open"] - t["pnl"], 0) for t in seen), 2)
    out = _check("gave_back", "Profit given back", flagged, others, "", given_back=given, measured=len(seen))
    if not seen:
        out["text"] = "Needs trades held while the desk was running (it samples open profit each minute)."
    elif flagged:
        out["text"] = (f"{len(flagged)} trade{'s were' if len(flagged) != 1 else ' was'} up ₹{GAVE_BACK_MIN:,.0f} or more "
                       f"and closed at a loss, {_rs(_sum(flagged))} in all. Over the {len(seen)} trades measured, the "
                       f"best open profit was {_rs(given)} more than what was booked.")
    else:
        out["text"] = (f"No trade up ₹{GAVE_BACK_MIN:,.0f} or more was closed at a loss. Over the {len(seen)} trades "
                       f"measured, the best open profit was {_rs(given)} more than what was booked.")
    return out


def checks(trades: list[dict], loss_limit: float = 0.0, min_trades: int = 30) -> dict:
    """Every check over closed trades. ``cost`` adds up only the checks that pick out separate trades' losses; a trade
    can appear in several checks, so the costs overlap and are not added together."""
    closed = [t for t in trades if t.get("status") == "Closed" and t.get("opened_at") and t.get("closed_at")]
    items = [bigger_after_losses(closed), quick_after_loss(closed), too_many(closed),
             after_loss_limit(closed, float(loss_limit or 0)), held_losers(closed), gave_back(closed)]
    return {"trades": len(closed), "enough": len(closed) >= min_trades, "min_trades": min_trades, "checks": items}
