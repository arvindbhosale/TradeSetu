"""Rule-based strategies: each maps daily bars to a target position per day.

A strategy returns a Series of 1 (long) or 0 (flat), where the value on day
``t`` uses bars up to and including ``t``. The engine acts on it at the next
day's open, so no strategy can trade on a bar it has not seen close.
Long-only: delivery (CNC) holdings cannot be shorted overnight.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import indicators as ind


@dataclass(frozen=True)
class Param:
    name: str
    label: str
    default: float
    minimum: float
    maximum: float
    integer: bool = True
    choices: tuple = ()                 # ((value, "plain words"), ...): a pick list instead of a number
    advanced: bool = False              # shown under Advanced


FUTURES_ONLY = ("holds an index future overnight with its own stoploss and target, so it runs only in the index futures "
                "backtest and in index futures algos.")


@dataclass(frozen=True)
class Strategy:
    key: str
    name: str
    description: str
    params: tuple[Param, ...]
    fn: object
    intraday_only: bool = False
    source: str = ""
    style: str = ""                     # group in the picker: Legend, Trend, Breakout, Mean reversion, Swing, Scalping
    markets: tuple = ()                 # where it tends to work: bull, bear (when shorted in futures), sideways
    legend: str = ""                    # the trader whose rules it follows
    note: str = ""                      # how it behaves in each kind of market
    history_days: int = 0               # calendar days of intraday history a live algo must load (weekly pivots: 14)
    entries: object = None              # the raw buy condition (bars, **params) -> bool Series, for latched rules
    engine: object = None               # its own backtest (bars, resolved, params, benchmark, schedule, **kw) -> result:
                                        # a strategy that trades at its own price levels, not on a position per candle
    shorts: object = None               # (bars) -> 1/0 Series: the Sell-short side of a rule strategy, when it has one
    short_entries: object = None        # (bars) -> bool Series: its raw sell-short condition
    warmup_bars: int = 0                # rule strategies: candles of their own size a live algo must load
    warmup_minutes: int = 0             # ...and minutes of candles, for rules on bigger intraday timeframes
    spec: object = field(default=None, compare=False)    # rule strategies: the saved rules (desk/custom.py)
    overnight: bool = False             # holds from one session to the next by design: positional trades only
    shorts_take_params: bool = False    # ``shorts`` takes the strategy's parameters too
    levels: object = None               # (bars, **params) -> DataFrame: a futures strategy that holds overnight with a
                                        # stoploss and target price fixed at its signal candle (desk/emaswing.py). Only
                                        # the index futures backtest and futures algos run it

    def entry_signal(self, bars: pd.DataFrame, params: dict | None = None) -> pd.Series | None:
        """Where the buy condition itself holds, or None when the strategy has no separate one (its position is
        the condition). An intraday trade uses it to re-check a buy signal carried over from an earlier session."""
        if self.entries is None:
            return None
        out = self.entries(bars, **self.resolve(params))
        return out.reindex(bars.index).fillna(False).astype(bool)

    def resolve(self, given: dict | None) -> dict:
        """Parameter values, validated; raises ValueError naming the bad one."""
        given, out = dict(given or {}), {}
        for p in self.params:
            raw = given.pop(p.name, p.default)
            try:
                value = float(raw)
            except (TypeError, ValueError):
                raise ValueError(f"{p.label} must be a number") from None
            if not np.isfinite(value) or not p.minimum <= value <= p.maximum:
                raise ValueError(f"{p.label} must be between {p.minimum:g} and {p.maximum:g}")
            if p.choices and value not in [c[0] for c in p.choices]:
                raise ValueError(f"{p.label} must be one of: " + ", ".join(f"{c[0]:g} ({c[1]})" for c in p.choices))
            out[p.name] = int(round(value)) if p.integer else value
        if given:
            raise ValueError(f"unknown parameter(s) for {self.name}: {', '.join(sorted(given))}")
        return out

    def positions(self, bars: pd.DataFrame, params: dict | None = None) -> pd.Series:
        if self.levels is not None:
            raise ValueError(f"{self.name} {FUTURES_ONLY}")
        if self.engine is not None:
            raise ValueError(f"{self.name} buys and sells at its own price levels inside the candle, so it runs in "
                             f"the stock backtest and in stock algos only")
        resolved = self.resolve(params)
        target = self.fn(bars, **resolved)
        return target.reindex(bars.index).fillna(0).astype(int).clip(0, 1)

    def short_positions(self, bars: pd.DataFrame, params: dict | None = None) -> pd.Series:
        """1 while the Sell-short side holds (rule strategies with one), else all 0."""
        if self.shorts is None or self.engine is not None:
            return pd.Series(0, index=bars.index)
        if self.shorts_take_params:
            return self.shorts(bars, **self.resolve(params)).reindex(bars.index).fillna(0).astype(int).clip(0, 1)
        return self.shorts(bars).reindex(bars.index).fillna(0).astype(int).clip(0, 1)

    def direction(self, bars: pd.DataFrame, params: dict | None = None) -> pd.Series:
        """+1 long, -1 short, 0 flat: the Buy side minus the Sell-short side (both at once: flat)."""
        return self.positions(bars, params) - self.short_positions(bars, params)

    def signal(self, bars: pd.DataFrame, params: dict | None = None) -> pd.Series:
        """What the futures, option, F&O and crypto engines follow. A strategy without Sell-short rules: 1 while it
        is long, else 0 (those engines may short while it is flat). One with them: +1 / -1 / 0 from its own rules,
        marked ``attrs["two_sided"]`` so the engines short only when the Sell-short rules say so."""
        if self.shorts is None or self.engine is not None:
            return self.positions(bars, params)
        out = self.direction(bars, params)
        out.attrs["two_sided"] = True
        return out

    def short_signal(self, bars: pd.DataFrame) -> pd.Series | None:
        if self.short_entries is None:
            return None
        return self.short_entries(bars).reindex(bars.index).fillna(False).astype(bool)

    def live_bars(self, interval_minutes: int) -> int:
        """Candles of ``interval_minutes`` a live algo should load so the rules on bigger timeframes settle."""
        return max(self.warmup_bars, -(-self.warmup_minutes // max(1, interval_minutes)))

    def describe(self) -> dict:
        return {"key": self.key, "name": self.name, "description": self.description,
                "params": [{**p.__dict__, "choices": [list(c) for c in p.choices]} for p in self.params],
                "intraday_only": self.intraday_only, "own_levels": self.engine is not None,
                "futures_only": self.levels is not None,
                "shorts": self.shorts is not None, "overnight": self.overnight,
                "source": self.source, "custom": self.key.startswith("custom:"), "style": self.style or "Other",
                "markets": list(self.markets), "legend": self.legend, "note": self.note}


# -- fresh buy signals -----------------------------------------------------------
# A buy is taken only on the candle where the buy signal starts (or a few candles after it, when the user allows a
# late entry), never into a signal that has stood for days. The backtest and the live algos both use these, so an algo
# started mid-trend waits for the next new signal exactly as the backtest would.

MAX_LATE_CANDLES = 20
MAX_LATE_PCT = 20.0


def run_starts(flags) -> np.ndarray:
    """For each bar, the index of the bar where the run of True ending there began; -1 where it is False."""
    a = np.asarray(flags, dtype=bool)
    if not len(a):
        return np.zeros(0, dtype=int)
    idx = np.arange(len(a))
    begins = np.where(a & ~np.r_[False, a[:-1]], idx, -1)
    return np.where(a, np.maximum.accumulate(begins), -1)


def signal_start(target_starts: np.ndarray, j: int, fresh_starts: np.ndarray | None = None,
                 session_first: int | None = None) -> int:
    """The bar where the buy signal standing on bar ``j`` began, or -1 when there is none to take.

    ``session_first`` (intraday trades only) is the first bar of the session the order goes into. A signal that
    began in an earlier session was squared off at its close and is not bought again, unless the strategy has its
    own buy condition (``fresh_starts``) and that holds on today's candles: then the signal starts where it began
    holding today."""
    if j < 0 or target_starts[j] < 0:
        return -1
    start = int(target_starts[j])
    if session_first is None or start >= session_first:
        return start
    if j < session_first or fresh_starts is None or fresh_starts[j] < 0:
        return -1
    return max(int(fresh_starts[j]), session_first)


def late_entry_check(age: int, late_candles: int, late_max_pct: float, signal_close: float,
                     price: float | None) -> str | None:
    """None when a buy may be taken ``age`` candles after the candle where its signal began (0: right after it),
    else why not: "old" (more candles have passed than allowed) or "ran" (the price has run too far past the
    signal candle's close for a late buy). A negative age means there is no signal: "none"."""
    if age < 0:
        return "none"
    if age > late_candles:
        return "old"
    if age > 0 and price and signal_close > 0 and price > signal_close * (1 + late_max_pct / 100):
        return "ran"
    return None


def _rsi(close: pd.Series, period: int) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False, min_periods=period).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi = 100 - 100 / (1 + rs)
    return rsi.where(loss != 0, 100.0).where(gain.notna())


def _atr(bars: pd.DataFrame, period: int) -> pd.Series:
    prev = bars["Close"].shift(1)
    tr = pd.concat([bars["High"] - bars["Low"], (bars["High"] - prev).abs(),
                    (bars["Low"] - prev).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1 / period, adjust=False, min_periods=period).mean()


def _latch(enter: pd.Series, leave: pd.Series) -> pd.Series:
    """Hold from an entry signal until an exit signal; exit wins a tie."""
    state, out = 0, np.zeros(len(enter), dtype=int)
    for i, (e, x) in enumerate(zip(enter.to_numpy(bool), leave.to_numpy(bool), strict=True)):
        if x:
            state = 0
        elif e:
            state = 1
        out[i] = state
    return pd.Series(out, index=enter.index)


def buy_hold(bars):
    return pd.Series(1, index=bars.index)


def sma_cross(bars, fast, slow):
    if fast >= slow:
        raise ValueError("Fast SMA must be shorter than slow SMA")
    close = bars["Close"]
    f, s = close.rolling(fast).mean(), close.rolling(slow).mean()
    return (f > s).where(s.notna(), False).astype(int)


def ema_cross(bars, fast, slow):
    if fast >= slow:
        raise ValueError("Fast EMA must be shorter than slow EMA")
    close = bars["Close"]
    f = close.ewm(span=fast, adjust=False, min_periods=fast).mean()
    s = close.ewm(span=slow, adjust=False, min_periods=slow).mean()
    return (f > s).where(s.notna(), False).astype(int)


def rsi_reversion(bars, period, buy_below, sell_above):
    if buy_below >= sell_above:
        raise ValueError("RSI buy level must be below the sell level")
    rsi = _rsi(bars["Close"], period)
    return _latch((rsi < buy_below).fillna(False), (rsi > sell_above).fillna(False))


def macd(bars, fast, slow, signal):
    if fast >= slow:
        raise ValueError("MACD fast period must be shorter than slow")
    close = bars["Close"]
    line = (close.ewm(span=fast, adjust=False, min_periods=fast).mean()
            - close.ewm(span=slow, adjust=False, min_periods=slow).mean())
    sig = line.ewm(span=signal, adjust=False, min_periods=signal).mean()
    return (line > sig).where(sig.notna(), False).astype(int)


def donchian(bars, entry, exit):  # noqa: A002 - parameter name shown in the UI
    upper = bars["High"].rolling(entry).max().shift(1)
    lower = bars["Low"].rolling(exit).min().shift(1)
    return _latch((bars["Close"] > upper).fillna(False), (bars["Close"] < lower).fillna(False))


def supertrend(bars, period, multiplier):
    atr = _atr(bars, period)
    mid = (bars["High"] + bars["Low"]) / 2
    upper_basic, lower_basic = (mid + multiplier * atr).to_numpy(), (mid - multiplier * atr).to_numpy()
    close = bars["Close"].to_numpy()
    n = len(bars)
    upper, lower, trend = np.full(n, np.nan), np.full(n, np.nan), np.zeros(n, dtype=int)
    for i in range(n):
        if np.isnan(upper_basic[i]):
            continue
        if i == 0 or np.isnan(upper[i - 1]):
            upper[i], lower[i] = upper_basic[i], lower_basic[i]
            trend[i] = 1 if close[i] > upper[i] else 0
            continue
        upper[i] = upper_basic[i] if upper_basic[i] < upper[i - 1] or close[i - 1] > upper[i - 1] else upper[i - 1]
        lower[i] = lower_basic[i] if lower_basic[i] > lower[i - 1] or close[i - 1] < lower[i - 1] else lower[i - 1]
        if trend[i - 1] == 1:
            trend[i] = 0 if close[i] < lower[i] else 1
        else:
            trend[i] = 1 if close[i] > upper[i] else 0
    return pd.Series(trend, index=bars.index)


def bollinger_reversion(bars, period, width):
    close = bars["Close"]
    mid, sd = close.rolling(period).mean(), close.rolling(period).std(ddof=0)
    return _latch((close < mid - width * sd).fillna(False), (close > mid).fillna(False))


def heikin_ashi_trend(bars, confirm):
    ha = ind.heikin_ashi(bars)
    green = (ha["Close"] > ha["Open"]).astype(int)
    return _latch(green.rolling(confirm).sum() == confirm, green == 0)


def parabolic_sar(bars, step, maximum):
    return ind.parabolic_sar(bars, step, maximum)[1]


def awesome_oscillator(bars, fast, slow):
    if fast >= slow:
        raise ValueError("Awesome Oscillator fast period must be shorter than slow")
    ao = ind.awesome_oscillator(bars, fast, slow)
    return (ao > 0).where(ao.notna(), False).astype(int)


def dual_thrust(bars, lookback, k_up, k_down):
    """Buy above open + k·range, exit below open − k·range; range from the bars before."""
    hh, ll = bars["High"].rolling(lookback).max().shift(1), bars["Low"].rolling(lookback).min().shift(1)
    hc, lc = bars["Close"].rolling(lookback).max().shift(1), bars["Close"].rolling(lookback).min().shift(1)
    span = pd.concat([hh - lc, hc - ll], axis=1).max(axis=1)
    return _latch((bars["Close"] > bars["Open"] + k_up * span).fillna(False),
                  (bars["Close"] < bars["Open"] - k_down * span).fillna(False))


def bollinger_rsi(bars, period, width, buy_rsi, sell_rsi):
    if buy_rsi >= sell_rsi:
        raise ValueError("RSI buy level must be below the sell level")
    _, _, lower = ind.bollinger(bars["Close"], period, width)
    rsi = ind.rsi(bars["Close"], 14)
    return _latch(((bars["Close"] < lower) & (rsi < buy_rsi)).fillna(False), (rsi > sell_rsi).fillna(False))


def adx_trend(bars, period, threshold):
    adx, plus_di, minus_di = ind.adx(bars, period)
    return _latch(((adx > threshold) & (plus_di > minus_di)).fillna(False), (plus_di < minus_di).fillna(False))


def volume_breakout(bars, lookback, volume_multiple, exit):  # noqa: A002 - parameter name shown in the UI
    """Close above the prior N-bar high on volume several times its average."""
    prior_high, _ = ind.donchian(bars, lookback)
    average = bars["Volume"].astype(float).rolling(lookback).mean().shift(1)
    _, exit_low = ind.donchian(bars, exit)
    enter = (bars["Close"] > prior_high) & (bars["Volume"] >= volume_multiple * average)
    return _latch(enter.fillna(False), (bars["Close"] < exit_low).fillna(False))


def vwap_trend(bars, fast, slow):
    if fast >= slow:
        raise ValueError("Fast EMA must be shorter than slow EMA")
    close = bars["Close"]
    return ((close > ind.vwap(bars)) & (ind.ema(close, fast) > ind.ema(close, slow))).fillna(False).astype(int)


def opening_range_breakout(bars, minutes):
    """Long once price closes above the high of the day's first ``minutes``; out below its low."""
    day = bars.index.normalize()
    since_open = (bars.index - day - pd.Timedelta(hours=9, minutes=15)) / pd.Timedelta(minutes=1)
    opening = since_open < minutes
    range_high = bars["High"].where(opening).groupby(day).transform("max")
    range_low = bars["Low"].where(opening).groupby(day).transform("min")
    after = ~opening
    out = pd.Series(0, index=bars.index)
    for _, chunk in bars.groupby(day):
        idx = chunk.index
        out.loc[idx] = _latch((after[bars.index.isin(idx)] & (chunk["Close"] > range_high.loc[idx])).fillna(False),
                              (chunk["Close"] < range_low.loc[idx]).fillna(False)).to_numpy()
    return out


# -- buy today, sell tomorrow (BTST) and sell today, buy tomorrow (STBT) -------------------------------------------
# Times are whole numbers like 1515 for 15:15: a pick list in the UI, every 5 minutes of the session.

CLOCK_CHOICES = tuple((h * 100 + m, f"{h:02d}:{m:02d}") for h in range(9, 16) for m in range(0, 60, 5)
                      if 915 <= h * 100 + m <= 1525)
WHEN_CHOICES = ((0, "Every day"), (1, "Only on an up day"), (2, "Only on a down day"))


def overnight_holds(bars: pd.DataFrame, enter_at: int, exit_at: int, when: int = 0, move_pct: float = 0.0,
                    side: int = 1) -> pd.Series:
    """1 from the candle that ends at ``enter_at`` (HHMM) on one session until the candle that ends at ``exit_at``
    on the next session in ``bars``, else 0. The engines act on a candle at the next one's open, so the trade opens
    at ``enter_at`` and closes at ``exit_at`` the next day. A day already holding at ``enter_at`` (an exit time
    after the entry time) does not open again: the trade still closes at its exit time and the next one opens the
    session after. ``when`` 1 / 2 enters only when the price at the entry time is up / down on the previous
    session's last close by at least ``move_pct`` % (for the Sell-today side, 1 still means an up day)."""
    if bars.index.normalize().nunique() == len(bars):
        return pd.Series(0, index=bars.index)    # day candles have no time of day (the engines refuse them first)
    if enter_at not in dict(CLOCK_CHOICES) or exit_at not in dict(CLOCK_CHOICES):
        raise ValueError("Entry and exit times must be between 09:15 and 15:25, in steps of 5 minutes")
    gaps = pd.Series(bars.index).diff().dropna()
    step = gaps[gaps < pd.Timedelta(hours=3)].min() if len(gaps) else pd.Timedelta(minutes=5)
    step = step if isinstance(step, pd.Timedelta) and step > pd.Timedelta(0) else pd.Timedelta(minutes=5)
    ends = bars.index + step
    clock = ends.hour * 100 + ends.minute
    days = bars.index.normalize()
    closes = bars["Close"].to_numpy(float)
    first = np.r_[True, days[1:] != days[:-1]]
    out = np.zeros(len(bars), dtype=int)
    holding, entered_session, session = False, -1, -1
    prev_close = None            # the last close of the session before this one
    day_close = None
    entered_today = exited_today = False
    for i in range(len(bars)):
        if first[i]:
            session += 1
            prev_close, day_close = day_close, None
            entered_today = exited_today = False
        if holding and session > entered_session and clock[i] >= exit_at:
            holding, exited_today = False, True
        elif not holding and not entered_today and not (exited_today and exit_at >= enter_at) \
                and clock[i] >= enter_at and clock[i] < 1530:
            entered_today = True     # one try a session, whether the filter lets it through or not
            ok = True
            if when and prev_close:
                change = (closes[i] / prev_close - 1) * 100
                ok = change >= move_pct if when == 1 else change <= -move_pct
            elif when:
                ok = False           # no earlier session in the candles: the move cannot be measured
            if ok:
                holding, entered_session = True, session
        out[i] = 1 if holding else 0
        day_close = closes[i]
    return pd.Series(out, index=bars.index)


def check_overnight(strategy, params: dict | None, holds_overnight: bool, long_only: bool = False) -> None:
    """Raise ValueError when the overnight strategy is run where it cannot work: as an intraday (same-day) trade,
    or on its Sell-today side where only buying is possible (stocks in the cash market)."""
    if not getattr(strategy, "overnight", False):
        return
    if not holds_overnight:
        raise ValueError(f"{strategy.name} holds to the next day: choose the Positional trade type")
    if long_only and strategy.resolve(params).get("side", 1) != 1:
        raise ValueError("Sell today, buy tomorrow needs futures or options: a stock bought or sold in the cash "
                         "market cannot be held short overnight. Run it on a future (Backtest → Futures, or Algos → "
                         "F&O with a stock or index future)")


def overnight_long(bars, side, enter_at, exit_at, when, move_pct):
    return overnight_holds(bars, enter_at, exit_at, when, move_pct) if side == 1 else pd.Series(0, index=bars.index)


def overnight_short(bars, side, enter_at, exit_at, when, move_pct):
    return overnight_holds(bars, enter_at, exit_at, when, move_pct) if side == -1 else pd.Series(0, index=bars.index)


OVERNIGHT_PARAMS = (
    Param("side", "Trade", 1, -1, 1, choices=((1, "Buy today, sell tomorrow"), (-1, "Sell today, buy tomorrow"))),
    Param("enter_at", "Enter at", 1515, 915, 1525, choices=CLOCK_CHOICES),
    Param("exit_at", "Exit next day at", 930, 915, 1525, choices=CLOCK_CHOICES),
    Param("when", "Enter", 0, 0, 2, choices=WHEN_CHOICES),
    Param("move_pct", "Day's move at least (%)", 0.0, 0.0, 20.0, integer=False, advanced=True),
)


_QT = "je-suis-tm/quant-trading"
_FT = "freqtrade/freqtrade-strategies"

STRATEGIES: dict[str, Strategy] = {s.key: s for s in (
    Strategy("sma_cross", "SMA crossover", "Long while the fast average is above the slow one.",
             (Param("fast", "Fast SMA", 20, 2, 200), Param("slow", "Slow SMA", 50, 5, 400)), sma_cross),
    Strategy("ema_cross", "EMA crossover", "Long while the fast EMA is above the slow EMA.",
             (Param("fast", "Fast EMA", 12, 2, 200), Param("slow", "Slow EMA", 26, 5, 400)), ema_cross),
    Strategy("supertrend", "Supertrend", "Long while price holds above the ATR trailing band.",
             (Param("period", "ATR period", 10, 2, 100),
              Param("multiplier", "ATR multiplier", 3.0, 0.5, 10.0, integer=False)), supertrend),
    Strategy("rsi_reversion", "RSI mean reversion", "Buy when RSI is oversold, exit when it recovers.",
             (Param("period", "RSI period", 14, 2, 100), Param("buy_below", "Buy below", 30, 1, 60),
              Param("sell_above", "Sell above", 60, 30, 99)), rsi_reversion),
    Strategy("macd", "MACD", "Long while the MACD line is above its signal line.",
             (Param("fast", "Fast", 12, 2, 100), Param("slow", "Slow", 26, 5, 300),
              Param("signal", "Signal", 9, 2, 100)), macd),
    Strategy("donchian", "Donchian breakout", "Buy a new N-day high, exit on an M-day low.",
             (Param("entry", "Entry high (days)", 20, 2, 300), Param("exit", "Exit low (days)", 10, 2, 300)),
             donchian),
    Strategy("bollinger_reversion", "Bollinger reversion", "Buy below the lower band, exit at the mean.",
             (Param("period", "Period", 20, 5, 200),
              Param("width", "Band width (σ)", 2.0, 0.5, 5.0, integer=False)), bollinger_reversion),
    Strategy("volume_breakout", "Price-volume breakout", "Buy a close above the prior N-bar high on a volume surge; exit on an M-bar low.",
             (Param("lookback", "Lookback (bars)", 20, 5, 200),
              Param("volume_multiple", "Volume × average", 3.0, 1.0, 20.0, integer=False),
              Param("exit", "Exit low (bars)", 10, 2, 200)), volume_breakout, source="Zerodha Varsity algo video"),
    Strategy("heikin_ashi", "Heikin-Ashi trend", "Long after N green Heikin-Ashi candles in a row; out on the first red one.",
             (Param("confirm", "Green candles to enter", 2, 1, 10),), heikin_ashi_trend, source=_QT),
    Strategy("parabolic_sar", "Parabolic SAR", "Long while price is above the parabolic SAR.",
             (Param("step", "Step", 0.02, 0.005, 0.2, integer=False),
              Param("maximum", "Maximum", 0.2, 0.05, 1.0, integer=False)), parabolic_sar, source=_QT),
    Strategy("awesome_oscillator", "Awesome Oscillator", "Long while the Awesome Oscillator is above zero.",
             (Param("fast", "Fast", 5, 2, 50), Param("slow", "Slow", 34, 5, 200)), awesome_oscillator, source=_QT),
    Strategy("dual_thrust", "Dual Thrust", "Breakout above the open by a share of the recent range; exit on the opposite break.",
             (Param("lookback", "Range lookback (bars)", 4, 1, 60),
              Param("k_up", "Upper factor", 0.5, 0.1, 3.0, integer=False),
              Param("k_down", "Lower factor", 0.5, 0.1, 3.0, integer=False)), dual_thrust, source=_QT),
    Strategy("bollinger_rsi", "Bollinger + RSI", "Buy below the lower band while RSI is oversold; sell when RSI is overbought.",
             (Param("period", "Band period", 20, 5, 200), Param("width", "Band width (σ)", 2.0, 0.5, 5.0, integer=False),
              Param("buy_rsi", "Buy when RSI below", 30, 1, 60), Param("sell_rsi", "Sell when RSI above", 70, 30, 99)),
             bollinger_rsi, source=_FT),
    Strategy("adx_trend", "ADX trend", "Long when ADX shows a strong trend and +DI leads −DI; out when −DI leads.",
             (Param("period", "ADX period", 14, 2, 100), Param("threshold", "ADX above", 25, 5, 80)), adx_trend, source=_FT),
    Strategy("vwap_trend", "VWAP trend (intraday)", "Long while price is above the day's VWAP and the fast EMA leads the slow.",
             (Param("fast", "Fast EMA", 9, 2, 100), Param("slow", "Slow EMA", 21, 5, 300)), vwap_trend, intraday_only=True),
    Strategy("orb", "Opening range breakout (intraday)", "Buy a close above the high of the first minutes after 09:15; out below its low.",
             (Param("minutes", "Opening range (minutes)", 15, 5, 120),), opening_range_breakout, intraday_only=True),
    Strategy("overnight", "Buy today, sell tomorrow (BTST / STBT)",
             "Enter at a set time, exit at a set time on the next trading day. Buy today, sell tomorrow; or sell "
             "today, buy tomorrow (futures and options only: a stock cannot be held short overnight).",
             OVERNIGHT_PARAMS, overnight_long, intraday_only=True, style="Overnight", overnight=True, markets=("bull", "bear"),
             shorts=overnight_short, shorts_take_params=True,
             note="Needs intraday candles and a positional trade. On the entry day it buys at the entry time; the "
                  "exit is the next session's exit time, holidays skipped."),
    Strategy("buy_hold", "Buy and hold", "Buy on the first day and hold. The baseline.", (), buy_hold,
             entries=buy_hold),     # always a buy: an intraday run buys again each morning
)}


def _no_positions(bars, **_):
    raise ValueError("this strategy trades at its own price levels")


def _mother_engine(*args, **kwargs):
    from .mothercandle import run

    return run(*args, **kwargs)


def _futures_engine(*args, **kwargs):
    raise ValueError(f"This strategy {FUTURES_ONLY}")


def check_levels(strategy, interval: str, positional: bool, index: bool, extras: bool) -> None:
    """Raise ValueError when a strategy with its own overnight stoploss and target (``levels``) is run where it cannot
    work. ``extras``: another stoploss, target, profit step or add is set beside its own."""
    if getattr(strategy, "levels", None) is None:
        return
    if not index:
        raise ValueError(f"{strategy.name} runs on index futures only")
    if interval == "1d":
        raise ValueError(f"{strategy.name} needs intraday candles. It is made for 15-minute candles")
    if not positional:
        raise ValueError(f"{strategy.name} holds overnight: choose the Positional trade type")
    if extras:
        raise ValueError(f"{strategy.name} has its own stoploss and target. Clear the % stoploss, the targets, the "
                         f"risk:reward, the profit steps and the adds. A maximum loss in ₹ can stay")


def _register_more() -> None:
    from dataclasses import replace

    from . import emaswing, legends as lg

    P = Param
    more = (
        Strategy("minervini", "Mark Minervini: Trend Template breakout",
                 "All eight Trend Template conditions (above the 50, 150 and 200-day averages in that order, the 200-day rising "
                 "for a month, 30%+ above the 52-week low, within 25% of the 52-week high), then a close above the recent pivot "
                 "high. Out on a close below the 50-day. Minervini also cuts losses at 7-8%: set the stoploss.",
                 (P("pivot", "Pivot high (days)", 20, 5, 120), P("exit_ma", "Exit below SMA", 50, 10, 200)), lg.minervini,
                 source="Trade Like a Stock Market Wizard (2013)"),
        Strategy("turtle", "Turtle Traders (Dennis & Eckhardt): Donchian + 2N stop",
                 "System 1: buy a 20-day high, sell a 10-day low; the stop is 2 × ATR(20) (\"2N\") below the entry. "
                 "System 2 is 55/20. Many small losses, a few large trend wins.",
                 (P("entry", "Entry high (days)", 20, 5, 120), P("exit", "Exit low (days)", 10, 2, 60),
                  P("atr_stop", "Stop, × ATR", 2.0, 0.5, 6.0, integer=False)), lg.turtle, source="Way of the Turtle (2007)"),
        Strategy("darvas", "Nicolas Darvas: box breakout",
                 "A tight trading box near the 52-week high, broken upward on rising volume. Out when price falls through "
                 "the box floor.",
                 (P("box_days", "Box length (days)", 20, 5, 60), P("max_box_pct", "Box height at most %", 12, 3, 40),
                  P("near_high_pct", "Within % of 52-week high", 10, 1, 30),
                  P("volume_multiple", "Volume × 50-day average", 1.5, 1.0, 5.0, integer=False)), lg.darvas,
                 source="How I Made $2,000,000 in the Stock Market (1960)"),
        Strategy("livermore", "Jesse Livermore: pivotal point breakout",
                 "Trade the line of least resistance: a new 50-day high, above the 200-day average, on volume. Out on a "
                 "10-day low.",
                 (P("pivot", "Pivot high (days)", 50, 10, 250), P("trend_ma", "Trend SMA", 200, 50, 300),
                  P("exit_low", "Exit low (days)", 10, 3, 60),
                  P("volume_multiple", "Volume × average", 1.5, 1.0, 5.0, integer=False)), lg.livermore,
                 source="How to Trade in Stocks (1940)"),
        Strategy("weinstein", "Stan Weinstein: Stage 2 breakout",
                 "Buy Stage 2: a breakout above resistance while price is over a rising 30-week (150-day) average, on volume. "
                 "Sell when it closes back under the average (Stage 3/4). Short Stage 4 in futures.",
                 (P("ma", "Average (days)", 150, 50, 250), P("slope_days", "Rising over (days)", 20, 5, 60),
                  P("breakout", "Breakout high (days)", 50, 10, 250),
                  P("volume_multiple", "Volume × average", 1.5, 1.0, 5.0, integer=False)), lg.weinstein,
                 source="Secrets for Profiting in Bull and Bear Markets (1988)"),
        Strategy("oneil", "William O'Neil: CAN SLIM base breakout",
                 "The chart part of CAN SLIM: a breakout from a 7-week base, within 5% of the 52-week high, on volume at least "
                 "1.5× average. Out below the 50-day; O'Neil's rule is to cut every loss at 7-8% (set the stoploss). "
                 "The earnings and market (C, A, M) checks are left to you.",
                 (P("base_days", "Base length (days)", 35, 10, 120), P("near_high_pct", "Within % of 52-week high", 5, 1, 25),
                  P("volume_multiple", "Volume × 50-day average", 1.5, 1.0, 5.0, integer=False),
                  P("exit_ma", "Exit below SMA", 50, 10, 200)), lg.oneil, source="How to Make Money in Stocks"),
        Strategy("connors_rsi2", "Larry Connors: RSI(2) pullback",
                 "Above the 200-day average, buy when the 2-period RSI is under 10; sell on a close above the 5-day average. "
                 "Short holds, high win rate, small average win.",
                 (P("trend_ma", "Trend SMA", 200, 50, 300), P("buy_below", "Buy when RSI(2) below", 10, 1, 40),
                  P("exit_ma", "Exit above SMA", 5, 2, 30)), lg.connors_rsi2, source="Short Term Trading Strategies That Work (2009)"),
        Strategy("holy_grail", "Linda Raschke: Holy Grail",
                 "In a strong trend (ADX above 30 and rising, +DI over −DI), wait for a pullback to the 20 EMA, then buy a "
                 "close above that bar's high. Out on a close under the EMA or when ADX drops below 20.",
                 (P("adx_period", "ADX period", 14, 5, 50), P("adx_min", "ADX above", 30, 15, 60),
                  P("ema_period", "EMA", 20, 5, 100)), lg.holy_grail, source="Street Smarts (1995)"),
        Strategy("williams_breakout", "Larry Williams: volatility breakout",
                 "A close above the open by 0.6 × yesterday's range shows a volatility expansion; hold a few days. On daily "
                 "candles it enters at the next open, later than Williams' intraday stop entry.",
                 (P("k", "× yesterday's range", 0.6, 0.1, 2.0, integer=False), P("hold", "Hold (days)", 3, 1, 20)),
                 lg.williams_breakout, source="Long-Term Secrets to Short-Term Trading (1999)"),
        Strategy("tudor_jones_200", "Paul Tudor Jones: 200-day rule",
                 "\"Nothing good happens below the 200-day moving average.\" Long above it, in cash below it. A band stops "
                 "whipsaws around the line.",
                 (P("ma", "Average (days)", 200, 50, 300), P("band_pct", "Band %", 1.0, 0.0, 5.0, integer=False)),
                 lg.tudor_jones_200, source="Money: Master the Game (2014), interview"),
        Strategy("bollinger_squeeze", "John Bollinger: the Squeeze",
                 "Band width near a 6-month low (volatility coiled), then a close above the upper band. Out at the middle band.",
                 (P("period", "Period", 20, 5, 100), P("width", "Band width (σ)", 2.0, 1.0, 4.0, integer=False),
                  P("lookback", "Squeeze lookback (bars)", 120, 20, 250)), lg.bollinger_squeeze,
                 source="Bollinger on Bollinger Bands (2001)"),
        Strategy("crabel_nr7", "Toby Crabel: NR7 breakout",
                 "The narrowest daily range of the last 7 days (a coil), then a close above that day's high. Out below its low "
                 "or after a few days.",
                 (P("hold", "Hold at most (days)", 5, 1, 30),), lg.crabel_nr7,
                 source="Day Trading with Short Term Price Patterns and Opening Range Breakout (1990)"),
        Strategy("buffett_fear", "Warren Buffett: greedy when others are fearful",
                 "Contrarian buying for indices and quality stocks: buy when the price is 20% below its 52-week high and "
                 "RSI(14) shows fear; hold until it is back near that high. Inspired by his words, not a system he ran: "
                 "Buffett picks businesses, not charts. See the Buffett screen on the Scanner tab.",
                 (P("drawdown_pct", "Down from 52-week high %", 20, 5, 60), P("rsi_below", "RSI(14) below", 35, 10, 60),
                  P("exit_within_pct", "Exit within % of the high", 2, 0, 20)), lg.buffett_fear,
                 source="1986 shareholder letter; NYT, Oct 2008"),
        Strategy("rsi2_vwap_scalp", "Scalp: RSI(2) dip above VWAP (intraday)",
                 "On 1-5 minute candles, above VWAP, buy when RSI(2) dips under 10; sell when it recovers above 70 or price "
                 "loses VWAP. Many small trades: charges and slippage decide whether it pays.",
                 (P("buy_below", "Buy when RSI(2) below", 10, 1, 40), P("sell_above", "Sell when RSI(2) above", 70, 50, 99)),
                 lg.rsi2_vwap_scalp, intraday_only=True),
        Strategy("vwap_bounce", "Scalp: VWAP bounce (intraday)",
                 "A dip that touches VWAP and closes back above it while the EMA is rising; out on a close below VWAP.",
                 (P("ema_period", "EMA", 20, 5, 100),), lg.vwap_bounce, intraday_only=True),
        Strategy("pullback_50", "Swing: pullback to the 50-day",
                 "In an uptrend (50-day over 200-day), buy a dip to the 50-day once RSI has cooled; take profit at a new "
                 "20-day high, cut it 3% under the 50-day.",
                 (P("near_pct", "Low within % of SMA 50", 2.0, 0.0, 10.0, integer=False), P("rsi_below", "RSI(14) below", 50, 20, 70)),
                 lg.pullback_50),
        Strategy("inside_bar", "Swing: inside-bar breakout",
                 "An inside day (its range inside the day before), then a close above the mother bar's high within 3 days. "
                 "Out below the mother bar's low or after the holding period.",
                 (P("hold", "Hold at most (days)", 10, 1, 40),), lg.inside_bar),
    )
    more += (
        Strategy("mother_candle", "Mother candle breakout",
                 "A large candle (the mother) followed by one or more candles that stay inside its high and low. Buy "
                 "when price breaks above the mother's high, sell when it breaks below its low. Stoploss at the other "
                 "end of the mother (at its middle when the mother is very large), target a multiple of the mother's "
                 "size. Each breakout is traded once, at the level, inside the candle. Sell breakouts are traded only "
                 "intraday (delivery cannot sell short).",
                 (P("min_size", "Mother candle at least × the average candle", 1.0, 0.0, 5.0, integer=False),
                  P("wait", "Breakout must come within (candles after the mother)", 5, 2, 30),
                  P("target", "Target, × the mother candle's size (0 = no target)", 1.5, 0.0, 5.0, integer=False),
                  P("big", "Stoploss at the mother's middle when it is over × the average candle (0 = never)", 2.0, 0.0,
                    10.0, integer=False),
                  P("direction", "Trade", 0, 0, 2, choices=((0, "Buy and sell breakouts"), (1, "Buy breakouts only"),
                                                           (2, "Sell breakouts only"))),
                  P("trend", "Only with the bigger trend", 0, 0, 1,
                    choices=((0, "No"), (1, "Yes: weekly market structure on day candles, daily on intraday candles"))),
                  P("entry", "Enter", 0, 0, 1, choices=((0, "As price crosses the level"),
                                                       (1, "On a candle close past the level, at the next open")),
                    advanced=True),
                  P("min_inside", "Inside candles needed", 1, 1, 10, advanced=True),
                  P("atr_period", "Average candle over (candles)", 14, 5, 100, advanced=True)),
                 _no_positions, engine=_mother_engine, history_days=50),
        Strategy(emaswing.KEY, emaswing.NAME,
                 "Index futures on 15-minute candles, held overnight. Buy when EMA 8 is above 9, 9 above 20 and 20 above 21, "
                 "the close is above EMA 200 and RSI is above 60, on the first candle where all of that is true. Sell short "
                 "on the exact opposite. Stoploss at the Bollinger band of the signal candle, target 6 times the risk, and "
                 "out when a candle closes with EMA 8 on the other side of EMA 20.",
                 (P("rr", "Target, × the risk", 6.0, 0.5, 50.0, integer=False),
                  P("rsi_buy", "Buy when RSI is above", 60, 50, 90), P("rsi_sell", "Sell short when RSI is below", 40, 10, 50),
                  P("trail", "Trailing stoploss (EMA 8 crosses EMA 20)", 1, 0, 1, choices=((1, "On"), (0, "Off"))),
                  P("ema1", "EMA 1", 8, 2, 100, advanced=True), P("ema2", "EMA 2", 9, 3, 150, advanced=True),
                  P("ema3", "EMA 3", 20, 4, 200, advanced=True), P("ema4", "EMA 4", 21, 5, 250, advanced=True),
                  P("trend", "Trend EMA", 200, 20, 400, advanced=True), P("rsi_len", "RSI length", 14, 2, 100, advanced=True),
                  P("band_len", "Stoploss band length", 21, 5, 200, advanced=True),
                  P("band_dev", "Stoploss band deviation", 1.0, 0.2, 5.0, integer=False, advanced=True)),
                 _no_positions, engine=_futures_engine, levels=emaswing.walk, intraday_only=True,
                 history_days=emaswing.HISTORY_DAYS),
    )
    meta = {
        # key: (style, markets, legend, note)
        "minervini": ("Legend", ("bull",), "Mark Minervini", "Bull: its home. Sideways: few setups, some failed breakouts. Bear: no stock passes the template, so it sits in cash."),
        "turtle": ("Legend", ("bull", "bear"), "Richard Dennis", "Strong trends either way (short the breakdowns in futures). Sideways: repeated small losses."),
        "darvas": ("Legend", ("bull",), "Nicolas Darvas", "Bull markets with leaders making new highs. Bear and sideways: few boxes break, it waits."),
        "livermore": ("Legend", ("bull", "bear"), "Jesse Livermore", "Trending markets. Sideways ranges cause false pivots."),
        "weinstein": ("Legend", ("bull", "bear"), "Stan Weinstein", "Stage 2 (bull) long; Stage 4 (bear) short in futures. Stage 1 and 3 (sideways): stay out."),
        "oneil": ("Legend", ("bull",), "William O'Neil", "Confirmed uptrends only; O'Neil says 3 of 4 stocks follow the market, so stand aside in corrections."),
        "connors_rsi2": ("Legend", ("bull", "sideways"), "Larry Connors", "Pullbacks in a bull market and ranges. Bear: the 200-day filter keeps it out."),
        "holy_grail": ("Legend", ("bull", "bear"), "Linda Raschke", "Strong trends with orderly pullbacks. Choppy markets: ADX stays low, so few trades."),
        "williams_breakout": ("Legend", ("bull", "sideways"), "Larry Williams", "Volatile, two-way markets; short holds."),
        "tudor_jones_200": ("Legend", ("bull",), "Paul Tudor Jones", "Rides bull markets; steps aside before most of a bear market. Sideways around the average: whipsaws."),
        "bollinger_squeeze": ("Legend", ("sideways", "bull"), "John Bollinger", "Quiet ranges that are about to break out."),
        "crabel_nr7": ("Legend", ("sideways", "bull"), "Toby Crabel", "Coiling markets before an expansion."),
        "buffett_fear": ("Legend", ("bear",), "Warren Buffett", "Buys during bear markets and crashes, sells in the recovery. Idle in steady bull markets."),
        "rsi2_vwap_scalp": ("Scalping", ("sideways", "bull"), "", "Intraday ranges with an up bias."),
        "vwap_bounce": ("Scalping", ("bull",), "", "Intraday up-trending days."),
        "vwap_trend": ("Scalping", ("bull",), "", "Intraday trend days. Choppy days: many small losses."),
        "orb": ("Scalping", ("bull",), "Toby Crabel", "Days that trend from the open. Range days: false breaks."),
        "pullback_50": ("Swing", ("bull",), "", "Healthy bull markets with pullbacks."),
        "inside_bar": ("Swing", ("bull", "sideways"), "", "After pauses inside a trend or range."),
        "ema_swing": ("Swing", ("bull", "bear"), "", "Long trends either way pay for many small losses: about 6 in 10 trades "
                      "lose. Sideways markets: repeated small losses."),
        "mother_candle": ("Breakout", ("bull", "bear"), "", "Trends that pause and go on. Sideways markets: false "
                          "breakouts that reverse into the stoploss; the bigger-trend filter and a close past the level "
                          "cut some of them. A very large mother means a wide stoploss unless it moves to the middle."),
        "sma_cross": ("Trend", ("bull",), "", "Long trends; whipsaws in ranges; in cash in bear markets (short in futures)."),
        "ema_cross": ("Trend", ("bull",), "", "Like the SMA cross, a little faster."),
        "supertrend": ("Trend", ("bull", "bear"), "Olivier Seban", "Clear trends either way; sideways markets flip it often."),
        "macd": ("Trend", ("bull",), "Gerald Appel", "Trends; lags at turns."),
        "donchian": ("Breakout", ("bull", "bear"), "Richard Donchian", "Strong trends; the father of trend following."),
        "adx_trend": ("Trend", ("bull", "bear"), "J. Welles Wilder", "Only trades when ADX says there is a trend."),
        "parabolic_sar": ("Trend", ("bull", "bear"), "J. Welles Wilder", "Steady trends; very poor in ranges."),
        "heikin_ashi": ("Trend", ("bull",), "", "Smooth trends."),
        "awesome_oscillator": ("Trend", ("bull",), "Bill Williams", "Momentum phases."),
        "dual_thrust": ("Breakout", ("bull", "sideways"), "Michael Chalek", "Range expansions."),
        "volume_breakout": ("Breakout", ("bull",), "", "Breakouts with participation."),
        "rsi_reversion": ("Mean reversion", ("sideways",), "", "Ranges. In a falling market it buys too early."),
        "bollinger_reversion": ("Mean reversion", ("sideways",), "John Bollinger", "Ranges; dangerous when a trend starts."),
        "bollinger_rsi": ("Mean reversion", ("sideways",), "", "Ranges."),
        "buy_hold": ("Baseline", ("bull",), "", "The benchmark to beat."),
    }
    for s in more:
        STRATEGIES[s.key] = s
    for key, (style, markets, legend, note) in meta.items():
        if key in STRATEGIES:
            STRATEGIES[key] = replace(STRATEGIES[key], style=style, markets=markets, legend=legend, note=note)

    from .mlsignals import ml_forecast

    STRATEGIES["ml_forecast"] = Strategy(
        "ml_forecast", "ML: return forecast (Qlib-style)",
        "A model learns, from this stock's own past, which price and volume patterns came before a rise over the next "
        "few days, and buys while it forecasts a rise above the threshold. It retrains every month on recent bars "
        "only and never sees a bar ahead of its forecast. It holds nothing until it has the training bars, so the "
        "first part of a backtest stays flat. Day candles.",
        (Param("horizon", "Forecast days ahead", 5, 1, 20),
         Param("threshold_pct", "Buy when forecast rise above %", 0.5, 0.0, 5.0, integer=False),
         Param("train", "Training bars", 250, 120, 1000)),
        ml_forecast, source="microsoft/qlib (MIT): Alpha158 features, linear model", style="Machine learning",
        markets=("bull", "sideways"),
        note="Learns whatever the recent past rewarded; it changes when the market changes. A simple forecast has "
             "little edge after costs: judge it on unseen prices (AI scan) against buy and hold.")


_register_more()
