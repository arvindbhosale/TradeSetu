"""Breakeven points of an open option position, and when the index nears or reaches one.

The breakevens are worked out from what was really filled: each leg's average price, the profit or loss already booked
on closed legs, and the charges paid so far. They are the levels where the position neither gains nor loses **if held
to expiry** (the earliest leg's). Before expiry the profit or loss at the same level is different, because the options
still hold time value.

A leg on a later expiry (calendar, diagonal) is valued at the earliest leg's expiry with the volatility its price
implies now, so those breakevens are estimates that move with volatility and are worked out again on every check.

``track`` decides the alerts: one when the price comes within ``near`` points of a breakeven, one when it reaches or
jumps past it. The pair is armed again only once the price has moved ``REARM`` times that distance away, so a price
hovering at a level does not repeat them.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta

import numpy as np

from .options import EXPIRY_CLOSE, RATE, bs_price, implied_vol, years_to

REARM = 2.0
NIFTY_NEAR = 25.0
REACH = 0.5                 # look for breakevens from 50% below to 50% above the price
QUIET = timedelta(minutes=15)     # the same alert at the same level is not sent again within this time
FLAT_RUPEES = 0.5           # a payoff that never moves more than this has no breakeven


def default_near(underlying: str, spot: float, index: bool = True) -> float:
    """The distance of the first alert when none is set: 25 points on NIFTY and the same share (0.1%) of any other
    index; 0.25% of a stock or a metal, which move more."""
    if underlying == "NIFTY":
        return NIFTY_NEAR
    points = spot * (0.001 if index else 0.0025)
    return float(5 * round(points / 5)) if points >= 20 else round(points, 2)


def signature(legs: list[dict]) -> list:
    """What the breakevens depend on besides prices: it changes when a leg fills, closes, or changes size."""
    return [[g["instrument"], g["open_qty"], round(g["avg"], 2)] for g in legs if g["open_qty"]]


def horizon(legs: list[dict]) -> str | None:
    """The expiry the breakevens are at: the earliest open option leg's."""
    return min((g["expiry"] for g in legs if g["open_qty"] and g["type"] != "FUT"), default=None)


def estimated(legs: list[dict]) -> bool:
    """Whether an open leg outlives the earliest expiry, so the breakevens move with volatility."""
    first = horizon(legs)
    return first is not None and any(g["open_qty"] and g["expiry"] > first for g in legs)


def find(legs: list[dict], prices: dict[str, float], spot: float, now: datetime,
         close: time = EXPIRY_CLOSE) -> list[dict] | None:
    """The breakevens as ``[{"level", "loss_below"}]``, lowest first; [] when there is none, None when they cannot be
    worked out (no price for a leg on a later expiry)."""
    first = horizon(legs)
    if first is None or not spot > 0:
        return None
    held = [g for g in legs if g["open_qty"]]
    booked = sum(g["realized"] - g["charges"] for g in legs)
    until_first = years_to(first, now, close)
    later = [g for g in held if g["expiry"] > first]
    if any(not prices.get(g["instrument"]) for g in later):
        return None
    vols = {g["instrument"]: implied_vol(prices[g["instrument"]], spot, g["strike"], years_to(g["expiry"], now, close),
                                         g["type"]) for g in later if g["type"] != "FUT"}
    known = [v for v in vols.values() if v]
    if vols and not known:
        return None
    # A price at or below intrinsic value implies no volatility: the other later legs' is used for that one.
    vols = {name: v or float(np.median(known)) for name, v in vols.items()}

    def worth(g: dict, s: float) -> float:
        left = years_to(g["expiry"], now, close) - until_first
        if g["type"] == "FUT":
            total = left + until_first
            premium = prices[g["instrument"]] - spot if left > 0 else 0.0
            return s + (premium * left / total if total > 0 else 0.0)
        if left <= 0:
            return max(s - g["strike"], 0.0) if g["type"] == "CE" else max(g["strike"] - s, 0.0)
        return bs_price(s, g["strike"], left, vols[g["instrument"]], g["type"], RATE)

    def pnl(s: float) -> float:
        return booked + sum(g["action"] * (worth(g, s) - g["avg"]) * g["open_qty"] * g.get("mult", 1) for g in held)

    low, high = spot * (1 - REACH), spot * (1 + REACH)
    strikes = {g["strike"] for g in held if g["type"] != "FUT" and low < g["strike"] < high}
    # Between strikes the payoff at expiry is a straight line, so those points are exact; the rest of the grid is for
    # the curve of a later leg.
    grid = sorted({low, high} | strikes | (set(np.linspace(low, high, 401).tolist()) if later else set()))
    curve = [pnl(s) for s in grid]
    if max(curve) - min(curve) < FLAT_RUPEES:
        return []
    out = []
    for a, b, pa, pb in zip(grid, grid[1:], curve, curve[1:], strict=False):
        if (pa < 0) != (pb < 0):
            out.append({"level": round(a + (b - a) * pa / (pa - pb), 2), "loss_below": pa < 0})
    return out


def arm(points: list[dict], spot: float) -> list[dict]:
    """New breakevens with nothing alerted yet; each remembers the side the price is on now."""
    return [{**p, "side": 1 if spot >= p["level"] else -1, "stage": 0} for p in points]


def carry(old: list[dict], new: list[dict], within: float | None = None) -> list[dict] | None:
    """``new`` levels with the alerts already sent for ``old`` ones; None when they are not the same breakevens (a
    different number or shape, or one moved more than ``within`` points)."""
    if [p["loss_below"] for p in old] != [p["loss_below"] for p in new]:
        return None
    if within is not None and any(abs(a["level"] - b["level"]) > within for a, b in zip(old, new, strict=True)):
        return None
    return [{**b, "side": a["side"], "stage": a["stage"]} for a, b in zip(old, new, strict=True)]


def track(points: list[dict], spot: float, near: float) -> list[tuple[str, dict]]:
    """The alerts due at ``spot``: ("near" or "reached", breakeven). ``points`` is updated in place."""
    events = []
    for p in points:
        gap = spot - p["level"]
        side = p["side"] if gap == 0 else 1 if gap > 0 else -1
        if gap == 0 or side != p["side"]:            # also a jump past the "near" zone, or over a night
            if p["stage"] < 2:
                events.append(("reached", p))
            p["stage"], p["side"] = 2, side
        elif abs(gap) >= REARM * near:
            p["stage"] = 0
        elif abs(gap) <= near and p["stage"] == 0:
            p["stage"] = 1
            events.append(("near", p))
    return events


def in_loss(p: dict) -> bool:
    """Whether the side of ``p`` the price is on loses if held to expiry."""
    return (p["side"] < 0) == p["loss_below"]


def repeated(sent: list[dict], kind: str, p: dict, near: float, now: datetime) -> bool:
    """Whether this alert went out in the last ``QUIET`` minutes for the same breakeven. A calendar's breakevens can
    vanish and come back as volatility moves, which arms them afresh. Notes the alert in ``sent`` when it did not."""
    since = (now - QUIET).isoformat()
    sent[:] = [x for x in sent if x["at"] > since]
    if any(x["kind"] == kind and x["loss_below"] == p["loss_below"] and abs(x["level"] - p["level"]) <= REARM * near
           for x in sent):
        return True
    sent.append({"kind": kind, "level": p["level"], "loss_below": p["loss_below"], "at": now.isoformat()})
    return False
