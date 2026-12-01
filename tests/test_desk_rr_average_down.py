"""Risk:reward targets, averaging down, and what a bought leg's own exit does while it covers a sold leg: in every
backtest and algo that has them, with the guard rails that keep the loss within the first plan."""

import copy

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("mcp")

import tradingagents.dataflows.config as config_module
from desk import futures as fut, options as opt, optstrat, risk, scalein
from desk.algo import AlgoError
from desk.backtest import BacktestParams, run_strategy
from desk.fnoalgo import FnoAlgoEngine
from desk.risk import ExitRules
from desk.scalein import Adds, from_payload
from tests.test_desk_algo_steps import bought
from tests.test_desk_fno_algos import CONDOR, Clock, setup
from tests.test_desk_markets import client  # noqa: F401 - the fixture (with India VIX)
from tests.test_desk_positional import SPEC
from tests.test_desk_scaleout import days

pytestmark = pytest.mark.unit

VIX = pd.Series(14.0, index=pd.date_range("2025-12-01", "2026-12-01"))
DOWN = {"direction": "down", "unit": "pct", "adds": [{"at": 1.5, "size": 100}]}


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("BHARAT_DESK_HOME", str(tmp_path / "desk"))
    saved = copy.deepcopy(config_module._config)
    config_module.set_config({"default_exchange": "NSE"})
    yield
    config_module._config = saved


def stock(bars, adds=None, **kw):
    return run_strategy(bars, "buy_hold", None, BacktestParams(capital=100_000, slippage_bps=0, adds=adds, **kw))


# -- the rules themselves --------------------------------------------------------------------------------------------

def test_average_down_payload_and_levels():
    a = from_payload({"direction": "down", "unit": "pct", "adds": [{"at": 2, "size": 50}, {"at": 4, "size": 50}]}, "stock")
    assert a.down and a.stop_after == "risk" and a.as_dict()["direction"] == "down"
    assert scalein.of(a.as_dict()) == a
    assert a.level(100, 0) == pytest.approx(98) and a.level(100, 1, side=-1) == pytest.approx(104)
    assert a.reached(97.9, 98) and not a.reached(98.1, 98) and a.reached(104.1, 104, side=-1)
    assert a.due(-2.5, 0) and not a.due(2.5, 0) and not a.due(-3, 1)
    assert a.text("stock").startswith("average down: 50% more shares at −2% against you")
    # The first buy leaves room for the adds at their lower prices.
    assert a.first_budget(100_000, 100) == pytest.approx(100_000 / (1 + 0.5 * 0.98 + 0.5 * 0.96))
    with pytest.raises(ValueError, match="Average down: after each add the stoploss must keep"):
        from_payload({**DOWN, "stop_after": "cost"}, "stock")
    with pytest.raises(ValueError, match="never one leg on its own"):
        from_payload({**DOWN, "scope": "leg", "adds": [{"at": 10, "size": 1}]}, "structure")
    with pytest.raises(ValueError, match="cannot fall 100% or more"):
        from_payload({**DOWN, "adds": [{"at": 100, "size": 50}]}, "stock")
    assert from_payload({**DOWN, "adds": [{"at": 150, "size": 1}]}, "structure").down    # a loss past the premium
    with pytest.raises(ValueError, match="Average down: at most"):
        from_payload({**DOWN, "adds": [{"at": n, "size": 1} for n in range(1, 8)]}, "futures")
    # Adding to winners is unchanged.
    up = from_payload({"unit": "pct", "adds": [{"at": 2, "size": 50}]}, "stock")
    assert not up.down and up.level(100, 0) == pytest.approx(102) and up.due(2, 0)


def test_risk_reward_works_out_the_target_from_the_stoploss():
    assert risk.reward_targets(0, 10, 5000, 0, 0) == (0, 0)
    assert risk.reward_targets(2, 10, 5000, 0, 0) == (20, 0)                # the % stoploss when there is one
    assert risk.reward_targets(1.5, 0, 5000, 0, 0) == (0, 7500)             # else the ₹ one
    assert risk.reward_targets(None, 0, 0, 30, 900) == (30, 900)
    with pytest.raises(ValueError, match="not both"):
        risk.reward_targets(2, 10, 0, 30, 0)
    with pytest.raises(ValueError, match="needs a stoploss"):
        risk.reward_targets(2, 0, 0, 0, 0)
    with pytest.raises(ValueError, match="at most 1:20"):
        risk.reward_targets(25, 10, 0, 0, 0)


def test_max_profit_at_expiry_of_option_legs():
    fly = [{"type": "CE", "strike": 25000, "action": -1, "price": 120, "quantity": 65},
           {"type": "PE", "strike": 25000, "action": -1, "price": 120, "quantity": 65},
           {"type": "CE", "strike": 25250, "action": 1, "price": 57.5, "quantity": 65},
           {"type": "PE", "strike": 24750, "action": 1, "price": 57.5, "quantity": 65}]
    assert optstrat.expiry_max_profit(fly) == pytest.approx((240 - 115) * 65)
    assert optstrat.expiry_max_profit(fly[2:]) is None                       # bought calls: no ceiling
    assert optstrat.expiry_max_profit([{**fly[0], "expiry": "a"}, {**fly[2], "expiry": "b"}]) is None


# -- stock backtest ----------------------------------------------------------------------------------------------------

def test_stock_backtest_averages_down_and_the_loss_stays_within_the_first_plan():
    closes = [100, 100, 98, 99, 103, 106] + [106] * 30
    r = stock(days(closes), Adds(unit="pct", levels=(1.5,), sizes=(100,), direction="down"),
              exits=ExitRules(unit="pct", stop_loss=5))
    t = r["trades"][0]
    first = t["quantity"] - t["adds"][0]["quantity"]
    assert t["adds"][0]["price"] == pytest.approx(98.5) and t["adds"][0]["quantity"] == first
    assert t["average_price"] == pytest.approx(99.25, abs=0.01)
    # The stoploss of all the shares moved closer: the planned loss (first × ₹5) at the new, larger size.
    assert t["quantity"] * (t["average_price"] - t["adds"][0]["stop"]) == pytest.approx(first * 5, abs=2)
    assert t["adds"][0]["stop"] > 95 and r["adds_compare"]["direction"] == "down" if "adds_compare" in r else True

    falls = [100, 100, 98, 94, 90] + [90] * 30
    lost = stock(days(falls), Adds(unit="pct", levels=(1.5,), sizes=(100,), direction="down"),
                 exits=ExitRules(unit="pct", stop_loss=5))["trades"][0]
    assert lost["exit"] == "stoploss moved after adding"
    first = lost["quantity"] - lost["adds"][0]["quantity"]
    # Before charges the whole, doubled position loses what the first buy's 5% stoploss planned, no more.
    assert lost["quantity"] * (lost["average_price"] - lost["exit_price"]) == pytest.approx(first * 5, abs=2)

    beyond = stock(days(falls), Adds(unit="pct", levels=(6,), sizes=(100,), direction="down"),
                   exits=ExitRules(unit="pct", stop_loss=5))
    assert "adds" not in beyond["trades"][0] and beyond["trades"][0]["exit"] == "stoploss"   # the stop came first
    with pytest.raises(ValueError, match="Average down needs a stoploss"):
        stock(days(falls), Adds(unit="pct", levels=(2,), sizes=(100,), direction="down"))


def test_stock_backtest_does_not_average_down_into_a_gap_through_the_stoploss():
    closes = [100, 100, 100, 90, 90] + [90] * 30
    bars = days(closes)
    bars.iloc[3, bars.columns.get_loc("Open")] = 90.0                       # opens 10% down, through the stoploss
    bars.iloc[3, bars.columns.get_loc("High")] = 90.0
    r = stock(bars, Adds(unit="pct", levels=(2,), sizes=(100,), direction="down"), exits=ExitRules(unit="pct", stop_loss=5))
    t = r["trades"][0]
    assert "adds" not in t and t["exit"] == "stoploss" and t["exit_price"] == pytest.approx(90)


# -- futures and options backtests -------------------------------------------------------------------------------------

def test_futures_backtest_averages_down_long_and_short():
    closes = [20000, 20000, 19880, 19950, 20100, 20200] + [20200] * 30
    bars = days(closes)
    signal = pd.Series(1, index=bars.index)
    r = fut.run_futures(bars, signal, underlying="NIFTY", lot_size=75, lots=1, capital=5_000_000, continuous=False,
                        slippage_pct=0, stop_rs=15_000,
                        adds=Adds(unit="points", levels=(100,), sizes=(1,), direction="down"))
    t = r["trades"][0]
    assert t["lots"] == 2 and t["adds"][0]["price"] == pytest.approx(19900) and t["average_price"] == pytest.approx(19950)
    # Two lots now: the ₹15,000 (plus charges) is reached 100 points from the average, not 200.
    assert t["adds"][0]["stop"] == pytest.approx(19850)
    up = [20000, 20000, 20120, 20300, 20400] + [20400] * 30
    sbars = days(up)
    short = pd.Series(0, index=sbars.index)
    short.iloc[0] = 1
    s = fut.run_futures(sbars, short, underlying="NIFTY", lot_size=75, lots=1, capital=5_000_000, continuous=False,
                        slippage_pct=0, direction="short", stop_pct=1,
                        adds=Adds(unit="points", levels=(100,), sizes=(1,), direction="down"))
    st = s["trades"][0]
    assert st["adds"][0]["price"] == pytest.approx(20100) and st["exit"] == "stoploss moved after adding"
    # Planned loss 75 × 200 points; two lots at 20,050 lose that at 20,150.
    assert st["exit_price"] == pytest.approx(20150)
    with pytest.raises(ValueError, match="needs a stoploss"):
        fut.run_futures(bars, signal, underlying="NIFTY", lot_size=75, continuous=False,
                        adds=Adds(unit="points", levels=(100,), sizes=(1,), direction="down"))


def test_futures_backtest_risk_reward_target():
    closes = [20000, 20000, 20100, 20250, 20500] + [20500] * 30
    bars = days(closes)
    signal = pd.Series(1, index=bars.index)
    r = fut.run_futures(bars, signal, underlying="NIFTY", lot_size=75, capital=5_000_000, continuous=False,
                        slippage_pct=0, stop_pct=0.5, rr=2)
    assert r["params"]["target_pct"] == 1.0 and r["params"]["rr"] == 2
    assert r["trades"][0]["exit"] == "target" and r["trades"][0]["exit_price"] == pytest.approx(20200)
    with pytest.raises(ValueError, match="not both"):
        fut.run_futures(bars, signal, underlying="NIFTY", lot_size=75, continuous=False, stop_pct=0.5, target_pct=2, rr=2)


def test_bought_options_average_down_and_risk_reward():
    closes = np.r_[np.full(3, 24000.0), np.linspace(24000, 23700, 6), np.linspace(23700, 24300, 10), np.full(20, 24300.0)]
    bars = days(closes)
    positions = pd.Series(1, index=bars.index)
    adds = Adds(unit="pct", levels=(20,), sizes=(1,), direction="down")
    r = opt.run_options("NIFTY", bars, positions, VIX, capital=1_000_000, lots=1, lot_size=65, stop_pct=60,
                        target_pct=0, adds=adds)
    made = [a for t in r["trades"] for a in t.get("adds", []) if a["lots"]]
    assert made and all(a["price"] < t["entry_price"] for t in r["trades"] for a in t.get("adds", []) if a["lots"])
    assert "adds_compare" not in r                            # only run_all adds the comparison
    with pytest.raises(ValueError, match="needs a stoploss"):
        opt.run_options("NIFTY", bars, positions, VIX, capital=1_000_000, lots=1, lot_size=65, stop_pct=0, adds=adds)
    rr = opt.run_options("NIFTY", bars, positions, VIX, capital=1_000_000, lots=1, lot_size=65, stop_pct=30,
                         target_pct=0, rr=2)
    assert rr["params"]["rr"] == 2
    same = opt.run_options("NIFTY", bars, positions, VIX, capital=1_000_000, lots=1, lot_size=65, stop_pct=30,
                           target_pct=60)
    assert rr["trades"] == same["trades"]                     # 1:2 on a 30% stoploss is a 60% target


# -- option strategy backtest ------------------------------------------------------------------------------------------

FLY = [{"side": "SELL", "type": "CE", "strikes": 0, "lots": 1}, {"side": "SELL", "type": "PE", "strikes": 0, "lots": 1},
       {"side": "BUY", "type": "CE", "strikes": 5, "lots": 1}, {"side": "BUY", "type": "PE", "strikes": -5, "lots": 1}]


def structure(bars, **kw):
    return optstrat.run_structure("NIFTY", bars, VIX, structure="custom", legs=FLY, mode="positional", lot_size=65,
                                  capital=5_000_000, weekdays=(0, 1, 2, 3, 4), min_days=3, slippage_pct=0, **kw)


def test_option_strategy_risk_reward_and_average_down():
    bars = days(np.full(40, 24000.0))
    base = structure(bars, stop_rs=4000, target_rs=8000)
    rr = structure(bars, stop_rs=4000, rr=2)
    assert rr["params"]["target_rs"] == 8000 and rr["params"]["rr"] == 2 and rr["trades"] == base["trades"]
    moving = days(np.r_[np.full(3, 24000.0), np.linspace(24000, 24600, 8), np.full(30, 24600.0)])
    down = structure(moving, stop_rs=30_000, adds=Adds(unit="rs", levels=(1500,), sizes=(1,), direction="down"))
    added = [a for t in down["trades"] for a in t.get("adds", []) if a["lots"]]
    assert added and all(t["pnl"] >= -30_000 - 2_000 for t in down["trades"])     # the cap, plus charges and gaps
    with pytest.raises(ValueError, match="needs a stoploss"):
        structure(moving, adds=Adds(unit="rs", levels=(1500,), sizes=(1,), direction="down"))
    with pytest.raises(ValueError, match="hedged strategies only"):
        optstrat.run_structure("NIFTY", moving, VIX, structure="short_straddle", mode="positional", lot_size=65,
                               stop_rs=5000, adds=Adds(unit="rs", levels=(1500,), sizes=(1,), direction="down"))


def test_option_strategy_bought_leg_choice():
    # The index rises: the bought PE wing decays past a 50% stoploss while the trade as a whole is fine.
    bars = days(np.r_[np.full(3, 24000.0), np.linspace(24000, 24250, 6), np.full(30, 24250.0)])
    rules = ExitRules(unit="pct", stop_loss=50)
    every = structure(bars, leg_exits=rules, leg_scope="all", hedge_exit="all")
    assert any("on a bought leg" in t["exit"] for t in every["trades"])
    hold = structure(bars, leg_exits=ExitRules(unit="pct", stop_loss=50), leg_scope="bought", hedge_exit="hold")
    assert not any("bought leg" in t["exit"] for t in hold["trades"]) and hold["metrics"]["legs_stopped"] == 0
    side = structure(bars, leg_exits=ExitRules(unit="pct", stop_loss=50), leg_scope="bought", hedge_exit="side")
    assert not any("bought leg" in t["exit"] for t in side["trades"]) and side["metrics"]["legs_stopped"] >= 1
    assert side["params"]["hedge_exit"] == "side"
    with pytest.raises(ValueError, match="hedge_exit"):
        structure(bars, hedge_exit="maybe")


# -- F&O algos (paper; live uses the same checks) --------------------------------------------------------------------

FNO_FLY = {"name": "Fly", "kind": "structure", "structure": "custom", "underlying": "NIFTY", "expiry_kind": "weekly",
           "schedule": "intraday", "entry_time": "09:35", "exit_time": "14:55", "lots": 1, "mode": "paper",
           "legs": [{"side": x["side"], "type": x["type"], "strikes": x["strikes"], "lots": 1, "expiry": "near"}
                    for x in FLY]}


def enter(tmp_path, spec):
    clock = Clock("2026-11-17 09:35")
    engine, desk, prices = setup(tmp_path, clock)
    algo = engine.create(spec)
    engine.set_enabled(algo["id"], True)
    book = engine.evaluate(algo["id"])["algo"]["book"]
    clock.set("2026-11-17 10:30")
    return engine, prices, algo, book


def move(prices, book, bought_loss, sold_gain):
    """Bought legs lose ``bought_loss``, sold legs make ``sold_gain`` (rupees, split evenly)."""
    for g in book["legs"]:
        share = (bought_loss if g["action"] > 0 else sold_gain) / 2
        prices.override[g["instrument"]] = round(g["avg"] - share / g["open_qty"], 2)


def test_fno_algo_risk_reward_target_and_checks(tmp_path):
    engine, prices, algo, book = enter(tmp_path, {**FNO_FLY, "max_loss": 5000, "rr": 0.2})
    assert "target 1:0.2 risk:reward (₹1,000)" in algo["log"][-1]["message"]
    move(prices, book, 500, 1700)                                    # +₹1,200 before charges: past ₹1,000
    out = engine.evaluate(algo["id"])["algo"]
    assert out["book"] is None and out["history"][-1]["reason"].startswith("target (1:0.2 risk:reward): ₹")
    with pytest.raises(AlgoError, match="not both"):
        engine.create({**FNO_FLY, "name": "Both", "max_loss": 5000, "target": 3000, "rr": 2})
    with pytest.raises(AlgoError, match="needs a stoploss"):
        engine.create({**FNO_FLY, "name": "None", "rr": 2})
    pct = engine.create({**FNO_FLY, "name": "Pct", "max_loss": 5000, "stop_pct": 40, "rr": 1.5})
    from desk.fnoalgo import targets
    assert targets(pct) == (60, 0)


def test_fno_algo_warns_when_a_risk_reward_target_is_out_of_reach(tmp_path):
    engine, _, _ = setup(tmp_path, Clock("2026-11-17 09:35"))
    algo = {**engine.validate({**FNO_FLY, "max_loss": 5000, "rr": 3}), "id": "x"}
    legs = [{"type": "CE", "strike": 25000.0, "action": -1, "price": 120, "quantity": 65, "tradingsymbol": "A"},
            {"type": "PE", "strike": 25000.0, "action": -1, "price": 120, "quantity": 65, "tradingsymbol": "B"},
            {"type": "CE", "strike": 25250.0, "action": 1, "price": 57.5, "quantity": 65, "tradingsymbol": "C"},
            {"type": "PE", "strike": 24750.0, "action": 1, "price": 57.5, "quantity": 65, "tradingsymbol": "D"}]
    warnings = FnoAlgoEngine.exit_checks(algo, legs)
    assert any("can never be reached" in w and "₹8,125" in w and "1:1.62" in w for w in warnings)
    ok = {**engine.validate({**FNO_FLY, "max_loss": 5000, "rr": 1}), "id": "y"}
    assert not any("can never be reached" in w for w in FnoAlgoEngine.exit_checks(ok, legs))
    rules = {**engine.validate({**FNO_FLY, "max_loss": 5000, "leg_scope": "all",
                                "leg_exits": {"unit": "pct", "stop_loss": 30}}), "id": "z"}
    text = " ".join(FnoAlgoEngine.exit_checks(rules, legs))
    assert "comes before your ₹5,000 maximum loss" in text and "closes every leg" in text


def test_fno_algo_averages_down_a_hedged_strategy_within_the_maximum_loss(tmp_path):
    spec = {**CONDOR, "lots": 1, "max_loss": 20_000,
            "adds": {"direction": "down", "unit": "rs", "adds": [{"at": 1000, "size": 1}]}}
    engine, prices, algo, book = enter(tmp_path, spec)
    assert "average down: 1 lot at ₹1,000 loss a lot" in algo["log"][-1]["message"]
    for g in book["legs"]:                                         # every premium up 30%: the condor loses
        prices.override[g["instrument"]] = round(g["avg"] * 1.3, 2)
    out = engine.evaluate(algo["id"])["algo"]
    assert out["book"]["lots_open"] == 2 and out["book"]["adds_done"] == 1
    assert out["book"]["floor"] == -20_000
    assert any(e["message"].startswith("Average down 1 (loss") for e in out["log"])
    with pytest.raises(AlgoError, match="hedged strategies only"):
        engine.create({**CONDOR, "name": "Naked", "structure": "short_straddle", "max_loss": 5000,
                       "adds": spec["adds"]})
    with pytest.raises(AlgoError, match="needs a stoploss"):
        engine.create({**CONDOR, "name": "Nostop", "adds": spec["adds"]})


def test_fno_algo_bought_leg_choice(tmp_path):
    rules = {"unit": "pct", "stop_loss": 50}
    # Close every leg (the default): the green trade closes when a wing loses half its premium.
    engine, prices, algo, book = enter(tmp_path, {**FNO_FLY, "max_loss": 5000, "leg_scope": "all", "leg_exits": rules})
    move(prices, book, 5200, 7000)
    out = engine.evaluate(algo["id"])["algo"]
    assert out["book"] is None and "every leg is closed" in out["history"][-1]["reason"]

    (tmp_path / "hold").mkdir()
    (tmp_path / "side").mkdir()
    engine, prices, algo, book = enter(tmp_path / "hold", {**FNO_FLY, "max_loss": 5000, "leg_scope": "bought",
                                                            "leg_exits": rules, "hedge_exit": "hold"})
    move(prices, book, 5200, 7000)
    out = engine.evaluate(algo["id"])["algo"]
    assert out["book"] is not None and all(g["open_qty"] for g in out["book"]["legs"])
    assert any("Kept open: it covers the sold" in e["message"] for e in out["log"])

    engine, prices, algo, book = enter(tmp_path / "side", {**FNO_FLY, "max_loss": 5000, "leg_scope": "bought",
                                                            "leg_exits": rules, "hedge_exit": "side"})
    move(prices, book, 5200, 7000)
    out = engine.evaluate(algo["id"])["algo"]
    # Both wings hit their stoploss: each closes with the sold leg of its type, so every leg is flat.
    assert out["book"] is None and out["history"][-1]["reason"] == "every leg has exited on its own rules"
    assert any("Closing its side: buying back" in e["message"] for e in out["log"])


def test_fno_algo_side_choice_closes_only_that_side(tmp_path):
    rules = {"unit": "pct", "stop_loss": 50}
    engine, prices, algo, book = enter(tmp_path, {**FNO_FLY, "max_loss": 50_000, "leg_scope": "bought",
                                                  "leg_exits": rules, "hedge_exit": "side"})
    wing = next(g for g in book["legs"] if g["action"] > 0 and g["type"] == "PE")
    prices.override[wing["instrument"]] = round(wing["avg"] * 0.4, 2)          # only the PE wing past its stop
    out = engine.evaluate(algo["id"])["algo"]
    left = {(g["type"], g["action"]): g["open_qty"] for g in out["book"]["legs"]}
    assert left[("PE", 1)] == 0 and left[("PE", -1)] == 0
    assert left[("CE", 1)] == 65 and left[("CE", -1)] == 65


def test_fno_algo_old_saved_algos_keep_their_behaviour(tmp_path):
    engine, _, _ = setup(tmp_path, Clock("2026-11-17 09:00"))
    algo = engine.create({**FNO_FLY, "max_loss": 5000})
    saved = engine.get(algo["id"])
    saved.pop("rr")
    saved.pop("hedge_exit")
    from desk.fnoalgo import targets
    assert targets(saved) == (0, 0)
    same = engine.update(algo["id"], {**FNO_FLY, "max_loss": 5000})
    assert not any(e["message"].startswith("Edited") for e in same["log"])


# -- stock algo ------------------------------------------------------------------------------------------------------

def test_stock_algo_averages_down_and_never_past_its_stoploss(tmp_path):
    spec = {**SPEC, "name": "Avg", "trade_type": "intraday", "exits": {"unit": "pct", "stop_loss": 3},
            "adds": {**DOWN, "adds": [{"at": 1.5, "size": 100}]}}
    engine, algo, at = bought(tmp_path, spec)
    held, entry = algo["position"], algo["average_price"]
    algo = at("10:00", round(entry * 0.99, 2))                         # 1% down: not yet
    assert algo["position"] == held
    algo = at("10:02", round(entry * 0.984, 2))                        # past 1.5% down: the add
    assert algo["position"] == 2 * held and algo["adds_done"] == 1
    stop = algo["add_stop"]
    assert stop > entry * 0.97                                          # closer than the first 3% stoploss
    assert algo["position"] * (algo["average_price"] - stop) == pytest.approx(algo["risk0"], abs=algo["position"] * 0.02)
    algo = at("10:05", round(stop - 0.05, 2))
    assert algo["position"] == 0
    with pytest.raises(AlgoError, match="Average down needs a stoploss"):
        engine.create({**SPEC, "name": "Bare", "exits": {"unit": "pct", "target": 5}, "adds": DOWN})


# -- the API ---------------------------------------------------------------------------------------------------------

def test_api_backtests_take_risk_reward_average_down_and_the_bought_leg_choice(client):  # noqa: F811 - the fixture
    down = {"direction": "down", "unit": "pct", "adds": [{"at": 3, "size": 50}]}
    body = {"symbol": "RELIANCE", "start": "2022-06-01", "end": "2024-03-01", "strategy": "ema_cross",
            "exits": {"unit": "pct", "stop_loss": 6}, "adds": down}
    r = client.post("/api/backtest/strategy", json=body).json()
    assert r["params"]["adds"]["direction"] == "down" and r["adds_compare"]["direction"] == "down"
    bare = client.post("/api/backtest/strategy", json={**body, "exits": {"unit": "pct", "target": 9}})
    assert bare.status_code == 400 and "needs a stoploss" in bare.json()["error"]
    futures = client.post("/api/backtest/futures", json={"underlying": "NIFTY", "start": "2022-06-01", "end": "2024-03-01",
                                                         "strategy": "ema_cross", "stop_pct": 1, "rr": 2})
    assert futures.status_code == 200 and futures.json()["params"]["target_pct"] == 2
    both = client.post("/api/backtest/futures", json={"underlying": "NIFTY", "start": "2022-06-01", "end": "2024-03-01",
                                                      "strategy": "ema_cross", "stop_pct": 1, "target_pct": 3, "rr": 2})
    assert both.status_code == 400 and "not both" in both.json()["error"]
    options = client.post("/api/backtest/options", json={"underlying": "NIFTY", "start": "2024-06-01", "end": "2026-11-01",
                                                         "strategy": "supertrend", "stop_pct": 30, "target_pct": 0, "rr": 2})
    assert options.status_code == 200, options.json()
    assert options.json()["params"]["rr"] == 2
    structure = client.post("/api/backtest/structure", json={
        "structure": "iron_condor", "underlying": "NIFTY", "mode": "positional", "start": "2024-06-01",
        "end": "2026-10-30", "stop_rs": 5000, "rr": 1, "leg_scope": "bought", "hedge_exit": "hold",
        "leg_exits": {"unit": "pct", "stop_loss": 50}, "premiums": "model",
        "adds": {"direction": "down", "unit": "rs", "adds": [{"at": 1500, "size": 1}]}})
    assert structure.status_code == 200, structure.json()
    p = structure.json()["params"]
    assert p["target_rs"] == 5000 and p["hedge_exit"] == "hold" and p["adds"]["direction"] == "down"
