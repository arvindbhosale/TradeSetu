"""My strategy in Pro Scalper: run a strategy from the builder on an index and trade its CE (Buy side) or PE
(Sell-short side), on paper or live.

It reads the index's FINISHED candles and asks the backtest's own walk (``ruleplan.live_state``) what to do, so it takes
the same signals, at the same levels, one trade at a time, as Backtest does on the same candles:

* An entry at the next open is due as soon as the signal candle has finished; an order at a level becomes due once the
  live index price reaches that level, while the order is still out (its ``valid`` candles).
* The stoploss and target are set on the index, in points from the index price at entry, exactly as the backtest sets
  them from its fill (plan: %, points, × ATR, a level, × the risk). Pro Scalper holds them.
* The strategy's exit rules are read on each finished candle: when they pass, the trade is sold.

When the entry is due it can only show it, ask (a notification), or place the trade by itself. Placing by itself works on
paper, and on live money only when "Place live trades by itself" is switched on as well; Pro Scalper's own checks (armed
for the day, daily loss limit, lots cap) apply to every trade.
"""

from __future__ import annotations

import contextlib
import json
import threading
import time as clock
from datetime import timedelta
from pathlib import Path

import pandas as pd

from . import market

NAME = "My strategy"
UNDERLYINGS = {"NIFTY": "NSE:NIFTY 50", "BANKNIFTY": "NSE:NIFTY BANK", "SENSEX": "BSE:SENSEX"}
TIMEFRAMES = {"1m": 1, "3m": 3, "5m": 5, "15m": 15}
WHEN = {"show": "Only show", "ask": "Ask me", "auto": "Place by itself"}
DEFAULTS = {"enabled": False, "strategy": "", "underlying": "NIFTY", "timeframe": "5m", "offset": 0, "lots": 1,
            "when": "show", "live_auto": False, "start": "09:20", "last_entry": "15:00", "square_off": "15:15"}


class RulesWatch:
    def __init__(self, scalper, candles, library, path: Path | None = None, now=market.now_ist):
        self.scalper, self.candles, self.library, self.now = scalper, candles, library, now
        self.path = Path(path) if path else None
        self._lock = threading.RLock()
        self._cache: tuple[float, str, dict] | None = None
        self.state = {**DEFAULTS, "done": {}}
        if self.path and self.path.exists():
            with contextlib.suppress(Exception):
                saved = json.loads(self.path.read_text())
                self.state.update({k: saved[k] for k in self.state if k in saved})

    def _save(self) -> None:
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_suffix(".tmp")
            temp.write_text(json.dumps(self.state, indent=1))
            temp.replace(self.path)

    def settings(self) -> dict:
        return {k: self.state[k] for k in DEFAULTS}

    def set_settings(self, raw: dict) -> dict:
        if not isinstance(raw, dict):
            raise ValueError("Send the settings as an object.")
        with self._lock:
            out = dict(self.state)
            if "enabled" in raw:
                out["enabled"] = bool(raw["enabled"])
            if "live_auto" in raw:
                out["live_auto"] = bool(raw["live_auto"])
            if "strategy" in raw:
                key = str(raw["strategy"] or "")
                if key:
                    strategy = self.library.strategy(key)
                    if getattr(strategy, "spec", None) is None:
                        raise ValueError("Pick a strategy you built on the Strategies tab.")
                out["strategy"] = key
            for key, choices, label in (("when", WHEN, "When the entry is due: only show, ask me, or place by itself."),
                                        ("underlying", UNDERLYINGS, f"{NAME} works on {', '.join(UNDERLYINGS)}."),
                                        ("timeframe", TIMEFRAMES, f"Candle size: {', '.join(TIMEFRAMES)}.")):
                if key in raw:
                    if raw[key] not in choices:
                        raise ValueError(label)
                    out[key] = raw[key]
            for key, low, high, label in (("lots", 1, 50, "Lots must be 1 to 50."),
                                          ("offset", -5, 5, "The strike must be within 5 steps of ATM.")):
                if key in raw:
                    try:
                        value = int(raw[key])
                    except (TypeError, ValueError):
                        raise ValueError(label) from None
                    if not low <= value <= high or value != float(raw[key]):
                        raise ValueError(label)
                    out[key] = value
            for key in ("start", "last_entry", "square_off"):
                if key in raw:
                    try:
                        pd.Timestamp(f"2000-01-01 {raw[key]}")
                    except (TypeError, ValueError):
                        raise ValueError(f"{key.replace('_', ' ')} must be a time as HH:MM") from None
                    out[key] = str(raw[key])[:5]
            if not out["start"] < out["last_entry"] <= out["square_off"]:
                raise ValueError("Entries from must be before No new entry from, which must be by the square-off.")
            if out["enabled"] and not out["strategy"]:
                raise ValueError("Pick one of your strategies first.")
            self.state = out
            self._cache = None
            self._save()
        return self.settings()

    def _today(self) -> str:
        return self.now().strftime("%Y-%m-%d")

    def _marks(self) -> dict:
        return self.state["done"].get(self._today(), {})

    def _mark(self, signal: str, what: dict) -> None:
        keep = (self.now() - timedelta(days=7)).strftime("%Y-%m-%d")
        self.state["done"] = {k: v for k, v in self.state["done"].items() if k >= keep}
        self.state["done"].setdefault(self._today(), {})[signal] = what
        self._save()

    def _strategy(self):
        key = self.state["strategy"]
        if not key:
            raise ValueError("Pick one of your strategies first.")
        strategy = self.library.strategy(key)
        if getattr(strategy, "spec", None) is None:
            raise ValueError("Pick a strategy you built on the Strategies tab.")
        return strategy

    def read(self, fresh: bool = False) -> dict:
        """The walk over the finished candles (kept 15 seconds): what is due, and the strategy's exit flags."""
        from . import ruleplan

        now = self.now()
        strategy = self._strategy()
        spec = strategy.spec
        st = self.state
        key = f"{now:%Y-%m-%d %H:%M} {st['underlying']} {st['timeframe']} {json.dumps(spec, sort_keys=True)}"
        key += f" {st['start']} {st['last_entry']} {st['square_off']}"
        if not fresh and self._cache and clock.monotonic() - self._cache[0] < 15 and self._cache[1] == key:
            return self._cache[2]
        minutes = TIMEFRAMES[st["timeframe"]]
        need = max(strategy.live_bars(minutes), 60)
        days = max(strategy.history_days, -(-need * minutes // 375) * 7 // 5 + 4, 5)
        start = (now - timedelta(days=days)).strftime("%Y-%m-%d")
        frame = self.candles(UNDERLYINGS[st["underlying"]], st["timeframe"], start, now.strftime("%Y-%m-%d"))
        frame = frame[["Open", "High", "Low", "Close"] + (["Volume"] if "Volume" in frame else [])].astype(float)
        if "Volume" not in frame:
            frame["Volume"] = 0.0
        naive_now = now.astimezone(market.IST).replace(tzinfo=None) if now.tzinfo else now
        frame = frame[frame.index + pd.Timedelta(minutes=minutes) <= naive_now]     # finished candles only
        if len(frame) < 30:
            raise ValueError(f"Too few {st['timeframe']} candles for {st['underlying']}: log in to Kite.")
        live = ruleplan.live_state(spec, frame, may_long=bool(spec["entry"]["rules"]),
                                   may_short=bool(spec.get("short_entry", {}).get("rules")), intraday=True,
                                   window=(st["start"], st["last_entry"], st["square_off"]))
        found = {"live": live, "bar": frame.index[-1].strftime("%Y-%m-%d %H:%M"),
                 "bar_end": (frame.index[-1] + pd.Timedelta(minutes=minutes)).strftime("%H:%M"),
                 "last_close": round(float(frame["Close"].iloc[-1]), 2), "name": strategy.name,
                 "text": strategy.description}
        self._cache = (clock.monotonic(), key, found)
        return found

    # -- our positions in Pro Scalper ------------------------------------------------------------------------------
    def _ours(self) -> list[dict]:
        return [p for p in list(getattr(self.scalper, "state", {}).get("positions", []))
                if p.get("state") == "open" and str(p.get("note") or "").startswith(NAME)]

    @staticmethod
    def _bias(position: dict) -> int:
        return 1 if position.get("bias", "up") == "up" else -1

    def _due(self, found: dict, spot: float | None) -> dict | None:
        """The entry that is due now, or None."""
        live = found["live"]
        pending = live["pending"]
        if not pending or live["sim_open"] or pending["signal"] in self._marks():
            return None
        if pending["kind"] == "next_open":
            return pending
        if not spot:
            return None
        side, level = pending["side"], pending["level"]
        if pending["kind"] == "stop":
            return pending if side * (spot - level) >= 0 else None
        return pending if side * (spot - level) <= 0 else None

    def _plan(self, pending: dict, found: dict) -> dict:
        from . import ruleplan

        st = self.state
        name = st["underlying"]
        chain = self.scalper.chain(name, "", 12)
        spot = self.scalper.price(chain["spot_key"]) or chain.get("spot")
        if not spot:
            raise ValueError(f"No live price for {name}.")
        stop, target, why = ruleplan.levels_for(self._strategy().spec, found["live"], spot)
        if why:
            raise ValueError(f"Not taken: {why}.")
        option = "CE" if pending["side"] > 0 else "PE"
        contract = self.scalper.strike_for(name, option.lower(), chain["expiry"], st["offset"], spot=spot)
        key = f"{contract['exchange']}:{contract['tradingsymbol']}"
        quote = self.scalper.quote(key) or {}
        return {"key": key, "tradingsymbol": contract["tradingsymbol"], "strike": float(contract["strike"]),
                "option": option, "expiry": chain["expiry"], "spot": spot, "spot_key": chain["spot_key"],
                "stop": None if stop is None else round(stop, 2), "target": None if target is None else round(target, 2),
                "bid": quote.get("bid"), "ask": quote.get("ask"), "ltp": quote.get("ltp")}

    def view(self, mode: str = "paper") -> dict:
        strategies = []
        with contextlib.suppress(Exception):
            strategies = [{"key": s["key"], "name": s["name"], "shorts": bool(s.get("short_entry", {}).get("rules"))}
                          for s in self.library.list()]
        out = {"name": NAME, "settings": self.settings(), "underlyings": list(UNDERLYINGS), "timeframes": list(TIMEFRAMES),
               "when": WHEN, "marks": self._marks(), "strategies": strategies}
        if not self.state["enabled"]:
            return out
        try:
            found = self.read()
        except Exception as exc:  # noqa: BLE001 - shown on the screen
            out["error"] = str(exc)
            return out
        live = found["live"]
        out["today"] = {"bar": found["bar"], "last_close": found["last_close"], "name": found["name"],
                        "text": found["text"], "sim_open": live["sim_open"]}
        if live["pending"]:
            out["pending"] = {k: v for k, v in live["pending"].items() if k != "signal_i"}
        ours = self._ours()
        out["positions"] = [{"id": p["id"], "tradingsymbol": p.get("tradingsymbol"), "mode": p.get("mode"),
                             "note": p.get("note")} for p in ours]
        if not ours:
            spot = self.scalper.price(UNDERLYINGS[self.state["underlying"]])
            out["spot"] = spot
            due = self._due(found, spot)
            out["ready"] = due is not None
            if due:
                try:
                    out["plan"] = self._plan(due, found)
                except Exception as exc:  # noqa: BLE001
                    out["plan_error"] = str(exc)
        return out

    def take(self, mode: str, signal: str = "", lots: int | None = None, source: str = "you pressed Buy") -> dict:
        if mode not in ("paper", "live"):
            raise ValueError("mode must be paper or live")
        with self._lock:
            found = self.read(fresh=True)
            if self._ours():
                raise ValueError(f"A {NAME} trade is already open: one at a time.")
            spot = self.scalper.price(UNDERLYINGS[self.state["underlying"]])
            due = self._due(found, spot)
            if not due:
                raise ValueError("No entry is due now.")
            if signal and signal != due["signal"]:
                raise ValueError("The signal changed; look again before buying.")
            plan = self._plan(due, found)
            side, now_spot = due["side"], plan["spot"]
            raw = {"mode": mode, "kind": plan["option"].lower(), "key": plan["key"], "action": "buy",
                   "lots": lots or self.state["lots"], "spot_key": plan["spot_key"]}
            if plan["stop"] is not None:
                points = side * (now_spot - plan["stop"])
                if points <= 0:
                    raise ValueError(f"The index ({now_spot:,.2f}) is already past the stoploss ({plan['stop']:,.2f}).")
                raw["stop"] = {"unit": "points", "value": round(points, 2)}
            if plan["target"] is not None:
                points = side * (plan["target"] - now_spot)
                if points <= 0:
                    raise ValueError(f"The index ({now_spot:,.2f}) is already past the target ({plan['target']:,.2f}).")
                raw["target"] = {"unit": "points", "value": round(points, 2)}
            word = "Buy" if side > 0 else "Sell short"
            result = self.scalper.order(raw, source_note=f"{NAME} {found['name']}: {word} signal {due['signal']} "
                                                         f"({source})")
            self._mark(due["signal"], {"what": "bought", "at": self.now().strftime("%H:%M"), "mode": mode,
                                       "contract": plan["tradingsymbol"], "by": source, "side": word})
        return result

    def skip(self, signal: str = "") -> dict:
        with self._lock:
            found = self.read()
            pending = found["live"]["pending"]
            if not pending or (signal and signal != pending["signal"]):
                raise ValueError("There is no signal to skip now.")
            self._mark(pending["signal"], {"what": "skipped", "at": self.now().strftime("%H:%M")})
        return {"marks": self._marks()}

    def _notify(self, title: str, body: str, tone: str, key: str | None = None) -> None:
        notifier = getattr(getattr(self.scalper, "desk", None), "notifier", None)
        if notifier:
            notifier.notify(title, body, tone, **({"key": key} if key else {}))

    def tick(self) -> None:
        """Every desk tick: sell our trades when the exit rules pass; place an entry by itself when asked to."""
        now = self.now()
        if not market.is_trading_day(now) or not (9, 15) <= (now.hour, now.minute) < (15, 30):
            return
        ours = self._ours()
        if not self.state["enabled"] and not ours:
            return
        try:
            found = self.read()
        except Exception:  # noqa: BLE001 - shown on the screen; retried next tick
            return
        live = found["live"]
        for position in ours:
            side = self._bias(position)
            opened = str(position.get("opened") or "00:00:00")[:5]
            flag = live["exit_long"] if side > 0 else live["exit_short"]
            if flag and found["bar_end"] > opened:
                try:
                    self.scalper.exit(position["id"], f"{NAME}: exit rule on the {found['bar'][11:]} candle")
                except Exception as exc:  # noqa: BLE001 - told; retried on the next tick
                    self._notify(f"{NAME}: exit failed", f"{position.get('tradingsymbol')}: {exc}. Retrying.", "bad",
                                 key=f"rulewatch-exit:{position['id']}")
        if not self.state["enabled"] or self._ours():
            return
        spot = self.scalper.price(UNDERLYINGS[self.state["underlying"]])
        due = self._due(found, spot)
        if not due:
            return
        word = "Buy CE" if due["side"] > 0 else "Buy PE"
        if self.state["when"] == "ask":
            self._notify(f"{NAME}: entry due", f"{word} on {self.state['underlying']} ({found['name']}, signal "
                         f"{due['signal']}). Open Pro Scalper to buy.", "warn", key=f"rulewatch:{due['signal']}")
            return
        if self.state["when"] != "auto":
            return
        modes = ["paper"] + (["live"] if self.state["live_auto"] else [])
        mode = next((m for m in reversed(modes) if self.scalper.armed(m)), None)
        if mode is None:
            return
        try:
            self.take(mode, due["signal"], source="placed by itself")
        except Exception as exc:  # noqa: BLE001 - refused: told once, not retried for this signal
            reasons = " ".join(getattr(exc, "reasons", []) or []) or str(exc)
            with self._lock:
                self._mark(due["signal"], {"what": "refused", "at": now.strftime("%H:%M"), "why": reasons})
            self._notify(f"{NAME}: {mode} trade not placed", reasons, "bad")
