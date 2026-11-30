"""Crypto liquidation map, ESTIMATED: where leveraged futures positions would be forced to close.

No exchange publishes where its traders get liquidated. This guesses it the way the public "liquidation heatmaps"
do, from two numbers every big futures exchange does publish: open interest (all open contracts) and candles.

For each candle: when open interest rises, new positions were opened near the candle's average price. They are
split between longs and shorts (a little more longs on a rising candle), then spread over an assumed mix of
leverage. A long opened at P with leverage L is forced out near P × (1 − 1/L + maintenance margin), a short near
P × (1 + 1/L − maintenance margin). When open interest falls, every estimated position shrinks in proportion.
Once the price trades through a level, those positions are treated as closed and the level disappears.

Everything here is an assumption: the true leverage, side and price of each position are unknown. The bright
bands show where many guessed positions would be forced to close, nothing more. Crypto only, for learning.

Data: Binance USDⓈ-M futures (``fapi.binance.com``); Bybit's linear futures when Binance does not answer.
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime

from .marketdata import IST_OFFSET, MarketDataError
from .marketdata.crypto import _get_json, pair

SPANS = {"12h": ("15m", 48, 0.06), "2d": ("1h", 48, 0.12), "1w": ("4h", 42, 0.15)}   # candle, columns, price reach
WARMUP = 3                                  # history before the window, in windows, so older positions exist
LEVERAGE = ((10, 0.30), (25, 0.30), (50, 0.25), (100, 0.15))
MAINTENANCE = 0.005
ROWS = 70
CACHE_SECONDS = 60
BINANCE = "https://fapi.binance.com"
BYBIT = "https://api.bybit.com"
BYBIT_INTERVAL = {"15m": ("15", "15min"), "1h": ("60", "1h"), "4h": ("240", "4h")}


def _ist(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000 + IST_OFFSET, UTC).strftime("%Y-%m-%d %H:%M")


def estimate(bars: list[dict], window: int, rows: int = ROWS, leverage=LEVERAGE, maintenance: float = MAINTENANCE,
             reach: float = 0.12) -> dict:
    """``bars``: oldest first, each {"t" (ms), "open", "high", "low", "close", "oi" (coins)}. The last ``window``
    become columns; earlier bars only build positions up. Price rows cover the window's range and at least ``reach``
    (a fraction) either side of the last price, so the usual leverage levels are on the map."""
    if len(bars) < 2:
        raise MarketDataError("Not enough futures data to estimate.", "estimate")
    shown = bars[-window:]
    low = min(b["low"] for b in shown)
    high = max(b["high"] for b in shown)
    pad = (high - low) * 0.35 or high * 0.02
    last = shown[-1]["close"]
    bottom, top = min(low - pad, last * (1 - reach)), max(high + pad, last * (1 + reach))
    size = (top - bottom) / rows
    longs: dict[int, float] = {}            # price row -> estimated USD that would be forced to sell there
    shorts: dict[int, float] = {}           # price row -> estimated USD that would be forced to buy there
    grid = [[0.0] * len(shown) for _ in range(rows)]
    first_shown = len(bars) - len(shown)
    liquidated_long = liquidated_short = 0.0

    def row_of(price: float) -> int | None:
        index = int((price - bottom) / size)
        return index if 0 <= index < rows else None

    def level(index: int) -> float:
        return bottom + (index + 0.5) * size

    # Positions whose level is off the price rows are still tracked, by exact price, so they can be wiped out.
    far_longs: dict[float, float] = {}
    far_shorts: dict[float, float] = {}
    for i in range(1, len(bars)):
        bar, before = bars[i], bars[i - 1]
        # 1. the candle's range forces out what it reached
        for index in [k for k in longs if level(k) >= bar["low"]]:
            if i >= first_shown:
                liquidated_long += longs[index]
            del longs[index]
        for index in [k for k in shorts if level(k) <= bar["high"]]:
            if i >= first_shown:
                liquidated_short += shorts[index]
            del shorts[index]
        for price in [p for p in far_longs if p >= bar["low"]]:
            del far_longs[price]
        for price in [p for p in far_shorts if p <= bar["high"]]:
            del far_shorts[price]
        # 2. open interest change: new positions, or every one shrinks
        change = bar["oi"] - before["oi"]
        if change < 0 and before["oi"] > 0:
            keep = max(0.0, 1 + change / before["oi"])
            for book in (longs, shorts, far_longs, far_shorts):
                for key in book:
                    book[key] *= keep
        elif change > 0:
            price = (bar["high"] + bar["low"] + bar["close"]) / 3
            value = change * price
            long_share = 0.55 if bar["close"] > bar["open"] else 0.45 if bar["close"] < bar["open"] else 0.5
            for lev, weight in leverage:
                for side, share, at in (("long", long_share, price * (1 - 1 / lev + maintenance)),
                                        ("short", 1 - long_share, price * (1 + 1 / lev - maintenance))):
                    amount = value * weight * share
                    index = row_of(at)
                    if index is None:
                        book = far_longs if side == "long" else far_shorts
                        book[at] = book.get(at, 0.0) + amount
                    else:
                        book = longs if side == "long" else shorts
                        book[index] = book.get(index, 0.0) + amount
        if i >= first_shown:
            column = i - first_shown
            for index, amount in longs.items():
                grid[index][column] += amount
            for index, amount in shorts.items():
                grid[index][column] += amount
    price = shown[-1]["close"]
    above = max(((amount, index) for index, amount in shorts.items() if level(index) > price), default=None)
    below = max(((amount, index) for index, amount in longs.items() if level(index) < price), default=None)
    return {
        "times": [_ist(b["t"]) for b in shown],
        "prices": [round(level(index), 6) for index in range(rows - 1, -1, -1)],
        "grid": [[round(v) for v in grid[index]] for index in range(rows - 1, -1, -1)],
        "close": [b["close"] for b in shown], "high": [b["high"] for b in shown], "low": [b["low"] for b in shown],
        "price": price,
        "above": {"price": round(level(above[1]), 2), "usd": round(above[0])} if above else None,
        "below": {"price": round(level(below[1]), 2), "usd": round(below[0])} if below else None,
        "forced_longs_usd": round(liquidated_long), "forced_shorts_usd": round(liquidated_short),
    }


class LiquidationMap:
    def __init__(self, get=None, now=None):
        self.get = get or _get_json
        self.now = now or time.time
        self._cache: dict = {}
        self._lock = threading.Lock()

    def _binance(self, symbol: str, interval: str, count: int) -> list[dict]:
        status, klines = self.get(f"{BINANCE}/fapi/v1/klines", {"symbol": symbol, "interval": interval, "limit": count})
        if status != 200 or not isinstance(klines, list) or not klines:
            raise MarketDataError(f"Binance futures candles: HTTP {status}", "Binance")
        status, oi = self.get(f"{BINANCE}/futures/data/openInterestHist",
                              {"symbol": symbol, "period": interval, "limit": min(count, 500)})
        if status != 200 or not isinstance(oi, list) or not oi:
            raise MarketDataError(f"Binance open interest: HTTP {status}", "Binance")
        by_time = {int(row["timestamp"]): float(row["sumOpenInterest"]) for row in oi}
        return _join([(int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4])) for k in klines], by_time)

    def _bybit(self, symbol: str, interval: str, count: int) -> list[dict]:
        kline_iv, oi_iv = BYBIT_INTERVAL[interval]
        status, payload = self.get(f"{BYBIT}/v5/market/kline", {"category": "linear", "symbol": symbol,
                                                                  "interval": kline_iv, "limit": min(count, 1000)})
        rows = ((payload or {}).get("result") or {}).get("list") if isinstance(payload, dict) else None
        if status != 200 or not rows:
            raise MarketDataError(f"Bybit futures candles: HTTP {status}", "Bybit")
        status, payload = self.get(f"{BYBIT}/v5/market/open-interest", {"category": "linear", "symbol": symbol,
                                                                          "intervalTime": oi_iv, "limit": min(count, 200)})
        oi = ((payload or {}).get("result") or {}).get("list") if isinstance(payload, dict) else None
        if status != 200 or not oi:
            raise MarketDataError(f"Bybit open interest: HTTP {status}", "Bybit")
        by_time = {int(row["timestamp"]): float(row["openInterest"]) for row in oi}
        candles = sorted((int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4])) for k in rows)
        return _join(candles, by_time)

    def build(self, symbol: str, span: str = "2d") -> dict:
        if span not in SPANS:
            raise ValueError("Period must be 12h, 2d or 1w.")
        symbol = pair(symbol)[0]
        key = (symbol, span)
        with self._lock:
            cached = self._cache.get(key)
            if cached and self.now() - cached[0] < CACHE_SECONDS:
                return cached[1]
        interval, window, reach = SPANS[span]
        count = window * (WARMUP + 1)
        errors, bars, source = [], None, None
        for name, fetch in (("Binance", self._binance), ("Bybit", self._bybit)):
            try:
                bars, source = fetch(symbol, interval, count), name
                break
            except Exception as exc:  # noqa: BLE001 - any failure: next exchange
                errors.append(f"{name}: {exc}")
        if not bars:
            raise MarketDataError("No futures open interest: " + "; ".join(errors), "estimate")
        result = estimate(bars, min(window, len(bars) - 1), reach=reach)
        result.update({"symbol": symbol, "span": span, "interval": interval, "source": source,
                       "leverage": [{"times": lev, "share": weight} for lev, weight in LEVERAGE],
                       "maintenance": MAINTENANCE, "estimate": True})
        with self._lock:
            self._cache[key] = (self.now(), result)
        return result


def _join(candles: list[tuple], oi_by_time: dict[int, float]) -> list[dict]:
    """Candles with the open interest at their open time; a candle without one carries the last known value."""
    out, last = [], None
    for t, o, h, low, c in candles:
        last = oi_by_time.get(t, last)
        if last is None:
            continue
        out.append({"t": t, "open": o, "high": h, "low": low, "close": c, "oi": last})
    return out
