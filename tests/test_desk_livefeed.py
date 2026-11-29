"""Kite's live stream: the binary packets, subscriptions as screens come and go, order updates, and the browser
stream route."""

import json
import queue
import struct
import time

import pytest

from desk.livefeed import KiteStream, parse_message, parse_packet, split_packets

pytestmark = pytest.mark.unit

NIFTY, OPTION = 256265, 12345678 & ~0xFF | 2          # an index token (segment 9) and an NFO one


def full_packet(token, ltp, close, bid=None, ask=None, oi=1000):
    head = struct.pack(">IiIiIIIiiii", token, int(ltp * 100), 75, int(ltp * 100), 5000, 10, 20,
                       int(close * 100), int((ltp + 5) * 100), int((ltp - 5) * 100), int(close * 100))
    tail = struct.pack(">IIIII", 0, oi, 0, 0, 1_700_000_000)
    depth = b""
    for i in range(10):
        price = (bid if i < 5 else ask) or 0
        qty = 50 if price else 0
        depth += struct.pack(">IiHH", qty, int((price - (i % 5) * 0.05) * 100) if price else 0, 1, 0)
    packet = head + tail + depth
    assert len(packet) == 184
    return packet


def index_packet(token, ltp, close):
    return struct.pack(">iiiiiiII", token, int(ltp * 100), int((ltp + 50) * 100), int((ltp - 50) * 100),
                       int(close * 100), int(close * 100), 0, 1_700_000_000)


def message(*packets):
    out = struct.pack(">H", len(packets))
    for p in packets:
        out += struct.pack(">H", len(p)) + p
    return out


def test_packets_are_read_as_kite_sends_them():
    nifty = NIFTY
    msg = message(index_packet(nifty, 24510.5, 24400.0), full_packet(OPTION, 120.1, 110.0, bid=120.0, ask=120.15),
                  struct.pack(">Ii", OPTION, 12015))
    assert len(split_packets(msg)) == 3
    index, option, ltp_only = parse_message(msg)
    assert index["index"] and index["ltp"] == 24510.5 and index["change"] == 110.5
    assert round(index["change_pct"], 2) == 0.45
    assert option["mode"] == "full" and option["bid"] == 120.0 and option["ask"] == 120.15 and option["oi"] == 1000
    assert len(option["bids"]) == 5 and option["volume"] == 5000
    assert ltp_only["mode"] == "ltp" and ltp_only["ltp"] == 120.15
    assert split_packets(b"\x00") == [] and parse_packet(b"\x00" * 7) is None
    assert split_packets(message(b"x" * 10)[:-3]) == []                         # a cut message


class FakeSocket:
    def __init__(self):
        self.sent, self.incoming, self.closed = [], queue.Queue(), False

    def send(self, text):
        self.sent.append(json.loads(text))

    def recv(self, timeout):
        try:
            return self.incoming.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError from None

    def close(self):
        self.closed = True


class Direct:
    connected, signed_in, api_key, token = True, True, "key", "tok"
    rows = {"NSE:NIFTY 50": NIFTY, "NFO:NIFTY26D0824500CE": OPTION}

    def instrument(self, key):
        token = self.rows.get(key)
        return {"instrument_token": token} if token else None


class Link:
    is_direct = True
    direct = Direct()


def wait_for(check, seconds=3.0):
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


def test_stream_subscribes_pushes_ticks_and_unsubscribes():
    sockets = []

    def connect(url):
        assert "api_key=key" in url and "access_token=tok" in url
        sockets.append(FakeSocket())
        return sockets[-1]

    stream = KiteStream(Link(), connect=connect)
    seen, orders = [], []
    stream.on_tick(lambda key, tick: seen.append(key))
    stream.on_order(orders.append)
    try:
        screen = stream.listen(["NSE:NIFTY 50", "NFO:NIFTY26D0824500CE", "NSE:NOPE"])
        assert stream.unknown(["NSE:NOPE"]) == {"NSE:NOPE": "Kite does not list this instrument"}
        assert wait_for(lambda: sockets and len(sockets[0].sent) >= 2)
        sock = sockets[0]
        assert sock.sent[0] == {"a": "subscribe", "v": sorted([NIFTY, OPTION])}
        assert sock.sent[1] == {"a": "mode", "v": ["full", sorted([NIFTY, OPTION])]}
        sock.incoming.put(message(index_packet(NIFTY, 24510.0, 24400.0)))
        assert wait_for(lambda: screen.event.is_set())
        ticks = screen.take()
        assert list(ticks) == ["NSE:NIFTY 50"] and ticks["NSE:NIFTY 50"]["ltp"] == 24510.0
        assert stream.price("NSE:NIFTY 50") == 24510.0 and stream.status()["state"] == "live"
        assert seen == ["NSE:NIFTY 50"]
        sock.incoming.put(json.dumps({"type": "order", "data": {"order_id": "1", "status": "COMPLETE"}}))
        assert wait_for(lambda: orders)
        assert orders[0]["status"] == "COMPLETE"
        # a second screen opened later gets the last price at once
        other = stream.listen(["NSE:NIFTY 50"])
        assert other.event.is_set() and other.take()["NSE:NIFTY 50"]["ltp"] == 24510.0
        screen.set_keys(["NSE:NIFTY 50"])
        assert wait_for(lambda: {"a": "unsubscribe", "v": [OPTION]} in sock.sent)
        screen.close()
        other.close()
    finally:
        stream.stop()


def test_stream_is_off_without_direct_kite():
    class Mcp:
        is_direct = False

    stream = KiteStream(Mcp(), connect=lambda url: pytest.fail("must not connect"))
    ok, why = stream.available()
    assert not ok and "Kite Connect" in why
    assert stream.status()["state"] == "off"
    assert stream.listen(["NSE:NIFTY 50"]).take() == {}
    stream.stop()


def test_reconnects_after_a_drop():
    sockets = []

    class Dropping(FakeSocket):
        def recv(self, timeout):
            if len(sockets) == 1:
                raise ConnectionError("gone")
            return super().recv(timeout)

    def connect(url):
        sockets.append(Dropping())
        return sockets[-1]

    stream = KiteStream(Link(), connect=connect)
    try:
        listener = stream.listen(["NSE:NIFTY 50"])
        assert wait_for(lambda: len(sockets) >= 2, 5)
        assert wait_for(lambda: sockets[1].sent)
        assert sockets[1].sent[0]["a"] == "subscribe"                          # subscribed again
        listener.close()
    finally:
        stream.stop()
