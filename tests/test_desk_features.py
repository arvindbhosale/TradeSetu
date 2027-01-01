"""Settings → Features: an On/Off switch for each part of the desk."""

import threading
import time

import pytest
from fastapi.testclient import TestClient

from desk.broker import OrderRejected
from desk.features import FEATURES, NAMES, Features
from desk.server import create_app
from desk.settings import Settings

HEADERS = {"X-Desk-Token": "t"}


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setenv("BHARAT_DESK_HOME", str(tmp_path))
    app = create_app(settings=Settings(tmp_path / "settings.json"), token="t", fetch=lambda *a, **k: None)
    return app, TestClient(app, headers=HEADERS)


def put(client, when_closed=False, **changes):
    return client.put("/api/features", json={"changes": changes, "when_closed": when_closed})


def state(client, feature):
    return next(f["state"] for f in client.get("/api/features").json()["features"] if f["id"] == feature)


class Engine:
    """A background thread like the desk's own."""

    def __init__(self):
        self._thread, self._stop, self._listener, self.turns = None, threading.Event(), None, 0

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop.wait(0.005):
            self.turns += 1

    def stop(self):
        self._stop.set()


def test_every_feature_is_on_until_switched_off(desk):
    _, client = desk
    view = client.get("/api/features").json()
    assert len(view["features"]) == len(FEATURES) and {f["state"] for f in view["features"]} == {"on"}
    assert client.get("/api/state").json()["features"] == {"total": len(FEATURES), "off": [], "closing": []}


def test_all_off_and_on_again_is_kept_across_a_restart(desk, tmp_path):
    app, client = desk
    out = put(client, **dict.fromkeys(NAMES, False))
    assert out.status_code == 200 and out.json()["blocked"] == []
    assert set(client.get("/api/state").json()["features"]["off"]) == set(NAMES)
    settings = client.get("/api/state").json()["settings"]
    assert not settings["charts_enabled"] and not settings["crypto_enabled"] and not settings["currency_enabled"]
    again = Features(Settings(tmp_path / "settings.json"))
    assert set(again.summary()["off"]) == set(NAMES)
    put(client, **dict.fromkeys(NAMES, True))
    assert client.get("/api/state").json()["features"]["off"] == []


def test_bad_requests_are_refused(desk):
    _, client = desk
    assert put(client, nonsense=False).status_code == 400
    assert put(client, scalper="off").status_code == 400
    assert client.put("/api/features", json={}).status_code == 400
    assert client.put("/api/settings", json={"features_off": ["scalper"]}).status_code == 400


def test_threads_stop_when_off_and_start_when_on(tmp_path):
    features, engine, shared = Features(Settings(tmp_path / "s.json")), Engine(), Engine()
    features.engine("scalper", engine, "trading")
    features.engine(("board", "tools"), shared, "data")
    features.change({"scalper": False})
    features.begin("data")
    features.begin("trading")
    assert engine._thread is None                       # Off at start: never started
    features.change({"scalper": True})
    assert engine._thread.is_alive()
    features.change({"scalper": False})
    engine._thread.join(2)
    turns = engine.turns
    time.sleep(0.03)
    assert engine.turns == turns and not engine._thread.is_alive()
    features.change({"scalper": True})
    assert engine._thread.is_alive()
    features.change({"board": False})
    assert shared._thread.is_alive() and not shared._stop.is_set()     # Deals and rotation still reads the same prices
    features.change({"tools": False})
    assert shared._stop.is_set()
    engine.stop()


def test_a_restored_desk_on_hold_starts_nothing_that_trades(tmp_path):
    features, engine = Features(Settings(tmp_path / "s.json")), Engine()
    features.engine("scalper", engine, "trading")
    features.begin("data")
    features.change({"scalper": False})
    features.change({"scalper": True})
    features.tick()
    assert engine._thread is None


def test_the_clock_skips_what_is_off_and_keeps_the_safety_checks(desk, monkeypatch):
    app, client = desk
    ran = []
    off_when = {"scanner": "scanner", "fno_algos": "foalgo", "delta_algos": "crypto", "order_flow": "oflow", "index_flow": "iflow",
                "supervisor": "sup", "telegram_control": "tg", "order_wins": "wins", "structure_watch": "struct"}
    names = {id(getattr(app.state, k)): k for k in off_when}
    for tick in app.state.algos.extra_ticks:            # the jobs as registered, each feature's wrapped
        owner = getattr(getattr(tick, "__wrapped__", None), "__self__", None)
        if id(owner) in names:
            ran.append(names[id(owner)])
    assert set(ran) == set(off_when)
    calls = []
    job = app.state.features.job("scanner", lambda: calls.append(1))
    job()
    put(client, scanner=False)
    job()
    assert calls == [1]
    put(client, **dict.fromkeys(NAMES, False))
    always = []
    monkeypatch.setattr(app.state.desk, "check_loss_limit", lambda: always.append("loss limit"))
    app.state.algos.tick()
    assert always == ["loss limit"]
    plain = {getattr(t, "__qualname__", "") for t in app.state.algos.extra_ticks if not hasattr(t, "__wrapped__")}
    assert {"ChartOrders.tick", "OpenPeaks.tick", "Desk.close_paper_mcx"} <= plain


def test_requests_of_an_off_feature_are_refused(desk):
    _, client = desk
    put(client, **dict.fromkeys(NAMES, False))
    for method, path in [("POST", "/api/fno-algos"), ("POST", "/api/algos"), ("GET", "/api/scalper"), ("POST", "/api/scalper/order"),
                         ("GET", "/api/sim/strategies"), ("GET", "/api/tools/oimap"), ("GET", "/api/tools/deals"),
                         ("POST", "/api/backtest/strategy"), ("POST", "/api/analyze"), ("POST", "/api/price-alerts"),
                         ("POST", "/api/automation/keys"), ("POST", "/hook/x"), ("POST", "/api/delta-algos"),
                         ("PUT", "/api/overnight-buy"), ("PUT", "/api/scanner"), ("GET", "/api/tools/indexflow")]:
        got = client.request(method, path, json={} if method != "GET" else None)
        assert got.status_code == 409 and "switched off in Settings" in got.json()["error"], (method, path, got.text)
    for path in ("/api/pnl", "/api/strategies", "/api/algos", "/api/fno-algos", "/api/chart-orders", "/api/scalper/underlyings"):
        assert client.get(path).status_code != 409, path


def test_an_algo_holding_a_position_is_closed_down_not_cut_off(desk, monkeypatch):
    app, client = desk
    algos = app.state.algos
    held = algos.create({"name": "Holds", "symbol": "RELIANCE", "strategy": "sma_cross", "budget": 50000, "mode": "paper"})
    flat = algos.create({"name": "Waits", "symbol": "TCS", "strategy": "sma_cross", "budget": 50000, "mode": "paper"})
    for a in (held, flat):
        algos.set_enabled(a["id"], True)
    algos.get(held["id"])["position"] = 5
    algos.get(flat["id"])["queued"] = {"side": "BUY", "reason": "signal"}

    out = put(client, stalgo=False).json()               # refused, and nothing changed
    assert out["blocked"][0]["id"] == "stalgo" and out["blocked"][0]["holds"] is True
    assert {(u["name"], u["holds"]) for u in out["blocked"][0]["uses"]} == {("Holds", True), ("Waits", False)}
    assert state(client, "stalgo") == "on" and algos.get(flat["id"])["enabled"]

    put(client, when_closed=True, stalgo=False)
    assert state(client, "stalgo") == "closing"
    assert algos.get(held["id"])["enabled"] and not algos.get(flat["id"])["enabled"] and algos.get(flat["id"])["queued"] is None
    assert algos._held(algos.get(held["id"])) and client.post(f"/api/algos/{flat['id']}/start", json={}).status_code == 400
    app.state.features.tick()
    assert state(client, "stalgo") == "closing"          # still holding
    algos.get(held["id"])["position"] = 0
    told = []
    monkeypatch.setattr(app.state.desk.notifier, "notify", lambda *a, **k: told.append(a[0]))
    app.state.features.tick()
    assert state(client, "stalgo") == "off" and told == ["Stock algos is now Off"] and algos.due() == []
    put(client, stalgo=True)
    assert not algos.get(held["id"])["enabled"] and not algos.get(flat["id"])["enabled"]     # the user starts them


def test_closing_down_can_be_called_off(desk):
    app, client = desk
    app.state.scalper.state["positions"].append({"id": "p1", "tradingsymbol": "NIFTY CE", "mode": "paper", "kind": "ce", "lots": 1,
                                                 "key": "NFO:X", "spot_key": "NSE:NIFTY 50", "state": "open"})
    put(client, when_closed=True, scalper=False)
    assert state(client, "scalper") == "closing"
    with pytest.raises(OrderRejected, match="closing down"):
        raise OrderRejected(app.state.scalper._entry_blocks("paper", "ce", 1))
    put(client, scalper=True)
    assert state(client, "scalper") == "on" and app.state.features.refusal("scalper") is None


def test_scalper_triggers_are_cancelled(desk):
    app, client = desk
    app.state.scalper.state["triggers"].append({"id": "t1", "state": "waiting", "mode": "paper", "action": "buy", "direction": "above",
                                                "level": 26000.0, "spot_key": "NSE:NIFTY 50", "underlying": "NIFTY", "note": ""})
    blocked = put(client, scalper=False).json()["blocked"]
    assert blocked[0]["holds"] is False and "cancelled" in blocked[0]["uses"][0]["note"]
    put(client, when_closed=True, scalper=False)
    assert state(client, "scalper") == "off" and app.state.scalper.state["triggers"][0]["state"] == "cancelled"


def test_fno_overnight_crypto_and_scanner_say_what_they_hold(desk, monkeypatch):
    app, client = desk
    monkeypatch.setattr(app.state.fno_algos, "list", lambda: [{"id": "a", "name": "Condor", "enabled": True, "mode": "live",
                                                               "book": {"legs": []}}])
    monkeypatch.setattr(app.state.delta_algos, "list", lambda: [{"id": "b", "name": "BTC", "enabled": False, "mode": "paper", "position": 2}])
    app.state.overnight_buy.state["settings"]["enabled"] = True
    app.state.scanner._state["live"] = True
    app.state.scanner._state["trades"]["k"] = {"key": "k", "symbol": "TCS", "state": "buy_active", "mode": "paper", "buy_gtt": None,
                                               "exit_gtt": None, "placed": "", "note": ""}
    blocked = {b["id"]: b for b in put(client, foalgo=False, crypto=False, overnight=False, scanner=False).json()["blocked"]}
    assert blocked["foalgo"]["holds"] and "real money" in blocked["foalgo"]["uses"][0]["note"]
    assert not blocked["crypto"]["holds"] and not blocked["overnight"]["holds"] and not blocked["scanner"]["holds"]
    put(client, when_closed=True, foalgo=False, overnight=False, scanner=False)
    assert [state(client, f) for f in ("foalgo", "overnight", "scanner")] == ["closing", "off", "off"]
    assert app.state.overnight_buy.state["settings"]["enabled"] is False
    assert app.state.scanner._state["trades"]["k"]["state"] == "cancelled"


def test_practice_accounts(desk):
    app, client = desk
    book = app.state.cpaper
    book._state["positions"]["BTCUSDT"] = {"quantity": 1.0, "avg": 10.0}
    assert book.waiting_items()["plain"] == ["BTCUSDT"]
    book._state["brackets"].append({"id": "1", "symbol": "BTCUSDT"})
    blocked = put(client, crypto=False).json()["blocked"]
    assert blocked[0]["holds"] is True
    put(client, when_closed=True, crypto=False)
    assert state(client, "crypto") == "closing" and client.get("/api/state").json()["settings"]["crypto_enabled"] is True
    book._state["brackets"].clear()
    app.state.features.tick()
    assert state(client, "crypto") == "off"


def test_recorders_let_go_of_the_stream(desk):
    app, client = desk

    class Listener:
        closed = False

        def close(self):
            self.closed = True

    app.state.features._begun.add("trading")
    for name, feature in (("order_flow", "oflow"), ("index_flow", "iflow")):
        listener = Listener()
        getattr(app.state, name)._listener = listener
        put(client, **{feature: False})
        assert listener.closed and getattr(app.state, name)._listener is None
