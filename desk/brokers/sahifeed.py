"""Sahi's live tick stream (``wss://direct.sahi.com/v1/stream/marketdata``) for :class:`desk.livefeed.KiteStream`.

The token goes on the WebSocket upgrade as ``Authorization: Bearer ...``. Frames both ways are binary Protobuf
(``marketdata.proto`` in Sahi's ``sahiapi`` SDK), encoded and decoded here by hand so the desk needs no Protobuf
library:

ClientMessage: 1 subscribe {1 mode, 2 instrument_ids (repeated int64)}, 2 unsubscribe {1 instrument_ids},
3 mode_change {1 mode, 2 instrument_ids}. Modes: 1 LTP, 2 QUOTE, 3 DEPTH.
ServerMessage: 1 ack, 2 ltp_tick, 3 quote_tick, 4 depth_tick, 5 error {1 code, 2 message}.
Tick: 1 instrument_id, 2 exchange_segment, 3 instrument_type, 4 last_trade_price, 5 last_trade_time (ms),
6 volume_today, 7 dpr_upper, 8 dpr_lower, 9 prev_open_interest, 10 open_interest, 11 best_buys, 12 best_sells
(DepthLevel: 1 price, 2 qty, 3 num_orders), 13 total_buy_qty, 14 total_sell_qty, 15 prev_close_price,
16 open_price, 17 high_price, 18 low_price, 19 average_price, 20 last_trade_qty. Every number is a varint and
every price is in paise. Sahi pings every 30 s and closes without a pong in 15 s; the WebSocket library answers.
Subscriptions do not survive a reconnect: the stream sends them again on each new connection.
"""

from __future__ import annotations

import logging

from ..kite import KiteError
from .upstoxfeed import fields

logger = logging.getLogger(__name__)

STREAM_URL = "wss://direct.sahi.com/v1/stream/marketdata"
MAX_INSTRUMENTS = 1000             # Sahi's default per connection
MODE_DEPTH = 3
BATCH = 500


def _varint(value: int) -> bytes:
    value &= (1 << 64) - 1                       # int64: negatives as two's complement, ten bytes
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _field(number: int, payload: bytes) -> bytes:
    return _varint(number << 3 | 2) + _varint(len(payload)) + payload


def _ids(number: int, ids: list[int]) -> bytes:
    return _field(number, b"".join(_varint(int(i)) for i in ids))        # packed repeated int64


def subscribe(ids: list[int], mode: int = MODE_DEPTH) -> bytes:
    return _field(1, _varint(1 << 3 | 0) + _varint(mode) + _ids(2, ids))


def unsubscribe(ids: list[int]) -> bytes:
    return _field(2, _ids(1, ids))


def _int(f: dict, number: int, default=None):
    values = f.get(number)
    if not values or not isinstance(values[-1], int):
        return default
    value = values[-1]
    return value - (1 << 64) if value >= 1 << 63 else value


def _depth(raws) -> list[dict]:
    rows = []
    for raw in raws or []:
        d = fields(raw)
        rows.append({"price": (_int(d, 1, 0) or 0) / 100, "qty": _int(d, 2, 0) or 0, "orders": _int(d, 3, 0) or 0})
    return rows


def parse_message(message: bytes) -> list[dict]:
    """One ServerMessage as ticks (``token`` is Sahi's instrument id as text). Acks and errors give none (an error
    leaves the connection open, so it is only logged)."""
    try:
        top = fields(message)
    except ValueError:
        return []
    if 5 in top:
        err = fields(top[5][-1])
        text = " ".join(v[-1].decode("utf-8", "replace") for k, v in sorted(err.items()) if isinstance(v[-1], bytes))
        logger.warning("Sahi's stream: %s", text[:200])
        return []
    for number, mode in ((4, "full"), (3, "quote"), (2, "ltp")):
        if number not in top:
            continue
        f = fields(top[number][-1])
        token = _int(f, 1)
        if token is None:
            return []
        tick = {"token": str(token), "mode": mode, "ltp": (_int(f, 4, 0) or 0) / 100}
        if mode != "ltp":
            close = (_int(f, 15, 0) or 0) / 100
            tick.update(close=close, open=(_int(f, 16, 0) or 0) / 100, high=(_int(f, 17, 0) or 0) / 100,
                        low=(_int(f, 18, 0) or 0) / 100, volume=_int(f, 6, 0), oi=_int(f, 10, 0) or 0,
                        avg=(_int(f, 19, 0) or 0) / 100, last_qty=_int(f, 20, 0), buy_qty=_int(f, 13, 0),
                        sell_qty=_int(f, 14, 0), upper_circuit=(_int(f, 7, 0) or 0) / 100,
                        lower_circuit=(_int(f, 8, 0) or 0) / 100)
            if close > 0 and tick["ltp"] > 0:
                tick["change"] = round(tick["ltp"] - close, 4)
                tick["change_pct"] = round((tick["ltp"] / close - 1) * 100, 4)
        if mode == "full":
            bids, asks = _depth(f.get(11)), _depth(f.get(12))
            tick["bids"], tick["asks"] = bids, asks
            tick["bid"] = next((b["price"] for b in bids if b["qty"] > 0 and b["price"] > 0), None)
            tick["ask"] = next((a["price"] for a in asks if a["qty"] > 0 and a["price"] > 0), None)
        return [tick]
    return []


class SahiFeed:
    """How :class:`desk.livefeed.KiteStream` talks to Sahi. ``kite`` is the desk's broker switch."""

    name, label = "sahi", "Sahi"
    max_instruments = MAX_INSTRUMENTS
    merge = True                      # an LTP tick keeps the depth of the last full tick
    quiet_seconds = 120               # nothing between trades; Sahi's pings keep the line checked

    @staticmethod
    def adapter(kite):
        return getattr(kite, "active", kite)

    def credentials(self, kite):
        broker = self.adapter(kite)
        if not getattr(broker, "connected", False) or not getattr(broker, "token", None):
            return None
        return broker.token

    def unavailable(self, kite) -> str:
        if not getattr(self.adapter(kite), "connected", False):
            return "Connect Sahi on the Trade tab to start live prices."
        return "Sign in to Sahi (Trade tab) to start live prices. One sign-in lasts until 6 AM."

    def url(self, kite, creds) -> str:
        return STREAM_URL

    def headers(self, kite, creds) -> dict:
        return {"Authorization": f"Bearer {creds}"}

    def resolve(self, kite, key: str):
        try:
            row = self.adapter(kite).instrument(key)
        except KiteError:
            return None
        token = str((row or {}).get("instrument_token") or "")
        return token if token.isdigit() else None

    def subscribe(self, socket, add: list, drop: list) -> None:
        for start in range(0, len(drop), BATCH):
            socket.send(unsubscribe([int(t) for t in drop[start:start + BATCH]]))
        for start in range(0, len(add), BATCH):
            socket.send(subscribe([int(t) for t in add[start:start + BATCH]]))

    def ticks(self, message: bytes) -> list[dict]:
        return parse_message(message)


__all__ = ["SahiFeed", "parse_message", "subscribe", "unsubscribe", "STREAM_URL"]
