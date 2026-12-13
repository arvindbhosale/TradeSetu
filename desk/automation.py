"""Orders from outside the desk: API keys, webhooks (TradingView, ChartInk), and approval before an order goes.

Three doors lead in, and all of them end in ``Desk.auto_place``, the path the desk's own algos use, so an outside
order passes every check a manual one does: the kill switch, live trading switched on, the trade window, the order
value and orders-a-day limits, the daily loss limit, holdings for a sell.

* **API keys** (``/api/v1/...``): for Python scripts, Amibroker, Excel or any program. A key is shown once and kept
  only as its SHA-256. Each key either may or may not place live orders; paper is always allowed.
* **Webhooks** (``/hook/<secret>``): TradingView and ChartInk cannot send a header, so the secret is the URL itself.
  Each webhook fixes its own account (paper or live), product and quantity; the alert only says what to do.
* **Approval**: an order from outside can wait in a list until you press Approve (in the app or on Telegram). By
  default live orders wait and paper orders go at once. A waiting order expires after a few minutes, and a restart
  drops every waiting order: an approval never fires late.

On top of the desk's own limits, each source (one key, one webhook, one script) may send only so many orders a
minute, so a script stuck in a loop is stopped after a handful of orders, not after hundreds.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import re
import secrets
import threading
import time
import uuid
from collections import deque
from pathlib import Path

from . import market
from .broker import Order, OrderRejected
from .kite import KiteError

logger = logging.getLogger(__name__)

KEY_PREFIX = "tsk_"
MAX_KEYS = 20
MAX_HOOKS = 30
HISTORY = 50                   # decided approvals kept for the screen
DUPLICATE_SECONDS = 30         # the same alert again this soon is a repeat (TradingView retries), not a new order
APPROVAL_CHOICES = ("live", "all", "none")
ACTIONS = ("BUY", "SELL", "SHORT", "COVER")
DEFAULTS = {"enabled": False, "approval": "live", "approval_minutes": 5, "orders_per_minute": 10}


class AutomationError(Exception):
    """An outside request that was refused before any order was made."""


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _name(raw, label: str = "Name") -> str:
    name = " ".join(str(raw or "").split())[:40]
    if not name:
        raise ValueError(f"{label} is empty.")
    return name


def _whole(raw, low: int, high: int, label: str) -> int:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or int(raw) != raw or not low <= raw <= high:
        raise ValueError(f"{label} must be a whole number from {low} to {high}.")
    return int(raw)


def split_symbol(symbol: str, exchange: str = "") -> tuple[str, str]:
    """'NSE:RELIANCE', 'RELIANCE' (with an exchange) or a TradingView ticker as (exchange, tradingsymbol)."""
    text = str(symbol or "").strip().upper()
    if not text:
        raise AutomationError("The symbol is empty.")
    if ":" in text:
        exchange, text = text.split(":", 1)
    text = text.strip()
    if text.endswith("!"):
        raise AutomationError(f"{text} is a TradingView continuous contract. Send the exact contract (for example "
                              f"NIFTY26DECFUT) or the share.")
    exchange = (exchange or "NSE").strip().upper()
    if exchange in ("NSE", "BSE") and text.endswith((".NS", ".BO")):
        text = text.rsplit(".", 1)[0]
    if exchange not in ("NSE", "BSE", "NFO", "BFO", "MCX"):
        raise AutomationError(f"Exchange {exchange} is not traded here: use NSE, BSE, NFO, BFO or MCX.")
    if not re.fullmatch(r"[A-Z0-9&_\-]{1,40}", text):
        raise AutomationError(f"“{text[:40]}” is not a valid trading symbol.")
    return exchange, text


def order_from(action: str, exchange: str, tradingsymbol: str, quantity: int, product: str = "",
               price: float | None = None, order_type: str = "LIMIT", trigger_price: float | None = None) -> dict:
    """An outside instruction (BUY, SELL, SHORT, COVER) as the desk's order fields."""
    action = str(action or "").strip().upper()
    if action not in ACTIONS:
        raise AutomationError(f"The action must be one of {', '.join(ACTIONS)}.")
    derivative = exchange in ("NFO", "BFO", "MCX")
    product = str(product or "").strip().upper() or ("NRML" if derivative else "CNC")
    if action in ("SHORT", "COVER"):
        if derivative:
            raise AutomationError("SHORT and COVER are for intraday shares. Futures and options are only bought "
                                  "and sold back from outside: writing options stays with the F&O algos.")
        product = "MIS"
    raw = {"exchange": exchange, "tradingsymbol": tradingsymbol, "quantity": quantity, "product": product,
           "side": "BUY" if action in ("BUY", "COVER") else "SELL",
           "intent": {"SHORT": "open", "COVER": "close"}.get(action, ""),
           "order_type": str(order_type or "LIMIT").strip().upper()}
    if price not in (None, "", 0):
        raw["price"] = price
    if trigger_price not in (None, "", 0):
        raw["trigger_price"] = trigger_price
    return raw


class Automation:
    """API keys, webhooks, the approval list and the per-source order rate; settings kept in ``automation.json``."""

    def __init__(self, desk, folder: Path, wall=time.time, clock=time.monotonic):
        self.desk = desk
        self.path = Path(folder) / "automation.json"
        self._wall, self._clock = wall, clock
        self._lock = threading.RLock()
        self.cfg = dict(DEFAULTS)
        self.keys: list[dict] = []
        self.hooks: list[dict] = []
        self._session_keys: dict[str, dict] = {}       # digest -> caller, for running scripts; never written down
        self._waiting: dict[str, dict] = {}
        self._decided: deque = deque(maxlen=HISTORY)
        self._sent: dict[str, deque] = {}             # source -> clock times of its recent orders
        self._recent_alerts: dict[tuple, float] = {}
        self.on_waiting: list = []                    # callables(item) -> True if they asked the user (Telegram)
        with contextlib.suppress(OSError, ValueError, TypeError):
            stored = json.loads(self.path.read_text(encoding="utf-8"))
            self.cfg.update({k: stored["config"][k] for k in DEFAULTS if k in (stored.get("config") or {})})
            self.keys = [k for k in stored.get("keys") or [] if isinstance(k, dict) and k.get("hash")]
            self.hooks = [h for h in stored.get("hooks") or [] if isinstance(h, dict) and h.get("token")]

    def _save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"config": self.cfg, "keys": self.keys, "hooks": self.hooks}, indent=1),
                           encoding="utf-8")
            with contextlib.suppress(OSError):
                tmp.chmod(0o600)
            tmp.replace(self.path)

    def _stamp(self) -> str:
        return self.desk._now().strftime("%Y-%m-%d %H:%M:%S")

    # -- settings ---------------------------------------------------------------------------------------------------
    def update(self, raw: dict) -> dict:
        if not isinstance(raw, dict):
            raise ValueError("Send the settings as an object.")
        with self._lock:
            cfg = dict(self.cfg)
            if "enabled" in raw:
                cfg["enabled"] = bool(raw["enabled"])
            if "approval" in raw:
                if raw["approval"] not in APPROVAL_CHOICES:
                    raise ValueError("Approval must be live, all or none.")
                cfg["approval"] = raw["approval"]
            if "approval_minutes" in raw:
                cfg["approval_minutes"] = _whole(raw["approval_minutes"], 1, 30, "Approval time (minutes)")
            if "orders_per_minute" in raw:
                cfg["orders_per_minute"] = _whole(raw["orders_per_minute"], 1, 60, "Orders a minute")
            self.cfg = cfg
            self._save()
        return dict(self.cfg)

    # -- API keys ---------------------------------------------------------------------------------------------------
    def create_key(self, name, live: bool = False) -> dict:
        name = _name(name, "Key name")
        with self._lock:
            if len(self.keys) >= MAX_KEYS:
                raise ValueError(f"Up to {MAX_KEYS} keys. Delete one you no longer use.")
            secret = KEY_PREFIX + secrets.token_urlsafe(32)
            record = {"id": uuid.uuid4().hex[:10], "name": name, "hash": _digest(secret), "hint": secret[-4:],
                      "live": bool(live), "created": self._stamp(), "last_used": None}
            self.keys.append(record)
            self._save()
        return {**self._public_key(record), "key": secret}

    def revoke_key(self, key_id: str) -> None:
        with self._lock:
            kept = [k for k in self.keys if k["id"] != key_id]
            if len(kept) == len(self.keys):
                raise ValueError("No such key.")
            self.keys = kept
            self._save()

    @staticmethod
    def _public_key(record: dict) -> dict:
        return {k: record.get(k) for k in ("id", "name", "hint", "live", "created", "last_used")}

    def key_list(self) -> list[dict]:
        with self._lock:
            return [self._public_key(k) for k in self.keys]

    def session_key(self, owner: str, name: str, live: bool) -> str:
        """A key for one run of a script: held in memory only, gone at restart or when the script stops."""
        secret = KEY_PREFIX + secrets.token_urlsafe(32)
        with self._lock:
            self._session_keys = {d: c for d, c in self._session_keys.items() if c["owner"] != owner}
            self._session_keys[_digest(secret)] = {"owner": owner, "name": name, "live": bool(live),
                                                   "source": f"script:{name}"}
        return secret

    def drop_session_key(self, owner: str) -> None:
        with self._lock:
            self._session_keys = {d: c for d, c in self._session_keys.items() if c["owner"] != owner}

    def caller(self, secret: str) -> dict | None:
        """Who an API key belongs to, or None. Keys are compared by their SHA-256."""
        secret = str(secret or "").strip()
        if not secret.startswith(KEY_PREFIX) or len(secret) > 100:
            return None
        digest = _digest(secret)
        with self._lock:
            session = self._session_keys.get(digest)
            if session:
                return dict(session)
            for record in self.keys:
                if secrets.compare_digest(record["hash"], digest):
                    record["last_used"] = self._stamp()
                    return {"owner": "key:" + record["id"], "name": record["name"], "live": record["live"],
                            "source": f"api:{record['name']}"}
        return None

    # -- webhooks ---------------------------------------------------------------------------------------------------
    def save_hook(self, raw: dict) -> dict:
        if not isinstance(raw, dict):
            raise ValueError("Send the webhook as an object.")
        kind = str(raw.get("kind") or "tradingview").lower()
        if kind not in ("tradingview", "chartink"):
            raise ValueError("The webhook is for TradingView or ChartInk.")
        mode = str(raw.get("mode") or "paper")
        if mode not in ("paper", "live"):
            raise ValueError("The account must be paper or live.")
        exchange = str(raw.get("exchange") or "NSE").upper()
        if exchange not in ("NSE", "BSE", "NFO", "BFO", "MCX") or (kind == "chartink" and exchange not in ("NSE", "BSE")):
            raise ValueError("ChartInk sends shares: pick NSE or BSE." if kind == "chartink" else
                             "Pick NSE, BSE, NFO, BFO or MCX.")
        product = str(raw.get("product") or ("NRML" if exchange in ("NFO", "BFO", "MCX") else "MIS")).upper()
        if product not in (("NRML", "MIS") if exchange in ("NFO", "BFO", "MCX") else ("CNC", "MIS")):
            raise ValueError("Product must be CNC (delivery) or MIS (intraday) for shares, NRML or MIS for F&O.")
        quantity = _whole(raw.get("quantity") or 0, 0, 100_000, "Quantity")
        budget = raw.get("budget") or 0
        if isinstance(budget, bool) or not isinstance(budget, (int, float)) or not 0 <= budget <= 1e8:
            raise ValueError("Amount per order must be rupees, 0 for none.")
        if bool(quantity) == bool(budget):
            raise ValueError("Give a quantity or an amount in rupees per order (one of the two).")
        action = str(raw.get("action") or "BUY").upper()
        if action not in ACTIONS:
            raise ValueError(f"The action must be one of {', '.join(ACTIONS)}.")
        hook = {"name": _name(raw.get("name"), "Webhook name"), "kind": kind, "mode": mode, "exchange": exchange,
                "product": product, "quantity": quantity, "budget": float(budget), "action": action,
                "enabled": bool(raw.get("enabled", True))}
        with self._lock:
            current = next((h for h in self.hooks if h["id"] == raw.get("id")), None) if raw.get("id") else None
            if current:
                current.update(hook)
            else:
                if len(self.hooks) >= MAX_HOOKS:
                    raise ValueError(f"Up to {MAX_HOOKS} webhooks.")
                current = {"id": uuid.uuid4().hex[:10], "token": secrets.token_urlsafe(24), "created": self._stamp(),
                           "last_alert": None, **hook}
                self.hooks.append(current)
            self._save()
            return dict(current)

    def delete_hook(self, hook_id: str) -> None:
        with self._lock:
            kept = [h for h in self.hooks if h["id"] != hook_id]
            if len(kept) == len(self.hooks):
                raise ValueError("No such webhook.")
            self.hooks = kept
            self._save()

    def hook_list(self) -> list[dict]:
        with self._lock:
            return [dict(h) for h in self.hooks]

    def handle_hook(self, token: str, body) -> list[dict]:
        """One alert from TradingView or ChartInk: the orders it makes, each placed, waiting or refused."""
        with self._lock:
            hook = next((h for h in self.hooks if secrets.compare_digest(h["token"], str(token or ""))), None)
        if hook is None:
            raise LookupError("unknown webhook")
        if not hook["enabled"]:
            raise AutomationError(f"The webhook “{hook['name']}” is switched off.")
        if not isinstance(body, dict):
            raise AutomationError("Send the alert message as JSON.")
        if hook["kind"] == "chartink":
            names = [s.strip() for s in str(body.get("stocks") or "").split(",") if s.strip()]
            prices = [p.strip() for p in str(body.get("trigger_prices") or "").split(",")]
            if not names:
                raise AutomationError("The ChartInk alert names no stocks.")
            signals = [{"symbol": n, "action": hook["action"],
                        "price_hint": prices[i] if i < len(prices) else None} for i, n in enumerate(names[:25])]
        else:
            signals = [{"symbol": body.get("symbol") or body.get("ticker"), "action": body.get("action"),
                        "exchange": body.get("exchange"), "quantity": body.get("quantity"), "price": body.get("price")}]
        with self._lock:
            hook["last_alert"] = self._stamp()
            self._save()
        out = []
        for signal in signals:
            try:
                out.append(self._hook_order(hook, signal))
            except (AutomationError, OrderRejected, KiteError, ValueError) as exc:
                out.append({"status": "refused", "symbol": str(signal.get("symbol") or "")[:40], "error": str(exc)})
                self.desk.notifier.notify(f"Webhook “{hook['name']}”: order refused", str(exc)[:300], "bad")
        return out

    def _hook_order(self, hook: dict, signal: dict) -> dict:
        exchange, symbol = split_symbol(signal.get("symbol"), signal.get("exchange") or hook["exchange"])
        action = str(signal.get("action") or "").strip().upper()
        mark = (hook["id"], exchange, symbol, action)
        now = self._clock()
        with self._lock:
            self._recent_alerts = {k: t for k, t in self._recent_alerts.items() if now - t < DUPLICATE_SECONDS}
            if mark in self._recent_alerts:
                return {"status": "repeat", "symbol": symbol,
                        "note": f"The same alert came {DUPLICATE_SECONDS} s ago; this one is ignored."}
            self._recent_alerts[mark] = now
        quantity = signal.get("quantity")
        if quantity in (None, "", 0):
            quantity = hook["quantity"]
            if not quantity:
                price = self._reference(exchange, symbol, action)
                quantity = int(hook["budget"] // price)
                if quantity < 1:
                    raise AutomationError(f"₹{hook['budget']:,.0f} does not buy one {symbol} at ₹{price:,.2f}.")
        elif isinstance(quantity, str):
            try:
                quantity = int(float(quantity))
            except ValueError:
                raise AutomationError("quantity must be a whole number") from None
        price = signal.get("price")
        if isinstance(price, str):
            try:
                price = float(price) if price.strip() else None
            except ValueError:
                raise AutomationError("price must be a number") from None
        raw = order_from(action, exchange, symbol, quantity, hook["product"], price)
        return self.submit(raw, hook["mode"], f"webhook:{hook['name']}", live_allowed=True,
                           label=f"Webhook “{hook['name']}” ({'ChartInk' if hook['kind'] == 'chartink' else 'TradingView'})")

    # -- orders -----------------------------------------------------------------------------------------------------
    def _reference(self, exchange: str, symbol: str, side_or_action: str) -> float:
        price, _ = self.desk.last_price(f"{exchange}:{symbol}")
        if not price:
            raise AutomationError(f"No price for {exchange}:{symbol} right now, so no limit price can be set. "
                                  f"Connect your broker, or send a price.")
        return float(price)

    def _price(self, raw: dict) -> tuple[dict, bool]:
        """A limit price for an order that came without one (or as MARKET): the last price plus the desk's limit
        buffer, as the algos do. Live orders from outside are always LIMIT orders."""
        raw = dict(raw)
        kind = str(raw.get("order_type") or "LIMIT").upper()
        if kind in ("SL", "SL-M"):
            return raw, False
        if kind == "LIMIT" and raw.get("price") not in (None, "", 0):
            return raw, False
        side = str(raw.get("side") or "").upper()
        reference = self._reference(str(raw.get("exchange") or ""), str(raw.get("tradingsymbol") or ""), side)
        buffer = float(self.desk.settings.get("limit_buffer_pct")) / 100
        raw["order_type"] = "LIMIT"
        raw["price"] = market.round_to_tick(reference * (1 + buffer if side == "BUY" else 1 - buffer), side)
        return raw, True

    def _rate(self, source: str) -> None:
        limit, now = int(self.cfg["orders_per_minute"]), self._clock()
        with self._lock:
            sent = self._sent.setdefault(source, deque())
            while sent and now - sent[0] >= 60:
                sent.popleft()
            if len(sent) >= limit:
                raise AutomationError(f"{source} sent {limit} orders in the last minute, the most allowed "
                                      f"(Automation → Orders a minute). This one was refused.")
            sent.append(now)

    def needs_approval(self, mode: str) -> bool:
        return self.cfg["approval"] == "all" or (self.cfg["approval"] == "live" and mode == "live")

    def submit(self, raw: dict, mode, source: str, live_allowed: bool, label: str = "") -> dict:
        """Place an order from outside, or put it in the approval list. Raises when it is refused at once."""
        if not self.cfg["enabled"]:
            raise AutomationError("Orders from outside are switched off. Turn them on in Automation.")
        if mode not in ("paper", "live"):
            raise AutomationError("mode must be paper or live")
        if mode == "live" and not live_allowed:
            raise AutomationError("This key may place paper orders only. Make a key that allows live orders.")
        if not isinstance(raw, dict):
            raise AutomationError("Send the order as an object.")
        raw, auto_price = self._price(raw)
        order = Order.parse(raw)                   # malformed orders are refused before they count against the rate
        self._rate(source)
        if self.needs_approval(mode):
            review = self.desk.preview(raw, mode, source=source)
            if not review["ok"]:                   # no use asking you to approve what would be refused
                raise OrderRejected(review["errors"])
            now = self._wall()
            item = {"id": uuid.uuid4().hex[:12], "status": "waiting", "mode": mode, "source": source,
                    "label": label or source, "order": raw, "auto_price": auto_price, "phrase": order.phrase,
                    "price": raw.get("price"), "created": self._stamp(), "created_at": now,
                    "expires_at": now + 60 * int(self.cfg["approval_minutes"])}
            with self._lock:
                self._waiting[item["id"]] = item
            self._ask(item)
            return self._public(item)
        entry = self.desk.auto_place(raw, mode, source)
        return {"status": "placed", "mode": mode, "order": entry}

    def _ask(self, item: dict) -> None:
        text = (f"{item['label']} wants to {'place a LIVE' if item['mode'] == 'live' else 'place a paper'} order: "
                f"{item['phrase']} at ₹{float(item['price'] or 0):,.2f} (limit). Approve within "
                f"{self.cfg['approval_minutes']} min, or it lapses.")
        asked = False
        for hook in self.on_waiting:
            with contextlib.suppress(Exception):
                asked = bool(hook(item, text)) or asked
        if asked:
            self.desk.notifier.record("Order waiting for your approval", text, "warn")
        else:
            self.desk.notifier.notify("Order waiting for your approval", text + " Open Automation in the app.", "warn")

    def _public(self, item: dict) -> dict:
        left = max(0, int(item.get("expires_at", 0) - self._wall())) if item["status"] == "waiting" else 0
        return {k: v for k, v in item.items() if k not in ("created_at", "expires_at", "auto_price")} | {"seconds_left": left}

    def expire(self) -> None:
        now = self._wall()
        with self._lock:
            for item_id in [i for i, item in self._waiting.items() if item["expires_at"] <= now]:
                item = self._waiting.pop(item_id)
                item["status"], item["result"] = "expired", "Not approved in time; nothing was sent."
                self._decided.appendleft(item)

    def approval(self, item_id: str) -> dict | None:
        self.expire()
        with self._lock:
            item = self._waiting.get(item_id) or next((i for i in self._decided if i["id"] == item_id), None)
            return self._public(item) if item else None

    def approvals(self) -> dict:
        self.expire()
        with self._lock:
            return {"waiting": [self._public(i) for i in self._waiting.values()],
                    "decided": [self._public(i) for i in self._decided]}

    def decide(self, item_id: str, approve: bool, by: str = "app") -> dict:
        """Approve (place now, every check again) or reject a waiting order. Works once."""
        self.expire()
        with self._lock:
            item = self._waiting.pop(str(item_id), None)
        if item is None:
            done = self.approval(item_id)
            if done:
                raise AutomationError(f"This order was already {done['status']}.")
            raise AutomationError("No such order is waiting (it lapsed, or the desk restarted).")
        if not approve:
            item["status"], item["result"] = "rejected", f"Rejected on {by}; nothing was sent."
        else:
            raw = item["order"]
            try:
                if item["auto_price"]:
                    raw, _ = self._price({**raw, "order_type": "MARKET", "price": None})
                entry = self.desk.auto_place(raw, item["mode"], item["source"])
                item["status"], item["result"], item["order_id"] = "placed", f"Approved on {by}.", entry.get("order_id")
            except (AutomationError, OrderRejected, KiteError, ValueError) as exc:
                item["status"], item["result"] = "refused", str(exc)[:300]
        with self._lock:
            self._decided.appendleft(item)
        return self._public(item)

    # -- for the screen ---------------------------------------------------------------------------------------------
    def view(self) -> dict:
        return {"config": dict(self.cfg), "keys": self.key_list(), "hooks": self.hook_list(), **self.approvals()}


def instrument_of(symbol: str, exchange: str = "") -> str:
    """'RELIANCE', 'NSE:RELIANCE' or 'NFO:NIFTY26DEC24500CE' as the desk's EXCHANGE:SYMBOL (NSE when none is given)."""
    exchange, name = split_symbol(symbol, exchange)
    return f"{exchange}:{name}"
