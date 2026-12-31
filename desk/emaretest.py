"""EMA Retest: an intraday index option-buying strategy on a 20 EMA breakout and its retest (5-minute candles).

The rules for a Buy (a Sell is the mirror image, and buys a PE):

1. **Cross.** A candle opens below the EMA and closes above it (under Advanced: closes above it after a close below).
2. **Pullback.** Within the next ``pullback`` (2) candles one is red but still closes above the EMA. A close below the
   EMA first cancels the setup.
3. **Entry** when a later candle breaks that red candle's high (or, under Advanced, closes above it). Until then a
   close below the EMA cancels the setup; the entry also lapses after ``valid`` candles (0 = no limit) and at
   ``last_entry`` (13:30), after which no new setup starts either.
4. **Stoploss**, one of: a candle *closes* below the EMA (the video's rule; the trade is sold at that close, with an
   emergency stoploss ``hard_stop`` times the planned risk away in case the index falls fast inside a candle); the
   EMA's price at entry, fixed; or the red candle's low, fixed.
5. **Target** ``rr`` (3) times the planned risk. The planned risk is measured from the entry to the EMA as it was at
   entry (to the red candle's low for that stoploss), kept at least ``min_risk`` points; setups whose risk is more
   than ``max_risk`` points (0 = no limit) are skipped.

At most ``max_trades`` trades a day, one at a time: after a trade ends, the next setup starts on a later candle.
The EMA runs over the whole series of candles, yesterday's included, as a chart draws it.

``day_walk`` reads one day of candles and is shared by the backtest (``run``) and Pro Scalper (``EmaRetestWatch``),
so both see the same setups. The backtest prices options with Black-Scholes on India VIX on a trading-day clock, as
Previous Day Breakout does: Kite keeps no candles for expired contracts.
"""

from __future__ import annotations

import contextlib
import json
import math
import threading
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from . import market
from .prevday import _clock, by_day, ist_naive, trading_years, weekly_expiry

NAME = "EMA Retest"
UNDERLYINGS = {"NIFTY": "NSE:NIFTY 50", "BANKNIFTY": "NSE:NIFTY BANK"}
STEPS = {"NIFTY": 50, "BANKNIFTY": 100}
TIMEFRAMES = {"3m": 3, "5m": 5, "15m": 15}
CROSSES = {"open": "Opens below the EMA and closes above it", "close": "Closes above the EMA after a close below it"}
ENTRIES = {"touch": "The price breaks the pullback candle's high", "close": "A candle closes above the pullback candle's high"}
STOPS = {"close": "A candle closes below the EMA", "ema": "The EMA's price at entry (fixed)",
         "candle": "The pullback candle's low (fixed)"}
SIDES = {"both": "Buy and Sell", "buy": "Buy only (CE)", "sell": "Sell only (PE)"}
# NIFTY: weekly expiry (Thursday until August 2025, Tuesday since). BANKNIFTY has had monthly expiries only since
# November 2024; the backtest uses its monthly contract throughout (last Thursday, last Tuesday from September 2025).
MONTHLY = {"BANKNIFTY"}
TUESDAY_FROM = date(2025, 9, 1)


@dataclass
class Rules:
    ema: int = 20                   # EMA length, in candles
    timeframe: str = "5m"
    cross: str = "open"             # open: opens below and closes above; close: closes above after a close below
    pullback: int = 2               # candles after the cross in which the pullback candle must come
    entry: str = "touch"            # touch: the price breaks the pullback candle's high; close: a candle closes above it
    valid: int = 0                  # candles a waiting entry stays valid after the pullback candle; 0 = until last_entry
    stop: str = "close"             # close / ema / candle (see STOPS)
    hard_stop: float = 2.0          # with the close stop: an emergency stoploss this many times the planned risk away
    min_risk: float = 0.0           # points: a smaller planned risk is widened to this
    max_risk: float = 0.0           # points: setups with a larger planned risk are skipped; 0 = no limit
    rr: float = 3.0                 # target = rr x the planned risk
    start: str = "09:15"            # the first candle that may start a setup
    last_entry: str = "13:30"       # no new setup or entry from this candle on
    max_trades: int = 1             # trades a day (one at a time)
    sides: str = "both"

    @classmethod
    def of(cls, raw: dict | None) -> Rules:
        """Rules from a form or saved settings, checked; unknown keys are ignored, missing ones take defaults."""
        raw = dict(raw or {})
        out = cls()
        choices = {"timeframe": (TIMEFRAMES, "Candle size must be 3, 5 or 15 minutes."),
                   "cross": (CROSSES, "Pick how the candle crosses the EMA."),
                   "entry": (ENTRIES, "Pick when to enter."), "stop": (STOPS, "Pick a stoploss."),
                   "sides": (SIDES, "Pick Buy and Sell, Buy only or Sell only.")}
        for key, (allowed, message) in choices.items():
            if key in raw:
                if raw[key] not in allowed:
                    raise ValueError(message)
                setattr(out, key, raw[key])
        numbers = {"ema": (2, 200, "EMA length", True), "pullback": (1, 10, "Candles to wait for the pullback", True),
                   "valid": (0, 75, "Candles the entry stays valid", True),
                   "hard_stop": (1, 5, "Emergency stoploss (times the planned risk)", False),
                   "min_risk": (0, 1000, "Smallest stoploss (points)", False),
                   "max_risk": (0, 5000, "Largest stoploss (points)", False),
                   "rr": (0.5, 10, "Target (times the stoploss)", False), "max_trades": (1, 10, "Trades a day", True)}
        for key, (low, high, label, whole) in numbers.items():
            if key not in raw:
                continue
            try:
                value = float(raw[key])
            except (TypeError, ValueError):
                raise ValueError(f"{label} must be a number.") from None
            if not math.isfinite(value) or not low <= value <= high or (whole and value != int(value)):
                raise ValueError(f"{label} must be {'a whole number ' if whole else ''}between {low:g} and {high:g}.")
            setattr(out, key, int(value) if whole else value)
        if out.max_risk and out.min_risk > out.max_risk:
            raise ValueError("The smallest stoploss is above the largest.")
        for key, label in (("start", "First setup from"), ("last_entry", "No new trade from")):
            if key in raw:
                try:
                    hh, mm = (int(x) for x in str(raw[key]).split(":"))
                except ValueError:
                    raise ValueError(f"{label} must be a time like 13:30.") from None
                if not (9, 15) <= (hh, mm) <= (15, 30):
                    raise ValueError(f"{label} must be in market hours.")
                setattr(out, key, f"{hh:02d}:{mm:02d}")
        if _clock(out.start) >= _clock(out.last_entry):
            raise ValueError("The first setup time must be before the no-new-trade time.")
        return out

    def view(self) -> dict:
        return asdict(self)

    def words(self) -> str:
        """The rules in one line, for notes and summaries."""
        stop = {"close": f"a {self.timeframe} close beyond the EMA (emergency stop at {self.hard_stop:g}× the risk)",
                "ema": "the EMA's price at entry", "candle": "the pullback candle's low/high"}[self.stop]
        return (f"{self.ema} EMA on {self.timeframe} candles; pullback within {self.pullback} candle"
                f"{'s' if self.pullback != 1 else ''}; entry on a {'break' if self.entry == 'touch' else 'close'} of the "
                f"pullback candle; stoploss {stop}; target 1:{self.rr:g}; setups {self.start}–{self.last_entry}; "
                f"{self.max_trades} trade{'s' if self.max_trades != 1 else ''} a day; {SIDES[self.sides].lower()}")


# -- the setups -------------------------------------------------------------------------------------------------------

def ema_of(close: pd.Series, length: int) -> pd.Series:
    """The EMA a chart draws: weights 2/(n+1), started from the first close."""
    return close.ewm(span=length, adjust=False).mean()


def _levels(s: dict, k: int, price: float, o, h, l, c, e, rules: Rules) -> str | None:  # noqa: E741
    """Entry, stoploss, target for setup ``s`` entered at candle ``k`` at ``price``; a reason when it is skipped."""
    side = s["side"]
    # The EMA known at the entry: the last finished candle's for a break, the entry candle's own for a close.
    ref = float(e[k - 1] if rules.entry == "touch" and k > 0 else e[k])
    base = float(l[s["pull_i"]] if side > 0 else h[s["pull_i"]]) if rules.stop == "candle" else ref
    risk = side * (price - base)
    if risk <= 0:
        return f"the entry ({price:,.2f}) was already past the stoploss ({base:,.2f})"
    risk = max(risk, rules.min_risk)
    if rules.max_risk and risk > rules.max_risk:
        return f"the stoploss is {risk:.0f} points away, more than {rules.max_risk:g}"
    s.update(entry_i=k, entry=round(price, 2), ema_ref=round(ref, 2), risk=round(risk, 2),
             stop=round(price - side * risk, 2), target=round(price + side * rules.rr * risk, 2),
             hard=round(price - side * risk * rules.hard_stop, 2) if rules.stop == "close" else None)
    return None


def _exit(s: dict, o, h, l, c, e, stamps, rules: Rules, square_off: tuple[int, int] | None, upto: int) -> None:  # noqa: E741
    """Walk the trade from its entry candle to its exit (or to candle ``upto`` - 1, leaving it open)."""
    side, k = s["side"], s["entry_i"]
    line = s["hard"] if rules.stop == "close" else s["stop"]
    target = s["target"]
    first = k + 1 if rules.entry == "close" else k            # entered at a close: the next candle is the first to check
    for j in range(first, upto):
        if j > k:
            if square_off and (stamps[j].hour, stamps[j].minute) >= square_off:
                s.update(exit_i=j, exit=float(o[j]), reason="square-off", at_open=True)
                return
            if (o[j] <= line) if side > 0 else (o[j] >= line):
                s.update(exit_i=j, exit=float(o[j]), reason="stoploss", at_open=True)
                return
            if (o[j] >= target) if side > 0 else (o[j] <= target):
                s.update(exit_i=j, exit=float(o[j]), reason="target", at_open=True)
                return
        hit_stop = l[j] <= line if side > 0 else h[j] >= line
        hit_target = h[j] >= target if side > 0 else l[j] <= target
        if hit_stop:
            # Both inside one candle, or the stop touched in the entry candle (maybe before the entry): counted as
            # the stoploss, the worse case, and flagged.
            s.update(exit_i=j, exit=float(line), reason="emergency stoploss" if rules.stop == "close" else "stoploss",
                     ambiguous=bool(hit_target or j == k))
            return
        if hit_target:
            s.update(exit_i=j, exit=float(target), reason="target")
            return
        if rules.stop == "close" and ((c[j] < e[j]) if side > 0 else (c[j] > e[j])):
            s.update(exit_i=j, exit=float(c[j]), reason="closed beyond the EMA", at_close=True)
            return
    if upto >= len(o) and square_off is not None:
        s.update(exit_i=len(o) - 1, exit=float(c[-1]), reason="day end", at_close=True)


def day_walk(day: pd.DataFrame, ema: np.ndarray, rules: Rules, *, square_off: tuple[int, int] | None = (15, 15),
             live: bool = False) -> dict:
    """Every setup of one day, in order, from its finished candles.

    ``ema`` holds the EMA at each of ``day``'s candles (computed over the whole series). Returns ``setups``: each with
    ``state`` "cancelled", "skipped", "lapsed", "traded" (entered and exited), or - only the last one, while ``live`` -
    "pullback" (waiting for the pullback candle), "waiting" (waiting for the entry), "open" (entered, not exited).
    """
    o, h, l, c = (day[k].to_numpy(float) for k in ("Open", "High", "Low", "Close"))  # noqa: E741
    e = np.asarray(ema, float)
    stamps = day.index
    n = len(day)
    start, last = _clock(rules.start), _clock(rules.last_entry)
    setups, cur, trades, i = [], None, 0, 0
    allowed = {1: rules.sides in ("both", "buy"), -1: rules.sides in ("both", "sell")}

    def at(j):
        return stamps[j].strftime("%H:%M")

    def close_out(state, note):
        cur.update(state=state, note=note)
        setups.append(cur)

    while i < n:
        t = (stamps[i].hour, stamps[i].minute)
        if t >= last or trades >= rules.max_trades:
            if cur:
                close_out("lapsed", f"No entry before {rules.last_entry}." if t >= last else "Enough trades today.")
                cur = None
            break
        if cur is not None:
            s = cur["side"]
            beyond = (c[i] < e[i]) if s > 0 else (c[i] > e[i])
            if cur["state"] == "pullback":
                if beyond:
                    close_out("cancelled", f"The {at(i)} candle closed {'below' if s > 0 else 'above'} the EMA before a pullback.")
                    cur = None
                elif (c[i] < o[i]) if s > 0 else (c[i] > o[i]):
                    cur.update(state="waiting", pull_i=i, pull_at=at(i), trigger=round(float(h[i] if s > 0 else l[i]), 2),
                               pull_low=round(float(l[i]), 2), pull_high=round(float(h[i]), 2))
                    i += 1
                    continue
                elif i - cur["signal_i"] >= rules.pullback:
                    close_out("lapsed", f"No {'red' if s > 0 else 'green'} candle within {rules.pullback} candles.")
                    cur = None
                else:
                    i += 1
                    continue
            else:                                                    # waiting for the entry
                trig = cur["trigger"]
                if rules.entry == "touch":
                    hit = h[i] >= trig if s > 0 else l[i] <= trig
                    price = max(o[i], trig) if s > 0 else min(o[i], trig)
                else:
                    hit = c[i] > trig if s > 0 else c[i] < trig
                    price = c[i]
                if hit:
                    why = _levels(cur, i, float(price), o, h, l, c, e, rules)
                    if why:
                        close_out("skipped", f"Not taken at {at(i)}: {why}.")
                        cur = None
                        i += 1
                        continue
                    cur["entry_at"] = at(i)
                    _exit(cur, o, h, l, c, e, stamps, rules, square_off, n)
                    trades += 1
                    if "exit_i" in cur:
                        cur.update(state="traded", exit_at=at(cur["exit_i"]))
                        setups.append(cur)
                        i, cur = cur["exit_i"] + 1, None
                        continue
                    cur["state"] = "open"
                    setups.append(cur)
                    return {"setups": setups, "trades": trades}
                if beyond:
                    close_out("cancelled", f"The {at(i)} candle closed {'below' if s > 0 else 'above'} the EMA before the entry.")
                    cur = None
                elif rules.valid and i - cur["pull_i"] >= rules.valid:
                    close_out("lapsed", f"No entry within {rules.valid} candles of the pullback.")
                    cur = None
                    i += 1
                    continue
                else:
                    i += 1
                    continue
        # No setup running: does this candle cross the EMA?
        if t >= start:
            for s in (1, -1):
                if not allowed[s]:
                    continue
                if rules.cross == "open":
                    crossed = (o[i] < e[i] < c[i]) if s > 0 else (o[i] > e[i] > c[i])
                else:
                    prev = (e[i - 1] if i else None)
                    before = c[i - 1] if i else None
                    crossed = prev is not None and ((before < prev and c[i] > e[i] and c[i] > o[i]) if s > 0
                                                    else (before > prev and c[i] < e[i] and c[i] < o[i]))
                if crossed:
                    cur = {"side": s, "option": "CE" if s > 0 else "PE", "signal_i": i, "signal_at": at(i),
                           "state": "pullback", "id": f"{stamps[i]:%Y-%m-%d %H:%M} {'B' if s > 0 else 'S'}"}
                    break
        i += 1
    if cur is not None:
        if live:
            setups.append(cur)
        else:
            close_out("lapsed", "The day ended first.")
    return {"setups": setups, "trades": trades}


# -- strikes and expiry -------------------------------------------------------------------------------------------------

def strike_of(spot: float, option: str, offset: int, step: int) -> float:
    """The strike ``offset`` steps out of the money from the nearest one (negative = in the money), as Pro Scalper picks."""
    atm = round(spot / step) * step
    return float(atm + offset * step if option == "CE" else atm - offset * step)


def monthly_expiry(day: date) -> date:
    """The monthly expiry on or after ``day``: the month's last Thursday (last Tuesday from September 2025), a
    holiday moving it a day earlier."""
    def of_month(year: int, month: int) -> date:
        weekday = 1 if date(year, month, 1) >= TUESDAY_FROM else 3
        last = (date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1))
        out = last - timedelta(days=(last.weekday() - weekday) % 7)
        while out.strftime("%Y-%m-%d") in market.HOLIDAYS or out.weekday() >= 5:
            out -= timedelta(days=1)
        return out
    this = of_month(day.year, day.month)
    if this >= day:
        return this
    return of_month(day.year + (day.month == 12), day.month % 12 + 1)


def expiry_for(underlying: str, day: date) -> date:
    return monthly_expiry(day) if underlying in MONTHLY else weekly_expiry(day)


# -- the backtest -------------------------------------------------------------------------------------------------------

def _frame(bars: pd.DataFrame) -> pd.DataFrame:
    """Session candles (09:15-15:30 IST), sorted, with the EMA column added later."""
    frame = ist_naive(bars)
    minutes = frame.index.hour * 60 + frame.index.minute
    return frame[(minutes >= 9 * 60 + 15) & (minutes < 15 * 60 + 30)]


def run(bars: pd.DataFrame, rules: Rules, *, underlying: str = "NIFTY", trade_on: str = "options",
        vix: pd.Series | None = None, offset: int = 0, lots: int = 1, lot_size: int = 65, capital: float = 200_000,
        slippage: float = 0.5, iv_scale: float = 0.93, square_off: str = "15:15", first_day: str | None = None) -> dict:
    """Backtest on index candles of ``rules.timeframe``. ``trade_on`` "index": the index points themselves (no costs);
    "options": the CE/PE ``offset`` strikes from ATM, priced with Black-Scholes (see the module note), with charges.
    ``first_day`` ("YYYY-MM-DD"): earlier candles only warm up the EMA."""
    from .backtest import BacktestParams, _curve_stats, _metrics, _points
    from .options import bs_price, option_charges

    if underlying not in UNDERLYINGS:
        raise ValueError(f"{NAME} works on {' and '.join(UNDERLYINGS)}.")
    if trade_on not in ("index", "options"):
        raise ValueError("Trade on the index or on options.")
    if lots < 1 or lot_size < 1:
        raise ValueError("lots and lot size must be at least 1")
    if not -5 <= offset <= 5:
        raise ValueError("The strike must be within 5 steps of ATM.")
    if not 0 <= slippage <= 20:
        raise ValueError("slippage must be 0-20 premium points")
    frame = _frame(bars)
    if len(frame) < rules.ema * 3:
        raise ValueError("Not enough candles: pick a longer period.")
    frame = frame.assign(EMA=ema_of(frame["Close"], rules.ema).to_numpy())
    days = by_day(frame)
    if first_day:
        start_day = date.fromisoformat(first_day)
        days = [x for x in days if x[0] >= start_day]
    if not days:
        raise ValueError("No candles in this period.")
    vol_by_day = None
    if trade_on == "options":
        if vix is None or not len(vix):
            raise ValueError("No India VIX history: it is needed as the volatility.")
        vol_by_day = (vix / 100).copy()
        index = pd.DatetimeIndex(vol_by_day.index)
        vol_by_day.index = (index.tz_localize(None) if index.tz is not None else index).normalize()
        vol_by_day = vol_by_day[~vol_by_day.index.duplicated(keep="last")].sort_index()
    tf = pd.Timedelta(minutes=TIMEFRAMES[rules.timeframe])
    cutoff = _clock(square_off)
    quantity = lots * lot_size
    step = STEPS[underlying]
    cash, trades, equity, total_charges = capital, [], [], 0.0
    ambiguous = skipped = cancelled = 0
    for day, today in days:
        if len(today) < 10:
            equity.append((pd.Timestamp(day), cash))
            continue
        walk = day_walk(today, today["EMA"].to_numpy(), rules, square_off=cutoff)
        stamps = today.index
        for s in walk["setups"]:
            cancelled += s["state"] == "cancelled"
            if s["state"] != "traded":
                continue
            ambiguous += bool(s.get("ambiguous"))
            k, j = s["entry_i"], s["exit_i"]
            entered = stamps[k] + (tf if rules.entry == "close" else tf / 2)
            left = stamps[j] + (tf if s.get("at_close") else pd.Timedelta(0) if s.get("at_open") else tf / 2)
            side, kind = s["side"], s["option"]
            points = side * (s["exit"] - s["entry"])
            if trade_on == "index":
                premium_in, premium_out, fees = s["entry"], s["exit"], 0.0
                pnl = points * quantity
                contract = f"{underlying} index ({'Buy' if side > 0 else 'Sell'})"
            else:
                expiry = expiry_for(underlying, day)
                strike = strike_of(s["entry"], kind, offset, step)
                before = vol_by_day[vol_by_day.index < pd.Timestamp(day)]
                vol = float(before.iloc[-1] if len(before) else vol_by_day.iloc[0]) * iv_scale
                premium_in = bs_price(s["entry"], strike, trading_years(entered.to_pydatetime(), expiry), vol, kind) + slippage
                premium_out = max(bs_price(s["exit"], strike, trading_years(left.to_pydatetime(), expiry), vol, kind)
                                  - slippage, 0.05)
                buy_fees = option_charges("BUY", quantity, premium_in, "NFO")
                if quantity * premium_in + buy_fees > cash:
                    skipped += 1
                    continue
                fees = buy_fees + option_charges("SELL", quantity, premium_out, "NFO")
                pnl = quantity * (premium_out - premium_in) - fees
                contract = f"{underlying} {expiry:%d %b} {strike:g} {kind}"
            cash += pnl
            total_charges += fees
            cost = quantity * premium_in + (fees if trade_on == "options" else 0)
            trades.append({
                "entry_date": f"{entered:%Y-%m-%d %H:%M}", "exit_date": f"{left:%Y-%m-%d %H:%M}", "contract": contract,
                "quantity": quantity, "lots": lots, "entry_price": round(premium_in, 2), "exit_price": round(premium_out, 2),
                "pnl": round(pnl, 2), "return_pct": round(pnl / cost * 100, 2) if cost else None, "days": 0,
                "exit": s["reason"], "open": False, "setup": "Buy" if side > 0 else "Sell", "option": kind,
                "cross_at": s["signal_at"], "pullback_at": s["pull_at"], "trigger": s["trigger"],
                "spot_entry": s["entry"], "stop": s["stop"], "target": s["target"], "spot_exit": round(s["exit"], 2),
                "points": round(points, 2), "r_multiple": round(points / s["risk"], 2) if s["risk"] else None,
                "weekday": f"{day:%A}"})
        equity.append((pd.Timestamp(day), cash))
    curve = pd.Series([v for _, v in equity], index=pd.DatetimeIndex([d for d, _ in equity]))
    closes = pd.Series({pd.Timestamp(d): float(g["Close"].iloc[-1]) for d, g in days})
    hold = capital * closes / closes.iloc[0]
    params = BacktestParams(capital=capital, intraday=True)
    table = pd.DataFrame(trades)

    def summary(key, names=None):
        if table.empty:
            return []
        out = []
        for name, g in table.groupby(key, sort=True):
            out.append({"name": str(names.get(name, name) if names else name), "trades": int(len(g)),
                        "wins": int((g["pnl"] > 0).sum()), "pnl": round(float(g["pnl"].sum()), 2),
                        "points": round(float(g["points"].sum()), 2),
                        "avg_r": round(float(g["r_multiple"].mean()), 2) if g["r_multiple"].notna().any() else None})
        return out

    if not table.empty:
        table["year"] = table["entry_date"].str[:4]
    on = "index points" if trade_on == "index" else f"{underlying} options"
    return {"strategy": {"name": f"{NAME} → {on}"}, "symbol": underlying, "simulated": True, "emaretest": {
                "by_year": summary("year"), "by_side": summary("setup"), "by_exit": summary("exit"),
                "ambiguous": ambiguous, "cancelled": cancelled, "trade_on": trade_on, "rules": rules.view(),
                "words": rules.words(), "avg_r": round(float(table["r_multiple"].mean()), 3) if len(table) else None},
            "params": {"capital": capital, "risk_free_rate_pct": params.risk_free_rate_pct, "square_off": square_off,
                       "lots": lots, "lot_size": lot_size, "slippage": slippage, "iv_scale": iv_scale,
                       "offset": offset, "underlying": underlying, "trade_on": trade_on},
            "trade_type": "intraday", "lot_size": lot_size, "interval": rules.timeframe,
            "period": {"start": curve.index[0].strftime("%Y-%m-%d"), "end": curve.index[-1].strftime("%Y-%m-%d"),
                       "bars": int(sum(len(g) for _, g in days)), "days": len(curve)},
            "metrics": _metrics(curve, trades, params, total_charges, len(trades)),
            "buy_hold": _curve_stats(hold, params), "trades": trades, "equity": _points(curve),
            "buy_hold_equity": _points(hold), "benchmark_equity": None, "benchmark": None, "benchmark_name": None,
            "benchmark_note": None, "buy_hold_name": f"{underlying} index", "skipped_entries": skipped}


# -- the live helper inside Pro Scalper ------------------------------------------------------------------------------

WHEN = ("show", "ask", "auto")
DEFAULTS = {"enabled": False, "when": "ask", "lots": 1, "underlying": "NIFTY", "offset": 0}


class EmaRetestWatch:
    """Shows today's EMA Retest setups in Pro Scalper and, when you choose, places the trade.

    ``candles(instrument, interval, start, end)`` gives index candles (today's included); only finished candles are
    read. A setup becomes buyable once the index breaks the pullback candle's high (low): live, from the streamed
    price, or from a finished candle. With the "close beyond the EMA" stoploss, the watcher sells the trade when a
    finished candle closes beyond the EMA (on paper and live, whether you or the watcher bought it); Pro Scalper holds
    the emergency stoploss and the target in index points. "Place by itself" works on paper only."""

    def __init__(self, scalper, candles, path: Path | None = None, now=market.now_ist):
        self.scalper, self.candles, self.now = scalper, candles, now
        self.path = Path(path) if path else None
        self._lock = threading.RLock()
        self._cache: tuple[float, str, dict] | None = None
        self.state = {**DEFAULTS, "rules": Rules().view(), "done": {}}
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
        return {k: self.state[k] for k in ("enabled", "when", "lots", "underlying", "offset", "rules")}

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
            if "underlying" in raw:
                if raw["underlying"] not in UNDERLYINGS:
                    raise ValueError(f"{NAME} works on {' and '.join(UNDERLYINGS)}.")
                out["underlying"] = raw["underlying"]
            for key, low, high, label in (("lots", 1, 50, "Lots must be 1 to 50."),
                                          ("offset", -5, 5, "The strike must be within 5 steps of ATM.")):
                if key in raw:
                    try:
                        value = int(raw[key])
                    except (TypeError, ValueError):
                        raise ValueError(label) from None
                    if not low <= value <= high or value != float(raw[key]):
                        raise ValueError(label)
                    out[key] = value
            if "rules" in raw:
                out["rules"] = Rules.of({**self.state["rules"], **(raw["rules"] or {})}).view()
            self.state = out
            self._cache = None
            self._save()
        return self.settings()

    def _today(self) -> str:
        return self.now().strftime("%Y-%m-%d")

    def _marks(self) -> dict:
        """Today's taken / skipped / refused setups, by setup id."""
        return self.state["done"].get(self._today(), {})

    def _mark(self, setup_id: str, what: dict) -> None:
        keep = (self.now() - timedelta(days=7)).strftime("%Y-%m-%d")
        self.state["done"] = {k: v for k, v in self.state["done"].items() if k >= keep}
        self.state["done"].setdefault(self._today(), {})[setup_id] = what
        self._save()

    def read(self, fresh: bool = False) -> dict:
        """Today's setups from the finished candles (kept 15 seconds), with the EMA now."""
        import time as clock

        now = self.now()
        rules = self.rules()
        key = f"{now:%Y-%m-%d %H:%M} {self.state['underlying']} {json.dumps(rules.view(), sort_keys=True)}"
        if not fresh and self._cache and clock.monotonic() - self._cache[0] < 15 and self._cache[1] == key:
            return self._cache[2]
        start = (now - timedelta(days=10)).strftime("%Y-%m-%d")
        frame = _frame(self.candles(UNDERLYINGS[self.state["underlying"]], rules.timeframe, start, now.strftime("%Y-%m-%d")))
        naive_now = now.astimezone(market.IST).replace(tzinfo=None) if now.tzinfo else now
        frame = frame[frame.index + pd.Timedelta(minutes=TIMEFRAMES[rules.timeframe]) <= naive_now]   # finished only
        if len(frame) < rules.ema * 3:
            raise ValueError(f"Too few {rules.timeframe} candles for the {rules.ema} EMA: log in to Kite.")
        ema = ema_of(frame["Close"], rules.ema)
        today_mask = frame.index.date == now.date()
        day = frame[today_mask]
        walk = day_walk(day, ema[today_mask].to_numpy(), rules, square_off=None, live=True) if len(day) else \
            {"setups": [], "trades": 0}
        found = {"ema": round(float(ema.iloc[-1]), 2), "last_close": round(float(frame["Close"].iloc[-1]), 2),
                 "last_candle": frame.index[-1].strftime("%Y-%m-%d %H:%M"), "setups": walk["setups"],
                 "trades": walk["trades"], "closes": day["Close"].round(2).tolist(),
                 "emas": ema[today_mask].round(2).tolist(), "times": [t.strftime("%H:%M") for t in day.index]}
        self._cache = (clock.monotonic(), key, found)
        return found

    # -- the positions this strategy holds in Pro Scalper ---------------------------------------------------------
    def _ours(self) -> list[dict]:
        return [p for p in list(getattr(self.scalper, "state", {}).get("positions", []))
                if p.get("state") == "open" and str(p.get("note") or "").startswith(NAME)]

    def _current(self, found: dict) -> dict | None:
        """The setup still running today (the last one, when it is not finished)."""
        setups = found["setups"]
        if setups and setups[-1]["state"] in ("pullback", "waiting", "open"):
            return setups[-1]
        return None

    def _ready(self, setup: dict | None, spot: float | None) -> bool:
        """Can this setup be bought now: entered in a finished candle, or the live price is past its trigger."""
        if not setup or setup["id"] in self._marks():
            return False
        if setup["state"] == "open":
            return True
        if setup["state"] == "waiting" and self.rules().entry == "touch" and spot:
            return spot >= setup["trigger"] if setup["side"] > 0 else spot <= setup["trigger"]
        return False

    def _plan(self, setup: dict, found: dict) -> dict:
        """The contract, the index stoploss and target for a buy now."""
        rules = self.rules()
        name = self.state["underlying"]
        chain = self.scalper.chain(name, "", 12)
        spot = self.scalper.price(chain["spot_key"]) or chain.get("spot")
        if not spot:
            raise ValueError(f"No live price for {name}.")
        side = setup["side"]
        if setup["state"] == "open":                         # entered inside a finished candle: its levels stand
            stop, target, line = setup["stop"], setup["target"], setup["hard"] if rules.stop == "close" else setup["stop"]
            risk = setup["risk"]
        else:                                                # entering now, from the live price
            # As the backtest: the EMA of the last finished candle, or the pullback candle's low (high).
            base = (setup["pull_low"] if side > 0 else setup["pull_high"]) if rules.stop == "candle" else found["ema"]
            if side * (spot - base) <= 0:
                raise ValueError(f"{name} ({spot:,.2f}) is already past the stoploss ({base:,.2f}).")
            risk = max(side * (spot - base), rules.min_risk)
            if rules.max_risk and risk > rules.max_risk:
                raise ValueError(f"The stoploss would be {risk:.0f} points away, more than {rules.max_risk:g}.")
            stop = round(spot - side * risk, 2)
            target = round(spot + side * rules.rr * risk, 2)
            line = round(spot - side * risk * rules.hard_stop, 2) if rules.stop == "close" else stop
        contract = self.scalper.strike_for(name, setup["option"].lower(), chain["expiry"], self.state["offset"], spot=spot)
        key = f"{contract['exchange']}:{contract['tradingsymbol']}"
        quote = self.scalper.quote(key) or {}
        return {"key": key, "tradingsymbol": contract["tradingsymbol"], "strike": float(contract["strike"]),
                "option": setup["option"], "expiry": chain["expiry"], "spot": spot, "spot_key": chain["spot_key"],
                "stop": stop, "target": target, "line": line, "risk": round(risk, 2), "bid": quote.get("bid"),
                "ask": quote.get("ask"), "ltp": quote.get("ltp")}

    def view(self, mode: str = "paper") -> dict:
        out = {"name": NAME, "settings": self.settings(), "underlyings": list(UNDERLYINGS), "timeframes": list(TIMEFRAMES),
               "crosses": CROSSES, "entries": ENTRIES, "stops": STOPS, "sides": SIDES, "marks": self._marks()}
        if not self.state["enabled"]:
            return out
        try:
            found = self.read()
        except Exception as exc:  # noqa: BLE001 - shown on the screen
            out["error"] = str(exc)
            return out
        setups = [{k: v for k, v in s.items() if not k.endswith("_i")} for s in found["setups"]]
        out["today"] = {**{k: found[k] for k in ("ema", "last_close", "last_candle", "trades")}, "setups": setups}
        ours = self._ours()
        out["positions"] = [{"id": p["id"], "tradingsymbol": p.get("tradingsymbol"), "mode": p.get("mode"),
                             "note": p.get("note")} for p in ours]
        current = self._current(found)
        if current and not ours:
            spot = self.scalper.price(UNDERLYINGS[self.state["underlying"]])
            out["current"] = {k: v for k, v in current.items() if not k.endswith("_i")}
            out["ready"] = self._ready(current, spot)
            out["spot"] = spot
            if out["ready"]:
                try:
                    out["plan"] = self._plan(current, found)
                except Exception as exc:  # noqa: BLE001
                    out["plan_error"] = str(exc)
        if self.rules().stop == "close" and ours:
            out["exit_rule"] = f"Sold when a {self.rules().timeframe} candle closes {'below' if self._bias(ours[0]) > 0 else 'above'} the EMA (now {found['ema']:,.2f})."
        return out

    @staticmethod
    def _bias(position: dict) -> int:
        return 1 if position.get("bias", "up") == "up" else -1

    def take(self, mode: str, setup_id: str = "", lots: int | None = None, source: str = "you pressed Buy") -> dict:
        """Buy the current setup now, with its stoploss and target on the index."""
        if mode not in ("paper", "live"):
            raise ValueError("mode must be paper or live")
        with self._lock:
            found = self.read(fresh=True)
            setup = self._current(found)
            if not setup:
                raise ValueError("There is no setup now.")
            if setup_id and setup_id != setup["id"]:
                raise ValueError("The setup changed; look again before buying.")
            if setup["id"] in self._marks():
                raise ValueError("This setup is already taken or skipped.")
            if self._ours():
                raise ValueError(f"An {NAME} trade is already open: one at a time.")
            spot = self.scalper.price(UNDERLYINGS[self.state["underlying"]])
            if not self._ready(setup, spot):
                raise ValueError(f"Not yet: wait for the index to go {'above' if setup['side'] > 0 else 'below'} "
                                 f"{setup.get('trigger', 0):,.2f}.")
            plan = self._plan(setup, found)
            side, now_spot = setup["side"], plan["spot"]
            stop_points = side * (now_spot - plan["line"])
            target_points = side * (plan["target"] - now_spot)
            if stop_points <= 0:
                raise ValueError(f"The index ({now_spot:,.2f}) is already past the stoploss ({plan['line']:,.2f}): not bought.")
            if target_points <= 0:
                raise ValueError(f"The index ({now_spot:,.2f}) is already past the target ({plan['target']:,.2f}): not bought.")
            raw = {"mode": mode, "kind": plan["option"].lower(), "key": plan["key"], "action": "buy",
                   "lots": lots or self.state["lots"], "spot_key": plan["spot_key"],
                   "stop": {"unit": "points", "value": round(stop_points, 2)},
                   "target": {"unit": "points", "value": round(target_points, 2)}}
            word = "Buy" if side > 0 else "Sell"
            result = self.scalper.order(raw, source_note=f"{NAME}: {word} setup {setup['signal_at']} ({source}) [{setup['id']}]")
            self._mark(setup["id"], {"what": "bought", "at": self.now().strftime("%H:%M"), "contract": plan["tradingsymbol"],
                                     "mode": mode, "by": source, "side": word})
        return result

    def skip(self, setup_id: str = "") -> dict:
        with self._lock:
            found = self.read()
            setup = self._current(found)
            if not setup or (setup_id and setup_id != setup["id"]):
                raise ValueError("There is no setup to skip now.")
            self._mark(setup["id"], {"what": "skipped", "at": self.now().strftime("%H:%M")})
        return {"marks": self._marks()}

    def tick(self) -> None:
        """Every desk tick: sell our trades on a close beyond the EMA; place by itself (paper only) when asked to."""
        now = self.now()
        if not market.is_trading_day(now) or not (9, 15) <= (now.hour, now.minute) < (15, 30):
            return
        ours = self._ours()
        if not self.state["enabled"] and not ours:
            return
        found = self.read()
        if ours and self.rules().stop == "close":
            self._close_exits(ours, found)
        if not self.state["enabled"] or self._ours():
            return
        setup = self._current(found)
        spot = self.scalper.price(UNDERLYINGS[self.state["underlying"]])
        if not self._ready(setup, spot):
            return
        if self.state["when"] == "ask":
            notifier = getattr(getattr(self.scalper, "desk", None), "notifier", None)
            if notifier:
                notifier.notify(f"{NAME}: entry reached", f"{'Buy CE' if setup['side'] > 0 else 'Buy PE'} on "
                                f"{self.state['underlying']} (setup from {setup['signal_at']}). Open Pro Scalper to buy.",
                                "warn", key=f"emaretest:{setup['id']}")
            return
        if self.state["when"] != "auto" or not (9, 15) <= (now.hour, now.minute) < (15, 15) or not self.scalper.armed("paper"):
            return
        try:
            self.take("paper", setup["id"], source="placed by itself")
        except Exception as exc:  # noqa: BLE001 - refused (limits, no price): told once, not retried for this setup
            reasons = " ".join(getattr(exc, "reasons", []) or []) or str(exc)
            with self._lock:
                self._mark(setup["id"], {"what": "refused", "at": now.strftime("%H:%M"), "why": reasons})
            notifier = getattr(getattr(self.scalper, "desk", None), "notifier", None)
            if notifier:
                notifier.notify(f"{NAME}: paper trade not placed", reasons, "bad")

    def _close_exits(self, ours: list[dict], found: dict) -> None:
        """Sell each of our trades once a candle that ended after its entry closed beyond the EMA."""
        minutes = TIMEFRAMES[self.rules().timeframe]
        for position in ours:
            opened = str(position.get("opened") or "00:00:00")[:5]
            side = self._bias(position)
            for t, close, ema in zip(found["times"], found["closes"], found["emas"], strict=False):
                end = (datetime.strptime(t, "%H:%M") + timedelta(minutes=minutes)).strftime("%H:%M")
                if end <= opened:
                    continue
                if (close < ema) if side > 0 else (close > ema):
                    try:
                        self.scalper.exit(position["id"], f"{NAME}: the {t} candle closed {'below' if side > 0 else 'above'} "
                                                          f"the EMA ({close:,.2f} vs {ema:,.2f})")
                    except Exception as exc:  # noqa: BLE001 - told; retried on the next tick
                        notifier = getattr(getattr(self.scalper, "desk", None), "notifier", None)
                        if notifier:
                            notifier.notify(f"{NAME}: exit failed", f"{position.get('tradingsymbol')}: {exc}. Retrying.", "bad",
                                            key=f"emaretest-exit:{position['id']}")
                    break
