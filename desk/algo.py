"""Algo trading: a strategy that trades one stock by itself.

Two trade types. Day candles are always positional; intraday candles can be either.

- **Positional on day candles (delivery, CNC).** After the close the algo reads the day's candle. If
  the strategy's position changed it queues one order and sends it when the
  trade window opens next session (09:30 by default). With the window switched
  off it sends at once, live as an AMO. A target and stoploss, when set, are
  placed as a GTT after the buy fills.
- **Intraday (MIS), intraday candles.** During the trade window the algo reads
  each finished candle and enters or exits on the strategy's signal. It watches
  the price for the target and stoploss, takes no new entry after the window
  ends, and sells whatever it holds at the square-off time. Nothing is carried
  overnight.
- **Positional (delivery, CNC), intraday candles.** Reads each finished candle
  during market hours like an intraday algo, but there is no square-off: the
  position is carried overnight until the strategy, the stoploss, the target or
  the holding limit closes it. After the buy fills, the target and stoploss are
  also placed as a GTT, so the broker still guards the position overnight,
  across a desk restart and before the morning login; a trailing stoploss moves
  the GTT up once a candle. The trade window in Settings limits its buys only
  when Settings enforces it. The daily loss limit does not sell it (as with
  delivery holdings).

Book profit in steps (``steps``, ``scaleout.Steps``): at each profit level above the average buy price, part of
the shares (a % of those bought, rounded down to whole shares) is sold on the live price, the rest held for the
strategy, the stoploss or the target. It needs the desk running: a day-candle algo watches the price for its steps
during market hours. A stoploss moved by a step (to cost, or to the previous step) is also moved in the GTT, which is
placed again for the shares left after each partial sale.

Add to winners (``adds``, ``scalein.Adds``): at each profit level above the first buy, more shares (a % of the first
buy's) are bought on the live price, inside the trade window, when the kill switch is off and the money is there (the
cash Kite reports, or the paper cash; an add that cannot be paid for is skipped and logged). The budget covers the
first buy and every add: the first buy uses only the part that leaves room for the adds at their levels. After an
add the stoploss of every share moves so a fall to it loses no more than the first buy's stoploss planned
(``scalein.stop_price``), and a positional algo's GTT is placed again for all the shares. No add after a profit step.
Average down (``adds`` with ``direction`` ``down``) buys at each loss level below the first buy instead, on the same
terms; it needs a stoploss, each add moves the stoploss closer so the larger position still loses no more than the
first plan, and an add at or past the stoploss is never made.

A holding limit (``max_hold_days``) sells a positional position once it has been
held that many trading days: a day-candle algo queues the sell for the open of
that day, an intraday-candle one sells at its first check that day.

Every order passes the desk's risk checks. Things to know before going live:

- Kite signs you out every morning. Until someone signs in, a live algo can
  neither read prices nor place orders; it reports that and waits.
- Yahoo's intraday candles are delayed. A live intraday algo uses Kite's candles
  when the API key has historical data, and refuses to act on stale candles.
- A live order counts as a position only once Kite reports it filled.
- An algo buys only on a fresh buy signal: on the candle where the signal starts (an EMA crossover on the newest
  finished candle, say), never into a signal that has stood for a while. A new, restarted or edited algo that finds
  the strategy already saying buy waits for the next new signal, as the backtest does. Under Advanced, "Buy late"
  (``late_candles``) allows a buy up to that many candles after the signal candle, unless the price has already
  risen more than ``late_max_pct`` above that candle's close. A signal missed while the desk was off is not bought
  late beyond that. A re-entry after a stoploss is not a new signal and is not limited by this.
"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
import uuid
from datetime import datetime, time as clock_time, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from tradingagents.dataflows.symbols import kite_instrument, normalize_symbol, safe_ticker_component

from . import algoratios, data, market, risk, scalein, scaleout
from .broker import MIS_MARGIN_PCT, Desk, OrderRejected
from .kite import KiteError
from .settings import home
from .strategies import (
    FUTURES_ONLY,
    MAX_LATE_CANDLES,
    MAX_LATE_PCT,
    check_overnight,
    late_entry_check,
    run_starts,
    signal_start,
)

logger = logging.getLogger(__name__)

MAX_ALGOS = 20
RUN_AFTER = clock_time(15, 50)     # the day's candle is final and Yahoo has usually published it
RUN_UNTIL = clock_time(23, 30)
RETRY = timedelta(minutes=10)
FRESH_SECONDS = 300
UNFILLED_AFTER = timedelta(minutes=3)      # an intraday limit order still open after this is cancelled
TICK_SECONDS = 20
MOTHER_DAILY_DAYS = 400                    # day candles a mother candle algo reads: a weekly trend needs 30 weeks
JOB_NAMES = {                               # the engines the server drives from this clock, in plain words
    "Scanner.tick": "Scanner",
    "OpenPeaks.tick": "Open P&L high/low recorder",
    "Derivatives.tick": "F&O contract refresh",
    "FnoAlgoEngine.tick": "F&O algos",
    "DeltaAlgos.tick": "Crypto algos (Delta Exchange)",
    "Desk.close_paper_mcx": "Paper MCX square-off",
    "create_app.<locals>.settle_paper_options": "Paper option expiry settlement",
    "ChartOrders.tick": "Chart orders (stoploss and target)",
    "StructureWatch.tick": "Market structure scanner",
    "ScriptHost.tick": "Python scripts (schedule)",
    "OrderFlow.tick": "Order flow recorder",
    "PrevDayWatch.tick": "Previous Day Breakout (Pro Scalper)",
    "EmaRetestWatch.tick": "EMA Retest (Pro Scalper)",
}


class AlgoError(ValueError):
    pass


def arm_phrase(name: str) -> str:
    return f"ARM LIVE {' '.join(name.upper().split())}"


class AlgoEngine:
    def __init__(self, desk: Desk, path: Path | None = None, fetch=None, now=market.now_ist, library=None):
        from .custom import CustomStrategies

        self.desk, self.fetch, self._now = desk, fetch, now
        self.library = library or CustomStrategies()
        self.path = path or home() / "algos.json"
        self._lock = threading.RLock()
        self._algos: dict[str, dict] = {}
        self._retry_at: dict[str, datetime] = {}
        self._trend_days: dict[str, tuple[str, pd.DataFrame | None, str]] = {}   # symbol -> (date, day candles, source)
        self._rule_readings: dict[str, dict] = {}     # algo id -> the rule plan's walk over its finished candles
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.extra_ticks: list = []          # other engines driven by the same clock (the scanner)
        self.gate = lambda: None                # Settings → Features: why nothing new may be opened now, or None
        self.runs = lambda: True                 # False while Stock algos is Off: the clock goes on, the algos do not
        self.extra_live: list = []           # callables naming other engines' live algos (F&O), for the login alert
        self._kite_checked = datetime(2000, 1, 1, tzinfo=market.IST)
        with contextlib.suppress(OSError, json.JSONDecodeError):
            stored = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(stored, list):
                for algo in stored:
                    if isinstance(algo, dict) and "id" in algo:
                        algo = {**_BLANK, **algo}
                        if not algo.get("trade_type"):        # saved before the choice: the product says which
                            algo["trade_type"] = "intraday" if algo.get("product") == "MIS" else "positional"
                        self._algos[algo["id"]] = algo

    # -- storage ------------------------------------------------------------

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(list(self._algos.values()), indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def list(self) -> list[dict]:
        with self._lock:
            out = json.loads(json.dumps(sorted(self._algos.values(), key=lambda a: a["created"])))
        for algo in out:
            text = self.rules(algo).text()
            if algo.get("trail_pct"):
                text += f", trailing stoploss {algo['trail_pct']:g}% below the high"
            algo["exits_text"] = text
        return out

    def get(self, algo_id: str) -> dict:
        with self._lock:
            if algo_id not in self._algos:
                raise AlgoError("no such algo")
            return self._algos[algo_id]

    def _log(self, algo: dict, message: str) -> None:
        if algo["log"] and algo["log"][-1]["message"] == message:
            return                      # a state that persists is logged once, not every tick
        algo["log"].append({"time_ist": self._now().strftime("%Y-%m-%d %H:%M"), "message": message})
        del algo["log"][:-80]
        logger.info("algo %s: %s", algo["name"], message)

    # -- create, change, remove ---------------------------------------------

    def _config(self, raw: dict) -> dict:
        """The settings ``raw`` describes, checked; raises AlgoError. Nothing is stored."""
        name = " ".join(str(raw.get("name", "")).split())
        if not 1 <= len(name) <= 40 or not all(c.isalnum() or c in " -_&." for c in name):
            raise AlgoError("Give the algo a name of up to 40 letters, digits or spaces.")
        try:
            symbol = safe_ticker_component(normalize_symbol(str(raw.get("symbol", ""))))
        except ValueError:
            raise AlgoError("That is not a valid symbol.") from None
        if not kite_instrument(symbol):
            raise AlgoError(f"{symbol} is not an NSE/BSE equity. An algo trades a stock, not an index.")
        try:
            strategy = self.library.strategy(str(raw.get("strategy", "")))
        except ValueError:
            raise AlgoError("Unknown strategy.") from None
        if strategy.key == "buy_hold":
            raise AlgoError("Buy and hold never changes position; there is nothing to automate.")
        params = strategy.resolve(raw.get("strategy_params"))
        interval = str(raw.get("interval", "1d"))
        if interval not in data.INTERVALS:
            raise AlgoError(f"Candle size must be one of {', '.join(data.INTERVALS)}.")
        if strategy.intraday_only and interval == "1d":
            raise AlgoError(f"{strategy.name} needs an intraday candle size.")
        kind = str(raw.get("trade_type") or ("positional" if interval == "1d" else "intraday")).lower()
        if kind not in ("intraday", "positional"):
            raise AlgoError("Trade type must be intraday or positional.")
        if kind == "intraday" and interval == "1d":
            raise AlgoError("An intraday algo needs minute or hourly candles. Day candles are positional.")
        hold = raw.get("max_hold_days") or 0
        if isinstance(hold, bool) or not isinstance(hold, (int, float)) or hold != int(hold) or not 0 <= hold <= 2000:
            raise AlgoError("Sell after (days held) must be a whole number of days from 0 (no limit) to 2000.")
        if hold and kind == "intraday":
            raise AlgoError("A holding limit in days needs a positional algo: intraday algos sell the same day.")
        try:
            check_overnight(strategy, params, kind == "positional", long_only=True)
        except ValueError as exc:
            raise AlgoError(f"{exc}.") from None
        mode = raw.get("mode", "paper")
        if mode not in ("paper", "live"):
            raise AlgoError("Mode must be paper or live.")
        budget = raw.get("budget")
        if isinstance(budget, bool) or not isinstance(budget, (int, float)) or not 1000 <= budget <= 1e9:
            raise AlgoError("Budget must be an amount in rupees of at least 1,000.")
        levels = {}
        for key, label in (("target_pct", "Target"), ("stop_loss_pct", "Stoploss"), ("trail_pct", "Trailing stoploss")):
            value = raw.get(key, 0) or 0
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 50:
                raise AlgoError(f"{label} must be between 0 and 50 percent (0 for none).")
            levels[key] = float(value)
        try:
            exits = risk.from_payload(raw.get("exits"), "Stock",
                                      legacy={"stop_loss": levels["stop_loss_pct"], "target": levels["target_pct"]})
        except ValueError as exc:
            raise AlgoError(f"{str(exc)[:1].upper()}{str(exc)[1:]}.") from None
        levels.update(target_pct=0.0, stop_loss_pct=0.0)       # kept for algos saved before exit rules
        late = raw.get("late_candles") or 0
        if isinstance(late, bool) or not isinstance(late, (int, float)) or late != int(late) \
                or not 0 <= late <= MAX_LATE_CANDLES:
            raise AlgoError(f"Buy late must be a whole number of candles from 0 to {MAX_LATE_CANDLES}.")
        late_pct = raw.get("late_max_pct")
        late_pct = 1.0 if late_pct in (None, "") else late_pct
        if isinstance(late_pct, bool) or not isinstance(late_pct, (int, float)) or not 0 < late_pct <= MAX_LATE_PCT:
            raise AlgoError(f"The late-buy price limit must be above 0 and at most {MAX_LATE_PCT:g}%.")
        try:
            steps = scaleout.from_payload(raw.get("steps"), "stock")
        except ValueError as exc:
            raise AlgoError(f"{str(exc).rstrip('.')}.") from None
        try:
            adds = scalein.from_payload(raw.get("adds"), "stock")
            scalein.needs_stop(adds, bool(exits.stop_loss))
        except ValueError as exc:
            raise AlgoError(f"{str(exc).rstrip('.')}.") from None
        if strategy.levels is not None:
            raise AlgoError(f"{strategy.name} {FUTURES_ONLY}")
        if strategy.engine is not None and getattr(strategy, "spec", None):
            if exits.active or levels["trail_pct"] or steps.active or adds.active:
                raise AlgoError(f"{strategy.name} has its own stoploss and target in its plan. Clear the stoploss, "
                                f"target, trailing stoploss, profit steps and adds.")
            if not strategy.spec["entry"]["rules"]:
                raise AlgoError(f"{strategy.name} has only Sell-short rules. A stock algo buys only: run it in Pro "
                                f"Scalper (index options), futures or crypto algos instead.")
        elif strategy.engine is not None:
            if exits.active or levels["trail_pct"] or steps.active or adds.active:
                raise AlgoError(f"{strategy.name} sets its own stoploss and target from the mother candle. Clear the "
                                f"stoploss, target, trailing stoploss, profit steps and adds.")
            if params.get("direction", 1) != 1:
                raise AlgoError("A stock algo buys only: set Trade to Buy breakouts only. Sell breakouts need short "
                                "selling, which stock algos do not do.")
        return {"name": name, "symbol": symbol, "strategy": strategy.key, "strategy_name": strategy.name,
                "params": params, "interval": interval, "trade_type": kind, "max_hold_days": int(hold),
                "product": "CNC" if kind == "positional" else "MIS",
                "mode": mode, "budget": float(budget), **levels, "exits": exits.as_dict(),
                "late_candles": int(late), "late_max_pct": float(late_pct),
                "steps": steps.as_dict() if steps.active else None, "adds": adds.as_dict() if adds.active else None}

    @staticmethod
    def _summary(algo: dict) -> str:
        kind = ("daily, delivery" if algo["interval"] == "1d" else
                f"{algo['interval']} candles, {'positional (delivery)' if positional(algo) else 'intraday'}")
        if positional(algo) and algo.get("max_hold_days"):
            kind += f", sold after {algo['max_hold_days']} day{'s' if algo['max_hold_days'] > 1 else ''} held"
        exits = AlgoEngine.rules(algo).text()
        steps = scaleout.of(algo.get("steps")).text("stock")
        adds = scalein.of(algo.get("adds")).text("stock")
        late = algo.get("late_candles") or 0
        late_text = (f"buys up to {late} candle{'s' if late > 1 else ''} after a buy signal unless the price is "
                     f"{algo.get('late_max_pct') or 1.0:g}% past it" if late else "")
        return (f"{algo['strategy_name']} on {algo['symbol']}, ₹{algo['budget']:,.0f}, {algo['mode']}, {kind}; "
                f"{exits}" + (f"; {steps}" if steps else "") + (f"; {adds}" if adds else "")
                + (f"; {late_text}" if late_text else ""))

    def create(self, raw: dict) -> dict:
        config = self._config(raw)
        with self._lock:
            if len(self._algos) >= MAX_ALGOS:
                raise AlgoError(f"The desk runs at most {MAX_ALGOS} algos.")
            if any(a["name"].lower() == config["name"].lower() for a in self._algos.values()):
                raise AlgoError("An algo with that name already exists.")
            algo = {**json.loads(json.dumps(_BLANK)), **config, "id": uuid.uuid4().hex[:10],
                    "created": self._now().strftime("%Y-%m-%d %H:%M:%S"),
                    "backtest": algoratios.snapshot(raw.get("backtest"))}
            self._log(algo, f"Created: {self._summary(algo)}.")
            self._algos[algo["id"]] = algo
            self._save()
            return json.loads(json.dumps(algo))

    @staticmethod
    def holding(algo: dict) -> bool:
        """Whether the algo has shares, an order out, an order waiting for the window, or a GTT."""
        return bool(algo["position"] or algo["pending"] or algo["queued"] or algo["protect"])

    def update(self, algo_id: str, raw: dict) -> dict:
        """Change an algo that is not trading live.

        The name is fixed: the P&L ledger files every fill under it. While the algo holds shares or has an order
        or GTT out, only the budget and the exit rules can change (and not the exit rules of a live GTT, which
        sits at the broker); the stock, strategy, candle and mode are tied to that position. A change of mode
        stops the algo, so a paper algo becomes live only through Start and its typed phrase."""
        with self._lock:
            algo = self.get(algo_id)
            if algo["enabled"] and algo["mode"] == "live":
                raise AlgoError("This algo is trading live. Stop it before editing.")
            config = self._config({**raw, "name": algo["name"]})
            changed = [k for k in config if config[k] != algo.get(k)]
            if algo.get("exits") is None and "exits" in changed and config["exits"] == self.rules(algo).as_dict():
                changed.remove("exits")                      # an algo saved before exit rules, rules unchanged
            for key in ("strategy_name", "product", "target_pct", "stop_loss_pct"):
                if key in changed:
                    changed.remove(key)                       # follow from the fields below
            if not changed:
                return json.loads(json.dumps(algo))
            core = [k for k in changed if k in ("symbol", "strategy", "params", "interval", "trade_type", "mode")]
            if self.holding(algo):
                if core:
                    raise AlgoError(f"This algo {self._holding_text(algo)}. While it does, only the budget, the "
                                    f"exit rules and the holding limit can change. Close or clear the position to "
                                    f"change the rest.")
                if (any(k in changed for k in ("exits", "steps", "adds"))) and algo["protect"] and algo["mode"] == "live":
                    raise AlgoError(f"The target and stoploss of this algo sit at your broker as GTT {algo['protect']}. "
                                    f"Change them there, or close the position first.")
            was_enabled = algo["enabled"]
            algoratios.mark_edit(algo, changed, self._now())
            algo.update(config)
            if core:
                # A different stock, strategy or candle is a new algo in all but name: wait for a fresh signal.
                algo.update(last_bar=None, last_signal=None, seen_flat=False, blocked=False, rearm=None, stale_from=None,
                            peak=None, trail_stop=None, stop_kind=None, stop_level=None, mc=None)
                self._retry_at.pop(algo_id, None)
            if "mode" in changed and was_enabled:
                algo.update(enabled=False, status="Stopped")
            if any(k in changed for k in ("exits", "steps", "adds")) and algo["position"]:
                algo.update(trail_stop=None, stop_level=None, stop_kind=None, reentries_left=self.rules(algo).reentry)
                if algo["protect"]:                         # paper GTT: replace it with the new levels
                    with contextlib.suppress(KiteError):
                        self.desk.cancel_gtt(algo["mode"], algo["protect"])
                    algo["protect"] = None
                    self._protect(algo)
            self._log(algo, f"Edited ({', '.join(changed)}): {self._summary(algo)}."
                      + (" Stopped: the mode changed." if "mode" in changed and was_enabled else ""))
            self._save()
            return json.loads(json.dumps(algo))

    @staticmethod
    def _holding_text(algo: dict) -> str:
        if algo["position"]:
            return f"holds {algo['position']} shares"
        if algo["pending"]:
            return f"has an order out ({algo['pending']['side']} {algo['pending']['quantity']})"
        if algo["queued"]:
            return f"has a {algo['queued']['side']} waiting for the trade window"
        return f"has a GTT ({algo['protect']}) out"

    def set_enabled(self, algo_id: str, enabled: bool, phrase: str = "") -> dict:
        with self._lock:
            algo = self.get(algo_id)
            if enabled and self.gate():
                raise AlgoError(self.gate())
            if enabled and algo["mode"] == "live":
                if " ".join(str(phrase).upper().split()) != arm_phrase(algo["name"]):
                    raise AlgoError(f'Type "{arm_phrase(algo["name"])}" to let this algo place live orders.')
                if not self.desk.settings.get("live_enabled"):
                    raise AlgoError("Live orders are switched off in Settings.")
            if enabled:
                self._strategy(algo)             # a deleted custom strategy stops it here, not mid-session
            algo["enabled"] = bool(enabled)
            algo["exit_requested"] = False
            algo["status"] = "Running" if enabled else "Stopped"
            self._log(algo, "Started." if enabled else "Stopped.")
            self._retry_at.pop(algo_id, None)
            self._save()
            return json.loads(json.dumps(algo))

    def delete(self, algo_id: str) -> None:
        with self._lock:
            algo = self.get(algo_id)
            if algo["enabled"]:
                raise AlgoError("Stop the algo before deleting it.")
            if algo["position"] or algo["pending"]:
                raise AlgoError(f"This algo still holds {algo['position']} shares or has an order pending. "
                                f"It is not sold when deleted; close it yourself, then delete.")
            del self._algos[algo_id]
            self._save()

    def forget_position(self, algo_id: str) -> dict:
        """Mark a stopped algo flat, after its shares were dealt with by hand."""
        with self._lock:
            algo = self.get(algo_id)
            if algo["enabled"]:
                raise AlgoError("Stop the algo first.")
            self._log(algo, f"Position of {algo['position']} cleared by hand; no order was sent.")
            algo.update(position=0, average_price=0.0, pending=None, queued=None, protect=None, seen_flat=False,
                        entry_day=None, entry_at=None)
            if algo.get("mc"):
                algo["mc"]["trade"] = None
            self._save()
            return json.loads(json.dumps(algo))

    def request_exit(self, algo_id: str, reason: str = "Exit pressed") -> dict:
        """Sell what the algo holds at the next chance inside market hours, then stop it. Works with the kill
        switch on, and on a stopped algo: it only ever sells (its target/stoploss GTT is cancelled first)."""
        with self._lock:
            algo = self.get(algo_id)
            if not algo["position"] and not algo["pending"]:
                if algo["enabled"]:
                    algo.update(enabled=False, exit_requested=False, queued=None, status="Stopped")
                    self._log(algo, f"{reason} with nothing held: stopped.")
                    self._save()
                    return json.loads(json.dumps(algo))
                raise AlgoError("This algo is stopped and holds nothing, so there is nothing to exit.")
            algo["queued"] = None if (algo["queued"] or {}).get("side") == "BUY" else algo["queued"]
            algo["exit_requested"] = True
            self._log(algo, f"{reason}: selling what it holds, then stopping.")
            self._retry_at.pop(algo_id, None)
            self._save()
        return self.evaluate(algo_id)["algo"]

    def hold_entries(self, algo_id: str, until: str, reason: str) -> dict:
        """Take no new buy up to and including the day ``until`` (YYYY-MM-DD). Exits keep working."""
        with self._lock:
            algo = self.get(algo_id)
            algo["hold_until"] = max(until, algo.get("hold_until") or "")
            self._log(algo, f"New buys held until the end of {algo['hold_until']}: {reason}.")
            self._save()
            return json.loads(json.dumps(algo))

    def release_hold(self, algo_id: str) -> dict:
        with self._lock:
            algo = self.get(algo_id)
            if algo.get("hold_until"):
                algo["hold_until"] = None
                self._log(algo, "New buys allowed again.")
                self._save()
            return json.loads(json.dumps(algo))

    def _held(self, algo: dict) -> bool:
        return bool(self.gate()) or bool(algo.get("hold_until")) and self._now().strftime("%Y-%m-%d") <= algo["hold_until"]

    def _held_words(self, algo: dict) -> str:
        return self.gate() and "Stock algos is being switched off in Settings" or \
            f"new buys are held until the end of {algo['hold_until']}"

    def _exit(self, algo: dict) -> dict:
        """One step of an exit request: sell inside market hours, stop once flat."""
        if not algo["position"]:
            algo.update(enabled=False, exit_requested=False, queued=None)
            return self._result(algo, "Stopped", True, "Flat after the exit request: stopped.")
        if not self.desk.window_status()["market"]:
            return self._result(algo, "Running: exit waits for the market to open", True)
        outcome = self._send(algo, "SELL", "exit requested", fallback_price=algo["average_price"] or None)
        if not algo["position"] and not algo["pending"]:
            algo.update(enabled=False, exit_requested=False, queued=None)
            self._log(algo, "Flat after the exit request: stopped.")
            return {"status": "Stopped", "done": True}
        return outcome

    def _strategy(self, algo: dict):
        try:
            return self.library.strategy(algo["strategy"])
        except ValueError:
            raise AlgoError(f"The strategy “{algo['strategy_name']}” no longer exists.") from None

    # -- one step -----------------------------------------------------------

    def evaluate(self, algo_id: str, force: bool = False) -> dict:
        """Run one algo now. Returns what it did."""
        with self._lock:
            algo = self.get(algo_id)
            tail = algo["log"][-1] if algo["log"] else None
            try:
                outcome = self._step(algo, force)
            except AlgoError as exc:
                outcome = self._result(algo, f"Blocked: {exc}", False, str(exc))
            before = algo["status"]
            algo["status"] = outcome["status"]
            if outcome["status"].startswith("Blocked") and outcome["status"] != before:
                # The status, and the reason logged by this run when it adds to it.
                last = algo["log"][-1]["message"] if algo["log"] and algo["log"][-1] is not tail else ""
                body = outcome["status"] if not last or last in outcome["status"] else f"{outcome['status']}. {last}"
                self.desk.notifier.notify(f"Algo “{algo['name']}” is blocked", body, "bad",
                                          key=f"blocked:{algo['id']}:{outcome['status']}")
            self._save()
            return {**outcome, "algo": json.loads(json.dumps(algo))}

    def _result(self, algo: dict, status: str, done: bool, message: str | None = None) -> dict:
        if message:
            self._log(algo, message)
        return {"status": status, "done": done}

    def _step(self, algo: dict, force: bool) -> dict:
        if algo.get("exit_requested") and not algo["position"] and not algo["pending"]:
            return self._exit(algo)
        if self.desk.settings.get("kill_switch") and not algo["position"] and not algo["pending"]:
            # Nothing to close: with the kill switch on there is nothing for it to do.
            return self._result(algo, "Blocked: kill switch is on", False, "Skipped: the kill switch is on.")
        if algo["mode"] == "live" and not self.desk.kite.connected:
            return self._result(algo, "Blocked: Kite not connected", False, "Skipped: Kite is not connected.")
        if algo["pending"]:
            try:
                settled = self._reconcile(algo)
            except KiteError as exc:
                why = "Kite needs a login" if exc.needs_login else str(exc)
                return self._result(algo, f"Blocked: {why}", False, f"Could not check the pending order: {why}.")
            if not settled:
                return self._result(algo, "Waiting for a pending order", False)
        if algo.get("exit_requested"):
            return self._exit(algo)
        strategy = self._strategy(algo)
        algo["rule_plan"] = bool(getattr(strategy, "spec", None) and strategy.engine is not None)
        if algo["rule_plan"]:
            return self._rules(algo, strategy, force)
        if own_levels(algo):
            return self._mother(algo, force)
        return self._daily(algo, force) if algo["interval"] == "1d" else self._intraday(algo, force)

    def _days_held(self, algo: dict) -> int:
        """Trading days since the buy, not counting the buy's own day: 0 on the day of the buy, 1 the next session.
        A position bought before the entry day was recorded counts from today."""
        start = algo.get("entry_day")
        today = self._now().date()
        if not start:
            algo["entry_day"] = today.isoformat()
            return 0
        day, held = datetime.strptime(start, "%Y-%m-%d").date(), 0
        while day < today and held < 5000:
            day += timedelta(days=1)
            held += market.is_trading_day(datetime.combine(day, clock_time(12), tzinfo=market.IST))
        return held

    def _holding(self, algo: dict) -> str:
        return f"holding {algo['position']}" if algo["position"] else "flat"

    @staticmethod
    def rules(algo: dict) -> risk.ExitRules:
        """The algo's exit rules. An algo saved before exit rules has percent stoploss and target fields."""
        if algo.get("exits"):
            return risk.ExitRules(**algo["exits"])
        return risk.ExitRules(unit="pct", stop_loss=algo.get("stop_loss_pct") or 0.0, target=algo.get("target_pct") or 0.0)

    @staticmethod
    def _first(algo: dict) -> float:
        """The first buy's price: the stoploss, target, profit steps and adds are measured from it. The average
        price when there is none (a position bought before adds were kept)."""
        return algo.get("first_price") or algo["average_price"]

    def _levels(self, algo: dict) -> tuple[float | None, str, float | None]:
        """Stoploss (with its kind) and target for the open position, from the best price seen since the buy."""
        trade = (algo.get("mc") or {}).get("trade")
        if trade:                              # a mother candle trade: fixed prices from its mother candle
            return trade["stop"], "stoploss", trade["target"]
        entry = self._first(algo)
        peak = max(algo.get("peak") or entry, entry)
        stop, kind, goal = self.rules(algo).levels(entry, peak, 1)
        if algo["trail_pct"]:                  # the older trailing stop: a set % below the high
            trail = peak * (1 - algo["trail_pct"] / 100)
            if stop is None or trail > stop:
                stop, kind = trail, "trailing stoploss"
        steps, done = scaleout.of(algo.get("steps")), algo.get("steps_done") or 0
        moved = steps.lock(done) if steps.active else None
        if moved is not None:
            locked = algo["average_price"] if not moved else entry + steps.distance(entry, moved)
            if stop is None or locked > stop:
                stop, kind = locked, steps.lock_name(done)
        if algo.get("add_stop") and (stop is None or algo["add_stop"] > stop):
            stop, kind = algo["add_stop"], "stoploss moved after adding"
        return stop, kind, goal

    @staticmethod
    def steps_left(algo: dict) -> bool:
        """Whether the open position has a profit step still to take."""
        steps = scaleout.of(algo.get("steps"))
        return bool(algo["position"] and steps.active and (algo.get("steps_done") or 0) < len(steps.levels))

    def _profit_step(self, algo: dict, price: float | None) -> dict | None:
        """Sell the next profit step's shares when the price has reached its level. None when nothing is due."""
        if not price or algo["pending"] or not self.steps_left(algo):
            return None
        steps, done = scaleout.of(algo["steps"]), algo.get("steps_done") or 0
        entry = self._first(algo)
        level = entry + steps.distance(entry, steps.levels[done])
        if price < level:
            return None
        algo["steps_done"] = done + 1
        shares = min(steps.shares(algo.get("entry_qty") or algo["position"])[done], algo["position"])
        why = f"profit step {done + 1} at ₹{level:,.2f} (bought at ₹{entry:,.2f}), price ₹{price:,.2f}"
        if shares <= 0:
            self._log(algo, f"{why[:1].upper()}{why[1:]}: {steps.sizes[done]:g}% of "
                            f"{algo.get('entry_qty') or algo['position']} shares is less than one share; skipped.")
            return None
        held = algo["position"]
        if shares >= held:
            algo["blocked"], algo["rearm"] = True, None
            out = self._send(algo, "SELL", why, fallback_price=price)
        else:
            out = self._send(algo, "SELL", why, fallback_price=price, quantity=shares, step=done + 1)
        if algo["position"] == held and not algo["pending"]:
            algo["steps_done"] = done          # nothing was sold (refused, or the GTT could not be cancelled): try again
        return out

    @staticmethod
    def adds_left(algo: dict) -> bool:
        """Whether the open position has an add still to make: adds stop once a profit step is booked."""
        adds = scalein.of(algo.get("adds"))
        return bool(algo["position"] and adds.active and not (algo.get("steps_done") or 0)
                    and (algo.get("adds_done") or 0) < len(adds.levels))

    def _skip_add(self, algo: dict, why: str) -> None:
        algo["adds_done"] = (algo.get("adds_done") or 0) + 1
        self._log(algo, f"Add {algo['adds_done']} skipped: {why}.")
        self.desk.notifier.notify(f"Algo “{algo['name']}” skipped an add", why, "warn",
                                  key=f"add-skipped:{algo['id']}:{algo['adds_done']}")

    def _scale_in(self, algo: dict, price: float | None, entries_open: bool) -> dict | None:
        """Buy the next add's shares when the price has reached its level. None when nothing is due."""
        if not price or algo["pending"] or algo["queued"] or not self.adds_left(algo):
            return None
        adds, done = scalein.of(algo["adds"]), algo.get("adds_done") or 0
        first = self._first(algo)
        level = adds.level(first, done)
        if not adds.reached(price, level):
            return None
        if adds.down:
            stop = self._levels(algo)[0]
            if stop is not None and (price <= stop or level <= stop):
                return None                       # the stoploss comes first: no average down at or past it
        why = (f"{'average down' if adds.down else 'add'} {done + 1} at ₹{level:,.2f} (first buy ₹{first:,.2f}), "
               f"price ₹{price:,.2f}")
        if self.desk.settings.get("kill_switch"):
            self._log(algo, f"{why[:1].upper()}{why[1:]}: held back, the kill switch is on.")
            return None
        if self._held(algo):
            self._log(algo, f"{why[:1].upper()}{why[1:]}: held back, new buys are held.")
            return None
        if not entries_open:
            self._log(algo, f"{why[:1].upper()}{why[1:]}: held back until the trade window opens.")
            return None
        shares = adds.shares(algo.get("first_qty") or algo["position"], done)
        room = int(max(algo["budget"] - algo["position"] * algo["average_price"], 0) // price)
        if shares < 1:
            self._skip_add(algo, f"{adds.sizes[done]:g}% of {algo.get('first_qty') or algo['position']} shares is less "
                                 f"than one share")
            return None
        shares = min(shares, room)
        if shares < 1:
            self._skip_add(algo, f"the ₹{algo['budget']:,.0f} budget has no room for one more share at ₹{price:,.2f}")
            return None
        need = shares * price * (1 if algo["product"] == "CNC" else MIS_MARGIN_PCT / 100)
        cash = self.desk._live_cash() if algo["mode"] == "live" else self.desk.paper.cash
        if cash is None:
            self._log(algo, f"{why[:1].upper()}{why[1:]}: held back, could not read your funds from Kite.")
            return None
        if need > cash:
            self._skip_add(algo, f"₹{need:,.0f} needed for {shares} shares, ₹{cash:,.0f} available")
            return None
        if algo["protect"]:
            # The GTT covers the shares held now; it goes first and is placed again for every share after the fill.
            problem = self._drop_protection(algo)
            if problem == "triggered":
                self._check_protection(algo)
                return None
            if problem:
                self._log(algo, f"{why[:1].upper()}{why[1:]}: held back, GTT {algo['protect']} could not be cancelled "
                                f"first ({problem}). Trying again.")
                return None
        held = algo["position"]
        algo["adds_done"] = done + 1
        out = self._send(algo, "BUY", why, fallback_price=price, quantity=shares, add=done + 1)
        if algo["position"] == held and not algo["pending"]:
            self._log(algo, f"Add {done + 1} not bought; it is not tried again.")
            if algo["position"] and not algo["protect"]:
                self._protect(algo)               # the GTT went before the buy: put it back
        return out

    def _stopped_out(self, algo: dict, kind: str) -> None:
        """After a stoploss exit: block the plain re-entry and, when allowed, arm a re-entry."""
        algo["blocked"] = True
        left = algo.get("reentries_left") or 0
        algo["rearm"] = ({"price": algo["average_price"], "left": left}
                         if kind == "stoploss" and left > 0 else None)

    def _reentry_due(self, algo: dict, price: float | None) -> bool:
        rearm = algo.get("rearm")
        if not rearm or algo["position"] or not price:
            return False
        return self.rules(algo).reentry_mode == "at_once" or price >= rearm["price"]

    def _mark_entry(self, algo: dict, reentry: bool) -> None:
        if reentry:
            algo["reentries_left"] = max((algo["rearm"] or {}).get("left", 1) - 1, 0)
        else:
            algo["reentries_left"] = self.rules(algo).reentry
        algo["rearm"] = None

    # -- fresh buy signals ---------------------------------------------------

    def _not_fresh(self, algo: dict, bars: pd.DataFrame, j: int, start: int, counted: int, price: float | None,
                   fmt: str, why_none: str = "") -> dict | None:
        """None when the buy signal that began on bar ``start`` may be bought now (after bar ``j``), else the
        result that says why not. ``counted`` is the bar its age is counted from. Logged once per signal."""
        late, late_pct = algo.get("late_candles") or 0, algo.get("late_max_pct") or 1.0
        signal_close = float(bars["Close"].iloc[start]) if start >= 0 else 0.0
        why = late_entry_check(j - counted if start >= 0 else -1, late, late_pct, signal_close, price)
        if why is None:
            algo["stale_from"] = None
            return None
        last_bar = bars.index[j].strftime(fmt)
        key = f"{why}:{bars.index[start].strftime(fmt) if start >= 0 else bars.index[j].strftime('%Y-%m-%d')}"
        message = None
        if algo.get("stale_from") != key:
            algo["stale_from"] = key
            if why == "none":
                message = why_none or f"{last_bar}: no new buy signal."
            elif why == "old":
                age = j - counted
                began = bars.index[start].strftime(fmt)
                since = f"at least the {began} candle (the oldest one read)" if start == 0 else f"the {began} candle"
                allowed = (f" or up to {late} candle{'s' if late > 1 else ''} after it" if late else "")
                message = (f"{last_bar}: the strategy has said buy since {since}, {age} candle{'s' if age > 1 else ''} "
                           f"ago, so this is not a new buy signal. The algo buys only on the candle where a buy "
                           f"signal starts{allowed}. Waiting for the next one.")
            else:
                message = (f"{last_bar}: late buy not taken: the price ₹{price:,.2f} is "
                           f"{(price / signal_close - 1) * 100:.1f}% above the ₹{signal_close:,.2f} close of the "
                           f"{bars.index[start].strftime(fmt)} signal candle, more than the {late_pct:g}% allowed.")
        status = "Running: waiting for today's buy signal" if why == "none" else "Running: waiting for a new buy signal"
        return self._result(algo, status, True, message)

    # -- daily ---------------------------------------------------------------

    def _daily(self, algo: dict, force: bool) -> dict:
        cfg, window, now = self.desk.settings.all(), self.desk.window_status(), self._now()
        today = now.strftime("%Y-%m-%d")

        if algo["protect"]:
            self._check_protection(algo)

        # 0. Book profit in steps, and add to winners, on the live price during market hours.
        if not algo["queued"] and (self.steps_left(algo) or self.adds_left(algo)) and market.session_status(now)["open"]:
            live_price = self.desk.last_price("{}:{}".format(*kite_instrument(algo["symbol"])))[0]
            stepped = self._profit_step(algo, live_price)
            if stepped:
                return stepped
            added = self._scale_in(algo, live_price, window["entries"] if cfg["enforce_trade_window"] else True)
            if added:
                return added

        # 1. Send an order queued by an earlier evaluation, once the window allows it.
        if algo["queued"]:
            side = algo["queued"]["side"]
            allowed = (window["entries"] if side == "BUY" else window["market"]) if cfg["enforce_trade_window"] else True
            if not allowed:
                return self._result(algo, f"Running: {side} queued for {cfg['trade_start']}", True)
            if side == "BUY" and cfg["kill_switch"]:
                return self._result(algo, "Blocked: kill switch is on", False, "BUY held back: the kill switch is on.")
            if side == "BUY" and self._held(algo):
                return self._result(algo, "Running: new buys held", True,
                                    f"BUY held back: {self._held_words(algo)}.")
            return self._send(algo, side, algo["queued"]["reason"])

        # 2. Read the latest finished daily candle.
        due = force or (market.is_trading_day(now) and RUN_AFTER <= now.time() <= RUN_UNTIL and algo["last_bar"] != today)
        if not due:
            return self._result(algo, algo["status"] if algo["status"].startswith("Running") else
                                f"Running: {self._holding(algo)}", True)
        try:
            bars = data.history(algo["symbol"], fetch=self.fetch, max_age=FRESH_SECONDS)
        except data.NoData as exc:
            return self._result(algo, "Blocked: no price data", False, f"No price data: {exc}")
        if bars.index[-1].strftime("%Y-%m-%d") == today and now.time() < market.CLOSE:
            bars = bars.iloc[:-1]      # today's candle is still forming; a signal needs a close
            if len(bars) < 2:
                return self._result(algo, "Blocked: no price data", False, "Not enough price history.")
        last_bar = bars.index[-1].strftime("%Y-%m-%d")
        if not force and (algo["last_bar"] == last_bar or last_bar != today):
            return self._result(algo, "Waiting for today's bar", False)
        try:
            held = self._strategy(algo).positions(bars, algo["params"])
            target = int(held.iloc[-1])
        except ValueError as exc:
            return self._result(algo, "Blocked: strategy error", False, f"Strategy error: {exc}")
        close = float(bars["Close"].iloc[-1])
        algo["last_signal"] = {"bar": last_bar, "target": target, "close": round(close, 2)}
        algo["last_bar"] = last_bar
        if target == 0:
            algo["seen_flat"], algo["blocked"], algo["rearm"] = True, False, None

        side = None
        reason = f"{last_bar} signal"
        limit = algo.get("max_hold_days") or 0
        if algo["position"] and limit and not algo["pending"] and self._days_held(algo) + 1 >= limit:
            # Sold at the next open: that session is the limit-th trading day after the buy.
            side, reason = "SELL", f"held {limit} day{'s' if limit > 1 else ''}"
            algo["blocked"], algo["rearm"] = True, None
        elif target == 1 and algo["position"] == 0:
            if algo["blocked"] and self._reentry_due(algo, float(bars["High"].iloc[-1])):
                self._mark_entry(algo, reentry=True)
                reason = f"{last_bar} re-entry after stoploss"
            elif algo["blocked"]:
                waiting = (f"; re-entry when the price is back at ₹{algo['rearm']['price']:,.2f}"
                           if algo.get("rearm") else "; no re-entry until the strategy goes flat")
                status = "Running: waiting to re-enter" if algo.get("rearm") else "Running: waiting for the signal to reset"
                return self._result(algo, status, True,
                                    f"{last_bar}: still a buy after the target or stoploss exit{waiting}.")
            else:
                # Only a fresh signal: the day the strategy turned to buy (sent at the next trade window).
                j = len(bars) - 1
                start = signal_start(run_starts(held.to_numpy() > 0), j)
                stale = self._not_fresh(algo, bars, j, start, start, close, "%Y-%m-%d")
                if stale:
                    return stale
                self._mark_entry(algo, reentry=False)
            side = "BUY"
        elif target == 0 and algo["position"] > 0:
            side = "SELL"
        if side is None:
            if algo["position"]:
                self._trail_daily(algo, close)
            return self._result(algo, f"Running: {self._holding(algo)}", True,
                                f"{last_bar}: no change, {self._holding(algo)} (close ₹{close:,.2f}).")
        if side == "BUY" and cfg["kill_switch"]:
            algo["queued"] = {"side": side, "reason": reason}
            return self._result(algo, "Blocked: kill switch is on", False,
                                f"{last_bar}: BUY signal held back: the kill switch is on.")
        if side == "BUY" and self._held(algo):
            algo["queued"] = {"side": side, "reason": reason}
            return self._result(algo, "Running: new buys held", True,
                                f"{last_bar}: BUY signal held back: {self._held_words(algo)}.")
        if cfg["enforce_trade_window"]:
            allowed = window["entries"] if side == "BUY" else window["market"]
            if not allowed:
                algo["queued"] = {"side": side, "reason": reason}
                return self._result(algo, f"Running: {side} queued for {cfg['trade_start']}", True,
                                    f"{last_bar}: {side} signal (close ₹{close:,.2f}). Queued for the next "
                                    f"trade window at {cfg['trade_start']} IST.")
        return self._send(algo, side, reason, fallback_price=close)

    # -- intraday ------------------------------------------------------------

    def _intraday(self, algo: dict, force: bool) -> dict:
        window, now = self.desk.window_status(), self._now()
        cfg = self.desk.settings.all()
        carry = positional(algo)
        if not window["market"] and carry:
            # Held overnight: nothing to do until the market opens. The GTT (if any) guards it at the broker.
            return self._result(algo, f"Running: market closed, {self._holding(algo)}", True)
        if not window["market"]:
            if algo["position"] and algo["mode"] == "paper":
                # Missed the square-off (the desk was down): nothing is carried overnight.
                return self._result(algo, "Blocked: position left open", False,
                                    f"Holding {algo['position']} after the close. Paper positions are not "
                                    f"carried overnight; stop the algo and clear the position.")
            algo["blocked"], algo["rearm"] = False, None
            return self._result(algo, "Running: market closed", True)

        instrument = "{}:{}".format(*kite_instrument(algo["symbol"]))
        price, _ = self.desk.last_price(instrument)
        # A positional algo's buys: inside market hours, and inside the trade window only when Settings enforces it.
        entries_open = (window["entries"] if cfg["enforce_trade_window"] else window["market"]) if carry else window["entries"]

        if carry and algo["protect"]:
            self._check_protection(algo)         # the GTT may have sold it at the open, before this check

        # 1a. Positional: the holding limit.
        limit = algo.get("max_hold_days") or 0
        if carry and algo["position"] and limit and self._days_held(algo) >= limit:
            algo["blocked"], algo["rearm"] = True, None
            return self._send(algo, "SELL", f"held {limit} day{'s' if limit > 1 else ''}", fallback_price=price)

        # 1. Intraday: square-off time, sell and stop for the day.
        if not carry and window["square_off"]:
            if algo["position"]:
                return self._send(algo, "SELL", f"square-off at {cfg['square_off']}", fallback_price=price)
            return self._result(algo, "Running: done for the day", True)

        # 2. Intraday: the daily loss limit was hit, close out and stay out. Positional positions are held, like
        # delivery holdings; the kill switch stops new buys.
        if not carry and algo["position"] and self.desk.flattening(algo["mode"], now.strftime("%Y-%m-%d")):
            algo["blocked"] = True
            return self._send(algo, "SELL", "daily loss limit", fallback_price=price)

        # 3. Stoploss, target, trailing stoploss and stoploss to cost, on the live price.
        if algo["position"] and price:
            entry = algo["average_price"]
            algo["peak"] = max(algo.get("peak") or entry, price)
            stop, kind, goal = self._levels(algo)
            if stop is not None and price <= stop:
                self._stopped_out(algo, kind)
                return self._send(algo, "SELL", f"{kind} ₹{stop:,.2f} (bought at ₹{entry:,.2f}), price ₹{price:,.2f}")
            if goal is not None and price >= goal:
                algo["blocked"], algo["rearm"] = True, None
                return self._send(algo, "SELL", f"target ₹{goal:,.2f} (bought at ₹{entry:,.2f}), price ₹{price:,.2f}")
            stepped = self._profit_step(algo, price)
            if stepped:
                return stepped
            added = self._scale_in(algo, price, entries_open)
            if added:
                return added

        # 3b. A re-entry after a stoploss, while the strategy still says buy.
        if (algo.get("rearm") and (algo["last_signal"] or {}).get("target") == 1 and entries_open
                and not self.desk.settings.get("kill_switch") and not self._held(algo)
                and self._reentry_due(algo, price)):
            self._mark_entry(algo, reentry=True)
            return self._send(algo, "BUY", f"re-entry after stoploss at ₹{price:,.2f}", fallback_price=price)

        # 3. The latest finished candle, read once per candle.
        minutes = data.INTERVALS[algo["interval"]]["minutes"]
        naive_now = now.replace(tzinfo=None)
        retry = self._retry_at.get(algo["id"])
        if not force and retry and retry > now:
            return self._result(algo, algo["status"], True)
        try:
            bars = self._candles(algo, instrument, naive_now)
        except (data.NoData, KiteError) as exc:
            self._retry_at[algo["id"]] = now + timedelta(minutes=1)
            return self._result(algo, "Blocked: no candle data", False, f"No candles: {exc}")
        bars = bars[bars.index + pd.Timedelta(minutes=minutes) <= naive_now]       # drop the forming candle
        bars_today = bars[bars.index.normalize() == pd.Timestamp(naive_now.date())]
        if bars_today.empty:
            self._retry_at[algo["id"]] = now + timedelta(minutes=1)
            return self._result(algo, "Running: waiting for today's first candle", True)
        stamp = bars.index[-1]
        last_bar = stamp.strftime("%Y-%m-%d %H:%M")
        age = (naive_now - (stamp + pd.Timedelta(minutes=minutes))).total_seconds() / 60
        if age > max(2 * minutes, 10):
            self._retry_at[algo["id"]] = now + timedelta(minutes=1)
            return self._result(algo, "Blocked: candles are delayed", False,
                                f"The newest finished candle is {age:.0f} minutes old. Not trading on stale "
                                f"data. Kite's historical-data add-on gives live candles.")
        if algo["last_bar"] == last_bar and not force:
            self._retry_at[algo["id"]] = now + timedelta(seconds=45)
            return self._result(algo, f"Running: {self._holding(algo)}", True)
        try:
            strategy = self._strategy(algo)
            held = strategy.positions(bars, algo["params"])
            target = int(held.iloc[-1])
            # Intraday: a buy latched on an earlier day is not carried into today. Rules with their own buy
            # condition buy again only when today's candles meet it (the backtest does the same).
            signal = getattr(strategy, "entry_signal", None)
            fresh = signal(bars, algo["params"]) if signal and target == 1 and not carry else None
        except ValueError as exc:
            return self._result(algo, "Blocked: strategy error", False, f"Strategy error: {exc}")
        close = float(bars["Close"].iloc[-1])
        algo["last_bar"] = last_bar
        algo["last_signal"] = {"bar": last_bar, "target": target, "close": round(close, 2)}
        if carry and algo["position"] and target == 1:
            self._trail_daily(algo, close)         # a trailing stoploss moves the GTT up, once a candle
        if target == 0:
            algo["blocked"], algo["rearm"] = False, None
        if target == 0 and algo["position"]:
            return self._send(algo, "SELL", f"{last_bar} signal", fallback_price=price or close)
        if target == 1 and not algo["position"] and not algo["blocked"]:
            stale = self._intraday_not_fresh(algo, bars, held, fresh, carry, minutes, price or close, cfg)
            if stale:
                return stale
            if self.desk.settings.get("kill_switch"):
                return self._result(algo, "Blocked: kill switch is on", False,
                                    f"{last_bar}: BUY signal not taken: the kill switch is on.")
            if self._held(algo):
                return self._result(algo, "Running: new buys held", True,
                                    f"{last_bar}: BUY signal not taken: {self._held_words(algo)}.")
            if not entries_open:
                where = f"{cfg['trade_start']}-{cfg['trade_end']}" if not carry or cfg["enforce_trade_window"] else "market hours"
                return self._result(algo, "Running: outside the entry window", True,
                                    f"{last_bar}: BUY signal outside {where}; not taken.")
            self._mark_entry(algo, reentry=False)
            return self._send(algo, "BUY", f"{last_bar} signal", fallback_price=price or close)
        return self._result(algo, f"Running: {self._holding(algo)}", True)

    def _intraday_not_fresh(self, algo: dict, bars: pd.DataFrame, held: pd.Series, fresh: pd.Series | None,
                            carry: bool, minutes: int, price: float, cfg: dict) -> dict | None:
        """The fresh-signal check on intraday candles, counted as the backtest counts it."""
        j = len(bars) - 1
        days = bars.index.normalize()
        first_today = int(np.argmax(days == days[j]))
        fresh_starts = run_starts(fresh.to_numpy(bool)) if fresh is not None else None
        target_starts = run_starts(held.to_numpy() > 0)
        start = signal_start(target_starts, j, fresh_starts, None if carry else first_today)
        counted = start
        if start >= 0 and (not carry or cfg["enforce_trade_window"]):
            # Candles that closed before today's trade window opened do not make a signal late.
            opens = pd.Timestamp(f"{days[j]:%Y-%m-%d} {cfg['trade_start']}")
            closes = bars.index[first_today:] + pd.Timedelta(minutes=minutes)
            inside = np.flatnonzero(closes >= opens)
            counted = min(max(start, first_today + int(inside[0])) if len(inside) else j, j)
        if start >= 0 and carry and counted == first_today - 1 and j >= first_today:
            # A signal on the last candle of a session can be acted on only after today's first candle closes
            # (the backtest buys at the open): that candle does not make it late.
            counted = first_today
        return self._not_fresh(algo, bars, j, start, counted, price, "%Y-%m-%d %H:%M",
                               f"{bars.index[j]:%Y-%m-%d %H:%M}: the buy signal is from an earlier day and the buy "
                               f"rules do not hold now; an intraday trade buys only on today's signal.")

    # -- mother candle breakout (own price levels) --------------------------------------------------------------

    def _mother(self, algo: dict, force: bool) -> dict:
        """Mother candle breakout, live. The setup comes from finished candles only (``mothercandle.live_plan``, the
        backtest's own reading); during the candle after it, the live price is watched: a buy once it reaches the
        mother's high (or, entering on a close, once a candle has closed above it), then the stoploss and target as
        fixed prices, watched on the live price (and placed as a GTT on a positional trade). Each mother candle is
        traded once, and not in the candle a trade closed in, as in the backtest."""
        cfg, window, now = self.desk.settings.all(), self.desk.window_status(), self._now()
        carry = positional(algo)
        state = algo["mc"] = algo.get("mc") or {}
        if not window["market"] and carry:
            return self._result(algo, f"Running: market closed, {self._holding(algo)}", True)
        if not window["market"]:
            if algo["position"] and algo["mode"] == "paper":
                return self._result(algo, "Blocked: position left open", False,
                                    f"Holding {algo['position']} after the close. Paper positions are not "
                                    f"carried overnight; stop the algo and clear the position.")
            return self._result(algo, "Running: market closed", True)
        instrument = "{}:{}".format(*kite_instrument(algo["symbol"]))
        price, _ = self.desk.last_price(instrument)
        entries_open = (window["entries"] if cfg["enforce_trade_window"] else window["market"]) if carry else window["entries"]
        if carry and algo["protect"]:
            self._check_protection(algo)
        if state.get("trade") and not algo["position"] and not algo["pending"]:
            state["trade"], state["closed_at"] = None, now.replace(tzinfo=None).isoformat(timespec="seconds")
        trade = state.get("trade")

        limit = algo.get("max_hold_days") or 0
        if carry and algo["position"] and limit and self._days_held(algo) >= limit:
            return self._send(algo, "SELL", f"held {limit} day{'s' if limit > 1 else ''}", fallback_price=price)
        if not carry and window["square_off"]:
            if algo["position"]:
                return self._send(algo, "SELL", f"square-off at {cfg['square_off']}", fallback_price=price)
            return self._result(algo, "Running: done for the day", True)
        if not carry and algo["position"] and self.desk.flattening(algo["mode"], now.strftime("%Y-%m-%d")):
            return self._send(algo, "SELL", "daily loss limit", fallback_price=price)
        if algo["position"] and price and trade:
            hit = ("stoploss", trade["stop"]) if price <= trade["stop"] else \
                ("target", trade["target"]) if trade["target"] and price >= trade["target"] else None
            if hit:
                outcome = self._send(algo, "SELL", f"{hit[0]} ₹{hit[1]:,.2f} (mother candle {trade['mother']}), "
                                                   f"price ₹{price:,.2f}")
                if not algo["position"] and not algo["pending"]:
                    state["trade"], state["closed_at"] = None, now.replace(tzinfo=None).isoformat(timespec="seconds")
                return outcome
        if algo["position"] or algo["pending"]:
            return self._result(algo, f"Running: {self._holding(algo)}", True)

        plan = self._mother_plan(algo, instrument, now, force)
        if "status" in plan:
            return plan
        if plan["state"] == "none":
            return self._result(algo, "Running: waiting for a mother candle", True)
        if plan["mother"] == state.get("used"):
            return self._result(algo, "Running: waiting for the next mother candle", True)
        closed = state.get("closed_at")
        if closed and plan.get("bar_end") and closed >= plan["bar_end"]:
            # A trade closed during this candle: the backtest takes no new entry in it either.
            return self._result(algo, "Running: waiting for the candle to finish", True)
        if algo["params"].get("trend") and plan.get("trend") != 1:
            return self._result(algo, "Running: bigger trend not up", True,
                                f"Mother candle {plan['mother']} (₹{plan['low']:,.2f}-₹{plan['high']:,.2f}): no buy, "
                                f"the bigger trend ({plan.get('trend_from') or 'market structure'}) is not up.")
        buy = plan["buy"]
        armed = plan["state"] == "armed"
        if armed and not (price and price >= plan["high"]):
            return self._result(algo, f"Running: buy above ₹{plan['high']:,.2f}", True,
                                f"Mother candle {plan['mother']}: buys above ₹{plan['high']:,.2f}; stoploss "
                                f"₹{buy['stop']:,.2f}" + (f", target ₹{buy['target']:,.2f}" if buy["target"] else "")
                                + f" ({plan['candles_left']} candle{'s' if plan['candles_left'] != 1 else ''} left).")
        if not armed and plan.get("go") != 1:
            return self._result(algo, "Running: waiting for the next mother candle", True)
        if not entries_open:
            where = f"{cfg['trade_start']}-{cfg['trade_end']}" if not carry or cfg["enforce_trade_window"] else "market hours"
            return self._result(algo, "Running: outside the entry window", True,
                                f"Mother candle {plan['mother']} broke out outside {where}; not taken.")
        if cfg["kill_switch"]:
            return self._result(algo, "Blocked: kill switch is on", False, "Breakout buy not taken: the kill switch is on.")
        if self._held(algo):
            return self._result(algo, "Running: new buys held", True,
                                f"Breakout buy not taken: {self._held_words(algo)}.")
        state["used"] = plan["mother"]
        if not price:
            return self._result(algo, "Blocked: no price", False, "Breakout buy not taken: no live price.")
        if buy["target"] and price >= buy["target"]:
            return self._result(algo, "Running: waiting for the next mother candle", True,
                                f"Mother candle {plan['mother']}: price ₹{price:,.2f} is already past the target "
                                f"₹{buy['target']:,.2f}; not bought.")
        if price <= buy["stop"]:
            return self._result(algo, "Running: waiting for the next mother candle", True,
                                f"Mother candle {plan['mother']}: price ₹{price:,.2f} is at or under the stoploss "
                                f"₹{buy['stop']:,.2f}; not bought.")
        state["trade"] = {"stop": buy["stop"], "target": buy["target"], "mother": plan["mother"],
                          "level": plan["high"]}
        self._mark_entry(algo, reentry=False)
        how = (f"price ₹{price:,.2f} crossed the mother candle's high ₹{plan['high']:,.2f}" if armed else
               f"a candle closed above the mother candle's high ₹{plan['high']:,.2f}")
        outcome = self._send(algo, "BUY", f"mother candle {plan['mother']} breakout: {how}", fallback_price=price)
        if not algo["position"] and not algo["pending"]:
            state["trade"] = None                  # not sent (refused, or the budget is too small)
        return outcome

    def _rules(self, algo: dict, strategy, force: bool) -> dict:
        """A rule strategy with a plan (desk/ruleplan.py), live. The backtest's own walk over the finished candles says
        whether an entry is due (at the open after a signal, or an order at a level for a few candles) and with what
        stoploss and target; the live price fills the order and is watched for the stoploss and target. The exit rules
        are read on each finished candle. Buys only (a stock algo does not sell short). One trade at a time: while the
        backtest's walk is inside a trade the algo took no part in, it waits, as the backtest would."""
        from . import ruleplan

        cfg, window, now = self.desk.settings.all(), self.desk.window_status(), self._now()
        carry = positional(algo)
        state = algo["rp"] = algo.get("rp") or {}
        spec = strategy.spec
        if not window["market"] and carry:
            return self._result(algo, f"Running: market closed, {self._holding(algo)}", True)
        if not window["market"]:
            if algo["position"] and algo["mode"] == "paper":
                return self._result(algo, "Blocked: position left open", False,
                                    f"Holding {algo['position']} after the close. Paper positions are not carried "
                                    f"overnight; stop the algo and clear the position.")
            return self._result(algo, "Running: market closed", True)
        instrument = "{}:{}".format(*kite_instrument(algo["symbol"]))
        price, _ = self.desk.last_price(instrument)
        if carry and algo["protect"]:
            self._check_protection(algo)
        if state.get("trade") and not algo["position"] and not algo["pending"]:
            state["trade"] = None
        trade = state.get("trade")
        limit = algo.get("max_hold_days") or 0
        if carry and algo["position"] and limit and self._days_held(algo) >= limit:
            return self._send(algo, "SELL", f"held {limit} day{'s' if limit > 1 else ''}", fallback_price=price)
        if not carry and window["square_off"]:
            if algo["position"]:
                return self._send(algo, "SELL", f"square-off at {cfg['square_off']}", fallback_price=price)
            return self._result(algo, "Running: done for the day", True)
        if not carry and algo["position"] and self.desk.flattening(algo["mode"], now.strftime("%Y-%m-%d")):
            return self._send(algo, "SELL", "daily loss limit", fallback_price=price)
        if algo["position"] and price and trade:
            plan = spec.get("plan") or {}
            if plan.get("to_cost_r") and trade.get("risk") and not trade.get("to_cost") \
                    and price - trade["entry"] >= plan["to_cost_r"] * trade["risk"]:
                trade.update(stop=trade["entry"], to_cost=True)
                self._log(algo, f"Stoploss moved to cost ₹{trade['entry']:,.2f}.")
            hit = None
            if trade.get("stop") is not None and price <= trade["stop"]:
                hit = ("stoploss to cost" if trade.get("to_cost") else "stoploss", trade["stop"])
            elif trade.get("target") is not None and price >= trade["target"]:
                hit = ("target", trade["target"])
            if hit:
                return self._send(algo, "SELL", f"{hit[0]} ₹{hit[1]:,.2f}, price ₹{price:,.2f}")
        reading = self._rules_reading(algo, strategy, instrument, now, force, carry, cfg)
        if "status" in reading:
            return reading
        if algo["position"] and trade and reading.get("exit_long") and reading["bar"] > trade.get("since", ""):
            return self._send(algo, "SELL", f"exit rule on the {reading['bar']} candle", fallback_price=price)
        if algo["position"] or algo["pending"]:
            return self._result(algo, f"Running: {self._holding(algo)}", True)
        pending = reading.get("pending")
        if reading.get("sim_open"):
            return self._result(algo, "Running: waiting (the backtest would still be in a trade)", True)
        if not pending or pending["side"] != 1:
            return self._result(algo, "Running: waiting for a signal", True)
        if pending["signal"] == state.get("used"):
            return self._result(algo, "Running: waiting for the next signal", True)
        entries_open = (window["entries"] if cfg["enforce_trade_window"] else window["market"]) if carry else window["entries"]
        if not entries_open:
            return self._result(algo, "Running: outside the entry window", True)
        if pending["kind"] == "stop" and not (price and price >= pending["level"]):
            return self._result(algo, f"Running: buy above ₹{pending['level']:,.2f}", True)
        if pending["kind"] == "limit" and not (price and price <= pending["level"]):
            return self._result(algo, f"Running: buy at or under ₹{pending['level']:,.2f}", True)
        if cfg["kill_switch"]:
            return self._result(algo, "Blocked: kill switch is on", False, "Buy not taken: the kill switch is on.")
        if self._held(algo):
            return self._result(algo, "Running: new buys held", True,
                                f"Buy not taken: {self._held_words(algo)}.")
        state["used"] = pending["signal"]
        if not price:
            return self._result(algo, "Blocked: no price", False, "Buy not taken: no live price.")
        stop, target, why = ruleplan.levels_for(spec, reading["_live"], price)
        if why:
            return self._result(algo, "Running: waiting for the next signal", True,
                                f"Signal {pending['signal']}: not bought, {why} (price ₹{price:,.2f}).")
        state["trade"] = {"entry": price, "stop": stop, "target": target, "signal": pending["signal"],
                          "risk": abs(price - stop) if stop is not None else None, "since": reading["bar"]}
        self._mark_entry(algo, reentry=False)
        how = {"next_open": "at the open after the signal", "stop": f"price crossed ₹{pending['level']:,.2f}",
               "limit": f"price came back to ₹{pending['level']:,.2f}"}[pending["kind"]]
        outcome = self._send(algo, "BUY", f"signal {pending['signal']}: {how}"
                             + (f"; stoploss ₹{stop:,.2f}" if stop is not None else "")
                             + (f", target ₹{target:,.2f}" if target is not None else ""), fallback_price=price)
        if not algo["position"] and not algo["pending"]:
            state["trade"] = None
        return outcome

    def _rules_reading(self, algo: dict, strategy, instrument: str, now, force: bool, carry: bool, cfg: dict) -> dict:
        """The walk over the finished candles, read once per candle; or an outcome (``status``) on missing data."""
        from . import ruleplan

        naive_now = now.replace(tzinfo=None)
        daily = algo["interval"] == "1d"
        cached = self._rule_readings.get(algo["id"])
        if cached and not force and cached["valid_until"] > naive_now.isoformat(timespec="seconds") \
                and cached["strategy"] is strategy.spec:
            return cached
        try:
            bars, source = self._mother_bars(algo, instrument, naive_now)
        except (data.NoData, KiteError) as exc:
            self._retry_at[algo["id"]] = now + timedelta(minutes=1)
            return self._result(algo, "Blocked: no candle data", False, f"No candles: {exc}")
        minutes = data.INTERVALS[algo["interval"]]["minutes"]
        if daily:
            today = pd.Timestamp(naive_now.date())
            bars = bars[bars.index.normalize() < today]
            valid_until = (today + pd.Timedelta(days=1)).isoformat()
        else:
            bars = bars[bars.index + pd.Timedelta(minutes=minutes) <= naive_now]
            if bars.empty:
                return self._result(algo, "Running: waiting for candles", True)
            age = (naive_now - (bars.index[-1] + pd.Timedelta(minutes=minutes))).total_seconds() / 60
            if age > max(2 * minutes, 10) and naive_now.time() < clock_time(15, 30):
                self._retry_at[algo["id"]] = now + timedelta(minutes=1)
                return self._result(algo, "Blocked: candles are delayed", False,
                                    f"The newest finished candle is {age:.0f} minutes old. Not trading on stale data.")
            valid_until = (bars.index[-1] + pd.Timedelta(minutes=2 * minutes)).isoformat()
        if len(bars) < 30:
            return self._result(algo, "Blocked: too few candles", False, f"Only {len(bars)} candles from {source}.")
        window = None if carry else (cfg["trade_start"], cfg["trade_end"], cfg["square_off"])
        try:
            live = ruleplan.live_state(strategy.spec, bars, may_long=True, may_short=False,
                                       intraday=not daily and not carry, window=window)
        except ValueError as exc:
            return self._result(algo, "Blocked: strategy error", False, f"Strategy error: {exc}")
        bar = bars.index[-1].strftime("%Y-%m-%d %H:%M")
        reading = {"pending": live["pending"], "sim_open": live["sim_open"], "exit_long": live["exit_long"], "bar": bar,
                   "valid_until": valid_until, "source": source, "_live": live, "strategy": strategy.spec}
        self._rule_readings[algo["id"]] = reading
        algo["last_bar"] = bar
        algo["last_signal"] = {"bar": bar, "target": 1 if live["pending"] else 0,
                               "close": round(float(bars["Close"].iloc[-1]), 2)}
        return reading

    def _mother_plan(self, algo: dict, instrument: str, now, force: bool) -> dict:
        """The setup from the latest finished candles, read once per candle (the broker first, Yahoo when it cannot
        serve them). Returns the plan, or an outcome (with ``status``) when the candles cannot be read."""
        from . import mothercandle

        state = algo["mc"]
        naive_now = now.replace(tzinfo=None)
        daily = algo["interval"] == "1d"
        cached = state.get("plan")
        if cached and not force and cached.get("valid_until", "") > naive_now.isoformat(timespec="seconds"):
            return cached
        retry = self._retry_at.get(algo["id"])
        if not force and retry and retry > now and cached:
            return cached
        try:
            bars, source = self._mother_bars(algo, instrument, naive_now)
        except (data.NoData, KiteError) as exc:
            self._retry_at[algo["id"]] = now + timedelta(minutes=1)
            return self._result(algo, "Blocked: no candle data", False, f"No candles: {exc}")
        minutes = data.INTERVALS[algo["interval"]]["minutes"]
        if daily:
            today = pd.Timestamp(naive_now.date())
            bars = bars[bars.index.normalize() < today]          # today's candle is still forming
            previous = today - pd.Timedelta(days=1)
            while not market.is_trading_day(datetime.combine(previous.date(), clock_time(12), tzinfo=market.IST)):
                previous -= pd.Timedelta(days=1)
            if bars.empty or bars.index[-1].normalize() < previous:
                self._retry_at[algo["id"]] = now + timedelta(minutes=5)
                last = bars.index[-1].strftime("%d %b") if len(bars) else "none"
                return self._result(algo, "Blocked: candles are not up to date", False,
                                    f"The latest day candle from {source} is {last}, not {previous:%d %b}. Not "
                                    f"trading on an old setup.")
            bar_end = today
            valid_until = (today + pd.Timedelta(days=1)).isoformat()
        else:
            bars = bars[bars.index + pd.Timedelta(minutes=minutes) <= naive_now]
            if bars.empty or bars.index[-1].normalize() != pd.Timestamp(naive_now.date()):
                self._retry_at[algo["id"]] = now + timedelta(minutes=1)
                return {"state": "none", "why": "waiting for today's first candle"}
            age = (naive_now - (bars.index[-1] + pd.Timedelta(minutes=minutes))).total_seconds() / 60
            if age > max(2 * minutes, 10):
                self._retry_at[algo["id"]] = now + timedelta(minutes=1)
                return self._result(algo, "Blocked: candles are delayed", False,
                                    f"The newest finished candle is {age:.0f} minutes old. Not trading on stale "
                                    f"data. Your broker's historical data gives live candles.")
            bar_end = bars.index[-1] + pd.Timedelta(minutes=minutes)
            valid_until = (bar_end + pd.Timedelta(minutes=minutes)).isoformat()
        bigger, trend_from = None, None
        if algo["params"].get("trend"):
            if daily:
                trend_from = f"weekly market structure on {source} day candles"
            else:
                bigger, trend_from = self._mother_trend_days(algo, naive_now)
        try:
            plan = mothercandle.live_plan(bars, algo["params"], intraday=not daily, now=naive_now, bigger=bigger)
        except ValueError as exc:
            return self._result(algo, "Blocked: strategy error", False, f"Strategy error: {exc}")
        plan.update(bar=bars.index[-1].strftime("%Y-%m-%d %H:%M"), source=source, trend_from=trend_from,
                    bar_end=pd.Timestamp(bar_end).isoformat(), valid_until=valid_until)
        state["plan"] = plan
        algo["last_bar"] = plan["bar"]
        algo["last_signal"] = {"bar": plan["bar"], "target": 1 if plan["state"] != "none" else 0,
                               "close": round(float(bars["Close"].iloc[-1]), 2)}
        return plan

    def _mother_trend_days(self, algo: dict, naive_now) -> tuple[pd.DataFrame | None, str]:
        """Day candles for the bigger (daily) trend of an intraday mother candle algo, read once a day (the broker first,
        Yahoo otherwise), and where they came from. None when neither serves them: the trend is then read on days
        built from the algo's own candles, as the backtest does when it cannot load day candles."""
        from . import mothercandle, structure

        symbol, today = algo["symbol"], naive_now.strftime("%Y-%m-%d")
        cached = self._trend_days.get(symbol)
        if cached and cached[0] == today:
            return cached[1], cached[2]
        since = (naive_now - timedelta(days=mothercandle.TREND_DAILY_DAYS)).strftime("%Y-%m-%d")
        try:
            frame, meta = structure.load(self.desk.kite if self.fetch is None else None, symbol, "1d", naive_now,
                                         fetch=self.fetch, start=since)
            entry = (today, frame, f"daily market structure on {meta['name']} day candles")
        except data.NoData as exc:
            logger.warning("mother candle %s: no day candles for the bigger trend: %s", symbol, exc)
            entry = (today, None, "daily market structure on days built from the algo's candles (day candles could "
                                  "not be loaded)")
        if entry[1] is not None:
            self._trend_days[symbol] = entry      # a failure is tried again on the next candle
        return entry[1], entry[2]

    def _mother_bars(self, algo: dict, instrument: str, naive_now) -> tuple[pd.DataFrame, str]:
        """Finished and forming candles for the mother candle algo, and who served them."""
        if algo["interval"] != "1d":
            frame = self._candles(algo, instrument, naive_now)
            return frame, frame.attrs.get("source", "your broker or Yahoo")
        kite, problem = self.desk.kite, ""
        broker = getattr(kite, "label", "") or "Kite"
        if self.fetch is None and kite.connected and "get_historical_data" in kite.tools:
            try:
                start = (naive_now - timedelta(days=MOTHER_DAILY_DAYS)).strftime("%Y-%m-%d")
                frame = data.kite_range(kite, algo["symbol"], "1d", start, naive_now.strftime("%Y-%m-%d"),
                                        reference=lambda: data.history(algo["symbol"], fetch=self.fetch))
                if len(frame) >= 30:
                    return frame, broker
                problem = f"{broker} gave only {len(frame)} day candles"
            except (KiteError, data.NoData, KeyError, ValueError, TypeError) as exc:
                problem = f"{broker}: {exc}"
        elif self.fetch is None:
            problem = f"{broker} is not logged in" if not kite.connected else f"{broker}'s historical data is not available"
        try:
            return data.history(algo["symbol"], fetch=self.fetch, max_age=FRESH_SECONDS), "Yahoo"
        except data.NoData as exc:
            raise data.NoData(f"{exc} ({problem})" if problem else str(exc)) from exc

    def _candles(self, algo: dict, instrument: str, naive_now) -> pd.DataFrame:
        kite = self.desk.kite
        broker = getattr(kite, "label", "") or "Kite"
        kite_problem = ""
        if self.fetch is None and kite.connected and "get_historical_data" in kite.tools:
            # Enough days for the strategy's averages to settle; weekly or monthly pivots need the whole period before.
            need, extra = 0, 0
            with contextlib.suppress(AlgoError):
                strategy = self._strategy(algo)
                need = strategy.history_days
                extra = strategy.live_bars(data.INTERVALS[algo["interval"]]["minutes"])
            bars = max(data.live_bars_needed(algo.get("params")), min(extra, 5000))
            days = data.live_kite_days(algo["interval"], bars, need)
            try:
                frame = data.kite_frame(kite.candles(instrument, algo["interval"], naive_now - timedelta(days=days),
                                                     naive_now))
                if len(frame) >= 30:
                    frame.attrs["source"] = broker
                    return frame
                kite_problem = f"{broker} gave only {len(frame)} candles for {days} days"
            except (KiteError, KeyError, ValueError, TypeError) as exc:
                kite_problem = f"{broker}: {exc}"
        elif self.fetch is None:
            kite_problem = (f"{broker} is not logged in" if not kite.connected
                            else f"{broker}'s historical data is not available")
        try:
            frame = data.candles(algo["symbol"], algo["interval"], fetch=self.fetch, max_age=20).copy()
            frame.attrs["source"] = "Yahoo"
            return frame
        except data.NoData as exc:
            raise data.NoData(f"{exc} ({kite_problem})" if kite_problem else str(exc)) from exc

    # -- orders --------------------------------------------------------------

    def _send(self, algo: dict, side: str, reason: str, fallback_price: float | None = None,
              quantity: int | None = None, step: int | None = None, add: int | None = None) -> dict:
        """Place one order. A SELL sells the whole position, or ``quantity`` shares of it for profit step ``step``.
        A BUY spends the budget (with adds, the part left for the first buy), or buys ``quantity`` for add ``add``."""
        cfg = self.desk.settings.all()
        live = algo["mode"] == "live"
        exchange, tradingsymbol = kite_instrument(algo["symbol"])
        reference, _ = self.desk.last_price(f"{exchange}:{tradingsymbol}")
        reference = reference or fallback_price
        if not reference:
            return self._result(algo, "Blocked: no price", False, f"{side} ({reason}): no price available.")
        buffer = cfg["limit_buffer_pct"] / 100
        price = market.round_to_tick(reference * (1 + buffer if side == "BUY" else 1 - buffer), side)
        part = side == "SELL" and quantity is not None and quantity < algo["position"]
        adding = side == "BUY" and add is not None and quantity is not None
        if side == "BUY":
            quantity = quantity if adding else int(
                scalein.of(algo.get("adds")).first_budget(algo["budget"], price) // price)
        else:
            quantity = quantity if part else algo["position"]
        if quantity < 1:
            algo["queued"] = None
            return self._result(algo, "Running: budget too small", True,
                                f"{side} ({reason}): ₹{algo['budget']:,.0f} does not buy one share at ₹{price:,.2f}.")
        if side == "SELL" and algo["protect"]:
            # The GTT must go before the sell: left active, it could fire later and sell shares that are no longer
            # this algo's (another algo's, or your own, in the same stock).
            problem = self._drop_protection(algo)
            if problem == "triggered":
                self._check_protection(algo)                # the GTT has sold the position already
                algo["queued"] = None
                return self._result(algo, f"Running: {self._holding(algo)}", True)
            if problem:
                self._retry_at[algo["id"]] = self._now() + (RETRY if algo["interval"] == "1d" else timedelta(minutes=1))
                if algo["interval"] == "1d":
                    algo["queued"] = {"side": side, "reason": reason}
                return self._result(algo, "Blocked: target/stoploss GTT not cancelled", False,
                                    f"SELL ({reason}) held back: could not cancel GTT {algo['protect']} first "
                                    f"({problem}). Trying again.")
        session_open = market.session_status(self._now())["open"]
        order = {"exchange": exchange, "tradingsymbol": tradingsymbol, "side": side, "quantity": quantity,
                 "product": algo["product"], "order_type": "LIMIT", "price": price,
                 "variety": "regular" if not live or session_open else "amo"}
        try:
            placed = self.desk.auto_place(order, algo["mode"], f"algo:{algo['name']}")
        except OrderRejected as exc:
            needs_login = "log in" in str(exc).lower() or "login" in str(exc).lower()
            self._retry_at[algo["id"]] = self._now() + (RETRY if algo["interval"] == "1d" else timedelta(minutes=1))
            if algo["interval"] == "1d":
                algo["queued"] = {"side": side, "reason": reason}      # a daily signal is not lost: it retries
            return self._result(algo, "Blocked: Kite needs a login" if needs_login else "Blocked: order refused",
                                False, f"{side} {quantity} ({reason}) refused: {exc}")
        algo["queued"] = None
        if live:
            algo["pending"] = {"order_id": placed.get("order_id"), "side": side, "quantity": quantity,
                               "price": price, "variety": order["variety"],
                               "placed": self._now().strftime("%Y-%m-%d %H:%M"), "step": step if part else None,
                               "add": add if adding else None}
            return self._result(algo, "Running: order sent", True,
                                f"Sent {side} {quantity} at limit ₹{price:,.2f} ({order['variety']}, {reason}), "
                                f"order {placed.get('order_id')}. Not yet filled.")
        self._apply_fill(algo, side, quantity, placed["fill_price"])
        self._log(algo, f"Paper {side} {quantity} filled at ₹{placed['fill_price']:,.2f} ({reason})."
                  + (f" {algo['position']} shares held for the next step or the exit." if part else ""))
        if part:
            self.desk.notifier.notify(f"Algo “{algo['name']}” booked profit on {quantity} shares",
                                      f"{reason} · {algo['position']} still held · paper", "good")
        elif adding:
            self.desk.notifier.notify(f"Algo “{algo['name']}” added {quantity} shares",
                                      f"{reason} · {algo['position']} held · stoploss ₹{algo.get('add_stop') or 0:,.2f}"
                                      f" · paper", "good")
        elif side == "SELL" and not reason.endswith("signal"):
            self.desk.notifier.notify(f"Algo “{algo['name']}” closed its position", f"{reason} · paper", "warn")
        if side == "BUY" or part:
            self._protect(algo)               # after a partial sale or an add: a GTT for the shares held
        return self._result(algo, f"Running: {self._holding(algo)}", True)

    def _protect(self, algo: dict) -> None:
        """After a delivery buy, place the target and stoploss as a GTT."""
        if not positional(algo) or not algo["position"]:
            return
        stop, kind, goal = self._levels(algo)
        if algo.get("trail_stop") and (stop is None or algo["trail_stop"] > stop):
            stop = algo["trail_stop"]
        if stop is None and goal is None:
            return
        exchange, tradingsymbol = kite_instrument(algo["symbol"])
        target = market.round_to_tick(goal) if goal else 0
        stop = market.round_to_tick(stop) if stop else 0
        algo["stop_kind"], algo["stop_level"] = kind, stop or None
        gtt = {"exchange": exchange, "tradingsymbol": tradingsymbol, "side": "SELL", "quantity": algo["position"]}
        gtt.update({"kind": "oco", "target": target, "stop": stop} if target and stop
                   else {"kind": "single", "trigger": target or stop})
        try:
            placed = self.desk.auto_gtt(gtt, algo["mode"], f"algo:{algo['name']}")
        except OrderRejected as exc:
            self._log(algo, f"Could not place the target/stoploss GTT: {exc}. The position is unprotected.")
            return
        algo["protect"] = placed["order_id"]
        levels = " and ".join(part for part in (f"target ₹{target:,.2f}" if target else "",
                                                f"{kind} ₹{stop:,.2f}" if stop else "") if part)
        self._log(algo, f"GTT {placed['order_id']} placed: {levels}.")

    def _trail_daily(self, algo: dict, close: float) -> None:
        """Once a day, move a delivery position's stoploss up (trailing stoploss, stoploss to cost) behind the
        highest close. A stoploss only ever moves up."""
        rules = self.rules(algo)
        if not (rules.trail_every or rules.cost_after or algo["trail_pct"]):
            return
        algo["peak"] = max(algo.get("peak") or algo["average_price"], close)
        stop, kind, _ = self._levels(algo)
        if stop is None:
            return
        wanted = market.round_to_tick(stop)
        current = algo.get("trail_stop") or algo.get("stop_level") or 0
        if wanted <= current + market.TICK:
            return
        if algo["protect"]:
            problem = self._drop_protection(algo)
            if problem:
                # A second GTT next to the old one could sell the shares twice: keep the old one for now.
                self._log(algo, f"Stoploss not raised to ₹{wanted:,.2f}: GTT {algo['protect']} "
                                f"{'has triggered' if problem == 'triggered' else f'could not be cancelled ({problem})'}. "
                                f"Tried again with the next close.")
                return
        algo["trail_stop"] = wanted
        self._log(algo, f"Stoploss raised to ₹{wanted:,.2f} ({kind}; highest close ₹{algo['peak']:,.2f}).")
        self._protect(algo)

    def _drop_protection(self, algo: dict) -> str:
        """Cancel the algo's target/stoploss GTT. Returns "" once it is gone (cancelled now, or no longer listed or
        active), "triggered" when it has fired, else why it could not be cancelled; ``protect`` is cleared only
        when it is gone."""
        try:
            self.desk.cancel_gtt(algo["mode"], algo["protect"])
        except KiteError as exc:
            try:
                state = (self.desk.gtt_status(algo["mode"], algo["protect"]) or {}).get("status", "gone")
            except KiteError:
                return str(exc)
            if state == "triggered":
                return "triggered"
            if state == "active":
                return str(exc)
        algo["protect"] = None
        return ""

    def _check_protection(self, algo: dict) -> None:
        try:
            status = self.desk.gtt_status(algo["mode"], algo["protect"])
        except KiteError:
            return
        state = (status or {}).get("status", "gone")
        if state == "active":
            return
        if state == "triggered":
            leg = status.get("leg")
            fill = status.get("fill_price")
            stop = algo.get("stop_level")
            # Which side fired: the paper book says; for Kite, a fill (or price) at or under the stop means the stop.
            if leg not in ("stop", "target"):
                price = fill or self.desk.last_price("{}:{}".format(*kite_instrument(algo["symbol"])))[0]
                leg = "stop" if stop and (price is None or price <= stop * 1.01 or price < algo["average_price"]) else "target"
            where = f" at ₹{fill:,.2f}" if fill else ""
            note = "" if algo["mode"] == "paper" else " Check in Kite that its sell order filled."
            kind = algo.get("stop_kind") or "stoploss"
            self._log(algo, f"GTT {algo['protect']} triggered ({kind if leg == 'stop' else 'target'}){where}: "
                            f"position closed.{note}")
            if leg == "stop":
                self._stopped_out(algo, kind)
            else:
                algo["blocked"], algo["rearm"] = True, None
            algo.update(position=0, average_price=0.0, entry_day=None, entry_at=None)
        else:
            self._log(algo, f"GTT {algo['protect']} is {state}. The position is no longer protected by it.")
        algo["protect"] = None

    def _apply_fill(self, algo: dict, side: str, quantity: int, price: float) -> None:
        if side == "BUY":
            adding = bool(algo["position"])
            if not adding:
                algo["entry_day"] = self._now().strftime("%Y-%m-%d")
                algo["entry_at"] = self._now().strftime("%Y-%m-%d %H:%M:%S")
                algo.update(steps_done=0, adds_done=0, add_stop=None, first_price=price, first_qty=quantity,
                            risk0=0.0, adds_made=[])
            total = algo["position"] + quantity
            algo["entry_qty"] = total
            algo["average_price"] = round((algo["position"] * algo["average_price"] + quantity * price) / total, 2)
            algo["position"] = total
            if not adding:
                algo["peak"], algo["trail_stop"], algo["stop_level"] = price, None, None
                stop = self._levels(algo)[0]
                algo["risk0"] = round(quantity * (price - stop), 2) if stop is not None and stop < price else 0.0
            else:
                adds = scalein.of(algo.get("adds"))
                moved = round(scalein.stop_price(1, algo["average_price"], total, algo.get("risk0") or 0.0,
                                                 adds.stop_after), 2)
                algo["add_stop"] = max(algo.get("add_stop") or 0.0, moved)
                algo["peak"] = max(algo.get("peak") or price, price)
                algo["adds_made"] = (algo.get("adds_made") or []) + [
                    {"time": self._now().strftime("%Y-%m-%d %H:%M"), "quantity": quantity, "price": round(price, 2),
                     "stop": algo["add_stop"]}]
                self._log(algo, f"Added {quantity} shares at ₹{price:,.2f}: {total} held at an average of "
                                f"₹{algo['average_price']:,.2f}. Stoploss of every share moved to ₹{algo['add_stop']:,.2f}.")
        else:
            algo["position"] = max(algo["position"] - quantity, 0)
            if not algo["position"]:
                algo["average_price"], algo["entry_day"], algo["entry_at"] = 0.0, None, None

    def _reconcile(self, algo: dict) -> bool:
        """Settle a live order sent earlier. True once it is no longer pending."""
        pending = algo["pending"]
        row = next((o for o in self.desk.kite.orders()
                    if str(o.get("order_id")) == str(pending["order_id"])), None)
        status = str((row or {}).get("status", "")).upper()
        filled = int((row or {}).get("filled_quantity") or 0)
        placed = datetime.strptime(pending["placed"], "%Y-%m-%d %H:%M").replace(tzinfo=market.IST)
        if row is None:
            # Kite lists only the current day's orders. An order from an earlier
            # day that is gone was not carried over; treat it as not filled.
            if pending["placed"][:10] == self._now().strftime("%Y-%m-%d"):
                return False
            self._log(algo, f"Order {pending['order_id']} is no longer listed by Kite. Assuming it did not "
                            f"fill. Check your holdings and correct the algo's position if it did.")
            algo["pending"] = None
            return True
        if status == "COMPLETE" or (status in ("CANCELLED", "REJECTED") and filled):
            quantity = filled or pending["quantity"]
            price = float(row.get("average_price") or pending["price"])
            self._apply_fill(algo, pending["side"], quantity, price)
            self._log(algo, f"Order {pending['order_id']}: {pending['side']} {quantity} filled at ₹{price:,.2f}.")
            algo["pending"] = None
            if pending["side"] == "BUY" or algo["position"]:
                self._protect(algo)             # after a partial sale: a GTT for the shares left
            return True
        if status in ("CANCELLED", "REJECTED"):
            reason = row.get("status_message") or "no reason given"
            self._log(algo, f"Order {pending['order_id']} {status.lower()} unfilled ({reason}). Position unchanged.")
            if pending["side"] == "BUY" and not pending.get("add"):
                algo["seen_flat"] = True
            if pending.get("add"):
                self._log(algo, f"Add {pending['add']} not bought; it is not tried again.")
            if pending.get("step"):
                algo["steps_done"] = pending["step"] - 1      # the step was not sold: it is tried again
            algo["pending"] = None
            if algo["position"] and not algo["protect"]:
                self._protect(algo)             # the GTT went before the sell: put it back
            return True
        if algo["interval"] != "1d" and self._now() - placed > UNFILLED_AFTER:
            with contextlib.suppress(KiteError):
                self.desk.kite.cancel_order(pending["order_id"], pending.get("variety", "regular"))
                self._log(algo, f"Order {pending['order_id']} was still unfilled after "
                                f"{UNFILLED_AFTER.seconds // 60} minutes; cancel sent.")
        return False      # still open, or queued as AMO

    # -- scheduler ----------------------------------------------------------

    def due(self) -> list[str]:
        """The enabled algos with something to do now."""
        now = self._now()
        if not market.is_trading_day(now) or not self.runs():
            return []
        today, clock = now.strftime("%Y-%m-%d"), now.time()
        out = []
        with self._lock:
            for algo in self._algos.values():
                if not (algo["enabled"] or algo.get("exit_requested")) or self._retry_at.get(algo["id"], now) > now:
                    continue
                if algo.get("exit_requested"):
                    if market.OPEN <= clock < market.CLOSE or not algo["position"]:
                        out.append(algo["id"])
                    continue
                if algo["interval"] != "1d" or own_levels(algo):
                    # An intraday position left open after the close is reported; a positional one simply waits,
                    # once an order sent before the close is settled (the broker lists only the day's orders).
                    # A day-candle mother candle algo watches the price for its breakout during market hours, too.
                    if (market.OPEN <= clock < market.CLOSE or (algo["position"] and not positional(algo))
                            or algo["pending"]):
                        out.append(algo["id"])
                elif (algo["queued"] or algo["pending"] or algo["protect"] or self.steps_left(algo)
                      or self.adds_left(algo)) and (
                        market.OPEN <= clock < market.CLOSE or RUN_AFTER <= clock <= RUN_UNTIL) or RUN_AFTER <= clock <= RUN_UNTIL and algo["last_bar"] != today:
                    out.append(algo["id"])
        return out

    def _job(self, name: str, job) -> None:
        """Run one background job. A failure must not stop the others, and must not pass unseen: it is logged and
        the user is told, at most once an hour for the same job and error."""
        try:
            job()
        except Exception as exc:  # noqa: BLE001 - one job's failure must not stop the others
            logger.exception("desk job %s failed", name)
            self.desk.notifier.notify(f"{name} failed", f"{type(exc).__name__}: {exc}. It is tried again on the next "
                                      f"tick; until it works, it is not being done.", "bad",
                                      key=f"job-failed:{name}:{self._now():%Y-%m-%d %H}")

    def tick(self) -> None:
        self._job("Paper GTT check", self.desk.check_paper_gtts)
        self._job("Live fill sync", self.desk.sync_live_fills)
        self._job("Daily loss limit check", self.desk.check_loss_limit)
        self._job("Broker login check", self._watch_kite)
        for algo_id in self.due():
            try:
                outcome = self.evaluate(algo_id)
            except Exception as exc:  # noqa: BLE001 - one algo's failure must not stop the others
                logger.exception("algo %s failed", algo_id)
                name = self._algos.get(algo_id, {}).get("name", algo_id)
                self.desk.notifier.notify(f"Algo “{name}” hit an error", f"{type(exc).__name__}: {exc}. It is tried "
                                          f"again; check the algo and its position.", "bad",
                                          key=f"algo-error:{algo_id}:{self._now():%Y-%m-%d %H}")
                outcome = {"done": False}
            if not outcome["done"] and algo_id not in self._retry_at:
                daily = self._algos.get(algo_id, {}).get("interval") == "1d"
                self._retry_at[algo_id] = self._now() + (RETRY if daily else timedelta(minutes=1))
            elif outcome["done"] and self._retry_at.get(algo_id, self._now()) <= self._now():
                self._retry_at.pop(algo_id, None)
        for extra in self.extra_ticks:
            self._job(JOB_NAMES.get(getattr(extra, "__qualname__", ""), "A background job"), extra)

    def _watch_kite(self) -> None:
        """Tell the user, once a morning, that Kite has signed them out while live work is waiting on it."""
        now = self._now()
        if not market.is_trading_day(now) or not clock_time(8, 45) <= now.time() < market.CLOSE:
            return
        with self._lock:
            live = [a["name"] for a in self._algos.values() if a["enabled"] and a["mode"] == "live"]
        for names in self.extra_live:
            with contextlib.suppress(Exception):
                live += names()
        if not live or now - self._kite_checked < timedelta(minutes=10):
            return
        self._kite_checked = now
        kite, problem = self.desk.kite, None
        if not kite.connected:
            problem = "Kite is not connected."
        else:
            try:
                kite.profile()
            except KiteError as exc:
                problem = "Kite has signed you out." if exc.needs_login else None
        if problem:
            self.desk.notifier.notify("Log in to Kite", f"{problem} Live algos waiting: {', '.join(live)}. Open the desk → "
                                      f"Trade → Log in to Kite.", "bad", key=f"kite-login:{now:%Y-%m-%d}")

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()

        def loop():
            while not self._stop.wait(TICK_SECONDS):
                try:
                    self.tick()
                except Exception:  # noqa: BLE001 - the clock must keep running
                    logger.exception("desk tick failed")

        self._thread = threading.Thread(target=loop, name="desk-algos", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()


_BLANK = {
    "interval": "1d", "product": "CNC", "target_pct": 0.0, "stop_loss_pct": 0.0, "trail_pct": 0.0,
    "peak": None, "trail_stop": None, "enabled": False, "exits": None, "rearm": None, "reentries_left": 0,
    "stop_kind": None, "stop_level": None,
    "position": 0, "average_price": 0.0, "seen_flat": False, "blocked": False,
    "pending": None, "queued": None, "protect": None,
    "last_bar": None, "last_signal": None, "status": "Stopped", "log": [],
    "exit_requested": False, "hold_until": None, "trade_type": None, "max_hold_days": 0, "entry_day": None,
    "entry_at": None, "steps": None, "steps_done": 0, "entry_qty": 0,
    "adds": None, "adds_done": 0, "add_stop": None, "first_price": None, "first_qty": 0, "risk0": 0.0, "adds_made": [],
    "late_candles": 0, "late_max_pct": 1.0, "stale_from": None,
    "mc": None, "rp": None, "rule_plan": False, "backtest": None, "rules_changed": None,
}


def own_levels(algo: dict) -> bool:
    """Whether the algo's strategy trades at its own price levels (the mother candle breakout)."""
    from .strategies import STRATEGIES

    if algo.get("rule_plan"):
        return True
    strategy = STRATEGIES.get(algo.get("strategy") or "")
    return strategy is not None and strategy.engine is not None


def positional(algo: dict) -> bool:
    """Whether the algo holds across days (CNC). Day-candle algos always do."""
    return algo["interval"] == "1d" or algo.get("trade_type") == "positional"
