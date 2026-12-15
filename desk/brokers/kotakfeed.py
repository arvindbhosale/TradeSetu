"""Kotak Neo's live market data feed (SFeed, ``native_batch``) for :class:`desk.livefeed.KiteStream`.

Read from Kotak's official ``kotakneoapi`` 3.0 SDK (``neo_api_client/websocket/feed``):

* Connect to the feed address of the account's data centre (found at sign-in; default
  ``wss://sfeed.kotaksecurities.com/apifeed``) and send one JSON frame: ``{"user": UCC, "auth": sid, "format":
  "native_batch", ...}``. Kotak answers with a JSON frame (``message_code`` 1117 or 1119) that lists each exchange's
  price divider (100 unless it says otherwise).
* Subscribe with JSON frames: ``{"event": "subscribeScrips" | "subscribeDepth" | "subscribeIndices", "inputtoken":
  "nse_cm|11536,nse_fo|43210"}``; the same with ``unsubscribe...`` to drop. Indices go by name (``nse_cm|Nifty 50``).
* Prices come as little-endian binary batches. Each packet starts with its length (uint16) and a 9-byte header
  ``<HHbBBBB`` (length, message code, exchange id, level, auction flag, sequence, bitmask). Code 7207 is an index;
  levels 2, 4, 8 and 16 are a "market picture" (LTP, OHLC, volume, OI, totals) followed by depth rows ``<qii``
  (quantity, price, orders). Prices are divided by the exchange's divider, change % by 100.
* No heartbeat from Kotak: the WebSocket's own ping keeps the line open.
"""

from __future__ import annotations

import json
import struct
import time

from ..kite import KiteError

DEFAULT_URL = "wss://sfeed.kotaksecurities.com/apifeed"
MAX_INSTRUMENTS = 1500              # Kotak allows 3000 subscriptions; each contract takes two (prices + depth)
AUTH_CODES = (1117, 1119)
EXCHANGES = {1: "nse_cm", 2: "nse_fo", 3: "cde_fo", 4: "nse_com", 5: "bse_cm", 6: "bse_fo", 7: "bse_cd",
             8: "bse_co", 9: "mcx_fo", 10: "ncd_co"}
EXCHANGE_IDS = {v: k for k, v in EXCHANGES.items()}
INDEX_CODE = 7207

_HEADER = struct.Struct("<HHbBBBB")
_U16 = struct.Struct("<H")
_INDEX = struct.Struct("<IiiiiiQiiidBi21s")
_MINI = struct.Struct("<IqIqIiiIBI")
_PICTURE = struct.Struct("<IqqqqqIIIIIqIIIIhiIdiIIIIIBI")
_PICTURE_END = 144
_DEPTH = struct.Struct("<qii")


def split_batch(frame: bytes) -> list[bytes]:
    out, at = [], 0
    while at + 2 <= len(frame):
        size = _U16.unpack_from(frame, at)[0]
        if size < _HEADER.size or at + size > len(frame):
            break
        out.append(frame[at:at + size])
        at += size
    return out


def _change(tick: dict) -> dict:
    close = tick.get("close") or 0
    if close > 0 and tick.get("ltp", 0) > 0:
        tick["change"] = round(tick["ltp"] - close, 4)
        tick["change_pct"] = round((tick["ltp"] / close - 1) * 100, 4)
    return tick


def parse_packet(packet: bytes, dividers: dict[int, float]) -> dict | None:
    """One packet as a tick: ``token`` is ``segment|exchange token`` (an index: ``segment|name``)."""
    if len(packet) < _HEADER.size:
        return None
    length, code, exchange_id, level, _auction, _seq, _bits = _HEADER.unpack_from(packet, 0)
    segment = EXCHANGES.get(exchange_id)
    if segment is None:
        return None
    div = float(dividers.get(exchange_id) or 100)
    try:
        if code == INDEX_CODE:
            (token, open_, close, high, low, value, _ltt, _yh, _yl, _chg, _mcap, _prec, _mult,
             name) = _INDEX.unpack_from(packet, _HEADER.size)
            name = name.split(b"\x00", 1)[0].decode("utf-8", "replace").strip()
            return _change({"token": f"{segment}|{name}", "exchange_token": f"{segment}|{token}", "index": True,
                            "mode": "full", "ltp": value / div, "open": open_ / div, "high": high / div,
                            "low": low / div, "close": close / div, "volume": 0, "oi": 0})
        if level == 1:
            token, _ltt, ltp, _ltq, close, _pct, _chg, _lot, _prec, _mult = _MINI.unpack_from(packet, _HEADER.size)
            return _change({"token": f"{segment}|{token}", "mode": "ltp", "ltp": ltp / div, "close": close / div})
        if level not in (2, 4, 8, 16):
            return None
        (token, total_buy, total_sell, volume, _ltt, _lut, open_, close, high, low, ltp, ltq, avg, _ind_close,
         buy_n, sell_n, _status, _pct, oi, _value, _chg, upper, lower, _yh, _yl, _lot, _prec,
         _mult) = _PICTURE.unpack_from(packet, _HEADER.size)
    except struct.error:
        return None
    tick = {"token": f"{segment}|{token}", "mode": "full", "ltp": ltp / div, "open": open_ / div, "high": high / div,
            "low": low / div, "close": close / div, "volume": volume, "oi": oi, "last_qty": ltq,
            "avg": avg / div, "buy_qty": total_buy, "sell_qty": total_sell,
            "upper_circuit": upper / div, "lower_circuit": lower / div}
    if level == 4:
        buy_n = sell_n = 1
    bids, asks, at, end = [], [], _PICTURE_END, min(length, len(packet))
    for i in range(buy_n + sell_n):
        if at + _DEPTH.size > end:
            break
        qty, price, orders = _DEPTH.unpack_from(packet, at)
        (bids if i < buy_n else asks).append({"price": price / div, "qty": qty, "orders": orders})
        at += _DEPTH.size
    if bids or asks:
        tick["bids"], tick["asks"] = bids, asks
        tick["bid"] = next((b["price"] for b in bids if b["qty"] > 0 and b["price"] > 0), None)
        tick["ask"] = next((a["price"] for a in asks if a["qty"] > 0 and a["price"] > 0), None)
    return _change(tick)


class KotakFeed:
    """How :class:`desk.livefeed.KiteStream` talks to Kotak Neo. ``kite`` is the desk's broker switch."""

    name, label = "kotak", "Kotak Neo"
    max_instruments = MAX_INSTRUMENTS
    merge = True                       # depth and price packets arrive apart: keep the rest from the last tick
    quiet_seconds = 120                # Kotak sends nothing between trades (no heartbeat); pings catch a dead line

    def __init__(self):
        self.dividers: dict[int, float] = {}
        self._indices: dict[str, str] = {}      # "nse_cm|nifty 50" -> the key subscribed ("nse_cm|Nifty 50")

    @staticmethod
    def adapter(kite):
        return getattr(kite, "active", kite)

    def credentials(self, kite):
        broker = self.adapter(kite)
        if not getattr(broker, "connected", False) or not getattr(broker, "token", None) or not getattr(broker, "sid", None):
            return None
        return broker.creds.get("ucc"), broker.sid, getattr(broker, "feed_url", None) or DEFAULT_URL

    def unavailable(self, kite) -> str:
        broker = self.adapter(kite)
        if not getattr(broker, "connected", False):
            return "Connect Kotak Neo on the Trade tab to start live prices."
        return "Sign in to Kotak Neo (Trade tab) to start live prices. One sign-in lasts until midnight."

    def url(self, kite, creds) -> str:
        url = str(creds[2])
        return "wss://" + url.split("://", 1)[1] if url.startswith("https://") else url

    def on_connect(self, socket, kite, creds) -> None:
        """Sign the new connection in and read each exchange's price divider."""
        socket.send(json.dumps({
            "user": creds[0], "auth": creds[1], "format": "native_batch", "source": "NEOTRADEAPI", "platform": "Web",
            "version": "1.2.3", "sdk_version": 2, "sdk_date": "2026-08-07T09:41:17.667Z",
            "conn_req_time": int(time.time() * 1000), "sessionValidation": False}))
        for _ in range(10):
            raw = socket.recv(10.0)
            if isinstance(raw, (bytes, bytearray)):
                continue
            data = json.loads(raw) if raw else {}
            if not isinstance(data, dict) or data.get("message_code") not in AUTH_CODES:
                raise KiteError(f"Kotak Neo refused the live feed sign-in: {str(data)[:160]}", needs_login=True)
            self.dividers = {}
            for name, info in (data.get("exchanges") or {}).items():
                if isinstance(info, dict):
                    exchange_id = info.get("value", EXCHANGE_IDS.get(name))
                    if exchange_id is not None:
                        self.dividers[int(exchange_id)] = float(info.get("divider") or 100)
            return
        raise KiteError("Kotak Neo did not answer the live feed sign-in.")

    def resolve(self, kite, key: str):
        try:
            row = self.adapter(kite).instrument(key)
        except KiteError:
            return None
        token = str((row or {}).get("instrument_token") or "")
        return token or None

    @staticmethod
    def _is_index(token: str) -> bool:
        return not token.split("|", 1)[-1].isdigit()

    def subscribe(self, socket, add: list, drop: list) -> None:
        for tokens, verb in ((drop, "unsubscribe"), (add, "subscribe")):
            if not tokens:
                continue
            indices = [t for t in tokens if self._is_index(t)]
            scrips = [t for t in tokens if not self._is_index(t)]
            for t in indices:
                if verb == "subscribe":
                    self._indices[t.lower()] = t
                else:
                    self._indices.pop(t.lower(), None)
            for start in range(0, len(scrips), 200):
                chunk = ",".join(scrips[start:start + 200])
                for event in ("Scrips", "Depth"):
                    socket.send(json.dumps({"event": f"{verb}{event}", "inputtoken": chunk}))
            if indices:
                socket.send(json.dumps({"event": f"{verb}Indices", "inputtoken": ",".join(indices)}))

    def ticks(self, message: bytes) -> list[dict]:
        out = []
        for packet in split_batch(message):
            tick = parse_packet(packet, self.dividers)
            if tick is None:
                continue
            if tick.pop("index", False):
                tick["token"] = self._indices.get(tick["token"].lower(), tick["token"])
                tick.pop("exchange_token", None)
            out.append(tick)
        return out


__all__ = ["KotakFeed", "parse_packet", "split_batch", "DEFAULT_URL"]
