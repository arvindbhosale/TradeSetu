"""Pro Scalper: fast intraday trades in index and stock options, futures and shares, from the underlying's chart.

You watch the index (or the stock), pick a CE strike and a PE strike separately, and press Buy CE, Buy PE, Sell CE,
Sell PE (or Buy/Sell for a future or a share). Every order is an ordinary desk order (``Desk.auto_place``): the kill
switch, trade window, per-order value cap, orders-a-day cap and the journal all apply. What Pro Scalper adds:

- **Arming.** Orders here skip the typed confirmation of the Trade tab, so the screen must be armed first, once a
  day per account. Live arming takes a typed phrase, a daily loss limit and Kite's live stream.
- **Prices.** Buys go at the best ask and sells at the best bid, read from Kite's live stream. Paper fills at those
  prices too (not at the last trade), with the full charges. A live order that has not filled within a moment is
  moved to the new best price a few times and then cancelled; an exit keeps trying until it fills.
- **Stoploss and target** in index points (watched on the underlying's ticks), in option premium points or premium price (stoploss 80, target 150), or in
  rupees of profit/loss. The desk watches them and exits with a limit at the bid. Because the desk can be closed or
  lose its connection, a live position also gets a **safety stoploss order at the exchange** (a stoploss order on
  the premium, a set % away), so it is never left without a stop. When the desk exits, it turns that same order
  into the exit, so there is never a second sell at the exchange.
- **Entry triggers** on the underlying: "Buy CE when NIFTY crosses above 24,550". The desk watches every tick and
  places the order when the level is crossed (or, under Advanced, when a 1-minute candle closes beyond it). A
  trigger fires once and ends at the square-off time.
- **Risk limits**: lots per order, open lots, a daily loss limit in rupees (no new trades after it is hit; open ones
  closed if you choose), trades a day, and a pause after a run of losing trades.
- Freeze quantity: a large order is split into exchange-sized parts, sent within Kite's orders-a-second limit.

Only intraday (MIS) is traded here. Everything still open at the square-off time in Settings is closed.
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from . import market
from .broker import OrderRejected, fees
from .fno import INDICES
from .kite import KiteError
from .options import SPOT

logger = logging.getLogger(__name__)

ARM_PHRASE = "ARM PRO SCALPER"
KINDS = ("ce", "pe", "fut", "stock")
UNITS = ("points", "premium", "price", "rupees")
MAIN_INDICES = ("NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX")
# NSE's quantity freeze limits for index options and futures from 1 Sep 2026 (NSE circular, 31 Aug 2026). Kite's
# instrument file does not carry them. Others (SENSEX, stocks) are not known here: Advanced lets you set one, and
# without it an order is sent whole (Kite refuses it if it is above the exchange's limit).
FREEZE = {"NIFTY": 1800, "BANKNIFTY": 600, "FINNIFTY": 1800, "MIDCPNIFTY": 2800, "NIFTYNXT50": 600}
SAFETY_LIMIT_GAP = 0.05          # a safety stoploss order's limit sits 5% beyond its trigger so it fills in a fall
EXIT_ATTEMPTS = 20               # an exit is moved to the new bid this many times before the desk calls for help
EXIT_RETRY_SECONDS = 2        # a refused exit (stoploss, target, loss limit, square-off) is tried again this often
KEEP_CLOSED = 200
SAFETY_POLL_SECONDS = 3.0        # without Kite's pushed order updates, the order book is read this often
QUOTE_CACHE_SECONDS = 1.5

DEFAULT_PREFS = {
    "daily_loss_limit": 0.0,         # ₹; live needs one. 0 = not set
    "exit_all_on_limit": True,       # close open trades when the daily loss limit is hit
    "max_lots_per_order": 2,
    "max_open_lots": 4,
    "max_trades_per_day": 0,         # 0 = no limit here (Settings → Trading rules → Orders a day still applies)
    "pause_after_losses": 3,         # losing trades in a row before a pause; 0 = never pause
    "pause_minutes": 10,
    "confirm_orders": True,          # the screen asks before each order
    "sell_hotkeys": False,           # Sell CE / Sell PE have no hotkey unless this is on
    "safety_stop_pct": 30.0,         # options: the exchange safety stoploss, % of the entry premium; 0 = off
    "safety_stop_pct_other": 1.5,    # futures and shares: % of the entry price; 0 = off
    "price_buffer_ticks": 2,         # live: the limit sits this many ticks beyond the best price, so it fills now
    "reprice_ms": 1500,              # live: an unfilled entry is moved to the new best price after this long
    "reprice_times": 3,              # ... this many times, then cancelled
    "max_spread_pct": 0.0,           # refuse an entry when the bid-ask spread is wider than this %; 0 = no check
    "trigger_confirm": "touch",      # touch: fire on the first tick beyond the level; close1m: on a 1-minute close
    "freeze_override": 0,            # quantity freeze for contracts the desk does not know; 0 = send whole
    "keys": {},                      # your own hotkeys (the screen's defaults otherwise)
}
_LIMITS = {
    "daily_loss_limit": (0, 10_000_000), "max_lots_per_order": (1, 500), "max_open_lots": (1, 2000),
    "max_trades_per_day": (0, 1000), "pause_after_losses": (0, 50), "pause_minutes": (1, 240),
    "safety_stop_pct": (0, 90), "safety_stop_pct_other": (0, 20), "price_buffer_ticks": (0, 40),
    "reprice_ms": (300, 10_000), "reprice_times": (0, 10), "max_spread_pct": (0, 50), "freeze_override": (0, 100_000),
}



def _sessions_after(first: str, last: str) -> int:
    """Trading sessions after day ``first`` up to and including day ``last`` (YYYY-MM-DD): 0 on expiry day, 1 the
    day before. Weekends and the holidays in Settings are left out. The browser's likely-premium estimate counts
    time to expiry in these sessions (a trading-day clock), not in calendar days."""
    day, end, count = datetime.strptime(first, "%Y-%m-%d"), datetime.strptime(last, "%Y-%m-%d"), 0
    while day < end and count < 400:
        day += timedelta(days=1)
        count += market.is_trading_day(day.replace(hour=12, tzinfo=market.IST))
    return count

class ScalperError(ValueError):
    pass


def _rs(value: float) -> str:
    return f"{'-' if value < 0 else ''}₹{abs(value):,.2f}"


def _tick_round(price: float, tick: float, side: str | None = None) -> float:
    tick = tick or market.TICK
    units = price / tick
    units = math.ceil(units - 1e-9) if side == "up" else math.floor(units + 1e-9) if side == "down" else round(units)
    return round(max(units, 1) * tick, 2)


def bias_of(kind: str, side: str) -> str:
    """Which way the underlying must move for the trade to win: up or down."""
    bullish = kind in ("ce", "fut", "stock")
    return "up" if (side == "long") == bullish else "down"


class Scalper:
    def __init__(self, desk, derivatives, stream=None, path: Path | None = None, clock=time.time,
                 monotonic=time.monotonic):
        self.desk, self.derivatives, self.stream = desk, derivatives, stream
        self.path = Path(path) if path else None
        self._clock, self._mono = clock, monotonic
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._contracts: dict[tuple[str, str], dict] = {}      # every contract a chain showed, for order checks
        self._quote_cache: dict[str, tuple[float, dict]] = {}
        self._order_updates: dict[str, dict] = {}
        self._last_poll = 0.0
        self._last_safety_poll = 0.0
        self._minute: dict[str, tuple[int, float]] = {}        # spot key -> (minute, last price) for 1-min closes
        self._last_spot: dict[str, float] = {}
        self._listener = None
        self.gate = lambda: None                # Settings → Features: why nothing new may be opened now, or None
        self.state = self._load()
        if stream is not None:
            stream.on_tick(self._on_tick)
            stream.on_order(self._on_order)

    # -- storage ---------------------------------------------------------------------------------------------
    def _blank(self) -> dict:
        return {"day": self._today(), "prefs": dict(DEFAULT_PREFS), "armed": {}, "positions": [], "triggers": [],
                "working": [], "closed": [], "stats": {}, "locked": {}, "pause_until": {}, "streak": {}}

    def _load(self) -> dict:
        state = self._blank()
        if self.path:
            with contextlib.suppress(OSError, ValueError, TypeError):
                saved = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(saved, dict):
                    state.update({k: v for k, v in saved.items() if k in state})
                    state["prefs"] = {**DEFAULT_PREFS, **(saved.get("prefs") or {})}
        return state

    def _save(self) -> None:
        if not self.path:
            return
        self.state["closed"] = self.state["closed"][-KEEP_CLOSED:]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1, default=str), encoding="utf-8")
        tmp.replace(self.path)

    def _now(self):
        return self.desk._now()

    def _today(self) -> str:
        return self.desk._now().strftime("%Y-%m-%d")

    def _stamp(self) -> str:
        return self._now().strftime("%H:%M:%S")

    def _roll_day(self) -> None:
        """A new day: arming, limits and counts start again. Open positions (there should be none: everything is
        intraday) and their records are kept so nothing is lost."""
        today = self._today()
        if self.state["day"] == today:
            return
        keep = {k: self.state[k] for k in ("prefs", "positions", "working")}
        self.state = {**self._blank(), **keep}
        for trigger in self.state["triggers"]:
            trigger["state"] = "expired"
        self._save()

    def _stats(self, mode: str) -> dict:
        return self.state["stats"].setdefault(mode, {"trades": 0, "wins": 0, "losses": 0, "realised": 0.0,
                                                    "charges": 0.0})

    # -- preferences -----------------------------------------------------------------------------------------
    def prefs(self) -> dict:
        return dict(self.state["prefs"])

    def set_prefs(self, raw: dict) -> dict:
        if not isinstance(raw, dict):
            raise ScalperError("Send the settings as an object.")
        out = dict(self.state["prefs"])
        for key, value in raw.items():
            if key not in DEFAULT_PREFS:
                continue
            default = DEFAULT_PREFS[key]
            if isinstance(default, bool):
                out[key] = bool(value)
            elif key == "trigger_confirm":
                if value not in ("touch", "close1m"):
                    raise ScalperError("Trigger confirmation must be touch or close1m.")
                out[key] = value
            elif key == "keys":
                if not isinstance(value, dict) or len(value) > 40 or not all(
                        isinstance(k, str) and isinstance(v, str) and len(k) < 40 and len(v) < 40 for k, v in value.items()):
                    raise ScalperError("Hotkeys must be a short list of action → key.")
                out[key] = value
            else:
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    raise ScalperError(f"{key.replace('_', ' ')} must be a number.") from None
                low, high = _LIMITS[key]
                if not math.isfinite(number) or not low <= number <= high:
                    raise ScalperError(f"{key.replace('_', ' ')} must be between {low:g} and {high:g}.")
                out[key] = int(number) if isinstance(default, int) else number
        with self._lock:
            self.state["prefs"] = out
            self._save()
        return self.prefs()

    # -- underlyings and the option chain ----------------------------------------------------------------------
    def underlyings(self) -> dict:
        indices = [u for u in self.derivatives.underlyings() if u["name"] in SPOT]
        names = [u["name"] for u in indices]
        order = list(MAIN_INDICES) + [n for n in names if n not in MAIN_INDICES]
        indices.sort(key=lambda u: order.index(u["name"]) if u["name"] in order else 99)
        stocks = [{"name": s["name"], "lot_size": s["lot_size"]} for s in self.derivatives.view().get("stocks", [])]
        return {"indices": [{**u, "spot": SPOT[u["name"]], "main": u["name"] in MAIN_INDICES} for u in indices],
                "stocks": stocks, "fno_list_date": self.derivatives.view().get("fetched")}

    def _rows_for(self, name: str) -> tuple[list[dict], str]:
        name = name.strip().upper()
        if name in INDICES:
            rows = self.derivatives.contracts(name) + [c for c in self.derivatives.futures() if c["underlying"] == name]
            spot = SPOT.get(name)
            if not rows or not spot:
                raise ScalperError(f"No {name} contracts yet. Open F&O expiries and refresh the list from Kite.")
            return rows, spot
        try:
            rows = self.derivatives.chain(name)
        except KiteError as exc:
            raise ScalperError(str(exc)) from exc
        return rows, f"NSE:{name}"

    def freeze_of(self, contract: dict) -> int:
        known = int(contract.get("freeze_quantity") or 0) or FREEZE.get(contract.get("underlying", ""), 0)
        return known or int(self.state["prefs"].get("freeze_override") or 0)

    def chain(self, name: str, expiry: str = "", around: int = 10) -> dict:
        """The underlying's spot key, its expiries, the near future, and ATM ± ``around`` strikes for one expiry."""
        around = max(2, min(int(around or 10), 30))
        rows, spot_key = self._rows_for(name)
        today = self._today()
        rows = [r for r in rows if r["expiry"] >= today]
        options = [r for r in rows if r["type"] in ("CE", "PE")]
        expiries = sorted({r["expiry"] for r in options})
        if not expiries:
            raise ScalperError(f"{name} has no live options in Kite's list.")
        expiry = expiry if expiry in expiries else expiries[0]
        future = next((r for r in sorted(rows, key=lambda r: r["expiry"]) if r["type"] == "FUT"), None)
        spot = self.price(spot_key)
        strikes = sorted({float(r["strike"]) for r in options if r["expiry"] == expiry})
        step = _step(strikes)
        atm = min(strikes, key=lambda k: abs(k - spot)) if spot else strikes[len(strikes) // 2]
        at = strikes.index(atm)
        shown = strikes[max(0, at - around):at + around + 1]
        by = {(float(r["strike"]), r["type"]): r for r in options if r["expiry"] == expiry}
        out_rows = []
        for strike in shown:
            row = {"strike": strike}
            for kind in ("CE", "PE"):
                contract = by.get((strike, kind))
                if contract:
                    self._remember(contract)
                    row[kind.lower()] = self._contract_view(contract)
            out_rows.append(row)
        if future:
            self._remember(future)
        lot = next((r["lot_size"] for r in options), 1)
        future_view = self._contract_view(future) if future else None
        self._attach_quotes(out_rows, future_view)
        now = self.desk._now()
        return {"underlying": name.strip().upper(), "spot_key": spot_key, "spot": spot, "expiry": expiry,
                "sessions_left": _sessions_after(today, expiry), "today_trading": market.is_trading_day(now),
                "expiries": expiries[:8], "step": step, "atm": atm, "lot_size": lot,
                "freeze": self.freeze_of(options[0]), "rows": out_rows,
                "future": future_view,
                "stock": spot_key if name.strip().upper() not in INDICES else None}

    def _attach_quotes(self, rows: list[dict], future: dict | None = None) -> None:
        """Last price, bid, ask and OI on each shown contract: from the stream when it has them, else one quote
        call for the whole chain (so the chain is filled without the stream too)."""
        views = [row[k] for row in rows for k in ("ce", "pe") if row.get(k)] + ([future] if future else [])
        missing = []
        for view in views:
            tick = self.stream.latest(view["key"]) if self.stream is not None else None
            if tick and tick.get("ltp"):
                view.update(ltp=tick["ltp"], bid=tick.get("bid"), ask=tick.get("ask"), oi=tick.get("oi"))
            else:
                missing.append(view)
        kite = self.desk.kite
        if not missing or not kite.connected or "get_quotes" not in kite.tools:
            return
        with contextlib.suppress(KiteError, Exception):
            quotes = kite.quotes([v["key"] for v in missing])
            for view in missing:
                raw = quotes.get(view["key"]) or {}
                depth = raw.get("depth") or {}
                bid = next((float(b["price"]) for b in depth.get("buy") or [] if b.get("quantity") and b.get("price")), None)
                ask = next((float(a["price"]) for a in depth.get("sell") or [] if a.get("quantity") and a.get("price")), None)
                if raw.get("last_price"):
                    view.update(ltp=float(raw["last_price"]), bid=bid, ask=ask, oi=raw.get("oi"))

    def _remember(self, contract: dict) -> None:
        self._contracts[(contract["exchange"], contract["tradingsymbol"])] = contract

    def contract(self, exchange: str, tradingsymbol: str) -> dict | None:
        """A contract a chain here has shown (stock options are not in the desk's index list)."""
        found = self._contracts.get((exchange.upper(), tradingsymbol.upper()))
        return {"tick_size": 0.05, "freeze_quantity": 0, **found} if found else None

    def _contract_view(self, c: dict) -> dict:
        return {"key": f"{c['exchange']}:{c['tradingsymbol']}", "exchange": c["exchange"],
                "tradingsymbol": c["tradingsymbol"], "strike": c.get("strike"), "type": c["type"],
                "expiry": c["expiry"], "lot_size": int(c.get("lot_size") or 1), "tick": float(c.get("tick_size") or 0.05)}

    def strike_for(self, name: str, kind: str, expiry: str, offset: int, spot: float | None = None) -> dict:
        """The CE or PE ``offset`` strikes out of the money from ATM (negative = in the money)."""
        rows, spot_key = self._rows_for(name)
        spot = spot or self.price(spot_key)
        if not spot:
            raise ScalperError(f"No live price for {spot_key} to find the ATM strike.")
        options = [r for r in rows if r["type"] == kind.upper() and r["expiry"] == expiry]
        if not options:
            raise ScalperError(f"No {kind.upper()} contracts for {expiry}.")
        strikes = sorted({float(r["strike"]) for r in options})
        at = strikes.index(min(strikes, key=lambda k: abs(k - spot)))
        index = at + offset if kind.lower() == "ce" else at - offset
        strike = strikes[max(0, min(len(strikes) - 1, index))]
        contract = next(r for r in options if float(r["strike"]) == strike)
        self._remember(contract)
        return contract

    # -- prices ----------------------------------------------------------------------------------------------
    def quote(self, key: str) -> dict | None:
        """{ltp, bid, ask} for an instrument: Kite's live stream, else a quote call (paper only uses that)."""
        if self.stream is not None:
            tick = self.stream.latest(key)
            if tick and tick.get("ltp"):
                return {"ltp": tick["ltp"], "bid": tick.get("bid"), "ask": tick.get("ask"), "source": "stream",
                        "oi": tick.get("oi")}
        cached = self._quote_cache.get(key)
        if cached and self._mono() - cached[0] < QUOTE_CACHE_SECONDS:
            return cached[1]
        quote = None
        kite = self.desk.kite
        if kite.connected and "get_quotes" in kite.tools:
            with contextlib.suppress(KiteError, Exception):
                raw = kite.quotes([key]).get(key) or {}
                depth = raw.get("depth") or {}
                bid = next((float(b["price"]) for b in depth.get("buy") or [] if b.get("quantity") and b.get("price")), None)
                ask = next((float(a["price"]) for a in depth.get("sell") or [] if a.get("quantity") and a.get("price")), None)
                if raw.get("last_price"):
                    quote = {"ltp": float(raw["last_price"]), "bid": bid, "ask": ask, "source": "quote"}
        if quote is None:
            price, _ = self.desk.last_price(key)
            quote = {"ltp": price, "bid": None, "ask": None, "source": "last"} if price else None
        if quote:
            self._quote_cache[key] = (self._mono(), quote)
        return quote

    def price(self, key: str) -> float | None:
        q = self.quote(key)
        return q["ltp"] if q else None

    def stream_live(self) -> bool:
        return bool(self.stream is not None and self.stream.status()["state"] == "live")

    # -- arming ----------------------------------------------------------------------------------------------
    def arm(self, mode: str, phrase: str = "") -> dict:
        if mode not in ("paper", "live"):
            raise ScalperError("mode must be paper or live")
        with self._lock:
            self._roll_day()
            if mode == "live":
                if " ".join(str(phrase).upper().split()) != ARM_PHRASE:
                    raise ScalperError(f'Type "{ARM_PHRASE}" exactly to arm live trading.')
                if not self.desk.settings.get("live_enabled"):
                    raise ScalperError("Live trading is switched off. Enable it in Settings first.")
                if not self.state["prefs"]["daily_loss_limit"]:
                    raise ScalperError("Set your daily loss limit (Pro Scalper → Settings) before arming live.")
                if not self.stream_live():
                    raise ScalperError("Live trading needs Kite's live price stream. "
                                       + (self.stream.status()["reason"] if self.stream is not None else ""))
            self.state["armed"][mode] = self._today()
            self._save()
        return self.view(mode)

    def disarm(self, mode: str) -> dict:
        with self._lock:
            self.state["armed"].pop(mode, None)
            self._save()
        return self.view(mode)

    def armed(self, mode: str) -> bool:
        return self.state["armed"].get(mode) == self._today()

    # -- the checks before a new trade --------------------------------------------------------------------------
    def _open_lots(self, mode: str) -> int:
        return sum(p["lots"] for p in self.state["positions"] if p["mode"] == mode and p["kind"] != "stock") + \
            sum(w["lots"] for w in self.state["working"] if w["mode"] == mode and w["purpose"] == "entry"
                and w["kind"] != "stock")

    def _entry_blocks(self, mode: str, kind: str, lots: int, freeing: int = 0) -> list[str]:
        """Why a new trade would be refused now; ``freeing`` is lots a trade closed first gives back."""
        prefs, errors = self.state["prefs"], []
        if self.gate():
            return [self.gate()]
        if not self.armed(mode):
            errors.append(f"Arm Pro Scalper for {mode} trading first.")
        locked = self.state["locked"].get(mode)
        if locked:
            errors.append(locked)
        paused = self.state["pause_until"].get(mode) or 0
        if paused > self._clock():
            left = int((paused - self._clock()) // 60) + 1
            errors.append(f"Paused after {prefs['pause_after_losses']} losing trades in a row: new trades in "
                          f"{left} min.")
        if kind != "stock":
            if lots > prefs["max_lots_per_order"]:
                errors.append(f"{lots} lots is above your limit of {prefs['max_lots_per_order']} a trade.")
            if self._open_lots(mode) - freeing + lots > prefs["max_open_lots"]:
                errors.append(f"That would make {self._open_lots(mode) - freeing + lots} open lots; your limit is "
                              f"{prefs['max_open_lots']}.")
        if prefs["max_trades_per_day"] and self._stats(mode)["trades"] >= prefs["max_trades_per_day"]:
            errors.append(f"You have taken {prefs['max_trades_per_day']} trades today, your limit.")
        if mode == "live" and not self.stream_live():
            errors.append("Kite's live stream is not running, so live orders are paused.")
        return errors

    def _leg(self, raw: dict) -> dict:
        """The instrument an order or trigger is for, checked."""
        kind = str(raw.get("kind") or "").lower()
        if kind not in KINDS:
            raise ScalperError("kind must be ce, pe, fut or stock")
        key = str(raw.get("key") or "").strip().upper()
        if ":" not in key:
            raise ScalperError("Pick the contract (its key, such as NFO:NIFTY26DEC24500CE).")
        exchange, symbol = key.split(":", 1)
        if kind == "stock":
            if exchange not in ("NSE", "BSE"):
                raise ScalperError("A share trades on NSE or BSE.")
            return {"kind": kind, "key": key, "exchange": exchange, "tradingsymbol": symbol, "lot_size": 1,
                    "tick": 0.05, "underlying": symbol, "spot_key": key, "strike": None, "expiry": None}
        contract = self.desk.contract_lookup(exchange, symbol) if self.desk.contract_lookup else None
        contract = contract or self.contract(exchange, symbol)
        if not contract:
            raise ScalperError(f"{key} is not a contract the desk knows. Reload the option chain.")
        want = {"ce": "CE", "pe": "PE", "fut": "FUT"}[kind]
        if contract["type"] != want:
            raise ScalperError(f"{key} is a {contract['type']}, not a {want}.")
        underlying = contract["underlying"]
        spot_key = str(raw.get("spot_key") or "").strip().upper() or SPOT.get(underlying) or f"NSE:{underlying}"
        return {"kind": kind, "key": key, "exchange": exchange, "tradingsymbol": symbol,
                "lot_size": int(contract.get("lot_size") or 1), "tick": float(contract.get("tick_size") or 0.05),
                "underlying": underlying, "spot_key": spot_key, "strike": contract.get("strike"),
                "expiry": contract.get("expiry"), "freeze": self.freeze_of(contract)}

    @staticmethod
    def _level_spec(raw, label: str) -> dict | None:
        if raw in (None, "", {}):
            return None
        if not isinstance(raw, dict):
            raise ScalperError(f"{label} must say its unit and value.")
        unit = str(raw.get("unit") or "points")
        if unit not in UNITS:
            raise ScalperError(f"{label} unit must be index points, premium points, premium price or rupees.")
        try:
            value = float(raw.get("value"))
        except (TypeError, ValueError):
            return None
        if not math.isfinite(value) or value <= 0:
            return None
        return {"unit": unit, "value": value}

    def _lots(self, raw: dict, leg: dict) -> tuple[int, int]:
        try:
            lots = int(raw.get("lots") or raw.get("quantity") or 0)
        except (TypeError, ValueError):
            lots = 0
        if lots <= 0:
            raise ScalperError("Lots must be a whole number above zero." if leg["kind"] != "stock" else
                               "Quantity must be a whole number above zero.")
        return lots, lots * leg["lot_size"]

    def _entry_price(self, leg: dict, side: str, mode: str) -> tuple[float, dict]:
        """The limit for a new order: the best ask for a buy, the best bid for a sell (plus a few ticks live)."""
        quote = self.quote(leg["key"])
        if not quote or not quote.get("ltp"):
            raise ScalperError(f"No price for {leg['tradingsymbol']} right now.")
        best = quote.get("ask") if side == "BUY" else quote.get("bid")
        if not best:
            if mode == "live":
                raise ScalperError(f"{leg['tradingsymbol']} has no {'seller' if side == 'BUY' else 'buyer'} right now "
                                   f"(empty order book). Not sent.")
            best = quote["ltp"]
        spread_cap = self.state["prefs"]["max_spread_pct"]
        if spread_cap and quote.get("bid") and quote.get("ask"):
            spread = (quote["ask"] - quote["bid"]) / ((quote["ask"] + quote["bid"]) / 2) * 100
            if spread > spread_cap:
                raise ScalperError(f"The spread on {leg['tradingsymbol']} is {spread:.2f}%, above your "
                                   f"{spread_cap:g}% limit. Pick a busier strike.")
        if mode == "live":
            ticks = self.state["prefs"]["price_buffer_ticks"] * leg["tick"]
            best = _tick_round(best + ticks, leg["tick"], "up") if side == "BUY" else \
                _tick_round(max(best - ticks, leg["tick"]), leg["tick"], "down")
        return _tick_round(best, leg["tick"]), quote

    # -- the ticket: what an order would cost --------------------------------------------------------------------
    def ticket(self, raw: dict) -> dict:
        mode = raw.get("mode", "paper")
        leg = self._leg(raw)
        lots, quantity = self._lots(raw, leg)
        side = "SELL" if str(raw.get("action")) == "sell" else "BUY"
        quote = self.quote(leg["key"]) or {}
        price = (quote.get("ask") if side == "BUY" else quote.get("bid")) or quote.get("ltp")
        out = {"key": leg["key"], "lots": lots, "quantity": quantity, "side": side, "price": price,
               "bid": quote.get("bid"), "ask": quote.get("ask"), "ltp": quote.get("ltp"), "blocks": []}
        if price:
            buy = fees("BUY", quantity, price, "MIS", leg["exchange"], leg["tradingsymbol"]).total
            sell = fees("SELL", quantity, price, "MIS", leg["exchange"], leg["tradingsymbol"]).total
            out.update(value=round(price * quantity, 2), charges=round(buy + sell, 2),
                       breakeven=round((buy + sell) / quantity, 2))
        parts = math.ceil(quantity / leg["freeze"]) if leg.get("freeze") else 1
        out["parts"] = parts
        if side == "SELL" and leg["kind"] != "stock":
            with contextlib.suppress(Exception):
                from . import margin as zerodha_margin

                answer = zerodha_margin.basket(self.desk.kite, [{
                    "exchange": leg["exchange"], "tradingsymbol": leg["tradingsymbol"], "side": "SELL",
                    "quantity": quantity, "price": price or 0}], product="MIS")
                out["margin"] = answer.get("total")
        out["blocks"] = self._entry_blocks(mode, leg["kind"], lots)
        return out

    # -- new trades ----------------------------------------------------------------------------------------------
    def order(self, raw: dict, source_note: str = "") -> dict:
        """A new trade now: buy (long) or sell (short) the picked contract with its stoploss and target."""
        mode = raw.get("mode")
        if mode not in ("paper", "live"):
            raise ScalperError("mode must be paper or live")
        leg = self._leg(raw)
        lots, quantity = self._lots(raw, leg)
        action = str(raw.get("action") or "")
        if action not in ("buy", "sell"):
            raise ScalperError("action must be buy or sell")
        stop = self._level_spec(raw.get("stop"), "Stoploss")
        target = self._level_spec(raw.get("target"), "Target")
        to_cost = self._to_cost_spec(raw.get("to_cost"))
        with self._lock:
            self._roll_day()
            blocks = self._entry_blocks(mode, leg["kind"], lots)
            if blocks:
                raise OrderRejected(blocks)
            side = "BUY" if action == "buy" else "SELL"
            price, quote = self._entry_price(leg, side, mode)
            cap = raw.get("max_premium")
            if cap and side == "BUY" and price > float(cap):
                raise OrderRejected([f"The ask {price:,.2f} is above your most-I'll-pay {float(cap):,.2f}. Not bought."])
            wrong = self._price_levels_wrong(stop, target, price, side == "BUY")
            if wrong:
                raise OrderRejected([wrong])
            spec = {**leg, "mode": mode, "side": "long" if side == "BUY" else "short", "lots": lots,
                    "quantity": quantity, "stop": stop, "target": target, "note": source_note, "to_cost": to_cost,
                    "spot_at_order": self.price(leg["spot_key"]),
                    # An order you press is a manual order (a share short sale needs one); a trigger's is not.
                    "manual": not source_note.startswith("trigger")}
            if mode == "paper":
                return self._paper_entry(spec, side, price)
            return self._live_entry(spec, side, price)

    def _raw_order(self, spec: dict, side: str, quantity: int, price: float, *, closing: bool,
                   order_type: str = "LIMIT", trigger: float = 0.0) -> dict:
        raw = {"exchange": spec["exchange"], "tradingsymbol": spec["tradingsymbol"], "side": side,
               "quantity": quantity, "product": "MIS", "order_type": order_type, "price": price}
        if trigger:
            raw["trigger_price"] = trigger
        derivative = spec["kind"] != "stock"
        if spec["side"] == "short":
            raw["intent"] = "close" if closing else "open"
        elif derivative and not closing:
            raw["intent"] = "open"
        return raw

    def _source(self, spec: dict) -> str:
        return f"scalp:{spec.get('id') or 'new'}"

    def _parts(self, spec: dict, quantity: int) -> list[int]:
        freeze, lot = spec.get("freeze") or 0, spec["lot_size"]
        if not freeze or quantity <= freeze:
            return [quantity]
        size = max(lot, (freeze // lot) * lot)
        parts = [size] * (quantity // size)
        if quantity % size:
            parts.append(quantity % size)
        return parts

    @staticmethod
    def _stop_price(spec: dict, price: float) -> float | None:
        """A share trade's stoploss as a price, for the desk's per-trade risk check."""
        stop = spec.get("stop")
        if spec["kind"] != "stock" or not stop:
            return None
        distance = stop["value"] / spec["quantity"] if stop["unit"] == "rupees" else stop["value"]
        level = price - distance if spec["side"] == "long" else price + distance
        return round(level, 2) if level > 0 else None

    def _place_entry(self, spec: dict, side: str, part: int, price: float, mode: str) -> dict:
        return self.desk.auto_place(self._raw_order(spec, side, part, price, closing=False), mode, self._source(spec),
                                    allow_short=spec["side"] == "short",
                                    fill_price=price if mode == "paper" else None,
                                    manual=bool(spec.get("manual")) and spec["kind"] == "stock",
                                    stop=self._stop_price(spec, price))

    def _paper_entry(self, spec: dict, side: str, price: float) -> dict:
        spec["id"] = uuid.uuid4().hex[:10]
        filled = 0
        for part in self._parts(spec, spec["quantity"]):
            try:
                self._place_entry(spec, side, part, price, "paper")
            except (OrderRejected, KiteError):
                if not filled:
                    raise
                break                       # the parts already filled are the position
            filled += part
        return self._opened(spec, filled, price)

    def _opened(self, spec: dict, quantity: int, average: float) -> dict:
        """A filled entry becomes a position with its stoploss and target levels."""
        spot = self.price(spec["spot_key"]) or spec.get("spot_at_order")
        lots = quantity // spec["lot_size"] if spec["kind"] != "stock" else quantity
        position = {**{k: spec.get(k) for k in ("id", "mode", "kind", "key", "exchange", "tradingsymbol", "lot_size",
                                                "tick", "underlying", "spot_key", "strike", "expiry", "side", "stop",
                                                "target", "freeze", "note", "to_cost")},
                    "to_cost_done": False,
                    "lots": lots, "quantity": quantity, "avg": round(average, 2), "entry_spot": spot,
                    "opened": self._stamp(), "state": "open", "bias": bias_of(spec["kind"], spec["side"]),
                    "safety": None, "log": []}
        self._set_levels(position)
        self.state["positions"].append(position)
        self._stats(spec["mode"])["trades"] += 1
        self._log(position, f"Opened {position['side']} {quantity} at {average:,.2f}"
                  + (f" ({position['spot_key'].split(':')[1]} at {spot:,.2f})" if spot else ""))
        if spec["mode"] == "live":
            self._place_safety(position)
        else:
            self._paper_safety(position)
        self._relisten()
        self._save()
        self._wake.set()
        return {"ok": True, "position": self._position_view(position)}

    @staticmethod
    def _price_levels_wrong(stop: dict | None, target: dict | None, price: float, long: bool) -> str | None:
        """A stoploss or target typed as the contract's own price must sit on the right side of the entry price,
        or the trade would close the moment it opens. Returns why not, or None."""
        verb, word = ("buy", "ask") if long else ("sell", "bid")
        s = stop["value"] if stop and stop["unit"] == "price" else None
        t = target["value"] if target and target["unit"] == "price" else None
        if s is not None and ((long and s >= price) or (not long and s <= price)):
            return (f"Stoploss {s:,.2f} must be {'below' if long else 'above'} the {word} {price:,.2f} for a {verb}. "
                    "Not placed.")
        if t is not None and ((long and t <= price) or (not long and t >= price)):
            return (f"Target {t:,.2f} must be {'above' if long else 'below'} the {word} {price:,.2f} for a {verb}. "
                    "Not placed.")
        return None

    def _set_levels(self, position: dict) -> None:
        """Turn the stoploss and target into the prices the watcher compares: on the underlying (points), the
        contract (premium) or the P&L (rupees)."""
        for name in ("stop", "target"):
            spec = position.get(name)
            if not spec:
                position[f"{name}_level"] = None
                continue
            unit, value = spec["unit"], spec["value"]
            sign = -1 if name == "stop" else 1
            if unit == "points":
                base = position.get("entry_spot")
                if not base:
                    position[f"{name}_level"] = None
                    continue
                direction = 1 if position["bias"] == "up" else -1
                position[f"{name}_level"] = round(base + sign * direction * value, 2)
            elif unit == "premium":
                direction = 1 if position["side"] == "long" else -1
                position[f"{name}_level"] = round(position["avg"] + sign * direction * value, 2)
            elif unit == "price":
                # Typed as the premium itself (stoploss 80, target 150): from now on it is a premium level.
                position[name] = {"unit": "premium", "value": round(abs(value - position["avg"]), 2)}
                position[f"{name}_level"] = round(value, 2)
            else:
                position[f"{name}_level"] = round(sign * value, 2)

    def _live_entry(self, spec: dict, side: str, price: float) -> dict:
        spec["id"] = uuid.uuid4().hex[:10]
        chunks = []
        try:
            for part in self._parts(spec, spec["quantity"]):
                placed = self._place_entry(spec, side, part, price, "live")
                chunks.append({"order_id": str(placed.get("order_id")), "qty": part, "filled": 0, "avg": 0.0,
                               "status": "OPEN"})
        except (OrderRejected, KiteError) as exc:
            if not chunks:
                raise
            self.desk.notifier.notify("Pro Scalper: part of an order was refused",
                                      f"{spec['tradingsymbol']}: {exc}. The parts already sent are being watched.", "bad")
        working = {"id": spec["id"], "purpose": "entry", "mode": "live", "kind": spec["kind"], "lots": spec["lots"],
                   "side": side, "price": price, "attempts": 0, "placed": self._mono(), "chunks": chunks,
                   "spec": spec, "started": self._stamp()}
        self.state["working"].append(working)
        self._relisten()
        self._save()
        self._wake.set()
        return {"ok": True, "working": self._working_view(working)}

    # -- the exchange safety stoploss ----------------------------------------------------------------------------
    def _safety_trigger(self, position: dict) -> float | None:
        prefs = self.state["prefs"]
        pct = prefs["safety_stop_pct"] if position["kind"] in ("ce", "pe") else prefs["safety_stop_pct_other"]
        if not pct:
            return None
        tick = position.get("tick") or 0.05
        stop = position.get("stop_level") if (position.get("stop") or {}).get("unit") == "premium" else None
        if position["side"] == "long":
            trigger = position["avg"] * (1 - pct / 100)
            if stop and stop <= trigger:       # your own premium stoploss is wider: the safety goes beyond it
                trigger = stop * (1 - SAFETY_LIMIT_GAP)
            return _tick_round(trigger, tick, "down")
        trigger = position["avg"] * (1 + pct / 100)
        if stop and stop >= trigger:
            trigger = stop * (1 + SAFETY_LIMIT_GAP)
        return _tick_round(trigger, tick, "up")

    def _refit_safety(self, position: dict) -> None:
        """A premium stoploss moved to or past the safety stoploss: move the safety beyond it, so the safety (the
        backstop) never exits before your own stoploss."""
        safety, stop = position.get("safety"), position.get("stop_level")
        if not safety or not safety.get("trigger") or (position.get("stop") or {}).get("unit") != "premium" or not stop:
            return
        long = position["side"] == "long"
        if (long and stop > safety["trigger"]) or (not long and stop < safety["trigger"]):
            return
        trigger = self._safety_trigger(position)
        if not trigger:
            return
        if safety.get("kind") == "watch":
            safety["trigger"] = trigger
            return
        tick = position.get("tick") or 0.05
        limit = _tick_round(trigger * (1 - SAFETY_LIMIT_GAP), tick, "down") if long else \
            _tick_round(trigger * (1 + SAFETY_LIMIT_GAP), tick, "up")
        try:
            for item in safety.get("orders") or []:
                self.desk.kite.modify_order(item["order_id"], order_type="SL", quantity=item["qty"], price=limit,
                                            trigger_price=trigger)
        except Exception as exc:  # noqa: BLE001 - Kite or the network; your stoploss is still watched
            self._log(position, f"Could not move the exchange safety stoploss beyond your stoploss: {exc}.")
            self.desk.notifier.notify(f"Pro Scalper: {position['tradingsymbol']} safety stoploss not moved",
                                      f"Your stoploss {stop:,.2f} is at or past the exchange safety stoploss "
                                      f"{safety['trigger']:,.2f}, which may exit first. {exc}", "bad")
            return
        safety["trigger"], safety["limit"] = trigger, limit
        self._log(position, f"Safety stoploss at the exchange moved to {trigger:,.2f}, beyond your stoploss.")

    def _paper_safety(self, position: dict) -> None:
        trigger = self._safety_trigger(position)
        if trigger:
            position["safety"] = {"kind": "watch", "trigger": trigger, "orders": []}

    def _place_safety(self, position: dict) -> None:
        trigger = self._safety_trigger(position)
        if not trigger:
            return
        tick = position.get("tick") or 0.05
        exit_side = "SELL" if position["side"] == "long" else "BUY"
        limit = _tick_round(trigger * (1 - SAFETY_LIMIT_GAP), tick, "down") if exit_side == "SELL" else \
            _tick_round(trigger * (1 + SAFETY_LIMIT_GAP), tick, "up")
        orders, problem = [], None
        for part in self._parts(position, position["quantity"]):
            for attempt in range(3):           # Kite can take a moment to show a fresh fill in positions
                try:
                    placed = self.desk.auto_place(self._raw_order(position, exit_side, part, limit, closing=True,
                                                                  order_type="SL", trigger=trigger),
                                                  "live", self._source(position), protective=True)
                    orders.append({"order_id": str(placed.get("order_id")), "qty": part})
                    break
                except (OrderRejected, KiteError) as exc:
                    problem = exc
                    time.sleep(0.4 * (attempt + 1))
            else:
                break
        position["safety"] = {"kind": "order", "trigger": trigger, "limit": limit, "orders": orders}
        if orders and sum(o["qty"] for o in orders) == position["quantity"]:
            self._log(position, f"Safety stoploss at the exchange: trigger {trigger:,.2f}.")
        else:
            self._log(position, f"Safety stoploss NOT fully placed: {problem}. The desk is watching the stop.")
            self.desk.notifier.notify(f"Pro Scalper: {position['tradingsymbol']} has no exchange stoploss",
                                      f"{problem}. The desk still watches your stoploss while it runs.", "bad")

    # -- exits -------------------------------------------------------------------------------------------------
    def claimed(self, instrument: str, source: str, mode: str) -> int:
        """The signed quantity of ``instrument`` that open ``mode`` Pro Scalper trades other than ``source``
        (``scalp:<id>``) hold: below zero for a short. The desk's order check uses it with the F&O algos' claims.

        Read without the lock on purpose: the order check runs while an F&O algo or this scalper holds its own lock,
        and taking the other's would deadlock. A list snapshot is enough for a quantity check."""
        total = 0
        for p in list(self.state.get("positions") or []):
            if p.get("mode") == mode and p.get("key") == instrument and p.get("state") in ("open", "exiting") \
                    and self._source(p) != source:
                total += int(p.get("quantity") or 0) * (1 if p.get("side") == "long" else -1)
        return total

    def _position(self, position_id: str) -> dict:
        found = next((p for p in self.state["positions"] if p["id"] == position_id), None)
        if found is None:
            raise ScalperError("That trade is not open any more.")
        return found

    def exit(self, position_id: str, reason: str = "you pressed Exit") -> dict:
        with self._lock:
            position = self._position(position_id)
            self._exit(position, reason)
            self._save()
            return {"ok": True, "position": self._position_view(position)}

    def exit_all(self, mode: str, reason: str = "you pressed Exit all") -> dict:
        with self._lock:
            cancelled = self._cancel_waiting(mode)
            done, failed = 0, []
            for position in list(self.state["positions"]):
                if position["mode"] == mode and position["state"] == "open":
                    if self._try_exit(position, reason, wait=False):
                        done += 1
                    else:
                        failed.append(f"{position['tradingsymbol']}: {position.get('exit_failed')}")
            self._save()
        return {"ok": not failed, "exited": done, "cancelled": cancelled, "failed": failed}

    def cancel_orders(self, mode: str) -> dict:
        with self._lock:
            cancelled = self._cancel_waiting(mode)
            self._save()
        return {"ok": True, "cancelled": cancelled}

    def _cancel_waiting(self, mode: str) -> int:
        count = 0
        for trigger in self.state["triggers"]:
            if trigger["mode"] == mode and trigger["state"] == "waiting":
                trigger["state"], trigger["note"] = "cancelled", "cancelled"
                count += 1
        for working in list(self.state["working"]):
            if working["mode"] == mode and working["purpose"] == "entry":
                for chunk in working["chunks"]:
                    if chunk["status"] in ("OPEN", "TRIGGER PENDING", "PUT ORDER REQ RECEIVED", "VALIDATION PENDING"):
                        with contextlib.suppress(KiteError, Exception):
                            self.desk.kite.cancel_order(chunk["order_id"])
                working["cancel"] = True
                count += 1
        return count

    def _exit_price(self, position: dict, attempt: int = 0) -> float:
        quote = self.quote(position["key"]) or {}
        exit_side = "SELL" if position["side"] == "long" else "BUY"
        best = quote.get("bid") if exit_side == "SELL" else quote.get("ask")
        best = best or quote.get("ltp")
        if not best:
            raise ScalperError(f"No price for {position['tradingsymbol']} to exit at.")
        tick = position.get("tick") or 0.05
        if position["mode"] == "paper":
            return _tick_round(best, tick)
        ticks = (self.state["prefs"]["price_buffer_ticks"] + 2 * attempt) * tick
        return _tick_round(max(best - ticks, tick), tick, "down") if exit_side == "SELL" else \
            _tick_round(best + ticks, tick, "up")

    def _exit(self, position: dict, reason: str) -> None:
        if position["state"] != "open":
            raise ScalperError("This trade is already being closed.")
        exit_side = "SELL" if position["side"] == "long" else "BUY"
        price = self._exit_price(position)
        position["exit_reason"] = reason
        if position["mode"] == "paper":
            for part in self._parts(position, position["quantity"]):
                self.desk.auto_place(self._raw_order(position, exit_side, part, price, closing=True), "paper",
                                     self._source(position), fill_price=price)
            self._closed(position, price)
            return
        position["state"] = "exiting"
        chunks = []
        safety = position.get("safety") or {}
        if safety.get("kind") == "order" and safety.get("orders"):
            # The safety stoploss becomes the exit: one order at the exchange, never two.
            for item in safety["orders"]:
                try:
                    self.desk.kite.modify_order(item["order_id"], order_type="LIMIT", quantity=item["qty"], price=price)
                    chunks.append({"order_id": item["order_id"], "qty": item["qty"], "filled": 0, "avg": 0.0,
                                   "status": "OPEN"})
                except KiteError as exc:
                    # Already filled (the stop hit) or gone: the status check settles which.
                    chunks.append({"order_id": item["order_id"], "qty": item["qty"], "filled": 0, "avg": 0.0,
                                   "status": "CHECK", "note": str(exc)})
            covered = sum(c["qty"] for c in chunks)
        else:
            covered = 0
        rest = position["quantity"] - covered
        problem = None
        if rest > 0:
            for part in self._parts(position, rest):
                try:
                    placed = self.desk.auto_place(self._raw_order(position, exit_side, part, price, closing=True),
                                                  "live", self._source(position))
                except (OrderRejected, KiteError) as exc:
                    problem = exc
                    break
                chunks.append({"order_id": str(placed.get("order_id")), "qty": part, "filled": 0, "avg": 0.0,
                               "status": "OPEN"})
        if problem is not None and not chunks:
            # Nothing is working at the exchange: the trade is still open and still watched, and the exit is tried
            # again. Left "exiting" it would sit with no stoploss, no target and no square-off.
            position["state"] = "open"
            position.pop("exit_reason", None)
            raise problem
        if problem is not None:
            # Some parts went; what they do not cover stays open when they settle (see _settle) and is exited again.
            self._log(position, f"Exit sent for part only: {problem}.")
        working = {"id": position["id"], "purpose": "exit", "mode": "live", "kind": position["kind"],
                   "lots": position["lots"], "side": exit_side, "price": price, "attempts": 0, "placed": self._mono(),
                   "chunks": chunks, "started": self._stamp()}
        self.state["working"] = [w for w in self.state["working"] if not (w["id"] == position["id"]
                                                                          and w["purpose"] == "exit")]
        self.state["working"].append(working)
        self._log(position, f"Exit sent at {price:,.2f}: {reason}.")
        self._wake.set()

    def _try_exit(self, position: dict, reason: str, wait: bool = True) -> bool:
        """Exit ``position``; if the exit is refused, say so once (log and alert) and leave the trade open to be
        tried again after EXIT_RETRY_SECONDS. Returns whether the exit went."""
        try:
            self._exit(position, reason)
        except (OrderRejected, KiteError, ScalperError) as exc:
            text = str(exc)
            first = position.get("exit_failed") != text
            position["exit_failed"] = text
            if wait:
                position["exit_retry_at"] = self._clock() + EXIT_RETRY_SECONDS
            if first:
                self._log(position, f"Exit for {reason} refused: {text}. The desk keeps trying.")
                where = " Check the position in Kite." if position["mode"] == "live" else ""
                self.desk.notifier.notify(f"Pro Scalper: {position['tradingsymbol']} NOT closed",
                                          f"{reason}: {text}. The trade is still open; the desk keeps trying.{where}",
                                          "bad")
            return False
        position.pop("exit_failed", None)
        position.pop("exit_retry_at", None)
        return True

    def _closed(self, position: dict, price: float) -> None:
        sign = 1 if position["side"] == "long" else -1
        gross = (price - position["avg"]) * position["quantity"] * sign
        entry_side = "BUY" if position["side"] == "long" else "SELL"
        exit_side = "SELL" if entry_side == "BUY" else "BUY"
        charges = fees(entry_side, position["quantity"], position["avg"], "MIS", position["exchange"],
                       position["tradingsymbol"]).total + \
            fees(exit_side, position["quantity"], price, "MIS", position["exchange"], position["tradingsymbol"]).total
        net = round(gross - charges, 2)
        position.update(state="closed", exit_price=round(price, 2), closed=self._stamp(), pnl=net,
                        charges=round(charges, 2), exit_spot=self.price(position["spot_key"]))
        stats = self._stats(position["mode"])
        stats["realised"] = round(stats["realised"] + net, 2)
        stats["charges"] = round(stats["charges"] + charges, 2)
        streak = self.state["streak"]
        if net < 0:
            stats["losses"] += 1
            streak[position["mode"]] = streak.get(position["mode"], 0) + 1
            after = self.state["prefs"]["pause_after_losses"]
            if after and streak[position["mode"]] >= after:
                self.state["pause_until"][position["mode"]] = self._clock() + self.state["prefs"]["pause_minutes"] * 60
                streak[position["mode"]] = 0
                self.desk.notifier.notify("Pro Scalper paused",
                                          f"{after} losing trades in a row. New trades resume in "
                                          f"{self.state['prefs']['pause_minutes']} min.", "warn")
        else:
            stats["wins"] += 1
            streak[position["mode"]] = 0
        self._log(position, f"Closed at {price:,.2f} ({position.get('exit_reason')}): {_rs(net)} after charges.")
        self.state["positions"] = [p for p in self.state["positions"] if p["id"] != position["id"]]
        self.state["closed"].append(position)
        self._relisten()

    def _flip_of(self, position: dict, raw: dict) -> dict:
        """The order that takes the other side of ``position``: a CE buy becomes a PE buy of the same lots (the PE
        you picked, else the ATM one), a PE the same way round, a future or share buy becomes a sale and back."""
        new = {"mode": position["mode"], "lots": position["lots"] if position["kind"] != "stock" else position["quantity"],
               "stop": position.get("stop"), "target": position.get("target"), "spot_key": position["spot_key"]}
        if position["kind"] in ("ce", "pe"):
            other = "pe" if position["kind"] == "ce" else "ce"
            key = str((raw or {}).get("key") or "").strip().upper()
            if key:
                # The strike picked on screen counts only for the same index; a chart on another one falls to ATM.
                try:
                    picked = self._leg({"kind": other, "key": key})
                except ScalperError:
                    picked = None
                if not picked or picked["underlying"] != position["underlying"]:
                    key = ""
            if not key:
                contract = self.strike_for(position["underlying"], other, position["expiry"], 0)
                key = f"{contract['exchange']}:{contract['tradingsymbol']}"
            new.update(kind=other, key=key, action="buy" if position["side"] == "long" else "sell")
        else:
            new.update(kind=position["kind"], key=position["key"],
                       action="sell" if position["side"] == "long" else "buy")
        return new

    def _flip_blocks(self, position: dict, new: dict) -> tuple[list[str], dict]:
        """Why the new side of an exit-and-flip would be refused, checked before anything is closed."""
        mode = position["mode"]
        leg = self._leg(new)
        lots, quantity = self._lots(new, leg)
        blocks = self._entry_blocks(mode, leg["kind"], lots,
                                    freeing=position["lots"] if position["kind"] != "stock" else 0)
        # Closing at a loss can itself start the pause after losing trades, which would refuse the new side.
        after, ltp = self.state["prefs"]["pause_after_losses"], self.price(position["key"])
        if after and ltp and self._open_pnl(position, ltp) < 0 and \
                self.state["streak"].get(mode, 0) + 1 >= after and not any("Paused" in b for b in blocks):
            blocks.append(f"Closing this trade at a loss makes {after} losing trades in a row, which starts your "
                          f"{self.state['prefs']['pause_minutes']}-minute pause, so the new trade would be refused.")
        side = "BUY" if new["action"] == "buy" else "SELL"
        price = None
        try:
            price, _ = self._entry_price(leg, side, mode)
        except ScalperError as exc:
            blocks.append(str(exc))
        plan = {"close": {"tradingsymbol": position["tradingsymbol"], "side": position["side"], "lots": position["lots"],
                          "quantity": position["quantity"], "kind": position["kind"]},
                "open": {"tradingsymbol": leg["tradingsymbol"], "key": leg["key"], "kind": leg["kind"],
                         "action": new["action"], "lots": lots, "quantity": quantity, "price": price},
                "mode": mode, "blocks": blocks}
        return blocks, plan

    def reverse(self, position_id: str, raw: dict) -> dict:
        """Exit and flip: close a trade and open the same size the other way (see :meth:`_flip_of`).

        Your limits are checked for the new side first; if it would be refused, nothing is done and the trade stays
        open. ``{"preview": true}`` only returns the plan, for the confirmation."""
        raw = raw or {}
        with self._lock:
            position = self._position(position_id)
            if position["state"] != "open":
                raise ScalperError("This trade is already being closed.")
            mode = position["mode"]
            new = self._flip_of(position, raw)
            blocks, plan = self._flip_blocks(position, new)
            if raw.get("preview"):
                return {"ok": True, "plan": plan}
            if blocks:
                raise OrderRejected([f"Not flipped: {position['tradingsymbol']} stays open, because the new trade "
                                     f"would be refused. " + " ".join(blocks)])
            self._exit(position, "exit and flip")
            # Live: the exit must fill before the new side opens, or a share/future flip would net to zero.
            if mode == "live":
                self.state["pending_reverse"] = self.state.get("pending_reverse", []) + [{"after": position_id, "raw": new}]
                self._save()
                return {"ok": True, "reverse": "after the exit fills", "plan": plan}
            self._save()
        try:
            return self.order(new, source_note="reverse")
        except (OrderRejected, KiteError, ScalperError) as exc:
            raise ScalperError(self._flip_refused(position, new, exc)) from exc

    def _flip_refused(self, position: dict, new: dict, exc: Exception) -> str:
        """The trade was closed but its new side was refused: say so plainly, on screen, in the log and on Telegram."""
        reason = " ".join(exc.reasons) if isinstance(exc, OrderRejected) else str(exc)
        reason = reason.strip().rstrip(".")
        text = (f"{position['tradingsymbol']} was closed, but the new {new['action']} of "
                f"{new['key'].split(':', 1)[-1]} was refused: {reason}. You have no position from this trade now.")
        self._log(position, text)
        self.desk.notifier.notify("Pro Scalper: exit and flip only half done", text, "bad")
        self._save()
        return text

    def set_levels(self, position_id: str, raw: dict) -> dict:
        """Move a trade's stoploss or target (a dragged line): the new level in the trade's own unit."""
        with self._lock:
            position = self._position(position_id)
            for name in ("stop", "target"):
                if name not in raw:
                    continue
                value = raw[name]
                if value in (None, ""):
                    position[name], position[f"{name}_level"] = None, None
                    continue
                try:
                    level = float(value)
                except (TypeError, ValueError):
                    raise ScalperError(f"The {name} must be a number.") from None
                spec = position.get(name) or {"unit": str(raw.get("unit") or "points"), "value": 0}
                unit = spec["unit"]
                if unit == "points":
                    base = position.get("entry_spot") or 0
                    distance = abs(level - base)
                elif unit == "premium":
                    distance = abs(level - position["avg"])
                else:
                    distance = abs(level)
                position[name] = {"unit": unit, "value": round(distance, 2)}
                position[f"{name}_level"] = round(level, 2) if unit != "rupees" else round((-1 if name == "stop" else 1) * distance, 2)
            self._check_levels_sane(position)
            self._refit_safety(position)
            self._log(position, f"Levels changed: stoploss {position.get('stop_level')}, target {position.get('target_level')}.")
            self._save()
            return {"ok": True, "position": self._position_view(position)}

    def set_premium_levels(self, position_id: str, raw: dict) -> dict:
        """Set an open trade's stoploss and target as prices on the contract itself (premium for options). Both move
        to the premium, so a stoploss or target on the index no longer counts. An empty value removes that level."""
        def number(name: str) -> float | None:
            value = raw.get(name)
            if value in (None, ""):
                return None
            try:
                value = float(value)
            except (TypeError, ValueError):
                raise ScalperError(f"The {'stoploss' if name == 'stop' else 'target'} must be a number.") from None
            if not math.isfinite(value) or value <= 0:
                raise ScalperError(f"The {'stoploss' if name == 'stop' else 'target'} must be above zero.")
            return value
        stop, target = number("stop"), number("target")
        with self._lock:
            position = self._position(position_id)
            if position["state"] != "open":
                raise ScalperError("This trade is being closed.")
            ltp = self.price(position["key"])
            if not ltp:
                raise ScalperError(f"No live price for {position['tradingsymbol']} right now, so the levels can't be checked.")
            long = position["side"] == "long"
            if stop is not None and ((long and stop >= ltp) or (not long and stop <= ltp)):
                raise ScalperError(f"A stoploss at {stop:,.2f} would be hit at once (last price {ltp:,.2f}).")
            if target is not None and ((long and target <= ltp) or (not long and target >= ltp)):
                raise ScalperError(f"A target at {target:,.2f} would be hit at once (last price {ltp:,.2f}).")
            for name, level in (("stop", stop), ("target", target)):
                if level is None:
                    position[name], position[f"{name}_level"] = None, None
                else:
                    position[name] = {"unit": "premium", "value": round(abs(level - position["avg"]), 2)}
                    position[f"{name}_level"] = round(level, 2)
            self._refit_safety(position)
            self._log(position, f"Levels set on the premium: stoploss {position.get('stop_level') or 'none'}, "
                                f"target {position.get('target_level') or 'none'}.")
            self._save()
            return {"ok": True, "position": self._position_view(position)}

    def set_stop_price(self, position_id: str, level: float) -> dict:
        """Put a trade's stoploss on the contract's own price (premium), whatever unit it had: Stoploss to cost."""
        with self._lock:
            position = self._position(position_id)
            if position["state"] != "open":
                raise ScalperError("This trade is being closed.")
            level = float(level)
            ltp = self.price(position["key"])
            long = position["side"] == "long"
            if not ltp or (long and level >= ltp) or (not long and level <= ltp):
                raise ScalperError(f"A stoploss at {level:,.2f} would be hit at once (last price {ltp or 0:,.2f}).")
            before = position.get("stop_level")
            position["stop"] = {"unit": "premium", "value": round(abs(level - position["avg"]), 2)}
            position["stop_level"] = round(level, 2)
            self._refit_safety(position)
            self._log(position, f"Stoploss moved to {level:,.2f} on the premium (was {before}).")
            self._save()
            return {"ok": True, "position": self._position_view(position)}

    @staticmethod
    def _to_cost_spec(raw) -> float | None:
        """Premium points of profit at which the stoploss moves to cost (None: off)."""
        if raw in (None, "", 0, {}):
            return None
        value = raw.get("value") if isinstance(raw, dict) else raw
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise ScalperError("Stoploss to cost must be premium points of profit.") from None
        if not math.isfinite(value) or value <= 0:
            return None
        return round(value, 2)

    def breakeven(self, position: dict) -> float:
        """The premium where the trade nets zero after the charges of both sides."""
        entry_side, exit_side = ("BUY", "SELL") if position["side"] == "long" else ("SELL", "BUY")
        qty, avg = position["quantity"], position["avg"]
        charges = fees(entry_side, qty, avg, "MIS", position["exchange"], position["tradingsymbol"]).total + \
            fees(exit_side, qty, avg, "MIS", position["exchange"], position["tradingsymbol"]).total
        per = charges / qty if qty else 0
        tick = position.get("tick") or 0.05
        return _tick_round(avg + per, tick, "up") if position["side"] == "long" else _tick_round(avg - per, tick, "down")

    def _auto_cost(self, position: dict) -> None:
        """Move the stoploss to cost once the premium has gone the set points your way (once per trade)."""
        points = position.get("to_cost")
        if not points or position.get("to_cost_done"):
            return
        ltp = self.price(position["key"])
        if not ltp:
            return
        long = position["side"] == "long"
        if (long and ltp < position["avg"] + points) or (not long and ltp > position["avg"] - points):
            return
        level = self.breakeven(position)
        position["to_cost_done"] = True
        current = position.get("stop_level") if (position.get("stop") or {}).get("unit") == "premium" else None
        if current is not None and ((long and current >= level) or (not long and current <= level)):
            self._log(position, f"Profit reached +{points:g}: the stoploss {current:,.2f} is already at or past cost.")
            self._save()
            return
        if (long and level >= ltp) or (not long and level <= ltp):
            self._log(position, "Profit reached the to-cost level but the price is back at cost: stoploss left as it was.")
            self._save()
            return
        position["stop"] = {"unit": "premium", "value": round(abs(level - position["avg"]), 2)}
        position["stop_level"] = level
        self._log(position, f"Profit reached +{points:g}: stoploss moved to cost {level:,.2f} (buy price plus charges).")
        self._save()
        self.desk.notifier.notify(f"Pro Scalper: {position['tradingsymbol']} stoploss moved to cost",
                                  f"Now {level:,.2f} (bought at {position['avg']:,.2f}, price {ltp:,.2f}).", "good",
                                  key=f"tocost:{position['id']}")

    def set_target_price(self, position_id: str, level: float | None) -> dict:
        """Put a trade's target on the contract's own price (premium); None removes it."""
        with self._lock:
            position = self._position(position_id)
            if position["state"] != "open":
                raise ScalperError("This trade is being closed.")
            if level is None:
                position["target"], position["target_level"] = None, None
                self._log(position, "Target removed.")
            else:
                level = float(level)
                ltp = self.price(position["key"])
                long = position["side"] == "long"
                if not ltp or (long and level <= ltp) or (not long and level >= ltp):
                    raise ScalperError(f"A target at {level:,.2f} would be hit at once (last price {ltp or 0:,.2f}).")
                position["target"] = {"unit": "premium", "value": round(abs(level - position["avg"]), 2)}
                position["target_level"] = round(level, 2)
                self._log(position, f"Target moved to {level:,.2f} on the premium.")
            self._save()
            return {"ok": True, "position": self._position_view(position)}

    def set_to_cost(self, position_id: str, points) -> dict:
        with self._lock:
            position = self._position(position_id)
            position["to_cost"], position["to_cost_done"] = self._to_cost_spec(points), False
            self._log(position, f"Stoploss to cost at +{position['to_cost']:g}." if position["to_cost"]
                      else "Automatic stoploss to cost off.")
            self._save()
            return {"ok": True, "position": self._position_view(position)}

    def _check_levels_sane(self, position: dict) -> None:
        stop, target = position.get("stop"), position.get("target")
        if not stop or not target or stop["unit"] != "points" or target["unit"] != "points":
            return
        if position["bias"] == "up" and position["stop_level"] >= position["target_level"]:
            raise ScalperError("The stoploss must be below the target for this trade.")
        if position["bias"] == "down" and position["stop_level"] <= position["target_level"]:
            raise ScalperError("The stoploss must be above the target for this trade.")

    # -- entry triggers on the underlying --------------------------------------------------------------------------
    def add_trigger(self, raw: dict) -> dict:
        mode = raw.get("mode")
        if mode not in ("paper", "live"):
            raise ScalperError("mode must be paper or live")
        direction = str(raw.get("direction") or "")
        if direction not in ("above", "below"):
            raise ScalperError("A trigger fires when the price crosses above or below a level.")
        try:
            level = float(raw.get("level"))
        except (TypeError, ValueError):
            raise ScalperError("Enter the level the price must cross.") from None
        kind = str(raw.get("kind") or "").lower()
        if kind not in KINDS:
            raise ScalperError("kind must be ce, pe, fut or stock")
        action = str(raw.get("action") or "buy")
        if action not in ("buy", "sell"):
            raise ScalperError("action must be buy or sell")
        spot_key = str(raw.get("spot_key") or "").strip().upper()
        strike_mode = str(raw.get("strike_mode") or "fixed")
        if strike_mode not in ("fixed", "atm"):
            raise ScalperError("strike_mode must be fixed or atm")
        leg = self._leg(raw) if strike_mode == "fixed" or kind in ("fut", "stock") else None
        if leg:
            spot_key = spot_key or leg["spot_key"]
        underlying = str(raw.get("underlying") or (leg or {}).get("underlying") or "").strip().upper()
        if strike_mode == "atm" and kind in ("ce", "pe"):
            if not underlying or not raw.get("expiry"):
                raise ScalperError("An ATM trigger needs the underlying and the expiry.")
            spot_key = spot_key or SPOT.get(underlying) or f"NSE:{underlying}"
        lots = int(raw.get("lots") or 0)
        if lots <= 0:
            raise ScalperError("Lots must be a whole number above zero.")
        # "premium": watch the option's own price (buy when the premium reaches 180) instead of the underlying.
        watch_key = spot_key
        if raw.get("watch") == "premium":
            if kind not in ("ce", "pe") or not leg:
                raise ScalperError("A premium trigger needs the exact CE or PE contract.")
            watch_key = leg["key"]
        now = self.price(watch_key)
        if not now:
            raise ScalperError(f"No live price for {watch_key}, so the trigger cannot be checked.")
        if (direction == "above" and now >= level) or (direction == "below" and now <= level):
            raise ScalperError(f"{watch_key.split(':')[1]} is at {now:,.2f}, already {direction} {level:,.2f}. "
                               f"Trade now, or pick a level it has not reached.")
        for name, label in (("stop", "Stoploss"), ("target", "Target")):
            if (self._level_spec(raw.get(name), label) or {}).get("unit") == "price":
                raise ScalperError(f"{label} as a premium price can't be used on a trigger: the contract and its "
                                   "price are only known when it fires. Use premium points (or index points).")
        cap = raw.get("max_premium")
        trigger = {"id": uuid.uuid4().hex[:10], "mode": mode, "direction": direction, "level": round(level, 2),
                   "kind": kind, "action": action, "spot_key": spot_key, "underlying": underlying,
                   "strike_mode": strike_mode, "offset": int(raw.get("offset") or 0), "expiry": raw.get("expiry"),
                   "key": (leg or {}).get("key"), "lots": lots,
                   "stop": self._level_spec(raw.get("stop"), "Stoploss"),
                   "target": self._level_spec(raw.get("target"), "Target"),
                   "max_premium": float(cap) if cap not in (None, "", 0) else None,
                   "watch_key": watch_key, "to_cost": self._to_cost_spec(raw.get("to_cost")),
                   "confirm": raw.get("confirm") if raw.get("confirm") in ("touch", "close1m")
                   else self.state["prefs"]["trigger_confirm"],
                   "state": "waiting", "created": self._stamp(), "note": ""}
        with self._lock:
            self._roll_day()
            blocks = [b for b in self._entry_blocks(mode, kind, lots) if "open lots" not in b]
            if blocks:
                raise OrderRejected(blocks)
            self.state["triggers"].append(trigger)
            self._relisten()
            self._save()
        self._wake.set()
        return {"ok": True, "trigger": trigger}

    def cancel_trigger(self, trigger_id: str) -> dict:
        with self._lock:
            trigger = next((t for t in self.state["triggers"] if t["id"] == trigger_id), None)
            if trigger is None or trigger["state"] != "waiting":
                raise ScalperError("That trigger is not waiting any more.")
            trigger["state"], trigger["note"] = "cancelled", "cancelled"
            self._relisten()
            self._save()
        return {"ok": True}

    def move_trigger(self, trigger_id: str, level) -> dict:
        """A trigger's line dragged on the chart: the new level, checked as a new trigger is."""
        try:
            level = float(level)
        except (TypeError, ValueError):
            raise ScalperError("Enter the level the price must cross.") from None
        with self._lock:
            trigger = next((t for t in self.state["triggers"] if t["id"] == trigger_id), None)
            if trigger is None or trigger["state"] != "waiting":
                raise ScalperError("That trigger is not waiting any more.")
            watch = trigger.get("watch_key") or trigger["spot_key"]
            now = self.price(watch)
            if now and ((trigger["direction"] == "above" and now >= level) or
                        (trigger["direction"] == "below" and now <= level)):
                raise ScalperError(f"{watch.split(':')[1]} is at {now:,.2f}, already "
                                   f"{trigger['direction']} {level:,.2f}.")
            trigger["level"] = round(level, 2)
            self._save()
        return {"ok": True, "trigger": trigger}

    def _fire(self, trigger: dict, price: float) -> None:
        trigger["state"], trigger["fired_at"] = "fired", self._stamp()
        raw = {"mode": trigger["mode"], "kind": trigger["kind"], "action": trigger["action"], "lots": trigger["lots"],
               "stop": trigger["stop"], "target": trigger["target"], "spot_key": trigger["spot_key"],
               "max_premium": trigger["max_premium"], "key": trigger.get("key"), "to_cost": trigger.get("to_cost")}
        try:
            if trigger["strike_mode"] == "atm" and trigger["kind"] in ("ce", "pe"):
                contract = self.strike_for(trigger["underlying"], trigger["kind"], trigger["expiry"],
                                           trigger["offset"], spot=price)
                raw["key"] = f"{contract['exchange']}:{contract['tradingsymbol']}"
            what = "premium " if trigger.get("watch_key") not in (None, trigger["spot_key"]) else ""
            self.order(raw, source_note=f"trigger {what}{trigger['direction']} {trigger['level']:,.2f}")
            trigger["note"] = f"Fired at {price:,.2f}: {raw['action']} {raw['key']}."
            self.desk.notifier.notify(f"Pro Scalper trigger fired: {trigger['action']} {trigger['kind'].upper()}",
                                      trigger["note"], "warn" if trigger["mode"] == "live" else "info")
        except (OrderRejected, KiteError, ScalperError) as exc:
            trigger["state"], trigger["note"] = "skipped", f"Reached {price:,.2f} but not placed: {exc}"
            self.desk.notifier.notify("Pro Scalper trigger NOT placed", trigger["note"], "bad")

    # -- the watcher ---------------------------------------------------------------------------------------------
    def _on_tick(self, key: str, tick: dict) -> None:
        self._wake.set()

    def _on_order(self, update: dict) -> None:
        order_id = str(update.get("order_id") or "")
        if order_id:
            with self._lock:
                self._order_updates[order_id] = update
                while len(self._order_updates) > 500:          # updates for orders placed elsewhere are not read
                    self._order_updates.pop(next(iter(self._order_updates)))
            self._wake.set()

    def _keys(self) -> set[str]:
        keys = set()
        for p in self.state["positions"]:
            keys.update({p["key"], p["spot_key"]})
        for t in self.state["triggers"]:
            if t["state"] == "waiting":
                keys.add(t.get("watch_key") or t["spot_key"])
                keys.add(t["spot_key"])
                if t.get("key"):
                    keys.add(t["key"])
        for w in self.state["working"]:
            spec = w.get("spec") or {}
            if spec.get("key"):
                keys.add(spec["key"])
        return keys

    def _relisten(self) -> None:
        if self.stream is None:
            return
        keys = self._keys()
        if self._listener is None:
            if keys:
                self._listener = self.stream.listen(keys)
        else:
            self._listener.set_keys(keys)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._relisten()
        self._thread = threading.Thread(target=self._loop, name="pro-scalper", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.wait(0.25)
            self._wake.clear()
            try:
                self.step()
            except Exception:  # noqa: BLE001 - the watcher must keep running
                logger.exception("Pro Scalper step failed")
                time.sleep(1)

    def step(self) -> None:
        """One pass: triggers, stoplosses and targets, working live orders, the loss limit and the square-off."""
        with self._lock:
            self._roll_day()
            self._check_triggers()
            self._reopen_orphans()
            self._check_positions()
            self._check_working()
            self._check_safety()
            self._check_risk()
            self._check_square_off()

    def _check_triggers(self) -> None:
        for trigger in self.state["triggers"]:
            if trigger["state"] != "waiting":
                continue
            watch = trigger.get("watch_key") or trigger["spot_key"]
            price = self.price(watch)
            if not price:
                continue
            level, above = trigger["level"], trigger["direction"] == "above"
            if trigger["confirm"] == "close1m":
                minute = int(self._clock() // 60)
                seen = self._minute.get(watch)
                self._minute[watch] = (minute, price)
                if not seen or seen[0] == minute:
                    continue
                close = seen[1]                     # the last price of the minute that just ended
                crossed = close >= level if above else close <= level
                fire_price = close
            else:
                crossed = price >= level if above else price <= level
                fire_price = price
            if crossed:
                self._fire(trigger, fire_price)
                self._save()

    def _reopen_orphans(self) -> None:
        """A trade marked "exiting" with no exit order working (left so by an older version when its exit order was
        refused) is open again, so its stoploss, target and square-off apply."""
        exiting = {w["id"] for w in self.state["working"] if w["purpose"] == "exit"}
        for position in self.state["positions"]:
            if position["state"] == "exiting" and position["id"] not in exiting:
                position["state"] = "open"
                self._log(position, "No exit order was working for this trade: it is open again and watched.")
                self._save()

    def _check_positions(self) -> None:
        for position in list(self.state["positions"]):
            if position["state"] != "open":
                continue
            with contextlib.suppress(Exception):
                self._auto_cost(position)
            reason = self._hit(position)
            if reason and self._clock() >= position.get("exit_retry_at", 0):
                self._try_exit(position, reason)
                self._save()

    def _hit(self, position: dict) -> str | None:
        ltp = self.price(position["key"])
        spot = self.price(position["spot_key"])
        long = position["side"] == "long"
        safety = position.get("safety") or {}
        if position["mode"] == "paper" and safety.get("kind") == "watch" and ltp and \
                ((long and ltp <= safety["trigger"]) or (not long and ltp >= safety["trigger"])):
            return f"safety stoploss {safety['trigger']:,.2f}"
        pnl = (ltp - position["avg"]) * position["quantity"] * (1 if long else -1) if ltp else None
        for name, word in (("stop", "stoploss"), ("target", "target")):
            spec, level = position.get(name), position.get(f"{name}_level")
            if not spec or level is None:
                continue
            unit = spec["unit"]
            if unit == "points" and spot:
                up = position["bias"] == "up"
                hit = (spot <= level if up else spot >= level) if name == "stop" else (spot >= level if up else spot <= level)
                if hit:
                    return f"{word} {level:,.2f} on {position['spot_key'].split(':')[1]}"
            elif unit == "premium" and ltp:
                hit = (ltp <= level if long else ltp >= level) if name == "stop" else (ltp >= level if long else ltp <= level)
                if hit:
                    return f"{word} {level:,.2f} on the premium"
            elif unit == "rupees" and pnl is not None and \
                    ((name == "stop" and pnl <= level) or (name == "target" and pnl >= level)):
                return f"{word} {_rs(level)}"
        return None

    # -- live orders ----------------------------------------------------------------------------------------------
    TERMINAL = ("COMPLETE", "CANCELLED", "REJECTED")

    def _refresh_orders(self, working: list[dict]) -> None:
        """Order status from Kite's pushed updates, else (at most once a second) from the order book."""
        stale = False
        for w in working:
            for chunk in w["chunks"]:
                update = self._order_updates.pop(chunk["order_id"], None)
                if update:
                    self._apply(chunk, update)
                elif chunk["status"] not in self.TERMINAL:
                    stale = True
        if stale and self._mono() - self._last_poll > 1.0:
            self._last_poll = self._mono()
            try:
                book = {str(o.get("order_id")): o for o in self.desk.kite.orders()}
            except (KiteError, Exception):  # noqa: BLE001
                return
            for w in working:
                for chunk in w["chunks"]:
                    if chunk["order_id"] in book and chunk["status"] not in self.TERMINAL:
                        self._apply(chunk, book[chunk["order_id"]])

    @staticmethod
    def _apply(chunk: dict, update: dict) -> None:
        status = str(update.get("status") or chunk["status"]).upper()
        chunk["status"] = status
        with contextlib.suppress(TypeError, ValueError):
            chunk["filled"] = int(update.get("filled_quantity") or chunk["filled"] or 0)
            chunk["avg"] = float(update.get("average_price") or chunk["avg"] or 0)
        if update.get("status_message"):
            chunk["message"] = str(update["status_message"])[:200]

    def _check_working(self) -> None:
        live = [w for w in self.state["working"] if w["mode"] == "live"]
        if not live:
            return
        self._refresh_orders(live)
        prefs = self.state["prefs"]
        for w in live:
            open_chunks = [c for c in w["chunks"] if c["status"] not in self.TERMINAL]
            if not open_chunks:
                self._settle(w)
                continue
            waited = (self._mono() - w["placed"]) * 1000
            if w["purpose"] == "entry":
                if w.get("cancel"):
                    continue
                if waited < prefs["reprice_ms"]:
                    continue
                if w["attempts"] >= prefs["reprice_times"]:
                    for chunk in open_chunks:
                        with contextlib.suppress(KiteError, Exception):
                            self.desk.kite.cancel_order(chunk["order_id"])
                    w["cancel"] = True
                    continue
                spec = w["spec"]
                try:
                    price, _ = self._entry_price(spec, w["side"], "live")
                except ScalperError:
                    continue
                cap = spec.get("max_premium")
                if cap and w["side"] == "BUY" and price > cap:
                    w["attempts"] = prefs["reprice_times"]
                    continue
                self._modify(w, open_chunks, price)
            else:
                if waited < min(prefs["reprice_ms"], 1000):
                    continue
                position = next((p for p in self.state["positions"] if p["id"] == w["id"]), None)
                if position is None:
                    continue
                try:
                    price = self._exit_price(position, attempt=w["attempts"] + 1)
                except ScalperError:
                    continue
                self._modify(w, open_chunks, price)
                if w["attempts"] == EXIT_ATTEMPTS:
                    self.desk.notifier.notify(f"Pro Scalper: exit of {position['tradingsymbol']} NOT filled",
                                              f"Tried {EXIT_ATTEMPTS} prices. Check the order at Kite now.", "bad")

    def _check_safety(self) -> None:
        """A live position's safety stoploss can fill at the exchange on its own (the desk was slow, or the price
        jumped). Then the position is closed here too, at that order's price."""
        watched = [p for p in self.state["positions"] if p["mode"] == "live" and p["state"] == "open"
                   and (p.get("safety") or {}).get("kind") == "order" and p["safety"].get("orders")]
        if not watched:
            return
        need_book = False
        for position in watched:
            for item in position["safety"]["orders"]:
                update = self._order_updates.pop(item["order_id"], None)
                if update:
                    self._apply_safety(item, update)
                elif item.get("status") not in self.TERMINAL:
                    need_book = True
        if need_book and self._mono() - self._last_safety_poll > SAFETY_POLL_SECONDS:
            self._last_safety_poll = self._mono()
            with contextlib.suppress(KiteError, Exception):
                book = {str(o.get("order_id")): o for o in self.desk.kite.orders()}
                for position in watched:
                    for item in position["safety"]["orders"]:
                        if item["order_id"] in book:
                            self._apply_safety(item, book[item["order_id"]])
        for position in watched:
            items = position["safety"]["orders"]
            filled = sum(i.get("filled") or 0 for i in items)
            if any(i.get("status") == "COMPLETE" for i in items) and \
                    all(i.get("status") in self.TERMINAL for i in items):
                value = sum((i.get("filled") or 0) * (i.get("avg") or 0) for i in items)
                average = value / filled if filled else position["safety"]["trigger"]
                position["exit_reason"] = f"safety stoploss {position['safety']['trigger']:,.2f} at the exchange"
                if filled >= position["quantity"]:
                    self._closed(position, average)
                    self.desk.notifier.notify(f"Pro Scalper: {position['tradingsymbol']} safety stoploss filled",
                                              f"Closed at {average:,.2f}.", "warn")
                    self._save()
                    continue
            gone = [i for i in items if i.get("status") in ("CANCELLED", "REJECTED") and not i.get("filled")]
            if gone:
                position["safety"]["orders"] = [i for i in items if i not in gone]
                self._log(position, "The exchange safety stoploss was cancelled or refused at Kite. "
                                    "The desk still watches your stoploss.")
                self.desk.notifier.notify(f"Pro Scalper: {position['tradingsymbol']} lost its exchange stoploss",
                                          "It was cancelled or refused at Kite. The desk still watches your stoploss "
                                          "while it runs.", "bad")
                self._save()

    @staticmethod
    def _apply_safety(item: dict, update: dict) -> None:
        item["status"] = str(update.get("status") or item.get("status") or "").upper()
        with contextlib.suppress(TypeError, ValueError):
            item["filled"] = int(update.get("filled_quantity") or 0)
            item["avg"] = float(update.get("average_price") or 0)

    def _modify(self, w: dict, chunks: list[dict], price: float) -> None:
        for chunk in chunks:
            remaining = chunk["qty"] - (chunk.get("filled") or 0)
            if remaining <= 0:
                continue
            with contextlib.suppress(KiteError, Exception):
                self.desk.kite.modify_order(chunk["order_id"], order_type="LIMIT", quantity=chunk["qty"], price=price)
        w["attempts"] += 1
        w["price"], w["placed"] = price, self._mono()

    def _settle(self, w: dict) -> None:
        """Every part of a working order is done: open the position, or close it."""
        self.state["working"] = [x for x in self.state["working"] if x is not w]
        filled = sum(c.get("filled") or 0 for c in w["chunks"])
        value = sum((c.get("filled") or 0) * (c.get("avg") or 0) for c in w["chunks"])
        average = value / filled if filled else 0.0
        if w["purpose"] == "entry":
            spec = w["spec"]
            if filled <= 0:
                reasons = "; ".join(c.get("message", c["status"]) for c in w["chunks"]) or "not filled"
                self.desk.notifier.notify(f"Pro Scalper: {spec['tradingsymbol']} not bought" if w["side"] == "BUY"
                                          else f"Pro Scalper: {spec['tradingsymbol']} not sold",
                                          f"{reasons}. Nothing is open.", "warn")
                self._save()
                return
            spec["quantity"] = filled
            self._opened(spec, filled, average)
            return
        position = next((p for p in self.state["positions"] if p["id"] == w["id"]), None)
        if position is None:
            return
        if filled >= position["quantity"]:
            self._closed(position, average)
            for item in list(self.state.get("pending_reverse", [])):
                if item["after"] == position["id"]:
                    self.state["pending_reverse"].remove(item)
                    try:
                        self.order(item["raw"], source_note="reverse")
                    except (OrderRejected, KiteError, ScalperError) as exc:
                        self._flip_refused(position, item["raw"], exc)
        else:
            # Part of the exit did not fill (cancelled or refused): what is left stays open, without a working exit.
            if filled:
                position["quantity"] -= filled
                position["lots"] = position["quantity"] // position["lot_size"] if position["kind"] != "stock" else position["quantity"]
            position["state"] = "open"
            position["safety"] = None
            self._log(position, "The exit did not fully fill. The rest is open; press Exit again.")
            # A flip waiting on this exit is dropped: the new side must never open on top of a trade still open.
            flips = [x for x in self.state.get("pending_reverse", []) if x["after"] == position["id"]]
            if flips:
                self.state["pending_reverse"] = [x for x in self.state["pending_reverse"] if x not in flips]
                self._log(position, "Exit and flip stopped: the new trade was not placed.")
            self.desk.notifier.notify(f"Pro Scalper: exit of {position['tradingsymbol']} not complete",
                                      f"{position['quantity']} still open. Press Exit again.", "bad")
        self._save()

    # -- daily limits and the square-off ---------------------------------------------------------------------------
    def day_pnl(self, mode: str) -> float:
        realised = self._stats(mode)["realised"]
        open_pnl = 0.0
        for p in self.state["positions"]:
            if p["mode"] != mode:
                continue
            ltp = self.price(p["key"])
            if ltp:
                open_pnl += self._open_pnl(p, ltp)
        return round(realised + open_pnl, 2)

    @staticmethod
    def _open_pnl(p: dict, ltp: float) -> float:
        """An open trade's P&L if closed at ``ltp``, after the charges of both sides (as a closed trade counts)."""
        gross = (ltp - p["avg"]) * p["quantity"] * (1 if p["side"] == "long" else -1)
        entry_side = "BUY" if p["side"] == "long" else "SELL"
        exit_side = "SELL" if entry_side == "BUY" else "BUY"
        charges = fees(entry_side, p["quantity"], p["avg"], "MIS", p["exchange"], p["tradingsymbol"]).total + \
            fees(exit_side, p["quantity"], ltp, "MIS", p["exchange"], p["tradingsymbol"]).total
        return gross - charges

    def _check_risk(self) -> None:
        limit = self.state["prefs"]["daily_loss_limit"]
        if not limit:
            return
        for mode in ("paper", "live"):
            if not self.state["locked"].get(mode):
                pnl = self.day_pnl(mode)
                if pnl > -limit:
                    continue
                self.state["locked"][mode] = (f"Your daily loss limit of {_rs(limit)} is reached ({_rs(pnl)} today). "
                                              f"No new trades until tomorrow.")
                self.desk.notifier.notify(f"Pro Scalper: daily loss limit reached ({mode})",
                                          self.state["locked"][mode], "bad")
                if self.state["prefs"]["exit_all_on_limit"]:
                    self._cancel_waiting(mode)
                self._save()
            if not self.state["prefs"]["exit_all_on_limit"]:
                continue
            # Every open trade is closed, and one whose exit is refused is tried again on later passes, not dropped.
            changed = False
            for position in list(self.state["positions"]):
                if position["mode"] == mode and position["state"] == "open" \
                        and self._clock() >= position.get("exit_retry_at", 0):
                    self._try_exit(position, "daily loss limit")
                    changed = True
            if changed:
                self._save()

    def _check_square_off(self) -> None:
        window = self.desk.window_status()
        if not window["square_off"]:
            return
        changed = False
        for trigger in self.state["triggers"]:
            if trigger["state"] == "waiting":
                trigger["state"], trigger["note"] = "expired", "square-off time"
                changed = True
        for position in list(self.state["positions"]):
            if position["state"] == "open" and self._clock() >= position.get("exit_retry_at", 0):
                self._try_exit(position, f"square-off time {window['square_off_at']}")
                changed = True
        if changed:
            self._save()

    # -- what the screen shows --------------------------------------------------------------------------------------
    def _log(self, item: dict, text: str) -> None:
        item.setdefault("log", []).append(f"{self._stamp()} {text}")
        del item["log"][:-12]

    def _position_view(self, p: dict) -> dict:
        ltp = self.price(p["key"])
        out = {k: p.get(k) for k in ("id", "mode", "kind", "key", "tradingsymbol", "strike", "expiry", "side", "lots",
                                     "quantity", "avg", "entry_spot", "spot_key", "stop", "target", "stop_level",
                                     "target_level", "state", "opened", "bias", "log", "exit_reason", "note",
                                     "to_cost", "to_cost_done")}
        out["ltp"] = ltp
        out["safety"] = (p.get("safety") or {}).get("trigger")
        if ltp:
            out["pnl"] = round(self._open_pnl(p, ltp), 2)
        return out

    def _working_view(self, w: dict) -> dict:
        spec = w.get("spec") or {}
        return {"id": w["id"], "purpose": w["purpose"], "side": w["side"], "price": w["price"],
                "attempts": w["attempts"], "key": spec.get("key"), "tradingsymbol": spec.get("tradingsymbol"),
                "lots": w["lots"], "filled": sum(c.get("filled") or 0 for c in w["chunks"]),
                "quantity": sum(c["qty"] for c in w["chunks"]), "started": w.get("started")}

    def view(self, mode: str) -> dict:
        with self._lock:
            self._roll_day()
            prefs = self.state["prefs"]
            stats = dict(self._stats(mode))
            pnl = self.day_pnl(mode)
            return {
                "mode": mode, "armed": self.armed(mode), "arm_phrase": ARM_PHRASE, "prefs": dict(prefs),
                "positions": [self._position_view(p) for p in self.state["positions"] if p["mode"] == mode],
                "working": [self._working_view(w) for w in self.state["working"] if w["mode"] == mode],
                "triggers": [t for t in self.state["triggers"] if t["mode"] == mode][-30:],
                "closed": [{k: p.get(k) for k in ("id", "tradingsymbol", "kind", "strike", "side", "lots", "avg", "exit_price",
                                                  "pnl", "charges", "opened", "closed", "exit_reason")}
                           for p in self.state["closed"] if p["mode"] == mode][-50:][::-1],
                "stats": {**stats, "day_pnl": pnl, "open_lots": self._open_lots(mode),
                          "loss_used": round(max(-pnl, 0), 2)},
                "locked": self.state["locked"].get(mode),
                "paused_for": max(0, int((self.state["pause_until"].get(mode) or 0) - self._clock())),
                "stream": self.stream.status() if self.stream is not None else {"state": "off",
                                                                                "reason": "No live stream here."},
                "window": self.desk.window_status(),
                "live_enabled": bool(self.desk.settings.get("live_enabled")),
                "orders_a_day": self.desk.settings.get("max_orders_per_day"),
            }


def _step(strikes: list[float]) -> float:
    gaps = sorted(b - a for a, b in zip(strikes, strikes[1:], strict=False) if b > a)
    return gaps[len(gaps) // 2] if gaps else 0.0


__all__ = ["Scalper", "ScalperError", "ARM_PHRASE", "DEFAULT_PREFS", "bias_of"]
