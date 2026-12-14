"""Overnight Option Buying: buy a Nifty weekly option after a 50% jump and hold it to 9:25 the next morning. Paper or live.

The rules (from a strategy video, backtested in research before it was built):

1. **9:20.** On the nearest weekly expiry (next week's on expiry day), mark the CE and the PE whose price is closest
   to ₹62.5. A side whose closest price is outside ₹50 to ₹75 is not traded that day.
2. **Entry.** Buy a side when its price reaches 1.5 times its 9:20 price (₹60 → ₹90). Any time until 15:29.
3. **Stoploss** 50% below the buy price, watched the same day and the next morning.
4. **Exit** at 9:25 the next trading day, whatever the price.
5. Each side is bought at most once a day. After a stoploss the other side may still be bought (the video's rule);
   under Advanced, "One stoploss a day" stops new buys for the day after the first one.

Two skips the backtest found useful, both on by default: no trades on a day when India VIX rose more than 5% the day
before, and none on the day before expiry (the option loses about a third of its value overnight then).

**Price checks (both modes).** A buy is held while the best ask is more than ``max_above_trigger_pct`` (10%) above
the buy price set (a jump straight through it is not chased) or the bid-ask gap is wider than ``max_spread_pct`` (5%,
4 ticks always accepted). It is tried again on every pass until 15:29.

**Live (real money).** Switched on with a typed phrase, only with live trading enabled in Settings, a daily loss limit
and a Kite connection that can place GTTs. Every order is a LIMIT order (the exchange's static-IP rule applies at
Kite):

- Buy at the best ask plus ``buffer_ticks`` (never above the 10% cap). Not filled in 15 seconds: moved once to the new
  ask, then cancelled; a part fill is kept as the trade. A buy needs a live bid and ask (no last-trade fallback).
- On the fill a **GTT stoploss** is placed at Kite (single trigger at the stoploss, a limit a little below it), so the
  trade keeps its stoploss overnight and while the desk is off. While it is active the desk does not sell on the
  stoploss itself; when it fires the desk follows its order to the fill.
- Sells (9:25 exit, Exit button) first delete the GTT, then sell at the best bid minus the buffer, moved lower every
  10 seconds until filled (an alert after 5 moves).
- **Daily loss limit**: live trades closed today plus open live trades at the bid; at or below minus the limit no new
  live buy is made that day (open trades keep their stoploss and exit).

Paper fills: a buy at the best ask when the price reaches the trigger, a sell at the best bid. Each trade records
the trigger, the price seen when it was reached and the fill, so a month of paper trading shows the real slippage
the backtest could only assume. Orders go through ``Desk.auto_place`` (overnight NRML), so the kill switch, the
journal and the paper book all apply. Prices come from Kite's live stream when it is on, else a quote every few
seconds. State is kept in ``overnightbuy.json`` so a carried position survives a restart of the desk.
"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

from . import market
from .broker import OrderRejected, fees, gtt_too_close
from .kite import KiteError

logger = logging.getLogger(__name__)

NAME = "Overnight Option Buying"
UNDERLYINGS = {"NIFTY": "NSE:NIFTY 50"}
KEEP_CLOSED = 300
MARK_WINDOW_MIN = 15          # 9:20 marks may be made until 9:35 (the desk started late); after that the day is missed
LAST_ENTRY = (15, 29)
EXIT_RETRY_SECONDS = 10
LIVE_PHRASE = "TRADE OVERNIGHT LIVE"
TICK = 0.05
ENTRY_WAIT_SECONDS = 15        # live: an unfilled buy is moved once to the new ask after this long, then cancelled
ENTRY_MOVES = 1
EXIT_WAIT_SECONDS = 10         # live: an unfilled sell is moved lower after this long, again and again
EXIT_ALERT_MOVES = 5
GTT_POLL_SECONDS = 30          # live: how often an open trade's GTT stoploss is checked at Kite
GTT_LIMIT_GAP = 0.05           # the GTT's sell limit sits 5% below its trigger, so a fast fall still fills
TERMINAL = ("COMPLETE", "CANCELLED", "REJECTED")
WORKING = ("OPEN", "TRIGGER PENDING", "PUT ORDER REQ RECEIVED", "VALIDATION PENDING", "OPEN PENDING",
           "MODIFY PENDING", "MODIFY VALIDATION PENDING", "AMO REQ RECEIVED")

DEFAULT_RULES = {"target_price": 62.5, "low": 50.0, "high": 75.0, "rise_pct": 50.0, "stop_pct": 50.0,
                 "mark_at": "09:20", "exit_at": "09:25", "vix_rise_pct": 5.0}
DEFAULTS = {"enabled": False, "lots": 1, "underlying": "NIFTY", "skip_vix_rise": True, "skip_before_expiry": True,
            "one_stop_a_day": False, "mode": "paper", "daily_loss_limit": 0.0, "max_above_trigger_pct": 10.0,
            "max_spread_pct": 5.0, "buffer_ticks": 2, "rules": dict(DEFAULT_RULES)}
LIMITS = {"daily_loss_limit": (0, 10_000_000), "max_above_trigger_pct": (1, 100), "max_spread_pct": (0.5, 50),
          "buffer_ticks": (0, 20)}


def _hhmm(text: str) -> tuple[int, int]:
    hours, minutes = (int(x) for x in str(text).split(":"))
    if not (0 <= hours < 24 and 0 <= minutes < 60):
        raise ValueError
    return hours, minutes


def _add(hhmm: tuple[int, int], minutes: int) -> tuple[int, int]:
    total = hhmm[0] * 60 + hhmm[1] + minutes
    return total // 60, total % 60


def trading_days_between(start: date, end: date) -> int:
    """Trading days after ``start`` up to and including ``end``."""
    count, day = 0, start
    while day < end:
        day += timedelta(days=1)
        if market.is_trading_day(datetime(day.year, day.month, day.day, 12)):
            count += 1
    return count


def _parse_time(text: str | None) -> datetime | None:
    if not text:
        return None
    with contextlib.suppress(ValueError, TypeError):
        return datetime.strptime(str(text), "%Y-%m-%d %H:%M:%S").replace(tzinfo=market.IST)
    return None


def check_rules(raw: dict) -> dict:
    rules = dict(DEFAULT_RULES)
    for key in ("target_price", "low", "high", "rise_pct", "stop_pct", "vix_rise_pct"):
        if key in raw:
            try:
                rules[key] = float(raw[key])
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be a number.") from None
    for key in ("mark_at", "exit_at"):
        if key in raw:
            try:
                _hhmm(raw[key])
            except (TypeError, ValueError):
                raise ValueError("Times are HH:MM.") from None
            hours, minutes = _hhmm(raw[key])
            rules[key] = f"{hours:02d}:{minutes:02d}"
    if not 0 < rules["low"] <= rules["target_price"] <= rules["high"]:
        raise ValueError("The price range must hold the target price (low ≤ target ≤ high).")
    if not 5 <= rules["rise_pct"] <= 300:
        raise ValueError("The rise before buying must be 5% to 300%.")
    if not 5 <= rules["stop_pct"] <= 95:
        raise ValueError("The stoploss must be 5% to 95% below the buy price.")
    if not 0 < rules["vix_rise_pct"] <= 50:
        raise ValueError("The VIX rise to skip must be above 0% and at most 50%.")
    if not (9, 15) <= _hhmm(rules["mark_at"]) <= (14, 0):
        raise ValueError("Mark the options between 09:15 and 14:00.")
    if not (9, 15) <= _hhmm(rules["exit_at"]) <= (15, 15):
        raise ValueError("The next-day exit must be between 09:15 and 15:15.")
    return rules


class OvernightBuy:
    """Runs the strategy on paper: marks at 9:20, buys on the jump, watches stoplosses, sells at 9:25 next day.

    ``vix_closes()`` gives India VIX daily closes as a list of (date, close), oldest first (today's left out or not);
    it may raise when no data is reachable, and the VIX skip is then not applied (said on the screen)."""

    def __init__(self, scalper, vix_closes=None, path: Path | None = None, now=market.now_ist):
        self.scalper, self.vix_closes, self.now = scalper, vix_closes, now
        self.desk = scalper.desk
        self.path = Path(path) if path else None
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._listener = None
        self._retry: dict[str, datetime] = {}
        self.state = {"settings": json.loads(json.dumps(DEFAULTS)), "day": {}, "positions": [], "closed": []}
        if self.path and self.path.exists():
            with contextlib.suppress(Exception):
                saved = json.loads(self.path.read_text())
                for key in self.state:
                    if key in saved:
                        self.state[key] = saved[key]
                self.state["settings"] = {**json.loads(json.dumps(DEFAULTS)), **self.state["settings"]}
                self.state["settings"]["rules"] = check_rules(self.state["settings"].get("rules") or {})

    # -- state ------------------------------------------------------------------------------------------------
    def _save(self) -> None:
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_suffix(".tmp")
            temp.write_text(json.dumps(self.state, indent=1))
            temp.replace(self.path)

    def _notify(self, title: str, body: str, level: str = "info", key: str | None = None) -> None:
        notifier = getattr(self.desk, "notifier", None)
        if notifier:
            with contextlib.suppress(Exception):
                notifier.notify(f"{NAME}: {title}", body, level, key=key)

    def settings(self) -> dict:
        return json.loads(json.dumps(self.state["settings"]))

    def set_settings(self, raw: dict) -> dict:
        if not isinstance(raw, dict):
            raise ValueError("Send the settings as an object.")
        with self._lock:
            out = self.settings()
            for key in ("enabled", "skip_vix_rise", "skip_before_expiry", "one_stop_a_day"):
                if key in raw:
                    out[key] = bool(raw[key])
            if "lots" in raw:
                try:
                    lots = int(raw["lots"])
                except (TypeError, ValueError):
                    raise ValueError("Lots must be 1 to 20.") from None
                if not 1 <= lots <= 20 or lots != float(raw["lots"]):
                    raise ValueError("Lots must be 1 to 20.")
                out["lots"] = lots
            if "underlying" in raw and raw["underlying"] not in UNDERLYINGS:
                raise ValueError(f"{NAME} works on {', '.join(UNDERLYINGS)} only.")
            for key, (low, high) in LIMITS.items():
                if key in raw:
                    try:
                        value = float(raw[key])
                    except (TypeError, ValueError):
                        raise ValueError(f"{key} must be a number.") from None
                    if not low <= value <= high:
                        raise ValueError(f"{key} must be {low:g} to {high:,g}.")
                    out[key] = int(value) if key == "buffer_ticks" else value
            if "rules" in raw:
                out["rules"] = check_rules({**out["rules"], **(raw["rules"] or {})})
            if "mode" in raw:
                if raw["mode"] not in ("paper", "live"):
                    raise ValueError("mode must be paper or live")
                if raw["mode"] == "live" and self.state["settings"].get("mode") != "live":
                    problems = self.live_problems(out)
                    if " ".join(str(raw.get("phrase") or "").upper().split()) != LIVE_PHRASE:
                        problems.insert(0, f'Type "{LIVE_PHRASE}" exactly to trade real money.')
                    if problems:
                        raise ValueError(" ".join(problems))
                out["mode"] = raw["mode"]
            if out["mode"] == "live" and not out["daily_loss_limit"]:
                raise ValueError("Live trading needs a daily loss limit above ₹0.")
            if out["mode"] != self.state["settings"].get("mode"):
                self._notify(f"switched to {'LIVE (real money)' if out['mode'] == 'live' else 'paper'}",
                             "New buys from now on are " + ("real orders at Kite." if out["mode"] == "live"
                                                            else "paper. Open trades keep their own mode."),
                             "warn" if out["mode"] == "live" else "info")
            self.state["settings"] = out
            self._save()
        return self.settings()

    def live_problems(self, settings: dict | None = None) -> list[str]:
        """Why live trading cannot be switched on (or a live buy made) now."""
        settings = settings or self.state["settings"]
        out = []
        with contextlib.suppress(Exception):
            if not self.desk.settings.get("live_enabled"):
                out.append("Live trading is switched off in Settings.")
        if not settings.get("daily_loss_limit"):
            out.append("Set a daily loss limit (₹) first.")
        kite = getattr(self.desk, "kite", None)
        if kite is None or not getattr(kite, "connected", False):
            out.append("Log in to Kite first.")
        else:
            tools = getattr(kite, "tools", {}) or {}
            missing = [t for t in ("get_quotes", "place_gtt_order", "delete_gtt_order", "modify_order", "cancel_order")
                       if t not in tools]
            if missing:
                out.append("The Kite connection cannot " + ", ".join(t.replace("_", " ") for t in missing)
                           + " (use Kite Connect with your own app).")
        return out

    def claimed(self, instrument: str, source: str, mode: str) -> int:
        """Signed quantity of ``instrument`` our open ``mode`` trades other than ``source`` hold (the desk's order
        check). Read without the lock, as the scalper's: a list snapshot is enough for a quantity check."""
        return sum(int(p.get("quantity") or 0) for p in list(self.state.get("positions") or [])
                   if p.get("key") == instrument and p.get("mode", "paper") == mode and self._source(p) != source)

    @staticmethod
    def _source(position: dict) -> str:
        return f"overnight:{position['id']}"

    # -- prices -----------------------------------------------------------------------------------------------
    def _quote(self, key: str) -> dict | None:
        with contextlib.suppress(Exception):
            return self.scalper.quote(key)
        return None

    def _keys(self) -> set[str]:
        keys = {p["key"] for p in self.state["positions"]}
        for side in (self.state["day"].get("sides") or {}).values():
            if side.get("state") in ("waiting", "buying"):
                keys.add(side["key"])
        return keys

    def _relisten(self) -> None:
        stream = getattr(self.scalper, "stream", None)
        if stream is None:
            return
        with contextlib.suppress(Exception):
            keys = self._keys()
            if self._listener is None:
                if keys:
                    self._listener = stream.listen(keys)
            else:
                self._listener.set_keys(keys)

    # -- the day's marks ----------------------------------------------------------------------------------------
    def _vix_check(self, today: date) -> tuple[float | None, str]:
        """India VIX's change on the last trading day before today, in %, and words for the screen."""
        if not self.vix_closes:
            return None, "no VIX data source"
        try:
            closes = [(d, c) for d, c in self.vix_closes() if d < today]
        except Exception as exc:  # noqa: BLE001 - said on the screen, the skip is not applied
            return None, f"VIX not read ({exc})"
        if len(closes) < 2:
            return None, "VIX not read (too few days)"
        (_, before), (day, last) = closes[-2], closes[-1]
        change = (last / before - 1) * 100
        return change, f"India VIX {'rose' if change >= 0 else 'fell'} {abs(change):.1f}% on {day:%d %b} ({before:.2f} → {last:.2f})"

    def mark(self, now: datetime) -> dict:
        """Mark today's CE and PE: the ones priced closest to the target, if inside the range."""
        settings, rules = self.state["settings"], self.state["settings"]["rules"]
        today = now.date()
        name = settings["underlying"]
        day = {"date": today.isoformat(), "marked_at": now.strftime("%H:%M"), "sides": {}, "stops": 0, "notes": []}
        first = self.scalper.chain(name, "", 2)
        expiries = [e for e in first["expiries"] if e >= today.isoformat()]
        expiry = expiries[0] if expiries and expiries[0] != today.isoformat() else (expiries[1] if len(expiries) > 1 else "")
        if not expiry:
            raise ValueError(f"No {name} expiry after today in Kite's list.")
        day["expiry"] = expiry
        left = trading_days_between(today, date.fromisoformat(expiry))
        day["days_to_expiry"] = left
        if settings["skip_before_expiry"] and left <= 1:
            day["skip"] = f"Expiry ({expiry}) is the next trading day: skipped (the option loses about a third of its value overnight)."
        change, words = self._vix_check(today)
        day["vix"] = words
        if settings["skip_vix_rise"]:
            if change is None:
                day["notes"].append(f"VIX skip not applied: {words}.")
            elif change > rules["vix_rise_pct"]:
                day["skip"] = f"{words}, more than {rules['vix_rise_pct']:g}%: skipped."
        chain = self.scalper.chain(name, expiry, 30)
        day["spot"] = chain.get("spot")
        for kind in ("ce", "pe"):
            priced = [row[kind] for row in chain["rows"] if row.get(kind) and row[kind].get("ltp")]
            if not priced:
                day["sides"][kind.upper()] = {"state": "no_price", "note": "No prices in the option chain."}
                continue
            pick = min(priced, key=lambda c: abs(c["ltp"] - rules["target_price"]))
            side = {"key": pick["key"], "tradingsymbol": pick["tradingsymbol"], "exchange": pick["exchange"],
                    "strike": pick["strike"], "lot_size": pick["lot_size"], "expiry": expiry,
                    "price_at_mark": round(float(pick["ltp"]), 2),
                    "trigger": round(float(pick["ltp"]) * (1 + rules["rise_pct"] / 100), 2)}
            if not rules["low"] <= pick["ltp"] <= rules["high"]:
                side.update(state="out_of_range", note=f"Closest price ₹{pick['ltp']:.2f} is outside ₹{rules['low']:g}–{rules['high']:g}.")
            elif day.get("skip"):
                side.update(state="skipped", note=day["skip"])
            else:
                side.update(state="waiting", note=f"Buy at ₹{side['trigger']:.2f} or above.")
            day["sides"][kind.upper()] = side
        return day

    # -- one pass ---------------------------------------------------------------------------------------------
    def step(self, now: datetime | None = None) -> None:
        """Exits of carried trades, stoplosses, the 9:20 marks and the entries. Safe to call often."""
        now = now or self.now()
        if not market.is_trading_day(now):
            return
        hm = (now.hour, now.minute)
        if not (9, 15) <= hm < (15, 30):
            return
        with self._lock:
            settings, rules = self.state["settings"], self.state["settings"]["rules"]
            today = now.date().isoformat()
            exit_at = _hhmm(rules["exit_at"])
            self._check_live(now)
            for position in list(self.state["positions"]):
                if position.get("exit"):
                    continue                    # a live sell is working (followed in _check_live)
                quote = self._quote(position["key"])
                ltp = quote.get("ltp") if quote else None
                # A live trade with an active GTT stoploss at Kite is stopped out by that GTT, not by the desk.
                watch_stop = not (position.get("mode") == "live" and position.get("gtt"))
                if position["day"] < today:
                    if hm >= exit_at:
                        late = hm > _add(exit_at, 5)
                        self._sell(position, quote, now, f"{rules['exit_at']} next-day exit" + (" (late: the desk was off)" if late else ""))
                    elif watch_stop and ltp and ltp <= position["stop"]:
                        self._sell(position, quote, now, "Stoploss next morning" + (" (opened below it)" if hm < (9, 16) else ""))
                elif watch_stop and ltp and ltp <= position["stop"] and self._sell(position, quote, now, "Stoploss same day") \
                        and self.state["day"].get("date") == today:
                    self.state["day"]["stops"] = self.state["day"].get("stops", 0) + 1
            mark_at = _hhmm(rules["mark_at"])
            if settings["enabled"] and self.state["day"].get("date") != today and hm >= mark_at:
                if hm < _add(mark_at, MARK_WINDOW_MIN):
                    try:
                        self.state["day"] = self.mark(now)
                    except Exception as exc:  # noqa: BLE001 - shown, tried again on the next pass
                        self.state["day_error"] = f"{now:%H:%M:%S}: {exc}"
                        return
                    self.state.pop("day_error", None)
                    self._save()
                    self._relisten()
                    self._notify("today's options marked", self._marks_words(), "info", key=f"overnight-mark:{today}")
                else:
                    self.state["day"] = {"date": today, "sides": {}, "stops": 0, "notes": [],
                                         "skip": f"Missed: the desk was not running between {rules['mark_at']} and "
                                                 f"{_add(mark_at, MARK_WINDOW_MIN)[0]:02d}:{_add(mark_at, MARK_WINDOW_MIN)[1]:02d}, "
                                                 "so nothing was marked today."}
                    self._save()
            day = self.state["day"]
            if not settings["enabled"] or day.get("date") != today or hm > LAST_ENTRY:
                return
            for kind, side in (day.get("sides") or {}).items():
                if side.get("state") != "waiting":
                    continue
                if settings["one_stop_a_day"] and day.get("stops"):
                    side.update(state="skipped", note="A stoploss was already hit today (One stoploss a day).")
                    self._save()
                    continue
                quote = self._quote(side["key"])
                if quote and quote.get("ltp") and quote["ltp"] >= side["trigger"]:
                    held = self._entry_problem(side, quote, settings["mode"], now)
                    if held:
                        if side.get("held") != held:
                            side["held"] = held
                            side["note"] = f"Buy price reached, buy held: {held}"
                            self._save()
                        continue
                    side.pop("held", None)
                    if settings["mode"] == "live":
                        self._live_buy(kind, side, quote, now)
                    else:
                        self._buy(kind, side, quote, now)

    def _marks_words(self) -> str:
        day = self.state["day"]
        if day.get("skip"):
            return day["skip"]
        parts = []
        for kind, side in day.get("sides", {}).items():
            if side.get("state") == "waiting":
                parts.append(f"{side['tradingsymbol']} ₹{side['price_at_mark']:.2f} → buy at ₹{side['trigger']:.2f}")
            else:
                parts.append(f"{kind}: {side.get('note', side.get('state'))}")
        return "; ".join(parts)

    # -- the price checks before a buy ------------------------------------------------------------------------------
    def _cap(self, side: dict) -> float:
        return round(side["trigger"] * (1 + self.state["settings"]["max_above_trigger_pct"] / 100), 2)

    def _entry_problem(self, side: dict, quote: dict, mode: str, now: datetime) -> str | None:
        """Why the buy must wait now, or None. Paper accepts a last-trade price when Kite gives no bid/ask."""
        settings = self.state["settings"]
        bid, ask = quote.get("bid"), quote.get("ask")
        if mode == "live":
            problems = self.live_problems()
            if problems:
                return " ".join(problems)
            limit = self._loss_limit_hit(now)
            if limit:
                return limit
            if not bid or not ask:
                return f"no {'buyers' if not bid else 'sellers'} in the order book right now"
        if ask and bid and ask < bid:
            return f"the quote is crossed (bid ₹{bid:.2f}, ask ₹{ask:.2f})"
        price = float(ask or quote["ltp"])
        if price > self._cap(side):
            return (f"price ₹{price:.2f} is more than {settings['max_above_trigger_pct']:g}% above the buy price "
                    f"₹{side['trigger']:.2f} (waits for ₹{self._cap(side):.2f} or less)")
        if bid and ask:
            gap, middle = ask - bid, (ask + bid) / 2
            if gap > middle * settings["max_spread_pct"] / 100 and gap > 4 * TICK + 1e-9:
                return (f"the gap between buyers (₹{bid:.2f}) and sellers (₹{ask:.2f}) is {gap / middle * 100:.1f}%, "
                        f"more than {settings['max_spread_pct']:g}%")
        return None

    # -- daily loss limit (live) --------------------------------------------------------------------------------
    def live_day_pnl(self, now: datetime | None = None) -> float:
        """Live trades closed today (net) plus open live trades valued at the bid (after the buy charges)."""
        today = (now or self.now()).date().isoformat()
        total = sum(c["net"] for c in self.state["closed"] if c.get("mode") == "live"
                    and str(c.get("sold_at", "")).startswith(today))
        for p in self.state["positions"]:
            if p.get("mode") != "live":
                continue
            quote = self._quote(p["key"]) or {}
            price = quote.get("bid") or quote.get("ltp")
            if price:
                total += (price - p["fill"]) * p["quantity"] - p.get("buy_charges", 0)
        return round(total, 2)

    def _loss_limit_hit(self, now: datetime) -> str | None:
        limit = self.state["settings"]["daily_loss_limit"]
        if not limit:
            return None
        pnl = self.live_day_pnl(now)
        if pnl > -limit:
            return None
        words = f"today's live loss ₹{-pnl:,.0f} reached your daily loss limit ₹{limit:,.0f}: no new live buys today"
        self._notify("daily loss limit hit", words.capitalize() + ". Open trades keep their stoploss and exit.", "bad",
                     key=f"overnight-limit:{now.date().isoformat()}")
        return words

    # -- paper ---------------------------------------------------------------------------------------------------
    def _new_position(self, kind: str, side: dict, quote: dict, now: datetime, mode: str) -> dict:
        settings = self.state["settings"]
        quantity = int(side["lot_size"]) * int(settings["lots"])
        return {"id": uuid.uuid4().hex[:10], "mode": mode, "side": kind, "key": side["key"],
                "tradingsymbol": side["tradingsymbol"], "exchange": side["exchange"], "expiry": side["expiry"],
                "quantity": quantity, "lots": settings["lots"], "lot_size": int(side["lot_size"]), "price_at_mark": side["price_at_mark"],
                "trigger": side["trigger"], "ltp_at_trigger": quote["ltp"], "day": now.date().isoformat(),
                "bought_at": now.strftime("%Y-%m-%d %H:%M:%S"), "price_source": quote.get("source")}

    def _buy(self, kind: str, side: dict, quote: dict, now: datetime) -> None:
        price = float(quote.get("ask") or quote["ltp"])
        position = self._new_position(kind, side, quote, now, "paper")
        quantity = position["quantity"]
        raw = {"exchange": side["exchange"], "tradingsymbol": side["tradingsymbol"], "side": "BUY", "quantity": quantity,
               "product": "NRML", "order_type": "LIMIT", "price": market.round_to_tick(price, "BUY"), "intent": "open"}
        try:
            placed = self.desk.auto_place(raw, "paper", self._source(position), fill_price=price)
        except OrderRejected as exc:
            reasons = " ".join(getattr(exc, "reasons", []) or []) or str(exc)
            side.update(state="refused", note=f"Paper buy refused: {reasons}")
            self._save()
            self._notify("paper buy refused", f"{side['tradingsymbol']}: {reasons}", "bad")
            return
        self._opened(side, position, float(placed.get("fill_price") or price), position["quantity"], now)

    def _opened(self, side: dict, position: dict, fill: float, quantity: int, now: datetime) -> None:
        """A filled buy becomes an open trade (live: with its GTT stoploss at Kite)."""
        settings = self.state["settings"]
        stop = round(fill * (1 - settings["rules"]["stop_pct"] / 100), 2)
        position.update(fill=round(fill, 2), stop=stop, quantity=quantity,
                        lots=quantity // max(int(side["lot_size"]), 1), slippage=round(fill - side["trigger"], 2),
                        buy_charges=round(fees("BUY", quantity, fill, "NRML", side["exchange"], side["tradingsymbol"]).total, 2))
        self.state["positions"].append(position)
        live = position["mode"] == "live"
        side.update(state="bought", note=f"Bought{' (LIVE)' if live else ''} {quantity} at ₹{fill:.2f} "
                    f"({now:%H:%M:%S}); stoploss ₹{stop:.2f}.", position=position["id"])
        side.pop("order", None)
        if live:
            self._protect(position)
        self._save()
        self._relisten()
        self._notify(f"bought {side['tradingsymbol']}" + (" (LIVE)" if live else ""),
                     f"{quantity} at ₹{fill:.2f} (trigger ₹{side['trigger']:.2f}); stoploss ₹{stop:.2f}"
                     + (" (GTT at Kite)" if position.get("gtt") else "") + f"; sold at "
                     f"{settings['rules']['exit_at']} next trading day. " + ("Real money." if live else "Paper."),
                     "warn" if live else "good")

    def _sell(self, position: dict, quote: dict | None, now: datetime, reason: str) -> bool:
        if position.get("mode") == "live":
            return self._live_sell(position, quote, now, reason)
        if not quote or not quote.get("ltp"):
            self._notify("no price to sell", f"{position['tradingsymbol']}: {reason}. Log in to Kite; retrying.", "bad",
                         key=f"overnight-noprice:{position['id']}")
            return False
        retry = self._retry.get(position["id"])
        if retry and retry > now:
            return False
        price = float(quote.get("bid") or quote["ltp"])
        raw = {"exchange": position["exchange"], "tradingsymbol": position["tradingsymbol"], "side": "SELL",
               "quantity": position["quantity"], "product": "NRML", "order_type": "LIMIT",
               "price": market.round_to_tick(price, "SELL"), "intent": "close"}
        try:
            placed = self.desk.auto_place(raw, "paper", self._source(position), fill_price=price)
        except OrderRejected as exc:
            reasons = " ".join(getattr(exc, "reasons", []) or []) or str(exc)
            self._retry[position["id"]] = now + timedelta(seconds=EXIT_RETRY_SECONDS)
            self._notify("paper sell refused", f"{position['tradingsymbol']} ({reason}): {reasons}. Retrying.", "bad",
                         key=f"overnight-sellfail:{position['id']}")
            return False
        self._retry.pop(position["id"], None)
        self._closed(position, float(placed.get("fill_price") or price), quote["ltp"], now, reason)
        return True

    def _closed(self, position: dict, exit_price: float, ltp: float | None, now: datetime, reason: str) -> None:
        sell_charges = fees("SELL", position["quantity"], exit_price, "NRML", position["exchange"], position["tradingsymbol"]).total
        gross = (exit_price - position["fill"]) * position["quantity"]
        charges = position.get("buy_charges", 0) + sell_charges
        closed = {**{k: v for k, v in position.items() if k not in ("exit", "gtt", "gtt_checked")},
                  "mode": position.get("mode", "paper"), "exit_price": round(exit_price, 2),
                  "sold_at": now.strftime("%Y-%m-%d %H:%M:%S"), "reason": reason,
                  "ltp_at_exit": ltp, "gross": round(gross, 2), "charges": round(charges, 2),
                  "net": round(gross - charges, 2)}
        self.state["positions"] = [p for p in self.state["positions"] if p["id"] != position["id"]]
        self.state["closed"] = ([closed] + self.state["closed"])[:KEEP_CLOSED]
        self._save()
        self._relisten()
        self._notify(f"sold {position['tradingsymbol']}" + (" (LIVE)" if closed["mode"] == "live" else ""),
                     f"{reason}: ₹{exit_price:.2f} (bought ₹{position['fill']:.2f}); net ₹{closed['net']:,.0f} after "
                     f"charges. {'Real money.' if closed['mode'] == 'live' else 'Paper.'}",
                     "good" if closed["net"] > 0 else "warn")

    def exit_now(self, position_id: str) -> dict:
        """Sell one of our trades now (you pressed Exit). Live: the sell is sent and followed to the fill."""
        with self._lock:
            position = next((p for p in self.state["positions"] if p["id"] == position_id), None)
            if not position:
                raise ValueError("That trade is not open.")
            if position.get("exit"):
                raise ValueError("The sell is already working at Kite.")
            if not self._sell(position, self._quote(position["key"]), self.now(), "You pressed Exit"):
                raise ValueError("Not sold: no price or the order was refused (see alerts).")
        return self.view()

    # -- live (real money) -------------------------------------------------------------------------------------
    def _kite(self):
        return self.desk.kite

    def _buy_limit(self, side: dict, quote: dict) -> float:
        ticks = self.state["settings"]["buffer_ticks"] * TICK
        return min(market.round_to_tick(float(quote["ask"]) + ticks, "BUY"), market.round_to_tick(self._cap(side), "SELL"))

    def _sell_limit(self, quote: dict, moves: int = 0) -> float | None:
        bid = quote.get("bid") if quote else None
        if not bid:
            return None
        ticks = (self.state["settings"]["buffer_ticks"] + 2 * moves) * TICK
        return max(market.round_to_tick(float(bid) - ticks, "SELL"), TICK)

    def _live_buy(self, kind: str, side: dict, quote: dict, now: datetime) -> None:
        position = self._new_position(kind, side, quote, now, "live")
        price = self._buy_limit(side, quote)
        raw = {"exchange": side["exchange"], "tradingsymbol": side["tradingsymbol"], "side": "BUY",
               "quantity": position["quantity"], "product": "NRML", "order_type": "LIMIT", "price": price,
               "intent": "open"}
        try:
            placed = self.desk.auto_place(raw, "live", self._source(position))
        except (OrderRejected, KiteError) as exc:
            reasons = " ".join(getattr(exc, "reasons", []) or []) or str(exc)
            side.update(state="refused", note=f"Live buy refused: {reasons}")
            self._save()
            self._notify("LIVE buy refused", f"{side['tradingsymbol']}: {reasons}", "bad")
            return
        order_id = str(placed.get("order_id") or "")
        if not order_id or order_id == "None":
            side.update(state="refused", note="Kite gave no order id. Check the order book at Kite.")
            self._save()
            self._notify("LIVE buy: no order id", f"{side['tradingsymbol']}: check Kite's order book now.", "bad")
            return
        side.update(state="buying", note=f"LIVE buy sent at ₹{price:.2f} ({now:%H:%M:%S}), waiting for the fill.",
                    order={"id": order_id, "price": price, "moves": 0, "placed": now.strftime("%Y-%m-%d %H:%M:%S"),
                           "position": position})
        self._save()

    def _protect(self, position: dict) -> None:
        """Place the GTT stoploss at Kite for a live trade. Failing that, the desk watches the stoploss itself."""
        trigger = market.round_to_tick(position["stop"], "SELL")
        limit = max(market.round_to_tick(trigger * (1 - GTT_LIMIT_GAP), "SELL"), TICK)
        quote = self._quote(position["key"]) or {}
        if quote.get("ltp") and gtt_too_close(trigger, quote["ltp"]):
            position["gtt_note"] = "The price is at the stoploss already; the desk sells it."
            return
        try:
            placed = self.desk.auto_gtt({"exchange": position["exchange"], "tradingsymbol": position["tradingsymbol"],
                                         "side": "SELL", "quantity": position["quantity"], "kind": "single",
                                         "trigger": trigger, "limit": limit, "product": "NRML"},
                                        "live", self._source(position), protective=True)
        except (OrderRejected, KiteError) as exc:
            reasons = " ".join(getattr(exc, "reasons", []) or []) or str(exc)
            position["gtt"], position["gtt_note"] = None, f"GTT stoploss not placed: {reasons}"
            self._notify(f"{position['tradingsymbol']} has NO stoploss at Kite",
                         f"{reasons}. The desk watches the stoploss only while it runs; place one at Kite yourself "
                         "if the desk will be off.", "bad", key=f"overnight-nogtt:{position['id']}")
            return
        position["gtt"], position["gtt_note"] = str(placed.get("order_id")), None
        position["gtt_trigger"], position["gtt_limit"] = trigger, limit

    def _drop_gtt(self, position: dict) -> str:
        """Delete the trade's GTT before the desk sells. "" when gone, "triggered" when it has fired, else why not."""
        gtt_id = position.get("gtt")
        if not gtt_id:
            return ""
        try:
            self.desk.cancel_gtt("live", gtt_id)
        except KiteError as exc:
            try:
                state = (self.desk.gtt_status("live", gtt_id) or {}).get("status", "gone")
            except KiteError:
                return str(exc)
            if state == "triggered":
                return "triggered"
            if state == "active":
                return str(exc)
        position["gtt"] = None
        return ""

    @staticmethod
    def _gtt_order_id(status: dict | None) -> str | None:
        """The order a fired GTT sent, from Kite's trigger record."""
        raw = (status or {}).get("raw") or {}
        for leg in raw.get("orders") or []:
            result = (leg or {}).get("result") or {}
            order_id = (result.get("order_result") or {}).get("order_id") or result.get("order_id")
            if order_id:
                return str(order_id)
        return None

    def _adopt_gtt(self, position: dict, status: dict | None, now: datetime) -> None:
        """The GTT stoploss fired at Kite: follow its sell order to the fill (moved lower if it does not fill)."""
        order_id = self._gtt_order_id(status)
        position["gtt"] = None
        reason = "Stoploss (GTT at Kite)" if position["day"] == now.date().isoformat() else "Stoploss next morning (GTT at Kite)"
        if order_id:
            position["exit"] = {"id": order_id, "price": position.get("gtt_limit"), "moves": 0,
                                "placed": now.strftime("%Y-%m-%d %H:%M:%S"), "reason": reason, "gtt": True}
            if position["day"] == now.date().isoformat() and self.state["day"].get("date") == position["day"]:
                self.state["day"]["stops"] = self.state["day"].get("stops", 0) + 1
            return
        # No order id in Kite's record: close at the GTT's limit and ask for a check at Kite.
        self._closed(position, float(position.get("gtt_limit") or position["stop"]), None, now,
                     reason + ": fill price not read, the GTT's limit is shown. Check the sell in Kite.")

    def _live_sell(self, position: dict, quote: dict | None, now: datetime, reason: str) -> bool:
        retry = self._retry.get(position["id"])
        if retry and retry > now:
            return False
        dropped = self._drop_gtt(position)
        if dropped == "triggered":
            status = None
            with contextlib.suppress(KiteError):
                status = self.desk.gtt_status("live", position["gtt"])
            self._adopt_gtt(position, status, now)
            self._save()
            return True
        if dropped:
            self._retry[position["id"]] = now + timedelta(seconds=EXIT_RETRY_SECONDS)
            self._notify("LIVE sell held", f"{position['tradingsymbol']} ({reason}): its GTT stoploss could not be "
                         f"deleted ({dropped}), so no second sell was sent. Retrying.", "bad",
                         key=f"overnight-gttdrop:{position['id']}")
            return False
        price = self._sell_limit(quote or {})
        if price is None:
            self._retry[position["id"]] = now + timedelta(seconds=EXIT_RETRY_SECONDS)
            self._notify("LIVE sell waiting", f"{position['tradingsymbol']} ({reason}): no buyers or no price "
                         "right now (log in to Kite?). Retrying.", "bad", key=f"overnight-noprice:{position['id']}")
            self._save()
            return False
        raw = {"exchange": position["exchange"], "tradingsymbol": position["tradingsymbol"], "side": "SELL",
               "quantity": position["quantity"], "product": "NRML", "order_type": "LIMIT", "price": price,
               "intent": "close"}
        try:
            placed = self.desk.auto_place(raw, "live", self._source(position))
        except (OrderRejected, KiteError) as exc:
            reasons = " ".join(getattr(exc, "reasons", []) or []) or str(exc)
            self._retry[position["id"]] = now + timedelta(seconds=EXIT_RETRY_SECONDS)
            self._notify("LIVE sell refused", f"{position['tradingsymbol']} ({reason}): {reasons}. Retrying.", "bad",
                         key=f"overnight-sellfail:{position['id']}")
            self._save()
            return False
        self._retry.pop(position["id"], None)
        position["exit"] = {"id": str(placed.get("order_id")), "price": price, "moves": 0,
                            "placed": now.strftime("%Y-%m-%d %H:%M:%S"), "reason": reason}
        self._save()
        return True

    def _check_live(self, now: datetime) -> None:
        """Follow live orders to their fills, and the GTT stoplosses of open live trades."""
        buying = [s for s in (self.state["day"].get("sides") or {}).values() if s.get("state") == "buying"]
        selling = [p for p in self.state["positions"] if p.get("exit")]
        guarded = [p for p in self.state["positions"] if p.get("mode") == "live" and p.get("gtt") and not p.get("exit")]
        if guarded:
            self._check_gtts(guarded, now)
            selling = [p for p in self.state["positions"] if p.get("exit")]
        if not buying and not selling:
            return
        try:
            book = {str(o.get("order_id")): o for o in self._kite().orders()}
        except Exception as exc:  # noqa: BLE001 - Kite or the network; tried again next pass
            self.state["live_error"] = f"{now:%H:%M:%S}: order book not read ({exc})"
            return
        self.state.pop("live_error", None)
        for side in buying:
            self._follow_buy(side, book.get(side["order"]["id"]), now)
        for position in selling:
            self._follow_sell(position, book.get(position["exit"]["id"]), now)

    def _check_gtts(self, positions: list[dict], now: datetime) -> None:
        for position in positions:
            last = _parse_time(position.get("gtt_checked"))
            if last and (now - last).total_seconds() < GTT_POLL_SECONDS:
                continue
            position["gtt_checked"] = now.strftime("%Y-%m-%d %H:%M:%S")
            try:
                status = self.desk.gtt_status("live", position["gtt"])
            except Exception:  # noqa: BLE001 - checked again later
                continue
            state = (status or {}).get("status", "gone")
            if state == "active":
                continue
            if state == "triggered":
                self._notify(f"{position['tradingsymbol']} GTT stoploss fired (LIVE)",
                             f"Kite sent the sell at ₹{position.get('gtt_limit') or position['stop']:.2f}; the desk "
                             "follows it to the fill.", "warn")
                self._adopt_gtt(position, status, now)
            else:
                position["gtt"] = None
                position["gtt_note"] = f"The GTT stoploss is {state} at Kite; the desk watches the stoploss while it runs."
                self._notify(f"{position['tradingsymbol']} lost its GTT stoploss",
                             f"It is {state} at Kite. The desk watches the stoploss only while it runs.", "bad")
            self._save()

    @staticmethod
    def _fill_of(order: dict | None) -> tuple[str, int, float, str]:
        if not order:
            return "", 0, 0.0, ""
        status = str(order.get("status") or "").upper()
        try:
            filled = int(order.get("filled_quantity") or 0)
            average = float(order.get("average_price") or 0)
        except (TypeError, ValueError):
            filled, average = 0, 0.0
        return status, filled, average, str(order.get("status_message") or "")[:200]

    def _follow_buy(self, side: dict, order: dict | None, now: datetime) -> None:
        work = side["order"]
        status, filled, average, message = self._fill_of(order)
        position = work["position"]
        if status == "COMPLETE" or (status in ("CANCELLED", "REJECTED") and filled):
            self._opened(side, position, average or work["price"], filled or position["quantity"], now)
            if status != "COMPLETE":
                self._notify(f"{side['tradingsymbol']} bought in part (LIVE)",
                             f"{filled} of {position['quantity']} filled before the rest was cancelled.", "warn")
            return
        if status in ("CANCELLED", "REJECTED"):
            side.pop("order", None)
            side.update(state="not_filled" if status == "CANCELLED" else "refused",
                        note=("LIVE buy not filled in time, cancelled. No trade today on this side."
                              if status == "CANCELLED" else f"LIVE buy rejected by Kite: {message or 'no reason given'}"))
            self._save()
            self._notify(f"{side['tradingsymbol']} not bought (LIVE)", side["note"], "warn")
            return
        placed = _parse_time(work["placed"]) or now
        late = (now.hour, now.minute) > LAST_ENTRY
        if (now - placed).total_seconds() < ENTRY_WAIT_SECONDS and not late:
            return
        quote = self._quote(side["key"]) or {}
        if work["moves"] < ENTRY_MOVES and not late and quote.get("ask") and float(quote["ask"]) <= self._cap(side):
            price = self._buy_limit(side, quote)
            with contextlib.suppress(Exception):
                self._kite().modify_order(work["id"], order_type="LIMIT", quantity=position["quantity"], price=price)
                work["price"] = price
            work["moves"] += 1
            work["placed"] = now.strftime("%Y-%m-%d %H:%M:%S")
            side["note"] = f"LIVE buy moved to ₹{work['price']:.2f} ({now:%H:%M:%S}), waiting for the fill."
        elif not work.get("cancel_sent"):
            with contextlib.suppress(Exception):
                self._kite().cancel_order(work["id"])
            work["cancel_sent"] = True
            side["note"] = "LIVE buy not filled: cancelling."
        self._save()

    def _follow_sell(self, position: dict, order: dict | None, now: datetime) -> None:
        work = position["exit"]
        status, filled, average, message = self._fill_of(order)
        if status == "COMPLETE" or (status in ("CANCELLED", "REJECTED") and filled >= position["quantity"]):
            self._closed(position, average or float(work.get("price") or 0), (self._quote(position["key"]) or {}).get("ltp"),
                         now, work["reason"])
            return
        if status in ("CANCELLED", "REJECTED"):
            # Part or none sold: what is left is open again, with a new GTT stoploss, and sold again on the next pass
            # when its exit is due.
            if filled:
                position["quantity"] -= filled
                position["lots"] = position["quantity"] // max(int(position.get("lot_size") or 1), 1)
            position.pop("exit", None)
            self._protect(position)
            self._save()
            self._notify(f"{position['tradingsymbol']} sell not complete (LIVE)",
                         f"{message or status}. {position['quantity']} still open"
                         + (" with a GTT stoploss" if position.get("gtt") else "") + ". Retrying when due; press Exit to sell now.",
                         "bad")
            return
        if not status:
            return                              # not in the book yet
        placed = _parse_time(work["placed"]) or now
        if (now - placed).total_seconds() < EXIT_WAIT_SECONDS:
            return
        price = self._sell_limit(self._quote(position["key"]) or {}, work["moves"] + 1)
        if price is not None:
            with contextlib.suppress(Exception):
                self._kite().modify_order(work["id"], order_type="LIMIT", quantity=position["quantity"], price=price)
                work["price"] = price
        work["moves"] += 1
        work["placed"] = now.strftime("%Y-%m-%d %H:%M:%S")
        if work["moves"] == EXIT_ALERT_MOVES:
            self._notify(f"{position['tradingsymbol']} sell NOT filled (LIVE)",
                         f"Moved {EXIT_ALERT_MOVES} times, now ₹{work.get('price') or 0:.2f}. Still trying; check Kite.",
                         "bad")
        self._save()

    # -- the screen -------------------------------------------------------------------------------------------
    def view(self) -> dict:
        positions = []
        for p in self.state["positions"]:
            quote = self._quote(p["key"]) or {}
            ltp = quote.get("ltp")
            positions.append({**p, "mode": p.get("mode", "paper"), "ltp": ltp,
                              "pnl": round((ltp - p["fill"]) * p["quantity"], 2) if ltp else None,
                              "selling": bool(p.get("exit"))})
        closed = [{**c, "mode": c.get("mode", "paper")} for c in self.state["closed"]]

        def summary_of(rows: list[dict]) -> dict:
            wins = [c for c in rows if c["net"] > 0]
            return {"trades": len(rows), "net": round(sum(c["net"] for c in rows), 2),
                    "win_rate": round(len(wins) / len(rows) * 100, 1) if rows else None,
                    "avg_slippage": round(sum(c.get("slippage", 0) for c in rows) / len(rows), 2) if rows else None,
                    "calls_net": round(sum(c["net"] for c in rows if c["side"] == "CE"), 2),
                    "puts_net": round(sum(c["net"] for c in rows if c["side"] == "PE"), 2)}
        summary = summary_of([c for c in closed if c["mode"] == "paper"])
        live_summary = summary_of([c for c in closed if c["mode"] == "live"])
        warning = None
        with contextlib.suppress(Exception):
            cfg = self.desk.settings.all()
            if cfg.get("enforce_trade_window") and (cfg["trade_start"] > self.state["settings"]["rules"]["mark_at"]
                                                    or cfg["trade_end"] < "15:29"):
                warning = (f"Your trade window in Settings ({cfg['trade_start']}–{cfg['trade_end']}) refuses buys outside "
                           f"it, so a jump before {cfg['trade_start']} or after {cfg['trade_end']} is not bought. To follow "
                           "the rules exactly, widen it (Settings → Trade window) to 09:15–15:30.")
        mode = self.state["settings"].get("mode", "paper")
        day = json.loads(json.dumps(self.state["day"]))
        for side in (day.get("sides") or {}).values():
            (side.get("order") or {}).pop("position", None)
        live = {"phrase": LIVE_PHRASE, "problems": self.live_problems(),
                "day_pnl": self.live_day_pnl() if mode == "live" or any(p.get("mode") == "live" for p in self.state["positions"]) else None,
                "error": self.state.get("live_error")}
        return {"name": NAME, "mode": mode, "settings": self.settings(), "window_warning": warning, "today": self.now().date().isoformat(),
                "day": day, "day_error": self.state.get("day_error"), "positions": positions,
                "closed": closed[:100], "summary": summary, "live_summary": live_summary, "live": live,
                "stream": bool(getattr(self.scalper, "stream_live", lambda: False)())}

    # -- the loop ---------------------------------------------------------------------------------------------
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._relisten()
        self._thread = threading.Thread(target=self._run, name="overnight-buy", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            pause = 1.0 if getattr(self.scalper, "stream_live", lambda: False)() else 3.0
            busy = self.state["positions"] or self.state["settings"]["enabled"]
            if busy:
                try:
                    self.step()
                except Exception:  # noqa: BLE001 - logged, tried again
                    logger.exception("%s pass failed", NAME)
            self._stop.wait(pause if busy else 20.0)
