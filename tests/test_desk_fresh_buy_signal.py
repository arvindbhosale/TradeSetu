"""Algos and backtests buy only on a fresh buy signal, never into a crossover that happened candles or days ago."""

import copy

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("mcp")

import tradingagents.dataflows.config as config_module
from desk.algo import AlgoEngine, AlgoError
from desk.backtest import BacktestParams, run_strategy
from desk.strategies import STRATEGIES, late_entry_check, run_starts, signal_start
from tests.test_desk_trading import Clock, candles_for, flat, make_desk

DOWN = [100.0] * 30 + [90.0] * 8          # daily: fast SMA below the slow one, flat
CROSS = DOWN + [120.0]                    # crosses above on the newest candle


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("BHARAT_DESK_HOME", str(tmp_path / "desk"))
    saved = copy.deepcopy(config_module._config)
    config_module.set_config({"default_exchange": "NSE"})
    yield
    config_module._config = saved


def engine_for(tmp_path, feed, clock, path=None, **settings):
    desk, prices = make_desk(tmp_path, clock, price={"p": 100.0}, **settings)
    engine = AlgoEngine(desk, path or tmp_path / "algos.json", fetch=lambda s, interval="1d": feed["bars"], now=clock)
    return engine, prices


# -- the helpers both the backtest and the algos use -------------------------------------------------------------

def test_signal_start_finds_where_the_buy_began():
    target = np.array([0, 1, 1, 0, 1, 1, 1])
    starts = run_starts(target > 0)
    assert starts.tolist() == [-1, 1, 1, -1, 4, 4, 4]
    assert signal_start(starts, 6) == 4 and signal_start(starts, 3) == -1
    # Intraday: a signal from an earlier session (it began on bar 4, today starts at bar 5) is not taken ...
    assert signal_start(starts, 6, None, 5) == -1
    # ... unless the strategy's own buy rules hold again today: then it counts from where they began today.
    fresh = run_starts(np.array([0, 1, 1, 0, 1, 1, 1], bool))
    assert signal_start(starts, 6, fresh, 5) == 5
    assert late_entry_check(0, 0, 1.0, 100.0, 150.0) is None             # on the signal candle: any price
    assert late_entry_check(1, 0, 1.0, 100.0, 100.0) == "old"
    assert late_entry_check(2, 2, 1.0, 100.0, 100.9) is None
    assert late_entry_check(2, 2, 1.0, 100.0, 101.5) == "ran"
    assert late_entry_check(-1, 5, 1.0, 100.0, 100.0) == "none"


# -- the reported case: an EMA crossover algo on hourly candles started days after the cross -----------------------

def hourly(day, closes):
    return candles_for(day, closes, step=60)


def test_an_hourly_ema_algo_started_after_the_cross_waits_for_the_next_one(tmp_path):
    # The fast EMA crossed above the slow one on Thursday; by Monday the strategy has said "buy" for days.
    history = pd.concat([hourly("2026-11-10", [100.0] * 7), hourly("2026-11-11", [100.0] * 7),
                         hourly("2026-11-12", [100.0, 110.0] + [110.0] * 5), hourly("2026-11-13", [111.0] * 7)])
    feed, clock = {"bars": pd.concat([history, hourly("2026-11-16", [112.0])])}, Clock("2026-11-16 10:16")
    engine, prices = engine_for(tmp_path, feed, clock, enforce_trade_window=False)
    prices["p"] = 112.0
    spec = {"name": "Maruti EMA", "symbol": "MARUTI", "strategy": "ema_cross", "strategy_params": {"fast": 2, "slow": 5},
            "budget": 50_000, "mode": "paper", "interval": "1h", "trade_type": "positional"}
    algo_id = engine.create(spec)["id"]
    engine.set_enabled(algo_id, True)
    engine.tick()
    algo = engine.get(algo_id)
    assert algo["position"] == 0 and algo["status"] == "Running: waiting for a new buy signal"
    assert not engine.desk.journal_rows()
    said = [e["message"] for e in algo["log"] if "not a new buy signal" in e["message"]]
    assert len(said) == 1 and "2026-11-12 10:15" in said[0]

    def at(moment, closes, price):
        clock.set(f"2026-11-16 {moment}")
        feed["bars"] = pd.concat([history, hourly("2026-11-16", closes)])
        prices["p"] = price
        engine._retry_at.clear()
        engine.tick()
        return engine.get(algo_id)

    algo = at("11:16", [112.0, 112.5], 112.5)                 # still the old signal: no buy, said only once
    assert algo["position"] == 0
    assert len([e for e in algo["log"] if "not a new buy signal" in e["message"]]) == 1
    algo = at("12:16", [112.0, 112.5, 90.0], 90.0)            # the fast EMA falls below: flat
    assert algo["position"] == 0 and algo["last_signal"]["target"] == 0
    algo = at("13:16", [112.0, 112.5, 90.0, 120.0], 120.0)    # a new cross on the newest candle: buy
    assert algo["position"] > 0
    assert [r["side"] for r in engine.desk.journal_rows()] == ["BUY"]


def test_a_restarted_desk_does_not_buy_the_same_signal_twice(tmp_path):
    feed, clock = {"bars": flat(DOWN, "2026-11-16")}, Clock("2026-11-16 16:00")
    engine, prices = engine_for(tmp_path, feed, clock, enforce_trade_window=False)
    algo_id = engine.create({"name": "Rel", "symbol": "RELIANCE", "strategy": "sma_cross",
                             "strategy_params": {"fast": 3, "slow": 10}, "budget": 25_000, "mode": "paper"})["id"]
    engine.set_enabled(algo_id, True)
    engine.tick()
    clock.set("2026-11-17 16:00")
    feed["bars"], prices["p"] = flat(CROSS, "2026-11-17"), 120.0
    engine.tick()
    bought = engine.get(algo_id)["position"]
    assert bought > 0
    engine.set_enabled(algo_id, False)
    engine.forget_position(algo_id)                            # say the shares were sold by hand
    engine.set_enabled(algo_id, True)
    again = AlgoEngine(engine.desk, tmp_path / "algos.json", fetch=lambda s, interval="1d": feed["bars"], now=clock)
    again.tick()                                               # the same day, after a restart
    clock.set("2026-11-18 16:00")
    feed["bars"] = flat(CROSS + [121.0], "2026-11-18")
    again.tick()                                               # the next day: still long, but not a new signal
    algo = again.get(algo_id)
    assert algo["position"] == 0 and "new buy signal" in algo["status"]
    assert [r["side"] for r in again.desk.journal_rows()] == ["BUY"]


# -- daily candles: a missed signal, and buying late ---------------------------------------------------------------

def daily_algo(tmp_path, **changes):
    feed, clock = {"bars": flat(DOWN, "2026-11-16")}, Clock("2026-11-16 16:00")
    engine, prices = engine_for(tmp_path, feed, clock, enforce_trade_window=False)
    algo_id = engine.create({"name": "Rel", "symbol": "RELIANCE", "strategy": "sma_cross",
                             "strategy_params": {"fast": 3, "slow": 10}, "budget": 25_000, "mode": "paper",
                             **changes})["id"]
    engine.set_enabled(algo_id, True)
    engine.tick()
    # The cross happens on Tuesday, but the desk was off; it next runs on Wednesday evening.
    clock.set("2026-11-18 16:00")
    return engine, prices, feed, algo_id


def test_a_signal_missed_while_the_desk_was_off_is_not_bought_late(tmp_path):
    engine, prices, feed, algo_id = daily_algo(tmp_path)
    feed["bars"], prices["p"] = flat(CROSS + [120.5], "2026-11-18"), 120.5
    engine.tick()
    algo = engine.get(algo_id)
    assert algo["position"] == 0 and algo["queued"] is None and "new buy signal" in algo["status"]


def test_buy_late_takes_a_signal_a_candle_old_unless_the_price_ran_away(tmp_path):
    engine, prices, feed, algo_id = daily_algo(tmp_path, late_candles=1, late_max_pct=1)
    feed["bars"], prices["p"] = flat(CROSS + [120.5], "2026-11-18"), 120.5     # 0.4% past the signal close
    engine.tick()
    assert engine.get(algo_id)["position"] > 0

    (tmp_path / "b").mkdir()
    engine2, prices2, feed2, other = daily_algo(tmp_path / "b", late_candles=1, late_max_pct=1)
    feed2["bars"], prices2["p"] = flat(CROSS + [123.0], "2026-11-18"), 123.0   # 2.5% past it: too far
    engine2.tick()
    algo = engine2.get(other)
    assert algo["position"] == 0 and any("late buy not taken" in e["message"] for e in algo["log"])


def test_buy_late_is_checked(tmp_path):
    engine, _ = engine_for(tmp_path, {"bars": flat(DOWN, "2026-11-16")}, Clock("2026-11-16 16:00"))
    base = {"name": "Rel", "symbol": "RELIANCE", "strategy": "sma_cross", "budget": 25_000, "mode": "paper"}
    for bad in ({"late_candles": 21}, {"late_candles": 1.5}, {"late_max_pct": 0}, {"late_max_pct": 25}):
        with pytest.raises(AlgoError):
            engine.create({**base, **bad})
    with pytest.raises(ValueError):
        BacktestParams(late_candles=-1).validate()


# -- positional on intraday candles: a cross on the day's last candle ----------------------------------------------

def test_a_cross_on_the_last_candle_of_the_day_is_bought_after_the_next_open(tmp_path):
    history = pd.concat([candles_for(d, [100.0] * 75) for d in ("2026-11-12", "2026-11-13")])
    friday = candles_for("2026-11-13", [100.0] * 74 + [110.0])                 # crosses on the 15:25 candle
    history = pd.concat([history[history.index.normalize() < pd.Timestamp("2026-11-13")], friday])
    feed, clock = {"bars": pd.concat([history, candles_for("2026-11-16", [110.5])])}, Clock("2026-11-16 09:21")
    engine, prices = engine_for(tmp_path, feed, clock, enforce_trade_window=False)
    prices["p"] = 110.5
    algo_id = engine.create({"name": "Swing", "symbol": "RELIANCE", "strategy": "ema_cross",
                             "strategy_params": {"fast": 2, "slow": 5}, "budget": 50_000, "mode": "paper",
                             "interval": "5m", "trade_type": "positional"})["id"]
    engine.set_enabled(algo_id, True)
    engine.tick()
    assert engine.get(algo_id)["position"] > 0          # the backtest buys at Monday's open; the algo at once after


# -- the backtest follows the same rule ----------------------------------------------------------------------------

def intraday_bars(days):
    return pd.concat([candles_for(day, closes) for day, closes in days])


def test_an_intraday_backtest_does_not_rejoin_yesterdays_crossover():
    # Monday's cross is squared off; Tuesday the fast EMA is still above, but there is no new cross.
    bars = intraday_bars([("2026-11-16", [100.0] * 10 + [110.0] * 65), ("2026-11-17", [111.0] * 75)])
    params = BacktestParams(capital=1_000_000, intraday=True, trade_start="09:15", trade_end="15:00",
                            square_off="15:15", slippage_bps=0)
    trades = run_strategy(bars, STRATEGIES["ema_cross"], {"fast": 2, "slow": 5}, params)["trades"]
    assert [t["entry_date"][:10] for t in trades] == ["2026-11-16"]


def test_a_backtest_buys_late_only_when_asked_and_counts_from_the_window():
    # The cross is on the 09:20 candle; the window opens at 09:30. Candles before the window do not count.
    bars = intraday_bars([("2026-11-16", [100.0] * 30), ("2026-11-17", [100.0, 108.0] + [108.2] * 73)])
    base = {"capital": 1_000_000, "intraday": True, "trade_start": "09:30", "trade_end": "15:00",
            "square_off": "15:15", "slippage_bps": 0}
    trades = run_strategy(bars, STRATEGIES["ema_cross"], {"fast": 2, "slow": 5}, BacktestParams(**base))["trades"]
    assert [t["entry_date"] for t in trades] == ["2026-11-17 09:30"]
    late = BacktestParams(**base, late_candles=2, late_max_pct=1, positional=True)
    trades = run_strategy(bars, STRATEGIES["ema_cross"], {"fast": 2, "slow": 5}, late)["trades"]
    assert [t["entry_date"] for t in trades] == ["2026-11-17 09:25"]      # positional: no window, the next open
