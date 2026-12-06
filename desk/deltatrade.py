"""Real Delta Exchange India orders from the chart: a market order on a perpetual future, with its stoploss and
target held by Delta as a position bracket (triggered on the mark price), and a Close that sells or buys back the
whole position and cancels its bracket.

Live only: the paper side of the chart ticket is ``deltapaper.DeltaPaper``. Every order needs live trading switched on
in Settings, the Delta key, and the typed phrase the review shows ("BUY 5 BTCUSD"). A contract a live crypto algo
trades is refused here: Delta keeps one position per contract, so the algo and the chart would trade the same one.
"""
from __future__ import annotations

import time
import uuid

from .delta import DeltaClient, DeltaError, round_tick
from .deltapaper import whole_contracts


class DeltaTradeError(ValueError):
    """An order this refuses before sending it. The message is shown to the user."""


def phrase(side: str, contracts: int, symbol: str) -> str:
    return f"{side.upper()} {int(contracts)} {symbol.upper()}"


def _owner(algos: list[dict], symbol: str) -> str | None:
    for algo in algos:
        if algo.get("mode") == "live" and algo.get("symbol") == symbol and (algo.get("enabled") or algo.get("position")):
            return algo.get("name") or "a live crypto algo"
    return None


def _levels(side: str, price: float, stop, target) -> tuple[float | None, float | None]:
    stop = float(stop) if stop not in (None, "", 0) else None
    target = float(target) if target not in (None, "", 0) else None
    buy = side == "buy"
    if stop is not None and (stop >= price if buy else stop <= price):
        raise DeltaTradeError(f"The stoploss must be {'below' if buy else 'above'} the price ({price:g}).")
    if target is not None and (target <= price if buy else target >= price):
        raise DeltaTradeError(f"The target must be {'above' if buy else 'below'} the price ({price:g}).")
    return stop, target


def preview(client: DeltaClient, algos: list[dict], raw: dict, rate: float) -> dict:
    """What an order would do, without sending it: contracts, value, margin at the leverage, fee, the phrase."""
    symbol = str(raw.get("symbol", "")).strip().upper()
    side = str(raw.get("side", "")).lower()
    if side not in ("buy", "sell"):
        raise DeltaTradeError("Choose Buy or Sell.")
    if not client.has_keys:
        raise DeltaTradeError("Add your Delta API key in Settings → Delta Exchange India first.")
    owner = _owner(algos, symbol)
    if owner:
        raise DeltaTradeError(f"The live crypto algo \"{owner}\" trades {symbol}. Delta keeps one position a contract, "
                              f"so trade it from the algo (or stop the algo and close its position) first.")
    try:
        product, price = client.product(symbol), client.price(symbol)
    except DeltaError as exc:
        raise DeltaTradeError(str(exc)) from None
    if product.get("contract_type") != "perpetual_futures":
        raise DeltaTradeError(f"{symbol} is not a perpetual future.")
    try:
        quantity = float(raw.get("quantity"))
    except (TypeError, ValueError):
        raise DeltaTradeError("Enter a quantity.") from None
    cv = product["contract_value"]
    contracts = whole_contracts(quantity, cv) if quantity > 0 else None
    if not contracts:
        raise DeltaTradeError(f"Delta trades {symbol} in contracts of {cv:g} {product.get('underlying') or 'coins'}: "
                              f"enter a multiple of {cv:g}.")
    stop, target = _levels(side, price, raw.get("stop"), raw.get("target"))
    tick = product["tick_size"]
    stop = round_tick(stop, tick) if stop else None          # Delta refuses a price off its tick
    target = round_tick(target, tick) if target else None
    value_usd = contracts * cv * price
    fee_usd = value_usd * product["taker_fee"] * 1.18
    return {"symbol": symbol, "side": side, "contracts": contracts, "quantity": quantity, "contract_value": cv,
            "price": price, "stop": stop, "target": target, "value_usd": round(value_usd, 2),
            "value_inr": round(value_usd * rate, 2), "fee_inr": round(fee_usd * rate, 2), "rate": rate,
            "product_id": product["id"], "phrase": phrase(side, contracts, symbol)}


def place(client: DeltaClient, algos: list[dict], raw: dict, rate: float, live_enabled: bool) -> dict:
    """Send the order once its phrase is typed. The bracket is placed only after Delta reports the position, and a
    bracket Delta refuses is reported (the position stays open without it), never retried blindly."""
    if not live_enabled:
        raise DeltaTradeError("Live trading is off. Switch it on in Settings to send real orders.")
    plan = preview(client, algos, raw, rate)
    typed = " ".join(str(raw.get("confirm", "")).upper().split())
    if typed != plan["phrase"]:
        raise DeltaTradeError(f'Type "{plan["phrase"]}" to send this real order.')
    pid = plan["product_id"]
    try:
        order = client.market_order(pid, plan["side"], plan["contracts"], f"desk-{uuid.uuid4().hex[:20]}")
    except DeltaError as exc:
        raise DeltaTradeError(f"Delta refused the order: {exc}") from None
    out = {**plan, "order": order, "bracket": None, "warning": None}
    if plan["stop"] or plan["target"]:
        try:
            position = client.position(pid)
            for _ in range(3):
                if position["size"]:
                    break
                time.sleep(0.5)
                position = client.position(pid)
            if not position["size"]:
                raise DeltaError("Delta shows no position yet", "no_position")
            client.bracket(pid, plan["stop"], plan["target"])
            out["bracket"] = {"stop": plan["stop"], "target": plan["target"]}
        except DeltaError as exc:
            out["warning"] = (f"The order went through but Delta did not take the stoploss/target ({exc}). "
                              f"The position is open without them: set them on Delta or close it.")
    return out


def close(client: DeltaClient, algos: list[dict], symbol: str, live_enabled: bool) -> dict:
    """Close the whole position in ``symbol`` at market (reduce only) and cancel its stoploss and target."""
    symbol = str(symbol).strip().upper()
    if not live_enabled:
        raise DeltaTradeError("Live trading is off. Switch it on in Settings to send real orders.")
    owner = _owner(algos, symbol)
    if owner:
        raise DeltaTradeError(f"The live crypto algo \"{owner}\" holds {symbol}: use Exit on the algo.")
    try:
        pid = client.product(symbol)["id"]
        size = client.position(pid)["size"]
        if not size:
            client.cancel_stops(pid)
            return {"symbol": symbol, "closed": 0}
        order = client.market_order(pid, "sell" if size > 0 else "buy", abs(size), f"desk-x-{uuid.uuid4().hex[:18]}",
                                    reduce_only=True)
        client.cancel_stops(pid)
    except DeltaError as exc:
        raise DeltaTradeError(f"Delta refused the close: {exc}") from None
    return {"symbol": symbol, "closed": size, "order": order}


def positions(client: DeltaClient, rate: float) -> list[dict]:
    """Open positions with mark price and open profit in rupees (empty without a key)."""
    if not client.has_keys:
        return []
    out = []
    for p in client.positions():
        try:
            mark = client.price(p["symbol"])
        except DeltaError:
            mark = None
        cv = p.get("contract_value") or 0
        open_usd = (mark - p["entry_price"]) * p["size"] * cv if mark and p["entry_price"] and cv else None
        out.append({**p, "mark": mark, "open_inr": None if open_usd is None else round(open_usd * rate, 2),
                    "margin_inr": round(p["margin"] * rate, 2)})
    return out
