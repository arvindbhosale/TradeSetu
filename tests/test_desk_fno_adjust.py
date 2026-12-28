"""Adjusting a running option algo: closing some legs, adding others, and the same trade carrying on."""

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("mcp")

from desk.algo import AlgoError
from desk.fnoalgo import arm_phrase
from desk.kite import KiteError
from desk.legadjust import payoff_range

from .test_desk_fno_algos import (  # noqa: F401 - the fixture isolates the desk's folder
    CONDOR,
    MONTH_END,
    NEAR,
    NEXT,
    Clock,
    Market,
    StubKite,
    _isolated,
    setup,
    symbol,
)

pytestmark = pytest.mark.unit
STRADDLE = {**CONDOR, "name": "Straddle", "structure": "short_straddle"}


def paper(tmp_path, body=CONDOR, **settings):
    clock = Clock("2026-11-17 10:00")
    engine, desk, prices = setup(tmp_path, clock, **settings)
    algo = engine.create({**body, "max_loss": body.get("max_loss", 20000)})
    engine.set_enabled(algo["id"], True)
    engine.evaluate(algo["id"])
    return engine, desk, prices, clock, algo["id"]


def leg(engine, algo_id, side, kind):
    want = 1 if side == "BUY" else -1
    return next(i for i, g in enumerate(engine.get(algo_id)["book"]["legs"])
                if g["action"] == want and g["type"] == kind and g["open_qty"])


def squeeze(engine, prices, algo_id, points):
    """The sold call goes against the trade by ``points``."""
    g = engine.get(algo_id)["book"]["legs"][leg(engine, algo_id, "SELL", "CE")]
    prices.override[g["instrument"]] = g["avg"] + points


def new(side, kind, strike, lots=1, expiry=NEAR, **more):
    return {"side": side, "type": kind, "strike": strike, "lots": lots, "expiry": expiry, **more}


def held(engine, algo_id):
    return {g["tradingsymbol"]: g["open_qty"] * g["action"] for g in engine.get(algo_id)["book"]["legs"] if g["open_qty"]}


def test_closing_the_losing_side_and_selling_a_new_one_keeps_the_trade_and_its_stoploss(tmp_path):
    engine, desk, prices, clock, aid = paper(tmp_path)
    before = engine.get(aid)["book"]
    first = {t: next(g["strike"] for g in before["legs"] if g["type"] == t and g["action"] < 0) for t in ("CE", "PE")}
    wing = next(g["strike"] for g in before["legs"] if g["type"] == "CE" and g["action"] > 0)
    prices.spot = 25150.0
    engine.evaluate(aid)
    body = {"close": [{"leg": leg(engine, aid, "SELL", "CE")}, {"leg": leg(engine, aid, "BUY", "CE")}],
            "add": [new("SELL", "CE", 25300), new("BUY", "CE", 25500)]}
    view = engine.adjust_preview(aid, body)
    assert [(o["step"], o["side"]) for o in view["orders"]] == [(1, "BUY"), (2, "BUY"), (3, "SELL"), (4, "SELL")]
    assert view["booked"] < 0 and view["room"] == pytest.approx(20000 + view["pnl"])
    n = len(desk.journal_rows(200))
    engine.adjust(aid, body)
    rows = list(reversed(desk.journal_rows(200)))[n:]
    assert [(r["side"], r["tradingsymbol"]) for r in rows] == [
        ("BUY", symbol(NEAR, 25500, "CE")), ("BUY", symbol(NEAR, first["CE"], "CE")), ("SELL", symbol(NEAR, 25300, "CE")),
        ("SELL", symbol(NEAR, wing, "CE"))]
    algo = engine.get(aid)
    book = algo["book"]
    assert algo["enabled"] and book["phase"] == "open" and "adjusting" not in book
    assert symbol(NEAR, 25300, "CE") in held(engine, aid) and symbol(NEAR, first["CE"], "CE") not in held(engine, aid)
    assert symbol(NEAR, first["PE"], "PE") in held(engine, aid)
    # The booked loss moved the breakevens, and they are the ones the preview showed.
    assert [p["level"] for p in book["breakevens"]["points"]] == pytest.approx(view["breakevens"], abs=0.5)
    assert engine.mtm(algo) == pytest.approx(view["pnl"], abs=1)
    # The next entry is the strategy's own again.
    engine.request_exit(aid)
    row = engine.get(aid)["history"][-1]
    assert row["adjustments"][0]["added"] and row["unadjusted"] is not None


def test_the_booked_loss_counts_in_the_maximum_loss(tmp_path):
    engine, desk, prices, clock, aid = paper(tmp_path, {**CONDOR, "max_loss": 9000})
    squeeze(engine, prices, aid, 80)
    engine.adjust(aid, {"close": [{"leg": leg(engine, aid, "SELL", "CE")}, {"leg": leg(engine, aid, "BUY", "CE")}],
                        "add": [new("SELL", "CE", 25300), new("BUY", "CE", 25500)]})
    book = engine.get(aid)["book"]
    pnl = engine.mtm(engine.get(aid))
    assert pnl < -5000
    gone = next(g for g in book["legs"] if g["tradingsymbol"] == symbol(NEAR, 25300, "CE") and g["open_qty"])
    # The new sold leg alone loses less than the maximum loss, but with what is booked the trade is past it.
    move = (9000 + pnl + 200) / 65
    prices.override[gone["instrument"]] = gone["avg"] + move
    assert move * 65 < 9000
    engine.evaluate(aid)
    algo = engine.get(aid)
    assert algo["book"] is None and "maximum loss" in algo["history"][-1]["reason"]


def test_a_percent_stoploss_stays_on_the_first_entrys_premium(tmp_path):
    engine, desk, prices, clock, aid = paper(tmp_path, {**STRADDLE, "max_loss": 0, "stop_pct": 50})
    base = engine._pct_base(engine.get(aid))
    engine.adjust(aid, {"close": [{"leg": leg(engine, aid, "SELL", "CE")}], "add": [new("SELL", "CE", 25200)]})
    assert engine._pct_base(engine.get(aid)) == base


def test_limits_on_what_can_be_sold_and_how_often(tmp_path):
    engine, desk, prices, clock, aid = paper(tmp_path)
    with pytest.raises(AlgoError, match="cannot sell more than the trade started with"):
        engine.adjust_preview(aid, {"add": [new("SELL", "CE", 25500)]})
    ce = [{"leg": leg(engine, aid, "SELL", "CE")}]
    assert any("puts sold" in w for w in engine.adjust_preview(aid, {"close": ce, "add": [new("SELL", "PE", 24700)]})["warnings"])
    for strike in (25300, 25350):
        engine.adjust(aid, {"close": [{"leg": leg(engine, aid, "SELL", "CE")}], "add": [new("SELL", "CE", strike)]})
    with pytest.raises(AlgoError, match="most allowed"):
        engine.adjust_preview(aid, {"close": [{"leg": leg(engine, aid, "SELL", "CE")}], "add": [new("SELL", "CE", 25250)]})
    engine.adjust(aid, {"close": [{"leg": leg(engine, aid, "SELL", "CE")}]})             # closing alone still goes
    assert engine.get(aid)["book"]["phase"] == "open"


def test_bad_requests_are_refused_and_change_nothing(tmp_path):
    engine, desk, prices, clock, aid = paper(tmp_path)
    legs = engine.get(aid)["book"]["legs"]
    sold = legs[leg(engine, aid, "SELL", "CE")]
    everything = [{"leg": i} for i in range(4)]
    for body, words in (({}, "Tick a leg"), ({"close": everything}, "Use Exit"), ({"close": [{"leg": 9}]}, "not one of"),
                        ({"close": [{"leg": -1}]}, "no longer open"), ({"close": [{"leg": 0}, {"leg": 0}]}, "no longer open"),
                        ({"close": [{"leg": 0, "symbol": "OTHER"}]}, "no longer open"),
                        ({"close": [{"leg": 0, "lots": 2}]}, "whole lots"),
                        ({"add": [new("BUY", "CE", 25125)]}, "is listed"), ({"add": [new("BUY", "CE", 25500, lots=0)]}, "whole number"),
                        ({"add": [new("BUY", "CE", 25500, lots="nan")]}, "whole number"),
                        ({"add": [new("BUY", "CE", sold["strike"])]}, "held the other way"),
                        ({"close": [{"leg": leg(engine, aid, "SELL", "CE")}], "add": [new("SELL", "CE", sold["strike"])]}, "already in this")):
        with pytest.raises(AlgoError, match=words):
            engine.adjust(aid, body)
    assert engine.get(aid)["book"]["legs"] == legs
    engine.set_enabled(aid, False, force=True)
    with pytest.raises(AlgoError, match="stopped"):
        engine.adjust_view(aid)


def test_the_kill_switch_stops_new_legs_but_not_closing(tmp_path):
    engine, desk, prices, clock, aid = paper(tmp_path)
    desk.settings.update({"kill_switch": True})
    assert "kill switch" in engine.adjust_view(aid)["no_new_legs"]
    with pytest.raises(AlgoError, match="kill switch"):
        engine.adjust(aid, {"add": [new("BUY", "CE", 25600)]})
    engine.adjust(aid, {"close": [{"leg": leg(engine, aid, "SELL", "CE")}]})
    assert not any(k.endswith("CE") and q < 0 for k, q in held(engine, aid).items())


def test_part_of_a_leg_and_the_view(tmp_path):
    engine, desk, prices, clock, aid = paper(tmp_path, {**CONDOR, "lots": 3})
    view = engine.adjust_view(aid)
    assert len(view["legs"]) == 4 and {g["lots"] for g in view["legs"]} == {3} and view["expiries"] == [NEAR, NEXT, MONTH_END]
    assert any(r["strike"] == 25000 and r["CE"] and r["PE"] for r in view["chain"])
    i = leg(engine, aid, "SELL", "PE")
    prices.spot = 24950.0
    engine.adjust(aid, {"close": [{"leg": i, "lots": 1}]})
    g = engine.get(aid)["book"]["legs"][i]
    assert g["open_qty"] == g["quantity"] == 130 and g["realized"] != 0


def test_a_new_legs_own_stoploss_closes_it_alone_and_it_does_not_come_back(tmp_path):
    rules = {"unit": "pct", "stop_loss": 40, "reentry": 2, "reentry_mode": "at_once"}
    engine, desk, prices, clock, aid = paper(tmp_path, {**STRADDLE, "leg_exits": rules, "leg_scope": "sold"})
    engine.adjust(aid, {"close": [{"leg": leg(engine, aid, "SELL", "CE")}], "add": [new("SELL", "CE", 25200)]})
    name = f"NFO:{symbol(NEAR, 25200, 'CE')}"
    prices.override[name] = prices.price(name) * 1.6
    engine.evaluate(aid)
    engine.evaluate(aid)
    book = engine.get(aid)["book"]
    assert [q for k, q in held(engine, aid).items()] == [-65] and len([g for g in book["legs"] if g["instrument"] == name]) == 1


def test_an_adjustment_that_would_pass_the_stoploss_is_refused(tmp_path):
    engine, desk, prices, clock, aid = paper(tmp_path, {**CONDOR, "max_loss": 3000})
    squeeze(engine, prices, aid, 40)
    pnl = engine.adjust_preview(aid, {"close": [{"leg": leg(engine, aid, "SELL", "CE")}]})["pnl"]
    engine.get(aid)["max_loss"] = abs(pnl) - 20
    with pytest.raises(AlgoError, match="already past its stoploss"):
        engine.adjust_preview(aid, {"close": [{"leg": leg(engine, aid, "SELL", "CE")}], "add": [new("SELL", "CE", 25300)]})


def test_a_moved_profit_step_stoploss_survives_the_adjustment(tmp_path):
    engine, desk, prices, clock, aid = paper(tmp_path, {**STRADDLE, "lots": 2,
                                                        "steps": {"unit": "rs", "steps": [{"at": 1000, "size": 1}], "stop_after": "cost"}})
    prices.override = {f"NFO:{symbol(NEAR, 25000, t)}": 105.0 for t in ("CE", "PE")}
    engine.evaluate(aid)
    assert engine.get(aid)["book"]["steps_done"] == 1
    engine.adjust(aid, {"close": [{"leg": leg(engine, aid, "SELL", "CE")}], "add": [new("SELL", "CE", 25200)]})
    book = engine.get(aid)["book"]
    assert book["floor"] == pytest.approx(sum(g["realized"] - g["charges"] for g in book["legs"]) - (120 - 105) * 65, abs=150)


def live(tmp_path, body=CONDOR, **settings):
    clock, kite = Clock("2026-11-17 10:00"), StubKite(Market())
    engine, desk, prices = setup(tmp_path, clock, kite=kite, live_enabled=True, **settings)
    kite.prices = prices
    algo = engine.create({**body, "mode": "live", "max_loss": 20000})
    engine.set_enabled(algo["id"], True, arm_phrase(algo["name"]))
    for _ in range(3):
        engine.evaluate(algo["id"])
        fill_all(kite)
    engine.evaluate(algo["id"])
    assert engine.get(algo["id"])["book"]["phase"] == "open"
    return engine, desk, kite, clock, algo["id"]


def fill_all(kite):
    for oid, row in list(kite.book.items()):
        if row["status"] == "OPEN":
            kite.fill(oid)


def roll(engine, aid):
    return {"phrase": "adjust", "close": [{"leg": leg(engine, aid, "SELL", "CE")}, {"leg": leg(engine, aid, "BUY", "CE")}],
            "add": [new("SELL", "CE", 25500), new("BUY", "CE", 25700)]}


def test_live_steps_wait_for_each_fill(tmp_path):
    engine, desk, kite, clock, aid = live(tmp_path)
    body = roll(engine, aid)
    with pytest.raises(AlgoError, match="ADJUST"):
        engine.adjust(aid, {**body, "phrase": ""})
    n = len(kite.placed)
    engine.adjust(aid, body)
    sides = []
    for _ in range(4):
        fresh = kite.placed[n:]
        assert len(fresh) == 1                          # one step's order at a time, the next only after its fill
        sides.append(fresh[0]["transaction_type"])
        n = len(kite.placed)
        fill_all(kite)
        engine.evaluate(aid)
    assert sides == ["BUY", "BUY", "SELL", "SELL"] and len(kite.placed) == n
    assert "adjusting" not in engine.get(aid)["book"] and len(held(engine, aid)) == 4


def test_live_a_sold_leg_is_never_left_uncovered_unless_allowed(tmp_path):
    engine, desk, kite, clock, aid = live(tmp_path)
    with pytest.raises(AlgoError, match="no limit"):
        engine.adjust_preview(aid, {"close": [{"leg": leg(engine, aid, "BUY", "CE")}]})
    desk.settings.update({"fno_naked_live": True})
    assert any("no bought option" in w for w in engine.adjust_preview(aid, {"close": [{"leg": leg(engine, aid, "BUY", "CE")}]})["warnings"])


def test_live_a_refused_sale_stops_there_and_keeps_watching(tmp_path):
    engine, desk, kite, clock, aid = live(tmp_path)
    engine.adjust(aid, roll(engine, aid))
    fill_all(kite)
    engine.evaluate(aid)
    fill_all(kite)
    real = kite.place_order

    def refuse(args):
        raise KiteError("Insufficient funds")
    kite.place_order = refuse
    engine.evaluate(aid)
    kite.place_order = real
    book = engine.get(aid)["book"]
    assert book["phase"] == "open" and "adjusting" not in book
    assert held(engine, aid)[symbol(NEAR, 25700, "CE")] == 65 and symbol(NEAR, 25500, "CE") not in held(engine, aid)
    assert "Insufficient funds" in book["adjustments"][0]["stopped"]
    assert "Adjustment stopped part way" in " ".join(e["message"] for e in engine.get(aid)["log"])


def test_live_exit_in_the_middle_of_an_adjustment_closes_everything(tmp_path):
    engine, desk, kite, clock, aid = live(tmp_path)
    engine.adjust(aid, roll(engine, aid))
    fill_all(kite)
    engine.request_exit(aid)
    for _ in range(4):
        fill_all(kite)
        engine.evaluate(aid)
    algo = engine.get(aid)
    assert algo["book"] is None and not algo["enabled"]
    assert all(r["quantity"] == 0 for r in kite.positions_rows)


def test_a_leg_closed_in_the_brokers_app_is_reported_and_matched(tmp_path):
    engine, desk, kite, clock, aid = live(tmp_path)
    i = leg(engine, aid, "SELL", "CE")
    g = engine.get(aid)["book"]["legs"][i]
    row = next(r for r in kite.positions_rows if r["tradingsymbol"] == g["tradingsymbol"])
    row["quantity"] = 0                                      # bought back in the broker's app
    kite.tools["get_trades"] = {}
    kite.call = lambda name, args=None, **_: [{"trade_id": "9", "order_id": "outside", "exchange": "NFO", "transaction_type": "BUY",
                                               "tradingsymbol": g["tradingsymbol"], "quantity": 65, "average_price": 111.0}]
    clock.set("2026-11-17 10:02")
    engine.evaluate(aid)
    assert "gap" not in engine.get(aid)["book"]              # seen once: the broker's list may be behind
    clock.set("2026-11-17 10:03")
    engine.evaluate(aid)
    assert engine.get(aid)["book"]["gap"][0]["broker"] == 0
    with pytest.raises(AlgoError, match="Match with broker"):
        engine.adjust_view(aid)
    n = len(kite.placed)
    engine.match_broker(aid)
    book = engine.get(aid)["book"]
    assert "gap" not in book and len(kite.placed) == n and book["legs"][i]["open_qty"] == 0
    assert book["legs"][i]["realized"] == pytest.approx((g["avg"] - 111.0) * 65)


def test_legs_that_match_the_broker_raise_nothing(tmp_path):
    engine, desk, kite, clock, aid = live(tmp_path)
    for minute in range(2, 8):
        clock.set(f"2026-11-17 10:0{minute}")
        engine.evaluate(aid)
    assert "gap_seen" not in engine.get(aid)["book"]


def test_payoff_range():
    def one(kind, strike, action, avg):
        return {"type": kind, "strike": strike, "action": action, "avg": avg, "open_qty": 65, "realized": 0.0, "charges": 0.0}
    assert payoff_range([one("CE", 25000, -1, 100)]) == (None, 6500)
    low, high = payoff_range([one("CE", 25000, -1, 100), one("CE", 25100, 1, 60)])
    assert (low, high) == (pytest.approx(-3900), pytest.approx(2600))
