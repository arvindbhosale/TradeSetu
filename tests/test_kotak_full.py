"""Kotak Neo as a full broker: account figures, live stream, desk-kept GTTs and signing in again by itself."""

from __future__ import annotations

import json
import queue
import struct
from datetime import datetime

import pytest

from desk.brokers import BROKERS, Switch, kotak, localgtt
from desk.brokers.instruments import MasterCache
from desk.brokers.kotakfeed import KotakFeed, parse_packet, split_batch
from desk.kite import KiteError
from desk.livefeed import KiteStream, feed_for
from tests.test_brokers_kotak_shoonya import kotak_broker, kotak_files
from tests.test_upstox import wait_for


def test_kotak_is_supported():
    assert BROKERS["kotak"]["status"] == "supported"


def test_positions_use_kotak_price_factor_and_carried_close(tmp_path):
    answers = {
        ("GET", "/quick/user/positions"): (200, {"stat": "Ok", "data": [
            # Bought 150 today at 100 (amount 15000), sold 75 at 110: 75 left long.
            {"exSeg": "nse_fo", "tok": "52176", "trdSym": "NIFTY25NOV24000CE", "prod": "NRML", "flBuyQty": "150",
             "flSellQty": "75", "buyAmt": "15000", "sellAmt": "8250", "cfBuyQty": "0", "cfSellQty": "0",
             "cfBuyAmt": "0", "cfSellAmt": "0", "multiplier": "1", "genNum": "1", "genDen": "1", "prcNum": "1",
             "prcDen": "1"},
            # 10 shares carried from yesterday, valued at yesterday's close 1500 (upldPrc), none traded today.
            {"exSeg": "nse_cm", "tok": "2885", "trdSym": "RELIANCE-EQ", "prod": "CNC", "flBuyQty": "0", "flSellQty": "0",
             "buyAmt": "0", "sellAmt": "0", "cfBuyQty": "10", "cfSellQty": "0", "cfBuyAmt": "14000", "cfSellAmt": "0",
             "upldPrc": "1500", "multiplier": "1", "genNum": "1", "genDen": "1", "prcNum": "1", "prcDen": "1"}]}),
        ("GET", "/all"): (200, [
            {"exchange": "nse_fo", "exchange_token": "52176", "ltp": "120", "ohlc": {}},
            {"exchange": "nse_cm", "exchange_token": "2885", "ltp": "1510", "ohlc": {}}]),
        ("POST", "/quick/user/limits"): (200, {"stat": "Ok", "Net": "250000", "Collateral": "50000",
                                                "MarginUsed": "40000", "UnrealizedMtomPrsnt": "-1200"}),
        ("GET", "/portfolio/v1/holdings"): (200, {"data": [
            {"displaySymbol": "RELIANCE", "exchangeSegment": "nse_cm", "exchangeIdentifier": "2885",
             "instrumentToken": 77, "quantity": 10, "averagePrice": 1400, "mktValue": 15100, "holdingCost": 14000}]}),
    }
    broker, _ = kotak_broker(tmp_path, answers)
    option, stock = broker.positions()
    assert (option["tradingsymbol"], option["quantity"], option["average_price"]) == ("NIFTY25NOV24000CE", 75, 100.0)
    assert option["pnl"] == pytest.approx(8250 - 15000 + 75 * 120)           # 750 booked + 1500 open
    assert (stock["tradingsymbol"], stock["quantity"], stock["overnight_quantity"]) == ("RELIANCE", 10, 10)
    assert stock["average_price"] == 1500.0 and stock["pnl"] == pytest.approx(100.0)
    funds = broker.margins()["equity"]
    assert funds["net"] == 250000 and funds["available"]["cash"] == 200000 and funds["available"]["collateral"] == 50000
    [holding] = broker.holdings()
    assert (holding["tradingsymbol"], holding["exchange"], holding["pnl"]) == ("RELIANCE", "NSE", 1100)


# -- live stream ----------------------------------------------------------------------------------------------

def picture(exchange_id, token, ltp, close, level=4, bids=((7500, 12000, 3),), asks=((1500, 12010, 1),)):
    body = struct.pack("<IqqqqqIIIIIqIIIIhiIdiIIIIIBI", token, 900, 800, 123456, 0, 0, 11000, close, 12500, 10900, ltp,
                       75, 11800, 0, len(bids), len(asks), 0, 0, 5000, 0.0, 0, 0, 0, 0, 0, 75, 2, 1)
    rows = b"".join(struct.pack("<qii", q, p, n) for q, p, n in (*bids, *asks))
    packet = struct.pack("<HHbBBBB", 9 + len(body) + len(rows), 7208, exchange_id, level, 0, 0, 0) + body + rows
    assert 9 + len(body) == 144
    return packet


def index_packet(name, value, close):
    body = struct.pack("<IiiiiiQiiidBi21s", 26000, 2400000, close, 2460000, 2390000, value, 0, 0, 0, 0, 0.0, 2, 1,
                       name.encode())
    return struct.pack("<HHbBBBB", 9 + len(body), 7207, 1, 0, 0, 0, 0) + body


def test_feed_packets_read_as_ticks():
    frame = picture(2, 52176, 12050, 11000) + index_packet("Nifty 50", 2451000, 2440000)
    assert len(split_batch(frame)) == 2
    tick = parse_packet(split_batch(frame)[0], {2: 100})
    assert tick["token"] == "nse_fo|52176" and tick["ltp"] == 120.5 and tick["close"] == 110.0
    assert (tick["bid"], tick["ask"], tick["volume"], tick["oi"]) == (120.0, 120.1, 123456, 5000)
    assert tick["change"] == pytest.approx(10.5)
    feed = KotakFeed()
    feed.dividers = {1: 100, 2: 100}
    feed.subscribe(FakeSocket(), ["nse_cm|Nifty 50"], [])
    ticks = feed.ticks(frame)
    assert [t["token"] for t in ticks] == ["nse_fo|52176", "nse_cm|Nifty 50"] and ticks[1]["ltp"] == 24510.0


class FakeSocket:
    def __init__(self, hello=None):
        self.sent, self.incoming, self.closed = [], queue.Queue(), False
        if hello is not None:
            self.incoming.put(json.dumps(hello))

    def send(self, data):
        self.sent.append(json.loads(data))

    def recv(self, timeout):
        try:
            return self.incoming.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError from None

    def close(self):
        self.closed = True


def kotak_switch(tmp_path, answers=None):
    broker, http = kotak_broker(tmp_path, answers or {})
    cm, fo = kotak_files()
    rows = [*kotak.index_contracts(), *kotak.contracts(cm, "nse_cm"), *kotak.contracts(fo, "nse_fo")]
    broker.masters = MasterCache(lambda: rows)
    broker.feed_url = "wss://feed.kotak.example/apifeed"
    switch = Switch(kite=type("K", (), {"connected": False, "disconnect": lambda self: None, "status": lambda self: {}})())
    switch._adapters["kotak"] = broker
    switch.use("kotak")
    return switch, broker, http


def test_stream_signs_in_then_runs_on_kotak(tmp_path):
    switch, broker, _ = kotak_switch(tmp_path)
    assert isinstance(feed_for(switch), KotakFeed)
    sockets, urls = [], []

    def connect(url):
        urls.append(url)
        sockets.append(FakeSocket({"message_code": 1117, "exchanges": {"nse_cm": {"value": 1, "divider": 100},
                                                                       "nse_fo": {"value": 2, "divider": 100}}}))
        return sockets[-1]

    stream = KiteStream(switch, connect=connect)
    try:
        screen = stream.listen(["NSE:NIFTY 50", "NFO:NIFTY25NOV24000CE"])
        assert wait_for(lambda: sockets and len(sockets[0].sent) >= 3)
        auth, *subs = sockets[0].sent
        assert urls == ["wss://feed.kotak.example/apifeed"]
        assert (auth["user"], auth["auth"], auth["format"]) == ("AB123", "sid-1", "native_batch")
        events = {s["event"]: s["inputtoken"] for s in subs}
        assert events == {"subscribeScrips": "nse_fo|52176", "subscribeDepth": "nse_fo|52176",
                          "subscribeIndices": "nse_cm|Nifty 50"}
        sockets[0].incoming.put(picture(2, 52176, 12050, 11000) + index_packet("NIFTY 50", 2451000, 2440000))
        assert wait_for(lambda: screen.event.is_set() and stream.price("NSE:NIFTY 50"))
        assert stream.price("NFO:NIFTY25NOV24000CE") == 120.5 and stream.price("NSE:NIFTY 50") == 24510.0
        assert stream.status()["state"] == "live"
        screen.close()
    finally:
        stream.stop()


def test_stream_refused_sign_in_says_so(tmp_path):
    switch, _, _ = kotak_switch(tmp_path)
    sockets = []
    stream = KiteStream(switch, connect=lambda url: sockets.append(FakeSocket({"message_code": 1001, "error": "bad"}))
                        or sockets[-1])
    try:
        stream.listen(["NSE:NIFTY 50"])
        assert wait_for(lambda: stream.status()["state"] == "error")
        assert "Kotak Neo" in stream.status()["reason"] and sockets[0].closed
    finally:
        stream.stop()


# -- GTTs the desk keeps --------------------------------------------------------------------------------------

def test_desk_kept_gtt_fires_a_limit_order_like_kite(tmp_path, monkeypatch):
    prices = {"value": 118.0}
    answers = {("POST", "/quick/order/rule/ms/place"): (200, {"stat": "Ok", "nOrdNo": "2511250009"})}
    broker, http = kotak_broker(tmp_path, answers)
    monkeypatch.setattr(broker, "ltp", lambda names: dict.fromkeys(names, prices["value"]))
    broker.local_gtt._clock = lambda: datetime(2025, 11, 20, 10, 0)
    broker.local_gtt.start = lambda: None            # the test runs the checks itself
    assert {"get_gtts", "place_gtt_order", "delete_gtt_order", "modify_gtt_order"} <= set(broker.tools)
    # An OCO that sells 75: stoploss at 100 (limit 99), target at 140.
    answer = broker.call("place_gtt_order", {
        "exchange": "NFO", "tradingsymbol": "NIFTY25NOV24000CE", "transaction_type": "SELL", "product": "NRML",
        "trigger_type": "two-leg", "last_price": 118.0, "lower_trigger_value": 100, "lower_quantity": 75,
        "lower_limit_price": 99, "upper_trigger_value": 140, "upper_quantity": 75, "upper_limit_price": 140})
    gid = answer["trigger_id"]
    assert broker.local_gtt.check() == [] and broker.gtts()[0]["status"] == "active"
    broker.modify_gtt(gid, {"exchange": "NFO", "tradingsymbol": "NIFTY25NOV24000CE", "transaction_type": "SELL",
                            "product": "NRML", "trigger_type": "two-leg", "lower_trigger_value": 110,
                            "lower_quantity": 75, "lower_limit_price": 109, "upper_trigger_value": 140,
                            "upper_quantity": 75, "upper_limit_price": 140})
    prices["value"] = 109.5
    assert broker.local_gtt.check() == [gid]
    [row] = broker.gtts()
    assert row["status"] == "triggered" and row["leg"] == "stop"
    assert row["orders"][0]["result"]["order_result"]["order_id"] == "2511250009"
    body = json.loads(http.sent[-1][2]["data"]["jData"])
    assert (body["tt"], body["pt"], body["pr"], body["qt"], body["ts"]) == ("S", "L", "109.0", "75", "NIFTY25NOV24000CE")
    with pytest.raises(KiteError, match="triggered"):
        broker.delete_gtt(gid)
    # A single trigger fires only when the price crosses it from where it started.
    single = broker.place_gtt({"exchange": "NSE", "tradingsymbol": "RELIANCE", "transaction_type": "BUY",
                               "product": "CNC", "trigger_type": "single", "last_price": 1500, "trigger_value": 1520,
                               "quantity": 1, "limit_price": 1521})["trigger_id"]
    prices["value"] = 1510.0
    assert broker.local_gtt.check() == []
    broker.delete_gtt(single)
    assert {r["id"]: r["status"] for r in broker.gtts()}[single] == "deleted"


def test_desk_kept_gtt_waits_for_market_hours_and_gives_up_after_refusals(tmp_path, monkeypatch):
    broker, _ = kotak_broker(tmp_path, {("POST", "/quick/order/rule/ms/place"): (200, {"stat": "Not_Ok", "emsg": "RMS"})})
    monkeypatch.setattr(broker, "ltp", lambda names: dict.fromkeys(names, 90.0))
    broker.local_gtt.start = lambda: None
    clock = {"now": datetime(2025, 11, 20, 8, 0)}
    broker.local_gtt._clock = lambda: clock["now"]
    gid = broker.place_gtt({"exchange": "NFO", "tradingsymbol": "NIFTY25NOV24000CE", "transaction_type": "SELL",
                            "product": "NRML", "trigger_type": "single", "last_price": 118, "trigger_value": 100,
                            "quantity": 75, "limit_price": 99})["trigger_id"]
    assert broker.local_gtt.check() == []                       # before the open: not even priced
    clock["now"] = datetime(2025, 11, 20, 9, 30)
    for _ in range(localgtt.MAX_ATTEMPTS):
        broker.local_gtt.check()
    [row] = [r for r in broker.gtts() if r["id"] == gid]
    assert row["status"] == "rejected" and "RMS" in row["orders"][0]["result"]["order_result"]["rejection_reason"]


# -- signing in again -----------------------------------------------------------------------------------------

def test_kotak_signs_in_again_by_itself_when_the_session_ends(tmp_path):
    calls = {"n": 0}

    def orders():
        calls["n"] += 1
        return (401, {"message": "Invalid session"}) if calls["n"] == 1 else (200, {"stat": "Ok", "data": []})
    answers = {("POST", "/login/1.0/tradeApiLogin"): (200, {"data": {"token": "view", "sid": "s1"}}),
               ("POST", "/login/1.0/tradeApiValidate"): (200, {"data": {"token": "fresh", "sid": "s9",
                                                                       "baseUrl": "https://e21.kotaksecurities.com"}})}
    broker, http = kotak_broker(tmp_path, answers)
    real = http.__call__

    def routed(method, url, **kw):
        if url.endswith("/quick/user/orders"):
            http.sent.append((method, url, kw))
            return orders()
        return real(method, url, **kw)
    broker._http = routed
    assert broker.orders() == [] and broker.token == "fresh" and broker.sid == "s9"
    # With no session at all (after midnight) the first call signs in too.
    broker.token, broker._auto_login_at = None, 0.0
    assert broker.orders() == [] and broker.token == "fresh"


def test_a_refused_automatic_sign_in_is_not_repeated(tmp_path):
    answers = {("POST", "/login/1.0/tradeApiLogin"): (200, {"stat": "Not_Ok", "emsg": "Invalid TOTP"})}
    broker, http = kotak_broker(tmp_path, answers, token=None)
    with pytest.raises(KiteError, match="Not signed in"):
        broker.orders()
    tries = sum(1 for _, url, _ in http.sent if url.endswith("tradeApiLogin"))
    broker._auto_login_at = 0.0
    with pytest.raises(KiteError, match="Not signed in"):
        broker.orders()
    assert tries == 1 and sum(1 for _, url, _ in http.sent if url.endswith("tradeApiLogin")) == 1
