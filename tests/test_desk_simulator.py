"""Option simulator (desk/simulator.py): stored 1-minute history, the clock, the chain and positions."""

import gzip
import json
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest

from desk.simulator import SimHistory, SimStore, Simulator, check_legs, snap, step_moment

NOW = pd.Timestamp("2026-12-17 16:00")
DAY = date(2026, 1, 7)               # a Wednesday; the NIFTY weekly expires on Tuesday 13 Jan
EXPIRY = date(2026, 1, 13)


def epoch(day, hh, mm):
    return int((datetime(day.year, day.month, day.day, hh, mm) - timedelta(hours=5, minutes=30)).replace(tzinfo=UTC).timestamp())


def day_file(day=DAY, spot0=26000.0, spike_at=None):
    """A rolling file: ATM-2..ATM+2 calls and puts, the index rising 1 point a minute, every minute 09:15-15:29."""
    series = {}
    for k in range(-2, 3):
        for kind in ("CALL", "PUT"):
            name = ("ATM" if k == 0 else f"ATM{k:+d}") + "_" + kind
            col = {c: [] for c in ("timestamp", "open", "high", "low", "close", "strike", "spot", "iv", "oi", "volume")}
            for m in range(375):
                spot = spot0 + m
                strike = round(spot0 / 50) * 50 + k * 50
                intrinsic = max(spot - strike, 0) if kind == "CALL" else max(strike - spot, 0)
                price = intrinsic + 80.0 - m * 0.1
                if spike_at is not None and m == spike_at and k == 0 and kind == "CALL":
                    price *= 5
                col["timestamp"].append(epoch(day, 9, 15) + 60 * m)
                for c in ("open", "high", "low", "close"):
                    col[c].append(round(price, 2))
                col["strike"].append(float(strike))
                col["spot"].append(spot)
                col["iv"].append(12.0)
                col["oi"].append(1_000_000 + m * 100 + (k + 2) * 10)
                col["volume"].append(1000)
            series[name] = col
    return gzip.compress(json.dumps({"index": "NIFTY", "from": str(day), "to": str(day), "series": series}).encode())


@pytest.fixture
def history(tmp_path):
    h = SimHistory(tmp_path / "sim.db")
    h.store("NIFTY", h.parse(day_file(spike_at=60), lambda d: EXPIRY))
    return h


@pytest.fixture
def sim(history):
    return Simulator(history, now=lambda: NOW, vix=lambda d: 0.12)


def test_parse_store_and_minute_lookup_without_lookahead(history):
    got = history.minute("NIFTY", DAY, EXPIRY, 1016)
    # 10:16 shows the close of the 10:15 candle (minute 60 from the open), the spike there replaced by its neighbours.
    call = got[(26000.0, "CE")]
    assert call["hhmm"] == 1016 and call["price"] == pytest.approx(61 + 80 - 6.1, abs=0.01)   # the median of the spike and its neighbours
    assert history.minute("NIFTY", DAY, EXPIRY, 915)[(26000.0, "CE")]["price"] == pytest.approx(80.0)
    assert call["oi_open"] == 1_000_000 + 20 and call["oi"] > call["oi_open"]
    assert history.spot_day("NIFTY", DAY)[0] == (915, 26000.0)
    assert history.status()["stored"]["NIFTY"] == {"days": 1, "first": "2026-01-07", "last": "2026-01-07"}
    assert history.expiry_on("NIFTY", DAY) == EXPIRY and not history.has_day("NIFTY", date(2026, 1, 8))


def test_holiday_expiry_moves_to_the_last_stored_day(tmp_path):
    h = SimHistory(tmp_path / "sim.db")
    h.store("NIFTY", h.parse(day_file(), lambda d: date(2026, 1, 8)))
    h.store("NIFTY", h.parse(day_file(day=date(2026, 1, 9)), lambda d: date(2026, 1, 15)))
    h.fix_expiries("NIFTY")          # 8 Jan has no prices while a later day does: the 8th was a holiday
    assert h.expiry_on("NIFTY", DAY) == DAY


def test_clock_steps_stay_inside_the_session():
    hol = frozenset({"2026-01-26"})
    at = pd.Timestamp("2026-01-07 09:20")
    assert step_moment(at, "-30m", hol, NOW) == pd.Timestamp("2026-01-07 09:15")
    assert step_moment(at, "+2h", hol, NOW) == pd.Timestamp("2026-01-07 11:20")
    assert step_moment(pd.Timestamp("2026-01-07 15:00"), "+2h", hol, NOW) == pd.Timestamp("2026-01-07 15:29")
    assert step_moment(pd.Timestamp("2026-01-23 10:00"), "next_day", hol, NOW) == pd.Timestamp("2026-01-27 10:00")
    assert step_moment(pd.Timestamp("2026-01-27 10:00"), "prev_day", hol, NOW) == pd.Timestamp("2026-01-23 10:00")
    assert snap(pd.Timestamp("2026-01-10 12:00"), hol, NOW) == pd.Timestamp("2026-01-09 15:29")      # Saturday
    assert snap(pd.Timestamp("2027-01-01 12:00"), hol, NOW) == pd.Timestamp("2026-12-17 15:29")      # never the future
    with pytest.raises(ValueError):
        step_moment(at, "+3h", hol, NOW)


def test_chain_marks_real_and_model_prices(sim):
    c = sim.chain("NIFTY", "2026-01-07T10:16", width=5)
    assert c["spot"] == pytest.approx(26060.0) and c["expiry"] == "2026-01-13" and c["atm"] == 26050
    by = {r["strike"]: r for r in c["rows"]}
    assert by[26000.0]["CE"]["src"] == "real" and by[26300.0]["CE"]["src"] == "model"
    assert by[26300.0]["CE"]["iv"] == pytest.approx(by[26100.0]["CE"]["iv"], abs=1)   # model uses the real smile's edge
    assert c["oi_ce"] and c["pcr"] and c["max_pain"]
    later = sim.chain("NIFTY", "2026-01-07T10:16", step="+5m", width=5)
    assert later["at"] == "2026-01-07T10:21" and later["spot"] == pytest.approx(26065.0)
    far = sim.chain("NIFTY", "2026-01-07T10:16", expiry="2026-01-27", width=5)
    assert {x for r in far["rows"] for x in (r["CE"]["src"], r["PE"]["src"])} == {"model"}
    assert "nearest expiry with real prices" in far["volatility"]


def test_model_volatility_term_structure_and_skew():
    from desk.simulator import skew, term_vol
    vix = 0.15
    week = 7 / 365
    assert term_vol(vix, week) == pytest.approx(0.15) and term_vol(vix, 60 / 365) == pytest.approx(0.87 * 0.15)
    assert 0.87 * 0.15 < term_vol(vix, 14 / 365) < 0.15
    # A hot nearest expiry (event day) lifts the next week, not a two-month option.
    hot = term_vol(vix, 5 / 365, donor_vol=0.26, donor_years=1.2 / 365)
    assert 0.15 < hot < 0.2 and term_vol(vix, 56 / 365, 0.26, 1.2 / 365) == pytest.approx(0.87 * 0.15)
    # An expiry-day donor (hours away) is not used.
    assert term_vol(vix, 8 / 365, donor_vol=0.6, donor_years=0.2 / 365) == pytest.approx(term_vol(vix, 8 / 365))
    assert skew(24600, 24878, 8 / 365) > 1 > skew(25200, 24878, 8 / 365)
    assert skew(24600, 24878, 56 / 365) < skew(24600, 24878, 8 / 365)
    assert skew(25000, None, 0.1) == 1.0


def test_two_month_model_price_is_not_priced_at_the_weekly_volatility(sim):
    # The nearest weekly's real smile is ~12%: a far month gets VIX's term structure, not a copy of the weekly.
    far = sim.chain("NIFTY", "2026-01-07T10:16", expiry="2026-02-24", width=3)
    atm = next(r for r in far["rows"] if r["strike"] == far["atm"])
    assert atm["CE"]["src"] == "model" and atm["CE"]["iv"] == pytest.approx(0.87 * 12, abs=0.6)


def test_previous_close_gives_the_expiry_its_own_smile(history):
    class Closes:
        def expiries(self, u, d): return []
        def snapshot(self, *a, **k): return None
        def eod(self, u, day, expiry, strike, kind):
            from desk.options import bs_price
            from desk.simulator import _years
            years = _years(pd.Timestamp(day) + pd.Timedelta(hours=15, minutes=30), expiry)
            return {"close": bs_price(25990.0, strike, years, 0.2, kind), "volume": 10, "settle": 0}
    day_before = pd.DataFrame({"open": [25990.0] * 375, "close": [25990.0] * 375},
                              index=pd.date_range("2026-01-06 09:15", periods=375, freq="min"))
    src = lambda u, d: (day_before, "test") if d == date(2026, 1, 6) else (None, "")  # noqa: E731
    sim = Simulator(history, chain_history=Closes(), spot_source=src, now=lambda: NOW, vix=lambda d: 0.12)
    smile = sim.close_smile("NIFTY", pd.Timestamp("2026-01-07 10:16"), date(2026, 1, 20))
    assert len(smile) >= 3 and all(v == pytest.approx(0.2, abs=0.01) for v in smile.values())
    far = sim.chain("NIFTY", "2026-01-07T10:16", expiry="2026-01-20", width=3)
    assert "previous closing prices" in far["volatility"]


def test_chain_without_any_index_price_says_how_to_get_one(sim):
    with pytest.raises(ValueError, match="Log in to Kite"):
        sim.chain("NIFTY", "2026-01-05T10:00")


def legs(**more):
    base = {"id": "a", "side": "B", "lots": 2, "kind": "CE", "strike": 26000, "expiry": "2026-01-13", "entry": 85.0,
            "entry_at": "2026-01-07T09:20"}
    return [{**base, **more}]


def test_positions_pnl_exits_and_later_entries(sim):
    r = sim.analyse("NIFTY", "2026-01-07T10:16", legs(), lot_size=65)
    leg = r["legs"][0]
    assert leg["src"] == "real" and leg["open"] == 2
    assert r["pnl"] == pytest.approx((leg["ltp"] - 85.0) * 2 * 65, abs=0.05)
    # The expiry curve of a long call: loss of the premium below the strike, rising one for one above it.
    pay = {p["spot"]: p["expiry"] for p in r["payoff"]}
    assert pay[26000.0] == pytest.approx(-85.0 * 130, abs=1)
    assert r["breakevens"] == [pytest.approx(26085.0, abs=0.5)] and r["unlimited_profit"]
    closed = sim.analyse("NIFTY", "2026-01-07T10:16", legs(exits=[{"lots": 1, "price": 100.0, "at": "2026-01-07T10:00"}]), lot_size=65)
    assert closed["booked"] == pytest.approx(15.0 * 65) and closed["legs"][0]["open"] == 1
    before = sim.analyse("NIFTY", "2026-01-07T09:18", legs(), lot_size=65)
    assert before["pnl"] == 0 and not before["legs"][0]["entered"]
    moved = sim.analyse("NIFTY", "2026-01-07T10:16", legs(), lot_size=65, iv_change=5, spot_change=100,
                        target_at="2026-01-09T15:00")
    assert moved["target_at"] == "2026-01-09T15:00" and moved["projected"] > r["pnl"]
    assert [b["k"] for b in r["sigma"]] == [-2, -1, 1, 2] and r["greeks"]["total"]["delta"] > 0


def test_flat_payoff_has_no_breakevens(sim):
    # Before the entry minute nothing is open: a flat line, not a breakeven at every point of it.
    before = sim.analyse("NIFTY", "2026-01-07T09:18", legs(), lot_size=65)
    assert before["flat"] and before["breakevens"] == [] and before["pop"] is None and before["max_profit"] is None
    # A buy and a sell of the same option cancel out.
    both = legs() + [{**legs()[0], "id": "b", "side": "S"}]
    r = sim.analyse("NIFTY", "2026-01-07T10:16", both, lot_size=65)
    assert r["flat"] and r["breakevens"] == [] and r["pop"] is None and r["rr"] is None


def test_price_of_another_strike_at_the_entry_minute(sim):
    # The page moves a position one strike by asking for the new strike's price at the minute it was entered.
    r = sim.analyse("NIFTY", "2026-01-07T09:20", legs(strike=26050, exits=[]), lot_size=65)
    leg = r["legs"][0]
    assert leg["entered"] and leg["ltp"] > 0


def test_find_breakevens_edges():
    from desk.simulator import find_breakevens
    assert find_breakevens([1, 2, 3, 4], [0, 0, 0, 0]) == []
    assert find_breakevens([1, 2, 3, 4], [-2, -1, 1, 2]) == [2.5]
    # A stretch sitting at zero gives its two ends.
    assert find_breakevens([1, 2, 3, 4, 5], [-1, 0, 0, 0, 1]) == [2, 4]
    assert find_breakevens([1, 2, 3], [-1, 0, -1]) == [2]


def test_mtm_runs_from_the_first_entry(sim):
    out = sim.mtm("NIFTY", "2026-01-07T15:29", legs(), lot_size=65, points=50)
    assert out["points"][0]["at"] == "2026-01-07T09:20" and out["points"][-1]["at"] == "2026-01-07T15:29"
    assert len(out["points"]) <= 52


def test_mtm_every_chosen_minutes(sim):
    out = sim.mtm("NIFTY", "2026-01-07T10:20", legs(), lot_size=65, step=5)
    stamps = [p["at"] for p in out["points"]]
    assert out["every"] == 5 and stamps[:3] == ["2026-01-07T09:20", "2026-01-07T09:25", "2026-01-07T09:30"]
    assert stamps[-1] == "2026-01-07T10:20" and all("spot" in p for p in out["points"])


def test_rolling_straddle_follows_the_index(sim):
    out = sim.straddle("NIFTY", "2026-01-07T10:15", step=15)
    pts = out["points"]
    assert out["expiry"] == "2026-01-13" and pts[0]["at"] == "2026-01-07T09:15" and pts[-1]["at"] == "2026-01-07T10:15"
    assert pts[0]["strike"] == 26000 and pts[-1]["strike"] == 26050          # the index rose 60 points
    assert all(p["straddle"] == pytest.approx(p["ce"] + p["pe"], abs=0.02) and p["straddle"] > 0 for p in pts)


def test_positions_as_a_backtest_strategy(sim):
    at = "2026-01-07T09:20"                                          # index 26005, ATM 26000
    base = {"lots": 2, "expiry": "2026-01-13", "entry": 80.0, "entry_at": at}
    out = sim.as_strategy("NIFTY", [{**base, "id": "a", "side": "S", "kind": "CE", "strike": 26100},
                                    {**base, "id": "b", "side": "S", "kind": "PE", "strike": 25900},
                                    {**base, "id": "c", "side": "B", "kind": "CE", "strike": 26300, "lots": 4}])
    assert out["atm"] == 26000 and out["expiry_kind"] == "weekly" and out["expiry_ahead"] == 0 and out["lots"] == 2
    assert out["legs"] == [{"side": "SELL", "type": "CE", "strikes": 2, "lots": 1, "expiry": "near"},
                           {"side": "SELL", "type": "PE", "strikes": -2, "lots": 1, "expiry": "near"},
                           {"side": "BUY", "type": "CE", "strikes": 6, "lots": 2, "expiry": "near"}]
    assert out["entry_time"] == "09:20" and out["exit_time"] == "15:15"
    from desk.optstrat import own_legs
    assert len(own_legs(out["legs"])) == 3                           # the backtest accepts them as they are
    closed = sim.as_strategy("NIFTY", [{**base, "id": "a", "side": "S", "kind": "CE", "strike": 26000,
                                        "exits": [{"lots": 2, "price": 70, "at": "2026-01-07T14:45"}]}])
    assert closed["exit_time"] == "14:45"
    with pytest.raises(ValueError, match="at most 10 lots"):
        sim.as_strategy("NIFTY", [{**base, "id": "a", "side": "S", "kind": "CE", "strike": 26000, "lots": 1},
                                  {**base, "id": "b", "side": "B", "kind": "CE", "strike": 26300, "lots": 11}])
    with pytest.raises(ValueError, match="Add a position"):
        sim.as_strategy("NIFTY", [])


def test_leg_checks():
    with pytest.raises(ValueError, match="more lots closed"):
        check_legs(legs(exits=[{"lots": 3, "price": 1, "at": "2026-01-07T10:00"}]))
    with pytest.raises(ValueError, match="side must be"):
        check_legs(legs(side="X"))
    with pytest.raises(ValueError, match="expiry"):
        check_legs(legs(expiry="soon"))


def test_saved_simulations(tmp_path):
    store = SimStore(tmp_path / "s.json")
    with pytest.raises(ValueError):
        store.save({"name": "", "legs": legs()})
    item = store.save({"name": "Put ratio", "underlying": "nifty", "at": "2026-01-07T10:16", "legs": legs()})
    assert store.all()[0]["underlying"] == "NIFTY" and store.delete(item["id"]) and not store.all()


def test_api(tmp_path):
    from fastapi.testclient import TestClient

    from desk.server import create_app
    from desk.settings import Settings

    app = create_app(settings=Settings(tmp_path / "settings.json"), token="t", fetch=lambda *a, **k: None)
    app.state.sim_history.path = tmp_path / "sim.db"
    app.state.sim_history.store("NIFTY", app.state.sim_history.parse(day_file(), lambda d: EXPIRY))
    with TestClient(app, headers={"X-Desk-Token": "t"}) as client:
        chain = client.get("/api/sim/chain?underlying=NIFTY&at=2026-01-07T10:16&width=5").json()
        assert chain["spot"] == pytest.approx(26060.0)
        out = client.post("/api/sim/analyse", json={"underlying": "NIFTY", "at": "2026-01-07T10:16", "legs": legs(), "lot_size": 65}).json()
        assert out["legs"][0]["src"] == "real" and out["day_table"] is None
        asked = client.post("/api/sim/analyse", json={"underlying": "NIFTY", "at": "2026-01-07T10:16", "legs": legs(), "lot_size": 65, "day_table": True}).json()
        assert len(asked["day_table"]["rows"][0]["pnl"]) == len(asked["day_table"]["columns"])
        assert client.post("/api/sim/mtm", json={"underlying": "NIFTY", "at": "2026-01-07T11:00", "legs": legs()}).json()["points"]
        assert client.post("/api/sim/mtm", json={"underlying": "NIFTY", "at": "2026-01-07T11:00", "legs": legs(), "step": 15}).json()["every"] == 15
        assert client.get("/api/sim/straddle?underlying=NIFTY&at=2026-01-07T10:00&step=15").json()["points"]
        assert client.post("/api/sim/as-strategy", json={"underlying": "NIFTY", "legs": legs()}).json()["legs"][0]["side"] == "BUY"
        assert client.post("/api/sim/as-strategy", json={"underlying": "NIFTY", "legs": []}).status_code == 400
        saved = client.post("/api/sim/saved", json={"name": "x", "legs": legs()}).json()
        assert client.get("/api/sim/saved").json()["items"][0]["id"] == saved["id"]
        assert client.delete(f"/api/sim/saved/{saved['id']}").status_code == 200
        assert client.post("/api/sim/history/import", json={"underlyings": ["SENSEX"], "years": [2021]}).status_code == 400
        assert client.get("/api/sim/history").json()["stored"]["NIFTY"]["days"] == 1


def test_max_loss_is_fixed_for_one_expiry_and_stressed_for_a_calendar(sim):
    spread = [{**legs()[0], "id": "a", "side": "B", "strike": 26000},
              {**legs()[0], "id": "b", "side": "S", "strike": 26200, "entry": 30.0}]
    one = sim.analyse("NIFTY", "2026-01-07T10:16", spread, lot_size=65)
    assert one["iv_risk"]["fixed"] and "worst" not in one["iv_risk"]
    assert one["max_loss"] == sim.analyse("NIFTY", "2026-01-07T10:16", spread, lot_size=65, iv_change=-4)["max_loss"]
    # Sell this week's put, buy next month's puts and a call (the shape of a put calendar with a call on top): the
    # later legs still hold time value at the first expiry, so its floor sits between the strikes and moves with IV.
    # (A plain same-strike calendar loses its whole debit far from the strike whatever IV does.)
    calendar = [{**legs()[0], "id": "s", "side": "S", "kind": "PE", "strike": 26000, "entry": 120.0, "lots": 3},
                {**legs()[0], "id": "l", "side": "B", "kind": "PE", "strike": 26000, "entry": 330.0, "expiry": "2026-02-24", "lots": 4},
                {**legs()[0], "id": "c", "side": "B", "kind": "CE", "strike": 26000, "entry": 400.0, "expiry": "2026-02-24", "lots": 1}]
    r = sim.analyse("NIFTY", "2026-01-07T10:16", calendar, lot_size=65, iv_crush=4)
    risk = r["iv_risk"]
    assert not risk["fixed"] and risk["legs"] == ["2026-02-24"] and risk["crush_pts"] == 4
    # A long-vega calendar loses more when IV falls, less when it rises, and most when the long leg keeps no time value.
    assert risk["max_loss_iv_down"] < r["max_loss"] < risk["max_loss_iv_up"]
    assert risk["max_loss_no_time_value"] < risk["max_loss_iv_down"]
    assert risk["worst"] == min(r["max_loss"], risk["max_loss_iv_down"], risk["max_loss_iv_up"])
    # The worst figure's % is on the same base as Max loss %.
    assert risk["worst_pct"] == pytest.approx(r["max_loss_pct"] * risk["worst"] / r["max_loss"], abs=0.2)
    # The same as moving IV by hand: a 4-point crush matches the floor with "Change IV" at −4.
    by_hand = sim.analyse("NIFTY", "2026-01-07T10:16", calendar, lot_size=65, iv_change=-4)
    assert by_hand["max_loss"] == pytest.approx(risk["max_loss_iv_down"], abs=1)
    bigger = sim.analyse("NIFTY", "2026-01-07T10:16", calendar, lot_size=65, iv_crush=8)["iv_risk"]
    assert bigger["max_loss_iv_down"] < risk["max_loss_iv_down"]


def test_percentages_use_margin_and_max_profit_at_zero_is_marked(sim):
    # Sell 1 near put, buy 2 lower puts a month out at about the same money: a few rupees net. The % used to be of
    # that net, so P&L showed thousands of %. It is now of the Est. margin.
    ratio = [{**legs()[0], "id": "s", "side": "S", "kind": "PE", "strike": 26000, "entry": 52.0, "lots": 1},
             {**legs()[0], "id": "b", "side": "B", "kind": "PE", "strike": 25300, "entry": 26.0, "lots": 2, "expiry": "2026-02-24"}]
    r = sim.analyse("NIFTY", "2026-01-07T10:16", ratio, lot_size=65)
    assert r["invested"] == r["margin"] > 1000
    assert r["pnl_pct"] == pytest.approx(r["pnl"] / r["invested"] * 100, abs=0.01)
    assert r["max_loss_pct"] == pytest.approx(r["max_loss"] / r["invested"] * 100, abs=0.1)
    # One extra bought put: the profit grows until the index reaches zero. Real, but marked; risk:reward uses the
    # best result within ±3 standard deviations instead.
    assert r["max_profit_at"] == "zero" and r["max_profit"] > 10 * r["max_profit_likely"]
    lo, hi = r["likely_range"]
    assert lo < r["spot"] < hi and hi / r["spot"] >= 1.03
    assert r["rr"] == pytest.approx(max(r["max_profit_likely"], 0) / -r["max_loss"], abs=0.01)
    # Buy-only: the Est. margin is the premium paid (at today's price); a same-expiry spread's max profit is inside the chart, so not marked.
    bought = sim.analyse("NIFTY", "2026-01-07T10:16", legs(), lot_size=65)
    assert bought["invested"] == bought["margin"] > 0
    spread = [{**legs()[0], "id": "a", "side": "B", "strike": 26000, "lots": 1},
              {**legs()[0], "id": "b", "side": "S", "strike": 26200, "entry": 30.0, "lots": 1}]
    sp = sim.analyse("NIFTY", "2026-01-07T10:16", spread, lot_size=65)
    assert sp["max_profit_at"] is None and sp["rr"] == pytest.approx(sp["max_profit"] / -sp["max_loss"], abs=0.01)


def test_est_margin_of_a_hedged_position_has_the_exposure_of_its_sold_legs(sim):
    """A butterfly's loss is capped, but the exchange still charges 2% of the contract value of its 2 sold lots."""
    fly = [{**legs()[0], "id": i, "side": side, "strike": strike, "lots": lots}
           for i, side, strike, lots in (("a", "B", 26000, 1), ("b", "S", 26200, 2), ("c", "B", 26250, 1))]
    r = sim.analyse("NIFTY", "2026-01-07T10:16", fly, lot_size=65)
    parts = r["margin_parts"]
    assert parts["exposure"] == pytest.approx(0.02 * r["spot"] * 130, abs=1)
    assert r["margin"] == r["invested"] == pytest.approx(sum(parts.values()), abs=0.05)


def test_snapshot_picture_address_is_allowed_by_the_page_policy():
    """The page's policy allows pictures from 'self' and data: only, so a blob: address fails in every browser."""
    root = Path(__file__).resolve().parents[1] / "desk"
    allowed = re.search(r"img-src ([^;]+);", (root / "server.py").read_text(encoding="utf-8")).group(1).split()
    code = (root / "static" / "simulator.js").read_text(encoding="utf-8")
    snapshot = code[code.index("function snapshot("):]
    source = re.search(r'img\.src = "(\w+:)', snapshot[:snapshot.index("\n}\n")])
    assert source and source.group(1) in allowed


# ---------------------------------------------------------------- ready-made strategies

@pytest.fixture
def flat_sim(tmp_path):
    """Every price from the model: index at 26000 all day, VIX 12."""
    def spot(_underlying, day):
        stamps = pd.date_range(pd.Timestamp(day) + pd.Timedelta(minutes=555), periods=375, freq="min")
        return pd.DataFrame({"open": 26000.0, "close": 26000.0}, index=stamps), "test"
    return Simulator(SimHistory(tmp_path / "flat.db"), now=lambda: NOW, vix=lambda d: 0.12, spot_source=spot)


AT = "2026-01-07T10:16"


def build(sim, key, rr=1.0, **kw):
    return sim.build_strategy("NIFTY", AT, "2026-01-13", key, rr, lot_size=65, **kw)


def test_catalogue_draws_every_strategy():
    from desk.simstrategies import STRATEGIES, catalogue
    items = {x["key"]: x for x in catalogue()}
    assert len(items) == len(STRATEGIES) == 28
    assert sum(x["group"] == "neutral" for x in items.values()) == 14
    for x in items.values():
        heights = [y for _, y in x["shape"]]
        assert min(heights) < 0 < max(heights), x["key"]
        assert x["shape"][0][0] == 0 and x["shape"][-1][0] == 1
    middle = {k: min(items[k]["shape"], key=lambda p: abs(p[0] - 0.5))[1] for k in ("short_straddle", "long_straddle", "batman")}
    assert middle["short_straddle"] == max(y for _, y in items["short_straddle"]["shape"]) and middle["long_straddle"] < 0 and middle["batman"] >= 0


@pytest.mark.parametrize("rr", [0.5, 1.0, 2.0])
@pytest.mark.parametrize("key", ["short_iron_condor", "long_iron_condor", "short_iron_butterfly", "double_plateau",
                                 "bull_call_spread", "bear_call_spread"])
def test_fixed_risk_strikes_meet_the_ratio(flat_sim, key, rr):
    got = build(flat_sim, key, rr)
    r = flat_sim.analyse("NIFTY", AT, got["legs"], lot_size=65)
    assert got["met"] and not got["note"] and got["basis"] is None
    assert r["max_profit"] / -r["max_loss"] == pytest.approx(rr, rel=0.11)         # the page's own maximum profit and loss
    assert got["rr"] == r["rr"] and got["pop"] == r["pop"]


def test_iron_condor_legs_are_in_order_and_other_fits_open_exactly(flat_sim):
    got = build(flat_sim, "short_iron_condor")
    leg = {(g["side"], g["kind"]): g["strike"] for g in got["legs"]}
    assert leg["B", "PE"] < leg["S", "PE"] < 26000 < leg["S", "CE"] < leg["B", "CE"]
    assert got["others"]
    other = got["others"][0]
    again = build(flat_sim, "short_iron_condor", params=other["params"])
    assert again["params"] == other["params"] and again["rr"] == pytest.approx(other["rr"], abs=0.02)
    assert again["pop"] == pytest.approx(other["pop"], abs=1)
    wide, tight = build(flat_sim, "short_iron_condor", 0.5), build(flat_sim, "short_iron_condor", 2.0)
    assert wide["pop"] > got["pop"] > tight["pop"]


def test_open_risk_counts_the_loss_at_a_move_or_a_stoploss(flat_sim):
    moved = build(flat_sim, "short_strangle", 0.4)
    counted = flat_sim.analyse("NIFTY", AT, moved["legs"], lot_size=65, risk_basis=moved["basis"])["rr_counted"]
    assert counted["rr"] == moved["rr"] == pytest.approx(0.4, rel=0.1) and counted["low"] < 26000 < counted["high"]
    stop = build(flat_sim, "short_strangle", 1.0, basis={"kind": "stop", "amount": 8000})
    credit = sum(g["entry"] for g in stop["legs"]) * 65
    assert stop["met"] and credit == pytest.approx(8000, rel=0.1)
    # A put sold is as open-ended as a call: its loss is counted at the move, not at an index of zero.
    assert build(flat_sim, "sell_put", 0.3)["rr"] == pytest.approx(0.3, rel=0.1)


def test_sold_strikes_stay_well_inside_the_counted_move(flat_sim):
    got = build(flat_sim, "short_strangle", 5.0)          # would "fit" with strikes at the very edge of the move
    assert not got["met"] and "closest" in got["note"] and "stoploss" in got["note"]
    counted = flat_sim.analyse("NIFTY", AT, got["legs"], lot_size=65, risk_basis=got["basis"])["rr_counted"]
    assert max(g["strike"] for g in got["legs"]) < 26000 + 0.8 * (counted["high"] - 26000)


def test_straddle_says_its_ratio_cannot_be_chosen(flat_sim):
    got = build(flat_sim, "short_straddle", 3.0)
    assert {g["strike"] for g in got["legs"]} == {26000.0} and not got["met"] and "cannot be chosen" in got["note"]
    assert build(flat_sim, "short_straddle", None)["note"] == ""


def test_every_strategy_opens_on_every_index_and_far_expiry(flat_sim):
    from desk.simstrategies import STRATEGIES
    for underlying in ("NIFTY", "BANKNIFTY", "SENSEX"):
        expiries = flat_sim.expiries(underlying, pd.Timestamp(AT))
        for expiry in (expiries[0], expiries[-1]):
            for key in STRATEGIES:
                got = flat_sim.build_strategy(underlying, AT, expiry.isoformat(), key, None)
                assert got["rr"] and got["rr"] > 0, (underlying, expiry, key)


def test_strikes_are_chosen_again_with_kites_own_prices(flat_sim, monkeypatch):
    first = build(flat_sim, "short_iron_condor")
    shorts = {g["strike"] for g in first["legs"] if g["side"] == "S"}
    real = flat_sim._value_legs

    def dearer(*a, **k):
        out = real(*a, **k)
        for g in out:
            if g["strike"] in shorts and g["sign"] < 0:
                g["ltp"] += 40
        return out
    monkeypatch.setattr(flat_sim, "_value_legs", dearer)
    got = build(flat_sim, "short_iron_condor")
    assert got["met"] and got["params"] != first["params"]


def test_a_stale_price_cannot_make_a_free_profit():
    import numpy as np

    from desk.simstrategies import Table
    calls, puts = np.array([300.0, 250, 200, 260, 120]), np.array([50.0, 90, 130, 170, 210])
    table = Table(100, 50, 100, 0.02, {"CE": calls, "PE": puts}, {"CE": calls * 0 + 0.1, "PE": puts * 0 + 0.1}).clean()
    assert np.isnan(table.price["CE"][3]) and not np.isnan(table.price["CE"][4]) and not np.isnan(table.price["PE"]).any()


@pytest.mark.parametrize("bad", [{"strategy": "nope"}, {"rr": 50.0}, {"expiry": "2026-01-14"}, {"expiry": "x"},
                                 {"params": {"k": 1}}, {"params": {"k": 0, "w": 1}}, {"basis": {"kind": "stop", "amount": 0}}])
def test_strategy_refuses_bad_input(flat_sim, bad):
    ask = {"underlying": "NIFTY", "at": AT, "expiry": "2026-01-13", "strategy": "short_iron_condor", "rr": 1.0, **bad}
    with pytest.raises(ValueError):
        flat_sim.build_strategy(**ask)


def test_strategy_api(tmp_path):
    from fastapi.testclient import TestClient

    from desk.server import create_app
    from desk.settings import Settings

    app = create_app(settings=Settings(tmp_path / "settings.json"), token="t", fetch=lambda *a, **k: None)
    app.state.sim_history.path = tmp_path / "sim.db"
    app.state.sim_history.store("NIFTY", app.state.sim_history.parse(day_file(), lambda d: EXPIRY))
    ask = {"underlying": "NIFTY", "at": AT, "expiry": "2026-01-13", "strategy": "short_strangle", "rr": None, "basis": {"kind": "move", "move": 2}}
    with TestClient(app, headers={"X-Desk-Token": "t"}) as client:
        assert len(client.get("/api/sim/strategies").json()["items"]) == 28
        got = client.post("/api/sim/strategy", json=ask).json()
        assert len(got["legs"]) == 2 and got["legs"][0]["entry_at"] == AT
        out = client.post("/api/sim/analyse", json={"underlying": "NIFTY", "at": AT, "legs": got["legs"], "risk_basis": got["basis"]}).json()
        assert out["rr_counted"]["rr"] == got["rr"]
        assert client.post("/api/sim/strategy", json={**ask, "rr": 99}).status_code == 400


# ---------------------------------------------------------------- profit table (index levels x days)

def condor(**kw):
    rows = [("a", "B", 25600, "PE", 12.0), ("b", "S", 25800, "PE", 40.0), ("c", "S", 26200, "CE", 45.0), ("d", "B", 26400, "CE", 14.0)]
    return [{"id": i, "side": side, "lots": 1, "kind": kind, "strike": k, "expiry": "2026-01-13", "entry": price,
             "entry_at": "2026-01-07T09:30", "exits": [], "on": True, **kw} for i, side, k, kind, price in rows]


def test_table_columns_run_from_now_to_the_expiry():
    from desk.simulator import table_moments
    at = [x.strftime("%d %H:%M") for x in table_moments(pd.Timestamp(AT), date(2026, 1, 13), frozenset({"2026-01-09"}))]
    # 9 Jan is a holiday, 10 and 11 a weekend; the day before expiry and expiry day are also shown at the open.
    assert at == ["07 10:16", "07 15:29", "08 15:29", "12 09:15", "12 15:29", "13 09:15", "13 12:30", "13 15:30"]
    assert [x.strftime("%H:%M") for x in table_moments(pd.Timestamp("2026-01-13T13:00"), date(2026, 1, 13), frozenset())] == ["13:00", "15:30"]
    far = table_moments(pd.Timestamp(AT), date(2026, 3, 31), frozenset())
    assert len(far) == 16 and far == sorted(set(far)) and far[-1] == pd.Timestamp("2026-03-31 15:30")


def test_table_levels_hold_the_index_and_the_strikes():
    from desk.simulator import table_levels
    got = table_levels(26012.4, 300, [25600, 26400], 50)
    assert got == sorted(got, reverse=True) and 26012.4 in got and {25600.0, 26400.0} <= set(got) and len(got) <= 19
    assert table_levels(26000.0, 300, [], 50).count(26000.0) == 1
    assert len(table_levels(26000.0, 4000, [], 50)) <= 19


def test_profit_table_agrees_with_the_payoff_and_the_pnl(flat_sim):
    r = flat_sim.analyse("NIFTY", AT, condor(), lot_size=65, day_table=True)
    t = r["day_table"]
    here = next(x for x in t["rows"] if x["spot"] == r["spot"])
    assert here["pnl"][0] == pytest.approx(r["pnl"], abs=0.5)                   # now, at the index's own level
    expiry = {p["spot"]: p["expiry"] for p in r["payoff"]}
    strikes = [x for x in t["rows"] if x["spot"] in (25600, 25800, 26200, 26400)]
    assert len(strikes) == 4 and all(x["pnl"][-1] == pytest.approx(expiry[x["spot"]], abs=0.5) for x in strikes)
    day = next(j for j, c in enumerate(t["columns"]) if c["at"] == "2026-01-09T15:29")
    on = flat_sim.analyse("NIFTY", AT, condor(), lot_size=65, target_at="2026-01-09T15:29", spot_change=200)
    assert next(x for x in t["rows"] if x["spot"] == 26200)["pnl"][day] == pytest.approx(on["projected"], abs=0.5)
    # The expected move opens out from the index to the one standard deviation shown on the payoff.
    one = {b["k"]: b["level"] for b in r["sigma"]}
    assert t["columns"][0]["low"] == t["columns"][0]["high"] == r["spot"]
    assert (t["columns"][-1]["low"], t["columns"][-1]["high"]) == (pytest.approx(one[-1], abs=1), pytest.approx(one[1], abs=1))
    higher = flat_sim.analyse("NIFTY", AT, condor(), lot_size=65, day_table=True, iv_change=3)["day_table"]
    same = next(x for x in higher["rows"] if x["spot"] == r["spot"])
    assert same["pnl"][0] < here["pnl"][0] and same["pnl"][-1] == here["pnl"][-1]      # volatility hurts it, not at expiry


def test_profit_table_charges(flat_sim):
    from desk.simulator import order_fee
    legs_ = condor()
    t = flat_sim.analyse("NIFTY", AT, legs_, lot_size=65, day_table=True)["day_table"]
    way_in = sum(order_fee("CE", "BUY" if g["side"] == "B" else "SELL", 65, g["entry"], "NFO") for g in legs_)
    row = next(x for x in t["rows"] if x["spot"] == 26000)
    assert row["charges"][-1] == pytest.approx(way_in, abs=0.02)                 # all expire worthless: only the way in
    assert row["charges"][1] > way_in + 4 * 20                                   # closing sends four more orders
    itm = next(x for x in t["rows"] if x["spot"] == 25400)                       # bought 25600 PE settles 200 in the money
    assert itm["charges"][-1] == pytest.approx(way_in + 200 * 65 * 0.0015, abs=0.02)


def test_profit_table_keeps_booked_lots_and_later_expiries(flat_sim):
    out = [{"lots": 1, "price": 20.0, "at": "2026-01-07T10:00"}]
    legs_ = condor(lots=2)
    legs_[1]["exits"] = out
    r = flat_sim.analyse("NIFTY", AT, legs_, lot_size=65, day_table=True)
    here = next(x for x in r["day_table"]["rows"] if x["spot"] == r["spot"])
    assert r["booked"] == pytest.approx(20 * 65) and here["pnl"][0] == pytest.approx(r["pnl"], abs=0.5)
    calendar = [{**condor()[2], "strike": 26000, "entry": 120.0}, {**condor()[3], "strike": 26000, "entry": 250.0, "expiry": "2026-01-27"}]
    r = flat_sim.analyse("NIFTY", AT, calendar, lot_size=65, day_table=True)
    t = r["day_table"]
    assert t["columns"][-1]["at"] == "2026-01-13T15:30"                          # up to the first expiry
    expiry = {p["spot"]: p["expiry"] for p in r["payoff"]}
    assert next(x for x in t["rows"] if x["spot"] == 26000)["pnl"][-1] == pytest.approx(expiry[26000.0], abs=0.5)


def test_profit_table_only_when_asked_and_open(flat_sim):
    assert flat_sim.analyse("NIFTY", AT, condor(), lot_size=65)["day_table"] is None
    assert flat_sim.analyse("NIFTY", "2026-01-07T09:20", condor(), lot_size=65, day_table=True)["day_table"] is None   # not entered yet
    fut = [{"id": "f", "side": "B", "lots": 1, "kind": "FUT", "strike": 0, "expiry": "2026-01-27", "entry": 26050.0, "entry_at": "2026-01-07T09:30", "exits": [], "on": True}]
    r = flat_sim.analyse("NIFTY", AT, fut, lot_size=65, day_table=True)
    rows = r["day_table"]["rows"]
    assert rows[0]["pnl"][-1] > 0 > rows[-1]["pnl"][-1]
    last = flat_sim.analyse("NIFTY", "2026-01-13T15:29", condor(), lot_size=65, day_table=True)["day_table"]
    assert [c["at"] for c in last["columns"]] == ["2026-01-13T15:29", "2026-01-13T15:30"]
