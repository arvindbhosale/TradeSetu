"""Live prices for Lemonn, asked for every second (Lemonn's WebSocket is not out yet), for :class:`desk.livefeed.KiteStream`.

KiteStream speaks to a socket: it sends subscriptions and reads messages. Here the "socket" is a loop over Lemonn's
``/market-data/ltp`` call (up to 100 instruments a call): each read waits until the next round is due, asks for every
subscribed instrument, and hands the answers back as ticks. So screens, Pro Scalper and the desk's stoploss watchers
work unchanged; prices are at most about a second old rather than tick by tick, and there is no bid/ask in them
(quotes for an order still ask Lemonn's market depth).

Lemonn allows 200 market-data calls a minute per sign-in, shared with charts and quotes. The loop keeps itself to
about 90 a minute: one round a second for up to 100 instruments, slower above that (300 instruments: every 2 s).
"""

from __future__ import annotations

import json
import math
import threading
import time

from ..kite import KiteError

MAX_INSTRUMENTS = 300
ROUND_SECONDS = 1.0                 # one round of prices a second at most
CALLS_PER_MINUTE = 90               # this loop's share of Lemonn's 200 data calls a minute


def round_gap(instruments: int) -> float:
    calls = max(math.ceil(instruments / 100), 1)
    return max(ROUND_SECONDS, 60.0 * calls / CALLS_PER_MINUTE)


class PollSocket:
    """What KiteStream reads from: one round of Lemonn prices per ``recv``, as a JSON message of ticks."""

    def __init__(self, broker, clock=time.monotonic, sleep=None):
        self.broker = broker
        self.keys: set[str] = set()
        self.closed = False
        self._clock = clock
        self._stop = threading.Event()
        self._sleep = sleep or (lambda seconds: self._stop.wait(seconds))
        self._next = 0.0

    def send(self, message) -> None:
        change = json.loads(message) if isinstance(message, str) else message
        self.keys |= set(change.get("add") or [])
        self.keys -= set(change.get("drop") or [])

    def recv(self, timeout: float):
        if self.closed:
            raise ConnectionError("closed")
        wait = self._next - self._clock()
        if wait > timeout or not self.keys:
            self._sleep(min(timeout, max(wait, 0.0)))
            raise TimeoutError
        if wait > 0:
            self._sleep(wait)
        keys = sorted(self.keys)
        self._next = self._clock() + round_gap(len(keys))
        try:
            rows = self.broker.rows(keys)
            prices = self.broker._market("/market-data/ltp", rows) if rows else {}
        except KiteError as exc:
            if getattr(exc, "needs_login", False):
                raise ConnectionError(f"401 {exc}") from exc
            raise ConnectionError(str(exc)) from exc
        return json.dumps([tick(key, q) for key, q in prices.items()]).encode()

    def close(self) -> None:
        self.closed = True
        self._stop.set()


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def tick(key: str, q: dict) -> dict:
    """One instrument's ``/market-data/ltp`` entry as a stream tick (``token`` is the Kite name)."""
    out = {"token": key, "mode": "quote", "ltp": _num(q.get("last_price")) or 0.0}
    for field, name in (("open", "open"), ("high", "high"), ("low", "low"), ("close", "close"), ("volume", "volume"),
                        ("oi", "open_interest"), ("avg", "average_traded_price")):
        value = _num(q.get(name))
        if value is not None:
            out[field] = value
    close = out.get("close")
    if close and out["ltp"] > 0:
        out["change"] = round(out["ltp"] - close, 4)
        out["change_pct"] = round((out["ltp"] / close - 1) * 100, 4)
    return out


class LemonnFeed:
    """How :class:`desk.livefeed.KiteStream` gets Lemonn prices. ``kite`` is the desk's broker switch."""

    name, label = "lemonn", "Lemonn"
    max_instruments = MAX_INSTRUMENTS
    merge = True
    quiet_seconds = 30               # a round comes every few seconds; nothing for 30 s means Lemonn stopped answering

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
            return "Connect Lemonn on the Trade tab to start live prices."
        return "Log in to Lemonn (Trade tab) to start live prices. One login lasts the day."

    def url(self, kite, creds) -> str:
        return "lemonn-poll"

    def open(self, kite, creds):
        """The socket KiteStream reads: a price loop over Lemonn's API, not a WebSocket."""
        return PollSocket(self.adapter(kite))

    def resolve(self, kite, key: str):
        try:
            row = self.adapter(kite).instrument(key)
        except KiteError:
            return None
        return row["id"] if row else None          # the Kite name itself: the loop asks Lemonn by it

    def subscribe(self, socket, add: list, drop: list) -> None:
        socket.send({"add": add, "drop": drop})

    def ticks(self, message: bytes) -> list[dict]:
        try:
            data = json.loads(message)
        except ValueError:
            return []
        return [t for t in data if isinstance(t, dict) and t.get("ltp")] if isinstance(data, list) else []


__all__ = ["LemonnFeed", "PollSocket", "round_gap", "tick"]
