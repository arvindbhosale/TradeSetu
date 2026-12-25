"""Each option leg's own entry time, exit time, stoploss, target and trailing stoploss (₹ on the premium or %), in the
option strategy backtest and the F&O algos."""

import pandas as pd
import pytest

from desk import optstrat
from desk.optstrat import check_leg_times, leg_out, legs_text, own_legs

from .test_desk_exits import VIX, straddle_bars

pytestmark = pytest.mark.unit

CONDOR = [{"side": "SELL", "type": "CE", "strikes": 2}, {"side": "BUY", "type": "CE", "strikes": 6},
          {"side": "SELL", "type": "PE", "strikes": -2}, {"side": "BUY", "type": "PE", "strikes": -6}]


def test_leg_settings_are_checked_kept_and_worded():
    legs = own_legs([{"side": "SELL", "type": "CE", "strikes": 0, "entry_time": "9:45", "exit_time": "13:00",
                      "exits": {"unit": "points", "stop_loss": 20, "trail_every": 10, "trail_by": 5}},
                     {"side": "SELL", "type": "PE", "strikes": 0, "exits": {"unit": "pct", "stop_loss": 30, "target": 50}},
                     {"side": "BUY", "type": "CE", "strikes": 4, "entry_time": "", "exits": {"unit": "pct"}}])
    assert legs[0]["at"] == "09:45" and legs[0]["until"] == "13:00" and legs[0]["rules"].unit == "points"
    assert "at" not in legs[1] and legs[1]["rules"].target == 50
    assert "rules" not in legs[2] and "at" not in legs[2]                   # empty settings mean the strategy's
    assert leg_out(legs[0]) == {"side": "SELL", "type": "CE", "strikes": 0, "lots": 1, "expiry": "near",
                                "entry_time": "09:45", "exit_time": "13:00",
                                "exits": {"unit": "points", "stop_loss": 20.0, "target": 0.0, "trail_every": 10.0,
                                          "trail_by": 5.0}}
    assert leg_out(legs[2]) == {"side": "BUY", "type": "CE", "strikes": 4, "lots": 1, "expiry": "near"}
    assert own_legs([leg_out(x) for x in legs])[0]["rules"] == legs[0]["rules"]      # saved and read back the same
    text = legs_text(legs)
    assert "Sell ATM CE [09:45-13:00; stoploss ₹20, trail every ₹10 by ₹5]" in text
    assert "Sell ATM PE [stoploss 30%, target 50%]" in text


@pytest.mark.parametrize("leg, fragment", [
    ({"entry_time": "25:00"}, "time like 10:30"), ({"exit_time": "10.30"}, "time like 10:30"),
    ({"exits": {"unit": "pct", "stop_loss": -1}}, "between 0"), ({"exits": {"unit": "pct", "trail_every": 5}}, "both boxes"),
    ({"exits": {"unit": "pct", "trail_every": 5, "trail_by": 2}}, "needs a stoploss"),
    ({"exits": {"unit": "pct", "stop_loss": 10, "cost_after": 1}}, "every leg together"), ({"exits": "x"}, "not readable"),
    ({"type": "FUT", "exits": {"unit": "pct", "stop_loss": 1}}, "follows the strategy"),
])
def test_bad_leg_settings_are_refused(leg, fragment):
    with pytest.raises(ValueError, match=fragment):
        own_legs([{"side": "SELL", "type": "CE", "strikes": 0, **leg}, {"side": "BUY", "type": "CE", "strikes": 4}])


@pytest.mark.parametrize("change, mode, fragment", [
    ({0: {"entry_time": "10:00"}}, "positional", "intraday strategies"),
    ({0: {"entry_time": "10:00"}}, "overnight", "intraday strategies"),
    ({0: {"entry_time": "09:00"}}, "intraday", "market hours"),
    ({0: {"entry_time": "15:15"}}, "intraday", "before its exit time"),
    ({0: {"entry_time": "11:00", "exit_time": "10:00"}}, "intraday", "before its exit time"),
    ({0: {"exit_time": "15:30"}}, "intraday", "market hours"),
])
def test_leg_times_are_refused_where_they_do_not_fit(change, mode, fragment):
    legs = [{**g, **change.get(n, {})} for n, g in enumerate(CONDOR)]
    with pytest.raises(ValueError, match=fragment):
        check_leg_times(own_legs(legs), mode, "09:20", "15:15")


def test_a_hedge_entering_first_and_leaving_last_is_fine_and_a_gap_is_only_warned():
    legs = [{**CONDOR[0], "entry_time": "10:00", "exit_time": "14:00"}, {**CONDOR[1], "entry_time": "09:30"},
            CONDOR[2], CONDOR[3]]
    assert check_leg_times(own_legs(legs), "intraday", "09:20", "15:15") == []
    # a hedge that comes in after the sale, or leaves before it: your choice, with a warning
    late = check_leg_times(own_legs([CONDOR[0], {**CONDOR[1], "entry_time": "10:00"}, *CONDOR[2:]]), "intraday",
                           "09:20", "15:15")
    assert len(late) == 1 and "no bought call is open for all of 09:20-15:15" in late[0]
    early = check_leg_times(own_legs([*CONDOR[:3], {**CONDOR[3], "exit_time": "12:00"}]), "intraday", "09:20", "15:15")
    assert "no bought put" in early[0]
    check_leg_times(own_legs([{**CONDOR[0], "exits": {"unit": "pct", "stop_loss": 30}}, *CONDOR[1:]]), "positional",
                    "09:20", "15:15")                     # own stoplosses work in every mode


def run(legs, **kw):
    return optstrat.run_structure("NIFTY", straddle_bars(), VIX, structure="custom", mode="intraday", lot_size=75,
                                  expiry_kind="weekly", legs=legs, **kw)


def test_a_late_leg_opens_at_its_own_time_at_the_strike_then_and_closes_at_its_own_exit_time():
    straddle = [{"side": "SELL", "type": "CE", "strikes": 0}, {"side": "SELL", "type": "PE", "strikes": 0}]
    timed = [{**straddle[0], "entry_time": "11:00", "exit_time": "13:00"}, straddle[1]]
    plain, late = run(straddle), run(timed)
    assert len(late["trades"]) == len(plain["trades"]) and late["trades"]
    assert all(t["exit"] == "time exit" for t in late["trades"])          # the put still runs to 15:15
    bars = straddle_bars()
    for t in late["trades"]:
        day = t["entry_date"][:10]
        # the call's strike is ATM at 11:00, not at 09:20
        eleven = bars.loc[pd.Timestamp(f"{day} 11:00"), "Open"]
        assert f"−{round(eleven / 50) * 50:.0f}CE" in t["contract"], t
    assert late["legs"][0]["entry_time"] == "11:00" and "[11:00-13:00]" in late["legs_text"]
    assert late["metrics"]["total_charges"] != plain["metrics"]["total_charges"]


def test_a_leg_waiting_for_its_time_keeps_the_position_open():
    # Only the call has a later time: the position opens at 09:20 with nothing filled yet, and waits for it.
    legs = [{"side": "SELL", "type": "CE", "strikes": 0, "entry_time": "12:00", "exit_time": "14:00"}]
    r = run(legs)
    assert r["trades"] and all(t["exit"] == "every leg exited on its own rules" for t in r["trades"])
    assert all(t["exit_date"][11:] == "14:00" for t in r["trades"])


def test_a_leg_own_stoploss_in_rupees_replaces_the_shared_rule_for_that_leg_only():
    from desk.risk import ExitRules
    straddle = [{"side": "SELL", "type": "CE", "strikes": 0}, {"side": "SELL", "type": "PE", "strikes": 0}]
    shared = ExitRules(unit="pct", stop_loss=1000)                      # never hit
    tight = [{**straddle[0], "exits": {"unit": "points", "stop_loss": 5}}, straddle[1]]
    loose = run(straddle, leg_exits=shared)
    mine = run(tight, leg_exits=shared)
    assert loose["metrics"]["legs_stopped"] == 0
    assert 0 < mine["metrics"]["legs_stopped"] <= len(mine["trades"])     # only the call has the ₹5 stop
    # A bought leg with its own rule is watched although the shared rules are for sold legs only.
    bought = run([{"side": "BUY", "type": "CE", "strikes": 0, "exits": {"unit": "pct", "stop_loss": 5}}],
                 leg_scope="sold")
    assert bought["metrics"]["legs_stopped"] > 0


def test_a_leg_trailing_stoploss_in_points_moves_with_the_premium():
    rules = own_legs([{"side": "BUY", "type": "CE", "strikes": 0,
                       "exits": {"unit": "points", "stop_loss": 20, "trail_every": 10, "trail_by": 5}}])[0]["rules"]
    assert rules.levels(100, 100, 1)[0] == 80
    assert rules.levels(100, 125, 1)[:2] == (90, "trailing stoploss")       # two 10-point steps up: 5 + 5
    pct = own_legs([{"side": "SELL", "type": "PE", "strikes": 0,
                     "exits": {"unit": "pct", "stop_loss": 30, "trail_every": 20, "trail_by": 10}}])[0]["rules"]
    assert pct.levels(100, 100, -1)[0] == pytest.approx(130)
    assert pct.levels(100, 79, -1)[0] == pytest.approx(120)               # premium fell 21%: stop 10% lower


def test_profit_lock_levels_and_checks():
    from desk.risk import lock_from_payload
    lock = lock_from_payload({"at": 2000, "keep": 750, "every": 500, "by": 250})
    assert lock.level(1999) is None and lock.level(2000) == 750 and lock.level(2499) == 750
    assert lock.level(3000) == 1250
    assert lock_from_payload({"at": 2000, "keep": 500}).level(9000) == 500           # no trail: stays at ₹500
    assert not lock_from_payload(None).active and not lock_from_payload({"at": 0}).active
    for raw, fragment in (({"at": 1000, "keep": 1000}, "below"), ({"keep": 100}, "starts it"),
                          ({"at": 1000, "keep": 100, "every": 50}, "or neither"),
                          ({"at": 1000, "keep": 100, "every": 50, "by": 60}, "more than"), ({"at": -1}, "between")):
        with pytest.raises(ValueError, match=fragment):
            lock_from_payload(raw)


def test_profit_lock_closes_the_backtest_position():
    from desk.risk import lock_from_payload
    straddle = [{"side": "SELL", "type": "CE", "strikes": 0}, {"side": "SELL", "type": "PE", "strikes": 0}]
    plain = run(straddle)
    best = max(t["pnl"] for t in plain["trades"])
    locked = run(straddle, lock=lock_from_payload({"at": 20, "keep": 5}))
    assert best > 20
    assert any(t["exit"] == "profit lock" for t in locked["trades"])
    assert locked["params"]["lock"] == {"at": 20.0, "keep": 5.0, "every": 0.0, "by": 0.0, "per": "position"}


SESSIONS = [{"side": "BUY", "type": "CE", "strikes": 20}, {"side": "BUY", "type": "PE", "strikes": -20},
            {"side": "SELL", "type": "CE", "strikes": 0, "entry_time": "09:22", "exit_time": "10:16"},
            {"side": "SELL", "type": "PE", "strikes": 0, "entry_time": "09:22", "exit_time": "10:16"},
            {"side": "SELL", "type": "CE", "strikes": 0, "entry_time": "14:17"},
            {"side": "SELL", "type": "PE", "strikes": 0, "entry_time": "14:17"}]


def test_a_slot_lock_closes_only_its_own_legs_and_the_afternoon_still_opens():
    from desk.risk import ExitRules, lock_from_payload
    bars = straddle_bars(10)
    kw = {"structure": "custom", "mode": "intraday", "lot_size": 65, "lots": 13, "capital": 5_000_000,
          "expiry_kind": "weekly", "legs": SESSIONS, "entry_time": "09:21", "exit_time": "15:20",
          "leg_exits": ExitRules(unit="pct", stop_loss=50)}
    whole = optstrat.run_structure("NIFTY", bars, VIX, **kw, lock=lock_from_payload({"at": 2000, "keep": 750}))
    slot = optstrat.run_structure("NIFTY", bars, VIX, **kw, lock=lock_from_payload(
        {"at": 2000, "keep": 750, "every": 20, "by": 10, "per": "slot"}))
    locked = [t for t in slot["trades"] if t.get("slots_locked")]
    assert locked and all(t["exit"] == "time exit" for t in locked)        # the day runs on to the exit time
    # The day the whole-position lock ended early, the slot lock still opened the afternoon straddle.
    day = next(t for t in whole["trades"] if t["exit"] == "profit lock")
    same = next(t for t in slot["trades"] if t["entry_date"] == day["entry_date"])
    assert same["contract"].count("CE") == 3 > day["contract"].count("CE")
    with pytest.raises(ValueError, match="own entry or exit time"):
        run([{"side": "SELL", "type": "CE", "strikes": 0}], lock=lock_from_payload({"at": 10, "keep": 5, "per": "slot"}))


def test_timed_hedges_are_not_a_lock_slot_and_must_cover_the_sells():
    from desk.risk import ExitRules, lock_from_payload
    hedged = [{**SESSIONS[0], "entry_time": "09:21", "exit_time": "15:10"},
              {**SESSIONS[1], "entry_time": "09:21", "exit_time": "15:10"},
              *SESSIONS[2:4], *[{**g, "exit_time": "15:10"} for g in SESSIONS[4:]]]
    kw = {"structure": "custom", "mode": "intraday", "lot_size": 65, "lots": 13, "capital": 5_000_000,
          "expiry_kind": "weekly", "entry_time": "09:21", "exit_time": "15:20",
          "leg_exits": ExitRules(unit="pct", stop_loss=50),
          "lock": lock_from_payload({"at": 2000, "keep": 750, "every": 20, "by": 10, "per": "slot"})}
    bars = straddle_bars(10)
    r = optstrat.run_structure("NIFTY", bars, VIX, legs=hedged, **kw)
    plain = optstrat.run_structure("NIFTY", bars, VIX, legs=SESSIONS, **kw)
    # The hedges' own 09:21-15:10 slot never locks: as many slots lock as with untimed hedges.
    assert sum(t.get("slots_locked", 0) for t in r["trades"]) == sum(t.get("slots_locked", 0) for t in plain["trades"])
    assert all(t["exit_date"][11:] == "15:10" for t in r["trades"])          # every leg out by 15:10
    # A hedge leaving before the afternoon sell runs, with a warning in the result.
    gap = optstrat.run_structure("NIFTY", bars, VIX, legs=[hedged[0], hedged[1], *SESSIONS[2:]], **kw)
    assert gap["trades"] and any("no bought call is open" in w for w in gap["warnings"])
    assert r["warnings"] == []


def test_leg_times_replace_the_strategy_times():
    # Every leg has its own times, all outside the strategy's 09:20-15:15: they are used, the strategy's are not.
    legs = [{"side": "SELL", "type": "CE", "strikes": 0, "entry_time": "09:16", "exit_time": "15:25"},
            {"side": "SELL", "type": "PE", "strikes": 0, "entry_time": "09:16", "exit_time": "15:25"}]
    assert check_leg_times(own_legs(legs), "intraday", "09:20", "15:15") == []
    r = run(legs)
    assert r["trades"] and all(t["entry_date"][11:] == "09:20" for t in r["trades"])      # first 5-min candle ≥ 09:16
    assert all(t["exit_date"][11:] == "15:25" for t in r["trades"])
    assert r["params"]["entry_time"] == "09:20"                      # what you typed is reported
    # A blank leg still uses the strategy's times; the position spans both.
    mixed = run([{**legs[0], "exit_time": "11:00"}, {"side": "SELL", "type": "PE", "strikes": 0}])
    assert all(t["exit_date"][11:] == "15:15" for t in mixed["trades"])
    filled, start, end = optstrat.fill_leg_times(own_legs([legs[0], {"side": "BUY", "type": "PE", "strikes": -4}]),
                                                 "09:20", "15:15")
    assert (start, end) == ("09:16", "15:25") and filled[1]["filled"] and filled[1]["at"] == "09:20"
