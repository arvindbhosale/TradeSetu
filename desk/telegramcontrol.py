"""Control the desk from Telegram: open positions and P&L, Close one or all, Stoploss to cost, your saved order
presets, P&L alerts and an end-of-day summary.

The same bot that sends the alerts reads its messages here (Telegram's ``getUpdates``; no webhook, so nothing on
the desk has to be reachable from the internet). The rules that keep it safe:

* Only the linked chat (Settings → Alerts and Telegram → Chat id) is answered, and only a private chat. Anyone else who writes
  to the bot is ignored, and you get an alert that someone tried.
* Every order needs two taps: the button, then "Yes" on a confirmation that says exactly what will be sent. The
  confirmation is a one-time code held in memory for 60 seconds: a second tap, a repeated delivery from Telegram
  or a restart can never send the order twice.
* An optional PIN: orders from Telegram wait until you send the PIN, which unlocks them for some minutes. The
  message with the PIN is deleted from the chat. Five wrong PINs lock the bot for 30 minutes. 🟢 Buy asks for the
  PIN first, before any step. When an order meets the lock anyway (the unlock ran out while you were picking), it
  is kept: send the PIN and the same order comes back with the price now, for a fresh Yes. A wrong PIN keeps it
  too. Nothing is ever sent without that Yes.
* A message the desk reads late (it was off, or offline) is not acted on: you are told to send it again.
* Closing a position an algo, a Pro Scalper trade or a chart order owns goes through that owner: the algo closes
  it and stops (so it cannot buy again at once), Pro Scalper exits its trade, and a chart order's stoploss and
  target are removed before the position is sold (so they cannot fire on a closed position).
* Every failure is answered: a Kite login that has expired, a refused order, an order still open at Kite.

Holdings (delivery shares bought on earlier days) are not positions and are never touched.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import math
import re
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from tradingagents.dataflows.symbols import kite_instrument

from . import market, weekly
from .broker import DERIVATIVES, OrderRejected, fees, multiplier
from .kite import KiteError
from .settings import home
from .telegrambuy import DRAFT_SECONDS, BuyBuilder

logger = logging.getLogger(__name__)

CONFIRM_SECONDS = 60          # a Yes button works this long, once
LIST_SECONDS = 300            # the buttons under a positions list or a preset list
STALE_SECONDS = 90            # a message older than this when read is not acted on
PIN_TRIES = 5
PIN_LOCK_SECONDS = 1800
RESUME_SECONDS = 180          # an order kept while you send the PIN waits this long
CHASE_TRIES = 3               # a live closing order still open is repriced this many times
CHASE_WAIT = 4.0              # seconds between looks at a live closing order
ALERT_EVERY = 60              # P&L alerts are checked this often (seconds)
SUMMARY_WINDOW_HOURS = 3      # a desk that starts late still sends the day's summary, up to this long after
MAX_PRESETS = 10
INDEX_NAMES = ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX")

# The keyboard under the chat box: one tap for the usual things.
KEYBOARD = {"keyboard": [[{"text": "📋 Positions"}, {"text": "📊 P&L"}],
                         [{"text": "🟢 Buy"}, {"text": "🛒 Presets"}, {"text": "🛑 Close all"}]],
            "resize_keyboard": True, "is_persistent": True}
WORDS = {"🟢 buy": "/buy", "buy": "/buy", "📋 positions": "/positions", "📊 p&l": "/pnl", "🛒 presets": "/presets", "🛑 close all": "/closeall",
         "positions": "/positions", "p&l": "/pnl", "pnl": "/pnl", "presets": "/presets", "close all": "/closeall"}
COMMANDS = [("buy", "Buy a CE/PE: /buy nifty 24500 ce 2 sl 20 tgt 60 cost 20"),
            ("positions", "Open positions with Close buttons"), ("pnl", "Running P&L"),
            ("presets", "Place one of your saved orders"), ("closeall", "Close every open position"),
            ("alerts", "P&L alerts: /alerts 5000 3000"), ("summary", "Today's summary now"),
            ("week", "Last week's review now"),
            ("status", "Broker login, account, kill switch"), ("lock", "Lock orders until the PIN is sent"),
            ("help", "What the bot can do")]

DEFAULTS = {"enabled": False, "mode": "paper", "pin_hash": "", "pin_salt": "", "unlock_minutes": 15,
            "alert_profit": 0.0, "alert_loss": 0.0, "summary": True, "summary_time": "15:45", "weekly": True,
            "presets": []}
WEEKLY_AT = (5, 10, 0)         # Saturday 10:00 IST; a desk that starts later still sends it until Sunday night


class ControlError(Exception):
    """Something the bot tells you instead of doing (no order was sent)."""


def _rs(value: float | None, sign: bool = False) -> str:
    if value is None:
        return "?"
    text = f"₹{abs(value):,.0f}" if abs(value) >= 1000 else f"₹{abs(value):,.2f}"
    if sign:
        return ("+" if value > 0 else "−" if value < 0 else "") + text
    return ("−" if value < 0 else "") + text


def _tick_round(price: float, tick: float, way: str = "") -> float:
    tick = tick or 0.05
    steps = price / tick
    steps = math.ceil(steps - 1e-9) if way == "up" else math.floor(steps + 1e-9) if way == "down" else round(steps)
    return round(steps * tick, 2)


def _hash_pin(pin: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), 200_000).hex()


def check_preset(raw: dict) -> dict:
    """A saved order, checked: an index option bought with its stoploss and target (Pro Scalper places it)."""
    if not isinstance(raw, dict):
        raise ValueError("A preset must be an object.")
    name = " ".join(str(raw.get("name") or "").split())[:40]
    underlying = str(raw.get("underlying") or "").strip().upper()
    kind = str(raw.get("kind") or "").strip().lower()
    if underlying not in INDEX_NAMES:
        raise ValueError(f"The index must be one of {', '.join(INDEX_NAMES)}.")
    if kind not in ("ce", "pe"):
        raise ValueError("Pick CE or PE.")

    def whole(key, low, high, label):
        value = raw.get(key, 0)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value or not low <= value <= high:
            raise ValueError(f"{label} must be a whole number from {low} to {high}.")
        return int(value)

    offset = whole("offset", -10, 10, "Strikes from ATM")
    lots = whole("lots", 1, 50, "Lots")
    expiry = str(raw.get("expiry") or "nearest")
    if expiry not in ("nearest", "next"):
        raise ValueError("Expiry must be nearest or next.")
    levels = {}
    for key, label in (("stop", "Stoploss"), ("target", "Target")):
        spec = raw.get(key)
        if spec in (None, "", {}):
            levels[key] = None
            continue
        if not isinstance(spec, dict) or spec.get("unit") not in ("premium", "points", "rupees"):
            raise ValueError(f"{label} must be premium points, index points or rupees.")
        value = spec.get("value")
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"{label} must be a number above zero.")
        levels[key] = {"unit": spec["unit"], "value": float(value)}
    if not levels["stop"]:
        raise ValueError("A preset needs a stoploss: an order from the phone must never go in without one.")
    side_word = "ATM" if offset == 0 else f"ATM{offset:+d}"
    return {"id": str(raw.get("id") or uuid.uuid4().hex[:8])[:12], "name": name or f"{underlying} {side_word} {kind.upper()}",
            "underlying": underlying, "kind": kind, "offset": offset, "expiry": expiry, "lots": lots, **levels}


class TelegramControl(BuyBuilder):
    def __init__(self, settings, desk, algos=None, fno_algos=None, scalper=None, chart_orders=None, link=None,
                 call=None, path: Path | None = None, now=market.now_ist, wall=time.time, sleep=time.sleep,
                 login_link=None, is_trading_day=None, background: bool = True):
        self.settings, self.desk, self.algos, self.fno_algos = settings, desk, algos, fno_algos
        self.scalper, self.chart_orders, self.link = scalper, chart_orders, link
        self._call, self._now, self._wall, self._sleep = call, now, wall, sleep
        self.login_link = login_link or (lambda: "")
        self._background = background             # False (tests): no reading thread; call poll() instead
        self.is_trading_day = is_trading_day or market.is_trading_day
        self.path = path or home() / "telegram-control.json"
        self._lock = threading.RLock()
        self._action = threading.Lock()          # one order action from Telegram at a time
        self._tokens: dict[str, dict] = {}
        self._resume: dict | None = None          # what to do once the right PIN arrives
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._menu_sent = False
        self._last_alert_check = 0.0
        self.status = {"running": False, "error": None, "last_message": None}
        self.cfg = dict(DEFAULTS)
        # Kept across restarts: where reading stopped, the PIN lock, and what was already sent today.
        self.runtime = {"offset": 0, "unlocked_until": 0.0, "fails": 0, "locked_until": 0.0,
                        "alerts_day": None, "alerts_sent": [], "summary_day": None, "weekly_sent": None}
        # Set by the server: mode -> the trade journal's trades (results.positions), for the weekly review.
        self.journal_trades = None
        with contextlib.suppress(OSError, ValueError, TypeError):
            stored = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(stored, dict):
                self.cfg.update({k: stored[k] for k in DEFAULTS if k in stored})
                self.runtime.update({k: v for k, v in (stored.get("runtime") or {}).items() if k in self.runtime})

    # -- settings ---------------------------------------------------------------------------------------------------
    def _save(self) -> None:
        with self._lock, contextlib.suppress(OSError):
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({**self.cfg, "runtime": self.runtime}), encoding="utf-8")
            tmp.replace(self.path)

    def view(self) -> dict:
        with self._lock:
            out = {k: v for k, v in self.cfg.items() if k not in ("pin_hash", "pin_salt")}
            out["has_pin"] = bool(self.cfg["pin_hash"])
            out["status"] = dict(self.status)
            out["chat_ok"] = bool(re.fullmatch(r"\d{3,20}", str(self.settings.get("telegram_chat_id") or "")))
            out["token_ok"] = bool(self._token())
            return out

    def update(self, raw: dict) -> dict:
        if not isinstance(raw, dict):
            raise ValueError("Send the settings as an object.")
        with self._lock:
            cfg = dict(self.cfg)
            if "enabled" in raw:
                cfg["enabled"] = bool(raw["enabled"])
            if "mode" in raw:
                if raw["mode"] not in ("paper", "live"):
                    raise ValueError("The account must be paper or live.")
                cfg["mode"] = raw["mode"]
            if "unlock_minutes" in raw:
                value = raw["unlock_minutes"]
                if isinstance(value, bool) or not isinstance(value, (int, float)) or int(value) != value \
                        or not 1 <= value <= 240:
                    raise ValueError("The PIN unlock time must be 1 to 240 minutes.")
                cfg["unlock_minutes"] = int(value)
            for key in ("alert_profit", "alert_loss"):
                if key in raw:
                    value = raw[key]
                    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1e8:
                        raise ValueError("A P&L alert level must be a rupee amount, 0 for off.")
                    cfg[key] = float(value)
            if "summary" in raw:
                cfg["summary"] = bool(raw["summary"])
            if "weekly" in raw:
                cfg["weekly"] = bool(raw["weekly"])
            if "summary_time" in raw:
                text = str(raw["summary_time"]).strip()
                if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", text) or not "15:30" <= text <= "23:30":
                    raise ValueError("The summary time must be between 15:30 and 23:30 (HH:MM).")
                cfg["summary_time"] = text
            if "presets" in raw:
                presets = raw["presets"]
                if not isinstance(presets, list) or len(presets) > MAX_PRESETS:
                    raise ValueError(f"Up to {MAX_PRESETS} presets.")
                cfg["presets"] = [check_preset(p) for p in presets]
            if "pin" in raw:
                pin = str(raw["pin"] or "").strip()
                if pin and not re.fullmatch(r"\d{4,8}", pin):
                    raise ValueError("The PIN must be 4 to 8 digits.")
                if pin:
                    salt = secrets.token_hex(16)
                    cfg["pin_salt"], cfg["pin_hash"] = salt, _hash_pin(pin, salt)
                else:
                    cfg["pin_salt"], cfg["pin_hash"] = "", ""
                self.runtime.update(unlocked_until=0.0, fails=0, locked_until=0.0)
            if cfg["alert_profit"] != self.cfg["alert_profit"] or cfg["alert_loss"] != self.cfg["alert_loss"] \
                    or cfg["mode"] != self.cfg["mode"]:
                self.runtime.update(alerts_sent=[])
            self.cfg = cfg
            self._save()
        if cfg["enabled"] and self._background:
            self.start()
        return self.view()

    def _token(self) -> str:
        return str(self.settings.all()["api_keys"].get("TELEGRAM_BOT_TOKEN", "") or "")

    def _chat(self) -> str:
        return str(self.settings.get("telegram_chat_id") or "").strip()

    # -- the Telegram API -------------------------------------------------------------------------------------------
    def api(self, method: str, params: dict | None = None, timeout: float = 15):
        token = self._token()
        if not token:
            raise ControlError("No bot token saved.")
        if self._call is not None:
            return self._call(method, params or {})
        import httpx

        try:
            response = httpx.post(f"https://api.telegram.org/bot{token}/{method}", json=params or {}, timeout=timeout)
            answer = response.json() if response.content else {}
        except Exception as exc:  # noqa: BLE001 - never let the token reach a log
            raise ControlError("Telegram is not answering: " + str(exc).replace(token, "<token>")[:160]) from None
        if not answer.get("ok"):
            raise ControlError(f"Telegram answered {response.status_code}: {str(answer.get('description') or '')[:200]}")
        return answer.get("result")

    def send(self, text: str, buttons: list | None = None, keyboard: dict | None = None) -> dict | None:
        params = {"chat_id": self._chat(), "text": text[:4000], "disable_web_page_preview": True}
        if buttons:
            params["reply_markup"] = {"inline_keyboard": buttons}
        elif keyboard:
            params["reply_markup"] = keyboard
        try:
            return self.api("sendMessage", params)
        except ControlError as exc:
            self.status["error"] = str(exc)
            logger.warning("telegram control: %s", exc)
            return None

    def _edit(self, message: dict, text: str, buttons: list | None = None) -> None:
        params = {"chat_id": (message.get("chat") or {}).get("id"), "message_id": message.get("message_id"),
                  "text": text[:4000], "disable_web_page_preview": True}
        if buttons:
            params["reply_markup"] = {"inline_keyboard": buttons}
        try:
            self.api("editMessageText", params)
        except ControlError:
            self.send(text, buttons)          # too old to edit, or unchanged: say it anew

    # -- orders from outside waiting for approval (desk/automation.py) ---------------------------------------------
    def ask_approval(self, text: str, item_id: str, seconds: float, decide) -> bool:
        """Send an order that waits for approval with Approve and Reject buttons. False when the bot is not on (the
        app's Automation page is then the only place to approve it)."""
        if not (self.cfg["enabled"] and self._token() and self._chat()):
            return False
        group = uuid.uuid4().hex
        buttons = [[self._button("✅ Approve", {"kind": "approve", "decide": decide, "group": group}, seconds),
                    self._button("✖ Reject", {"kind": "reject", "decide": decide, "group": group}, seconds)]]
        return self.send("🔔 " + text, buttons) is not None

    def _approval_tap(self, message: dict, action: dict) -> None:
        self._drop_group(action.get("group"))              # the other button no longer applies
        approve = action["kind"] == "approve"
        if approve:
            locked = self._locked_reason()
            if locked:
                self._edit(message, locked + " The order is still waiting: approve it in the app, or send the PIN "
                                    "and use the app.")
                return
        self._edit(message, "⏳ Working on it…" if approve else "Rejecting…")

        def run():
            try:
                item = action["decide"](approve)
                outcome = {"placed": "✅ Approved and sent.", "rejected": "✖ Rejected. Nothing was sent.",
                           "refused": "Refused by the desk: "}.get(item["status"], item["status"])
                self._edit(message, f"{item['phrase']} ({item['mode']}): {outcome}"
                                    f"{item.get('result', '') if item['status'] == 'refused' else ''}")
            except Exception as exc:  # noqa: BLE001 - always answer the tap
                self._edit(message, f"Nothing was sent: {self._why(exc)}")

        thread = threading.Thread(target=run, name="desk-telegram-approval", daemon=True)
        thread.start()
        if not self._background:
            thread.join()

    # -- one-time buttons -------------------------------------------------------------------------------------------
    def _button(self, label: str, action: dict, seconds: float = LIST_SECONDS) -> dict:
        code = secrets.token_urlsafe(9)
        with self._lock:
            now = self._wall()
            self._tokens = {k: v for k, v in self._tokens.items() if v["expires"] > now}
            self._tokens[code] = {**action, "expires": now + seconds}
        return {"text": label, "callback_data": "t:" + code}

    def _take(self, code: str) -> dict | None:
        with self._lock:
            action = self._tokens.pop(code, None)
        if not action or action["expires"] < self._wall():
            return None
        if action.get("kind") != "yes":
            # A list button can be tapped again (it only asks); keep it until it expires.
            with self._lock:
                self._tokens[code] = action
        return action

    # -- reading the chat -------------------------------------------------------------------------------------------
    def start(self) -> None:
        if not self._background or (self._thread and self._thread.is_alive()):
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="desk-telegram-control", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def polling(self) -> bool:
        return bool(self.status["running"])

    def _loop(self) -> None:
        while not self._stop.is_set():
            if not (self.cfg["enabled"] and self._token() and self._chat()):
                self.status["running"] = False
                self._stop.wait(5)
                continue
            try:
                self.poll(timeout=25)
                self.status["error"] = None
            except ControlError as exc:
                self.status["running"] = False
                text = str(exc)
                if " 409" in text and "webhook" in text.lower():
                    text = "This bot sends its messages to a webhook, so the desk cannot read them. Remove the webhook."
                elif " 409" in text:
                    text = ("Another copy of the desk (the desktop app or the server) is also reading this bot. "
                            "Turn Telegram control on in only one of them.")
                elif " 401" in text:
                    text = "Telegram does not accept the bot token. Copy it again from @BotFather and Save."
                self.status["error"] = text
                self._stop.wait(30)
            except Exception:  # noqa: BLE001 - the loop must keep running
                logger.exception("telegram control failed")
                self._stop.wait(10)
        self.status["running"] = False

    def poll(self, timeout: int = 0) -> int:
        """Read new messages once (``timeout`` seconds of long polling) and answer them. Returns how many."""
        if not self._menu_sent:
            with contextlib.suppress(ControlError):
                self.api("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in COMMANDS]})
            self._menu_sent = True
        updates = self.api("getUpdates", {"offset": self.runtime["offset"] or None, "timeout": timeout,
                                          "allowed_updates": ["message", "callback_query"]}, timeout=timeout + 15) or []
        if self._stop.is_set():
            return 0                             # switched off while waiting: nothing is read or acted on
        self.status["running"] = True
        for update in updates:
            # Mark it read before acting on it: a crash part-way never makes Telegram hand it over again.
            with self._lock:
                self.runtime["offset"] = int(update["update_id"]) + 1
                self._save()
            try:
                self.handle(update)
            except Exception:  # noqa: BLE001 - one bad message must not stop the bot
                logger.exception("telegram update failed")
                self.send("Something went wrong with that request; nothing was sent. Try again.")
        return len(updates)

    def _allowed(self, chat: dict, sender: dict) -> bool:
        mine = self._chat()
        return bool(mine) and chat.get("type") == "private" and str(chat.get("id")) == mine \
            and str(sender.get("id")) == mine

    def _stranger(self, chat: dict, sender: dict) -> None:
        who = sender.get("username") or " ".join(x for x in (sender.get("first_name"), sender.get("last_name")) if x)
        day = self._now().strftime("%Y-%m-%d")
        self.desk.notifier.notify("Someone else wrote to your Telegram bot",
                                  f"Chat {chat.get('id')}{f' ({who})' if who else ''} was ignored. Only your linked "
                                  f"chat can use the bot.", "warn", key=f"tg-stranger:{chat.get('id')}:{day}")

    def handle(self, update: dict) -> None:
        if "callback_query" in update:
            self._on_button(update["callback_query"])
            return
        message = update.get("message") or {}
        chat, sender = message.get("chat") or {}, message.get("from") or {}
        text = str(message.get("text") or "").strip()
        if text.startswith("/start desk") and self.link is not None and self.link.offer(message):
            return                                   # Settings → Alerts and Telegram → Link my Telegram
        if not self._allowed(chat, sender):
            if chat.get("id") is not None:
                self._stranger(chat, sender)
            return
        self.status["last_message"] = self._now().strftime("%Y-%m-%d %H:%M:%S")
        stale = self._wall() - float(message.get("date") or 0) > STALE_SECONDS
        if self._waiting and not text.startswith("/") and text.lower() not in WORDS and not stale:
            self._typed(text)                        # the strike, lots or level the bot asked for
            return
        self._waiting = None
        if re.fullmatch(r"\d{4,8}", text):
            with contextlib.suppress(ControlError):
                self.api("deleteMessage", {"chat_id": chat["id"], "message_id": message.get("message_id")})
            self._pin(text)
            return
        if stale:
            sent = datetime.fromtimestamp(float(message.get("date") or 0), market.IST).strftime("%H:%M")
            self.send(f"Your message “{text[:40]}” from {sent} reached the desk late (it was not running or "
                      f"offline), so nothing was done. Send it again if you still want it.")
            return
        command, _, rest = WORDS.get(text.lower(), text).partition(" ")
        command = command.split("@", 1)[0].lower()
        self._resume = None                       # a new command replaces an order waiting for the PIN
        if command == "/buy" and self.scalper is not None and self._locked_reason():
            self.send(self._hold({"kind": "start_buy", "rest": rest}, "the buy starts right after"))
            return
        handlers = {"/start": self.cmd_help, "/help": self.cmd_help, "/menu": self.cmd_help,
                    "/positions": self.cmd_positions, "/close": self.cmd_positions, "/pnl": self.cmd_pnl,
                    "/closeall": self.cmd_close_all, "/presets": self.cmd_presets,
                    "/status": self.cmd_status, "/lock": self.cmd_lock, "/summary": self.cmd_summary,
                    "/week": self.cmd_week}
        if command == "/alerts":
            self.cmd_alerts(rest)
        elif command == "/buy":
            self.cmd_buy(rest)
        elif command in handlers:
            handlers[command]()
        else:
            self.send("I did not understand that. Use the buttons below, or /help.", keyboard=KEYBOARD)

    # -- the PIN ----------------------------------------------------------------------------------------------------
    def _locked_reason(self) -> str | None:
        """Why an order cannot be sent now because of the PIN; None when it can."""
        if not self.cfg["pin_hash"]:
            return None
        now = self._wall()
        if self.runtime["locked_until"] > now:
            return f"Too many wrong PINs: orders from Telegram are locked for {int((self.runtime['locked_until'] - now) // 60) + 1} min."
        if self.runtime["unlocked_until"] > now:
            return None
        return f"Orders are locked. Send your PIN (digits only) to unlock for {self.cfg['unlock_minutes']} min, then tap again."

    def _hold(self, action: dict, after: str) -> str:
        """Keep an order while the PIN is asked for; the text to send. Under the 30-minute lock nothing is kept."""
        if self.runtime["locked_until"] > self._wall():
            self._resume = None
            return self._locked_reason() or ""
        self._waiting = None
        self._resume = {**action, "mode": self.mode, "until": self._wall() + RESUME_SECONDS}
        return (f"🔒 Send your PIN first (digits only): {after}. Orders then stay unlocked for "
                f"{self.cfg['unlock_minutes']} min.")

    def _resume_order(self) -> None:
        """After the right PIN: carry on with the order that was kept (it is asked again, with the price now)."""
        action, self._resume = self._resume, None
        if not action or action["until"] < self._wall():
            return
        if action["mode"] != self.mode:
            self.send("The account the bot controls was changed meanwhile. Nothing was sent; start again.")
            return
        kind = action["kind"]
        if kind == "start_buy":
            self.cmd_buy(action["rest"])
        elif kind == "draft":
            self._draft = {**action["draft"], "id": uuid.uuid4().hex[:8], "until": self._wall() + DRAFT_SECONDS}
            self._next()                                  # straight to the confirmation, priced now
        else:
            self._ask({}, action)

    def _pin(self, text: str) -> None:
        if not self.cfg["pin_hash"]:
            self.send("No PIN is set (Settings → Alerts and Telegram), so there is nothing to unlock.")
            return
        now = self._wall()
        with self._lock:
            if self.runtime["locked_until"] > now:
                self.send(self._locked_reason() or "")
                return
            if secrets.compare_digest(_hash_pin(text, self.cfg["pin_salt"]), self.cfg["pin_hash"]):
                self.runtime.update(unlocked_until=now + self.cfg["unlock_minutes"] * 60, fails=0)
                self._save()
                ok = True
            else:
                self.runtime["fails"] += 1
                fails = self.runtime["fails"]
                if fails >= PIN_TRIES:
                    self.runtime.update(locked_until=now + PIN_LOCK_SECONDS, fails=0, unlocked_until=0.0)
                self._save()
                ok = False
        if ok:
            self.send(f"🔓 Unlocked for {self.cfg['unlock_minutes']} min. (Your PIN message was deleted.)", keyboard=KEYBOARD)
            self._resume_order()
        elif fails >= PIN_TRIES:
            self._resume = None
            self.send("🔒 Wrong PIN 5 times: orders from Telegram are locked for 30 min.")
            self.desk.notifier.notify("Telegram control locked", "Five wrong PINs were sent to your bot. Orders from "
                                      "Telegram are locked for 30 minutes.", "bad")
        else:
            kept = " Your order is kept; send the PIN again." if self._resume and self._resume["until"] >= now else ""
            self.send(f"Wrong PIN ({PIN_TRIES - fails} tries left).{kept}")

    def cmd_lock(self) -> None:
        with self._lock:
            self.runtime["unlocked_until"] = 0.0
            self._save()
        self._resume = None
        self.send("🔒 Locked. Send your PIN to unlock." if self.cfg["pin_hash"] else
                  "No PIN is set. Set one in Settings → Alerts and Telegram to lock orders.")

    # -- what the account holds -------------------------------------------------------------------------------------
    @property
    def mode(self) -> str:
        return self.cfg["mode"]

    def _kite_failure(self, exc: Exception) -> ControlError:
        if getattr(exc, "needs_login", False):
            link = self.login_link()
            return ControlError("⚠️ Your broker login has expired, so the desk cannot see or close live positions. "
                                + (f"Log in: {link}" if link else "Log in to your broker on the desk."))
        return ControlError(f"⚠️ Your broker did not answer: {exc}")

    def positions(self, mode: str | None = None) -> list[dict]:
        """Open positions of the controlled account: one row per instrument and product."""
        mode = mode or self.mode
        rows = []
        if mode == "paper":
            for instrument, held in self.desk.paper.snapshot()["positions"].items():
                quantity = int(held["quantity"])
                if not quantity:
                    continue
                exchange, symbol = instrument.split(":", 1)
                last = self.desk.last_price(instrument)[0]
                average = float(held["average_price"])
                product = "NRML" if exchange in DERIVATIVES else "MIS" if quantity < 0 else "CNC"
                pnl = (last - average) * quantity * multiplier(exchange, symbol) if last else None
                rows.append({"instrument": instrument, "exchange": exchange, "tradingsymbol": symbol, "product": product,
                             "quantity": quantity, "average": average, "last": last, "pnl": pnl, "day": pnl})
            return rows
        kite = self.desk.kite
        if not kite.connected:
            link = self.login_link()
            raise ControlError("⚠️ The desk is not connected to your broker, so it cannot see or close live positions. "
                               + (f"Log in: {link}" if link else "Connect your broker on the desk."))
        try:
            raw = kite.positions()
        except KiteError as exc:
            raise self._kite_failure(exc) from exc
        for p in raw:
            quantity = int(p.get("quantity") or 0)
            number = lambda key, p=p: float(p[key]) if isinstance(p.get(key), (int, float)) else None  # noqa: E731
            rows.append({"instrument": f"{p.get('exchange')}:{p.get('tradingsymbol')}", "exchange": str(p.get("exchange")),
                         "tradingsymbol": str(p.get("tradingsymbol")), "product": str(p.get("product") or ""),
                         "quantity": quantity, "average": number("average_price"), "last": number("last_price"),
                         "pnl": number("pnl"), "day": number("m2m") if number("m2m") is not None else number("pnl")})
        return rows

    def owners(self, instrument: str, mode: str) -> list[dict]:
        """Who in the desk holds ``instrument``: algos, Pro Scalper trades and chart orders (signed quantity)."""
        out = []
        if self.algos is not None:
            for a in self.algos.list():
                if a["mode"] != mode or not (a["position"] or a["pending"]):
                    continue
                with contextlib.suppress(Exception):
                    if "{}:{}".format(*kite_instrument(a["symbol"])) == instrument:
                        out.append({"kind": "algo", "id": a["id"], "name": a["name"], "quantity": int(a["position"] or 0)})
        if self.fno_algos is not None:
            for a in self.fno_algos.list():
                if a["mode"] != mode or not a.get("book"):
                    continue
                held = sum(g["open_qty"] * (1 if g["action"] > 0 else -1) for g in a["book"]["legs"]
                           if g["instrument"] == instrument and g["open_qty"])
                if held:
                    out.append({"kind": "fno", "id": a["id"], "name": a["name"], "quantity": held})
        if self.scalper is not None:
            for p in self.scalper.view(mode)["positions"]:
                if p["key"] == instrument and p["state"] in ("open", "exiting"):
                    out.append({"kind": "scalp", "id": p["id"], "name": "Pro Scalper", "state": p["state"],
                                "quantity": p["quantity"] * (1 if p["side"] == "long" else -1)})
        if self.chart_orders is not None:
            exchange, symbol = instrument.split(":", 1)
            for item in self.chart_orders.view(exchange, symbol)["items"]:
                if item["mode"] == mode and item["state"] in ("protected", "unprotected", "waiting", "armed"):
                    out.append({"kind": "chart", "id": item["id"], "name": "chart order", "state": item["state"],
                                "quantity": 0})   # the position is the account's own: closed by the order below
        return out

    # -- /positions and /pnl ----------------------------------------------------------------------------------------
    def _head(self) -> str:
        return "🔴 LIVE" if self.mode == "live" else "📝 PAPER"

    def cmd_positions(self) -> None:
        try:
            rows = [r for r in self.positions() if r["quantity"]]
        except ControlError as exc:
            self.send(str(exc))
            return
        waits = self._waiting_buys()
        if not rows and not waits:
            self.send(f"{self._head()}: no open positions.", keyboard=KEYBOARD)
            return
        lines, buttons = [f"{self._head()} open positions" if rows else f"{self._head()}: no open positions."], []
        for t in waits:
            lines.append(f"⏳ Waiting: buy {t['lots']} lot{'s' if t['lots'] > 1 else ''} {t['key'].split(':', 1)[1]} when "
                         f"the premium is {t['direction']} {_rs(t['level'])}")
            buttons.append([self._button(f"Cancel waiting {t['key'].split(':', 1)[1]}",
                                         {"kind": "untrigger", "id": t["id"], "mode": self.mode})])
        for r in rows:
            lines.append(f"• {r['tradingsymbol']} {r['product']} qty {r['quantity']:+d} avg {_rs(r['average'])} "
                         f"ltp {_rs(r['last'])} P&L {_rs(r['pnl'], True)}")
            label = f"Close {r['tradingsymbol']}" + (f" {r['product']}" if sum(x["instrument"] == r["instrument"] for x in rows) > 1 else "")
            row = [self._button(label, {"kind": "close", "instrument": r["instrument"], "product": r["product"],
                                        "mode": self.mode})]
            if self._has_stop(r["instrument"]):
                row.append(self._button("Stoploss to cost", {"kind": "tocost", "instrument": r["instrument"],
                                                             "mode": self.mode}))
            buttons.append(row)
            for trade in self._scalp_trades(r["instrument"]):
                level = lambda name, t=trade: _rs(t.get(f"{name}_level")) if (t.get(name) or {}).get("unit") == "premium" \
                    else (f"{t[name]['value']:g} {t[name]['unit']}" if t.get(name) else "none")  # noqa: E731
                cost = (" · to cost done" if trade.get("to_cost_done") else f" · to cost at +{trade['to_cost']:g}") \
                    if trade.get("to_cost") else ""
                lines.append(f"   Pro Scalper: stoploss {level('stop')} · target {level('target')}{cost}")
                buttons.append([self._button("Change stoploss", {"kind": "edit", "field": "stop", "id": trade["id"],
                                                                 "mode": self.mode}),
                                self._button("Change target", {"kind": "edit", "field": "target", "id": trade["id"],
                                                               "mode": self.mode})])
        if not rows:
            self.send("\n".join(lines), buttons)
            return
        total = sum(r["pnl"] or 0 for r in rows)
        lines.append(f"Open P&L {_rs(total, True)}")
        buttons.append([self._button("🛑 Close all", {"kind": "closeall", "mode": self.mode}),
                        self._button("🔄 Refresh", {"kind": "positions"})])
        self.send("\n".join(lines), buttons)

    def _waiting_buys(self) -> list[dict]:
        """Premium-price buys waiting in Pro Scalper (made from Telegram or the app)."""
        if self.scalper is None:
            return []
        with contextlib.suppress(Exception):
            return [t for t in self.scalper.view(self.mode)["triggers"] if t["state"] == "waiting" and t.get("key")
                    and t.get("watch_key") == t.get("key")]
        return []

    def _scalp_trades(self, instrument: str) -> list[dict]:
        if self.scalper is None:
            return []
        with contextlib.suppress(Exception):
            return [p for p in self.scalper.view(self.mode)["positions"] if p["key"] == instrument and p["state"] == "open"]
        return []

    def pnl_text(self, mode: str | None = None) -> str:
        mode = mode or self.mode
        rows = self.positions(mode)
        open_rows = [r for r in rows if r["quantity"]]
        lines = [f"{'🔴 LIVE' if mode == 'live' else '📝 PAPER'} P&L at {self._now():%H:%M:%S} IST"]
        for r in open_rows:
            lines.append(f"• {r['tradingsymbol']} {r['quantity']:+d}: {_rs(r['pnl'], True)} (ltp {_rs(r['last'])})")
        unpriced = [r["tradingsymbol"] for r in open_rows if r["pnl"] is None]
        lines.append(f"Open P&L: {_rs(sum(r['pnl'] or 0 for r in open_rows), True)}")
        if mode == "live":
            lines.append(f"Today (broker M2M, closed positions too): {_rs(sum(r['day'] or 0 for r in rows), True)}")
        else:
            report = self.desk.pnl("paper")
            lines.append(f"Today (booked + open, after charges booked): {_rs(report['today_total'], True)}")
        if unpriced:
            lines.append("No price for " + ", ".join(unpriced) + ": left out of the total.")
        return "\n".join(lines)

    def cmd_pnl(self) -> None:
        try:
            text = self.pnl_text()
        except ControlError as exc:
            self.send(str(exc))
            return
        self.send(text, [[self._button("🔄 Refresh", {"kind": "pnl"}),
                          self._button("📋 Positions", {"kind": "positions"})]])

    def cmd_close_all(self) -> None:
        locked = self._locked_reason()
        if locked:
            self.send(locked)
            return
        self._ask({}, {"kind": "closeall", "mode": self.mode})

    def cmd_status(self) -> None:
        cfg = self.settings.all()
        kite = self.desk.kite
        rest = getattr(kite, "active", None)
        if getattr(kite, "is_direct", False):
            login = "logged in" if kite.direct.signed_in else "NOT logged in"
        elif getattr(rest, "login_kind", None) and getattr(rest, "label", None):
            login = (f"{rest.label}, signed in" if rest.connected and rest.token else
                     f"{rest.label}, NOT signed in" if rest.connected else f"{rest.label}, NOT connected")
        else:
            login = "connected" if kite.connected else "NOT connected"
        lines = [f"Account controlled: {self._head()}", f"Broker: {login}",
                 f"Live trading: {'on' if cfg['live_enabled'] else 'off'}",
                 f"Kill switch: {'ON (no new entries)' if cfg['kill_switch'] else 'off'}",
                 f"PIN: {'set, ' + ('unlocked' if not self._locked_reason() else 'locked') if self.cfg['pin_hash'] else 'not set'}",
                 f"P&L alerts: profit {_rs(self.cfg['alert_profit']) if self.cfg['alert_profit'] else 'off'}, "
                 f"loss {_rs(self.cfg['alert_loss']) if self.cfg['alert_loss'] else 'off'}"]
        self.send("\n".join(lines), keyboard=KEYBOARD)

    def cmd_help(self) -> None:
        self.send(f"{self._head()} account. What I can do:\n"
                  "📋 Positions: each open position with a Close button (and Stoploss to cost where it has a stoploss)\n"
                  "📊 P&L: running P&L now\n"
                  "🟢 Buy: any NIFTY / SENSEX / BANKNIFTY CE or PE, step by step, or in one line: "
                  "/buy nifty 24500 ce 2 sl 20 tgt 60 cost 20. Add above 180 to buy only when the premium reaches 180\n"
                  "🛒 Presets: place one of the orders you saved in the app (always with its stoploss)\n"
                  "🛑 Close all: close every open position and turn the kill switch on\n"
                  "/alerts 5000 3000: tell me when today's P&L reaches +₹5,000 or −₹3,000 (0 for off)\n"
                  "/summary: today's summary now. /week: last week's review. /status: broker login and switches. /lock: lock orders.\n"
                  "Every order asks “Sure?” first. Holdings from earlier days are never touched.",
                  keyboard=KEYBOARD)

    def cmd_alerts(self, rest: str) -> None:
        parts = [p.replace(",", "").replace("₹", "") for p in rest.split()]
        if not parts:
            self.send(f"P&L alerts on today's {self.mode} P&L: profit "
                      f"{_rs(self.cfg['alert_profit']) if self.cfg['alert_profit'] else 'off'}, loss "
                      f"{_rs(self.cfg['alert_loss']) if self.cfg['alert_loss'] else 'off'}.\n"
                      "Set: /alerts <profit> <loss>, for example /alerts 5000 3000. 0 switches one off.")
            return
        try:
            values = [abs(float(p)) for p in parts[:2]]
        except ValueError:
            self.send("Send amounts in rupees, for example /alerts 5000 3000.")
            return
        change = {"alert_profit": values[0]}
        if len(values) > 1:
            change["alert_loss"] = values[1]
        try:
            self.update(change)
        except ValueError as exc:
            self.send(str(exc))
            return
        self.send(f"P&L alerts set: profit {_rs(self.cfg['alert_profit']) if self.cfg['alert_profit'] else 'off'}, "
                  f"loss {_rs(self.cfg['alert_loss']) if self.cfg['alert_loss'] else 'off'}. Each is sent once a day.")

    # -- buttons ----------------------------------------------------------------------------------------------------
    def _on_button(self, query: dict) -> None:
        message, sender = query.get("message") or {}, query.get("from") or {}
        chat = message.get("chat") or {}
        with contextlib.suppress(ControlError):
            self.api("answerCallbackQuery", {"callback_query_id": query.get("id")})
        if not self._allowed(chat, sender):
            if chat.get("id") is not None:
                self._stranger(chat, sender)
            return
        data = str(query.get("data") or "")
        action = self._take(data[2:]) if data.startswith("t:") else None
        if action is None:
            self._edit(message, "This button has expired or was already used. Nothing was sent. "
                                "Send the command again for fresh buttons.")
            return
        if action.get("mode") and action["mode"] != self.mode:
            self._edit(message, "The account the bot controls was changed since these buttons were made. "
                                "Nothing was sent.")
            return
        kind = action["kind"]
        if kind in ("approve", "reject"):
            self._approval_tap(message, action)
            return
        if kind == "positions":
            self.cmd_positions()
        elif kind == "pnl":
            self.cmd_pnl()
        elif kind == "b":
            self._builder_tap(action)
        elif kind == "edit":
            self._ask_edit(action)
        elif kind == "untrigger":                          # cancelling a waiting buy sends nothing: no PIN
            try:
                self.scalper.cancel_trigger(action["id"])
                self._edit(message, "Cancelled the waiting buy. Nothing was bought.")
            except Exception as exc:  # noqa: BLE001 - say why
                self._edit(message, f"Not cancelled: {self._why(exc)}")
        elif kind == "cancel":
            self._drop_group(action.get("group"))          # its Yes no longer works
            self._edit(message, "Cancelled. Nothing was sent.")
        elif kind in ("close", "closeall", "tocost", "preset"):
            if self._locked_reason():
                self.send(self._hold(action, "then you see the order to confirm"))
                return
            self._ask(message, action)
        elif kind == "yes":
            if self._locked_reason():
                self._drop_group(action.get("group"))
                self._edit(message, "Nothing was sent. " + self._hold(
                    self._again(action["do"]), "then this order comes back with the price now, for a fresh Yes"))
                return
            self._drop_group(action.get("group"))          # and Cancel no longer applies
            if not self._action.acquire(blocking=False):
                self._edit(message, "Another order from Telegram is still being worked. Nothing was sent; wait a "
                                    "moment and start again.")
                return
            self._edit(message, "⏳ Working on it…")
            thread = threading.Thread(target=self._run, args=(message, action["do"]), name="desk-telegram-order",
                                      daemon=True)
            thread.start()
            if not self._background:            # tests: finish before returning
                thread.join()

    @staticmethod
    def _again(do: dict) -> dict:
        """The action that asks for this order again (its confirmation is rebuilt with the price now)."""
        if do.get("draft"):
            return {"kind": "draft", "draft": do["draft"]}
        if do["kind"] == "preset":
            return {"kind": "preset", "preset": do.get("preset")}
        return {"kind": do["kind"], "instrument": do.get("instrument")}

    def _confirm_buttons(self, do: dict, yes: str) -> list:
        group = uuid.uuid4().hex
        return [[self._button(yes, {"kind": "yes", "do": do, "group": group}, CONFIRM_SECONDS),
                 self._button("Cancel", {"kind": "cancel", "group": group}, CONFIRM_SECONDS)]]

    def _drop_group(self, group: str | None) -> None:
        if group:
            with self._lock:
                self._tokens = {k: v for k, v in self._tokens.items() if v.get("group") != group}

    def _ask(self, message: dict, action: dict) -> None:
        """The confirmation: exactly what will happen, a one-time Yes, and Cancel."""
        try:
            text, yes, do = self._plan(action)
        except (ControlError, OrderRejected, KiteError, ValueError) as exc:
            self.send(f"Nothing was sent: {self._why(exc)}")
            return
        self.send(text + f"\n\nTap {yes} within {CONFIRM_SECONDS} s.", self._confirm_buttons(do, yes))

    @staticmethod
    def _why(exc: Exception) -> str:
        if isinstance(exc, OrderRejected):
            return "; ".join(str(e) for e in (exc.args[0] if exc.args and isinstance(exc.args[0], list) else exc.args))
        return str(exc)

    def _plan(self, action: dict) -> tuple[str, str, dict]:
        kind, head = action["kind"], self._head()
        if kind == "close":
            rows = [r for r in self.positions() if r["instrument"] == action["instrument"] and r["quantity"]]
            if not rows:
                raise ControlError(f"{action['instrument'].split(':', 1)[1]} is not open any more.")
            lines = [f"{head}: close {action['instrument'].split(':', 1)[1]}?"]
            lines += [f"• {'SELL' if r['quantity'] > 0 else 'BUY'} {abs(r['quantity'])} ({r['product']}) at about "
                      f"{_rs(r['last'])}, P&L now {_rs(r['pnl'], True)}" for r in rows]
            for o in self.owners(action["instrument"], self.mode):
                lines.append(self._owner_note(o))
            return "\n".join(lines), "Yes, close", {"kind": "close", "instrument": action["instrument"]}
        if kind == "closeall":
            rows = [r for r in self.positions() if r["quantity"]]
            if not rows:
                raise ControlError("There are no open positions.")
            total = sum(r["pnl"] or 0 for r in rows)
            text = (f"{head}: close ALL {len(rows)} open positions (P&L now {_rs(total, True)})?\n"
                    + "\n".join(f"• {r['tradingsymbol']} {r['quantity']:+d}" for r in rows)
                    + "\nThe kill switch also turns ON (both accounts), so no algo opens anything new. Algos holding "
                      "these close them and stop. Turn the kill switch off in Settings when you want to trade again.")
            return text, "Yes, close all", {"kind": "closeall"}
        if kind == "tocost":
            moves = self._cost_moves(action["instrument"])
            text = f"{head}: move the stoploss near cost for {action['instrument'].split(':', 1)[1]}?\n" + \
                "\n".join(f"• {m['what']}: stoploss {_rs(m['from'])} → {_rs(m['to'])} (cost {_rs(m['avg'])} plus "
                          f"charges)" for m in moves)
            return text, "Yes, move", {"kind": "tocost", "instrument": action["instrument"], "moves": moves}
        if kind == "preset":
            return self._preset_plan(action["preset"])
        raise ControlError("Unknown action.")

    @staticmethod
    def _owner_note(o: dict) -> str:
        if o["kind"] == "algo":
            return f"• Algo “{o['name']}” holds {o['quantity']:+d}: it closes its part and STOPS."
        if o["kind"] == "fno":
            return (f"• F&O algo “{o['name']}” holds {o['quantity']:+d}: it closes ALL its legs (not only this one) "
                    f"and STOPS.")
        if o["kind"] == "scalp":
            return f"• Pro Scalper trade holds {o['quantity']:+d}: it exits through Pro Scalper."
        return "• A chart order's stoploss and target on it are removed first."

    def _run(self, message: dict, do: dict) -> None:
        try:
            if do["kind"] == "close":
                text = self.close(do["instrument"])
            elif do["kind"] == "closeall":
                text = self.close_all()
            elif do["kind"] == "tocost":
                text = self.to_cost(do["moves"])
            else:
                text = self.place_preset(do)
        except (ControlError, OrderRejected, KiteError, ValueError) as exc:
            text = f"❌ Not done: {self._why(exc)}"
        except Exception as exc:  # noqa: BLE001 - always answer
            logger.exception("telegram action failed")
            text = f"❌ Something went wrong: {type(exc).__name__}: {exc}. Check the desk and your broker."
        finally:
            self._action.release()
        self._edit(message, text)

    # -- closing ----------------------------------------------------------------------------------------------------
    def close(self, instrument: str) -> str:
        mode = self.mode
        rows = [r for r in self.positions(mode) if r["instrument"] == instrument and r["quantity"]]
        if not rows:
            return f"{instrument.split(':', 1)[1]} is not open any more. Nothing was sent."
        return "\n".join(self._close_rows(rows, mode, self.owners(instrument, mode), "closed from Telegram"))

    def _close_rows(self, rows: list[dict], mode: str, owners: list[dict], reason: str) -> list[str]:
        out = []
        claimed = 0
        for o in owners:
            try:
                if o["kind"] == "algo":
                    self.algos.request_exit(o["id"], f"Closed from Telegram ({reason})")
                elif o["kind"] == "fno":
                    self.fno_algos.request_exit(o["id"], f"Closed from Telegram ({reason})")
                elif o["kind"] == "scalp":
                    if o["state"] == "open":
                        self.scalper.exit(o["id"], reason)
                else:
                    self.chart_orders.remove(o["id"])
                claimed += o["quantity"]
                out.append(f"✅ {self._owner_done(o)}")
            except Exception as exc:  # noqa: BLE001 - report it and carry on with the rest
                out.append(f"❌ {o['name']}: {self._why(exc)}")
                if o["kind"] == "chart":
                    # Its stoploss/target are still at Kite: selling under it could leave a GTT on nothing.
                    return out + ["Not closed by order, because the chart order's stoploss and target could not be "
                                  "removed. Remove it in the app and close again."]
        for r in rows:
            left = r["quantity"]
            if claimed and (claimed > 0) == (left > 0):
                take = min(abs(claimed), abs(left)) * (1 if left > 0 else -1)
                left -= take
                claimed -= take
            if not left:
                continue
            out.append(self._close_order(r, left, mode))
        return out or ["Nothing to close."]

    @staticmethod
    def _owner_done(o: dict) -> str:
        if o["kind"] in ("algo", "fno"):
            return f"Algo “{o['name']}” is closing its {abs(o['quantity'])} and will stop."
        if o["kind"] == "scalp":
            return "Pro Scalper is exiting its trade." if o["state"] == "open" else "Pro Scalper was already exiting it."
        return "Chart order's stoploss and target removed."

    def _contract(self, exchange: str, symbol: str) -> dict:
        found = None
        if exchange in DERIVATIVES and self.desk.contract_lookup:
            with contextlib.suppress(Exception):
                found = self.desk.contract_lookup(exchange, symbol)
        if not found and self.scalper is not None:
            found = self.scalper.contract(exchange, symbol)
        return found or {}

    def _quote(self, instrument: str) -> dict:
        if self.scalper is not None:
            with contextlib.suppress(Exception):
                quote = self.scalper.quote(instrument)
                if quote and quote.get("ltp"):
                    return quote
        price = self.desk.last_price(instrument)[0]
        return {"ltp": price, "bid": None, "ask": None} if price else {}

    def _price(self, instrument: str, side: str, mode: str, tick: float, attempt: int = 0) -> float:
        quote = self._quote(instrument)
        best = (quote.get("bid") if side == "SELL" else quote.get("ask")) or quote.get("ltp")
        if not best:
            raise ControlError(f"No price for {instrument.split(':', 1)[1]} right now.")
        if mode == "paper":
            return _tick_round(best, tick)
        # A closing limit that crosses the spread: 1% (at least 3 ticks) past the best price, more on each retry.
        gap = max(3 * tick, best * 0.01) * (1 + attempt)
        return _tick_round(max(best - gap, tick), tick, "down") if side == "SELL" else _tick_round(best + gap, tick, "up")

    def _close_order(self, row: dict, quantity: int, mode: str) -> str:
        exchange, symbol = row["exchange"], row["tradingsymbol"]
        side = "SELL" if quantity > 0 else "BUY"
        contract = self._contract(exchange, symbol)
        tick = float(contract.get("tick_size") or 0.05)
        derivative = exchange in DERIVATIVES
        product = row["product"] if row["product"] in (("NRML", "MIS") if derivative else ("CNC", "MIS")) else \
            ("NRML" if derivative else "MIS" if quantity < 0 else "CNC")
        size = abs(quantity)
        freeze = int(contract.get("freeze_quantity") or 0)
        if not freeze and self.scalper is not None and contract:
            with contextlib.suppress(Exception):
                freeze = int(self.scalper.freeze_of(contract) or 0)
        lot = int(contract.get("lot_size") or 1)
        if freeze and size > freeze:
            step = max(lot, (freeze // lot) * lot)
            parts = [step] * (size // step) + ([size % step] if size % step else [])
        else:
            parts = [size]
        try:
            price = self._price(row["instrument"], side, mode, tick)
        except ControlError as exc:
            return f"❌ {symbol}: {exc} Not sent."
        placed, problems = [], []
        for part in parts:
            raw = {"exchange": exchange, "tradingsymbol": symbol, "side": side, "quantity": part, "product": product,
                   "order_type": "LIMIT", "price": price}
            if derivative or (quantity < 0 and product == "MIS"):
                raw["intent"] = "close"
            try:
                entry = self.desk.auto_place(raw, mode, self._source_of(mode, exchange, symbol),
                                             fill_price=price if mode == "paper" else None)
                placed.append((part, entry))
            except (OrderRejected, KiteError) as exc:
                problems.append(self._why(exc))
                break                      # the rest would be refused the same way
        if mode == "paper":
            text = f"✅ {side} {sum(p for p, _ in placed)} {symbol} filled at {_rs(price)} (paper)." if placed else ""
        else:
            text = self._chase(symbol, side, row["instrument"], tick, placed) if placed else ""
        if problems:
            text += ("\n" if text else "") + f"❌ {symbol}: {problems[0]}"
        return text

    def _source_of(self, mode: str, exchange: str, symbol: str) -> str:
        """The name the desk's P&L books this position under, so the closing order closes that same trade (a sell
        under another name would look like a new short there). Manual positions are "manual"."""
        with contextlib.suppress(Exception):
            for row in self.desk.ledger.report(mode)["open"]:
                source = str(row.get("source") or "")
                if row["exchange"] == exchange and row["symbol"] == symbol and \
                        not source.startswith(("algo:", "fno:", "scalp:")):
                    return source
        return "manual"

    def _chase(self, symbol: str, side: str, instrument: str, tick: float, placed: list) -> str:
        """Watch live closing orders; reprice one still open, up to CHASE_TRIES times. Say how it ended."""
        kite = self.desk.kite
        ids = {str(entry.get("order_id")): part for part, entry in placed if entry.get("order_id")}
        status: dict[str, dict] = {}
        for attempt in range(CHASE_TRIES + 1):
            self._sleep(CHASE_WAIT)
            try:
                book = {str(o.get("order_id")): o for o in kite.orders()}
            except KiteError as exc:
                return (f"📨 {side} {sum(ids.values())} {symbol} sent to your broker, but its status could not be read "
                        f"({exc}). Check your broker app.")
            status = {i: book.get(i, {}) for i in ids}
            waiting = [i for i, o in status.items() if str(o.get("status", "")).upper() not in ("COMPLETE", "REJECTED", "CANCELLED")]
            if not waiting or attempt == CHASE_TRIES:
                break
            try:
                price = self._price(instrument, side, "live", tick, attempt + 1)
            except ControlError:
                continue
            for order_id in waiting:
                with contextlib.suppress(KiteError):
                    kite.modify_order(order_id, order_type="LIMIT", quantity=ids[order_id], price=price)
        filled = sum(int(o.get("filled_quantity") or 0) for o in status.values())
        total = sum(ids.values())
        average = [float(o.get("average_price") or 0) for o in status.values() if o.get("average_price")]
        refused = [str(o.get("status_message") or o.get("status")) for o in status.values()
                   if str(o.get("status", "")).upper() == "REJECTED"]
        if filled >= total:
            return f"✅ {side} {total} {symbol} filled" + (f" at about {_rs(sum(average) / len(average))}." if average else ".")
        if refused:
            return f"❌ Your broker refused the {side} of {symbol}: {refused[0]}. Filled {filled} of {total}."
        return (f"⚠️ {side} {symbol}: {filled} of {total} filled; the rest is STILL OPEN at your broker after "
                f"{CHASE_TRIES} price changes. Check your broker app.")

    def close_all(self) -> str:
        mode = self.mode
        out = []
        if not self.settings.get("kill_switch"):
            self.settings.update({"kill_switch": True})
            out.append("🛑 Kill switch ON: no new entries on either account.")
        try:
            rows = [r for r in self.positions(mode) if r["quantity"]]
        except ControlError as exc:
            return "\n".join([*out, f"❌ Positions not closed: {exc}"])
        if self.scalper is not None:
            with contextlib.suppress(Exception):
                cancelled = self.scalper.cancel_orders(mode).get("cancelled")
                if cancelled:
                    out.append(f"✅ Pro Scalper: {cancelled} waiting entries cancelled.")
        by: dict[str, list[dict]] = {}
        for r in rows:
            by.setdefault(r["instrument"], []).append(r)
        for instrument, group in by.items():
            out.extend(self._close_rows(group, mode, self.owners(instrument, mode), "Close all from Telegram"))
        if not rows:
            out.append("There were no open positions.")
        self.desk.notifier.record("Close all from Telegram", f"{mode}: " + " | ".join(out)[:900], "warn")
        return "\n".join(out)

    # -- Stoploss to cost -------------------------------------------------------------------------------------------
    def _has_stop(self, instrument: str) -> bool:
        try:
            return any(o["kind"] in ("scalp", "chart") and o.get("state") in ("open", "protected", "unprotected")
                       for o in self.owners(instrument, self.mode))
        except Exception:  # noqa: BLE001
            return False

    def _breakeven(self, side: str, quantity: int, average: float, product: str, exchange: str, symbol: str,
                   tick: float) -> float:
        """The price where the trade nets zero after the charges of both sides."""
        entry_side, exit_side = ("BUY", "SELL") if side == "long" else ("SELL", "BUY")
        charges = fees(entry_side, quantity, average, product, exchange, symbol).total + \
            fees(exit_side, quantity, average, product, exchange, symbol).total
        per = charges / quantity / multiplier(exchange, symbol) if quantity else 0
        return _tick_round(average + per, tick, "up") if side == "long" else _tick_round(average - per, tick, "down")

    def _cost_moves(self, instrument: str) -> list[dict]:
        mode = self.mode
        exchange, symbol = instrument.split(":", 1)
        tick = float(self._contract(exchange, symbol).get("tick_size") or 0.05)
        ltp = self._quote(instrument).get("ltp")
        if not ltp:
            raise ControlError(f"No price for {symbol} right now.")
        moves = []
        if self.scalper is not None:
            for p in self.scalper.view(mode)["positions"]:
                if p["key"] != instrument or p["state"] != "open":
                    continue
                level = self._breakeven(p["side"], p["quantity"], p["avg"], "MIS", exchange, symbol, tick)
                moves.append({"kind": "scalp", "id": p["id"], "what": "Pro Scalper trade", "avg": p["avg"],
                              "from": p.get("stop_level") if (p.get("stop") or {}).get("unit") == "premium" else None,
                              "to": level, "side": p["side"]})
        if self.chart_orders is not None:
            for item in self.chart_orders.view(exchange, symbol)["items"]:
                if item["mode"] != mode or item["state"] not in ("protected", "unprotected") or not item.get("entry_price"):
                    continue
                side = item.get("side", "long")
                level = self._breakeven(side, int(item["quantity"]), float(item["entry_price"]), item["product"],
                                        exchange, symbol, tick)
                moves.append({"kind": "chart", "id": item["id"], "what": "Chart order", "avg": float(item["entry_price"]),
                              "from": item.get("stop"), "to": level, "side": side, "target": item.get("target")})
        if not moves:
            raise ControlError(f"{symbol} has no stoploss the desk manages (Pro Scalper or chart order).")
        for m in moves:
            long = m["side"] == "long"
            if (long and ltp <= m["to"] + tick) or (not long and ltp >= m["to"] - tick):
                raise ControlError(f"{symbol} is at {_rs(ltp)}, not past its cost plus charges {_rs(m['to'])}: a "
                                   f"stoploss there would close it at once. Use Close instead.")
            if m["from"] is not None and ((long and m["from"] >= m["to"]) or (not long and m["from"] <= m["to"])):
                raise ControlError(f"The stoploss {_rs(m['from'])} is already at or past cost.")
        return moves

    def to_cost(self, moves: list[dict]) -> str:
        out = []
        for m in moves:
            try:
                if m["kind"] == "scalp":
                    self.scalper.set_stop_price(m["id"], m["to"])
                else:
                    review = self.chart_orders.change_preview(m["id"], {"stop": m["to"], "target": m.get("target")})
                    if not review.get("ok"):
                        raise OrderRejected(review.get("errors") or ["The change was refused."])
                    self.chart_orders.change(review["token"])
                out.append(f"✅ {m['what']}: stoploss now {_rs(m['to'])}.")
            except Exception as exc:  # noqa: BLE001 - say which one failed
                out.append(f"❌ {m['what']}: {self._why(exc)}")
        return "\n".join(out)

    # -- presets ----------------------------------------------------------------------------------------------------
    def cmd_presets(self) -> None:
        presets = self.cfg["presets"]
        if not presets:
            self.send("No presets yet. Save them in the app: Settings → Alerts and Telegram → Order presets.")
            return
        buttons = [[self._button(f"{p['name']} · {p['lots']} lot{'s' if p['lots'] > 1 else ''}",
                                 {"kind": "preset", "preset": p["id"], "mode": self.mode})] for p in presets]
        self.send(f"{self._head()}: pick a preset. You will see the exact contract and price before anything is sent.",
                  buttons)

    def _preset_plan(self, preset_id: str) -> tuple[str, str, dict]:
        preset = next((p for p in self.cfg["presets"] if p["id"] == preset_id), None)
        if preset is None:
            raise ControlError("That preset was deleted.")
        if self.scalper is None:
            raise ControlError("Pro Scalper is not available on this desk.")
        try:
            chain = self.scalper.chain(preset["underlying"], around=2)
        except Exception as exc:  # noqa: BLE001
            raise ControlError(self._why(exc)) from exc
        expiries = chain["expiries"]
        expiry = expiries[1] if preset["expiry"] == "next" and len(expiries) > 1 else expiries[0]
        contract = self.scalper.strike_for(preset["underlying"], preset["kind"], expiry, preset["offset"])
        key = f"{contract['exchange']}:{contract['tradingsymbol']}"
        quote = self._quote(key)
        ask = quote.get("ask") or quote.get("ltp")
        if not ask:
            raise ControlError(f"No price for {contract['tradingsymbol']} right now.")
        lot = int(contract.get("lot_size") or 1)
        quantity = preset["lots"] * lot
        blocks = self.scalper.ticket({"mode": self.mode, "kind": preset["kind"], "key": key, "lots": preset["lots"],
                                      "action": "buy"}).get("blocks") or []
        if blocks:
            raise ControlError(" ".join(blocks))
        unit = {"premium": "premium points", "points": "index points", "rupees": "rupees"}
        level = lambda s: "none" if not s else (_rs(s["value"]) if s["unit"] == "rupees" else f"{s['value']:g} {unit[s['unit']]}")  # noqa: E731
        cap = _tick_round(ask * 1.05, float(contract.get("tick_size") or 0.05), "up")
        text = (f"{self._head()}: BUY {preset['lots']} lot{'s' if preset['lots'] > 1 else ''} ({quantity}) "
                f"{contract['tradingsymbol']}\n"
                f"Ask now {_rs(ask)} · about {_rs(ask * quantity)}\n"
                f"Stoploss {level(preset['stop'])} · Target {level(preset['target'])}\n"
                f"Pro Scalper places it and watches the stoploss and target. It will not pay more than {_rs(cap)}.")
        do = {"kind": "preset", "preset": preset["id"], "key": key, "type": preset["kind"], "lots": preset["lots"],
              "stop": preset["stop"], "target": preset["target"], "cap": cap, "name": preset["name"]}
        return text, "Yes, buy", do

    def place_preset(self, do: dict) -> str:
        if do.get("entry"):
            entry = do["entry"]
            self.scalper.add_trigger({"mode": self.mode, "direction": entry["direction"], "level": entry["level"],
                                      "kind": do["type"], "action": "buy", "key": do["key"], "strike_mode": "fixed",
                                      "lots": do["lots"], "stop": do["stop"], "target": do["target"],
                                      "max_premium": do["cap"], "to_cost": do.get("to_cost"), "watch": "premium",
                                      "confirm": "touch"})
            word = "goes above" if entry["direction"] == "above" else "comes down to"
            return (f"⏳ Waiting: buys {do['key'].split(':', 1)[1]} when the premium {word} {_rs(entry['level'])}. "
                    f"Pro Scalper places it (not above {_rs(do['cap'])}) and you get an alert when it fires. "
                    f"Cancel it from 📋 Positions.")
        answer = self.scalper.order({"mode": self.mode, "kind": do["type"], "key": do["key"], "lots": do["lots"],
                                     "action": "buy", "stop": do["stop"], "target": do["target"],
                                     "max_premium": do["cap"], "to_cost": do.get("to_cost")},
                                    source_note=f"Telegram {do['name']}" if do["name"] == "Telegram buy"
                                    else f"Telegram preset {do['name']}")
        symbol = do["key"].split(":", 1)[1]
        if answer.get("position"):
            p = answer["position"]
            cost = f" Stoploss moves to cost at +{p['to_cost']:g}." if p.get("to_cost") else ""
            return (f"✅ Bought {p['quantity']} {symbol} at {_rs(p['avg'])}. Stoploss {_rs(p.get('stop_level'))}, "
                    f"target {_rs(p.get('target_level'))}.{cost} Change them from 📋 Positions.")
        return f"📨 Buy {symbol} sent to your broker. Pro Scalper follows it; you get an alert when it fills."

    # -- P&L alerts and the day's summary (run on the desk's clock) ------------------------------------------------
    def tick(self) -> None:
        if not (self._token() and self._chat()):
            return
        with contextlib.suppress(Exception):
            self._check_alerts()
        with contextlib.suppress(Exception):
            self._check_summary()
        with contextlib.suppress(Exception):
            self._check_weekly()

    def day_pnl(self, mode: str) -> float | None:
        if mode == "paper":
            return self.desk.pnl("paper")["today_total"]
        rows = self.positions("live")
        return sum(r["day"] or 0 for r in rows)

    def _check_alerts(self) -> None:
        profit, loss = self.cfg["alert_profit"], self.cfg["alert_loss"]
        if not (profit or loss) or not self.cfg["enabled"]:
            return
        if self._wall() - self._last_alert_check < ALERT_EVERY:
            return
        self._last_alert_check = self._wall()
        now = self._now()
        if not self.is_trading_day(now) or not market.session_status(now)["open"]:
            return
        day = now.strftime("%Y-%m-%d")
        with self._lock:
            if self.runtime["alerts_day"] != day:
                self.runtime.update(alerts_day=day, alerts_sent=[])
        try:
            value = self.day_pnl(self.mode)
        except ControlError:
            return
        if value is None:
            return
        sent = self.runtime["alerts_sent"]
        if profit and value >= profit and "profit" not in sent:
            self._alert("profit", f"🎯 {self._head()} P&L today is {_rs(value, True)}, past your profit alert of "
                                  f"{_rs(profit)}.")
        if loss and value <= -loss and "loss" not in sent:
            self._alert("loss", f"🛑 {self._head()} P&L today is {_rs(value, True)}, past your loss alert of "
                                f"−{_rs(loss)}.")

    def _alert(self, which: str, text: str) -> None:
        with self._lock:
            self.runtime["alerts_sent"] = [*self.runtime["alerts_sent"], which]
            self._save()
        self.send(text, [[self._button("📋 Positions", {"kind": "positions"}),
                          self._button("🛑 Close all", {"kind": "closeall", "mode": self.mode})]])

    def _check_summary(self) -> None:
        if not self.cfg["summary"] or not (self.cfg["enabled"] or self.settings.get("alerts_enabled")):
            return
        now = self._now()
        day = now.strftime("%Y-%m-%d")
        if self.runtime["summary_day"] == day:
            return
        hour, minute = (int(x) for x in self.cfg["summary_time"].split(":"))
        start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if now < start:
            return
        with self._lock:
            self.runtime["summary_day"] = day
            self._save()
        if now >= start + timedelta(hours=SUMMARY_WINDOW_HOURS) or not self.is_trading_day(now):
            return
        text = self.summary_text()
        if text:
            self.send(text)

    def _check_weekly(self) -> None:
        """Saturday 10:00 (or later that weekend, if the desk was off): the review of the week that is ending."""
        if not self.cfg["weekly"] or self.journal_trades is None \
                or not (self.cfg["enabled"] or self.settings.get("alerts_enabled")):
            return
        now = self._now()
        day, at, minute = WEEKLY_AT
        if now.weekday() < day or (now.weekday() == day and (now.hour, now.minute) < (at, minute)):
            return
        start, _ = weekly.week_of(now.date())
        if self.runtime["weekly_sent"] == start.isoformat():
            return
        with self._lock:
            self.runtime["weekly_sent"] = start.isoformat()
            self._save()
        text = self.week_text()
        if text:
            self.send(text)

    def cmd_week(self) -> None:
        self.send(self.week_text() or "No closed trades last week.")

    def week_text(self) -> str:
        if self.journal_trades is None:
            return ""
        start, end = weekly.week_of(self._now().date())
        by_mode = {}
        for mode in ("live", "paper"):
            with contextlib.suppress(Exception):
                by_mode[mode] = self.journal_trades(mode)
        return weekly.review_text(by_mode, start, end, float(self.settings.get("daily_loss_limit") or 0))

    def cmd_summary(self) -> None:
        self.send(self.summary_text(force=True) or "Nothing traded today.")

    def summary_text(self, force: bool = False) -> str:
        today = self._now().strftime("%Y-%m-%d")
        parts = []
        for mode in ("live", "paper"):
            if mode == "live":
                with contextlib.suppress(Exception):
                    self.desk.sync_live_fills()
            report = self.desk.pnl(mode)
            closed = [c for c in report["closed"] if str(c.get("time_ist", "")).startswith(today)]
            open_rows = report["open"]
            if not closed and not open_rows and not (force and mode == self.mode):
                continue
            wins = sum(1 for c in closed if c["pnl"] > 0)
            charges = sum(c.get("charges") or 0 for c in closed)
            lines = [f"{'🔴 LIVE' if mode == 'live' else '📝 PAPER'}",
                     f"Booked today: {_rs(report['today_realized'], True)} from {len(closed)} trade"
                     f"{'' if len(closed) == 1 else 's'} ({wins} won, {len(closed) - wins} lost)",
                     f"Charges in that: {_rs(charges)}",
                     f"Still open: {len(open_rows)} position{'' if len(open_rows) == 1 else 's'}, "
                     f"{_rs(report['unrealized'], True)} open P&L"]
            if closed:
                best = max(closed, key=lambda c: c["pnl"])
                worst = min(closed, key=lambda c: c["pnl"])
                lines.append(f"Best: {best['symbol']} {_rs(best['pnl'], True)} · Worst: {worst['symbol']} "
                             f"{_rs(worst['pnl'], True)}")
            if mode == "live":
                with contextlib.suppress(Exception):
                    rows = self.positions("live")
                    lines.append(f"Your broker's own day M2M (all trades in the account): {_rs(sum(r['day'] or 0 for r in rows), True)}")
            parts.append("\n".join(lines))
        if not parts:
            return ""
        return f"📒 Day summary {self._now():%d %b %Y}\n\n" + "\n\n".join(parts) + \
            "\n\nBooked figures are after charges, from the desk's journal."
