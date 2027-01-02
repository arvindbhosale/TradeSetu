"""Strategy backtest on daily bars, with Indian delivery charges.

How a run trades, so its figures can be read for what they are:

- A signal formed on bar ``t``'s close is acted on at bar ``t+1``'s open.
- Trade type. **Intraday** (intraday candles only, MIS charges): entries only
  inside the trade window, and whatever is open is sold at the square-off time;
  nothing is carried overnight, a buy signal included: rules that latched a buy on an earlier day buy again
  only when today's candles meet the buy rules; other strategies wait for a new buy signal. **Positional** (any candle; day candles are always
  positional): no trade window and no square-off, the position is held across
  days until the strategy, the stoploss, the target or the holding limit closes
  it, with delivery (CNC) charges. A positional trade bought and sold the same
  day is charged at intraday rates, as the exchange treats it.
- A buy is taken only on a fresh buy signal: at the open after the candle where the signal starts, never into a
  signal that has stood for a while (an algo started mid-trend does the same). ``late_candles`` allows a buy up to
  that many candles after the signal candle, unless the price has already risen more than ``late_max_pct`` above
  that candle's close. On an intraday trade the candles before the trade window opens do not count, and a signal
  carried over from an earlier session counts only if the strategy's own buy rules hold again today. A re-entry
  after a stoploss is not a new signal and is not limited by this.
- An optional holding limit (``max_hold_days``) sells a positional trade at the
  open of the given trading day after the buy: 1 is the next session.
- Fills are at the open, worse by ``slippage_bps``; a stoploss or target fills
  at its level, or at the open when the day gaps through it. When a day's range
  covers both the stoploss and the target, the stoploss is taken.
- Exit rules (``risk.ExitRules``): stoploss and target in % or points, a
  trailing stoploss that moves in steps, stoploss to cost, and re-entry after a
  stoploss. The trailing stoploss follows highs up to the previous candle.
- A re-entry "when price comes back" fills at the earlier entry price when a
  candle's high reaches it (at the open if it opens above). On that candle the
  exits are checked on its close only: the order of its high and low is unknown.
- Book profit in steps (``steps``, ``scaleout.Steps``): part of the shares is sold at each profit level (filled at
  the level, or at the open when the day opens past it), the rest later. When one candle reaches several steps they
  are taken in price order, and a target above them after them; a stoploss in the same candle comes first. A
  stoploss moved by a step (to cost, or to the previous step) applies from the next candle. A trade is one row: its
  partial sales are listed under ``partials`` and added into its P&L.
- Add to winners (``adds``, ``scalein.Adds``): more shares are bought at each profit level above the first buy (filled
  at the level, or at the open when the day opens past it), when the cash covers them; one that cannot be paid for is
  skipped and counted. With adds the first buy uses only the part of the allocation that leaves room for every add at
  its level's price (``scalein.Adds.first_budget``), so the adds fit in the same money.
  Levels, the stoploss and the target are measured from the first buy; after an add the stoploss of the whole
  position moves (``scalein.stop_price``) from the next candle. Adds and steps in one candle are taken in price
  order; once a step has booked part of the position no more adds are made. Adds are listed under ``adds``.
- Long only, whole shares, one position.
- Prices are adjusted for splits and bonuses (Yahoo's for dividends too).
- Each trade records how far it fell and rose from its entry (``worst_pct``, ``best_pct``), and
  ``metrics.exits`` says whether the stoploss and target were ever within reach.

What it leaves out: liquidity and impact, circuit-limit days when an order
cannot fill, taxes on gains, and survivorship (a delisted stock has no
history to test). Results are an upper bound on what the strategy earned.
"""

from __future__ import annotations

import contextvars
import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

from . import montecarlo
from .charges import DEFAULT_SCHEDULE, ChargeSchedule, order_charges
from .risk import ExitRules
from .scalein import Adds, needs_stop, stop_price
from .scaleout import NONE as NO_STEPS, Steps
from .strategies import (
    MAX_LATE_CANDLES,
    MAX_LATE_PCT,
    STRATEGIES,
    check_overnight,
    late_entry_check,
    run_starts,
    signal_start,
)

TRADING_DAYS = 252


@dataclass
class BacktestParams:
    capital: float = 1_000_000.0
    allocation_pct: float = 100.0      # share of equity put into each position
    stop_loss_pct: float = 0.0         # 0 disables; used when ``exits`` is not given
    target_pct: float = 0.0            # 0 disables; used when ``exits`` is not given
    trailing_stop_pct: float = 0.0     # 0 disables; trails the highest high since entry (older setting)
    exits: ExitRules | None = None     # stoploss, target, trailing, stoploss to cost, re-entry
    slippage_bps: float = 5.0
    risk_free_rate_pct: float = 6.5
    exchange: str = "NSE"
    intraday: bool = False             # bars are intraday candles
    positional: bool = False           # hold across days (CNC); intraday candles only, day candles always are
    max_hold_days: int = 0             # positional: sell at the open this many trading days after the buy; 0 = no limit
    trade_start: str = "09:30"         # first entry of the day (intraday trades)
    trade_end: str = "15:00"           # no entries from here on (intraday trades)
    square_off: str = "15:00"          # open intraday positions are closed at this time
    late_candles: int = 0              # buy up to this many candles after the buy signal's candle; 0 = only right after it
    late_max_pct: float = 1.0          # ...but not once the price is more than this % above that candle's close
    steps: Steps | None = None         # book profit in steps: part of the shares sold at each profit level
    adds: Adds | None = None           # add to winners: more shares bought at each profit level

    @property
    def holds_overnight(self) -> bool:
        return self.positional or not self.intraday

    @property
    def trade_type(self) -> str:
        return "positional" if self.holds_overnight else "intraday"

    def rules(self) -> ExitRules:
        if self.exits is not None:
            return self.exits
        return ExitRules(unit="pct", stop_loss=self.stop_loss_pct, target=self.target_pct)

    def as_dict(self) -> dict:
        out = {k: v for k, v in self.__dict__.items() if k not in ("exits", "steps", "adds")}
        out["exits"] = self.rules().as_dict()
        out["steps"] = (self.steps or NO_STEPS).as_dict() if self.steps and self.steps.active else None
        out["adds"] = self.adds.as_dict() if self.adds and self.adds.active else None
        out["trade_type"] = self.trade_type
        return out

    def validate(self) -> None:
        self.rules().validate("Stock")
        if self.adds is not None:
            needs_stop(self.adds, bool(self.rules().stop_loss))
        if not self.capital > 0 or not math.isfinite(self.capital):
            raise ValueError("Capital must be a positive amount")
        if not 0 < self.allocation_pct <= 100:
            raise ValueError("Allocation must be between 0 and 100%")
        for label, value, top in (("Stoploss", self.stop_loss_pct, 90), ("Target", self.target_pct, 1000),
                                  ("Trailing stop", self.trailing_stop_pct, 90),
                                  ("Slippage", self.slippage_bps, 500),
                                  ("Risk-free rate", self.risk_free_rate_pct, 50)):
            if not 0 <= value <= top or not math.isfinite(value):
                raise ValueError(f"{label} must be between 0 and {top}")
        if self.exchange not in ("NSE", "BSE"):
            raise ValueError("Exchange must be NSE or BSE")
        if isinstance(self.max_hold_days, bool) or not isinstance(self.max_hold_days, int) \
                or not 0 <= self.max_hold_days <= 2000:
            raise ValueError("Sell after (days held) must be a whole number of days from 0 (no limit) to 2000")
        if isinstance(self.late_candles, bool) or not isinstance(self.late_candles, int) \
                or not 0 <= self.late_candles <= MAX_LATE_CANDLES:
            raise ValueError(f"Buy late must be a whole number of candles from 0 to {MAX_LATE_CANDLES}")
        if not 0 < self.late_max_pct <= MAX_LATE_PCT or not math.isfinite(self.late_max_pct):
            raise ValueError(f"The late-buy price limit must be above 0 and at most {MAX_LATE_PCT:g}%")
        if self.max_hold_days and not self.holds_overnight:
            raise ValueError("A holding limit in days needs a positional trade: intraday trades close the same day")
        if self.holds_overnight:
            return                     # no trade window: the times are not used
        start, end, close = (_clock(t) for t in (self.trade_start, self.trade_end, self.square_off))
        if not start < end <= close:
            raise ValueError("Trade window must start before it ends, and end by the square-off time")


def _clock(text: str):
    try:
        return pd.Timestamp(f"2000-01-01 {text}").time()
    except (ValueError, TypeError):
        raise ValueError(f"{text!r} is not a time as HH:MM") from None


def _max_quantity(budget: float, price: float, exchange: str, schedule: ChargeSchedule,
                  product: str = "CNC") -> int:
    """The most whole shares ``budget`` buys at ``price`` with charges paid."""
    qty = int(budget // price)
    while qty > 0:
        cost = qty * price + order_charges("BUY", qty, price, product, exchange, schedule).total
        if cost <= budget:
            break
        qty -= 1
    return qty


def run_strategy(bars: pd.DataFrame, strategy, strategy_params: dict | None = None,
                 params: BacktestParams | None = None, benchmark: pd.Series | None = None,
                 schedule: ChargeSchedule = DEFAULT_SCHEDULE, finer: pd.DataFrame | None = None,
                 trade_from=None, bigger: pd.DataFrame | None = None) -> dict:
    """Backtest one strategy on ``bars`` (Open/High/Low/Close, time index).

    ``strategy`` is a Strategy or the key of a built-in one. A strategy with its own engine (one that trades at its
    own price levels, such as the mother candle breakout) runs there; ``finer`` (smaller candles that settle
    ambiguous candles), ``trade_from`` (candles before it only warm up) and ``bigger`` (day candles for the bigger
    trend) are for such engines.
    """
    params = params or BacktestParams()
    params.validate()
    if isinstance(strategy, str):
        if strategy not in STRATEGIES:
            raise ValueError(f"unknown strategy: {strategy}")
        strategy = STRATEGIES[strategy]
    resolved = strategy.resolve(strategy_params)
    if len(bars) < 30:
        raise ValueError(f"only {len(bars)} candles in the range; a backtest needs at least 30")
    if strategy.intraday_only and not params.intraday:
        raise ValueError(f"{strategy.name} needs intraday candles. Choose a minute-based or 1-hour interval.")
    check_overnight(strategy, resolved, params.holds_overnight, long_only=True)
    if getattr(strategy, "engine", None) is not None:
        return strategy.engine(bars, resolved, params, benchmark, schedule, finer=finer, trade_from=trade_from,
                               strategy=strategy, bigger=bigger)
    same_day_only = not params.holds_overnight           # intraday trade type: MIS, window, square-off
    product = "MIS" if same_day_only else "CNC"
    stamp = "%Y-%m-%d %H:%M" if params.intraday else "%Y-%m-%d"
    times = bars.index.time if params.intraday else None
    days = bars.index.normalize() if params.intraday else None
    # The trading session each bar falls in, counted from 0: what the holding limit counts.
    sessions = (np.cumsum(np.r_[True, days[1:] != days[:-1]]) - 1) if params.intraday else np.arange(len(bars))
    max_hold = params.max_hold_days if params.holds_overnight else 0
    if same_day_only:
        window_start, window_end, close_at = (_clock(t) for t in
                                              (params.trade_start, params.trade_end, params.square_off))

    target = strategy.positions(bars, resolved).to_numpy()
    # Buys only on a fresh signal. Intraday: a buy signal latched in an earlier session is not carried into today.
    # Rules with their own buy condition (custom rules) buy only on a candle of today where that condition holds
    # again, or after the position has gone flat and signalled anew; strategies without one wait for a new signal.
    signal = getattr(strategy, "entry_signal", None)
    fresh = signal(bars, resolved) if signal and same_day_only else None
    fresh_starts = None if fresh is None else run_starts(fresh.to_numpy(bool))
    target_starts = run_starts(target > 0)
    if same_day_only:
        # Per bar: the first bar of its session, and the candle before the first one inside today's trade window
        # (candles closed before the window opens do not make a signal late).
        firsts = np.r_[True, days[1:] != days[:-1]]
        session_first = np.maximum.accumulate(np.where(firsts, np.arange(len(bars)), 0))
        day_number = np.cumsum(firsts) - 1
        opened: dict[int, int] = {}
        for k, t in enumerate(times):
            if t >= window_start:
                opened.setdefault(int(day_number[k]), k)
        window_from = np.array([opened.get(int(d), len(bars)) for d in day_number])
    opens, highs, lows, closes = (bars[c].to_numpy(float) for c in ("Open", "High", "Low", "Close"))
    dates = list(bars.index)       # plain timestamps: reading a DatetimeIndex one by one took half the run
    slip = params.slippage_bps / 10_000
    rules = params.rules()
    trail_frac = params.trailing_stop_pct / 100
    peak = 0.0                # highest high since entry, as known before the current bar

    cash, qty = params.capital, 0
    entry_price = entry_cost = 0.0
    entry_index = -1
    blocked = False          # after a stoploss/target exit, wait for the signal to reset
    rearm = None             # a re-entry waiting: {"price": earlier entry, "left": re-entries still allowed}
    reentries_left = 0
    total_charges = 0.0
    trades: list[dict] = []
    equity = np.empty(len(bars))
    in_market = 0
    reentries = 0
    reentry_trade = False    # the open position is a re-entry after a stoploss
    worst = best = 0.0       # the open position's lowest low and highest high since entry
    steps = params.steps if params.steps is not None and params.steps.active else None
    plan: list[int] = []     # shares each profit step sells, from the shares bought
    done = 0                 # profit steps taken in the open position
    booked = 0.0             # profit and loss of its partial sales, after charges
    invested = 0.0           # what the open position cost, all its shares
    bought = 0               # shares bought
    partials: list[dict] = []
    steps_booked = 0
    adds = params.adds if params.adds is not None and params.adds.active else None
    first_qty = 0            # shares of the first buy: what the adds are a % of
    average = 0.0            # average buy price of the shares held, before charges
    adds_done = 0            # add levels passed in the open position (made or skipped)
    add_stop = None          # the whole position's stoploss after an add
    risk0 = 0.0              # the loss the first buy's stoploss planned, in rupees
    added: list[dict] = []
    adds_made = adds_skipped = 0

    def sell(i: int, price: float, n: int) -> float:
        """Sell ``n`` of the shares held; returns their profit after charges."""
        nonlocal cash, qty, total_charges, entry_cost, invested
        if product == "CNC" and sessions[i] == sessions[entry_index]:
            # Bought and sold in one session: the exchange nets it as an intraday trade, so both legs pay
            # intraday rates (no delivery STT or DP charge). The buy was charged as delivery: refund the difference.
            paid = order_charges("BUY", n, average, "CNC", params.exchange, schedule).total
            due = order_charges("BUY", n, average, "MIS", params.exchange, schedule).total
            cash += paid - due
            total_charges -= paid - due
            entry_cost -= paid - due
            invested -= paid - due
            fees = order_charges("SELL", n, price, "MIS", params.exchange, schedule).total
        else:
            fees = order_charges("SELL", n, price, product, params.exchange, schedule).total
        proceeds = n * price - fees
        part = entry_cost * n / qty
        cash += proceeds
        total_charges += fees
        entry_cost -= part
        qty -= n
        return proceeds - part

    def close_trade(i: int, price: float, reason: str) -> None:
        pnl = sell(i, price, qty) + booked
        trade = {
            "entry_date": dates[entry_index].strftime(stamp),
            "exit_date": dates[i].strftime(stamp),
            "quantity": bought, "entry_price": round(entry_price, 2), "exit_price": round(price, 2),
            "pnl": round(float(pnl), 2), "return_pct": round(float(pnl / invested * 100), 2),
            "days": int((dates[i] - dates[entry_index]).days), "exit": reason, "open": False,
            "reentry": reentry_trade, **_excursion(entry_price, min(worst, price), max(best, price)),
        }
        if partials:
            trade["partials"] = list(partials)
        if added:
            trade["adds"], trade["average_price"] = list(added), round(average, 2)
        trades.append(trade)

    def book_step(i: int, price: float, n: int) -> None:
        nonlocal booked, steps_booked
        pnl = sell(i, price, n)
        booked += pnl
        steps_booked += 1
        partials.append({"date": dates[i].strftime(stamp), "quantity": n, "price": round(price, 2),
                         "pnl": round(float(pnl), 2), "why": f"profit step {done}"})

    def add_more(i: int, price: float) -> None:
        """Add ``adds_done``: buy that % of the first buy's shares at ``price`` when the cash covers it."""
        nonlocal cash, qty, entry_cost, total_charges, invested, bought, average, adds_done, add_stop, plan
        nonlocal adds_made, adds_skipped
        n = adds.shares(first_qty, adds_done)
        adds_done += 1
        fees = order_charges("BUY", n, price, product, params.exchange, schedule).total if n > 0 else 0.0
        if n <= 0 or n * price + fees > cash:
            adds_skipped += 1
            added.append({"date": dates[i].strftime(stamp), "quantity": 0, "price": round(price, 2),
                          "why": f"add {adds_done} skipped: " + ("less than one share" if n <= 0 else "cash short")})
            return
        cash -= n * price + fees
        total_charges += fees
        entry_cost += n * price + fees
        invested += n * price + fees
        average = (average * qty + price * n) / (qty + n)
        qty += n
        bought += n
        adds_made += 1
        moved = stop_price(1, average, qty, risk0, adds.stop_after)
        add_stop = moved if add_stop is None else max(add_stop, moved)
        if steps:
            plan = steps.shares(bought)              # no step is booked yet: the steps share out every share
        added.append({"date": dates[i].strftime(stamp), "quantity": n, "price": round(price, 2),
                      "why": f"add {adds_done}", "stop": round(add_stop, 2)})

    def buy(i: int, price: float, again: bool = False) -> bool:
        nonlocal cash, qty, entry_price, entry_cost, entry_index, total_charges, peak, reentry_trade, worst, best
        nonlocal plan, done, booked, invested, bought, partials
        nonlocal first_qty, average, adds_done, add_stop, risk0, added
        budget = min(cash, cash * params.allocation_pct / 100)
        shares = _max_quantity(adds.first_budget(budget, price) if adds else budget, price,
                               params.exchange, schedule, product)
        if shares <= 0:
            return False
        fees = order_charges("BUY", shares, price, product, params.exchange, schedule).total
        entry_cost = shares * price + fees
        cash -= entry_cost
        total_charges += fees
        qty, entry_price, entry_index = shares, price, i
        peak = worst = best = price
        reentry_trade = again
        bought, invested, booked, done, partials = shares, entry_cost, 0.0, 0, []
        plan = steps.shares(shares) if steps else []
        first_qty, average, adds_done, add_stop, added = shares, price, 0, None, []
        if adds:
            stop = exit_levels()[0]
            risk0 = shares * (price - stop) if stop is not None and stop < price else 0.0
        return True

    def exit_levels():
        stop, kind, goal = rules.levels(entry_price, peak, 1)
        if trail_frac:
            # The older trailing stop: a set % below the highest high so far.
            trail = peak * (1 - trail_frac)
            if stop is None or trail > stop:
                stop, kind = trail, "trailing stoploss"
        moved = steps.lock(done) if steps else None
        if moved is not None:
            locked = average if not moved else entry_price + steps.distance(entry_price, moved)
            if stop is None or locked > stop:
                stop, kind = locked, steps.lock_name(done)
        if add_stop is not None and (stop is None or add_stop > stop):
            stop, kind = add_stop, "stoploss moved after adding"
        return stop, kind, goal

    for i in range(len(bars)):
        want = target[i - 1] if i > 0 else 0
        if want == 0:
            blocked, rearm = False, None
        held_before = qty > 0
        may_enter = True
        if same_day_only:
            new_day = i == 0 or sessions[i] != sessions[i - 1]
            if new_day:
                blocked, rearm = False, None
                if held_before:                      # never carried overnight: sold at the last close
                    close_trade(i - 1, closes[i - 1] * (1 - slip), "square-off")
                    equity[i - 1] = cash
                    held_before = False
            if held_before and times[i] >= close_at:
                close_trade(i, opens[i] * (1 - slip), "square-off")
                held_before = False
            may_enter = window_start <= times[i] < window_end
        # A new buy only on a fresh signal (see the module notes); re-entries after a stoploss are not limited by it.
        fresh_buy = False
        if want == 1 and i > 0:
            start = (signal_start(target_starts, i - 1, fresh_starts, int(session_first[i])) if same_day_only
                     else signal_start(target_starts, i - 1))
            counted = min(max(start, int(window_from[i]) - 1), i - 1) if start >= 0 and same_day_only else start
            fresh_buy = start >= 0 and late_entry_check(i - 1 - counted, params.late_candles, params.late_max_pct,
                                                        closes[start], opens[i]) is None

        # 0. The holding limit: sold at this session's first open once the trade has been held long enough.
        if held_before and max_hold and sessions[i] - sessions[entry_index] >= max_hold:
            close_trade(i, opens[i] * (1 - slip), f"held {max_hold} day{'s' if max_hold > 1 else ''}")
            held_before, blocked, rearm = False, True, None

        # 1. Act on the last bar's signal at this bar's open, or re-enter after a stoploss.
        close_only = False
        if held_before and want == 0:
            close_trade(i, opens[i] * (1 - slip), "signal")
        elif not held_before and qty == 0 and want == 1 and may_enter and rearm is not None:
            level = rearm["price"]
            fill = None
            if rules.reentry_mode == "at_once" or opens[i] >= level:
                fill = opens[i]
            elif highs[i] >= level:
                fill, close_only = level, True
            if fill is not None and buy(i, fill * (1 + slip), again=True):
                reentries_left, rearm = rearm["left"] - 1, None
                reentries += 1
        elif (not held_before and qty == 0 and want == 1 and not blocked and may_enter and fresh_buy
              and buy(i, opens[i] * (1 + slip))):
            reentries_left = rules.reentry

        # 2. Stoploss, profit steps and target on a position held through today.
        if qty > 0 and (rules.active or trail_frac or steps or adds):
            stop, kind, goal = exit_levels()
            gapped = held_before      # an entry made at this open cannot gap past its own levels
            low, high = (closes[i], closes[i]) if close_only else (lows[i], highs[i])
            if adds and adds.down:
                # Average down: the adds on the way down, before the stoploss. Each add moves the stoploss closer
                # (the loss of the larger position stays within the first plan); an add at or past it never comes.
                while (not done and adds_done < len(adds.levels) and may_enter
                       and not (gapped and stop is not None and opens[i] <= stop)):
                    add_at = adds.level(entry_price, adds_done)
                    if low > add_at or (stop is not None and add_at <= stop):
                        break
                    add_more(i, (min(add_at, opens[i]) if gapped else add_at) * (1 + slip))
                    stop, kind, goal = exit_levels()
            if stop is not None and low <= stop:
                fill = min(stop, opens[i]) if gapped else stop
                close_trade(i, fill * (1 - slip), kind)
                blocked = True
                if kind == "stoploss" and reentries_left > 0:
                    rearm = {"price": entry_price / (1 + slip), "left": reentries_left}
            else:
                while qty > 0:
                    step_at = (entry_price + steps.distance(entry_price, steps.levels[done])
                               if steps and done < len(plan) else math.inf)
                    add_at = (adds.level(entry_price, adds_done)
                              if adds and not adds.down and not done and adds_done < len(adds.levels) and may_enter
                              else math.inf)
                    level = min(step_at, add_at)
                    if high < level or (goal is not None and level >= goal):
                        break                              # not reached, or the target comes first
                    if add_at < step_at:
                        add_more(i, (max(level, opens[i]) if gapped else level) * (1 + slip))
                        continue
                    fill = (max(level, opens[i]) if gapped else level) * (1 - slip)
                    n, done = plan[done], done + 1
                    if n >= qty:
                        close_trade(i, fill, f"profit step {done}")
                        blocked = True
                    elif n > 0:
                        book_step(i, fill, n)
                if qty > 0 and goal is not None and high >= goal:
                    fill = max(goal, opens[i]) if gapped else goal
                    close_trade(i, fill * (1 - slip), "target")
                    blocked = True

        if qty > 0:
            peak = max(peak, highs[i])
            worst, best = min(worst, closes[i] if close_only else lows[i]), max(best, highs[i])
            in_market += 1
        equity[i] = cash + qty * closes[i]

    if qty > 0:     # still holding: marked at the last close, exit charges not yet paid
        value = qty * closes[-1]
        pnl = value - entry_cost + booked
        trade = {
            "entry_date": dates[entry_index].strftime(stamp), "exit_date": None,
            "quantity": bought, "entry_price": round(entry_price, 2), "exit_price": round(closes[-1], 2),
            "pnl": round(pnl, 2), "return_pct": round(pnl / invested * 100, 2),
            "days": int((dates[-1] - dates[entry_index]).days), "exit": "open", "open": True,
            "reentry": reentry_trade, **_excursion(entry_price, worst, best),
        }
        if partials:
            trade["partials"] = list(partials)
        if added:
            trade["adds"], trade["average_price"] = list(added), round(average, 2)
        trades.append(trade)

    curve = pd.Series(equity, index=bars.index)
    hold = params.capital * bars["Close"] / bars["Close"].iloc[0]
    if params.intraday:        # statistics and the chart are read day by day
        curve, hold = curve.groupby(days).last(), hold.groupby(days).last()
        in_market = int(round(in_market / len(bars) * len(curve)))
    dates = curve.index
    out = {
        "strategy": {"key": strategy.key, "name": strategy.name, "params": resolved},
        "params": params.as_dict(),
        "period": {"start": dates[0].strftime("%Y-%m-%d"), "end": dates[-1].strftime("%Y-%m-%d"),
                   "bars": len(bars), "days": len(curve)},
        "trade_type": params.trade_type,
        "metrics": {**_metrics(curve, trades, params, total_charges, in_market), "reentries": reentries,
                    "steps_booked": steps_booked, "adds_made": adds_made, "adds_skipped": adds_skipped,
                    "exits": exit_summary(trades, rules)},
        "buy_hold": _curve_stats(hold, params),
        "trades": trades,
        "equity": _points(curve),
        "buy_hold_equity": _points(hold),
        "benchmark_equity": None, "benchmark": None,
    }
    if benchmark is not None:
        bench = benchmark.reindex(dates).ffill().dropna()
        if len(bench) >= 2 and bench.index[0] <= dates[min(5, len(dates) - 1)]:
            scaled = params.capital * bench / bench.iloc[0]
            out["benchmark_equity"] = _points(scaled)
            out["benchmark"] = _curve_stats(scaled, params)
    return out


def _excursion(entry: float, worst: float, best: float) -> dict:
    """How far a trade went against and for its entry while open, in % of the entry price."""
    return {"worst_pct": round((worst / entry - 1) * 100, 2), "best_pct": round((best / entry - 1) * 100, 2)}


def exit_summary(trades: list[dict], rules: ExitRules) -> dict:
    """Closed trades by exit reason, and whether the stoploss and target could ever have been reached: the
    deepest fall and highest rise any trade saw from its entry. A 15% stoploss on trades that never fell more
    than 3% changes nothing, and the page says so."""
    reasons: dict[str, int] = {}
    for t in trades:
        reasons[t["exit"]] = reasons.get(t["exit"], 0) + 1
    out = {"by_reason": reasons, "rules": rules.text(), "unit": rules.unit,
           "stop_loss": rules.stop_loss, "target": rules.target,
           "deepest_fall_pct": min((t["worst_pct"] for t in trades), default=None),
           "highest_rise_pct": max((t["best_pct"] for t in trades), default=None)}
    stops = sum(n for k, n in reasons.items() if "stoploss" in k)
    out["stop_unused"] = bool(rules.stop_loss) and stops == 0
    out["target_unused"] = bool(rules.target) and reasons.get("target", 0) == 0
    return out


def _points(series: pd.Series) -> list:
    return [[d.strftime("%Y-%m-%d"), round(float(v), 2)] for d, v in series.items()]


MIN_FALL_PCT = 0.5       # a worst fall this small divides to a Calmar that means nothing


def calmar_ratio(cagr_pct: float | None, max_drawdown_pct: float | None) -> float | None:
    """Yearly return ÷ worst fall from a peak; None when the fall is too small to divide by."""
    fall = abs(max_drawdown_pct or 0)
    return (cagr_pct or 0) / fall if fall > MIN_FALL_PCT else None


def _curve_stats(curve: pd.Series, params: BacktestParams, year: int = TRADING_DAYS) -> dict:
    """``year``: how many of the curve's days make a year (crypto trades on all 365)."""
    start, end = float(curve.iloc[0]), float(curve.iloc[-1])
    base = params.capital if curve.iloc[0] == params.capital else start
    years = max((curve.index[-1] - curve.index[0]).days, 1) / 365.25
    total = end / base - 1
    cagr = (end / base) ** (1 / years) - 1 if end > 0 else -1.0
    returns = curve.pct_change().dropna()
    rf_daily = params.risk_free_rate_pct / 100 / year
    excess = returns - rf_daily
    sd = returns.std(ddof=1)
    broke = float(curve.min()) <= 0         # nothing left: a daily % change means nothing from there on
    sharpe = float(excess.mean() / sd * math.sqrt(year)) if sd and sd > 0 and not broke else None
    downside = math.sqrt(float((np.minimum(excess, 0) ** 2).mean())) if len(excess) else 0.0
    sortino = float(excess.mean() / downside * math.sqrt(year)) if downside > 0 and not broke else None
    peak = curve.cummax()
    drawdown = curve / peak - 1
    trough = drawdown.idxmin()
    calmar = calmar_ratio(cagr * 100, float(drawdown.min()) * 100)
    return {
        "final_value": round(end, 2), "total_return_pct": round(total * 100, 2),
        "cagr_pct": round(cagr * 100, 2),
        "volatility_pct": round(float(sd) * math.sqrt(year) * 100, 2) if sd == sd else None,
        "sharpe": None if sharpe is None else round(sharpe, 2),
        "sortino": None if sortino is None else round(sortino, 2),
        "calmar": None if calmar is None else round(calmar, 2),
        "max_drawdown_pct": round(float(drawdown.min()) * 100, 2),
        "max_drawdown_date": trough.strftime("%Y-%m-%d"),
    }


def _metrics(curve, trades, params, total_charges, in_market) -> dict:
    stats = _curve_stats(curve, params)
    closed = [t for t in trades if not t["open"]]
    wins = [t["pnl"] for t in closed if t["pnl"] > 0]
    losses = [t["pnl"] for t in closed if t["pnl"] <= 0]
    gross_loss = -sum(losses)
    stats = {k: (float(v) if isinstance(v, (np.floating, float)) else v) for k, v in stats.items()}
    stats.update({
        "trades": len(closed), "open_trades": len(trades) - len(closed),
        "win_rate_pct": round(len(wins) / len(closed) * 100, 1) if closed else None,
        "profit_factor": round(float(sum(wins) / gross_loss), 2) if gross_loss > 0 else None,
        "avg_win": round(float(sum(wins) / len(wins)), 2) if wins else None,
        "avg_loss": round(float(sum(losses) / len(losses)), 2) if losses else None,
        "avg_days_held": round(sum(t["days"] for t in closed) / len(closed), 1) if closed else None,
        "exposure_pct": round(in_market / len(curve) * 100, 1),
        "total_charges": round(float(total_charges), 2),
    })
    years = max((curve.index[-1] - curve.index[0]).days, 1) / 365.25
    if SKIP_CHECKS.get():
        return stats
    stats["checks"] = checks([float(t["pnl"]) for t in closed], params.capital, float(curve.iloc[-1]), years,
                             params.risk_free_rate_pct)
    return stats


MIN_TRADES = 30          # fewer closed trades than this and the result says little about the strategy
MIN_YEARS = 0.95         # a shorter test (a year less its last few days) is stretched to a year by CAGR and Calmar
MONTE_CARLO_RUNS = 1000
SKIP_CHECKS = contextvars.ContextVar("skip_checks", default=False)    # a search over thousands of runs leaves them out


def checks(pnls: list[float], capital: float, final: float, years: float, safe_rate_pct: float,
           runs: int = MONTE_CARLO_RUNS, seed: int = 7) -> dict:
    """How far to trust a backtest: enough trades, better than a safe deposit, and what other orders of the
    same trades would have done (Monte Carlo, see ``montecarlo.simulate``: the trades drawn again at random ``runs``
    times, one by one and in runs of consecutive trades)."""
    safe_final = capital * (1 + safe_rate_pct / 100) ** years
    out = {"trades": len(pnls), "min_trades": MIN_TRADES, "few_trades": len(pnls) < MIN_TRADES,
           "months": round(years * 12, 1), "short_period": years < MIN_YEARS,
           "safe_rate_pct": safe_rate_pct, "safe_final": round(safe_final, 2), "beats_safe": final > safe_final}
    mc = montecarlo.simulate(pnls, capital, safe_final, runs=runs, seed=seed)
    if mc:
        out["monte_carlo"] = mc
    return out
    rng = np.random.default_rng(seed)
    draws = rng.choice(np.asarray(pnls, dtype=float), size=(runs, len(pnls)), replace=True)
    equity = capital + np.cumsum(draws, axis=1)
    peaks = np.maximum.accumulate(np.concatenate([np.full((runs, 1), capital), equity], axis=1), axis=1)[:, 1:]
    worst = ((equity - peaks) / peaks).min(axis=1) * 100
    finals = equity[:, -1]
    pct = lambda values, q: round(float(np.percentile(values, q)), 2)  # noqa: E731
    out["monte_carlo"] = {
        "runs": runs,
        "drawdown_pct": {"median": pct(worst, 50), "bad": pct(worst, 5)},       # 5th percentile: 1 run in 20 worse
        "final": {"low": pct(finals, 5), "median": pct(finals, 50), "high": pct(finals, 95)},
        "loss_chance_pct": round(float((finals < capital).mean() * 100), 1),
        "below_safe_pct": round(float((finals < safe_final).mean() * 100), 1),
    }
    return out
