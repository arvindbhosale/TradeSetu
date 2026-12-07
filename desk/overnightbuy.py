"""Overnight Option Buying: buy a Nifty weekly option after a 50% jump and hold it to 9:25 the next morning. Paper only.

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
from .broker import OrderRejected, fees

logger = logging.getLogger(__name__)

NAME = "Overnight Option Buying"
UNDERLYINGS = {"NIFTY": "NSE:NIFTY 50"}
KEEP_CLOSED = 300
MARK_WINDOW_MIN = 15          # 9:20 marks may be made until 9:35 (the desk started late); after that the day is missed
LAST_ENTRY = (15, 29)
EXIT_RETRY_SECONDS = 10

DEFAULT_RULES = {"target_price": 62.5, "low": 50.0, "high": 75.0, "rise_pct": 50.0, "stop_pct": 50.0,
                 "mark_at": "09:20", "exit_at": "09:25", "vix_rise_pct": 5.0}
DEFAULTS = {"enabled": False, "lots": 1, "underlying": "NIFTY", "skip_vix_rise": True, "skip_before_expiry": True,
            "one_stop_a_day": False, "rules": dict(DEFAULT_RULES)}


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
            if "mode" in raw and raw["mode"] != "paper":
                raise ValueError(f"{NAME} trades on paper only for now.")
            if "rules" in raw:
                out["rules"] = check_rules({**out["rules"], **(raw["rules"] or {})})
            self.state["settings"] = out
            self._save()
        return self.settings()

    def claimed(self, instrument: str, source: str, mode: str) -> int:
        """Signed quantity of ``instrument`` our open paper trades other than ``source`` hold (the desk's order check)."""
        if mode != "paper":
            return 0
        return sum(int(p.get("quantity") or 0) for p in list(self.state.get("positions") or [])
                   if p.get("key") == instrument and self._source(p) != source)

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
            if side.get("state") == "waiting":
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
            for position in list(self.state["positions"]):
                quote = self._quote(position["key"])
                ltp = quote.get("ltp") if quote else None
                if position["day"] < today:
                    if hm >= exit_at:
                        late = hm > _add(exit_at, 5)
                        self._sell(position, quote, now, f"{rules['exit_at']} next-day exit" + (" (late: the desk was off)" if late else ""))
                    elif ltp and ltp <= position["stop"]:
                        self._sell(position, quote, now, "Stoploss next morning" + (" (opened below it)" if hm < (9, 16) else ""))
                elif ltp and ltp <= position["stop"] and self._sell(position, quote, now, "Stoploss same day") \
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

    def _buy(self, kind: str, side: dict, quote: dict, now: datetime) -> None:
        settings = self.state["settings"]
        price = float(quote.get("ask") or quote["ltp"])
        quantity = int(side["lot_size"]) * int(settings["lots"])
        position = {"id": uuid.uuid4().hex[:10], "side": kind, "key": side["key"], "tradingsymbol": side["tradingsymbol"],
                    "exchange": side["exchange"], "expiry": side["expiry"], "quantity": quantity, "lots": settings["lots"],
                    "price_at_mark": side["price_at_mark"], "trigger": side["trigger"], "ltp_at_trigger": quote["ltp"],
                    "day": now.date().isoformat(), "bought_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                    "price_source": quote.get("source")}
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
        fill = float(placed.get("fill_price") or price)
        stop = round(fill * (1 - settings["rules"]["stop_pct"] / 100), 2)
        position.update(fill=fill, stop=stop, slippage=round(fill - side["trigger"], 2),
                        buy_charges=round(fees("BUY", quantity, fill, "NRML", side["exchange"], side["tradingsymbol"]).total, 2))
        self.state["positions"].append(position)
        side.update(state="bought", note=f"Bought at ₹{fill:.2f} ({now:%H:%M:%S}); stoploss ₹{stop:.2f}.", position=position["id"])
        self._save()
        self._relisten()
        self._notify(f"bought {side['tradingsymbol']}",
                     f"₹{fill:.2f} (trigger ₹{side['trigger']:.2f}); stoploss ₹{stop:.2f}; sold at "
                     f"{settings['rules']['exit_at']} next trading day. Paper.", "good")

    def _sell(self, position: dict, quote: dict | None, now: datetime, reason: str) -> bool:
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
        exit_price = float(placed.get("fill_price") or price)
        sell_charges = fees("SELL", position["quantity"], exit_price, "NRML", position["exchange"], position["tradingsymbol"]).total
        gross = (exit_price - position["fill"]) * position["quantity"]
        charges = position.get("buy_charges", 0) + sell_charges
        closed = {**position, "exit_price": exit_price, "sold_at": now.strftime("%Y-%m-%d %H:%M:%S"), "reason": reason,
                  "ltp_at_exit": quote["ltp"], "gross": round(gross, 2), "charges": round(charges, 2),
                  "net": round(gross - charges, 2)}
        self.state["positions"] = [p for p in self.state["positions"] if p["id"] != position["id"]]
        self.state["closed"] = ([closed] + self.state["closed"])[:KEEP_CLOSED]
        self._save()
        self._relisten()
        self._notify(f"sold {position['tradingsymbol']}", f"{reason}: ₹{exit_price:.2f} (bought ₹{position['fill']:.2f}); "
                     f"net ₹{closed['net']:,.0f} after charges. Paper.", "good" if closed["net"] > 0 else "warn")
        return True

    def exit_now(self, position_id: str) -> dict:
        """Sell one of our paper trades now (you pressed Exit)."""
        with self._lock:
            position = next((p for p in self.state["positions"] if p["id"] == position_id), None)
            if not position:
                raise ValueError("That trade is not open.")
            if not self._sell(position, self._quote(position["key"]), self.now(), "You pressed Exit"):
                raise ValueError("Not sold: no price or the order was refused (see alerts).")
        return self.view()

    # -- the screen -------------------------------------------------------------------------------------------
    def view(self) -> dict:
        positions = []
        for p in self.state["positions"]:
            quote = self._quote(p["key"]) or {}
            ltp = quote.get("ltp")
            positions.append({**p, "ltp": ltp, "pnl": round((ltp - p["fill"]) * p["quantity"], 2) if ltp else None})
        closed = self.state["closed"]
        wins = [c for c in closed if c["net"] > 0]
        summary = {"trades": len(closed), "net": round(sum(c["net"] for c in closed), 2),
                   "win_rate": round(len(wins) / len(closed) * 100, 1) if closed else None,
                   "avg_slippage": round(sum(c.get("slippage", 0) for c in closed) / len(closed), 2) if closed else None,
                   "calls_net": round(sum(c["net"] for c in closed if c["side"] == "CE"), 2),
                   "puts_net": round(sum(c["net"] for c in closed if c["side"] == "PE"), 2)}
        warning = None
        with contextlib.suppress(Exception):
            cfg = self.desk.settings.all()
            if cfg.get("enforce_trade_window") and (cfg["trade_start"] > self.state["settings"]["rules"]["mark_at"]
                                                    or cfg["trade_end"] < "15:29"):
                warning = (f"Your trade window in Settings ({cfg['trade_start']}–{cfg['trade_end']}) refuses buys outside "
                           f"it, so a jump before {cfg['trade_start']} or after {cfg['trade_end']} is not bought. To follow "
                           "the rules exactly, widen it (Settings → Trade window) to 09:15–15:30.")
        return {"name": NAME, "mode": "paper", "settings": self.settings(), "window_warning": warning, "today": self.now().date().isoformat(),
                "day": self.state["day"], "day_error": self.state.get("day_error"), "positions": positions,
                "closed": closed[:100], "summary": summary,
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
