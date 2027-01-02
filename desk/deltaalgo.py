"""Crypto algos on Delta Exchange India: one strategy trading one perpetual future (BTCUSD, ETHUSD, ...), around the
clock, paper or live.

- **Direction.** Buy only (long while the strategy says buy), Sell only (short while it says sell, that is, while it
  is out), or Both (long on buy, short on sell: always in the market after the first signal).
- **Fresh signals only.** A position is opened only on the candle where the signal changes; a new or restarted algo
  waits for the next change, and a change missed while the app was off is not taken late. An exit signal closes the
  position whenever it is seen.
- **Size.** The budget is the margin in rupees. Contracts = budget ÷ Delta's rupee rate × leverage ÷ (coins per
  contract × price), rounded down. A budget too small for one contract is reported, not rounded up.
- **Stoploss and target** are % of the entry price (with 10x leverage a 1% move is 10% of the margin). Live, they are
  placed on Delta as the position's bracket, so Delta closes the position even with the app off; the app also watches
  the mark price and closes the position itself if Delta's bracket could not be placed. Paper checks the mark price.
- **Daily loss limit** (₹, per algo, the IST calendar day): once the day's booked loss reaches it, the algo closes its
  position and takes no new trade until midnight.
- **Live safety.** Live needs Settings → Trading rules → Allow live orders on, the Delta key, and the typed arming phrase. Delta nets every
  position in a contract, so only one live algo may trade a contract, and nothing else should trade it by hand: the
  algo compares its position with Delta's on every check, and stops if they differ.

Paper fills at the mark price and pays Delta's taker fee plus 18% GST. Funding payments are not simulated.

**Options instead of the future** (``instrument`` "option"): the signal still comes from the perpetual's candles, but a
Buy signal buys a call and a Sell signal buys a put (options are only bought here, never written). The option is the
nearest expiry at least ``option_min_hours`` away, at the ATM strike or ``option_offset`` strikes out of the money.
Contracts = budget ÷ rupee rate ÷ (premium × coins per contract): the whole budget is the most it can lose. Stoploss
and target are % of the premium. Live orders are limit orders at the best ask (buying) or bid (selling) that fill at
once or cancel, because option books are thin. A held option is sold an hour before it expires.
"""
from __future__ import annotations

import contextlib
import json
import logging
import math
import secrets
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import pandas as pd

from . import algoratios, data, market
from .delta import RESOLUTIONS, DeltaClient, DeltaError, _num, round_tick
from .settings import home
from .strategies import FUTURES_ONLY

logger = logging.getLogger(__name__)

GST = 0.18
MAX_LEVERAGE = 50                      # the app's own ceiling, whatever the contract allows
MAX_TRADES = 200
DIRECTIONS = {"long": "Buy only", "short": "Sell (short) only", "both": "Buy and sell (short)"}


class DeltaAlgoError(ValueError):
    pass


def arm_phrase(name: str) -> str:
    return f"ARM LIVE {' '.join(name.upper().split())}"


_BLANK = {
    "enabled": False, "position": 0, "entry_price": 0.0, "entry_at": None, "entry_fee_usd": 0.0, "stop": None,
    "target": None, "bracket": False, "last_bar": None, "last_signal": None, "next_check": 0.0, "status": "Stopped",
    "log": [], "trades": [], "realised_usd": 0.0, "day": None, "day_usd": 0.0, "day_stopped": None,
    "exit_requested": False, "blocked": None, "leverage_set": None, "since_us": 0,
    "instrument": "future", "option_offset": 0, "option_min_hours": 12, "held": None, "spot": None,
    "backtest": None, "rules_changed": None,
}
OPTION_EXIT_HOURS = 1.0                # sell a held option this long before it expires


class DeltaAlgos:
    def __init__(self, settings, library, notifier=None, path: Path | None = None,
                 client_factory: Callable[[dict], DeltaClient] | None = None,
                 now: Callable[[], datetime] = market.now_ist):
        self.settings, self.library, self.notifier = settings, library, notifier
        self.path = path or home() / "delta_algos.json"
        self._now = now
        self.gate = lambda: None                # Settings → Features: why nothing new may be opened now, or None
        self.pnl_log = None                    # algopnl.AlgoPnl, set by the server: each algo's P&L by the day
        self._mark: dict[str, tuple] = {}      # the last price read for an algo, its contract's size, the option priced
        self._factory = client_factory or (lambda cfg: DeltaClient(cfg.get("api_key", ""), cfg.get("api_secret", ""),
                                                                    bool(cfg.get("testnet"))))
        self._client: tuple[tuple, DeltaClient] | None = None
        self._lock = threading.RLock()
        self._algos: dict[str, dict] = {}
        with contextlib.suppress(OSError, json.JSONDecodeError):
            stored = json.loads(self.path.read_text(encoding="utf-8"))
            for algo in stored if isinstance(stored, list) else []:
                if isinstance(algo, dict) and "id" in algo:
                    self._algos[algo["id"]] = {**json.loads(json.dumps(_BLANK)), **algo}

    # -- plumbing ---------------------------------------------------------------------------------

    def client(self) -> DeltaClient:
        cfg = self.settings.get("delta_exchange")
        key = (cfg.get("api_key", ""), cfg.get("api_secret", ""), bool(cfg.get("testnet")))
        if self._client is None or self._client[0] != key:
            self._client = (key, self._factory(cfg))
        return self._client[1]

    def rate(self) -> float:
        return float(self.settings.get("delta_exchange").get("inr_rate") or 85.0)

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(list(self._algos.values()), indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def _log(self, algo: dict, message: str) -> None:
        if algo["log"] and algo["log"][-1]["message"] == message:
            return
        algo["log"].append({"time_ist": self._now().strftime("%Y-%m-%d %H:%M"), "message": message})
        del algo["log"][:-80]
        logger.info("delta algo %s: %s", algo["name"], message)

    def _notify(self, title: str, body: str, level: str = "info", key: str | None = None) -> None:
        if self.notifier is not None:
            with contextlib.suppress(Exception):
                self.notifier.notify(title, body, level, key=key)

    def get(self, algo_id: str) -> dict:
        if algo_id not in self._algos:
            raise DeltaAlgoError("no such algo")
        return self._algos[algo_id]

    def list(self) -> list[dict]:
        rate = self.rate()
        with self._lock:
            out = json.loads(json.dumps(sorted(self._algos.values(), key=lambda a: a["created"])))
        for algo in out:
            algo["realised_inr"] = round(algo["realised_usd"] * rate, 2)
            algo["day_inr"] = round(algo["day_usd"] * rate, 2)
            for trade in algo["trades"]:
                trade["pnl_inr"] = round(trade["pnl_usd"] * rate, 2)
        return out

    def live_names(self) -> list[str]:
        with self._lock:
            return [f"Delta {a['name']}" for a in self._algos.values() if a["enabled"] and a["mode"] == "live"]

    # -- create, change, remove ---------------------------------------------------------------------

    def _config(self, raw: dict, own_id: str | None = None) -> dict:
        name = " ".join(str(raw.get("name", "")).split())
        if not 1 <= len(name) <= 40 or not all(c.isalnum() or c in " -_&." for c in name):
            raise DeltaAlgoError("Give the algo a name of up to 40 letters, digits or spaces.")
        symbol = str(raw.get("symbol", "")).strip().upper()
        if not symbol.isalnum() or not 3 <= len(symbol) <= 20:
            raise DeltaAlgoError("Pick a Delta perpetual future, such as BTCUSD.")
        try:
            strategy = self.library.strategy(str(raw.get("strategy", "")))
        except ValueError:
            raise DeltaAlgoError("Unknown strategy.") from None
        if strategy.key == "buy_hold":
            raise DeltaAlgoError("Buy and hold never changes position; there is nothing to automate.")
        if strategy.levels is not None:
            raise DeltaAlgoError(f"{strategy.name} {FUTURES_ONLY}")
        if strategy.engine is not None:
            raise DeltaAlgoError(f"{strategy.name} trades at its own price levels and runs in stock algos only.")
        try:
            params = strategy.resolve(raw.get("strategy_params"))
        except ValueError as exc:
            raise DeltaAlgoError(str(exc)) from None
        interval = str(raw.get("interval", "15m"))
        if interval not in RESOLUTIONS:
            raise DeltaAlgoError(f"Candle size must be one of {', '.join(RESOLUTIONS)}.")
        direction = str(raw.get("direction", "long"))
        if direction not in DIRECTIONS:
            raise DeltaAlgoError("Direction must be Buy only, Sell only, or Buy and sell.")
        mode = raw.get("mode", "paper")
        if mode not in ("paper", "live"):
            raise DeltaAlgoError("Mode must be paper or live.")
        budget = _number(raw.get("budget"), "Budget (margin, ₹)", 100, 1e8)
        leverage = _number(raw.get("leverage", 5), "Leverage", 1, MAX_LEVERAGE)
        if leverage != int(leverage):
            raise DeltaAlgoError("Leverage must be a whole number.")
        instrument = str(raw.get("instrument") or "future")
        if instrument not in ("future", "option"):
            raise DeltaAlgoError("Trade must be the future or options.")
        option = instrument == "option"
        stop = _number(raw.get("stop_loss_pct") or 0, "Stoploss %", 0, 90 if option else 50)
        target = _number(raw.get("target_pct") or 0, "Target %", 0, 1000 if option else 500)
        day_limit = _number(raw.get("day_loss_limit") or 0, "Daily loss limit (₹)", 0, 1e8)
        offset = _number(raw.get("option_offset") or 0, "Strikes from ATM", -3, 3) if option else 0
        min_hours = _number(raw.get("option_min_hours") or 12, "Hours to expiry at least", 2, 24 * 30) if option else 12
        if option and offset != int(offset):
            raise DeltaAlgoError("Strikes from ATM must be a whole number.")
        if option and symbol not in ("BTCUSD", "ETHUSD"):
            raise DeltaAlgoError("Delta has options on BTC and ETH: pick BTCUSD or ETHUSD for the signal.")
        if not option and stop and leverage * stop >= 100:
            raise DeltaAlgoError(f"A {stop:g}% stoploss at {leverage:g}x leverage loses the whole margin before it "
                                 f"triggers: Delta would liquidate first. Lower the stoploss or the leverage.")
        if mode == "live":
            for other in self._algos.values():
                if (other["id"] != own_id and other["mode"] == "live" and other["symbol"] == symbol
                        and not option and other.get("instrument", "future") == "future"):
                    raise DeltaAlgoError(f"The live algo “{other['name']}” already trades {symbol}. Delta keeps one "
                                         f"position per contract, so two live algos on it would trade each other's.")
        return {"name": name, "symbol": symbol, "strategy": strategy.key, "strategy_name": strategy.name,
                "params": params, "interval": interval, "direction": direction, "mode": mode, "budget": budget,
                "leverage": int(leverage), "stop_loss_pct": stop, "target_pct": target, "day_loss_limit": day_limit,
                "instrument": instrument, "option_offset": int(offset), "option_min_hours": min_hours}

    def create(self, raw: dict) -> dict:
        with self._lock:
            cfg = self._config(raw)
            if any(a["name"].lower() == cfg["name"].lower() for a in self._algos.values()):
                raise DeltaAlgoError("An algo with that name already exists.")
            algo = {**json.loads(json.dumps(_BLANK)), **cfg, "id": secrets.token_hex(6),
                    "created": self._now().isoformat(timespec="seconds"),
                    "backtest": algoratios.snapshot(raw.get("backtest"))}
            self._algos[algo["id"]] = algo
            self._log(algo, f"Created: {self._summary(algo)}.")
            self._save()
            return json.loads(json.dumps(algo))

    def update(self, algo_id: str, raw: dict) -> dict:
        with self._lock:
            algo = self.get(algo_id)
            cfg = self._config(raw, own_id=algo_id)
            if algo["position"] and (cfg["symbol"] != algo["symbol"] or cfg["mode"] != algo["mode"]
                                     or cfg["instrument"] != algo.get("instrument", "future")):
                raise DeltaAlgoError("Close the position before changing the contract or the mode.")
            if algo["enabled"] and algo["mode"] == "live":
                raise DeltaAlgoError("Stop the live algo before editing it.")
            if any(a["id"] != algo_id and a["name"].lower() == cfg["name"].lower() for a in self._algos.values()):
                raise DeltaAlgoError("An algo with that name already exists.")
            algoratios.mark_edit(algo, [k for k in cfg if cfg[k] != algo.get(k)], self._now())
            algo.update(cfg)
            if algo["position"]:
                self._set_levels(algo)
                algo["bracket"] = False          # placed again with the new levels on the next check
            self._log(algo, f"Changed: {self._summary(algo)}.")
            self._save()
            return json.loads(json.dumps(algo))

    @staticmethod
    def _summary(algo: dict) -> str:
        if algo.get("instrument") == "option":
            where = "ATM" if not algo["option_offset"] else f"{abs(algo['option_offset'])} strike(s) {'out of' if algo['option_offset'] > 0 else 'in'} the money"
            parts = [f"{algo['strategy_name']} on {algo['symbol']} {algo['interval']}",
                     f"buys {where} {'calls' if algo['direction'] == 'long' else 'puts' if algo['direction'] == 'short' else 'calls and puts'}",
                     f"₹{algo['budget']:,.0f} a trade"]
        else:
            parts = [f"{algo['strategy_name']} on {algo['symbol']} {algo['interval']}", DIRECTIONS[algo["direction"]],
                     f"₹{algo['budget']:,.0f} margin at {algo['leverage']}x"]
        if algo["stop_loss_pct"]:
            parts.append(f"stoploss {algo['stop_loss_pct']:g}%")
        if algo["target_pct"]:
            parts.append(f"target {algo['target_pct']:g}%")
        if algo["day_loss_limit"]:
            parts.append(f"daily loss limit ₹{algo['day_loss_limit']:,.0f}")
        return ", ".join(parts) + f", {algo['mode']}"

    def set_enabled(self, algo_id: str, enabled: bool, phrase: str = "") -> dict:
        with self._lock:
            algo = self.get(algo_id)
            if enabled and self.gate():
                raise DeltaAlgoError(self.gate())
            if enabled and algo["mode"] == "live":
                if " ".join(str(phrase).upper().split()) != arm_phrase(algo["name"]):
                    raise DeltaAlgoError(f'Type "{arm_phrase(algo["name"])}" to let this algo place live orders.')
                if not self.settings.get("live_enabled"):
                    raise DeltaAlgoError("Live orders are switched off in Settings.")
                if not self.client().has_keys:
                    raise DeltaAlgoError("Save the Delta API key and secret in Settings first.")
            if enabled:
                try:
                    self.library.strategy(algo["strategy"])
                except ValueError:
                    raise DeltaAlgoError(f"The strategy “{algo['strategy_name']}” no longer exists.") from None
            algo.update(enabled=bool(enabled), exit_requested=False, blocked=None, next_check=0.0,
                        status="Running" if enabled else "Stopped")
            if enabled and not algo["position"]:
                algo.update(last_signal=None, last_bar=None)     # waits for a new signal, nothing carried over
            self._log(algo, "Started: waits for a new signal." if enabled and not algo["position"] else
                      "Started." if enabled else "Stopped." + (" It still holds its position: Exit closes it."
                                                               if algo["position"] else ""))
            self._save()
            return json.loads(json.dumps(algo))

    def delete(self, algo_id: str) -> None:
        with self._lock:
            algo = self.get(algo_id)
            if algo["position"]:
                raise DeltaAlgoError("The algo holds a position. Exit it first.")
            del self._algos[algo_id]
            self._save()

    def request_exit(self, algo_id: str) -> dict:
        with self._lock:
            algo = self.get(algo_id)
            if not algo["position"]:
                algo.update(enabled=False, status="Stopped")
                self._log(algo, "Exit pressed with nothing held: stopped.")
                self._save()
                return json.loads(json.dumps(algo))
            algo["exit_requested"] = True
            self._log(algo, "Exit pressed: closing the position.")
        return self.evaluate(algo_id)["algo"]

    def forget_position(self, algo_id: str) -> dict:
        """Paper only: drop a position without trading (a live one follows Delta)."""
        with self._lock:
            algo = self.get(algo_id)
            if algo["mode"] == "live":
                raise DeltaAlgoError("A live algo's position is Delta's. Use Exit to close it.")
            algo.update(position=0, entry_price=0.0, stop=None, target=None, bracket=False, exit_requested=False)
            self._log(algo, "Paper position cleared without a trade.")
            self._save()
            return json.loads(json.dumps(algo))

    # -- running ------------------------------------------------------------------------------------

    def tick(self) -> None:
        with self._lock:
            due = [a["id"] for a in self._algos.values() if a["enabled"] or a["exit_requested"]]
        for algo_id in due:
            try:
                self.evaluate(algo_id)
            except Exception as exc:  # noqa: BLE001 - one algo's failure must not stop the others
                logger.exception("delta algo %s failed", algo_id)
                name = self._algos.get(algo_id, {}).get("name", algo_id)
                self._notify(f"Crypto algo “{name}” hit an error", f"{type(exc).__name__}: {exc}", "bad",
                             key=f"delta-error:{algo_id}:{self._now():%Y-%m-%d %H}")

    def evaluate(self, algo_id: str, force: bool = False) -> dict:
        with self._lock:
            algo = self.get(algo_id)
            try:
                status = self._step(algo, force)
            except (DeltaError, DeltaAlgoError) as exc:
                status = f"Blocked: {exc}"
                self._log(algo, str(exc))
            if status.startswith("Blocked") and status != algo["status"]:
                self._notify(f"Crypto algo “{algo['name']}” is blocked", status, "bad",
                             key=f"delta-blocked:{algo['id']}:{status}")
            algo["status"] = status
            self._record(algo)
            self._save()
            return {"status": status, "algo": json.loads(json.dumps(algo))}

    def _step(self, algo: dict, force: bool) -> str:
        now = self._now()
        live = algo["mode"] == "live"
        client = self.client()
        if live and not self.settings.get("live_enabled") and not algo["position"]:
            return "Blocked: live orders are off in Settings"
        option = algo.get("instrument") == "option"
        signal_product = client.product(algo["symbol"])
        if signal_product["contract_type"] and signal_product["contract_type"] != "perpetual_futures":
            raise DeltaAlgoError(f"{algo['symbol']} is not a perpetual future.")
        spot = client.price(algo["symbol"])
        product, price = signal_product, spot
        if option and algo.get("held"):
            product, price = client.product(algo["held"]), self._option_exit_price(client, algo["held"], live)
            algo["spot"] = spot
        self._roll_day(algo, now)
        self._mark[algo["id"]] = (price, product["contract_value"], algo.get("held"))

        if live and not self._sync(algo, client, product, price):
            return f"Blocked: {algo['blocked']}"

        if algo["exit_requested"]:
            if algo["position"]:
                self._close(algo, client, product, price, "Exit pressed")
            if not algo["position"]:
                algo.update(enabled=False, exit_requested=False)
                self._log(algo, "Flat after the exit request: stopped.")
                return "Stopped"
            return "Closing"

        if algo["position"]:
            if live and not algo["bracket"]:
                self._place_bracket(algo, client, product)
            hit = self._level_hit(algo, price)
            if not hit and option and algo.get("held"):
                from .deltaoptions import hours_to, parse_symbol
                if hours_to(parse_symbol(algo["held"])["expiry"], now.timestamp()) < OPTION_EXIT_HOURS:
                    hit = "the option expires within the hour"
            if hit:
                self._close(algo, client, product, price, hit)

        limit = algo["day_loss_limit"]
        if limit and algo["day_usd"] * self.rate() <= -limit and algo["day_stopped"] != now.strftime("%Y-%m-%d"):
            algo["day_stopped"] = now.strftime("%Y-%m-%d")
            self._log(algo, f"Daily loss limit ₹{limit:,.0f} reached: no new trades until midnight.")
            if algo["position"]:
                self._close(algo, client, product, price, "daily loss limit")

        if not algo["enabled"]:
            return "Stopped"
        if not force and now.timestamp() < algo["next_check"]:
            return algo["status"] if algo["status"].startswith("Running") else self._running(algo)

        minutes = RESOLUTIONS[algo["interval"]]
        naive = now.replace(tzinfo=None)
        need = min(2000, max(300, data.live_bars_needed(algo["params"]) + 5))
        bars = client.candles(algo["symbol"], algo["interval"], need, now=now.timestamp())
        bars = bars[bars.index + pd.Timedelta(minutes=minutes) <= naive]        # finished candles only
        if len(bars) < 30:
            algo["next_check"] = now.timestamp() + 60
            raise DeltaAlgoError(f"Delta gave only {len(bars)} finished {algo['interval']} candles.")
        stamp = bars.index[-1]
        age = (naive - (stamp + pd.Timedelta(minutes=minutes))).total_seconds() / 60
        if age > max(2 * minutes, 5):
            algo["next_check"] = now.timestamp() + 60
            raise DeltaAlgoError(f"The newest finished candle is {age:.0f} minutes old: not trading on stale data.")
        # The next candle finishes at stamp + 2 candles; look a little after it.
        algo["next_check"] = (pd.Timestamp(stamp + pd.Timedelta(minutes=2 * minutes)) - IST_NAIVE_OFFSET
                              ).timestamp() + 5
        bar = stamp.strftime("%Y-%m-%d %H:%M")
        if algo["last_bar"] == bar and not force:
            return self._running(algo)
        strategy = self.library.strategy(algo["strategy"])
        try:
            held = strategy.signal(bars, algo["params"])
        except ValueError as exc:
            raise DeltaAlgoError(f"Strategy error: {exc}") from None
        two_sided = bool(held.attrs.get("two_sided"))
        now_target, before = int(held.iloc[-1]), int(held.iloc[-2])
        first = algo["last_bar"] is None
        algo["last_bar"] = bar
        close = float(bars["Close"].iloc[-1])
        want = _wanted(algo["direction"], now_target, two_sided)
        algo["last_signal"] = {"bar": bar, "target": now_target, "want": want, "close": close}
        side = _sign(algo["position"])

        if side and want != side:
            self._close(algo, client, product, price, f"{bar} signal")
            side = _sign(algo["position"])
        fresh = now_target != before                    # the signal starts on the newest finished candle
        if want and side != want:
            if algo["position"]:
                return self._running(algo)                      # the close has not gone through yet
            if not fresh:
                if first:
                    self._log(algo, f"{bar}: the strategy already says {_word(want)}. Waiting for a new signal.")
                return self._running(algo)
            if self.gate():
                self._log(algo, f"{bar}: {_word(want)} signal not taken: Crypto is being switched off in Settings.")
                return self._running(algo)
            if self.settings.get("kill_switch"):
                self._log(algo, f"{bar}: {_word(want)} signal not taken: the kill switch is on.")
                return "Blocked: kill switch is on"
            if algo["day_stopped"] == now.strftime("%Y-%m-%d"):
                self._log(algo, f"{bar}: {_word(want)} signal not taken: the daily loss limit was reached.")
                return self._running(algo)
            if live and not self.settings.get("live_enabled"):
                return "Blocked: live orders are off in Settings"
            self._open(algo, client, product, price, want, f"{bar} signal")
        return self._running(algo)

    def _record(self, algo: dict) -> None:
        """The algo's P&L in dollars since it was created, booked and open: the last figure of its day so far."""
        mark = self._mark.pop(algo["id"], None)
        if self.pnl_log is None or mark is None:           # no price this time: nothing new to say
            return
        price, contract_value, priced = mark
        if algo.get("held") != priced:                     # an option bought just now: that price was the future's
            price = algo["entry_price"]
        total = algo["realised_usd"]
        if algo["position"]:
            total += (price - algo["entry_price"]) * _held_side(algo) * abs(algo["position"]) * contract_value
        self.pnl_log.ran(f"delta:{algo['id']}", algo["mode"], algo["budget"], total)

    def _running(self, algo: dict) -> str:
        if not algo["position"]:
            return "Running: flat"
        word = "long" if algo["position"] > 0 else "short"
        return f"Running: {word} {abs(algo['position'])} contract{'s' if abs(algo['position']) != 1 else ''}"

    def _roll_day(self, algo: dict, now: datetime) -> None:
        today = now.strftime("%Y-%m-%d")
        if algo["day"] != today:
            algo.update(day=today, day_usd=0.0)

    # -- levels ------------------------------------------------------------------------------------------

    def _set_levels(self, algo: dict, tick: float | None = None) -> None:
        entry, side = algo["entry_price"], _held_side(algo)
        stop = entry * (1 - side * algo["stop_loss_pct"] / 100) if algo["stop_loss_pct"] else None
        target = entry * (1 + side * algo["target_pct"] / 100) if algo["target_pct"] else None
        if tick:
            stop = round_tick(stop, tick) if stop else None
            target = round_tick(target, tick) if target else None
        algo["stop"], algo["target"] = stop, target

    @staticmethod
    def _level_hit(algo: dict, price: float) -> str | None:
        side = _held_side(algo)
        if algo["stop"] and (price - algo["stop"]) * side <= 0:
            return f"stoploss {algo['stop']:,.4g} (entry {algo['entry_price']:,.4g}), price {price:,.4g}"
        if algo["target"] and (price - algo["target"]) * side >= 0:
            return f"target {algo['target']:,.4g} (entry {algo['entry_price']:,.4g}), price {price:,.4g}"
        return None

    def _place_bracket(self, algo: dict, client: DeltaClient, product: dict) -> None:
        if not (algo["stop"] or algo["target"]):
            algo["bracket"] = True
            return
        try:
            client.bracket(product["id"], algo["stop"], algo["target"])
            algo["bracket"] = True
            self._log(algo, "Stoploss/target placed on Delta.")
        except DeltaError as exc:
            self._log(algo, f"Delta did not take the stoploss/target ({exc}). The app watches the price instead "
                            f"while it runs, and tries again.")
            self._notify(f"Crypto algo “{algo['name']}”: stoploss not on Delta", str(exc), "bad",
                         key=f"delta-bracket:{algo['id']}:{self._now():%Y-%m-%d %H}")

    # -- orders ------------------------------------------------------------------------------------------

    def _contracts(self, algo: dict, product: dict, price: float) -> int:
        usd = algo["budget"] / self.rate() * algo["leverage"]
        return int(math.floor(usd / (product["contract_value"] * price) + 1e-9))

    def _open(self, algo: dict, client: DeltaClient, product: dict, price: float, side: int, reason: str) -> None:
        if algo.get("instrument") == "option":
            self._open_option(algo, client, product, price, side, reason)
            return
        leverage = min(algo["leverage"], product["max_leverage"])
        n = self._contracts({**algo, "leverage": leverage}, product, price)
        if n < 1:
            one = product["contract_value"] * price / leverage * self.rate()
            raise DeltaAlgoError(f"The budget is below one contract's margin (about ₹{one:,.0f} at {leverage}x). "
                                 f"Raise the budget or the leverage.")
        word = "Buy" if side > 0 else "Sell (short)"
        if algo["mode"] == "paper":
            fee = n * product["contract_value"] * price * product["taker_fee"] * (1 + GST)
            algo.update(position=side * n, entry_price=price, entry_fee_usd=fee,
                        entry_at=self._now().strftime("%Y-%m-%d %H:%M"))
            self._set_levels(algo)
            self._book_fee(algo, fee)
            self._log(algo, f"{word} {n} contract{'s' * (n != 1)} at {price:,.4g} (paper): {reason}.")
            return
        if algo["leverage_set"] != leverage:
            client.set_leverage(product["id"], leverage)
            algo["leverage_set"] = leverage
        start_us = int(self._now().timestamp() * 1_000_000)
        order = client.market_order(product["id"], "buy" if side > 0 else "sell", n, f"ts{algo['id']}{int(start_us / 1e6)}")
        pos = client.position(product["id"])
        if pos["size"] != side * n:
            algo["blocked"] = (f"After the {word.lower()} order Delta shows {pos['size']} contracts, not {side * n}. "
                               f"Check the position on Delta.")
            algo["enabled"] = False
            self._log(algo, algo["blocked"])
            raise DeltaAlgoError(algo["blocked"])
        entry = pos["entry_price"] or order["average_price"] or price
        fee = n * product["contract_value"] * entry * product["taker_fee"] * (1 + GST)
        algo.update(position=pos["size"], entry_price=entry, entry_fee_usd=fee, since_us=start_us, bracket=False,
                    entry_at=self._now().strftime("%Y-%m-%d %H:%M"))
        self._set_levels(algo, product["tick_size"])
        self._book_fee(algo, fee)
        self._log(algo, f"{word} {n} contract{'s' * (n != 1)} at {entry:,.4g} on Delta: {reason}.")
        self._notify(f"Crypto algo “{algo['name']}”", f"{word} {n} {algo['symbol']} at {entry:,.4g}", "info")
        self._place_bracket(algo, client, product)

    def _close(self, algo: dict, client: DeltaClient, product: dict, price: float, reason: str) -> None:
        if algo.get("instrument") == "option" and algo.get("held"):
            self._close_option(algo, client, product, price, reason)
            return
        n, side = abs(algo["position"]), _sign(algo["position"])
        if algo["mode"] == "paper":
            self._booked(algo, product, price, reason)
            return
        order = client.market_order(product["id"], "sell" if side > 0 else "buy", n,
                                    f"tx{algo['id']}{int(self._now().timestamp())}", reduce_only=True)
        pos = client.position(product["id"])
        if pos["size"]:
            raise DeltaAlgoError(f"The closing order went to Delta, but Delta still shows {pos['size']} contracts. "
                                 f"It is tried again on the next check.")
        with contextlib.suppress(DeltaError):
            client.cancel_stops(product["id"])
        fill = None
        with contextlib.suppress(DeltaError):
            fill = client.last_fill(product["id"], algo["since_us"])
        exit_price = order["average_price"] or (fill or {}).get("price") or price
        self._booked(algo, product, exit_price, reason)
        self._notify(f"Crypto algo “{algo['name']}”", f"Closed {n} {algo['symbol']} at {exit_price:,.4g}: {reason}",
                     "info")

    # -- options ------------------------------------------------------------------------------------------

    def _option_fee(self, algo: dict, product: dict, premium: float, contracts: int) -> float:
        from .deltaoptions import fee_usd
        taker = product.get("taker_fee")
        return fee_usd(algo.get("spot") or premium, premium, contracts * product["contract_value"],
                       taker if taker and taker < 0.0005 else None, product.get("premium_fee_cap"))

    @staticmethod
    def _option_exit_price(client: DeltaClient, symbol: str, live: bool) -> float:
        """What selling the held option would get: the best bid, else the mark price."""
        raw = client.ticker(symbol)
        bid = _num((raw.get("quotes") or {}).get("best_bid"))
        mark = _num(raw.get("mark_price"))
        price = bid or mark
        if not price:
            raise DeltaAlgoError(f"Delta sent no price for {symbol}.")
        return price

    def _pick_option(self, algo: dict, client: DeltaClient, product: dict, side: int) -> tuple[dict, dict]:
        """The option a signal buys: a call for Buy, a put for Sell, nearest expiry at least option_min_hours away,
        at ATM or option_offset strikes out of the money. Returns (chain side quote, product)."""
        from .deltaoptions import OptionError, chain, hours_to
        underlying = product.get("underlying") or algo["symbol"].replace("USD", "")
        now = self._now().timestamp()
        try:
            first = chain(client, underlying, now=now)
            expiry = next((e for e in first["expiries"] if hours_to(e, now) >= algo["option_min_hours"]), None)
            if expiry is None:
                raise DeltaAlgoError(f"No {underlying} option expiry is {algo['option_min_hours']:g} hours away or more.")
            book = first if expiry == first["expiry"] else chain(client, underlying, expiry, now=now)
        except OptionError as exc:
            raise DeltaAlgoError(str(exc)) from None
        rows = [r for r in book["rows"] if r["call" if side > 0 else "put"]]
        if not rows or book["atm"] is None:
            raise DeltaAlgoError(f"No {underlying} {'calls' if side > 0 else 'puts'} for {expiry}.")
        strikes = [r["strike"] for r in rows]
        atm = min(range(len(strikes)), key=lambda i: abs(strikes[i] - book["spot"]))
        i = min(max(atm + algo["option_offset"] * (1 if side > 0 else -1), 0), len(rows) - 1)
        quote = rows[i]["call" if side > 0 else "put"]
        algo["spot"] = book["spot"]
        return quote, client.product(quote["symbol"])

    def _open_option(self, algo: dict, client: DeltaClient, signal: dict, spot: float, side: int, reason: str) -> None:
        quote, product = self._pick_option(algo, client, signal, side)
        ask = quote["ask"]
        if not ask:
            self._log(algo, f"{reason}: nobody is selling {quote['symbol']} now; signal not taken.")
            return
        cv = product["contract_value"]
        n = int(math.floor(algo["budget"] / self.rate() / (ask * cv) + 1e-9))
        if n < 1:
            raise DeltaAlgoError(f"The budget is below one contract of {quote['symbol']} (about ₹{ask * cv * self.rate():,.0f}).")
        what = f"{n} {quote['symbol']}"
        if algo["mode"] == "paper":
            algo.update(position=side * n, held=quote["symbol"], entry_price=ask,
                        entry_at=self._now().strftime("%Y-%m-%d %H:%M"))
            fee = self._option_fee(algo, product, ask, n)
            algo["entry_fee_usd"] = fee
            self._set_levels(algo, product["tick_size"])
            self._book_fee(algo, fee)
            self._log(algo, f"Bought {what} at {ask:,.4g} (paper): {reason}.")
            return
        if client.position(product["id"])["size"]:
            raise DeltaAlgoError(f"Delta already has a position in {quote['symbol']}; the algo does not trade into it.")
        start_us = int(self._now().timestamp() * 1_000_000)
        order = client.limit_order(product["id"], "buy", n, round_tick(ask, product["tick_size"]),
                                   f"to{algo['id']}{int(start_us / 1e6)}")
        filled = n - order["unfilled"]
        pos = client.position(product["id"])
        if pos["size"] != filled or filled < 0:
            algo["blocked"] = (f"After buying {quote['symbol']} Delta shows {pos['size']} contracts, not {filled}. "
                               f"Check the position on Delta.")
            algo["enabled"] = False
            self._log(algo, algo["blocked"])
            raise DeltaAlgoError(algo["blocked"])
        if not filled:
            self._log(algo, f"{reason}: the buy of {quote['symbol']} at {ask:,.4g} did not fill (the price moved); "
                            f"signal not taken.")
            return
        entry = pos["entry_price"] or order["average_price"] or ask
        algo.update(position=side * filled, held=quote["symbol"], entry_price=entry, since_us=start_us, bracket=False,
                    entry_at=self._now().strftime("%Y-%m-%d %H:%M"))
        fee = self._option_fee(algo, product, entry, filled)
        algo["entry_fee_usd"] = fee
        self._set_levels(algo, product["tick_size"])
        self._book_fee(algo, fee)
        self._log(algo, f"Bought {filled} {quote['symbol']} at {entry:,.4g} on Delta: {reason}"
                        + (f" ({n - filled} did not fill)." if filled < n else "."))
        self._notify(f"Crypto algo “{algo['name']}”", f"Bought {filled} {quote['symbol']} at {entry:,.4g}", "info")
        self._place_bracket(algo, client, product)

    def _close_option(self, algo: dict, client: DeltaClient, product: dict, price: float, reason: str) -> None:
        n = abs(algo["position"])
        if algo["mode"] == "paper":
            self._booked(algo, product, price, reason)
            return
        quotes = client.ticker(algo["held"]).get("quotes") or {}
        bid = _num(quotes.get("best_bid"))
        if not bid:
            raise DeltaAlgoError(f"Nobody is buying {algo['held']} on Delta now; selling is tried again on the next check.")
        order = client.limit_order(product["id"], "sell", n, round_tick(bid, product["tick_size"]),
                                   f"tx{algo['id']}{int(self._now().timestamp())}", reduce_only=True)
        left = client.position(product["id"])["size"]
        if left:
            sold = n - left
            if sold > 0:
                algo["position"] = _sign(algo["position"]) * left
                gross = (bid - algo["entry_price"]) * sold * product["contract_value"]
                fee = self._option_fee(algo, product, bid, sold)
                algo["realised_usd"] += gross - fee
                algo["day_usd"] += gross - fee
            raise DeltaAlgoError(f"Sold {sold} of {n} {algo['held']}; {left} still held. Tried again on the next check.")
        with contextlib.suppress(DeltaError):
            client.cancel_stops(product["id"])
        held = algo["held"]
        exit_price = order["average_price"] or bid
        self._booked(algo, product, exit_price, reason)
        self._notify(f"Crypto algo “{algo['name']}”", f"Sold {n} {held} at {exit_price:,.4g}: {reason}", "info")

    def _book_fee(self, algo: dict, fee: float) -> None:
        algo["realised_usd"] -= fee
        algo["day_usd"] -= fee

    def _booked(self, algo: dict, product: dict, exit_price: float, reason: str) -> None:
        n, side = abs(algo["position"]), _held_side(algo)
        gross = (exit_price - algo["entry_price"]) * side * n * product["contract_value"]
        if algo.get("held"):
            fee = self._option_fee(algo, product, exit_price, n)
        else:
            fee = n * product["contract_value"] * exit_price * product["taker_fee"] * (1 + GST)
        algo["realised_usd"] += gross - fee
        algo["day_usd"] += gross - fee
        pnl = gross - fee - algo["entry_fee_usd"]
        held = algo.get("held")
        label = ("Call " if held.startswith("C") else "Put ") + held if held else "Long" if side > 0 else "Short"
        algo["trades"].append({"side": label, "contracts": n, "entry": algo["entry_price"],
                               "exit": exit_price, "opened": algo["entry_at"],
                               "closed": self._now().strftime("%Y-%m-%d %H:%M"), "pnl_usd": round(pnl, 4),
                               "reason": reason})
        del algo["trades"][:-MAX_TRADES]
        self._log(algo, f"Closed {algo['position']:+d} at {exit_price:,.4g}: {reason}. "
                        f"P&L ₹{pnl * self.rate():,.0f} after fees.")
        algo.update(position=0, entry_price=0.0, entry_fee_usd=0.0, stop=None, target=None, bracket=False,
                    entry_at=None, held=None)

    def _sync(self, algo: dict, client: DeltaClient, product: dict, price: float) -> bool:
        """Live: compare the algo's position with Delta's. Delta closing it (bracket, liquidation) is booked."""
        if algo.get("instrument") == "option" and not algo.get("held"):
            return True                          # flat: nothing of the algo's on Delta to compare
        pos = client.position(product["id"])
        expected = abs(algo["position"]) if algo.get("held") else algo["position"]
        if pos["size"] == expected:
            if algo["blocked"]:
                algo["blocked"] = None
            return True
        if pos["size"] == 0 and algo["position"]:
            fill = None
            with contextlib.suppress(DeltaError):
                fill = client.last_fill(product["id"], algo["since_us"])
            exit_price = (fill or {}).get("price") or price
            why = "closed on Delta (stoploss, target, liquidation or by hand)"
            self._booked(algo, product, exit_price, why)
            with contextlib.suppress(DeltaError):
                client.cancel_stops(product["id"])
            self._notify(f"Crypto algo “{algo['name']}”", f"{algo['symbol']} {why} near {exit_price:,.4g}", "warn")
            return True
        algo["blocked"] = (f"Delta shows {pos['size']} {algo.get('held') or algo['symbol']} contracts, the algo expected "
                           f"{expected}. Trade this contract only through this algo; close or match it on "
                           f"Delta, then press Run.")
        self._log(algo, algo["blocked"])
        return False


IST_NAIVE_OFFSET = pd.Timedelta(hours=5, minutes=30)


def _held_side(algo: dict) -> int:
    """The way the held thing gains: an option is always bought, so it gains as its premium rises."""
    return 1 if algo.get("held") else _sign(algo["position"])


def _wanted(direction: str, target: int, two_sided: bool = False) -> int:
    if two_sided:          # +1 / -1 / 0 from the strategy's own Buy and Sell-short rules
        return target if (direction == "both" or (direction == "long") == (target > 0)) else 0
    if direction == "long":
        return 1 if target == 1 else 0
    if direction == "short":
        return -1 if target == 0 else 0
    return 1 if target == 1 else -1


def _sign(value: float) -> int:
    return (value > 0) - (value < 0)


def _word(side: int) -> str:
    return "buy" if side > 0 else "sell (short)"


def _number(value, label: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise DeltaAlgoError(f"{label} must be between {low:g} and {high:,.0f}.")
    return float(value)
