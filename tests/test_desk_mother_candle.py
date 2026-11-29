"""Mother candle breakout: the setup, fills at the level, gaps, ambiguous candles, shorts, trend filter, parity."""

from __future__ import annotations

import pandas as pd
import pytest

from desk import mothercandle as mc
from desk.backtest import BacktestParams, run_strategy
from desk.strategies import STRATEGIES

BASE = {"min_size": 0.0, "big": 0.0, "wait": 5, "target": 1.5, "direction": 0, "trend": 0, "entry": 0,
        "min_inside": 1, "atr_period": 14}


def pad(n: int, start: float = 50.0) -> list:
    """Candles that each reach above the one before, so none is inside another: no setup forms."""
    return [(start + i + 0.5, start + i + 2, start + i, start + i + 1) for i in range(n)]


def frame(rows: list, intraday: bool = False, start: str = "2024-01-01 09:15") -> pd.DataFrame:
    index = (pd.date_range(start, periods=len(rows), freq="5min") if intraday
             else pd.bdate_range(start[:10], periods=len(rows)))
    return pd.DataFrame([{"Open": o, "High": h, "Low": low, "Close": c, "Volume": 1000} for o, h, low, c in rows],
                        index=index)


def run(rows, intraday=False, finer=None, positional=None, slippage=0.0, **over):
    params = BacktestParams(capital=1_000_000, slippage_bps=slippage, intraday=intraday,
                            positional=bool(positional) if positional is not None else not intraday,
                            trade_start="09:15", trade_end="23:00", square_off="23:30")
    return run_strategy(frame(rows, intraday), "mother_candle", {**BASE, **over}, params, finer=finer)


MOTHER = [(100, 110, 90, 105), (104, 108, 95, 100)]       # mother 90-110 (size 20), one inside candle


def after(n: int = 30, start: float = 145.0) -> list:
    return pad(n, start)


def test_buy_breakout_fills_at_the_level_and_takes_the_target():
    rows = pad(30) + MOTHER + [(101, 113, 99, 112), (112, 141, 111, 139)] + after()
    r = run(rows)
    t = r["trades"][0]
    assert t["side"] == "LONG" and t["entry_price"] == 110 and t["stop"] == 90 and t["target"] == 140
    assert t["exit"] == "target" and t["exit_price"] == 140 and t["how"] == "at the level"
    assert t["mother"] == frame(rows).index[30].strftime("%Y-%m-%d")
    assert r["mother"]["setups"] == 1 and r["mother"]["entries"] == 1


def test_gap_open_fills_at_the_open_and_gap_past_target_is_skipped():
    r = run(pad(30) + MOTHER + [(115, 118, 114, 117), (117, 160, 116, 150)] + after())
    assert r["trades"][0]["entry_price"] == 115 and r["trades"][0]["how"] == "opened above the level"
    r = run(pad(30) + MOTHER + [(145, 150, 144, 149)] + after(30, 150))
    assert r["trades"] == [] and r["mother"]["skipped"] == {"opened past the target": 1}


def test_held_candle_reaching_stop_and_target_takes_the_stop():
    rows = pad(30) + MOTHER + [(101, 112, 100, 111), (111, 141, 89, 120)] + after()
    t = run(rows)["trades"][0]
    assert t["exit"] == "stoploss" and t["exit_price"] == 90
    assert run(rows)["mother"]["assumed_stop_first"] == 1


def test_gap_through_the_stop_fills_at_the_open():
    t = run(pad(30) + MOTHER + [(101, 112, 100, 111), (80, 85, 78, 84)] + after(30, 90))["trades"][0]
    assert t["exit"] == "stoploss" and t["exit_price"] == 80


def test_entry_candle_that_also_reaches_the_stop_is_settled_on_finer_candles():
    rows = pad(30) + MOTHER + [(100, 111, 89, 110)] + after()          # crosses 110 and 90 in one candle
    plain = run(rows, direction=1)
    assert plain["trades"][0]["exit"] == "stoploss" and plain["mother"]["unresolved"]
    day = frame(rows).index[32]
    # The low came first (before the buy at 110), so the stoploss was never hit after the entry.
    finer = pd.DataFrame({"Open": [100, 92, 105], "High": [101, 106, 111], "Low": [89, 91, 104],
                          "Close": [92, 105, 110], "Volume": 1},
                         index=[day + pd.Timedelta(hours=9, minutes=15 + 5 * k) for k in range(3)])
    better = run(rows, direction=1, finer=finer)
    assert better["mother"]["settled_finer"] == 1 and not better["mother"]["unresolved"]
    assert better["trades"][0]["exit"] == "target" and better["trades"][0]["exit_price"] == 145.5   # gapped past it
    # The other order: up through 110 first, then down to 89. The finer candles confirm the stoploss.
    worse = finer.assign(Open=[100, 110, 95], High=[111, 110, 96], Low=[99, 94, 89], Close=[110, 95, 110])
    r = run(rows, direction=1, finer=worse)
    assert r["mother"]["settled_finer"] == 1 and r["trades"][0]["exit"] == "stoploss" and r["trades"][0]["exit_price"] == 90


def test_finer_candles_that_do_not_match_are_not_trusted():
    rows = pad(30) + MOTHER + [(100, 111, 89, 110)] + after()
    day = frame(rows).index[32]
    wrong = pd.DataFrame({"Open": [100], "High": [105], "Low": [99], "Close": [104], "Volume": 1},
                         index=[day + pd.Timedelta(hours=9, minutes=15)])
    r = run(rows, direction=1, finer=wrong)
    assert r["mother"]["settled_finer"] == 0 and r["trades"][0]["exit"] == "stoploss"


def test_sell_breakouts_are_skipped_on_delivery_and_traded_intraday():
    rows = pad(30) + MOTHER + [(99, 100, 88, 89), (89, 90, 59, 61)] + after(30, 20)
    r = run(rows)
    assert r["trades"] == [] and r["mother"]["sells_skipped_delivery"] == 1
    with pytest.raises(ValueError, match="cannot sell short"):
        run(rows, direction=2)
    r = run(rows, intraday=True)
    t = r["trades"][0]
    assert t["side"] == "SHORT" and t["entry_price"] == 90 and t["stop"] == 110 and t["target"] == 60
    assert t["exit"] == "target" and t["pnl"] > 0


def test_short_profit_and_charges_add_up():
    rows = pad(30) + MOTHER + [(99, 100, 88, 89), (89, 90, 59, 61)] + after(30, 20)
    r = run(rows, intraday=True, slippage=5)
    t = r["trades"][0]
    assert t["entry_price"] == pytest.approx(90 * (1 - 0.0005), abs=0.01)
    final = r["metrics"]["final_value"]
    assert final == pytest.approx(1_000_000 + sum(x["pnl"] for x in r["trades"]), abs=1.0)


def test_close_entry_waits_for_a_close_and_ignores_a_wick():
    rows = pad(30) + MOTHER + [(104, 112, 100, 106), (106, 112, 101, 111.5), (113, 120, 112, 118)] + after()
    r = run(rows, entry=1, direction=1)
    t = r["trades"][0]
    assert t["entry_price"] == 113 and t["how"] == "next open after the close"
    assert t["entry_date"] == frame(rows).index[34].strftime("%Y-%m-%d")


def test_the_breakout_must_come_in_time():
    rows = pad(30) + MOTHER + [(100, 105, 96, 101), (100, 106, 97, 101), (100, 107, 98, 101)] + [(101, 125, 100, 124)] + after()
    assert run(rows, wait=5)["trades"][0]["entry_price"] == 110
    assert run(rows, wait=4)["trades"] == []


def test_very_large_mother_moves_the_stop_to_its_middle():
    def calm(size):           # candles of range ``size`` that never sit inside each other
        return [(50 + i * 0.1, 50 + size / 2 + i * 0.1, 50 - size / 2 + i * 0.1, 50 + i * 0.1) for i in range(30)]

    rows = calm(1) + MOTHER + [(101, 113, 99, 112)] + after()
    t = run(rows, min_size=1.0, big=2.0)["trades"][0]
    assert t["stop"] == 100                                         # 20× the average: stoploss at the middle
    assert run(rows, min_size=1.0, big=0)["trades"][0]["stop"] == 90
    rows = calm(5) + MOTHER + [(101, 113, 99, 112)] + after()       # the mother is about 4× the average
    assert run(rows, min_size=3.0, big=5.0)["trades"][0]["stop"] == 90
    assert run(rows, min_size=4.5)["trades"] == []


def test_no_lookahead_trades_do_not_change_when_later_candles_do():
    import numpy as np

    rng = np.random.default_rng(3)
    price, rows = 100.0, []
    for _ in range(400):
        o = price
        c = o * (1 + rng.normal(0, 0.012))
        rows.append((o, max(o, c) * (1 + abs(rng.normal(0, 0.006))), min(o, c) * (1 - abs(rng.normal(0, 0.006))), c))
        price = c
    full = run(rows, min_size=0.8, big=2.0, trend=0)
    cut = run(rows[:300], min_size=0.8, big=2.0, trend=0)
    last = frame(rows).index[299].strftime("%Y-%m-%d")
    done = [t for t in full["trades"] if t["exit_date"] and t["exit_date"] <= last]
    assert done == [t for t in cut["trades"] if not t["open"]]
    assert full["mother"]["setups"] > 5


def wave(n: int, slope: float, start: float = 200.0, amp: float = 25.0, period: int = 30) -> list:
    """Day candles rising (slope > 0) or falling in waves, so swings form and the structure trend is set."""
    import math

    rows, prev = [], start
    for t in range(n):
        c = start + slope * t + amp * math.sin(2 * math.pi * t / period)
        rows.append((prev, max(prev, c) + 1, min(prev, c) - 1, c))
        prev = c
    return rows


def test_trend_filter_is_the_weekly_market_structure_of_finished_weeks():
    from desk import structure

    bars = frame(wave(300, 0.6))
    side = mc.trend(bars, intraday=False)
    assert side[-2] == 1 and side[0] == 0
    weeks = mc.bigger_candles(bars, intraday=False)
    after_week = dict(zip(weeks.index.to_period("W"), structure.trend_series(weeks), strict=True))
    word = {"up": 1, "down": -1, None: 0}
    for k, day in enumerate(bars.index):
        before = day.to_period("W") - 1                     # the week before this day's week
        assert side[k] == word[after_week.get(before)]
    assert mc.trend(frame(wave(300, -0.6)), intraday=False)[-2] == -1


def test_trend_filter_never_reads_the_bigger_candle_it_is_part_of():
    bars = frame(wave(300, 0.6))
    side = mc.trend(bars, intraday=False)
    week = bars.index.to_period("W")
    this_week = week == week[-1]
    changed = bars.copy()
    changed.loc[this_week, ["Open", "High", "Low", "Close"]] = 1.0      # a crash this week: no effect on this week
    assert (mc.trend(changed, False)[:-1][this_week] == side[:-1][this_week]).all()
    # A candle in the next week (``after``) reads the week that has now finished.
    from desk import structure

    nxt = bars.index[-1] + pd.Timedelta(days=7)
    for candles in (bars, changed):
        finished = structure.trend_series(mc.bigger_candles(candles, False)).iloc[-1]
        assert mc.trend(candles, False, after=nxt)[-1] == {"up": 1, "down": -1, None: 0}[finished]


def test_intraday_trend_reads_yesterdays_daily_structure_from_day_candles():
    from desk import structure

    days = frame(wave(300, -0.6, start=400))
    last = days.index[-1]
    today = pd.date_range(f"{last:%Y-%m-%d} 09:15", periods=20, freq="5min")
    bars = pd.DataFrame({"Open": 100.0, "High": 101.0, "Low": 99.0, "Close": 100.5, "Volume": 1}, index=today)
    expected = {"up": 1, "down": -1, None: 0}[structure.trend_series(days.iloc[:-1]).iloc[-1]]
    side = mc.trend(bars, intraday=True, bigger=days)
    assert expected == -1 and (side == expected).all()
    # Today's own day candle (still forming) is never read.
    wild = days.copy()
    wild.iloc[-1] = [9999.0, 9999.0, 9998.0, 9999.0, 1]
    assert (mc.trend(bars, intraday=True, bigger=wild) == side).all()
    # Without day candles the days are built from the bars: one day only, so no trend yet.
    assert (mc.trend(bars, intraday=True) == 0).all()


def test_trend_filter_blocks_a_buy_against_a_downtrend():
    down = wave(260, -0.6, start=400)
    base = down[-1][3]
    mother = [(base, base + 20, base - 20, base + 5), (base + 4, base + 8, base - 5, base)]
    rows = down + mother + [(base + 1, base + 23, base - 1, base + 22)] + pad(30, base + 40)
    day = frame(rows).index[len(down)].strftime("%Y-%m-%d")
    assert [t for t in run(rows, trend=0)["trades"] if t["mother"] == day and t["side"] == "LONG"]
    blocked = run(rows, trend=1)
    assert not [t for t in blocked["trades"] if t["mother"] == day]
    assert blocked["mother"]["against_trend"] >= 1
    assert all(t["side"] == "SHORT" for t in blocked["trades"])          # only sells, with the downtrend


def test_intraday_setup_does_not_carry_into_the_next_session():
    day1 = pad(20) + MOTHER
    rows = day1 + [(101, 125, 100, 124)] + after(20)
    idx = list(pd.date_range("2024-01-01 09:15", periods=len(day1), freq="5min")) + \
        list(pd.date_range("2024-01-02 09:15", periods=len(rows) - len(day1), freq="5min"))
    bars = pd.DataFrame([{"Open": o, "High": h, "Low": low, "Close": c, "Volume": 1} for o, h, low, c in rows],
                        index=pd.DatetimeIndex(idx))
    params = BacktestParams(capital=1_000_000, slippage_bps=0, intraday=True, trade_start="09:15",
                            trade_end="23:00", square_off="23:30")
    assert run_strategy(bars, "mother_candle", BASE, params)["trades"] == []
    same = frame(rows, intraday=True)
    assert run_strategy(same, "mother_candle", BASE, params)["trades"]


def test_live_plan_gives_the_backtest_levels():
    rows = pad(30) + MOTHER
    plan = mc.live_plan(frame(rows), BASE, intraday=False)
    assert plan["state"] == "armed" and plan["high"] == 110 and plan["low"] == 90
    assert plan["buy"] == {"stop": 90, "target": 140} and plan["sell"] == {"stop": 110, "target": 60}
    assert plan["candles_left"] == 4
    rows += [(104, 112, 100, 111)]
    assert mc.live_plan(frame(rows), BASE, intraday=False)["state"] == "none"     # the break ended it
    close_plan = mc.live_plan(frame(pad(30) + MOTHER + [(104, 112, 100, 111)]), {**BASE, "entry": 1}, False)
    assert close_plan["state"] == "breakout" and close_plan["go"] == 1


def test_it_refuses_other_exits_and_other_engines():
    rows = pad(30) + MOTHER + after()
    params = BacktestParams(capital=1_000_000, stop_loss_pct=5)
    with pytest.raises(ValueError, match="own stoploss and target"):
        run_strategy(frame(rows), "mother_candle", BASE, params)
    with pytest.raises(ValueError, match="stock backtest and in stock algos"):
        STRATEGIES["mother_candle"].positions(frame(rows), BASE)
    with pytest.raises(ValueError, match="must be one of"):
        STRATEGIES["mother_candle"].resolve({"direction": 1.5})


# -- live algos --------------------------------------------------------------------------------------------------

def _algo_env(tmp_path, monkeypatch):
    import copy

    import tradingagents.dataflows.config as config_module

    pytest.importorskip("fastapi")
    pytest.importorskip("mcp")
    monkeypatch.setenv("BHARAT_DESK_HOME", str(tmp_path / "desk"))
    saved = copy.deepcopy(config_module._config)
    config_module.set_config({"default_exchange": "NSE"})
    return saved


def ohlc(day, rows, step=5, start="09:15"):
    h0, m0 = (int(x) for x in start.split(":"))
    index = pd.DatetimeIndex([pd.Timestamp(day) + pd.Timedelta(hours=h0, minutes=m0 + step * k) for k in range(len(rows))])
    return pd.DataFrame([{"Open": o, "High": h, "Low": low, "Close": c, "Volume": 1000.0} for o, h, low, c in rows],
                        index=index)


MOTHER_SPEC = {"name": "Mother", "symbol": "RELIANCE", "strategy": "mother_candle",
               "strategy_params": {**BASE, "direction": 1}, "budget": 50_000, "mode": "paper", "interval": "5m",
               "trade_type": "intraday"}


def test_an_intraday_mother_algo_buys_the_break_at_the_live_price_and_stops_out_once(tmp_path, monkeypatch):
    import tradingagents.dataflows.config as config_module
    from tests.test_desk_positional import engine_for
    from tests.test_desk_trading import Clock

    saved = _algo_env(tmp_path, monkeypatch)
    try:
        flat = [(100.0, 100.0, 100.0, 100.0)] * 75
        history = pd.concat([ohlc("2026-11-12", flat), ohlc("2026-11-13", flat)])
        today = ohlc("2026-11-16", [(100, 100, 100, 100)] * 3 + [(100, 104, 96, 101), (101, 103, 97, 100)])
        feed, clock = {"bars": pd.concat([history, today])}, Clock("2026-11-16 09:41")
        engine, prices = engine_for(tmp_path, feed, clock)
        with pytest.raises(Exception, match="buys only"):
            engine.create({**MOTHER_SPEC, "name": "Both", "strategy_params": BASE})
        with pytest.raises(Exception, match="own stoploss and target"):
            engine.create({**MOTHER_SPEC, "name": "Pct", "exits": {"unit": "pct", "stop_loss": 2, "target": 0}})
        algo_id = engine.create(MOTHER_SPEC)["id"]
        engine.set_enabled(algo_id, True)

        def at(moment, price):
            clock.set(f"2026-11-16 {moment}")
            prices["p"] = price
            engine._retry_at.clear()
            engine.tick()
            return engine.get(algo_id)

        algo = at("09:41", 103.0)
        assert algo["position"] == 0 and algo["status"] == "Running: buy above ₹104.00"
        algo = at("09:42", 104.5)
        assert algo["position"] > 0 and algo["mc"]["trade"] == {"stop": 96.0, "target": 116.0,
                                                                "mother": "2026-11-16 09:30", "level": 104.0}
        assert algo["product"] == "MIS"
        algo = at("09:43", 95.5)
        assert algo["position"] == 0 and any("stoploss ₹96.00" in e["message"] for e in algo["log"])
        algo = at("09:44", 105.0)                                    # the same mother candle is not bought again
        assert algo["position"] == 0
    finally:
        config_module._config = saved


@pytest.mark.parametrize("slope, buys", [(0.6, True), (-0.6, False)])
def test_an_intraday_mother_algo_takes_the_bigger_trend_from_day_candles(tmp_path, monkeypatch, slope, buys):
    import tradingagents.dataflows.config as config_module
    from desk.algo import AlgoEngine
    from tests.test_desk_positional import make_desk
    from tests.test_desk_trading import Clock

    saved = _algo_env(tmp_path, monkeypatch)
    try:
        flat = [(100.0, 100.0, 100.0, 100.0)] * 75
        intraday = pd.concat([ohlc("2026-11-12", flat), ohlc("2026-11-13", flat),
                              ohlc("2026-11-16", [(100, 100, 100, 100)] * 3 + [(100, 104, 96, 101), (101, 103, 97, 100)])])
        days = pd.DataFrame([{"Open": o, "High": h, "Low": low, "Close": c, "Volume": 1.0}
                             for o, h, low, c in wave(300, slope)], index=pd.bdate_range(end="2026-11-13", periods=300))
        asked = []

        def fetch(symbol, interval="1d"):
            asked.append(interval)
            return days if interval == "1d" else intraday

        clock = Clock("2026-11-16 09:41")
        desk, prices = make_desk(tmp_path, clock, price={"p": 100.0})
        engine = AlgoEngine(desk, tmp_path / "algos.json", fetch=fetch, now=clock)
        algo_id = engine.create({**MOTHER_SPEC, "strategy_params": {**BASE, "direction": 1, "trend": 1}})["id"]
        engine.set_enabled(algo_id, True)
        prices["p"] = 104.5
        engine.tick()
        algo = engine.get(algo_id)
        assert "1d" in asked and "Yahoo day candles" in algo["mc"]["plan"]["trend_from"]
        assert algo["mc"]["plan"]["trend"] == (1 if slope > 0 else -1)
        if buys:
            assert algo["position"] > 0
        else:
            assert algo["position"] == 0 and algo["status"] == "Running: bigger trend not up"
    finally:
        config_module._config = saved


def test_a_daily_mother_algo_reads_finished_days_and_protects_with_a_gtt(tmp_path, monkeypatch):
    import tradingagents.dataflows.config as config_module
    from tests.test_desk_positional import engine_for
    from tests.test_desk_trading import Clock

    saved = _algo_env(tmp_path, monkeypatch)
    try:
        days = pd.bdate_range(end="2026-11-16", periods=42)
        rows = pad(40) + MOTHER
        bars = pd.DataFrame([{"Open": o, "High": h, "Low": low, "Close": c, "Volume": 1} for o, h, low, c in rows],
                            index=days)
        feed, clock = {"bars": bars}, Clock("2026-11-17 10:00")
        engine, prices = engine_for(tmp_path, feed, clock)
        spec = {**MOTHER_SPEC, "name": "Daily", "interval": "1d", "trade_type": "positional"}
        algo_id = engine.create(spec)["id"]
        engine.set_enabled(algo_id, True)
        prices["p"] = 111.0
        engine.tick()
        algo = engine.get(algo_id)
        assert algo["position"] > 0 and algo["product"] == "CNC"
        gtt = engine.desk.paper.gtt(algo["protect"])
        assert gtt["stop"] == 90 and gtt["target"] == 140
        assert algo["mc"]["plan"]["source"] == "Yahoo"
    finally:
        config_module._config = saved


def test_the_backtest_api_warms_up_before_the_start_and_exports(tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from desk.server import create_app
    from desk.settings import Settings
    from tests.test_desk_trading import daily

    app = create_app(settings=Settings(tmp_path / "settings.json"), token="t0ken", fetch=lambda s, interval="1d": daily(800))
    with TestClient(app, headers={"X-Desk-Token": "t0ken"}) as client:
        listed = {s["key"]: s for s in client.get("/api/strategies").json()["strategies"]}
        assert listed["mother_candle"]["own_levels"] and listed["mother_candle"]["params"][4]["choices"][1] == [1, "Buy breakouts only"]
        body = {"symbol": "RELIANCE", "start": "2025-01-01", "end": "2026-06-30", "strategy": "mother_candle",
                "strategy_params": {"trend": 1, "min_size": 0.8}, "capital": 200_000, "interval": "1d"}
        res = client.post("/api/backtest/strategy", json=body)
        assert res.status_code == 200, res.text
        r = res.json()
        assert r["period"]["start"] >= "2025-01-01" and r["equity"][0][0] >= "2025-01-01"
        assert all(t["entry_date"] >= "2025-01-01" for t in r["trades"])
        assert "warm up" in r["data_note"] and r["mother"]["setups"] > 0
        assert r["mother"]["finer"]["interval"] == "5m"
        assert all(t["side"] == "LONG" for t in r["trades"])        # delivery: no shorts
        refused = client.post("/api/backtest/strategy", json={**body, "exits": {"unit": "pct", "stop_loss": 3}})
        assert refused.status_code == 400 and "own stoploss and target" in refused.text
        book = client.post("/api/backtest/export.xlsx", json={"result": {**r, "symbol": "RELIANCE"}, "checks": [], "notes": []})
        assert book.status_code == 200 and book.content[:2] == b"PK"


def test_the_intraday_backtest_api_reads_the_bigger_trend_on_day_candles(tmp_path):
    pytest.importorskip("fastapi")
    import numpy as np
    from fastapi.testclient import TestClient

    from desk.server import create_app
    from desk.settings import Settings

    end = pd.Timestamp.now().normalize() - pd.Timedelta(days=1)
    sessions = pd.bdate_range(end=end, periods=20)
    rng = np.random.default_rng(1)
    parts = []
    for d in sessions:
        c = 100 + np.cumsum(rng.normal(0, 0.4, 75))
        o = np.r_[c[0], c[:-1]]
        parts.append(pd.DataFrame({"Open": o, "High": np.maximum(o, c) + 0.3, "Low": np.minimum(o, c) - 0.3, "Close": c,
                                   "Volume": 1000.0},
                                  index=pd.date_range(d + pd.Timedelta(hours=9, minutes=15), periods=75, freq="5min")))
    intraday = pd.concat(parts)
    days = pd.DataFrame([{"Open": o, "High": h, "Low": low, "Close": c, "Volume": 1.0} for o, h, low, c in wave(400, 0.6)],
                        index=pd.bdate_range(end=end, periods=400))
    app = create_app(settings=Settings(tmp_path / "settings.json"), token="t0ken",
                     fetch=lambda s, interval="1d": days if interval == "1d" else intraday)
    body = {"symbol": "RELIANCE", "start": sessions[5].strftime("%Y-%m-%d"), "end": end.strftime("%Y-%m-%d"),
            "strategy": "mother_candle", "strategy_params": {"trend": 1, "min_size": 0.5}, "capital": 200_000,
            "interval": "5m", "trade_type": "intraday"}
    with TestClient(app, headers={"X-Desk-Token": "t0ken"}) as client:
        res = client.post("/api/backtest/strategy", json=body)
        assert res.status_code == 200, res.text
        r = res.json()
        off = client.post("/api/backtest/strategy", json={**body, "strategy_params": {"trend": 0, "min_size": 0.5}}).json()
    assert any("daily market structure" in n and "Yahoo" in n for n in r["mother"]["notes"])
    # Rising day candles: the daily trend is up, so sell breakouts are not taken; without the filter they are.
    assert r["trades"] and all(t["side"] == "LONG" for t in r["trades"]) and r["mother"]["against_trend"] > 0
    assert any(t["side"] == "SHORT" for t in off["trades"])
