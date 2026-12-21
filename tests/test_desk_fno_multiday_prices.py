"""Positional option algos held over several days with an exit weekday (enter Tuesday 15:16, exit Friday 15:15), and
legs picked by their price or entered only inside a price range (paper, on the test prices)."""

from datetime import date

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("mcp")

from desk import optstrat
from desk.algo import AlgoError

from .test_desk_fno_algos import NEAR, NEXT, Clock, journal, setup, symbol

pytestmark = pytest.mark.unit

# Sell 1 next-weekly put priced near ₹50, buy 2 puts of the expiry after priced near ₹25 (a put calendar).
CALENDAR = {"name": "Put calendar", "kind": "structure", "structure": "custom", "underlying": "NIFTY",
            "expiry_kind": "weekly", "schedule": "positional", "entry_time": "15:16", "exit_time": "15:15",
            "exit_weekday": 4, "weekdays": [1], "lots": 1, "mode": "paper",
            "legs": [{"side": "SELL", "type": "PE", "strikes": 0, "lots": 1, "expiry": "w1", "premium": 50},
                     {"side": "BUY", "type": "PE", "strikes": 0, "lots": 2, "expiry": "w2", "premium": 25}]}


def test_exit_day_is_the_next_such_weekday_and_steps_back_over_a_holiday():
    tue = date(2026, 11, 17)
    assert optstrat.exit_day(tue, 4, lambda d: d.weekday() < 5) == date(2026, 11, 20)
    assert optstrat.exit_day(date(2026, 11, 20), 4, lambda d: d.weekday() < 5) == date(2026, 11, 27)
    holiday = {date(2026, 11, 20)}
    assert optstrat.exit_day(tue, 4, lambda d: d.weekday() < 5 and d not in holiday) == date(2026, 11, 19)
    # Wednesday exit, Wednesday a holiday: no trading day left after Tuesday's entry, so the next one (Thursday).
    assert optstrat.exit_day(tue, 2, lambda d: d.weekday() < 5 and d != date(2026, 11, 18)) == date(2026, 11, 19)


def test_nearest_price_picks_the_strike_priced_closest():
    assert optstrat.nearest_price([(0, 120), (-5, 57.5), (-6, 45), (-7, 32.5)], 50) == -6
    assert optstrat.nearest_price([(0, None), (-1, 0)], 50) is None


def test_positional_entry_after_the_exit_time_is_allowed_and_bad_choices_refused(tmp_path):
    engine, _, _ = setup(tmp_path, Clock("2026-11-17 09:00"))
    algo = engine.create(CALENDAR)
    assert algo["entry_time"] == "15:16" and algo["exit_time"] == "15:15" and algo["exit_weekday"] == 4
    assert "PE priced ~₹50" in algo["legs_text"] and "2× PE priced ~₹25" in algo["legs_text"]
    assert engine.entry_until(algo) == "15:29"
    with pytest.raises(AlgoError, match="before the exit time"):
        engine.create({**CALENDAR, "name": "Intraday", "schedule": "intraday"})
    with pytest.raises(AlgoError, match="positional option strategies"):
        engine.create({**CALENDAR, "name": "Night", "schedule": "overnight", "entry_time": "15:16"})
    with pytest.raises(AlgoError, match="price in ₹"):
        engine.create({**CALENDAR, "name": "Bad", "legs": [{**CALENDAR["legs"][0], "premium": -5}, CALENDAR["legs"][1]]})
    with pytest.raises(AlgoError, match="above the highest"):
        engine.create({**CALENDAR, "name": "Bad2", "legs": [{**CALENDAR["legs"][0], "price_min": 60, "price_max": 40},
                                                            CALENDAR["legs"][1]]})


def test_a_tuesday_calendar_enters_after_the_exit_time_and_leaves_on_friday(tmp_path):
    clock = Clock("2026-11-17 15:10")
    engine, desk, _ = setup(tmp_path, clock, enforce_trade_window=False)
    algo = engine.create(CALENDAR)
    engine.set_enabled(algo["id"], True)
    assert engine.evaluate(algo["id"])["algo"]["book"] is None                  # before 15:16
    clock.set("2026-11-17 15:16")
    out = engine.evaluate(algo["id"])
    legs = out["algo"]["book"]["legs"]
    # Test prices: a put 300 below the money is ₹45, 250 below ₹57.5: ₹50 picks 24700; ₹25 is 24600 exactly.
    assert [(g["tradingsymbol"], g["open_qty"]) for g in legs] == [(symbol(NEAR, 24700, "PE"), 65),
                                                                   (symbol(NEXT, 24600, "PE"), 130)]
    for day in ("2026-11-18 10:00", "2026-11-19 15:20", "2026-11-20 15:14"):
        clock.set(day)
        assert engine.evaluate(algo["id"])["algo"]["book"] is not None, day
    clock.set("2026-11-20 15:15")
    out = engine.evaluate(algo["id"])
    assert out["algo"]["book"] is None
    assert out["algo"]["history"][-1]["reason"] == "exit day: Friday 15:15"
    assert len(journal(desk)) == 4


def test_a_leg_outside_its_price_range_holds_the_entry_until_it_comes_in(tmp_path):
    clock = Clock("2026-11-17 15:16")
    engine, _, prices = setup(tmp_path, clock, enforce_trade_window=False)
    legs = [{**CALENDAR["legs"][0], "premium": 0, "strikes": -6, "price_min": 60}, CALENDAR["legs"][1]]
    algo = engine.create({**CALENDAR, "legs": legs})
    engine.set_enabled(algo["id"], True)
    out = engine.evaluate(algo["id"])
    assert out["algo"]["book"] is None and "below its ₹60 entry price" in out["status"]
    prices.override[f"NFO:{symbol(NEAR, 24700, 'PE')}"] = 62.0
    clock.set("2026-11-17 15:18")
    out = engine.evaluate(algo["id"])
    assert out["algo"]["book"] is not None and out["algo"]["book"]["legs"][0]["open_qty"] == 65


def test_trade_window_warning_names_a_positional_entry_time(tmp_path):
    engine, _, _ = setup(tmp_path, Clock("2026-11-17 09:00"))
    algo = engine.create(CALENDAR)
    assert "15:16" in (engine.window_warning(algo) or "")


def _walk(n=160):
    import numpy as np
    import pandas as pd
    rng = np.random.default_rng(4)
    close = 25000 * np.exp(np.cumsum(rng.normal(0.0002, 0.009, n)))
    open_ = np.r_[close[0], close[:-1]]
    bars = pd.DataFrame({"Open": open_, "High": np.maximum(open_, close) * 1.003,
                         "Low": np.minimum(open_, close) * 0.997, "Close": close, "Volume": 1e5},
                        index=pd.bdate_range("2026-01-05", periods=n))
    return bars, pd.Series(13.0, index=bars.index)


# On a Tuesday the nearest weekly is that day's expiry: next weekly (w2) and the one after (w3) are the calendar.
BT_LEGS = [{**CALENDAR["legs"][0], "expiry": "w2"}, {**CALENDAR["legs"][1], "expiry": "w3"}]


def test_backtest_holds_tuesday_to_friday_with_legs_picked_by_price():
    bars, vix = _walk()
    r = optstrat.run_structure("NIFTY", bars, vix, structure="custom", mode="positional", lot_size=65,
                               capital=2_000_000, weekdays=(1,), exit_weekday=4, legs=BT_LEGS, slippage_pct=0)
    trades = [t for t in r["trades"] if not t.get("open")]
    assert len(trades) > 20 and r["params"]["exit_weekday"] == 4
    for t in trades:
        assert date.fromisoformat(t["entry_date"]).weekday() == 1
        assert date.fromisoformat(t["exit_date"]).weekday() == 4 and t["exit"] == "exit day (Fri)"
        assert (date.fromisoformat(t["exit_date"]) - date.fromisoformat(t["entry_date"])).days == 3
    assert "~₹50" in r["legs_text"]


def test_backtest_holds_an_entry_back_while_a_leg_is_outside_its_prices():
    bars, vix = _walk()
    legs = [{**BT_LEGS[0], "price_min": 5000}, BT_LEGS[1]]
    r = optstrat.run_structure("NIFTY", bars, vix, structure="custom", mode="positional", lot_size=65,
                               capital=2_000_000, weekdays=(1,), exit_weekday=4, legs=legs)
    assert not r["trades"] and r["metrics"]["days_held_leg_price"] > 20
    with pytest.raises(ValueError, match="positional"):
        optstrat.run_structure("NIFTY", bars, vix, structure="custom", mode="signal", lot_size=65, exit_weekday=4,
                               legs=CALENDAR["legs"])
