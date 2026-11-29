"""Currency paper trading: a virtual rupee balance to practise buying and short selling currency pairs
(USDINR, EURUSD, USDJPY and the rest of ``marketdata.forex.PAIRS``) with market and limit orders, stoploss and
target, positions, P&L and history.

Practice only. Nothing here can place a real order. The book is ``paperbook.PaperBook`` (shared with crypto
paper trading); this sets it up for currencies:

- Prices are Yahoo Finance's. A quantity is in units of the pair's first currency (1,000 of USDINR is 1,000 US
  dollars). Profit and loss are in the pair's price currency (US dollars for EURUSD) and turned into rupees at
  the live rate.
- Margin is ``MARGIN_PCT`` of a position's value, about what currency futures ask, so a position can be worth
  far more than the cash behind it. A position whose loss reaches its margin is closed by a margin call.
- Every fill pays ``FEE`` of its value, for the spread and brokerage. The smallest order is ``MIN_ORDER`` rupees.
- While the currency market is closed (the weekend) market orders are refused; limit orders wait for the open.
"""
from __future__ import annotations

import time
from pathlib import Path

from .marketdata.forex import pair
from .paperbook import PaperBook, PaperError

__all__ = ["DEFAULT_BALANCE", "FEE", "MARGIN_PCT", "MIN_ORDER", "ForexPaper", "PaperError"]

FEE = 0.0002                     # 0.02% a fill: roughly a retail spread plus brokerage
MARGIN_PCT = 0.05                # 5%: up to 20 times the margin
MIN_ORDER = 1_000.0              # rupees
MAX_TRADES = 2000
CHECK_SECONDS = 5
DEFAULT_BALANCE = 1_000_000.0    # ₹10 lakh
BALANCE_LIMITS = (10_000.0, 100_000_000.0)


def _resolve(symbol: str) -> dict:
    symbol, base, quote, name = pair(symbol)
    return {"symbol": symbol, "base": base, "quote": quote, "name": name}


class ForexPaper(PaperBook):
    def __init__(self, path: Path, prices, rates, now=time.time, start_worker: bool = True):
        """``prices(symbols)`` -> {symbol: {"price", "closed"} or {"error"}}; ``rates(currencies)`` -> {currency:
        {"rate": rupees for one unit} or {"error"}}."""
        super().__init__(path, prices, resolve=_resolve, rates=rates, account="INR", fee=FEE, min_order=MIN_ORDER,
                         margin_pct=MARGIN_PCT, default_balance=DEFAULT_BALANCE, balance_limits=BALANCE_LIMITS,
                         max_trades=MAX_TRADES, check_seconds=CHECK_SECONDS, unit="currency", now=now,
                         start_worker=start_worker, worker_name="forex-paper")
