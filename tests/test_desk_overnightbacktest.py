"""Backtest of overnight option buying (desk/overnightbacktest.py): the live strategy run over stored minutes."""

from __future__ import annotations

import time
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from desk import overnightbacktest as ob
from desk.simulator import SLOTS, SimHistory

WED, THU, FRI = date(2026, 1, 7), date(2026, 1, 8), date(2026, 1, 9)
EXPIRY = date(2026, 1, 13)                                   # Tuesday
TODAY = date(2026, 12, 26)
VIX = [(date(2025, 12, 1) + timedelta(days=n), 12.0) for n in range(60) if (date(2025, 12, 1) + timedelta(days=n)).weekday() < 5]


def line(*points):
    """A price at every minute from 09:15, joining (slot, price) points."""
    slots, prices = zip(*points, strict=True)
    return np.interp(range(SLOTS), slots, prices)


def store(path, days, expiry=EXPIRY, spot=26000.0):
    """``days``: {day: {(strike, kind): prices}} kept as the simulator's download is."""
    history = SimHistory(path)
    empty = np.zeros(SLOTS)
    history.store("NIFTY", {day: {"expiry": expiry, "spot": np.full(SLOTS, spot * 100), "opt": {
        (strike, 0 if kind == "CE" else 1): ((prices * 100).round(), empty, empty) for (strike, kind), prices in book.items()}}
        for day, book in days.items()})
    return history


def run(history, setup=None, start=WED, end=WED, **kw):
    return ob.run({"sides": "CE", "skip_vix_rise": False, **(setup or {})}, history, None, start=start, end=end, today=TODAY,
                  vix_closes=VIX, lot_size=65, slippage_pct=0, **kw)


CE = (26200, "CE")
FLAT = line((0, 60), (SLOTS - 1, 60))


def test_buys_on_the_rise_and_sells_the_next_morning(tmp_path):
    history = store(tmp_path / "h.db", {WED: {CE: line((0, 60), (5, 60), (65, 120), (375, 120))},
                                        THU: {CE: line((0, 130), (10, 140), (375, 10))}})
    result = run(history, end=THU, setup={"weekdays": [2]})
    (t,) = result["trades"]
    # 60 at 09:20, so 90 buys: the price gains 1 a minute from 09:20.
    assert (t["price_at_mark"], t["trigger"], t["fill"], t["bought_at"]) == (60.0, 90.0, 90.0, "2026-01-07 09:50:00")
    assert (t["sold_at"], t["exit_price"], t["reason"], t["stored"]) == ("2026-01-08 09:25:00", 140.0, "09:25 next-day exit", True)
    assert t["gross"] == 50 * 65 and result["summary"]["net"] == t["net"] < t["gross"]
    assert result["counts"] == {"days": 2, "skipped_weekday": 1}
    assert ob.csv_rows(result)[0]["prices"] == "stored"


def test_stoploss_target_holding_days_and_slippage(tmp_path):
    rise = line((0, 60), (5, 60), (35, 90), (100, 90), (150, 40), (375, 40))
    history = store(tmp_path / "h.db", {WED: {CE: rise}, THU: {CE: line((0, 100), (375, 100))},
                                        FRI: {CE: line((0, 100), (30, 100), (90, 190), (375, 190))}})
    (t,) = run(history)["trades"]
    assert t["why"] == "Stoploss, same day" and t["exit_price"] <= 45
    held = {"rules": {"stop_pct": 90, "hold_days": 2, "exit_at": "15:00", "target_by": "pct", "target_pct": 100}}
    result = ob.run({"sides": "CE", "skip_vix_rise": False, **held}, history, None, start=WED, end=FRI, today=TODAY,
                    vix_closes=VIX, lot_size=65, slippage_pct=1)
    t = result["trades"][0]
    assert t["fill"] == round(90 * 1.01, 2) and t["why"] == "Target" and t["day"] == "2026-01-07"
    assert t["sold_at"].startswith("2026-01-09") and t["exit_price"] >= t["target"]


def test_never_reads_a_price_from_later_in_the_day(tmp_path):
    base = {WED: {CE: line((0, 60), (5, 60), (65, 120), (375, 120))}, THU: {CE: FLAT}}
    late = {WED: {CE: np.where(np.arange(SLOTS) > 40, 5.0, base[WED][CE])}, THU: base[THU]}
    a = run(store(tmp_path / "a.db", base), end=THU, setup={"weekdays": [2]})["trades"][0]
    b = run(store(tmp_path / "b.db", late), end=THU, setup={"weekdays": [2]})["trades"][0]
    assert (a["bought_at"], a["fill"], a["trigger"]) == (b["bought_at"], b["fill"], b["trigger"])


def test_an_exchange_holiday_is_not_a_trading_day(tmp_path):
    history = store(tmp_path / "h.db", {WED: {CE: line((0, 60), (5, 60), (65, 120), (375, 120))},
                                        FRI: {CE: line((0, 130), (375, 130))}})
    closes = [(d, c) for d, c in VIX if d != THU]
    result = ob.run({"sides": "CE", "weekdays": [2]}, history, None, start=WED, end=FRI, today=TODAY, vix_closes=closes, lot_size=65)
    assert result["trades"][0]["reason"] == "09:25 next-day exit" and result["trades"][0]["sold_at"] == "2026-01-09 09:25:00"


def test_a_day_without_prices_drops_the_trade_only_when_the_exchange_was_open(tmp_path):
    history = store(tmp_path / "h.db", {WED: {CE: line((0, 60), (5, 60), (65, 120), (375, 120))},
                                        FRI: {CE: line((0, 130), (375, 130))}})
    setup = {"sides": "CE", "weekdays": [2], "skip_vix_rise": False}
    known = ob.run(setup, history, None, start=WED, end=FRI, today=TODAY, vix_closes=VIX, lot_size=65)
    assert not known["trades"] and known["dropped"] == 1 and "left out" in " ".join(known["notes"])
    unknown = ob.run(setup, history, None, start=WED, end=FRI, today=TODAY, vix_closes=[v for v in VIX if v[0] < WED], lot_size=65)
    (t,) = unknown["trades"]
    assert (t["sold_at"], t["reason"]) == ("2026-01-09 09:25:00", "09:25 next-day exit")


def test_a_sale_outside_the_stored_strikes_is_estimated_and_said(tmp_path):
    history = store(tmp_path / "h.db", {WED: {CE: line((0, 60), (5, 60), (65, 120), (375, 120))},
                                        THU: {(27000, "CE"): FLAT, (27000, "PE"): FLAT}})
    history.store("NIFTY", {THU: {"expiry": EXPIRY, "spot": np.full(SLOTS, 2_700_000), "opt": {
        (27000, 0): (FLAT * 100, FLAT * 0, FLAT * 0), (27000, 1): (FLAT * 100, FLAT * 0, FLAT * 0)}}})
    result = run(history, end=THU, setup={"weekdays": [2]})
    (t,) = result["trades"]
    assert not t["stored"] and 790 < t["exit_price"] < 850            # 800 in the money
    assert result["estimated"]["trades"] == 1 and result["stored"]["trades"] == 0 and "estimated price" in result["notes"][1]


def test_stored_only_does_not_buy_on_an_estimate(tmp_path):
    # Expiry day: the next week's option is not in the download.
    history = store(tmp_path / "h.db", {EXPIRY: {CE: FLAT, (26000, "CE"): FLAT, (26000, "PE"): FLAT}})
    result = run(history, start=EXPIRY, end=EXPIRY)
    assert not result["trades"] and result["counts"]["no_stored_option"] == 1
    everything = run(history, start=EXPIRY, end=EXPIRY, stored_only=False, setup={"rules": {"entry_by": "at_once", "low": 1, "high": 500}})
    assert everything["still_open"] == 1


def test_all_days_run_on_index_candles_alone(tmp_path):
    def levels(day):
        stamps = pd.date_range(f"{day} 09:15", periods=375, freq="1min")
        prices = np.linspace(26000, 26200, 375) if day == WED else np.full(375, 26300.0)
        return pd.DataFrame({"Open": prices, "Close": prices}, index=stamps), "Kite"
    history = SimHistory(tmp_path / "none.db")
    result = run(history, end=THU, stored_only=False, levels=levels, setup={"weekdays": [2]})
    (t,) = result["trades"]
    assert not t["stored"] and t["net"] > 0 and "estimated" in " ".join(result["notes"])
    with pytest.raises(ValueError, match="No stored option prices"):
        run(history, levels=levels)
    with pytest.raises(ValueError, match="No minute prices"):
        run(history, stored_only=False)
    with pytest.raises(ValueError, match="Slippage"):
        ob.run({}, history, None, start=WED, end=THU, today=TODAY, lot_size=65, slippage_pct=9)


def test_summary():
    s = ob._summary([{"net": n, "charges": 1} for n in (100, -50, -70, 200, -10, 5)])
    assert (s["net"], s["drawdown"], s["losing_streak"], s["win_rate"], s["without_best_5"]) == (175, 120, 2, 50.0, -70)
    assert ob._summary([])["win_rate"] is None


def test_api(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("mcp")
    from fastapi.testclient import TestClient

    from desk.server import create_app
    from desk.settings import Settings

    monkeypatch.setenv("BHARAT_DESK_HOME", str(tmp_path))

    def fetch(symbol, *_, **__):
        dates = pd.DatetimeIndex([d for d, _ in VIX])
        return pd.DataFrame(dict.fromkeys(("Open", "High", "Low", "Close"), 12.0) | {"Volume": 0}, index=dates)
    app = create_app(settings=Settings(tmp_path / "settings.json"), token="t", fetch=fetch)
    book = store(app.state.sim_history.path, {WED: {CE: line((0, 60), (5, 60), (65, 120), (375, 120))}, THU: {CE: FLAT}})
    assert book.has_day("NIFTY", WED)
    with TestClient(app, headers={"X-Desk-Token": "t"}) as client:
        assert client.get("/api/overnight-buy").json()["history"]["NIFTY"]["days"] == 2
        body = {"start": "2026-01-07", "end": "2026-01-08", "setup": {"sides": "CE", "weekdays": [2], "mode": "live", "enabled": True}}
        job = client.post("/api/overnight-buy/backtest", json=body).json()["job"]
        for _ in range(100):
            view = client.get(f"/api/jobs/{job['id']}").json()
            if view["status"] in ("done", "error"):
                break
            time.sleep(0.05)
        assert view["status"] == "done", view["error"]
        assert view["result"]["summary"]["trades"] == 1
        csv = client.get(f"/api/overnight-buy/backtest/{job['id']}.csv")
        assert csv.status_code == 200 and "26200 CE" in csv.text
        # The saved setup and the running strategy are untouched.
        saved = client.get("/api/overnight-buy").json()
        assert saved["original_setup"] and not saved["settings"]["enabled"] and not saved["closed"]
        for bad in ({}, {"setup": {"sides": "X"}}, {"start": "2026-02-01"}, {"end": "2036-01-01"}):
            assert client.post("/api/overnight-buy/backtest", json={**body, **bad} if bad else {}).status_code == 400
