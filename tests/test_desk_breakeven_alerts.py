"""Breakeven alerts of option algos: worked out from the real fills, sent near and at the level, paper and live."""

import json
from datetime import datetime

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("mcp")

from desk import breakeven, market
from desk.fnoalgo import FnoAlgoEngine, arm_phrase
from desk.options import bs_price, years_to

from .test_desk_fno_algos import (  # noqa: F401
    CONDOR,
    NEAR,
    NEXT,
    Clock,
    Market,
    StubKite,
    _isolated,
    setup,
)

pytestmark = pytest.mark.unit
NOW = datetime(2026, 11, 17, 10, 0, tzinfo=market.IST)
STRADDLE = {**CONDOR, "name": "Straddle", "structure": "short_straddle", "k": 0, "schedule": "positional",
            "exit_time": "15:10", "weekdays": [0, 1, 2, 3, 4]}


def leg(kind, strike, action, avg, qty=65, expiry=NEAR, **more):
    return {"instrument": f"NFO:{expiry}{strike}{kind}", "type": kind, "strike": float(strike), "action": action,
            "avg": avg, "open_qty": qty, "expiry": expiry, "realized": 0.0, "charges": 0.0, **more}


def levels(points):
    return [p["level"] for p in points]


# -- the levels ------------------------------------------------------------------------------------------------------

def test_a_straddle_breaks_even_at_the_strike_plus_and_minus_the_credit():
    points = breakeven.find([leg("CE", 25000, -1, 120), leg("PE", 25000, -1, 110)], {}, 25000, NOW)
    assert levels(points) == [24770, 25230] and [p["loss_below"] for p in points] == [True, False]


def test_a_condor_a_bought_call_and_a_ratio_spread():
    condor = [leg("CE", 25200, -1, 70), leg("CE", 25400, 1, 20), leg("PE", 24800, -1, 70), leg("PE", 24600, 1, 20)]
    assert levels(breakeven.find(condor, {}, 25000, NOW)) == [24700, 25300]
    assert breakeven.find([leg("CE", 25000, 1, 120)], {}, 25000, NOW) == [{"level": 25120, "loss_below": True}]
    ratio = [leg("CE", 25000, 1, 100), leg("CE", 25200, -1, 60, qty=130)]           # 20 credit, then 1 extra short
    assert levels(breakeven.find(ratio, {}, 25000, NOW)) == [25420]


def test_booked_loss_and_charges_move_the_breakevens_in():
    legs = [leg("CE", 25000, -1, 120, charges=65.0), leg("PE", 25000, -1, 110, qty=0, realized=-650.0)]
    assert levels(breakeven.find(legs, {}, 25000, NOW)) == [25109]                  # 120 - 10 - 1


def test_no_breakeven_when_the_position_cannot_lose_or_cancels():
    assert breakeven.find([leg("CE", 25000, 1, 50), leg("CE", 25200, -1, 60)], {}, 25000, NOW) == []
    assert breakeven.find([leg("CE", 25000, 1, 50), leg("CE", 25000, -1, 50)], {}, 25000, NOW) == []


def test_a_calendar_uses_the_volatility_of_its_later_leg():
    def at(vol):
        far = bs_price(25000, 25000, years_to(NEXT, NOW), vol, "PE")
        legs = [leg("PE", 25000, -1, 180), leg("PE", 25000, 1, 260, expiry=NEXT)]
        return levels(breakeven.find(legs, {legs[1]["instrument"]: far}, 25000, NOW))

    low, high = at(0.12), at(0.16)
    assert len(low) == len(high) == 2 and high[0] < low[0] < 25000 < low[1] < high[1]   # more volatility, wider
    # The level is where the later leg, valued at the near expiry, is worth the 80 paid.
    left = years_to(NEXT, NOW) - years_to(NEAR, NOW)
    worth = bs_price(low[1], 25000, left, 0.12, "PE")
    assert worth == pytest.approx(80, abs=0.5)
    later = [leg("PE", 25000, -1, 180), leg("PE", 25000, 1, 260, expiry=NEXT)]
    assert breakeven.find(later, {}, 25000, NOW) is None                                 # no price: unknown, not none


def test_the_default_distance_follows_the_size_of_the_index():
    assert breakeven.default_near("NIFTY", 25000) == 25
    assert breakeven.default_near("SENSEX", 85200) == 85
    assert breakeven.default_near("RELIANCE", 1400, index=False) == 3.5


# -- when to alert ---------------------------------------------------------------------------------------------------

def walk(points, prices, near=25):
    return [[kind for kind, _ in breakeven.track(points, s, near)] for s in prices]


def test_near_then_reached_once_while_hovering_then_again_after_moving_away():
    points = breakeven.arm([{"level": 25230, "loss_below": False}], 25000)
    assert walk(points, [25100, 25204, 25205, 25190, 25210, 25230, 25235, 25225, 25240, 25200]) == [
        [], [], ["near"], [], [], ["reached"], [], [], [], []]
    assert walk(points, [25180, 25210, 25231]) == [[], ["near"], ["reached"]]


def test_a_gap_over_the_near_zone_still_alerts():
    points = breakeven.arm([{"level": 25230, "loss_below": False}], 25000)
    assert walk(points, [25100, 25500]) == [[], ["reached"]] and breakeven.in_loss(points[0])


# -- in the engine ---------------------------------------------------------------------------------------------------

def told(desk):
    """Breakeven alerts sent, oldest first: (title, body)."""
    return [(e["title"], e["body"]) for e in reversed(desk.notifier.recent()) if "breakeven" in e["title"]]


def enter(tmp_path, raw=STRADDLE, when="2026-11-17 09:35"):
    clock = Clock(when)
    engine, desk, prices = setup(tmp_path, clock)
    algo = engine.create(raw)
    engine.set_enabled(algo["id"], True)
    book = engine.evaluate(algo["id"])["algo"]["book"]
    return clock, engine, desk, prices, algo["id"], book


def test_a_paper_straddle_alerts_near_and_at_its_breakeven_and_a_restart_repeats_nothing(tmp_path):
    clock, engine, desk, prices, key, book = enter(tmp_path)
    low, high = levels(book["breakevens"]["points"])
    credit = sum(g["avg"] for g in book["legs"]) - sum(g["charges"] for g in book["legs"]) / 65
    assert (low, high) == (pytest.approx(25000 - credit, abs=0.01), pytest.approx(25000 + credit, abs=0.01))
    assert [t for t, _ in told(desk)] == ["F&O algo “Straddle”: breakevens set"]
    assert f"{low:,.2f} and {high:,.2f} at expiry (24 Nov 2026)" in told(desk)[0][1]

    prices.spot = high - 20
    engine.evaluate(key)
    engine.evaluate(key)
    title, body = told(desk)[-1]
    assert len(told(desk)) == 2 and "is near a breakeven" in title
    assert "20.00 points from the breakeven" in body and "Above it the position loses if held to expiry" in body
    assert "P&L now" in body and body.endswith("paper")

    again = FnoAlgoEngine(desk, engine.derivatives, path=engine.path, now=clock)            # the desk restarts
    again.evaluate(key)
    assert len(told(desk)) == 2
    prices.spot = high + 3
    again.evaluate(key)
    again.evaluate(key)
    assert len(told(desk)) == 3 and "reached a breakeven" in told(desk)[-1][0]
    assert "is losing if held to expiry" in told(desk)[-1][1]


def test_a_live_algo_sets_them_only_once_every_order_has_filled(tmp_path):
    clock, market_ = Clock("2026-11-17 09:35"), Market()
    kite = StubKite(market_)
    engine, desk, _ = setup(tmp_path, clock, kite=kite, live_enabled=True)
    algo = engine.create({**CONDOR, "mode": "live", "max_loss": 30000})
    engine.set_enabled(algo["id"], True, arm_phrase(algo["name"]))
    for _ in range(6):
        book = engine.evaluate(algo["id"])["algo"]["book"]
        waiting = [o["order_id"] for o in kite.orders() if o["status"] == "OPEN"]
        if not waiting:
            break
        assert "breakevens" not in book and not told(desk)
        kite.fill(waiting[0])                                       # one order at a time
    assert book["phase"] == "open" and len(kite.placed) == 4
    high = levels(book["breakevens"]["points"])[1]
    market_.spot = high + 1
    engine.evaluate(algo["id"])
    assert told(desk)[-1][0].endswith("reached a breakeven") and told(desk)[-1][1].endswith("live")


def test_a_closed_leg_works_them_out_again(tmp_path):
    raw = {**STRADDLE, "leg_exits": {"unit": "pct", "stop_loss": 50}, "leg_scope": "sold"}
    _, engine, desk, prices, key, book = enter(tmp_path, raw)
    call = next(g for g in book["legs"] if g["type"] == "CE")
    prices.override[call["instrument"]] = call["avg"] * 1.6
    engine.evaluate(key)
    del prices.override[call["instrument"]]
    book = engine.evaluate(key)["algo"]["book"]
    put = next(g for g in book["legs"] if g["type"] == "PE")
    booked = sum(g["realized"] - g["charges"] for g in book["legs"]) / 65
    assert levels(book["breakevens"]["points"]) == [pytest.approx(25000 - put["avg"] - booked, abs=0.01)]
    assert [t.split(": ")[-1] for t, _ in told(desk)] == ["breakevens set", "breakevens changed"]


def test_your_own_distance_off_and_a_change_with_legs_open(tmp_path):
    _, engine, desk, prices, key, book = enter(tmp_path, {**STRADDLE, "be_near": 60})
    high = levels(book["breakevens"]["points"])[1]
    prices.spot = high - 55
    engine.evaluate(key)
    assert "is near" in told(desk)[-1][0]
    changed = engine.update(key, {**STRADDLE, "be_alert": False})
    assert changed["be_alert"] is False and changed["be_near"] == 60 and changed["book"]
    prices.spot = high + 5
    engine.evaluate(key)
    assert "is near" in told(desk)[-1][0]                                                  # nothing more


def test_an_algo_saved_before_this_gets_them_and_futures_have_none(tmp_path):
    clock, engine, desk, _, key, _ = enter(tmp_path)
    rows = json.loads(engine.path.read_text(encoding="utf-8"))
    for name in ("be_alert", "be_near"):
        rows[0].pop(name)
    rows[0]["book"].pop("breakevens")
    engine.path.write_text(json.dumps(rows), encoding="utf-8")
    again = FnoAlgoEngine(desk, engine.derivatives, path=engine.path, now=clock)
    assert again.evaluate(key)["algo"]["book"]["breakevens"]["points"]
    futures = engine.validate({"name": "F", "kind": "futures", "underlying": "NIFTY", "strategy": "supertrend",
                               "direction": "long", "schedule": "signal", "lots": 1})
    assert again._breakeven_price_name({**futures, "book": None}) is None


def test_a_fault_in_the_alerts_does_not_stop_the_maximum_loss(tmp_path, monkeypatch):
    _, engine, desk, prices, key, _ = enter(tmp_path, {**STRADDLE, "max_loss": 5000})
    monkeypatch.setattr(breakeven, "track", lambda *a: 1 / 0)
    prices.spot = 25600.0
    out = engine.evaluate(key)
    assert out["algo"]["book"] is None and "maximum loss" in out["algo"]["history"][-1]["reason"]


def test_a_calendar_flickering_does_not_repeat_the_same_alert():
    sent, p = [], {"level": 25200.0, "loss_below": False}
    assert not breakeven.repeated(sent, "near", p, 25, NOW)
    assert breakeven.repeated(sent, "near", {**p, "level": 25210.0}, 25, NOW.replace(minute=10))
    assert not breakeven.repeated(sent, "reached", p, 25, NOW.replace(minute=10))
    assert not breakeven.repeated(sent, "near", p, 25, NOW.replace(minute=16))
