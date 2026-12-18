"""Live prices from Kite's WebSocket stream (Kite Ticker), for every screen and for the desk's own watchers.

Kite pushes a price the moment a trade or quote changes, over one WebSocket (``wss://ws.kite.trade``). The desk
keeps ONE connection for everything: the index strip, the live chart, Pro Scalper's chain and its stoploss and
trigger watchers. A screen asks for the instruments it shows and the desk subscribes to them; when nothing asks
for an instrument any more it is unsubscribed. The browser never sees the Kite key: it reads the ticks from the
desk (``/api/live/stream``).

Only direct Kite Connect (your API key and secret in Settings → Broker, and today's login) can open the stream.
Kite's hosted MCP server has no stream, so the screens then keep asking for the last price every few seconds,
as before.

The binary format is Kite's (as its official clients read it): a message holds a count of packets, each packet
its length and then big-endian fields. Prices are in paise (divide by 100); currency futures use other divisors.
Packet sizes: 8 bytes = last price only, 28/32 = an index (quote/full), 44 = quote, 184 = full with 5-level depth.
A 1-byte message is a heartbeat. Text messages carry order updates and errors as JSON.

With Upstox chosen as the broker the same connection logic streams from Upstox's market data feed instead
(:class:`desk.brokers.upstoxfeed.UpstoxFeed`); screens and watchers ask for the same Kite names either way.
"""

from __future__ import annotations

import contextlib
import json
import logging
import struct
import threading
import time
from collections.abc import Callable
from urllib.parse import urlencode

logger = logging.getLogger(__name__)

WS_URL = "wss://ws.kite.trade"
MAX_PER_CONNECTION = 3000          # Kite's limit of instruments on one connection
FRESH_SECONDS = 5.0                # a price older than this is not used as "live" by the desk's own checks
IDLE_CLOSE_SECONDS = 120           # with nothing subscribed for this long, the connection is closed
SEGMENT_INDICES, SEGMENT_CDS, SEGMENT_BCD = 9, 3, 6


# -- the binary format ------------------------------------------------------------------------------------------

def _u32(buf: bytes, at: int) -> int:
    return struct.unpack_from(">I", buf, at)[0]


def _i32(buf: bytes, at: int) -> int:
    return struct.unpack_from(">i", buf, at)[0]


def _u16(buf: bytes, at: int) -> int:
    return struct.unpack_from(">H", buf, at)[0]


def split_packets(message: bytes) -> list[bytes]:
    """The packets in one binary message; [] for a heartbeat or a cut message."""
    if len(message) < 2:
        return []
    count, at, out = _u16(message, 0), 2, []
    for _ in range(count):
        if at + 2 > len(message):
            break
        size = _u16(message, at)
        packet = message[at + 2:at + 2 + size]
        if len(packet) != size:
            break
        out.append(packet)
        at += 2 + size
    return out


def parse_packet(packet: bytes) -> dict | None:
    """One instrument's tick as a dict; None for a packet size the desk does not know."""
    if len(packet) < 8:
        return None
    token = _u32(packet, 0)
    segment = token & 0xFF
    divisor = 10_000_000.0 if segment == SEGMENT_CDS else 10_000.0 if segment == SEGMENT_BCD else 100.0
    tick: dict = {"token": token, "ltp": _i32(packet, 4) / divisor, "index": segment == SEGMENT_INDICES}
    size = len(packet)
    if size == 8:
        tick["mode"] = "ltp"
        return tick
    if size in (28, 32):
        tick.update(mode="quote" if size == 28 else "full", high=_i32(packet, 8) / divisor,
                    low=_i32(packet, 12) / divisor, open=_i32(packet, 16) / divisor, close=_i32(packet, 20) / divisor)
        if size == 32:
            tick["ts"] = _u32(packet, 28)
    elif size in (44, 184):
        tick.update(mode="quote" if size == 44 else "full", last_qty=_u32(packet, 8),
                    avg=_i32(packet, 12) / divisor, volume=_u32(packet, 16), buy_qty=_u32(packet, 20),
                    sell_qty=_u32(packet, 24), open=_i32(packet, 28) / divisor, high=_i32(packet, 32) / divisor,
                    low=_i32(packet, 36) / divisor, close=_i32(packet, 40) / divisor)
        if size == 184:
            tick.update(last_trade=_u32(packet, 44), oi=_u32(packet, 48), ts=_u32(packet, 60))
            bids, asks = [], []
            for i, at in enumerate(range(64, 184, 12)):
                level = {"qty": _u32(packet, at), "price": _i32(packet, at + 4) / divisor, "orders": _u16(packet, at + 8)}
                (asks if i >= 5 else bids).append(level)
            tick["bids"], tick["asks"] = bids, asks
            best_bid = next((b["price"] for b in bids if b["qty"] > 0 and b["price"] > 0), None)
            best_ask = next((a["price"] for a in asks if a["qty"] > 0 and a["price"] > 0), None)
            tick["bid"], tick["ask"] = best_bid, best_ask
    else:
        return None
    close = tick.get("close") or 0
    if close > 0 and tick["ltp"] > 0:
        tick["change"] = round(tick["ltp"] - close, 4)
        tick["change_pct"] = round((tick["ltp"] / close - 1) * 100, 4)
    return tick


def parse_message(message: bytes) -> list[dict]:
    return [t for t in (parse_packet(p) for p in split_packets(message)) if t]


def _order(token) -> tuple:
    """Sort key for instrument tokens: Kite's are numbers, Upstox's are text."""
    return (isinstance(token, str), token)


# -- the broker the stream talks to ----------------------------------------------------------------------------

class KiteFeed:
    """How the stream talks to Kite (direct Kite Connect only)."""

    name, label = "kite", "Kite"
    max_instruments = MAX_PER_CONNECTION
    merge = False

    @staticmethod
    def _direct(kite):
        direct = getattr(kite, "direct", None)
        return direct if direct is not None and getattr(kite, "is_direct", False) else None

    def credentials(self, kite):
        direct = self._direct(kite)
        if direct is None or not direct.connected or not direct.signed_in:
            return None
        return direct.api_key, direct.token

    def unavailable(self, kite) -> str:
        if not getattr(kite, "is_direct", False):
            return ("Live streaming needs Kite Connect: save your Kite Connect API key and secret in "
                    "Settings → Broker and log in to Kite. Prices update every few seconds until then.")
        return "Log in to Kite (Trade tab) to start live prices. One login lasts until 6 AM."

    def url(self, kite, creds) -> str:
        return f"{WS_URL}?{urlencode({'api_key': creds[0], 'access_token': creds[1]})}"

    def resolve(self, kite, key: str):
        direct = self._direct(kite)
        if direct is None:
            return None
        row = None
        with contextlib.suppress(Exception):
            row = direct.instrument(key)
        token = int(row.get("instrument_token") or 0) if row else 0
        return token or None

    def subscribe(self, socket, add: list, drop: list) -> None:
        if drop:
            socket.send(json.dumps({"a": "unsubscribe", "v": drop}))
        if add:
            socket.send(json.dumps({"a": "subscribe", "v": add}))
            socket.send(json.dumps({"a": "mode", "v": ["full", add]}))

    def ticks(self, message: bytes) -> list[dict]:
        return parse_message(message)


KITE_FEED = KiteFeed()


def feed_for(kite):
    """The feed for the broker the desk uses now: Kite, or the chosen broker's own (Upstox, Kotak Neo)."""
    name = getattr(kite, "__dict__", {}).get("name", "kite")
    if name == "kite":
        return KITE_FEED
    cls = getattr(getattr(kite, "active", None), "live_feed", None)
    return cls() if cls else None


# -- one connection for the whole desk ------------------------------------------------------------------------

class Listener:
    """One screen or watcher's view of the stream: the instruments it wants, and which changed since it looked."""

    def __init__(self, stream: KiteStream, keys: list[str]):
        self.stream = stream
        self.keys: set[str] = set()
        self.changed: set[str] = set()
        self.event = threading.Event()
        self.closed = False
        self.set_keys(keys)

    def set_keys(self, keys) -> None:
        self.stream._listen(self, {str(k).strip().upper() for k in keys if str(k).strip()})

    def take(self) -> dict[str, dict]:
        """The latest tick of each instrument that changed since the last take."""
        with self.stream._lock:
            keys, self.changed = self.changed, set()
            self.event.clear()
            return {k: dict(self.stream._latest[self.stream._token_of[k]]) for k in keys
                    if k in self.stream._token_of and self.stream._token_of[k] in self.stream._latest}

    def snapshot(self) -> dict[str, dict]:
        with self.stream._lock:
            return {k: dict(self.stream._latest[t]) for k in self.keys
                    if (t := self.stream._token_of.get(k)) is not None and t in self.stream._latest}

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.stream._listen(self, set())


class KiteStream:
    """The desk's one Kite WebSocket. ``connect`` opens a socket (tests pass a fake): it takes the URL and returns
    an object with ``send(text)``, ``recv(timeout)`` (bytes, text, or raises TimeoutError) and ``close()``."""

    def __init__(self, kite, connect: Callable | None = None, clock: Callable[[], float] = time.time):
        self.kite = kite
        self._connect = connect or _websocket_connect
        self._clock = clock
        self._lock = threading.RLock()
        self._listeners: set[Listener] = set()
        self._token_of: dict[str, int | str] = {}    # "NSE:NIFTY 50" -> 256265 (Upstox: "NSE_INDEX|Nifty 50")
        self._key_of: dict[int | str, str] = {}
        self._feed = None                            # the broker feed the maps above belong to
        self._unknown: dict[str, str] = {}           # keys Kite does not list, with the reason
        self._latest: dict[int, dict] = {}
        self._subscribed: set[int] = set()
        self._wanted: set[int] = set()
        self._tick_hooks: list[Callable[[str, dict], None]] = []
        self._order_hooks: list[Callable[[dict], None]] = []
        self._thread: threading.Thread | None = None
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._socket = None
        self._socket_feed = KITE_FEED                # the feed the open socket speaks
        self.state = "off"                           # off / connecting / live / error
        self.reason = ""
        self.since: float | None = None
        self.ticks = 0
        self.last_tick: float | None = None
        self._idle_since: float | None = None

    # -- who can stream --------------------------------------------------------------------------------------
    def feed(self):
        """The broker feed in use. When the broker changes, what was known about the old one is dropped."""
        feed = feed_for(self.kite)
        with self._lock:
            if self._feed is not None and (feed is None or feed.name != self._feed.name):
                self._token_of, self._key_of, self._unknown, self._latest = {}, {}, {}, {}
                self._subscribed, self._wanted = set(), set()
                for item in self._listeners:
                    item.changed = set()
            self._feed = feed
        return feed

    def _credentials(self):
        feed = self.feed()
        return feed.credentials(self.kite) if feed else None

    def available(self) -> tuple[bool, str]:
        feed = self.feed()
        if feed is None:
            label = getattr(self.kite, "status", lambda: {})().get("broker_label") or "This broker"
            return False, f"{label} has no live stream in TradeSetu. Prices update every few seconds."
        if feed.credentials(self.kite) is None:
            return False, feed.unavailable(self.kite)
        return True, ""

    # -- instruments ------------------------------------------------------------------------------------------
    def _resolve(self, key: str):
        if key in self._token_of:
            return self._token_of[key]
        if key in self._unknown:
            return None
        feed = self.feed()
        if feed is None or feed.credentials(self.kite) is None:
            return None
        token = feed.resolve(self.kite, key)
        if not token:
            self._unknown[key] = f"{feed.label} does not list this instrument"
            return None
        self._token_of[key] = token
        self._key_of[token] = key
        return token

    def _listen(self, listener: Listener, keys: set[str]) -> None:
        with self._lock:
            if keys:
                self._listeners.add(listener)
            else:
                self._listeners.discard(listener)
            listener.keys = keys
            self._rewire()
            # Whatever is already known is handed over at once, so a screen opened mid-session is not blank.
            listener.changed = {k for k in keys if self._token_of.get(k) in self._latest}
            if listener.changed:
                listener.event.set()
        self._ensure_thread()
        self._wake.set()

    def _rewire(self) -> None:
        """Resolve every key the screens want (again, after a login or a change of broker) and what to subscribe."""
        with self._lock:
            for item in list(self._listeners):
                for key in item.keys:
                    self._resolve(key)
            self._wanted = {self._token_of[k] for item in self._listeners for k in item.keys if k in self._token_of}
            cap = self._feed.max_instruments if self._feed else MAX_PER_CONNECTION
            if len(self._wanted) > cap:
                self._wanted = set(sorted(self._wanted, key=_order)[:cap])

    def listen(self, keys) -> Listener:
        return Listener(self, list(keys))

    def on_tick(self, hook: Callable[[str, dict], None]) -> None:
        """``hook(key, tick)`` for every tick, on the stream's thread: it must return quickly."""
        self._tick_hooks.append(hook)

    def on_order(self, hook: Callable[[dict], None]) -> None:
        """``hook(order)`` for every order update Kite pushes for this account."""
        self._order_hooks.append(hook)

    def unknown(self, keys) -> dict[str, str]:
        with self._lock:
            return {k: self._unknown[k] for k in keys if k in self._unknown}

    # -- prices for the desk's own use ------------------------------------------------------------------------
    def latest(self, key: str, max_age: float | None = FRESH_SECONDS) -> dict | None:
        """The last tick of ``key``, or None when there is none or it is older than ``max_age`` seconds while the
        stream is live. Stale ticks are still returned when the connection is down and ``max_age`` is None."""
        with self._lock:
            token = self._token_of.get(str(key).upper())
            tick = self._latest.get(token) if token is not None else None
            if tick is None:
                return None
            if max_age is not None and (self.state != "live" or self._clock() - tick["at"] > max_age):
                return None
            return dict(tick)

    def price(self, key: str, max_age: float = FRESH_SECONDS) -> float | None:
        tick = self.latest(key, max_age)
        return tick["ltp"] if tick and tick.get("ltp", 0) > 0 else None

    def status(self) -> dict:
        ok, why = self.available()
        with self._lock:
            age = round((self._clock() - self.last_tick) * 1000) if self.last_tick else None
            return {"state": self.state if ok else "off", "reason": self.reason if ok else why,
                    "instruments": len(self._subscribed), "ticks": self.ticks, "last_tick_ms": age,
                    "since": self.since}

    # -- the connection thread --------------------------------------------------------------------------------
    def _ensure_thread(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            if not self._wanted and not any(item.keys for item in self._listeners):
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="kite-stream", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        sock = self._socket
        if sock is not None:
            with contextlib.suppress(Exception):
                sock.close()
        if self._thread:
            self._thread.join(timeout=3)

    def _set(self, state: str, reason: str = "") -> None:
        with self._lock:
            if state != self.state:
                self.since = self._clock()
            self.state, self.reason = state, reason

    def _run(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            with self._lock:
                wanted = set(self._wanted)
                if not wanted:
                    self._rewire()                   # a login or a new broker may name the screens' keys now
                    wanted = set(self._wanted)
                asked = any(item.keys for item in self._listeners)
            if not wanted and asked:
                ok, why = self.available()
                self._set("off", why if not ok else "")
                self._wake.wait(10.0)
                self._wake.clear()
                continue
            if not wanted:
                self._idle_since = self._idle_since or self._clock()
                if self._clock() - self._idle_since > IDLE_CLOSE_SECONDS:
                    self._set("off", "")
                    return
                self._wake.wait(1.0)
                self._wake.clear()
                continue
            self._idle_since = None
            creds = self._credentials()
            feed = self._feed
            if creds is None or feed is None:
                ok, why = self.available()
                self._set("off", why)
                self._wake.wait(10.0)
                self._wake.clear()
                continue
            label = feed.label
            self._set("connecting", f"Connecting to {label}…")
            try:
                extra = getattr(feed, "headers", None)          # a feed that signs in on the upgrade (Sahi)
                own = getattr(feed, "open", None)               # a feed with no WebSocket of its own (Lemonn)
                url = feed.url(self.kite, creds)
                if own is not None:
                    self._socket = own(self.kite, creds)
                else:
                    self._socket = self._connect(url, headers=extra(self.kite, creds)) if extra else self._connect(url)
                self._socket_feed = feed
                hello = getattr(feed, "on_connect", None)
                if hello is not None:                # a broker that signs in on the socket itself (Kotak Neo)
                    try:
                        hello(self._socket, self.kite, creds)
                    except Exception:
                        with contextlib.suppress(Exception):
                            self._socket.close()
                        self._socket = None
                        raise
            except Exception as exc:  # noqa: BLE001 - every failure is a reason to wait and try again
                message = str(exc)
                if "403" in message or "401" in message or getattr(exc, "needs_login", False):
                    self._set("error", f"{label} refused the stream: today's login may have ended. Log in to {label} again.")
                    self._wake.wait(30.0)
                else:
                    self._set("error", f"Could not reach {label}'s stream ({message[:120]}). Retrying.")
                    self._wake.wait(backoff)
                self._wake.clear()
                backoff = min(backoff * 2, 30.0)
                continue
            backoff = 1.0
            with self._lock:
                self._subscribed = set()
            try:
                self._pump()
            except Exception as exc:  # noqa: BLE001
                if not self._stop.is_set():
                    self._set("error", f"{label}'s stream dropped ({str(exc)[:120]}). Reconnecting.")
                    logger.info("%s stream dropped: %s", label, exc)
            finally:
                with contextlib.suppress(Exception):
                    self._socket.close()
                self._socket = None
            if not self._stop.is_set():
                self._wake.wait(1.0)
                self._wake.clear()

    def _sync_subscriptions(self) -> None:
        with self._lock:
            add = sorted(self._wanted - self._subscribed, key=_order)
            drop = sorted(self._subscribed - self._wanted, key=_order)
            self._subscribed = set(self._wanted)
        if add or drop:
            self._socket_feed.subscribe(self._socket, add, drop)

    def _pump(self) -> None:
        self._set("live", "")
        last_message = self._clock()
        while not self._stop.is_set():
            with self._lock:
                if not self._wanted:
                    self._idle_since = self._idle_since or self._clock()
                    if self._clock() - self._idle_since > IDLE_CLOSE_SECONDS:
                        return
                else:
                    self._idle_since = None
            if self._credentials() is None or self._feed is None or self._feed.name != self._socket_feed.name:
                return                               # logged out or another broker: drop the connection
            self._sync_subscriptions()
            try:
                message = self._socket.recv(0.5)
            except TimeoutError:
                quiet = getattr(self._socket_feed, "quiet_seconds", 30)
                if self._clock() - last_message > quiet:
                    raise ConnectionError(f"no data from {self._socket_feed.label} for {quiet} seconds") from None
                continue
            last_message = self._clock()
            if isinstance(message, (bytes, bytearray)):
                self._on_binary(bytes(message))
            elif isinstance(message, str):
                self._on_text(message)

    def _on_binary(self, message: bytes) -> None:
        feed = getattr(self, "_socket_feed", None) or KITE_FEED
        ticks = feed.ticks(message)
        if not ticks:
            return
        now = self._clock()
        fired: list[tuple[str, dict]] = []
        with self._lock:
            for tick in ticks:
                key = self._key_of.get(tick["token"])
                if key is None:
                    continue
                old = self._latest.get(tick["token"])
                if feed.merge and old:
                    merged = {**old, **tick}
                else:
                    merged = {**old, "ltp": tick["ltp"]} if tick["mode"] == "ltp" and old else tick
                merged["at"], merged["key"] = now, key
                self._latest[tick["token"]] = merged
                self.ticks += 1
                self.last_tick = now
                for item in self._listeners:
                    if key in item.keys:
                        item.changed.add(key)
                        item.event.set()
                fired.append((key, dict(merged)))
        for key, tick in fired:
            for hook in list(self._tick_hooks):
                try:
                    hook(key, tick)
                except Exception:  # noqa: BLE001 - one watcher's bug must not stop the stream
                    logger.exception("live tick hook failed")

    def _on_text(self, message: str) -> None:
        with contextlib.suppress(ValueError):
            data = json.loads(message)
            if not isinstance(data, dict):
                return
            if data.get("type") == "order" and isinstance(data.get("data"), dict):
                for hook in list(self._order_hooks):
                    try:
                        hook(data["data"])
                    except Exception:  # noqa: BLE001
                        logger.exception("order update hook failed")
            elif data.get("type") == "error":
                self.reason = f"Kite: {str(data.get('data'))[:200]}"


class _Socket:
    def __init__(self, conn):
        self.conn = conn

    def send(self, text: str) -> None:
        self.conn.send(text)

    def recv(self, timeout: float):
        return self.conn.recv(timeout=timeout)

    def close(self) -> None:
        self.conn.close()


def _websocket_connect(url: str, headers: dict | None = None) -> _Socket:
    from websockets.sync.client import connect

    return _Socket(connect(url, open_timeout=10, close_timeout=2, max_size=2 ** 22, additional_headers=headers,
                           user_agent_header="TradeDesk-KiteStream/1"))


__all__ = ["KiteStream", "KiteFeed", "feed_for", "Listener", "parse_packet", "parse_message", "split_packets", "FRESH_SECONDS"]
