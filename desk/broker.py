"""Orders: validation, risk limits, the paper book, and live placement on Kite.

Every order, paper or live, takes the same path: ``preview`` checks it and
returns a one-time token with the exact phrase the user must type; ``place``
accepts that token and phrase once. A live order can therefore only be the one
the user was shown, and a double click cannot send it twice.
"""

from __future__ import annotations

import contextlib
import json
import math
import secrets
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path

from tradingagents.dataflows.symbols import from_kite, kite_instrument

from . import market, mcx
from .charges import commodity_charges, futures_charges, order_charges, same_day_delivery_charges
from .kite import KiteError, KiteMCP
from .settings import Settings, home

TOKEN_SECONDS = 120
ORDER_TAG = "tradesetu"
# SEBI's retail algo rules (from 1 April 2026): at most 10 API orders a second per client, and orders only from a
# static IP registered on the Kite Connect app. The desk stays under the rate itself and explains an IP refusal.
LIVE_ORDERS_PER_SECOND = 8


def explain_kite_refusal(message: str) -> str:
    text = str(message)
    low = text.lower()
    if "not allowed to place orders" in low or ("ip" in low.split() and "allowed" in low):
        return (f"{text}. Since 1 April 2026 Kite accepts API orders only from a static IP registered on your Kite "
                f"Connect app (developers.kite.trade → your app → IP Whitelist). Register the public IP of the machine "
                f"that runs kite-mcp-server, or run kite-mcp-server on a server with a static IP and point the desk at it.")
    if "429" in low or "too many requests" in low:
        return f"{text}. Kite allows at most 10 API orders a second; the order was not placed. Try again."
    return text
MIS_MARGIN_PCT = 20.0     # a paper intraday short sale needs about this much of its value in cash, as Zerodha asks
FUT_MARGIN_PCT = 12.0     # a futures order is held to the per-order limit by about its margin, not its contract value
DERIVATIVES = ("NFO", "BFO", "MCX")


def is_future(exchange: str, tradingsymbol: str) -> bool:
    """Kite names every futures contract ...FUT (NIFTY26DECFUT, GOLDM26DECFUT); options end in CE or PE."""
    return exchange in DERIVATIVES and tradingsymbol.endswith("FUT")


def multiplier(exchange: str, tradingsymbol: str) -> float:
    """Rupees per ₹1 of price per unit of order quantity: 1 on NSE/BSE, the lot factor on MCX (quantity in lots)."""
    return mcx.multiplier(exchange, tradingsymbol)


def fees(side: str, quantity: int, price: float, product: str, exchange: str, tradingsymbol: str):
    """The charges on one fill: MCX commodities, futures, options or shares."""
    if exchange == mcx.EXCHANGE:
        return commodity_charges(side, quantity, price, multiplier(exchange, tradingsymbol),
                                 option=not tradingsymbol.endswith("FUT"))
    if is_future(exchange, tradingsymbol):
        return futures_charges(side, quantity, price, exchange)
    return order_charges(side, quantity, price, product, exchange)


class OrderRejected(Exception):
    """The order failed validation; ``reasons`` lists every failed check."""

    def __init__(self, reasons: list[str]):
        super().__init__("; ".join(reasons))
        self.reasons = reasons


@dataclass
class Order:
    exchange: str
    tradingsymbol: str
    side: str                 # BUY / SELL
    quantity: int
    product: str = "CNC"      # CNC delivery, MIS intraday
    order_type: str = "LIMIT"  # LIMIT / MARKET / SL / SL-M
    price: float = 0.0
    trigger_price: float = 0.0
    variety: str = "regular"  # regular / amo
    # "open" starts or adds to a position, "close" reduces one. Empty: a BUY opens and a SELL closes. For F&O a SELL
    # that opens (writing an option, shorting a future) is taken only from an F&O algo. For shares only an intraday
    # (MIS) short sale ("open" SELL) and the buy that covers it ("close" BUY) carry an intent.
    intent: str = ""

    @classmethod
    def parse(cls, raw: dict) -> Order:
        """Build an order from untrusted input; raises OrderRejected."""
        problems = []

        def text(key, allowed, default=None):
            value = str(raw.get(key, default or "")).strip().upper()
            if value not in allowed:
                problems.append(f"{key} must be one of {', '.join(allowed)}")
            return value

        def number(key):
            value = raw.get(key, 0) or 0
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                problems.append(f"{key} must be a non-negative number")
                return 0.0
            return float(value)

        exchange = text("exchange", ("NSE", "BSE", "NFO", "BFO", "MCX"))
        side = text("side", ("BUY", "SELL"))
        derivative = exchange in DERIVATIVES
        product = text("product", ("NRML", "MIS") if derivative else ("CNC", "MIS"), "NRML" if derivative else "CNC")
        order_type = text("order_type", ("LIMIT", "MARKET", "SL", "SL-M"), "LIMIT")
        variety = str(raw.get("variety", "regular")).strip().lower()
        if variety not in ("regular", "amo"):
            problems.append("variety must be regular or amo")
        symbol = str(raw.get("tradingsymbol", "")).strip().upper()
        if not symbol or len(symbol) > 40 or not all(c.isalnum() or c in "&-_" for c in symbol):
            problems.append("tradingsymbol is not a valid NSE/BSE symbol")
        quantity = raw.get("quantity")
        if isinstance(quantity, float) and quantity.is_integer():
            quantity = int(quantity)
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            problems.append("quantity must be a whole number above zero")
            quantity = 0
        price, trigger = number("price"), number("trigger_price")
        if order_type in ("LIMIT", "SL") and price <= 0:
            problems.append(f"a {order_type} order needs a price")
        if order_type in ("SL", "SL-M") and trigger <= 0:
            problems.append(f"a {order_type} order needs a trigger price")
        for label, value in (("price", price), ("trigger price", trigger)):
            if value and not market.is_tick_multiple(value):
                problems.append(f"{label} {value} is not a multiple of the {market.TICK} tick")
        intent = str(raw.get("intent", "") or "").strip().lower()
        if intent not in ("", "open", "close"):
            problems.append("intent must be open or close")
        elif intent and not derivative and not (product == "MIS" and (intent, side) in (("open", "SELL"), ("close", "BUY"))):
            problems.append("Shares can be sold short only intraday (MIS): a short sale is an opening SELL and its "
                            "cover a closing BUY, both MIS. Delivery (CNC) shares cannot be sold short.")
        if exchange == mcx.EXCHANGE and symbol and mcx.name_of(symbol) is None:
            problems.append(f"{symbol} is not an MCX gold or silver contract; the desk trades only "
                            f"{', '.join(mcx.METALS)} on MCX")
        if problems:
            raise OrderRejected(problems)
        return cls(exchange, symbol, side, quantity, product, order_type,
                   price if order_type in ("LIMIT", "SL") else 0.0,
                   trigger if order_type in ("SL", "SL-M") else 0.0, variety, intent)

    @property
    def opens(self) -> bool:
        """Whether the order adds risk: a buy of shares, or an F&O order that opens a position."""
        return self.intent == "open" or (not self.intent and self.side == "BUY")

    @property
    def short_sale(self) -> bool:
        """An intraday short sale of shares (not F&O)."""
        return self.intent == "open" and self.side == "SELL" and self.exchange not in DERIVATIVES

    @property
    def future(self) -> bool:
        return is_future(self.exchange, self.tradingsymbol)

    @property
    def commodity(self) -> bool:
        return self.exchange == mcx.EXCHANGE

    @property
    def multiplier(self) -> float:
        return multiplier(self.exchange, self.tradingsymbol)

    @property
    def instrument(self) -> str:
        return f"{self.exchange}:{self.tradingsymbol}"

    @property
    def phrase(self) -> str:
        """What the user types to confirm exactly this order."""
        return f"{'SHORT SELL' if self.short_sale else self.side} {self.quantity} {self.tradingsymbol}"

    def kite_args(self) -> dict:
        args = {
            "variety": self.variety, "exchange": self.exchange, "tradingsymbol": self.tradingsymbol,
            "transaction_type": self.side, "quantity": self.quantity, "product": self.product,
            "order_type": self.order_type, "validity": "DAY", "tag": ORDER_TAG,
        }
        if self.price:
            args["price"] = self.price
        if self.trigger_price:
            args["trigger_price"] = self.trigger_price
        return args


def gtt_too_close(trigger: float, last_price: float) -> bool:
    """Whether Zerodha refuses a GTT trigger this close to the last price: within 0.25% for a price of ₹50 or more,
    within 9 paise below ₹50 (Zerodha's GTT terms)."""
    if not trigger or not last_price:
        return False
    gap = abs(trigger - last_price)
    return gap < 0.09 - 1e-9 if last_price < 50 else gap / last_price < 0.0025


def gtt_gap_text(last_price: float) -> str:
    return "9 paise" if last_price and last_price < 50 else "0.25%"


@dataclass
class Gtt:
    """A Good Till Triggered order: ``single`` (one trigger) or ``oco`` (target and stoploss, one cancels the other).

    Shares take delivery (CNC) GTTs; futures and options (NFO, BFO, MCX) take overnight (NRML) ones, the only products
    Zerodha allows a GTT for. An OCO sells a long position (stoploss below the target) or, for F&O only, buys back a
    short one (stoploss above the target)."""

    exchange: str
    tradingsymbol: str
    side: str
    quantity: int
    kind: str = "single"
    trigger: float = 0.0          # single
    limit: float = 0.0            # single: the limit price of the order the trigger sends
    target: float = 0.0           # oco: the target trigger (and its limit price)
    stop: float = 0.0             # oco: the stoploss trigger
    product: str = "CNC"
    stop_limit: float = 0.0       # oco: the limit price of the stoploss order (past the trigger so a fast fall still fills)

    @classmethod
    def parse(cls, raw: dict) -> Gtt:
        problems = []

        def number(key):
            value = raw.get(key, 0) or 0
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                problems.append(f"{key} must be a non-negative number")
                return 0.0
            return market.round_to_tick(float(value))

        exchange = str(raw.get("exchange", "")).strip().upper()
        side = str(raw.get("side", "")).strip().upper()
        kind = str(raw.get("kind", "single")).strip().lower()
        symbol = str(raw.get("tradingsymbol", "")).strip().upper()
        derivative = exchange in DERIVATIVES
        if exchange not in ("NSE", "BSE") and not derivative:
            problems.append("exchange must be NSE, BSE, NFO, BFO or MCX")
        product = str(raw.get("product") or ("NRML" if derivative else "CNC")).strip().upper()
        if product != ("NRML" if derivative else "CNC"):
            problems.append("Zerodha allows a GTT only for delivery (CNC) shares and overnight (NRML) futures and options")
        if side not in ("BUY", "SELL"):
            problems.append("side must be BUY or SELL")
        if kind not in ("single", "oco"):
            problems.append("kind must be single or oco")
        if not symbol or len(symbol) > 32 or not all(c.isalnum() or c in "&-_" for c in symbol):
            problems.append("tradingsymbol is not a valid symbol")
        quantity = raw.get("quantity")
        if isinstance(quantity, float) and quantity.is_integer():
            quantity = int(quantity)
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity <= 0:
            problems.append("quantity must be a whole number above zero")
            quantity = 0
        trigger, limit, target, stop, stop_limit = (number(k) for k in ("trigger", "limit", "target", "stop", "stop_limit"))
        if kind == "single":
            if trigger <= 0:
                problems.append("a GTT needs a trigger price")
            limit = limit or trigger
        elif kind == "oco":
            if side == "BUY" and not derivative:
                problems.append("a target + stoploss (OCO) GTT for shares is a SELL; Zerodha allows a buy OCO only for F&O")
            if target <= 0 or stop <= 0:
                problems.append("an OCO GTT needs a target and a stoploss")
            elif side == "SELL" and stop >= target:
                problems.append("an OCO GTT that sells needs a target above its stoploss")
            elif side == "BUY" and stop <= target:
                problems.append("an OCO GTT that buys back a short needs a stoploss above its target")
            stop_limit = stop_limit or stop
            if side == "SELL" and stop_limit > stop or side == "BUY" and stop_limit < stop:
                problems.append("the stoploss limit price must be at or past the stoploss trigger")
        if problems:
            raise OrderRejected(problems)
        return cls(exchange, symbol, side, quantity, kind, trigger, limit, target, stop, product, stop_limit)

    @property
    def instrument(self) -> str:
        return f"{self.exchange}:{self.tradingsymbol}"

    @property
    def phrase(self) -> str:
        return f"GTT {self.side} {self.quantity} {self.tradingsymbol}"

    def kite_args(self, last_price: float) -> dict:
        args = {"exchange": self.exchange, "tradingsymbol": self.tradingsymbol, "last_price": last_price,
                "transaction_type": self.side, "product": self.product}
        if self.kind == "single":
            return {**args, "trigger_type": "single", "trigger_value": self.trigger,
                    "quantity": self.quantity, "limit_price": self.limit}
        stop_limit = self.stop_limit or self.stop
        if self.side == "BUY":          # buying back a short: the stoploss is the upper trigger
            upper, lower = (self.stop, stop_limit), (self.target, self.target)
        else:
            upper, lower = (self.target, self.target), (self.stop, stop_limit)
        return {**args, "trigger_type": "two-leg",
                "upper_trigger_value": upper[0], "upper_quantity": self.quantity, "upper_limit_price": upper[1],
                "lower_trigger_value": lower[0], "lower_quantity": self.quantity, "lower_limit_price": lower[1]}

    @property
    def opens(self) -> bool:
        """A single-trigger GTT that opens a position (an entry), as against one that closes a held one."""
        return self.kind == "single" and self.side == "BUY" and self.exchange not in DERIVATIVES


class PaperBook:
    """A simulated account: cash, holdings and an order log, kept in one file."""

    def __init__(self, capital: float, path: Path | None = None):
        self.path = path or home() / "paper.json"
        self._lock = threading.RLock()
        self._state = {"cash": float(capital), "capital": float(capital), "positions": {}, "orders": [],
                       "gtts": []}
        try:
            stored = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(stored, dict) and {"cash", "positions", "orders"} <= set(stored):
                self._state = {**self._state, **stored}
        except (OSError, json.JSONDecodeError):
            pass

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._state, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def reset(self, capital: float) -> None:
        with self._lock:
            self._state = {"cash": float(capital), "capital": float(capital), "positions": {}, "orders": [],
                           "gtts": []}
            self._save()

    def snapshot(self) -> dict:
        with self._lock:
            return json.loads(json.dumps(self._state))

    def quantity(self, instrument: str) -> int:
        with self._lock:
            return int(self._state["positions"].get(instrument, {}).get("quantity", 0))

    @property
    def cash(self) -> float:
        with self._lock:
            return float(self._state["cash"])

    # -- simulated GTTs -----------------------------------------------------

    def add_gtt(self, gtt: Gtt, last_price: float, source: str) -> dict:
        with self._lock:
            record = {"id": f"PGTT{len(self._state['gtts']) + 1:05d}", **asdict(gtt), "status": "active",
                      "last_price": last_price, "source": source,
                      "created": market.now_ist().strftime("%Y-%m-%d %H:%M:%S")}
            self._state["gtts"].append(record)
            self._save()
            return dict(record)

    def gtts(self) -> list[dict]:
        with self._lock:
            return json.loads(json.dumps(self._state["gtts"]))

    def gtt(self, gtt_id: str) -> dict | None:
        return next((g for g in self.gtts() if g["id"] == gtt_id), None)

    def cancel_gtt(self, gtt_id: str) -> None:
        with self._lock:
            for record in self._state["gtts"]:
                if record["id"] == gtt_id and record["status"] == "active":
                    record["status"] = "cancelled"
            self._save()

    def check_gtts(self, price_of) -> list[dict]:
        """Fire the paper GTTs whose trigger the price has reached. ``price_of(instrument)`` -> price or None."""
        fired = []
        with self._lock:
            for record in self._state["gtts"]:
                if record["status"] != "active":
                    continue
                price = price_of(f"{record['exchange']}:{record['tradingsymbol']}")
                if not price:
                    continue
                if record["kind"] == "single":
                    # A trigger is hit when the price crosses it from where it stood at placement.
                    below = record["trigger"] < record["last_price"]
                    hit = price <= record["trigger"] if below else price >= record["trigger"]
                    leg = "trigger"
                elif record["side"] == "BUY":       # buys back a short: stoploss above, target below
                    hit, leg = (True, "target") if price <= record["target"] else \
                               (True, "stop") if price >= record["stop"] else (False, "")
                else:
                    hit, leg = (True, "target") if price >= record["target"] else \
                               (True, "stop") if price <= record["stop"] else (False, "")
                if not hit:
                    continue
                order = Order(record["exchange"], record["tradingsymbol"], record["side"], record["quantity"],
                              record["product"], "LIMIT", market.round_to_tick(price))
                try:
                    fill = self.fill(order, price)
                    record.update(status="triggered", leg=leg, fill_price=fill["fill_price"],
                                  order_id=fill["order_id"],
                                  triggered=market.now_ist().strftime("%Y-%m-%d %H:%M:%S"))
                except OrderRejected as exc:
                    record.update(status="rejected", reason=str(exc))
                fired.append(dict(record))
            if fired:
                self._save()
        return fired

    def settle(self, instrument: str, quantity: int, price: float, future: bool = False) -> dict:
        """Close an expired F&O position at its settlement price: an option's intrinsic value (0 when worthless),
        a future's final settlement price. ``quantity`` is signed: below zero for a short position."""
        exchange, symbol = instrument.split(":", 1)
        factor = multiplier(exchange, symbol)
        with self._lock:
            held = self._state["positions"].get(instrument, {"quantity": quantity, "average_price": 0.0})
            if future:
                charges = 0.0
                self._state["cash"] += (price - held["average_price"]) * quantity * factor
            else:
                # STT (0.15% of intrinsic value since 1 April 2026) on an exercised in-the-money option falls on its
                # buyer; the writer pays the intrinsic value.
                charges = price * quantity * factor * 0.0015 if price > 0 and quantity > 0 else 0.0
                self._state["cash"] += price * quantity * factor - charges
            self._state["positions"].pop(instrument, None)
            record = {"order_id": f"PEXP{len(self._state['orders']) + 1:06d}", "time_ist": market.now_ist().strftime("%Y-%m-%d %H:%M:%S"),
                      "instrument": instrument, "side": "SELL" if quantity > 0 else "BUY", "quantity": abs(quantity),
                      "fill_price": round(price, 2), "charges": round(charges, 2), "status": "EXPIRED"}
            self._state["orders"].append(record)
            self._save()
            return record

    def fill(self, order: Order, price: float) -> dict:
        """Execute ``order`` in full at ``price``; raises OrderRejected."""
        with self._lock:
            if order.exchange in DERIVATIVES:
                return self._fill_derivative(order, price)
            fees = order_charges(order.side, order.quantity, price, order.product, order.exchange)
            positions = self._state["positions"]
            held = positions.get(order.instrument, {"quantity": 0, "average_price": 0.0})
            if order.intent:
                return self._fill_short(order, price, fees, held)
            if order.side == "BUY" and held["quantity"] < 0:
                raise OrderRejected([f"The paper book is short {-held['quantity']} {order.tradingsymbol}: buy to cover "
                                     f"it intraday (MIS) first."])
            if order.side == "BUY":
                cost = fees.turnover + fees.total
                if cost > self._state["cash"] + 1e-6:
                    raise OrderRejected([f"paper cash ₹{self._state['cash']:,.2f} does not cover ₹{cost:,.2f}"])
                total = held["quantity"] + order.quantity
                held = {"quantity": total,
                        "average_price": (held["quantity"] * held["average_price"] + fees.turnover) / total}
                self._state["cash"] -= cost
                positions[order.instrument] = held
            else:
                if order.quantity > held["quantity"]:
                    raise OrderRejected([f"paper book holds {held['quantity']} {order.tradingsymbol}, "
                                         f"cannot sell {order.quantity}"])
                self._state["cash"] += fees.turnover - fees.total
                held = {**held, "quantity": held["quantity"] - order.quantity}
                if held["quantity"]:
                    positions[order.instrument] = held
                else:
                    positions.pop(order.instrument, None)
            record = {"order_id": f"PAPER{len(self._state['orders']) + 1:06d}",
                      "time_ist": market.now_ist().strftime("%Y-%m-%d %H:%M:%S"),
                      **asdict(order), "fill_price": round(price, 2), "charges": fees.as_dict(),
                      "status": "COMPLETE"}
            self._state["orders"].append(record)
            if order.product == "CNC":
                self._settle_same_day(record)
            self._save()
            return record

    def _settle_same_day(self, record: dict) -> None:
        """Delivery shares bought and sold the same day are squared off at intraday rates: give back to cash the
        delivery charges already taken on that quantity (the ledger corrects the reports the same way)."""
        day, instrument = record["time_ist"][:10], (record["exchange"], record["tradingsymbol"])
        today = [{**o, "price": o["fill_price"]} for o in self._state["orders"]
                 if o.get("status") == "COMPLETE" and o.get("product") == "CNC" and str(o.get("time_ist", ""))[:10] == day
                 and (o.get("exchange"), o.get("tradingsymbol")) == instrument]
        delivery = sum(order_charges(o["side"], o["quantity"], o["price"], "CNC", o["exchange"]).total for o in today)
        netted = same_day_delivery_charges(today)
        settled = sum(n if n is not None else order_charges(o["side"], o["quantity"], o["price"], "CNC", o["exchange"]).total
                      for o, n in zip(today, netted, strict=True))
        refunds = self._state.setdefault("same_day_refunds", {})
        key = f"{day}|{instrument[0]}:{instrument[1]}"
        due = round(delivery - settled, 2)
        self._state["cash"] += due - refunds.get(key, 0.0)
        if due:
            refunds[key] = due
            record["same_day_refund"] = round(due, 2)

    def _fill_short(self, order: Order, price: float, fees, held: dict) -> dict:
        """An intraday short sale of shares, or the buy that covers it. The position is held below zero; the sale
        adds its proceeds to cash and the cover pays for the buy back, so cash plus the position at the last price
        is the account's value either way."""
        positions = self._state["positions"]
        before = int(held["quantity"])
        if order.intent == "open":
            if before > 0:
                raise OrderRejected([f"The paper book holds {before} {order.tradingsymbol}; sell those before selling short."])
            margin = fees.turnover * MIS_MARGIN_PCT / 100
            if margin + fees.total > self._state["cash"] + 1e-6:
                raise OrderRejected([f"paper cash ₹{self._state['cash']:,.2f} does not cover the intraday margin of "
                                     f"about ₹{margin + fees.total:,.2f} for this short sale"])
            after = before - order.quantity
            average = (abs(before) * float(held["average_price"]) + order.quantity * price) / abs(after)
            self._state["cash"] += fees.turnover - fees.total
            positions[order.instrument] = {"quantity": after, "average_price": average, "short": True,
                                           "opened": held.get("opened") or market.now_ist().strftime("%Y-%m-%d")}
        else:
            if order.quantity > -before:
                raise OrderRejected([f"The paper book is short {max(-before, 0)} {order.tradingsymbol}; "
                                     f"it cannot buy back {order.quantity}."])
            cost = fees.turnover + fees.total
            self._state["cash"] -= cost
            if before + order.quantity:
                positions[order.instrument] = {**held, "quantity": before + order.quantity}
            else:
                positions.pop(order.instrument, None)
        record = {"order_id": f"PAPER{len(self._state['orders']) + 1:06d}",
                  "time_ist": market.now_ist().strftime("%Y-%m-%d %H:%M:%S"),
                  **asdict(order), "fill_price": round(price, 2), "charges": fees.as_dict(), "status": "COMPLETE"}
        self._state["orders"].append(record)
        self._save()
        return record

    def short_positions(self) -> dict[str, dict]:
        """The paper book's intraday short sales of shares, by instrument."""
        with self._lock:
            return {k: dict(v) for k, v in self._state["positions"].items()
                    if int(v.get("quantity", 0)) < 0 and k.split(":", 1)[0] not in DERIVATIVES}

    def _fill_derivative(self, order: Order, price: float) -> dict:
        """An F&O fill. Positions are signed (below zero is short). An option's premium moves cash both ways; a
        future moves cash only by its realised profit or loss. Margin is not blocked here: the F&O algo checks it
        before an entry. Whether a short may be opened is the order path's decision, not the book's."""
        charge = fees(order.side, order.quantity, price, order.product, order.exchange, order.tradingsymbol)
        positions = self._state["positions"]
        held = positions.get(order.instrument, {"quantity": 0, "average_price": 0.0})
        before, average = int(held["quantity"]), float(held["average_price"])
        signed = order.quantity if order.side == "BUY" else -order.quantity
        if order.future:
            closing = min(abs(signed), abs(before)) if before * signed < 0 else 0
            realised = closing * (price - average) * (1 if before > 0 else -1) * order.multiplier
            cash_change = realised - charge.total
        elif order.side == "BUY":
            cash_change = -(charge.turnover + charge.total)
        else:
            cash_change = charge.turnover - charge.total
        if cash_change < 0 and -cash_change > self._state["cash"] + 1e-6:
            raise OrderRejected([f"paper cash ₹{self._state['cash']:,.2f} does not cover ₹{-cash_change:,.2f}"])
        after = before + signed
        if after == 0:
            positions.pop(order.instrument, None)
        else:
            if before == 0 or before * signed > 0:
                average = (abs(before) * average + abs(signed) * price) / abs(after)
            elif before * after < 0:
                average = price                     # turned from long to short or back: the rest opened at this price
            positions[order.instrument] = {"quantity": after, "average_price": average}
        self._state["cash"] += cash_change
        record = {"order_id": f"PAPER{len(self._state['orders']) + 1:06d}",
                  "time_ist": market.now_ist().strftime("%Y-%m-%d %H:%M:%S"),
                  **asdict(order), "fill_price": round(price, 2), "charges": charge.as_dict(), "status": "COMPLETE"}
        self._state["orders"].append(record)
        self._save()
        return record


class Desk:
    """The order path shared by paper and live trading."""

    def __init__(self, settings: Settings, kite: KiteMCP, paper: PaperBook | None = None,
                 journal: Path | None = None, price_lookup=None, now=market.now_ist, ledger=None, notifier=None,
                 contract_lookup=None):
        from .notify import Notifier
        from .pnl import Ledger

        self.settings, self.kite, self._now = settings, kite, now
        self.ledger = ledger or Ledger((journal.parent / "fills.jsonl") if journal else None, now=now)
        self.notifier = notifier or Notifier(settings, (journal.parent / "alerts.jsonl") if journal else None, now=now)
        self._loss_state: dict[str, str] = {}       # mode -> the day its loss limit last tripped
        self.contract_lookup = contract_lookup      # (exchange, tradingsymbol) -> option contract, for F&O orders
        self.algo_claims = None                     # (instrument, source, mode) -> signed quantity the OTHER F&O algos and Pro Scalper trades hold (see held_by_others)
        self.flatten_day: str | None = None         # the day an account's loss limit last tripped (either account)
        self.flatten_days: dict[str, str] = {}      # mode -> the day its intraday algos close out
        self.paper = paper or PaperBook(settings.get("paper_capital"))
        self.journal = journal or home() / "orders.jsonl"
        self._price_lookup = price_lookup     # (yahoo_symbol) -> last close, when Kite is not connected
        self._tokens: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._sent: deque = deque()                 # monotonic times of recent live orders, for the rate cap
        self._rate_lock = threading.Lock()
        self.live_price = None                      # instrument -> price from Kite's live stream, or None
        self._screen_prices: dict[str, tuple[float, None]] = {}   # instrument with no price -> (ask again after, None)
        self._screen_lock = threading.Lock()

    # -- prices and account ------------------------------------------------

    def last_price(self, order_or_instrument) -> tuple[float | None, str]:
        """The last price for an instrument and where it came from."""
        instrument = getattr(order_or_instrument, "instrument", order_or_instrument)
        if self.live_price is not None:
            with contextlib.suppress(Exception):
                price = self.live_price(instrument)
                if price:
                    return price, "Kite live stream"
        if self.kite.connected and "get_ltp" in self.kite.tools:
            try:
                price = self.kite.ltp([instrument]).get(instrument)
                if price:
                    return price, "Kite last traded price"
            except KiteError:
                pass
        if self._price_lookup and not instrument.startswith(f"{mcx.EXCHANGE}:"):    # no delayed source for MCX
            exchange, symbol = instrument.split(":", 1)
            try:
                return float(self._price_lookup(from_kite(exchange, symbol))), "Yahoo last close (delayed)"
            except Exception:  # noqa: BLE001 - no price is a reportable state, not a crash
                pass
        return None, "no price available"

    SCREEN_MISS_SECONDS = 60        # an instrument with no price is not asked for again this long

    def screen_prices(self, instruments) -> dict[str, float | None]:
        """Last prices of many instruments for a screen (P&L, journal, funds, Telegram): the live stream first, then
        ONE Kite call for all the rest, then Yahoo's delayed close for shares only (Yahoo has no Indian futures or
        options, so asking for them only waits on the network). A price is always asked for afresh; an instrument
        nobody has a price for is not asked about again for a minute, so a screen that refreshes does not wait on it
        each time. Orders and algos keep using ``last_price``."""
        wanted = list(dict.fromkeys(i for i in instruments if i))
        out: dict[str, float | None] = {}
        clock = time.monotonic()
        rest = []
        for instrument in wanted:
            price = None
            if self.live_price is not None:
                with contextlib.suppress(Exception):
                    price = self.live_price(instrument) or None
            if price:
                out[instrument] = price
                continue
            with self._screen_lock:
                kept = self._screen_prices.get(instrument)
            if kept and kept[0] > clock:
                out[instrument] = kept[1]
            else:
                rest.append(instrument)
        if not rest:
            return out
        found: dict[str, float] = {}
        if self.kite.connected and "get_ltp" in self.kite.tools:
            with contextlib.suppress(KiteError):
                found = self.kite.ltp(rest)
        for instrument in rest:
            price = found.get(instrument)
            exchange, _, symbol = instrument.partition(":")
            if not price and self._price_lookup and exchange in ("NSE", "BSE"):
                with contextlib.suppress(Exception):      # no price is a reportable state, not a crash
                    price = float(self._price_lookup(from_kite(exchange, symbol)))
            out[instrument] = price or None
            with self._screen_lock:
                if price:
                    self._screen_prices.pop(instrument, None)
                else:
                    self._screen_prices[instrument] = (time.monotonic() + self.SCREEN_MISS_SECONDS, None)
        return out

    def orders_today(self, mode: str) -> int:
        today = self._now().strftime("%Y-%m-%d")
        count = 0
        try:
            with open(self.journal, encoding="utf-8") as handle:
                for line in handle:
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    opens = row.get("intent") == "open" or (not row.get("intent") and row.get("side") == "BUY")
                    if (row.get("mode") == mode and row.get("ok") and opens
                            and not str(row.get("source", "")).startswith("gtt:")
                            and str(row.get("time_ist", "")).startswith(today)):
                        count += 1
        except OSError:
            pass
        return count

    def live_holding(self, order: Order) -> int | None:
        """Shares of the order's symbol held at the broker for a delivery sell, or None if unknown: holdings
        (settled and T1), plus today's delivery (CNC) buys less today's delivery sells, which the broker lists under
        positions until the next day. Without today's buys a positional algo could not sell, the same day, shares
        it bought that morning when its stoploss is hit."""
        try:
            total = 0
            for row in self.kite.holdings():
                if str(row.get("tradingsymbol", "")).upper() == order.tradingsymbol:
                    total += int(row.get("quantity", 0) or 0) + int(row.get("t1_quantity", 0) or 0)
        except (KiteError, ValueError, TypeError):
            return None
        try:
            for row in self.kite.positions():
                if (str(row.get("tradingsymbol", "")).upper() == order.tradingsymbol
                        and str(row.get("product", "")).upper() == "CNC"
                        and str(row.get("exchange", order.exchange)).upper() == order.exchange):
                    if "day_buy_quantity" in row:          # today's activity only: carried shares are in holdings
                        total += int(row.get("day_buy_quantity") or 0) - int(row.get("day_sell_quantity") or 0)
                    else:
                        total += int(row.get("quantity") or 0) - int(row.get("overnight_quantity") or 0)
        except (KiteError, ValueError, TypeError):
            pass                     # holdings alone: a same-day sell may be refused, never a short sale allowed
        return max(total, 0)

    # -- the order path ----------------------------------------------------

    def preview(self, raw: dict, mode: str, allow_short: bool = False, source: str = "", stop=None,
                manual: bool = False, fill_price: float | None = None, protective: bool = False,
                deferred: bool = False) -> dict:
        """Check an order and, if it passes, issue the token that places it.

        ``allow_short`` lets an F&O order with intent "open" sell: write an option or short a future. Only the F&O
        algo engine passes it, for a leg of a structure the user armed; a manual order never opens a short.
        ``source`` names the algo placing the order: a closing order from an F&O algo is checked against that
        algo's share of the account's position, not the account's net, which other algos' legs also make up.
        ``stop`` is the stoploss price the user plans for a manual order (``manual``): the loss at that stoploss is
        checked against the risk limit per trade in Settings.
        ``deferred``: the order is sent later, when a price is reached (a chart order that waits), so the trade
        window and market hours are checked when it is sent, not now.
        """
        if mode not in ("paper", "live"):
            raise OrderRejected(["mode must be paper or live"])
        order = Order.parse(raw)
        cfg = self.settings.all()
        errors, warnings = [], []

        if cfg["kill_switch"] and order.opens:
            errors.append("The kill switch is on: no new short sales. Turn it off in Settings. Buying back a short "
                          "still goes through." if order.short_sale else
                          "The kill switch is on: no new buys. Turn it off in Settings. Sells are still allowed."
                          if not order.intent else
                          "The kill switch is on: no new F&O positions. Orders that close a position still go through.")
        commodity = order.commodity
        session = mcx.session_status(self._now()) if commodity else market.session_status(self._now())
        ltp, ltp_source = self.last_price(order)
        window = self.mcx_window_status() if commodity else self.window_status()
        if commodity and mode == "paper" and not session["open"]:
            errors.append(f"MCX is closed ({session['note']}). Paper MCX orders fill only in the MCX session.")
        elif cfg["enforce_trade_window"] and not deferred:
            if order.opens and not window["entries"]:
                errors.append(f"New {'short sales' if order.short_sale else 'buys' if not order.intent else 'positions'} are taken only between "
                              f"{window['trade_start']} and {window['trade_end']} IST "
                              f"on {'MCX ' if commodity else ''}trading days (your "
                              f"{'MCX ' if commodity else ''}trade window in Settings). It is {window['time']} IST.")
            elif not order.opens and not session["open"] and mode == "paper":
                errors.append("The market is closed. Paper sells fill only during market hours."
                              if not order.intent else "The market is closed. Paper orders fill only during market hours.")
        reference = order.price or ltp
        if mode == "paper" and ltp and order.order_type == "LIMIT":
            reference = ltp      # a paper limit fills at the last price
        given_fill = fill_price if mode == "paper" and fill_price and fill_price > 0 else None
        if given_fill:
            reference = given_fill
        if reference is None:
            errors.append("No price is available to value this order. Connect Kite or use a LIMIT price.")
        value = (reference or 0) * order.quantity * order.multiplier

        risk = self._risk_check(order, reference, stop, cfg, errors) if manual and order.opens else None

        # The size and count limits cap new risk. They never stand in the way of
        # an exit: a position that has grown past the limit must still be closable.
        # A futures order is weighed by about its margin; an option by its premium.
        margin_pct = cfg["mcx_margin_pct"] if commodity else FUT_MARGIN_PCT
        weighed = value * margin_pct / 100 if order.future else value
        if order.opens and weighed > cfg["max_order_value"]:
            what = f"Margin of about ₹{weighed:,.0f} ({margin_pct:g}% of ₹{value:,.0f})" if order.future \
                else f"Order value ₹{value:,.0f}"
            errors.append(f"{what} is above your ₹{cfg['max_order_value']:,.0f} limit per order.")
        if order.opens and self.orders_today(mode) >= cfg["max_orders_per_day"]:
            errors.append(f"You have reached your limit of {cfg['max_orders_per_day']} {mode} orders today.")
        derivative = order.exchange in DERIVATIVES
        band = 25 if derivative else 5             # option premiums move far more than shares
        if derivative:
            contract = self.contract_lookup(order.exchange, order.tradingsymbol) if self.contract_lookup else None
            if contract is None:
                errors.append(f"{order.instrument} is not a contract the desk knows. Open "
                              f"{'F&O → MCX gold & silver' if commodity else 'F&O'}, refresh the contract list from "
                              f"Kite, and pick it from the list.")
            else:
                tick = float(contract.get("tick_size") or 0)
                for label, price in (("price", order.price), ("trigger price", order.trigger_price)):
                    if tick and price and not market.is_tick_multiple(price, tick):
                        errors.append(f"The {label} {price:g} is not a multiple of this contract's ₹{tick:g} tick.")
                if commodity and int(contract.get("lot_size") or 1) != 1:
                    errors.append(f"Kite lists {order.tradingsymbol} with a lot size of {contract.get('lot_size')}, not 1: "
                                  f"its quantity convention has changed and the desk cannot value it safely. Not placed.")
                if commodity and order.opens and mcx.in_delivery_window(contract["expiry"], self._now(), cfg["mcx_exit_days"]):
                    errors.append(f"{order.tradingsymbol} expires {contract['expiry']} and is compulsorily delivered. "
                                  f"The desk opens no position within {cfg['mcx_exit_days']} days of expiry (Settings): "
                                  f"Zerodha does not take retail positions into physical delivery and squares them off "
                                  f"before it. Trade the next contract.")
                elif commodity and mcx.in_delivery_window(contract["expiry"], self._now(), cfg["mcx_exit_days"]):
                    warnings.append(f"{order.tradingsymbol} is inside the desk's {cfg['mcx_exit_days']}-day delivery "
                                    f"cut-off. Close it now: Zerodha squares off physically settled MCX positions before "
                                    f"the delivery period (see its 'MCX precious metals expiry' bulletin).")
                lot = int(contract.get("lot_size") or 1)
                if order.quantity % lot:
                    errors.append(f"F&O quantity must be a whole number of lots: {lot} a lot for this contract.")
                freeze = int(contract.get("freeze_quantity") or 0)
                if freeze and order.quantity > freeze:
                    errors.append(f"The exchange accepts at most {freeze} in one order for this contract.")
                if contract["expiry"] < self._now().strftime("%Y-%m-%d"):
                    errors.append("This contract has expired.")
                elif contract["expiry"] == self._now().strftime("%Y-%m-%d") and order.side == "BUY" and not order.future:
                    warnings.append("This option expires today: its premium can fall to zero within hours.")
            if order.order_type != "LIMIT" and not (protective and order.order_type == "SL" and not order.opens):
                errors.append("F&O is traded with LIMIT orders only here: market orders on options can fill "
                              "far from the last price.")
            if order.intent == "open" and order.side == "SELL":
                if not allow_short:
                    errors.append("Opening a short position (writing an option or selling a future) is done only by an "
                                  "armed F&O algo, never by a single order.")
            elif order.side == "SELL" or order.intent == "close":
                held = self.paper.quantity(order.instrument) if mode == "paper" else self.live_position(order)
                # The account nets every owner's position in a contract: a Pro Scalper buy of a strike an F&O algo
                # is short shows as 0 held. An owner closing its own trade counts only what the others do not hold.
                if held is not None and (
                        (source.startswith(("fno:", "chart:")) and order.intent == "close") or source.startswith("scalp:")):
                    held -= self.held_by_others(order.instrument, source, mode)
                if held is None:
                    errors.append("Could not read your positions to check this order.")
                elif order.side == "SELL" and order.quantity > held:
                    errors.append(f"You hold {held} of {order.tradingsymbol}; selling {order.quantity} would "
                                  + ("open a short future, which only an armed F&O algo does." if order.future else
                                     "write (short) options, which this desk does not do.")
                                  if not order.intent else
                                  f"You hold {held} of {order.tradingsymbol}; a closing sell of {order.quantity} would "
                                  f"open a short.")
                elif order.side == "BUY" and order.quantity > -held:
                    errors.append(f"You are short {max(-held, 0)} of {order.tradingsymbol}; a closing buy of "
                                  f"{order.quantity} would open a long.")
        if not derivative and order.intent:
            self._check_short(order, mode, manual, value, errors)
        elif not derivative and order.side == "BUY" and mode == "paper" and self.paper.quantity(order.instrument) < 0:
            errors.append(f"The paper book is short {-self.paper.quantity(order.instrument)} {order.tradingsymbol}. "
                          f"Buy to cover it intraday (MIS) first.")
        # An algo's closing order is priced off the bid/ask so that it fills now; the exchange still fills it at the
        # best price on offer, and refusing it leaves a stoploss or an exit undone, so it is not held to the band
        # when it sits on the filling side of the last price. Nor is an F&O limit within 4 ticks of the last price:
        # on a ₹0.15 option one ₹0.05 tick is 33%.
        tick = float((contract or {}).get("tick_size") or 0.05) if derivative else 0.0
        if order.order_type == "LIMIT" and ltp and order.price and not protective and not deferred \
                and abs(order.price - ltp) > 4 * tick + 1e-9 \
                and not (order.intent == "close" and source.startswith(("fno:", "scalp:"))
                         and (order.price <= ltp if order.side == "SELL" else order.price >= ltp)):
            # (a deferred order's limit is set from the price it waits for, not typed, so it may sit far away)
            away = (order.price - ltp) / ltp * 100
            if order.side == "BUY" and away > band:
                errors.append(f"Buy limit ₹{order.price:,.2f} is {away:.1f}% above the last price ₹{ltp:,.2f}.")
            if order.side == "SELL" and away < -band:
                errors.append(f"Sell limit ₹{order.price:,.2f} is {-away:.1f}% below the last price ₹{ltp:,.2f}.")
        if order.order_type in ("MARKET", "SL-M"):
            warnings.append("A market order fills at whatever price is available. A LIMIT is safer, "
                            "and Kite may reject market orders sent without market protection.")

        fill_price = None
        if mode == "paper":
            # The paper book keeps no resting orders: an order fills now, at
            # the last price, or it is refused.
            if order.order_type in ("SL", "SL-M"):
                errors.append("The paper book does not hold stop orders. Use LIMIT or MARKET.")
            elif given_fill:
                fill_price = market.round_to_tick(float(given_fill))
            elif ltp is None:
                if order.order_type == "LIMIT":
                    fill_price = order.price
                    warnings.append("No market price is available, so this fills at your limit price.")
                else:
                    errors.append("The paper book needs a price to fill at.")
            elif order.order_type == "LIMIT" and order.side == "BUY" and order.price < ltp:
                errors.append(f"A buy limit of ₹{order.price:,.2f} is below the last price ₹{ltp:,.2f} and "
                              f"would not fill now. The paper book keeps no pending orders.")
            elif order.order_type == "LIMIT" and order.side == "SELL" and order.price > ltp:
                errors.append(f"A sell limit of ₹{order.price:,.2f} is above the last price ₹{ltp:,.2f} and "
                              f"would not fill now. The paper book keeps no pending orders.")
            else:
                fill_price = ltp
            if order.side == "SELL" and not derivative and not order.intent \
                    and order.quantity > self.paper.quantity(order.instrument):
                errors.append(f"The paper book holds {self.paper.quantity(order.instrument)} "
                              f"{order.tradingsymbol}; it cannot sell {order.quantity}.")
            warnings.append("Paper orders fill at once, in full, at the last price. "
                            "A real order may fill partly, later, or not at all.")
        else:
            if not cfg["live_enabled"]:
                errors.append("Live trading is switched off. Enable it in Settings.")
            if not self.kite.connected:
                errors.append("Not connected to Kite.")
            elif not self.kite.can_trade:
                errors.append("The connected Kite server is read-only: it has no place_order tool. "
                              "Zerodha's hosted server (mcp.kite.trade) does not place orders; "
                              "self-host kite-mcp-server with your Kite Connect API key.")
            if order.variety == "amo" and commodity:
                errors.append("The desk sends MCX orders only during the MCX session, not as AMO.")
            if order.variety == "amo" and cfg["enforce_trade_window"] and order.opens:
                errors.append("After-market buys are outside your trade window. Turn the window off in "
                              "Settings to send AMO buys.")
            if order.variety == "regular" and not session["open"]:
                errors.append(f"MCX is closed. {session['note']}" if commodity else
                              "The market is closed. Send this as an AMO (after-market order) instead.")
            if order.variety == "amo" and session["open"]:
                errors.append("The market is open. Send a regular order, not an AMO.")
            if order.side == "SELL" and order.product == "CNC" and self.kite.connected:
                held = self.live_holding(order)
                if held is None:
                    errors.append("Could not read your holdings to check this delivery sell.")
                elif order.quantity > held:
                    errors.append(f"You hold {held} {order.tradingsymbol}; a delivery (CNC) sell of "
                                  f"{order.quantity} would be a short sale.")
            if order.product == "MIS":
                warnings.append(f"MIS is intraday: Zerodha squares it off shortly before the MCX close "
                                f"({session['closes']} IST today) if you do not." if commodity else
                                "MIS is intraday: Zerodha squares it off around 15:20 IST if you do not.")

        charges = None
        if reference:
            charges = fees(order.side, order.quantity, reference, order.product, order.exchange,
                           order.tradingsymbol).as_dict()
        result = {
            "ok": not errors, "mode": mode, "order": asdict(order), "errors": errors, "warnings": warnings,
            "last_price": ltp, "last_price_source": ltp_source, "value": round(value, 2),
            "charges": charges, "session": session, "phrase": order.phrase, "token": None, "risk": risk,
        }
        if not errors:
            token = secrets.token_urlsafe(24)
            with self._lock:
                now = time.monotonic()
                self._tokens = {t: v for t, v in self._tokens.items() if v["expires"] > now}
                self._tokens[token] = {"order": order, "mode": mode, "expires": now + TOKEN_SECONDS,
                                       "fill_price": fill_price}
            result["token"], result["expires_in"] = token, TOKEN_SECONDS
        return result

    def _check_short(self, order: Order, mode: str, manual: bool, value: float, errors: list) -> None:
        """An intraday short sale of shares, or its cover: only by hand, never against a long, never more back than
        is short. The kill switch, trade window and size limits count a short sale as a new position (it opens)."""
        held = self.paper.quantity(order.instrument) if mode == "paper" else self.live_intraday_position(order)
        if held is None:
            errors.append("Could not read your intraday positions from Kite to check this order.")
        elif order.short_sale:
            if not manual:
                errors.append("Shares are sold short only by an order you confirm, never by an algo.")
            if held > 0:
                errors.append(f"You hold {held} {order.tradingsymbol}{' intraday' if mode == 'live' else ''}. "
                              f"Sell those first; a short sale starts from no position.")
            if mode == "paper" and value and value * MIS_MARGIN_PCT / 100 > self.paper.cash:
                errors.append(f"Paper cash ₹{self.paper.cash:,.0f} does not cover the intraday margin of about "
                              f"₹{value * MIS_MARGIN_PCT / 100:,.0f} ({MIS_MARGIN_PCT:g}% of the order value).")
        elif order.quantity > -held:
            errors.append(f"You are short {max(-held, 0)} {order.tradingsymbol}; buying back {order.quantity} "
                          f"would {'buy more than you sold' if held < 0 else 'not cover anything'}.")

    def live_intraday_position(self, order: Order) -> int | None:
        """Net intraday (MIS) quantity of a share at the broker, below zero when short, or None if unknown."""
        try:
            return sum(int(row.get("quantity") or 0) for row in self.kite.positions()
                       if str(row.get("tradingsymbol", "")).upper() == order.tradingsymbol
                       and str(row.get("exchange", "")).upper() == order.exchange
                       and str(row.get("product", "")).upper() == "MIS")
        except (KiteError, ValueError, TypeError):
            return None

    def _risk_check(self, order: Order, entry: float | None, stop, cfg: dict, errors: list) -> dict | None:
        """The loss if a manual order's planned stoploss is hit, against the risk limit per trade."""
        capital = cfg["risk_capital"] or cfg["paper_capital"]
        if stop in (None, "", 0):
            if cfg["require_stoploss"] and order.exchange not in DERIVATIVES:
                errors.append("Your Settings ask for a stoploss on every new trade. Enter the stoploss price on the "
                              "ticket" + (" (above the price for a short sale)." if order.short_sale else
                                          " (Work out quantity sizes the buy from it)."))
            return None
        if isinstance(stop, bool) or not isinstance(stop, (int, float)) or not math.isfinite(stop) or stop <= 0:
            errors.append("The stoploss must be a price above zero.")
            return None
        stop = float(stop)
        if not entry:
            return None
        if (order.side == "BUY" and stop >= entry) or (order.side == "SELL" and stop <= entry):
            errors.append(f"The stoploss ₹{stop:,.2f} must be {'below' if order.side == 'BUY' else 'above'} the "
                          f"entry price ₹{entry:,.2f}.")
            return None
        from .sizing import trade_risk
        loss = trade_risk(order.side, order.quantity, entry, stop, order.product, order.exchange, order.tradingsymbol,
                          order.multiplier)
        share = loss / capital * 100 if capital else 0.0
        if cfg["max_risk_pct"] and share > cfg["max_risk_pct"]:
            errors.append(f"If the stoploss ₹{stop:,.2f} is hit this trade loses about ₹{loss:,.0f}, {share:.1f}% of "
                          f"your ₹{capital:,.0f} capital. Your limit is {cfg['max_risk_pct']:g}% a trade (Settings). "
                          f"Buy fewer: Work out quantity on the ticket gives the size.")
        return {"stop": stop, "loss": round(loss, 2), "of_capital_pct": round(share, 2), "capital": round(capital, 2),
                "limit_pct": cfg["max_risk_pct"]}

    def mcx_window_status(self) -> dict:
        """Where the clock stands against the MCX trade window in Settings (inside the MCX session)."""
        cfg, now = self.settings.all(), self._now()
        clock, session = now.strftime("%H:%M"), mcx.session_status(now)
        start = max(cfg["mcx_trade_start"], session["opens"] or "99:99")
        end = min(cfg["mcx_trade_end"], session["closes"])
        return {"time": clock, "weekday": session["opens"] is not None, "entries": start <= clock < end,
                "market": session["open"], "trade_start": start if session["opens"] else cfg["mcx_trade_start"],
                "trade_end": end, "square_off": False, "square_off_at": session["closes"]}

    def window_status(self) -> dict:
        """Where the clock stands against the trade window in Settings."""
        cfg, now = self.settings.all(), self._now()
        clock = now.strftime("%H:%M")
        weekday = market.is_trading_day(now)
        return {"time": clock, "weekday": weekday,
                "entries": weekday and cfg["trade_start"] <= clock < cfg["trade_end"],
                "square_off": weekday and clock >= cfg["square_off"],
                "market": weekday and "09:15" <= clock < "15:30",
                "trade_start": cfg["trade_start"], "trade_end": cfg["trade_end"], "square_off_at": cfg["square_off"]}

    def place(self, token: str, phrase: str) -> dict:
        """Place the previewed order once the user has typed its phrase. The token works once."""
        pending = self._take(token)
        subject = pending.get("gtt") or pending["order"]
        if " ".join(str(phrase).upper().split()) != subject.phrase:
            raise OrderRejected([f'Type "{subject.phrase}" exactly to confirm.'])
        return self._execute_gtt(pending, "manual") if pending.get("gtt") else self._execute(pending, "manual")

    # -- GTT ----------------------------------------------------------------

    def gtt_preview(self, raw: dict, mode: str, protective: bool = False, source: str = "") -> dict:
        """Check a GTT and issue the token that places it. ``protective``: it only closes a position held (a chart
        order's stoploss and target), so the kill switch and the size limit do not stop it."""
        if mode not in ("paper", "live"):
            raise OrderRejected(["mode must be paper or live"])
        gtt = Gtt.parse(raw)
        cfg = self.settings.all()
        errors, warnings = [], []
        derivative = gtt.exchange in DERIVATIVES
        if cfg["kill_switch"] and not protective and (gtt.side == "BUY" or derivative):
            errors.append("The kill switch is on: no new positions. Turn it off in Settings.")
        ltp, price_source = self.last_price(gtt.instrument)
        if not ltp:
            errors.append("No price is available for this symbol; a GTT needs the last price.")
        worst = max(gtt.trigger, gtt.limit, gtt.target, gtt.stop)
        value = worst * gtt.quantity * (multiplier(gtt.exchange, gtt.tradingsymbol) if derivative else 1)
        future = is_future(gtt.exchange, gtt.tradingsymbol)
        margin_pct = (cfg["mcx_margin_pct"] if gtt.exchange == mcx.EXCHANGE else FUT_MARGIN_PCT) if future else 100
        weighed = value * margin_pct / 100       # a future is weighed by about its margin, as in preview()
        if not protective and (gtt.side == "BUY" or derivative) and weighed > cfg["max_order_value"]:
            what = f"Margin of about ₹{weighed:,.0f} ({margin_pct:g}% of ₹{value:,.0f})" if future else \
                f"Order value ₹{value:,.0f}"
            errors.append(f"{what} is above your ₹{cfg['max_order_value']:,.0f} limit per order.")
        if ltp and gtt.kind == "single" and gtt_too_close(gtt.trigger, ltp):
            errors.append(f"The trigger ₹{gtt.trigger:,.2f} is within {gtt_gap_text(ltp)} of the last price "
                          f"₹{ltp:,.2f}. Zerodha rejects such GTTs; place a normal order instead.")
        low, high = sorted((gtt.stop, gtt.target))
        if ltp and gtt.kind == "oco" and not low < ltp < high:
            errors.append(f"The last price ₹{ltp:,.2f} must lie between the stoploss ₹{gtt.stop:,.2f} "
                          f"and the target ₹{gtt.target:,.2f}.")
        if mode == "paper":
            held = self.paper.quantity(gtt.instrument)
            if protective and derivative and source.startswith("chart:"):
                held -= self.held_by_others(gtt.instrument, source, mode)     # its own position, not the account's net
            closing = protective or gtt.kind == "oco" or (gtt.side == "SELL" and not derivative)
            if closing and gtt.side == "SELL" and gtt.quantity > held:
                errors.append(f"The paper book holds {max(held, 0)} {gtt.tradingsymbol}; a GTT cannot sell {gtt.quantity}.")
            if closing and gtt.side == "BUY" and gtt.quantity > -held:
                errors.append(f"The paper book is short {max(-held, 0)} {gtt.tradingsymbol}; a GTT cannot buy back "
                              f"{gtt.quantity}.")
            warnings.append("A paper GTT is checked about once a minute against the last price and fills in "
                            "full at that price. A real GTT sends a limit order that may not fill.")
        else:
            if not cfg["live_enabled"]:
                errors.append("Live trading is switched off. Enable it in Settings.")
            if not self.kite.connected:
                errors.append("Not connected to Kite.")
            elif "place_gtt_order" not in self.kite.tools:
                errors.append("The connected Kite server has no GTT tool (the hosted server is read-only).")
            kept_by_desk = getattr(getattr(self.kite, "active", None), "local_gtt", None) is not None
            if kept_by_desk:
                label = getattr(self.kite.active, "label", "This broker")
                if getattr(self.kite.active, "resting_stops", False):
                    warnings.append(f"{label} has no GTT of its own, so TradeSetu keeps this one. The stoploss is "
                                    f"placed at {label} as a stoploss (SL) order, so it works even if the desk stops "
                                    "during the day. The target is watched by the desk (every 2 seconds): when it is "
                                    "reached, the desk cancels the SL order and sells at the target. The SL order is a "
                                    "day order: the desk places it again each morning, so keep the desk running.")
                else:
                    warnings.append(f"{label} has no GTT of its own, so TradeSetu keeps this one: it checks the price "
                                    "every 2 seconds in market hours and sends a limit order when the trigger is "
                                    "crossed. It works ONLY while this desk is running and signed in to " + label + ".")
            else:
                warnings.append(("A GTT on a futures or options contract lasts until the contract expires"
                                 if derivative else "A GTT is valid for one year") + " and triggers only once. When it "
                                "triggers, Zerodha sends a limit order, which fills only if the market trades at that "
                                "price. " + ("F&O GTTs are overnight (NRML)." if derivative else
                                             "GTTs are for delivery (CNC); a sell needs the shares in your demat when it triggers."))
        result = {"ok": not errors, "mode": mode, "gtt": asdict(gtt), "errors": errors, "warnings": warnings,
                  "last_price": ltp, "last_price_source": price_source, "value": round(value, 2),
                  "phrase": gtt.phrase, "token": None}
        if not errors:
            token = secrets.token_urlsafe(24)
            with self._lock:
                now = time.monotonic()
                self._tokens = {t: v for t, v in self._tokens.items() if v["expires"] > now}
                self._tokens[token] = {"gtt": gtt, "mode": mode, "expires": now + TOKEN_SECONDS, "ltp": ltp,
                                       "protective": protective}
            result["token"], result["expires_in"] = token, TOKEN_SECONDS
        return result

    def auto_gtt(self, raw: dict, mode: str, source: str, protective: bool = False) -> dict:
        """Place a GTT for an algo or the scanner: every check, no typed phrase."""
        review = self.gtt_preview(raw, mode, protective=protective, source=source)
        if not review["ok"]:
            raise OrderRejected(review["errors"])
        return self._execute_gtt(self._take(review["token"]), source)

    def _execute_gtt(self, pending: dict, source: str) -> dict:
        gtt, mode = pending["gtt"], pending["mode"]
        cfg = self.settings.all()
        if cfg["kill_switch"] and not pending.get("protective") and (gtt.side == "BUY" or gtt.exchange in DERIVATIVES):
            raise OrderRejected(["The kill switch is on."])
        if mode == "live" and not cfg["live_enabled"]:
            raise OrderRejected(["Live trading is switched off."])
        entry = {"time_ist": self._now().strftime("%Y-%m-%d %H:%M:%S"), "mode": mode, "source": source,
                 "gtt": True, **asdict(gtt), "price": gtt.trigger or gtt.target}
        try:
            if mode == "paper":
                record = self.paper.add_gtt(gtt, pending["ltp"], source)
                entry.update(ok=True, order_id=record["id"])
            else:
                answer = self.kite.place_gtt(gtt.kite_args(pending["ltp"]))
                gtt_id = answer.get("trigger_id") if isinstance(answer, dict) else None
                if gtt_id is None:
                    raise KiteError(f"Kite did not return a GTT id: {answer}")
                entry.update(ok=True, order_id=str(gtt_id))
        except (KiteError, OrderRejected) as exc:
            entry.update(ok=False, error=str(exc))
            self._journal(entry)
            raise OrderRejected([str(exc)]) from exc
        self._journal(entry)
        return entry

    def gtt_status(self, mode: str, gtt_id: str) -> dict | None:
        """One GTT as ``{status, leg?, fill_price?}``; None when the broker no longer lists it."""
        if mode == "paper":
            return self.paper.gtt(gtt_id)
        for row in self.kite.gtts():
            if str(row.get("id")) == str(gtt_id):
                out = {"status": str(row.get("status", "")).lower(), "raw": row}
                if row.get("leg") in ("stop", "target"):      # a GTT the desk keeps says which leg fired
                    out["leg"] = row["leg"]
                return out
        return None

    def cancel_gtt(self, mode: str, gtt_id: str) -> None:
        if mode == "paper":
            self.paper.cancel_gtt(gtt_id)
        else:
            self.kite.delete_gtt(gtt_id)

    def live_position(self, order: Order) -> int | None:
        """Net quantity of an F&O contract held at the broker, or None if unknown."""
        try:
            return sum(int(row.get("quantity") or 0) for row in self.kite.positions()
                       if str(row.get("tradingsymbol", "")).upper() == order.tradingsymbol
                       and str(row.get("exchange", "")).upper() == order.exchange)
        except (KiteError, ValueError, TypeError):
            return None

    def held_by_others(self, instrument: str, source: str, mode: str) -> int:
        """The signed quantity of ``instrument`` that owners other than ``source`` hold in ``mode``: the F&O algos'
        and Pro Scalper's open trades (``algo_claims``, from their own books), plus what every other source the desk
        placed for (a chart order, a manual or Telegram order) still holds by its fills in the P&L ledger. A trade
        made outside the desk (in the Kite app) is nobody's here, so it never lets an owner sell more than the
        account holds."""
        claimed = self.algo_claims(instrument, source, mode) if self.algo_claims else 0
        exchange, symbol = instrument.split(":", 1)
        try:
            rest = self.ledger.open_by_source(mode, exchange, symbol)
        except Exception:  # noqa: BLE001 - an unreadable ledger leaves the algos' claims, the stricter check
            rest = {}
        # A chart order placed at once is booked as "manual" (the typed order), so to a chart order manual fills
        # may be its own: it is let close what it and manual hold together, never past the account's own position.
        own = {source, "manual"} if source.startswith("chart:") else {source}
        # Trades placed outside the desk stay nobody's: counting them as another owner's could let an owner sell
        # past the account's own position (an algo's position closed in the broker's app would read as a short).
        return claimed + sum(quantity for name, quantity in rest.items()
                             if name not in own and name != "outside" and not name.startswith(("fno:", "scalp:")))

    def settle_paper_options(self, spot_at) -> list[dict]:
        """Close paper option positions whose expiry has passed, at intrinsic value.

        ``spot_at(underlying, expiry)`` gives the underlying's closing level on the expiry day.
        """
        if not self.contract_lookup:
            return []
        now = self._now()
        today, after_close = now.strftime("%Y-%m-%d"), now.time() >= market.CLOSE
        settled = []
        for instrument, held in self.paper.snapshot()["positions"].items():
            exchange, symbol = instrument.split(":", 1)
            quantity = int(held["quantity"])
            if exchange not in DERIVATIVES or exchange == mcx.EXCHANGE or not quantity:
                continue                # MCX positions are closed before delivery (close_paper_mcx), never settled
            contract = self.contract_lookup(exchange, symbol)
            if contract is None or contract["expiry"] > today or (contract["expiry"] == today and not after_close):
                continue
            spot = spot_at(contract["underlying"], contract["expiry"])
            if not spot:
                continue
            future = contract.get("type") == "FUT"
            if future:
                price = float(spot)
            else:
                price = max(spot - contract["strike"], 0) if contract["type"] == "CE" else max(contract["strike"] - spot, 0)
            record = self.paper.settle(instrument, quantity, price, future=future)
            # Book the close under the source that opened it, so the P&L pairs the two.
            opening = "BUY" if quantity > 0 else "SELL"
            opens = [f for f in self.ledger.fills() if f.get("mode") == "paper" and f["exchange"] == exchange
                     and f["tradingsymbol"] == symbol and f["side"] == opening]
            source = opens[-1]["source"] if opens else "manual"
            self.ledger.add("paper", source, exchange, symbol, record["side"], abs(quantity), max(price, 0.0001),
                            "NRML", record["charges"])
            record["source"] = source
            what = "future" if future else "option"
            self.notifier.notify(f"Paper {what} expired: {symbol}", f"Settled at ₹{price:,.2f} (underlying {spot:,.2f}).",
                                 "warn" if price == 0 or quantity < 0 else "good")
            settled.append(record)
        return settled

    def close_paper_mcx(self) -> list[dict]:
        """Do for the paper book what Zerodha's risk desk does for a real account: close every paper MCX position
        whose contract is inside the delivery cut-off (``mcx_exit_days``), at the last price, in the MCX session.
        Positions an F&O algo holds are left to that algo, which closes them itself at the same point."""
        if not self.contract_lookup or not mcx.session_status(self._now())["open"]:
            return []
        cfg = self.settings.all()
        closed = []
        for instrument, held in self.paper.snapshot()["positions"].items():
            exchange, symbol = instrument.split(":", 1)
            if exchange != mcx.EXCHANGE:
                continue
            # Only the part no algo holds: an algo's legs are its own to close, and a contract can be held by an
            # algo and by hand at once.
            quantity = int(held["quantity"]) - (self.algo_claims(instrument, "", "paper") if self.algo_claims else 0)
            if not quantity:
                continue
            contract = self.contract_lookup(exchange, symbol)
            if contract is None or not mcx.in_delivery_window(contract["expiry"], self._now(), cfg["mcx_exit_days"]):
                continue
            last, _ = self.last_price(instrument)
            if not last:
                continue
            side = "SELL" if quantity > 0 else "BUY"
            order = Order(exchange, symbol, side, abs(quantity), "NRML", "LIMIT", float(last), 0.0, "regular", "close")
            try:
                record = self.paper.fill(order, float(last))
            except OrderRejected as exc:
                self.notifier.notify(f"Paper MCX square-off failed: {symbol}", str(exc), "bad")
                continue
            opening = "BUY" if quantity > 0 else "SELL"
            opens = [f for f in self.ledger.fills() if f.get("mode") == "paper" and f["exchange"] == exchange
                     and f["tradingsymbol"] == symbol and f["side"] == opening]
            source = opens[-1]["source"] if opens else "manual"
            self.ledger.add("paper", source, exchange, symbol, side, abs(quantity), float(last), "NRML",
                            record["charges"]["total"])
            self._journal({"time_ist": self._now().strftime("%Y-%m-%d %H:%M:%S"), "mode": "paper",
                           "source": "mcx-delivery-cutoff", "ok": True, **asdict(order),
                           "order_id": record["order_id"], "fill_price": record["fill_price"]})
            self.notifier.notify(f"Paper MCX position closed: {symbol}",
                                 f"{side} {abs(quantity)} at ₹{last:,.2f}: {contract['expiry']} expiry is within "
                                 f"{cfg['mcx_exit_days']} days and the contract is physically delivered.", "warn")
            closed.append(record)
        return closed

    def check_paper_gtts(self) -> list[dict]:
        if not self.window_status()["market"]:
            return []
        fired = self.paper.check_gtts(lambda instrument: self.last_price(instrument)[0])
        for record in fired:
            if record["status"] == "triggered":
                self.ledger.add("paper", record.get("source") or "manual", record["exchange"], record["tradingsymbol"],
                                record["side"], record["quantity"], record["fill_price"], record.get("product", "CNC"))
                self.notifier.notify(f"Paper GTT triggered: {record['side']} {record['quantity']} {record['tradingsymbol']}",
                                     f"{record.get('leg', 'trigger')} at ₹{record['fill_price']:,.2f}", "good")
            self._journal({"time_ist": self._now().strftime("%Y-%m-%d %H:%M:%S"), "mode": "paper",
                           "source": f"gtt:{record['id']}", "ok": record["status"] == "triggered",
                           "exchange": record["exchange"], "tradingsymbol": record["tradingsymbol"],
                           "side": record["side"], "quantity": record["quantity"],
                           "fill_price": record.get("fill_price"), "order_id": record.get("order_id"),
                           "error": record.get("reason")})
        return fired

    def auto_place(self, raw: dict, mode: str, source: str, allow_short: bool = False,
                   fill_price: float | None = None, protective: bool = False, manual: bool = False,
                   stop=None) -> dict:
        """Place an order for an algo: every check a manual order passes, no typed phrase.

        The typed confirmation is given once, when the algo is armed; this is
        the only path that skips it, and the journal records who used it.
        """
        review = self.preview(raw, mode, allow_short=allow_short, source=source, fill_price=fill_price,
                              protective=protective, manual=manual, stop=stop)
        if not review["ok"]:
            raise OrderRejected(review["errors"])
        return self._execute(self._take(review["token"]), source)

    def _take(self, token: str) -> dict:
        with self._lock:
            pending = self._tokens.pop(token, None)
        if not pending or pending["expires"] < time.monotonic():
            raise OrderRejected(["This confirmation has expired or was already used. Preview the order again."])
        return pending

    def _execute(self, pending: dict, source: str) -> dict:
        order, mode = pending["order"], pending["mode"]
        cfg = self.settings.all()
        if cfg["kill_switch"] and order.opens:
            raise OrderRejected(["The kill switch is on."])
        if mode == "live" and not cfg["live_enabled"]:
            raise OrderRejected(["Live trading is switched off."])

        entry = {"time_ist": self._now().strftime("%Y-%m-%d %H:%M:%S"), "mode": mode,
                 "source": source, **asdict(order)}
        try:
            if mode == "paper":
                record = self.paper.fill(order, pending["fill_price"])
                entry.update(ok=True, order_id=record["order_id"], fill_price=record["fill_price"])
                self.ledger.add("paper", source, order.exchange, order.tradingsymbol, order.side, order.quantity,
                                record["fill_price"], order.product, record["charges"]["total"], short=order.short_sale)
            else:
                self._pace()
                try:
                    answer = self.kite.place_order(order.kite_args())
                except KiteError as exc:
                    raise KiteError(explain_kite_refusal(str(exc)), exc.needs_login) from exc
                order_id = answer.get("order_id") if isinstance(answer, dict) else None
                entry.update(ok=True, order_id=order_id, broker_response=answer)
        except (KiteError, OrderRejected) as exc:
            entry.update(ok=False, error=str(exc))
            self._journal(entry)
            self.notifier.notify(f"{mode.capitalize()} order refused: {order.phrase}", f"{source}: {exc}", "bad")
            raise OrderRejected([str(exc)]) from exc
        self._journal(entry)
        if mode == "paper":
            self.notifier.notify(f"Paper {order.side} {order.quantity} {order.tradingsymbol} filled",
                                 f"at ₹{entry['fill_price']:,.2f} · {source}", "good")
        else:
            self.notifier.notify(f"LIVE {order.side} {order.quantity} {order.tradingsymbol} sent to Kite",
                                 f"limit ₹{order.price:,.2f} · order {entry.get('order_id')} · {source}. Not yet filled.", "warn")
        return entry

    def _pace(self) -> None:
        """Hold a live order back just long enough to stay under the exchange's orders-a-second cap."""
        with self._rate_lock:
            now = time.monotonic()
            while self._sent and now - self._sent[0] >= 1.0:
                self._sent.popleft()
            if len(self._sent) >= LIVE_ORDERS_PER_SECOND:
                time.sleep(max(1.0 - (now - self._sent[0]), 0) + 0.01)
                now = time.monotonic()
                while self._sent and now - self._sent[0] >= 1.0:
                    self._sent.popleft()
            self._sent.append(now)

    # -- fills, P&L and the daily loss limit ---------------------------------

    def sync_live_fills(self, max_age: float = 0) -> int:
        """Copy today's trades from the broker's trade book into the ledger. Returns how many were new.

        A trade of an order this desk placed is booked under its algo or order. Every other trade is booked too
        (``tradebook``): the order a triggered GTT sent under the source of the GTT, a close of one desk source's
        position under that source, the rest as placed outside TradeSetu. ``max_age``: skip when the last copy is
        younger than this many seconds (screens that open together and refresh on a timer would otherwise each ask
        the broker for the whole trade book)."""
        if not (self.kite.connected and "get_trades" in self.kite.tools):
            return 0
        clock = time.monotonic()
        if max_age and clock - getattr(self, "_fills_synced", -1e9) < max_age:
            return 0
        self._fills_synced = clock
        try:
            trades = self.kite.call("get_trades")
        except KiteError:
            return 0
        rows = trades if isinstance(trades, list) else (trades.get("data") or [] if isinstance(trades, dict) else [])
        rows = [t for t in rows if isinstance(t, dict) and t.get("trade_id")]
        if not rows:
            return 0
        # The journal is read after the trade book: an order placed while the trade book was being read is in it.
        journal = self.journal_rows(5000)
        placed = {str(row.get("order_id")): row for row in journal
                  if row.get("mode") == "live" and row.get("ok") and not row.get("gtt")}
        added = 0
        others = []
        for trade in rows:
            order = placed.get(str(trade.get("order_id")))
            if not order:
                others.append(trade)
                continue
            quantity, price = int(trade.get("quantity") or 0), float(trade.get("average_price") or 0)
            if self.ledger.add("live", order.get("source", "manual"), order["exchange"], order["tradingsymbol"],
                               order["side"], quantity, price, order.get("product", "CNC"), trade_id=str(trade["trade_id"]),
                               short=order.get("intent") == "open" and order["side"] == "SELL"
                               and order["exchange"] not in DERIVATIVES):
                added += 1
                self.notifier.notify(f"LIVE {order['side']} {quantity} {order['tradingsymbol']} filled",
                                     f"at ₹{price:,.2f} · {order.get('source', 'manual')}", "good")
        if others and self.settings.get("journal_outside_trades") is not False:
            added += self._book_other_trades(others, journal)
        return added

    def _book_other_trades(self, trades: list[dict], journal: list[dict]) -> int:
        """Book the day's trades of orders this desk did not place (see ``tradebook``)."""
        from . import tradebook

        seen = tradebook.dedupe_keys(self.ledger.fills())
        today = self._now().strftime("%Y-%m-%d")
        skipped = self.__dict__.setdefault("_other_trades_skipped", set())
        fresh = [t for t in trades if str(t["trade_id"]) not in skipped and not self.ledger.seen(str(t["trade_id"]))
                 and not self.ledger.seen(f"split|0|{t['trade_id']}")
                 and (today, str(t.get("tradingsymbol") or "").upper(), str(t["trade_id"])) not in seen]
        if not fresh:
            return 0
        orders: dict[str, dict] = {}
        with contextlib.suppress(Exception):
            orders = {str(o.get("order_id")): o for o in self.kite.orders() if isinstance(o, dict)}
        by_gtt: dict[str, dict] = {}
        if any(r.get("gtt") and r.get("mode") == "live" and r.get("ok") for r in journal):
            with contextlib.suppress(Exception):
                by_gtt = tradebook.gtt_sources(self.kite.gtts(), journal)
        added = 0
        for trade in sorted(fresh, key=lambda t: str(t.get("fill_timestamp") or t.get("exchange_timestamp") or "")):
            exchange, symbol = str(trade.get("exchange") or "").upper(), str(trade.get("tradingsymbol") or "").upper()
            side = str(trade.get("transaction_type") or "").upper()
            quantity, price = int(float(trade.get("quantity") or 0)), float(trade.get("average_price") or 0)
            if not exchange or not symbol or side not in ("BUY", "SELL") or quantity <= 0 or price <= 0:
                skipped.add(str(trade["trade_id"]))
                continue
            order = orders.get(str(trade.get("order_id"))) or {}
            stamp = None
            for value in (trade.get("fill_timestamp"), trade.get("exchange_timestamp"), order.get("exchange_timestamp"),
                          order.get("order_timestamp")):
                stamp = tradebook.parse_stamp(value)
                if stamp and stamp.strftime("%Y-%m-%d") == today:
                    break
                stamp = None
            when = stamp.strftime("%Y-%m-%d %H:%M:%S") if stamp else None
            product = str(trade.get("product") or order.get("product") or "").upper()
            gtt = by_gtt.get(str(trade.get("order_id")))
            if gtt:
                product = product or str(gtt.get("product") or "")
                split = [(str(gtt.get("source") or "manual"), quantity)]
            else:
                split = tradebook.owners(self.ledger.open_by_source("live", exchange, symbol), side, quantity)
            if product not in ("MIS", "CNC", "NRML"):
                product = "NRML" if exchange in DERIVATIVES else "CNC"
            for n, (source, part) in enumerate(split):
                held = self.ledger.open_by_source("live", exchange, symbol).get(source, 0)
                short = (exchange not in DERIVATIVES and side == "SELL" and product == "MIS" and held <= 0)
                trade_id = str(trade["trade_id"]) if len(split) == 1 else f"split|{n}|{trade['trade_id']}"
                if self.ledger.add("live", source, exchange, symbol, side, part, price, product, trade_id=trade_id,
                                   time_ist=when, short=short, origin="broker"):
                    added += 1
                elif exchange == mcx.EXCHANGE:
                    skipped.add(str(trade["trade_id"]))      # an MCX contract whose lot size is not known
        return added

    def pnl(self, mode: str) -> dict:
        """The P&L report of one account for a screen, its open positions priced in one batch (``screen_prices``)."""
        return self.ledger.report(mode, prices_of=self.screen_prices)

    def funds(self, mode: str) -> dict:
        """The account's money for the P&L screen: the paper book's capital and cash, or what Kite reports."""
        return self._paper_funds() if mode == "paper" else self._live_funds()

    def _paper_funds(self) -> dict:
        book = self.paper.snapshot()
        invested, held, unpriced = 0.0, 0.0, []
        prices = self.screen_prices(list(book["positions"]))
        for instrument, position in book["positions"].items():
            exchange, symbol = instrument.split(":", 1)
            quantity, average = int(position["quantity"]), float(position["average_price"])
            factor, future = multiplier(exchange, symbol), is_future(exchange, symbol)
            if quantity > 0 and not future:
                invested += quantity * average * factor
            last = prices.get(instrument)
            if not last:
                unpriced.append(symbol)
                last = average
            # Cash already carries an option's premium (paid or received) and a share's cost; a future moved
            # cash only by its booked profit, so only its open profit counts on top.
            held += (last - average) * quantity * factor if future else quantity * last * factor
        value = book["cash"] + held
        return {"mode": "paper", "capital": round(book["capital"], 2), "cash": round(book["cash"], 2),
                "invested": round(invested, 2), "value": round(value, 2), "change": round(value - book["capital"], 2),
                "positions": len(book["positions"]), "unpriced": sorted(unpriced)}

    def _live_funds(self) -> dict:
        out = {"mode": "live", "connected": self.kite.connected, "needs_login": False, "error": None, "segments": []}
        if not self.kite.connected:
            return out
        try:
            margins = self.kite.margins()
        except KiteError as exc:
            out["needs_login"], out["error"] = exc.needs_login, None if exc.needs_login else str(exc)
            return out
        margins = margins if isinstance(margins, dict) else {}
        number = lambda v: float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None  # noqa: E731
        for key in ("equity", "commodity"):
            seg = margins.get(key)
            if not isinstance(seg, dict) or seg.get("enabled") is False:
                continue
            available = seg.get("available") if isinstance(seg.get("available"), dict) else {}
            utilised = seg.get("utilised") if isinstance(seg.get("utilised"), dict) else {}
            out["segments"].append({
                "segment": key, "net": number(seg.get("net")),
                "cash": number(available.get("live_balance")) if number(available.get("live_balance")) is not None
                else number(available.get("cash")),
                "opening_balance": number(available.get("opening_balance")),
                "added_today": number(available.get("intraday_payin")),
                "collateral": number(available.get("collateral")), "used": number(utilised.get("debits"))})
        return out

    def flattening(self, mode: str, day: str) -> bool:
        """Whether ``mode``'s account hit its daily loss limit on ``day``: its intraday algos close out and take no new
        entry. Positional (delivery, NRML) positions are held; the other account is not touched."""
        return self.flatten_days.get(mode) == day

    def check_loss_limit(self) -> list[str]:
        """Turn the kill switch on when an account's loss today reaches the limit. Returns the accounts tripped."""
        limit = self.settings.get("daily_loss_limit")
        if not limit:
            return []
        today, tripped = self._now().strftime("%Y-%m-%d"), []
        for mode in ("live", "paper"):
            if self._loss_state.get(mode) == today:
                continue                     # once a day: switching the kill switch off again is the user's call
            report = self.ledger.report(mode, lambda instrument: self.last_price(instrument)[0])
            # Trades placed outside TradeSetu are left out: the limit guards what the desk trades, and a delivery
            # holding bought in the broker's app must not switch the desk's algos off on a red day.
            report["today_total"] -= self._outside_today(mode, report, today)
            report["open"] = [r for r in report["open"] if r["source"] != "outside"]
            blind = sorted({r["symbol"] for r in report["open"] if r["last"] is None and r["opened"] == today})
            if blind:
                # A loss the limit cannot see is not a loss under the limit: say so rather than stay quiet.
                self.notifier.notify(f"Daily loss limit cannot see every {mode} position",
                                     f"No price for {', '.join(blind)}: their loss today is left out of the "
                                     f"₹{limit:,.0f} limit until prices are back. Check the broker connection.", "warn",
                                     key=f"loss-blind:{mode}:{today}:{','.join(blind)}")
            if report["today_total"] <= -limit:
                self._loss_state[mode] = today
                self.flatten_day = today
                self.flatten_days[mode] = today
                self.settings.update({"kill_switch": True})
                tripped.append(mode)
                self.notifier.notify(
                    f"Daily loss limit hit on the {mode} account",
                    f"Today's P&L is ₹{report['today_total']:,.0f} against a limit of ₹{limit:,.0f}. The kill switch is "
                    f"ON: no new buys. Intraday algos on this account are closing their positions. Positional positions "
                    f"(delivery, NRML) and the other account are untouched.",
                    "bad")
        return tripped

    def _outside_today(self, mode: str, report: dict, today: str) -> float:
        """Today's P&L of trades placed outside TradeSetu: booked today plus the open P&L of those opened today."""
        booked = sum(c["pnl"] for c in self.ledger.closed_trades(mode)
                     if c["source"] == "outside" and str(c["time_ist"]).startswith(today))
        held = sum(r["unrealized"] or 0 for r in report["open"] if r["source"] == "outside" and r["opened"] == today)
        return booked + held

    def _journal(self, entry: dict) -> None:
        with self._lock, open(self.journal, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, default=str) + "\n")

    def journal_rows(self, limit: int = 100) -> list[dict]:
        try:
            lines = self.journal.read_text(encoding="utf-8").splitlines()[-limit:]
        except OSError:
            return []
        rows = []
        for line in reversed(lines):
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return rows

    # -- from a rating to a suggested order ---------------------------------

    def plan(self, symbol: str, rating: str, mode: str) -> dict:
        """The order a rating suggests, sized by the risk settings. Never placed here."""
        instrument = kite_instrument(symbol)
        if not instrument:
            return {"order": None, "reason": f"{symbol} is not an NSE/BSE equity; nothing to order."}
        exchange, tradingsymbol = instrument
        cfg = self.settings.all()
        key = f"{exchange}:{tradingsymbol}"
        ltp, source = self.last_price(key)
        if not ltp:
            return {"order": None, "reason": "No price available to size an order."}
        probe = Order(exchange, tradingsymbol, "SELL", 1, cfg["product"])
        if mode == "live":
            held = self.live_holding(probe) if self.kite.connected else None
            capital = self._live_cash()
        else:
            held, capital = self.paper.quantity(key), self.paper.snapshot()["capital"]
        rating_key = (rating or "").strip().title()
        buffer = cfg["limit_buffer_pct"] / 100
        base = {"exchange": exchange, "tradingsymbol": tradingsymbol, "product": cfg["product"],
                "order_type": "LIMIT",
                "variety": "regular" if market.session_status(self._now())["open"] or mode == "paper" else "amo"}

        if rating_key in ("Buy", "Overweight"):
            if capital is None:
                return {"order": None, "reason": "Could not read available funds from Kite."}
            share = cfg["position_pct"] * (1.0 if rating_key == "Buy" else 0.5) / 100
            room = cfg["max_position_pct"] / 100 * capital - (held or 0) * ltp
            budget = min(share * capital, cfg["max_order_value"], max(room, 0))
            price = market.round_to_tick(ltp * (1 + buffer), "BUY")
            quantity = int(budget // price)
            if quantity < 1:
                return {"order": None, "last_price": ltp,
                        "reason": f"{rating_key}: the ₹{budget:,.0f} budget from your limits does not buy "
                                  f"one share at ₹{price:,.2f}."}
            return {"order": {**base, "side": "BUY", "quantity": quantity, "price": price},
                    "last_price": ltp, "last_price_source": source,
                    "reason": f"{rating_key}: {share * 100:.1f}% of ₹{capital:,.0f}, capped by your order "
                              f"and position limits; limit {cfg['limit_buffer_pct']}% above the last price."}
        if rating_key in ("Sell", "Underweight"):
            if not held:
                return {"order": None, "last_price": ltp,
                        "reason": f"{rating_key}: you hold no {tradingsymbol}. Delivery shares cannot be shorted."}
            quantity = held if rating_key == "Sell" else max(held // 2, 1)
            price = market.round_to_tick(ltp * (1 - buffer), "SELL")
            return {"order": {**base, "side": "SELL", "quantity": quantity, "price": price},
                    "last_price": ltp, "last_price_source": source,
                    "reason": f"{rating_key}: sell {'all' if rating_key == 'Sell' else 'half'} of {held} held; "
                              f"limit {cfg['limit_buffer_pct']}% below the last price."}
        return {"order": None, "last_price": ltp, "reason": f"{rating_key or 'No rating'}: no order suggested."}

    def _live_cash(self, segment: str = "equity") -> float | None:
        """Funds Kite reports for a segment: ``equity`` (NSE/BSE, F&O) or ``commodity`` (MCX)."""
        try:
            margins = self.kite.margins()
            equity = margins.get(segment, margins if segment == "equity" else {}) if isinstance(margins, dict) else {}
            available = equity.get("available", {}) if isinstance(equity, dict) else {}
            for value in (available.get("live_balance"), available.get("cash"), equity.get("net")):
                if isinstance(value, (int, float)) and value > 0:
                    return float(value)
        except KiteError:
            pass
        return None
