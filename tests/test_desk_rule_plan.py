"""Rule strategies with a plan: entry at a level, stoploss/target at levels or in R, per-day limits, and the
backtest-live parity of the shared walk."""

import numpy as np
import pandas as pd
import pytest

from desk import custom, ruleplan
from desk.backtest import BacktestParams, run_strategy
from tests.test_desk_rule_builder import _daily, _intraday

BREAKOUT = [{"left": {"indicator": "close"}, "op": "crosses_above", "right": {"indicator": "donchian_high", "params": {"period": 10}, "ago": 1}}]
BREAKDOWN = [{"left": {"indicator": "close"}, "op": "crosses_below", "right": {"indicator": "donchian_low", "params": {"period": 10}, "ago": 1}}]


def _spec(plan, short=True, exit_rules=None):
    raw = {"name": "Plan test", "entry": {"match": "all", "rules": BREAKOUT},
           "exit": {"match": "any", "rules": exit_rules or []}, "plan": plan}
    if short:
        raw.update(short_entry={"match": "all", "rules": BREAKDOWN}, short_exit={"match": "any", "rules": []})
    return custom.validate(raw)


PLANS = [
    {"entry": {"kind": "next_open"}, "stop": {"kind": "atr", "value": 1.5}, "target": {"kind": "r", "value": 2}},
    {"entry": {"kind": "stop", "level": {"indicator": "high"}, "short_level": {"indicator": "low"}, "valid": 3},
     "stop": {"kind": "level", "level": {"indicator": "swing_low"}, "short_level": {"indicator": "swing_high"}},
     "target": {"kind": "r", "value": 1.5}, "to_cost_r": 1, "max_trades_day": 2, "max_losses_day": 1},
    {"entry": {"kind": "limit", "level": {"indicator": "ema", "params": {"period": 9}}, "valid": 5},
     "stop": {"kind": "pct", "value": 0.4}, "target": {"kind": "level", "level": {"indicator": "zone_res"},
                                                         "short_level": {"indicator": "zone_sup"}}},
]


def test_plan_validation():
    with pytest.raises(ValueError, match="needs a stoploss"):
        ruleplan.validate({"target": {"kind": "r", "value": 2}})
    with pytest.raises(ValueError, match="price level"):
        ruleplan.validate({"entry": {"kind": "stop", "level": {"indicator": "pattern"}}})
    assert ruleplan.validate({"entry": {"kind": "next_open"}}) is None
    # exit rules may be left out when the plan has a stoploss or target
    spec = _spec(PLANS[0], short=False)
    assert spec["exit"]["rules"] == []
    with pytest.raises(ValueError, match="Sell rule"):
        custom.validate({"name": "x", "entry": {"match": "all", "rules": BREAKOUT}, "exit": {"match": "any", "rules": []}})
    text = custom.describe(_spec(PLANS[1]))
    assert "Buy above High price / Sell short below Low price, for 3 candles" in text
    assert "stoploss Swing high" not in text and "stoploss Swing low (last)(3) (short: Swing high (last)(3))" in text


@pytest.mark.parametrize("plan", PLANS)
def test_walk_trades_follow_their_levels(plan):
    bars = _intraday(days=20)
    spec = _spec(plan)
    out = ruleplan.walk(bars, spec, intraday=True, window=("09:20", "15:00", "15:15"))
    assert out["trades"], "expected some trades"
    for t in out["trades"]:
        assert t["entry_i"] > t["signal_i"] and t["exit_i"] >= t["entry_i"]
        assert bars.index[t["entry_i"]].normalize() == bars.index[t["exit_i"]].normalize()     # intraday
        if t["stop"] is not None:
            assert t["side"] * (t["entry"] - t["stop"]) > 0 or (t["to_cost"] and t["stop"] == t["entry"])
        if t["reason"] in ("stoploss", "stoploss to cost"):
            assert t["exit"] == pytest.approx(t["stop"])
        if t["reason"] == "target":
            assert t["exit"] == pytest.approx(t["target"])
    trades = out["trades"]
    for a, b in zip(trades, trades[1:], strict=False):
        assert b["entry_i"] >= a["exit_i"]                                   # one at a time
    if plan.get("max_trades_day"):
        per_day = pd.Series([bars.index[t["entry_i"]].normalize() for t in trades]).value_counts()
        assert per_day.max() <= plan["max_trades_day"]


def test_stop_order_fills_at_level_or_gap():
    index = pd.bdate_range("2026-01-01", periods=40)
    close = np.r_[np.linspace(100, 90, 30), [91, 92, 96, 104, 106, 108, 109, 111, 112, 113]]
    bars = pd.DataFrame({"Open": close - 0.5, "High": close + 1, "Low": close - 1, "Close": close, "Volume": 1.0}, index=index)
    bars.loc[index[34], "Open"] = 107.0              # gaps over the order level
    spec = custom.validate({"name": "x", "entry": {"match": "all", "rules": [{"left": {"indicator": "close"}, "op": "crosses_above", "right": {"value": 95}}]},
                            "exit": {"match": "any", "rules": []},
                            "plan": {"entry": {"kind": "stop", "level": {"indicator": "high", "plus": 5}, "valid": 2},
                                     "stop": {"kind": "points", "value": 3}, "target": {"kind": "points", "value": 4}}})
    t = ruleplan.walk(bars, spec)["trades"][0]
    level = close[32] + 1 + 5
    assert t["signal_i"] == 32 and t["how"] in ("at the level", "gap past the level")
    assert t["entry"] == pytest.approx(level if t["how"] == "at the level" else bars["Open"].iloc[t["entry_i"]])
    assert t["stop"] == pytest.approx(t["entry"] - 3) and t["target"] == pytest.approx(t["entry"] + 4)


def test_backtest_runs_plan_both_sides_intraday_and_long_only_positional():
    bars = _intraday(days=25)
    spec = _spec(PLANS[1])
    strategy = custom.as_strategy("p", spec)
    assert strategy.engine is not None and strategy.describe()["own_levels"]
    params = BacktestParams(capital=1_000_000, intraday=True, trade_start="09:20", trade_end="15:00", square_off="15:15")
    result = run_strategy(bars, strategy, params=params)
    sides = {t["side"] for t in result["trades"]}
    assert sides == {"LONG", "SHORT"} and result["plan"]["long_trades"] + result["plan"]["short_trades"] == \
        len([t for t in result["trades"] if not t["open"]])
    assert result["metrics"]["trades"] >= 1
    pos = run_strategy(bars, strategy, params=BacktestParams(capital=1_000_000, intraday=True, positional=True))
    assert {t["side"] for t in pos["trades"]} <= {"LONG"} and any("cannot sell short" in n for n in pos["plan"]["notes"])
    with pytest.raises(ValueError, match="own stoploss and target"):
        run_strategy(bars, strategy, params=BacktestParams(intraday=True, stop_loss_pct=1))


@pytest.mark.parametrize("plan", PLANS)
def test_live_state_matches_backtest_walk(plan):
    """At every candle, the live reading (finished candles only) asks for exactly the entry the backtest made next."""
    bars = _intraday(days=15)
    spec = _spec(plan)
    window = ("09:20", "15:00", "15:15")
    full = ruleplan.walk(bars, spec, intraday=True, window=window)
    by_signal = {t["signal_i"]: t for t in full["trades"]}
    checked = 0
    for cut in range(80, len(bars) - 1):
        live = ruleplan.live_state(spec, bars.iloc[:cut + 1], intraday=True, window=window)
        p = live["pending"]
        if p and p["signal_i"] == cut:
            checked += 1
            if cut in by_signal:
                t = by_signal[cut]
                assert t["side"] == p["side"]
                if p["kind"] == "next_open":
                    stop, target, why = ruleplan.levels_for(spec, live, t["entry"])
                    assert not why and stop == pytest.approx(t["stop"]) and (target or 0) == pytest.approx(t["target"] or 0)
                else:
                    assert p["level"] == pytest.approx(full_level(spec, bars, t))
        if any(t["signal_i"] == cut for t in full["trades"]):
            assert p and p["signal_i"] == cut, f"live missed the signal at {bars.index[cut]}"
    assert checked


def full_level(spec, bars, t):
    sig = ruleplan.signals(spec, bars)
    return sig["entry_level"][t["side"]][t["signal_i"]]


def test_daily_plan_backtest():
    bars = _daily(400)
    spec = _spec({"entry": {"kind": "next_open"}, "stop": {"kind": "pct", "value": 3}, "target": {"kind": "r", "value": 2}},
                 short=False, exit_rules=[{"left": {"indicator": "close"}, "op": "crosses_below", "right": {"indicator": "sma", "params": {"period": 20}}}])
    result = run_strategy(bars, custom.as_strategy("d", spec), params=BacktestParams(capital=100000))
    reasons = set(result["metrics"]["exits"]["by_reason"])
    assert reasons & {"stoploss", "target", "exit rule", "open"}


# -- a stock algo running a plan, live (paper) ------------------------------------------------------------------------

def test_stock_algo_buys_the_order_level_and_exits_at_the_plan_stoploss(tmp_path, monkeypatch):
    import tradingagents.dataflows.config as config_module
    from desk.algo import AlgoEngine
    from desk.custom import CustomStrategies
    from tests.test_desk_mother_candle import _algo_env, ohlc
    from tests.test_desk_positional import make_desk
    from tests.test_desk_trading import Clock

    saved = _algo_env(tmp_path, monkeypatch)
    try:
        library = CustomStrategies(tmp_path / "custom.json")
        rule = [{"left": {"indicator": "close"}, "op": "crosses_above", "right": {"value": 101}}]
        strategy = library.save({"name": "Break 101", "entry": {"match": "all", "rules": rule},
                                 "plan": {"entry": {"kind": "stop", "level": {"indicator": "high"}, "valid": 2},
                                          "stop": {"kind": "points", "value": 3}, "target": {"kind": "r", "value": 2}}})
        flat = [(100.0, 100.5, 99.5, 100.0)] * 75
        history = pd.concat([ohlc("2026-11-12", flat), ohlc("2026-11-13", flat)])
        today = ohlc("2026-11-16", [(100, 100.5, 99.5, 100)] * 3 + [(100, 102.5, 99.8, 102)])     # 09:30 signal, high 102.5
        feed, clock = {"bars": pd.concat([history, today])}, Clock("2026-11-16 09:36")
        desk, prices = make_desk(tmp_path, clock, price={"p": 100.0})
        engine = AlgoEngine(desk, tmp_path / "algos.json", fetch=lambda s, interval="1d": feed["bars"], now=clock,
                            library=library)
        with pytest.raises(Exception, match="own stoploss and target"):
            engine.create({"name": "x", "symbol": "RELIANCE", "strategy": strategy["key"], "budget": 50_000,
                           "mode": "paper", "interval": "5m", "trade_type": "intraday",
                           "exits": {"unit": "pct", "stop_loss": 2, "target": 0}})
        algo_id = engine.create({"name": "Plan", "symbol": "RELIANCE", "strategy": strategy["key"], "budget": 50_000,
                                 "mode": "paper", "interval": "5m", "trade_type": "intraday"})["id"]
        engine.set_enabled(algo_id, True)

        def at(moment, price):
            clock.set(f"2026-11-16 {moment}")
            prices["p"] = price
            engine._retry_at.clear()
            engine.tick()
            return engine.get(algo_id)

        algo = at("09:36", 102.0)
        assert algo["position"] == 0 and algo["status"] == "Running: buy above ₹102.50"
        algo = at("09:37", 102.6)
        trade = algo["rp"]["trade"]
        assert algo["position"] > 0 and trade["stop"] == pytest.approx(99.6) and trade["target"] == pytest.approx(108.6)
        algo = at("09:38", 99.5)
        assert algo["position"] == 0 and any("stoploss ₹99.60" in e["message"] for e in algo["log"])
        algo = at("09:39", 103.0)                         # the same signal is not bought again
        assert algo["position"] == 0
    finally:
        config_module._config = saved
