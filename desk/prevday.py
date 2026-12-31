"""Previous Day Breakout: an intraday NIFTY option-buying strategy on the 5-minute index chart.

The rules (one trade a day, bought options only, everything closed the same day):

- **Levels.** Yesterday's high and low, read from the candle *bodies* (the wicks are left out), or from the full
  candles under Advanced.
- **Breakout** (the day opens inside those levels). Two 5-minute candles close beyond a level, the second one a
  good candle: buy a CE above the high, a PE below the low. One very big candle (body of ``big`` points or more)
  is enough on its own.
- **Trap** (the day opens inside). A candle closes beyond a level, then within ``trap_window`` candles a good
  candle closes back inside: buy the other way. It lost money on its own over 2017-2026, so it is off by default.
- **Gap fill** (the day opens outside yesterday's levels). Before ``gap_until`` (11:00), a good candle closes
  beyond the first candle's body, back towards yesterday's close, with at least ``min_gap`` points still left to
  that close: buy that way (a PE on a gap up, a CE on a gap down).
- **Good candle.** For a buy (CE) a green candle with a small top wick; for a PE a red candle with a small bottom
  wick (the wick on the wrong side at most ``wick`` of the candle's range), and a body of at least ``min_body``
  of the range.
- **Stoploss** on the index: past the swing of the last three candles, plus ``buffer`` (15%) more. When that is
  more than ``max_risk`` points, past the setup candle alone; a very big candle uses its middle. Kept between
  ``min_risk`` and ``max_risk`` points. **Target**: ``rr`` (2) times the stoploss distance. Optional: move the
  stoploss to the entry once the index has gone ``be_at`` of the way to the target.
- **Strike** by how many trading days are left to the weekly expiry, from a table you set (the defaults are for
  NIFTY's Tuesday expiry: expiry day 150 ITM, Monday 100 ITM, Friday the ATM on the ITM side, Thursday the ATM on
  the OTM side, Wednesday 100 OTM).

This module only reads candles. ``run`` is the backtest; ``scan`` is what Pro Scalper shows during the day (see
``PrevDayWatch``). The backtest prices the options with Black-Scholes on India VIX × ``iv_scale`` on a trading-day
clock (a trading day is 1/252 of a year; the session left today counts 0.8 of a day): Kite keeps no candles for
expired contracts. Real premiums differ, most on expiry day, which is where this strategy makes its money.
"""

from __future__ import annotations

import contextlib
import json
import math
import threading
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from . import market

NAME = "Previous Day Breakout"
UNDERLYING = "NIFTY"
STEP = 50
SETUPS = {"breakout": "Breakout", "trap": "Trap", "gap": "Gap fill"}
# The strike for each row of the table, in index points from the strike nearest the index on the side named.
STRIKES = {
    "itm200": "200 ITM", "itm150": "150 ITM", "itm100": "100 ITM", "itm50": "50 ITM", "atm_itm": "ATM, ITM side",
    "atm": "ATM (nearest)", "atm_otm": "ATM, OTM side", "otm50": "50 OTM", "otm100": "100 OTM", "otm150": "150 OTM",
    "otm200": "200 OTM",
}
# Rows of the table: trading days left to the weekly expiry (4 = four or more).
DAYS_LEFT = {0: "Expiry day (Tuesday)", 1: "1 day before (Monday)", 2: "2 days before (Friday)",
             3: "3 days before (Thursday)", 4: "4 or more days before (Wednesday)"}
DEFAULT_TABLE = {0: "itm150", 1: "itm100", 2: "atm_itm", 3: "atm_otm", 4: "otm100"}
# NIFTY's weekly expiry: Thursday until August 2025, Tuesday from September 2025.
TUESDAY_FROM = date(2025, 9, 1)
SESSION_MINUTES = 375
CLOSE = (15, 30)


@dataclass
class Rules:
    setups: tuple = ("breakout", "gap")
    levels: str = "body"            # body: yesterday's candle bodies; wick: the full candles
    wick: float = 0.25              # the wick on the wrong side, at most this share of the candle's range
    min_body: float = 0.35          # the body, at least this share of the range
    big: float = 50.0               # a body this many points or more breaks out alone
    trap_window: int = 3            # a trap must close back inside within this many candles
    min_gap: float = 30.0           # gap fill: points still left to yesterday's close
    gap_until: str = "11:00"        # gap fill: only before this time
    last_entry: str = "14:30"       # no new setup after this candle
    buffer: float = 0.15            # stoploss room beyond the swing
    min_risk: float = 15.0
    max_risk: float = 50.0
    rr: float = 2.0                 # target = rr x the stoploss distance
    be_at: float = 0.0              # move the stoploss to the entry at this share of the way to the target; 0 = off
    table: dict = field(default_factory=lambda: dict(DEFAULT_TABLE))

    @classmethod
    def of(cls, raw: dict | None) -> Rules:
        """Rules from a form or saved settings, checked; unknown keys are ignored, missing ones take defaults."""
        raw = dict(raw or {})
        out = cls()
        if "setups" in raw:
            setups = raw["setups"]
            if not isinstance(setups, (list, tuple)) or not setups or not all(s in SETUPS for s in setups):
                raise ValueError("Tick at least one setup: Breakout, Trap or Gap fill.")
            out.setups = tuple(s for s in SETUPS if s in setups)
        if "levels" in raw:
            if raw["levels"] not in ("body", "wick"):
                raise ValueError("Yesterday's levels come from the candle bodies or the full candles.")
            out.levels = raw["levels"]
        numbers = {"wick": (0, 1, "Wick limit (share of the candle)"), "min_body": (0, 1, "Smallest body (share of the candle)"),
                   "big": (5, 1000, "Big candle (points)"), "trap_window": (1, 20, "Trap: candles to come back inside"),
                   "min_gap": (0, 1000, "Gap fill: smallest gap left (points)"), "buffer": (0, 1, "Stoploss room"),
                   "min_risk": (1, 500, "Smallest stoploss (points)"), "max_risk": (1, 1000, "Largest stoploss (points)"),
                   "rr": (0.5, 10, "Target (times the stoploss)"), "be_at": (0, 1, "Move stoploss to cost at")}
        for key, (low, high, label) in numbers.items():
            if key not in raw:
                continue
            try:
                value = float(raw[key])
            except (TypeError, ValueError):
                raise ValueError(f"{label} must be a number.") from None
            if not math.isfinite(value) or not low <= value <= high:
                raise ValueError(f"{label} must be between {low:g} and {high:g}.")
            setattr(out, key, int(value) if key == "trap_window" else value)
        if out.min_risk > out.max_risk:
            raise ValueError("The smallest stoploss is above the largest.")
        for key in ("gap_until", "last_entry"):
            if key in raw:
                text = str(raw[key])
                try:
                    hh, mm = (int(x) for x in text.split(":"))
                except ValueError:
                    raise ValueError(f"{key.replace('_', ' ')} must be a time like 11:00.") from None
                if not (9, 15) <= (hh, mm) <= (15, 30):
                    raise ValueError(f"{key.replace('_', ' ')} must be in market hours.")
                setattr(out, key, f"{hh:02d}:{mm:02d}")
        if "table" in raw:
            table = raw["table"]
            if not isinstance(table, dict):
                raise ValueError("The strike table must give a strike for each row.")
            clean = dict(DEFAULT_TABLE)
            for row, choice in table.items():
                try:
                    row = int(row)
                except (TypeError, ValueError):
                    raise ValueError("Strike table rows are days left to expiry, 0 to 4.") from None
                if row not in DAYS_LEFT or choice not in STRIKES:
                    raise ValueError("Pick a strike for each row of the table.")
                clean[row] = choice
            out.table = clean
        return out

    def view(self) -> dict:
        out = asdict(self)
        out["setups"] = list(self.setups)
        out["table"] = {str(k): v for k, v in self.table.items()}
        return out


# -- candles -----------------------------------------------------------------------------------------------------

def _clock(text: str) -> tuple[int, int]:
    hh, mm = text.split(":")
    return int(hh), int(mm)


def ist_naive(bars: pd.DataFrame) -> pd.DataFrame:
    """Candles indexed by IST wall-clock time without a timezone, sorted."""
    frame = bars.copy()
    if frame.index.tz is not None:
        frame.index = frame.index.tz_convert(market.IST).tz_localize(None)
    return frame.sort_index()


def by_day(bars: pd.DataFrame) -> list[tuple[date, pd.DataFrame]]:
    frame = ist_naive(bars)
    return [(d, g) for d, g in frame.groupby(frame.index.date) if len(g)]


def yesterday_levels(prev: pd.DataFrame, how: str = "body") -> tuple[float, float]:
    if how == "wick":
        return float(prev["High"].max()), float(prev["Low"].min())
    o, c = prev["Open"].to_numpy(float), prev["Close"].to_numpy(float)
    return float(np.maximum(o, c).max()), float(np.minimum(o, c).min())


def good(o: float, h: float, l: float, c: float, side: int, rules: Rules) -> bool:  # noqa: E741
    """A good candle to buy on: green with a small top wick (side 1), red with a small bottom wick (side -1)."""
    span = h - l
    if span <= 0 or abs(c - o) < rules.min_body * span:
        return False
    if side > 0:
        return c > o and h - c <= rules.wick * span
    return c < o and c - l <= rules.wick * span


def stop_distance(o, h, l, c, i: int, side: int, entry: float, rules: Rules) -> float:  # noqa: E741
    """Index points from the entry to the stoploss (arrays of the day's candles, ``i`` the setup candle)."""
    if abs(c[i] - o[i]) >= rules.big:
        risk = abs(c[i] - (o[i] + c[i]) / 2) * (1 + rules.buffer)
    else:
        start = max(0, i - 2)
        swing = l[start:i + 1].min() if side > 0 else h[start:i + 1].max()
        risk = abs(entry - swing) * (1 + rules.buffer)
        if risk > rules.max_risk:
            risk = abs(entry - (l[i] if side > 0 else h[i])) * (1 + rules.buffer)
    return float(min(max(risk, rules.min_risk), rules.max_risk))


def scan(day: pd.DataFrame, prev: pd.DataFrame, rules: Rules) -> dict:
    """Today's levels and the first setup in ``day`` (finished 5-minute candles only), with its stoploss and target.

    ``setup`` is None while there is none. ``opened`` is "inside", "gap_up" or "gap_down"."""
    day, prev = ist_naive(day), ist_naive(prev)
    high, low = yesterday_levels(prev, rules.levels)
    prev_close = float(prev["Close"].iloc[-1])
    out = {"high": round(high, 2), "low": round(low, 2), "prev_close": round(prev_close, 2), "opened": None,
           "first_body": None, "setup": None, "status": "Waiting for the first 5-minute candle."}
    if not len(day):
        return out
    o, h, l, c = (day[k].to_numpy(float) for k in ("Open", "High", "Low", "Close"))  # noqa: E741
    stamps = day.index
    last = _clock(rules.last_entry)
    gap_until = _clock(rules.gap_until)

    def made(i, side, kind, why):
        entry = float(c[i])
        risk = stop_distance(o, h, l, c, i, side, entry, rules)
        return {"index": i, "at": stamps[i].strftime("%H:%M"), "time": stamps[i], "side": side,
                "option": "CE" if side > 0 else "PE", "kind": kind, "name": SETUPS[kind if kind != "gap" else "gap"],
                "entry": round(entry, 2), "risk": round(risk, 2), "stop": round(entry - side * risk, 2),
                "target": round(entry + side * risk * rules.rr, 2), "why": why}

    opened = float(o[0])
    if low <= opened <= high:
        out["opened"] = "inside"
        out["status"] = "Opened inside yesterday's levels: watching for a breakout" + (" or a trap." if "trap" in rules.setups else ".")
        state, since = 0, -99
        for i in range(len(day)):
            if (stamps[i].hour, stamps[i].minute) > last:
                out["status"] = f"No setup by {rules.last_entry}: no trade today."
                break
            above, below = c[i] > high, c[i] < low
            if (state == 0 or (state == 1 and below) or (state == -1 and above)) and (above or below):
                s = 1 if above else -1
                word = "high" if s > 0 else "low"
                if "breakout" in rules.setups and abs(c[i] - o[i]) >= rules.big and good(o[i], h[i], l[i], c[i], s, rules):
                    out["setup"] = made(i, s, "breakout", f"One big {'green' if s > 0 else 'red'} candle "
                                        f"({abs(c[i] - o[i]):.0f} points) closed {'above' if s > 0 else 'below'} "
                                        f"yesterday's {word} ({high if s > 0 else low:,.2f}).")
                    return out
                state, since = s, i
                continue
            if state:
                s = state
                word = "high" if s > 0 else "low"
                level = high if s > 0 else low
                outside = above if s > 0 else below
                if outside:
                    since = i
                    if "breakout" in rules.setups and good(o[i], h[i], l[i], c[i], s, rules):
                        out["setup"] = made(i, s, "breakout", f"Two 5-minute candles closed {'above' if s > 0 else 'below'} "
                                            f"yesterday's {word} ({level:,.2f}); the {stamps[i]:%H:%M} candle is "
                                            f"{'green with almost no top wick' if s > 0 else 'red with almost no bottom wick'}.")
                        return out
                elif i - since <= rules.trap_window:
                    if "trap" in rules.setups and good(o[i], h[i], l[i], c[i], -s, rules):
                        out["setup"] = made(i, -s, "trap", f"The index broke yesterday's {word} ({level:,.2f}) and the "
                                            f"{stamps[i]:%H:%M} candle closed back inside: a trap. Buying the other way.")
                        return out
                else:
                    state = 0
        return out
    if "gap" not in rules.setups:
        out["opened"] = "gap_up" if opened > high else "gap_down"
        out["status"] = "Opened outside yesterday's levels and Gap fill is off: no trade today."
        return out
    up = opened > high
    out["opened"] = "gap_up" if up else "gap_down"
    body_low, body_high = min(o[0], c[0]), max(o[0], c[0])
    out["first_body"] = {"high": round(float(body_high), 2), "low": round(float(body_low), 2)}
    out["status"] = (f"Gap {'up' if up else 'down'}: watching for a close {'below' if up else 'above'} the first "
                     f"candle's body ({body_low if up else body_high:,.2f}) before {rules.gap_until}.")
    filled = False
    for i in range(1, len(day)):
        t = (stamps[i].hour, stamps[i].minute)
        if t >= gap_until:
            if not filled:
                out["status"] = f"No gap fill before {rules.gap_until}: no trade today."
            break
        side = -1 if up else 1
        room = (c[i] - prev_close) if up else (prev_close - c[i])
        beyond = c[i] < body_low if up else c[i] > body_high
        if beyond and good(o[i], h[i], l[i], c[i], side, rules):
            if room < rules.min_gap:
                filled = True
                out["status"] = (f"The gap is nearly filled ({room:.0f} points left to yesterday's close, less than "
                                 f"{rules.min_gap:g}): no gap-fill trade.")
                continue
            out["setup"] = made(i, side, "gap", f"Gap {'up' if up else 'down'}; the {stamps[i]:%H:%M} candle closed "
                                f"{'below' if up else 'above'} the first candle's body with {room:.0f} points left to "
                                f"yesterday's close ({prev_close:,.2f}).")
            return out
    return out


# -- strikes and expiry ------------------------------------------------------------------------------------------

def strike_of(spot: float, option: str, choice: str, step: int = STEP) -> float:
    """The strike for ``choice`` (a key of STRIKES): ITM/OTM in index points from the nearest strike on that side."""
    below, above = math.floor(spot / step) * step, math.ceil(spot / step) * step
    itm_base, otm_base = (below, above) if option == "CE" else (above, below)
    if choice == "atm":
        return float(round(spot / step) * step)
    if choice == "atm_itm":
        return float(itm_base)
    if choice == "atm_otm":
        return float(otm_base)
    points = int(choice[3:])
    if choice.startswith("itm"):
        return float(itm_base - points if option == "CE" else itm_base + points)
    return float(otm_base + points if option == "CE" else otm_base - points)


def trading_days_between(start: date, end: date) -> int:
    """Trading days after ``start`` up to and including ``end`` (weekends and Settings holidays left out)."""
    if end <= start:
        return 0
    holidays = sorted(market.HOLIDAYS)
    return int(np.busday_count(start + timedelta(days=1), end + timedelta(days=1), holidays=holidays))


def weekly_expiry(day: date) -> date:
    """NIFTY's weekly expiry on or after ``day``: Thursday until August 2025, Tuesday after; a holiday moves it back."""
    weekday = 1 if day >= TUESDAY_FROM else 3
    expiry = day + timedelta(days=(weekday - day.weekday()) % 7)
    moved = expiry
    while moved.strftime("%Y-%m-%d") in market.HOLIDAYS or moved.weekday() >= 5:
        moved -= timedelta(days=1)
    if moved < day:          # the expiry moved before today: this week's is gone, take next week's
        return weekly_expiry(expiry + timedelta(days=1))
    return moved


def days_left_row(day: date, expiry: date) -> int:
    return min(trading_days_between(day, expiry), 4)


def trading_years(moment: datetime, expiry: date) -> float:
    """Years to the expiry close on a trading-day clock: each trading day 1/252, today's session left 0.8 of one."""
    close = datetime(moment.year, moment.month, moment.day, *CLOSE)
    left_today = max((close - moment.replace(tzinfo=None)).total_seconds() / 60, 0) / SESSION_MINUTES * 0.8
    return (trading_days_between(moment.date(), expiry) + left_today) / 252


# -- the backtest ----------------------------------------------------------------------------------------------------

def _exit_walk(day: pd.DataFrame, setup: dict, rules: Rules, square_off: tuple[int, int]) -> tuple[pd.Timestamp, float, str, bool]:
    """Where the index left the trade: (time, index level, reason, both stop and target inside one candle)."""
    side, entry = setup["side"], setup["entry"]
    stop, target = setup["stop"], setup["target"]
    be_level = entry + side * (target - entry) * rules.be_at / 1 if rules.be_at else None
    moved = False
    stamps = day.index
    o, h, l, c = (day[k].to_numpy(float) for k in ("Open", "High", "Low", "Close"))  # noqa: E741
    for j in range(setup["index"] + 1, len(day)):
        if (stamps[j].hour, stamps[j].minute) >= square_off:
            return stamps[j], float(o[j]), "square-off", False
        mid = stamps[j] + pd.Timedelta(minutes=2, seconds=30)
        stop_word = "stoploss at cost" if moved else "stoploss"
        if (o[j] <= stop) if side > 0 else (o[j] >= stop):
            return stamps[j], float(o[j]), stop_word, False
        if (o[j] >= target) if side > 0 else (o[j] <= target):
            return stamps[j], float(o[j]), "target", False
        hit_stop = l[j] <= stop if side > 0 else h[j] >= stop
        hit_target = h[j] >= target if side > 0 else l[j] <= target
        if hit_stop:
            return mid, float(stop), stop_word, bool(hit_target)
        if hit_target:
            return mid, float(target), "target", False
        if be_level is not None and not moved and ((h[j] >= be_level) if side > 0 else (l[j] <= be_level)):
            stop, moved = entry, True
    return stamps[-1] + pd.Timedelta(minutes=5), float(c[-1]), "day end", False


def run(bars: pd.DataFrame, vix: pd.Series, rules: Rules, *, lots: int = 1, lot_size: int = 65,
        capital: float = 200_000, slippage: float = 0.5, iv_scale: float = 0.93, square_off: str = "15:15",
        first_day: str | None = None) -> dict:
    """Backtest on NIFTY 5-minute index candles; options priced with Black-Scholes (see the module note).

    ``first_day`` ("YYYY-MM-DD"): days before it only give the levels (a warm-up), nothing is traded on them."""
    from .backtest import BacktestParams, _curve_stats, _metrics, _points
    from .options import bs_price, option_charges

    if lots < 1 or lot_size < 1:
        raise ValueError("lots and lot size must be at least 1")
    if not 0 <= slippage <= 20:
        raise ValueError("slippage must be 0-20 premium points")
    days = by_day(bars)
    start = date.fromisoformat(first_day) if first_day else None
    if start:
        warm = [x for x in days if x[0] < start][-1:]
        days = warm + [x for x in days if x[0] >= start]
    if len(days) < 2:
        raise ValueError("Not enough 5-minute candles: pick a longer period.")
    vix_by_day = (vix / 100).copy()
    vix_by_day.index = pd.DatetimeIndex(vix_by_day.index).tz_localize(None).normalize() \
        if getattr(vix_by_day.index, "tz", None) is not None else pd.DatetimeIndex(vix_by_day.index).normalize()
    vix_by_day = vix_by_day[~vix_by_day.index.duplicated(keep="last")].sort_index()
    if vix_by_day.empty:
        raise ValueError("No India VIX history: it is needed as the volatility.")
    cutoff = _clock(square_off)
    quantity = lots * lot_size
    cash, trades, equity, total_charges = capital, [], [], 0.0
    ambiguous = skipped = 0
    rows_by_day = {}
    for (_, prev), (day, today) in zip(days, days[1:], strict=False):
        if len(prev) < 20 or len(today) < 20:
            equity.append((pd.Timestamp(day), cash))
            continue
        found = scan(today, prev, rules)
        setup = found["setup"]
        if setup is None:
            equity.append((pd.Timestamp(day), cash))
            continue
        exit_at, exit_level, reason, both = _exit_walk(today, setup, rules, cutoff)
        ambiguous += both
        expiry = weekly_expiry(day)
        row = days_left_row(day, expiry)
        choice = rules.table.get(row, "atm")
        strike = strike_of(setup["entry"], setup["option"], choice)
        before = vix_by_day[vix_by_day.index < pd.Timestamp(day)]
        vol = float(before.iloc[-1] if len(before) else vix_by_day.iloc[0]) * iv_scale
        kind = setup["option"]
        entered = (setup["time"] + pd.Timedelta(minutes=5)).to_pydatetime()
        premium_in = bs_price(setup["entry"], strike, trading_years(entered, expiry), vol, kind) + slippage
        premium_out = max(bs_price(exit_level, strike, trading_years(exit_at.to_pydatetime(), expiry), vol, kind)
                          - slippage, 0.05)
        buy_fees = option_charges("BUY", quantity, premium_in, "NFO")
        if quantity * premium_in + buy_fees > cash:
            skipped += 1
            equity.append((pd.Timestamp(day), cash))
            continue
        sell_fees = option_charges("SELL", quantity, premium_out, "NFO")
        pnl = quantity * (premium_out - premium_in) - buy_fees - sell_fees
        cash += pnl
        total_charges += buy_fees + sell_fees
        moved = setup["side"] * (exit_level - setup["entry"])
        trade = {"entry_date": f"{entered:%Y-%m-%d %H:%M}", "exit_date": f"{exit_at:%Y-%m-%d %H:%M}",
                 "contract": f"NIFTY {expiry:%d %b} {strike:g} {kind}", "quantity": quantity, "lots": lots,
                 "entry_price": round(premium_in, 2), "exit_price": round(premium_out, 2), "pnl": round(pnl, 2),
                 "return_pct": round(pnl / (quantity * premium_in + buy_fees) * 100, 2), "days": 0, "exit": reason,
                 "open": False, "setup": SETUPS[setup["kind"]], "option": kind, "strike_rule": STRIKES[choice],
                 "days_left": row, "spot_entry": setup["entry"], "stop": setup["stop"], "target": setup["target"],
                 "spot_exit": round(exit_level, 2), "points": round(moved, 2),
                 "r_multiple": round(moved / setup["risk"], 2) if setup["risk"] else None, "weekday": f"{day:%A}"}
        trades.append(trade)
        rows_by_day[day] = trade
        equity.append((pd.Timestamp(day), cash))
    if not equity:
        raise ValueError("No trading days in this period.")
    curve = pd.Series([v for _, v in equity], index=pd.DatetimeIndex([d for d, _ in equity]))
    closes = pd.Series({pd.Timestamp(d): float(g["Close"].iloc[-1]) for d, g in days[1:]})
    hold = capital * closes / closes.iloc[0]
    params = BacktestParams(capital=capital, intraday=True)
    frame = pd.DataFrame(trades)

    def summary(key):
        if frame.empty:
            return []
        out = []
        for name, g in frame.groupby(key, sort=True):
            if key == "days_left":
                name = DAYS_LEFT[int(name)]
            out.append({"name": str(name), "trades": int(len(g)), "wins": int((g["pnl"] > 0).sum()),
                        "pnl": round(float(g["pnl"].sum()), 2), "points": round(float(g["points"].sum()), 2)})
        return out

    if not frame.empty:
        frame["year"] = frame["entry_date"].str[:4]
    return {"strategy": {"name": f"{NAME} → NIFTY options"}, "symbol": UNDERLYING, "simulated": True, "prevday": {
                "by_year": summary("year"), "by_setup": summary("setup"), "by_row": summary("days_left"),
                "ambiguous": ambiguous, "rules": rules.view()},
            "params": {"capital": capital, "risk_free_rate_pct": params.risk_free_rate_pct, "square_off": square_off,
                       "lots": lots, "lot_size": lot_size, "slippage": slippage, "iv_scale": iv_scale},
            "trade_type": "intraday", "lot_size": lot_size, "interval": "5m",
            "period": {"start": curve.index[0].strftime("%Y-%m-%d"), "end": curve.index[-1].strftime("%Y-%m-%d"),
                       "bars": int(sum(len(g) for _, g in days)), "days": len(curve)},
            "metrics": _metrics(curve, trades, params, total_charges, len(trades)),
            "buy_hold": _curve_stats(hold, params), "trades": trades, "equity": _points(curve),
            "buy_hold_equity": _points(hold), "benchmark_equity": None, "benchmark": None, "benchmark_name": None,
            "benchmark_note": None, "buy_hold_name": "NIFTY 50 index", "skipped_entries": skipped}


# -- the live helper inside Pro Scalper ------------------------------------------------------------------------------

WHEN = ("show", "ask", "auto")


class PrevDayWatch:
    """Shows today's levels and setup in Pro Scalper and, when you choose, places the trade.

    ``candles(instrument, start, end)`` gives 5-minute candles (today's included); the scalper places the order. Only
    finished candles are read: a candle counts once its five minutes are over. One trade a day: once a setup is bought
    or skipped, nothing more that day. "Place by itself" works on paper only."""

    def __init__(self, scalper, candles, path: Path | None = None, now=market.now_ist):
        self.scalper, self.candles, self.now = scalper, candles, now
        self.path = Path(path) if path else None
        self._lock = threading.RLock()
        self._cache: tuple[float, str, dict] | None = None
        self.state = {"enabled": False, "when": "ask", "lots": 1, "rules": Rules().view(), "done": {}}
        if self.path and self.path.exists():
            with contextlib.suppress(Exception):
                saved = json.loads(self.path.read_text())
                self.state.update({k: saved[k] for k in self.state if k in saved})
                self.state["rules"] = Rules.of(self.state["rules"]).view()

    def _save(self) -> None:
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_suffix(".tmp")
            temp.write_text(json.dumps(self.state, indent=1))
            temp.replace(self.path)

    def rules(self) -> Rules:
        return Rules.of(self.state["rules"])

    def settings(self) -> dict:
        return {k: self.state[k] for k in ("enabled", "when", "lots", "rules")}

    def set_settings(self, raw: dict) -> dict:
        if not isinstance(raw, dict):
            raise ValueError("Send the settings as an object.")
        with self._lock:
            out = dict(self.state)
            if "enabled" in raw:
                out["enabled"] = bool(raw["enabled"])
            if "when" in raw:
                if raw["when"] not in WHEN:
                    raise ValueError("When a setup appears: only show, ask me, or place by itself.")
                out["when"] = raw["when"]
            if "lots" in raw:
                try:
                    lots = int(raw["lots"])
                except (TypeError, ValueError):
                    lots = 0
                if not 1 <= lots <= 50:
                    raise ValueError("Lots must be 1 to 50.")
                out["lots"] = lots
            if "rules" in raw:
                out["rules"] = Rules.of({**self.state["rules"], **(raw["rules"] or {})}).view()
            self.state = out
            self._cache = None
            self._save()
        return self.settings()

    def _today(self) -> str:
        return self.now().strftime("%Y-%m-%d")

    def _done_today(self) -> dict | None:
        return self.state["done"].get(self._today())

    def read(self, fresh: bool = False) -> dict:
        """Today's levels and setup from the finished 5-minute candles (kept 15 seconds)."""
        import time as clock

        now = self.now()
        key = f"{now:%Y-%m-%d %H:%M}"
        if not fresh and self._cache and clock.monotonic() - self._cache[0] < 15 and self._cache[1] == key:
            return self._cache[2]
        start = (now - timedelta(days=10)).strftime("%Y-%m-%d")
        frame = ist_naive(self.candles("NSE:NIFTY 50", start, now.strftime("%Y-%m-%d")))
        naive_now = now.astimezone(market.IST).replace(tzinfo=None) if now.tzinfo else now
        frame = frame[frame.index + pd.Timedelta(minutes=5) <= naive_now]       # finished candles only
        today = now.date()
        before = frame[frame.index.date < today]
        if before.empty:
            raise ValueError("No 5-minute candles for the last trading day: log in to Kite.")
        prev_day = before.index.date[-1]
        found = scan(frame[frame.index.date == today], before[before.index.date == prev_day], self.rules())
        found["prev_day"] = prev_day.strftime("%Y-%m-%d")
        self._cache = (clock.monotonic(), key, found)
        return found

    def _plan(self, found: dict) -> dict | None:
        """The contract and the index stoploss and target for today's setup, from the chain."""
        setup = found.get("setup")
        if not setup:
            return None
        chain = self.scalper.chain(UNDERLYING, "", 12)
        expiry = datetime.strptime(chain["expiry"], "%Y-%m-%d").date()
        today = self.now().date()
        row = days_left_row(today, expiry)
        rules = self.rules()
        choice = rules.table.get(row, "atm")
        spot = self.scalper.price(chain["spot_key"]) or chain.get("spot") or setup["entry"]
        strike = strike_of(spot, setup["option"], choice)
        kind = setup["option"].lower()
        hit = next((r[kind] for r in chain["rows"] if r.get(kind) and float(r["strike"]) == strike), None)
        if hit is None:
            near = min((r for r in chain["rows"] if r.get(kind)), key=lambda r: abs(float(r["strike"]) - strike), default=None)
            if near is None:
                raise ValueError(f"No NIFTY {setup['option']} contracts in the chain for {chain['expiry']}.")
            hit = {**near[kind], "note": f"{strike:g} {setup['option']} is not listed; the nearest strike, "
                                         f"{float(near['strike']):g}, is used."}
            strike = float(near["strike"])
        quote = self.scalper.quote(hit["key"]) or {}
        return {"key": hit["key"], "tradingsymbol": hit.get("tradingsymbol"), "strike": strike, "option": setup["option"],
                "expiry": chain["expiry"], "row": row, "row_name": DAYS_LEFT[row], "rule": STRIKES[choice],
                "spot": spot, "spot_key": chain["spot_key"], "bid": quote.get("bid"), "ask": quote.get("ask"),
                "ltp": quote.get("ltp"), "note": hit.get("note")}

    def view(self, mode: str = "paper") -> dict:
        out = {"name": NAME, "underlying": UNDERLYING, "settings": self.settings(), "setups": SETUPS,
               "strikes": STRIKES, "rows": {str(k): v for k, v in DAYS_LEFT.items()}, "done": self._done_today()}
        if not self.state["enabled"]:
            return out
        try:
            found = self.read()
        except Exception as exc:  # noqa: BLE001 - shown on the screen
            out["error"] = str(exc)
            return out
        out.update(today=found)
        if found.get("setup") and not out["done"]:
            try:
                out["plan"] = self._plan(found)
            except Exception as exc:  # noqa: BLE001
                out["plan_error"] = str(exc)
        return out

    def take(self, mode: str, setup_at: str = "", lots: int | None = None, source: str = "you pressed Buy") -> dict:
        """Buy today's setup now, with its stoploss and target on the index."""
        if mode not in ("paper", "live"):
            raise ValueError("mode must be paper or live")
        with self._lock:
            if self._done_today():
                raise ValueError("Today's trade is already taken or skipped: one trade a day.")
            found = self.read(fresh=True)
            setup = found.get("setup")
            if not setup:
                raise ValueError("There is no setup now.")
            if setup_at and setup_at != setup["at"]:
                raise ValueError("The setup changed; look again before buying.")
            plan = self._plan(found)
            spot = plan["spot"]
            side = setup["side"]
            stop_points = side * (spot - setup["stop"])
            target_points = side * (setup["target"] - spot)
            if stop_points <= 0:
                raise ValueError(f"NIFTY ({spot:,.2f}) is already past the stoploss ({setup['stop']:,.2f}): not bought.")
            if target_points <= 0:
                raise ValueError(f"NIFTY ({spot:,.2f}) is already past the target ({setup['target']:,.2f}): not bought.")
            raw = {"mode": mode, "kind": plan["option"].lower(), "key": plan["key"], "action": "buy",
                   "lots": lots or self.state["lots"], "spot_key": plan["spot_key"],
                   "stop": {"unit": "points", "value": round(stop_points, 2)},
                   "target": {"unit": "points", "value": round(target_points, 2)}}
            result = self.scalper.order(raw, source_note=f"{NAME}: {setup['name']} {setup['at']} ({source})")
            self.state["done"] = {k: v for k, v in self.state["done"].items() if k >= (self.now() - timedelta(days=7)).strftime("%Y-%m-%d")}
            self.state["done"][self._today()] = {"what": "bought", "setup": setup["name"], "at": setup["at"],
                                                 "contract": plan["tradingsymbol"], "mode": mode, "by": source}
            self._save()
        return result

    def skip(self) -> dict:
        with self._lock:
            found = self.read()
            setup = found.get("setup")
            self.state["done"][self._today()] = {"what": "skipped", "setup": setup["name"] if setup else None,
                                                 "at": setup["at"] if setup else None}
            self._save()
        return {"done": self._done_today()}

    def tick(self) -> None:
        """Place by itself (paper only): buys today's setup once Pro Scalper is armed for paper."""
        if not self.state["enabled"] or self.state["when"] != "auto" or self._done_today():
            return
        now = self.now()
        if not market.is_trading_day(now) or not (9, 20) <= (now.hour, now.minute) < (15, 15):
            return
        if not self.scalper.armed("paper"):
            return
        found = self.read()
        setup = found.get("setup")
        if not setup:
            return
        try:
            self.take("paper", setup["at"], source="placed by itself")
        except Exception as exc:  # noqa: BLE001 - refused (limits, no price): told once, not retried all day
            reasons = " ".join(getattr(exc, "reasons", []) or []) or str(exc)
            with self._lock:
                self.state["done"][self._today()] = {"what": "refused", "setup": setup["name"], "at": setup["at"],
                                                     "why": reasons}
                self._save()
            notifier = getattr(getattr(self.scalper, "desk", None), "notifier", None)
            if notifier:
                notifier.notify(f"{NAME}: paper trade not placed", reasons, "bad")
