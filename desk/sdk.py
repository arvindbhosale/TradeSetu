"""A small Python client for the TradeSetu API: what a script uses to read prices and trade.

Inside a script the desk runs (Automation → Python scripts) it needs nothing::

    from desk.sdk import TradeSetu
    desk = TradeSetu()
    print(desk.quote("NSE:RELIANCE"))
    desk.buy("NSE:RELIANCE", 1, product="MIS")              # paper unless mode="live"

From your own Python, Amibroker or Excel elsewhere, give the desk's address and an API key from Automation::

    desk = TradeSetu("http://127.0.0.1:8765", "tsk_...")

Only the standard library is used, so this file also works copied on its own. Every order goes through the desk's
checks and limits; an order that needs your approval comes back with status "waiting" and an id for
``approval()``/``wait()``. A refused order raises ``TradeSetuError`` with the desk's reason.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request


class TradeSetuError(Exception):
    """The desk refused the request; the message says why."""

    def __init__(self, message: str, status: int = 0, payload: dict | None = None):
        super().__init__(message)
        self.status, self.payload = status, payload or {}


class TradeSetu:
    def __init__(self, url: str | None = None, key: str | None = None, timeout: float = 20.0):
        self.url = (url or os.environ.get("TRADESETU_URL") or "").rstrip("/")
        self.key = key or os.environ.get("TRADESETU_API_KEY") or ""
        if not self.url or not self.key:
            raise TradeSetuError("Give the desk's address and an API key (Automation → API keys), or run this "
                                 "script from the desk.")
        self.timeout = timeout

    def _call(self, method: str, path: str, params: dict | None = None, body: dict | None = None):
        url = f"{self.url}/api/v1/{path}"
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(url, data=data, method=method, headers={
            "X-API-Key": self.key, "Content-Type": "application/json", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:   # noqa: S310 - the desk's URL
                return json.loads(response.read() or b"null")
        except urllib.error.HTTPError as exc:
            try:
                payload = json.loads(exc.read() or b"{}")
            except ValueError:
                payload = {}
            raise TradeSetuError(str(payload.get("error") or f"HTTP {exc.code}"), exc.code, payload) from None
        except urllib.error.URLError as exc:
            raise TradeSetuError(f"The desk is not answering at {self.url}: {exc.reason}") from None

    # -- reading ----------------------------------------------------------------------------------------------------
    def ping(self) -> dict:
        return self._call("GET", "ping")

    def quote(self, symbol: str) -> dict:
        """{"symbol", "price", "source"} for 'NSE:RELIANCE', 'RELIANCE' or 'NFO:NIFTY26DEC24500CE'."""
        return self._call("GET", "quote", {"symbol": symbol})

    def ltp(self, symbol: str) -> float | None:
        return self.quote(symbol).get("price")

    def candles(self, symbol: str, interval: str = "5m") -> list[dict]:
        """Candles from the broker: [{"time", "open", "high", "low", "close", "volume"}], oldest first. The last
        one may still be forming."""
        return self._call("GET", "candles", {"symbol": symbol, "interval": interval})["candles"]

    def positions(self, mode: str = "paper") -> dict:
        return self._call("GET", "positions", {"mode": mode})

    def funds(self, mode: str = "paper") -> dict:
        return self._call("GET", "funds", {"mode": mode})

    def orders(self) -> list[dict]:
        """This key's (or this script's) orders from the desk's journal, newest first."""
        return self._call("GET", "orders")["orders"]

    # -- trading ----------------------------------------------------------------------------------------------------
    def order(self, action: str, symbol: str, quantity: int, price: float | None = None, product: str = "",
              mode: str = "paper", order_type: str = "LIMIT", trigger_price: float | None = None) -> dict:
        """action BUY, SELL, SHORT (intraday short sale) or COVER. No price: a limit just past the last price."""
        return self._call("POST", "order", body={"action": action, "symbol": symbol, "quantity": quantity,
                                                 "price": price, "product": product, "mode": mode,
                                                 "order_type": order_type, "trigger_price": trigger_price})

    def buy(self, symbol: str, quantity: int, price: float | None = None, product: str = "", mode: str = "paper"):
        return self.order("BUY", symbol, quantity, price, product, mode)

    def sell(self, symbol: str, quantity: int, price: float | None = None, product: str = "", mode: str = "paper"):
        return self.order("SELL", symbol, quantity, price, product, mode)

    def short(self, symbol: str, quantity: int, price: float | None = None, mode: str = "paper"):
        return self.order("SHORT", symbol, quantity, price, "MIS", mode)

    def cover(self, symbol: str, quantity: int, price: float | None = None, mode: str = "paper"):
        return self.order("COVER", symbol, quantity, price, "MIS", mode)

    def approval(self, approval_id: str) -> dict:
        return self._call("GET", f"approval/{urllib.parse.quote(approval_id)}")

    def wait(self, answer: dict, every: float = 3.0, timeout: float = 600.0) -> dict:
        """Wait for an order that needs approval to be approved, rejected or lapse; returns its final state."""
        if answer.get("status") != "waiting":
            return answer
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            state = self.approval(answer["id"])
            if state.get("status") != "waiting":
                return state
            time.sleep(every)
        return self.approval(answer["id"])
