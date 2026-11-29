"""Mother candle (inside bar) breakout: the setup, and a backtest that trades it at its own price levels.

The setup. A *mother candle* is a candle whose range (high minus low) is at least ``min_size`` times the average
candle range (ATR over ``atr_period`` candles, read on the candle before the mother). The candles after it that stay
fully inside its high and low (ties count as inside) are *inside candles*. Once ``min_inside`` of them have closed,
the setup is armed: a break above the mother's high buys, a break below its low sells. The break must come within
``wait`` candles of the mother; a later one, or a candle that leaves the range before the setup is armed, ends the
setup untraded. Inside candles of inside candles keep the first (outer) mother. On intraday candles a setup lives
inside one session: a new session drops it.

Entry (``entry``):

- 0, *as price crosses* (a stop order at the mother's high or low): filled at the level, or at the open when the
  candle opens beyond it. The order is live from the candle after the setup is armed.
- 1, *on a close past it*: a candle that closes above the high (below the low) enters at the next candle's open.
  A candle that only pokes out and closes back inside does not end the setup in this mode.

Each setup is traded at most once: the candle that breaks out ends it, traded or not (say, while a trade was open,
outside the trade window, or against the bigger trend).

Stoploss and target (prices, fixed when the trade opens, not moved later):

- Stoploss at the other end of the mother candle; when the mother is at least ``big`` times the average range
  (``big`` 0: never), at its middle instead, so a very large mother does not mean a very wide stop.
- Target ``target`` times the mother's range beyond the level that was broken (0: no target).
- A trade whose entry candle opens past its target, or (entering on a close) at or past its stoploss, is skipped.

Inside a candle. A candle shows only its open, high, low and close, not their order. Where the order decides the
result it is *ambiguous*:

- a held trade whose candle reaches both the stoploss and the target;
- a trade entered inside a candle (as price crossed) whose candle also reached the stoploss: the low may have come
  before the entry or after it;
- an armed setup whose candle crossed both the mother's high and its low, when both sides may trade.

When finer candles of that time are given (``finer``) the candle is replayed on them, with the same rules; if
they are missing, or do not match the candle's high and low, or are ambiguous themselves, the stoploss is assumed
to have come first (and of two entries, the level nearer the open). The result counts both kinds.

Selling short. A sell breakout opens a short only on an intraday (MIS) trade. Delivery (CNC) cannot be sold short
overnight, so on positional trades sell breakouts are counted and skipped.

Bigger trend (``trend`` 1): buys only while the bigger candle's trend is up and sells only while it is down. The
bigger candle is the week for day candles and the day for intraday candles. Its trend is the market structure
tracker's (``structure.analyse`` with its default settings: a break of structure or change of character on a close)
on those bigger candles, read only from bigger candles that had finished before the candle's own bigger candle
began: a day candle trades with the trend after last Friday's close, a 5-minute candle with the trend after
yesterday's close. No trend set yet means no trade. The bigger candles are built from ``bigger`` (day candles) when
given, otherwise from the candles themselves.

Everything else follows the stock backtest (``backtest.run_strategy``): fills worse by the slippage, Indian charges
(a positional trade bought and sold the same day is charged at intraday rates), the trade window and square-off of
intraday trades, the holding limit in days of positional ones, and the same result layout.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from . import indicators as ind, structure

TREND_DAILY_DAYS = 400              # day candles the bigger trend reads: about 57 weeks for the weekly trend
MATCH_TOLERANCE = 0.002              # finer candles must reach the candle's high and low within 0.2%
ENTRY_TOUCH, ENTRY_CLOSE = 0, 1
BOTH, BUY_ONLY, SELL_ONLY = 0, 1, 2


@dataclass(frozen=True)
class Rules:
    min_size: float = 1.0
    atr_period: int = 14
    min_inside: int = 1
    wait: int = 5
    entry: int = ENTRY_TOUCH
    direction: int = BOTH
    target: float = 1.5
    big: float = 2.0
    trend: int = 0

    @classmethod
    def of(cls, resolved: dict) -> Rules:
        rules = cls(**{k: resolved[k] for k in cls.__dataclass_fields__ if k in resolved})
        if rules.wait <= rules.min_inside:
            raise ValueError(f"The breakout must be allowed more candles ({rules.wait}) than the inside candles "
                             f"needed ({rules.min_inside})")
        return rules

    def text(self) -> str:
        stop = ("the other end of the mother candle" if not self.big else
                f"the other end of the mother candle, its middle when the mother is {self.big:g}× the average or more")
        goal = f"{self.target:g}× the mother candle beyond the break" if self.target else "none"
        return f"Stoploss at {stop}; target {goal}"


# -- the setup ------------------------------------------------------------------------------------------------

def sessions_of(index: pd.DatetimeIndex, intraday: bool) -> np.ndarray:
    """The session (trading day) number of each candle, from 0."""
    if not intraday:
        return np.arange(len(index))
    days = index.normalize()
    return np.cumsum(np.r_[True, days[1:] != days[:-1]]) - 1


def scan(bars: pd.DataFrame, rules: Rules, intraday: bool) -> dict:
    """The setups, read candle by candle with nothing from the future.

    Arrays of length ``len(bars) + 1``: entry ``k`` is what holds for candle ``k`` from what candles ``0..k-1``
    showed (the last entry is for the candle after the data, as a live algo needs it):

    - ``live[k]``: an armed setup has its orders out during candle ``k`` (entry as price crosses);
    - ``go[k]``: +1 / -1 when candle ``k-1`` closed above / below an armed setup (entry on a close: at ``k``'s open);
    - ``mother[k]``, ``hi[k]``, ``lo[k]``, ``big[k]``: that setup's mother candle (index), its high and low, and
      whether it is very large (stoploss at the middle).
    """
    n = len(bars)
    o, h, low, c = (bars[k].to_numpy(float) for k in ("Open", "High", "Low", "Close"))
    atr = ind.atr(bars, rules.atr_period).to_numpy(float) if (rules.min_size or rules.big) else np.full(n, np.nan)
    session = sessions_of(bars.index, intraday)
    group = session if intraday else np.zeros(n, dtype=int)     # a setup lives inside one group of candles
    live = np.zeros(n + 1, dtype=bool)
    go = np.zeros(n + 1, dtype=int)
    mother = np.full(n + 1, -1, dtype=int)
    hi, lo = np.full(n + 1, np.nan), np.full(n + 1, np.nan)
    big = np.zeros(n + 1, dtype=bool)
    found = 0
    setup = None                  # [mother index, high, low, inside candles, very large]

    def qualifies(m: int) -> bool:
        size = h[m] - low[m]
        if not size > 0:
            return False
        if not rules.min_size:
            return True
        base = atr[m - 1] if m >= 1 else np.nan
        return bool(np.isfinite(base) and base > 0 and size >= rules.min_size * base)

    for j in range(n):
        if setup is not None and group[j] != group[setup[0]]:
            setup = None
        if setup is not None:
            m, top, bottom, inside, _ = setup
            armed = inside >= rules.min_inside
            if h[j] <= top and low[j] >= bottom:
                setup[3] += 1
            elif rules.entry == ENTRY_CLOSE and armed and (c[j] > top or c[j] < bottom):
                go[j + 1] = 1 if c[j] > top else -1
                mother[j + 1], hi[j + 1], lo[j + 1], big[j + 1] = m, top, bottom, setup[4]
                setup = None
            elif rules.entry == ENTRY_CLOSE and armed:
                pass                      # poked out and closed back inside: the setup stands
            else:
                setup = None              # the breakout candle (as price crosses), or a break before it was armed
            if setup is not None and j + 1 - setup[0] > rules.wait:
                setup = None              # the next candle would be too late for a breakout
        if setup is None and j >= 1 and group[j] == group[j - 1] and h[j] <= h[j - 1] and low[j] >= low[j - 1] \
                and qualifies(j - 1):
            base = atr[j - 2] if j >= 2 else np.nan
            very = bool(rules.big and np.isfinite(base) and h[j - 1] - low[j - 1] >= rules.big * base)
            setup = [j - 1, h[j - 1], low[j - 1], 1, very]
            found += 1
            if j + 1 - setup[0] > rules.wait:
                setup = None
        if setup is not None and setup[3] >= rules.min_inside and rules.entry == ENTRY_TOUCH:
            live[j + 1] = True
            mother[j + 1], hi[j + 1], lo[j + 1], big[j + 1] = setup[0], setup[1], setup[2], setup[4]
    return {"live": live, "go": go, "mother": mother, "hi": hi, "lo": lo, "big": big, "found": found,
            "session": session}


def levels(side: int, top: float, bottom: float, very: bool, rules: Rules) -> tuple[float, float | None]:
    """Stoploss and target of a trade on ``side`` (+1 buy, -1 sell) from the mother candle's high and low."""
    size = top - bottom
    if side > 0:
        stop = (top + bottom) / 2 if very else bottom
        goal = top + rules.target * size if rules.target else None
    else:
        stop = (top + bottom) / 2 if very else top
        goal = bottom - rules.target * size if rules.target else None
    return stop, goal


def _bigger_periods(index: pd.DatetimeIndex, intraday: bool) -> pd.PeriodIndex:
    naive = index.tz_localize(None) if index.tz is not None else index
    return naive.to_period("D" if intraday else "W")


def _day_candles(frame: pd.DataFrame) -> pd.DataFrame:
    """Candles merged into one per day (the bars themselves when they already are day candles)."""
    days = frame.index.normalize()
    if days.is_unique:
        return frame[["Open", "High", "Low", "Close"]]
    how = {"Open": "first", "High": "max", "Low": "min", "Close": "last"}
    return frame[list(how)].groupby(pd.DatetimeIndex(days)).agg(how)


def bigger_candles(bars: pd.DataFrame, intraday: bool, bigger: pd.DataFrame | None = None) -> pd.DataFrame:
    """The bigger candles the trend is read on: days for intraday candles, weeks (labelled Monday) for day candles.
    Built from ``bigger`` (day candles) when it has any, else from ``bars``."""
    source = bigger if bigger is not None and not bigger.empty else bars
    if source.index.tz is not None:
        source = source.tz_localize(None)
    days = _day_candles(source.sort_index())
    if intraday:
        return days
    return structure.weekly(days.assign(Volume=0.0))[["Open", "High", "Low", "Close"]]


def trend(bars: pd.DataFrame, intraday: bool, after=None, bigger: pd.DataFrame | None = None) -> np.ndarray:
    """The bigger trend each candle may trade with: +1 up, -1 down, 0 none set yet. It is the market structure
    trend on the bigger candles (see ``bigger_candles``) after the last bigger candle that finished before the
    candle's own bigger candle began, so a candle never sees the bigger candle it is part of. Length
    ``len(bars) + 1``: the last entry is for a candle at ``after`` (a timestamp; by default in the same bigger
    candle as the last one)."""
    out = np.zeros(len(bars) + 1, dtype=int)
    if not len(bars):
        return out
    big = bigger_candles(bars, intraday, bigger)
    if big.empty:
        return out
    word = {"up": 1, "down": -1}
    side = np.array([word.get(t, 0) for t in structure.trend_series(big)], dtype=int)
    big_periods = _bigger_periods(big.index, intraday)
    ordinals = np.asarray(big_periods.asi8)
    order = np.argsort(ordinals, kind="stable")
    ordinals, side = ordinals[order], side[order]
    periods = _bigger_periods(bars.index, intraday)
    mine = np.asarray(periods.asi8)
    if after is not None:
        later = _bigger_periods(pd.DatetimeIndex([pd.Timestamp(after)]), intraday)
        last = max(int(later.asi8[0]), int(mine[-1]))
    else:
        last = int(mine[-1])
    wanted = np.append(mine, last)
    pos = np.searchsorted(ordinals, wanted, side="left") - 1       # bigger candles strictly before
    out[:] = np.where(pos >= 0, side[np.clip(pos, 0, None)], 0)
    return out


def live_plan(bars: pd.DataFrame, resolved: dict, intraday: bool, now=None, bigger: pd.DataFrame | None = None) -> dict:
    """What an algo may do now, from finished candles only: the setup whose orders are out, or the breakout the
    last candle closed past (entry on a close). Prices rounded to the paisa. ``now`` places the forming candle;
    ``bigger`` (day candles) feeds the bigger trend."""
    rules = Rules.of(resolved)
    if len(bars) < 3:
        return {"state": "none", "why": "not enough candles"}
    found = scan(bars, rules, intraday)
    k = len(bars)
    side_ok = int(trend(bars, intraday, now, bigger)[k]) if rules.trend else None
    if intraday and now is not None and pd.Timestamp(now).normalize() != bars.index[-1].normalize():
        return {"state": "none", "why": "a setup does not carry into a new session", "trend": side_ok}
    m = int(found["mother"][k])
    if m < 0:
        return {"state": "none", "why": "no armed mother candle", "trend": side_ok}
    top, bottom, very = float(found["hi"][k]), float(found["lo"][k]), bool(found["big"][k])
    long_stop, long_goal = levels(1, top, bottom, very, rules)
    short_stop, short_goal = levels(-1, top, bottom, very, rules)
    r2 = lambda x: None if x is None else round(float(x), 2)  # noqa: E731
    stamp = "%Y-%m-%d %H:%M" if intraday else "%Y-%m-%d"
    return {"state": "armed" if found["live"][k] else "breakout", "go": int(found["go"][k]),
            "mother": bars.index[m].strftime(stamp), "high": r2(top), "low": r2(bottom), "very_large": very,
            "buy": {"stop": r2(long_stop), "target": r2(long_goal)}, "sell": {"stop": r2(short_stop), "target": r2(short_goal)},
            "trend": side_ok, "candles_left": int(rules.wait - (k - m) + 1) if found["live"][k] else 0,
            "entry": "close" if rules.entry == ENTRY_CLOSE else "touch"}


# -- inside one candle ----------------------------------------------------------------------------------------

class Ambiguous(Exception):
    """The candle's order of prices decides the result and is not known."""


def _candle(o: float, h: float, l: float,  # noqa: E741
            st: dict, careful: bool) -> list:
    """One candle (or a finer piece of one) for the trade state ``st``, which it updates. Returns the actions:
    ("enter", side, price, how), ("exit", price, reason), ("skip", why). With ``careful`` an ambiguous candle
    raises Ambiguous; otherwise the stoploss is taken first (and of two entries, the level nearer the open)."""
    acts: list = []
    inside_entry = False
    order = st.get("order")
    if not st["pos"] and order:
        side, price, how = 0, None, ""
        if order["at_open"]:
            side, price, how = order["side"], o, "next open after the close"
        elif order["long"] and o >= order["hi"]:
            side, price, how = 1, o, "opened above the level"
        elif order["short"] and o <= order["lo"]:
            side, price, how = -1, o, "opened below the level"
        else:
            up = order["long"] and h >= order["hi"]
            down = order["short"] and l <= order["lo"]
            if up and down:
                if careful:
                    raise Ambiguous
                st["assumed"] += 1
                side = 1 if order["hi"] - o <= o - order["lo"] else -1
            elif up or down:
                side = 1 if up else -1
            if side:
                price, how, inside_entry = (order["hi"] if side > 0 else order["lo"]), "at the level", True
        if side:
            st["order"] = None                        # one trade per setup
            stop, goal = order["levels"][side]
            if goal is not None and side * (price - goal) >= 0:
                acts.append(("skip", "opened past the target"))
                return acts
            if side * (price - stop) <= 0:
                acts.append(("skip", "opened at or past the stoploss"))
                return acts
            st.update(pos=side, stop=stop, goal=goal)
            acts.append(("enter", side, price, how))
            st["fresh"] = True
    if not st["pos"]:
        return acts
    side, stop, goal = st["pos"], st["stop"], st["goal"]
    if not st.get("fresh"):                          # held into this candle: it can open past either level
        if side * (o - stop) <= 0:
            return [*acts, ("exit", o, "stoploss")]
        if goal is not None and side * (o - goal) >= 0:
            return [*acts, ("exit", o, "target")]
    st["fresh"] = False
    stop_hit = l <= stop if side > 0 else h >= stop
    goal_hit = goal is not None and (h >= goal if side > 0 else l <= goal)
    if stop_hit and (goal_hit or inside_entry):
        if careful:
            raise Ambiguous
        st["assumed"] += 1
        return [*acts, ("exit", stop, "stoploss")]
    if stop_hit:
        return [*acts, ("exit", stop, "stoploss")]
    if goal_hit:
        return [*acts, ("exit", goal, "target")]
    return acts


def _replay(pieces: pd.DataFrame | None, o: float, h: float, l: float,  # noqa: E741
            st: dict) -> list | None:
    """The candle again on its finer candles, or None when they cannot stand for it. Ambiguity inside a finer
    candle takes the stoploss first."""
    if pieces is None or pieces.empty:
        return None
    tol = MATCH_TOLERANCE * max(abs(h), 1e-9)
    if abs(float(pieces["High"].max()) - h) > tol or abs(float(pieces["Low"].min()) - l) > tol \
            or abs(float(pieces["Open"].iloc[0]) - o) > tol:
        return None
    trial = {**st, "assumed": 0}
    acts: list = []
    for po, ph, pl in pieces[["Open", "High", "Low"]].itertuples(index=False):
        if not trial["pos"] and not trial.get("order"):
            break
        acts += _candle(float(po), float(ph), float(pl), trial, careful=False)
        if any(a[0] in ("exit", "skip") for a in acts):
            break
    inner = trial.pop("assumed")
    st.update(trial)
    st["assumed_inner"] = st.get("assumed_inner", 0) + inner
    return acts


# -- the backtest ---------------------------------------------------------------------------------------------

def run(bars: pd.DataFrame, resolved: dict, params, benchmark: pd.Series | None = None, schedule=None,
        finer: pd.DataFrame | None = None, trade_from=None, strategy=None, bigger: pd.DataFrame | None = None) -> dict:
    """Backtest the mother candle breakout on ``bars``; ``params`` is a ``backtest.BacktestParams``.

    ``finer``: candles of a smaller size covering some of the same time, used only to settle ambiguous candles.
    ``trade_from``: candles before this date only warm up the average range and the trend; no trade before it,
    and the results start there. The result has the stock backtest's layout plus ``mother`` (setups, skips,
    candles settled on finer candles, ``unresolved``: the times of candles where the stoploss was assumed first).
    """
    from .backtest import _curve_stats, _metrics, _points
    from .charges import DEFAULT_SCHEDULE, order_charges

    schedule = schedule or DEFAULT_SCHEDULE
    rules = Rules.of(resolved)
    rule_set = params.rules()
    if rule_set.active or params.trailing_stop_pct or (params.steps and params.steps.active) \
            or (params.adds and params.adds.active):
        raise ValueError("Mother candle breakout sets its own stoploss and target from the mother candle. Clear the "
                         "stoploss, target, trailing stoploss, profit steps and adds to run it.")
    same_day_only = not params.holds_overnight
    product = "MIS" if same_day_only else "CNC"
    if rules.direction == SELL_ONLY and product != "MIS":
        raise ValueError("A delivery (positional) trade cannot sell short. Choose an intraday trade, or Buy only.")
    intraday = params.intraday
    stamp = "%Y-%m-%d %H:%M" if intraday else "%Y-%m-%d"
    index = bars.index
    n = len(bars)
    opens, highs, lows, closes = (bars[k].to_numpy(float) for k in ("Open", "High", "Low", "Close"))
    start = 0
    if trade_from is not None:
        start = int(np.searchsorted(index.normalize(), pd.Timestamp(trade_from).normalize()))
        if n - start < 30:
            raise ValueError(f"only {n - start} candles from {pd.Timestamp(trade_from):%d %b %Y}; a backtest needs at "
                             f"least 30")
    found = scan(bars, rules, intraday)
    side_ok = trend(bars, intraday, bigger=bigger) if rules.trend else None
    sessions = found["session"]
    times = index.time if intraday else None
    if same_day_only:
        from .backtest import _clock
        window_start, window_end, close_at = (_clock(t) for t in (params.trade_start, params.trade_end, params.square_off))
    max_hold = params.max_hold_days if params.holds_overnight else 0
    slip = params.slippage_bps / 10_000
    may_short = product == "MIS" and rules.direction != BUY_ONLY
    may_long = rules.direction != SELL_ONLY

    # Finer candles, grouped by the candle they fall in.
    pieces: dict[int, pd.DataFrame] = {}
    if finer is not None and not finer.empty:
        finer = finer.sort_index()
        if intraday:
            step = index.to_series().diff().median()
            ends = index + (step if pd.notna(step) else pd.Timedelta(minutes=1))
        else:
            ends = index.normalize() + pd.Timedelta(days=1)
        starts = index if intraday else index.normalize()
        where = np.searchsorted(starts.to_numpy(), finer.index.to_numpy(), side="right") - 1
        for j, part in finer.groupby(where):
            j = int(j)
            if j >= 0:
                part = part[part.index < ends[j]]
                if not part.empty:
                    pieces[j] = part

    cash = float(params.capital)
    st = {"pos": 0, "stop": None, "goal": None, "order": None, "assumed": 0, "fresh": False}
    qty = 0
    entry = entry_raw = fees_in = 0.0
    entry_i = -1
    trade_meta: dict = {}
    worst = best = 0.0
    total_charges = 0.0
    trades: list[dict] = []
    equity = np.empty(n)
    in_market = 0
    stats = {"setups": 0, "armed": 0, "entries": 0, "skipped": {}, "sells_skipped_delivery": 0,
             "against_trend": 0, "settled_finer": 0, "assumed_stop_first": 0, "unresolved": []}

    def skip(why: str) -> None:
        stats["skipped"][why] = stats["skipped"].get(why, 0) + 1

    def open_trade(i: int, side: int, price: float, how: str, mother_i: int) -> bool:
        nonlocal cash, qty, entry, entry_raw, fees_in, entry_i, worst, best, total_charges, trade_meta
        fill = price * (1 + slip * side)
        budget = min(cash, cash * params.allocation_pct / 100)
        shares = int(budget // fill)
        while shares > 0:
            fee = order_charges("BUY" if side > 0 else "SELL", shares, fill, product, params.exchange, schedule).total
            if shares * fill + fee <= budget:
                break
            shares -= 1
        if shares <= 0:
            skip("cash too small for one share")
            return False
        cash -= fee
        total_charges += fee
        qty, entry, entry_raw, fees_in, entry_i = shares, fill, price, fee, i
        worst = best = fill
        trade_meta = {"side": "LONG" if side > 0 else "SHORT", "mother": index[mother_i].strftime(stamp),
                      "mother_high": round(float(found["hi"][i]), 2), "mother_low": round(float(found["lo"][i]), 2),
                      "stop": round(float(st["stop"]), 2), "target": None if st["goal"] is None else round(float(st["goal"]), 2),
                      "how": how}
        stats["entries"] += 1
        return True

    def close_trade(i: int, price: float, reason: str) -> None:
        nonlocal cash, qty, total_charges
        side = st["pos"]
        fill = price * (1 - slip * side)
        exit_side = "SELL" if side > 0 else "BUY"
        if product == "CNC" and sessions[i] == sessions[entry_i]:
            # Bought and sold in one session: charged as an intraday trade (see backtest.run_strategy).
            due = order_charges("BUY", qty, entry, "MIS", params.exchange, schedule).total
            cash += fees_in - due
            total_charges -= fees_in - due
            paid_in = due
            fee = order_charges(exit_side, qty, fill, "MIS", params.exchange, schedule).total
        else:
            paid_in = fees_in
            fee = order_charges(exit_side, qty, fill, product, params.exchange, schedule).total
        gross = side * qty * (fill - entry)
        cash += gross - fee
        total_charges += fee
        pnl = gross - fee - paid_in
        risk = abs(entry_raw - st["stop"]) * qty
        lo_seen, hi_seen = min(worst, fill), max(best, fill)
        adverse = (lo_seen / entry - 1) if side > 0 else (1 - hi_seen / entry)
        favour = (hi_seen / entry - 1) if side > 0 else (1 - lo_seen / entry)
        trades.append({
            "entry_date": index[entry_i].strftime(stamp), "exit_date": index[i].strftime(stamp),
            "quantity": qty, "entry_price": round(entry, 2), "exit_price": round(fill, 2),
            "pnl": round(float(pnl), 2), "return_pct": round(float(pnl / (qty * entry + paid_in) * 100), 2),
            "days": int((index[i] - index[entry_i]).days), "exit": reason, "open": False, "reentry": False,
            "worst_pct": round(adverse * 100, 2), "best_pct": round(favour * 100, 2),
            "r_multiple": round(float(pnl / risk), 2) if risk > 0 else None, **trade_meta,
        })
        qty = 0
        st.update(pos=0, stop=None, goal=None, fresh=False)

    for i in range(n):
        held_before = st["pos"] != 0
        may_enter = i >= start
        new_day = intraday and i > 0 and sessions[i] != sessions[i - 1]
        if same_day_only:
            if new_day and held_before:                    # never carried overnight: sold at the last close
                close_trade(i - 1, closes[i - 1], "square-off")
                equity[i - 1] = cash
                held_before = False
            if held_before and times[i] >= close_at:
                close_trade(i, opens[i], "square-off")
                held_before = False
            may_enter = may_enter and window_start <= times[i] < window_end
        if held_before and max_hold and sessions[i] - sessions[entry_i] >= max_hold:
            close_trade(i, opens[i], f"held {max_hold} day{'s' if max_hold > 1 else ''}")
            held_before = False

        # The orders out for this candle, from the setup the candles before it formed.
        st["order"] = None
        m = int(found["mother"][i])
        top = bottom = None
        blocked_up = blocked_down = sell_delivery_out = False
        if m >= 0 and i >= start and not new_day and not held_before and st["pos"] == 0 \
                and (found["live"][i] or found["go"][i]):
            top, bottom, very = float(found["hi"][i]), float(found["lo"][i]), bool(found["big"][i])
            up_trend = side_ok is None or side_ok[i] == 1
            down_trend = side_ok is None or side_ok[i] == -1
            long_ok, short_ok = may_long and up_trend, may_short and down_trend
            sell_delivery = rules.direction != BUY_ONLY and product != "MIS"
            if found["go"][i]:
                side = int(found["go"][i])
                if not may_enter:
                    skip("outside the trade window")
                elif side < 0 and sell_delivery:
                    stats["sells_skipped_delivery"] += 1
                elif (side > 0 and may_long and not up_trend) or (side < 0 and may_short and not down_trend):
                    stats["against_trend"] += 1
                elif (side > 0 and long_ok) or (side < 0 and short_ok):
                    st["order"] = {"at_open": True, "side": side, "mother": m,
                                   "levels": {side: levels(side, top, bottom, very, rules)}}
            elif may_enter:
                blocked_up, blocked_down = may_long and not up_trend, may_short and not down_trend
                sell_delivery_out = sell_delivery
                if long_ok or short_ok:
                    st["order"] = {"at_open": False, "long": long_ok, "short": short_ok, "hi": top, "lo": bottom,
                                   "mother": m, "levels": {1: levels(1, top, bottom, very, rules),
                                                           -1: levels(-1, top, bottom, very, rules)}}

        # The candle: entry, then stoploss and target.
        entries_before = stats["entries"]
        if st["pos"] or st["order"]:
            st["fresh"] = False
            before = dict(st)
            try:
                acts = _candle(opens[i], highs[i], lows[i], st, careful=True)
            except Ambiguous:
                st.clear()
                st.update(before)
                acts = _replay(pieces.get(i), opens[i], highs[i], lows[i], st)
                if acts is not None:
                    inner = st.pop("assumed_inner", 0)
                    if inner:                     # the smaller candles were ambiguous too: the stoploss first
                        stats["assumed_stop_first"] += inner
                    else:
                        stats["settled_finer"] += 1
                else:
                    st.clear()
                    st.update(before)
                    st["assumed"] = 0
                    acts = _candle(opens[i], highs[i], lows[i], st, careful=False)
                    stats["assumed_stop_first"] += st["assumed"]
                    stats["unresolved"].append(index[i].strftime("%Y-%m-%d %H:%M" if intraday else "%Y-%m-%d"))
                st["assumed"] = 0
            mother_i = (before.get("order") or {}).get("mother", m)
            for act in acts:
                if act[0] == "enter":
                    if not open_trade(i, act[1], act[2], act[3], mother_i):
                        st.update(pos=0, stop=None, goal=None, fresh=False)
                        break
                elif act[0] == "exit":
                    if qty:
                        close_trade(i, act[1], act[2])
                elif act[0] == "skip":
                    skip(act[1])
            st["order"] = None
        if top is not None and stats["entries"] == entries_before and not found["go"][i]:
            # A breakout this candle made that no order was out for: counted, so the result says why it was not traded.
            if highs[i] >= top and blocked_up or lows[i] <= bottom and blocked_down:
                stats["against_trend"] += 1
            elif lows[i] <= bottom and sell_delivery_out and not (highs[i] >= top and may_long):
                stats["sells_skipped_delivery"] += 1
        if st["pos"]:
            entered_now = entry_i == i
            if entered_now and trade_meta.get("how") == "at the level":
                worst, best = min(worst, closes[i]), max(best, closes[i])
            else:
                worst, best = min(worst, lows[i]), max(best, highs[i])
            in_market += 1
            equity[i] = cash + st["pos"] * qty * (closes[i] - entry)
        else:
            equity[i] = cash

    if st["pos"]:     # still open: marked at the last close, exit charges not yet paid
        side = st["pos"]
        pnl = side * qty * (closes[-1] - entry) - fees_in
        trades.append({
            "entry_date": index[entry_i].strftime(stamp), "exit_date": None, "quantity": qty,
            "entry_price": round(entry, 2), "exit_price": round(float(closes[-1]), 2), "pnl": round(float(pnl), 2),
            "return_pct": round(float(pnl / (qty * entry + fees_in) * 100), 2),
            "days": int((index[-1] - index[entry_i]).days), "exit": "open", "open": True, "reentry": False,
            "worst_pct": round(((min(worst, lows[-1]) / entry - 1) if side > 0 else (1 - max(best, highs[-1]) / entry)) * 100, 2),
            "best_pct": round(((max(best, highs[-1]) / entry - 1) if side > 0 else (1 - min(worst, lows[-1]) / entry)) * 100, 2),
            "r_multiple": None, **trade_meta,
        })

    stats["setups"] = int(found["found"])
    stats["armed"] = len({int(found["mother"][k]) for k in range(start, n) if found["live"][k] or found["go"][k]})
    dates = index[start:]
    curve = pd.Series(equity[start:], index=dates)
    hold = params.capital * bars["Close"].iloc[start:] / bars["Close"].iloc[start]
    in_market_days = in_market
    days = dates.normalize()
    if intraday:
        curve, hold = curve.groupby(days).last(), hold.groupby(days).last()
        in_market_days = int(round(in_market / max(len(dates), 1) * len(curve)))
    reasons: dict[str, int] = {}
    for t in trades:
        reasons[t["exit"]] = reasons.get(t["exit"], 0) + 1
    closed = [t for t in trades if not t["open"]]
    rs = [t["r_multiple"] for t in closed if t["r_multiple"] is not None]
    stats["average_r"] = round(float(np.mean(rs)), 2) if rs else None
    stats["long_trades"] = sum(1 for t in closed if t["side"] == "LONG")
    stats["short_trades"] = sum(1 for t in closed if t["side"] == "SHORT")
    stats["rules"] = rules.text()
    stats["unresolved"] = stats["unresolved"][-200:]
    notes = []
    if stats["sells_skipped_delivery"]:
        notes.append(f"{stats['sells_skipped_delivery']} sell breakout(s) not traded: a delivery trade cannot sell "
                     f"short. Choose an intraday trade to test them.")
    if stats["assumed_stop_first"]:
        notes.append(f"{stats['assumed_stop_first']} candle(s) reached the stoploss and another price that mattered "
                     f"(the target, or the entry level) in an unknown order: the stoploss was taken first, the worse "
                     f"case.")
    if stats["settled_finer"]:
        notes.append(f"{stats['settled_finer']} candle(s) like that were settled on smaller candles, in the order "
                     f"the prices came.")
    stats["notes"] = notes
    out = {
        "strategy": {"key": getattr(strategy, "key", "mother_candle"),
                     "name": getattr(strategy, "name", "Mother candle breakout"), "params": dict(resolved)},
        "params": params.as_dict(),
        "period": {"start": dates[0].strftime("%Y-%m-%d"), "end": dates[-1].strftime("%Y-%m-%d"),
                   "bars": len(dates), "days": len(curve)},
        "trade_type": params.trade_type,
        "metrics": {**_metrics(curve, trades, params, total_charges, in_market_days), "reentries": 0,
                    "steps_booked": 0, "adds_made": 0, "adds_skipped": 0,
                    "exits": {"by_reason": reasons, "rules": rules.text(), "unit": "price", "stop_loss": 0, "target": 0,
                              "deepest_fall_pct": min((t["worst_pct"] for t in trades), default=None),
                              "highest_rise_pct": max((t["best_pct"] for t in trades), default=None),
                              "stop_unused": False, "target_unused": False}},
        "buy_hold": _curve_stats(hold, params),
        "trades": trades,
        "equity": _points(curve),
        "buy_hold_equity": _points(hold),
        "benchmark_equity": None, "benchmark": None,
        "mother": stats,
    }
    if benchmark is not None:
        bench = benchmark.reindex(curve.index).ffill().dropna()
        if len(bench) >= 2 and bench.index[0] <= curve.index[min(5, len(curve) - 1)]:
            scaled = params.capital * bench / bench.iloc[0]
            out["benchmark_equity"] = _points(scaled)
            out["benchmark"] = _curve_stats(scaled, params)
    return out


def finer_interval(interval: str) -> str | None:
    """The smaller candle that settles an ambiguous candle of ``interval`` (None for the smallest)."""
    return {"1d": "5m", "1h": "5m", "30m": "1m", "15m": "1m", "5m": "1m", "4m": "1m", "3m": "1m", "2m": "1m"}.get(interval)


def warmup_days(interval: str, resolved: dict) -> int:
    """Calendar days of candles to load before a backtest's start so the average range and the trend are ready."""
    rules = Rules.of(resolved)
    if interval == "1d":
        return TREND_DAILY_DAYS if rules.trend else int(rules.atr_period * 1.6 + 10)
    return 7         # the bigger trend of intraday candles is read on day candles loaded separately (``bigger``)
