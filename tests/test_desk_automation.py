"""Orders from outside the desk: API keys, webhooks, approval, the Python script host and its client."""

import copy
import socket
import sys
import threading
import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("mcp")

import tradingagents.dataflows.config as config_module
from desk import market
from desk.automation import Automation, AutomationError, order_from, split_symbol
from desk.scripthost import ScriptError, ScriptHost, check_schedule
from desk.server import create_app
from desk.settings import Settings

from .test_desk import OPEN, bars, make_desk
from .test_desk_telegram_control import Bot

pytestmark = pytest.mark.unit
FAKE = {"command": sys.executable, "args": ["-m", "desk.dev.fake_kite_mcp"]}


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADESETU_HOME", str(tmp_path / "desk"))
    monkeypatch.setattr(market, "session_status", lambda *a: OPEN)
    saved = copy.deepcopy(config_module._config)
    config_module.set_config({"default_exchange": "NSE"})
    yield
    config_module._config = saved


def make_app(tmp_path):
    settings = Settings(tmp_path / "settings.json")
    settings.update({"mcp": {"mcpServers": {"kite": FAKE}}, "enforce_trade_window": False})
    return create_app(settings=settings, token="t0ken", fetch=lambda symbol, interval="1d": bars(seed=7))


@pytest.fixture
def client(tmp_path):
    from fastapi.testclient import TestClient

    app = make_app(tmp_path)
    with TestClient(app, headers={"X-Desk-Token": "t0ken"}) as test_client:
        test_client.app_ref = app
        yield test_client
    app.state.script_host.stop_all()
    app.state.kite.disconnect()


def key(client, live=False, name="Amibroker"):
    return client.post("/api/automation/keys", json={"name": name, "live": live}).json()["key"]


# -- pieces ------------------------------------------------------------------------------------------------------

def test_symbols_and_actions_become_desk_orders():
    assert split_symbol("NSE:RELIANCE") == ("NSE", "RELIANCE")
    assert split_symbol("tcs", "BSE") == ("BSE", "TCS")
    assert split_symbol("RELIANCE.NS") == ("NSE", "RELIANCE")
    for bad in ("NIFTY1!", "", "NYSE:IBM", "REL;DROP"):
        with pytest.raises(AutomationError):
            split_symbol(bad)
    short = order_from("short", "NSE", "SBIN", 5, "CNC")
    assert (short["side"], short["intent"], short["product"]) == ("SELL", "open", "MIS")
    assert order_from("COVER", "NSE", "SBIN", 5)["side"] == "BUY"
    assert order_from("BUY", "NFO", "NIFTY26DEC24500CE", 75)["product"] == "NRML"
    with pytest.raises(AutomationError, match="writing options"):
        order_from("SHORT", "NFO", "NIFTY26DEC24500CE", 75)
    with pytest.raises(AutomationError, match="action"):
        order_from("HOLD", "NSE", "SBIN", 1)


def test_keys_are_shown_once_kept_hashed_and_revocable(tmp_path):
    automation = Automation(make_desk(tmp_path), tmp_path)
    made = automation.create_key("Excel", live=False)
    assert made["key"].startswith("tsk_") and made["hint"] == made["key"][-4:]
    stored = (tmp_path / "automation.json").read_text()
    assert made["key"] not in stored                                 # only its SHA-256 is written
    assert automation.caller(made["key"])["source"] == "api:Excel"
    assert automation.caller(made["key"] + "x") is None and automation.caller("") is None
    assert Automation(make_desk(tmp_path), tmp_path).caller(made["key"])["live"] is False   # survives a restart
    automation.revoke_key(made["id"])
    assert automation.caller(made["key"]) is None


# -- the API ------------------------------------------------------------------------------------------------------

def test_the_api_needs_a_key_and_orders_from_outside_switched_on(client):
    assert client.get("/api/v1/ping", headers={"X-Desk-Token": ""}).status_code == 401
    assert client.get("/api/v1/ping", headers={"X-API-Key": "tsk_nope"}).status_code == 401
    secret = key(client)
    head = {"X-API-Key": secret}
    assert client.get("/api/v1/ping", headers=head).json()["name"] == "Amibroker"
    assert client.get("/api/v1/ping", headers={"Authorization": "Bearer " + secret}).status_code == 200
    assert client.get("/api/v1/ping", headers={**head, "Host": "evil.example"}).status_code == 403
    order = {"action": "BUY", "symbol": "NSE:TCS", "quantity": 1}
    refused = client.post("/api/v1/order", json=order, headers=head)
    assert refused.status_code == 422 and "switched off" in refused.json()["error"]
    client.put("/api/automation/config", json={"enabled": True})
    placed = client.post("/api/v1/order", json=order, headers=head).json()
    assert placed["status"] == "placed" and placed["order"]["order_type"] == "LIMIT"    # no price: a marketable limit
    assert placed["order"]["source"] == "api:Amibroker"
    assert [o["source"] for o in client.get("/api/v1/orders", headers=head).json()["orders"]] == ["api:Amibroker"]
    assert client.get("/api/v1/positions?mode=paper", headers=head).json()
    live = client.post("/api/v1/order", json={**order, "mode": "live"}, headers=head)
    assert live.status_code == 422 and "paper orders only" in live.json()["error"]
    # The desk's own limits still apply: the kill switch refuses a new buy.
    client.put("/api/settings", json={"kill_switch": True})
    stopped = client.post("/api/v1/order", json=order, headers=head)
    assert stopped.status_code == 422 and "kill switch" in stopped.json()["error"].lower()


def test_a_looping_source_is_stopped_by_the_orders_a_minute_cap(client):
    head = {"X-API-Key": key(client)}
    client.put("/api/automation/config", json={"enabled": True, "orders_per_minute": 2})
    client.put("/api/settings", json={"max_orders_per_day": 50})
    order = {"action": "BUY", "symbol": "TCS", "quantity": 1}
    assert [client.post("/api/v1/order", json=order, headers=head).status_code for _ in range(3)] == [200, 200, 422]
    other = {"X-API-Key": key(client, name="Other")}
    assert client.post("/api/v1/order", json=order, headers=other).status_code == 200     # per source


def test_live_orders_wait_for_approval_and_go_once(client):
    head = {"X-API-Key": key(client, live=True)}
    client.put("/api/automation/config", json={"enabled": True, "approval": "all"})
    waiting = client.post("/api/v1/order", json={"action": "BUY", "symbol": "TCS", "quantity": 1}, headers=head).json()
    assert waiting["status"] == "waiting" and waiting["seconds_left"] > 0
    assert client.get("/api/automation").json()["waiting"][0]["id"] == waiting["id"]
    assert client.get("/api/paper").json()["positions"] == {}                     # nothing placed yet
    done = client.post(f"/api/automation/approvals/{waiting['id']}", json={"approve": True}).json()
    assert done["status"] == "placed"
    again = client.post(f"/api/automation/approvals/{waiting['id']}", json={"approve": True})
    assert again.status_code == 422 and "already placed" in again.json()["error"]
    assert client.get(f"/api/v1/approval/{waiting['id']}", headers=head).json()["status"] == "placed"
    second = client.post("/api/v1/order", json={"action": "BUY", "symbol": "TCS", "quantity": 1}, headers=head).json()
    assert client.post(f"/api/automation/approvals/{second['id']}", json={"approve": False}).json()["status"] == "rejected"
    # An order that would be refused is not put up for approval at all.
    bad = client.post("/api/v1/order", json={"action": "SELL", "symbol": "INFY", "quantity": 5}, headers=head)
    assert bad.status_code == 422


def test_an_approval_lapses(tmp_path):
    clock = [1000.0]
    automation = Automation(make_desk(tmp_path), tmp_path, wall=lambda: clock[0])
    automation.update({"enabled": True, "approval": "all", "approval_minutes": 1})
    item = automation.submit(order_from("BUY", "NSE", "TCS", 1), "paper", "api:x", live_allowed=False)
    clock[0] += 61
    assert automation.approvals()["decided"][0]["status"] == "expired"
    with pytest.raises(AutomationError, match="already expired"):
        automation.decide(item["id"], True)


def test_approval_from_telegram(tmp_path):
    bot = Bot(tmp_path)
    automation = Automation(bot.desk, tmp_path, wall=lambda: bot.clock.epoch)
    automation.on_waiting.append(lambda item, text: bot.control.ask_approval(
        text, item["id"], 300, lambda approve: automation.decide(item["id"], approve, by="Telegram")))
    automation.update({"enabled": True, "approval": "all"})
    raw = {"exchange": "NFO", "tradingsymbol": "NIFTY26D0824500CE", "side": "BUY", "quantity": 65,
           "product": "NRML", "order_type": "LIMIT", "price": 120.1, "intent": "open"}
    item = automation.submit(raw, "paper", "webhook:tv", live_allowed=True, label="Webhook “tv”")
    assert item["status"] == "waiting" and "Webhook “tv” wants to place a paper order" in bot.tg.last()
    bot.tap("✅ Approve")
    assert "Approved and sent" in bot.tg.last()
    assert automation.approval(item["id"])["status"] == "placed"
    assert bot.tg.buttons() == [] or bot.tap_data("t:gone") is None              # the buttons are spent
    assert "expired or was already used" in bot.tg.last()


# -- webhooks -----------------------------------------------------------------------------------------------------

def test_tradingview_and_chartink_webhooks(client):
    client.put("/api/automation/config", json={"enabled": True})
    tv = client.post("/api/automation/hooks", json={"name": "TV", "kind": "tradingview", "quantity": 2,
                                                       "product": "MIS"}).json()
    url = f"/hook/{tv['token']}"
    message = '{"action": "buy", "symbol": "{{ticker}}", "exchange": "NSE"}'.replace("{{ticker}}", "TCS")
    first = client.post(url, content=message, headers={"Content-Type": "text/plain"}).json()["results"]
    assert first[0]["status"] == "placed" and first[0]["order"]["quantity"] == 2
    assert client.post(url, content=message).json()["results"][0]["status"] == "repeat"   # TradingView retrying
    assert client.post("/hook/wrong-secret", content=message).status_code == 404
    assert client.post(url, content="not json").status_code == 422

    ci = client.post("/api/automation/hooks", json={"name": "Breakouts", "kind": "chartink", "budget": 5000,
                                                       "action": "BUY", "product": "MIS"}).json()
    results = client.post(f"/hook/{ci['token']}", json={"stocks": "TCS,INFY", "trigger_prices": "1.0,2.0",
                                                         "scan_name": "x"}).json()["results"]
    assert [r["status"] for r in results] == ["placed", "placed"]
    assert all(r["order"]["source"] == "webhook:Breakouts" for r in results)
    client.post("/api/automation/hooks", json={**ci, "enabled": False})
    assert client.post(f"/hook/{ci['token']}", json={"stocks": "SBIN"}).status_code == 422
    with pytest.raises(ValueError):
        Automation(None, client.app_ref.state.automation.path.parent).save_hook({"name": "x", "quantity": 1,
                                                                                 "budget": 100})


# -- Python scripts -----------------------------------------------------------------------------------------------

def test_scripts_are_checked_when_saved(tmp_path):
    host = ScriptHost(tmp_path / "scripts", Automation(make_desk(tmp_path), tmp_path))
    with pytest.raises(ScriptError, match="syntax error on line 1"):
        host.save({"name": "x", "code": "def ("})
    with pytest.raises(ScriptError, match="cannot be a secret"):
        host.save({"name": "x", "code": "pass", "secrets": {"TRADESETU_API_KEY": "1"}})
    with pytest.raises(ScriptError, match="after the start"):
        check_schedule({"start": "15:00", "stop": "09:00"})
    saved = host.save({"name": "x", "code": "pass", "secrets": {"MY_TOKEN": "abc"}})
    assert saved["secrets"] == ["MY_TOKEN"] and "abc" not in (tmp_path / "scripts" / saved["id"] / "meta.json").read_text()
    with pytest.raises(ScriptError, match="Orders from outside"):
        host.start(saved["id"])
    host.automation.update({"enabled": True})
    with pytest.raises(ScriptError, match="switched off on this server"):
        ScriptHost(tmp_path / "scripts", host.automation, allowed=False).start(saved["id"])
    with pytest.raises(ScriptError, match="No such script"):
        host.get("../../etc")


def test_hosted_desk_keeps_scripts_off_unless_the_server_allows_them(tmp_path, monkeypatch):
    from desk.auth import Auth, hash_password

    settings = Settings(tmp_path / "settings.json")
    auth = Auth("admin", hash_password("correct horse battery"))
    monkeypatch.delenv("DESK_ALLOW_SCRIPTS", raising=False)
    assert create_app(settings=settings, auth=auth).state.script_host.allowed is False
    monkeypatch.setenv("DESK_ALLOW_SCRIPTS", "1")
    assert create_app(settings=settings, auth=auth).state.script_host.allowed is True


def _serve(app):
    import uvicorn

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    app.state.self_url = f"http://127.0.0.1:{port}"
    return server, thread


def _wait_ended(host, script_id, seconds=30):
    for _ in range(int(seconds * 10)):
        host.reap()
        if not host.get(script_id)["running"]:
            return host.get(script_id)
        time.sleep(0.1)
    raise AssertionError("the script did not finish")


def test_a_script_trades_through_the_api_with_only_its_own_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("KITE_API_SECRET", "must-not-leak")
    app = make_app(tmp_path)
    server, thread = _serve(app)
    try:
        host = app.state.script_host
        app.state.automation.update({"enabled": True})
        code = ("import os\n"
                "from desk.sdk import TradeSetu, TradeSetuError\n"
                "desk = TradeSetu()\n"
                "print('leak:', os.environ.get('KITE_API_SECRET'))\n"
                "print('secret:', os.environ.get('MY_TOKEN'))\n"
                "print('price:', desk.ltp('NSE:TCS') is not None)\n"
                "print('order:', desk.buy('NSE:TCS', 1, product='MIS')['status'])\n"
                "try:\n    desk.buy('NSE:TCS', 1, mode='live')\nexcept TradeSetuError as e:\n    print('live:', e)\n")
        saved = host.save({"name": "Smoke", "code": code, "secrets": {"MY_TOKEN": "s3cret"}})
        assert host.start(saved["id"])["running"]
        ended = _wait_ended(host, saved["id"])
        log = host.log(saved["id"])
        assert ended["exit_code"] == 0 and ended["why"] == "finished", log
        assert "leak: None" in log and "secret: s3cret" in log and "price: True" in log
        assert "order: placed" in log and "live: This key may place paper orders only" in log
        rows = [r for r in app.state.desk.journal_rows() if r.get("source") == "script:Smoke"]
        assert len(rows) == 1 and rows[0]["ok"]
        # The run's key died with the run.
        assert app.state.automation._session_keys == {}

        crash = host.save({"name": "Crash", "code": "raise SystemExit(3)"})
        host.start(crash["id"])
        assert _wait_ended(host, crash["id"])["why"] == "failed"
        looping = host.save({"name": "Loop", "code": "import time\nwhile True:\n    time.sleep(1)\n"})
        host.start(looping["id"])
        with pytest.raises(ScriptError, match="already running"):
            host.start(looping["id"])
        assert host.stop(looping["id"])["running"] is False
    finally:
        app.state.script_host.stop_all()
        server.should_exit = True
        thread.join(10)
        app.state.kite.disconnect()


def test_the_schedule_starts_and_stops_a_script(tmp_path):
    from datetime import datetime

    now = [datetime(2026, 12, 14, 9, 0)]                          # a Monday
    automation = Automation(make_desk(tmp_path), tmp_path)
    automation.update({"enabled": True})
    host = ScriptHost(tmp_path / "scripts", automation, base_url=lambda: "http://127.0.0.1:9", now=lambda: now[0])
    saved = host.save({"name": "Timed", "code": "import time\nwhile True:\n    time.sleep(1)\n",
                       "schedule": {"on": True, "start": "09:20", "stop": "09:30", "days": [0],
                                    "trading_days_only": False}})
    try:
        host.tick()
        assert not host.get(saved["id"])["running"]
        now[0] = now[0].replace(minute=20)
        host.tick()
        assert host.get(saved["id"])["by"] == "schedule"
        now[0] = now[0].replace(minute=30)
        host.tick()
        state = host.get(saved["id"])
        assert not state["running"] and state["why"] == "stopped by schedule"
        now[0] = now[0].replace(minute=25)
        host.tick()                                               # once a day
        assert not host.get(saved["id"])["running"]
    finally:
        host.stop_all()
