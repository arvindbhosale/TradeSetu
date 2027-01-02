"""F&O algos: an option strategy or an index futures signal, run by itself on Kite, paper or live.

An F&O algo trades one index (NIFTY, BANKNIFTY, SENSEX...). It is one of two kinds:

- **Option strategy.** Any of the structures in ``optstrat.STRUCTURES`` (straddles, strangles, condors, spreads,
  butterflies, calendars, ratios, futures hedges). It opens the legs on a schedule and closes them on a schedule,
  on a stop or target, or by hand:
  ``intraday`` opens at the entry time on the chosen weekdays and closes at the exit time the same day;
  ``positional`` opens at the entry time on the chosen weekdays and holds until a set number of days before the
  near expiry; ``signal`` (directional structures only) holds the structure while a strategy on the index's candles
  says so, the way the backtest's signal mode does. On day candles (``interval`` "1d") it holds overnight (NRML); on
  intraday candles (5 minutes, 15 minutes...) it is read once each candle finishes and is, by ``trade_type``, an
  intraday trade (MIS, the default) like the options backtest on them: sold at the exit time, nothing carried
  overnight; or positional (NRML): held overnight until the signal turns, a stoploss or target, or the roll at expiry.
  Either way, after a stoploss or target no new entry that day.
- ``positional`` and positional signal algos are left alone by the daily loss limit (it closes intraday algos of the
  account that hit it). "Exit days before expiry" counts trading days, as the backtest does.
- **Index futures.** A strategy on the index's day candles decides long, short, or long-and-short; the algo holds
  the near-month future accordingly. A strategy with its own stoploss and target price (``Strategy.levels``: EMA
  swing) is read on intraday candles and held overnight; its stoploss and target are watched on the index's live
  price, its trailing stoploss at each candle's close. Paper only for now.

Paper and live take one path. Every leg is a LIMIT order through ``Desk.auto_place``, with every check a manual
order gets (kill switch, trade window, order value, orders per day, lot size, freeze quantity, expiry). The only
difference is the fill: the paper book fills at once at the last price; Kite fills when it fills, and the algo
waits for it.

Rules that matter with real money:

- **Hedge first.** Entering, the bought legs go first; the sold legs are sent only once every bought leg has
  filled, so the margin benefit is there when the sells arrive. Exiting, the sold legs are bought back first and
  the hedges sold last, so a short is never left without its wing.
- **Risk.** A live algo needs a maximum loss in rupees: when the position's profit and loss (with charges) falls to
  it, every leg is closed and the algo takes no new entry that day. A target, a stop on each sold leg, and the
  desk's daily loss limit and kill switch apply as well. "Exit" closes everything now.
- **Naked shorts.** A structure with a sold option not covered by a bought one (short straddle, strangle, guts, ratio
  spread, jade lizard, synthetics) runs live only when Settings allows it.
- **Margin.** Before an entry the algo asks Zerodha's basket margin calculator for the legs (``desk.margin``: SPAN,
  exposure and premium, with the hedge benefit) and compares it with the funds Kite reports, or with the paper cash
  not already used by other paper F&O algos. A Kite server without that tool gets the desk's estimate instead
  (``desk.spanmargin``: SPAN's 16 cases plus exposure, and 2% more on a sold leg on its expiry day), and says so. Zerodha's own check at
  order time is the authority either way, and a rejected leg unwinds the entry.
- **Prices.** Option premiums come from Kite, in paper mode too: there is no other source of live option prices.
- **Book profit in steps** (``steps``, ``scaleout.Steps``). At each profit level that many lots are closed and the
  rest held. A lot of an option strategy is one lot of every leg (``ratio`` lots of a leg marked ×2), so a step buys
  back the sold legs first and then sells as many lots of their hedges: never a sold leg left uncovered, never a
  hedge sold alone. Levels: an option strategy's profit per lot (₹, or % of its premium), a future's move (% or
  points). A stoploss moved by a step (to cost, or to the previous step) closes what is left.
- **Add to winners** (``adds``, ``scalein.Adds``). At each profit level from the first entry, that many lots are
  added: of every leg (``position``: bought legs first, sold legs once every hedge has filled, as an entry), or of
  one bought option leg whose own premium has risen by the level (``leg``; a sold leg is never added alone).
  Before each add the margin of the added legs (Zerodha's basket figure when the Kite server has it) is checked
  against the funds; an add that is short is skipped. Adds are made only inside the entry time and the trade window,
  with the kill switch off, while every leg of the entry is open and before any profit step; an add that does not
  fill is given up without touching the legs already held. After the first add the whole position closes when its
  profit and loss falls to minus the maximum loss (``risk``), or to zero (``cost``, or a paper algo without a
  maximum loss): the rupee loss never grows with the position. Adds count toward every risk check of an order.
- **% stoploss and target** (``stop_pct``, ``target_pct``), as the backtests have them: an option strategy's profit and
  loss before charges against the premium received or paid at entry (the margin when nil); a future's move from its
  first entry price. After an add, the whole position closes at the larger of the maximum loss and the loss the %
  stoploss planned (``pct_risk``), as the backtest has it.
- **How the legs work together** (``play``, ``legplay.Play``), as the backtest has it: the ATM strike from the future, a
  leg's stoploss or target closing every leg or moving the other legs' stoploss to their entry price, the entry held until
  the combined premium has moved, and the whole position entered again the same day after its stoploss or target. Every
  entry has its own maximum loss, so a day with re-entries can lose several times it; the desk's daily loss limit
  still stops them. A leg with its own ``enter`` rule waits for a breakout of its range or a move of its price.
- **Expiry.** Every leg is closed at the exit time on its expiry day rather than left to settle (an in-the-money
  option left to expire pays STT on its full value).
- **Breakeven alerts** (``be_alert``, ``be_near``). Once every leg has filled, the breakevens at expiry are worked out from
  the real fill prices (``desk.breakeven``) and an alert goes out when the index comes near one and when it reaches it.
  They only tell; they never place or hold an order.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import threading
import uuid
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from . import (
    algoratios,
    breakeven,
    data,
    entryfilter,
    legplay,
    market,
    mcx,
    optstrat,
    quotecheck,
    risk,
    scalein,
    scaleout,
)
from .algo import AlgoError
from .broker import Desk, OrderRejected, fees
from .fno import INDICES
from .kite import KiteError
from .legadjust import LegAdjust
from .margin import MarginUnavailable, basket as zerodha_basket, why_not as margin_why_not
from .options import EXPIRY_CLOSE, SPOT, STRIKE_STEP, YAHOO_SPOT
from .settings import home
from .spanmargin import default_margin_pct
from .strategies import FUTURES_ONLY, check_levels

logger = logging.getLogger(__name__)


class ExpiryInsideExit(AlgoError):
    """The expiry an algo is set to trade is already inside its own exit rule today: no entry, not a fault."""


MAX_ALGOS = 20
UNFILLED_AFTER = timedelta(seconds=30)   # a live closing leg still open after this is cancelled and sent again at
#                                          the new bid/ask: an exit chases the price rather than wait minutes
ENTRY_UNFILLED_AFTER = timedelta(seconds=15)   # a live entry leg: cancelled at the next check, sent once more at the
                                               # new bid or ask, then the entry is given up and unwound
MAX_SLICES = 10                          # SEBI's algo rules: an order split at the freeze quantity, at most 10 slices
ENTRY_TRIES = 2                          # unfilled attempts on one entry leg before the entry is given up and unwound
SCHEDULES = ("intraday", "positional", "signal", "overnight")
OVERNIGHT_LAST_ENTRY = "15:25"            # an overnight algo opens up to here, then waits for the next day
DIRECTIONS = ("long", "short", "both")
WEEKLY = ("NIFTY", "SENSEX")             # the only index weeklies left after SEBI's November 2024 rules
_TIME = re.compile(r"([01]?\d|2[0-3]):[0-5]\d")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
MAX_AHEAD = 3                            # expiry_ahead: the nearest usable expiry (0) up to the fourth one (3)
BIASES = ("bull", "bear")
_ORDINAL = ("nearest", "second", "third", "fourth")
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
MCX_LAST = "23:25"                       # MCX closes at 23:30 in the US summer (23:55 in winter): the latest exit time


def _day(date: str) -> str:
    """2026-11-27 as 27 Nov 2026."""
    return datetime.strptime(date, "%Y-%m-%d").strftime("%d %b %Y").lstrip("0")


def expiry_text(algo: dict) -> str:
    """Which expiry an algo trades, in words: "weekly", "second monthly", "27 Nov 2026 only"."""
    if algo.get("expiry"):
        return f"{_day(algo['expiry'])} expiry only"
    ahead = int(algo.get("expiry_ahead") or 0)
    return f"{_ORDINAL[ahead]} {algo['expiry_kind']}" if ahead else algo["expiry_kind"]


def overnight(algo: dict) -> bool:
    """Whether the algo enters today and exits at its exit time on the next trading day (BTST / STBT)."""
    return algo.get("schedule") == "overnight"


def spot_name(underlying: str) -> str:
    """The Kite instrument of an underlying's own price: the index, or the stock in the cash market."""
    return SPOT.get(underlying) or f"NSE:{underlying}"


def intraday_candles(algo: dict) -> bool:
    """A signal algo read on intraday candles (5 minutes, 15 minutes...)."""
    return algo.get("schedule") == "signal" and (algo.get("interval") or "1d") != "1d"


def same_day(algo: dict) -> bool:
    """Whether an algo closes everything by its exit time and carries nothing overnight (MIS): an intraday schedule,
    or a signal algo on intraday candles (5 minutes, 15 minutes...) whose trade type is intraday, as the options
    backtest on those candles has it. A positional one on intraday candles holds overnight (NRML)."""
    return algo.get("schedule") == "intraday" or (intraday_candles(algo) and algo.get("trade_type") != "positional")


def arm_phrase(name: str) -> str:
    return f"ARM LIVE FNO {' '.join(name.upper().split())}"


def naked(structure: str, legs=None) -> bool:
    """Whether a structure (or your own ``legs``) sells more options of a type than it buys (a call sold against long
    futures is covered)."""
    return optstrat.uncovered(optstrat.legs_for(structure, 2, 4, legs))


def index_unpriced(g: dict, picked: dict) -> bool:
    """Whether no strike fits a leg's own price rule (at least, at most): ``_strikes_by_price`` then gives None."""
    return bool(g.get("price_rule")) and g["index"] in picked and picked[g["index"]] is None


def on_capital(algo: dict) -> bool:
    """Whether an option strategy's % stoploss and target are of the capital deployed (not of the premium)."""
    return algo.get("kind") == "structure" and algo.get("pct_of") == "capital"


def targets(algo: dict) -> tuple[float, float]:
    """The whole position's target as ``(target_pct, target_rs)``: as set, or worked out from the risk:reward."""
    return risk.reward_targets(algo.get("rr") or 0, algo.get("stop_pct") or 0, algo.get("max_loss") or 0,
                               algo.get("target_pct") or 0, algo.get("target") or 0)


def rr_word(algo: dict) -> str:
    return f" (1:{algo['rr']:g} risk:reward)" if algo.get("rr") else ""


def _copy(value):
    return json.loads(json.dumps(value))


class FnoAlgoEngine(LegAdjust):
    def __init__(self, desk: Desk, derivatives, path=None, fetch=None, now=market.now_ist, library=None):
        from .custom import CustomStrategies

        self.desk, self.derivatives, self.fetch, self._now = desk, derivatives, fetch, now
        self.library = library or CustomStrategies()
        self.path = path or home() / "fno_algos.json"
        self._lock = threading.RLock()
        self._algos: dict[str, dict] = {}
        self._price_error: str | None = None
        self._retry_at: dict[str, datetime] = {}
        self.gate = lambda: None                # Settings → Features: why nothing new may be opened now, or None
        self.pnl_log = None                     # algopnl.AlgoPnl, set by the server: each trade's P&L by the minute
        with contextlib.suppress(OSError, json.JSONDecodeError):
            stored = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(stored, list):
                for algo in stored:
                    if isinstance(algo, dict) and "id" in algo:
                        self._algos[algo["id"]] = {**_copy(_BLANK), **algo}

    # What the leg adjustment (``legadjust``) asks of the engine's own rules.
    _targets = staticmethod(lambda algo: targets(algo))
    _product = staticmethod(lambda algo: "MIS" if same_day(algo) else "NRML")
    _leaves_by_clock = staticmethod(lambda algo: same_day(algo) or overnight(algo))

    # -- storage --------------------------------------------------------------------------------------------------

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(list(self._algos.values()), indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def list(self) -> list[dict]:
        with self._lock:
            out = _copy(sorted(self._algos.values(), key=lambda a: a["created"]))
        for algo in out:
            rules = self.leg_rules(algo)
            algo["leg_exits_text"] = rules.text() if algo["kind"] == "structure" and (rules.active or rules.trail_every) else ""
            algo["expiry_text"] = expiry_text(algo) if algo["kind"] == "structure" else "near month"
            conditions = entryfilter.from_saved(algo.get("entry_filter"))
            algo["entry_filter_text"] = (conditions.text(optstrat.SERIES.get(conditions.premium_series, "").lower())
                                         if conditions.active else "")
            if algo["schedule"] == "positional":
                algo["exit_text"] = self.exit_words(algo)
            algo["play_text"] = self.play_of(algo).text() if algo.get("play") else ""
            if algo["book"]:
                algo["book"]["exit_plan"] = self.exit_plan(algo, algo["book"])
        return out

    @staticmethod
    def play_of(algo: dict) -> legplay.Play:
        """How the algo's legs work together; an algo saved before these settings has none."""
        return legplay.from_payload(algo.get("play"), algo["schedule"])

    def get(self, algo_id: str) -> dict:
        with self._lock:
            if algo_id not in self._algos:
                raise AlgoError("no such F&O algo")
            return self._algos[algo_id]

    def _log(self, algo: dict, message: str) -> None:
        if algo["log"] and algo["log"][-1]["message"] == message:
            return
        algo["log"].append({"time_ist": self._now().strftime("%Y-%m-%d %H:%M"), "message": message})
        del algo["log"][:-120]
        logger.info("fno algo %s: %s", algo["name"], message)

    # -- create, change, remove -----------------------------------------------------------------------------------

    def validate(self, raw: dict) -> dict:
        """The algo ``raw`` describes, checked; raises AlgoError. Nothing is stored."""
        def number(key, default, low, high, label, integer=False):
            value = raw.get(key, default)
            if value in (None, ""):
                value = default
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
                raise AlgoError(f"{label} must be between {low:g} and {high:g}.")
            if integer and int(value) != value:
                raise AlgoError(f"{label} must be a whole number.")
            return int(value) if integer else float(value)

        name = " ".join(str(raw.get("name", "")).split())
        if not 1 <= len(name) <= 40 or not all(c.isalnum() or c in " -_&." for c in name):
            raise AlgoError("Give the algo a name of up to 40 letters, digits or spaces.")
        kind = str(raw.get("kind", "structure"))
        if kind not in ("structure", "futures"):
            raise AlgoError("Kind must be structure (an option strategy) or futures.")
        underlying = " ".join(str(raw.get("underlying", "NIFTY")).split()).upper()
        metal = underlying in mcx.METALS
        stock = underlying not in INDICES and not metal
        if stock and not re.fullmatch(r"[A-Z0-9&\-]{1,20}", underlying):
            raise AlgoError("Choose an index, an MCX metal or an F&O stock.")
        if stock and underlying not in self._stock_names():
            raise AlgoError(f"Index must be one of {', '.join(INDICES)}, an MCX metal ({', '.join(mcx.METALS)}) or an "
                            f"F&O stock. {underlying} is not in the F&O stock list: open F&O and refresh the contract "
                            f"list from Kite (stocks need it), or check the name.")
        expiry_kind = str(raw.get("expiry_kind", "monthly" if metal or stock else "weekly"))
        if expiry_kind not in ("weekly", "monthly"):
            raise AlgoError("Expiry must be weekly or monthly.")
        if metal or stock:
            expiry_kind = "monthly"                     # MCX metals and stocks have one expiry a month
        elif expiry_kind == "weekly" and underlying not in WEEKLY:
            raise AlgoError(f"{underlying} has had only monthly options since November 2024. Choose monthly expiry.")
        mode = str(raw.get("mode", "paper"))
        if mode not in ("paper", "live"):
            raise AlgoError("Mode must be paper or live.")
        out = {"name": name, "kind": kind, "underlying": underlying,
               "exchange": mcx.EXCHANGE if metal else INDICES.get(underlying, "NFO"),
               "expiry_kind": expiry_kind, "mode": mode,
               "lots": number("lots", 1, 1, 50, "Lots", True),
               "max_loss": number("max_loss", 0, 0, 1e8, "Maximum loss (₹)"),
               "target": number("target", 0, 0, 1e8, "Target (₹)"),
               "limit_buffer_pct": number("limit_buffer_pct", 2.0, 0.1, 10, "Limit buffer %"),
               "max_spread_pct": number("max_spread_pct", 5.0, 0.5, 50, "Largest gap between buyers and sellers %"),
               "spread_cost_pct": number("spread_cost_pct", 25.0, 0, 100, "Largest starting loss, % of maximum loss"),
               "margin_pct": number("margin_pct", 20.0 if stock else default_margin_pct(underlying), 5, 50, "Margin %")}
        if mode == "live" and not out["max_loss"]:
            raise AlgoError("A live F&O algo needs a maximum loss in rupees: it is what closes the position on a bad day.")
        times = [str(raw.get("entry_time", "09:20")).strip(), str(raw.get("exit_time", "15:15")).strip()]
        first, last = ("09:00", MCX_LAST) if metal else ("09:15", "15:29")
        for t in times:
            if not _TIME.fullmatch(t):
                raise AlgoError(f"Entry and exit times must be between {first} and {last}, like 09:20.")
        times = [t.zfill(5) for t in times]
        night = str(raw.get("schedule") or "") == "overnight"
        # Positional option strategies leave on a later day: the exit time is that day's, so it may be earlier in the
        # day than the entry time (enter Tuesday 15:16, exit Friday 15:15).
        multi_day = str(raw.get("schedule") or "") == "positional" and kind == "structure"
        if night and metal:
            raise AlgoError("Enter today, exit tomorrow is for index and stock F&O. MCX metals trade into the night.")
        if night:
            if not (first <= times[0] <= OVERNIGHT_LAST_ENTRY and first <= times[1] <= last):
                raise AlgoError(f"The entry time must be between {first} and {OVERNIGHT_LAST_ENTRY}, and the next "
                                f"day's exit time between {first} and {last}.")
        elif multi_day:
            if not (first <= times[0] <= last and first <= times[1] <= last):
                raise AlgoError(f"The entry time and the exit day's exit time must each be between {first} and {last}.")
        elif not first <= times[0] < times[1] <= last:
            raise AlgoError(f"The entry time must be after {first} and before the exit time, which is at most {last}"
                            + (" (MCX closes at 23:30 while the US is on summer time)." if metal else "."))
        out["entry_time"], out["exit_time"] = times
        if kind == "structure":
            structure = str(raw.get("structure", ""))
            own = raw.get("legs") or None
            ahead = number("expiry_ahead", 0, 0, MAX_AHEAD, "Expiries ahead", True)
            if own:
                # Every option leg on the far expiry is one expiry: the legs become near ones, one expiry further out.
                own, ahead = optstrat.expiry_shift(own, ahead)
                if ahead > MAX_AHEAD:
                    raise AlgoError(f"Expiries ahead must be between 0 and {MAX_AHEAD:g}: with every leg on the far "
                                    f"expiry, choose one expiry fewer.")
            if structure == optstrat.CUSTOM and not own:
                raise AlgoError("Your own strategy needs its legs: add at least one under Legs (Buy or Sell, Call "
                                "or Put, strike).")
            if structure not in optstrat.STRUCTURES and structure != optstrat.CUSTOM:
                raise AlgoError("Unknown option strategy.")
            try:
                specs = optstrat.legs_for(structure, 2, 4, own)
                gaps = optstrat.check_leg_times(specs, str(raw.get("schedule", "intraday")), times[0], times[1],
                                                first, last)
                filled = optstrat.fill_leg_times(specs, times[0], times[1])
                gaps += legplay.check_enters(specs, str(raw.get("schedule", "intraday")), filled[1], filled[2])
                play = legplay.from_payload(raw.get("play"), str(raw.get("schedule", "intraday")))
            except ValueError as exc:
                raise AlgoError(str(exc).rstrip(".") + ".") from None
            weekly_ok = not (metal or stock) and underlying in WEEKLY
            for n, x in enumerate(specs, 1):
                if x["type"] != "FUT" and x["series"].startswith("w") and not weekly_ok:
                    raise AlgoError(f"Leg {n}: {underlying} has no weekly options, so "
                                    f"{optstrat.SERIES[x['series']].lower()} is not listed. Choose a monthly expiry.")
            try:
                conditions = entryfilter.from_payload(
                    raw.get("entry_filter"),
                    lambda x: optstrat.check_series(x, underlying if weekly_ok else "MONTHLY-ONLY",
                                                    "The premium check's expiry"))
            except ValueError as exc:
                raise AlgoError(str(exc).replace("MONTHLY-ONLY", underlying)) from None
            spec = optstrat.STRUCTURES.get(structure, {"name": optstrat.strategy_name(structure, own)})
            bias = spec.get("bias")
            if structure == optstrat.CUSTOM and raw.get("bias") not in (None, ""):
                bias = str(raw["bias"])                 # your own legs: you say which way they lean (bought calls: bull)
                if bias not in BIASES:
                    raise AlgoError("The direction of your own legs must be bull or bear.")
            schedule = str(raw.get("schedule", "intraday"))
            if schedule not in SCHEDULES:
                raise AlgoError(f"Schedule must be one of {', '.join(SCHEDULES)}.")
            if schedule == "signal" and stock:
                raise AlgoError("A stock's F&O algo runs on a schedule: intraday, positional, or enter today and "
                                "exit tomorrow. Signals are for index algos.")
            if schedule == "signal" and not bias:
                raise AlgoError("Signal mode is for directional structures (spreads, protective put, covered call). "
                                "Run straddles, strangles, condors and flies on a schedule (intraday or positional).")
            out.update(structure=structure, structure_name=optstrat.strategy_name(structure, own), schedule=schedule, direction=None,
                       bias=bias,
                       legs=None if own is None else [optstrat.leg_out(x) for x in specs],
                       legs_text=optstrat.legs_text(specs) if own else None,
                       k=number("k", 2, 0, 40, "Short distance (k)", True), w=number("w", spec.get("w", 4), 1, 60, "Wing width (w)", True),
                       leg_sl_pct=number("leg_sl_pct", 0, 0, 1000, "Stoploss on each sold leg %"), naked=naked(structure, own) or bool(gaps)
                       or (legplay.turns_over(play) and optstrat.uncovered(legplay.flipped(specs))),
                       play=play.as_dict() or None,
                       leg_gaps=gaps or None, entry_filter=conditions.as_dict() if conditions.active else None)
            try:
                exits = risk.from_payload(raw.get("leg_exits"), "Each leg", legacy={"stop_loss": out["leg_sl_pct"]})
            except ValueError as exc:
                raise AlgoError(f"{str(exc)[:1].upper()}{str(exc)[1:]}.") from None
            scope = str(raw.get("leg_scope") or "sold")
            if scope not in optstrat.LEG_SCOPES:
                raise AlgoError("The leg exit rules apply to sold legs, bought legs or all legs.")
            hedge_exit = str(raw.get("hedge_exit") or "all")
            if hedge_exit not in optstrat.HEDGE_EXITS:
                raise AlgoError("When a bought leg's own rule is hit, close every leg, close its side, or keep it "
                                "while it covers a sold leg.")
            out.update(leg_exits=exits.as_dict(), leg_scope=scope, leg_sl_pct=0.0, hedge_exit=hedge_exit)
            # With leg times the position runs from the first leg's entry to the last leg's exit; the strategy's own
            # times (base_times) are kept for the legs without their own.
            _, start, end = optstrat.fill_leg_times(specs, times[0], times[1])
            out["base_times"] = times if any(x.get("at") or x.get("until") for x in specs) else None
            out["entry_time"], out["exit_time"] = start, end
            if own is None and out["k"] < spec.get("min_k", 0):
                raise AlgoError(f"{spec['name']} needs its legs at least {spec['min_k']} strike from the money (k).")
        else:
            direction = str(raw.get("direction", "long"))
            if direction not in DIRECTIONS:
                raise AlgoError("Direction must be long, short or both.")
            if raw.get("expiry") or raw.get("expiry_ahead"):
                raise AlgoError("A futures algo always holds the near-month future. Choosing an expiry is for option strategies.")
            # A futures algo follows signals unless it enters today and exits tomorrow (another schedule sent with
            # it, left over from the option form, means signals, as before that schedule existed).
            schedule = "overnight" if raw.get("schedule") == "overnight" else "signal"
            if stock and schedule != "overnight":
                raise AlgoError("A stock futures algo enters today and exits tomorrow: choose that schedule.")
            if schedule == "overnight" and direction == "both":
                raise AlgoError("Enter today, exit tomorrow needs one side: Buy (long) or Sell (short).")
            ahead = 0
            out.update(structure=None, structure_name=f"{underlying} futures, {direction}", schedule=schedule,
                       direction=direction, bias=None, k=0, w=0, leg_sl_pct=0.0, naked=False, legs=None, leg_gaps=None,
                       base_times=None, play=None,
                       leg_exits=risk.NONE.as_dict(), leg_scope="sold", hedge_exit="all", entry_filter=None)
        weekdays = raw.get("weekdays", [0, 1, 2, 3, 4])
        if (not isinstance(weekdays, list) or not weekdays
                or not all(isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 4 for d in weekdays)):
            raise AlgoError("Weekdays must be a list of 0 (Monday) to 4 (Friday).")
        try:
            steps = scaleout.from_payload(raw.get("steps"), "structure" if kind == "structure" else "futures",
                                          out["lots"])
        except ValueError as exc:
            raise AlgoError(f"{str(exc).rstrip('.')}.") from None
        out["steps"] = steps.as_dict() if steps.active else None
        try:
            adds = scalein.from_payload(raw.get("adds"), "structure" if kind == "structure" else "futures", out["lots"],
                                        optstrat.legs_for(out["structure"], out["k"], out["w"], own)
                                        if kind == "structure" else None)
        except ValueError as exc:
            raise AlgoError(f"{str(exc).rstrip('.')}.") from None
        out["adds"] = adds.as_dict() if adds.active else None
        # The whole position's stoploss and target in %, as the backtests have them: an option strategy's in % of
        # the premium received or paid at entry (the margin when that is nil), a future's in % of its price.
        try:
            lock = risk.lock_from_payload(raw.get("lock"))
        except ValueError as exc:
            raise AlgoError(f"{str(exc).rstrip('.')}.") from None
        if lock.per == "slot" and not any(risk.slot_of(g) for g in (out.get("legs") or [])
                                          for g in [{"at": g.get("entry_time"), "until": g.get("exit_time")}]):
            raise AlgoError("Lock profit for each time slot needs legs with their own entry or exit time (Leg settings).")
        out["lock"] = lock.as_dict() if lock.active else None
        if kind == "structure":
            # ...or of the capital the entry deploys: the margin blocked, fixed once every leg has filled.
            out["pct_of"] = raw.get("pct_of") or "premium"
            if out["pct_of"] not in optstrat.PCT_OF:
                raise AlgoError("Stoploss and target % must be of the premium or of the capital.")
            if out["pct_of"] == "capital":
                out["stop_pct"] = number("stop_pct", 0, 0, 100, "Stoploss, % of capital")
                out["target_pct"] = number("target_pct", 0, 0, 1000, "Target, % of capital")
            else:
                out["stop_pct"] = number("stop_pct", 0, 0, 1000, "Stoploss, % of premium")
                out["target_pct"] = number("target_pct", 0, 0, 100, "Target, % of premium")
        else:
            out["pct_of"] = "premium"
            out["stop_pct"] = number("stop_pct", 0, 0, 50, "Stoploss, % of price")
            out["target_pct"] = number("target_pct", 0, 0, 100, "Target, % of price")
        out["rr"] = number("rr", 0, 0, risk.MAX_RR, "Risk:reward")
        try:
            targets(out)
            scalein.needs_stop(adds, bool(out["max_loss"] or out["stop_pct"]))
            if out["play"]:
                legplay.check_again(legplay.from_payload(out["play"]), bool(out["max_loss"] or out["stop_pct"]), any(targets(out)))
        except ValueError as exc:
            raise AlgoError(f"{str(exc).rstrip('.')}.") from None
        if adds.down and out["naked"]:
            raise AlgoError("Average down is for hedged strategies only: this one has a sold leg with no bought leg "
                            "covering it, and selling more of it as the loss grows could lose without limit.")
        out["weekdays"] = sorted(set(weekdays))
        try:
            out["dte"] = list(optstrat.check_dte(raw.get("dte"))) if kind == "structure" else []
        except ValueError as exc:
            raise AlgoError(str(exc)) from None
        if out["dte"] and out["schedule"] == "signal":
            raise AlgoError("Days to expiry is for scheduled entries (intraday, overnight, positional), not signals.")
        out["be_alert"] = kind != "structure" or raw.get("be_alert", True) is not False   # option strategies only
        out["be_near"] = number("be_near", 0, 0, 5000, "Points before a breakeven for the first alert") \
            if kind == "structure" else 0.0
        out["min_days"] = number("min_days", 0, 0, 30, "Minimum days to expiry")
        out["exit_days_before"] = number("exit_days_before", 0, 0, 10, "Exit days before expiry", True)
        weekday = raw.get("exit_weekday")
        if weekday in (None, "", "expiry"):
            out["exit_weekday"] = None
        else:
            if out["schedule"] != "positional" or kind != "structure":
                raise AlgoError("Exit on a weekday is for positional option strategies.")
            out["exit_weekday"] = number("exit_weekday", 4, 0, 4, "Exit day (0 Monday to 4 Friday)", True)
        try:
            out["exit_expiry"] = optstrat.check_exit_expiry(raw.get("exit_expiry"), underlying)
        except ValueError as exc:
            raise AlgoError(str(exc)) from None
        if out["exit_expiry"]:
            if out["schedule"] != "positional" or kind != "structure":
                raise AlgoError("Exit on an expiry is for positional option strategies.")
            if out["exit_weekday"] is not None:
                raise AlgoError("Choose one exit day: a weekday or an expiry.")
        out["expiry_ahead"] = ahead if kind == "structure" else 0
        expiry = str(raw.get("expiry") or "").strip()
        if expiry:
            try:
                ok = bool(_DATE.fullmatch(expiry)) and datetime.strptime(expiry, "%Y-%m-%d") is not None
            except ValueError:
                ok = False
            if not ok:
                raise AlgoError("The expiry must be a date like 2026-11-27.")
            if expiry < self._now().strftime("%Y-%m-%d"):
                raise AlgoError(f"The {_day(expiry)} expiry has passed. Choose a later one.")
            listed = {c["expiry"] for c in self._options(out)}
            if listed and expiry not in listed:
                raise AlgoError(f"{underlying} has no option expiry on {_day(expiry)}. Choose one from the list.")
            out["expiry_ahead"] = 0                      # one exact expiry: nothing to count ahead
        out["expiry"] = expiry or None
        if out["schedule"] == "signal":
            try:
                strategy = self.library.strategy(str(raw.get("strategy", "")))
            except ValueError:
                raise AlgoError("Unknown strategy.") from None
            if strategy.key == "buy_hold":
                raise AlgoError("Buy and hold never changes position; there is nothing to automate.")
            if strategy.overnight:
                raise AlgoError("For buy today, sell tomorrow choose the schedule Enter today, exit tomorrow, with "
                                "its entry and exit times.")
            interval = str(raw.get("interval") or "1d")
            if interval not in data.INTERVALS:
                raise AlgoError(f"Candle size must be one of {', '.join(data.INTERVALS)}.")
            own = strategy.levels is not None                # its own stoploss and target, on the index's price
            if own:
                if kind != "futures":
                    raise AlgoError(f"{strategy.name} {FUTURES_ONLY}")
                try:
                    check_levels(strategy, interval, str(raw.get("trade_type") or "positional").lower() == "positional",
                                 not (metal or stock), bool(out.get("stop_pct") or out.get("target_pct") or out["target"]
                                                            or out.get("rr") or out.get("steps") or out.get("adds")))
                except ValueError as exc:
                    raise AlgoError(f"{exc}.") from None
                if mode == "live":
                    raise AlgoError(f"{strategy.name} runs in paper mode only for now. Choose Paper.")
                out["entry_time"] = "09:15"                  # a signal can come on any candle of the day
            if interval != "1d" and not own and (metal or kind == "futures"):
                raise AlgoError("Futures and MCX metal algos read day candles. Intraday candles are for index "
                                "option algos.")
            if strategy.intraday_only and interval == "1d":
                raise AlgoError(f"{strategy.name} needs intraday candles. Choose a candle size under 1 day.")
            trade_type = str(raw.get("trade_type") or ("positional" if interval == "1d" or own else "intraday")).lower()
            if trade_type not in ("intraday", "positional"):
                raise AlgoError("Trade type must be intraday or positional.")
            if trade_type == "intraday" and interval == "1d":
                raise AlgoError("An intraday trade needs minute or hourly candles. Day candles are positional.")
            out.update(strategy=strategy.key, strategy_name=strategy.name, interval=interval, trade_type=trade_type, own_levels=own,
                       params=strategy.resolve(raw.get("strategy_params")))
        else:
            out.update(strategy=None, strategy_name=None, params={}, interval="1d", own_levels=False,
                       trade_type="intraday" if out["schedule"] == "intraday" else "positional")
        return out

    def create(self, raw: dict) -> dict:
        config = self.validate(raw)
        with self._lock:
            if len(self._algos) >= MAX_ALGOS:
                raise AlgoError(f"The desk runs at most {MAX_ALGOS} F&O algos.")
            if any(a["name"].lower() == config["name"].lower() for a in self._algos.values()):
                raise AlgoError("An F&O algo with that name already exists.")
            if self._expiry_over(config):
                raise AlgoError(self._expiry_over_text(config))
            algo = {**_copy(_BLANK), **config, "id": uuid.uuid4().hex[:10],
                    "created": self._now().strftime("%Y-%m-%d %H:%M:%S"),
                    "backtest": algoratios.snapshot(raw.get("backtest"))}
            self._log(algo, f"Created: {self._describe(algo)}, {algo['lots']} lot(s), {algo['mode']}.")
            window = self.window_warning(algo)
            if window:
                self._log(algo, window)
            self._algos[algo["id"]] = algo
            self._save()
            return _copy(algo)

    # While legs are open, only these can change: they are read afresh on every check and touch no leg's state.
    OPEN_EDITABLE = ("be_alert", "be_near", "max_loss", "target", "stop_pct", "target_pct", "pct_of", "rr", "hedge_exit", "limit_buffer_pct",
                     "max_spread_pct", "spread_cost_pct", "leg_exits", "leg_scope", "lock", "entry_filter",
                     "steps", "adds", "exit_weekday", "exit_expiry", "exit_days_before", "play")
    _EXIT_DAY = ("exit_weekday", "exit_expiry", "exit_days_before", "exit_time")
    _DERIVED = ("exchange", "structure_name", "naked", "leg_sl_pct", "strategy_name", "legs_text", "leg_gaps", "own_levels")

    def update(self, algo_id: str, raw: dict) -> dict:
        """Change an algo that is not trading live. The name is fixed (the P&L ledger files every fill under it).
        With legs open only the whole-position and per-leg exit rules and the limit buffer can change; a change of
        mode stops the algo, so it goes live only through Start and its typed phrase."""
        with self._lock:
            algo = self.get(algo_id)
            if algo["enabled"] and algo["mode"] == "live":
                raise AlgoError("This algo is trading live. Stop it before editing.")
            if algo["exit_requested"]:
                raise AlgoError("This algo is closing its legs. Edit it once it is flat.")
            keep = ({"legs": algo.get("legs")} if "legs" not in raw and algo.get("legs")
                    and str(raw.get("structure", algo.get("structure"))) == algo.get("structure") else {})
            if "bias" not in raw and algo.get("bias") and keep.get("legs"):
                keep["bias"] = algo["bias"]
            for key in ("be_alert", "be_near"):
                if key not in raw:
                    keep[key] = algo[key]
            for key in ("expiry", "expiry_ahead", "entry_filter", "play"):   # an edit that does not mention them keeps them
                if key not in raw and algo.get(key) and str(raw.get("kind", algo["kind"])) == "structure":
                    keep[key] = algo[key]
            if algo.get("exit_expiry") and not {"exit_expiry", "exit_weekday"} & set(raw) \
                    and str(raw.get("schedule", algo["schedule"])) == "positional":
                keep["exit_expiry"] = algo["exit_expiry"]
            config = self.validate({**raw, **keep, "name": algo["name"]})
            changed = [k for k in config if k not in self._DERIVED and config[k] != algo.get(k)]
            if algo.get("leg_exits") is None and "leg_exits" in changed \
                    and config["leg_exits"] == self.leg_rules(algo).as_dict():
                changed.remove("leg_exits")                  # saved before leg exit rules, rules unchanged
            for key, default in (("rr", 0.0), ("hedge_exit", "all")):
                if key in changed and algo.get(key) is None and config[key] == default:
                    changed.remove(key)                      # saved before this setting, left at its default
            if algo.get("exit_expiry") is None and "exit_expiry" in changed and config["exit_expiry"] is None:
                changed.remove("exit_expiry")                # saved before this setting
            if not changed:
                return _copy(algo)
            if algo["book"]:
                locked = [k for k in changed if k not in self.OPEN_EDITABLE]
                if locked:
                    raise AlgoError("This algo has open legs. While it does, only the maximum loss, the target, the "
                                    "exit rules for each leg, the exit day, the profit steps, the adds and the limit "
                                    "buffer can change. Exit, or clear the legs, to change the rest.")
                if any(k in changed for k in self._EXIT_DAY):
                    now, plan = self._now(), self.exit_plan({**algo, **config}, algo["book"])
                    if plan and (now.strftime("%Y-%m-%d"), now.strftime("%H:%M")) >= (plan["date"], plan["time"]):
                        raise AlgoError(f"With this exit day the open position should already have left on "
                                        f"{_day(plan['date'])} at {plan['time']}. Choose a later one, or press Exit to "
                                        f"close it now.")
            was_enabled = algo["enabled"]
            algoratios.mark_edit(algo, changed, self._now())
            algo.update(config)
            algo.update(armed=None, again=None)              # what was picked under the old settings
            core = [k for k in changed if k not in self.OPEN_EDITABLE]
            if any(k in core for k in ("kind", "underlying", "structure", "direction", "schedule", "strategy", "params",
                                       "interval")):
                algo.update(last_signal=None, ready=False)  # a signal algo waits for a fresh signal, as a new one does
            if "mode" in changed and was_enabled:
                algo.update(enabled=False, status="Stopped")
            self._retry_at.pop(algo_id, None)
            self._log(algo, f"Edited ({', '.join(changed)}): {self._describe(algo)}, {algo['lots']} lot(s), "
                            f"{algo['mode']}." + (" Stopped: the mode changed." if "mode" in changed and was_enabled else ""))
            self._save()
            return _copy(algo)

    def _describe(self, algo: dict) -> str:
        what = algo["structure_name"] if algo["kind"] == "structure" else f"{algo['underlying']} futures {algo['direction']}"
        how = {"intraday": f"intraday {algo['entry_time']}-{algo['exit_time']}",
               "positional": f"positional from {algo['entry_time']}, out "
                             + self.exit_words(algo),
               "overnight": f"{'sell' if algo.get('direction') == 'short' else 'enter'} today at {algo['entry_time']}, "
                            f"exit next trading day at {algo['exit_time']}",
               "signal": f"on {algo.get('strategy_name')} signals"
                         + (f" ({data.INTERVALS[algo['interval']]['label']} candles, intraday: out by "
                            f"{algo['exit_time']})" if same_day(algo) else
                            f" ({data.INTERVALS[algo['interval']]['label']} candles, positional: held overnight)"
                            if intraday_candles(algo) else "")}[algo["schedule"]]
        kind = "structure" if algo["kind"] == "structure" else "futures"
        steps = scaleout.of(algo.get("steps")).text(kind)
        adds = scalein.of(algo.get("adds")).text(kind)
        of = ("capital" if on_capital(algo) else "the premium") if algo["kind"] == "structure" else "the price"
        pct = ", ".join(f"{word} {algo[key]:g}% of {of}" for key, word in (("stop_pct", "stoploss"), ("target_pct", "target"))
                        if algo.get(key))
        if algo.get("rr"):
            goal_pct, goal_rs = targets(algo)
            pct = ", ".join(x for x in (pct, f"target 1:{algo['rr']:g} risk:reward ("
                                        + (f"{goal_pct:g}% of {of}" if goal_pct else f"₹{goal_rs:,.0f}") + ")") if x)
        hedge = {"side": "a bought leg's own exit closes it with the sold legs it covers",
                 "hold": "a bought leg's own exit waits while it covers a sold leg"}.get(algo.get("hedge_exit") or "all") \
            if algo["kind"] == "structure" and algo.get("leg_scope") in ("bought", "all") \
            and self.leg_rules(algo).active else None
        return (f"{what} on {algo['underlying']} ({expiry_text(algo)}), {how}" + (f"; whole position {pct}" if pct else "")
                + (f"; {steps}" if steps else "") + (f"; {adds}" if adds else "") + (f"; {hedge}" if hedge else "")
                + (f"; {self.play_of(algo).text()}" if algo.get("play") else "")
                + (f"; lock profit {risk.ProfitLock(**algo['lock']).text()}" if algo.get("lock") else ""))

    def set_enabled(self, algo_id: str, enabled: bool, phrase: str = "", force: bool = False) -> dict:
        with self._lock:
            algo = self.get(algo_id)
            if enabled and self.gate():
                raise AlgoError(self.gate())
            algo.update(armed=None, again=None)              # an entry that was waiting is not carried over a stop
            self._drop_adjust(algo)
            if enabled:
                if algo["mode"] == "live":
                    if " ".join(str(phrase).upper().split()) != arm_phrase(algo["name"]):
                        raise AlgoError(f'Type "{arm_phrase(algo["name"])}" to let this algo place live F&O orders.')
                    cfg = self.desk.settings.all()
                    if not cfg["live_enabled"]:
                        raise AlgoError("Live orders are switched off in Settings.")
                    if not algo["max_loss"]:
                        raise AlgoError("Set a maximum loss before running this algo live.")
                    if algo.get("leg_gaps") and not cfg["fno_naked_live"]:
                        raise AlgoError(f"Your leg times leave a sold option uncovered for a while ({algo['leg_gaps'][0]}) "
                                        f"Allow naked F&O shorts in Settings to run it live, or change the hedge times.")
                    if algo["naked"] and not cfg["fno_naked_live"]:
                        raise AlgoError(f"{algo['structure_name']} sells options with no bought option to cover them: its loss "
                                        f"is unlimited or very large. Allow naked F&O shorts in Settings to run it live.")
                    if not self.desk.kite.can_trade:
                        raise AlgoError("The connected Kite server cannot place orders. Connect a self-hosted "
                                        "kite-mcp-server with your Kite Connect key.")
                if self._expiry_over(algo):
                    raise AlgoError(self._expiry_over_text(algo) + " Edit the algo to choose another expiry.")
                if algo["schedule"] == "signal":
                    try:
                        self.library.strategy(algo["strategy"])
                    except ValueError:
                        raise AlgoError(f"The strategy “{algo['strategy_name']}” no longer exists.") from None
                algo.update(enabled=True, exit_requested=False, status="Running")
                self._log(algo, "Started.")
            else:
                if algo["book"] and not force:
                    raise AlgoError("This algo holds F&O positions. Press Exit to close them first, or stop it anyway "
                                    "and manage the positions yourself in Kite.")
                algo.update(enabled=False, exit_requested=False, status="Stopped")
                self._log(algo, "Stopped with positions open; they are no longer watched." if algo["book"] else "Stopped.")
            self._retry_at.pop(algo_id, None)
            self._save()
            return _copy(algo)

    def request_exit(self, algo_id: str, reason: str = "Exit pressed") -> dict:
        """The algo's own kill switch: close every leg now, then stop."""
        with self._lock:
            algo = self.get(algo_id)
            if not algo["book"]:
                algo.update(enabled=False, exit_requested=False, status="Stopped")
                self._log(algo, "Exit pressed with nothing open: stopped.")
            else:
                algo["exit_requested"] = True
                self._log(algo, f"{reason}: closing every leg, then stopping.")
                self._save()
                return self.evaluate(algo_id)["algo"]
            self._save()
            return _copy(algo)

    def hold_entries(self, algo_id: str, until: str, reason: str) -> dict:
        """Open nothing new up to and including the day ``until`` (YYYY-MM-DD). Open legs keep their exits."""
        with self._lock:
            algo = self.get(algo_id)
            algo["hold_until"] = max(until, algo.get("hold_until") or "")
            self._log(algo, f"New entries held until the end of {algo['hold_until']}: {reason}.")
            self._save()
            return _copy(algo)

    def release_hold(self, algo_id: str) -> dict:
        with self._lock:
            algo = self.get(algo_id)
            if algo.get("hold_until"):
                algo["hold_until"] = None
                self._log(algo, "New entries allowed again.")
                self._save()
            return _copy(algo)

    def delete(self, algo_id: str) -> None:
        with self._lock:
            algo = self.get(algo_id)
            if algo["enabled"]:
                raise AlgoError("Stop the algo before deleting it.")
            if algo["book"]:
                raise AlgoError("This algo still records open legs. Close them (Exit), or clear them after closing "
                                "them yourself, then delete.")
            del self._algos[algo_id]
            self._save()
            if self.pnl_log:
                self.pnl_log.forget(f"fno:{algo_id}")

    def forget_book(self, algo_id: str) -> dict:
        """Mark a stopped algo flat, after its legs were dealt with by hand."""
        with self._lock:
            algo = self.get(algo_id)
            if algo["enabled"]:
                raise AlgoError("Stop the algo first.")
            if algo["book"]:
                legs = ", ".join(f"{g['tradingsymbol']} {g['open_qty']}" for g in algo["book"]["legs"] if g["open_qty"])
                self._log(algo, f"Open legs cleared by hand ({legs or 'none'}); no order was sent.")
                self._track_end(algo, None, "legs cleared by hand")
            algo["book"] = None
            self._save()
            return _copy(algo)

    # -- prices and contracts -------------------------------------------------------------------------------------

    def _prices(self, instruments: list[str]) -> dict[str, float]:
        kite, out = self.desk.kite, {}
        self._price_error = None if kite.connected else "Kite is not connected. Log in to Kite"
        if kite.connected and "get_ltp" not in kite.tools:
            self._price_error = "The connected Kite server has no price (get_ltp) tool"
        elif kite.connected:
            try:
                out = kite.ltp(instruments)
            except KiteError as exc:
                self._price_error = ("Kite needs a login. Log in to Kite" if exc.needs_login else
                                     f"Kite did not give prices ({str(exc).rstrip('.')}); trying again")
        for name in instruments:
            if not out.get(name):
                price, source = self.desk.last_price(name)
                if price and "yahoo" not in source.lower():        # a delayed close would pick the wrong strikes
                    out[name] = price
        return out

    def _quotes(self, instruments: list[str]) -> dict[str, dict]:
        """Bid, ask and last price for each instrument (see quotecheck.parse); empty when Kite gives no quotes."""
        kite = self.desk.kite
        self._quote_error = None
        if not instruments or not kite.connected or "get_quotes" not in kite.tools:
            self._quote_error = "the connected Kite server gives no quotes (bid and ask)"
            return {}
        try:
            raw = kite.quotes(instruments)
        except KiteError as exc:
            self._quote_error = f"Kite did not give quotes ({str(exc).rstrip('.')})"
            return {}
        return {name: quotecheck.parse(raw[name]) for name in instruments if isinstance(raw.get(name), dict)}

    def _marks(self, instruments: list[str]) -> dict[str, float]:
        """Prices to value open legs at: the last trade, or the middle of bid and ask when the last trade sits outside
        them (an old trade would show a loss or profit that is not there and trip the maximum loss or target)."""
        prices = self._prices(instruments)
        quotes = self._quotes(instruments) if prices else {}
        return {name: quotecheck.mark(quotes.get(name), prices.get(name)) or prices.get(name) for name in instruments
                if prices.get(name) or quotecheck.mid(quotes.get(name) or {})}

    @staticmethod
    def _metal(algo: dict) -> bool:
        return algo["underlying"] in mcx.METALS

    def _stock_names(self) -> set[str]:
        names = getattr(self.derivatives, "stock_names", None)
        return names() if names else set()

    @staticmethod
    def _stock(algo: dict) -> bool:
        return algo["underlying"] not in INDICES and algo["underlying"] not in mcx.METALS

    def _stock_chain(self, algo: dict) -> list[dict]:
        """A stock's live futures and options, read from Kite once a day; empty when Kite cannot be asked."""
        try:
            return self.derivatives.chain(algo["underlying"])
        except KiteError as exc:
            self._price_error = str(exc)
            return []

    def _options(self, algo: dict) -> list[dict]:
        if self._metal(algo):
            return [c for c in self.derivatives.metal_contracts(algo["underlying"]) if c["type"] != "FUT"]
        if self._stock(algo):
            return [c for c in self._stock_chain(algo) if c["type"] != "FUT"]
        return self.derivatives.contracts(algo["underlying"])

    def _session_open(self, algo: dict) -> bool:
        if self._metal(algo):
            return mcx.session_status(self._now())["open"]
        return self.desk.window_status()["market"]

    def _window(self, algo: dict) -> dict:
        return self.desk.mcx_window_status() if self._metal(algo) else self.desk.window_status()

    def _expiries(self, algo: dict) -> list[str]:
        today = self._now().strftime("%Y-%m-%d")
        dates = sorted({c["expiry"] for c in self._options(algo) if c["expiry"] >= today})
        if algo["expiry_kind"] == "monthly":
            last: dict[str, str] = {}
            for d in dates:
                last[d[:7]] = d
            dates = sorted(last.values())
        return dates

    @staticmethod
    def exit_words(algo: dict) -> str:
        """The day and time a positional algo leaves, in words: "on this week's expiry at 15:10"."""
        before, at = int(algo.get("exit_days_before") or 0), f"at {algo['exit_time']}"
        if algo.get("exit_expiry"):
            return ("" if before else "on ") + f"{optstrat.exit_expiry_words(algo['exit_expiry'], before)} {at}"
        own = f"{before} trading day(s) before the legs' expiry" if before else "on the legs' expiry day"
        if algo.get("exit_weekday") is not None:
            return f"on {_WEEKDAYS[algo['exit_weekday']]} {at} (or {own}, if sooner)"
        return f"{own} {at}"

    @staticmethod
    def _own_before(algo: dict) -> int:
        """Trading days before the legs' own expiry a position is closed. "Exit days before expiry" counts from the
        expiry chosen in "Exit on" when there is one; the legs' own expiry day is then the latest exit."""
        return algo["exit_days_before"] if algo["schedule"] == "positional" and not algo.get("exit_expiry") else 0

    @classmethod
    def _exit_rule_text(cls, algo: dict) -> str:
        if cls._own_before(algo):
            return f"out {algo['exit_days_before']} trading day(s) before expiry at {algo['exit_time']}"
        return f"out on expiry day at {algo['exit_time']}"

    def _exit_due(self, algo: dict, expiry: str) -> bool:
        """Whether a leg on ``expiry`` must be closed now: on its expiry day, or ``exit_days_before`` days before it
        when the algo is positional, from the exit time. An MCX metal contract is closed, whatever the schedule, as
        soon as it is within the delivery cut-off (``mcx_exit_days``): it is physically delivered."""
        now = self._now()
        if self._metal(algo) and mcx.in_delivery_window(expiry, now, self.desk.settings.get("mcx_exit_days")):
            return True
        if not self._metal(algo):               # a holiday announced after the entry moves the expiry a day earlier
            expiry = optstrat.days_before(datetime.strptime(expiry, "%Y-%m-%d").date(), 0, self._trading).isoformat()
        days = self.sessions_to(expiry, now)
        before = self._own_before(algo)
        return days < before or (days <= before and now.strftime("%H:%M") >= algo["exit_time"])

    @staticmethod
    def sessions_between(first: str, last: str) -> int:
        """Trading sessions after ``first`` up to and including ``last`` (dates as YYYY-MM-DD): 1 for the next
        trading day, holidays and weekends left out."""
        day, end, count = datetime.strptime(first, "%Y-%m-%d"), datetime.strptime(last, "%Y-%m-%d"), 0
        while day < end and count < 400:
            day += timedelta(days=1)
            count += market.is_trading_day(day.replace(hour=12, tzinfo=market.IST))
        return count

    @staticmethod
    def sessions_to(expiry: str, now) -> int:
        """Trading sessions from today up to the expiry day, today counted and the expiry day not: 0 on expiry day,
        2 on a Friday before a Tuesday expiry. Holidays in Settings are left out, as the backtest does."""
        return int(np.busday_count(now.date(), datetime.strptime(expiry, "%Y-%m-%d").date(),
                                   holidays=sorted(market.HOLIDAYS)))

    def _expiry_over(self, algo: dict) -> bool:
        """Whether an algo made for one exact expiry can open nothing more: the date has passed, or its exit rule
        or its minimum days to expiry already rule that expiry out."""
        fixed = algo.get("expiry")
        if not fixed:
            return False
        if fixed < self._now().strftime("%Y-%m-%d"):
            return True
        return self._exit_due(algo, fixed) or self._days_left(fixed, self._metal(algo)) < algo["min_days"]

    def _expiry_over_text(self, algo: dict) -> str:
        fixed = algo["expiry"]
        if fixed < self._now().strftime("%Y-%m-%d"):
            why = "it has passed"
        elif self._days_left(fixed, self._metal(algo)) < algo["min_days"]:
            why = f"it is less than the algo's minimum of {algo['min_days']:g} days away"
        else:
            why = "the algo's exit rule (exit time, or days before expiry) already closes it"
        return f"This algo trades only the {_day(fixed)} expiry, and no new entry can be made on it: {why}."

    def _expire(self, algo: dict) -> None:
        """An exact-expiry algo that is flat and can open nothing more turns itself off."""
        algo.update(enabled=False, exit_requested=False, status=f"Finished: {_day(algo['expiry'])} expiry over")
        self._log(algo, f"Its expiry, {_day(algo['expiry'])}, is over: the algo turned itself off.")
        self.desk.notifier.notify(f"F&O algo “{algo['name']}” finished", f"It traded only the {_day(algo['expiry'])} "
                                  f"expiry, which is over, so it turned itself off.", "info",
                                  key=f"fno-finished:{algo['id']}")

    def finish_expired(self) -> list[str]:
        """Turn off every running exact-expiry algo that is flat and whose expiry is over, market open or not.
        One holding legs is left to close them by its own exit rules first."""
        done = []
        with self._lock:
            for algo in self._algos.values():
                if algo["enabled"] and not algo["book"] and not algo["exit_requested"] and self._expiry_over(algo):
                    self._expire(algo)
                    done.append(algo["id"])
            if done:
                self._save()
        return done

    def listed_expiries(self, underlying: str, expiry_kind: str = "weekly", min_days: float = 0) -> list[str]:
        """The option expiries in the contract list from today on, for the expiry pickers (monthly: the last of each
        month), leaving out those less than ``min_days`` away. Empty when the contract list is not loaded."""
        underlying = str(underlying).upper()
        if underlying not in INDICES and underlying not in mcx.METALS and underlying not in self._stock_names():
            raise AlgoError("Unknown index or F&O stock.")
        dates = self._expiries({"underlying": underlying, "expiry_kind": "monthly" if expiry_kind == "monthly" else "weekly"})
        return [d for d in dates if self._days_left(d, underlying in mcx.METALS) >= max(0.0, float(min_days))]

    def _days_left(self, expiry: str, metal: bool = False) -> float:
        end = datetime.strptime(expiry, "%Y-%m-%d").replace(hour=15, minute=30, tzinfo=market.IST)
        if metal:
            end = end.replace(hour=23, minute=30)
        return (end - self._now()).total_seconds() / 86400

    def _future(self, algo: dict, after: str | None = None) -> dict | None:
        """The future an algo trades: the nearest one outside the exit rule. For an MCX option, the future it is
        written on is the first one expiring on or after the option (``after``)."""
        today = self._now().strftime("%Y-%m-%d")
        if self._metal(algo):
            for c in self.derivatives.metal_futures(algo["underlying"]):
                if c["expiry"] >= (after or today) and not self._exit_due(algo, c["expiry"]):
                    return c
            return None
        rows = ([c for c in self._stock_chain(algo) if c["type"] == "FUT"] if self._stock(algo)
                else self.derivatives.futures())
        for c in rows:
            # Enter today, exit tomorrow: never a contract that expires today, which would not be there tomorrow.
            if c["underlying"] == algo["underlying"] and (c["expiry"] > today if overnight(algo) else c["expiry"] >= today) \
                    and not self._exit_due(algo, c["expiry"]):
                return c
        return None

    def _series_dates(self, algo: dict, wanted: set) -> dict[str, str]:
        """The listed expiry of each leg choice in ``wanted`` (``optstrat.SERIES``) for an entry now. "near" is the
        algo's chosen expiry (exact date, or weekly/monthly so many ahead), "far" the listed one after it; "w2", "m2"
        and the like count that many weekly or monthly expiries from the nearest one at least the minimum days away
        (and not today's, entering today to exit tomorrow), so the choice rolls on by itself."""
        u, metal = algo["underlying"], self._metal(algo)
        today = self._now().strftime("%Y-%m-%d")

        def usable(kind: str) -> list[str]:
            listed = self._expiries({**algo, "expiry_kind": kind})
            if not listed:
                raise AlgoError(f"No {u} option contracts are loaded. Open F&O and refresh the contract list from Kite.")
            return [d for d in listed if self._days_left(d, metal) >= algo["min_days"]
                    and not (overnight(algo) and d <= today)]

        out: dict[str, str] = {}
        if wanted & {"near", "far"}:
            fixed, ahead = algo.get("expiry"), int(algo.get("expiry_ahead") or 0)
            if fixed:
                if fixed not in {c["expiry"] for c in self._options(algo)}:
                    raise AlgoError(f"The {_day(fixed)} {u} expiry is not in the contract list. Refresh the contract "
                                    f"list on the F&O tab, or edit the algo to choose another expiry.")
                if self._expiry_over(algo):
                    raise AlgoError(self._expiry_over_text(algo))
                near = fixed
            else:
                # "Second weekly" is the second listed weekly expiry at least the minimum days away, counted as the
                # backtest counts it: an expiry the exit rule already closes is not skipped (9 Dec 2026: skipping
                # 15 Dec made "second weekly" 29 Dec instead of 22 Dec). On a day when that expiry is inside the
                # exit rule, the algo opens nothing.
                pool = usable(algo["expiry_kind"])
                if len(pool) <= ahead:
                    raise AlgoError(f"No {algo['expiry_kind']} {u} expiry is at least {algo['min_days']:g} days away."
                                    if not pool else
                                    f"This algo trades the {_ORDINAL[ahead]} {algo['expiry_kind']} {u} expiry, and only "
                                    f"{len(pool)} usable one(s) are listed. Refresh the contract list on the F&O tab.")
                near = pool[ahead]
                if self._exit_due(algo, near):
                    raise ExpiryInsideExit(
                        f"The {_ORDINAL[ahead]} {algo['expiry_kind']} {u} expiry, {_day(near)}, is already inside the "
                        f"exit rule ({self._exit_rule_text(algo)}), so no entry is made today.")
            out["near"] = near
            if "far" in wanted:
                later = [d for d in self._expiries(algo) if d > near]
                if not later:
                    raise AlgoError("No later expiry is loaded for the far leg of this calendar or diagonal.")
                out["far"] = later[0]
        for series in sorted(wanted - {"near", "far"}):
            kind, n = optstrat.series_kind(series)
            if kind == "weekly" and (metal or self._stock(algo) or u not in WEEKLY):
                raise AlgoError(f"{u} has no weekly options: {optstrat.SERIES[series].lower()} is not listed. "
                                f"Choose a monthly expiry for that leg.")
            pool = usable(kind)
            if len(pool) <= n:
                raise AlgoError(f"The {optstrat.SERIES[series].lower()} {u} expiry is not in the contract list yet "
                                f"(only {len(pool)} {kind} expiries are listed). Refresh the contract list on the F&O tab.")
            out[series] = pool[n]
        return out

    def plan(self, algo: dict, direction: int = 1, exact: bool = False, strikes: list | None = None,
             flip: bool = False) -> dict:
        """The legs an entry would open now, with their contracts, last prices and the margin: Zerodha's figure when
        ``exact`` and the Kite server has the margin calculator, else the desk's estimate (``margin_source`` says
        which, ``margin_note`` why). ``strikes`` (one a leg, None for a future) are used in place of picking them; ``flip``
        plans the opposite position. Raises AlgoError with the reason when it cannot be worked out."""
        u = algo["underlying"]
        if algo["kind"] == "futures":
            specs = [{"action": direction, "type": "FUT", "off": "0", "n": 0, "ratio": 1, "series": "near"}]
        else:
            specs = optstrat.legs_for(algo["structure"], algo["k"], algo["w"], algo.get("legs"))
            if algo.get("base_times"):
                specs = optstrat.fill_leg_times(specs, *algo["base_times"])[0]
            if flip:
                specs = legplay.flipped(specs)
        metal = self._metal(algo)
        if not metal:
            spot = self._prices([spot_name(u)]).get(spot_name(u))
            if not spot:
                raise AlgoError(f"No live price for {u}. Log in to Kite: F&O algos take index, stock and option "
                                f"prices from Kite, in paper mode too.")
        near = far = None
        dates: dict[str, str] = {}
        options = [s for s in specs if s["type"] != "FUT"]
        if options:
            dates = self._series_dates(algo, {s["series"] for s in options})
            # The position's own expiry is its earliest leg's: every leg is closed by that one's exit rule.
            near, far = min(dates[s["series"]] for s in options), dates.get("far")
            if self._exit_due(algo, near):
                raise ExpiryInsideExit(
                    f"The {_day(near)} {u} expiry of this algo's earliest leg is already inside the exit rule "
                    f"({self._exit_rule_text(algo)}), so no entry is made today.")
        exits = self._exit_expiries(algo, self._now().strftime("%Y-%m-%d")) if algo.get("exit_expiry") else {}
        if algo.get("exit_expiry"):
            leave = self.exit_day(algo, {"day": self._now().strftime("%Y-%m-%d"), "exits": exits})
            if leave is None:
                raise AlgoError(f"{optstrat.EXIT_EXPIRIES[algo['exit_expiry']].capitalize()}, the exit day, is not in the "
                                f"contract list for {u}. Refresh the contract list on the F&O tab.")
            if leave <= self._now().strftime("%Y-%m-%d"):
                raise ExpiryInsideExit(f"The exit day, {self.exit_words(algo)}, is {_day(leave)}: not after today, so no "
                                       f"entry is made today.")
        if metal:
            # MCX options are written on a futures contract, not on spot: that future's price is the "spot" here.
            underlying_future = self._future(algo, after=near)
            if underlying_future is None:
                raise AlgoError(f"No {u} futures contract outside the {self.desk.settings.get('mcx_exit_days')}-day "
                                f"delivery cut-off is loaded. Refresh the contract list from Kite.")
            name = f"{mcx.EXCHANGE}:{underlying_future['tradingsymbol']}"
            spot = self._prices([name]).get(name)
            listed = sorted({c["strike"] for c in self._options(algo) if c["expiry"] == near}) if near else []
            gaps = [b - a for a, b in zip(listed, listed[1:], strict=False) if b > a]
            step = min(gaps) if gaps else 1.0
            if not spot:
                raise AlgoError(f"No live price for {name}. Log in to Kite: MCX algos take futures and option prices "
                                f"from Kite, in paper mode too.")
        else:
            step = STRIKE_STEP.get(u)
            if not step:                                 # an index with no fixed step here: the gap Kite's strikes use
                listed = sorted({c["strike"] for c in self._options(algo) if c["expiry"] == near}) if near else []
                gaps = [b - a for a, b in zip(listed, listed[1:], strict=False) if b > a]
                step = min(gaps) if gaps else 50
        atm = round(spot / step) * step
        if metal and near:
            atm = min((c["strike"] for c in self._options(algo) if c["expiry"] == near), key=lambda k: abs(k - spot),
                      default=atm)                               # MCX strikes need not sit on multiples of the step
        elif self.play_of(algo).atm_from == "futures":
            contract = self._future(algo)
            name = contract and f"{contract['exchange']}:{contract['tradingsymbol']}"
            price = name and self._prices([name]).get(name)
            if not price:
                raise AlgoError(f"No live price for the {u} future, which the ATM strike is taken from.")
            atm = round(price / step) * step
        by_key = {(c["strike"], c["type"], c["expiry"]): c for c in self._options(algo)}
        future = self._future(algo, after=near if metal else None) if any(s["type"] == "FUT" for s in specs) else None
        picked = (dict(enumerate(strikes)) if strikes else self._strikes_by_price(specs, dates, atm, step, by_key))
        legs = []
        for index, s in enumerate(specs):
            if s["type"] == "FUT":
                if future is None:
                    raise AlgoError(f"No {u} futures contract is loaded. Refresh the F&O contract list from Kite.")
                contract, strike = future, None
            else:
                strike = picked.get(index) or float(atm + s["n"] * step)
                expiry = dates[s["series"]]
                contract = by_key.get((strike, s["type"], expiry))
                if contract is None:
                    raise AlgoError(f"Kite lists no {u} {strike:g} {s['type']} for {expiry}. Refresh the contract list, "
                                    f"or choose other strikes.")
            lot = int(contract.get("lot_size") or 1)
            factor = mcx.multiplier(contract["exchange"], contract["tradingsymbol"], lot)
            legs.append({"mult": factor,"exchange": contract["exchange"], "tradingsymbol": contract["tradingsymbol"],
                         "instrument": f"{contract['exchange']}:{contract['tradingsymbol']}", "type": s["type"],
                         "strike": strike, "expiry": contract["expiry"], "series": s["series"], "action": s["action"],
                         "ratio": s["ratio"], "lot_size": lot, "quantity": algo["lots"] * s["ratio"] * lot,
                         "freeze": int(contract.get("freeze_quantity") or 0),
                         "tick": float(contract.get("tick_size") or (1.0 if metal else 0.05)),
                         "open_qty": 0, "avg": 0.0, "realized": 0.0, "charges": 0.0, "pending": [], "tries": 0,
                         "closing": False, "stopped": False, "index": index,
                         **({k: v for k, v in (("at", s.get("at")), ("until", s.get("until")),
                                               ("filled", s.get("filled")), ("near_price", s.get("near_price")),
                                               ("min_price", s.get("min_price")),
                                               ("price_rule", s.get("price_rule")), ("enter", s.get("enter")),
                                               ("max_price", s.get("max_price"))) if v}),
                         **({"exits": optstrat.leg_settings(s)["exits"]} if s.get("rules") is not None else {})})
        prices = self._prices([g["instrument"] for g in legs])
        missing = [g["tradingsymbol"] for g in legs if not prices.get(g["instrument"])]
        if missing:
            raise AlgoError(f"No live price for {', '.join(missing)}. "
                            f"{self._price_error or 'Kite did not return these contracts; trying again'}.")
        quotes = self._quotes([g["instrument"] for g in legs])
        for g in legs:
            g["ltp"] = prices[g["instrument"]]
            q = quotes.get(g["instrument"])
            g["bid"], g["ask"] = (q["bid"], q["ask"]) if q else (None, None)
            # A leg's entry price range is checked on the price it would trade at: the ask buying, the bid selling.
            why = optstrat.price_blocks(g, (g["ask"] if g["action"] > 0 else g["bid"]) or g["ltp"])
            if why and not (g.get("at") and self._now().strftime("%H:%M") < g["at"]):   # a later leg: at its time
                g["price_held"] = why
            if index_unpriced(g, picked) and not (g.get("at") and self._now().strftime("%H:%M") < g["at"]):
                g["price_held"] = (f"no {g['type']} strike is priced {optstrat.PRICE_RULES[g['price_rule']]} "
                                   f"₹{g['near_price']:g}")
        lot, factor = legs[0]["lot_size"], legs[0]["mult"]
        today = self._now().strftime("%Y-%m-%d")
        expiry_day = algo["underlying"] in INDICES and any(          # SEBI's extra 2% on expiry-day shorts
            g["action"] < 0 and g["type"] != "FUT" and g["expiry"] == today for g in legs)
        margin = optstrat.estimate_margin([{**g, "entry": g["ltp"]} for g in legs], spot, algo["lots"] * lot,
                                          algo["margin_pct"], algo["underlying"], today) * factor
        net = sum(-g["action"] * g["ratio"] * g["ltp"] for g in legs if g["type"] != "FUT") * algo["lots"] * lot * factor
        out = {"spot": spot, "atm": atm, "near": near, "far": far, "exits": exits, "legs": legs, "margin": round(margin, 0), "quotes": quotes,
               "net_premium": round(net, 2), "expiry_day_margin": expiry_day, "margin_source": "estimate",
               "margin_estimate": round(margin, 0), "hedge_benefit": None, "margin_note": None}
        if exact and not any(g.get("price_held") for g in legs):    # a held entry asks Zerodha once it can enter
            out.update(self._zerodha_margin(algo, legs))
        return out

    def _strikes_by_price(self, specs: list[dict], dates: dict, atm: float, step: float, by_key: dict) -> dict:
        """The strike of each leg picked by its price (``near_price``), by its index in ``specs``: the money or
        out-of-the-money strike whose last price is nearest that price, from one price call for every candidate."""
        wanted = [(index, s) for index, s in enumerate(specs) if s.get("near_price") and s["type"] != "FUT"]
        if not wanted:
            return {}
        candidates: dict[int, list[tuple[int, str]]] = {}
        for index, s in wanted:
            rows = []
            for n in optstrat.premium_offsets(s["type"]):
                c = by_key.get((float(atm + n * step), s["type"], dates[s["series"]]))
                if c is not None:
                    rows.append((n, f"{c['exchange']}:{c['tradingsymbol']}"))
            candidates[index] = rows
        prices = self._prices(sorted({name for rows in candidates.values() for _, name in rows}))
        out = {}
        for index, s in wanted:
            rows = [(n, prices.get(name)) for n, name in candidates[index]]
            n = optstrat.nearest_price(rows, s["near_price"], s.get("price_rule") or "near")
            if n is None and s.get("price_rule") and any(p for _, p in rows):
                out[index] = None                       # prices there are, but none this leg may be opened at
                continue
            if n is None:
                raise AlgoError(f"No prices for the {s['type']} strikes of the leg picked by its price "
                                f"(nearest ₹{s['near_price']:g}). {self._price_error or 'Trying again'}.")
            out[index] = float(atm + n * step)
        return out

    def _zerodha_margin(self, algo: dict, legs: list[dict]) -> dict:
        """Zerodha's margin for an entry's legs, or the reason it is not available (the estimate then stands)."""
        kite = self.desk.kite
        reason = margin_why_not(kite)
        if reason:
            return {"margin_note": reason}
        product = "MIS" if same_day(algo) else "NRML"
        try:
            got = zerodha_basket(kite, [{"exchange": g["exchange"], "tradingsymbol": g["tradingsymbol"],
                                         "side": "BUY" if g["action"] > 0 else "SELL", "quantity": g["quantity"],
                                         "price": g["ltp"]} for g in legs], product=product)
        except MarginUnavailable as exc:
            return {"margin_note": f"{exc} The desk's estimate is used."}
        return {"margin": round(got["total"], 0), "margin_source": "kite", "hedge_benefit": round(got["hedge_benefit"], 0),
                "margin_owner": got.get("owner") or "Zerodha"}

    def _funds(self, algo: dict) -> float | None:
        if algo["mode"] == "live":
            return self.desk._live_cash("commodity" if self._metal(algo) else "equity")
        used = sum((a["book"] or {}).get("margin", 0) for a in self._algos.values()
                   if a["id"] != algo["id"] and a["mode"] == "paper" and a["book"])
        return self.desk.paper.cash - used

    def preview(self, raw: dict) -> dict:
        """What an algo with these settings would open right now. Nothing is placed or stored."""
        algo = {**_copy(_BLANK), **self.validate(raw), "id": "preview"}
        direction = -1 if algo["kind"] == "futures" and algo["direction"] == "short" else 1
        with self._lock:
            plan = self.plan(algo, direction, exact=True)
            funds = self._funds(algo)
            held = self._entry_held(algo)
        order = sorted(plan["legs"], key=lambda g: g["action"] < 0)        # bought legs first
        return {"spot": plan["spot"], "atm": plan["atm"], "near_expiry": plan["near"], "far_expiry": plan["far"],
                "exit_plan": self.exit_plan(algo, self._plan_book(plan)),
                "margin": plan["margin"], "funds": funds, "net_premium": plan["net_premium"],
                "naked": algo["naked"], "expiry_day_margin": plan["expiry_day_margin"],
                "margin_source": plan["margin_source"], "margin_estimate": plan["margin_estimate"],
                "hedge_benefit": plan["hedge_benefit"], "margin_note": plan["margin_note"],
                "legs": [{"order": n + 1, "side": "BUY" if g["action"] > 0 else "SELL", "tradingsymbol": g["tradingsymbol"],
                          "type": g["type"], "strike": g["strike"], "expiry": g["expiry"], "quantity": g["quantity"],
                          "lots": g["quantity"] // g["lot_size"], "ltp": g["ltp"], "bid": g.get("bid"),
                          "ask": g.get("ask")} for n, g in enumerate(order)],
                "warnings": list(algo.get("leg_gaps") or []) + [w for w in [self.window_warning(algo)] if w]
                + [f"Entry would be held now: {p}." for p in self.entry_problems(algo, plan)]
                + ([f"Entry would wait now: {held}."] if held else [])
                + [f"Entry would wait now: {g['price_held']}." for g in plan["legs"] if g.get("price_held")]
                + [w for w in [self._exit_note(algo, plan), self._no_holidays_note(algo, plan)] if w]
                + self._again_note(algo)
                + self.exit_checks(algo, [{**g, "price": g["ltp"]} for g in plan["legs"] if g.get("ltp")],
                                   capital=plan["margin"]),
                "notes": ["Bought legs are sent first; sold legs only after every bought leg has filled.",
                          (f"Margin is {plan.get('margin_owner') or 'Zerodha'}'s figure for these legs now, with the hedge benefit. "
                           if plan["margin_source"] == "kite" else "Margin is the desk's estimate. ")
                          + "Zerodha's check at order time decides; a rejected leg unwinds the entry."]
                + ([self._capital_note(algo, plan["margin"])] if on_capital(algo) else [])}

    def _again_note(self, algo: dict) -> list[str]:
        """What entering again after the stoploss can cost in one day."""
        rule = self.play_of(algo).after_stop
        if not rule or not algo.get("max_loss"):
            return []
        worst = algo["max_loss"] * (rule["times"] + 1)
        return [f"Every entry has its own maximum loss: with {rule['times']} more after a stoploss, one day can lose about "
                f"₹{worst:,.0f}. The daily loss limit in Settings still stops new entries."]

    @staticmethod
    def _capital_note(algo: dict, margin: float) -> str:
        """What a % of capital stoploss and target come to at this margin, before the entry."""
        stop, goal = algo.get("stop_pct") or 0, targets(algo)[0]
        parts = [f"stoploss about −₹{stop / 100 * margin:,.0f}" if stop else "",
                 f"target about ₹{goal / 100 * margin:,.0f}" if goal else ""]
        said = " and ".join(x for x in parts if x)
        return (f"Capital deployed is the margin, about ₹{margin:,.0f} now" + (f": {said}" if said else "")
                + ". The rupee amounts are fixed once every leg has filled, with the bought legs' actual fill prices.")

    @classmethod
    def exit_checks(cls, algo: dict, legs: list[dict], rules_too: bool = True, capital: float | None = None) -> list[str]:
        """Plain warnings on how the exit rules meet at these leg prices (``price``, ``quantity``, ``mult``): a leg's
        own stoploss that comes before the maximum loss, a bought leg's rule that closes every leg, and a target the
        strategy can never reach (option selling makes at most what it can keep of the premium)."""
        out = []
        if algo["kind"] != "structure" or not legs:
            return out
        def rules_of(g):
            return cls.rules_of(algo, g) if rules_too else risk.NONE
        in_scope = [g for g in legs if cls._in_scope(algo, g) and rules_of(g).active]
        if algo.get("max_loss"):
            for g in in_scope:
                rules = rules_of(g)
                if not rules.stop_loss:
                    continue
                loss = rules.distance(g["price"], rules.stop_loss) * g["quantity"] * g.get("mult", 1)
                if loss < algo["max_loss"]:
                    out.append(f"The stoploss on the {'sold' if g['action'] < 0 else 'bought'} {g['tradingsymbol']} "
                               f"loses about ₹{loss:,.0f} on that leg at today's price: it comes before your "
                               f"₹{algo['max_loss']:,.0f} maximum loss.")
        sold = any(g["action"] < 0 and g["type"] != "FUT" for g in legs)
        if sold and any(g["action"] > 0 for g in in_scope):
            choice = algo.get("hedge_exit") or "all"
            out.append({"all": "A bought leg's own rule closes every leg while a sold leg is open, even when the trade "
                               "as a whole is in profit. Change this under “When a bought leg's own rule is hit”.",
                        "side": "A bought leg's own rule closes that leg and the sold legs of its type (bought back "
                                "first); the other side stays open.",
                        "hold": "A bought leg's own rule waits while it covers a sold leg; the maximum loss and the "
                                "whole position's rules still close everything."}[choice])
        if algo.get("rr") or (on_capital(algo) and capital and algo.get("target_pct")):
            options = [{"type": g["type"], "strike": g["strike"], "action": g["action"], "price": g["price"],
                        "quantity": g["quantity"] * g.get("mult", 1), "expiry": g.get("expiry")} for g in legs]
            best = optstrat.expiry_max_profit(options)
            goal_pct, goal_rs = targets(algo)
            premium = abs(sum(-g["action"] * g["price"] * g["quantity"] * g.get("mult", 1) for g in legs
                              if g["type"] != "FUT"))
            goal = goal_rs or goal_pct / 100 * (capital if on_capital(algo) and capital else premium)
            risk_rs = goal / algo["rr"] if algo.get("rr") else 0
            if best is not None and goal > best and not algo.get("rr"):
                out.append(f"The target of ₹{goal:,.0f} ({goal_pct:g}% of ₹{capital:,.0f} capital) can never be "
                           f"reached: at today's prices this strategy makes at most ₹{max(best, 0):,.0f}.")
            elif best is not None and goal > best:
                ratio = f"1:{best / risk_rs:.2f}" if risk_rs > 0 and best > 0 else "none"
                out.append(f"The 1:{algo['rr']:g} target of ₹{goal:,.0f} can never be reached: at today's prices this "
                           f"strategy makes at most ₹{max(best, 0):,.0f} (best possible risk:reward {ratio}). Lower "
                           f"the ratio, or the stoploss.")
        return out

    def margin_check(self, algo_id: str) -> dict:
        """The margin an algo's entry would need now and the funds it would be checked against, shown before it
        starts. Never raises for a plan that cannot be worked out: ``error`` says why."""
        with self._lock:
            algo = self.get(algo_id)
            out = {"id": algo_id, "mode": algo["mode"], "margin": None, "funds": None, "margin_source": None,
                   "hedge_benefit": None, "margin_note": None, "short": False, "error": None}
            direction = -1 if algo["kind"] == "futures" and algo["direction"] == "short" else 1
            try:
                plan = self.plan(algo, direction, exact=True)
            except AlgoError as exc:
                out["error"] = str(exc)
                return out
            funds = self._funds(algo)
            out.update(margin=plan["margin"], funds=funds, margin_source=plan["margin_source"],
                       hedge_benefit=plan["hedge_benefit"], margin_note=plan["margin_note"],
                       short=funds is not None and plan["margin"] > funds)
            return out

    # -- one step -------------------------------------------------------------------------------------------------

    def evaluate(self, algo_id: str, force: bool = False) -> dict:
        """Run one algo now. Returns what it did."""
        with self._lock:
            algo = self.get(algo_id)
            tail, reason = (algo["log"][-1] if algo["log"] else None), ""
            try:
                status, done = self._step(algo, force)
            except AlgoError as exc:
                reason = str(exc)
                self._log(algo, reason)
                status, done = f"Blocked: {reason.split('.')[0]}", False
            before = algo["status"]
            algo["status"] = status
            if status.startswith("Blocked") and status != before:
                # The reason logged by this run, said once; the status line alone when nothing new was logged.
                if not reason and algo["log"] and algo["log"][-1] is not tail:
                    reason = algo["log"][-1]["message"]
                self.desk.notifier.notify(f"F&O algo “{algo['name']}” is blocked", reason or status, "bad",
                                          key=f"fno-blocked:{algo['id']}:{status}")
            self._save()
            return {"status": status, "done": done, "algo": _copy(algo)}

    def _step(self, algo: dict, force: bool) -> tuple[str, bool]:
        now = self._now()
        today = now.strftime("%Y-%m-%d")
        live = algo["mode"] == "live"
        if live and not self.desk.kite.connected:
            return "Blocked: Kite not connected", False
        session = self._session_open(algo)
        book = algo["book"]
        if book and any(g["pending"] for g in book["legs"]):
            try:
                self._reconcile(algo)
            except KiteError as exc:
                why = "Kite needs a login" if exc.needs_login else str(exc)
                self._log(algo, f"Could not check the pending orders: {why}.")
                return f"Blocked: {why}", False
            if any(g["pending"] for g in book["legs"]):
                return "Running: waiting for fills", True
        if book and live and session:
            self._check_broker(algo)
        if not session:
            if book and same_day(algo) and book["phase"] != "closing":
                self._log(algo, "Legs still open after the close. An intraday algo carries nothing overnight; it closes "
                                "them at the next open. Check Kite.")
                return "Blocked: legs left open", False
            return "Running: market closed", True
        if book:
            stale = [g["tradingsymbol"] for g in book["legs"] if g["open_qty"] and g["expiry"] < today]
            if stale:
                raise AlgoError(f"{', '.join(stale)} expired while the desk was not running and were settled by the "
                                f"exchange. Stop the algo, check Kite, and clear its legs")
            if book["phase"] == "opening":
                return self._work_open(algo)
            if book["phase"] == "closing":
                return self._work_close(algo)
            return self._watch(algo)
        # Flat.
        if algo["exit_requested"]:
            algo.update(enabled=False, exit_requested=False)
            self._log(algo, "Flat after Exit: stopped.")
            return "Stopped", True
        if self._expiry_over(algo):
            self._expire(algo)
            return algo["status"], True
        again = self._again_due(algo, today)
        if self.desk.flattening(algo["mode"], today) or (algo["blocked_day"] == today and not again):
            return "Running: done for today", True
        if self.desk.settings.get("kill_switch"):
            return "Blocked: kill switch is on", False
        if self.gate() or (algo.get("hold_until") and today <= algo["hold_until"]):
            return "Running: new entries held", True
        if again:
            return self._enter_again(algo, again, now)
        direction = self._wanted(algo, force)
        if not direction:
            return "Running: flat", True
        held = self._entry_held(algo)
        if held:
            if algo.get("held_day") != today:
                algo["held_day"] = today
                self._log(algo, f"Entry waiting: {held}. Checking again until {self.entry_until(algo)}.")
            return f"Running: entry waiting, {held}", True
        if self.play_of(algo).move:
            return self._enter_on_move(algo, direction, today)
        return self._enter(algo, direction)

    # -- entering on a move of the combined premium, and entering again -----------------------------------------------

    def _enter_on_move(self, algo: dict, direction: int, today: str) -> tuple[str, bool]:
        """Pick the strikes at the entry time, then enter at them once their combined premium has moved enough."""
        move, armed = self.play_of(algo).move, algo.get("armed")
        if not armed or armed["day"] != today:
            legs = self.plan(algo, direction)["legs"]
            options = [g for g in legs if g["type"] != "FUT"]
            marks = self._marks([g["instrument"] for g in options])
            if not all(marks.get(g["instrument"]) for g in options):
                raise AlgoError(f"No live price for every leg. {self._price_error or 'Trying again'}.")
            start = legplay.combined([(g, marks[g["instrument"]]) for g in options])
            algo["armed"] = {"day": today, "start": round(start, 2), "strikes": [g["strike"] for g in legs],
                             "legs": [{k: g[k] for k in ("instrument", "action", "ratio", "type")} for g in options]}
            self._log(algo, f"Strikes picked: {', '.join(g['tradingsymbol'] for g in options)}. Combined premium "
                            f"₹{abs(start):,.2f}; entering when it reaches ₹{legplay.moved_level(move, abs(start)):,.2f}.")
            return "Running: waiting for the combined premium to move", True
        marks = self._marks([g["instrument"] for g in armed["legs"]])
        if not all(marks.get(g["instrument"]) for g in armed["legs"]):
            raise AlgoError(f"No live price for every leg waited on. {self._price_error or 'Trying again'}.")
        now = legplay.combined([(g, marks[g["instrument"]]) for g in armed["legs"]])
        if not legplay.move_reached(move, armed["start"], now):
            return (f"Running: waiting for the combined premium, ₹{abs(now):,.2f} against "
                    f"₹{legplay.moved_level(move, abs(armed['start'])):,.2f}"), True
        return self._enter(algo, direction, armed["strikes"])

    @staticmethod
    def _again_due(algo: dict, today: str) -> dict | None:
        """The re-entry of the whole position waiting for today, or None."""
        again = algo.get("again")
        return again.get("next") if again and again["day"] == today else None

    def _plan_again(self, algo: dict, book: dict) -> None:
        """After the whole position's stoploss or target: wait to enter it again, while its rule has entries left."""
        what, today = book.get("hit"), self._now().strftime("%Y-%m-%d")
        rule = self.play_of(algo).again(what) if what else None
        if not rule or algo["exit_requested"] or book["day"] != today:
            return
        again = algo.get("again")
        if not again or again["day"] != today:
            again = algo["again"] = {"day": today, "stop": 0, "target": 0, "next": None}
        if again[what] >= rule["times"]:
            return
        again[what] += 1
        strikes = None
        if rule["mode"] == "same":
            at = {g["index"]: g["strike"] for g in book["legs"] if g["index"] is not None}   # not legs added by hand
            strikes = [at.get(n) for n in range(max(at) + 1)]
        after = self._now() + timedelta(minutes=rule["wait"])
        again["next"] = {"after": after.strftime("%Y-%m-%d %H:%M:%S"), "what": what, "strikes": strikes,
                         "flip": bool(book.get("flip")) != (rule["mode"] == "opposite")}
        self._log(algo, f"Enters again {legplay.AGAIN_MODES[rule['mode']]}"
                        + (f" from {after:%H:%M}" if rule["wait"] else "")
                        + f" ({again[what]} of {rule['times']} after the {'stoploss' if what == 'stop' else 'target'}).")

    def _enter_again(self, algo: dict, again: dict, now) -> tuple[str, bool]:
        clock = now.strftime("%H:%M")
        if clock >= self.entry_until(algo) or not self.play_of(algo).may_reenter(clock):
            algo["again"]["next"] = None
            self._log(algo, "Not entered again: past the last time for a re-entry.")
            return "Running: done for today", True
        if now.strftime("%Y-%m-%d %H:%M:%S") < again["after"]:
            return f"Running: flat, enters again from {again['after'][11:16]}", True
        held = self._entry_held(algo)
        if held:
            return f"Running: re-entry waiting, {held}", True
        try:
            return self._enter(algo, 1, again["strikes"], again["flip"], again=again["what"])
        except AlgoError:
            if algo.get("last_entry_day") == now.strftime("%Y-%m-%d") and not algo["book"]:
                algo["again"]["next"] = None             # refused for money or prices: not tried all day
            raise

    VIX = "NSE:INDIA VIX"

    def _vix(self) -> float | None:
        """India VIX now, from the broker's live price; None when there is none."""
        value = self._prices([self.VIX]).get(self.VIX)
        return float(value) if value else None

    def _straddle(self, algo: dict, series: str) -> tuple[float | None, str]:
        """The at-the-money call plus put of one expiry choice (``optstrat.SERIES``), per unit, and that expiry."""
        u = algo["underlying"]
        expiry = self._series_dates(algo, {series})[series]
        if self._metal(algo):
            future = self._future(algo, after=expiry)
            name = f"{mcx.EXCHANGE}:{future['tradingsymbol']}" if future else None
        else:
            name = spot_name(u)
        spot = self._prices([name]).get(name) if name else None
        if not spot:
            return None, expiry
        chain = [c for c in self._options(algo) if c["expiry"] == expiry]
        strikes = sorted({c["strike"] for c in chain})
        if not strikes:
            return None, expiry
        atm = min(strikes, key=lambda k: abs(k - spot))
        pair = {c["type"]: f"{c['exchange']}:{c['tradingsymbol']}" for c in chain if c["strike"] == atm}
        if set(pair) != {"CE", "PE"}:
            return None, expiry
        marks = self._marks(list(pair.values()))
        if not all(marks.get(x) for x in pair.values()):
            return None, expiry
        return round(sum(marks[x] for x in pair.values()), 2), expiry

    def _entry_held(self, algo: dict) -> str | None:
        """Why the entry conditions (India VIX range, ATM call + put premium range) hold an entry back now."""
        rules = entryfilter.from_saved(algo.get("entry_filter"))
        if not rules.active:
            return None
        if rules.vix_entry:
            why = rules.vix_blocks_entry(self._vix())
            if why:
                return why
        if rules.premium:
            words = optstrat.SERIES[rules.premium_series].lower()
            try:
                premium, expiry = self._straddle(algo, rules.premium_series)
            except AlgoError as exc:
                return f"the premium check cannot run ({str(exc).rstrip('.')})"
            why = rules.premium_blocks_entry(premium, f"{words} ({_day(expiry)})")
            if why:
                return why
        return None

    def window_warning(self, algo: dict) -> str | None:
        """A warning when Settings' trade window would hold an entry back: the entry time of enter today, exit
        tomorrow or a positional algo, or a leg's own entry time."""
        cfg = self.desk.settings.all()
        if self._metal(algo) or not cfg.get("enforce_trade_window"):
            return None
        if algo.get("own_levels"):
            return (f"Note: Trade window ({cfg['trade_start']}-{cfg['trade_end']}) is enforced (Settings → Trading rules), so signals "
                    f"outside it are missed, while the backtest takes every one. Turn it off, or widen it to "
                    f"09:15-15:29, to match the backtest.")
        times = [algo["entry_time"]] if overnight(algo) or algo.get("schedule") == "positional" else []
        times += [g["entry_time"] for g in algo.get("legs") or [] if g.get("entry_time")]
        outside = sorted({t for t in times if not cfg["trade_start"] <= t < cfg["trade_end"]})
        if not outside:
            return None
        return (f"Note: Trade window ({cfg['trade_start']}-{cfg['trade_end']}) is enforced (Settings → Trading rules), so no entry is "
                f"made at {', '.join(outside)}. Widen the window, turn it off, or choose an entry time inside it.")

    @staticmethod
    def entry_until(algo: dict) -> str:
        """The time new entries stop: the exit time; for enter today, exit tomorrow the last entry time; for a
        positional algo whose exit time is not after its entry time (it leaves on a later day), the close."""
        if overnight(algo):
            return OVERNIGHT_LAST_ENTRY
        if algo.get("own_levels"):                       # its signal can come on any candle of the day
            return "15:29"
        if algo.get("schedule") == "positional" and algo["exit_time"] <= algo["entry_time"]:
            return MCX_LAST if algo.get("underlying") in mcx.METALS else "15:29"
        return algo["exit_time"]

    @staticmethod
    def _trading(day) -> bool:
        return market.is_trading_day(datetime(day.year, day.month, day.day, 12, tzinfo=market.IST))

    def _exit_expiries(self, algo: dict, day: str) -> dict[str, str]:
        """The expiry of each "Exit on" choice (``optstrat.EXIT_EXPIRIES``) for a position opened on ``day``: the listed
        ones after that day, which the exchange has already moved for holidays. For a day gone by, when earlier ones have
        dropped off the list, an index's are worked out from the calendar."""
        u, today = algo["underlying"], self._now().strftime("%Y-%m-%d")
        out: dict[str, str] = {}
        for kind in ("weekly", "monthly") if u in WEEKLY else ("monthly",):
            listed = [d for d in self._expiries({**algo, "expiry_kind": kind}) if d > day] if day >= today else []
            for series in optstrat.EXIT_EXPIRIES:
                of, n = optstrat.series_kind(series)
                if of != kind:
                    continue
                if day >= today:
                    if len(listed) > n:
                        out[series] = listed[n]
                elif u in INDICES:
                    moment = pd.Timestamp(day) + pd.Timedelta(days=1)
                    out[series] = optstrat.expiry_ahead_of(u, moment, kind, 0.0, n,
                                                           frozenset(market.HOLIDAYS)).strftime("%Y-%m-%d")
        return out

    def exit_day(self, algo: dict, book: dict) -> str | None:
        """The day a positional algo with an exit weekday or an exit expiry leaves on (YYYY-MM-DD), from the day its
        position opened; None without either. A day that turns out to be a holiday moves to the trading day before."""
        weekday, series = algo.get("exit_weekday"), algo.get("exit_expiry")
        if algo.get("schedule") != "positional" or not book.get("day") or (weekday is None and not series):
            return None
        if series:
            at = (book.get("exits") or self._exit_expiries(algo, book["day"])).get(series)
            return at and optstrat.days_before(datetime.strptime(at, "%Y-%m-%d").date(), algo["exit_days_before"],
                                               self._trading).isoformat()
        opened = datetime.strptime(book["day"], "%Y-%m-%d").date()
        return optstrat.exit_day(opened, int(weekday), self._trading).isoformat()

    def exit_plan(self, algo: dict, book: dict) -> dict | None:
        """The date and time a positional option position leaves by its exit day or its legs' expiry, whichever is
        first, and why: {"date", "time", "why", "text"}. None for other schedules."""
        if algo.get("schedule") != "positional" or algo["kind"] != "structure" or not book.get("near"):
            return None
        near, before = datetime.strptime(book["near"], "%Y-%m-%d").date(), self._own_before(algo)
        if self._metal(algo):                       # out before physical delivery, whatever the days before expiry say
            cutoff = near - timedelta(days=int(self.desk.settings.get("mcx_exit_days")))
            own, why = min(cutoff, optstrat.days_before(near, before, self._trading)), "delivery cut-off"
        else:
            own = optstrat.days_before(near, before, self._trading)
            why = f"{before} trading day{'' if before == 1 else 's'} before the legs' expiry" if before else \
                "the legs' expiry day"
        day, chosen = own.isoformat(), self.exit_day(algo, book)
        if chosen and chosen <= day:
            day = chosen
            why = (optstrat.exit_expiry_words(algo["exit_expiry"], algo["exit_days_before"]) if algo.get("exit_expiry")
                   else f"exit on {_WEEKDAYS[algo['exit_weekday']]}")
        words = datetime.strptime(day, "%Y-%m-%d").strftime("%a %d %b %Y")
        return {"date": day, "time": algo["exit_time"], "why": why, "text": f"{words}, {algo['exit_time']} ({why})"}

    def _no_holidays_note(self, algo: dict, plan: dict) -> str | None:
        """A warning when the exit is counted in trading days, or on a weekday, in a year whose holidays are not known."""
        leaving = self.exit_plan(algo, self._plan_book(plan))
        if not leaving or not (algo["exit_days_before"] or algo.get("exit_weekday") is not None):
            return None
        years = sorted({self._now().strftime("%Y"), leaving["date"][:4], plan["near"][:4]})
        unknown = [y for y in years if not any(d.startswith(y) for d in market.HOLIDAYS)]
        if not unknown:
            return None
        return (f"No exchange holidays are known for {' and '.join(unknown)}: the exit date counts every weekday as a trading "
                f"day. The desk reads NSE's list by itself; if it cannot, add the holidays in Settings.")

    def _plan_book(self, plan: dict) -> dict:
        return {"day": self._now().strftime("%Y-%m-%d"), "near": plan["near"], "exits": plan.get("exits")}

    def _exit_note(self, algo: dict, plan: dict) -> str | None:
        """A warning when the exit expiry chosen is no earlier than the legs' own expiry, so it closes nothing early:
        "second weekly" legs entered on an expiry day count that day's expiry as the first."""
        leave = self.exit_day(algo, self._plan_book(plan)) if algo.get("exit_expiry") else None
        if not leave or not plan["near"] or leave < plan["near"]:
            return None
        return (f"Entered today, the legs expire on {_day(plan['near'])} and {self.exit_words(algo)} is {_day(leave)}, so the "
                f"position is held until its own expiry day. On an expiry day the legs count that day's expiry as the "
                f"first one: to leave a week early every time, set Enter only if expiry is at least 1 day.")

    def _wanted(self, algo: dict, force: bool) -> int:
        """+1 (or -1 for a short future) when the algo should open now, else 0."""
        now = self._now()
        today, clock = now.strftime("%Y-%m-%d"), now.strftime("%H:%M")
        if not algo["entry_time"] <= clock < self.entry_until(algo) and not force:
            return 0
        if overnight(algo):
            if algo["last_entry_day"] == today or now.weekday() not in algo["weekdays"] or not self._dte_ok(algo, now):
                return 0
            return -1 if algo["kind"] == "futures" and algo.get("direction") == "short" else 1
        if algo["schedule"] in ("intraday", "positional"):
            if algo["last_entry_day"] == today or now.weekday() not in algo["weekdays"] or not self._dte_ok(algo, now):
                return 0
            return 1
        signal = self._signal(algo)
        if signal is None or not algo["ready"]:
            return 0
        if signal and algo.get("own_levels"):
            return self._own_entry(algo, signal)
        return signal

    # -- a strategy with its own stoploss and target price (``Strategy.levels``, desk/emaswing.py) -------------------

    def _own_entry(self, algo: dict, side: int) -> int:
        """``side`` when its trade may be opened now: once, while the candle that gave the signal is the newest finished
        one, as the backtest enters at the next candle's open; or again after moving to the next month's contract. Not
        when the index is already at or past the stoploss or the target."""
        last = algo["last_signal"]
        if algo.get("rolling") != last["since"] and (not last["fresh"] or algo.get("taken") == last["since"]):
            return 0
        name = spot_name(algo["underlying"])
        spot = self._prices([name]).get(name)
        if not spot:
            raise AlgoError(f"No live price for {algo['underlying']}. Log in to Kite: F&O algos take index prices from "
                            f"Kite, in paper mode too")
        if (spot - last["stop"]) * side <= 0 or (last["target"] - spot) * side <= 0:
            algo.update(taken=last["since"], rolling=None)
            self._log(algo, f"Signal not taken: {algo['underlying']} {spot:,.2f} is already past the stoploss "
                            f"{last['stop']:,.2f} or the target {last['target']:,.2f}.")
            return 0
        return side

    def _own_exit(self, algo: dict, prices: dict) -> tuple[str, str] | None:
        """The strategy's stoploss or target when the index has reached it: the reason and "stop" or "target"."""
        own, side, name = algo["book"]["levels"], algo["book"]["direction"], spot_name(algo["underlying"])
        spot = prices.get(name)
        if not spot:
            raise AlgoError(f"No live price for {algo['underlying']}; the strategy's stoploss cannot be watched. "
                            f"{self._price_error or 'Trying again'}")
        if (spot - own["stop"]) * side <= 0:
            return f"stoploss: {algo['underlying']} {spot:,.2f} against {own['stop']:,.2f}", "stop"
        if (own["target"] - spot) * side <= 0:
            return f"target: {algo['underlying']} {spot:,.2f} against {own['target']:,.2f}", "target"
        return None

    def _read_levels(self, algo: dict, strategy, bars: pd.DataFrame, today: str, bar: str) -> int:
        """The strategy's own trade after the newest finished candle: its side, stoploss, target and signal candle."""
        try:
            found = strategy.levels(bars, **strategy.resolve(algo["params"]))
        except ValueError as exc:
            raise AlgoError(f"Strategy error: {exc}") from None
        row, close = found.iloc[-1], round(float(bars["Close"].iloc[-1]), 2)
        side = int(row["side"])
        want = side if algo["direction"] == "both" or side == (1 if algo["direction"] == "long" else -1) else 0
        ended = [x for x in found["exit"].iloc[-10:] if x]
        algo["last_signal"] = {
            "day": today, "bar": bar, "want": want, "close": close, "fresh": bool(want and row["signal"]),
            "since": bars.index[int(row["since"])].strftime("%Y-%m-%d %H:%M") if want else None,
            "stop": round(float(row["stop"]), 2) if want else None,
            "target": round(float(row["target"]), 2) if want else None, "exit": ended[-1] if ended else None}
        algo["ready"] = True                             # it never joins a trade midway: see _own_entry
        if want:
            word = {1: "buy", -1: "sell"}[want]
            said = (f"{word} signal, stoploss {row['stop']:,.2f}, target {row['target']:,.2f}" if row["signal"] else
                    f"{word} trade of {algo['last_signal']['since']} still on")
        else:
            said = "no trade"
        self._log(algo, f"{bar} close {close:,.2f}: {said}.")
        return want

    def _dte_ok(self, algo: dict, now) -> bool:
        """Whether today is one of the algo's chosen days to expiry, counted in trading sessions to the nearest listed
        expiry of its kind (0 on expiry day), as the backtest counts them. Unknown expiries: no entry."""
        dte = algo.get("dte") or []
        if not dte or algo["kind"] != "structure":
            return True
        try:
            listed = self._expiries(algo)
        except Exception:       # noqa: BLE001 - no contract list (broker down): do not guess the day
            logger.warning("fno algo %s: no expiry list, days-to-expiry entry skipped", algo.get("id"))
            return False
        return bool(listed) and optstrat.dte_allowed(tuple(dte), self.sessions_to(listed[0], now))

    def _signal(self, algo: dict) -> int | None:
        """The signal: +1, -1 or 0. On day candles it is read once a day from the index's finished day candles; on
        intraday candles once a candle, from the newest finished one (the backtest acts on it at the next open)."""
        now = self._now()
        today = now.strftime("%Y-%m-%d")
        interval = algo.get("interval") or "1d"
        if interval != "1d":
            return self._intraday_signal(algo, now)
        if algo["last_signal"] and algo["last_signal"]["day"] == today:
            return algo["last_signal"]["want"]
        bars = self._day_bars(algo["underlying"])
        bars = bars[bars.index.normalize() < pd.Timestamp(today)]           # finished candles only
        if len(bars) < 30:
            raise AlgoError(f"Not enough {algo['underlying']} day candles for the strategy")
        return self._read_signal(algo, bars, today, bars.index[-1].strftime("%Y-%m-%d"))

    def _intraday_signal(self, algo: dict, now) -> int:
        minutes = data.INTERVALS[algo["interval"]]["minutes"]
        naive = now.replace(tzinfo=None)
        last = algo["last_signal"]
        if last and last.get("next") and naive < datetime.strptime(last["next"], "%Y-%m-%d %H:%M"):
            return last["want"]                                     # the next candle has not finished yet
        bars = self._intraday_bars(algo, naive)
        bars = bars[bars.index + pd.Timedelta(minutes=minutes) <= naive]   # drop the forming candle
        if len(bars) < 30:
            raise AlgoError(f"Not enough {algo['underlying']} {data.INTERVALS[algo['interval']]['label']} candles "
                            f"for the strategy")
        stamp = bars.index[-1]
        age = (naive - (stamp + pd.Timedelta(minutes=minutes))).total_seconds() / 60
        # Today's first candle finishes only after the open: until then yesterday's last one stands, as in the backtest.
        if stamp.normalize() == pd.Timestamp(naive.date()) and age > max(2 * minutes, 10):
            raise AlgoError(f"The newest finished {algo['underlying']} candle ({stamp:%H:%M}) is {age:.0f} minutes "
                            f"old. Not trading on stale data; Kite's historical data gives live candles")
        first_done = pd.Timestamp(naive.date()) + data.SESSION_OPEN + pd.Timedelta(minutes=minutes)
        if stamp.normalize() < pd.Timestamp(naive.date()) and naive >= first_done + pd.Timedelta(minutes=max(minutes, 10)):
            raise AlgoError(f"No {algo['underlying']} candle from today yet. Not trading on stale data; Kite's "
                            f"historical data gives live candles")
        bar = stamp.strftime("%Y-%m-%d %H:%M")
        if last and last.get("bar") == bar:
            return last["want"]
        want = self._read_signal(algo, bars, now.strftime("%Y-%m-%d"), bar)
        # Read again once the next candle has finished: today's first one, while the newest is from an earlier day.
        upcoming = (stamp + pd.Timedelta(minutes=2 * minutes) if stamp.normalize() == pd.Timestamp(naive.date())
                    else first_done)
        algo["last_signal"]["next"] = upcoming.strftime("%Y-%m-%d %H:%M")
        return want

    def _intraday_bars(self, algo: dict, naive) -> pd.DataFrame:
        """The index's intraday candles from Kite (a few days, or what the strategy needs), else Yahoo's (delayed)."""
        kite, interval, underlying = self.desk.kite, algo["interval"], algo["underlying"]
        if self.fetch is None and kite.connected and "get_historical_data" in kite.tools:
            need = 0
            with contextlib.suppress(ValueError, AttributeError):
                need = int(getattr(self.library.strategy(algo["strategy"]), "history_days", 0) or 0)
            days = data.live_kite_days(interval, data.live_bars_needed(algo.get("params")), need)
            with contextlib.suppress(KiteError, KeyError, ValueError, TypeError):
                frame = data.kite_frame(kite.candles(SPOT[underlying], interval, naive - timedelta(days=days), naive))
                if len(frame) >= 30:
                    return frame
        if underlying not in YAHOO_SPOT:
            raise AlgoError(f"{underlying} intraday candles come from Kite's historical data, which is not available")
        try:
            return data.candles(YAHOO_SPOT[underlying], interval, fetch=self.fetch, max_age=20)
        except data.NoData as exc:
            raise AlgoError(f"No intraday candles for {underlying}: {exc}") from None

    def _read_signal(self, algo: dict, bars: pd.DataFrame, today: str, bar: str) -> int:
        strategy = self.library.strategy(algo["strategy"])
        if strategy.levels is not None:
            return self._read_levels(algo, strategy, bars, today, bar)
        try:
            raw = strategy.signal(bars, algo["params"])
            two_sided = bool(raw.attrs.get("two_sided"))
            positions = raw.fillna(0).astype(int)
        except ValueError as exc:
            raise AlgoError(f"Strategy error: {exc}") from None
        long, started = int(positions.iloc[-1]) > 0, bool((positions > 0).any())
        short = int(positions.iloc[-1]) < 0
        bias = (algo.get("bias") or optstrat.STRUCTURES.get(algo["structure"], {}).get("bias")
                if algo["kind"] == "structure" else None)
        if algo["kind"] == "futures" and two_sided:      # the strategy's own Sell-short rules decide the shorts
            want = {"long": 1 if long else 0, "short": -1 if short else 0,
                    "both": 1 if long else (-1 if short else 0)}[algo["direction"]]
        elif algo["kind"] == "futures":
            want = {"long": 1 if long else 0, "short": -1 if not long and started else 0,
                    "both": 1 if long else (-1 if started else 0)}[algo["direction"]]
        elif two_sided:
            want = (1 if short else 0) if bias == "bear" else (1 if long else 0)
        elif bias == "bear":
            want = 1 if not long and started else 0          # a bearish structure is on while the strategy is flat
        else:
            want = 1 if long else 0
        previous = algo["last_signal"]["want"] if algo["last_signal"] else None
        if previous is not None and want != previous:
            algo["ready"] = True                             # a fresh signal: a new algo does not join a trend midway
        close = round(float(bars["Close"].iloc[-1]), 2)
        algo["last_signal"] = {"day": today, "bar": bar, "want": want, "close": close}
        self._log(algo, f"{algo['last_signal']['bar']} close {close:,.2f}: signal "
                        f"{ {1: 'on' if algo['kind'] == 'structure' else 'buy', -1: 'sell', 0: 'off'}[want] }"
                        + ("" if algo["ready"] or not want else "; waiting for a fresh signal rather than joining midway") + ".")
        return want

    def _day_bars(self, underlying: str) -> pd.DataFrame:
        kite = self.desk.kite
        if underlying in mcx.METALS:
            # Kite's continuous series for the near future: MCX gold in rupees. No other source fits (COMEX prices are
            # in dollars per ounce and leave out the rupee and the import duty).
            futures = self.derivatives.metal_futures(underlying)
            if not futures:
                raise AlgoError(f"No {underlying} futures contract is loaded. Refresh the contract list from Kite")
            if not (kite.connected and "get_historical_data" in kite.tools):
                raise AlgoError(f"{underlying} day candles come from Kite's historical data, which is not available")
            try:
                frame = data.kite_bars(kite, f"{mcx.EXCHANGE}:{futures[0]['tradingsymbol']}", "1d", self._now(), raw=True)
            except (KiteError, data.NoData, KeyError, ValueError) as exc:
                raise AlgoError(f"No {underlying} day candles from Kite: {exc}") from None
            return frame
        if self.fetch is None and kite.connected and "get_historical_data" in kite.tools:
            with contextlib.suppress(KiteError, data.NoData, KeyError, ValueError):
                frame = data.kite_bars(kite, SPOT[underlying], "1d", self._now(), raw=True)
                if len(frame) >= 30:
                    return frame
        if underlying not in YAHOO_SPOT:
            raise AlgoError(f"{underlying} day candles come from Kite's historical data, which is not available")
        try:
            return data.history(YAHOO_SPOT[underlying], fetch=self.fetch)
        except data.NoData as exc:
            raise AlgoError(f"No day candles for {underlying}: {exc}") from None

    # -- entering -------------------------------------------------------------------------------------------------

    def _enter(self, algo: dict, direction: int, strikes: list | None = None, flip: bool = False,
               again: str | None = None) -> tuple[str, bool]:
        cfg, window = self.desk.settings.all(), self._window(algo)
        if cfg["enforce_trade_window"] and not window["entries"]:
            return f"Running: waiting for the trade window ({window['trade_start']}-{window['trade_end']})", True
        try:
            plan = self.plan(algo, direction, exact=True, strikes=strikes, flip=flip)
        except ExpiryInsideExit as exc:
            today = self._now().strftime("%Y-%m-%d")
            if algo.get("last_entry_day") != today:
                algo["last_entry_day"] = today
                self._log(algo, str(exc))
            return "Running: no entry today, chosen expiry inside the exit rule", True
        clock = self._now().strftime("%H:%M")
        if again:                                # legs whose own time is over are left out of a re-entry
            plan["legs"] = [g for g in plan["legs"] if not (g.get("until") and clock >= g["until"])]
            if not plan["legs"]:
                algo["again"]["next"] = None
                return "Running: done for today", True
        # A leg with its own entry rule checks its prices when that rule lets it in.
        held = [g["price_held"] for g in plan["legs"] if g.get("price_held") and not g.get("enter")]
        if held:
            # A leg outside its entry prices: the entry waits, checked again each round up to the entry window's end.
            today = self._now().strftime("%Y-%m-%d")
            if algo.get("price_held_day") != today:
                algo["price_held_day"] = today
                self._log(algo, f"Entry waiting: {'; '.join(held)}. Checking again until {self.entry_until(algo)}.")
            return f"Running: entry waiting, {held[0]}", True
        problems = self.entry_problems(algo, plan)
        if problems:
            return self._wait_for_prices(algo, problems)
        algo.pop("guard_since", None)
        funds = self._funds(algo)
        if funds is None:
            raise AlgoError("Could not read your available funds from Kite")
        if plan["margin"] > funds:
            algo["last_entry_day"] = self._now().strftime("%Y-%m-%d")
            what = f"{plan.get('margin_owner') or 'Zerodha'}'s margin of" if plan["margin_source"] == "kite" else "Margin of about"
            raise AlgoError(f"{what} ₹{plan['margin']:,.0f} is more than the ₹{funds:,.0f} available. Entry skipped today")
        today = self._now().strftime("%Y-%m-%d")
        algo["last_entry_day"] = today
        algo["armed"] = None
        if algo.get("again"):
            algo["again"]["next"] = None
        for g in plan["legs"]:
            if g.get("enter") or (g.get("at") and clock < g["at"]):
                g["wait"] = True                 # its own entry time or rule is later: its strike is picked then
        algo["book"] = {"phase": "opening", "direction": direction, "opened": self._now().strftime("%Y-%m-%d %H:%M"),
                        "track": self._now().strftime("%Y-%m-%d %H:%M:%S"),
                        "day": today, "spot": round(plan["spot"], 2), "near": plan["near"], "far": plan["far"],
                        "exits": plan["exits"], "margin": plan["margin"], "legs": plan["legs"], "reason": None, "peak": 0.0,
                        "lots_open": algo["lots"], "steps_done": 0, "partials": [], "adds_done": 0, "adds": [],
                        "floor": None, **({"flip": True} if flip else {}), **({"again": again} if again else {})}
        if algo.get("own_levels"):
            signal = algo["last_signal"]
            algo["book"]["levels"] = {k: signal[k] for k in ("stop", "target", "since")}
            algo.update(taken=signal["since"], rolling=None)
        legs = ", ".join(f"{'+' if g['action'] > 0 else '−'}{g['quantity']} {g['tradingsymbol']} @ "
                         f"{(g['ask'] if g['action'] > 0 else g['bid']) or g['ltp']:,.2f}" for g in plan["legs"]
                         if not g.get("wait")) or "no leg yet"
        later = [f"{'buy' if g['action'] > 0 else 'sell'} {g['type']} "
                 + (legplay.enter_words(g["enter"]).replace("enters ", "") if g.get("enter") else f"at {g['at']}")
                 for g in plan["legs"] if g.get("wait")]
        if later:
            legs += f"; later: {', '.join(later)}"
        margin = (f"{plan.get('margin_owner') or 'Zerodha'}'s margin ₹{plan['margin']:,.0f}" if plan["margin_source"] == "kite"
                  else f"Margin about ₹{plan['margin']:,.0f} (estimate)")
        self._log(algo, f"Entering at {algo['underlying']} {plan['spot']:,.2f}: {legs}. {margin}.")
        leaving = self.exit_plan(algo, algo["book"])
        if leaving:
            self._log(algo, f"Exits {leaving['text']}, unless a stoploss, target or other exit rule comes first.")
        return self._work_open(algo)

    def entry_problems(self, algo: dict, plan: dict) -> list[str]:
        """Why the prices in ``plan`` are not good enough to enter on; empty when they are. With Kite's quotes: every
        leg has buyers and sellers, a fresh quote and a narrow gap between them; options are priced in strike order
        (at the middle of bid and ask); and the gap does not start the trade too far down. Without quotes (a Kite server
        that gives none) the strike order is checked on the last prices."""
        legs, quotes = plan["legs"], plan.get("quotes") or {}
        if not quotes and "get_quotes" in self.desk.kite.tools:
            return [f"no bid and ask for the legs: {self._quote_error or 'Kite gave no quotes'}"]
        if quotes:
            out = quotecheck.quote_problems(legs, quotes, self._now(), float(algo.get("max_spread_pct") or 5.0))
            if out:
                return out
            price = {g["instrument"]: quotecheck.mid(quotes[g["instrument"]]) for g in legs}
        else:
            price = {g["instrument"]: g["ltp"] for g in legs}
        out = quotecheck.strike_problems(legs, price)
        share = float(algo.get("spread_cost_pct", 25.0) or 0)
        if quotes and not out and share and algo.get("max_loss"):
            cost = quotecheck.spread_cost(legs, quotes)
            if cost > algo["max_loss"] * share / 100:
                out.append(f"the gap between buyers and sellers starts the trade about ₹{cost:,.0f} down, more than "
                           f"{share:g}% of the ₹{algo['max_loss']:,.0f} maximum loss")
        return out

    def _wait_for_prices(self, algo: dict, problems: list[str]) -> tuple[str, bool]:
        """Hold the entry while the prices are bad; skip it for the day when they stay bad."""
        now = self._now()
        today, why = now.strftime("%Y-%m-%d"), "; ".join(problems[:3])
        since = algo.get("guard_since")
        if not since or since[:10] != today:
            since = algo["guard_since"] = now.strftime("%Y-%m-%d %H:%M:%S")
            self._log(algo, f"Entry held, prices not safe to trade on: {why}. Checking again for "
                            f"{quotecheck.GUARD_WAIT_MIN} minutes.")
        first = datetime.strptime(since, "%Y-%m-%d %H:%M:%S").replace(tzinfo=market.IST)
        if now - first >= timedelta(minutes=quotecheck.GUARD_WAIT_MIN):
            algo["blocked_day"] = today
            algo.pop("guard_since", None)
            if algo.get("again"):
                algo["again"]["next"] = None
            text = f"Entry skipped today: prices stayed unsafe for {quotecheck.GUARD_WAIT_MIN} minutes ({why})."
            self._log(algo, text)
            self.desk.notifier.notify(f"F&O algo “{algo['name']}”: entry skipped", text, "warn")
            return "Running: done for today", True
        return f"Running: entry held, {problems[0]}", True

    def _work_open(self, algo: dict) -> tuple[str, bool]:
        book = algo["book"]
        adding = book.get("adding")
        if self._now().strftime("%H:%M") >= self.entry_until(algo):
            if adding:
                return self._give_up_add(algo, "not filled by the exit time")
            return self._begin_close(algo, "entry not complete by the exit time", block=True)
        for group in ([g for g in book["legs"] if g["action"] > 0 and not g.get("wait")],
                      [g for g in book["legs"] if g["action"] < 0 and not g.get("wait")]):
            todo = [g for g in group if g["open_qty"] < g["quantity"]]
            if not todo:
                continue
            for leg in todo:
                if leg["pending"]:
                    continue
                if leg["tries"] >= ENTRY_TRIES:
                    if adding:
                        return self._give_up_add(algo, f"{leg['tradingsymbol']} did not fill after {ENTRY_TRIES} tries")
                    return self._begin_close(algo, f"{leg['tradingsymbol']} did not fill after {ENTRY_TRIES} tries; "
                                                   f"entry given up", block=True)
                try:
                    self._send(algo, leg, "BUY" if leg["action"] > 0 else "SELL", leg["quantity"] - leg["open_qty"], "open")
                except OrderRejected as exc:
                    if adding:
                        return self._give_up_add(algo, f"{leg['tradingsymbol']} refused ({exc})")
                    return self._begin_close(algo, f"{leg['tradingsymbol']} refused ({exc}); entry given up", block=True)
            if any(g["pending"] or g["open_qty"] < g["quantity"] for g in group):
                return "Running: entering, waiting for fills", True        # the sells wait for every hedge
        book["phase"] = "open"
        if adding:
            return self._added(algo)
        for g in book["legs"]:
            if not g.get("wait"):
                g.setdefault("first", g["avg"])      # profit levels are measured from the first entry
        book.setdefault("net_open", round(self._net_entry(book), 2))   # the % stoploss and target are of this
        if "capital" not in book:
            book["capital"] = round(self._capital(book), 0)                # ...or of this, with pct_of capital
        if all(g.get("wait") for g in book["legs"]):
            self._log(algo, "Every leg waits for its own entry.")
            return self._watch(algo)
        self._log(algo, f"Entered: every leg filled. Premium {'received' if self._net_entry(book) > 0 else 'paid'} "
                        f"₹{abs(self._net_entry(book)):,.0f}." + self._capital_words(algo))
        if algo["kind"] == "structure" and (algo.get("rr") or (on_capital(algo) and algo.get("target_pct"))):
            for warning in self.exit_checks(algo, [{**g, "price": g["avg"]} for g in book["legs"]], rules_too=False,
                                            capital=book.get("capital")):
                if "can never be reached" in warning:
                    self._log(algo, warning.replace("today's prices", "the entry prices"))
                    self.desk.notifier.notify(f"F&O algo “{algo['name']}”: target out of reach",
                                              warning.replace("today's prices", "the entry prices"), "warn")
        self.desk.notifier.notify(f"F&O algo “{algo['name']}” entered", f"{self._describe(algo)} · {algo['mode']}", "good")
        return self._watch(algo)

    @staticmethod
    def _pct_base(algo: dict) -> float:
        """What an option strategy's % stoploss and target are of: the premium received or paid at the first entry,
        or the margin when that is nil (as in the backtest); with ``pct_of`` capital, the capital the entry deployed
        (``_capital``, fixed once every leg filled, plus adds)."""
        book = algo["book"]
        if on_capital(algo):
            return book.get("capital") or book.get("margin") or 0.0
        net = book.get("net_open")
        if net is None:
            net = FnoAlgoEngine._net_entry(book)
        return abs(net) or (book.get("margin_first") or book.get("margin") or 0.0)

    @classmethod
    def pct_risk(cls, algo: dict) -> float:
        """The loss in rupees the % stoploss plans for the first entry (0 without one)."""
        book, pct = algo["book"], algo.get("stop_pct") or 0
        if not pct or not book:
            return 0.0
        if algo["kind"] == "futures":
            g = book["legs"][0]
            return pct / 100 * (g.get("first") or g["avg"]) * algo["lots"] * g["lot_size"] * g.get("mult", 1)
        return pct / 100 * cls._pct_base(algo)

    def _pct_exit(self, algo: dict, prices: dict) -> str | None:
        """The whole position's % stoploss or target, when reached. A future's is a move of its price from the first
        entry; an option strategy's is its profit and loss before charges (legs closed plus open ones) against the
        premium at entry, as the backtest counts it."""
        stop, goal = algo.get("stop_pct") or 0, targets(algo)[0]
        if not (stop or goal):
            return None
        book = algo["book"]
        if algo["kind"] == "futures":
            g = next((x for x in book["legs"] if x["open_qty"]), None)
            if g is None or not prices.get(g["instrument"]):
                return None
            start = g.get("first") or g["avg"]
            move = (prices[g["instrument"]] - start) / start * 100 * (1 if g["action"] > 0 else -1)
            if stop and move <= -stop:
                return f"stoploss: the future moved {move:+.2f}% from {start:,.2f} against {stop:g}%"
            if goal and move >= goal:
                return f"target{rr_word(algo)}: the future moved {move:+.2f}% from {start:,.2f}"
            return None
        base = self._pct_base(algo)
        if not base:
            return None
        gross = 0.0
        for g in book["legs"]:
            gross += g["realized"]
            if g["open_qty"]:
                last = prices.get(g["instrument"])
                if not last:
                    return None
                gross += (last - g["avg"]) * g["open_qty"] * g.get("mult", 1) * (1 if g["action"] > 0 else -1)
        share = gross / base * 100
        of = f"capital ₹{base:,.0f}" if on_capital(algo) else "the premium"
        if stop and share <= -stop:
            return f"stoploss: {share:+.1f}% of {of} (₹{gross:,.0f}) against {stop:g}%"
        if goal and share >= goal:
            return f"target{rr_word(algo)}: {share:+.1f}% of {of} (₹{gross:,.0f})"
        return None

    @staticmethod
    def _capital(book: dict) -> float:
        """The capital an entry deployed, worked out once every leg has filled: the margin blocked for the legs
        (Zerodha's figure, or the desk's estimate, at the prices just before the orders) with each bought option's
        premium moved from that price to its actual fill, so slippage counts."""
        slip = sum((g["avg"] - g["ltp"]) * g["quantity"] * g.get("mult", 1) for g in book["legs"]
                   if g["action"] > 0 and g["type"] != "FUT" and not g.get("wait") and g.get("ltp") and g.get("avg"))
        return max((book.get("margin") or 0.0) + slip, 0.0)

    @classmethod
    def _capital_words(cls, algo: dict) -> str:
        """The rupee stoploss and target that a % of capital comes to, for the log (empty when not on capital)."""
        if not on_capital(algo) or not algo.get("book"):
            return ""
        base = cls._pct_base(algo)
        stop, goal = algo.get("stop_pct") or 0, targets(algo)[0]
        parts = [f"stoploss −₹{stop / 100 * base:,.0f} ({stop:g}%)" if stop else "",
                 f"target ₹{goal / 100 * base:,.0f} ({goal:g}%)" if goal else ""]
        parts = [x for x in parts if x]
        return f" Capital deployed ₹{base:,.0f}" + (f": {', '.join(parts)}." if parts else ".")

    @staticmethod
    def _net_entry(book: dict) -> float:
        return sum(-g["action"] * g["avg"] * g["quantity"] * g.get("mult", 1) for g in book["legs"] if g["type"] != "FUT")

    # -- holding --------------------------------------------------------------------------------------------------

    def mtm(self, algo: dict, prices: dict | None = None) -> float | None:
        """The open position's profit and loss in rupees, with charges paid so far. None without prices."""
        book = algo["book"]
        if not book:
            return None
        prices = prices if prices is not None else self._prices([g["instrument"] for g in book["legs"] if g["open_qty"]])
        total = 0.0
        for g in book["legs"]:
            total += g["realized"] - g["charges"]
            if g["open_qty"]:
                last = prices.get(g["instrument"])
                if not last:
                    return None
                total += (last - g["avg"]) * g["open_qty"] * g.get("mult", 1) * (1 if g["action"] > 0 else -1)
        return total

    def _watch(self, algo: dict) -> tuple[str, bool]:
        book, now = algo["book"], self._now()
        today = now.strftime("%Y-%m-%d")
        if algo["exit_requested"]:
            return self._begin_close(algo, "Exit pressed", block=True)
        if same_day(algo) and self.desk.flattening(algo["mode"], today):
            # Positional algos hold through the daily loss limit, like delivery holdings; the kill switch stops entries.
            return self._begin_close(algo, "daily loss limit", block=True)
        if same_day(algo) and book["day"] != today:
            return self._begin_close(algo, "carried overnight (the desk was not running at the exit time)", block=False)
        if same_day(algo) and now.strftime("%H:%M") >= algo["exit_time"]:
            # Before the prices: an intraday position is closed at its exit time even when Kite gives no price now.
            return self._begin_close(algo, f"exit time {algo['exit_time']}", block=False, ready=True)
        if overnight(algo) and book["day"] < today:
            late = self.sessions_between(book["day"], today) > 1
            if late or now.strftime("%H:%M") >= algo["exit_time"]:
                # The next trading day's exit time; or at once when the desk missed it (held more than one night).
                why = (f"next-day exit at {algo['exit_time']}" if not late else
                       f"held since {book['day']}: the desk was not running at the next day's exit time")
                return self._begin_close(algo, why, block=False)
        leave = self.exit_day(algo, book)
        if leave and (today > leave or (today == leave and now.strftime("%H:%M") >= algo["exit_time"])):
            what = (optstrat.exit_expiry_words(algo["exit_expiry"], algo["exit_days_before"]) if algo.get("exit_expiry")
                    else _WEEKDAYS[algo["exit_weekday"]])
            return self._begin_close(algo, f"exit day: {what} {algo['exit_time']}"
                                     + ("" if today == leave else f" (due {leave}; the desk was not running then)"),
                                     block=True)
        rules = entryfilter.from_saved(algo.get("entry_filter"))
        if rules.vix_exit:
            vix = self._vix()
            why = rules.vix_closes(vix)
            if why:
                return self._begin_close(algo, why, block=True)
            if vix is None:
                self._log(algo, "No India VIX price from the broker: the close-all India VIX rule is not checked "
                                "until one comes.")
        timed = self._timed_legs(algo, now)
        if timed:
            return timed
        open_legs = [g for g in book["legs"] if g["open_qty"]]
        underlying = self._breakeven_price_name(algo)
        prices = self._marks([g["instrument"] for g in open_legs] + ([underlying] if underlying else [])
                             + ([spot_name(algo["underlying"])] if book.get("levels") else [])
                             + self._shadow_names(book))
        for g in open_legs:
            if prices.get(g["instrument"]):
                g["seen"] = prices[g["instrument"]]          # the last price seen, for a paper square-off without one
        pnl = self.mtm(algo, prices)
        self._track(algo, pnl, prices, underlying)
        if underlying and prices.get(underlying):
            try:
                self._breakeven_alerts(algo, prices, prices[underlying], pnl)
            except Exception:  # noqa: BLE001 - an alert must never stand between a position and its stoploss
                logger.exception("breakeven alerts of %s failed", algo["name"])
        if pnl is None:
            missing = [g["tradingsymbol"] for g in open_legs if not prices.get(g["instrument"])]
            why = self._price_error or "Kite did not return these contracts; trying again"
            raise AlgoError(f"No live price for {', '.join(missing)}; the maximum loss cannot be watched. {why}")
        book["pnl"], book["peak"] = round(pnl, 2), max(book.get("peak", 0.0), pnl)
        self._follow_shadow(algo, prices)
        if algo["max_loss"] and pnl <= -algo["max_loss"]:
            return self._begin_close(algo, f"maximum loss: ₹{pnl:,.0f} against ₹{algo['max_loss']:,.0f}", block=True,
                                     hit="stop")
        if book.get("floor") is not None and pnl <= book["floor"]:
            return self._begin_close(algo, f"stoploss moved after {book.get('floor_from') or 'adding'}: ₹{pnl:,.0f} against ₹{book['floor']:,.0f}",
                                     block=True, hit="stop")
        lock = risk.ProfitLock(**algo["lock"]) if algo.get("lock") else risk.NO_LOCK
        if lock.per == "slot":
            slotted = self._slot_locks(algo, lock, prices)
            if slotted:
                return slotted
        elif lock.active:
            locked = lock.level(book["peak"])
            if locked is not None and pnl <= locked:
                return self._begin_close(algo, f"profit lock: ₹{pnl:,.0f} after a best of ₹{book['peak']:,.0f} "
                                               f"(₹{locked:,.0f} locked)", block=True)
        goal = targets(algo)[1]
        if goal and pnl >= goal:
            return self._begin_close(algo, f"target{rr_word(algo)}: ₹{pnl:,.0f}", block=True, hit="target")
        pct = self._pct_exit(algo, prices)
        if pct:
            return self._begin_close(algo, pct, block=True, hit="stop" if pct.startswith("stoploss") else "target")
        if book.get("levels"):
            reached = self._own_exit(algo, prices)
            if reached:
                # The next signal may be traded the same day, as in the backtest.
                return self._begin_close(algo, reached[0], block=False, ready=True, hit=reached[1])
        due = sorted({g["expiry"] for g in open_legs if self._exit_due(algo, g["expiry"])})
        if due:
            roll = algo["schedule"] == "signal"
            if book.get("levels"):
                algo["rolling"] = book["levels"]["since"]        # the same trade goes on in the next contract
            why = f"expiry {due[0]}" + (": rolls to the next expiry" if roll else "")
            # A positional index structure opens again on a later day (the next chosen weekday), as the backtest does;
            # a signal algo rolls at once, and an MCX one closed at the delivery cut-off may open the next contract.
            block = algo["schedule"] == "positional" and not self._metal(algo)
            return self._begin_close(algo, why, block=block, ready=roll)
        if algo["schedule"] == "signal":
            want = self._signal(algo)
            if book.get("levels") and (want != book["direction"]
                                       or algo["last_signal"].get("since") != book["levels"]["since"]):
                why = algo["last_signal"].get("exit") or "signal changed"
                return self._begin_close(algo, f"{why} on the {algo['last_signal']['bar']} candle", block=False, ready=True)
            if want != book["direction"]:
                return self._begin_close(algo, "signal changed", block=False, ready=True)
        for g in book["legs"]:
            if g["closing"] and not self._left(g) and not g["pending"]:
                g["closing"] = False              # its close has filled (a live order settles after the send)
                g.pop("close_to", None)
        if book.get("adjusting"):
            return self._work_adjust(algo)            # after every rule that closes the whole position
        if not any(g["closing"] for g in book["legs"]) and not book.get("adjustments"):
            stepped = self._profit_steps(algo, prices)
            if stepped:
                return stepped
            added = self._scale_in(algo, prices)
            if added:
                return added
        if self.leg_rules(algo).active or any(g.get("exits") for g in book["legs"]):
            play = self.play_of(algo)
            hedged = any(g["action"] < 0 and g["type"] != "FUT" for g in book["legs"])
            for g in open_legs:
                rules = self.rules_of(algo, g)
                ruled = self._in_scope(algo, g) and rules.active
                if g["closing"] or g["pending"] or g.get("late") or not (ruled or g.get("cost")):
                    continue
                rules = rules if ruled else risk.NONE
                last, side = prices[g["instrument"]], 1 if g["action"] > 0 else -1
                g["best"] = (max if side > 0 else min)(g.get("best") or g["avg"], last)
                stop, kind, goal = rules.levels(g["avg"], g["best"], side)
                if g.get("cost"):
                    stop, kind = legplay.cost_stop(stop, kind, g["avg"], side)
                hit = ("stop" if stop is not None and (last - stop) * side <= 0 else
                       "target" if goal is not None and (last - goal) * side >= 0 else None)
                if not hit:
                    continue
                word = kind if hit == "stop" else "target"
                level = stop if hit == "stop" else goal
                what = (f"{word} on {'bought' if side > 0 else 'sold'} leg {g['tradingsymbol']}: {last:,.2f} against "
                        f"{level:,.2f} (entry {g['avg']:,.2f})")
                if play.on_leg_close == "all" and not (side > 0 and (algo.get("hedge_exit") or "all") == "hold" and any(
                        x["action"] < 0 and x["open_qty"] and x["type"] == g["type"] for x in book["legs"])):
                    return self._begin_close(algo, f"{what}; one leg closes every leg", block=True)
                choice = algo.get("hedge_exit") or "all"
                covered = [x for x in book["legs"] if x is not g and x["action"] < 0 and x["open_qty"]
                           and x["type"] == g["type"] and not x["closing"]]
                if side > 0 and choice == "all" and hedged \
                        and any(x["action"] < 0 and x["open_qty"] for x in book["legs"] if x is not g):
                    # A bought leg covers a sold one: it is never closed alone, or the sold leg would be left uncovered.
                    return self._begin_close(algo, f"{what}; it covers a sold leg, so every leg is closed", block=True)
                if side > 0 and choice == "hold" and covered:
                    # Your choice: its own rule waits while it covers a sold leg (the whole position's rules still run).
                    key = f"{g['tradingsymbol']}:{hit}"
                    if g.get("held_note") != key:
                        g["held_note"] = key
                        self._log(algo, f"{what[:1].upper()}{what[1:]}. Kept open: it covers the sold "
                                        f"{', '.join(x['tradingsymbol'] for x in covered)}; its rule applies once it no "
                                        f"longer does.")
                    continue
                paired = side > 0 and choice == "side" and bool(covered)
                g["closing"], g["stopped"] = True, hit == "stop"
                if not paired and (hit == "target" or kind == "stoploss"):
                    self._rearm(g, rules, hit == "target", now)
                if paired:
                    # Your choice: its side closes, the sold legs it covers bought back first, then it is sold.
                    for x in covered:
                        x["closing"], x["tries"] = True, 0
                        x.pop("close_to", None)
                        x.pop("rearm", None)
                    self._log(algo, f"{what[:1].upper()}{what[1:]}. Closing its side: buying back "
                                    f"{', '.join(x['tradingsymbol'] for x in covered)} first, then selling it; the "
                                    f"other legs stay.")
                    self._others_to_cost(algo, g, play)
                    continue
                self._log(algo, f"{what[:1].upper()}{what[1:]}. {'Buying it back' if side < 0 else 'Selling it'}; "
                                f"the other legs stay." + (" It can re-enter." if g.get("rearm") else ""))
                self._others_to_cost(algo, g, play)
        if any(g["closing"] and self._left(g) for g in book["legs"]):
            return self._work_close(algo)
        waiting = self._reentries(algo, prices, now)
        if waiting:
            return waiting
        if not any(g["open_qty"] or g["pending"] or g.get("rearm") or g.get("wait")
                   or (g.get("reentry") and g["open_qty"] < g["quantity"]) for g in book["legs"]):
            return self._begin_close(algo, "every leg has exited on its own rules", block=True)
        return f"Running: open, P&L {'−' if pnl < 0 else ''}₹{abs(pnl):,.0f}", True

    # -- the P&L line (algopnl) -----------------------------------------------------------------------------------

    @staticmethod
    def track_key(book: dict | None) -> str | None:
        """Names one trade of the algo on its P&L line (a position opened before the line existed: its entry time)."""
        return (book.get("track") or book["opened"]) if book else None

    def _chart_price_name(self, algo: dict) -> str | None:
        """The price drawn beside the P&L when the breakeven alerts do not already read one."""
        if not self._metal(algo):
            return spot_name(algo["underlying"])
        return next((g["instrument"] for g in algo["book"]["legs"] if g["type"] == "FUT" and g["open_qty"]), None)

    def _track(self, algo: dict, pnl: float | None, prices: dict, name: str | None = None) -> None:
        """One point of the trade's P&L line, at most one a minute. ``name``: the price already read to draw beside it."""
        book, source = algo["book"], f"fno:{algo['id']}"
        if not self.pnl_log or pnl is None or not any(g["avg"] for g in book["legs"]):   # every leg still waits
            return
        key = self.track_key(book)
        if not self.pnl_log.due(source, key):
            return
        name = name or self._chart_price_name(algo)
        price = prices.get(name) if name else None
        if name and not price:
            with contextlib.suppress(Exception):               # the line does without it; the position's rules must run
                price = self.desk.last_price(name)[0]
        self.pnl_log.record(source, key, pnl, price, book["opened"])

    def _track_end(self, algo: dict, pnl: float | None, reason: str) -> None:
        if self.pnl_log:
            self.pnl_log.finish(f"fno:{algo['id']}", self.track_key(algo["book"]), pnl, reason)

    def track_stopped(self, mode: str, price_of) -> None:
        """Keep the P&L line of stopped algos that still hold legs: no check of theirs runs to record it."""
        with self._lock:
            for algo in self._algos.values():
                book = algo["book"]
                if self.pnl_log and algo["mode"] == mode and (algo["enabled"] or book) and self._session_open(algo):
                    self.pnl_log.ran(f"fno:{algo['id']}", mode, algo["lots"])
                if not book or algo["enabled"] or algo["exit_requested"] or algo["mode"] != mode or not self._session_open(algo):
                    continue
                prices = {g["instrument"]: price_of(g["instrument"]) for g in book["legs"] if g["open_qty"]}
                self._track(algo, self.mtm(algo, prices), prices)

    # -- breakeven alerts -----------------------------------------------------------------------------------------

    def _breakeven_price_name(self, algo: dict) -> str | None:
        """The instrument whose price is watched against the breakevens; None when the alerts are off."""
        if algo["kind"] != "structure" or not algo.get("be_alert"):
            return None
        if not self._metal(algo):
            return spot_name(algo["underlying"])
        near = breakeven.horizon(algo["book"]["legs"])       # an MCX option is on a future, not on spot
        future = next((c for c in self.derivatives.metal_futures(algo["underlying"]) if near and c["expiry"] >= near), None)
        return f"{mcx.EXCHANGE}:{future['tradingsymbol']}" if future else None

    def _breakeven_alerts(self, algo: dict, prices: dict, spot: float, pnl: float | None) -> None:
        """Work out the breakevens once every order has filled, again after a leg closes or is added, and alert when
        the price nears or reaches one. What was sent is kept in the book, so a restart repeats nothing."""
        book, now = algo["book"], self._now()
        legs = book["legs"]
        if book.get("adjusting") or any(g["pending"] or g["closing"] or g.get("late") for g in legs):
            return
        held, state = breakeven.signature(legs), book.get("breakevens")
        if not held:
            return
        guess, fresh = breakeven.estimated(legs), state is None or state["legs"] != held
        near = algo.get("be_near") or breakeven.default_near(algo["underlying"], spot, algo["underlying"] in INDICES)
        if fresh or guess:
            points = breakeven.find(legs, prices, spot, now, mcx.CLOSE_SUMMER if self._metal(algo) else EXPIRY_CLOSE)
            if points is None and fresh:
                self._log(algo, "The breakevens cannot be worked out from the prices now; trying again.")
                return
            if points is not None:                       # else the last ones stand until the prices return
                same = breakeven.carry(state["points"], points, within=near if fresh else None) if state else None
                book["breakevens"] = {"legs": held, "expiry": breakeven.horizon(legs), "estimate": guess,
                                      "points": breakeven.arm(points, spot) if same is None else same,
                                      "sent": state["sent"] if state else []}
                if fresh and same is None:
                    self._say_breakevens(algo, book["breakevens"], spot, near, changed=state is not None)
                state = book["breakevens"]
        for kind, p in breakeven.track(state["points"], spot, near):
            if breakeven.repeated(state["sent"], kind, p, near, now):
                continue
            level, at_expiry = f"{p['level']:,.2f}", f"if held to expiry ({_day(state['expiry'])})"
            word = "about " if state["estimate"] else ""
            if kind == "near":
                title = f"F&O algo “{algo['name']}” is near a breakeven"
                body = (f"{algo['underlying']} {spot:,.2f} is {abs(spot - p['level']):,.2f} points from the breakeven at "
                        f"{word}{level}. {'Below' if p['loss_below'] else 'Above'} it the position loses {at_expiry}.")
                tone = "info" if breakeven.in_loss(p) else "warn"
            else:
                lost = breakeven.in_loss(p)
                title = f"F&O algo “{algo['name']}” reached a breakeven"
                body = (f"{algo['underlying']} {spot:,.2f} has reached the breakeven at {word}{level}. "
                        + (f"Exactly on it the position neither gains nor loses {at_expiry}." if spot == p["level"] else
                           f"From here the position is {'losing' if lost else 'in profit'} {at_expiry}."))
                tone = "warn" if lost else "good"
            if pnl is not None:
                body += f" P&L now {'−' if pnl < 0 else ''}₹{abs(pnl):,.0f}."
            self._log(algo, body)
            self.desk.notifier.notify(title, f"{body} · {algo['mode']}", tone)

    def _say_breakevens(self, algo: dict, state: dict, spot: float, near: float, changed: bool) -> None:
        """Log and send the breakevens the alerts are set on, after the entry and when the legs change them."""
        points = state["points"]
        if not points:
            self._log(algo, "This position has no breakeven at expiry within 50% of the price; no breakeven alerts.")
            return
        levels = " and ".join(f"{p['level']:,.2f}" for p in points)
        body = (f"{levels} at expiry ({_day(state['expiry'])}). "
                f"{algo['underlying']} is {spot:,.2f} now. You get an alert within {near:g} points of a breakeven and on reaching it.")
        if state["estimate"]:
            body += " Estimates: a leg on a later expiry makes them move with volatility."
        if any(breakeven.in_loss(p) for p in points):
            body += " At this price the position loses if held to expiry."
        later = sorted(g["at"] for g in algo["book"]["legs"] if g.get("wait") and g.get("at") and not g.get("enter"))
        if later:
            body += f" They are worked out again when the leg due at {later[0]} enters."
        self._log(algo, f"Breakevens: {body}")
        self.desk.notifier.notify(f"F&O algo “{algo['name']}”: breakevens {'changed' if changed else 'set'}",
                                  f"{body} · {algo['mode']}", "info")

    # -- booking profit in steps ----------------------------------------------------------------------------------

    @staticmethod
    def _left(g: dict) -> int:
        """How much of a closing leg is still to close: all of it, or down to ``close_to`` for a profit step."""
        return max(g["open_qty"] - g.get("close_to", 0), 0)

    @staticmethod
    def step_profit(algo: dict, steps: scaleout.Steps, prices: dict) -> float | None:
        """The open position's profit in the steps' unit: an option strategy's per lot (₹, or % of the open legs'
        premium; the margin when that is nil), a future's move (% or points). None without a price."""
        book = algo["book"]
        legs = [g for g in book["legs"] if g["open_qty"]]
        if not legs or any(not prices.get(g["instrument"]) for g in legs):
            return None
        first = lambda g: g.get("first") or g["avg"]  # noqa: E731 - levels are measured from the first entry
        if algo["kind"] == "futures":
            g = legs[0]
            move = (prices[g["instrument"]] - first(g)) * (1 if g["action"] > 0 else -1)
            return move / first(g) * 100 if steps.unit == "pct" else move
        pnl = sum((prices[g["instrument"]] - first(g)) * (1 if g["action"] > 0 else -1) * g["ratio"] * g["lot_size"]
                  * g.get("mult", 1) for g in legs)
        if steps.unit == "rs":
            return pnl
        base = abs(sum(-g["action"] * g["ratio"] * first(g) * g["lot_size"] * g.get("mult", 1)
                       for g in legs if g["type"] != "FUT"))
        base = base or (book.get("margin") or 0) / max(book.get("lots_open", algo["lots"]), 1)
        return pnl / base * 100 if base else None

    def _profit_steps(self, algo: dict, prices: dict) -> tuple[str, bool] | None:
        """Close the next step's lots once the profit reaches its level, or what is left once the profit falls back
        to the stoploss a step moved. None when neither is due."""
        steps = scaleout.of(algo.get("steps"))
        if not steps.active:
            return None
        book = algo["book"]
        done, lots_open = book.get("steps_done", 0), book.get("lots_open", algo["lots"])
        profit = self.step_profit(algo, steps, prices)
        if profit is None:
            return None
        shown = (f"₹{profit:,.0f} a lot" if steps.unit == "rs" else f"{profit:+.1f}%" if steps.unit == "pct"
                 else f"{profit:+,.2f} points")
        moved = steps.lock(done)
        if moved is not None and profit <= moved:
            return self._begin_close(algo, f"{steps.lock_name(done)} (profit {shown})", block=True)
        if done >= len(steps.levels) or profit < steps.levels[done]:
            return None
        n = steps.lots()[done]
        book["steps_done"] = done + 1
        why = f"profit step {done + 1} (profit {shown})"
        if n >= lots_open:
            return self._begin_close(algo, why, block=True)
        for g in book["legs"]:
            cut = n * g["ratio"] * g["lot_size"]
            g["quantity"] = max(g["quantity"] - cut, 0)          # a re-entry of this leg opens the smaller size
            if g["open_qty"]:
                g["close_to"], g["closing"], g["tries"] = max(g["open_qty"] - cut, 0), True, 0
        book["lots_open"] = lots_open - n
        book.setdefault("partials", []).append({"time": self._now().strftime("%Y-%m-%d %H:%M"), "lots": n,
                                                "why": why, "lots_left": book["lots_open"]})
        self._log(algo, f"{why[:1].upper()}{why[1:]}: closing {n} of {lots_open} lots of every leg, sold legs first; "
                        f"{book['lots_open']} lot{'s' if book['lots_open'] != 1 else ''} stay open.")
        self.desk.notifier.notify(f"F&O algo “{algo['name']}” booked profit on {n} lot{'s' if n != 1 else ''}",
                                  f"{why} · {book['lots_open']} left · {algo['mode']}", "good")
        return self._work_close(algo)

    # -- adding to winners ----------------------------------------------------------------------------------------

    def _add_blocked(self, algo: dict) -> str | None:
        """Why no add can be made now, or None."""
        book, now = algo["book"], self._now()
        if book.get("steps_done"):
            return "a profit step has been booked"
        if any(g["closing"] or g["pending"] or g.get("rearm") or g.get("reentry") or g.get("stopped")
               or g["open_qty"] < g["quantity"] for g in book["legs"]):
            return "a leg is closing, stopped or entering again"
        if self.desk.settings.get("kill_switch"):
            return "the kill switch is on"
        if self.gate() or (algo.get("hold_until") and now.strftime("%Y-%m-%d") <= algo["hold_until"]):
            return "new entries are held"
        if self.desk.flattening(algo["mode"], now.strftime("%Y-%m-%d")):
            return "the daily loss limit was hit"
        if overnight(algo) and book["day"] != now.strftime("%Y-%m-%d"):
            return "the position is from an earlier day and closes at its exit time"
        if not algo["entry_time"] <= now.strftime("%H:%M") < self.entry_until(algo):
            return "outside the entry and exit times"
        window = self._window(algo)
        if self.desk.settings.get("enforce_trade_window") and not window["entries"]:
            return f"outside the trade window ({window['trade_start']}-{window['trade_end']})"
        return None

    def _add_margin(self, algo: dict, legs: list[tuple[dict, int]], prices: dict) -> tuple[float, str]:
        """The margin of the legs an add opens (``(leg, quantity)``): Zerodha's basket figure, else an estimate."""
        kite = self.desk.kite
        if not margin_why_not(kite):
            product = "MIS" if same_day(algo) else "NRML"
            with contextlib.suppress(MarginUnavailable):
                got = zerodha_basket(kite, [{"exchange": g["exchange"], "tradingsymbol": g["tradingsymbol"],
                                             "side": "BUY" if g["action"] > 0 else "SELL", "quantity": q,
                                             "price": prices[g["instrument"]]} for g, q in legs], product=product)
                return float(got["total"]), f"{got.get('owner') or 'Zerodha'}'s margin"
        book = algo["book"]
        if all(g["action"] > 0 and g["type"] != "FUT" for g, _ in legs):          # bought options: the premium
            return sum(prices[g["instrument"]] * q * g.get("mult", 1) for g, q in legs), "premium"
        lots = sum(q // (g["ratio"] * g["lot_size"]) for g, q in legs[:1])
        return (book.get("margin") or 0) * lots / max(book.get("lots_open", algo["lots"]), 1), "margin of about"

    def _skip_add(self, algo: dict, why: str) -> None:
        self._log(algo, why)
        self.desk.notifier.notify(f"F&O algo “{algo['name']}” skipped an add", why, "warn",
                                  key=f"fno-add-skipped:{algo['id']}:{why[:40]}")

    def _scale_in(self, algo: dict, prices: dict) -> tuple[str, bool] | None:
        """Start the next add once the profit has reached its level. None when no add is due."""
        adds = scalein.of(algo.get("adds"))
        book = algo["book"]
        if not adds.active or book["phase"] != "open":
            return None
        legs = [g for g in book["legs"] if g["open_qty"]]
        if adds.scope == "leg":
            due = []
            for g in legs:
                done = g.get("adds_done", 0)
                if g["action"] < 0 or g["type"] == "FUT" or done >= len(adds.levels) or not prices.get(g["instrument"]):
                    continue
                start = g.get("first") or g["avg"]
                gain = ((prices[g["instrument"]] - start) / start * 100 if adds.unit == "pct" else
                        (prices[g["instrument"]] - start) * g["lot_size"] * g.get("mult", 1))
                if gain >= adds.levels[done]:
                    due.append((g, gain))
            if not due:
                return None
            g, gain = due[0]
            done, shown = g.get("adds_done", 0), (f"{gain:+.1f}%" if adds.unit == "pct" else f"₹{gain:,.0f} a lot")
            what = f"add {done + 1} to the bought {g['tradingsymbol']} (up {shown})"
        else:
            done = book.get("adds_done", 0)
            if done >= len(adds.levels):
                return None
            profit = self.step_profit(algo, adds, prices)
            if profit is None or not adds.due(profit, done):
                return None
            shown = (f"₹{abs(profit):,.0f} a lot" if adds.unit == "rs" else f"{profit:+.1f}%" if adds.unit == "pct"
                     else f"{profit:+,.2f} points")
            what = (f"average down {done + 1} (loss {shown})" if adds.down else f"add {done + 1} (profit {shown})")
            g = None
        blocked = self._add_blocked(algo)
        if blocked:
            self._log(algo, f"{what[:1].upper()}{what[1:]}: held back, {blocked}.")
            return None
        n = adds.lots()[done]
        if g is not None:
            g["adds_done"] = done + 1
            orders = [(g, n * g["lot_size"])]
        else:
            book["adds_done"] = done + 1
            orders = [(x, n * x["ratio"] * x["lot_size"]) for x in book["legs"]]
        need, source = self._add_margin(algo, orders, prices)
        funds = self._funds(algo)
        if funds is not None and algo["mode"] == "paper":
            funds -= book.get("margin") or 0                    # the paper book does not block this algo's own margin
        if funds is None:
            self._skip_add(algo, f"{what[:1].upper()}{what[1:]} skipped: could not read your funds from Kite.")
            return None
        if need > funds:
            self._skip_add(algo, f"{what[:1].upper()}{what[1:]} skipped: {source} ₹{need:,.0f} is more than the "
                                 f"₹{max(funds, 0):,.0f} available.")
            return None
        for leg, quantity in orders:
            leg["quantity"] += quantity
            leg["tries"] = 0
        book["adding"] = {"lots": n, "what": what, "margin": round(need, 0), "leg": g["tradingsymbol"] if g else None,
                          "before": [x["open_qty"] for x in book["legs"]]}
        book["phase"] = "opening"
        self._log(algo, f"{what[:1].upper()}{what[1:]}: adding {n} lot{'s' if n != 1 else ''}"
                        + (f" of {g['tradingsymbol']}" if g else " of every leg, bought legs first")
                        + f". {source[:1].upper()}{source[1:]} ₹{need:,.0f}.")
        return self._work_open(algo)

    def _added(self, algo: dict) -> tuple[str, bool]:
        """Every order of an add has filled: count it and move the stoploss of the whole position."""
        book = algo["book"]
        adding = book.pop("adding")
        if not adding["leg"]:
            book["lots_open"] = book.get("lots_open", algo["lots"]) + adding["lots"]
        book["margin"] = (book.get("margin") or 0) + adding["margin"]
        adds = scalein.of(algo.get("adds"))
        # The loss the first entry planned: the larger of the maximum loss and the % stoploss's, as the backtest has it.
        book["floor"] = scalein.floor_after(max(algo["max_loss"], self.pct_risk(algo)), adds.stop_after)
        if "capital" in book:            # after the floor: that is the first entry's planned loss
            book["capital"] = round(book["capital"] + adding["margin"], 0)
        book.setdefault("adds", []).append({"time": self._now().strftime("%Y-%m-%d %H:%M"), "lots": adding["lots"],
                                            "why": adding["what"], **({"leg": adding["leg"]} if adding["leg"] else {})})
        floor = (f"closes if the P&L falls to −₹{-book['floor']:,.0f} (the maximum loss)" if book["floor"] < 0
                 else "closes if the P&L falls back to ₹0")
        self._log(algo, f"Added {adding['lots']} lot{'s' if adding['lots'] != 1 else ''}"
                        + (f" of {adding['leg']}" if adding["leg"] else " of every leg") + f": the whole position now {floor}.")
        self.desk.notifier.notify(f"F&O algo “{algo['name']}” added {adding['lots']} lot{'s' if adding['lots'] != 1 else ''}",
                                  f"{adding['what']} · {algo['mode']}", "warn" if adds.down else "good")
        return self._watch(algo)

    def _give_up_add(self, algo: dict, why: str) -> tuple[str, bool]:
        """An add that cannot complete: keep what filled (bought legs fill first, so nothing is left unhedged), send
        nothing more, and carry on with the position."""
        book = algo["book"]
        adding = book.pop("adding")
        for g, before in zip(book["legs"], adding["before"], strict=False):
            g["quantity"] = g["open_qty"]
            g["tries"] = 0
            if g["open_qty"] > before:
                self._log(algo, f"Kept {g['open_qty'] - before} more of {g['tradingsymbol']} from the add that "
                                f"did not complete; it closes with the position.")
        book["phase"] = "open"
        self._log(algo, f"{adding['what'][:1].upper()}{adding['what'][1:]} given up: {why}.")
        self.desk.notifier.notify(f"F&O algo “{algo['name']}” gave up an add", why, "warn")
        return self._watch(algo)

    @staticmethod
    def leg_rules(algo: dict) -> risk.ExitRules:
        """Each leg's own exit rules. An algo saved before them has a % stoploss on each sold leg."""
        if algo.get("leg_exits"):
            return risk.ExitRules(**algo["leg_exits"])
        return risk.ExitRules(unit="pct", stop_loss=algo.get("leg_sl_pct") or 0.0)

    @classmethod
    def rules_of(cls, algo: dict, g: dict) -> risk.ExitRules:
        """A leg's exit rules: its own (set on the leg) when it has them, else the rules shared by every leg."""
        if g.get("exits"):
            return risk.ExitRules(**g["exits"])
        return cls.leg_rules(algo)

    @staticmethod
    def _in_scope(algo: dict, g: dict) -> bool:
        if g.get("exits"):
            return g["type"] != "FUT"                   # its own rules, whichever side it is
        scope = algo.get("leg_scope") or "sold"
        return g["type"] != "FUT" and (scope == "all" or (g["action"] < 0) == (scope == "sold"))

    @staticmethod
    def _rearm(g: dict, rules: risk.ExitRules, target: bool, now) -> None:
        """Let a leg closed by its stoploss (or ``target``) enter again, while its rules have re-entries left."""
        key = "targets_left" if target else "reentries_left"
        left = g.get(key, rules.target_reentry if target else rules.reentry)
        if left <= 0:
            return
        wait = rules.target_wait if target else rules.reentry_wait
        g["rearm"] = {"price": g["avg"], "left": left, "key": key, "of": rules.target_reentry if target else rules.reentry,
                      "mode": rules.target_mode if target else rules.reentry_mode,
                      "after": (now + timedelta(minutes=wait)).strftime("%Y-%m-%d %H:%M:%S")}

    def _others_to_cost(self, algo: dict, g: dict, play: legplay.Play) -> None:
        """Leg ``g`` hit its stoploss or target: the other open legs' stoploss moves to their entry price."""
        if not play.others_cost:
            return
        legs, moved = algo["book"]["legs"], []
        for x in legs:
            if x is g or not x["open_qty"] or x["closing"] or x.get("cost") or x["type"] == "FUT" \
                    or legplay.covers(x, legs, lambda y: y["open_qty"] and not y["closing"]):
                continue
            if play.others_cost == "all" or (self._in_scope(algo, x) and self.rules_of(algo, x).stop_loss):
                x["cost"] = True
                moved.append(x["tradingsymbol"])
        if moved:
            self._log(algo, f"Stoploss of {', '.join(moved)} moved to the entry price.")

    def _slot_locks(self, algo: dict, lock: risk.ProfitLock, prices: dict) -> tuple[str, bool] | None:
        """Lock profit for each leg time slot: the legs sharing their own times count on their own (realised plus
        open, after charges), and only they close when it falls to the locked level. Whole-day legs (no own times,
        such as the hedges) are left out and stay open."""
        book = algo["book"]
        peaks, done = book.setdefault("slot_peak", {}), book.setdefault("slot_done", [])
        slots: dict = {}
        for g in book["legs"]:
            key = risk.slot_of(g)
            if key is not None and not g.get("wait") and (g["open_qty"] or g["realized"] or g["charges"]):
                slots.setdefault(key, []).append(g)
        closing = []
        sells = any(g["action"] < 0 for g in book["legs"])
        for key, group in slots.items():
            if key in done or not any(g["open_qty"] or g.get("rearm") for g in group):
                continue
            if sells and all(g["action"] > 0 for g in group):
                continue                     # hedges with their own times: not a slot of their own, they stay open
            if any(g["open_qty"] and not prices.get(g["instrument"]) for g in group):
                continue
            net = sum(g["realized"] - g["charges"] for g in group) + sum(
                (prices[g["instrument"]] - g["avg"]) * g["open_qty"] * g.get("mult", 1) * (1 if g["action"] > 0 else -1)
                for g in group if g["open_qty"])
            peaks[key] = max(peaks.get(key, 0.0), net)
            locked = lock.level(peaks[key])
            if locked is None or net > locked:
                continue
            done.append(key)
            for g in group:
                g.pop("rearm", None)
                g["timed_out"] = True                         # no re-entry, no second close at its exit time
                if g["open_qty"] and not g["closing"]:
                    g["closing"], g["tries"] = True, 0
                    g.pop("close_to", None)
                    closing.append(g["tradingsymbol"])
            self._log(algo, f"Profit lock on the {key.strip('-')} legs: ₹{net:,.0f} after a best of ₹{peaks[key]:,.0f} "
                            f"(₹{locked:,.0f} locked). Closing {', '.join(closing) or 'nothing more'}; the other legs stay.")
        if closing:
            return self._work_close(algo)
        return None

    def _timed_legs(self, algo: dict, now) -> tuple[str, bool] | None:
        """Legs with their own times. A waiting leg whose entry time has come is opened at the strike its rule picks
        now (bought legs before sold ones; a leg that cannot enter closes the position, so a sale is never left
        without the hedge planned for it). A leg past its own exit time is closed; the others stay."""
        book, clock = algo["book"], now.strftime("%H:%M")
        for g in book["legs"]:
            if g.get("late") and not g["pending"]:
                if g["open_qty"] >= g["quantity"]:
                    g.pop("late")
                    g.setdefault("first", g["avg"])
                    if g["type"] != "FUT":
                        book["net_open"] = round(book.get("net_open", 0.0)
                                                 - g["action"] * g["avg"] * g["quantity"] * g.get("mult", 1), 2)
                    self._log(algo, f"{g['tradingsymbol']} entered at its own time: {g['open_qty']} at {g['avg']:,.2f}.")
                elif g["tries"] >= ENTRY_TRIES:
                    return self._begin_close(algo, f"{g['tradingsymbol']} did not fill at its own entry time after "
                                                   f"{ENTRY_TRIES} tries", block=True)
                else:
                    try:
                        self._send(algo, g, "BUY" if g["action"] > 0 else "SELL", g["quantity"] - g["open_qty"], "open")
                    except OrderRejected as exc:
                        return self._begin_close(algo, f"{g['tradingsymbol']} refused at its own entry time ({exc})",
                                                 block=True)
        due = sorted([g for g in book["legs"] if g.get("wait") and (
            self._let_in(algo, g, clock) if g.get("enter") else clock >= g["at"])], key=lambda g: g["action"] < 0)
        if due and self.desk.settings.get("enforce_trade_window"):
            window = self._window(algo)
            if not window["entries"]:
                for g in due:                       # Settings' trade window holds new entries, a leg's too
                    if not g.get("window_noted"):
                        g["window_noted"] = True
                        self._log(algo, f"The {g['type']} leg due now waits for the trade window "
                                        f"({window['trade_start']}-{window['trade_end']}) in Settings.")
                due = []
        if due and any(g.get("late") for g in book["legs"]):
            return "Running: a leg is entering at its own time, waiting for the fill", True
        for g in due:
            if g["action"] < 0 and any(x.get("late") for x in book["legs"]):
                return "Running: a hedge is entering at its own time, waiting for the fill", True
            if g.get("until") and clock >= g["until"]:
                g["wait"] = False
                self._log(algo, f"The {g['type']} leg's own times ({g['at']}-{g['until']}) went by while the desk was "
                                f"not watching; it is not entered.")
                continue
            when = f"entering on its own rule ({legplay.enter_words(g['enter'])})" if g.get("enter") else f"due at {g['at']}"
            try:
                if g.get("enter") and not (g["enter"]["kind"] == "range" and g["enter"]["of"] == "index"):
                    fresh = {"price_held": self._price_held(g)}      # the very option whose price was watched
                else:
                    fresh = self.plan(algo, book["direction"], flip=bool(book.get("flip")))["legs"][g["index"]]
            except (AlgoError, IndexError, KeyError) as exc:
                return self._begin_close(algo, f"the leg {when} cannot be priced now ({exc})", block=True)
            if fresh.get("price_held"):
                if g.get("price_noted") != fresh["price_held"][:40]:
                    g["price_noted"] = fresh["price_held"][:40]
                    self._log(algo, f"The {g['type']} leg {when} waits: {fresh['price_held']}.")
                continue                            # outside its entry prices: it waits, up to its own exit time
            for key in ("mult", "exchange", "tradingsymbol", "instrument", "strike", "expiry", "lot_size", "freeze",
                        "tick"):
                if key in fresh:
                    g[key] = fresh[key]
            g.update(wait=False, late=True, tries=0, open_qty=0, avg=0.0)
            self._log(algo, f"{'Leg entry rule met' if g.get('enter') else 'Leg entry time ' + g['at']}: {'buying' if g['action'] > 0 else 'selling'} "
                            f"{g['quantity']} {g['tradingsymbol']}.")
            try:
                self._send(algo, g, "BUY" if g["action"] > 0 else "SELL", g["quantity"], "open")
            except OrderRejected as exc:
                return self._begin_close(algo, f"{g['tradingsymbol']} refused at its own entry time ({exc})", block=True)
            if g["pending"]:
                return "Running: a leg is entering at its own time, waiting for the fill", True
            g.pop("late")
            g.setdefault("first", g["avg"])
            if g["type"] != "FUT":
                book["net_open"] = round(book.get("net_open", 0.0)
                                         - g["action"] * g["avg"] * g["quantity"] * g.get("mult", 1), 2)
        closing = []
        for g in book["legs"]:
            if g.get("until") and clock >= g["until"] and not g.get("timed_out"):
                g["timed_out"] = True
                g.pop("rearm", None)
                g["wait"] = False
                if g["open_qty"] and not g["closing"]:
                    g["closing"], g["tries"] = True, 0
                    g.pop("close_to", None)
                    closing.append(g["tradingsymbol"])
        if closing:
            self._log(algo, f"Leg exit time: closing {', '.join(closing)}; the other legs stay.")
            return self._work_close(algo)
        return None

    def _price_held(self, g: dict) -> str | None:
        """Why a leg's entry price range keeps it out now: the ask when buying, the bid when selling."""
        name = g["instrument"]
        quote = self._quotes([name]).get(name)
        return optstrat.price_blocks(g, quotecheck.fill_price(quote, "BUY" if g["action"] > 0 else "SELL")
                                     or self._prices([name]).get(name))

    def _let_in(self, algo: dict, g: dict, clock: str) -> bool:
        """Follow a leg that waits for a range breakout or a price move: whether its price is through its level now."""
        book, e = algo["book"], g["enter"]
        start = g.get("at") or algo["entry_time"]
        if clock < start or (g.get("until") and clock >= g["until"]):
            return False
        on_index = e["kind"] == "range" and e["of"] == "index"
        if "seen_range" not in g:
            if g.get("at") and not on_index:                       # its strike is the one its rule picks at its own time
                try:
                    fresh = self.plan(algo, book["direction"], flip=bool(book.get("flip")))["legs"][g["index"]]
                except (AlgoError, IndexError, KeyError) as exc:
                    self._log(algo, f"The {g['type']} leg's strike cannot be picked yet: {exc}")
                    return False
                for key in ("mult", "exchange", "tradingsymbol", "instrument", "strike", "expiry", "lot_size", "freeze",
                            "tick"):
                    if key in fresh:
                        g[key] = fresh[key]
            g["seen_range"] = {}
        name = g["instrument"]
        if on_index:
            future = self._future(algo, after=book["near"]) if self._metal(algo) else None
            name = f"{mcx.EXCHANGE}:{future['tradingsymbol']}" if future else spot_name(algo["underlying"])
        last = self._marks([name]).get(name) if not on_index else self._prices([name]).get(name)
        if not last:
            return False
        seen = g["seen_range"]
        if e["kind"] == "range" and clock >= e["until"] and not seen.get("done"):
            seen["done"] = True
            self._read_range(algo, g, name, start)
        return legplay.watch(e, seen, clock, last, last, last) is not None

    def _read_range(self, algo: dict, g: dict, name: str, start: str) -> None:
        """The range's high and low from the broker's 1-minute candles, which see every price between two checks; what
        the checks saw stands when there are none. Said once in the log."""
        seen, kite, day = g["seen_range"], self.desk.kite, self._now().strftime("%Y-%m-%d")
        source = "the prices seen at each check"
        if kite.connected and "get_historical_data" in kite.tools:
            with contextlib.suppress(Exception):
                first, end = (datetime.strptime(f"{day} {t}", "%Y-%m-%d %H:%M") for t in (start, g["enter"]["until"]))
                frame = data.kite_frame(kite.candles(name, "1m", first, end))
                frame = frame[(frame.index >= first) & (frame.index < end)]
                if len(frame):
                    seen.update(high=float(frame["High"].max()), low=float(frame["Low"].min()))
                    source = "1-minute candles"
        if "high" in seen:
            self._log(algo, f"Range {start}-{g['enter']['until']} of {name.split(':')[-1]}: low {seen['low']:,.2f}, high "
                            f"{seen['high']:,.2f} ({source}).")
        else:
            self._log(algo, f"No prices were seen from {start} to {g['enter']['until']}: the {g['type']} leg has no range to "
                            f"break and is not entered.")

    def _reentries(self, algo: dict, prices: dict, now) -> tuple[str, bool] | None:
        """Open again a leg that hit its stoploss, when its rule says so; and keep working a re-entry order."""
        book = algo["book"]
        allowed = self.play_of(algo).may_reenter(now.strftime("%H:%M"))
        if same_day(algo) and now.strftime("%H:%M") >= algo["exit_time"]:
            return None
        for g in [x for x in book["legs"] if x.get("reentry") and x["open_qty"] < x["quantity"] and not x["pending"]]:
            if g["tries"] >= ENTRY_TRIES:
                g["reentry"] = False
                self._log(algo, f"Re-entry on {g['tradingsymbol']} did not fill after {ENTRY_TRIES} tries; given up.")
                continue
            try:
                self._send(algo, g, "BUY" if g["action"] > 0 else "SELL", g["quantity"] - g["open_qty"], "open")
            except OrderRejected as exc:
                g["reentry"] = False
                self._log(algo, f"Re-entry on {g['tradingsymbol']} refused ({exc}).")
        for g in [x for x in book["legs"] if x.get("rearm") and not x["open_qty"] and not x["pending"]]:
            rearm = g["rearm"]
            if not allowed or (g.get("until") and now.strftime("%H:%M") >= g["until"]):
                g["rearm"] = None                         # past the leg's own exit time, or the last re-entry: none
                continue
            rules, target = self.rules_of(algo, g), rearm.get("key") == "targets_left"
            mode = rearm.get("mode") or rules.reentry_mode       # a leg stopped before these fields were kept
            if rearm.get("after") and now.strftime("%Y-%m-%d %H:%M:%S") < rearm["after"]:
                continue
            if mode == "at_once":
                try:
                    fresh = dict(self.plan(algo, book["direction"], flip=bool(book.get("flip")))["legs"][g["index"]])
                except (AlgoError, IndexError, KeyError) as exc:
                    self._log(algo, f"Re-entry on {g['tradingsymbol']} not possible: {exc}")
                    g["rearm"] = None
                    continue
                fresh.pop("ltp", None)
            else:
                last = prices.get(g["instrument"]) or self._prices([g["instrument"]]).get(g["instrument"])
                back = 1 if (g["action"] > 0) != target else -1      # after a stoploss it must recover, after a target fall back
                if not last or (mode == "back_to_entry" and (last - rearm["price"]) * back < 0):
                    continue                                    # not back at the earlier entry price yet
                fresh = {k: g[k] for k in ("mult", "exchange", "tradingsymbol", "instrument", "type", "strike", "expiry",
                                           "series", "action", "ratio", "lot_size", "quantity", "freeze", "tick", "index",
                                           "at", "until", "filled", "exits")
                         if k in g}
            g["rearm"] = None
            fresh.pop("price_held", None)
            fresh.update(open_qty=0, avg=0.0, realized=0.0, charges=0.0, pending=[], tries=0, closing=False,
                         stopped=False, reentry=True, best=None)
            for key, total in (("reentries_left", rules.reentry), ("targets_left", rules.target_reentry)):
                fresh[key] = g.get(key, total)
            fresh[rearm.get("key") or "reentries_left"] = rearm["left"] - 1
            of = rearm.get("of") or rules.reentry
            book["legs"].append(fresh)
            self._log(algo, f"Re-entry {of - rearm['left'] + 1} of {of}{' after the target' if target else ''}: "
                            f"{'buying' if fresh['action'] > 0 else 'selling'} {fresh['tradingsymbol']} again.")
            try:
                self._send(algo, fresh, "BUY" if fresh["action"] > 0 else "SELL", fresh["quantity"], "open")
            except OrderRejected as exc:
                fresh["reentry"] = False
                self._log(algo, f"Re-entry on {fresh['tradingsymbol']} refused ({exc}).")
        if any(x.get("reentry") and x["pending"] for x in book["legs"]):
            return "Running: re-entering a leg, waiting for the fill", True
        return None

    # -- exiting --------------------------------------------------------------------------------------------------

    def _begin_close(self, algo: dict, reason: str, block: bool, ready: bool = False,
                     hit: str | None = None) -> tuple[str, bool]:
        """Close every leg. ``hit``: "stop" or "target" when the whole position's own stoploss or target did it, the only
        closes the position may be entered again after."""
        book = algo["book"]
        book["phase"], book["reason"], book["hit"] = "closing", reason, hit
        if book.get("adjusting"):
            self._settle_adjust(algo, reason)
        for g in book["legs"]:
            g["closing"], g["tries"], g["wait"] = True, 0, False
            g.pop("close_to", None)
            g.pop("rearm", None)
        if block and not (overnight(algo) and book.get("day") != self._now().strftime("%Y-%m-%d")):
            # (Enter today, exit tomorrow: a stoploss on the morning after does not stop that evening's new entry.)
            algo["blocked_day"] = self._now().strftime("%Y-%m-%d")
        if algo["schedule"] == "signal":
            # A signal algo on intraday candles (intraday or positional) stays ready after any close: it opens again on
            # a later day while the strategy still says so (a stop or target blocks only the rest of that day), as the
            # options backtest does.
            algo["ready"] = ready or intraday_candles(algo)
        self._log(algo, f"Closing every leg: {reason}.")
        return self._work_close(algo)

    def _work_close(self, algo: dict) -> tuple[str, bool]:
        """Buy back the sold legs first; sell the bought legs (the hedges) only once no sold leg is left."""
        book = algo["book"]
        shorts = [g for g in book["legs"] if g["action"] < 0 and g["closing"] and (self._left(g) or g["pending"])]
        longs = [g for g in book["legs"] if g["action"] > 0 and g["closing"] and (self._left(g) or g["pending"])]
        # A single sold leg stopped out goes alone; a full exit closes every sold leg before any hedge.
        sold_left = any(g["action"] < 0 and g["open_qty"] for g in book["legs"])
        group = shorts if shorts else ([] if sold_left and book["phase"] == "closing" else longs)
        refused = None
        for leg in group:
            if leg["pending"] or not self._left(leg):
                continue
            try:
                self._send(algo, leg, "SELL" if leg["action"] > 0 else "BUY", self._left(leg), "close")
            except OrderRejected as exc:
                refused = f"{leg['tradingsymbol']}: {exc}"
        if refused:
            self._log(algo, f"Closing order refused ({refused}). Trying again.")
            return "Blocked: closing order refused", False
        if any(g["pending"] for g in book["legs"]):
            return "Running: closing, waiting for fills", True
        if any(self._left(g) for g in book["legs"] if g["closing"]):
            return self._work_close(algo)
        if book["phase"] != "closing":
            for g in book["legs"]:
                g["closing"] = False
                g.pop("close_to", None)
            return self._watch(algo)
        return self._finish(algo)

    def _finish(self, algo: dict) -> tuple[str, bool]:
        book = algo["book"]
        if any(g.get("enter") for g in book["legs"]) and not any(g["avg"] for g in book["legs"]):
            algo["book"] = None                             # every leg waited for its own entry and none came
            self._log(algo, f"No leg entered today: {book['reason']}.")
            if algo["exit_requested"]:
                algo.update(enabled=False, exit_requested=False)
                return "Stopped", True
            return "Running: flat", True
        pnl = sum(g["realized"] - g["charges"] for g in book["legs"])
        algo["realized"] = round(algo["realized"] + pnl, 2)
        algo["trades"] += 1
        algo["history"] = (algo["history"] + [{"opened": book["opened"], "closed": self._now().strftime("%Y-%m-%d %H:%M"),
                                               "reason": book["reason"], "pnl": round(pnl, 2),
                                               "margin": round(book.get("margin") or 0, 2), "lots": algo["lots"],
                                               "legs": [g["tradingsymbol"] for g in book["legs"]],
                                               "partials": book.get("partials") or [],
                                               "adds": book.get("adds") or [],
                                               "adjustments": book.get("adjustments") or [],
                                               **self._shadow_result(book)}])[-50:]
        self._log(algo, f"Flat: {book['reason']}. Trade P&L ₹{pnl:,.2f} after charges.")
        self.desk.notifier.notify(f"F&O algo “{algo['name']}” closed", f"{book['reason']} · ₹{pnl:,.0f} · {algo['mode']}",
                                  "good" if pnl >= 0 else "warn")
        self._track_end(algo, pnl, book["reason"])
        self._plan_again(algo, book)
        algo["book"] = None
        if algo["exit_requested"]:
            algo.update(enabled=False, exit_requested=False)
            self._log(algo, "Stopped after Exit.")
            return "Stopped", True
        return "Running: flat", True

    # -- orders ---------------------------------------------------------------------------------------------------

    def _send(self, algo: dict, leg: dict, side: str, quantity: int, intent: str) -> None:
        """Send ``quantity`` of a leg as LIMIT orders near the last price, split at the freeze quantity.
        Paper fills at once; a live order is recorded as pending. Raises OrderRejected."""
        best = quotecheck.fill_price(self._quotes([leg["instrument"]]).get(leg["instrument"]), side)
        last = best or self._prices([leg["instrument"]]).get(leg["instrument"])     # the ask to buy, the bid to sell
        buffer, tick = algo["limit_buffer_pct"] / 100, leg.get("tick") or 0.05
        if not last and algo["mode"] == "paper" and intent == "close" and same_day(algo) and leg.get("seen") \
                and self._now().strftime("%H:%M") >= algo["exit_time"]:
            # A paper intraday (MIS) leg past its exit time with no price: square it off at the last price seen, as
            # Zerodha squares MIS off whatever happens, rather than carry it overnight.
            last, buffer = leg["seen"], 0.0
            self._log(algo, f"No live price for {leg['tradingsymbol']}: squared off at the last price seen, "
                            f"{last:,.2f}.")
        if not last:
            raise OrderRejected([f"no live price for {leg['tradingsymbol']}"])
        price = market.round_to_tick(last * (1 + buffer) if side == "BUY" else last * (1 - buffer), side, tick)
        price = max(price, tick)
        lot, freeze = leg["lot_size"], leg.get("freeze") or 0
        biggest = (freeze // lot) * lot if freeze >= lot else quantity
        if -(-quantity // biggest) > MAX_SLICES:
            raise OrderRejected([f"{quantity} of {leg['tradingsymbol']} needs more than {MAX_SLICES} orders at the "
                                 f"exchange's freeze limit of {freeze}; use fewer lots"])
        product = "MIS" if same_day(algo) else "NRML"
        source = f"fno:{algo['name']}"
        while quantity > 0:
            size = min(quantity, biggest)
            order = {"exchange": leg["exchange"], "tradingsymbol": leg["tradingsymbol"], "side": side, "quantity": size,
                     "product": product, "order_type": "LIMIT", "price": price, "variety": "regular", "intent": intent}
            # Paper fills where a real order would: at the ask for a buy, the bid for a sell (the last price without quotes).
            placed = self.desk.auto_place(order, algo["mode"], source, allow_short=intent == "open" and side == "SELL",
                                          fill_price=best or None)
            if algo["mode"] == "live":
                leg["pending"].append({"order_id": str(placed.get("order_id")), "side": side, "quantity": size, "price": price,
                                       "intent": intent, "product": product,
                                       "placed": self._now().strftime("%Y-%m-%d %H:%M:%S")})
                self._log(algo, f"Sent {side} {size} {leg['tradingsymbol']} at limit {price:,.2f} ({intent}), "
                                f"order {placed.get('order_id')}.")
            else:
                self._fill(algo, leg, side, size, float(placed["fill_price"]), product)
            quantity -= size

    def _fill(self, algo: dict, leg: dict, side: str, quantity: int, price: float, product: str) -> None:
        opening = (side == "BUY") == (leg["action"] > 0)
        if opening:
            leg["avg"] = (leg["avg"] * leg["open_qty"] + price * quantity) / (leg["open_qty"] + quantity)
            leg["open_qty"] += quantity
        else:
            quantity = min(quantity, leg["open_qty"])
            leg["realized"] += (price - leg["avg"]) * quantity * leg.get("mult", 1) * (1 if leg["action"] > 0 else -1)
            leg["open_qty"] -= quantity
        with contextlib.suppress(ValueError):
            leg["charges"] += fees(side, quantity, price, product, leg["exchange"], leg["tradingsymbol"]).total
        self._log(algo, f"{algo['mode'].capitalize()} {side} {quantity} {leg['tradingsymbol']} filled at {price:,.2f}.")

    def _reconcile(self, algo: dict) -> None:
        """Settle live orders sent earlier: fills, cancels, and orders left unfilled too long (cancelled here)."""
        rows = {str(o.get("order_id")): o for o in self.desk.kite.orders()}
        now = self._now()
        for leg in algo["book"]["legs"]:
            keep = []
            for pending in leg["pending"]:
                row = rows.get(pending["order_id"])
                placed = datetime.strptime(pending["placed"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=market.IST)
                if row is None:
                    if placed.date() == now.date():
                        keep.append(pending)
                    else:
                        self._log(algo, f"Order {pending['order_id']} is no longer listed by Kite; assuming it did not fill. "
                                        f"Check your positions.")
                    continue
                status = str(row.get("status", "")).upper()
                filled = int(row.get("filled_quantity") or 0)
                if status == "COMPLETE" or status in ("CANCELLED", "REJECTED"):
                    if filled or status == "COMPLETE":
                        self._fill(algo, leg, pending["side"], filled or pending["quantity"],
                                   float(row.get("average_price") or pending["price"]), pending["product"])
                    if status != "COMPLETE" and (filled or 0) < pending["quantity"]:
                        leg["tries"] += 1
                        self._log(algo, f"Order {pending['order_id']} {status.lower()} with {filled} of "
                                        f"{pending['quantity']} filled ({row.get('status_message') or 'no reason given'}).")
                    continue
                wait = ENTRY_UNFILLED_AFTER if pending.get("intent") == "open" else UNFILLED_AFTER
                if now - placed > wait and not pending.get("cancel_sent"):
                    with contextlib.suppress(KiteError):
                        self.desk.kite.cancel_order(pending["order_id"], "regular")
                        pending["cancel_sent"] = True
                        again = ("It is sent once more at the new price, then the entry is given up."
                                 if pending.get("intent") == "open" else "It is sent again at a new price.")
                        self._log(algo, f"Order {pending['order_id']} unfilled after {wait.seconds // 60 or wait.seconds} "
                                        f"{'minutes' if wait.seconds >= 60 else 'seconds'}; cancel sent. {again}")
                keep.append(pending)
            leg["pending"] = keep

    # -- scheduler ------------------------------------------------------------------------------------------------

    def due(self) -> list[str]:
        now = self._now()
        clock = now.time()
        nse = market.is_trading_day(now) and market.OPEN <= clock < market.CLOSE
        metals = mcx.session_status(now)["open"]
        with self._lock:
            return [a["id"] for a in self._algos.values()
                    if (a["enabled"] or a["exit_requested"]) and self._retry_at.get(a["id"], now) <= now
                    and (metals if self._metal(a) else nse)]

    def claimed(self, instrument: str, source: str, mode: str) -> int:
        """The signed quantity of ``instrument`` that the ``mode`` (paper or live) F&O algos other than ``source``
        (``fno:<name>``; "" for none) hold: below zero for a short. An account's position nets every algo's legs;
        this is the part that is not ``source``'s."""
        with self._lock:
            return sum(g["open_qty"] * (1 if g["action"] > 0 else -1)
                       for a in self._algos.values()
                       if a["book"] and a["mode"] == mode and f"fno:{a['name']}" != source
                       for g in a["book"]["legs"] if g["instrument"] == instrument and g["open_qty"])

    def live_names(self) -> list[str]:
        with self._lock:
            return [a["name"] for a in self._algos.values() if a["enabled"] and a["mode"] == "live"]

    def tick(self) -> None:
        self.finish_expired()
        for algo_id in self.due():
            try:
                outcome = self.evaluate(algo_id)
            except Exception as exc:  # noqa: BLE001 - one algo's failure must not stop the others
                logger.exception("fno algo %s failed", algo_id)
                name = self._algos.get(algo_id, {}).get("name", algo_id)
                self.desk.notifier.notify(f"F&O algo “{name}” hit an error", f"{type(exc).__name__}: {exc}. It is tried "
                                          f"again; check the algo and its legs.", "bad",
                                          key=f"fno-error:{algo_id}:{self._now():%Y-%m-%d %H}")
                outcome = {"done": False}
            if not outcome["done"]:
                self._retry_at[algo_id] = self._now() + timedelta(seconds=40)
            else:
                self._retry_at.pop(algo_id, None)


_BLANK = {
    "enabled": False, "exit_requested": False, "status": "Stopped", "log": [], "book": None,
    "last_entry_day": None, "blocked_day": None, "last_signal": None, "ready": False,
    "realized": 0.0, "trades": 0, "history": [], "hold_until": None, "expiry": None, "expiry_ahead": 0, "bias": None,
    "interval": "1d", "entry_filter": None, "be_alert": True, "be_near": 0.0, "play": None, "armed": None, "again": None,
    "backtest": None, "rules_changed": None, "taken": None, "rolling": None,
}
