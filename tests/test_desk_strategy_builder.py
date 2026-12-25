"""How the legs of an option strategy work together (``desk.legplay``) in the backtest: waiting legs, one leg closing the
others, entering again, and the simulator's 1-minute prices."""

from datetime import date

import numpy as np
import pandas as pd
import pytest

from desk import legplay, optstrat
from desk.optstrat import leg_out, legs_text, own_legs
from desk.risk import ExitRules, from_payload

from .test_desk_exits import VIX, straddle_bars

pytestmark = pytest.mark.unit

STRADDLE = [{"side": "SELL", "type": "CE", "strikes": 0}, {"side": "SELL", "type": "PE", "strikes": 0}]


def day_bars(path, start="2026-01-05", minutes=5):
    """One day of candles whose index follows ``path`` (index levels, one a candle, joined open to close)."""
    first = pd.Timestamp(start) + pd.Timedelta(hours=9, minutes=15)
    index = pd.date_range(first, periods=375 // minutes, freq=f"{minutes}min")
    path = [*path, *[path[-1]] * (len(index) + 1 - len(path))]
    o, c = np.array(path[:-1], float), np.array(path[1:], float)
    return pd.DataFrame({"Open": o, "High": np.maximum(o, c), "Low": np.minimum(o, c), "Close": c, "Volume": 1.0}, index=index)


def run(bars, legs=None, play=None, **kw):
    kw = {"structure": "custom", "mode": "intraday", "lot_size": 75, "expiry_kind": "weekly", "slippage_pct": 0, **kw}
    if play:
        kw["play"] = legplay.from_payload(play)
    return optstrat.run_structure("NIFTY", bars, VIX, legs=legs or STRADDLE, **kw)


# -- settings ---------------------------------------------------------------------------------------------------------


def test_new_leg_settings_are_kept_and_worded():
    raw = [{**STRADDLE[0], "premium": 100, "premium_rule": "min",
            "exits": {"unit": "pct", "stop_loss": 30, "reentry": 2, "reentry_mode": "same_strike", "reentry_wait": 5,
                      "target": 50, "target_reentry": 1, "target_mode": "at_once"}},
           {**STRADDLE[1], "enter": {"kind": "range", "until": "9:45", "side": "low", "of": "index"}}]
    legs = own_legs(raw)
    assert own_legs([leg_out(x) for x in legs]) == legs
    text = legs_text(legs)
    assert "priced ≥₹100" in text and "re-enter up to 2× after stoploss" in text and "below the low of the index until 09:45" in text


@pytest.mark.parametrize("raw, fragment", [
    ({"on_leg_close": "all", "others_cost": "all"}, "no other leg is left"), ({"no_reentry_after": "25:00"}, "time like"),
    ({"after_stop": {"times": 9}}, "from 0 to 5"), ({"after_stop": {"times": 1, "mode": "x"}}, "opposite"),
    ({"move": {"way": "down", "by": 100}}, "100% or more"), ({"atm_from": "x"}, "index or its future")])
def test_bad_plays_are_refused(raw, fragment):
    with pytest.raises(ValueError, match=fragment):
        legplay.from_payload(raw)


def test_day_long_rules_are_for_intraday_and_need_their_stoploss():
    with pytest.raises(ValueError, match="intraday strategies"):
        legplay.from_payload({"after_stop": {"times": 1}}, "positional")
    with pytest.raises(ValueError, match="needs a stoploss on the whole position"):
        run(day_bars([24000]), play={"after_stop": {"times": 1}})
    with pytest.raises(ValueError, match="intraday strategies"):
        run(straddle_bars(), [STRADDLE[0], {**STRADDLE[1], "enter": {"kind": "move", "way": "up", "by": 5}}], mode="positional")
    with pytest.raises(ValueError, match="after its entry time"):
        run(straddle_bars(), [{**STRADDLE[0], "enter": {"kind": "range", "until": "09:16"}}])


def test_saved_rules_without_the_new_fields_compare_equal():
    assert "target_reentry" not in ExitRules(stop_loss=10).as_dict() and legplay.NO_PLAY.as_dict() == {}
    with pytest.raises(ValueError, match="for option legs"):
        from_payload({"target": 5, "target_reentry": 1})
    with pytest.raises(ValueError, match="needs a target"):
        from_payload({"stop_loss": 5, "target_reentry": 1}, "Leg 1")


# -- one leg closing --------------------------------------------------------------------------------------------------

RISE = [24000, 24000, 24010, 24060, 24120, 24180, 24200]


def test_one_leg_stoploss_closes_every_leg_when_asked():
    rules = ExitRules(unit="pct", stop_loss=30)
    alone = run(day_bars(RISE), leg_exits=rules)["trades"][0]
    every = run(day_bars(RISE), leg_exits=rules, play={"on_leg_close": "all"})["trades"][0]
    assert alone["exit"] == "time exit" and alone["legs_stopped"] == 1
    assert every["exit"] == "stoploss on one leg closes every leg" and every["exit_date"] < alone["exit_date"]
    call, put = every["legs"]
    assert call["exit"] == pytest.approx(call["entry"] * 1.3, abs=0.02) and put["exit"] < put["entry"]


def test_other_legs_move_to_cost_when_one_closes():
    path = [*RISE, 24150, 24080, 24000, 23950, 23900]
    rules = ExitRules(unit="pct", stop_loss=30)
    plain = run(day_bars(path), leg_exits=rules)["trades"][0]
    moved = run(day_bars(path), leg_exits=rules, play={"others_cost": "all"})["trades"][0]
    put, put_plain = moved["legs"][1], plain["legs"][1]
    assert put["exit"] == pytest.approx(put["entry"], abs=0.02)             # back at its entry price: out at no loss
    assert put_plain["exit"] > put["exit"] and moved["legs_stopped"] == 2


def test_a_hedge_covering_a_sold_leg_keeps_its_own_rules():
    sold, bought = {"action": -1, "type": "CE"}, {"action": 1, "type": "CE"}
    assert legplay.covers(bought, [sold, bought], lambda g: True)
    assert not legplay.covers(sold, [sold, bought], lambda g: True)
    assert not legplay.covers(bought, [sold, bought], lambda g: g is bought)


# -- re-entry ---------------------------------------------------------------------------------------------------------


def test_leg_enters_again_after_its_target_and_not_after_the_cut_off():
    legs = [{**STRADDLE[0], "exits": {"unit": "pct", "target": 20, "target_reentry": 1, "target_mode": "same_strike"}}, STRADDLE[1]]
    fall = [24000, 24000, 23980, 23940, 23900, 23900, 23850, 23800]
    again = run(day_bars(fall), legs)["trades"][0]
    assert again["reentries"] == 1 and [g["type"] for g in again["legs"]].count("CE") == 2
    assert again["legs"][0]["strike"] == again["legs"][2]["strike"]
    late = run(day_bars(fall), legs, {"no_reentry_after": "09:25"})["trades"][0]
    assert late["reentries"] == 0
    waits = [{**legs[0], "exits": {**legs[0]["exits"], "target_wait": 30}}, legs[1]]
    slow = run(day_bars(fall), waits)["trades"][0]
    gap = pd.Timestamp(slow["legs"][2]["entry_time"]) - pd.Timestamp(again["legs"][2]["entry_time"])
    assert gap == pd.Timedelta(minutes=30)


@pytest.mark.parametrize("mode", ["fresh", "same", "opposite"])
def test_the_whole_position_enters_again_after_its_stoploss(mode):
    r = run(day_bars([24000, 24000, 24100, 24250, 24300, 24300]), stop_pct=10,
            play={"after_stop": {"times": 1, "mode": mode, "wait": 10}})
    first, second = r["trades"][:2]
    assert first["exit"] == "stoploss" and second["entry_after"] == "stop" and len(r["trades"]) == 2
    waited = pd.Timestamp(second["entry_date"]) - pd.Timestamp(first["exit_date"])
    assert waited == pd.Timedelta(minutes=15)                               # the exit candle's end, then 10 minutes
    strikes = [g["strike"] for g in second["legs"]]
    assert (strikes == [g["strike"] for g in first["legs"]]) == (mode == "same")
    assert {g["side"] for g in second["legs"]} == ({"BUY"} if mode == "opposite" else {"SELL"})
    assert r["metrics"]["positions_again"] == 1
    # Each trade's own money adds up to the account's.
    assert sum(t["pnl"] for t in r["trades"]) == pytest.approx(r["equity"][-1][1] - r["params"]["capital"], abs=1)


# -- entries that wait ------------------------------------------------------------------------------------------------


def test_a_leg_waits_for_the_index_to_leave_its_opening_range():
    path = [24000, 24000, 24020, 23990, 24005, 24010, 24015, 24060, 24100]
    legs = [{"side": "BUY", "type": "CE", "strikes": 0, "enter": {"kind": "range", "until": "09:45", "side": "high", "of": "index"}}]
    t = run(day_bars(path), legs)["trades"][0]
    assert t["legs"][0]["entry_time"] == "2026-01-05 09:45" and t["legs"][0]["strike"] == 24000
    flat = run(day_bars([24000]), legs)
    assert not flat["trades"]
    assert any("no waiting leg entered: 1" in n.lower() for n in flat["notes"])


def test_a_leg_waits_for_its_premium_to_move_and_fills_at_that_price():
    legs = [{"side": "BUY", "type": "CE", "strikes": 0, "enter": {"kind": "move", "way": "up", "by": 20, "unit": "rs"}}]
    r = run(day_bars([24000, 24000, 24010, 24020, 24100, 24150]), legs)
    start = legplay.moved_level({"way": "up", "by": 20, "unit": "rs"}, 0)
    assert start == 20 and r["trades"][0]["legs"][0]["entry_time"] == "2026-01-05 09:30"


def test_the_position_waits_for_its_combined_premium():
    bars = day_bars([24000, 24000, 24000, 24040, 24120, 24200, 24200])
    r = run(bars, play={"move": {"way": "up", "by": 5}})
    t = r["trades"][0]
    assert t["entry_date"] > "2026-01-05 09:20" and {g["strike"] for g in t["legs"]} == {24000.0}
    still = run(day_bars([24000]), play={"move": {"way": "up", "by": 50}})
    assert not still["trades"] and any("never moved enough to enter: 1" in n for n in still["notes"])


def test_a_debit_position_counts_its_premium_the_same_way():
    up = {"way": "up", "by": 10, "unit": "pct"}
    assert legplay.move_reached(up, -100, -111) and not legplay.move_reached(up, -100, -105)
    assert legplay.move_reached({**up, "way": "down"}, 100, 89)


def test_an_uncovered_sold_leg_is_warned_about():
    legs = [STRADDLE[0], {"side": "BUY", "type": "CE", "strikes": 4, "enter": {"kind": "move", "way": "up", "by": 5}}]
    assert any("uncovered" in w for w in run(day_bars([24000]), legs)["warnings"])


def test_a_strike_priced_at_least_or_at_most():
    priced = [(0, 120.0), (1, 98.0), (2, 78.0)]
    assert optstrat.nearest_price(priced, 100) == 1
    assert optstrat.nearest_price(priced, 100, "min") == 0 and optstrat.nearest_price(priced, 90, "max") == 2
    assert optstrat.nearest_price(priced, 500, "min") is None
    r = run(day_bars([24000]), [{**STRADDLE[0], "premium": 5000, "premium_rule": "min"}])
    assert not r["trades"] and r["metrics"]["days_held_leg_price"] == 1


# -- prices and the result --------------------------------------------------------------------------------------------


class Minutes:
    """A stand-in for ``simulator.SimHistory``: the 24000 call falls ₹0.10 a minute from ₹150."""

    def closes(self, underlying, day, expiry, strike, kind):
        return np.array([15000 - 10 * k for k in range(376)]) if (strike, kind) == (24000.0, "CE") else None

    def expiry_on(self, underlying, day):
        return date(2026, 1, 6)


def test_downloaded_minute_prices_are_used_at_the_open_and_the_close():
    # The index moves a little inside every candle, so its open and its close are told apart.
    r = run(day_bars([24000 + n % 2 for n in range(76)]), minutes=Minutes())
    call = r["trades"][0]["legs"][0]
    assert call["entry"] == 149.5                                           # 09:20, five minutes in
    assert call["exit"] == 113.5                                            # the close of the 15:15 candle, 15:20
    assert r["pricing"]["minute"] == 2 and r["pricing"]["model"] == 2       # the put is not stored: modelled
    assert call["expiry"] == "2026-01-06"


def test_each_trade_carries_its_costs_and_its_day():
    t = run(straddle_bars(), slippage_pct=1.0)["trades"][0]
    assert t["dte"] == 1 and t["vix"] == 14.0
    assert t["charges"] > t["brokerage"] == pytest.approx(4 * 23.6) and t["slippage"] > 0
    gross = sum((g["exit"] - g["entry"]) * g["quantity"] * (1 if g["side"] == "BUY" else -1) for g in t["legs"])
    assert t["pnl"] == pytest.approx(gross - t["charges"], abs=3)
