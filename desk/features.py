"""Settings → Features: an On/Off switch for each part of the desk.

Off means the feature's own work does not run: its background thread is stopped, its turn on the desk's 20-second
clock is skipped, it lets go of the live price stream, and its pages and requests are refused. Every feature is On
until the user switches it off, and nothing it saved is deleted.

A feature that holds a position or has an order out is never cut off in the middle. It can be told to close down
instead: it takes no new trade from that moment, keeps watching what it holds, and switches itself off once that is
closed. What merely waits (a running algo with no position, a price trigger) is stopped, and is not started again by
switching the feature back on: the user starts it, as they did the first time.

Not switches, because money depends on them: reading live fills, the paper account's stoploss orders, the daily loss
limit, the kill switch, and the stoplosses of orders placed from a chart."""

from __future__ import annotations

import contextlib
import functools
import logging
import re
import threading

logger = logging.getLogger(__name__)

# id, name, what it is, what it does in the background, what being Off costs, group, who uses it (o: options, s: shares)
_ROWS = [
    ("foalgo", "F&O algos", "Option strategies and futures that trade by themselves", "Checks every 20 seconds", "", 0, "o"),
    ("scalper", "Pro Scalper", "Buy CE or PE from the index chart", "Watches prices all day",
     "Telegram order presets need it", 0, "o"),
    ("overnight", "Overnight buying", "Buy options today, sell the next morning", "Only while it is switched on inside", "",
     0, "o"),
    ("sim", "Option Simulator", "Replay past option prices and try positions", "", "", 0, "o"),
    ("rec", "Save option prices", "Real prices for the simulator, OI map and backtests", "Saves every minute in market hours",
     "Minutes missed while Off cannot be filled in later", 0, "o"),
    ("oimap", "Option OI map", "Open interest by strike through the day", "", "", 0, "o"),
    ("expiries", "F&O expiries", "Expiry dates, lot sizes and the option chain", "", "", 0, "o"),
    ("stalgo", "Stock algos", "Share strategies that trade by themselves", "Checks every 20 seconds", "", 1, "s"),
    ("scanner", "Scanner", "Find shares that match your rules", "Follows its open trades every 20 seconds", "", 1, "s"),
    ("wins", "Order wins", "Companies that received big orders", "Reads exchange filings morning and evening", "", 1, "s"),
    ("struct", "Market structure alerts", "Trend breaks on shares and indices you list",
     "Reads each candle as it closes, once switched on inside", "", 1, "s"),
    ("board", "Markets and Indices", "Sector boards, heat map and index lists", "Refreshes prices through the day",
     "Without a broker login the index strip on top has no values", 1, "so"),
    ("tools", "Deals, results and rotation", "Big deals, results drift, sector rotation and radar",
     "Looks for new data every minute", "", 1, "s"),
    ("iflow", "Index stocks flow", "Which shares move Nifty and Sensex", "Records every second in market hours",
     "Time missed while Off cannot be filled in later", 1, "so"),
    ("oflow", "Order flow", "Estimated buying and selling in futures", "Records every tick in market hours",
     "Time missed while Off cannot be filled in later", 1, "o"),
    ("charts", "Charts", "Live charts, drawings and chart orders", "", "", 2, "so"),
    ("bt", "Strategies and Backtest", "Build rules and test them on past prices", "", "", 2, "so"),
    ("optimizer", "Strategy optimizer", "Test a thousand variations of one strategy", "Only while a test runs", "", 2, "so"),
    ("ai", "AI Analyze", "AI reports on a share", "", "", 2, "s"),
    ("sup", "AI supervisor", "Watches running algos and warns you", "Checks every 20 seconds",
     "Your algos are no longer supervised", 2, "so"),
    ("alerts", "Price alerts", "A message when a price is reached", "Only while an alert waits",
     "Alerts you set are kept, but not checked", 3, "so"),
    ("tg", "Control from Telegram", "Close trades and see P&L from your phone", "Listens to your bot",
     "The bot does not answer. Alerts are still sent", 3, "so"),
    ("auto", "Automation", "Python scripts, webhooks and API keys", "Only while a script runs",
     "Webhooks and API keys are refused", 3, "so"),
    ("mcx", "Gold and silver (MCX)", "Prices, charts and MCX trades", "", "", 4, ""),
    ("cur", "Currencies", "USD/INR, EUR/USD and gold in dollars", "", "", 4, ""),
    ("crypto", "Crypto", "Delta algos, crypto options and crypto P&L", "Checks every 20 seconds", "", 4, ""),
]
GROUPS = ["Options and futures", "Shares and market data", "Charts, testing and AI", "Alerts and control", "Other markets"]
FEATURES = [{"id": r[0], "name": r[1], "what": r[2], "background": r[3], "warning": r[4], "group": r[5],
             "options": "o" in r[6], "shares": "s" in r[6]} for r in _ROWS]
NAMES = {f["id"]: f["name"] for f in FEATURES}
OWN_KEYS = {"charts": "charts_enabled", "cur": "currency_enabled", "crypto": "crypto_enabled"}   # older settings of their own
SETTING_KEYS = ("features_off", "features_closing")

# Requests refused while a feature is Off: (feature, writes only, path). Stopping, closing and deleting always pass.
_ALWAYS = re.compile(r"/(exit|stop|clear|cancel|disarm|exit-all|cancel-orders|forget|revoke)$")
_REFUSED = [(fid, writes, re.compile(pattern)) for fid, writes, pattern in [
    ("foalgo", True, r"/api/fno-algos(?!/preview$)(/|$)"),
    ("scalper", True, r"/api/scalper/"),
    ("scalper", False, r"/api/scalper$"),
    ("overnight", True, r"/api/overnight-buy"),
    ("sim", False, r"/api/sim/"),
    ("oimap", False, r"/api/tools/oimap$"),
    ("stalgo", True, r"/api/algos(/|$)"),
    ("scanner", True, r"/api/scanner"),
    ("wins", True, r"/api/order-wins"),
    ("struct", True, r"/api/structure(/|$)"),
    ("tools", False, r"/api/tools/(deals|drift|rotation|radar)$"),
    ("iflow", False, r"/api/tools/indexflow"),
    ("oflow", False, r"/api/tools/orderflow"),
    ("bt", True, r"/api/(backtest/(?!export)|optimise$|pairs/|signal-test$|scan$|screens/)"),
    ("optimizer", True, r"/api/optimizer(/|$)"),
    ("ai", True, r"/api/analyze$"),
    ("sup", True, r"/api/supervisor/"),
    ("alerts", True, r"/api/price-alerts$"),
    ("auto", True, r"/api/automation"),
    ("auto", False, r"/(api/v1/|hook/)"),
    ("crypto", True, r"/api/(delta-algos|cpaper|dpaper|dopaper|delta/(order|options/order|backtest))"),
    ("cur", True, r"/api/fxpaper"),
]]


class Features:
    def __init__(self, settings, notifier=None):
        self.settings, self.notifier = settings, notifier
        self._lock = threading.RLock()           # one switch at a time; never held by the gates the engines call
        self._uses: dict[str, object] = {}       # id -> callable: what it holds or has waiting now
        self._wind: dict[str, object] = {}       # id -> callable: cancel what waits, stop what holds nothing
        self._engines: list[dict] = []
        self._begun: set[str] = set()

    # -- state ------------------------------------------------------------------------------------------------------
    def state(self, feature: str) -> str:
        """"on", "closing" (no new trades, off once its positions close) or "off"."""
        own = OWN_KEYS.get(feature)
        if (not self.settings.get(own)) if own else feature in self.settings.get("features_off"):
            return "off"
        return "closing" if feature in self.settings.get("features_closing") else "on"

    def runs(self, *features: str) -> bool:
        return any(self.state(f) != "off" for f in features)

    def refusal(self, feature: str) -> str | None:
        """Why this feature may open nothing new now, or None."""
        state = self.state(feature)
        if state == "on":
            return None
        return (f"{NAMES[feature]} is switched off in Settings → Features." if state == "off" else
                f"{NAMES[feature]} is closing down and takes no new trades (Settings → Features).")

    def gate(self, feature: str):
        return lambda: self.refusal(feature)

    def refuse_request(self, method: str, path: str) -> str | None:
        write = method not in ("GET", "HEAD", "OPTIONS")
        if write and not path.startswith(("/api/v1/", "/hook/")) and (method == "DELETE" or _ALWAYS.search(path)):
            return None
        for feature, writes, pattern in _REFUSED:
            if (write or not writes) and pattern.match(path) and self.state(feature) == "off":
                return self.refusal(feature)
        return None

    def summary(self) -> dict:
        """What the page needs to hide: the ids that are off or closing."""
        states = {f["id"]: self.state(f["id"]) for f in FEATURES}
        return {"total": len(FEATURES), "off": [k for k, v in states.items() if v == "off"], "closing": [k for k, v in states.items() if v == "closing"]}

    def view(self) -> dict:
        return {"groups": GROUPS, "features": [{**f, "state": self.state(f["id"])} for f in FEATURES]}

    # -- what the desk hands over -----------------------------------------------------------------------------------
    def describe(self, feature: str, uses=None, wind=None) -> None:
        if uses:
            self._uses[feature] = uses
        if wind:
            self._wind[feature] = wind

    def job(self, feature: str, tick):
        """A turn on the desk's clock that is skipped while the feature is Off."""
        @functools.wraps(tick)
        def run():
            if self.runs(feature):
                tick()
        return run

    def engine(self, features: str | tuple, engine, kind: str, stopped=None) -> None:
        """A background thread that runs while any of ``features`` is not Off. ``kind`` ("trading" or "data") is
        started by :meth:`begin`, so a desk restored from a backup trades nothing until the user starts it."""
        ids = (features,) if isinstance(features, str) else tuple(features)
        self._engines.append({"ids": ids, "engine": engine, "kind": kind, "stopped": stopped, "up": False})

    def begin(self, kind: str) -> None:
        self._begun.add(kind)
        self.sync()

    def sync(self) -> None:
        """Start what should run and stop what should not. Safe to call any time."""
        with self._lock:
            for item in self._engines:
                if item["kind"] not in self._begun:
                    continue
                engine, want = item["engine"], self.runs(*item["ids"])
                if want:
                    _start(engine)
                    item["up"] = True
                elif item["up"] or _alive(engine) or getattr(engine, "_listener", None) is not None:
                    engine.stop()
                    item["up"] = False
                    release_stream(engine)
                    if item["stopped"]:
                        with contextlib.suppress(Exception):
                            item["stopped"]()

    # -- switching --------------------------------------------------------------------------------------------------
    def uses(self, feature: str) -> list[dict]:
        """What is open or waiting: {"name", "note", "holds"}; ``holds`` must close before the feature can go off."""
        found = self._uses.get(feature)
        return found() if found else []

    def change(self, changes: dict, when_closed: bool = False) -> dict:
        """Switch features on (True) or off (False). One that is in use is left alone and reported in ``blocked``,
        unless ``when_closed``: then it takes no new trades and goes off once its positions are closed."""
        if not isinstance(changes, dict) or not changes:
            raise ValueError("Choose a feature to switch.")
        for feature, on in changes.items():
            if feature not in NAMES:
                raise ValueError(f"unknown feature: {feature}")
            if not isinstance(on, bool):
                raise ValueError(f"{NAMES[feature]} must be true (On) or false (Off).")
        blocked = []
        with self._lock:
            for feature, on in changes.items():
                if on:
                    self._set(feature, "on")
                    continue
                if self.state(feature) == "off":
                    continue
                uses = self.uses(feature)
                if uses and not when_closed:
                    if self.state(feature) != "closing":
                        blocked.append({"id": feature, "name": NAMES[feature], "uses": uses,
                                        "holds": any(u["holds"] for u in uses)})
                    continue
                try:
                    self._close_down(feature)
                except Exception:  # noqa: BLE001 - nothing new opens from here on; the clock tries the rest again
                    logger.exception("closing down %s failed", feature)
            self.sync()
        return {**self.view(), "blocked": blocked}

    def _close_down(self, feature: str) -> bool:
        """Shut the door to new trades first, then stop what waits; Off at once when nothing is held."""
        self._set(feature, "closing")
        wind = self._wind.get(feature)
        if wind:
            wind()
        if any(u["holds"] for u in self.uses(feature)):
            return False
        self._set(feature, "off")
        return True

    def _set(self, feature: str, state: str) -> None:
        if self.state(feature) == state:
            return
        off = [f for f in self.settings.get("features_off") if f != feature]
        closing = [f for f in self.settings.get("features_closing") if f != feature]
        changes: dict = {}
        if feature in OWN_KEYS:
            changes[OWN_KEYS[feature]] = state != "off"
        elif state == "off":
            off.append(feature)
        if state == "closing":
            closing.append(feature)
        self.settings.update({**changes, "features_off": off, "features_closing": closing})

    def tick(self) -> None:
        """The desk's clock: finish the features that are closing down, and keep the threads as the switches say."""
        with self._lock:
            for feature in list(self.settings.get("features_closing")):
                if feature not in NAMES:
                    continue
                if self.state(feature) != "closing":
                    continue
                try:
                    done = self._close_down(feature)
                except Exception:  # noqa: BLE001 - tried again on the next turn
                    logger.exception("closing down %s failed", feature)
                    continue
                if done and self.notifier:
                    self.notifier.notify(f"{NAMES[feature]} is now Off", "Everything it held is closed. Switch it back on "
                                         "in Settings → Features.", "info", key=f"feature-off:{feature}")
            self.sync()


def _thread_of(engine):
    return getattr(engine, "_thread", None) or getattr(engine, "_worker", None)


def _alive(engine) -> bool:
    thread = _thread_of(engine)
    return bool(thread and thread.is_alive())


def _start(engine) -> None:
    """Start an engine. One still on its way out is given a moment; if that is not enough the clock starts it later."""
    thread, stop = _thread_of(engine), getattr(engine, "_stop", None)
    if thread and thread.is_alive() and stop is not None and stop.is_set() and thread is not threading.current_thread():
        thread.join(2)
    engine.start()


def release_stream(engine) -> None:
    """Let go of the live prices an engine listens to."""
    listener = getattr(engine, "_listener", None)
    if listener is None:
        return
    with contextlib.suppress(Exception):
        listener.close()
    engine._listener = None


# -- what each feature holds ------------------------------------------------------------------------------------------

def _use(name, note: str, holds: bool) -> dict:
    return {"name": str(name), "note": note, "holds": bool(holds)}


def _account(mode: str) -> str:
    return "real money" if mode == "live" else "paper"


def connect(features: Features, *, algos, fno_algos, delta_algos, scanner, scalper, overnight_buy, chart_orders, books,
            order_flow, index_flow, script_host=None, automation=None) -> None:
    """Tell the switches what each part of the desk holds, and how to stop what only waits.

    ``books``: {"crypto": callable, "cur": callable} giving the practice accounts of those markets."""

    def algo_uses(items, held, working):
        out = []
        for a in items:
            if held(a):
                watched = a["enabled"] or a.get("exit_requested")
                out.append(_use(a["name"], f"{'holds a position' if working(a) else 'has an order waiting'}, {_account(a['mode'])}"
                                if watched else f"stopped, but still shows a position ({_account(a['mode'])}). Nothing watches it",
                                watched))
            elif a["enabled"]:
                out.append(_use(a["name"], "running with no position: it is stopped", False))
        return out

    def stop_flat(items, held, stop):
        for a in items:
            if a["enabled"] and not held(a):
                stop(a["id"])

    def stock_held(a):
        queued = (a["queued"] or {}).get("side")
        return bool(a["position"] or a["pending"] or a["protect"] or (queued and queued != "BUY"))

    def fno_held(a):
        return bool(a["book"])

    def delta_held(a):
        return bool(a["position"])

    features.describe("stalgo", lambda: algo_uses(algos.list(), stock_held, lambda a: a["position"]),
                      lambda: stop_flat(algos.list(), stock_held,
                                        lambda i: algos.request_exit(i, "Stock algos switched off in Settings")))
    features.describe("foalgo", lambda: algo_uses(fno_algos.list(), fno_held, fno_held),
                      lambda: stop_flat(fno_algos.list(), fno_held, lambda i: fno_algos.set_enabled(i, False)))

    # Practice accounts of the other markets: an order, stoploss or target that waits is watched by the desk.
    def book_uses(feature):
        out = []
        for book in books[feature]():
            waiting = book.waiting_items()
            out += [_use(s, "practice order waiting: it is cancelled", False) for s in waiting["orders"]]
            out += [_use(s, "practice position with a stoploss or target", True) for s in waiting["guarded"]]
            out += [_use(s, "practice position, kept as it is", False) for s in waiting["plain"]]
        return out

    def book_wind(feature):
        for book in books[feature]():
            book.cancel_all()

    features.describe("cur", lambda: book_uses("cur"), lambda: book_wind("cur"))

    def crypto_wind():
        stop_flat(delta_algos.list(), delta_held, lambda i: delta_algos.set_enabled(i, False))
        book_wind("crypto")

    features.describe("crypto", lambda: algo_uses(delta_algos.list(), delta_held, delta_held) + book_uses("crypto"), crypto_wind)

    def scanner_uses():
        following, trades = scanner.open_trades()
        return [_use(t["symbol"], f"holds shares with a stoploss, {_account(t['mode'])}" if t["state"] == "holding" else
                     f"buy order waiting, {_account(t['mode'])}: it is cancelled", t["state"] == "holding" and following)
                for t in trades]

    def scanner_wind():
        for trade in scanner.open_trades()[1]:
            if trade["state"] == "buy_active":
                scanner.cancel(trade["key"])

    features.describe("scanner", scanner_uses, scanner_wind)

    def scalper_uses():
        s = scalper.state
        out = [_use(p["tradingsymbol"], f"open trade, {_account(p['mode'])}", True) for p in list(s["positions"])]
        held = {p["id"] for p in list(s["positions"])}
        out += [_use((w.get("spec") or {}).get("tradingsymbol") or "Order", f"order working, {_account(w['mode'])}", True)
                for w in list(s["working"]) if w["id"] not in held]
        out += [_use(t.get("label") or t.get("underlying") or t["spot_key"].split(":")[-1],
                     f"waiting to {t['action']} {t['direction']} {t['level']:,.2f}: it is cancelled", False)
                for t in list(s["triggers"]) if t["state"] == "waiting"]
        return out

    features.describe("scalper", scalper_uses, lambda: [scalper.cancel_orders(m) for m in ("paper", "live")])

    def overnight_uses():
        s = overnight_buy.state
        out = [_use(p["tradingsymbol"], f"bought to sell later, {_account(p.get('mode', 'paper'))}", True) for p in list(s["positions"])]
        out += [_use(x.get("tradingsymbol") or kind, "buy order working", True)
                for kind, x in list((s["day"].get("sides") or {}).items()) if x.get("state") == "buying"]
        if s["settings"]["enabled"]:
            out.append(_use("Overnight buying", "set to buy by itself: that is switched off", False))
        return out

    def overnight_wind():
        if overnight_buy.state["settings"]["enabled"]:
            overnight_buy.set_settings({"enabled": False})

    features.describe("overnight", overnight_uses, overnight_wind)

    def chart_uses():
        return [_use(i["tradingsymbol"], f"chart order, {_account(i['mode'])}: the desk keeps watching it", False)
                for i in chart_orders.view()["items"] if i["state"] in ("armed", "waiting", "protected")]

    features.describe("charts", chart_uses)

    if script_host is not None:
        def auto_uses():
            return [_use(s["name"], "script running: it is stopped", False) for s in script_host.listing() if s.get("running")] + \
                [_use(i.get("phrase") or "Order", "waiting for your approval: it is rejected", False)
                 for i in automation.approvals()["waiting"]]

        def auto_wind():
            script_host.stop_all("stopped (Automation switched off)")
            for item in automation.approvals()["waiting"]:
                with contextlib.suppress(ValueError):
                    automation.decide(item["id"], False, by="Automation switched off")

        features.describe("auto", auto_uses, auto_wind)

    # The two recorders have no thread of their own: they follow the stream from the desk's clock.
    for feature, recorder in (("oflow", order_flow), ("iflow", index_flow)):
        features.engine(feature, _Recorder(recorder), "trading")


class _Recorder:
    """An order-flow recorder seen as an engine: starting is left to its own clock, stopping writes what it has."""

    def __init__(self, recorder):
        self.recorder = recorder

    @property
    def _listener(self):
        return self.recorder._listener

    def start(self) -> None:
        pass

    def stop(self) -> None:
        release_stream(self.recorder)
        self.recorder.put_away()
