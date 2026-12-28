"""Saved option strategy setups, and the backtest endpoint with the builder's new settings, 1-minute prices and export."""

import io

import pytest

from desk.setups import MAX_SETUPS, SetupStore

from .test_desk_exits import straddle_bars

pytestmark = pytest.mark.unit

SETUP = {"structure": "iron_condor", "underlying": "NIFTY", "schedule": "intraday", "own_legs": False,
         "legs": [{"side": "SELL", "type": "CE", "strikes": 2}]}


def test_setups_are_saved_replaced_and_deleted(tmp_path):
    store = SetupStore(tmp_path / "setups.json")
    first = store.save({"name": " Condor ", "setup": SETUP})
    again = store.save({"id": first["id"], "name": "Condor 2", "setup": {**SETUP, "lots": 2}})
    assert again["id"] == first["id"] and [r["name"] for r in store.all()] == ["Condor 2"]
    other = store.save({"id": "made-up", "name": "Other", "setup": SETUP})
    assert other["id"] != "made-up" and [r["name"] for r in SetupStore(store.path).all()] == ["Other", "Condor 2"]
    assert store.delete(first["id"]) and not store.delete(first["id"])


@pytest.mark.parametrize("item, fragment", [
    ({"name": "", "setup": SETUP}, "name"), ({"name": "x", "setup": None}, "not readable"),
    ({"name": "x", "setup": {**SETUP, "structure": "nope"}}, "no option strategy"), ({"name": "x", "setup": {**SETUP, "legs": []}}, "at least one leg"),
    ({"name": "x", "setup": {**SETUP, "underlying": ""}}, "no index"), ({"name": "x", "setup": {**SETUP, "note": "a" * 70000}}, "too big")])
def test_bad_setups_are_refused(tmp_path, item, fragment):
    with pytest.raises(ValueError, match=fragment):
        SetupStore(tmp_path / "s.json").save(item)


def test_a_damaged_file_and_a_full_list(tmp_path):
    store = SetupStore(tmp_path / "s.json")
    store.path.write_text('{"half": ', encoding="utf-8")
    assert store.all() == []
    store._write([{"id": str(n), "name": "x", "setup": SETUP} for n in range(MAX_SETUPS)])
    with pytest.raises(ValueError, match="At most"):
        store.save({"name": "one more", "setup": SETUP})
    assert store.save({"id": "5", "name": "still fine", "setup": SETUP})["id"] == "5"


@pytest.fixture
def client(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("mcp")
    from fastapi.testclient import TestClient

    from desk.server import create_app
    from desk.settings import Settings

    def fetch(symbol, interval="1d"):
        if symbol == "^INDIAVIX":
            return straddle_bars().resample("1D").last().dropna().assign(Open=15.0, High=15.0, Low=15.0, Close=15.0)
        return straddle_bars()

    monkeypatch.setenv("TRADESETU_HOME", str(tmp_path))
    app = create_app(settings=Settings(tmp_path / "settings.json"), token="t", fetch=fetch)
    with TestClient(app, headers={"X-Desk-Token": "t"}) as c:
        yield c
    app.state.kite.disconnect()


def test_api_keeps_setups(client):
    made = client.post("/api/option-setups", json={"name": "Condor", "setup": SETUP}).json()
    assert client.get("/api/option-setups").json()["items"] == [made]
    assert client.delete(f"/api/option-setups/{made['id']}").json() == {"deleted": made["id"]}
    assert client.delete(f"/api/option-setups/{made['id']}").status_code == 404
    assert client.post("/api/option-setups", json={"name": "Bad", "setup": {}}).status_code == 400


def test_api_backtest_takes_the_builders_settings_and_exports_them(client):
    from openpyxl import load_workbook

    days = straddle_bars().index
    body = {"structure": "short_straddle", "underlying": "NIFTY", "mode": "intraday", "interval": "5m", "capital": 1_000_000,
            "start": str(days[0].date()), "end": str(days[-1].date()), "stop_rs": 5000, "premiums": "model",
            "play": {"others_cost": "all", "after_stop": {"times": 1, "mode": "same", "wait": 5}},
            "leg_exits": {"unit": "pct", "stop_loss": 20}}
    r = client.post("/api/backtest/structure", json=body)
    assert r.status_code == 200, r.json()
    r = r.json()
    assert r["params"]["play"] == {"others_cost": "all", "after_stop": {"times": 1, "mode": "same", "wait": 5}}
    trade = r["trades"][0]
    assert {"charges", "brokerage", "slippage", "dte", "vix", "legs"} <= trade.keys() and trade["charges"] >= trade["brokerage"] > 0
    gross = sum((g["exit"] - g["entry"]) * (1 if g["side"] == "BUY" else -1) * g["quantity"] for g in trade["legs"])
    assert gross - trade["charges"] == pytest.approx(trade["pnl"], abs=2)          # the legs add up to the trade
    book = load_workbook(io.BytesIO(client.post("/api/backtest/export.xlsx", json={"result": r}).content))
    head = [c.value for c in book["Trades"][4]]
    assert {"Slippage", "Brokerage", "Taxes and charges", "India VIX at entry", "Legs"} <= set(head)
    settings = {row[0].value: row[1].value for row in book["Settings"].iter_rows()}
    assert "entry price when a leg closes" in settings["Legs together"]
    bad = client.post("/api/backtest/structure", json={**body, "mode": "positional"})
    assert bad.status_code == 400 and "intraday strategies" in bad.json()["error"]


def test_the_page_loads_the_builder_before_the_app(client):
    page = client.get("/").text
    assert page.index("/static/strategy.js") < page.index("/static/strategy-result.js") < page.index("/static/app.js")
    worker = client.get("/sw.js").text
    assert all(f"/static/{name}" in worker for name in ("strategy.js", "strategy-result.js", "algo-pnl.js", "strategy.css"))
