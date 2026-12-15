"""GTT orders kept by the desk itself, for brokers that have none at the broker (Kotak Neo and the other REST brokers).

A GTT here behaves like Zerodha's: a ``single`` trigger fires when the last price crosses its trigger from the side
it was on when placed; a ``two-leg`` (OCO) fires its lower leg at or under the lower trigger and its upper leg at or
over the upper one. On firing, the desk sends that leg's LIMIT order through the broker and the GTT turns
``triggered``, with the order id where Kite puts it (``orders[i].result.order_result.order_id``), so every screen
and algo that follows Kite GTTs follows these the same way.

The difference that matters: the broker never sees the trigger. It works only while this desk runs, is signed in
to the broker and can reach it. The list is saved to disk, so a restart picks it up again.

Where the broker takes stoploss orders (``resting_stops``, Kotak Neo), the STOPLOSS leg does not depend on the desk
during the day: in market hours the desk places it at the broker as an SL order (trigger + limit), so it fires even
with the desk down. The desk watches only the target. When the target is reached it cancels the SL order and sends
the target as a limit order for what is left (an SL order that part-filled meanwhile is counted). When the SL order
fills, the GTT is triggered on its stoploss leg. An SL order is a day order, so the desk places it again each trading
day, which needs the desk running at the open; if the broker refuses it, the desk watches the stoploss itself that
day. One gap: a part fill in the last minutes of a day is not seen the next morning (the order book is per day).
"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
from datetime import datetime, time
from pathlib import Path

from ..kite import KiteError

logger = logging.getLogger(__name__)

POLL_SECONDS = 2.0                 # one price call for all active GTTs every two seconds
MAX_ATTEMPTS = 3                   # order placement tries before a fired GTT is marked rejected
HOURS = {"MCX": (time(9, 0), time(23, 30)), "CDS": (time(9, 0), time(17, 0)), "BCD": (time(9, 0), time(17, 0))}
STOCK_HOURS = (time(9, 15), time(15, 30))


def _float(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def market_open(exchange: str, now: datetime) -> bool:
    from .. import market

    if not market.is_trading_day(now):
        return False
    start, end = HOURS.get(str(exchange).upper(), STOCK_HOURS)
    return start <= now.time() < end


def kite_rows(args: dict) -> tuple[str, list[float], list[dict]]:
    """``place_gtt_order`` arguments (kite-mcp-server's) as Kite's GTT type, trigger values and leg orders."""
    exchange, symbol = str(args.get("exchange") or "NSE").upper(), str(args.get("tradingsymbol") or "").upper()
    side, product = str(args.get("transaction_type") or "").upper(), str(args.get("product") or "CNC").upper()
    if side not in ("BUY", "SELL") or not symbol:
        raise KiteError("A GTT needs an instrument and BUY or SELL.")

    def leg(quantity, price):
        qty = int(_float(quantity))
        if qty <= 0 or _float(price) <= 0:
            raise KiteError("Each GTT leg needs a quantity and a limit price.")
        return {"exchange": exchange, "tradingsymbol": symbol, "transaction_type": side, "product": product,
                "order_type": "LIMIT", "quantity": qty, "price": _float(price)}
    kind = str(args.get("trigger_type") or "")
    if kind == "single":
        triggers = [_float(args.get("trigger_value"))]
        orders = [leg(args.get("quantity"), args.get("limit_price"))]
    elif kind == "two-leg":
        triggers = [_float(args.get("lower_trigger_value")), _float(args.get("upper_trigger_value"))]
        orders = [leg(args.get("lower_quantity"), args.get("lower_limit_price")),
                  leg(args.get("upper_quantity"), args.get("upper_limit_price"))]
        if not 0 < triggers[0] < triggers[1]:
            raise KiteError("The lower trigger must be under the upper trigger.")
    else:
        raise KiteError("trigger_type must be single or two-leg")
    if any(t <= 0 for t in triggers):
        raise KiteError("A GTT trigger must be above zero.")
    return kind, triggers, orders


def fired_leg(row: dict, ltp: float) -> int | None:
    """Which leg fires at this price (0 or 1), or None."""
    triggers = row["condition"]["trigger_values"]
    if row["type"] == "two-leg":
        return 0 if ltp <= triggers[0] else 1 if ltp >= triggers[1] else None
    trigger, start = triggers[0], _float(row["condition"].get("last_price"))
    if start and start < trigger:
        return 0 if ltp >= trigger else None
    if start and start > trigger:
        return 0 if ltp <= trigger else None
    return 0 if abs(ltp - trigger) < 1e-9 else None


class LocalGtt:
    """The GTTs of one broker adapter, kept in ``<home>/broker-gtts.json`` under the broker's name."""

    def __init__(self, broker, path: Path | None = None, clock=None):
        from ..settings import home

        self.broker = broker
        self.path = Path(path) if path else home() / "broker-gtts.json"
        self._clock = clock
        self._lock = threading.RLock()
        self._attempts: dict[int, int] = {}
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def _now(self) -> datetime:
        if self._clock:
            return self._clock()
        from .. import market

        return market.now_ist()

    # -- storage -------------------------------------------------------------------------------------------------

    def _read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(self.path)

    def _mine(self, data: dict) -> list[dict]:
        return data.setdefault("brokers", {}).setdefault(self.broker.name, [])

    def rows(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._mine(self._read())]

    def _find(self, data: dict, trigger_id) -> dict:
        row = next((r for r in self._mine(data) if str(r["id"]) == str(trigger_id)), None)
        if row is None:
            raise KiteError(f"No GTT {trigger_id} on {self.broker.label}.")
        return row

    # -- the Kite-shaped calls ------------------------------------------------------------------------------------

    def place(self, args: dict) -> dict:
        kind, triggers, orders = kite_rows(args)
        if not self.broker.instrument(f"{orders[0]['exchange']}:{orders[0]['tradingsymbol']}"):
            raise KiteError(f"{self.broker.label} does not list {orders[0]['exchange']}:{orders[0]['tradingsymbol']}.")
        start = _float(args.get("last_price"))
        if not start:                       # a single trigger needs to know which side the price starts on
            name = f"{orders[0]['exchange']}:{orders[0]['tradingsymbol']}"
            start = _float(self.broker.ltp([name]).get(name))
            if not start and kind == "single":
                raise KiteError(f"No last price for {name}: the GTT cannot tell which way its trigger is.")
        stamp = self._now().strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            data = self._read()
            data["next_id"] = int(data.get("next_id") or 1) + 1
            trigger_id = int(data["next_id"]) - 1
            self._mine(data).append({
                "id": trigger_id, "type": kind, "status": "active", "created_at": stamp, "updated_at": stamp,
                "condition": {"exchange": orders[0]["exchange"], "tradingsymbol": orders[0]["tradingsymbol"],
                              "trigger_values": triggers, "last_price": start},
                "orders": orders, "kept_by": "desk"})
            self._write(data)
            row = dict(self._mine(data)[-1])
        now = self._now()
        if self._rests(row) and market_open(row["condition"]["exchange"], now):
            self._arm(row, now.strftime("%Y-%m-%d"))      # the stoploss goes to the broker at once
        self.start()
        return {"trigger_id": trigger_id}

    def modify(self, trigger_id, args: dict) -> dict:
        kind, triggers, orders = kite_rows(args)
        with self._lock:
            data = self._read()
            row = self._find(data, trigger_id)
            if row["status"] != "active":
                raise KiteError(f"GTT {trigger_id} is {row['status']} and cannot be changed.")
            if row.get("resting"):
                # The stoploss order at the broker is taken off; the next check places it again at the new levels.
                self._take_off(row)
                row.update(resting=None, resting_refused=None)
            row.update(type=kind, orders=orders, updated_at=self._now().strftime("%Y-%m-%d %H:%M:%S"))
            row["condition"].update(trigger_values=triggers, last_price=_float(args.get("last_price"))
                                    or row["condition"].get("last_price"))
            self._write(data)
        return {"trigger_id": int(trigger_id)}

    def _take_off(self, row: dict) -> None:
        """Cancel the stoploss order resting at the broker. Refused only when it has filled in the meantime."""
        rest = row.get("resting")
        if not rest:
            return
        try:
            self.broker.cancel_order(rest["order_id"])
        except KiteError as exc:
            book = {str(o.get("order_id")): o for o in self.broker.orders()}
            if str((book.get(rest["order_id"]) or {}).get("status") or "").upper() == "COMPLETE":
                raise KiteError(f"The stoploss order {rest['order_id']} has already filled at {self.broker.label}.") from exc
            if str((book.get(rest["order_id"]) or {}).get("status") or "").upper() not in ("CANCELLED", "REJECTED"):
                raise
        row["resting"] = None

    def delete(self, trigger_id) -> dict:
        with self._lock:
            data = self._read()
            row = self._find(data, trigger_id)
            if row["status"] != "active":
                raise KiteError(f"GTT {trigger_id} is {row['status']} and cannot be deleted.")
            self._take_off(row)
            row.update(status="deleted", updated_at=self._now().strftime("%Y-%m-%d %H:%M:%S"))
            self._write(data)
        return {"trigger_id": int(trigger_id)}

    # -- the stoploss resting at the broker -------------------------------------------------------------------------

    @staticmethod
    def stop_leg(row: dict) -> int | None:
        """The leg that is a stoploss and can rest at the broker as an SL order: the lower leg of a sell OCO, the
        upper of a buy OCO, or a single trigger that sells under / buys over the price (a stop). Else None."""
        side = row["orders"][0]["transaction_type"]
        if row["type"] == "two-leg":
            return 0 if side == "SELL" else 1
        trigger, start = row["condition"]["trigger_values"][0], _float(row["condition"].get("last_price"))
        if start and ((side == "SELL" and trigger < start) or (side == "BUY" and trigger > start)):
            return 0
        return None

    def _rests(self, row: dict) -> bool:
        return bool(getattr(self.broker, "resting_stops", False)) and self.stop_leg(row) is not None

    def _left(self, row: dict, leg: int) -> int:
        return int(row["orders"][leg]["quantity"]) - int(row.get("stop_filled") or 0)

    def _update(self, trigger_id, **changes) -> dict | None:
        with self._lock:
            data = self._read()
            row = self._find(data, trigger_id)
            if row["status"] != "active":
                return None
            row.update(changes)
            self._write(data)
            return dict(row)

    def _arm(self, row: dict, today: str) -> dict:
        """Place the stoploss leg at the broker as an SL order (day order: placed again each trading day)."""
        leg = self.stop_leg(row)
        left = self._left(row, leg)
        if left <= 0 or row.get("resting_refused") == today:
            return row
        order = row["orders"][leg]
        trigger = row["condition"]["trigger_values"][leg]
        try:
            answer = self.broker.place_order({
                "exchange": order["exchange"], "tradingsymbol": order["tradingsymbol"],
                "transaction_type": order["transaction_type"], "quantity": left, "product": order["product"],
                "order_type": "SL", "price": order["price"], "trigger_price": trigger, "variety": "regular",
                "validity": "DAY", "tag": f"GTT{row['id']}"})
            order_id = (answer or {}).get("order_id")
            if not order_id:
                raise KiteError(f"{self.broker.label} gave no order id: {str(answer)[:160]}")
        except KiteError as exc:
            logger.warning("%s GTT %s stoploss order refused: %s", self.broker.label, row["id"], exc)
            return self._update(row["id"], resting=None, resting_refused=today,
                                resting_error=str(exc)[:300]) or row
        return self._update(row["id"], resting={"order_id": str(order_id), "day": today, "quantity": left},
                            resting_error=None) or row

    def _follow_resting(self, row: dict, book: dict, ltp: float | None, today: str) -> int | None:
        """A GTT whose stoploss rests at the broker. Returns its id when it ends (stop filled or target sent)."""
        rest = row["resting"]
        order = book.get(rest["order_id"])
        if order is None:
            return None                                   # not in today's book yet: look again next pass
        status = str(order.get("status") or "").upper()
        filled = int(_float(order.get("filled_quantity")))
        leg = self.stop_leg(row)
        if status == "COMPLETE":
            self._finish(row["id"], leg, rest["order_id"], ltp, "triggered")
            return row["id"]
        if status in ("CANCELLED", "REJECTED"):
            # Cancelled (by hand at the broker, or at the day's end) or refused: count what filled and let the desk
            # watch the stoploss itself for the rest of the day.
            self._update(row["id"], resting=None, stop_filled=int(row.get("stop_filled") or 0) + filled,
                         resting_refused=today, resting_error=f"The stoploss order was {status.lower()} at "
                         f"{self.broker.label}: {order.get('status_message') or ''}".strip())
            return None
        if row["type"] != "two-leg" or not ltp:
            return None
        target = 1 - leg
        if fired_leg(row, ltp) != target:
            return None
        # The target is reached: take the stoploss order off, then sell (or buy back) what is left at the target.
        try:
            self.broker.cancel_order(rest["order_id"])
        except KiteError as exc:
            logger.info("%s GTT %s: stoploss order not cancelled (%s); checked again", self.broker.label, row["id"], exc)
            return None
        after = {str(o.get("order_id")): o for o in self.broker.orders()}.get(rest["order_id"]) or order
        if str(after.get("status") or "").upper() == "COMPLETE":
            self._finish(row["id"], leg, rest["order_id"], ltp, "triggered")
            return row["id"]
        stop_filled = int(row.get("stop_filled") or 0) + int(_float(after.get("filled_quantity")))
        row = self._update(row["id"], resting=None, stop_filled=stop_filled) or row
        return row["id"] if self._fire(row["id"], target, ltp) else None

    def _finish(self, trigger_id, leg: int, order_id: str, ltp, status: str, error: str = "") -> None:
        stamp = self._now().strftime("%Y-%m-%d %H:%M:%S")
        result = {"order_result": {"order_id": order_id, "status": "success"}} if order_id else \
            {"order_result": {"status": "failed", "rejection_reason": error[:300]}}
        with self._lock:
            data = self._read()
            row = self._find(data, trigger_id)
            if row["status"] != "active":
                return
            row["orders"][leg]["result"] = {**result, "triggered_at": ltp, "timestamp": stamp}
            stop = (leg == 0) == (row["orders"][leg]["transaction_type"] == "SELL")
            row.update(status=status, updated_at=stamp, triggered_leg=leg, resting=None,
                       leg=("stop" if stop else "target") if row["type"] == "two-leg" else None)
            self._write(data)

    # -- the watcher ----------------------------------------------------------------------------------------------

    def check(self) -> list[int]:
        """One pass: keep each stoploss resting at the broker where it can, price every active GTT in market hours and
        fire those whose trigger is crossed."""
        now = self._now()
        today = now.strftime("%Y-%m-%d")
        with self._lock:
            data = self._read()
            active = [r for r in self._mine(data) if r["status"] == "active"
                      and market_open(r["condition"]["exchange"], now)]
            # Old finished GTTs are dropped after 30 days so the file stays small.
            keep = [r for r in self._mine(data) if r["status"] == "active"
                    or (now.replace(tzinfo=None) - datetime.strptime(r["updated_at"], "%Y-%m-%d %H:%M:%S")).days < 30]
            if len(keep) != len(self._mine(data)):
                data["brokers"][self.broker.name] = keep
                self._write(data)
        if not active or not self.broker.connected:
            return []
        book: dict = {}
        if any(self._rests(r) for r in active):
            try:
                book = {str(o.get("order_id")): o for o in self.broker.orders()}
            except KiteError as exc:
                logger.info("%s GTT order book: %s", self.broker.label, exc)
                book = {}
            for i, row in enumerate(active):
                if self._rests(row) and (not row.get("resting") or row["resting"].get("day") != today):
                    active[i] = self._arm(row, today)
        names = sorted({f"{r['condition']['exchange']}:{r['condition']['tradingsymbol']}" for r in active})
        try:
            prices = self.broker.ltp(names)
        except KiteError as exc:
            logger.info("%s GTT prices: %s", self.broker.label, exc)
            prices = {}
        fired = []
        for row in active:
            ltp = prices.get(f"{row['condition']['exchange']}:{row['condition']['tradingsymbol']}")
            if row.get("resting"):
                done = self._follow_resting(row, book, ltp, today) if book else None
                if done is not None:
                    fired.append(done)
                continue
            leg = fired_leg(row, ltp) if ltp else None
            if leg is not None and self._fire(row["id"], leg, ltp):
                fired.append(row["id"])
        return fired

    def _fire(self, trigger_id: int, leg: int, ltp: float) -> bool:
        with self._lock:
            data = self._read()
            row = self._find(data, trigger_id)
            if row["status"] != "active":
                return False
            order = {**row["orders"][leg], "quantity": self._left(row, leg)}
        if order["quantity"] <= 0:                         # the stoploss order already sold it all
            self._finish(trigger_id, self.stop_leg(row) or 0, "", ltp, "triggered")
            return True
        try:
            answer = self.broker.place_order({**order, "variety": "regular", "validity": "DAY", "tag": f"GTT{trigger_id}"})
            order_id = (answer or {}).get("order_id")
            if not order_id:
                raise KiteError(f"{self.broker.label} gave no order id: {str(answer)[:160]}")
        except KiteError as exc:
            tries = self._attempts.get(trigger_id, 0) + 1
            self._attempts[trigger_id] = tries
            logger.warning("%s GTT %s order failed (try %s): %s", self.broker.label, trigger_id, tries, exc)
            if tries < MAX_ATTEMPTS:
                return False
            self._attempts.pop(trigger_id, None)
            self._finish(trigger_id, leg, "", ltp, "rejected", str(exc))
            return False
        self._attempts.pop(trigger_id, None)
        self._finish(trigger_id, leg, str(order_id), ltp, "triggered")
        return True

    def start(self) -> None:
        """Run the watcher in the background while any GTT is active."""
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            if not any(r["status"] == "active" for r in self._mine(self._read())):
                return
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name=f"gtt-{self.broker.name}", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            with contextlib.suppress(Exception):
                self.check()
            with self._lock:
                if not any(r["status"] == "active" for r in self._mine(self._read())):
                    self._thread = None
                    return
            self._stop.wait(POLL_SECONDS)
        with self._lock:
            self._thread = None


__all__ = ["LocalGtt", "fired_leg", "kite_rows", "market_open", "POLL_SECONDS"]
