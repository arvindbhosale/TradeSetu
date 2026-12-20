"""F&O algos with each leg's own entry and exit times and stoploss (paper and live, on the test Kite)."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("mcp")

from desk.algo import AlgoError

from .test_desk_fno_algos import CONDOR, NEAR, Clock, Market, StubKite, journal, setup, symbol

pytestmark = pytest.mark.unit

LEGS = [{"side": "SELL", "type": "CE", "strikes": 4, "entry_time": "10:00", "exit_time": "13:00"},
        {"side": "BUY", "type": "CE", "strikes": 8},
        {"side": "SELL", "type": "PE", "strikes": -4, "exits": {"unit": "points", "stop_loss": 10}},
        {"side": "BUY", "type": "PE", "strikes": -8}]
ALGO = {**CONDOR, "structure": "custom", "legs": LEGS}


def test_leg_settings_are_saved_on_the_algo_and_bad_times_refused(tmp_path):
    engine, _, _ = setup(tmp_path, Clock("2026-11-17 09:00"))
    algo = engine.create(ALGO)
    assert algo["legs"][0]["entry_time"] == "10:00" and algo["legs"][0]["exit_time"] == "13:00"
    assert algo["legs"][2]["exits"]["unit"] == "points" and "entry_time" not in algo["legs"][1]
    assert "[10:00-13:00]" in algo["legs_text"] and "stoploss ₹10" in algo["legs_text"]
    gap = engine.create({**ALGO, "name": "Gap", "legs": [LEGS[0], {**LEGS[1], "entry_time": "10:30"}, *LEGS[2:]]})
    assert gap["naked"] and "no bought call is open" in gap["leg_gaps"][0]     # allowed; live needs naked shorts on
    assert not algo["naked"] and algo["leg_gaps"] is None
    with pytest.raises(AlgoError, match="intraday strategies"):
        engine.create({**ALGO, "schedule": "positional"})


def test_a_paper_leg_enters_and_leaves_at_its_own_times_and_its_own_stop_closes_it_alone(tmp_path):
    clock = Clock("2026-11-17 09:35")
    engine, desk, prices = setup(tmp_path, clock)
    algo = engine.create(ALGO)
    engine.set_enabled(algo["id"], True)
    out = engine.evaluate(algo["id"])
    assert out["status"].startswith("Running: open"), out
    legs = out["algo"]["book"]["legs"]
    assert [g["open_qty"] for g in legs] == [0, 65, 65, 65] and legs[0]["wait"]
    assert {r["tradingsymbol"] for r in journal(desk)} == {symbol(NEAR, 25400, "CE"), symbol(NEAR, 24800, "PE"),
                                                           symbol(NEAR, 24600, "PE")}
    # 10:00, the index is 100 higher: the call is sold at the strike four above the money now.
    clock.set("2026-11-17 10:00")
    prices.spot = 25100.0
    out = engine.evaluate(algo["id"])
    call = out["algo"]["book"]["legs"][0]
    assert call["tradingsymbol"] == symbol(NEAR, 25300, "CE") and call["open_qty"] == 65 and not call.get("wait")
    assert out["algo"]["book"]["net_open"] > 0
    # The put's own ₹10 stoploss: its premium up 12 points, it is bought back alone.
    put = out["algo"]["book"]["legs"][2]
    clock.set("2026-11-17 11:00")
    prices.override[put["instrument"]] = put["avg"] + 12
    out = engine.evaluate(algo["id"])
    legs = out["algo"]["book"]["legs"]
    assert legs[2]["open_qty"] == 0 and all(legs[n]["open_qty"] == 65 for n in (0, 1, 3))
    assert any("stoploss on sold leg" in x["message"].lower() for x in out["algo"]["log"])
    # 13:00, the call's own exit time: only the call is bought back.
    clock.set("2026-11-17 13:00")
    out = engine.evaluate(algo["id"])
    legs = out["algo"]["book"]["legs"]
    assert legs[0]["open_qty"] == 0 and legs[1]["open_qty"] == 65 and legs[3]["open_qty"] == 65
    assert any("Leg exit time" in x["message"] for x in out["algo"]["log"])
    clock.set("2026-11-17 13:05")
    assert engine.evaluate(algo["id"])["algo"]["book"]["legs"][0]["open_qty"] == 0       # not sold again
    clock.set("2026-11-17 14:55")
    out = engine.evaluate(algo["id"])
    assert out["algo"]["book"] is None and out["algo"]["history"][-1]["reason"] == "exit time 14:55"


def test_a_live_late_leg_waits_for_its_fill(tmp_path):
    clock = Clock("2026-11-17 09:35")
    kite = StubKite(Market())
    engine, desk, prices = setup(tmp_path, clock, kite=kite, live_enabled=True)
    kite.prices = prices
    algo = engine.create({**ALGO, "mode": "live", "max_loss": 20000})
    from desk.fnoalgo import arm_phrase
    engine.set_enabled(algo["id"], True, arm_phrase(algo["name"]))
    engine.evaluate(algo["id"])
    for p in list(kite.placed):
        kite.fill(p["order_id"])
    engine.evaluate(algo["id"])                     # the sold put after its hedge
    for p in kite.placed[len(kite.placed) - 1:]:
        kite.fill(p["order_id"])
    out = engine.evaluate(algo["id"])
    assert out["algo"]["book"]["phase"] == "open" and out["algo"]["book"]["legs"][0]["wait"]
    sent = len(kite.placed)
    clock.set("2026-11-17 10:00")
    out = engine.evaluate(algo["id"])
    assert len(kite.placed) == sent + 1 and kite.placed[-1]["transaction_type"] == "SELL"
    assert "waiting" in out["status"]
    kite.fill(kite.placed[-1]["order_id"])
    clock.set("2026-11-17 10:01")
    out = engine.evaluate(algo["id"])
    call = out["algo"]["book"]["legs"][0]
    assert call["open_qty"] == 65 and not call.get("late") and call["first"] == call["avg"]
    assert any("entered at its own time" in x["message"] for x in out["algo"]["log"])


def test_profit_lock_closes_the_algo_when_profit_falls_back(tmp_path):
    clock = Clock("2026-11-17 09:35")
    engine, desk, prices = setup(tmp_path, clock)
    algo = engine.create({**CONDOR, "lock": {"at": 2000, "keep": 750, "every": 500, "by": 250}})
    assert algo["lock"]["keep"] == 750 and "lock profit at ₹2,000 profit lock ₹750" in engine._describe(algo)
    with pytest.raises(AlgoError, match="below the profit"):
        engine.create({**CONDOR, "name": "x", "lock": {"at": 500, "keep": 600}})
    engine.set_enabled(algo["id"], True)
    legs = engine.evaluate(algo["id"])["algo"]["book"]["legs"]
    sold = [g for g in legs if g["action"] < 0]
    # Sold premiums fall 25 points each: about ₹3,250 profit, so ₹1,250 is locked.
    clock.set("2026-11-17 10:00")
    for g in sold:
        prices.override[g["instrument"]] = g["avg"] - 25
    out = engine.evaluate(algo["id"])
    assert out["algo"]["book"] and out["algo"]["book"]["peak"] > 3000
    # Back to a small profit: below the lock, everything closes.
    clock.set("2026-11-17 10:05")
    for g in sold:
        prices.override[g["instrument"]] = g["avg"] - 5
    out = engine.evaluate(algo["id"])
    assert out["algo"]["book"] is None and out["algo"]["history"][-1]["reason"].startswith("profit lock")
    edited = engine.update(algo["id"], {**CONDOR, "lock": None})
    assert edited["lock"] is None


def test_a_slot_lock_closes_the_morning_sells_and_keeps_the_hedges(tmp_path):
    clock = Clock("2026-11-17 09:35")
    engine, desk, prices = setup(tmp_path, clock)
    legs = [{"side": "BUY", "type": "CE", "strikes": 8}, {"side": "BUY", "type": "PE", "strikes": -8},
            {"side": "SELL", "type": "CE", "strikes": 0, "entry_time": "09:35", "exit_time": "10:30"},
            {"side": "SELL", "type": "PE", "strikes": 0, "entry_time": "09:35", "exit_time": "10:30"},
            {"side": "SELL", "type": "CE", "strikes": 0, "entry_time": "13:35"},
            {"side": "SELL", "type": "PE", "strikes": 0, "entry_time": "13:35"}]
    with pytest.raises(AlgoError, match="own entry or exit time"):
        engine.create({**CONDOR, "name": "x", "lock": {"at": 2000, "keep": 750, "per": "slot"}})
    algo = engine.create({**CONDOR, "structure": "custom", "legs": legs,
                          "lock": {"at": 2000, "keep": 750, "every": 20, "by": 10, "per": "slot"}})
    engine.set_enabled(algo["id"], True)
    book = engine.evaluate(algo["id"])["algo"]["book"]
    morning = [g for g in book["legs"] if g["action"] < 0 and not g.get("wait")]
    assert len(morning) == 2
    clock.set("2026-11-17 09:50")
    for g in morning:
        prices.override[g["instrument"]] = g["avg"] - 25            # about ₹3,250 on the morning straddle
    engine.evaluate(algo["id"])
    clock.set("2026-11-17 09:55")
    for g in morning:
        prices.override[g["instrument"]] = g["avg"] - 5
    out = engine.evaluate(algo["id"])
    legs_now = out["algo"]["book"]["legs"]
    assert all(g["open_qty"] == 0 for g in legs_now[2:4])                     # the morning sells closed
    assert all(g["open_qty"] == 65 for g in legs_now[:2])                     # the hedges stay
    assert any("Profit lock on the 09:35-10:30 legs" in x["message"] for x in out["algo"]["log"])
    clock.set("2026-11-17 13:35")
    out = engine.evaluate(algo["id"])
    assert all(g["open_qty"] == 65 for g in out["algo"]["book"]["legs"][4:6])  # the afternoon straddle opens


def test_a_live_algo_with_a_hedge_gap_needs_naked_shorts_allowed(tmp_path):
    from desk.fnoalgo import arm_phrase
    engine, desk, _ = setup(tmp_path, Clock("2026-11-17 09:00"), kite=StubKite(Market()), live_enabled=True)
    algo = engine.create({**ALGO, "mode": "live", "max_loss": 20000,
                          "legs": [LEGS[0], {**LEGS[1], "exit_time": "12:00"}, *LEGS[2:]]})
    with pytest.raises(AlgoError, match="uncovered for a while"):
        engine.set_enabled(algo["id"], True, arm_phrase(algo["name"]))
    desk.settings.update({"fno_naked_live": True})
    assert engine.set_enabled(algo["id"], True, arm_phrase(algo["name"]))["enabled"]


def test_an_algo_runs_on_its_legs_times(tmp_path):
    clock = Clock("2026-11-17 09:20")
    engine, desk, _ = setup(tmp_path, clock)
    legs = [{"side": "BUY", "type": "CE", "strikes": 8, "entry_time": "09:20", "exit_time": "15:20"},
            {"side": "SELL", "type": "CE", "strikes": 4, "entry_time": "09:21", "exit_time": "15:20"}]
    config = {**CONDOR, "structure": "custom", "legs": legs}                  # strategy times 09:35-14:55
    # Settings' trade window (09:30-15:00) still holds entries back, and says so before the algo runs.
    assert "no entry is made at 09:20, 09:21" in " ".join(engine.preview(config)["warnings"])
    algo = engine.create(config)
    assert (algo["entry_time"], algo["exit_time"]) == ("09:20", "15:20") and algo["base_times"] == ["09:35", "14:55"]
    engine.set_enabled(algo["id"], True)
    assert engine.evaluate(algo["id"])["status"].startswith("Running: waiting for the trade window")
    desk.settings.update({"trade_start": "09:15", "trade_end": "15:25"})
    assert not [w for w in engine.preview(config)["warnings"] if "Trade window" in w]
    out = engine.evaluate(algo["id"])
    assert out["status"].startswith("Running: open") and out["algo"]["book"]["legs"][0]["open_qty"] == 65
    clock.set("2026-11-17 14:55")
    assert engine.evaluate(algo["id"])["algo"]["book"] is not None       # the strategy's 14:55 is not used
    clock.set("2026-11-17 15:20")
    assert engine.evaluate(algo["id"])["algo"]["book"] is None
    plain = engine.create({**CONDOR, "name": "Plain"})
    assert plain["base_times"] is None and plain["entry_time"] == "09:35"
