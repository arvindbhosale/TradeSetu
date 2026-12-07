"""Delta Exchange India: the REST calls the crypto algos need (market data, wallet, position, orders).

India's API is its own (``api.india.delta.exchange``); keys made on Delta Global or on the demo account do not work
against it (the demo account's keys work against the India testnet only). Futures are quoted in US dollars and
margined and settled in rupees: the wallet holds the deposit as USD, credited from INR at Delta's rate, and the app
shows Delta's rupee rate (Settings) next to every dollar amount.

Every private call is signed: ``HMAC-SHA256(secret, method + timestamp + path + query + body)``, hex, with the
timestamp in seconds. Delta refuses a signature older than 5 seconds, so the computer's clock must be right, and
refuses a key used from an IP address the key does not list (``ip_not_whitelisted_for_api_key``).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import threading
import time
import urllib.parse
from collections.abc import Callable
from datetime import UTC, datetime

import pandas as pd

PRODUCTION = "https://api.india.delta.exchange"
TESTNET = "https://cdn-ind.testnet.deltaex.org"
USER_AGENT = "tradesetu-delta"
# Candle sizes Delta serves, in minutes.
RESOLUTIONS = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "2h": 120, "4h": 240, "1d": 1440}
MAX_CANDLES = 2000                     # Delta answers at most this many candles a request
IST_OFFSET = pd.Timedelta(hours=5, minutes=30)
PRODUCT_SECONDS = 3600
# Listed first in the contract picker: Bitcoin, Ether, and the two gold tokens (1 contract = 0.001 troy ounce).
FEATURED = ("BTCUSD", "ETHUSD", "XAUTUSD", "PAXGUSD")                 # contract details are read again after this long

Transport = Callable[[str, str, dict, str], tuple[int, object]]


class DeltaError(Exception):
    """A Delta call that failed. ``code`` is Delta's error code when it sent one."""

    def __init__(self, message: str, code: str = "", status: int = 0):
        super().__init__(message)
        self.code, self.status = code, status


def _httpx_transport(method: str, url: str, headers: dict, body: str) -> tuple[int, object]:
    import httpx

    response = httpx.request(method, url, headers=headers, content=body.encode() if body else None, timeout=10)
    try:
        payload = response.json()
    except ValueError:
        payload = None
    return response.status_code, payload


def query_string(query: dict | None) -> str:
    if not query:
        return ""
    return "?" + "&".join(f"{k}={urllib.parse.quote_plus(str(v))}" for k, v in query.items())


def body_string(body: dict | None) -> str:
    return "" if body is None else json.dumps(body, separators=(",", ":"))


def signature(secret: str, method: str, timestamp: str, path: str, query: str, body: str) -> str:
    return hmac.new(secret.encode(), (method + timestamp + path + query + body).encode(), hashlib.sha256).hexdigest()


def explain(code: str, error: object, status: int) -> str:
    """Delta's error in plain words."""
    context = error.get("context") if isinstance(error, dict) else None
    if code == "ip_not_whitelisted_for_api_key":
        found = re.search(r"\b\d{1,3}(?:\.\d{1,3}){3}\b|\b[0-9a-fA-F:]{6,}:[0-9a-fA-F]+\b", json.dumps(context or ""))
        where = f" ({found.group(0)})" if found else ""
        return (f"Delta refused the key from this computer's IP address{where}. Add that IP to the key's whitelist on "
                f"Delta Exchange → API Management.")
    if code in ("invalid_api_key", "UnauthorizedApiAccess", "unauthorized"):
        return ("Delta does not accept this API key. Check that it was made on Delta Exchange India (not Global), "
                "for the right account (live or demo), and that the key and secret are saved in Settings.")
    if code == "SignatureExpired" or (isinstance(error, str) and error == "SignatureExpired"):
        return "Delta says the request's time stamp is old: set this computer's clock to the right time (sync it)."
    if code == "insufficient_margin":
        return "Not enough money in the Delta wallet for this order's margin."
    if code in ("ip_blocked_for_api_key", "forbidden"):
        return "The key has no Trading permission. Turn on Trading for it on Delta Exchange → API Management."
    if status == 429:
        return "Delta's rate limit is reached. It is tried again shortly."
    return f"Delta: {code or error or f'HTTP {status}'}"


class DeltaClient:
    """Delta India's REST API. ``transport(method, url, headers, body)`` -> (HTTP status, JSON) is replaceable."""

    def __init__(self, api_key: str = "", api_secret: str = "", testnet: bool = False,
                 transport: Transport | None = None, clock: Callable[[], float] = time.time):
        self.api_key, self.api_secret, self.testnet = api_key.strip(), api_secret.strip(), bool(testnet)
        self.base = TESTNET if testnet else PRODUCTION
        self._send = transport or _httpx_transport
        self._clock = clock
        self._lock = threading.Lock()
        self._products: dict[str, tuple[float, dict]] = {}

    @property
    def has_keys(self) -> bool:
        return bool(self.api_key and self.api_secret)

    def request(self, method: str, path: str, query: dict | None = None, body: dict | None = None,
                auth: bool = False):
        qs, payload = query_string(query), body_string(body)
        headers = {"User-Agent": USER_AGENT, "Content-Type": "application/json", "Accept": "application/json"}
        if auth:
            if not self.has_keys:
                raise DeltaError("Save the Delta API key and secret in Settings first.", "no_keys")
            stamp = str(int(self._clock()))
            headers.update({"api-key": self.api_key, "timestamp": stamp,
                            "signature": signature(self.api_secret, method, stamp, path, qs, payload)})
        try:
            status, data = self._send(method, self.base + path + qs, headers, payload)
        except Exception as exc:  # noqa: BLE001 - any network failure is the same thing to the caller
            raise DeltaError(f"Delta did not answer: {type(exc).__name__}: {exc}", "network") from exc
        if isinstance(data, dict) and data.get("success") is True:
            return data.get("result")
        error = data.get("error") if isinstance(data, dict) else None
        code = (error.get("code") if isinstance(error, dict) else error) or ""
        raise DeltaError(explain(str(code), error, status), str(code), status)

    # -- market data (no key) ----------------------------------------------------------------------

    def product(self, symbol: str) -> dict:
        """A contract's details: id, contract value (coins per contract), tick size, type, state."""
        symbol = symbol.upper()
        with self._lock:
            cached = self._products.get(symbol)
        if cached and self._clock() - cached[0] < PRODUCT_SECONDS:
            return cached[1]
        raw = self.request("GET", f"/v2/products/{urllib.parse.quote(symbol)}")
        if not isinstance(raw, dict) or "id" not in raw:
            raise DeltaError(f"Delta has no contract {symbol}.", "no_product")
        out = {"id": int(raw["id"]), "symbol": raw.get("symbol", symbol),
               "contract_value": float(raw.get("contract_value") or 0), "tick_size": float(raw.get("tick_size") or 0),
               "contract_type": raw.get("contract_type", ""), "state": raw.get("state", ""),
               "trading_status": raw.get("trading_status", ""), "description": raw.get("description", ""),
               "taker_fee": float(raw.get("taker_commission_rate") or 0.0005),
               "max_leverage": _max_leverage(raw), "underlying": (raw.get("underlying_asset") or {}).get("symbol", ""),
               "strike": _num(raw.get("strike_price")),
               "premium_fee_cap": _num((raw.get("product_specs") or {}).get("premium_commission_rate"))}
        if out["contract_value"] <= 0 or out["tick_size"] <= 0:
            raise DeltaError(f"Delta sent no contract size for {symbol}.", "bad_product")
        with self._lock:
            self._products[symbol] = (self._clock(), out)
        return out

    def perpetuals(self) -> list[dict]:
        """Live perpetual futures, most traded first."""
        rows = self.request("GET", "/v2/tickers", {"contract_types": "perpetual_futures"}) or []
        out = [{"symbol": r.get("symbol"), "description": r.get("description", ""),
                "price": _num(r.get("mark_price") or r.get("close")), "turnover_usd": _num(r.get("turnover_usd")) or 0}
               for r in rows if r.get("symbol")]
        return sorted(out, key=lambda r: (FEATURED.index(r["symbol"]) if r["symbol"] in FEATURED else len(FEATURED),
                                          -r["turnover_usd"]))

    def option_tickers(self, underlying: str, expiry: str | None = None) -> list[dict]:
        """Every live call and put on ``underlying`` (BTC, ETH), or one expiry's (``expiry`` as DD-MM-YYYY)."""
        query = {"contract_types": "call_options,put_options", "underlying_asset_symbols": underlying.upper()}
        if expiry:
            query["expiry_date"] = expiry
        return self.request("GET", "/v2/tickers", query) or []

    def ticker(self, symbol: str) -> dict:
        return self.request("GET", f"/v2/tickers/{urllib.parse.quote(symbol.upper())}") or {}

    def price(self, symbol: str) -> float:
        """The mark price (Delta's fair price; stoplosses and liquidation use it)."""
        raw = self.request("GET", f"/v2/tickers/{urllib.parse.quote(symbol.upper())}") or {}
        value = _num(raw.get("mark_price")) or _num(raw.get("close"))
        if not value:
            raise DeltaError(f"Delta sent no price for {symbol}.", "no_price")
        return value

    def candles(self, symbol: str, interval: str, bars: int, now: float | None = None) -> pd.DataFrame:
        """The last ``bars`` candles (the forming one included), indexed by start time in IST, oldest first."""
        if interval not in RESOLUTIONS:
            raise DeltaError(f"Delta has no {interval} candles.", "bad_interval")
        step = RESOLUTIONS[interval] * 60
        end = int(now if now is not None else self._clock())
        start = end - step * min(bars, MAX_CANDLES)
        rows = self.request("GET", "/v2/history/candles",
                            {"resolution": interval, "symbol": symbol.upper(), "start": start, "end": end}) or []
        if not rows:
            raise DeltaError(f"Delta sent no {interval} candles for {symbol}.", "no_candles")
        return _frame(rows)

    def candles_range(self, symbol: str, interval: str, start: float, end: float, limit: int = 60_000) -> pd.DataFrame:
        """Candles from ``start`` to ``end`` (UTC seconds), paged 2,000 at a time, oldest first, IST index."""
        if interval not in RESOLUTIONS:
            raise DeltaError(f"Delta has no {interval} candles.", "bad_interval")
        step = RESOLUTIONS[interval] * 60
        if (end - start) / step > limit:
            raise DeltaError(f"That is more than {limit:,} {interval} candles. Pick a shorter period or bigger candles.",
                             "too_many")
        frames, cursor, end = [], int(start), int(end)
        while cursor < end:
            stop = min(end, cursor + step * MAX_CANDLES)
            rows = self.request("GET", "/v2/history/candles", {"resolution": interval, "symbol": symbol.upper(),
                                                               "start": cursor, "end": stop}) or []
            if rows:
                frames.append(_frame(rows))
            cursor = stop
        if not frames:
            raise DeltaError(f"Delta has no {interval} candles for {symbol} in that period.", "no_candles")
        frame = pd.concat(frames)
        return frame[~frame.index.duplicated(keep="last")].sort_index()

    # -- account (signed) -------------------------------------------------------------------------

    def wallet(self) -> dict:
        """The USD wallet (Delta India keeps the rupee deposit in it): balance, available, blocked margin."""
        rows = self.request("GET", "/v2/wallet/balances", auth=True) or []
        usd = next((r for r in rows if r.get("asset_symbol") == "USD"), None) or (rows[0] if rows else {})
        return {"asset": usd.get("asset_symbol", "USD"), "balance": _num(usd.get("balance")) or 0.0,
                "available": _num(usd.get("available_balance")) or 0.0,
                "margin": (_num(usd.get("position_margin")) or 0.0) + (_num(usd.get("order_margin")) or 0.0)}

    def position(self, product_id: int) -> dict:
        """The account's position in one contract: size in contracts (negative short) and entry price."""
        raw = self.request("GET", "/v2/positions", {"product_id": product_id}, auth=True) or {}
        return {"size": int(raw.get("size") or 0), "entry_price": _num(raw.get("entry_price"))}

    def set_leverage(self, product_id: int, leverage: int) -> None:
        self.request("POST", f"/v2/products/{product_id}/orders/leverage", body={"leverage": str(leverage)},
                     auth=True)

    def market_order(self, product_id: int, side: str, size: int, client_id: str, reduce_only: bool = False) -> dict:
        raw = self.request("POST", "/v2/orders", body={
            "product_id": product_id, "size": int(size), "side": side, "order_type": "market_order",
            "reduce_only": bool(reduce_only), "client_order_id": client_id[:32]}, auth=True) or {}
        return {"id": raw.get("id"), "state": raw.get("state", ""), "unfilled": int(raw.get("unfilled_size") or 0),
                "average_price": _num(raw.get("average_fill_price"))}

    def limit_order(self, product_id: int, side: str, size: int, price: float, client_id: str,
                    reduce_only: bool = False) -> dict:
        """A limit order that fills what it can at once and cancels the rest (immediate or cancel): for options,
        whose order books are thin, so a market order could fill far from the price shown."""
        raw = self.request("POST", "/v2/orders", body={
            "product_id": product_id, "size": int(size), "side": side, "order_type": "limit_order",
            "limit_price": _price_text(price), "time_in_force": "ioc", "reduce_only": bool(reduce_only),
            "client_order_id": client_id[:32]}, auth=True) or {}
        return {"id": raw.get("id"), "state": raw.get("state", ""), "unfilled": int(raw.get("unfilled_size") or 0),
                "size": int(raw.get("size") or size), "average_price": _num(raw.get("average_fill_price"))}

    def bracket(self, product_id: int, stop: float | None, target: float | None) -> None:
        """Stoploss and target for the whole position, held by Delta (market orders when triggered, on the mark
        price). Replaces any bracket the position had."""
        body: dict = {"product_id": product_id, "bracket_stop_trigger_method": "mark_price"}
        if stop:
            body["stop_loss_order"] = {"order_type": "market_order", "stop_price": _price_text(stop)}
        if target:
            body["take_profit_order"] = {"order_type": "market_order", "stop_price": _price_text(target)}
        if len(body) > 2:
            self.request("POST", "/v2/orders/bracket", body=body, auth=True)

    def cancel_stops(self, product_id: int) -> None:
        """Cancel the contract's stoploss/target orders (left over once the position is closed)."""
        self.request("DELETE", "/v2/orders/all", body={"product_id": product_id, "cancel_limit_orders": False,
                                                       "cancel_stop_orders": True, "cancel_reduce_only_orders": True},
                     auth=True)

    def positions(self) -> list[dict]:
        """Every open position on the account (Delta says these can lag up to 10 seconds)."""
        rows = self.request("GET", "/v2/positions/margined", auth=True) or []
        return [{"symbol": r.get("product_symbol") or (r.get("product") or {}).get("symbol", ""),
                 "product_id": r.get("product_id"), "size": int(float(r.get("size") or 0)),
                 "entry_price": _num(r.get("entry_price")), "margin": _num(r.get("margin")) or 0.0,
                 "liquidation_price": _num(r.get("liquidation_price")),
                 "contract_value": _num((r.get("product") or {}).get("contract_value")) or 0.0,
                 "realized_pnl": _num(r.get("realized_pnl")), "unrealized_pnl": _num(r.get("unrealized_pnl"))}
                for r in rows if int(float(r.get("size") or 0))]

    def fills(self, page_size: int = 50) -> list[dict]:
        """The account's newest fills, all contracts."""
        rows = self.request("GET", "/v2/fills", {"page_size": page_size}, auth=True) or []
        return [{"symbol": r.get("product_symbol") or (r.get("product") or {}).get("symbol", ""),
                 "side": r.get("side"), "size": int(float(r.get("size") or 0)), "price": _num(r.get("price")),
                 "commission": _num(r.get("commission")) or 0.0, "role": r.get("role", ""),
                 "time_us": _stamp_us(r.get("created_at")), "order_id": r.get("order_id")} for r in rows]

    def last_fill(self, product_id: int, since_us: int = 0) -> dict | None:
        """The newest fill in this contract after ``since_us`` (microseconds), or None."""
        rows = self.request("GET", "/v2/fills", {"product_ids": product_id, "page_size": 5}, auth=True) or []
        for row in rows:
            stamp = _stamp_us(row.get("created_at"))
            if stamp >= since_us:
                return {"price": _num(row.get("price")), "size": int(float(row.get("size") or 0)),
                        "side": row.get("side"), "time_us": stamp, "commission": _num(row.get("commission")) or 0.0}
        return None


def _frame(rows: list[dict]) -> pd.DataFrame:
    frame = pd.DataFrame(rows)
    frame.index = pd.to_datetime(frame["time"].astype("int64"), unit="s") + IST_OFFSET
    frame = frame.rename(columns={"open": "Open", "high": "High", "low": "Low", "close": "Close",
                                  "volume": "Volume"})[["Open", "High", "Low", "Close", "Volume"]]
    frame = frame[~frame.index.duplicated(keep="last")].sort_index().astype(float)
    frame.index.name = "Date"
    return frame


def round_tick(price: float, tick: float) -> float:
    from decimal import Decimal

    step = Decimal(str(tick))
    return float((Decimal(str(price)) / step).quantize(Decimal(1)) * step)


def _price_text(value: float) -> str:
    return f"{value:.10f}".rstrip("0").rstrip(".")


def _num(value) -> float | None:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out else None


def _max_leverage(raw: dict) -> int:
    margin = _num(raw.get("initial_margin"))       # percent
    return int(100 / margin) if margin else 100


def _stamp_us(value) -> int:
    if value is None:
        return 0
    if isinstance(value, (int, float)) or str(value).isdigit():
        return int(value)
    try:
        return int(datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(UTC).timestamp() * 1_000_000)
    except ValueError:
        return 0
