"""An estimate of the margin an Indian broker blocks for a set of futures and options on one underlying.

It follows the clearing corporations' published method (NSE Clearing; BSE's uses the same limits):

- **SPAN.** The whole position is revalued in 16 cases: the underlying moves by 0, 1/3, 2/3 and all of the *price scan
  range* up and down, each with volatility up and down, and by twice the range with 35% of the loss counted. The worst
  loss, less the position's net option value (so a sold option's premium adds to it), is the SPAN margin, never below
  zero. The range is 9.3% of the price for indices and 14.2% for stocks, or √2 × 6 daily standard deviations when that
  is more; twice that number of points applies over nine months. A bought option cuts the loss, so hedges cut SPAN.
- **Calendar spread charge.** Legs that offset each other across expiries pay 1.75% of the price per offset unit of
  delta. On its expiry day a leg no longer offsets later ones.
- **Exposure margin** (extreme loss margin). A % of the *contract value* of every sold option and every future, and a
  hedge does **not** reduce it: 2% for indices (3% when the sold strike is over 10% out of the money, 5% over nine
  months, 2% more on expiry day), 3.5% for stocks, 1% for MCX. A futures calendar spread pays a third of one side.
- **Premium.** What the position pays, net, for its options.

So a fully hedged position still blocks at least the exposure margin of its sold legs. The broker's own figure moves
with the day's risk files; ``desk.margin`` asks for it where the broker has such an API.
"""

from __future__ import annotations

from .fno import INDICES
from .options import bs_price

INDEX, STOCK, METAL = "index", "stock", "metal"
RATE = 0.08                    # interest rate in NSE's SPAN file
MIN_SCAN = {INDEX: 9.3, STOCK: 14.2, METAL: 0.0}          # price scan range, % of the price, at least
EXPOSURE = {INDEX: 2.0, STOCK: 3.5, METAL: 1.0}           # % of the contract value
FAR_OTM = {INDEX: (0.10, 3.0), STOCK: (0.30, 5.25)}       # sold this far out of the money: that %
LONG_DATED_YEARS, LONG_DATED_SCAN, LONG_DATED_EXPOSURE = 0.75, 17.7 / 9.3, 5.0
EXPIRY_DAY_EXTRA = 2.0         # SEBI, sold index options on their expiry day, % of the contract value
CALENDAR_CHARGE = 1.75         # % of the price
SPAN_VOL = {INDEX: 0.17, STOCK: 0.30, METAL: 0.20}        # SPAN's slow-moving volatility (Dec 2026 files)
INDEX_VOL = {"BANKNIFTY": 0.20, "BANKEX": 0.20, "FINNIFTY": 0.21, "MIDCPNIFTY": 0.22, "NIFTYNXT50": 0.20}
MIN_VOL_SCAN = {INDEX: 0.04, STOCK: 0.10, METAL: 0.04}    # volatility scan range, or 25% of the volatility
DEFAULT_YEARS = {"near": 7 / 365}                         # a leg given without its expiry; later series: 35 days
DAY = 1 / 365
# (price move in scan ranges, volatility move in volatility ranges, share of the loss counted)
SCENARIOS = tuple((sign * step / 3, vol, 1.0) for step in range(4) for sign in ((1, -1) if step else (1,))
                  for vol in (1, -1)) + ((2.0, 0, 0.35), (-2.0, 0, 0.35))


def default_margin_pct(underlying: str | None) -> float:
    """SPAN + exposure of a future at the exchange's minimum, % of the contract value."""
    kind = kind_of(underlying)
    return 12.0 if kind == METAL else round(MIN_SCAN[kind] + EXPOSURE[kind], 2)


def kind_of(underlying: str | None) -> str:
    from .mcx import METALS

    name = (underlying or "NIFTY").upper()
    return INDEX if name in INDICES else METAL if name in METALS else STOCK


def _leg_years(g: dict, today) -> float:
    if g.get("years") is not None:
        return max(float(g["years"]), 0.0)
    if g.get("expiry") is not None and today is not None:
        import pandas as pd

        return max((pd.Timestamp(g["expiry"]).normalize() - pd.Timestamp(today).normalize()).days, 0) / 365
    return DEFAULT_YEARS.get(g.get("series", "near"), 35 / 365)


def _losses(g: dict, spot: float, years: float, scan: float, vol: float, vol_scan: float) -> tuple[list[float], float]:
    """One bought unit's loss in each case, and its delta. A bought option cannot lose more than its price."""
    if g["type"] == "FUT":
        return [-move * scan * share for move, _, share in SCENARIOS], 1.0

    def price(s: float, t: float, v: float) -> float:
        return bs_price(max(s, 0.01), g["strike"], max(t, 1e-6), max(v, 0.01), g["type"], RATE)

    now = price(spot, years, vol)
    losses = [min(float(g["entry"]), (now - price(spot + move * scan, years - DAY, vol + dv * vol_scan)) * share)
              for move, dv, share in SCENARIOS]
    bump = spot * 0.001
    return losses, (price(spot + bump, years, vol) - price(spot - bump, years, vol)) / (2 * bump)


def _span(rows: list[dict], spot: float) -> float:
    """Worst case plus calendar spread charge, less net option value, a unit of the position."""
    worst = max(sum(r["n"] * r["losses"][i] for r in rows) for i in range(len(SCENARIOS)))
    by_expiry: dict[float, float] = {}
    for r in rows:
        key = round(r["years"], 4)
        by_expiry[key] = by_expiry.get(key, 0.0) + r["n"] * r["delta"]
    offset = min(sum(d for d in by_expiry.values() if d > 0), -sum(d for d in by_expiry.values() if d < 0))
    option_value = sum(r["n"] * r["leg"]["entry"] for r in rows if r["leg"]["type"] != "FUT")
    return max(max(worst, 0.0) + offset * CALENDAR_CHARGE / 100 * spot - option_value, 0.0)


def position_margin(legs: list[dict], spot: float, qty: int, margin_pct: float = 0.0, underlying: str | None = None,
                    today=None) -> dict:
    """``{"span", "exposure", "premium", "total"}`` in rupees for ``qty`` units (lots × lot size) of the position.

    ``legs`` carry action (1 bought, −1 sold), type (CE, PE, FUT), strike, ratio, entry (premium per unit) and when they
    expire: ``years``, or ``expiry`` with ``today``, else their ``series``. ``margin_pct`` (SPAN + exposure of a future,
    % of its value) raises the price scan range above the exchange's minimum; a lower one is not used."""
    kind = kind_of(underlying)
    base_scan = max(MIN_SCAN[kind], margin_pct - EXPOSURE[kind])
    vol = INDEX_VOL.get((underlying or "").upper(), SPAN_VOL[kind])
    vol_scan = max(MIN_VOL_SCAN[kind], 0.25 * vol)
    rows, exposure = [], 0.0
    futures: dict[float, int] = {}
    for g in legs:
        n = g["action"] * g.get("ratio", 1)
        if not n:
            continue
        years = _leg_years(g, today)
        long_dated = years > LONG_DATED_YEARS and kind == INDEX
        scan = base_scan * (LONG_DATED_SCAN if long_dated else 1) / 100 * spot
        losses, delta = _losses(g, spot, years, scan, vol, vol_scan)
        rows.append({"leg": g, "n": n, "years": years, "losses": losses, "delta": delta})
        if g["type"] == "FUT":
            futures[round(years, 4)] = futures.get(round(years, 4), 0) + n
        elif n < 0:
            pct = EXPOSURE[kind]
            if kind in FAR_OTM:
                away = (g["strike"] / spot - 1) * (1 if g["type"] == "CE" else -1)
                pct = FAR_OTM[kind][1] if away > FAR_OTM[kind][0] else pct
            if long_dated:
                pct = LONG_DATED_EXPOSURE
            if kind == INDEX and years < DAY:
                pct += EXPIRY_DAY_EXTRA
            exposure += -n * pct / 100 * spot
    bought = sum(n for n in futures.values() if n > 0)
    sold = -sum(n for n in futures.values() if n < 0)
    exposure += (abs(bought - sold) + min(bought, sold) / 3) * EXPOSURE[kind] / 100 * spot
    # A leg expiring today is margined on its own: no calendar spread benefit on expiry day.
    today_rows, later = [r for r in rows if r["years"] < DAY], [r for r in rows if r["years"] >= DAY]
    span = sum(_span(group, spot) for group in (today_rows, later) if group)
    premium = max(sum(g["action"] * g.get("ratio", 1) * g["entry"] for g in legs if g["type"] != "FUT"), 0.0)
    out = {"span": span * qty, "exposure": exposure * qty, "premium": premium * qty}
    return {**out, "total": sum(out.values())}
