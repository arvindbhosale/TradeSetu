"""F&O algos: how the legs work together, waiting legs, and entering again (paper and live, on the test Kite)."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("mcp")

from desk.algo import AlgoError
from desk.fnoalgo import FnoAlgoEngine, arm_phrase

from .test_desk_fno_algos import CONDOR, NEAR, Clock, Market, StubKite, setup, symbol

pytestmark = pytest.mark.unit

SELL_BOTH = [{"side": "SELL", "type": "CE", "strikes": 0}, {"side": "SELL", "type": "PE", "strikes": 0}]
ALGO = {**CONDOR, "name": "Straddle", "structure": "custom", "legs": SELL_BOTH}
DAY = "2026-11-17 "


def start(tmp_path, **change):
    clock = Clock(DAY + "09:35")
    engine, desk, prices = setup(tmp_path, clock)
    algo = engine.create({**ALGO, **change})
    engine.set_enabled(algo["id"], True)

    def go(at, spot=None):
        clock.set(DAY + at)
        if spot:
            prices.spot = float(spot)
        return engine.evaluate(algo["id"])

    return engine, prices, go


def said(out, text):
    return any(text in x["message"] for x in out["algo"]["log"])


def test_the_settings_are_checked_and_kept_by_an_edit_that_does_not_mention_them(tmp_path):
    engine, _, _ = setup(tmp_path, Clock(DAY + "09:00"))
    with pytest.raises(AlgoError, match="needs a stoploss on the whole position"):
        engine.create({**ALGO, "play": {"after_stop": {"times": 1}}})
    with pytest.raises(AlgoError, match="intraday strategies"):
        engine.create({**ALGO, "schedule": "positional", "play": {"no_reentry_after": "14:00"}})
    play = {"after_stop": {"times": 2, "mode": "same", "wait": 5}, "others_cost": "all"}
    algo = engine.create({**ALGO, "max_loss": 2000, "play": play})
    assert algo["play"] == play and "enters again up to 2×" in algo["log"][0]["message"]
    assert engine.update(algo["id"], {**ALGO, "max_loss": 2500})["play"] == play
    assert engine.list()[0]["play_text"].startswith("the other legs' stoploss moves")
    warned = engine.preview({**ALGO, "max_loss": 2000, "play": play})["warnings"]
    assert any("₹6,000" in w for w in warned)


def test_turning_a_hedged_position_over_counts_as_naked(tmp_path):
    engine, _, _ = setup(tmp_path, Clock(DAY + "09:00"))
    spread = [{"side": "BUY", "type": "CE", "strikes": 0, "lots": 2}, {"side": "SELL", "type": "CE", "strikes": 4}]
    plain = engine.create({**ALGO, "name": "A", "legs": spread, "max_loss": 2000})
    turned = engine.create({**ALGO, "name": "B", "legs": spread, "max_loss": 2000,
                            "play": {"after_stop": {"times": 1, "mode": "opposite"}}})
    assert not plain["naked"] and turned["naked"]


def test_one_leg_stoploss_closes_every_leg(tmp_path):
    _, prices, go = start(tmp_path, leg_exits={"unit": "pct", "stop_loss": 30}, play={"on_leg_close": "all"})
    call = go("09:35")["algo"]["book"]["legs"][0]
    prices.override[call["instrument"]] = call["avg"] * 1.4
    out = go("10:00")
    assert out["algo"]["book"] is None and "one leg closes every leg" in out["algo"]["history"][-1]["reason"]
    assert go("10:05")["status"] == "Running: done for today"


def test_the_other_leg_moves_to_cost(tmp_path):
    _, prices, go = start(tmp_path, leg_exits={"unit": "pct", "stop_loss": 30}, play={"others_cost": "all"})
    call, put = go("09:35")["algo"]["book"]["legs"]
    prices.override.update({call["instrument"]: call["avg"] * 1.4, put["instrument"]: put["avg"] * 0.6})
    out = go("10:00")
    assert said(out, "moved to the entry price") and out["algo"]["book"]["legs"][1]["open_qty"] == 65
    prices.override[put["instrument"]] = put["avg"] * 0.99
    assert go("10:05")["algo"]["book"]["legs"][1]["open_qty"] == 65
    prices.override[put["instrument"]] = put["avg"] * 1.01                  # its own 30% is far away: cost closes it
    out = go("10:10")
    assert out["algo"]["book"] is None and said(out, "Stoploss at cost on sold leg")


def test_a_leg_enters_again_after_its_target_at_the_same_strike_after_its_wait(tmp_path):
    exits = {"unit": "pct", "target": 20, "target_reentry": 1, "target_mode": "same_strike", "target_wait": 10}
    _, prices, go = start(tmp_path, legs=[{**SELL_BOTH[0], "exits": exits}, SELL_BOTH[1]])
    call = go("09:35")["algo"]["book"]["legs"][0]
    prices.override[call["instrument"]] = call["avg"] * 0.7
    assert len(go("10:00")["algo"]["book"]["legs"]) == 2
    assert len(go("10:05")["algo"]["book"]["legs"]) == 2                     # still waiting
    legs = go("10:10", spot=25200)["algo"]["book"]["legs"]
    assert legs[2]["tradingsymbol"] == call["tradingsymbol"] and legs[2]["open_qty"] == 65 and legs[2]["targets_left"] == 0
    prices.override[call["instrument"]] = legs[2]["avg"] * 0.7
    assert len(go("10:30")["algo"]["book"]["legs"]) == 3 and len(go("11:00")["algo"]["book"]["legs"]) == 3


def test_no_leg_enters_again_after_the_cut_off(tmp_path):
    exits = {"unit": "pct", "stop_loss": 30, "reentry": 2, "reentry_mode": "at_once"}
    _, prices, go = start(tmp_path, leg_exits=exits, play={"no_reentry_after": "10:01"})
    call = go("09:35")["algo"]["book"]["legs"][0]
    prices.override[call["instrument"]] = call["avg"] * 1.4
    go("10:01")
    legs = go("10:02")["algo"]["book"]["legs"]
    assert len(legs) == 2 and legs[0]["rearm"] is None


@pytest.mark.parametrize("mode", ["fresh", "same", "opposite"])
def test_the_whole_position_enters_again_after_its_maximum_loss(tmp_path, mode):
    engine, prices, go = start(tmp_path, max_loss=2000, play={"after_stop": {"times": 1, "mode": mode, "wait": 5}})
    first = go("09:35")["algo"]["book"]
    out = go("10:00", spot=25300)
    assert out["algo"]["book"] is None and "maximum loss" in out["algo"]["history"][-1]["reason"]
    assert go("10:03")["status"] == "Running: flat, enters again from 10:05"
    book = go("10:05")["algo"]["book"]
    assert {g["action"] for g in book["legs"]} == ({1} if mode == "opposite" else {-1})
    assert {g["strike"] for g in book["legs"]} == ({25000.0} if mode == "same" else {25300.0})
    assert first["legs"][0]["strike"] == 25000.0 and book["again"] == "stop"
    out = go("11:00", spot=25300 if mode == "opposite" else 25900)
    if mode != "opposite":
        assert out["algo"]["book"] is None and len(out["algo"]["history"]) == 2
        assert go("11:30")["status"] == "Running: done for today"            # one re-entry was asked for


def test_a_waiting_re_entry_is_dropped_by_the_kill_switch_a_stop_and_the_cut_off(tmp_path):
    engine, prices, go = start(tmp_path, max_loss=2000, play={"after_stop": {"times": 3}, "no_reentry_after": "13:00"})
    go("09:35")
    engine.desk.settings.update({"kill_switch": True})
    go("10:00", spot=25300)
    assert go("10:05")["status"].startswith("Blocked: kill switch")
    engine.desk.settings.update({"kill_switch": False})
    assert go("13:00")["algo"]["book"] is None and go("13:05")["status"] == "Running: done for today"
    # Stopping the algo forgets a waiting re-entry too.
    algo_id = engine.list()[0]["id"]
    engine.get(algo_id)["again"] = {"day": DAY.strip(), "stop": 1, "target": 0, "next": {"after": DAY + "10:00:00"}}
    engine.set_enabled(algo_id, False)
    assert engine.get(algo_id)["again"] is None


def test_other_closes_do_not_enter_again(tmp_path):
    engine, _, go = start(tmp_path, max_loss=2000, play={"after_stop": {"times": 3}})
    go("09:35")
    out = engine.request_exit(engine.list()[0]["id"])
    assert out["book"] is None and out["again"] is None and not out["enabled"]


def test_the_entry_waits_for_the_combined_premium_and_survives_a_restart(tmp_path):
    engine, prices, go = start(tmp_path, play={"move": {"way": "up", "by": 10}})
    out = go("09:35")
    assert out["status"].startswith("Running: waiting for the combined premium") and out["algo"]["armed"]["strikes"] == [25000.0] * 2
    assert go("09:40", spot=25020)["algo"]["book"] is None
    engine._save()
    again = FnoAlgoEngine(engine.desk, engine.derivatives, path=tmp_path / "fno.json", now=engine._now)
    prices.spot = 25200.0
    book = again.evaluate(again.list()[0]["id"])["algo"]["book"]
    assert {g["strike"] for g in book["legs"]} == {25000.0} and again.list()[0]["armed"] is None


def test_a_leg_waits_for_the_index_to_leave_its_range(tmp_path):
    enter = {"kind": "range", "until": "10:00", "side": "high", "of": "index"}
    _, _, go = start(tmp_path, legs=[{"side": "BUY", "type": "CE", "strikes": 0, "enter": enter}])
    assert go("09:35")["algo"]["book"]["legs"][0]["wait"]
    go("09:45", spot=25080)
    go("09:55", spot=25010)
    assert go("10:00", spot=25070)["algo"]["book"]["legs"][0]["wait"]
    out = go("10:20", spot=25120)
    leg = out["algo"]["book"]["legs"][0]
    assert leg["tradingsymbol"] == symbol(NEAR, 25100, "CE") and leg["open_qty"] == 65 and said(out, "Leg entry rule met")
    assert go("14:55")["algo"]["history"][-1]["legs"] == [leg["tradingsymbol"]]


def test_a_leg_waits_for_its_premium_and_a_day_without_it_is_no_trade(tmp_path):
    enter = {"kind": "move", "way": "up", "by": 20, "unit": "pct"}
    _, prices, go = start(tmp_path, legs=[{"side": "BUY", "type": "CE", "strikes": 0, "enter": enter}])
    leg = go("09:35")["algo"]["book"]["legs"][0]
    prices.override[leg["instrument"]] = 130.0
    assert go("10:00")["algo"]["book"]["legs"][0]["wait"]
    prices.override[leg["instrument"]] = 145.0
    assert go("10:05", spot=25200)["algo"]["book"]["legs"][0]["tradingsymbol"] == leg["tradingsymbol"]
    (tmp_path / "b").mkdir()
    _, _, quiet = start(tmp_path / "b", legs=[{"side": "BUY", "type": "CE", "strikes": 0, "enter": enter}])
    quiet("09:35")
    out = quiet("14:55")
    assert out["algo"]["book"] is None and out["algo"]["trades"] == 0 and said(out, "No leg entered today")


def test_atm_from_the_future_and_a_strike_priced_at_least(tmp_path):
    engine, prices, _ = start(tmp_path)
    prices.spot = 25020.0                                                   # the future is 40 higher: 25060
    plan = engine.preview({**ALGO, "name": "F", "play": {"atm_from": "futures"}})
    assert {g["strike"] for g in plan["legs"]} == {25050.0}
    legs = [{**SELL_BOTH[0], "premium": 100, "premium_rule": "min"}]
    assert engine.preview({**ALGO, "name": "P", "legs": legs})["legs"][0]["ltp"] >= 100
    none = engine.preview({**ALGO, "name": "N", "legs": [{**legs[0], "premium": 900}]})
    assert any("no CE strike is priced at least ₹900" in w for w in none["warnings"])


def test_a_live_re_entry_goes_through_the_order_path(tmp_path):
    clock, kite = Clock(DAY + "09:35"), StubKite(Market())
    engine, _, prices = setup(tmp_path, clock, kite=kite, live_enabled=True, fno_naked_live=True)
    algo = engine.create({**ALGO, "mode": "live", "max_loss": 2000, "play": {"after_stop": {"times": 1}}})
    engine.set_enabled(algo["id"], True, arm_phrase(algo["name"]))

    def go(at, spot):
        clock.set(DAY + at)
        kite.prices.spot = prices.spot = float(spot)
        out = engine.evaluate(algo["id"])
        for row in [r for r in kite.book.values() if r["status"] == "OPEN"]:
            placed = next(p for p in kite.placed if p["order_id"] == row["order_id"])
            kite.fill(row["order_id"], kite.prices.price(f"NFO:{placed['tradingsymbol']}"))
        return out

    go("09:35", 25000)
    assert go("09:36", 25000)["status"].startswith("Running: open")
    go("10:00", 25300)
    out = go("10:01", 25300)
    if out["algo"]["book"] is None:
        out = go("10:02", 25300)
    legs = out["algo"]["book"]["legs"]
    assert {g["strike"] for g in legs} == {25300.0} and out["algo"]["book"]["again"] == "stop"
    assert [p["transaction_type"] for p in kite.placed] == ["SELL", "SELL", "BUY", "BUY", "SELL", "SELL"]
