"""Upstox as the desk's broker: the day's sign-in kept until 03:30, order changes, the algo header, sign-out,
reconnect at start, and live prices from Upstox's Protobuf feed. Nothing here reaches Upstox."""

from __future__ import annotations

import json
import queue
import struct
import time
from datetime import datetime

import pytest

from desk.brokers import Switch, resume, upstox
from desk.brokers.instruments import _IST, MasterCache
from desk.brokers.upstoxfeed import UpstoxFeed, fields, parse_message
from desk.kite import KiteError
from desk.livefeed import KiteStream, feed_for

from .test_brokers import FakeHTTP, adapter, upstox_rows

pytestmark = pytest.mark.unit


# -- a tiny Protobuf writer, to build the messages Upstox sends --------------------------------------------------

def _varint(n: int) -> bytes:
    n &= (1 << 64) - 1
    out = b""
    while True:
        byte = n & 0x7F
        n >>= 7
        if n:
            out += bytes([byte | 0x80])
        else:
            return out + bytes([byte])


def pb(*items) -> bytes:
    """items: (field, kind, value) with kind "v" varint, "d" double, "m" bytes/message, "s" text."""
    out = b""
    for number, kind, value in items:
        if kind == "v":
            out += _varint(number << 3) + _varint(value)
        elif kind == "d":
            out += _varint(number << 3 | 1) + struct.pack("<d", value)
        else:
            raw = value.encode() if kind == "s" else value
            out += _varint(number << 3 | 2) + _varint(len(raw)) + raw
    return out


def ltpc(ltp, close, ltt=1_765_000_000_000, ltq=75):
    return pb((1, "d", ltp), (2, "v", ltt), (3, "v", ltq), (4, "d", close))


def day_bar(o, h, low, c):
    return pb((1, "s", "1d"), (2, "d", o), (3, "d", h), (4, "d", low), (5, "d", c), (6, "v", 0), (7, "v", 0))


def option_feed(ltp, close, bid, ask):
    depth = pb(*[(1, "m", pb((1, "v", 50), (2, "d", bid - i * 0.05), (3, "v", 75), (4, "d", ask + i * 0.05)))
                 for i in range(5)])
    market = pb((1, "m", ltpc(ltp, close)), (2, "m", depth), (4, "m", pb((1, "m", day_bar(100, 130, 95, ltp)))),
                (5, "d", 118.2), (6, "v", 123456), (7, "d", 98000.0), (9, "d", 4000.0), (10, "d", 5000.0))
    return pb((2, "m", pb((1, "m", market))))


def index_feed(ltp, close):
    return pb((2, "m", pb((2, "m", pb((1, "m", ltpc(ltp, close, ltq=0)), (2, "m", pb((1, "m", day_bar(24400, 24600, 24350, ltp)))))))))


def response(feeds: dict[str, bytes], kind=1) -> bytes:
    return pb((1, "v", kind), *[(2, "m", pb((1, "s", key), (2, "m", value))) for key, value in feeds.items()],
              (3, "v", 1_765_000_000_000))


NIFTY_KEY, OPTION_KEY = "NSE_INDEX|Nifty 50", "NSE_FO|2"


def test_feed_messages_read_as_ticks():
    msg = response({NIFTY_KEY: index_feed(24510.5, 24400.0), OPTION_KEY: option_feed(120.1, 110.0, 120.0, 120.15),
                    "NSE_FO|9": pb((1, "m", ltpc(5.5, 6.0)))})
    by_key = {t["token"]: t for t in parse_message(msg)}
    index, option, small = by_key[NIFTY_KEY], by_key[OPTION_KEY], by_key["NSE_FO|9"]
    assert index["index"] and index["ltp"] == 24510.5 and index["close"] == 24400.0 and index["change"] == 110.5
    assert (index["open"], index["high"], index["low"]) == (24400, 24600, 24350)
    assert option["mode"] == "full" and not option["index"]
    assert option["bid"] == 120.0 and option["ask"] == 120.15 and len(option["bids"]) == 5
    assert option["volume"] == 123456 and option["oi"] == 98000.0 and option["avg"] == 118.2
    assert option["buy_qty"] == 4000.0 and option["last_qty"] == 75 and option["ts"] == 1_765_000_000
    assert small["mode"] == "ltp" and small["ltp"] == 5.5
    # market_info and junk give no ticks
    assert parse_message(pb((1, "v", 2), (3, "v", 1))) == []
    assert parse_message(b"\xff\xff\xff") == []
    # negative int64s (two's complement varints) do not break the reader
    assert fields(pb((2, "v", -1)))[2][0] == (1 << 64) - 1


# -- the adapter ----------------------------------------------------------------------------------------------

def ist(*args):
    return datetime(*args, tzinfo=_IST)


def test_token_lasts_until_half_past_three(tmp_path, monkeypatch):
    from desk.brokers import base

    broker, _ = adapter(upstox.Upstox, [], {}, {"api_key": "k", "api_secret": "s"}, tmp_path, token=None)
    assert broker.token_ends(ist(2026, 12, 12, 9, 0)) == ist(2026, 12, 13, 3, 30)
    assert broker.token_ends(ist(2026, 12, 13, 1, 0)) == ist(2026, 12, 13, 3, 30)
    monkeypatch.setattr(base, "ist_now", lambda: ist(2026, 12, 12, 21, 0))
    broker._save_token("tok-1")
    assert broker.status()["session_until"] == "3:30 AM, 13 Dec"
    saved = json.loads((tmp_path / "sessions.json").read_text())["upstox"]
    assert saved["until"].startswith("2026-12-13T03:30")
    # after midnight the same login still works (a calendar-day rule would have dropped it) ...
    monkeypatch.setattr(base, "ist_now", lambda: ist(2026, 12, 13, 2, 0))
    assert broker._saved_token() == "tok-1"
    # ... and stops at 03:30
    monkeypatch.setattr(base, "ist_now", lambda: ist(2026, 12, 13, 3, 31))
    assert broker._saved_token() is None


def test_modify_fills_the_rest_from_the_order_and_sends_the_algo_name(tmp_path):
    answers = {
        ("GET", "/v2/order/details"): (200, {"status": "success", "data": {
            "order_id": "250101000123", "order_type": "SL", "price": 100.0, "trigger_price": 101.0,
            "quantity": 75, "validity": "DAY"}}),
        ("PUT", "/v3/order/modify"): (200, {"status": "success", "data": {"order_id": "250101000123"}}),
        ("DELETE", "/v3/order/cancel"): (200, {"status": "success", "data": {"order_id": "250101000123"}}),
    }
    broker, http = adapter(upstox.Upstox, [], answers, {"api_key": "k", "api_secret": "s", "algo_name": "MyAlgo"},
                           tmp_path)
    assert "modify_order" in broker.status()["tools"]
    answer = broker.modify_order("250101000123", price=95.0)
    assert answer["order_id"] == "250101000123"
    method, url, sent = http.sent[-1]
    assert method == "PUT" and url == upstox.ORDER_HOST + "/v3/order/modify"
    assert sent["json"] == {"order_id": "250101000123", "order_type": "SL", "validity": "DAY", "price": 95.0,
                            "trigger_price": 101.0, "disclosed_quantity": 0, "quantity": 75}
    assert sent["headers"]["X-Algo-Name"] == "MyAlgo"
    # Pro Scalper's call: everything given, no lookup; a LIMIT order carries no trigger
    before = len(http.sent)
    broker.call("modify_order", {"order_id": "250101000123", "variety": "regular", "order_type": "LIMIT",
                                 "quantity": 75, "price": 99.5, "trigger_price": 0})
    assert len(http.sent) == before + 1 and http.sent[-1][2]["json"]["trigger_price"] == 0.0
    broker.cancel_order("250101000123")
    assert http.sent[-1][2]["headers"]["X-Algo-Name"] == "MyAlgo"
    # no algo name saved: no header
    plain, http2 = adapter(upstox.Upstox, [], answers, {"api_key": "k", "api_secret": "s"}, tmp_path)
    plain.cancel_order("1")
    assert "X-Algo-Name" not in http2.sent[-1][2]["headers"]


def test_static_ip_refusal_says_what_to_do(tmp_path):
    answers = {("POST", "/v3/order/place"): (403, {"status": "error", "errors": [
        {"errorCode": "UDAPI1154", "message": "Order request from unregistered IP address"}]})}
    broker, _ = adapter(upstox.Upstox, list(upstox.contracts(upstox_rows())), answers,
                        {"api_key": "k", "api_secret": "s"}, tmp_path)
    with pytest.raises(KiteError, match="static IP registered"):
        broker.place_order({"exchange": "NSE", "tradingsymbol": "RELIANCE", "transaction_type": "BUY", "quantity": 1,
                            "product": "CNC", "order_type": "LIMIT", "price": 1500})


def test_logout_forgets_the_saved_login(tmp_path):
    answers = {("DELETE", "/v2/logout"): (200, {"status": "success", "data": True})}
    broker, http = adapter(upstox.Upstox, [], answers, {"api_key": "k", "api_secret": "s"}, tmp_path)
    broker._save_token("tok")
    status = broker.logout()
    assert not status["signed_in"] and http.sent[-1][0:2] == ("DELETE", upstox.Upstox.base_url + "/v2/logout")
    assert "upstox" not in json.loads((tmp_path / "sessions.json").read_text())


def test_resume_at_start_picks_up_the_saved_login(tmp_path, monkeypatch):
    from desk.brokers import base

    monkeypatch.setattr(base, "ist_now", lambda: ist(2026, 12, 12, 9, 0))
    (tmp_path / "broker-sessions.json").write_text(json.dumps(
        {"upstox": {"token": "kept", "day": "2026-12-11", "until": ist(2026, 12, 12, 3, 30).isoformat()}}))

    class Settings:
        def __init__(self, data):
            self.data = data

        def get(self, key):
            return self.data[key]

    monkeypatch.setattr("desk.settings.home", lambda: tmp_path)
    switch = Switch(kite=type("K", (), {"connected": False, "status": lambda self: {}})())
    keys = {"upstox": {"api_key": "k", "api_secret": "s"}}
    assert resume(switch, Settings({"broker": "upstox", "broker_keys": keys}), "http://127.0.0.1:47800/broker/callback") is False
    assert switch.name == "upstox" and switch.connected            # connected; yesterday's login ended at 03:30
    assert switch.active.creds["redirect_uri"] == "http://127.0.0.1:47800/broker/callback"
    (tmp_path / "broker-sessions.json").write_text(json.dumps(
        {"upstox": {"token": "kept", "day": "2026-12-12", "until": ist(2026, 12, 13, 3, 30).isoformat()}}))
    switch2 = Switch(kite=type("K", (), {"connected": False, "status": lambda self: {}})())
    assert resume(switch2, Settings({"broker": "upstox", "broker_keys": keys})) is True
    assert switch2.active.token == "kept"
    assert resume(Switch(kite=switch2.kite), Settings({"broker": "upstox", "broker_keys": {}})) is False   # no keys
    assert resume(switch2, Settings({"broker": "kite", "broker_keys": keys})) is False


# -- the stream -----------------------------------------------------------------------------------------------

class FakeSocket:
    def __init__(self):
        self.sent, self.incoming, self.closed = [], queue.Queue(), False

    def send(self, data):
        assert isinstance(data, bytes)                  # Upstox wants binary frames
        self.sent.append(json.loads(data))

    def recv(self, timeout):
        try:
            return self.incoming.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError from None

    def close(self):
        self.closed = True


def wait_for(check, seconds=3.0):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


def upstox_switch(tmp_path):
    answers = {("GET", "/v3/feed/market-data-feed/authorize"): (200, {"status": "success", "data": {
        "authorized_redirect_uri": "wss://feed.example/once?code=abc"}})}
    broker, http = adapter(upstox.Upstox, [], answers, {"api_key": "k", "api_secret": "s"}, tmp_path)
    rows = list(upstox.contracts(upstox_rows()))
    broker.masters = MasterCache(lambda: rows)
    switch = Switch(kite=type("K", (), {"connected": False, "disconnect": lambda self: None, "status": lambda self: {}})())
    switch._adapters["upstox"] = broker
    switch.use("upstox")
    return switch, broker, http


def test_stream_runs_on_upstox(tmp_path):
    switch, broker, _ = upstox_switch(tmp_path)
    assert isinstance(feed_for(switch), UpstoxFeed)
    sockets, urls = [], []

    def connect(url):
        urls.append(url)
        sockets.append(FakeSocket())
        return sockets[-1]

    stream = KiteStream(switch, connect=connect)
    try:
        option_key = broker.instrument("NFO:NIFTY25NOV24000CE")["instrument_token"]
        nifty_key = broker.instrument("NSE:NIFTY 50")["instrument_token"]
        screen = stream.listen(["NSE:NIFTY 50", "NFO:NIFTY25NOV24000CE", "NSE:NOPE"])
        assert stream.unknown(["NSE:NOPE"]) == {"NSE:NOPE": "Upstox does not list this instrument"}
        assert wait_for(lambda: sockets and sockets[0].sent)
        assert urls == ["wss://feed.example/once?code=abc"]
        sub = sockets[0].sent[0]
        assert sub["method"] == "sub" and sub["data"]["mode"] == "full"
        assert sorted(sub["data"]["instrumentKeys"]) == sorted([nifty_key, option_key])
        sockets[0].incoming.put(response({nifty_key: index_feed(24510.0, 24400.0),
                                          option_key: option_feed(120.1, 110.0, 120.0, 120.15)}))
        assert wait_for(lambda: screen.event.is_set() and stream.price("NFO:NIFTY25NOV24000CE"))
        assert stream.price("NSE:NIFTY 50") == 24510.0 and stream.status()["state"] == "live"
        # an LTP-only update keeps the depth from the full tick before it
        sockets[0].incoming.put(response({option_key: pb((1, "m", ltpc(121.0, 110.0)))}))
        assert wait_for(lambda: stream.price("NFO:NIFTY25NOV24000CE") == 121.0)
        assert stream.latest("NFO:NIFTY25NOV24000CE")["bid"] == 120.0
        screen.set_keys(["NSE:NIFTY 50"])
        assert wait_for(lambda: any(m["method"] == "unsub" and m["data"]["instrumentKeys"] == [option_key]
                                    for m in sockets[0].sent))
        # signing out stops the stream and says why
        broker.token = None
        assert wait_for(lambda: stream.status()["state"] == "off")
        assert "Log in to Upstox" in stream.status()["reason"]
        screen.close()
    finally:
        stream.stop()


def test_stream_forgets_upstox_names_when_the_broker_changes(tmp_path):
    switch, broker, _ = upstox_switch(tmp_path)
    stream = KiteStream(switch, connect=lambda url: FakeSocket())
    try:
        stream._resolve("NSE:NIFTY 50")
        assert stream._token_of
        switch.active, switch.name = switch.kite, "kite"         # Settings → Broker back to Zerodha
        assert stream.available()[0] is False
        assert stream._token_of == {}
    finally:
        stream.stop()


def test_app_routes_for_upstox_login_paste_link_and_logout(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from desk.server import create_app
    from desk.settings import Settings

    monkeypatch.setenv("TRADESETU_HOME", str(tmp_path))
    monkeypatch.setenv("DESK_PUBLIC_URL", "https://desk.example")
    settings = Settings(tmp_path / "settings.json")
    settings.update({"broker": "upstox", "broker_keys": {"upstox": {"api_key": "k", "api_secret": "s"}}})
    app = create_app(settings=settings, fetch=lambda *a, **k: None, token="t")
    client = TestClient(app)
    headers = {"x-desk-token": "t"}
    status = client.post("/api/kite/connect", headers=headers).json()
    assert status["connected"] and status["broker"] == "upstox" and "modify_order" in status["tools"]
    broker = app.state.kite.active
    assert broker.creds["redirect_uri"] == "https://desk.example/broker/callback"
    # the morning reminder's link goes straight to Upstox's login page
    moved = client.get("/broker/login", follow_redirects=False)
    assert moved.status_code == 303 and moved.headers["location"].startswith(
        "https://api.upstox.com/v2/login/authorization/dialog")
    state = moved.headers["location"].split("state=")[1]
    # finishing by hand: the pasted address carries the code and the one-time state
    broker._http = FakeHTTP({("POST", "/v2/login/authorization/token"): (200, {"access_token": "day-token"}),
                             ("DELETE", "/v2/logout"): (200, {"status": "success", "data": True})})
    done = client.post("/api/kite/session", headers=headers,
                       json={"url": f"https://desk.example/broker/callback?code=abc&state={state}"}).json()
    assert done["signed_in"] and broker.token == "day-token" and done["session_until"]
    out = client.post("/api/kite/logout", headers=headers).json()
    assert not out["signed_in"] and broker.token is None


def test_stream_picks_up_keys_once_signed_in(tmp_path):
    switch, broker, _ = upstox_switch(tmp_path)
    broker.token = None
    sockets = []
    stream = KiteStream(switch, connect=lambda url: sockets.append(FakeSocket()) or sockets[-1])
    try:
        screen = stream.listen(["NSE:NIFTY 50"])
        assert stream.status()["state"] == "off" and not sockets
        broker.token = "tok"                                     # the morning login
        stream._wake.set()
        assert wait_for(lambda: sockets and sockets[0].sent, seconds=12)
        assert sockets[0].sent[0]["data"]["instrumentKeys"] == [broker.instrument("NSE:NIFTY 50")["instrument_token"]]
        screen.close()
    finally:
        stream.stop()
