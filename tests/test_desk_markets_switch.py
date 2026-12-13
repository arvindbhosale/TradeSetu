"""Settings → Markets you trade: crypto and currency On/Off."""

from fastapi.testclient import TestClient

from desk.server import create_app
from desk.settings import Settings

HEADERS = {"X-Desk-Token": "t"}


def _client(tmp_path, monkeypatch):
    monkeypatch.setenv("BHARAT_DESK_HOME", str(tmp_path))
    app = create_app(settings=Settings(tmp_path / "settings.json"), token="t", fetch=lambda *a, **k: None)
    return app, TestClient(app)


def test_both_markets_start_on_and_switch_off(tmp_path, monkeypatch):
    app, client = _client(tmp_path, monkeypatch)
    s = client.get("/api/state", headers=HEADERS).json()["settings"]
    assert s["crypto_enabled"] is True and s["currency_enabled"] is True
    out = client.put("/api/settings", json={"crypto_enabled": False, "currency_enabled": False}, headers=HEADERS)
    assert out.status_code == 200, out.text
    s = client.get("/api/state", headers=HEADERS).json()["settings"]
    assert s["crypto_enabled"] is False and s["currency_enabled"] is False
    for venue, word in (("crypto", "Crypto"), ("delta", "Crypto"), ("forex", "Currencies")):
        got = client.get(f"/api/md/candles?venue={venue}&symbol=X&tf=1h", headers=HEADERS)
        assert got.status_code == 400 and word in got.json()["error"], got.text
    bad = client.put("/api/settings", json={"crypto_enabled": "no"}, headers=HEADERS)
    assert bad.status_code == 400


def test_crypto_stays_on_while_a_crypto_algo_runs_or_holds(tmp_path, monkeypatch):
    app, client = _client(tmp_path, monkeypatch)
    algos = [{"name": "BTC flip", "enabled": True, "position": 0}, {"name": "ETH", "enabled": False, "position": 2}]
    monkeypatch.setattr(app.state.delta_algos, "list", lambda: algos)
    out = client.put("/api/settings", json={"crypto_enabled": False}, headers=HEADERS)
    assert out.status_code == 400 and "BTC flip, ETH" in out.json()["error"], out.text
    assert client.get("/api/state", headers=HEADERS).json()["settings"]["crypto_enabled"] is True
    algos[:] = [{"name": "BTC flip", "enabled": False, "position": 0}]
    assert client.put("/api/settings", json={"crypto_enabled": False}, headers=HEADERS).status_code == 200
    # Currency is not tied to crypto algos.
    algos[:] = [{"name": "BTC flip", "enabled": True, "position": 1}]
    assert client.put("/api/settings", json={"currency_enabled": False}, headers=HEADERS).status_code == 200
