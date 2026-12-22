"""Exit on an expiry other than the legs' own ("second weekly legs, out on this week's expiry day"), counted from the
entry day on the listed expiries, with exchange holidays left out: algos (paper, on the test prices) and backtests."""

from datetime import date

import pandas as pd
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("mcp")

from desk import market, optstrat
from desk.algo import AlgoError
from desk.kitereminder import KiteReminder

from .test_desk_fno_algos import CONDOR, NEAR, NEXT, Clock, setup
from .test_desk_fno_multiday_prices import _walk

pytestmark = pytest.mark.unit

# Second weekly legs, out on this week's expiry. NEAR is Tue 24 Nov 2026, NEXT Tue 1 Dec.
SECOND = {**CONDOR, "name": "Second weekly", "schedule": "positional", "entry_time": "09:35", "exit_time": "15:10",
          "weekdays": [0, 1, 2, 3, 4], "expiry_ahead": 1, "exit_expiry": "w1"}


@pytest.fixture(autouse=True)
def _holidays():
    lists = {k: set(v) for k, v in market._LISTS.items()}
    market.set_holidays([])
    market.set_exchange_holidays([])
    yield
    market.set_holidays(lists["settings"])
    market.set_exchange_holidays(lists["exchange"])


def _enter(tmp_path, when, **changes):
    clock = Clock(when)
    engine, desk, _ = setup(tmp_path, clock)
    algo = engine.create({**SECOND, **changes})
    engine.set_enabled(algo["id"], True)
    return clock, engine, algo["id"], engine.evaluate(algo["id"])


def test_second_weekly_legs_leave_on_this_weeks_expiry(tmp_path):
    clock, engine, key, out = _enter(tmp_path, "2026-11-18 09:35")              # Wednesday
    book = out["algo"]["book"]
    assert book["near"] == NEXT and book["exits"]["w1"] == NEAR and book["exits"]["w2"] == NEXT
    plan = engine.list()[0]["book"]["exit_plan"]
    assert plan["text"] == "Tue 24 Nov 2026, 15:10 (this week's expiry)"
    assert any("Exits Tue 24 Nov 2026" in e["message"] for e in out["algo"]["log"])
    for day in ("2026-11-19 15:20", "2026-11-23 15:20", "2026-11-24 15:09"):
        clock.set(day)
        assert engine.evaluate(key)["algo"]["book"] is not None, day
    clock.set("2026-11-24 15:10")
    out = engine.evaluate(key)
    assert out["algo"]["book"] is None
    assert out["algo"]["history"][-1]["reason"] == "exit day: this week's expiry 15:10"


def test_days_before_count_from_the_chosen_expiry_and_skip_holidays(tmp_path):
    market.set_exchange_holidays(["2026-11-23"])                                # Monday
    clock, engine, key, _ = _enter(tmp_path, "2026-11-18 09:35", exit_days_before=1)
    assert engine.list()[0]["book"]["exit_plan"]["date"] == "2026-11-20"        # Friday: one trading day before
    clock.set("2026-11-20 15:10")
    out = engine.evaluate(key)
    assert out["algo"]["book"] is None
    assert out["algo"]["history"][-1]["reason"] == "exit day: 1 trading day before this week's expiry 15:10"


def test_a_holiday_announced_after_the_entry_moves_the_exit_a_day_earlier(tmp_path):
    clock, engine, key, _ = _enter(tmp_path, "2026-11-18 09:35")
    market.set_exchange_holidays([NEAR])
    assert engine.list()[0]["book"]["exit_plan"]["date"] == "2026-11-23"
    clock.set("2026-11-23 15:10")
    assert engine.evaluate(key)["algo"]["book"] is None


def test_the_legs_own_expiry_moved_by_a_new_holiday_is_closed_the_day_before(tmp_path):
    clock, engine, key, out = _enter(tmp_path, "2026-11-18 09:35", expiry_ahead=0, exit_expiry=None)
    assert out["algo"]["book"]["near"] == NEAR
    market.set_exchange_holidays([NEAR])
    clock.set("2026-11-23 15:09")
    assert engine.evaluate(key)["algo"]["book"] is not None
    clock.set("2026-11-23 15:10")
    assert engine.evaluate(key)["algo"]["book"] is None


def test_an_entry_that_would_leave_the_same_day_is_not_made(tmp_path):
    _, engine, _, out = _enter(tmp_path, "2026-11-23 09:35", exit_days_before=1)   # Monday, a day before Tuesday
    assert out["algo"]["book"] is None and "no entry is made today" in out["algo"]["log"][-1]["message"]


def test_entered_on_an_expiry_day_this_week_is_the_next_one_and_preview_warns(tmp_path):
    engine, _, _ = setup(tmp_path, Clock("2026-11-24 09:35"))                   # Tuesday, expiry day
    seen = engine.preview(SECOND)
    assert seen["near_expiry"] == NEXT and seen["exit_plan"]["date"] == NEXT
    assert any("held until its own expiry day" in w for w in seen["warnings"])
    assert not any("No exchange holidays" in w for w in seen["warnings"])        # the listed expiry carries them
    seen = engine.preview({**SECOND, "exit_expiry": None, "exit_days_before": 2})
    assert any("No exchange holidays are known for 2026" in w for w in seen["warnings"])
    engine, _, _ = setup(tmp_path / "b", Clock("2026-11-18 09:35"))
    seen = engine.preview(SECOND)
    assert seen["exit_plan"]["date"] == NEAR and not any("own expiry day" in w for w in seen["warnings"])


def test_the_exit_day_can_change_while_legs_are_open_but_not_to_one_gone_by(tmp_path):
    clock, engine, key, _ = _enter(tmp_path, "2026-11-18 09:35", exit_expiry=None)
    clock.set("2026-11-20 10:00")
    engine.set_enabled(key, True)
    with pytest.raises(AlgoError, match="should already have left"):
        engine.update(key, {**SECOND, "exit_days_before": 3})
    assert engine.update(key, SECOND)["exit_expiry"] == "w1"
    engine.get(key)["book"].pop("exits")                                        # opened before this setting existed
    assert engine.list()[0]["book"]["exit_plan"]["date"] == NEAR
    assert engine.update(key, {k: v for k, v in SECOND.items() if k != "exit_expiry"} | {"max_loss": 9000})["exit_expiry"] == "w1"


def test_bad_choices_are_refused(tmp_path):
    engine, _, _ = setup(tmp_path, Clock("2026-11-18 09:00"))
    for change, words in (({"exit_weekday": 4}, "one exit day"), ({"exit_expiry": "w9"}, "must be one of"),
                          ({"schedule": "intraday"}, "positional option strategies"),
                          ({"underlying": "BANKNIFTY", "expiry_kind": "monthly"}, "no weekly expiry")):
        with pytest.raises(AlgoError, match=words):
            engine.create({**SECOND, **change})


def test_days_before_and_missing_weekdays():
    def trading(d):
        return d.weekday() < 5 and d != date(2026, 11, 24)
    assert optstrat.days_before(date(2026, 11, 24), 0, trading) == date(2026, 11, 23)
    assert optstrat.days_before(date(2026, 11, 24), 1, trading) == date(2026, 11, 20)
    days = pd.bdate_range("2026-01-05", "2026-02-27")
    gap = pd.bdate_range("2026-02-02", "2026-02-06")
    kept = [d for d in days if d != pd.Timestamp("2026-01-26") and d not in gap]
    assert optstrat.missing_weekdays(kept) == {"2026-01-26"}                    # a five-day gap is missing data


def test_backtest_leaves_second_weekly_legs_on_this_weeks_expiry_over_a_past_holiday():
    bars, vix = _walk()
    holiday = pd.Timestamp("2026-03-03")                                        # a Tuesday: that expiry was Monday
    bars, vix = bars.drop(holiday), vix.drop(holiday)
    r = optstrat.run_structure("NIFTY", bars, vix, structure="iron_condor", mode="positional", lot_size=65,
                               capital=2_000_000, weekdays=(2,), expiry_ahead=1, exit_expiry="w1")
    trades = [t for t in r["trades"] if not t.get("open")]
    assert len(trades) > 20 and r["params"]["exit_expiry"] == "this week's expiry"
    for t in trades:
        assert date.fromisoformat(t["entry_date"]).weekday() == 2 and t["exit"] == "exit day (this week's expiry)"
        assert date.fromisoformat(t["exit_date"]).weekday() == (0 if t["exit_date"] == "2026-03-02" else 1)
    assert "2026-03-02" in {t["exit_date"] for t in trades}
    with pytest.raises(ValueError, match="positional"):
        optstrat.run_structure("NIFTY", bars, vix, structure="iron_condor", mode="signal", lot_size=65, exit_expiry="w1")


def test_nse_holidays_reach_the_market_clock_even_with_the_reminder_off(tmp_path):
    class Nse:
        def json(self, path, params):
            return {"CM": [{"tradingDate": "25-Dec-2026"}]}

    class Off:
        def get(self, key):
            return False if key == "kite_reminder" else None

    path = tmp_path / "reminder.json"
    KiteReminder(Off(), None, None, nse=Nse(), path=path, background=False).tick()
    assert {"2026-12-25"} == market.HOLIDAYS
    market.set_holidays(["2026-01-26"])                                         # saving Settings keeps NSE's list
    assert {"2026-01-26", "2026-12-25"} == market.HOLIDAYS
    market.set_exchange_holidays([])
    KiteReminder(Off(), None, None, nse=Nse(), path=path, background=False)     # a restart: read back from the file
    assert "2026-12-25" in market.HOLIDAYS


def test_next_years_holiday_list_keeps_what_is_left_of_this_year(tmp_path):
    class Nse:
        day = "25-Dec-2026"

        def json(self, path, params):
            return {"CM": [{"tradingDate": self.day}]}

    nse = Nse()
    reminder = KiteReminder(None, None, None, nse=nse, path=tmp_path / "reminder.json", background=False)
    reminder._fetch_holidays()
    nse.day = "26-Jan-2027"
    reminder._fetch_holidays()
    assert {"2026-12-25", "2027-01-26"} == market.HOLIDAYS
