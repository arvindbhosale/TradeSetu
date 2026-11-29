"""Crypto paper trading: a virtual USDT balance with market and limit orders, buying and short selling,
stoploss and target, positions, P&L and history.

Practice only. Nothing here can place a real order, on any exchange or broker. The book itself is
``paperbook.PaperBook`` (shared with currency paper trading); this sets it up for crypto:

- Prices are Binance's (Coinbase's when Binance does not answer), in USDT.
- Margin is 100%: a buy costs its full value, as on a spot exchange, and a short sale sets aside as much as it is
  worth. There is no leverage. A short sale is closed by a margin call if the price doubles.
- Every fill pays ``FEE`` (Binance's standard spot fee). The smallest order is ``MIN_ORDER`` USDT.
"""
from __future__ import annotations

import time
from pathlib import Path

from .marketdata.crypto import pair
from .paperbook import PaperBook, PaperError

__all__ = ["CHECK_SECONDS", "DEFAULT_BALANCE", "FEE", "MAX_TRADES", "MIN_ORDER", "CryptoPaper", "PaperError"]

FEE = 0.001
MIN_ORDER = 1.0                  # USDT
MAX_TRADES = 2000
CHECK_SECONDS = 5
DEFAULT_BALANCE = 10_000.0
BALANCE_LIMITS = (100.0, 10_000_000.0)


def _resolve(symbol: str) -> dict:
    symbol, coin, name, _ = pair(symbol)
    return {"symbol": symbol, "base": coin, "quote": "USDT", "name": name}


class CryptoPaper(PaperBook):
    def __init__(self, path: Path, prices, now=time.time, start_worker: bool = True):
        """``prices(symbols)`` -> {symbol: {"price": float} or {"error": str}}."""
        super().__init__(path, prices, resolve=_resolve, account="USDT", fee=FEE, min_order=MIN_ORDER,
                         margin_pct=1.0, default_balance=DEFAULT_BALANCE, balance_limits=BALANCE_LIMITS,
                         max_trades=MAX_TRADES, check_seconds=CHECK_SECONDS, unit="coins", now=now,
                         start_worker=start_worker, worker_name="crypto-paper")
