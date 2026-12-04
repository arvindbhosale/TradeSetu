"""Delta Exchange India paper trading from the chart: a virtual rupee balance to practise Delta's perpetual
futures (BTCUSD, ETHUSD, XAUTUSD, PAXGUSD and the rest) with market and limit orders, buying and short selling,
stoploss and target.

Practice only. Nothing here places a real order. The book is ``paperbook.PaperBook``; this sets it up for Delta:

- Prices are Delta's mark prices, in US dollars. Profit and loss are turned into rupees at the rupee rate in
  Settings → Delta Exchange India, the same rate the crypto algos and the Crypto P&L page use.
- A quantity is in coins (BTC, ETH, ounces of gold) and must be a whole number of Delta contracts (BTCUSD is
  0.001 BTC a contract), so what works on paper can be sent live unchanged.
- Margin is ``MARGIN_PCT`` of a position's value (10 times leverage). A position whose loss reaches its margin is
  closed by a margin call, as Delta liquidates. Funding is not charged.
- Every fill pays Delta's taker fee plus 18% GST.
"""
from __future__ import annotations

import time
from decimal import Decimal
from pathlib import Path

from .delta import DeltaError
from .deltaalgo import GST
from .paperbook import PaperBook, PaperError

__all__ = ["DEFAULT_BALANCE", "FEE", "MARGIN_PCT", "DeltaPaper", "PaperError"]

FEE = 0.0005 * (1 + GST)         # Delta India's perpetual taker fee plus GST
MARGIN_PCT = 0.10                # 10 times leverage
MIN_ORDER = 100.0                # rupees
MAX_TRADES = 2000
CHECK_SECONDS = 5
DEFAULT_BALANCE = 100_000.0      # ₹1 lakh
BALANCE_LIMITS = (1_000.0, 100_000_000.0)


def whole_contracts(quantity: float, contract_value: float) -> int | None:
    """``quantity`` coins as Delta contracts, or None when it is not a whole number of them."""
    n = Decimal(str(quantity)) / Decimal(str(contract_value))
    return int(n) if n == n.to_integral_value() and n > 0 else None


class DeltaPaper(PaperBook):
    def __init__(self, path: Path, client, rate, now=time.time, start_worker: bool = True):
        """``client()`` -> a DeltaClient for public prices; ``rate()`` -> rupees for one US dollar."""
        self.client = client
        super().__init__(path, self._prices, resolve=self._resolve, rates=lambda q: {c: {"rate": float(rate())} for c in q},
                         account="INR", fee=FEE, min_order=MIN_ORDER, margin_pct=MARGIN_PCT,
                         default_balance=DEFAULT_BALANCE, balance_limits=BALANCE_LIMITS, max_trades=MAX_TRADES,
                         check_seconds=CHECK_SECONDS, unit="coins", now=now, start_worker=start_worker,
                         worker_name="delta-paper")

    def _product(self, symbol: str) -> dict:
        symbol = str(symbol).strip().upper()
        if not symbol.isalnum():
            raise ValueError("Pick a Delta contract, such as BTCUSD.")
        try:
            product = self.client().product(symbol)
        except DeltaError as exc:
            raise ValueError(str(exc)) from exc
        if product.get("contract_type") != "perpetual_futures":
            raise ValueError(f"{symbol} is not a perpetual future; paper trading here takes Delta perpetuals only.")
        return product

    def _resolve(self, symbol: str) -> dict:
        product = self._product(symbol)
        return {"symbol": product["symbol"], "base": product.get("underlying") or product["symbol"], "quote": "USD",
                "name": product.get("description") or product["symbol"]}

    def _prices(self, symbols: list[str]) -> dict:
        out = {}
        for symbol in symbols:
            try:
                out[symbol] = {"price": float(self.client().price(symbol))}
            except DeltaError as exc:
                out[symbol] = {"error": str(exc)}
        return out

    def place(self, raw: dict) -> dict:
        try:
            product = self._product(str(raw.get("symbol", "")))
            quantity = float(raw.get("quantity"))
        except (TypeError, ValueError) as exc:
            raise PaperError(str(exc) or "Quantity must be a number.") from None
        cv = product["contract_value"]
        if quantity > 0 and whole_contracts(quantity, cv) is None:
            raise PaperError(f"Delta trades {product['symbol']} in contracts of {cv:g} "
                             f"{product.get('underlying') or 'coins'}: enter a multiple of {cv:g}.")
        return super().place(raw)
