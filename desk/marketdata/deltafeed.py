"""Delta Exchange India candles and prices for the Charts tab: perpetual futures, US dollar prices, all day every day.

History comes from Delta's public REST API (no key), always the real market (not the testnet). The browser streams the forming candle straight from Delta's
public WebSocket (``candlestick_<tf>`` channel), the way the crypto venue streams Binance.
"""
from __future__ import annotations

import threading
import time

import pandas as pd

from ..delta import FEATURED, DeltaClient, DeltaError
from . import (
    IST_OFFSET,
    MAX_BARS,
    TIMEFRAMES,
    MarketDataError,
    check_timeframe,
    rows_from_frame,
    weekly,
)

WS_URL = "wss://socket.india.delta.exchange"
CATALOG_SECONDS = 3600
CACHE_SECONDS = 3
MONDAY_UTC = 4 * 86400
STREAMED = {"1m", "5m", "15m", "1h", "4h", "1d"}         # Delta's candlestick_<tf> channels the chart uses


class DeltaFeed:
    name = "Delta Exchange India"

    def __init__(self, client: callable, now=time.time):
        """``client()`` -> the current DeltaClient (it changes when Settings change)."""
        self._client, self.now = client, now
        self._lock = threading.Lock()
        self._cache: dict = {}

    @property
    def client(self) -> DeltaClient:
        return self._client()

    def catalog(self) -> list[dict]:
        with self._lock:
            cached = self._cache.get("catalog")
        if cached and self.now() - cached[0] < CATALOG_SECONDS:
            return cached[1]
        try:
            rows = self.client.perpetuals()
        except DeltaError:
            rows = [{"symbol": s, "description": s} for s in FEATURED]
        out = [{"symbol": r["symbol"], "name": r.get("description") or r["symbol"]} for r in rows]
        with self._lock:
            self._cache["catalog"] = (self.now(), out)
        return out

    def candles(self, symbol: str, timeframe: str) -> dict:
        check_timeframe(timeframe)
        symbol = symbol.strip().upper()
        if not symbol.isalnum():
            raise MarketDataError("Pick a Delta contract, such as BTCUSD.", self.name)
        key = (symbol, timeframe)
        with self._lock:
            cached = self._cache.get(key)
        if cached and self.now() - cached[0] < CACHE_SECONDS:
            return cached[1]
        client = self.client
        try:
            product = client.product(symbol)
            if timeframe == "1w":
                frame = client.candles(symbol, "1d", MAX_BARS, now=self.now())
                frame = weekly(frame)                    # labelled Monday 00:00 IST
                frame.index = frame.index + pd.Timedelta(hours=5, minutes=30)   # Delta's day starts 00:00 UTC
            else:
                frame = client.candles(symbol, timeframe, MAX_BARS, now=self.now())
        except DeltaError as exc:
            raise MarketDataError(str(exc), self.name) from exc
        rows = rows_from_frame(frame)
        if not rows:
            raise MarketDataError(f"Delta sent no candles for {symbol}.", self.name)
        result = {"symbol": symbol, "name": f"{product.get('description') or symbol} (Delta India)",
                  "candles": rows[-MAX_BARS:], "source": "Delta Exchange India", "notes": [],
                  "contract_value": product["contract_value"], "tick_size": product["tick_size"],
                  "session_offset": IST_OFFSET, "session": {"open": True, "note": "Delta trades all day, every day."},
                  "live": ({"kind": "delta", "url": WS_URL,
                            "channel": f"candlestick_{timeframe}", "symbol": symbol}
                           if timeframe in STREAMED else {"kind": "refetch", "every": 15}),
                  "seconds": TIMEFRAMES[timeframe]["seconds"],
                  "anchor": (MONDAY_UTC + IST_OFFSET) if timeframe == "1w" else IST_OFFSET}
        with self._lock:
            self._cache[key] = (self.now(), result)
        return result

    def price(self, symbol: str) -> float:
        try:
            return self.client.price(symbol)
        except DeltaError as exc:
            raise MarketDataError(str(exc), self.name) from exc
