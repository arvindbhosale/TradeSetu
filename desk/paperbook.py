"""A practice-money book for markets the desk can price but does not trade for real: crypto and currencies.

Practice only. Nothing here can place a real order, on any exchange or broker. It is separate from the desk's
rupee paper book for NSE/BSE (``broker.PaperBook``) because these markets trade fractional amounts around the
clock, in a price currency that need not be the account's, and need limit orders that wait for their price.

How the money works (one model for buying and for short selling):

- A position is held on margin: ``margin_pct`` of its value at the last price is set aside from the account.
  Crypto uses 100%, so a buy costs its full value as on a spot exchange and a short sale sets aside as much as it
  is worth (no leverage). Currencies use a few percent, as currency futures do.
- Account value = cash + the profit or loss of every open position. Free cash = account value - margin held -
  cash held for waiting orders. A new position needs its margin plus the fee in free cash.
- Buy opens or adds to a long position, or buys back a short one first (the rest, if any, opens a long).
  Sell sells what is held. Short sell sells first, to buy back later: it opens or adds to a short position and is
  refused while a long position in the same instrument is open (sell that first).
- A market order fills at once at the last price; a buy limit at or above the price (a sell limit at or below)
  is marketable and fills at once too, at the last price. Any other limit order waits. The server checks waiting
  orders against the last price every few seconds and fills them at their limit price. A price that touches the
  limit between two checks can be missed.
- A buy or a short sale can carry a stoploss and a target. For a buy the stoploss is below the price and the
  target above; for a short sale the other way round. Once the order fills they guard the position it opened:
  the stoploss closes at the last price when reached, the target closes at the target price, and whichever goes
  first cancels the other. They can be moved or removed, and added to a position already open. What they guard is
  held for them, so a manual close cannot close it twice.
- Margin call: a position whose loss reaches the margin held for it is closed at the last price, so the account
  cannot lose more than it had. With 100% margin a buy never reaches it; a short sale reaches it when the price
  doubles.
- Profit and loss are worked out in the instrument's price currency and turned into the account's currency at the
  live rate (``rates``). Every fill pays ``fee`` of its value. Average cost excludes fees; total profit includes them.
- History keeps the last ``max_trades`` fills. Reset deletes everything and starts again.
"""
from __future__ import annotations

import json
import math
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path

EPS = 1e-9


class PaperError(ValueError):
    """An order the paper book refuses. The message is shown to the user."""


def _positive(value, name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise PaperError(f"{name} must be a number.") from None
    if not math.isfinite(number) or number <= 0:
        raise PaperError(f"{name} must be above zero.")
    return number


def _sign(x: float) -> int:
    return 1 if x > EPS else -1 if x < -EPS else 0


class PaperBook:
    """``resolve(symbol)`` -> {"symbol", "base", "quote", "name"} (raises ValueError for an unknown symbol).
    ``prices(symbols)`` -> {symbol: {"price": float, "closed"?: bool, "time"?: int} or {"error": str}}.
    ``rates(quotes)`` -> {quote currency: {"rate": float} or {"error": str}}: one unit of it in ``account``."""

    def __init__(self, path: Path, prices, *, resolve: Callable[[str], dict], rates=None, account: str = "USDT",
                 fee: float, min_order: float, margin_pct: float, default_balance: float,
                 balance_limits: tuple[float, float], max_trades: int = 2000, check_seconds: int = 5,
                 unit: str = "coins", now=time.time, start_worker: bool = True, worker_name: str = "paper"):
        self.path, self.prices, self.resolve, self.now = Path(path), prices, resolve, now
        self.rates = rates or (lambda quotes: {q: {"rate": 1.0} for q in quotes})
        self.account, self.fee, self.min_order, self.margin_pct = account, fee, min_order, margin_pct
        self.default_balance, self.balance_limits = default_balance, balance_limits
        self.max_trades, self.check_seconds, self.unit, self.worker_name = max_trades, check_seconds, unit, worker_name
        self._lock = threading.RLock()
        self._worker: threading.Thread | None = None
        self._start_worker = start_worker
        self.last_error = ""
        self._state = self._load()
        if self._needs_watch():
            self._ensure_worker()

    # -- storage -------------------------------------------------------------------------------------------
    def _fresh(self, balance: float) -> dict:
        return {"model": "margin", "start": balance, "cash": balance, "positions": {}, "orders": [], "trades": [],
                "realized": 0.0, "fees": 0.0, "created": self.now(), "brackets": []}

    def _load(self) -> dict:
        try:
            state = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(state, dict) and {"cash", "positions", "orders", "trades"} <= set(state):
                return self._migrate(state)
        except (OSError, ValueError):
            pass
        return self._fresh(self.default_balance)

    @staticmethod
    def _migrate(state: dict) -> dict:
        """A book saved before short selling: it paid for coins out of cash (spot). Put their cost back into cash,
        since a position's cost is now held as margin; every old position was a buy, every old sell order sold
        coins held and every old stoploss and target guarded a buy."""
        state.setdefault("brackets", [])
        if state.get("model") != "margin":
            state["cash"] += sum(p["quantity"] * p["avg"] for p in state["positions"].values())
            for order in state["orders"]:
                order.setdefault("close", order["quantity"] if order["side"] == "SELL" else 0.0)
                if order["side"] == "SELL":
                    order["reserved"] = 0.0
            state["model"] = "margin"
        for order in state["orders"]:
            order.setdefault("close", 0.0)
        for bracket in state["brackets"]:
            bracket.setdefault("side", "long")
        return state

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._state), encoding="utf-8")
        tmp.replace(self.path)

    # -- names, prices and rates -------------------------------------------------------------------------------
    def _info(self, symbol: str) -> dict:
        try:
            return self.resolve(symbol)
        except ValueError:          # a symbol saved earlier that the list no longer carries: still show it
            return {"symbol": symbol, "base": symbol, "quote": self.account, "name": symbol}

    def _quote_of(self, symbol: str) -> str:
        return self._info(symbol)["quote"]

    def _price(self, symbol: str) -> dict:
        got = self.prices([symbol]).get(symbol) or {}
        if "price" not in got:
            raise PaperError(f"No live price for {symbol}, so the order was not placed. {got.get('error', '')}".strip())
        return got

    def _rate(self, quote: str) -> float:
        if quote == self.account:
            return 1.0
        got = self.rates([quote]).get(quote) or {}
        if "rate" not in got:
            raise PaperError(f"No live {quote} to {self.account} rate, so the order was not placed. "
                             f"{got.get('error', '')}".strip())
        return float(got["rate"])

    def _snapshot(self, symbols: set[str]) -> tuple[dict, dict]:
        """Last prices of ``symbols`` and the rates of their price currencies. Missing ones are left out."""
        prices = self.prices(sorted(symbols)) if symbols else {}
        quotes = {self._quote_of(s) for s in symbols} - {self.account}
        got = self.rates(sorted(quotes)) if quotes else {}
        rates = {q: float(v["rate"]) for q, v in got.items() if isinstance(v, dict) and "rate" in v}
        rates[self.account] = 1.0
        return prices, rates

    # -- what is held and what is spoken for ------------------------------------------------------------------
    # -- margin and fee: one rate for the whole book, unless a book needs its own (options) -----------------------
    def _margin_frac(self, symbol: str, quantity: float, price: float) -> float:
        """Margin held for a position of ``quantity`` (signed) at ``price``, as a fraction of its value."""
        return self.margin_pct

    def _fee_of(self, symbol: str, quantity: float, price: float, rate: float) -> float:
        """The fee on a fill, in the account's currency."""
        return quantity * price * rate * self.fee

    def _held(self, symbol: str) -> float:
        """Signed: above zero a long position, below zero a short one."""
        return self._state["positions"].get(symbol, {}).get("quantity", 0.0)

    def _committed(self, symbol: str, side: str) -> float:
        """How much of the position on ``side`` ("long" or "short") waiting orders and stoploss/target sets will
        close already."""
        closing = "SELL" if side == "long" else "BUY"
        return (sum(o["close"] for o in self._state["orders"] if o["symbol"] == symbol and o["side"] == closing)
                + sum(b["quantity"] for b in self._state["brackets"]
                      if b["symbol"] == symbol and b.get("side", "long") == side))

    def _closable(self, symbol: str, side: str) -> float:
        held = self._held(symbol)
        size = max(held, 0.0) if side == "long" else max(-held, 0.0)
        return max(size - self._committed(symbol, side), 0.0)

    def _reserved_cash(self) -> float:
        return sum(o["reserved"] for o in self._state["orders"])

    def _account_now(self, prices: dict, rates: dict) -> dict:
        """Account value, margin held and free cash at these prices. A position without a price or rate is
        valued at its average cost, and listed in ``missing``."""
        unrealized, margin, missing = 0.0, 0.0, []
        for symbol, p in self._state["positions"].items():
            last = (prices.get(symbol) or {}).get("price")
            rate = rates.get(self._quote_of(symbol))
            if last is None or rate is None:
                missing.append(symbol)
                last = last if last is not None else p["avg"]
                rate = rate if rate is not None else 0.0
            unrealized += (last - p["avg"]) * p["quantity"] * rate
            margin += abs(p["quantity"]) * last * rate * self._margin_frac(symbol, p["quantity"], last)
        equity = self._state["cash"] + unrealized
        return {"equity": equity, "margin": margin, "unrealized": unrealized, "missing": missing,
                "free": equity - margin - self._reserved_cash()}

    # -- stoploss and target levels ------------------------------------------------------------------------------
    @staticmethod
    def _levels(raw: dict) -> tuple[float | None, float | None]:
        out = []
        for key, label in (("stop", "Stoploss"), ("target", "Target")):
            value = raw.get(key)
            out.append(None if value in (None, "", 0) else _positive(value, label))
        return out[0], out[1]

    @staticmethod
    def _check_levels(stop, target, price: float, what: str, side: str = "long") -> None:
        if side == "long":
            if stop is not None and stop >= price:
                raise PaperError(f"For a buy the stoploss {stop:,.8g} must be below {what} {price:,.8g}.")
            if target is not None and target <= price:
                raise PaperError(f"For a buy the target {target:,.8g} must be above {what} {price:,.8g}.")
        else:
            if stop is not None and stop <= price:
                raise PaperError(f"For a short sale the stoploss {stop:,.8g} must be above {what} {price:,.8g}.")
            if target is not None and target >= price:
                raise PaperError(f"For a short sale the target {target:,.8g} must be below {what} {price:,.8g}.")

    def _add_bracket(self, symbol: str, side: str, quantity: float, stop, target, entry: float) -> dict:
        bracket = {"id": uuid.uuid4().hex[:12], "symbol": symbol, "side": side, "quantity": quantity, "stop": stop,
                   "target": target, "entry": entry, "created": self.now()}
        self._state["brackets"].append(bracket)
        return bracket

    # -- orders --------------------------------------------------------------------------------------------
    def place(self, raw: dict) -> dict:
        info = self.resolve(str(raw.get("symbol", "")))
        symbol, base = info["symbol"], info["base"]
        side = str(raw.get("side", "")).upper()
        kind = str(raw.get("type", "MARKET")).upper()
        short = bool(raw.get("short")) or side == "SHORT"
        side = "SELL" if side == "SHORT" else side
        if side not in ("BUY", "SELL"):
            raise PaperError("Choose Buy, Sell or Short sell.")
        if kind not in ("MARKET", "LIMIT"):
            raise PaperError("Order type must be Market or Limit.")
        quantity = round(_positive(raw.get("quantity"), "Quantity"), 8)
        if quantity <= 0:
            raise PaperError("Quantity is too small (8 decimal places at most).")
        limit = _positive(raw.get("price"), "Limit price") if kind == "LIMIT" else None
        stop, target = self._levels(raw)
        with self._lock:
            got = self._price(symbol)
            last = float(got["price"])
            marketable = kind == "MARKET" or (side == "BUY" and limit >= last) or (side == "SELL" and limit <= last)
            if marketable and got.get("closed"):
                raise PaperError(f"The market for {base} is closed now, so a market order cannot fill. "
                                 f"Place a limit order: it fills when the market reopens and the price gets there.")
            price = last if marketable else limit
            rate = self._rate(info["quote"])
            held = self._held(symbol)
            if side == "SELL" and not short:
                close = quantity
                free = self._closable(symbol, "long")
                if quantity > free + EPS:
                    guarded = sum(b["quantity"] for b in self._state["brackets"]
                                  if b["symbol"] == symbol and b.get("side", "long") == "long")
                    raise PaperError(f"You hold {free:.8g} {base} free to sell; this sells {quantity:.8g}. "
                                     + (f"{guarded:.8g} are held for your stoploss and target: remove them first to "
                                        f"sell those. " if guarded > EPS else "")
                                     + "To sell first and buy back later, choose Short sell.")
                if stop or target:
                    raise PaperError("A sell closes what you hold, so it takes no stoploss or target. "
                                     "To set them on a new short position, choose Short sell.")
            elif side == "SELL":
                if held > EPS:
                    raise PaperError(f"You hold {held:.8g} {base}. Sell those first, then short sell.")
                close = 0.0
            else:
                short_size, free = max(-held, 0.0), self._closable(symbol, "short")
                if quantity > free + EPS and short_size - free > EPS:
                    raise PaperError(f"You are short {short_size:.8g} {base}; {short_size - free:.8g} of it is held "
                                     f"for your stoploss and target (or a waiting buy-back). Remove them first to "
                                     f"buy those back, or buy {free:.8g} at most.")
                close = min(quantity, short_size)
            opening = quantity - close
            new_side = "long" if side == "BUY" else "short"
            if (stop or target) and close > EPS:
                raise PaperError(f"This buy buys back {close:.8g} {base} of your short sale first. A stoploss and "
                                 f"target go on a new position: remove them from this order, or buy back first.")
            self._check_levels(stop, target, price, "the buy price" if side == "BUY" else "the sale price", new_side)
            notional = quantity * price * rate
            if notional < self.min_order:
                raise PaperError(f"The order is worth {notional:,.2f} {self.account}; the smallest is "
                                 f"{self.min_order:,.0f} {self.account}.")
            signed = opening if side == "BUY" else -opening
            need = (opening * price * rate * self._margin_frac(symbol, signed, price)
                    + self._fee_of(symbol, opening, price, rate))
            if opening > EPS:
                prices, rates = self._snapshot(set(self._state["positions"]))
                free_cash = self._account_now(prices, rates)["free"]
                if need > free_cash + EPS:
                    what = "with the fee" if self.margin_pct >= 1 else "for margin and the fee"
                    raise PaperError(f"Not enough paper cash: this needs {need:,.2f} {self.account} {what}; "
                                     f"{max(free_cash, 0):,.2f} {self.account} is free.")
            if marketable:
                trades = self._fill(symbol, side, quantity, price, kind.lower(), rate)
                bracket = (self._add_bracket(symbol, new_side, quantity, stop, target, price)
                           if stop or target else None)
                self._save()
                self._ensure_worker()
                return {"filled": True, "trade": trades[-1], "trades": trades, "bracket": bracket}
            order = {"id": uuid.uuid4().hex[:12], "symbol": symbol, "side": side, "short": short,
                     "quantity": quantity, "price": limit, "close": close, "reserved": need,
                     "created": self.now(), "stop": stop, "target": target}
            self._state["orders"].append(order)
            self._save()
        self._ensure_worker()
        return {"filled": False, "order": order}

    def waiting_items(self) -> dict:
        """Symbols with an order waiting, with a position the desk watches, and with a position nobody has to watch."""
        with self._lock:
            s = self._state
            guarded = {b["symbol"] for b in s["brackets"]} | {
                name for name, p in s["positions"].items() if p["quantity"] < 0 or (p["quantity"] and self.margin_pct < 1)}
            return {"orders": [o["symbol"] for o in s["orders"]], "guarded": sorted(guarded),
                    "plain": sorted(n for n, p in s["positions"].items() if p["quantity"] and n not in guarded)}

    def cancel_all(self) -> int:
        """Cancel every waiting order. Stoplosses and targets stay."""
        with self._lock:
            count = len(self._state["orders"])
            if count:
                self._state["orders"].clear()
                self._save()
            return count

    def cancel(self, order_id: str) -> dict:
        with self._lock:
            orders = self._state["orders"]
            found = next((o for o in orders if o["id"] == order_id), None)
            if found is None:
                raise PaperError("That order is no longer open (it may have filled).")
            orders.remove(found)
            self._save()
            return found

    def _fill(self, symbol: str, side: str, quantity: float, price: float, kind: str, rate: float = 1.0) -> list[dict]:
        """Book a fill. Buying back a short (or selling a long) closes first; what is left opens the other way.
        Returns the trades: one, or two when a buy both buys back a short and opens a long."""
        state = self._state
        position = state["positions"].get(symbol, {"quantity": 0.0, "avg": 0.0})
        held, step = position["quantity"], quantity if side == "BUY" else -quantity
        parts = []
        if _sign(held) and _sign(held) != _sign(step):
            closing = min(quantity, abs(held))
            parts.append((closing, (price - position["avg"]) * closing * _sign(held), "cover" if side == "BUY" else "sell"))
            position["quantity"] = held + (closing if side == "BUY" else -closing)
            if quantity - closing > EPS:
                parts.append((quantity - closing, None, "buy" if side == "BUY" else "short"))
                position["quantity"], position["avg"] = (quantity - closing) * (1 if side == "BUY" else -1), price
        else:
            size = abs(held) + quantity
            position["avg"] = (abs(held) * position["avg"] + quantity * price) / size
            position["quantity"] = held + step
            parts.append((quantity, None, "buy" if side == "BUY" else "short"))
        trades = []
        for part, realized_quote, action in parts:
            fee = self._fee_of(symbol, part, price, rate)
            realized = None if realized_quote is None else realized_quote * rate
            state["cash"] += (realized or 0.0) - fee
            state["realized"] += realized or 0.0
            state["fees"] += fee
            trade = {"id": uuid.uuid4().hex[:12], "time": self.now(), "symbol": symbol, "side": side,
                     "action": action, "quantity": part, "price": price, "fee": fee, "realized": realized,
                     "kind": kind, "rate": rate}
            state["trades"].append(trade)
            trades.append(trade)
        del state["trades"][:-self.max_trades]
        if abs(position["quantity"]) <= EPS:
            state["positions"].pop(symbol, None)
            state["brackets"] = [b for b in state["brackets"] if b["symbol"] != symbol]
        else:
            state["positions"][symbol] = position
            # a position that turned round: the sets that guarded the old side have nothing left to close
            now_side = "long" if position["quantity"] > 0 else "short"
            state["brackets"] = [b for b in state["brackets"]
                                 if b["symbol"] != symbol or b.get("side", "long") == now_side]
        return trades

    def _needs_watch(self) -> bool:
        """Waiting orders, stoploss and target sets, and positions a margin call could close need the checker."""
        s = self._state
        return bool(s["orders"] or s["brackets"]
                    or any(p["quantity"] < 0 or self.margin_pct < 1 for p in s["positions"].values()))

    def check(self) -> list[dict]:
        """Fill the waiting orders whose limit the last price has reached, close positions whose stoploss or
        target was reached, and close positions on a margin call. Returns the fills."""
        with self._lock:
            if not self._needs_watch():
                return []
            symbols = ({o["symbol"] for o in self._state["orders"]} | {b["symbol"] for b in self._state["brackets"]}
                       | set(self._state["positions"]))
            prices, rates = self._snapshot(symbols)
            fills, self.last_error = [], ""

            def last_of(symbol: str):
                got = prices.get(symbol) or {}
                rate = rates.get(self._quote_of(symbol))
                if "price" not in got or rate is None:
                    self.last_error = got.get("error", "no price") if "price" not in got else \
                        f"no {self._quote_of(symbol)} rate"
                    return None, None
                return float(got["price"]), rate

            for order in list(self._state["orders"]):
                last, rate = last_of(order["symbol"])
                if last is None:
                    continue
                if (order["side"] == "BUY" and last <= order["price"]) or (order["side"] == "SELL" and last >= order["price"]):
                    self._state["orders"].remove(order)
                    if order["side"] == "SELL" and not order.get("short") and self._held(order["symbol"]) < order["quantity"] - EPS:
                        continue            # what it was to sell is gone (closed some other way)
                    fills.extend(self._fill(order["symbol"], order["side"], order["quantity"], order["price"], "limit", rate))
                    if order.get("stop") or order.get("target"):
                        side = "long" if order["side"] == "BUY" else "short"
                        self._add_bracket(order["symbol"], side, order["quantity"], order.get("stop"),
                                          order.get("target"), order["price"])
            for bracket in list(self._state["brackets"]):
                if bracket not in self._state["brackets"]:
                    continue
                last, rate = last_of(bracket["symbol"])
                if last is None:
                    continue
                long = bracket.get("side", "long") == "long"
                stop, target = bracket["stop"], bracket["target"]
                if stop is not None and (last <= stop if long else last >= stop):
                    price, kind = last, "stoploss"
                elif target is not None and (last >= target if long else last <= target):
                    price, kind = target, "target"
                else:
                    continue
                self._state["brackets"].remove(bracket)
                held = self._held(bracket["symbol"])
                quantity = min(bracket["quantity"], max(held, 0.0) if long else max(-held, 0.0))
                if quantity > EPS:
                    fills.extend(self._fill(bracket["symbol"], "SELL" if long else "BUY", quantity, price, kind, rate))
            for symbol, p in list(self._state["positions"].items()):
                last, rate = last_of(symbol)
                if last is None:
                    continue
                loss = (p["avg"] - last) * p["quantity"] * rate
                held_margin = abs(p["quantity"]) * p["avg"] * rate * self._margin_frac(symbol, p["quantity"], p["avg"])
                if loss > 0 and loss >= held_margin * (1 - 1e-9):
                    fills.extend(self._fill(symbol, "SELL" if p["quantity"] > 0 else "BUY", abs(p["quantity"]), last,
                                            "margin call", rate))
                    self._state["orders"] = [o for o in self._state["orders"] if o["symbol"] != symbol or not o["close"]]
            if fills:
                self._save()
            return fills

    def _ensure_worker(self) -> None:
        if not self._start_worker or (self._worker and self._worker.is_alive()):
            return

        def run():
            while True:
                time.sleep(self.check_seconds)
                try:
                    self.check()
                except Exception as exc:  # noqa: BLE001 - keep checking; the view shows the reason
                    self.last_error = f"check failed: {exc}"
                with self._lock:
                    if not self._needs_watch():
                        return

        self._worker = threading.Thread(target=run, name=self.worker_name, daemon=True)
        self._worker.start()

    # -- stoploss and target -------------------------------------------------------------------------------------
    def protect(self, raw: dict) -> dict:
        """Put a stoploss and/or target on a position already open (all of it that is free unless a quantity is
        given). The position's side (bought or sold short) decides which way round they go."""
        info = self.resolve(str(raw.get("symbol", "")))
        symbol, base = info["symbol"], info["base"]
        stop, target = self._levels(raw)
        if not stop and not target:
            raise PaperError("Give a stoploss, a target, or both.")
        with self._lock:
            held = self._held(symbol)
            if abs(held) <= EPS:
                raise PaperError(f"No open {base} position to protect: buy or short sell first.")
            side = "long" if held > 0 else "short"
            free = self._closable(symbol, side)
            if free <= EPS:
                raise PaperError(f"All of your {base} position already has a stoploss and target, or a waiting order "
                                 f"closes it: move those instead.")
            quantity = round(_positive(raw.get("quantity"), "Quantity"), 8) if raw.get("quantity") else round(free, 8)
            if quantity > free + EPS:
                raise PaperError(f"{free:.8g} {base} of your position is free; this protects {quantity:.8g}.")
            self._check_levels(stop, target, float(self._price(symbol)["price"]), "the last price", side)
            bracket = self._add_bracket(symbol, side, quantity, stop, target, self._state["positions"][symbol]["avg"])
            self._save()
        self._ensure_worker()
        return bracket

    def change_bracket(self, bracket_id: str, raw: dict) -> dict:
        """Move a stoploss and target. Both are given as they should be after the change; a missing one is removed."""
        stop, target = self._levels(raw)
        if not stop and not target:
            raise PaperError("Keep a stoploss or a target, or remove both with Remove.")
        with self._lock:
            bracket = next((b for b in self._state["brackets"] if b["id"] == bracket_id), None)
            if bracket is None:
                raise PaperError("That stoploss and target are no longer open (they may have closed the position).")
            self._check_levels(stop, target, float(self._price(bracket["symbol"])["price"]), "the last price",
                               bracket.get("side", "long"))
            bracket.update(stop=stop, target=target)
            self._save()
            return dict(bracket)

    def cancel_bracket(self, bracket_id: str) -> dict:
        with self._lock:
            bracket = next((b for b in self._state["brackets"] if b["id"] == bracket_id), None)
            if bracket is None:
                raise PaperError("That stoploss and target are no longer open (they may have closed the position).")
            self._state["brackets"].remove(bracket)
            self._save()
            return bracket

    def reset(self, balance=None) -> dict:
        balance = _positive(self.default_balance if balance is None else balance, "Starting balance")
        low, high = self.balance_limits
        if not low <= balance <= high:
            raise PaperError(f"Starting balance must be between {low:,.0f} and {high:,.0f} {self.account}.")
        with self._lock:
            self.path.unlink(missing_ok=True)
            self._state = self._fresh(balance)
            self._save()
        return self.view()

    # -- the view ------------------------------------------------------------------------------------------
    def view(self) -> dict:
        """Balances, positions at the last price, open orders and recent fills. A position without a price shows
        its reason and leaves the totals blank rather than guessing."""
        try:
            self.check()
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"check failed: {exc}"
        with self._lock:
            state = json.loads(json.dumps(self._state))
            prices, rates = self._snapshot(set(state["positions"]))
            totals = self._account_now(prices, rates)
        positions = []
        for symbol, p in sorted(state["positions"].items()):
            info = self._info(symbol)
            got = prices.get(symbol) or {}
            last, rate = got.get("price"), rates.get(info["quote"])
            row = {"symbol": symbol, "coin": info["base"], "base": info["base"], "quote": info["quote"],
                   "side": "long" if p["quantity"] > 0 else "short", "quantity": abs(p["quantity"]), "avg": p["avg"],
                   "last": last, "error": got.get("error") or (None if rate is not None else f"no {info['quote']} rate")}
            if last is not None and rate is not None:
                row["value"] = abs(p["quantity"]) * last * rate
                row["margin"] = row["value"] * self._margin_frac(symbol, p["quantity"], last)
                row["unrealized"] = (last - p["avg"]) * p["quantity"] * rate
                row["unrealized_pct"] = ((last / p["avg"] - 1) * 100 * (1 if p["quantity"] > 0 else -1)
                                         if p["avg"] else None)
            positions.append(row)
        missing = totals["missing"]
        equity = None if missing else totals["equity"]
        return {"account": self.account, "start": state["start"], "cash": state["cash"],
                "free_cash": None if missing else totals["free"], "margin_used": None if missing else totals["margin"],
                "positions_value": None if missing else sum(r.get("value", 0.0) for r in positions),
                "equity": equity, "pnl": None if equity is None else equity - state["start"],
                "pnl_pct": None if equity is None else (equity / state["start"] - 1) * 100,
                "realized": state["realized"], "fees": state["fees"], "positions": positions,
                "orders": sorted(state["orders"], key=lambda o: o["created"], reverse=True),
                "brackets": sorted(state.get("brackets", []), key=lambda b: b["created"], reverse=True),
                "trades": list(reversed(state["trades"][-200:])), "trade_count": len(state["trades"]),
                "missing_prices": missing, "check_error": self.last_error or None,
                "fee_pct": self.fee * 100, "min_order": self.min_order, "max_trades": self.max_trades,
                "check_seconds": self.check_seconds, "margin_pct": self.margin_pct * 100, "unit": self.unit,
                "default_balance": self.default_balance}
