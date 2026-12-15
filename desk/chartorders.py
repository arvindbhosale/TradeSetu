"""Orders from the chart: a buy or an intraday short sale with its stoploss and target, placed, moved and removed
from the price chart.

A chart order is an ordinary desk order (``Desk.preview`` / ``Desk.place``: the same risk limits, kill switch,
trade window, typed confirmation and journal) plus the protection the desk places for it once the entry fills.
For a buy (long):

- Paper, and live delivery (CNC): one GTT. Stoploss and target together are an OCO GTT (one cancels the other);
  only one of them is a single-trigger GTT. Zerodha holds a live GTT, so it works with the desk closed.
- Live intraday (MIS): Zerodha has no GTT for MIS, and two resting sell orders could both fill. So the desk keeps
  ONE sell order at the exchange: a stoploss (SL) order at the stoploss. When the price reaches the target the
  desk changes that same order into a limit sell at the target. The stoploss works with the desk closed; the
  target needs the desk running. Zerodha squares off whatever is left near the close.

A short sale of shares is intraday (MIS) only: Indian exchanges allow no delivery short. Its stoploss sits above the
price and its target below, and the exit is a buy:

- Live: the same single order as an intraday buy, mirrored: a stoploss (SL) buy, changed into a limit buy at the target.
- Paper: the desk watches the stoploss and target and buys back at the last price (every 20 seconds while it runs),
  and buys back every paper short at the square-off time in Settings, as Zerodha does for a real one.

A sale counts as a new position for the kill switch, the trade window, the size and count limits and the risk limit
per trade. A Sell of shares you hold, and a Buy while you are short intraday (it buys back), are plain orders with
no stoploss or target.

Every change to a placed stoploss or target is checked again (the price must still lie between them, and a
looser stoploss must stay inside the risk limit per trade) and needs a confirmation.

Index futures (NFO, BFO) are traded overnight (NRML) and protected by a GTT both ways: a sell OCO for a long, a buy
OCO (Zerodha allows one for F&O only) for a short. A short future always needs a stoploss. On an index chart the
levels are drawn on the index and sent on the future: each is moved by the basis (future minus index) at the time.

The entry can wait for a price ("Buy when the price reaches"): ``armed``. Live delivery buys and futures place a
single-trigger GTT at Zerodha, which survives the desk being closed; everything else (paper, intraday, a short sale of
shares) is triggered by the desk itself while it runs, on each live tick when Kite's stream is up, else every check.
Zerodha cannot chain a GTT to the order its trigger sends, so the stoploss and target are placed by the desk once it
sees that order fill. If the desk is not running then, the position has no stoploss until the desk's next check.

A trade can book part of its quantity at a first target (two chart orders, one entry, each with its own GTT), move
its stoploss to the entry price once that first target is hit, and trail its stoploss behind the best price.
"""

from __future__ import annotations

import contextlib
import json
import math
import secrets
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

from . import market
from .broker import (
    DERIVATIVES,
    TOKEN_SECONDS,
    Desk,
    OrderRejected,
    gtt_gap_text,
    gtt_too_close,
    is_future,
)
from .kite import KiteError

KEEP_CLOSED = 40                 # finished chart orders kept for the chart and its list
STOP_LIMIT_GAP = 0.005           # a stoploss order's limit price sits 0.5% past its trigger (default; Advanced)
MAX_STOP_BUFFER = 0.05           # and at most 5% past it
EXIT_GAP = 0.005                 # a limit that must fill now (stop hit after the target was working) sits 0.5% under
OPEN_STATES = ("armed", "waiting", "protected", "unprotected")
TRAIL_SECONDS = 30               # a live trailing stoploss is moved at most this often: each move is a call to Kite
MAX_TRAIL_PCT = 20.0
FAST_SECONDS = 1.0               # the live-tick check of one instrument runs at most once a second


def _price(raw: dict, key: str, label: str) -> float | None:
    value = raw.get(key)
    if value in (None, "", 0):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise OrderRejected([f"{label} must be a price above zero."])
    return market.round_to_tick(float(value))


def _rs(value: float) -> str:
    return f"₹{value:,.2f}"


def _short(item: dict) -> bool:
    return item.get("side") == "short"


def _derivative(item: dict) -> bool:
    return item.get("exchange") in DERIVATIVES


def _key(item: dict) -> str:
    return f"{item['exchange']}:{item['tradingsymbol']}"


def _number(raw: dict, key: str, label: str, low: float, high: float) -> float | None:
    value = raw.get(key)
    if value in (None, ""):
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
            or not low < value <= high:
        raise OrderRejected([f"{label} must be above {low:g} and at most {high:g}."])
    return float(value)


def ratio_after_charges(side: str, quantity: int, entry: float, stop: float, target: float, product: str,
                        exchange: str, tradingsymbol: str, factor: float = 1.0) -> dict:
    """Reward to risk before and after charges: what the target gains against what the stoploss loses, each with
    the round-trip charges of that exit taken off (a gain) or added (a loss)."""
    from .sizing import round_trip_charges

    sign = 1 if side == "BUY" else -1
    gross_risk = max((entry - stop) * sign, 0) * quantity * factor
    gross_reward = max((target - entry) * sign, 0) * quantity * factor
    loss = gross_risk + round_trip_charges(side, quantity, entry, stop, product, exchange, tradingsymbol)
    gain = gross_reward - round_trip_charges(side, quantity, entry, target, product, exchange, tradingsymbol)
    return {"ratio": round(gross_reward / gross_risk, 2) if gross_risk else None,
            "after_charges": round(gain / loss, 2) if loss > 0 else None,
            "loss": round(loss, 2), "gain": round(gain, 2)}


def size_for_risk(rupees: float, side: str, entry: float, stop: float, lot: int, product: str, exchange: str,
                  tradingsymbol: str, factor: float = 1.0) -> int:
    """The largest quantity, in whole lots, whose loss at the stoploss (charges included) stays within ``rupees``."""
    from .sizing import trade_risk

    per_unit = abs(entry - stop) * factor
    if per_unit <= 0 or rupees <= 0:
        return 0
    lots = int(rupees // (per_unit * lot))
    while lots > 0 and trade_risk(side, lots * lot, entry, stop, product, exchange, tradingsymbol, factor) > rupees:
        lots -= 1
    return lots * lot


def _exit_side(item: dict) -> str:
    return "BUY" if _short(item) else "SELL"


ENTRY_WORD = {"long": "buy", "short": "short sale"}


class ChartOrders:
    def __init__(self, desk: Desk, path: Path, derivatives=None):
        self.desk, self.path = desk, Path(path)
        self.derivatives = derivatives                # index futures for index charts (desk.fno.Derivatives)
        self._lock = threading.RLock()
        self._pending: dict[str, dict] = {}        # desk order token -> the stoploss and target it carries
        self._changes: dict[str, dict] = {}        # change token -> the change previewed
        self._items: list[dict] = self._load()
        self._stream = None
        self._listener = None
        self._hot: set[str] = set()                # instruments with a desk trigger or a trailing stoploss
        self._hit: set[str] = set()                # of those, the ones that ticked since the worker looked
        self._orders_moved = False                 # Kite pushed an order update for one of ours
        self._wake = threading.Event()
        self._fast_at: dict[str, float] = {}

    # -- storage ---------------------------------------------------------------------------------------------
    def _load(self) -> list[dict]:
        try:
            items = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(items, list):
                return [i for i in items if isinstance(i, dict) and i.get("id")]
        except (OSError, ValueError):
            pass
        return []

    def _save(self) -> None:
        done = [i for i in self._items if i["state"] not in OPEN_STATES]
        drop = {i["id"] for i in done[:-KEEP_CLOSED]} if len(done) > KEEP_CLOSED else set()
        self._items = [i for i in self._items if i["id"] not in drop]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._items, indent=1), encoding="utf-8")
        tmp.replace(self.path)
        self._sync_hot()

    def _now(self) -> str:
        return self.desk._now().strftime("%Y-%m-%d %H:%M:%S")

    def _log(self, item: dict, text: str) -> None:
        item.setdefault("log", []).append(f"{self._now()[11:16]} {text}")
        del item["log"][:-20]
        item["updated"] = self._now()

    def _find(self, item_id: str) -> dict:
        found = next((i for i in self._items if i["id"] == item_id), None)
        if found is None:
            raise OrderRejected(["That chart order is not on the desk any more."])
        return found

    def _group(self, item: dict) -> list[dict]:
        """The chart orders one entry made: two when part of the quantity is booked at a first target."""
        if not item.get("group"):
            return [item]
        return [i for i in self._items if i.get("group") == item["group"]]

    # -- how an order is protected ------------------------------------------------------------------------------
    @staticmethod
    def uses_gtt(mode: str, product: str, side: str = "long", exchange: str = "NSE") -> bool:
        if exchange in DERIVATIVES:
            return True                     # futures are overnight (NRML): a GTT either way, paper or live
        return side == "long" and (mode == "paper" or product == "CNC")

    @classmethod
    def kind_of(cls, mode: str, product: str, side: str = "long", exchange: str = "NSE") -> str:
        """How a chart order is protected: ``gtt``, ``order`` (one live intraday exit order) or ``watch`` (a paper
        short, followed by the desk)."""
        if cls.uses_gtt(mode, product, side, exchange):
            return "gtt"
        return "watch" if mode == "paper" else "order"

    def _kind(self, item: dict) -> str:
        return self.kind_of(item["mode"], item["product"], item.get("side", "long"), item["exchange"])

    def _desk_keeps_gtts(self) -> str:
        """The broker's name when the desk keeps GTTs itself for it (brokers without GTTs), else ""."""
        active = getattr(self.desk.kite, "active", None)
        return getattr(active, "label", "") if getattr(active, "local_gtt", None) is not None else ""

    @staticmethod
    def entry_kind_of(mode: str, product: str, side: str, exchange: str) -> str:
        """How a "when the price reaches" entry waits: ``gtt`` (a single-trigger GTT at Zerodha: live delivery buys
        and live futures) or ``desk`` (the desk watches the price and sends the order itself)."""
        if mode == "live" and (exchange in DERIVATIVES or (side == "long" and product == "CNC")):
            return "gtt"
        return "desk"

    def _tick_size(self, exchange: str, tradingsymbol: str) -> float:
        if exchange in DERIVATIVES and self.desk.contract_lookup:
            contract = self.desk.contract_lookup(exchange, tradingsymbol) or {}
            tick = float(contract.get("tick_size") or 0)
            if tick > 0:
                return tick
        return market.TICK

    def _round(self, item: dict, price: float, side: str | None = None) -> float:
        return market.round_to_tick(price, side, self._tick_size(item["exchange"], item["tradingsymbol"]))

    def _protection_text(self, mode: str, product: str, stop, target, side: str = "long", exchange: str = "NSE") -> str:
        if not stop and not target:
            return ""
        both = stop and target
        if exchange in DERIVATIVES:
            what = "the stoploss and target" if both else "the " + ("stoploss" if stop else "target")
            kind = "an OCO GTT (when one triggers the other is cancelled)" if both else "a GTT"
            where = "on the paper book, checked about once a minute in market hours" if mode == "paper" else \
                "at Zerodha, valid until the contract expires, so it works with the desk closed"
            return (f"After the {'sale' if side == 'short' else 'buy'} fills, the desk places {what} as {kind} "
                    f"that {'buys the future back' if side == 'short' else 'sells the future'}, {where}.")
        if side == "short":
            what = "the stoploss and target" if both else "the " + ("stoploss" if stop else "target")
            if mode == "paper":
                return (f"The desk watches {what} and buys back at the last price when the price reaches "
                        f"{'either' if both else 'it'} (checked every 20 seconds while the desk runs). Every paper "
                        f"short is bought back at the square-off time in Settings.")
            if both:
                return ("After the short sale fills, the desk places a stoploss buy order at Zerodha. When the price "
                        "falls to the target, the desk changes that same order into a limit buy at the target, so only "
                        "one buy order is ever working. The target needs the desk running; the stoploss does not. "
                        "Zerodha buys back intraday shorts near 15:20 IST.")
            return ("After the short sale fills, the desk places a stoploss buy order at Zerodha." if stop else
                    "After the short sale fills, the desk places a limit buy at the target at Zerodha.")
        if self.uses_gtt(mode, product, side, exchange):
            where = "on the paper book, checked about once a minute in market hours" if mode == "paper" \
                else "at Zerodha, valid for a year, so it works with the desk closed"
            kind = "an OCO GTT (when one triggers the other is cancelled)" if both else "a GTT"
            return f"After the buy fills, the desk places {'the stoploss and target' if both else 'the ' + ('stoploss' if stop else 'target')} as {kind} {where}."
        if both:
            return ("After the buy fills, the desk places a stoploss order at Zerodha. When the price reaches the target, "
                    "the desk changes that same order into a limit sell at the target, so only one sell order is ever "
                    "working. The target needs the desk running; the stoploss does not. Zerodha squares off intraday "
                    "positions near 15:20 IST.")
        if stop:
            return "After the buy fills, the desk places a stoploss order at Zerodha."
        return "After the buy fills, the desk places a limit sell at the target at Zerodha."

    def _margin(self, order: dict, mode: str, value: float) -> dict:
        from . import margin as margin_module

        if self.desk.kite.connected and margin_module.supported(self.desk.kite):
            try:
                got = margin_module.basket(self.desk.kite, [{**order, "price": order.get("price") or 0}], order["product"])
                return {"amount": got.get("total"), "source": got.get("owner") or "Zerodha"}
            except margin_module.MarginUnavailable as exc:
                reason = str(exc)
            except KiteError as exc:
                reason = str(exc)
        else:
            reason = margin_module.why_not(self.desk.kite) or ""
        if order["product"] == "CNC":
            return {"amount": round(value, 2), "source": "estimate", "note": "Delivery needs the full order value."}
        return {"amount": round(value / 5, 2), "source": "estimate",
                "note": "About 20% of the order value; Zerodha's intraday margin differs by stock. " + reason}

    # -- a new order ------------------------------------------------------------------------------------------------
    def _extras(self, raw: dict) -> dict:
        """What a chart order carries beyond its stoploss and target, checked: the price to wait for, the part
        booked at a first target, moving the stoploss to the entry after it, the trailing stoploss, and how far past
        its trigger a stoploss order's limit price sits."""
        trigger = _price(raw, "trigger", "The price to wait for")
        buffer_pct = raw.get("stop_buffer_pct")
        if buffer_pct in (None, ""):
            buffer = STOP_LIMIT_GAP
        elif isinstance(buffer_pct, bool) or not isinstance(buffer_pct, (int, float)) or not math.isfinite(buffer_pct) \
                or not 0 <= buffer_pct <= MAX_STOP_BUFFER * 100:
            raise OrderRejected([f"The stoploss order's limit gap must be 0 to {MAX_STOP_BUFFER * 100:g}%."])
        else:
            buffer = float(buffer_pct) / 100
        split = None
        given = raw.get("split")
        if isinstance(given, dict) and given:
            pct = _number(given, "pct", "The part booked at Target 1 (%)", 0, 99)
            first = _price(given, "target", "Target 1")
            if not pct or not first:
                raise OrderRejected(["Booking part at Target 1 needs the part (%) and the Target 1 price."])
            split = {"pct": pct, "target": first}
        trail = None
        given = raw.get("trail")
        if isinstance(given, dict) and given:
            by = str(given.get("by", "pct"))
            if by not in ("pct", "points"):
                raise OrderRejected(["The trailing stoploss is set in % or in price points."])
            value = _number(given, "value", "The trailing distance", 0, MAX_TRAIL_PCT if by == "pct" else 1e9)
            if not value:
                raise OrderRejected(["Enter how far the trailing stoploss stays behind the price."])
            trail = {"by": by, "value": value}
        return {"trigger": trigger, "buffer": buffer, "split": split, "trail": trail,
                "breakeven": raw.get("breakeven") is True}

    def preview(self, raw: dict) -> dict:
        mode = str(raw.get("mode", "paper"))
        order_raw = dict(raw.get("order") or {})
        exchange = str(order_raw.get("exchange", "")).upper()
        symbol = str(order_raw.get("tradingsymbol", "")).upper()
        derivative = exchange in DERIVATIVES
        if derivative:
            if not is_future(exchange, symbol):
                raise OrderRejected(["Chart orders trade shares and futures. Trade options from Pro Scalper."])
            order_raw["product"] = "NRML"
        elif exchange not in ("NSE", "BSE"):
            raise OrderRejected(["Chart orders are for NSE and BSE shares and index futures."])
        side = str(order_raw.get("side", "")).upper()
        stop, target = _price(raw, "stop", "Stoploss"), _price(raw, "target", "Target")
        extras = self._extras(raw)
        trigger, split, trail, buffer = extras["trigger"], extras["split"], extras["trail"], extras["buffer"]
        tick = self._tick_size(exchange, symbol)
        if derivative and tick != market.TICK:
            stop, target, trigger = (market.round_to_tick(v, None, tick) if v else v for v in (stop, target, trigger))
            if split:
                split["target"] = market.round_to_tick(split["target"], None, tick)
        kind = self._entry_kind(mode, order_raw)
        if kind in ("sell", "cover") and (stop or target or trigger or split or trail):
            raise OrderRejected(["Stoploss, target and waiting for a price are for a new buy or short sale. "
                                 + ("This sell sells what you hold." if kind == "sell" else
                                    "This buy buys back your short.")])
        order_raw.pop("intent", None)
        if kind in ("short", "cover"):
            order_raw["intent"] = "open" if kind == "short" else "close"
        long = kind == "long"
        if trigger:
            gap = buffer if long else -buffer
            order_raw["order_type"] = "LIMIT"
            order_raw["price"] = market.round_to_tick(trigger * (1 + gap), "BUY" if long else "SELL", tick)
        order_raw.setdefault("variety", "regular")
        review = self.desk.preview(order_raw, mode, stop=stop if kind in ("long", "short") else None, manual=True,
                                   allow_short=derivative and kind == "short", deferred=bool(trigger),
                                   fill_price=trigger if trigger and mode == "paper" else None)
        errors, warnings = list(review["errors"]), list(review["warnings"])
        o = review["order"]
        ltp = review["last_price"]
        entry = trigger or (ltp if mode == "paper" and ltp else None) or o["price"] or ltp
        lot = 1
        if derivative and self.desk.contract_lookup:
            lot = int((self.desk.contract_lookup(exchange, symbol) or {}).get("lot_size") or 1)
        factor = self.desk_multiplier(exchange, symbol)
        reward, plan, parts = None, None, None
        entry_kind = self.entry_kind_of(mode, o["product"], kind, exchange) if trigger else None
        if kind in ("sell", "cover") and mode == "live" and self._open_exit_orders(o["exchange"], o["tradingsymbol"]):
            errors.append("A chart stoploss or target order for this share is still working at Zerodha. Remove it first "
                          "(Remove in the list under the ticket): after this order it would open a new position when it fills.")
        if kind == "short" and not derivative and mode == "paper" and self.desk.window_status()["square_off"]:
            errors.append(f"It is past the square-off time ({self.desk.settings.get('square_off')} IST, Settings): the desk "
                          f"buys paper shorts back then, so this one would be bought back at once.")
        if kind == "short" and not derivative and o["product"] != "MIS":
            errors.append("Shares can be sold short only intraday. Indian exchanges allow no delivery (positional) "
                          "short; that needs a futures contract.")
        if kind == "short" and derivative and not stop:
            errors.append("A short future needs a stoploss: its loss has no limit when the price rises.")
        if entry and kind in ("long", "short"):
            word = "buy" if long else "sale"
            if stop and (stop >= entry if long else stop <= entry):
                errors.append(f"The stoploss {_rs(stop)} must be {'below' if long else 'above'} the {word} price {_rs(entry)}.")
            if target and (target <= entry if long else target >= entry):
                errors.append(f"The target {_rs(target)} must be {'above' if long else 'below'} the {word} price {_rs(entry)}.")
            if target and (target > entry if long else target < entry):
                from .sizing import round_trip_charges
                reward = round(abs(target - entry) * o["quantity"] * factor
                               - round_trip_charges(side, o["quantity"], entry, target, o["product"], o["exchange"],
                                                    o["tradingsymbol"]), 2)
                if stop and (stop < entry if long else stop > entry):
                    plan = ratio_after_charges("BUY" if long else "SELL", o["quantity"], entry, stop, target,
                                               o["product"], o["exchange"], o["tradingsymbol"], factor)
            uses_gtt = self.uses_gtt(mode, o["product"], kind, exchange)
            if uses_gtt and bool(stop) != bool(target) and not split:
                level = stop or target
                if gtt_too_close(level, entry):
                    errors.append(f"The {'stoploss' if stop else 'target'} {_rs(level)} is within {gtt_gap_text(entry)} "
                                  f"of the price. Zerodha refuses a GTT that close; move it further away.")
            if mode == "live" and (stop or target):
                if uses_gtt and "place_gtt_order" not in self.desk.kite.tools:
                    errors.append(self._no_gtt("so the stoploss and target could not be placed."))
                if not uses_gtt and stop and target and "modify_order" not in self.desk.kite.tools:
                    errors.append("The connected Kite server cannot change orders, which an intraday stoploss with a "
                                  "target needs. Use the desk's own kite-mcp-server, or set only a stoploss.")
            local = self._desk_keeps_gtts()
            if mode == "live" and local and (uses_gtt and (stop or target) or entry_kind == "gtt"):
                resting = getattr(self.desk.kite.active, "resting_stops", False)
                warnings.append(f"{local} has no GTT of its own: TradeSetu keeps these GTTs itself and sends the order "
                                "when the price gets there. " + (
                                    f"The stoploss rests at {local} as an SL order, so it works with the desk down "
                                    "during the day; the target, an entry that waits for a price, and placing the SL "
                                    "order again each morning need the desk running." if resting else
                                    f"Unlike Zerodha's, they work ONLY while this desk is running and signed in to "
                                    f"{local}.") + " Where this screen says a GTT works with the desk closed, that is "
                                "true for Zerodha only.")
            if split:
                first = split["target"]
                if not (stop and target):
                    errors.append("Booking part at Target 1 needs both a stoploss and a final target.")
                elif not (entry < first < target if long else target < first < entry):
                    errors.append(f"Target 1 {_rs(first)} must lie between the {word} price {_rs(entry)} and the final "
                                  f"target {_rs(target)}.")
                q1 = int(o["quantity"] * split["pct"] / 100 // lot) * lot
                q2 = o["quantity"] - q1
                if q1 < lot or q2 < lot:
                    errors.append(f"{o['quantity']} is too few to book part at Target 1: each part needs at least "
                                  f"{'one lot' if lot > 1 else 'one share'}.")
                parts = [{"quantity": q1, "target": first}, {"quantity": q2, "target": target}]
                if stop and q1 >= lot and (first > entry if long else first < entry):
                    parts[0]["plan"] = ratio_after_charges("BUY" if long else "SELL", q1, entry, stop, first,
                                                           o["product"], o["exchange"], o["tradingsymbol"], factor)
                if not uses_gtt and mode == "live":
                    warnings.append("Each part gets its own stoploss order at Zerodha; together they never sell more "
                                    "than you hold.")
            if extras["breakeven"] and not split:
                errors.append("Moving the stoploss to the entry after Target 1 needs a part booked at Target 1.")
            if trail and not stop:
                errors.append("A trailing stoploss needs a stoploss to start from.")
            if trail:
                warnings.append("The desk moves the trailing stoploss as the price moves your way (never back), while it "
                                "runs" + (f", at most every {TRAIL_SECONDS} seconds for a live order" if mode == "live" else "")
                                + ". With the desk closed the last stoploss stands.")
            if extras["breakeven"]:
                warnings.append("When Target 1 is hit the desk moves the stoploss of the rest to the entry price, while "
                                "it runs.")
        if trigger and kind in ("long", "short"):
            if ltp and abs(trigger - ltp) < tick / 2:
                errors.append(f"The price is already {_rs(ltp)}. Use Market or Limit to {'buy' if long else 'sell'} now.")
            if entry_kind == "gtt":
                if ltp and gtt_too_close(trigger, ltp):
                    errors.append(f"The price to wait for {_rs(trigger)} is within {gtt_gap_text(ltp)} of the last price "
                                  f"{_rs(ltp)}. Zerodha refuses a GTT that close; use a Limit order instead.")
                if "place_gtt_order" not in self.desk.kite.tools:
                    errors.append(self._no_gtt("so the entry cannot wait for a price at the broker."))
                warnings.append("Zerodha holds the entry as a GTT, so it works with the desk closed. Zerodha cannot attach "
                                "a stoploss to it: the desk places the stoploss and target once it sees the order fill "
                                "(at once on Kite's live stream, else within 20 seconds). If the desk is not running "
                                "then, the position has NO stoploss until it runs again, and you get an alert.")
            else:
                if mode == "live" and o["product"] == "MIS" and self.desk.window_status()["square_off"]:
                    errors.append("It is past the square-off time: an intraday entry cannot wait for a price now.")
                warnings.append("The desk watches the price and sends the order when it is reached"
                                + (" (live: only while the desk runs and is connected to Kite)" if mode == "live" else "")
                                + ". It fires once" + (", and is cancelled at the square-off time if not reached"
                                                        if o["product"] == "MIS" else "") + ".")
            warnings.append(f"When the price reaches {_rs(trigger)} a limit {'buy' if long else 'sale'} is sent at "
                            f"{_rs(o['price'])}: if the price jumps past that, it may not fill.")
        if mode == "live" and o["product"] == "MIS" and kind in ("long", "short") and o["order_type"] == "LIMIT" \
                and (stop or target) and not trigger:
            warnings.append(f"A limit {ENTRY_WORD[kind]} that has not filled carries no stoploss yet: the desk places it "
                            f"once Kite reports the fill (checked every 20 seconds while the desk runs).")
        if kind == "short":
            warnings.append("A short loses money when the price rises, with no limit to how far it can rise. "
                            + ("Hold it overnight only with the margin for a gap against you." if derivative else
                               "Zerodha buys it back near 15:20 IST if you do not." if mode == "live" else
                               "The desk buys paper shorts back at the square-off time in Settings."))
        if derivative and stop:
            warnings.append(f"The stoploss order's limit sits {buffer * 100:g}% past its trigger so a fast move still "
                            f"fills; a gap past even that leaves it unfilled.")
        token = review["token"]
        if token and errors:
            self.desk._take(token)          # this order is not to be placed: its token must not work
            token = None
        if token:
            with self._lock:
                now = time.monotonic()
                self._pending = {t: v for t, v in self._pending.items() if v["expires"] > now}
                self._pending[token] = {"stop": stop, "target": target, "mode": mode, "side": kind,
                                        "trigger": trigger, "entry_kind": entry_kind, "parts": parts, "trail": trail,
                                        "breakeven": extras["breakeven"], "buffer": buffer, "lot": lot,
                                        "chart": raw.get("chart"), "basis": raw.get("basis"),
                                        "expires": now + TOKEN_SECONDS}
        value = review["value"]
        return {**review, "ok": not errors, "errors": errors, "warnings": warnings, "token": token, "kind": kind,
                "stop": stop, "target": target, "entry": entry, "reward": reward, "plan": plan, "parts": parts,
                "trigger": trigger, "entry_kind": entry_kind, "trail": trail, "breakeven": extras["breakeven"],
                "lot": lot, "stop_buffer_pct": round(buffer * 100, 2),
                "protection": self._protection_text(mode, o["product"], stop, target, kind, exchange)
                if kind in ("long", "short") else "",
                "margin": self._margin(o, mode, value) if value and kind in ("long", "short") else None}

    @staticmethod
    def desk_multiplier(exchange: str, tradingsymbol: str) -> float:
        from .broker import multiplier

        try:
            return multiplier(exchange, tradingsymbol)
        except ValueError:
            return 1.0

    def _entry_kind(self, mode: str, order_raw: dict) -> str:
        """What a chart Buy or Sell does here: ``long`` (a new buy), ``sell`` (sells what is held), ``short`` (a
        short sale: intraday for shares, a short future) or ``cover`` (a buy that buys back a short)."""
        side = str(order_raw.get("side", "")).upper()
        product = str(order_raw.get("product", "CNC")).upper()
        where = SimpleNamespace(exchange=str(order_raw.get("exchange", "")).upper(),
                                tradingsymbol=str(order_raw.get("tradingsymbol", "")).upper())
        if where.exchange in DERIVATIVES:
            held = self.desk.paper.quantity(f"{where.exchange}:{where.tradingsymbol}") if mode == "paper" \
                else self.desk.live_position(where) if self.desk.kite.connected else 0
            if held is None:
                raise OrderRejected(["Could not read your positions from Kite to tell whether this order opens or "
                                     "closes one. Try again."])
            order_raw.pop("short", None)
            if side == "SELL":
                return "sell" if held > 0 else "short"
            return "cover" if held < 0 else "long"
        if mode == "paper":
            held = self.desk.paper.quantity(f"{where.exchange}:{where.tradingsymbol}")
        elif product == "MIS" and self.desk.kite.connected:
            held = self.desk.live_intraday_position(where)
            if held is None:
                raise OrderRejected(["Could not read your intraday positions from Kite to tell whether this order "
                                     "opens or closes one. Try again."])
        else:
            held = 0
        if side == "SELL":
            if order_raw.pop("short", False) is True:
                if held > 0:
                    raise OrderRejected([f"You hold {held} {where.tradingsymbol}. Sell those first; a short sale "
                                         f"starts from no position."])
                return "short"
            quantity = order_raw.get("quantity")
            if mode == "live" and product == "MIS" and isinstance(quantity, int) and quantity > max(held, 0):
                raise OrderRejected([f"You hold {max(held, 0)} {where.tradingsymbol} intraday; selling {quantity} would "
                                     f"sell short. To sell short, choose Short sell."])
            return "sell"
        order_raw.pop("short", None)
        return "cover" if product == "MIS" and held < 0 else "long"

    def _open_exit_orders(self, exchange: str, tradingsymbol: str) -> bool:
        with self._lock:
            return any(i["state"] == "protected" and (i.get("protection") or {}).get("kind") == "order"
                       and i["exchange"] == exchange and i["tradingsymbol"] == tradingsymbol for i in self._items)

    def _new_items(self, plan: dict, base: dict, state: str) -> list[dict]:
        """The chart orders one entry makes: one, or two when part is booked at Target 1 (each with its own
        quantity and target, the same stoploss)."""
        parts = plan.get("parts") or [{"quantity": base["quantity"], "target": plan["target"]}]
        group = uuid.uuid4().hex[:10] if len(parts) > 1 else None
        items = []
        for n, part in enumerate(parts):
            items.append({"id": uuid.uuid4().hex[:10], "mode": base["mode"], "side": plan.get("side", "long"),
                          "exchange": base["exchange"], "tradingsymbol": base["tradingsymbol"],
                          "quantity": part["quantity"], "product": base["product"],
                          "entry_order_id": base.get("entry_order_id"), "entry_price": base.get("entry_price"),
                          "stop": plan["stop"], "target": part["target"], "state": state, "protection": None,
                          "created": self._now(), "updated": self._now(), "log": [],
                          "group": group, "part": n + 1 if group else None, "parts": len(parts) if group else None,
                          "breakeven": bool(plan.get("breakeven")) and n > 0,
                          "trail": dict(plan["trail"]) if plan.get("trail") else None,
                          "stop_buffer": plan.get("buffer", STOP_LIMIT_GAP), "lot": plan.get("lot") or 1,
                          "entry": None, "chart": plan.get("chart"), "basis": plan.get("basis")})
        return items

    def place(self, token: str, phrase: str) -> dict:
        with self._lock:
            plan = self._pending.pop(token, None)
        if plan and plan.get("trigger"):
            pending = self.desk._take(token)
            order = pending["order"]
            if " ".join(str(phrase).upper().split()) != order.phrase:
                raise OrderRejected([f'Type "{order.phrase}" exactly to confirm.'])
            items = self._arm(plan, pending)
            return {"placed": None, "chart_order": dict(items[0]), "chart_orders": [dict(i) for i in items]}
        placed = self.desk.place(token, phrase)
        if not plan or not (plan["stop"] or plan["target"]):
            return {"placed": placed, "chart_order": None}
        items = self._new_items(plan, {"mode": placed["mode"], "exchange": placed["exchange"],
                                       "tradingsymbol": placed["tradingsymbol"], "quantity": placed["quantity"],
                                       "product": placed["product"], "entry_order_id": placed.get("order_id"),
                                       "entry_price": placed.get("fill_price") or placed.get("price") or None},
                                "waiting")
        with self._lock:
            self._items.extend(items)
            word = ENTRY_WORD[items[0]["side"]]
            for item in items:
                if item["mode"] == "paper":
                    self._log(item, f"Paper {word} filled at {_rs(item['entry_price'])}.")
                    self._protect(item)
                else:
                    self._log(item, f"{word.capitalize()} sent to Kite (order {item['entry_order_id']}). Stoploss and "
                                    f"target follow the fill.")
            self._save()
        return {"placed": placed, "chart_order": dict(items[0]), "chart_orders": [dict(i) for i in items]}

    def _arm(self, plan: dict, pending: dict) -> list[dict]:
        """Set up an entry that waits for a price: a GTT at Zerodha, or the desk's own watch."""
        order, mode = pending["order"], pending["mode"]
        trigger = plan["trigger"]
        ltp = self.desk.last_price(order.instrument)[0]
        items = self._new_items(plan, {"mode": mode, "exchange": order.exchange, "tradingsymbol": order.tradingsymbol,
                                       "quantity": order.quantity, "product": order.product, "entry_price": trigger},
                                "armed")
        send = {"exchange": order.exchange, "tradingsymbol": order.tradingsymbol, "side": order.side,
                "quantity": order.quantity, "product": order.product, "order_type": "LIMIT", "price": order.price,
                "variety": "regular"}
        if order.intent:
            send["intent"] = order.intent
        entry = {"kind": plan["entry_kind"], "trigger": trigger, "above": bool(ltp and trigger > ltp),
                 "limit": order.price, "order": send, "id": None}
        word = ENTRY_WORD[items[0]["side"]]
        with self._lock:
            if entry["kind"] == "gtt":
                placed = self.desk.auto_gtt({"exchange": order.exchange, "tradingsymbol": order.tradingsymbol,
                                             "side": order.side, "quantity": order.quantity, "product": order.product,
                                             "kind": "single", "trigger": trigger, "limit": order.price},
                                            mode, self._source(items[0]))
                entry["id"] = placed["order_id"]
                text = (f"Entry GTT {entry['id']} placed at Zerodha: {word} {order.quantity} when the price reaches "
                        f"{_rs(trigger)} (limit {_rs(order.price)}).")
            else:
                self.desk._journal({"time_ist": self._now(), "mode": mode, "source": self._source(items[0]), "ok": True,
                                    "exchange": order.exchange, "tradingsymbol": order.tradingsymbol,
                                    "side": order.side, "quantity": order.quantity, "armed": True,
                                    "note": f"waits for {trigger}"})
                text = (f"Waiting: the desk {'buys' if order.side == 'BUY' else 'sells'} {order.quantity} when the price "
                        f"{'rises' if entry['above'] else 'falls'} to {_rs(trigger)}.")
            for item in items:
                item["entry"] = json.loads(json.dumps(entry))
                self._log(item, text)
            self._items.extend(items)
            self._save()
        return items

    def _no_gtt(self, why: str) -> str:
        """Why no GTT can be placed: the Kite server lacks the tool, or the broker has no GTTs in TradeSetu."""
        status = self.desk.kite.status() if hasattr(self.desk.kite, "status") else {}
        if status.get("broker", "kite") != "kite":
            label = status.get("broker_label") or "Your broker"
            return (f"{label} GTTs are not supported in TradeSetu yet, {why} Use Zerodha (Kite) for delivery and "
                    f"futures stoploss/target orders, or trade Intraday or on paper.")
        return f"The connected Kite server cannot place GTTs, {why} Use the desk's own kite-mcp-server."

    def _source(self, item: dict) -> str:
        return f"chart:{item['id']}"

    def _exit(self, item: dict, order_type: str, price: float, trigger: float = 0.0) -> dict:
        """The order that closes a chart position: a sell for a buy, a buy back (cover) for a short sale."""
        raw = {"exchange": item["exchange"], "tradingsymbol": item["tradingsymbol"], "side": _exit_side(item),
               "quantity": item["quantity"], "product": item["product"], "order_type": order_type, "price": price}
        if trigger:
            raw["trigger_price"] = trigger
        if _short(item) or _derivative(item):
            raw["intent"] = "close"
        return raw

    def _stop_limit(self, item: dict, stop: float) -> float:
        """The limit price of the order a stoploss sends: past the trigger by the stoploss gap, so a fast move
        still fills."""
        gap = item.get("stop_buffer", STOP_LIMIT_GAP)
        return self._round(item, stop * (1 + gap if _short(item) else 1 - gap), _exit_side(item))

    def _gtt_raw(self, item: dict, stop, target) -> dict:
        raw = {"exchange": item["exchange"], "tradingsymbol": item["tradingsymbol"], "side": _exit_side(item),
               "quantity": item["quantity"], "product": "NRML" if _derivative(item) else "CNC"}
        if stop and target:
            return {**raw, "kind": "oco", "target": target, "stop": stop, "stop_limit": self._stop_limit(item, stop)}
        if stop:
            return {**raw, "kind": "single", "trigger": stop, "limit": self._stop_limit(item, stop)}
        return {**raw, "kind": "single", "trigger": target, "limit": target}

    def _stop_order(self, item: dict, stop: float) -> dict:
        return self._exit(item, "SL", self._stop_limit(item, stop), stop)

    def _protect(self, item: dict) -> None:
        """Place the stoploss and target for a filled buy. On failure the item is marked unprotected and the user
        is told at once: an open position without its stoploss must not pass unseen."""
        stop, target = item["stop"], item["target"]
        try:
            if self._kind(item) == "watch":
                item["protection"] = {"kind": "watch"}
                self._log(item, "The desk watches the "
                          + " and ".join(x for x in (stop and f"stoploss {_rs(stop)}", target and f"target {_rs(target)}") if x)
                          + " and buys back at the last price when one is reached.")
            elif self._kind(item) == "gtt":
                placed = self.desk.auto_gtt(self._gtt_raw(item, stop, target), item["mode"], self._source(item),
                                            protective=True)
                item["protection"] = {"kind": "gtt", "id": placed["order_id"]}
                what = " and ".join(x for x in (stop and f"stoploss {_rs(stop)}", target and f"target {_rs(target)}") if x)
                self._log(item, f"GTT {placed['order_id']} placed: {what}.")
            elif stop:
                placed = self.desk.auto_place(self._stop_order(item, stop), "live", self._source(item),
                                              protective=True)
                item["protection"] = {"kind": "order", "id": placed.get("order_id"), "working": "stop"}
                self._log(item, f"Stoploss order {placed.get('order_id')} placed at {_rs(stop)}"
                                + (f"; the desk watches the target {_rs(target)}." if target else "."))
            else:
                placed = self.desk.auto_place(self._exit(item, "LIMIT", target), "live", self._source(item),
                                              protective=True)
                item["protection"] = {"kind": "order", "id": placed.get("order_id"), "working": "target"}
                self._log(item, f"Target order {placed.get('order_id')} placed at {_rs(target)}.")
            item["state"] = "protected"
        except (OrderRejected, KiteError) as exc:
            item["state"], item["protection"] = "unprotected", None
            self._log(item, f"Stoploss and target NOT placed: {exc}")
            self.desk.notifier.notify(f"{item['tradingsymbol']}: stoploss and target not placed",
                                      f"{item['mode']} chart order {item['id']}: {exc}. The position is unprotected; "
                                      f"place them again from the chart or close it.", "bad")

    # -- changes to a placed order ---------------------------------------------------------------------------------
    def change_preview(self, item_id: str, raw: dict) -> dict:
        """Check a new stoploss and target for a placed chart order (a dragged line) and issue the token that applies
        it. ``raw`` gives both levels as they should be after the change; a missing one is removed."""
        with self._lock:
            item = dict(self._find(item_id))
        stop, target = _price(raw, "stop", "Stoploss"), _price(raw, "target", "Target")
        if _derivative(item):
            stop, target = (self._round(item, v) if v else v for v in (stop, target))
        errors, warnings = [], []
        if item["state"] not in OPEN_STATES:
            errors.append("This chart order is finished; there is nothing to change.")
        armed = item["state"] == "armed"
        trigger = None
        if armed:
            trigger = _price(raw, "trigger", "The price to wait for") or item["entry"]["trigger"]
            if _derivative(item):
                trigger = self._round(item, trigger)
        elif not stop and not target:
            errors.append("Keep a stoploss or a target, or remove both with Remove.")
        if armed and _derivative(item) and _short(item) and not stop:
            errors.append("A short future needs a stoploss.")
        ltp = self.desk.last_price(f"{item['exchange']}:{item['tradingsymbol']}")[0]
        if not ltp:
            errors.append("No price is available to check the change against.")
        elif armed:
            short, word = _short(item), "sale" if _short(item) else "buy"
            if stop and (stop <= trigger if short else stop >= trigger):
                errors.append(f"The stoploss {_rs(stop)} must be {'above' if short else 'below'} the {word} price {_rs(trigger)}.")
            if target and (target >= trigger if short else target <= trigger):
                errors.append(f"The target {_rs(target)} must be {'below' if short else 'above'} the {word} price {_rs(trigger)}.")
            if abs(trigger - ltp) < self._tick_size(item["exchange"], item["tradingsymbol"]) / 2:
                errors.append(f"The price is already {_rs(ltp)}. Remove this and buy or sell now instead.")
            if trigger != item["entry"]["trigger"] and item["entry"]["kind"] == "gtt" and gtt_too_close(trigger, ltp):
                errors.append(f"Zerodha refuses a GTT within {gtt_gap_text(ltp)} of the last price; move the line further away.")
            if trigger != item["entry"]["trigger"] and item["entry"]["kind"] == "gtt":
                warnings.append("The desk deletes the entry GTT at Zerodha and places a new one at the new price.")
        else:
            short = _short(item)
            now = "To buy back now, use Buy." if short else "To sell now, use Sell."
            if stop and (stop <= ltp if short else stop >= ltp):
                errors.append(f"The stoploss {_rs(stop)} must be {'above' if short else 'below'} the last price {_rs(ltp)}. {now}")
            if target and (target >= ltp if short else target <= ltp):
                errors.append(f"The target {_rs(target)} must be {'below' if short else 'above'} the last price {_rs(ltp)}. {now}")
            if self._kind(item) == "gtt" and bool(stop) != bool(target) and gtt_too_close(stop or target, ltp):
                errors.append(f"Zerodha refuses a GTT within {gtt_gap_text(ltp)} of the last price; move the line "
                              f"further away.")
        if item["state"] == "protected" and self._kind(item) == "order":
            if bool(stop) != bool(item["stop"]) or bool(target) != bool(item["target"]):
                errors.append("An intraday chart order can move its stoploss and target but not add or drop one. "
                              "Remove it and place the stoploss and target again.")
            if not market.session_status(self.desk._now())["open"]:
                errors.append("The market is closed: an intraday order can be changed only in market hours.")
            if "modify_order" not in self.desk.kite.tools:
                errors.append("The connected Kite server cannot change orders. Use the desk's own kite-mcp-server.")
        if item["state"] == "protected" and item["mode"] == "live" and self._kind(item) == "gtt" \
                and "modify_gtt_order" not in self.desk.kite.tools:
            warnings.append("This Kite server cannot change a GTT, so the desk deletes the old GTT and places a new "
                            "one. For a moment nothing protects the position, and if the new GTT is refused the "
                            "position stays unprotected (you are told at once).")
        risk = None
        entry = trigger or item.get("entry_price")
        quantity = sum(i["quantity"] for i in self._group(item)
                       if i["state"] in OPEN_STATES and (i is item or i["stop"] == item["stop"]))
        looser = stop and (not item["stop"] or (stop > item["stop"] if _short(item) else stop < item["stop"]))
        if stop and entry and (looser or (armed and trigger != item["entry"]["trigger"])):
            cfg = self.desk.settings.all()
            from .sizing import trade_risk
            capital = cfg["risk_capital"] or cfg["paper_capital"]
            loss = trade_risk("SELL" if _short(item) else "BUY", quantity, entry, stop, item["product"],
                              item["exchange"], item["tradingsymbol"],
                              self.desk_multiplier(item["exchange"], item["tradingsymbol"]))
            share = loss / capital * 100 if capital else 0.0
            risk = {"loss": round(loss, 2), "of_capital_pct": round(share, 2), "limit_pct": cfg["max_risk_pct"]}
            if cfg["max_risk_pct"] and share > cfg["max_risk_pct"]:
                errors.append(f"At {_rs(stop)} this trade loses about ₹{loss:,.0f}, {share:.1f}% of your ₹{capital:,.0f} "
                              f"capital. Your limit is {cfg['max_risk_pct']:g}% a trade (Settings).")
        token = None
        if not errors:
            token = secrets.token_urlsafe(18)
            with self._lock:
                now = time.monotonic()
                self._changes = {t: v for t, v in self._changes.items() if v["expires"] > now}
                self._changes[token] = {"id": item_id, "stop": stop, "target": target, "trigger": trigger,
                                        "expires": now + TOKEN_SECONDS}
        return {"ok": not errors, "errors": errors, "warnings": warnings, "token": token, "mode": item["mode"],
                "before": {"stop": item["stop"], "target": item["target"],
                           **({"trigger": item["entry"]["trigger"]} if armed else {})},
                "after": {"stop": stop, "target": target, **({"trigger": trigger} if armed else {})},
                "last_price": ltp, "risk": risk, "item": item}

    def change(self, token: str) -> dict:
        with self._lock:
            change = self._changes.pop(str(token), None)
            if not change or change["expires"] < time.monotonic():
                raise OrderRejected(["This confirmation has expired or was already used. Move the line again."])
            item = self._find(change["id"])
            stop, target = change["stop"], change["target"]
            before = (item["stop"], item["target"])
            if item["state"] == "armed":
                self._change_armed(item, stop, target, change.get("trigger"))
            elif item["state"] in ("waiting", "unprotected"):
                item["stop"], item["target"] = stop, target
                self._log(item, f"Stoploss {_rs(stop) if stop else 'none'}, target {_rs(target) if target else 'none'}.")
                if item["state"] == "waiting" and stop != before[0]:
                    for sibling in self._group(item):
                        if sibling is not item and sibling["state"] == "waiting":
                            sibling["stop"] = stop
                            self._log(sibling, f"Stoploss {_rs(stop) if stop else 'none'} (moved with part {item.get('part')}).")
                if item["state"] == "unprotected":
                    self._protect(item)
            elif self._kind(item) == "gtt":
                self._change_gtt(item, stop, target)
            elif self._kind(item) == "watch":
                item["stop"], item["target"] = stop, target
                self._log(item, f"Now watching stoploss {_rs(stop) if stop else 'none'}, target "
                                f"{_rs(target) if target else 'none'}.")
            else:
                self._change_order(item, stop, target)
            if item["state"] == "protected" and stop != before[0]:
                # one stoploss line on the chart stands for every part that shares it
                for other in self._group(item):
                    if other is not item and other["state"] == "protected" and other["stop"] == before[0]:
                        self._move_stop(other, stop, f"Moved with part {item.get('part')}")
            if (item["stop"], item["target"]) != before:
                self.desk._journal({"time_ist": self._now(), "mode": item["mode"], "source": self._source(item), "ok": True,
                                    "exchange": item["exchange"], "tradingsymbol": item["tradingsymbol"],
                                    "side": _exit_side(item), "quantity": item["quantity"], "change": True,
                                    "note": f"stoploss {before[0]} -> {item['stop']}, target {before[1]} -> {item['target']}"})
            self._save()
            return dict(item)

    def _change_armed(self, item: dict, stop, target, trigger) -> None:
        """A waiting entry's new levels. The stoploss and the price to wait for are shared by both parts of a split
        trade; each part keeps its own target."""
        group = [i for i in self._group(item) if i["state"] == "armed"]
        entry = item["entry"]
        if trigger and trigger != entry["trigger"]:
            ltp = self.desk.last_price(_key(item))[0]
            gap = item.get("stop_buffer", STOP_LIMIT_GAP)
            long = not _short(item)
            limit = self._round(item, trigger * (1 + gap if long else 1 - gap), "BUY" if long else "SELL")
            if entry["kind"] == "gtt":
                total = sum(i["quantity"] for i in group)
                try:
                    self.desk.cancel_gtt(item["mode"], entry["id"])
                except KiteError as exc:
                    raise OrderRejected([f"The entry GTT {entry['id']} could not be deleted: {exc}. It still stands."]) from exc
                try:
                    placed = self.desk.auto_gtt({"exchange": item["exchange"], "tradingsymbol": item["tradingsymbol"],
                                                 "side": entry["order"]["side"], "quantity": total,
                                                 "product": item["product"], "kind": "single", "trigger": trigger,
                                                 "limit": limit}, item["mode"], self._source(group[0]))
                except OrderRejected as exc:
                    for i in group:
                        self._close(i, f"The entry GTT was deleted to move it, but the new one was refused: {exc}. "
                                       f"Nothing is waiting any more.", "bad")
                    return
                new_id = placed["order_id"]
            else:
                new_id = entry.get("id")
            for i in group:
                i["entry"].update(trigger=trigger, limit=limit, id=new_id, above=bool(ltp and trigger > ltp))
                i["entry"]["order"]["price"] = limit
                i["entry_price"] = trigger
                self._log(i, f"Now waiting for {_rs(trigger)}" + (f" (entry GTT {new_id})." if entry["kind"] == "gtt" else "."))
        for i in group:
            if i["stop"] != stop:
                i["stop"] = stop
                self._log(i, f"Stoploss {_rs(stop) if stop else 'none'}.")
        if item["target"] != target:
            item["target"] = target
            self._log(item, f"Target {_rs(target) if target else 'none'}.")

    def _change_gtt(self, item: dict, stop, target) -> None:
        old = item["protection"]["id"]
        raw = self._gtt_raw(item, stop, target)
        if item["mode"] == "live" and "modify_gtt_order" in self.desk.kite.tools:
            review = self.desk.gtt_preview(raw, "live", protective=True, source=self._source(item))
            if not review["ok"]:
                raise OrderRejected(review["errors"])
            pending = self.desk._take(review["token"])
            try:
                self.desk.kite.modify_gtt(old, pending["gtt"].kite_args(pending["ltp"]))
            except KiteError as exc:
                raise OrderRejected([f"Kite did not change GTT {old}: {exc}. The old stoploss and target still stand."]) from exc
            item["stop"], item["target"] = stop, target
            self._log(item, f"GTT {old} changed: stoploss {_rs(stop) if stop else 'none'}, target {_rs(target) if target else 'none'}.")
            return
        status = (self.desk.gtt_status(item["mode"], old) or {}).get("status", "gone")
        if status != "active":
            raise OrderRejected([f"GTT {old} is {status}; it cannot be changed. Refresh the chart."])
        review = self.desk.gtt_preview(raw, item["mode"], protective=True, source=self._source(item))
        if not review["ok"]:
            raise OrderRejected(review["errors"])
        self.desk._take(review["token"])
        try:
            self.desk.cancel_gtt(item["mode"], old)
        except KiteError as exc:
            raise OrderRejected([f"GTT {old} could not be deleted to change it: {exc}. The old one still stands."]) from exc
        item["stop"], item["target"] = stop, target
        self._log(item, f"GTT {old} deleted to change it.")
        self._protect(item)

    def _change_order(self, item: dict, stop, target) -> None:
        protection = item["protection"]
        if protection["working"] == "stop" and stop != item["stop"]:
            order = self._stop_order(item, stop)
            try:
                self.desk.kite.modify_order(protection["id"], order_type="SL", quantity=item["quantity"],
                                            trigger_price=order["trigger_price"], price=order["price"])
            except KiteError as exc:
                raise OrderRejected([f"Kite did not change the stoploss order: {exc}. The old stoploss stands."]) from exc
            self._log(item, f"Stoploss order {protection['id']} moved to {_rs(stop)}.")
        elif protection["working"] == "target" and target != item["target"]:
            try:
                self.desk.kite.modify_order(protection["id"], order_type="LIMIT", quantity=item["quantity"], price=target)
            except KiteError as exc:
                raise OrderRejected([f"Kite did not change the target order: {exc}. The old target stands."]) from exc
            self._log(item, f"Target order {protection['id']} moved to {_rs(target)}.")
        item["stop"], item["target"] = stop, target

    def remove(self, item_id: str) -> dict:
        """Remove a chart order's stoploss and target (and cancel its entry if it has not filled). The position stays."""
        with self._lock:
            item = self._find(item_id)
            if item["state"] not in OPEN_STATES:
                raise OrderRejected(["This chart order is already finished."])
            if item["state"] in ("armed", "waiting") and len(self._group(item)) > 1:
                return self._remove_entry(item)
            if item["state"] == "armed":
                return self._remove_entry(item)
            try:
                if item["state"] == "waiting" and item["mode"] == "live" and item.get("entry_order_id"):
                    self.desk.kite.cancel_order(item["entry_order_id"])
                    self._log(item, f"Cancel sent for the {ENTRY_WORD[item.get('side', 'long')]} order {item['entry_order_id']}.")
                p = item.get("protection")
                if p and p["kind"] == "gtt":
                    self.desk.cancel_gtt(item["mode"], p["id"])
                elif p and p["kind"] == "order":
                    self.desk.kite.cancel_order(p["id"])
            except KiteError as exc:
                raise OrderRejected([f"Kite refused: {exc}. Nothing was removed; check the order in Kite."]) from exc
            item["state"], item["closed"] = "removed", "Stoploss and target removed by you."
            self._log(item, item["closed"])
            self._save()
            return dict(item)

    def _remove_entry(self, item: dict) -> dict:
        """Cancel an entry that has not filled, with every part it was to make."""
        group = [i for i in self._group(item) if i["state"] == item["state"]]
        try:
            entry = item.get("entry") or {}
            if item["state"] == "armed" and entry.get("kind") == "gtt" and entry.get("id"):
                self.desk.cancel_gtt(item["mode"], entry["id"])
                self._log(item, f"Entry GTT {entry['id']} deleted.")
            if item["state"] == "waiting" and item["mode"] == "live" and item.get("entry_order_id"):
                self.desk.kite.cancel_order(item["entry_order_id"])
                self._log(item, f"Cancel sent for the {ENTRY_WORD[item.get('side', 'long')]} order {item['entry_order_id']}.")
        except KiteError as exc:
            raise OrderRejected([f"Kite refused: {exc}. Nothing was removed; check the order in Kite."]) from exc
        text = "Entry cancelled by you: nothing was bought or sold." if item["state"] == "armed" else \
            "Stoploss and target removed by you; the entry order was cancelled."
        for i in group:
            i["state"], i["closed"] = "removed", text
            self._log(i, text)
        self._save()
        return dict(item)

    # -- the clock ---------------------------------------------------------------------------------------------------
    def tick(self) -> None:
        """Follow every open chart order: a live entry's fill, a GTT that triggered, the intraday target, a paper
        short's levels; and buy back paper shorts at the square-off time."""
        with self._lock:
            window = self.desk.window_status()
            if window["market"]:
                self._square_off_paper_shorts(window)
            open_items = [i for i in self._items if i["state"] in ("armed", "waiting", "protected")]
            if not open_items:
                return
            market_open = window["market"]
            live = [i for i in open_items if i["mode"] == "live" and i["state"] != "armed"]
            orders = None
            if live and market_open and self.desk.kite.connected:
                try:
                    orders = {str(o.get("order_id")): o for o in self.desk.kite.orders()}
                except KiteError:
                    orders = None
            changed = False
            for item in open_items:
                if item["state"] not in ("armed", "waiting", "protected"):
                    continue                  # a part of a split trade already handled with its other part
                try:
                    changed |= self._follow(item, orders, market_open, window)
                except (KiteError, OrderRejected) as exc:
                    self._log(item, f"Check failed: {exc}")
                    changed = True
            if changed:
                self._save()

    def _cover_paper(self, instrument: str, quantity: int, ltp: float, source: str) -> dict:
        exchange, symbol = instrument.split(":", 1)
        return self.desk.auto_place({"exchange": exchange, "tradingsymbol": symbol, "side": "BUY", "quantity": quantity,
                                     "product": "MIS", "order_type": "LIMIT", "intent": "close",
                                     "price": market.round_to_tick(ltp * (1 + EXIT_GAP), "BUY")}, "paper", source)

    def _square_off_paper_shorts(self, window: dict) -> None:
        """Buy back every paper short sale at the square-off time in Settings, or at the first chance on a later day
        (the desk was not running at the close): a paper short is intraday, like a real one."""
        today = self._now()[:10]
        for instrument, held in self.desk.paper.short_positions().items():
            if not window["square_off"] and (held.get("opened") or today) >= today:
                continue
            ltp = self.desk.last_price(instrument)[0]
            if not ltp:
                continue
            exchange, symbol = instrument.split(":", 1)
            mine = [i for i in self._items if i["mode"] == "paper" and i["state"] in OPEN_STATES
                    and i["exchange"] == exchange and i["tradingsymbol"] == symbol and _short(i)]
            try:
                placed = self._cover_paper(instrument, -int(held["quantity"]),
                                           ltp, self._source(mine[0]) if mine else "manual")
            except OrderRejected as exc:
                self.desk.notifier.notify(f"Paper short not bought back: {symbol}", str(exc), "bad")
                continue
            text = f"Square-off: bought back {-int(held['quantity'])} at {_rs(placed['fill_price'])}."
            for item in mine:
                self._close(item, text, "warn")
            if not mine:
                self.desk.notifier.notify(f"Paper short {symbol}: {text}", "intraday square-off", "warn")
            self._save()

    def _close(self, item: dict, text: str, level: str = "good") -> None:
        item["state"], item["closed"] = "closed", text
        self._log(item, text)
        self.desk.notifier.notify(f"Chart order {item['tradingsymbol']}: {text}", f"{item['mode']} · {item['id']}", level)

    def _filled(self, group: list[dict], filled: int, price: float | None) -> None:
        """The entry filled: share the quantity among the parts (a part fill goes to the first target's part in
        proportion, in whole lots) and place each part's stoploss and target."""
        total = sum(i["quantity"] for i in group)
        filled = filled or total
        if len(group) > 1 and filled < total:
            lot = group[0].get("lot") or 1
            first = int(filled * group[0]["quantity"] / total // lot) * lot
            shares = [first, filled - first]
        else:
            shares = [filled] if len(group) == 1 else [i["quantity"] for i in group]
        word = ENTRY_WORD[group[0].get("side", "long")].capitalize()
        for item, quantity in zip(group, shares, strict=False):
            if price:
                item["entry_price"] = price
            if quantity <= 0:
                self._close(item, "Only part of the entry filled; nothing is left for this part.", "warn")
                continue
            item["quantity"] = quantity
            self._log(item, f"{word} filled: {quantity} at {_rs(item['entry_price'] or 0)}.")
            if not item["stop"] and not item["target"]:
                self._close(item, "Filled. No stoploss or target was set, so there is nothing to place.", "warn")
                continue
            self._protect(item)

    def _infer_leg(self, item: dict, status: dict | None) -> str:
        """Which leg of a live OCO GTT triggered. Kite's GTT list does not say; the last price (nearer the target
        or the stoploss) does."""
        leg = (status or {}).get("leg")
        if leg in ("stop", "target"):
            return leg
        if not (item["stop"] and item["target"]):
            return "stop" if item["stop"] else "target"
        ltp = self.desk.last_price(_key(item))[0]
        if not ltp:
            return ""
        middle = (item["stop"] + item["target"]) / 2
        return "target" if (ltp < middle if _short(item) else ltp > middle) else "stop"

    def _gtt_order_id(self, status: dict | None, item: dict, orders: dict | None) -> str | None:
        """The order a triggered entry GTT sent: from Kite's GTT record, else the newest matching order today."""
        raw = (status or {}).get("raw") or {}
        for row in raw.get("orders") or []:
            result = (row or {}).get("result") or {}
            order_id = (result.get("order_result") or {}).get("order_id") or result.get("order_id")
            if order_id:
                return str(order_id)
        if (status or {}).get("order_id"):
            return str(status["order_id"])
        known = {str(i.get("entry_order_id")) for i in self._items} | \
            {str((i.get("protection") or {}).get("id")) for i in self._items}
        side = item["entry"]["order"]["side"]
        rows = [o for o in (orders or {}).values() if str(o.get("tradingsymbol", "")).upper() == item["tradingsymbol"]
                and str(o.get("exchange", "")).upper() == item["exchange"]
                and str(o.get("transaction_type", "")).upper() == side and str(o.get("order_id")) not in known]
        return str(rows[-1]["order_id"]) if rows else None

    def _try_fire(self, item: dict, ltp: float, window: dict) -> bool:
        """A desk-watched entry: send its order when the price reaches it."""
        group = [i for i in self._group(item) if i["state"] == "armed"]
        entry = item["entry"]
        if item["product"] == "MIS" and (window["square_off"] or item["created"][:10] != self._now()[:10]):
            for i in group:
                self._close(i, f"The price did not reach {_rs(entry['trigger'])} before the square-off time: the "
                               f"intraday entry is cancelled. Nothing was bought or sold.", "warn")
            return True
        if self.desk.settings.get("enforce_trade_window") and not window["entries"]:
            return False
        if not (ltp >= entry["trigger"] if entry["above"] else ltp <= entry["trigger"]):
            return False
        lead, word = group[0], ENTRY_WORD[group[0].get("side", "long")]
        raw = dict(entry["order"])
        mode = lead["mode"]
        try:
            placed = self.desk.auto_place(raw, mode, self._source(lead), allow_short=_derivative(lead) and _short(lead),
                                          manual=True, stop=lead["stop"], fill_price=ltp if mode == "paper" else None)
        except (OrderRejected, KiteError) as exc:
            for i in group:
                self._close(i, f"The price reached {_rs(entry['trigger'])} but the {word} was not placed: {exc}", "bad")
            return True
        for i in group:
            i["entry_order_id"], i["state"] = placed.get("order_id"), "waiting"
            self._log(i, f"Price {_rs(ltp)} reached {_rs(entry['trigger'])}: {word} "
                         + (f"filled at {_rs(placed.get('fill_price') or ltp)}." if mode == "paper" else
                            f"sent to Kite (order {placed.get('order_id')}). Stoploss and target follow the fill."))
        if mode == "paper":
            self._filled(group, int(placed.get("quantity") or 0), placed.get("fill_price") or ltp)
        self.desk.notifier.notify(f"Chart order {lead['tradingsymbol']}: price reached {_rs(entry['trigger'])}",
                                  f"{mode} {word} of {raw['quantity']} {'filled' if mode == 'paper' else 'sent'}", "good")
        return True

    def _follow_armed(self, item: dict, orders: dict | None, market_open: bool, window: dict) -> bool:
        entry = item["entry"]
        group = [i for i in self._group(item) if i["state"] == "armed"]
        if entry["kind"] == "desk":
            if not market_open:
                return False
            ltp = self.desk.last_price(_key(item))[0]
            return bool(ltp) and self._try_fire(item, ltp, window)
        if item["mode"] == "live" and not (market_open and self.desk.kite.connected):
            return False
        status = self.desk.gtt_status(item["mode"], entry["id"])
        state = (status or {}).get("status", "gone")
        if state == "active":
            return False
        if state != "triggered":
            for i in group:
                self._close(i, f"Entry GTT {entry['id']} is {state}: nothing was bought or sold.", "warn")
            return True
        order_id = self._gtt_order_id(status, item, orders)
        if item["mode"] == "paper" and (status or {}).get("fill_price"):
            for i in group:
                i["entry_order_id"], i["state"] = order_id, "waiting"
            self._filled(group, sum(i["quantity"] for i in group), status["fill_price"])
            return True
        if order_id is None:
            for i in group:
                i["state"], i["protection"] = "unprotected", None
                self._log(i, f"Entry GTT {entry['id']} triggered, but the desk cannot find the order it sent.")
            self.desk.notifier.notify(f"{item['tradingsymbol']}: entry GTT triggered, stoploss NOT placed",
                                      f"Entry GTT {entry['id']} triggered at Zerodha but the desk cannot find its order. "
                                      f"Check Kite; if it filled, place the stoploss from the chart or close it.", "bad")
            return True
        for i in group:
            i["entry_order_id"], i["state"] = order_id, "waiting"
            self._log(i, f"Entry GTT {entry['id']} triggered at Zerodha: order {order_id}. Stoploss and target follow "
                         f"the fill.")
        if orders is not None and order_id in orders:
            self._follow(item, orders, market_open, window)
        return True

    def _follow(self, item: dict, orders: dict | None, market_open: bool, window: dict | None = None) -> bool:
        p = item.get("protection")
        if item["state"] == "armed":
            return self._follow_armed(item, orders, market_open, window or self.desk.window_status())
        if item["state"] == "waiting":
            if orders is None:
                return False
            group = [i for i in self._group(item) if i["state"] == "waiting"]
            row = orders.get(str(item.get("entry_order_id")))
            if row is None:
                if item["created"][:10] != self._now()[:10] and not item.get("entry"):
                    for i in group:
                        self._close(i, "The entry order is no longer listed by Kite, so it did not fill. Nothing to protect.", "warn")
                    return True
                return False
            status, filled = str(row.get("status", "")).upper(), int(row.get("filled_quantity") or 0)
            if status == "COMPLETE" or (status in ("CANCELLED", "REJECTED") and filled):
                price = float(row.get("average_price") or 0) or None
                self._filled(group, filled, price)
                return True
            if status in ("CANCELLED", "REJECTED"):
                for i in group:
                    self._close(i, f"The {ENTRY_WORD[i.get('side', 'long')]} was {status.lower()} "
                                   f"({row.get('status_message') or 'no reason given'}). Nothing to protect.", "warn")
                return True
            return False
        if p and p["kind"] == "watch":
            return self._watch(item, market_open)
        if p and p["kind"] == "gtt":
            if item["mode"] == "live" and not (market_open and self.desk.kite.connected):
                return False
            status = self.desk.gtt_status(item["mode"], p["id"])
            state = (status or {}).get("status", "gone")
            if state == "active":
                ltp = self.desk.last_price(_key(item))[0] if market_open else None
                return self._trail(item, ltp)
            if state == "triggered":
                leg = self._infer_leg(item, status)
                fill = (status or {}).get("fill_price")
                name = {"stop": "Stoploss", "target": "Target"}.get(leg, "Stoploss or target")
                done = "bought the position back" if _short(item) else "sold the position"
                self._close(item, f"{name} hit{f' at {_rs(fill)}' if fill else ''}: GTT {p['id']} {done}."
                            + ("" if item["mode"] == "paper" else " Check in Kite that its order filled."),
                            "warn" if leg == "stop" else "good")
                if leg == "target":
                    self._after_target(item)
            else:
                self._close(item, f"GTT {p['id']} is {state}. The position is no longer protected by it.", "bad")
            return True
        if p and p["kind"] == "order":
            if orders is None:
                return False
            row = orders.get(str(p["id"]))
            if row is None:
                return False
            status = str(row.get("status", "")).upper()
            if status == "COMPLETE":
                price = float(row.get("average_price") or 0)
                name = "Target" if p["working"] == "target" else "Stoploss"
                self._close(item, f"{name} hit: {'bought back' if _short(item) else 'sold'} {item['quantity']} at "
                                  f"{_rs(price)}.", "good" if name == "Target" else "warn")
                if name == "Target":
                    self._after_target(item)
                return True
            if status in ("CANCELLED", "REJECTED"):
                self._close(item, f"The {'target' if p['working'] == 'target' else 'stoploss'} order was {status.lower()} "
                                  f"({row.get('status_message') or 'outside the desk'}). Check your position in Kite.", "bad")
                return True
            ltp = self.desk.last_price(f"{item['exchange']}:{item['tradingsymbol']}")[0]
            if not ltp or not market_open:
                return False
            short = _short(item)
            word = "buy" if short else "sell"
            if p["working"] == "stop" and item["target"] and (ltp <= item["target"] if short else ltp >= item["target"]):
                self.desk.kite.modify_order(p["id"], order_type="LIMIT", quantity=item["quantity"], price=item["target"])
                p["working"] = "target"
                self._log(item, f"Price {_rs(ltp)} reached the target: order {p['id']} is now a limit {word} at {_rs(item['target'])}.")
                return True
            if p["working"] == "target" and item["stop"] and (ltp >= item["stop"] if short else ltp <= item["stop"]):
                price = market.round_to_tick(ltp * (1 + EXIT_GAP if short else 1 - EXIT_GAP), _exit_side(item))
                self.desk.kite.modify_order(p["id"], order_type="LIMIT", quantity=item["quantity"], price=price)
                p["working"] = "exit"
                self._log(item, f"Price {_rs(ltp)} went back to the stoploss before the target filled: order {p['id']} "
                                f"changed to a limit {word} at {_rs(price)} to get out.")
                return True
            return self._trail(item, ltp)
        return False

    # -- trailing stoploss, and the stoploss to the entry after Target 1 ---------------------------------------
    def _trail(self, item: dict, ltp: float | None) -> bool:
        """Move a trailing stoploss up behind the best price since the entry (down above it for a short); never
        back. Returns whether the item changed."""
        trail = item.get("trail")
        if not trail or not item["stop"] or not ltp or item["state"] != "protected":
            return False
        short = _short(item)
        best = trail.get("best") or item.get("entry_price") or ltp
        best = min(best, ltp) if short else max(best, ltp)
        changed = best != trail.get("best")
        trail["best"] = best
        distance = best * trail["value"] / 100 if trail["by"] == "pct" else trail["value"]
        new = self._round(item, best + distance if short else best - distance, "BUY" if short else "SELL")
        step = max(self._tick_size(item["exchange"], item["tradingsymbol"]), item["stop"] * 0.001)
        if not (new < item["stop"] - step if short else new > item["stop"] + step):
            return changed
        if (new <= ltp) if short else (new >= ltp):
            return changed                    # it would trigger at once
        p = item.get("protection") or {}
        if p.get("kind") == "order" and p.get("working") != "stop":
            return changed                    # the one exit order is working the target
        if item["mode"] == "live" and time.time() - float(trail.get("moved_at") or 0) < TRAIL_SECONDS:
            return changed
        trail["moved_at"] = time.time()
        self._move_stop(item, new, "Trailing stoploss")
        return True

    def _move_stop(self, item: dict, stop: float, why: str) -> bool:
        before = item["stop"]
        try:
            kind = self._kind(item)
            if kind == "gtt":
                self._change_gtt(item, stop, item["target"])
            elif kind == "watch":
                item["stop"] = stop
            else:
                self._change_order(item, stop, item["target"])
        except (OrderRejected, KiteError) as exc:
            self._log(item, f"{why}: stoploss not moved to {_rs(stop)}: {exc}")
            return False
        self._log(item, f"{why}: stoploss {_rs(before)} → {_rs(stop)}.")
        self.desk._journal({"time_ist": self._now(), "mode": item["mode"], "source": self._source(item), "ok": True,
                            "exchange": item["exchange"], "tradingsymbol": item["tradingsymbol"],
                            "side": _exit_side(item), "quantity": item["quantity"], "change": True,
                            "note": f"{why.lower()}: stoploss {before} -> {item['stop']}"})
        return True

    def _after_target(self, item: dict) -> None:
        """Target 1 was hit: move the other part's stoploss to its entry price, if asked."""
        for other in self._group(item):
            if other is item or other["state"] != "protected" or not other.get("breakeven") or not other.get("entry_price"):
                continue
            short = _short(other)
            entry = self._round(other, other["entry_price"], "BUY" if short else "SELL")
            if other["stop"] and (other["stop"] <= entry if short else other["stop"] >= entry):
                continue
            ltp = self.desk.last_price(_key(other))[0]
            if ltp and ((ltp >= entry) if short else (ltp <= entry)):
                self._log(other, f"Target 1 hit, but the price {_rs(ltp)} is back at the entry: stoploss not moved.")
                continue
            self._move_stop(other, entry, "Target 1 hit")

    def _watch(self, item: dict, market_open: bool) -> bool:
        """A paper short's stoploss and target: buy back at the last price when either is reached."""
        instrument = f"{item['exchange']}:{item['tradingsymbol']}"
        short_now = max(-self.desk.paper.quantity(instrument), 0)
        if short_now == 0:
            self._close(item, "The short was bought back outside this chart order; nothing is left to protect.", "warn")
            return True
        changed = short_now < item["quantity"]
        if changed:
            self._log(item, f"Part of the short was bought back elsewhere: {short_now} left to protect.")
            item["quantity"] = short_now
        ltp = self.desk.last_price(instrument)[0] if market_open else None
        if not ltp:
            return changed
        leg = "stop" if item["stop"] and ltp >= item["stop"] else "target" if item["target"] and ltp <= item["target"] else ""
        if not leg:
            return self._trail(item, ltp) or changed
        placed = self._cover_paper(instrument, item["quantity"], ltp, self._source(item))
        self._close(item, f"{'Stoploss' if leg == 'stop' else 'Target'} hit: bought back {item['quantity']} at "
                          f"{_rs(placed['fill_price'])}.", "warn" if leg == "stop" else "good")
        if leg == "target":
            self._after_target(item)
        return True

    # -- the view ----------------------------------------------------------------------------------------------------
    def view(self, exchange: str = "", tradingsymbol: str = "", chart: str = "") -> dict:
        """The chart orders of one instrument, or of an index chart (``chart``: the orders on its futures)."""
        with self._lock:
            if chart:
                items = [dict(i) for i in self._items if i.get("chart") == chart]
            else:
                items = [dict(i) for i in self._items
                         if (not tradingsymbol or (i["tradingsymbol"] == tradingsymbol.upper()
                                                   and (not exchange or i["exchange"] == exchange.upper())))]
        tools = self.desk.kite.tools if self.desk.kite.connected else {}
        streaming = bool(self._stream and self._listener and self._stream_live())
        return {"items": list(reversed(items)), "open": sum(1 for i in items if i["state"] in OPEN_STATES),
                "can_modify": {"gtt": "modify_gtt_order" in tools, "order": "modify_order" in tools},
                "check_seconds": 1 if streaming else 20, "streaming": streaming}

    # -- Kite's live stream: desk-watched entries and trailing stoplosses on every tick ---------------------------
    def attach_stream(self, stream) -> None:
        """Follow ``stream`` (desk.livefeed.KiteStream): a desk-watched entry fires and a trailing stoploss moves on
        the tick that reaches it, and a fill Kite pushes is acted on at once. Without it, every 20-second check."""
        try:
            self._listener = stream.listen([])
            stream.on_tick(self._on_tick)
            stream.on_order(self._on_order)
        except Exception:               # noqa: BLE001 - a stream that cannot be followed leaves the 20 s check
            self._listener = None
            return
        self._stream = stream
        threading.Thread(target=self._worker, name="chart-orders-live", daemon=True).start()
        with self._lock:
            self._sync_hot()

    def _stream_live(self) -> bool:
        try:
            return self._stream.status().get("state") == "live"
        except Exception:               # noqa: BLE001
            return False

    def _sync_hot(self) -> None:
        hot = {_key(i) for i in self._items
               if (i["state"] == "armed" and (i.get("entry") or {}).get("kind") == "desk")
               or (i["state"] == "protected" and i.get("trail"))}
        if hot != self._hot:
            self._hot = hot
            if self._listener is not None:
                with contextlib.suppress(Exception):     # the stream is optional
                    self._listener.set_keys(sorted(hot))

    def _on_tick(self, key: str, tick: dict) -> None:
        if key in self._hot:            # on the stream's thread: note it and return
            self._hit.add(key)
            self._wake.set()

    def _on_order(self, order: dict) -> None:
        order_id = str((order or {}).get("order_id") or "")
        if not order_id:
            return
        ours = any(order_id in (str(i.get("entry_order_id")), str((i.get("protection") or {}).get("id")))
                   for i in list(self._items) if i["state"] in OPEN_STATES)
        if ours:
            self._orders_moved = True
            self._wake.set()

    def _worker(self) -> None:
        last_full = 0.0
        while True:
            self._wake.wait(5)
            self._wake.clear()
            keys, self._hit = self._hit, set()
            try:
                if keys:
                    self.fast(keys)
                if self._orders_moved and time.monotonic() - last_full >= 2:
                    self._orders_moved, last_full = False, time.monotonic()
                    self.tick()
            except Exception:           # noqa: BLE001 - the 20-second check still runs; never kill this thread
                time.sleep(1)

    def fast(self, keys) -> None:
        """The live-tick check of these instruments: desk-watched entries and trailing stoplosses only (no call to
        Kite unless one fires)."""
        now = time.monotonic()
        keys = [k for k in keys if now - self._fast_at.get(k, 0) >= FAST_SECONDS]
        if not keys:
            return
        for k in keys:
            self._fast_at[k] = now
        with self._lock:
            window = self.desk.window_status()
            if not window["market"]:
                return
            changed = False
            for item in [i for i in self._items if _key(i) in keys and i["state"] in ("armed", "protected")]:
                if item["state"] not in ("armed", "protected"):
                    continue
                ltp = self._stream.price(_key(item)) if self._stream else None
                if not ltp:
                    continue
                try:
                    if item["state"] == "armed" and (item.get("entry") or {}).get("kind") == "desk":
                        changed |= self._try_fire(item, ltp, window)
                    elif item["state"] == "protected" and item.get("trail"):
                        changed |= self._trail(item, ltp)
                except (KiteError, OrderRejected) as exc:
                    self._log(item, f"Check failed: {exc}")
                    changed = True
            if changed:
                self._save()

