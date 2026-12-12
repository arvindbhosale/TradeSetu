"""Upstox's live market data feed (WebSocket, v3) for :class:`desk.livefeed.KiteStream`.

The desk asks Upstox for a one-time ``wss://`` address (``/v3/feed/market-data-feed/authorize``), opens it, and
sends subscribe requests as BINARY frames holding JSON: ``{"guid", "method": "sub"|"unsub", "data": {"mode",
"instrumentKeys"}}``. Upstox answers with Protobuf ``FeedResponse`` messages (``MarketDataFeedV3.proto``): first
a ``market_info`` message, then a snapshot, then live updates, each a map from instrument key (``NSE_INDEX|Nifty
50``) to a feed.

The few messages the desk reads are decoded here by hand (field numbers below, from Upstox's own proto file in
upstox-python-sdk), so the desk needs no Protobuf library.

FeedResponse: 1 type (enum), 2 feeds (map<string, Feed>), 3 currentTs.
Feed: 1 ltpc (LTPC), 2 fullFeed (FullFeed), 3 firstLevelWithGreeks.
FullFeed: 1 marketFF (MarketFullFeed), 2 indexFF (IndexFullFeed).
MarketFullFeed: 1 ltpc, 2 marketLevel, 3 optionGreeks, 4 marketOHLC, 5 atp, 6 vtt, 7 oi, 8 iv, 9 tbq, 10 tsq.
IndexFullFeed: 1 ltpc, 2 marketOHLC.
LTPC: 1 ltp (double), 2 ltt (int64 ms), 3 ltq (int64), 4 cp (double, previous close).
MarketLevel: 1 bidAskQuote (repeated Quote: 1 bidQ, 2 bidP, 3 askQ, 4 askP).
MarketOHLC: 1 ohlc (repeated OHLC: 1 interval, 2 open, 3 high, 4 low, 5 close, 6 vol, 7 ts).
FirstLevelWithGreeks: 1 ltpc, 2 firstDepth (Quote), 4 vtt, 5 oi.
"""

from __future__ import annotations

import json
import struct
import uuid

from ..kite import KiteError

MODE = "full"                      # LTP, previous close, day OHLC, volume, OI and five levels of depth
MAX_INSTRUMENTS = 1500             # Upstox's limit for "full" when a connection also holds other modes


# -- Protobuf wire format ------------------------------------------------------------------------------------

def _varint(buf: bytes, at: int) -> tuple[int, int]:
    shift = result = 0
    while True:
        if at >= len(buf):
            raise ValueError("cut varint")
        byte = buf[at]
        at += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, at
        shift += 7
        if shift > 70:
            raise ValueError("bad varint")


def fields(buf: bytes) -> dict[int, list]:
    """Field number -> the values in order. Varints come as int, 64-bit as raw 8 bytes, strings/messages as bytes."""
    out: dict[int, list] = {}
    at = 0
    while at < len(buf):
        key, at = _varint(buf, at)
        number, wire = key >> 3, key & 7
        if wire == 0:
            value, at = _varint(buf, at)
        elif wire == 1:
            value, at = buf[at:at + 8], at + 8
        elif wire == 2:
            size, at = _varint(buf, at)
            value, at = buf[at:at + size], at + size
        elif wire == 5:
            value, at = buf[at:at + 4], at + 4
        else:
            raise ValueError(f"wire type {wire}")
        if at > len(buf):
            raise ValueError("cut message")
        out.setdefault(number, []).append(value)
    return out


def _double(f: dict, number: int) -> float | None:
    raw = (f.get(number) or [None])[-1]
    return struct.unpack("<d", raw)[0] if isinstance(raw, bytes) and len(raw) == 8 else None


def _int(f: dict, number: int) -> int | None:
    raw = (f.get(number) or [None])[-1]
    if isinstance(raw, int):
        return raw - (1 << 64) if raw >= 1 << 63 else raw
    return None


def _msg(f: dict, number: int) -> dict | None:
    raw = (f.get(number) or [None])[-1]
    return fields(raw) if isinstance(raw, bytes) else None


# -- one message -> the desk's ticks ---------------------------------------------------------------------------

def _ltpc(tick: dict, f: dict | None) -> None:
    if not f:
        return
    ltp, close = _double(f, 1), _double(f, 4)
    if ltp is not None:
        tick["ltp"] = ltp
    if close:
        tick["close"] = close
    ltt, ltq = _int(f, 2), _int(f, 3)
    if ltt:
        tick["last_trade"] = ltt // 1000
        tick["ts"] = ltt // 1000
    if ltq is not None:
        tick["last_qty"] = ltq


def _day_ohlc(tick: dict, f: dict | None) -> None:
    for raw in (f or {}).get(1) or []:
        bar = fields(raw)
        interval = (bar.get(1) or [b""])[-1]
        if isinstance(interval, bytes) and interval.decode("utf-8", "replace") == "1d":
            for name, number in (("open", 2), ("high", 3), ("low", 4)):
                value = _double(bar, number)
                if value is not None:
                    tick[name] = value


def _depth(tick: dict, f: dict | None) -> None:
    bids, asks = [], []
    for raw in (f or {}).get(1) or []:
        level = fields(raw)
        bids.append({"qty": _int(level, 1) or 0, "price": _double(level, 2) or 0.0, "orders": 0})
        asks.append({"qty": _int(level, 3) or 0, "price": _double(level, 4) or 0.0, "orders": 0})
    if bids or asks:
        tick["bids"], tick["asks"] = bids, asks
        tick["bid"] = next((b["price"] for b in bids if b["qty"] > 0 and b["price"] > 0), None)
        tick["ask"] = next((a["price"] for a in asks if a["qty"] > 0 and a["price"] > 0), None)


def parse_feed(key: str, feed: dict) -> dict | None:
    tick: dict = {"token": key, "index": "_INDEX|" in key}
    full = _msg(feed, 2)
    first = _msg(feed, 3)
    if full:
        market, index = _msg(full, 1), _msg(full, 2)
        if market:
            tick["mode"] = "full"
            _ltpc(tick, _msg(market, 1))
            _depth(tick, _msg(market, 2))
            _day_ohlc(tick, _msg(market, 4))
            for name, number in (("avg", 5), ("oi", 7), ("buy_qty", 9), ("sell_qty", 10)):
                value = _double(market, number)
                if value is not None:
                    tick[name] = value
            volume = _int(market, 6)
            if volume is not None:
                tick["volume"] = volume
        elif index:
            tick["mode"], tick["index"] = "full", True
            _ltpc(tick, _msg(index, 1))
            _day_ohlc(tick, _msg(index, 2))
    elif first:
        tick["mode"] = "quote"
        _ltpc(tick, _msg(first, 1))
        quote = _msg(first, 2)
        if quote:
            _depth(tick, {1: [first[2][-1]]})
        volume, oi = _int(first, 4), _double(first, 5)
        if volume is not None:
            tick["volume"] = volume
        if oi is not None:
            tick["oi"] = oi
    else:
        ltpc = _msg(feed, 1)
        if not ltpc:
            return None
        tick["mode"] = "ltp"
        _ltpc(tick, ltpc)
    if "ltp" not in tick:
        return None
    close = tick.get("close") or 0
    if close > 0 and tick["ltp"] > 0:
        tick["change"] = round(tick["ltp"] - close, 4)
        tick["change_pct"] = round((tick["ltp"] / close - 1) * 100, 4)
    return tick


def parse_message(message: bytes) -> list[dict]:
    """The ticks in one FeedResponse; [] for market_info, heartbeats or anything unreadable."""
    try:
        top = fields(message)
        out = []
        for raw in top.get(2) or []:
            entry = fields(raw)
            key = (entry.get(1) or [b""])[-1]
            value = (entry.get(2) or [None])[-1]
            if not isinstance(key, bytes) or not isinstance(value, bytes):
                continue
            tick = parse_feed(key.decode("utf-8", "replace"), fields(value))
            if tick:
                out.append(tick)
        return out
    except (ValueError, struct.error):
        return []


def request(method: str, keys: list[str], mode: str | None = MODE) -> bytes:
    data: dict = {"instrumentKeys": list(keys)}
    if mode:
        data["mode"] = mode
    return json.dumps({"guid": uuid.uuid4().hex, "method": method, "data": data}).encode("utf-8")


# -- the feed as KiteStream uses it --------------------------------------------------------------------------

class UpstoxFeed:
    """How :class:`desk.livefeed.KiteStream` talks to Upstox. ``kite`` is the desk's broker switch."""

    name, label = "upstox", "Upstox"
    max_instruments = MAX_INSTRUMENTS
    merge = True                      # an update may carry only some fields: keep the rest from the last tick

    @staticmethod
    def adapter(kite):
        return getattr(kite, "active", kite)

    def credentials(self, kite):
        broker = self.adapter(kite)
        if not getattr(broker, "connected", False) or not getattr(broker, "token", None):
            return None
        return broker.token

    def unavailable(self, kite) -> str:
        broker = self.adapter(kite)
        if not getattr(broker, "connected", False):
            return "Connect Upstox on the Trade tab to start live prices."
        return "Log in to Upstox (Trade tab) to start live prices. One login lasts until 3:30 AM."

    def url(self, kite, creds) -> str:
        return self.adapter(kite).stream_url()

    def resolve(self, kite, key: str):
        row = None
        try:
            row = self.adapter(kite).instrument(key)
        except KiteError:
            return None
        token = str((row or {}).get("instrument_token") or "")
        return token or None

    def subscribe(self, socket, add: list, drop: list) -> None:
        if drop:
            socket.send(request("unsub", drop, None))
        if add:
            socket.send(request("sub", add))

    def ticks(self, message: bytes) -> list[dict]:
        return parse_message(message)


__all__ = ["UpstoxFeed", "parse_message", "parse_feed", "fields", "request"]
