"""Entry conditions on option strategies (India VIX range, close-all VIX band, ATM call + put premium range) and
legs on their own expiry (next weekly, next monthly...), in the backtest and the F&O algos alike."""

import numpy as np
import pandas as pd
import pytest

from desk import entryfilter, optstrat
from desk.algo import AlgoError
from desk.optstrat import check_series, own_legs, run_structure

pytestmark = pytest.mark.unit
QTY = 65
VIX = "NSE:INDIA VIX"


# -- the rules themselves ---------------------------------------------------------------------------------------------

def test_vix_and_premium_rules_read_plainly():
    rules = entryfilter.from_payload({"vix_min": 11, "vix_max": 19, "vix_exit_below": 10, "vix_exit_above": 20,
                                      "premium_series": "m2", "premium_min": 800, "premium_max": 1200})
    assert rules.vix_blocks_entry(15) is None and rules.vix_blocks_entry(19.5) and rules.vix_blocks_entry(10.5)
    assert rules.vix_blocks_entry(None) == "no India VIX price"
    assert rules.vix_closes(19.9) is None and rules.vix_closes(20) is None            # "beyond 20": above it
    assert "above 20" in rules.vix_closes(20.4) and "below 10" in rules.vix_closes(9.8)
    assert rules.premium_blocks_entry(950, "next monthly") is None
    assert "outside ₹800 to ₹1200" in rules.premium_blocks_entry(1250, "next monthly")
    text = rules.text("next monthly")
    assert "11 to 19" in text and "below 10 or above 20" in text and "₹800 to ₹1200" in text
    assert entryfilter.from_payload(None) is entryfilter.NONE and not entryfilter.NONE.active
    # A close band alone also keeps entries out of it.
    alone = entryfilter.from_payload({"vix_exit_above": 22})
    assert alone.vix_max == 22 and alone.vix_blocks_entry(23)


@pytest.mark.parametrize("raw, fragment", [
    ({"vix_min": 19, "vix_max": 11}, "lower number"),
    ({"premium_min": 1200, "premium_max": 800}, "lower number"),
    ({"vix_min": 11, "vix_max": 19, "vix_exit_above": 18}, "inside the entry range"),
    ({"vix_min": 11, "vix_exit_below": 12}, "inside the entry range"),
    ({"vix_exit_below": 20, "vix_exit_above": 15}, "lower than"),
    ({"vix_max": -1}, "from 0"),
    ({"vix_max": "high"}, "from 0"),
])
def test_bad_conditions_are_refused(raw, fragment):
    with pytest.raises(ValueError, match=fragment):
        entryfilter.from_payload(raw)


def test_leg_expiry_choices():
    legs = own_legs([{"side": "SELL", "type": "CE", "strikes": 0, "expiry": "w2"},
                     {"side": "BUY", "type": "CE", "strikes": 0, "expiry": "m2"}])
    assert [x["series"] for x in legs] == ["w2", "m2"]
    assert optstrat.legs_text(legs) == "Sell ATM CE (next weekly), Buy ATM CE (next monthly)"
    assert optstrat.series_kind("m2") == ("monthly", 1) and optstrat.series_kind("near") is None
    with pytest.raises(ValueError, match="Next monthly"):
        own_legs([{"side": "SELL", "type": "CE", "strikes": 0, "expiry": "m9"}])
    with pytest.raises(ValueError, match="only monthly"):
        check_series("w2", "BANKNIFTY")
    assert check_series("m3", "BANKNIFTY") == "m3"


# -- backtest ---------------------------------------------------------------------------------------------------------

def walk(n=300, seed=3, start="2025-01-01", base=24000.0):
    rng = np.random.default_rng(seed)
    close = base * np.exp(np.cumsum(rng.normal(0.0002, 0.01, n)))
    open_ = np.r_[close[0], close[:-1]]
    return pd.DataFrame({"Open": open_, "High": np.maximum(open_, close) * 1.004, "Low": np.minimum(open_, close) * 0.996,
                         "Close": close, "Volume": 1e5}, index=pd.bdate_range(start, periods=n))


def straddle_run(bars, vix, **kw):
    return run_structure("NIFTY", bars, vix, structure="iron_condor", mode="positional", lot_size=QTY,
                         capital=5_000_000, weekdays=(0, 1, 2, 3, 4), min_days=1, slippage_pct=0, **kw)


def test_backtest_enters_only_inside_the_vix_range_and_closes_outside_the_band():
    bars = walk()
    # VIX 15 for the first 100 days, 25 for the next 100, then 15 again.
    level = np.r_[np.full(100, 15.0), np.full(100, 25.0), np.full(100, 15.0)]
    vix = pd.Series(level, index=bars.index)
    plain = straddle_run(bars, vix)
    rules = entryfilter.from_payload({"vix_min": 11, "vix_max": 19, "vix_exit_below": 10, "vix_exit_above": 20})
    r = straddle_run(bars, vix, entry_filter=rules)
    assert r["metrics"]["days_held_vix"] >= 99
    # No position is entered on a day whose previous VIX close was 25.
    high = set(bars.index[101:201].strftime("%Y-%m-%d"))
    assert not [t for t in r["trades"] if t["entry_date"] in high]
    # The position open when VIX jumped is closed on that day's close, by VIX.
    jump = bars.index[100].strftime("%Y-%m-%d")
    closed = [t for t in r["trades"] if t["exit_date"] == jump]
    assert closed and "India VIX" in closed[0]["exit"]
    assert len(r["trades"]) < len(plain["trades"])
    assert r["params"]["entry_filter"]["vix_max"] == 19 and "Entry conditions" in r["notes"][0]


def test_backtest_premium_range_holds_entries_back():
    bars = walk()
    vix = pd.Series(14.0, index=bars.index)
    none = straddle_run(bars, vix, entry_filter=entryfilter.from_payload({"premium_min": 50_000}))
    assert not none["trades"] and none["metrics"]["days_held_premium"] > 200
    # Next monthly ATM straddle at VIX 14 on a 24,000 index is several hundred points.
    some = straddle_run(bars, vix, entry_filter=entryfilter.from_payload({"premium_min": 300, "premium_max": 5000}))
    assert some["trades"]


def test_backtest_calendar_on_next_weekly_and_next_monthly():
    bars = walk()
    vix = pd.Series(14.0, index=bars.index)
    legs = [{"side": "SELL", "type": "CE", "strikes": 0, "expiry": "w2"},
            {"side": "BUY", "type": "CE", "strikes": 0, "expiry": "m2"}]
    r = run_structure("NIFTY", bars, vix, structure="custom", legs=legs, mode="positional", lot_size=QTY,
                      capital=5_000_000, weekdays=(0,), min_days=1, slippage_pct=0)
    assert r["trades"]
    first = r["trades"][0]
    # The position settles at the weekly; the monthly leg shows its own (later) expiry and is sold back then.
    assert first["contract"].count("CE") == 2 and "(" in first["contract"]
    assert [g["expiry"] for g in r["legs"]] == ["w2", "m2"]
    with pytest.raises(ValueError, match="only monthly"):
        run_structure("BANKNIFTY", bars, vix, structure="custom", legs=legs, mode="positional", lot_size=30,
                      expiry_kind="monthly")


def test_payoff_takes_a_leg_on_its_own_expiry():
    out = optstrat.analyse("NIFTY", "custom", spot=24000, iv=0.14, days=7, lot_size=QTY,
                           legs=[{"side": "SELL", "type": "CE", "strikes": 0, "expiry": "w2"},
                                 {"side": "BUY", "type": "CE", "strikes": 0, "expiry": "m2"}],
                           series_days={"w2": 9, "m2": 37})
    assert out["horizon_days"] == 9 and [g["days"] for g in out["legs"]] == [9, 37]
    assert out["legs"][1]["premium"] > out["legs"][0]["premium"]            # more time, dearer
    with pytest.raises(ValueError, match="next monthly"):
        optstrat.analyse("NIFTY", "custom", spot=24000, iv=0.14, days=7, lot_size=QTY,
                         legs=[{"side": "BUY", "type": "CE", "strikes": 0, "expiry": "m2"}])


# -- F&O algos ------------------------------------------------------------------------------------------------------

fno = pytest.importorskip("tests.test_desk_fno_algos")
JAN = "2027-01-26"


def jan_setup(tmp_path, clock):
    engine, desk, prices = fno.setup(tmp_path, clock)
    extra = [{"exchange": "NFO", "tradingsymbol": fno.symbol(JAN, k, t), "underlying": "NIFTY", "strike": float(k),
              "type": t, "expiry": JAN, "lot_size": 65, "freeze_quantity": 1800, "tick_size": 0.05}
             for k in range(24000, 26050, 50) for t in ("CE", "PE")]
    engine.derivatives.options += extra
    engine.derivatives.by.update({(c["exchange"], c["tradingsymbol"]): c for c in extra})
    prices.override[VIX] = 15.0
    return engine, desk, prices


CALENDAR = {**fno.CONDOR, "name": "Week vs month", "structure": "custom", "schedule": "positional", "weekdays": [0, 1, 2, 3, 4],
            "legs": [{"side": "SELL", "type": "CE", "strikes": 0, "expiry": "w2"},
                     {"side": "BUY", "type": "CE", "strikes": 0, "expiry": "m2"}]}


def test_algo_sells_next_weekly_and_buys_next_monthly(tmp_path):
    clock = fno.Clock("2026-11-17 09:40")
    engine, desk, prices = jan_setup(tmp_path, clock)
    algo = engine.create(CALENDAR)
    assert algo["legs"][0]["expiry"] == "w2" and "(next monthly)" in algo["legs_text"]
    engine.set_enabled(algo["id"], True)
    book = engine.evaluate(algo["id"])["algo"]["book"]
    # 17 Nov: weeklies 24 Nov, 1 Dec; monthlies 24 Nov (November's), 29 Dec.
    assert [g["expiry"] for g in book["legs"]] == [fno.NEXT, fno.MONTH_END]
    assert book["near"] == fno.NEXT                              # the position's own expiry is its earliest leg's
    # A month on, the same choices roll by themselves: next weekly 8 Dec is not listed here, next monthly is January.
    clock.set("2026-11-25 09:40")
    plan = engine.plan({**engine.get(algo["id"]), "legs": [{"side": "BUY", "type": "CE", "strikes": 0, "expiry": "m2"}]})
    assert plan["legs"][0]["expiry"] == JAN


def test_weekly_leg_choice_is_refused_for_a_monthly_only_index(tmp_path):
    engine, _, _ = jan_setup(tmp_path, fno.Clock("2026-11-17 09:00"))
    with pytest.raises(AlgoError, match="no weekly options"):
        engine.create({**CALENDAR, "underlying": "BANKNIFTY", "expiry_kind": "monthly"})
    with pytest.raises(AlgoError, match="only monthly"):
        engine.create({**fno.CONDOR, "underlying": "BANKNIFTY", "expiry_kind": "monthly",
                       "entry_filter": {"premium_min": 800, "premium_series": "w2"}})


def test_algo_waits_for_vix_and_premium_then_enters(tmp_path):
    clock = fno.Clock("2026-11-17 09:40")
    engine, desk, prices = jan_setup(tmp_path, clock)
    algo = engine.create({**fno.CONDOR, "entry_filter": {"vix_min": 11, "vix_max": 19, "vix_exit_below": 10,
                                                         "vix_exit_above": 20, "premium_series": "m2",
                                                         "premium_min": 200, "premium_max": 300}})
    assert "11 to 19" in engine.list()[0]["entry_filter_text"]
    engine.set_enabled(algo["id"], True)
    prices.override[VIX] = 21.0
    out = engine.evaluate(algo["id"])
    assert out["algo"]["book"] is None and "India VIX 21.00" in out["status"]
    assert "Entry waiting" in out["algo"]["log"][-1]["message"]
    prices.override[VIX] = 15.0
    # The test market's ATM call + put is 240 per unit: inside 200-300 -> enters.
    engine.update(algo["id"], {**fno.CONDOR, "entry_filter": {"vix_min": 11, "vix_max": 19, "premium_min": 800,
                                                              "premium_max": 1200}})
    out = engine.evaluate(algo["id"])
    assert out["algo"]["book"] is None and "next monthly (29 Dec 2026) ATM call + put is ₹240.00" in out["status"]
    engine.update(algo["id"], {**fno.CONDOR, "entry_filter": {"vix_min": 11, "vix_max": 19, "vix_exit_above": 20,
                                                              "premium_min": 200, "premium_max": 300}})
    out = engine.evaluate(algo["id"])
    assert out["algo"]["book"] is not None


def test_algo_closes_every_leg_when_vix_leaves_the_band_and_waits_a_day(tmp_path):
    clock = fno.Clock("2026-11-17 09:40")
    engine, desk, prices = jan_setup(tmp_path, clock)
    algo = engine.create({**fno.CONDOR, "schedule": "positional", "weekdays": [0, 1, 2, 3, 4],
                          "entry_filter": {"vix_min": 11, "vix_max": 19, "vix_exit_below": 10, "vix_exit_above": 20}})
    engine.set_enabled(algo["id"], True)
    assert engine.evaluate(algo["id"])["algo"]["book"] is not None
    clock.set("2026-11-17 11:00")
    prices.override[VIX] = 19.5                                  # out of the entry range but inside the band: held
    assert engine.evaluate(algo["id"])["algo"]["book"] is not None
    prices.override[VIX] = 20.6
    out = engine.evaluate(algo["id"])
    assert out["algo"]["book"] is None and "India VIX 20.60 went above 20" in out["algo"]["history"][-1]["reason"]
    prices.override[VIX] = 15.0                                  # back in range the same day: no re-entry today
    clock.set("2026-11-17 12:00")
    assert engine.evaluate(algo["id"])["algo"]["book"] is None
    clock.set("2026-11-18 09:40")
    assert engine.evaluate(algo["id"])["algo"]["book"] is not None
