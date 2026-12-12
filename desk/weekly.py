"""The weekly review sent on Telegram on Saturday morning (and on /week): the week's result, its best and worst day
and setup, the mistakes you ticked, the habits the week's trades show (``behaviour``), and the trades still to review.

Built from the trade journal (``results.positions``), so figures are booked results after charges, live and paper
separately. A pure function of the trades, so it is tested without Telegram.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, timedelta

from .behaviour import checks


def week_of(day: date) -> tuple[date, date]:
    """The Monday and Sunday of the week before ``day``'s week when ``day`` is a Monday to Friday; on a Saturday or
    Sunday, the week that is ending (the review is read at the weekend)."""
    monday = day - timedelta(days=day.weekday())
    if day.weekday() < 5:
        monday -= timedelta(days=7)
    return monday, monday + timedelta(days=6)


def _rs(value: float) -> str:
    return ("+" if value > 0 else "−" if value < 0 else "") + f"₹{abs(value):,.0f}"


def _in(trade: dict, start: date, end: date) -> bool:
    closed = str(trade.get("closed_at") or "")[:10]
    return trade.get("status") == "Closed" and start.isoformat() <= closed <= end.isoformat()


def account_lines(trades: list[dict], start: date, end: date, loss_limit: float = 0.0) -> list[str]:
    """The review of one account for the week ``start``..``end``; empty when nothing closed that week."""
    week = [t for t in trades if _in(t, start, end)]
    if not week:
        return []
    before = [t for t in trades if _in(t, start - timedelta(days=7), start - timedelta(days=1))]
    total = sum(t["pnl"] for t in week)
    wins = sum(1 for t in week if t["pnl"] > 0)
    lines = [f"Booked: {_rs(total)} from {len(week)} trade{'s' if len(week) != 1 else ''} ({wins} won, "
             f"{len(week) - wins} lost)"]
    if before:
        lines.append(f"Week before: {_rs(sum(t['pnl'] for t in before))} from {len(before)} trades")
    days: dict[str, float] = defaultdict(float)
    for t in week:
        days[str(t["closed_at"])[:10]] += t["pnl"]
    if len(days) > 1:
        best, worst = max(days, key=days.get), min(days, key=days.get)
        name = lambda d: date.fromisoformat(d).strftime("%a %d %b")  # noqa: E731
        lines.append(f"Best day: {name(best)} {_rs(days[best])} · Worst day: {name(worst)} {_rs(days[worst])}")
    setups: dict[str, list[float]] = defaultdict(list)
    for t in week:
        setup = (t.get("note") or {}).get("setup")
        if setup:
            setups[setup].append(t["pnl"])
    if setups:
        ranked = sorted(setups.items(), key=lambda kv: sum(kv[1]))
        top, low = ranked[-1], ranked[0]
        line = f"Best setup: {top[0]} {_rs(sum(top[1]))} ({len(top[1])})"
        if low[0] != top[0]:
            line += f" · Worst setup: {low[0]} {_rs(sum(low[1]))} ({len(low[1])})"
        lines.append(line)
    mistakes = Counter(m for t in week for m in (t.get("note") or {}).get("mistakes") or [])
    if mistakes:
        lines.append("Mistakes ticked: " + ", ".join(f"{m} ×{n}" for m, n in mistakes.most_common(4)))
    found = [c for c in checks(week, loss_limit)["checks"] if c["found"] and c["trades"]]
    for c in found[:4]:
        lines.append(f"⚠️ {c['title']}: {c['trades']} trade{'s' if c['trades'] != 1 else ''}, {_rs(c['pnl'])}")
    unreviewed = sum(1 for t in week if not ((t.get("note") or {}).get("followed_plan") or (t.get("note") or {}).get("lesson")))
    if unreviewed:
        lines.append(f"Not reviewed yet: {unreviewed} of {len(week)} trades (Journal & alerts page)")
    return lines


def review_text(by_mode: dict[str, list[dict]], start: date, end: date, loss_limit: float = 0.0) -> str:
    parts = []
    for mode in ("live", "paper"):
        lines = account_lines(by_mode.get(mode) or [], start, end, loss_limit)
        if lines:
            parts.append(("🔴 LIVE" if mode == "live" else "📝 PAPER") + "\n" + "\n".join(lines))
    if not parts:
        return ""
    return (f"🗓️ Week review {start:%d %b} to {end:%d %b %Y}\n\n" + "\n\n".join(parts)
            + "\n\nBooked results after charges, from your trade journal.")
