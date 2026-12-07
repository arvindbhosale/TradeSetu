"""Price checks for option algo entries: one snapshot of bid, ask and last price for every leg, checked before
any order is sent.

Why: on 2 Dec 2026 a paper iron fly sold NIFTY 25450 PE at 139.75, an old last-trade price, while the 25500 PE next
to it was at 238.90 and the 25450 PE's buyers were near 222. The position showed a ₹11,000 loss a minute later and
hit its maximum loss. A sold put cannot be worth ₹99 less than the put one strike (₹50) above it; that check, and
pricing from the bid and ask instead of the last trade, would have stopped the entry.
"""

from __future__ import annotations

from datetime import datetime

from . import market

QUOTE_AGE_S = 60            # a quote not updated for this long is old (Kite's quote timestamp, not the last trade)
SPREAD_TICKS = 4            # a bid-ask gap of this many ticks is always accepted (cheap far options)
GUARD_WAIT_MIN = 5          # entry waits this long for good prices, then is skipped for the day


def _num(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _when(value) -> datetime | None:
    """Kite's quote time: "2026-12-02 09:19:58" from the REST API, ISO with an offset from kite-mcp-server."""
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    if stamp.year < 2000:                          # Go's zero time: no timestamp given
        return None
    # Kite's REST API gives exchange (IST) time with no offset; kite-mcp-server may add one.
    return stamp.replace(tzinfo=market.IST) if stamp.tzinfo is None else stamp.astimezone(market.IST)


def parse(raw: dict) -> dict:
    """One Kite quote as ``{ltp, bid, ask, time}``: the best buyer's and seller's prices (0 when there is none)."""
    depth = raw.get("depth") or {}

    def best(side: str) -> float:
        rows = depth.get(side) or []
        for row in rows:
            price = _num(row.get("price")) if isinstance(row, dict) else 0.0
            if price > 0 and _num(row.get("quantity")) > 0:
                return price
        return 0.0

    return {"ltp": _num(raw.get("last_price")), "bid": best("buy"), "ask": best("sell"),
            "time": _when(raw.get("timestamp"))}


def mid(q: dict) -> float:
    return (q["bid"] + q["ask"]) / 2 if q.get("bid") and q.get("ask") else 0.0


def mark(q: dict | None, ltp: float | None) -> float | None:
    """The price to value an open leg at: the last trade while it sits between the bid and the ask, else the middle
    of the two (the last trade is then old and would show a profit or loss that is not there)."""
    if not q or not q.get("bid") or not q.get("ask"):
        return ltp
    if ltp and q["bid"] <= ltp <= q["ask"]:
        return ltp
    return mid(q)


def fill_price(q: dict | None, side: str) -> float:
    """What a market-crossing order gets now: the ask for a buy, the bid for a sell. 0 when that side is empty."""
    if not q:
        return 0.0
    return q["ask"] if side == "BUY" else q["bid"]


def quote_problems(legs: list[dict], quotes: dict[str, dict], now: datetime, max_spread_pct: float) -> list[str]:
    """Why these quotes are not good enough to enter on: no buyers or sellers, an old quote, a wide bid-ask gap."""
    out = []
    for g in legs:
        q, name = quotes.get(g["instrument"]), g["tradingsymbol"]
        if q is None:
            out.append(f"{name}: Kite gave no quote")
            continue
        if not q["bid"] or not q["ask"]:
            out.append(f"{name}: no {'buyers' if not q['bid'] else 'sellers'} right now")
            continue
        if q["ask"] < q["bid"]:
            out.append(f"{name}: the quote is crossed (buyers {q['bid']:,.2f}, sellers {q['ask']:,.2f})")
            continue
        if q["time"] is not None and (now - q["time"]).total_seconds() > QUOTE_AGE_S:
            out.append(f"{name}: the quote is old (last update {q['time']:%H:%M:%S})")
            continue
        gap, middle, tick = q["ask"] - q["bid"], mid(q), float(g.get("tick") or 0.05)
        if gap > middle * max_spread_pct / 100 and gap > SPREAD_TICKS * tick + 1e-9:
            out.append(f"{name}: the gap between buyers ({q['bid']:,.2f}) and sellers ({q['ask']:,.2f}) is "
                       f"{gap / middle * 100:.1f}% of the price, more than {max_spread_pct:g}%")
    return out


def strike_problems(legs: list[dict], price: dict[str, float]) -> list[str]:
    """Options of one type and expiry must be priced in strike order: a call is worth less than the call one strike
    lower, and by no more than the strike gap; the other way round for puts. A leg that breaks this has a bad price."""
    out = []
    groups: dict[tuple, list[dict]] = {}
    for g in legs:
        if g.get("type") in ("CE", "PE") and g.get("strike") is not None and price.get(g["instrument"]):
            groups.setdefault((g["type"], g["expiry"]), []).append(g)
    for (kind, _), group in groups.items():
        ordered = sorted({g["strike"]: g for g in group}.values(), key=lambda g: g["strike"])
        for low, high in zip(ordered, ordered[1:], strict=False):
            p_low, p_high = price[low["instrument"]], price[high["instrument"]]
            gap = high["strike"] - low["strike"]
            cheap, dear = (high, low) if kind == "CE" else (low, high)
            p_cheap, p_dear = price[cheap["instrument"]], price[dear["instrument"]]
            slack = max(2 * float(cheap.get("tick") or 0.05), 0.01 * max(p_low, p_high))
            if p_cheap > p_dear + slack:
                out.append(f"{cheap['tradingsymbol']} at {p_cheap:,.2f} costs more than {dear['tradingsymbol']} at "
                           f"{p_dear:,.2f}; it should cost less")
            elif p_dear - p_cheap > gap + slack:
                out.append(f"{cheap['tradingsymbol']} at {p_cheap:,.2f} is {p_dear - p_cheap:,.2f} below "
                           f"{dear['tradingsymbol']} at {p_dear:,.2f}; strikes {gap:g} apart can differ by at most "
                           f"{gap:g}")
    return out


def spread_cost(legs: list[dict], quotes: dict[str, dict]) -> float:
    """Rupees an entry is down the moment it fills by buying at the ask and selling at the bid, valued at the middle
    of bid and ask: half the gap on every leg."""
    total = 0.0
    for g in legs:
        q = quotes.get(g["instrument"])
        if q and q.get("bid") and q.get("ask"):
            total += (q["ask"] - q["bid"]) / 2 * g["quantity"] * g.get("mult", 1)
    return total
