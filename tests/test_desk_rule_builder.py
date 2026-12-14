"""Strategy builder: bigger timeframes, look-back, maths, held-for rules, groups, short side, levels, price action.

The key property: every rule on candle ``t`` gives the same answer from the whole history as from the candles up to
``t`` only (what a live algo sees). That is what makes a backtest and a live algo agree."""

import numpy as np
import pandas as pd
import pytest

from desk import custom, indicators as ind, levels


def _intraday(days=12, minutes=5, seed=1):
    rng = np.random.default_rng(seed)
    stamps = []
    for d in pd.bdate_range("2026-03-02", periods=days):
        stamps += list(pd.date_range(d + pd.Timedelta(hours=9, minutes=15), d + pd.Timedelta(hours=15, minutes=25),
                                     freq=f"{minutes}min"))
    index = pd.DatetimeIndex(stamps)
    close = 22000 + np.cumsum(rng.normal(0, 8, len(index)))
    open_ = np.r_[close[0], close[:-1]] + rng.normal(0, 2, len(index))
    high = np.maximum(open_, close) + rng.uniform(0, 6, len(index))
    low = np.minimum(open_, close) - rng.uniform(0, 6, len(index))
    return pd.DataFrame({"Open": open_, "High": high, "Low": low, "Close": close,
                         "Volume": rng.integers(100, 1000, len(index)).astype(float)}, index=index)


def _daily(n=300, seed=2):
    rng = np.random.default_rng(seed)
    index = pd.bdate_range("2025-01-01", periods=n)
    close = 1000 + np.cumsum(rng.normal(0, 10, n))
    open_ = np.r_[close[0], close[:-1]]
    return pd.DataFrame({"Open": open_, "High": np.maximum(open_, close) + 5, "Low": np.minimum(open_, close) - 5,
                         "Close": close, "Volume": 1000.0}, index=index)


def _spec(entry, exit_=None, **more):
    raw = {"name": "Test", "entry": {"match": "all", "rules": entry},
           "exit": {"match": "any", "rules": exit_ or [{"left": {"indicator": "rsi"}, "op": ">", "right": {"value": 80}}]}}
    raw.update(more)
    return custom.validate(raw)


RULE_SETS = [
    # bigger timeframe EMA on 5-minute candles
    [{"left": {"indicator": "close"}, "op": ">", "right": {"indicator": "ema", "params": {"period": 9}, "tf": "1h"}}],
    [{"left": {"indicator": "close"}, "op": "crosses_above", "right": {"indicator": "sma", "params": {"period": 5}, "tf": "15m"}}],
    # yesterday's day candle and last week
    [{"left": {"indicator": "close"}, "op": ">", "right": {"indicator": "high", "tf": "1d"}}],
    [{"left": {"indicator": "close"}, "op": ">", "right": {"indicator": "ema", "params": {"period": 3}, "tf": "1w"}}],
    # candles ago, maths, held-for
    [{"left": {"indicator": "close"}, "op": ">", "right": {"indicator": "high", "ago": 2, "plus_atr": 0.2}},
     {"left": {"indicator": "rsi"}, "op": ">", "right": {"value": 50}, "when": {"mode": "in_a_row", "bars": 3}}],
    [{"left": {"indicator": "close"}, "op": ">", "right": {"indicator": "sma", "params": {"period": 20}, "times": 1.001}},
     {"left": {"indicator": "macd_hist"}, "op": "crosses_above", "right": {"value": 0}, "when": {"mode": "within", "bars": 4}}],
    # levels and price action
    [{"left": {"indicator": "candle"}, "op": "bounces_up", "right": {"indicator": "zone_sup", "params": {"lookback": 120}}}],
    [{"left": {"indicator": "candle"}, "op": "retests_up", "right": {"indicator": "swing_high"}, "within": 6}],
    [{"left": {"indicator": "close"}, "op": "crosses_above", "right": {"indicator": "or_high", "params": {"minutes": 30}}}],
    [{"left": {"indicator": "candle"}, "op": "turns_down", "right": {"indicator": "prev_day_high"}}],
    [{"left": {"indicator": "close"}, "op": "crosses_above", "right": {"indicator": "round_above", "params": {"step": 50}}}],
    [{"left": {"indicator": "candle"}, "op": "breaks_below", "right": {"indicator": "zone_sup"}},
     {"match": "any", "rules": [{"left": {"indicator": "structure_trend"}, "op": "<", "right": {"value": 0}},
                                {"left": {"indicator": "pattern", "tf": "15m"}, "op": "is_one_of",
                                 "right": {"patterns": ["bearish_engulfing"]}}]}],
]


@pytest.mark.parametrize("rules", RULE_SETS)
def test_rules_never_look_ahead(rules):
    """The answer on candle t from all candles equals the answer from candles up to t (a live algo's view)."""
    bars = _intraday()
    spec = _spec(rules)
    full = custom._passes(spec["entry"], bars, {})
    for cut in range(60, len(bars), 37):
        part = custom._passes(spec["entry"], bars.iloc[:cut + 1], {})
        assert bool(part.iloc[-1]) == bool(full.iloc[cut]), (rules, bars.index[cut])


def test_bigger_timeframe_reads_only_finished_candles():
    bars = _intraday(days=3)
    seen = custom.on_timeframe(bars, "1h", lambda b: b["Close"])
    # 10:10 candle (ends 10:15) finishes the 09:15 hour: from it on, the hour's close is that candle's close.
    day = bars.index[0].normalize()
    at = lambda hhmm: day + pd.Timedelta(hours=int(hhmm[:2]), minutes=int(hhmm[3:]))  # noqa: E731
    assert np.isnan(seen.loc[at("10:05")])
    assert seen.loc[at("10:10")] == bars["Close"].loc[at("10:10")]
    assert seen.loc[at("10:50")] == bars["Close"].loc[at("10:10")]
    # the 15:15 hour is cut short by the close: it counts from the next session's first candle
    next_day = bars.index[bars.index.normalize() > day][0]
    assert seen.loc[at("15:25")] == bars["Close"].loc[at("15:10")]
    assert seen.loc[next_day] == bars["Close"].loc[at("15:25")]
    # 1 day on intraday candles = yesterday's close all day
    daily = custom.on_timeframe(bars, "1d", lambda b: b["Close"])
    assert daily.loc[next_day] == bars["Close"].loc[at("15:25")] and np.isnan(daily.loc[at("15:25")])


def test_timeframe_errors_are_plain():
    with pytest.raises(ValueError, match="needs intraday candles"):
        custom.on_timeframe(_daily(), "1h", lambda b: b["Close"])
    with pytest.raises(ValueError, match="5 minutes or smaller"):
        custom.on_timeframe(_intraday(minutes=15), "5m", lambda b: b["Close"])
    with pytest.raises(ValueError, match="no timeframe"):
        _spec([{"left": {"indicator": "time", "tf": "1h"}, "op": ">", "right": {"value": 930}}])


def test_weekly_on_day_candles_uses_last_finished_week():
    bars = _daily(60)
    weekly = custom.on_timeframe(bars, "1w", lambda b: b["Close"])
    monday = bars.index[bars.index.dayofweek == 0][2]
    friday_before = bars.index[bars.index < monday][-1]
    assert weekly.loc[monday] == bars["Close"].loc[friday_before]


def test_short_side_and_direction():
    bars = _daily()
    spec = custom.validate({"name": "Both ways",
                            "entry": {"match": "all", "rules": [{"left": {"indicator": "close"}, "op": "crosses_above", "right": {"indicator": "sma", "params": {"period": 10}}}]},
                            "exit": {"match": "any", "rules": [{"left": {"indicator": "close"}, "op": "crosses_below", "right": {"indicator": "sma", "params": {"period": 10}}}]},
                            "short_entry": {"match": "all", "rules": [{"left": {"indicator": "close"}, "op": "crosses_below", "right": {"indicator": "sma", "params": {"period": 10}}}]},
                            "short_exit": {"match": "any", "rules": [{"left": {"indicator": "close"}, "op": "crosses_above", "right": {"indicator": "sma", "params": {"period": 10}}}]}})
    strategy = custom.as_strategy("x", spec)
    way = strategy.direction(bars)
    assert set(way.unique()) <= {-1, 0, 1} and (way == -1).any() and (way == 1).any()
    assert strategy.describe()["shorts"] is True
    assert "Sell short when" in strategy.description and "Buy back when" in strategy.description
    # a short-only strategy has no Buy side
    only = custom.validate({"name": "Shorts", "short_entry": spec["short_entry"], "short_exit": spec["short_exit"]})
    assert custom.positions(only, bars).eq(0).all() and custom.short_positions(only, bars).eq(1).any()
    # old saved strategies (Buy side only) still load unchanged
    old = {"name": "Old", "entry": spec["entry"], "exit": spec["exit"]}
    assert custom.validate(old) == old


def test_nested_groups_and_limits():
    rule = {"left": {"indicator": "rsi"}, "op": ">", "right": {"value": 50}}
    spec = _spec([rule, {"match": "any", "rules": [rule, rule]}])
    assert "(" in custom.describe_group(spec["entry"])
    with pytest.raises(ValueError, match="group inside a group"):
        _spec([{"match": "any", "rules": [{"match": "all", "rules": [rule]}]}])
    with pytest.raises(ValueError, match="at most 12"):
        _spec([rule] * 12)


def test_price_action_definitions():
    index = pd.bdate_range("2026-01-01", periods=5)
    bars = pd.DataFrame({"Open": [99, 99, 101, 103, 102.0], "High": [100, 102, 104, 104, 103.0],
                         "Low": [98, 98.5, 100.5, 101.5, 99.5], "Close": [99, 101, 103, 102, 102.5], "Volume": 1.0}, index=index)
    level = pd.Series(100.0, index=index)
    out = lambda op, **k: custom._price_action({"op": op, **k}, bars, level).tolist()  # noqa: E731
    assert out("touches") == [True, True, False, False, True]
    assert out("breaks_above") == [False, True, False, False, False]
    assert out("bounces_up") == [False, True, False, False, True]
    assert out("retests_up", within=5) == [False, False, False, False, True]


def test_levels_values():
    bars = _intraday(days=3)
    prev_high = levels.previous_period(bars, "D", "High")
    day2 = bars.index.normalize().unique()[1]
    assert prev_high[bars.index.normalize() == day2].nunique() == 1
    assert prev_high[bars.index.normalize() == day2].iloc[0] == bars["High"][bars.index.normalize() == bars.index[0].normalize()].max()
    orh = levels.opening_range(bars, 15, "High")
    first = bars.index[0]
    assert np.isnan(orh.iloc[1]) and orh.iloc[2] == bars["High"].iloc[:3].max()
    assert orh.loc[first + pd.Timedelta(hours=2)] == bars["High"].iloc[:3].max()
    rnd = levels.round_level(bars, 50, True)
    assert ((rnd - bars["Close"].shift(1)).dropna().between(0, 50)).all()
    z = levels.zones(bars, lookback=150)
    assert ((z - bars["Close"].shift(1)).dropna() > 0).all()


def test_text_reads_plainly():
    spec = _spec([{"left": {"indicator": "close"}, "op": ">", "right": {"indicator": "ema", "params": {"period": 20}, "tf": "1h", "ago": 1, "plus_atr": 0.5}},
                  {"left": {"indicator": "candle"}, "op": "retests_up", "right": {"indicator": "prev_day_high"}, "within": 8, "when": {"mode": "within", "bars": 3}}])
    text = custom.describe_group(spec["entry"])
    assert "EMA(20) on 1 hour 1 candle ago + 0.5 × ATR" in text
    assert "Price retests from above after breaking up through Previous day high (break within 8 candles)" in text
    assert "on any of the last 3 candles" in text


def test_warmup_covers_bigger_timeframes():
    spec = _spec([{"left": {"indicator": "close"}, "op": ">", "right": {"indicator": "ema", "params": {"period": 20}, "tf": "1h"}},
                  {"left": {"indicator": "close"}, "op": ">", "right": {"indicator": "sma", "params": {"period": 50}, "tf": "1d"}}])
    strategy = custom.as_strategy("w", spec)
    assert strategy.intraday_only and strategy.history_days >= 150 * 1.5
    assert strategy.live_bars(5) >= 62 * 60 // 5


def test_every_level_operand_computes():
    bars = _intraday(days=45)
    for key, operand in ind.OPERANDS.items():
        if operand.group == "levels" or key in ("structure_trend", "candle"):
            out = ind.compute(bars, key, {})
            assert len(out) == len(bars) and out.notna().any(), key
