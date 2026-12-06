"""Delta Exchange India options (BTC and ETH calls and puts): the option chain, payoff at expiry, fees, a paper book
and real orders.

- Chain: Delta's public tickers for one underlying and expiry: mark price, best bid and ask, implied volatility,
  delta and open interest per strike, with the spot price. A symbol reads ``C-BTC-90000-061226``: call, BTC, strike
  90,000, expiring 6 Dec 2026 (Delta's options expire at 17:30 IST).
- Contracts: 0.001 BTC (or the contract value Delta gives) each. Premiums are in US dollars per coin; profit and
  loss are shown in rupees at the rupee rate in Settings.
- Fee: Delta charges a share of the notional (spot × size), capped at a share of the premium; both rates come from
  the contract's own details, plus 18% GST.
- Paper: buying costs the premium. Selling (writing) an option holds the premium received plus ``SHORT_MARGIN`` of
  the spot value as margin; a written option whose loss reaches that is closed (a margin call). This is an estimate:
  Delta's own margin for a written option can differ.
- Live: limit orders at the best ask (buy) or best bid (sell) that fill what they can at once and cancel the rest,
  because option order books are thin and a market order could fill far away. A typed phrase confirms each order.
"""
from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime
from pathlib import Path

from .delta import DeltaClient, DeltaError, _num, round_tick
from .deltaalgo import GST
from .paperbook import PaperBook, PaperError

UNDERLYINGS = ("BTC", "ETH")
SHORT_MARGIN = 0.10              # paper: margin for a written option, beyond its premium, as a share of spot value
DEFAULT_FEE_RATE = 0.0001        # of notional, when Delta does not say (Delta India's help page: 0.010%)
DEFAULT_FEE_CAP = 0.035          # of premium (the same page: 3.5%)
EXPIRY_UTC_HOUR = 12             # 17:30 IST


class OptionError(ValueError):
    """Shown to the user."""


def parse_symbol(symbol: str) -> dict | None:
    """``C-BTC-90000-061226`` -> {"kind": "C", "underlying": "BTC", "strike": 90000.0, "expiry": "2026-12-06"}."""
    parts = str(symbol).upper().split("-")
    if len(parts) != 4 or parts[0] not in ("C", "P"):
        return None
    try:
        strike = float(parts[2])
        day = datetime.strptime(parts[3], "%d%m%y")
    except ValueError:
        return None
    return {"kind": parts[0], "underlying": parts[1], "strike": strike, "expiry": day.strftime("%Y-%m-%d")}


def expiry_time(expiry: str) -> datetime:
    return datetime.strptime(expiry, "%Y-%m-%d").replace(hour=EXPIRY_UTC_HOUR, tzinfo=UTC)


def fee_usd(spot: float, premium: float, coins: float, rate: float | None = None, cap: float | None = None) -> float:
    """Delta's option fee for one fill of ``coins`` (contracts × contract value), with GST."""
    rate = DEFAULT_FEE_RATE if rate is None else rate
    cap = DEFAULT_FEE_CAP if cap is None else cap
    return min(rate * spot, cap * premium) * abs(coins) * (1 + GST)


def _side(raw: dict) -> dict:
    quotes, greeks = raw.get("quotes") or {}, raw.get("greeks") or {}
    iv = _num(quotes.get("mark_iv")) or _num(raw.get("mark_vol"))
    return {"symbol": raw.get("symbol"), "product_id": raw.get("product_id"), "mark": _num(raw.get("mark_price")),
            "bid": _num(quotes.get("best_bid")), "ask": _num(quotes.get("best_ask")),
            "iv": None if iv is None else round(iv * 100 if iv < 5 else iv, 1),     # Delta sends 0.55 or 55
            "delta": _num(greeks.get("delta")), "theta": _num(greeks.get("theta")),
            "oi": _num(raw.get("oi_contracts")) or _num(raw.get("oi")) or 0.0}


def chain(client: DeltaClient, underlying: str, expiry: str | None = None, now: float | None = None) -> dict:
    """The option chain for ``underlying``: its expiries, and for ``expiry`` (the nearest when None) one row per
    strike with the call and the put."""
    underlying = underlying.strip().upper()
    if underlying not in UNDERLYINGS:
        raise OptionError("Delta options are on BTC and ETH.")
    try:
        rows = client.option_tickers(underlying)
    except DeltaError as exc:
        raise OptionError(str(exc)) from None
    now = time.time() if now is None else now
    by_expiry: dict[str, list] = {}
    spot = None
    for raw in rows:
        info = parse_symbol(raw.get("symbol", ""))
        if not info or info["underlying"] != underlying or expiry_time(info["expiry"]).timestamp() <= now:
            continue
        by_expiry.setdefault(info["expiry"], []).append((info, raw))
        spot = spot or _num(raw.get("spot_price"))
    expiries = sorted(by_expiry)
    if not expiries:
        raise OptionError(f"Delta lists no live {underlying} options now.")
    pick = expiry if expiry in by_expiry else expiries[0]
    strikes: dict[float, dict] = {}
    for info, raw in by_expiry[pick]:
        row = strikes.setdefault(info["strike"], {"strike": info["strike"], "call": None, "put": None})
        row["call" if info["kind"] == "C" else "put"] = _side(raw)
    ordered = [strikes[k] for k in sorted(strikes)]
    atm = min(ordered, key=lambda r: abs(r["strike"] - spot))["strike"] if spot and ordered else None
    hours = (expiry_time(pick).timestamp() - now) / 3600
    return {"underlying": underlying, "spot": spot, "expiries": expiries, "expiry": pick, "atm": atm,
            "hours_left": round(hours, 1), "rows": ordered}


def payoff(legs: list[dict], spot: float, points: int = 121) -> dict:
    """Profit and loss at expiry, in US dollars, of ``legs``: [{"kind": "C"|"P", "side": "buy"|"sell", "strike",
    "premium" (per coin), "coins"}]. Max profit/loss are None when unlimited."""
    if not legs:
        raise OptionError("Add at least one option.")
    clean = []
    for leg in legs:
        kind, side = str(leg.get("kind", "")).upper()[:1], str(leg.get("side", "")).lower()
        try:
            strike, premium, coins = float(leg["strike"]), float(leg["premium"]), float(leg["coins"])
        except (KeyError, TypeError, ValueError):
            raise OptionError("Each option needs a strike, a premium and a size.") from None
        if kind not in ("C", "P") or side not in ("buy", "sell") or strike <= 0 or premium < 0 or coins <= 0:
            raise OptionError("Each option needs Call or Put, Buy or Sell, and positive numbers.")
        clean.append((kind, 1 if side == "buy" else -1, strike, premium, coins))

    def at(price: float) -> float:
        total = 0.0
        for kind, sign, strike, premium, coins in clean:
            value = max(price - strike, 0.0) if kind == "C" else max(strike - price, 0.0)
            total += sign * (value - premium) * coins
        return total

    strikes = [leg[2] for leg in clean]
    lo, hi = min(strikes + [spot]) * 0.7, max(strikes + [spot]) * 1.3
    step = (hi - lo) / (points - 1)
    grid = sorted({round(lo + i * step, 2) for i in range(points)} | set(strikes) | {spot})
    curve = [{"price": p, "pnl": round(at(p), 2)} for p in grid]
    slope_up = sum(sign * coins for kind, sign, _, _, coins in clean if kind == "C")     # beyond every strike
    values = [c["pnl"] for c in curve] + [at(0.0)]
    max_profit = None if slope_up > 1e-12 else round(max(values), 2)
    max_loss = None if slope_up < -1e-12 else round(min(values), 2)
    breakevens = []
    for a, b in zip(curve, curve[1:], strict=False):
        if (a["pnl"] < 0 <= b["pnl"]) or (a["pnl"] >= 0 > b["pnl"]):
            if a["pnl"] == 0:
                breakevens.append(a["price"])
            elif b["pnl"] != a["pnl"]:
                breakevens.append(round(a["price"] + (b["price"] - a["price"]) * -a["pnl"] / (b["pnl"] - a["pnl"]), 2))
    net = sum(-sign * premium * coins for _, sign, _, premium, coins in clean)
    return {"curve": curve, "max_profit": max_profit, "max_loss": max_loss, "breakevens": breakevens,
            "net_premium": round(net, 2), "now": round(at(spot), 2)}


# -- paper ------------------------------------------------------------------------------------------------------
class DeltaOptionsPaper(PaperBook):
    """Practice money for Delta options, in rupees. Quantity is in coins (contracts × contract value)."""

    def __init__(self, path: Path, client, rate, now=time.time, start_worker: bool = True):
        self.client = client
        self._spot: dict[str, float] = {}
        self._meta: dict[str, dict] = {}
        super().__init__(path, self._prices, resolve=self._resolve, rates=lambda q: {c: {"rate": float(rate())} for c in q},
                         account="INR", fee=0.0, min_order=10.0, margin_pct=1.0, default_balance=100_000.0,
                         balance_limits=(1_000.0, 100_000_000.0), max_trades=2000, check_seconds=5, unit="coins",
                         now=now, start_worker=start_worker, worker_name="delta-options-paper")

    def _product(self, symbol: str) -> dict:
        symbol = str(symbol).strip().upper()
        if symbol in self._meta:
            return self._meta[symbol]
        if not parse_symbol(symbol):
            raise ValueError("Pick a Delta option, such as C-BTC-90000-061226.")
        try:
            product = self.client().product(symbol)
        except DeltaError as exc:
            raise ValueError(str(exc)) from exc
        if product.get("contract_type") not in ("call_options", "put_options"):
            raise ValueError(f"{symbol} is not a Delta call or put.")
        self._meta[symbol] = product
        return product

    def _resolve(self, symbol: str) -> dict:
        product = self._product(symbol)
        return {"symbol": product["symbol"], "base": product.get("underlying") or "BTC", "quote": "USD",
                "name": product["symbol"]}

    def _prices(self, symbols: list[str]) -> dict:
        out = {}
        for symbol in symbols:
            try:
                raw = self.client().ticker(symbol)
            except DeltaError as exc:
                out[symbol] = {"error": str(exc)}
                continue
            mark, spot = _num(raw.get("mark_price")), _num(raw.get("spot_price"))
            if spot:
                self._spot[symbol] = spot
            out[symbol] = {"price": mark} if mark is not None else {"error": f"Delta sent no price for {symbol}."}
        return out

    def _spot_of(self, symbol: str, price: float) -> float:
        spot = self._spot.get(symbol)
        if spot is None:
            info = parse_symbol(symbol)
            spot = info["strike"] if info else price
        return spot

    def _margin_frac(self, symbol: str, quantity: float, price: float) -> float:
        if quantity >= 0 or price <= 0:
            return 1.0
        return 1.0 + SHORT_MARGIN * self._spot_of(symbol, price) / price

    def _fee_of(self, symbol: str, quantity: float, price: float, rate: float) -> float:
        try:
            product = self._product(symbol)
        except ValueError:
            product = {}
        taker = product.get("taker_fee")
        return fee_usd(self._spot_of(symbol, price), price, quantity,
                       taker if taker and taker < 0.0005 else None, product.get("premium_fee_cap")) * rate

    def place(self, raw: dict) -> dict:
        try:
            product = self._product(str(raw.get("symbol", "")))
        except ValueError as exc:
            raise PaperError(str(exc)) from None
        if raw.get("contracts") not in (None, ""):
            try:
                contracts = int(raw["contracts"])
            except (TypeError, ValueError):
                raise PaperError("Contracts must be a whole number.") from None
            if contracts < 1:
                raise PaperError("Enter at least 1 contract.")
            raw = {**raw, "quantity": round(contracts * product["contract_value"], 8)}
        self._prices([product["symbol"]])                                # the spot, for margin and fee
        return super().place(raw)


# -- live -------------------------------------------------------------------------------------------------------
def phrase(side: str, contracts: int, symbol: str) -> str:
    return f"{side.upper()} {int(contracts)} {symbol.upper()}"


def _option_product(client: DeltaClient, symbol: str) -> dict:
    symbol = str(symbol).strip().upper()
    if not parse_symbol(symbol):
        raise OptionError("Pick a Delta option, such as C-BTC-90000-061226.")
    try:
        product = client.product(symbol)
    except DeltaError as exc:
        raise OptionError(str(exc)) from None
    if product.get("contract_type") not in ("call_options", "put_options"):
        raise OptionError(f"{symbol} is not a Delta call or put.")
    return product


def preview(client: DeltaClient, raw: dict, rate: float) -> dict:
    """A real option order before it is sent: contracts, the price it will be sent at, premium, fee, the phrase."""
    if not client.has_keys:
        raise OptionError("Add your Delta API key in Settings → Delta Exchange India first.")
    side = str(raw.get("side", "")).lower()
    if side not in ("buy", "sell"):
        raise OptionError("Choose Buy or Sell.")
    product = _option_product(client, raw.get("symbol", ""))
    try:
        contracts = int(raw.get("contracts"))
    except (TypeError, ValueError):
        raise OptionError("Enter the number of contracts.") from None
    if contracts < 1:
        raise OptionError("Enter at least 1 contract.")
    try:
        tick = client.ticker(product["symbol"])
    except DeltaError as exc:
        raise OptionError(str(exc)) from None
    quotes = tick.get("quotes") or {}
    price = _num(quotes.get("best_ask" if side == "buy" else "best_bid"))
    if not price:
        raise OptionError(f"Nobody is {'selling' if side == 'buy' else 'buying'} {product['symbol']} on Delta now, "
                          f"so there is no price to {side} at.")
    price = round_tick(price, product["tick_size"])
    stop, target = (_num(raw.get(k)) or None for k in ("stop", "target"))
    if stop is not None and (stop >= price if side == "buy" else stop <= price):
        raise OptionError(f"The stoploss must be {'below' if side == 'buy' else 'above'} the premium ({price:g}).")
    if target is not None and (target <= price if side == "buy" else target >= price):
        raise OptionError(f"The target must be {'above' if side == 'buy' else 'below'} the premium ({price:g}).")
    coins = contracts * product["contract_value"]
    spot = _num(tick.get("spot_price")) or price
    taker = product.get("taker_fee")
    fee = fee_usd(spot, price, coins, taker if taker and taker < 0.0005 else None, product.get("premium_fee_cap"))
    return {"symbol": product["symbol"], "side": side, "contracts": contracts, "coins": coins, "price": price,
            "mark": _num(tick.get("mark_price")), "spot": spot, "premium_usd": round(price * coins, 4),
            "premium_inr": round(price * coins * rate, 2), "fee_inr": round(fee * rate, 2), "rate": rate,
            "stop": round_tick(stop, product["tick_size"]) if stop else None,
            "target": round_tick(target, product["tick_size"]) if target else None,
            "product_id": product["id"], "phrase": phrase(side, contracts, product["symbol"])}


def place(client: DeltaClient, raw: dict, rate: float, live_enabled: bool) -> dict:
    if not live_enabled:
        raise OptionError("Live trading is off. Switch it on in Settings to send real orders.")
    plan = preview(client, raw, rate)
    if " ".join(str(raw.get("confirm", "")).upper().split()) != plan["phrase"]:
        raise OptionError(f'Type "{plan["phrase"]}" to send this real order.')
    pid = plan["product_id"]
    try:
        order = client.limit_order(pid, plan["side"], plan["contracts"], plan["price"], f"desk-o-{uuid.uuid4().hex[:18]}")
    except DeltaError as exc:
        raise OptionError(f"Delta refused the order: {exc}") from None
    filled = plan["contracts"] - order["unfilled"]
    out = {**plan, "order": order, "filled": filled, "bracket": None, "warning": None}
    if filled <= 0:
        out["warning"] = "Nothing filled: the price moved before the order reached Delta. Nothing was bought or sold."
        return out
    if filled < plan["contracts"]:
        out["warning"] = f"Only {filled} of {plan['contracts']} contracts filled; the rest was cancelled."
    if plan["stop"] or plan["target"]:
        try:
            client.bracket(pid, plan["stop"], plan["target"])
            out["bracket"] = {"stop": plan["stop"], "target": plan["target"]}
        except DeltaError as exc:
            note = (f"Delta did not take the stoploss/target ({exc}). The position is open without them: "
                    f"watch it, or set them on Delta.")
            out["warning"] = f"{out['warning']} {note}" if out["warning"] else note
    return out


def close(client: DeltaClient, symbol: str, live_enabled: bool) -> dict:
    """Close a live option position: an immediate limit at the best bid (selling a long) or ask (buying back a
    short), then cancel its stoploss and target. What does not fill stays open and is reported."""
    if not live_enabled:
        raise OptionError("Live trading is off. Switch it on in Settings to send real orders.")
    product = _option_product(client, symbol)
    try:
        pid = product["id"]
        size = client.position(pid)["size"]
        if not size:
            client.cancel_stops(pid)
            return {"symbol": product["symbol"], "closed": 0, "left": 0}
        quotes = client.ticker(product["symbol"]).get("quotes") or {}
        price = _num(quotes.get("best_bid" if size > 0 else "best_ask"))
        if not price:
            raise OptionError(f"Nobody is quoting {product['symbol']} on Delta now; close it on Delta.")
        order = client.limit_order(pid, "sell" if size > 0 else "buy", abs(size), round_tick(price, product["tick_size"]),
                                   f"desk-ox-{uuid.uuid4().hex[:17]}", reduce_only=True)
        left = order["unfilled"]
        if not left:
            client.cancel_stops(pid)
    except DeltaError as exc:
        raise OptionError(f"Delta refused the close: {exc}") from None
    return {"symbol": product["symbol"], "closed": abs(size) - left, "left": left, "order": order}


def hours_to(expiry: str, now: float | None = None) -> float:
    now = time.time() if now is None else now
    return max((expiry_time(expiry).timestamp() - now) / 3600, 0.0)


__all__ = ["DeltaOptionsPaper", "OptionError", "chain", "close", "fee_usd", "parse_symbol", "payoff", "place",
           "preview"]
