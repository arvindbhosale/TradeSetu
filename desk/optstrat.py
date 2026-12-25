"""Multi-leg index option strategies, backtested on simulated premiums.

Kite keeps no candles for expired option contracts, so, as in the options
buying backtest, every leg is priced with Black-Scholes from the index's real
candles and India VIX (× a factor). Real premiums differ: puts below the money
trade at higher volatility than calls (skew), volatility collapses after
events, and far strikes have wide spreads. Results show how a structure
behaves, not what it would have earned.

Three ways to run a structure:

- ``intraday``: each chosen weekday, open the legs at the entry time on 1-15
  minute candles and close them at the exit time. A stop on each short leg
  (``leg_sl_pct`` of its premium) buys that leg back on its own, the way the
  common "straddle with stoploss" is traded; the other leg stays.
- ``positional``: day candles; open on a chosen weekday, close a given number
  of trading days before expiry (holidays left out) or settle at expiry.
- ``signal``: day candles; open while a strategy is long, close when it turns
  flat (directional spreads, protective put, covered call). A position still
  on at expiry is rolled to the next expiry.

Margin (``desk.spanmargin``): SPAN, the position's worst loss over the
exchange's 16 price and volatility cases, so hedges cut it; plus the exposure
margin, 2% (index) or 3.5% (stock) of the contract value of every sold option
and future, hedged or not; plus the net premium paid. Entries the equity
cannot margin are skipped.

Legs may carry a ratio (two lots of one leg per lot of the position, as in
ratio spreads and butterflies) and a later expiry (calendars, diagonals): the
far leg is sold back at its model price when the near expiry settles.

Book profit in steps (``steps``, ``scaleout.Steps``): a lot of the position is one lot of every leg (``ratio`` lots of
a leg marked ×2), so a step closes the bought and the sold legs together and never leaves a sold leg uncovered.
Its level is the open position's profit at a candle's close, in rupees per lot or in % of its premium (received or
paid; the margin when that is nil), checked like the whole-position stop and target.

Add to winners (``adds``, ``scalein.Adds``), checked on a candle's close after the stops and targets: ``position``
scope adds lots of every leg (the same strikes, at that candle's prices) when the profit of the first lot reaches a
level, in ₹ a lot or % of its premium; ``leg`` scope adds lots of one bought option leg when its own premium has risen
by the level (% of its first premium, or ₹ a lot). Each add needs equity for the margin of the larger position, else
it is skipped and counted. Adds are made only while every leg of the first entry is open, before any profit step,
and (intraday) before the exit time. After the first add, the whole position closes when its profit falls to minus
the first entry's planned loss (its ₹ or % stoploss), or to zero without one or with ``cost``
(``scalein.floor_after``).

The whole position's stop and target (``stop_rs``, ``stop_pct``, ``target_rs``, ``target_pct``, and the stoploss
moved after adding) are watched inside each candle, as the live algo watches prices: the open legs are priced along
the index's move from the open to the low and high (the model's move, anchored to each leg's price at the close) and
the position closes where its profit first reaches the level, or at the open's prices when it opened past it. The
target waits for the close while a profit step is still to come. ``pct_of`` says what ``stop_pct`` and
``target_pct`` are of: ``premium`` (received or paid at entry; the margin when that is nil) or ``capital`` (the
margin the entry blocks at its fill prices, plus any adds' margin), as the F&O algo has them. After a stop or
target, a signal position does not
open again on the same candle (the algo takes no new entry that day).

``analyse`` works out one structure now, without a backtest: premiums, the
payoff at the near expiry and today, breakevens, maximum profit and loss,
chance of profit, Greeks and margin.
"""

from __future__ import annotations

import math
import re
from datetime import date, timedelta

import numpy as np
import pandas as pd

from . import legplay
from .backtest import BacktestParams, _curve_stats, _metrics, _points
from .charges import DEFAULT_SCHEDULE, futures_charges, order_charges
from .entryfilter import NONE as NO_FILTER, EntryFilter
from .fno import BSE_INDICES, exchange_of
from .futures import monthly_expiries
from .legplay import NO_PLAY, Play
from .options import RATE, STRIKE_STEP, bs_greeks, bs_price, implied_vol
from .risk import NO_LOCK, ExitRules, ProfitLock, from_payload, reward_targets, slot_of
from .scalein import NONE as NO_ADDS, Adds, floor_after, needs_stop
from .scaleout import NONE as NO_STEPS, Steps
from .spanmargin import position_margin

# (action, type, offset[, ratio[, series]]): action +1 buy / -1 sell; offset in strikes from the money, k = short
# distance, w = wing; ratio = lots of this leg per lot of the position (default 1); series "far" = the expiry after the
# near one (calendars, diagonals), otherwise the near expiry.
STRUCTURES = {
    "short_straddle": {"name": "Short straddle", "legs": [(-1, "CE", "0"), (-1, "PE", "0")], "markets": ("sideways",),
                       "about": "Sell the at-the-money call and put. Earns the time value when the index stays near the strike; "
                                "loses fast on a big move either way. Unlimited risk without wings."},
    "short_straddle_hedged": {"name": "Short straddle with wings (hedged)", "w": 9,
                              "legs": [(-1, "CE", "0"), (-1, "PE", "0"), (1, "CE", "+w"), (1, "PE", "-w")], "markets": ("sideways",),
                              "about": "The straddle plus cheap far calls and puts bought as insurance. Caps the loss and cuts "
                                       "the margin a lot, for a smaller credit."},
    "short_strangle": {"name": "Short strangle", "legs": [(-1, "CE", "+k"), (-1, "PE", "-k")], "markets": ("sideways",),
                       "about": "Sell an out-of-the-money call and put. Wider profit range than a straddle, smaller credit, "
                                "same unlimited tail risk."},
    "iron_condor": {"name": "Iron condor", "legs": [(-1, "CE", "+k"), (1, "CE", "+k+w"), (-1, "PE", "-k"), (1, "PE", "-k-w")],
                    "markets": ("sideways",), "about": "A short strangle with wings: defined risk, defined reward, lower margin."},
    "iron_fly": {"name": "Iron butterfly", "legs": [(-1, "CE", "0"), (-1, "PE", "0"), (1, "CE", "+w"), (1, "PE", "-w")],
                 "markets": ("sideways",), "about": "A short straddle with wings at a set distance: larger credit than a condor, "
                                                    "narrower profit zone, defined risk."},
    "long_straddle": {"name": "Long straddle", "legs": [(1, "CE", "0"), (1, "PE", "0")], "markets": ("bull", "bear"),
                      "about": "Buy the at-the-money call and put: pays on a big move either way (results, budget, elections); "
                               "loses the time value when nothing happens."},
    "long_strangle": {"name": "Long strangle", "legs": [(1, "CE", "+k"), (1, "PE", "-k")], "markets": ("bull", "bear"),
                      "about": "Cheaper than a long straddle; needs an even bigger move."},
    "bull_call_spread": {"bias": "bull", "name": "Bull call spread", "legs": [(1, "CE", "0"), (-1, "CE", "+w")], "markets": ("bull",),
                         "about": "Buy a call, sell a higher one: a cheaper bullish bet with capped profit and loss."},
    "bull_put_spread": {"bias": "bull", "name": "Bull put spread (credit)", "legs": [(-1, "PE", "0"), (1, "PE", "-w")], "markets": ("bull", "sideways"),
                        "about": "Sell a put, buy a lower one: earns the credit if the index holds up."},
    "bear_put_spread": {"bias": "bear", "name": "Bear put spread", "legs": [(1, "PE", "0"), (-1, "PE", "-w")], "markets": ("bear",),
                        "about": "Buy a put, sell a lower one: a cheaper bearish bet with capped profit and loss."},
    "bear_call_spread": {"bias": "bear", "name": "Bear call spread (credit)", "legs": [(-1, "CE", "0"), (1, "CE", "+w")], "markets": ("bear", "sideways"),
                         "about": "Sell a call, buy a higher one: earns the credit if the index stays down."},
    "protective_put": {"bias": "bull", "name": "Protective put (futures + put)", "legs": [(1, "FUT", "0"), (1, "PE", "-k")], "markets": ("bull",),
                       "about": "Long futures hedged with a put: bull-market upside, crash losses capped below the put strike."},
    "covered_call": {"bias": "bull", "name": "Covered call (futures + short call)", "legs": [(1, "FUT", "0"), (-1, "CE", "+k")],
                     "markets": ("bull", "sideways"),
                     "about": "Long futures with a call sold above: extra income in quiet or slowly rising markets, upside capped."},
    # -- added: guts, butterflies, reverse condor/fly, ratios, calendars, diagonals, strap/strip, collar, synthetics --
    "short_guts": {"name": "Short guts", "min_k": 1, "legs": [(-1, "CE", "-k"), (-1, "PE", "+k")], "markets": ("sideways",),
                   "about": "Sell an in-the-money call and an in-the-money put (call strike below the money, put strike above). "
                            "A short strangle with the strikes swapped: bigger credit, same profit zone width, unlimited risk."},
    "jade_lizard": {"name": "Jade lizard", "legs": [(-1, "PE", "-k"), (-1, "CE", "+k"), (1, "CE", "+k+w")], "markets": ("sideways", "bull"),
                    "about": "Sell an OTM put and a bear call spread above. When the credit is larger than the call spread's width "
                             "there is no risk on the upside; the risk is a fall below the put."},
    "long_call_butterfly": {"name": "Long call butterfly", "legs": [(1, "CE", "-w"), (-1, "CE", "0", 2), (1, "CE", "+w")],
                            "markets": ("sideways",),
                            "about": "Buy a lower call, sell two at the money, buy a higher call. Small debit, best when the index "
                                     "expires at the middle strike; loss capped at the debit."},
    "long_put_butterfly": {"name": "Long put butterfly", "legs": [(1, "PE", "+w"), (-1, "PE", "0", 2), (1, "PE", "-w")],
                           "markets": ("sideways",),
                           "about": "The same payoff built with puts: buy a higher put, sell two at the money, buy a lower put."},
    "long_call_calendar": {"name": "Long call calendar", "legs": [(-1, "CE", "0"), (1, "CE", "0", 1, "far")], "markets": ("sideways",),
                           "about": "Sell this expiry's ATM call, buy the next expiry's call at the same strike. The near call decays "
                                    "faster; best when the index is at the strike on the near expiry. A rise in volatility helps."},
    "long_put_calendar": {"name": "Long put calendar", "legs": [(-1, "PE", "0"), (1, "PE", "0", 1, "far")], "markets": ("sideways",),
                          "about": "The calendar built with puts: sell the near ATM put, buy the next expiry's put at the same strike."},
    "call_ratio_spread": {"name": "Call ratio spread (1×2)", "legs": [(1, "CE", "0"), (-1, "CE", "+w", 2)], "markets": ("sideways", "bull"),
                          "about": "Buy one ATM call, sell two higher calls. Profits most at the short strike; a strong rally above "
                                   "the upper breakeven loses without limit."},
    "put_ratio_spread": {"name": "Put ratio spread (1×2)", "legs": [(1, "PE", "0"), (-1, "PE", "-w", 2)], "markets": ("sideways", "bear"),
                         "about": "Buy one ATM put, sell two lower puts. Profits most at the short strike; a crash below the lower "
                                  "breakeven loses heavily."},
    "long_straddle_strap": {"name": "Strap (2 calls + 1 put)", "legs": [(1, "CE", "0", 2), (1, "PE", "0")], "markets": ("bull", "bear"),
                            "about": "A long straddle with an extra call: pays on a big move either way, twice as fast on a rise."},
    "long_straddle_strip": {"name": "Strip (1 call + 2 puts)", "legs": [(1, "CE", "0"), (1, "PE", "0", 2)], "markets": ("bull", "bear"),
                            "about": "A long straddle with an extra put: pays on a big move either way, twice as fast on a fall."},
    "long_guts": {"name": "Long guts", "min_k": 1, "legs": [(1, "CE", "-k"), (1, "PE", "+k")], "markets": ("bull", "bear"),
                  "about": "Buy an in-the-money call and an in-the-money put. Pays on a big move either way like a strangle; "
                           "dearer, but the in-the-money legs keep their value better."},
    "reverse_iron_condor": {"name": "Reverse iron condor (long)", "legs": [(1, "CE", "+k"), (-1, "CE", "+k+w"), (1, "PE", "-k"), (-1, "PE", "-k-w")],
                            "markets": ("bull", "bear"),
                            "about": "Buy a strangle and sell the wings: a debit that pays when the index breaks out of the range "
                                     "either way, with profit and loss both capped."},
    "reverse_iron_fly": {"name": "Reverse iron butterfly (long)", "legs": [(1, "CE", "0"), (1, "PE", "0"), (-1, "CE", "+w"), (-1, "PE", "-w")],
                         "markets": ("bull", "bear"),
                         "about": "Buy the ATM straddle and sell the wings: a cheaper long straddle with the profit capped at the wings."},
    "short_call_butterfly": {"name": "Short call butterfly", "legs": [(-1, "CE", "-w"), (1, "CE", "0", 2), (-1, "CE", "+w")],
                             "markets": ("bull", "bear"),
                             "about": "Sell a lower call, buy two ATM, sell a higher call: a small credit kept when the index moves "
                                      "past either outer strike; loses most at the middle strike."},
    "call_ratio_backspread": {"bias": "bull", "name": "Call ratio back spread (1×2)", "legs": [(-1, "CE", "0"), (1, "CE", "+w", 2)],
                              "markets": ("bull",),
                              "about": "Sell one ATM call, buy two higher calls: unlimited profit on a strong rally, a small gain or "
                                       "loss on a fall, the worst loss at the upper strike."},
    "put_ratio_backspread": {"bias": "bear", "name": "Put ratio back spread (1×2)", "legs": [(-1, "PE", "0"), (1, "PE", "-w", 2)],
                             "markets": ("bear",),
                             "about": "Sell one ATM put, buy two lower puts: large profit on a crash, the worst loss at the lower strike."},
    "call_diagonal": {"bias": "bull", "name": "Call diagonal (bullish)", "legs": [(1, "CE", "0", 1, "far"), (-1, "CE", "+k")],
                      "markets": ("bull", "sideways"),
                      "about": "Buy the next expiry's ATM call, sell this expiry's higher call. A calendar leaning up: earns the "
                                "near call's decay while the index rises slowly towards the short strike."},
    "put_diagonal": {"bias": "bear", "name": "Put diagonal (bearish)", "legs": [(1, "PE", "0", 1, "far"), (-1, "PE", "-k")],
                     "markets": ("bear", "sideways"),
                     "about": "Buy the next expiry's ATM put, sell this expiry's lower put: a calendar leaning down."},
    "collar": {"bias": "bull", "name": "Collar (futures + put + short call)", "legs": [(1, "FUT", "0"), (1, "PE", "-k"), (-1, "CE", "+k")],
               "markets": ("bull", "sideways"),
               "about": "Long futures with a put below and a call sold above: the call pays for most of the put. Loss and "
                        "profit both capped."},
    "synthetic_long": {"bias": "bull", "name": "Synthetic long futures", "legs": [(1, "CE", "0"), (-1, "PE", "0")], "markets": ("bull",),
                       "about": "Buy the ATM call, sell the ATM put: moves like long futures. Unlimited risk on a fall."},
    "synthetic_short": {"bias": "bear", "name": "Synthetic short futures", "legs": [(-1, "CE", "0"), (1, "PE", "0")], "markets": ("bear",),
                        "about": "Sell the ATM call, buy the ATM put: moves like short futures. Unlimited risk on a rise."},
}
MODES = ("intraday", "positional", "signal", "overnight")
LEG_SCOPES = ("sold", "bought", "all")
# When a bought leg's own exit rule is hit while it covers a sold leg: close every leg (``all``), close it with the
# sold legs of its type it covers, sold legs first (``side``), or leave it open while it covers one (``hold``).
HEDGE_EXITS = ("all", "side", "hold")


def expiry_max_profit(legs: list[dict]) -> float | None:
    """The most option ``legs`` can make at expiry, in rupees: each leg ``{"type", "strike", "action", "price",
    "quantity"}``. None when it has no ceiling (more calls bought than sold), or for futures or legs on two expiries,
    whose payoff this does not work out."""
    if not legs or any(g["type"] not in ("CE", "PE") for g in legs) or len({g.get("expiry") for g in legs}) > 1:
        return None
    if sum(g["action"] * g["quantity"] for g in legs if g["type"] == "CE") > 0:
        return None

    def payoff(spot: float) -> float:
        return sum(g["action"] * g["quantity"] * ((max(spot - g["strike"], 0.0) if g["type"] == "CE"
                                                   else max(g["strike"] - spot, 0.0)) - g["price"]) for g in legs)

    return max(payoff(x) for x in [0.0, *(float(g["strike"]) for g in legs)])


def uncovered(specs: list[dict]) -> bool:
    """Whether legs (``legs_for``) sell more options of a type than they buy (a call sold against long futures is
    covered)."""
    count = {"CE": 0, "PE": 0}
    for leg in specs:
        count["CE" if leg["type"] == "FUT" else leg["type"]] += leg["action"] * leg["ratio"]
    return any(v < 0 for v in count.values())
FUT_SLIP = 0.0002          # futures fill about 0.02% from the last price; option slippage is the user's setting
NSE_TUESDAY_FROM = date(2025, 9, 1)


def weekly_weekday(underlying: str, day: date) -> int:
    """Weekday of the weekly expiry in force on ``day`` (Mon=0)."""
    if underlying in BSE_INDICES:
        if day < date(2025, 1, 1):
            return 4                     # Friday
        return 1 if day < date(2025, 9, 1) else 3
    return 3 if day < NSE_TUESDAY_FROM else 1


def expiry_after(underlying: str, moment: pd.Timestamp, kind: str, min_days: float, holidays=frozenset()) -> pd.Timestamp:
    """The first weekly or monthly expiry at least ``min_days`` after ``moment``, at 15:30."""
    exchange = exchange_of(underlying)
    if kind == "monthly":
        start = moment.date()
        candidates = monthly_expiries(start, start + timedelta(days=100), holidays, exchange)
    else:
        candidates, day = [], moment.date()
        for _ in range(40):
            if day.weekday() == weekly_weekday(underlying, day):
                shifted = day
                while shifted.weekday() >= 5 or shifted.isoformat() in holidays:
                    shifted -= timedelta(days=1)
                candidates.append(shifted)
            day += timedelta(days=1)
    for d in candidates:
        stamp = pd.Timestamp(d) + pd.Timedelta(hours=15, minutes=30)
        if (stamp - moment).total_seconds() / 86400 >= min_days and stamp >= moment:
            return stamp
    raise ValueError("no expiry found")


MAX_AHEAD = 3          # trade at most this many expiries after the nearest one

# Which expiry a leg is on. "near" is the strategy's chosen expiry (weekly or monthly, nearest or some ahead), "far"
# the listed expiry after it (calendars, diagonals). The others name an expiry by itself, counted from the nearest
# one that suits the entry (minimum days to expiry, the overnight rule), so the choice rolls on by itself: "m2", next
# monthly, is January's monthly expiry all through December and February's once January's is the nearest. One algo
# can sell next week's options and buy next month's.
SERIES = {"near": "Chosen expiry", "far": "The expiry after",
          "w1": "Nearest weekly", "w2": "Next weekly", "w3": "Third weekly", "w4": "Fourth weekly",
          "m1": "Nearest monthly", "m2": "Next monthly", "m3": "Third monthly"}


def series_kind(series: str) -> tuple[str, int] | None:
    """("weekly" or "monthly", expiries ahead from the nearest) for an expiry named by itself; None for near/far."""
    if series in SERIES and series[0] in "wm":
        return ("weekly" if series[0] == "w" else "monthly"), int(series[1:]) - 1
    return None


def check_series(series, underlying: str | None = None, label: str = "Expiry") -> str:
    """A leg expiry choice (``SERIES``), checked; weekly ones only where the index has weekly options."""
    series = str(series or "near")
    if series not in SERIES:
        raise ValueError(f"{label} must be one of: {', '.join(SERIES.values())}.")
    if underlying and series.startswith("w") and underlying not in ("NIFTY", "SENSEX"):
        raise ValueError(f"{underlying} has had only monthly options since November 2024: {SERIES[series].lower()} "
                         f"is not listed. Choose a monthly expiry.")
    return series
DTE_MAX = 7            # days to expiry choices 0-6, and 7 for "7 or more"


def check_dte(raw) -> tuple[int, ...]:
    """Days to expiry an entry is allowed on (trading sessions to the nearest expiry, 0 on expiry day), as a sorted
    tuple; 7 stands for 7 or more. Nothing chosen, or every choice, means any day: ``()``."""
    if raw in (None, "", []):
        return ()
    if (not isinstance(raw, (list, tuple))
            or not all(isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= DTE_MAX for d in raw)):
        raise ValueError(f"Days to expiry must be a list of whole numbers 0 to {DTE_MAX} (7 means 7 or more).")
    picked = tuple(sorted(set(raw)))
    return () if len(picked) == DTE_MAX + 1 else picked


WEEKDAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri")


def _schedule_params(mode, entry_time, exit_time, weekdays, dte, min_days, exit_days_before) -> dict:
    """When a calendar backtest entered and left, for the result's settings (the export lists them): only the ones
    its mode uses."""
    out: dict = {}
    if mode == "signal":
        return out
    if mode in ("intraday", "overnight"):
        out.update(entry_time=entry_time, exit_time=f"{exit_time} next trading day" if mode == "overnight" else exit_time)
    out["weekdays"] = ", ".join(WEEKDAY_NAMES[d] for d in sorted(set(weekdays)) if 0 <= d <= 4)
    out["dte"] = (", ".join("7+" if d == DTE_MAX else str(d) for d in dte) if dte else "any")
    if mode == "positional":
        out.update(min_days=min_days, exit_days_before=exit_days_before)
    elif mode == "overnight":
        out["min_days"] = max(min_days, 1.0)
    return out


def dte_allowed(dte: tuple[int, ...], sessions: int) -> bool:
    """Whether an entry ``sessions`` trading days before the nearest expiry fits the ``check_dte`` choice."""
    return not dte or min(int(sessions), DTE_MAX) in dte


def check_ahead(ahead) -> int:
    """``ahead``: which expiry to trade, 0 the nearest, 1 the one after it, up to ``MAX_AHEAD``."""
    if isinstance(ahead, bool) or not isinstance(ahead, (int, float)) or ahead != int(ahead) or not 0 <= ahead <= MAX_AHEAD:
        raise ValueError(f"Expiry must be the nearest one or up to {MAX_AHEAD} expiries after it.")
    return int(ahead)


def expiry_shift(raw, ahead=0) -> tuple:
    """Your own legs (as sent, see ``own_legs``) and the expiry to trade. When every option leg is on the far
    expiry, they are all on one expiry: the legs move to "near" and ``ahead`` grows by one, so the position is
    held to that expiry rather than sold back at an earlier one nothing is on."""
    ahead = check_ahead(ahead)
    if not isinstance(raw, list):
        return raw, ahead
    options = [g for g in raw if isinstance(g, dict) and str(g.get("type", "")).upper() != "FUT"]
    if options and all(str(g.get("expiry") or "near") == "far" for g in options):
        return [{**g, "expiry": "near"} if isinstance(g, dict) else g for g in raw], ahead + 1
    return raw, ahead


def expiry_ahead_of(underlying: str, moment: pd.Timestamp, kind: str, min_days: float, ahead: int = 0,
                    holidays=frozenset()) -> pd.Timestamp:
    """The expiry ``ahead`` expiries after the first one at least ``min_days`` after ``moment``."""
    expiry = expiry_after(underlying, moment, kind, min_days, holidays)
    for _ in range(ahead):
        expiry = expiry_after(underlying, expiry + pd.Timedelta(minutes=1), kind, 0.0, holidays)
    return expiry


def _offset(text: str, k: int, w: int) -> int:
    """Strikes from the money for a leg: "0", "+k", "-k", "+w", "-w", "+k+w" or "-k-w"."""
    sign = -1 if text.startswith("-") else 1
    return sign * ((k if "k" in text else 0) + (w if "w" in text else 0))


def leg_specs(structure: str) -> list[dict]:
    """The legs of a structure as dicts: action, type, off, ratio, series."""
    out = []
    for raw in STRUCTURES[structure]["legs"]:
        action, kind, off, *rest = raw
        out.append({"action": action, "type": kind, "off": off, "ratio": int(rest[0]) if rest else 1,
                    "series": rest[1] if len(rest) > 1 else "near"})
    return out


CUSTOM = "custom"
MAX_LEGS = 8
MAX_STRIKES = 60       # a leg's strike at most this many strikes from the money
MAX_RATIO = 10


def own_legs(raw) -> list[dict]:
    """Your own legs, checked: a list of {"side": "BUY"|"SELL", "type": "CE"|"PE"|"FUT", "strikes": strikes from the
    at-the-money strike (+ above, − below; ignored for futures), "lots": lots of this leg per lot of the position,
    "expiry": one of ``SERIES``}. Returned as leg specs (action, type, off, n, ratio, series).

    Strikes are counted from the money, not fixed prices: a backtest opens a fresh position each time over months or
    years while the index moves thousands of points, so "24000 CE" would be deep in or far out of the money on most
    entries. ATM+2 means the same trade every time."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_LEGS:
        raise ValueError(f"Give 1 to {MAX_LEGS} legs.")
    out = []
    for n, leg in enumerate(raw, 1):
        if not isinstance(leg, dict):
            raise ValueError(f"Leg {n} is not a leg.")
        side = str(leg.get("side", "")).upper()
        kind = str(leg.get("type", "")).upper()
        if side not in ("BUY", "SELL"):
            raise ValueError(f"Leg {n}: choose Buy or Sell.")
        if kind not in ("CE", "PE", "FUT"):
            raise ValueError(f"Leg {n}: choose Call (CE), Put (PE) or Futures.")
        strikes, lots = leg.get("strikes", 0), leg.get("lots", 1)
        for label, value, low, high in (("strikes from ATM", strikes, -MAX_STRIKES, MAX_STRIKES), ("lots", lots, 1, MAX_RATIO)):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value) or not low <= value <= high:
                raise ValueError(f"Leg {n}: {label} must be a whole number from {low} to {high}.")
        series = check_series(leg.get("expiry"), None, f"Leg {n}: expiry")
        if kind == "FUT":
            strikes, series = 0, "near"
        spec = {"action": 1 if side == "BUY" else -1, "type": kind, "off": f"{int(strikes):+d}" if strikes else "0",
                "n": int(strikes), "ratio": int(lots), "series": series}
        spec.update(_leg_own(leg, n, kind))
        out.append(spec)
    if all(x["type"] == "FUT" for x in out):
        raise ValueError("Add at least one option leg (the Futures backtest trades futures alone).")
    if all(x["series"] == "far" for x in out if x["type"] != "FUT"):
        raise ValueError("At least one option leg must be on the near expiry (the far one is sold back when it expires).")
    return out


PRICE_RULES = {"near": "nearest", "min": "at least", "max": "at most"}
PRICE_SIGNS = {"near": "~", "min": "≥", "max": "≤"}
_HHMM = re.compile(r"([01]?\d|2[0-3]):[0-5]\d")


def _leg_own(leg: dict, n: int, kind: str) -> dict:
    """A leg's own settings, checked: ``at`` / ``until`` (its entry and exit times, "HH:MM"; None for the
    strategy's) and ``rules`` (its own stoploss, target and trailing stoploss, ``risk.ExitRules``, in place of the
    shared rules for every leg; None for those). Futures legs follow the strategy."""
    out = {}
    for key, name, label in (("entry_time", "at", "entry time"), ("exit_time", "until", "exit time")):
        value = str(leg.get(key) or "").strip()
        if not value:
            continue
        if not _HHMM.fullmatch(value):
            raise ValueError(f"Leg {n}: {label} must be a time like 10:30.")
        out[name] = value.zfill(5)
    for key, name, label in (("premium", "near_price", "pick the strike priced nearest"),
                             ("price_min", "min_price", "enter only from a price of"),
                             ("price_max", "max_price", "enter only up to a price of")):
        value = leg.get(key)
        if value in (None, "", 0):
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.05 <= value <= 100_000:
            raise ValueError(f"Leg {n}: {label} must be a price in ₹ from 0.05 to 1,00,000 (blank for none).")
        out[name] = round(float(value), 2)
    if out.get("min_price") and out.get("max_price") and out["min_price"] > out["max_price"]:
        raise ValueError(f"Leg {n}: the lowest entry price ₹{out['min_price']:g} is above the highest "
                         f"₹{out['max_price']:g}.")
    rule = str(leg.get("premium_rule") or "near")
    if rule not in PRICE_RULES:
        raise ValueError(f"Leg {n}: pick the strike priced nearest, at least, or at most that price.")
    if out.get("near_price") and rule != "near":
        out["price_rule"] = rule
    enter = legplay.leg_enter(leg.get("enter"), f"Leg {n}")
    if enter:
        out["enter"] = enter
    raw = leg.get("exits")
    if raw:
        if not isinstance(raw, dict):
            raise ValueError(f"Leg {n}: its stoploss settings are not readable.")
        if raw.get("cost_after"):
            raise ValueError(f"Leg {n}: stoploss to cost is set for every leg together, not one leg.")
        try:
            rules = from_payload({**raw, "unit": raw.get("unit") or "pct", "cost_after": 0}, f"Leg {n}")
        except ValueError as exc:
            raise ValueError(f"{str(exc).rstrip('.')}.") from None
        if rules.active:
            out["rules"] = rules
    if kind == "FUT" and out:
        raise ValueError(f"Leg {n}: own times, prices and stoplosses are for option legs; a futures leg follows the "
                         f"strategy.")
    return out


def price_words(x: dict) -> str:
    """A leg's price conditions in short words: strike priced nearest ₹50, enter at ₹40-60."""
    parts = [f"strike priced {PRICE_RULES[x.get('price_rule') or 'near']} ₹{x['near_price']:g}" if x.get("near_price") else ""]
    low, high = x.get("min_price"), x.get("max_price")
    if low and high:
        parts.append(f"enter at ₹{low:g}-{high:g}")
    elif low:
        parts.append(f"enter at ₹{low:g} or more")
    elif high:
        parts.append(f"enter at ₹{high:g} or less")
    return ", ".join(p for p in parts if p)


def price_blocks(x: dict, price: float | None) -> str | None:
    """Why a leg's entry price conditions hold its entry at ``price``; None when they let it enter."""
    low, high = x.get("min_price"), x.get("max_price")
    if not (low or high):
        return None
    what = f"{'bought' if x['action'] > 0 else 'sold'} {x['type']}"
    if not price:
        return f"no price for the {what} leg"
    if low and price < low:
        return f"the {what} leg is at ₹{price:,.2f}, below its ₹{low:g} entry price"
    if high and price > high:
        return f"the {what} leg is at ₹{price:,.2f}, above its ₹{high:g} entry price"
    return None


STOP_REASONS = ("stoploss", "stoploss in ₹", "stoploss moved after adding")
PREMIUM_SEARCH = 40    # strikes from the money searched for a leg picked by its price


def premium_offsets(kind: str) -> range:
    """The strikes searched for a leg picked by its price, from the money outwards: the money and out-of-the-money
    ones (calls above it, puts below it)."""
    return range(0, PREMIUM_SEARCH + 1) if kind == "CE" else range(0, -PREMIUM_SEARCH - 1, -1)


def nearest_price(priced: list[tuple[int, float]], target: float, rule: str = "near") -> int | None:
    """Of ``(strikes from the money, price)``, the strikes whose price is nearest ``target``; on a tie the one further
    out of the money (cheaper to be wrong on). ``rule`` keeps only prices of at least (``min``) or at most (``max``)
    ``target``. None when no strike fits."""
    priced = [(n, p) for n, p in priced if p and p > 0 and (rule != "min" or p >= target) and (rule != "max" or p <= target)]
    if not priced:
        return None
    return min(priced, key=lambda t: (abs(t[1] - target), -abs(t[0])))[0]


def exit_day(entry: date, weekday: int, trading) -> date:
    """The day a position opened on ``entry`` leaves on, for "exit on <weekday>": the first such weekday after the
    entry day (a Tuesday entry with a Friday exit leaves that Friday; a Friday one the next Friday). On a holiday, the
    trading day before it, if that is still after the entry day, else the next trading day. ``trading(day)`` says
    whether the market is open that day."""
    day = entry + timedelta(days=1)
    while day.weekday() != weekday:
        day += timedelta(days=1)
    back = day
    while back > entry and not trading(back):
        back -= timedelta(days=1)
    if back > entry:
        return back
    while not trading(day):
        day += timedelta(days=1)
    return day


# "Exit on" an expiry other than the legs' own, for positional strategies: the first (second, third) weekly or monthly
# expiry after the entry day. Entering on an expiry day, that day's own expiry does not count: a positional trade is
# held at least one night.
EXIT_EXPIRIES = {"w1": "this week's expiry", "w2": "the second weekly expiry", "w3": "the third weekly expiry",
                 "m1": "this month's expiry", "m2": "next month's expiry"}


def check_exit_expiry(value, underlying: str) -> str | None:
    """An ``EXIT_EXPIRIES`` choice, checked; None when blank."""
    if value in (None, ""):
        return None
    if value not in EXIT_EXPIRIES:
        raise ValueError(f"Exit on must be one of: {', '.join(EXIT_EXPIRIES.values())}, a weekday, or the legs' own expiry.")
    if value.startswith("w") and underlying not in ("NIFTY", "SENSEX"):
        raise ValueError(f"{underlying} has no weekly expiry to exit on. Choose a monthly expiry, a weekday, or the "
                         f"legs' own expiry.")
    return value


def exit_expiry_words(series: str, before: int = 0) -> str:
    """"this week's expiry", or "2 trading days before this week's expiry"."""
    return (f"{before} trading day{'' if before == 1 else 's'} before " if before else "") + EXIT_EXPIRIES[series]


def days_before(expiry: date, before: int, trading) -> date:
    """The trading day ``before`` trading days ahead of ``expiry`` (0: the expiry day itself, or the trading day
    before it should that day turn out to be a holiday)."""
    day = expiry
    while not trading(day):
        day -= timedelta(days=1)
    for _ in range(before):
        day -= timedelta(days=1)
        while not trading(day):
            day -= timedelta(days=1)
    return day


def missing_weekdays(days) -> set[str]:
    """The weekdays without a candle between the first and last of ``days``: past exchange holidays, which no list in
    Settings goes back to. More than three in a row is a gap in the data, not a holiday."""
    have = {pd.Timestamp(d).date() for d in days}
    out: set[str] = set()
    run: list[str] = []
    for stamp in pd.bdate_range(min(have), max(have)) if have else []:
        if stamp.date() not in have:
            run.append(stamp.date().isoformat())
            continue
        if len(run) <= 3:
            out.update(run)
        run = []
    return out


def rules_words(r: ExitRules) -> str:
    """A leg's own rules in short words: stoploss ₹30, target 50%, trail every ₹10 by ₹5."""
    def v(x):
        return f"{x:g}%" if r.unit == "pct" else f"₹{x:g}"
    parts = [f"stoploss {v(r.stop_loss)}" if r.stop_loss else "", f"target {v(r.target)}" if r.target else "",
             f"trail every {v(r.trail_every)} by {v(r.trail_by)}" if r.trail_every else "",
             f"re-enter up to {r.reentry}× after stoploss" if r.reentry else "",
             f"re-enter up to {r.target_reentry}× after target" if r.target_reentry else ""]
    return ", ".join(p for p in parts if p)


def leg_settings(x: dict) -> dict:
    """A leg spec's own settings as sent and saved (``entry_time``, ``exit_time``, ``exits``), only those it has."""
    out = {}
    if x.get("at"):
        out["entry_time"] = x["at"]
    if x.get("until"):
        out["exit_time"] = x["until"]
    for key, name in (("near_price", "premium"), ("min_price", "price_min"), ("max_price", "price_max")):
        if x.get(key):
            out[name] = x[key]
    if x.get("price_rule"):
        out["premium_rule"] = x["price_rule"]
    if x.get("enter"):
        out["enter"] = x["enter"]
    if x.get("rules") is not None:
        r = x["rules"]
        out["exits"] = {"unit": r.unit, "stop_loss": r.stop_loss, "target": r.target, "trail_every": r.trail_every,
                        "trail_by": r.trail_by}
        extra = r.as_dict()
        if r.reentry:
            out["exits"].update({k: extra[k] for k in ("reentry", "reentry_mode", "reentry_wait") if k in extra})
        if r.target_reentry:
            out["exits"].update({k: extra[k] for k in ("target_reentry", "target_mode", "target_wait") if k in extra})
    return out


def leg_out(x: dict) -> dict:
    """A leg spec as the leg builder sends it (side, type, strikes, lots, expiry, and its own settings)."""
    return {"side": "BUY" if x["action"] > 0 else "SELL", "type": x["type"], "strikes": x["n"], "lots": x["ratio"],
            "expiry": x["series"], **leg_settings(x)}


def leg_time(text):
    """"HH:MM" as a time of day; None stays None."""
    return pd.Timestamp(f"2000-01-01 {text}").time() if text else None


def fill_leg_times(specs: list[dict], entry_time: str, exit_time: str) -> tuple[list[dict], str, str]:
    """With leg times, every leg gets its own: a blank one takes the strategy's entry or exit time (marked
    ``filled``, so it is still a whole-day leg for a per-slot lock). The position then runs from the first leg's
    entry to the last leg's exit: the strategy's own times matter only for legs without their own. Without leg
    times the legs and times are returned as they are."""
    if not any(x.get("at") or x.get("until") for x in specs):
        return specs, entry_time, exit_time
    out = []
    for x in specs:
        y = {**x, "at": x.get("at") or entry_time, "until": x.get("until") or exit_time}
        if not (x.get("at") or x.get("until")):
            y["filled"] = True
        out.append(y)
    return out, min(y["at"] for y in out), max(y["until"] for y in out)


def check_leg_times(specs: list[dict], mode: str, entry_time: str, exit_time: str, first: str = "09:15",
                    last: str = "15:29") -> list[str]:
    """Leg entry and exit times: intraday only, inside market hours (``first``-``last``), each leg's exit after its
    entry. A leg's times may fall outside the strategy's own: they replace them for that leg. Returns warnings (not
    refusals: your choice) where a sold option leg is open while none of the bought legs of its type that cover it
    is (a hedge entering after the sale, or leaving before it): it is uncovered then and needs far more margin."""
    timed = [x for x in specs if x.get("at") or x.get("until")]
    if not timed:
        return []
    if mode != "intraday":
        raise ValueError("Leg entry and exit times are for intraday strategies. A positional or signal strategy "
                         "runs on day candles, and enter today, exit tomorrow spans two days: leave the leg times blank.")
    for n, x in enumerate(specs, 1):
        start, end = x.get("at") or entry_time, x.get("until") or exit_time
        if not first <= start < end <= last:
            raise ValueError(f"Leg {n}: its entry time {start} must be before its exit time {end}, both between "
                             f"{first} and {last} (market hours). A blank time is the strategy's.")
    window = [(x.get("at") or entry_time, x.get("until") or exit_time) for x in specs]
    gaps = []
    for n, x in enumerate(specs):
        if x["action"] > 0 or x["type"] == "FUT":
            continue
        cover = [m for m, y in enumerate(specs) if y["action"] > 0 and y["type"] == x["type"]]
        if not cover:
            continue                     # sold with no hedge of its type: nothing to keep in step
        start, end = window[n]
        if not any(window[m][0] <= start and window[m][1] >= end for m in cover):
            kind = "call" if x["type"] == "CE" else "put"
            gaps.append(f"Leg {n + 1} sells a {kind}, but no bought {kind} is open for all of {start}-{end}: for part "
                        f"of that time the sold {kind} is uncovered (naked) and needs much more margin.")
    return gaps


def legs_for(structure: str, k: int, w: int, legs=None) -> list[dict]:
    """The legs to trade, each with ``n``, its strikes from the money: your own ``legs`` (see ``own_legs``) when
    given, otherwise the structure's at short distance ``k`` and wing ``w``."""
    if legs is not None:
        return own_legs(legs)
    if structure not in STRUCTURES:
        raise ValueError(f"structure must be one of {', '.join(STRUCTURES)} or {CUSTOM} with your own legs")
    return [{**x, "n": _offset(x["off"], k, w)} for x in leg_specs(structure)]


def strike_words(n: int) -> str:
    """A leg's strike in words: ATM, ATM+2, ATM−3."""
    return "ATM" if n == 0 else f"ATM{'+' if n > 0 else '−'}{abs(n)}"


def legs_text(specs: list[dict]) -> str:
    """Your own legs in short words: Sell ATM+2 CE, Buy ATM+6 CE (far)."""
    parts = []
    for x in specs:
        what = ("Futures" if x["type"] == "FUT" else
                f"{x['type']} priced {PRICE_SIGNS[x.get('price_rule') or 'near']}₹{x['near_price']:g}" if x.get("near_price") else f"{strike_words(x['n'])} {x['type']}")
        own = []
        limits = price_words({k: v for k, v in x.items() if k != "near_price"})
        if limits:
            own.append(limits)
        if x.get("at") or x.get("until"):
            own.append(f"{x.get('at') or 'start'}-{x.get('until') or 'end'}")
        if x.get("enter"):
            own.append(legplay.enter_words(x["enter"]))
        if x.get("rules") is not None:
            own.append(rules_words(x["rules"]))
        parts.append(f"{'Buy' if x['action'] > 0 else 'Sell'} {str(x['ratio']) + '× ' if x['ratio'] > 1 else ''}{what}"
                     f"{' (' + SERIES[x['series']].lower() + ')' if x['series'] != 'near' and x['type'] != 'FUT' else ''}{' [' + '; '.join(own) + ']' if own else ''}")
    return ", ".join(parts)


def strategy_name(structure: str, legs) -> str:
    """What to call a structure: the preset's name, "<preset> (your strikes)" or "Your own strategy"."""
    if structure in STRUCTURES:
        return STRUCTURES[structure]["name"] + (" (your strikes)" if legs is not None else "")
    return "Your own strategy"


def _intrinsic(kind: str, strike: float, spot: float) -> float:
    return max(spot - strike, 0.0) if kind == "CE" else max(strike - spot, 0.0)


PCT_OF = ("premium", "capital")    # what a whole position's % stoploss and target are of


def estimate_margin(legs: list[dict], spot: float, qty: int, margin_pct: float = 0.0, underlying: str | None = None,
                    today=None) -> float:
    """About what a broker blocks for the position, net premium paid included: SPAN with the hedge benefit, plus the
    exposure margin of every sold leg and future, which a hedge does not reduce (``desk.spanmargin``).

    ``legs`` carry action, type, strike, ratio, entry (premium per unit) and ``years`` to expiry, or ``expiry`` with
    ``today``. A leg of ratio 2 counts as two lots. Legs with their own entry and exit times (``at``, ``until``) are
    not all open together: the margin is then the largest one needed at any time.
    """
    def open_at(when) -> list[dict]:
        return [g for g in legs if (not g.get("at") or (when is not None and g["at"] <= when))
                and (not g.get("until") or when is None or g["until"] > when)]

    moments = [None, *sorted({g["at"] for g in legs if g.get("at")})]
    return max(position_margin(open_at(t), spot, qty, margin_pct, underlying, today)["total"] for t in moments)


def _label(legs: list[dict], near: pd.Timestamp) -> str:
    parts = []
    for g in legs:
        text = "FUT" if g["type"] == "FUT" else f"{g['strike']:.0f}{g['type']}"
        if g.get("ratio", 1) > 1:
            text = f"{g['ratio']}×{text}"
        if g.get("expiry") is not None and g["expiry"] > near:
            text += f" ({g['expiry']:%d %b})"
        parts.append(("+" if g["action"] > 0 else "−") + text)
    return " ".join(parts)


class _Pricer:
    def __init__(self, vol_by_day: pd.Series, iv_scale: float, skew: float):
        self.vol, self.scale, self.skew = vol_by_day, iv_scale, skew

    def sigma(self, stamp, spot, strike) -> float:
        base = float(self.vol.get(stamp.normalize(), self.vol.iloc[-1])) * self.scale
        # A simple skew: volatility rises as the strike falls below the spot (puts and in-the-money calls).
        return max(base * (1 + self.skew * max(0.0, (spot - strike) / spot) * 10), 0.03)

    source = "model"
    used: dict | None = None

    def price(self, leg: dict, spot: float, stamp, expiry: pd.Timestamp) -> float:
        years = max((expiry - stamp).total_seconds(), 0.0) / (365 * 86400)
        if leg["type"] == "FUT":
            return spot * (1 + RATE * years)
        return max(bs_price(spot, leg["strike"], years, self.sigma(stamp, spot, leg["strike"]), leg["type"]), 0.05 if years > 0 else 0.0)

    def range(self, leg: dict, stamp, first: float, low: float, high: float) -> tuple[float, float, float]:
        """The leg's premium at a candle's open, lowest and highest point (from the index's open, low and high)."""
        at = [self.price(leg, x, stamp, leg["expiry"]) for x in (first, low, high)]
        return at[0], min(at), max(at)

    def count(self) -> None:
        """Note where the price just used for a fill came from."""
        if self.used is not None:
            self.used[self.source] = self.used.get(self.source, 0) + 1


class _HistoryPricer(_Pricer):
    """Real premiums where ``chainhistory`` has them, the model otherwise. Day candles read the NSE bhavcopy: the
    option's open at 09:15, its close at 15:30 (NSE's settlement price for a strike that did not trade that day), its
    own low and high for stops. Intraday candles read the live snapshots the recorder saved, at most 10 minutes old,
    then the simulator's downloaded 1-minute prices (``minutes``); the move within a candle is the model's, scaled to
    the real price. Either store may be None."""

    def __init__(self, vol_by_day, iv_scale, skew, history, underlying: str, intraday: bool, minutes=None):
        super().__init__(vol_by_day, iv_scale, skew)
        self.history, self.underlying, self.intraday = history, underlying, intraday
        self.minutes = minutes if intraday else None
        self.used = {"traded": 0, "settle": 0, "recorded": 0, "minute": 0, "model": 0, "expiry": 0}
        self.bar = None                 # the candle being run: (start, minutes long, index at its open and its close)
        self._listed: dict = {}

    def _minute(self, leg, slot: int, stamp, expiry) -> float | None:
        """The downloaded price ``slot`` minutes after 09:15, or the newest one up to 10 minutes older."""
        closes = self.minutes.closes(self.underlying, stamp.date(), expiry.date(), leg["strike"], leg["type"])
        if closes is None or slot < 0:
            return None
        for k in range(min(slot, len(closes) - 1), max(slot - 11, -1), -1):
            if closes[k] > 0:
                return float(closes[k]) / 100
        return None

    def _slots(self, stamp) -> tuple[int, int]:
        """The candle's first and last minute, counted from 09:15."""
        start = stamp.hour * 60 + stamp.minute - (9 * 60 + 15)
        return start, start + (self.bar[1] if self.bar and self.bar[0] == stamp else 0)

    def _minute_at(self, leg, spot, stamp, expiry) -> float | None:
        """The downloaded price with the index at ``spot`` in this candle: the price at the candle's open or close,
        and in between the model's move from the close."""
        if self.minutes is None or leg["type"] == "FUT" or stamp >= expiry:
            return None
        start, end = self._slots(stamp)
        if self.bar is None or self.bar[0] != stamp or spot == self.bar[2]:
            return self._minute(leg, start, stamp, expiry)
        price = self._minute(leg, end, stamp, expiry)
        if price is None or spot == self.bar[3]:
            return price
        return max(price + _Pricer.price(self, leg, spot, stamp, expiry)
                   - _Pricer.price(self, leg, self.bar[3], stamp, expiry), 0.05)

    def _row(self, leg, stamp, expiry):
        if leg["type"] == "FUT" or stamp >= expiry:
            return None
        return self.history.eod(self.underlying, stamp.date(), expiry.date(), leg["strike"], leg["type"])

    def _real(self, leg, stamp, expiry) -> tuple[float, str] | None:
        if leg["type"] == "FUT" or stamp >= expiry:
            return None
        if self.intraday:
            if self.history is None:
                return None
            price = self.history.snapshot(self.underlying, stamp.to_pydatetime(), expiry.date(), leg["strike"], leg["type"])
            return (price, "recorded") if price else None
        row = self._row(leg, stamp, expiry)
        if row is None:
            return None
        if stamp.hour * 60 + stamp.minute <= 9 * 60 + 15:
            # At the open only the day's opening trade is known; a strike that did not trade falls back to the model.
            return (row["open"], "traded") if row["volume"] > 0 and row["open"] > 0 else None
        if row["volume"] > 0 and row["close"] > 0:
            return row["close"], "traded"
        return (row["settle"], "settle") if row["settle"] > 0 else None

    def price(self, leg, spot, stamp, expiry) -> float:
        real = self._real(leg, stamp, expiry)
        if real is not None:
            self.source = real[1]
            return real[0]
        price = self._minute_at(leg, spot, stamp, expiry)
        if price is not None:
            self.source = "minute"
            return price
        self.source = "model"
        return super().price(leg, spot, stamp, expiry)

    def range(self, leg, stamp, first, low, high):
        if not self.intraday:
            row = self._row(leg, stamp, leg["expiry"])
            if row is not None and row["volume"] > 0 and min(row["open"], row["low"], row["high"]) > 0:
                self.source = "traded"
                return row["open"], row["low"], row["high"]
            self.source = "model"
            return _Pricer.range(self, leg, stamp, first, low, high)
        real = self._real(leg, stamp, leg["expiry"])
        model = [_Pricer.price(self, leg, x, stamp, leg["expiry"]) for x in (first, low, high)]
        if real is None and model[0] > 0:
            opened = self._minute_at(leg, first, stamp, leg["expiry"])
            if opened is not None:
                # The minutes' own prices, widened to the model's move at the index's low and high: each minute has
                # only its close, so a spike inside it is not in the data.
                self.source, scale = "minute", opened / model[0]
                start, end = self._slots(stamp)
                seen = [p for p in (self._minute(leg, k, stamp, leg["expiry"]) for k in range(start, end + 1)) if p]
                return opened, min(*seen, opened, min(model) * scale), max(*seen, opened, max(model) * scale)
        if real is None or model[0] <= 0:
            self.source = "model"
            return model[0], min(model), max(model)
        self.source = "recorded"
        scale = real[0] / model[0]
        return real[0], min(model) * scale, max(model) * scale

    def expiries(self, stamp, kind: str) -> list[pd.Timestamp]:
        """The expiries NSE listed that day, as 15:30 stamps; monthly keeps the last one of each month. With only the
        downloaded 1-minute prices the nearest weekly is known, and nothing about the monthly ones."""
        day = stamp.date()
        if (day, kind) in self._listed:
            return self._listed[day, kind]
        days = self.history.expiries(self.underlying, day) if self.history is not None else []
        if not days and self.minutes is not None and kind == "weekly":
            near = self.minutes.expiry_on(self.underlying, day)
            days = [near] if near else []
        if kind == "monthly":
            last: dict = {}
            for d in days:
                last[(d.year, d.month)] = d
            days = sorted(last.values())
        self._listed[day, kind] = [pd.Timestamp(d) + pd.Timedelta(hours=15, minutes=30) for d in days]
        return self._listed[day, kind]


def run_structure(underlying: str, bars: pd.DataFrame, vix: pd.Series, *, structure: str, mode: str, lot_size: int,
                  lots: int = 1, capital: float = 500_000.0, k: int = 2, w: int = 4, expiry_kind: str = "weekly",
                  min_days: float = 0.0, weekdays=(0, 1, 2, 3, 4), entry_time: str = "09:20", exit_time: str = "15:15",
                  exit_days_before: int = 0, leg_sl_pct: float = 0.0, stop_pct: float = 0.0, target_pct: float = 0.0,
                  signal: pd.Series | None = None, margin_pct: float = 11.3, iv_scale: float = 1.0, skew: float = 0.0,
                  slippage_pct: float = 1.0, slippage_pts: float = 0.0, holidays=frozenset(),
                  risk_free_rate_pct: float = 6.5, leg_exits: ExitRules | None = None, leg_scope: str = "sold", history=None, legs=None,
                  stop_rs: float = 0.0, target_rs: float = 0.0, expiry_ahead: int = 0, steps: Steps = NO_STEPS,
                  adds: Adds = NO_ADDS, rr: float = 0.0, hedge_exit: str = "all", dte=(), lock: ProfitLock = NO_LOCK,
                  entry_filter: EntryFilter = NO_FILTER, pct_of: str = "premium", exit_weekday: int | None = None,
                  exit_expiry: str | None = None, play: Play = NO_PLAY, minutes=None) -> dict:
    """Backtest one structure. ``leg_exits`` are each option leg's own exit rules (stoploss, target, trailing,
    stoploss to cost, re-entry; ``risk.ExitRules``, distances on the leg's premium) for the legs ``leg_scope``
    names: ``sold``, ``bought`` or ``all``. Without them ``leg_sl_pct`` is a % stoploss on each sold leg.

    ``history`` (a ``chainhistory.ChainHistory``): price legs from NSE's bhavcopy (day candles) or recorded live
    snapshots (intraday) where it has them, on the expiries NSE actually listed; the model fills the gaps. The
    result's ``pricing`` counts where each fill's price came from.

    ``legs``: your own legs in place of the structure's (see ``own_legs``; ``structure`` is then a preset whose
    strikes you changed, or ``custom``). ``stop_rs`` / ``target_rs``: close the whole position when its profit or
    loss (closed legs plus open ones at the candle's close, before charges) reaches this many rupees.
    ``expiry_ahead``: trade the expiry this many after the nearest one that suits (0 the nearest); a far leg is on
    the expiry after that.

    ``rr``: risk:reward, the whole position's target worked out from its stoploss (``risk.reward_targets``).
    ``hedge_exit``: what a bought leg's own exit rule does while it covers a sold leg (``HEDGE_EXITS``).
    ``dte``: enter only this many trading days before the nearest expiry (``check_dte``; 0 is expiry day), the way
    "DTE 1-4" strategies run whatever weekday the expiry falls on. Empty: every day.
    Averaging down (``adds`` with ``direction`` ``down``) needs a whole-position stoploss and covered sold legs.
    ``lock``: lock profit on the whole position (``risk.ProfitLock``), on its profit after charges at each candle's
    close.

    ``entry_filter`` (``entryfilter.EntryFilter``): enter only while India VIX and the ATM call + put premium of one
    expiry are in their ranges, and close everything when VIX leaves its outer band. The backtest has India VIX by
    the day only: an entry reads the previous session's close (what is known before the open), and the outer band
    is checked on the day's close at its last candle. An entry held back is tried again at each later candle up to
    the exit time, as the algo keeps checking. A leg's ``series`` may name its own expiry (``SERIES``, like next
    monthly): the position settles at its earliest leg's expiry, a later leg sold back then at its price.

    A leg may be picked by its price (``near_price``: the money or out-of-the-money strike priced nearest it) and may
    enter only inside a price range (``min_price`` / ``max_price``): an entry is held back, and tried again as the
    entry conditions are, while a leg entering now is outside its range; a leg with its own later entry time waits
    for its range. ``exit_weekday`` (positional, 0 Monday - 4 Friday): close at that day's close, the first such
    weekday after the entry (on a holiday the trading day before it), or at the expiry rule if that comes first.
    ``exit_expiry`` (positional, one of ``EXIT_EXPIRIES``): close on that expiry day instead, counted from the entry
    day, or ``exit_days_before`` trading days before it; an entry that would have to leave the same day is not made.
    Weekdays with no candle inside the period count as exchange holidays.

    ``play`` (``legplay.Play``): how the legs work together (what one leg's exit does to the others, the ATM strike
    from the future, entering after the combined premium moves) and entering the whole position again after its
    stoploss or target. ``minutes`` (``simulator.SimHistory``) gives intraday runs its downloaded 1-minute prices where
    the recorder has none. A re-entry "straight away" is at the next candle's open."""
    legs, ahead = expiry_shift(legs, expiry_ahead)
    specs = legs_for(structure, k, w, legs)
    gaps = check_leg_times(specs, mode, entry_time, exit_time) + legplay.check_enters(specs, mode, entry_time, exit_time)
    play = legplay.from_payload(play.as_dict(), mode)
    shown, given_times = specs, (entry_time, exit_time)
    specs, entry_time, exit_time = fill_leg_times(specs, entry_time, exit_time)
    if lock.active and lock.per == "slot" and not any(slot_of(x) for x in specs):
        raise ValueError("Lock profit for each time slot needs legs with their own entry or exit time (Leg settings)")
    own_rules = any(x.get("rules") is not None for x in specs)
    dte = check_dte(list(dte))
    if dte and mode == "signal":
        raise ValueError("Days to expiry is for calendar entries (intraday, overnight, positional), not signal mode.")
    if mode not in MODES:
        raise ValueError(f"mode must be one of {', '.join(MODES)}")
    if exit_weekday is not None and (mode != "positional" or exit_weekday not in range(5)):
        raise ValueError("An exit weekday (Monday to Friday) is for positional strategies.")
    exit_expiry = check_exit_expiry(exit_expiry, underlying)
    if exit_expiry and (mode != "positional" or exit_weekday is not None):
        raise ValueError("Exit on an expiry is for positional strategies, and in place of an exit weekday.")
    holidays = frozenset(holidays) | missing_weekdays(bars.index.normalize().unique())
    intraday = mode in ("intraday", "overnight")       # both run on intraday candles
    night = mode == "overnight"                         # enter today at the entry time, exit tomorrow at the exit time
    if intraday and bars.index.normalize().nunique() == len(bars):
        raise ValueError(("Enter today, exit tomorrow" if night else "Intraday mode")
                         + " needs 1-30 minute candles, not day candles.")
    if not intraday and bars.index.normalize().nunique() != len(bars):
        raise ValueError("Positional and signal modes use day candles.")
    if mode == "signal" and signal is None:
        raise ValueError("Signal mode needs a strategy.")
    bias = STRUCTURES.get(structure, {}).get("bias")
    if mode == "signal" and not bias:
        raise ValueError("Signal mode is for directional structures (spreads, protective put, covered call). "
                         "Run straddles, strangles, condors and flies on a calendar (intraday or positional)."
                         if legs is None or structure in STRUCTURES else
                         "Signal mode needs a bullish or bearish preset. Start your legs from one (a spread, "
                         "protective put, covered call), or run your own strategy intraday or positional.")
    if lots < 1 or lot_size < 1 or not 0 <= k <= 40 or not 1 <= w <= 60:
        raise ValueError("lots ≥ 1; short distance 0-40 strikes; wing 1-60 strikes")
    for label, value in (("Stoploss (₹)", stop_rs), ("Target (₹)", target_rs)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1e8:
            raise ValueError(f"{label} for the whole position must be between 0 and 10 crore")
    if legs is None and k < STRUCTURES[structure].get("min_k", 0):
        raise ValueError(f"{STRUCTURES[structure]['name']} needs the legs at least {STRUCTURES[structure]['min_k']} strike "
                         "from the money (k); at 0 it is a straddle.")
    if leg_scope not in LEG_SCOPES:
        raise ValueError(f"leg_scope must be one of {', '.join(LEG_SCOPES)}")
    if steps.active and sum(steps.lots()) > lots:
        raise ValueError(f"the profit steps close {sum(steps.lots())} lots but the position has {lots}")
    if steps.active and steps.unit not in ("pct", "rs"):
        raise ValueError("an option strategy's profit steps are in ₹ a lot or % of the premium")
    if adds.active and adds.unit not in ("pct", "rs"):
        raise ValueError("an option strategy's adds are in ₹ a lot or % of the premium")
    if adds.active and lots + adds.total() > 50:
        raise ValueError(f"{lots} lots plus {adds.total():g} added is more than 50 lots")
    if adds.active and adds.scope == "leg" and not any(x["action"] > 0 and x["type"] != "FUT" for x in specs):
        raise ValueError("only a bought option leg can be added to on its own, and this strategy has none")
    if hedge_exit not in HEDGE_EXITS:
        raise ValueError(f"hedge_exit must be one of {', '.join(HEDGE_EXITS)}")
    needs_stop(adds, bool(stop_pct or stop_rs))
    if adds.active and adds.down and uncovered(specs):
        raise ValueError("Average down is for hedged strategies only: this one has a sold leg with no bought leg "
                         "covering it, and selling more of it as the loss grows could lose without limit")
    if leg_exits is None:
        leg_exits = ExitRules(unit="pct", stop_loss=leg_sl_pct)
    leg_exits.validate("Each leg")
    if pct_of not in PCT_OF:
        raise ValueError(f"pct_of must be one of {', '.join(PCT_OF)}")
    on_capital = pct_of == "capital"
    for label, value, top in (("Leg stop", leg_sl_pct, 1000), ("Stop", stop_pct, 100 if on_capital else 1000),
                              ("Target", target_pct, 1000 if on_capital else 100),
                              ("Slippage", slippage_pct, 20), ("Margin", margin_pct, 100)):
        if not 0 <= value <= top:
            raise ValueError(f"{label} must be between 0 and {top}%")
    if not 0 <= slippage_pts <= 20:
        raise ValueError("Slippage in premium points must be between 0 and 20")
    if len(bars) < 20:
        raise ValueError("not enough candles")
    target_pct, target_rs = reward_targets(rr, stop_pct, stop_rs, target_pct, target_rs)
    legplay.check_again(play, bool(stop_pct or stop_rs), bool(target_pct or target_rs))
    exchange = exchange_of(underlying)
    if expiry_kind == "weekly" and underlying not in ("NIFTY", "SENSEX") and bars.index[-1] > pd.Timestamp("2024-11-20"):
        raise ValueError(f"{underlying} has had only monthly options since November 2024. Choose monthly expiry.")
    if bars.index[-1] > pd.Timestamp("2024-11-20"):
        for x in specs:
            if x["type"] != "FUT":
                check_series(x["series"], underlying, "Leg expiry")
    if entry_filter.premium:
        check_series(entry_filter.premium_series, underlying if bars.index[-1] > pd.Timestamp("2024-11-20") else None,
                     "The premium check's expiry")
    vol = (vix / 100).reindex(pd.DatetimeIndex(bars.index.normalize().unique())).ffill().bfill()
    if vol.isna().all():
        raise ValueError("No India VIX history for this period; it is needed as the volatility.")
    if float(vol.max()) > 1.5:
        raise ValueError("The India VIX series does not look like VIX (values above 150).")
    if not intraday:
        minutes = None
    real = history is not None or minutes is not None
    pricer = (_HistoryPricer(vol, iv_scale, skew, history, underlying, intraday, minutes) if real
              else _Pricer(vol, iv_scale, skew))
    name = strategy_name(structure, legs)
    step = STRIKE_STEP.get(underlying, 50)
    qty = lots * lot_size
    slip = slippage_pct / 100
    slip_pts = float(slippage_pts)

    def fill_at(mid: float, buying: bool, kind: str, market: bool = True) -> float:
        """The price an order at ``mid`` fills at: worse by the slippage %, and for options also by the slippage
        in premium points (not at expiry settlement, ``market`` False, where the exchange settles at the close).
        With points slippage a sale never fills below ₹0.05, the smallest option price."""
        if kind == "FUT":
            return mid * (1 + FUT_SLIP) if buying else mid * (1 - FUT_SLIP)
        pts = slip_pts if market else 0.0
        if buying:
            return mid * (1 + slip) + pts
        return max(mid * (1 - slip) - pts, min(mid, 0.05)) if pts else mid * (1 - slip)

    t_entry, t_exit = (pd.Timestamp(f"2000-01-01 {t}").time() for t in (entry_time, exit_time))
    # The strategy's own exit time: legs without their own times still close there, and that is a "time exit".
    t_given_exit = pd.Timestamp(f"2000-01-01 {given_times[1]}").time() if given_times[1] else t_exit
    params = BacktestParams(capital=capital, risk_free_rate_pct=risk_free_rate_pct, intraday=intraday)
    stamps = bars.index
    opens, highs, lows, closes = (bars[c].to_numpy(float) for c in ("Open", "High", "Low", "Close"))
    want = (signal.reindex(stamps).fillna(0).astype(int).to_numpy() if signal is not None else np.zeros(len(bars), int))
    if mode == "signal" and signal is not None and signal.attrs.get("two_sided"):
        # The strategy's own rules: a bullish structure on its Buy side, a bearish one on its Sell-short side.
        want = np.where(want < 0, 1, 0) if bias == "bear" else np.where(want > 0, 1, 0)
    elif mode == "signal" and bias == "bear":
        # Bearish structures are on while the strategy is flat (after its first signal, not while it warms up).
        started = np.maximum.accumulate(want > 0)
        want = np.where((want == 0) & started, 1, 0)

    cash, total_charges, in_market, skipped = capital, 0.0, 0, 0
    inside = None           # (index level, {leg: price}) where the whole position's stop or target was reached
    trades, equity = [], np.empty(len(bars))
    # Entering the whole position again the same day: how often after a stoploss and a target, and the one waiting.
    again_today = {"day": None, "stop": 0, "target": 0, "next": None, "opened": False}
    armed = None            # entering after the combined premium moves: {"day", "strikes", "start"}
    positions_again = 0
    # A wait counts from the end of the candle the exit was in: where inside it the exit came is not known.
    candle = min(stamps[1:] - stamps[:-1]) if len(stamps) > 1 else pd.Timedelta(0)
    book = None             # {"legs": [...], "expiry", "opened_i", "margin", "net_open", "qty": lots open × lot size}
    plan = steps.lots() if steps.active else []
    steps_booked = 0
    adds_made = adds_skipped = 0

    def leg_fee(leg, side, price, size=None, extra=0):
        size = (book["qty"] if book else qty) if size is None else size
        return charge(leg["type"], side, size * leg["ratio"] + extra, price)

    # What the trade cost, by part: the brokerage with its GST, and the slippage of its fills (charges are in "fees").
    spent = {"brokerage": 0.0, "slippage": 0.0}

    def charge(kind, side, size, price) -> float:
        """The charges of one order, its brokerage noted for the trade."""
        c = (futures_charges(side, size, price, exchange) if kind == "FUT"
             else order_charges(side, size, max(price, 0.05), "NRML", exchange))
        spent["brokerage"] += c.brokerage * (1 + DEFAULT_SCHEDULE.gst_pct)
        return c.total

    def slipped(price, fill, size) -> None:
        spent["slippage"] += abs(fill - price) * size

    def units(g) -> int:
        """How much of a leg is open: its share of the position's lots, and lots added to it alone."""
        return book["qty"] * g["ratio"] + g.get("extra", 0)

    def trading(day) -> bool:
        return bool(np.is_busday(day, holidays=busday_holidays))

    def pick_expiry(stamp, after, least, kind=None):
        """The first expiry ``least`` days after ``after``: one NSE listed that day when the history has the day."""
        kind = kind or expiry_kind
        if real:
            listed = [e for e in pricer.expiries(stamp, kind)
                      if e >= after and (e - after).total_seconds() / 86400 >= least]
            if listed:
                return listed[0]
        return expiry_after(underlying, after, kind, least, holidays)

    def series_expiries(stamp, wanted) -> dict:
        """The expiry of each leg choice in ``wanted`` (``SERIES``) for an entry at ``stamp``."""
        # Overnight: an expiry at least a day away, so the legs are still there at tomorrow's exit time.
        least = max(min_days, 1.0) if night else min_days if not intraday else 0.0
        out = {}
        if wanted & {"near", "far"}:
            near = pick_expiry(stamp, stamp, least)
            for _ in range(ahead):
                near = pick_expiry(stamp, near + pd.Timedelta(minutes=1), 0.0)
            out["near"] = near
            if "far" in wanted:
                out["far"] = pick_expiry(stamp, near + pd.Timedelta(minutes=1), 0.0)
        for series in wanted - {"near", "far"}:
            kind, n = series_kind(series)
            at = pick_expiry(stamp, stamp, least, kind)
            for _ in range(n):
                at = pick_expiry(stamp, at + pd.Timedelta(minutes=1), 0.0, kind)
            out[series] = at
        return out

    def atm_at(spot, stamp) -> float:
        """The at-the-money strike: nearest the index, or its month's future (at its fair price: futures are not in
        the index's candles)."""
        if play.atm_from == "futures":
            month = pick_expiry(stamp, stamp, 0.0, "monthly")
            spot = _Pricer.price(pricer, {"type": "FUT"}, spot, stamp, month)
        return round(spot / step) * step

    held = {"vix": set(), "premium": set(), "leg_price": set(), "exit_day": set(), "move": set(),
            "enter": set()}                             # days an entry was held back, by which rule
    vix_raw = vix.sort_index()
    vix_seen: dict = {}
    dte_today: dict = {}

    def vix_on(day, close: bool) -> float | None:
        """India VIX known on ``day``: the previous session's close, or (``close``) that day's own close."""
        key = (day, close)
        if key not in vix_seen:
            part = vix_raw[vix_raw.index <= day] if close else vix_raw[vix_raw.index < day]
            part = part.dropna()
            vix_seen[key] = float(part.iloc[-1]) if len(part) and (not close or part.index[-1] == day) else None
        return vix_seen[key]

    premium_words = SERIES.get(entry_filter.premium_series, "").lower()

    def entry_ok(stamp, spot) -> bool:
        """Whether the entry conditions let a position open at ``stamp`` (index at ``spot``)."""
        if not entry_filter.active:
            return True
        day = stamp.normalize()
        if entry_filter.vix_entry and entry_filter.vix_blocks_entry(vix_on(day, False)):
            held["vix"].add(day)
            return False
        if entry_filter.premium:
            series = entry_filter.premium_series
            expiry = series_expiries(stamp, {series})[series]
            atm = round(spot / step) * step
            total = sum(pricer.price({"type": t, "strike": float(atm)}, spot, stamp, expiry) for t in ("CE", "PE"))
            if entry_filter.premium_blocks_entry(total, premium_words):
                held["premium"].add(day)
                return False
        return True

    def vix_exit(i, stamp) -> str | None:
        """The outer VIX band's close reason at candle ``i``: on the day's last candle, by that day's VIX close."""
        if not entry_filter.vix_exit:
            return None
        if i + 1 < len(bars) and days_index[i + 1] == days_index[i]:
            return None
        return entry_filter.vix_closes(vix_on(days_index[i], True))

    def rules_of(g) -> ExitRules:
        """A leg's exit rules: its own when it has them, else the rules shared by every leg."""
        return g.get("rules") or leg_exits

    def enter_late(g, i, mid) -> None:
        """Open a leg that waited, at its model price ``mid`` (the price source is the last one read)."""
        nonlocal cash, total_charges
        if g["type"] != "FUT":
            pricer.count()
            g["source"] = pricer.source
        g.update(entry=fill_at(mid, g["action"] > 0, g["type"]), mid=mid, best=mid, open=True, wait=False, reopened_i=i)
        slipped(mid, g["entry"], book["qty"] * g["ratio"])
        g["at_time"] = stamps[i]
        fee = leg_fee(g, "BUY" if g["action"] > 0 else "SELL", g["entry"])
        g["paid"] = g.get("paid", 0.0) + fee
        cash -= fee
        total_charges += fee
        book["fees"] += fee
        if g["type"] != "FUT":
            book["net_open"] += -g["action"] * g["ratio"] * g["entry"] * book["qty"]

    def breakout(g, i, stamp) -> None:
        """Follow a leg that waits for a range breakout or a price move through this candle, and open it at its level
        (at the open when the candle opened past it)."""
        moment, e = stamp.time(), g["enter"]
        if moment < (g["at"] or t_entry):
            return
        if g["until"] is not None and moment >= g["until"]:
            g["wait"] = False
            return
        if "seen" not in g:
            strike = g["strike"] if g["at"] is None else leg_strike(g, opens[i], stamp, g["expiry"])
            if not strike:
                return
            g["strike"], g["seen"] = strike, {}
        on_index = e["kind"] == "range" and e["of"] == "index"
        first, low, high = (opens[i], lows[i], highs[i]) if on_index else premium_range(g, i, stamp)
        hit = legplay.watch(e, g["seen"], f"{moment:%H:%M}", first, low, high)
        if hit is None:
            return
        level, way = hit
        at = first if (first - level) * way >= 0 else level
        if on_index:
            strike = leg_strike(g, at, stamp, g["expiry"])
            if not strike:
                return
            mid = leg_price({**g, "strike": strike}, i, at, stamp)
        else:
            strike, mid = g["strike"], at
        if price_blocks(g, mid):
            return                              # outside its entry prices: it keeps waiting
        g["strike"] = strike
        enter_late(g, i, mid)

    def timed_legs(i, stamp, after_stops: bool) -> None:
        """Leg entry times (before the stops: a waiting leg is bought or sold at this candle's open, at the strike
        its entry rule picks now) and leg exit times (after them: closed at this candle's close)."""
        moment = stamp.time()
        for g in list(book["legs"]):
            if not after_stops and g.get("wait") and g.get("enter"):
                breakout(g, i, stamp)
            elif not after_stops and g.get("wait") and moment >= g["at"]:
                if g["until"] is not None and moment >= g["until"]:
                    g["wait"] = False                   # its whole time went by inside one candle: never opened
                    continue
                if g["type"] != "FUT":
                    strike = leg_strike(g, opens[i], stamp, g["expiry"])
                    mid = pricer.price({**g, "strike": strike}, opens[i], stamp, g["expiry"]) if strike else None
                    if not strike or price_blocks(g, mid):
                        continue                        # outside its entry prices: it waits, up to its exit time
                    g["strike"] = strike
                enter_late(g, i, pricer.price(g, opens[i], stamp, g["expiry"]))
            elif after_stops and g["until"] is not None and moment >= g["until"]:
                g["rearm"] = None
                if g["open"]:
                    close_leg(g, pricer.price(g, closes[i], stamp, g["expiry"]))
                    if g["type"] != "FUT":
                        pricer.count()

    def leg_strike(x, spot, stamp, expiry) -> float | None:
        """An option leg's strike for an entry now: so many strikes from the money, or (``near_price``) the money or
        out-of-the-money strike priced nearest that price; None when no strike is priced at least (or at most) it."""
        atm = atm_at(spot, stamp)
        target = x.get("near_price")
        if target:
            priced = []
            for n in premium_offsets(x["type"]):
                strike = atm + n * step
                if strike < step:
                    break
                price = pricer.price({"type": x["type"], "strike": float(strike)}, spot, stamp, expiry)
                priced.append((n, price))
                if price < target / 2:
                    break                       # further out only gets cheaper
            n = nearest_price(priced, target, x.get("price_rule") or "near")
            if n is not None:
                return float(atm + n * step)
            if x.get("price_rule"):
                return None
        return float(max(atm + x["n"] * step, step))

    def open_book(i, spot, stamp, strikes=None, flip=False):
        """Open the position. ``strikes`` (by leg) reuses strikes already picked; ``flip`` opens the opposite one."""
        nonlocal cash, total_charges, skipped, book
        exit_on = None
        if exit_weekday is not None:
            exit_on = exit_day(stamp.date(), exit_weekday, trading)
        elif exit_expiry:
            kind, n = series_kind(exit_expiry)
            at = stamp.normalize() + pd.Timedelta(days=1)
            for _ in range(n + 1):
                at = pick_expiry(stamp, at, 0.0, kind) + pd.Timedelta(minutes=1)
            exit_on = days_before(at.date(), exit_days_before, trading)
            if exit_on <= stamp.date():
                held["exit_day"].add(stamp.normalize())
                return False                    # it would have to leave today
        now_specs = [{**x, "idx": n} for n, x in enumerate(legplay.flipped(specs) if flip else specs)]
        if again_today["opened"]:                # a re-entry: legs whose own time is over are left out
            now_specs = [x for x in now_specs if not (leg_time(x.get("until")) and stamp.time() >= leg_time(x["until"]))]
            if not now_specs:
                return                          # every leg's own time is over: nothing is left to enter again
        options = [x for x in now_specs if x["type"] != "FUT"]
        dates = series_expiries(stamp, {x["series"] for x in options} or {"near"})
        # The position settles at its earliest leg's expiry; a leg on a later one is sold back then.
        expiry = min(dates[x["series"]] for x in options) if options else dates["near"]
        legs = []
        for x in now_specs:
            kind = x["type"]
            leg_expiry = dates[x["series"]] if kind != "FUT" else expiry
            strike = 0.0 if kind == "FUT" else (strikes or {}).get(x["idx"]) or leg_strike(x, spot, stamp, leg_expiry)
            if strike is None:
                held["leg_price"].add(stamp.normalize())
                return False                    # no strike is priced as its rule asks: try again later
            leg = {"action": x["action"], "type": kind, "strike": float(strike), "ratio": x["ratio"], "series": x["series"],
                   "expiry": leg_expiry, "open": True, "n": x["n"], "idx": x["idx"],
                   "rules": x.get("rules"), "at": leg_time(x.get("at")), "until": leg_time(x.get("until")),
                   "filled": x.get("filled", False),
                   **{k: x[k] for k in ("near_price", "price_rule", "min_price", "max_price", "enter") if x.get(k)}}
            mid = pricer.price(leg, spot, stamp, leg["expiry"])
            # A leg with a later entry time waits: its strike is picked, and its price paid, when that time comes.
            leg["wait"] = bool(leg.get("enter")) or (leg["at"] is not None and stamp.time() < leg["at"])
            if not leg["wait"] and price_blocks(leg, mid):
                held["leg_price"].add(stamp.normalize())
                return False                    # a leg is outside its entry prices: try again later
            if kind != "FUT" and not leg["wait"]:
                pricer.count()
                leg["source"] = pricer.source
            leg["entry"] = fill_at(mid, x["action"] > 0, kind)
            leg["mid"] = leg["best"] = mid
            leg["reentries_left"], leg["targets_left"] = rules_of(leg).reentry, rules_of(leg).target_reentry
            if leg["wait"]:
                leg["open"] = False
            legs.append(leg)
        margin = estimate_margin(legs, spot, qty, margin_pct, underlying, stamp)
        if margin > cash:
            skipped += 1
            if pricer.used is not None:             # nothing was filled
                for g in legs:
                    if g["type"] != "FUT" and not g["wait"]:
                        pricer.used[g.get("source", "model")] -= 1
            return
        spent.update(brokerage=0.0, slippage=0.0)
        for g in legs:
            if not g["wait"]:
                slipped(g["mid"], g["entry"], qty * g["ratio"])
                g["at_time"] = stamp
            g["paid"] = 0.0 if g["wait"] else leg_fee(g, "BUY" if g["action"] > 0 else "SELL", g["entry"], qty)
        fees = sum(g["paid"] for g in legs)
        cash -= fees
        total_charges += fees
        net = sum(-g["action"] * g["ratio"] * g["entry"] for g in legs
                  if g["type"] != "FUT" and not g["wait"]) * qty     # + credit, − debit
        book = {"legs": legs, "expiry": expiry, "opened_i": i, "margin": margin, "net_open": net, "fees": fees,
                "realised": 0.0, "stopped": 0, "reentries": 0, "spot": spot, "qty": qty, "lots": lots, "done": 0,
                "partials": [], "bought": lots, "adds_done": 0, "adds": [], "floor": None, "peak": 0.0,
                # the loss the first entry's whole-position stoploss planned, in rupees (0: none set)
                "risk": max(stop_rs, stop_pct / 100 * (margin if on_capital else abs(net) or margin))
                if (stop_rs or stop_pct) else 0.0,
                "exit_on": exit_on, "flip": flip, "dte": days_to_expiry(stamp), "vix": vix_on(stamp.normalize(), False)}
        return True

    def settle_leg(g, price, size, side_fee=True, extra=0) -> float:
        """Close ``size`` (lots open × lot size) of a leg, and ``extra`` added to it alone, at ``price``; returns
        the fill."""
        nonlocal cash, total_charges
        fill = fill_at(price, g["action"] < 0, g["type"], market=side_fee or g["type"] == "FUT")
        if g["type"] != "FUT" and price <= 0:
            fill = 0.0
        slipped(price, fill, size * g["ratio"] + extra)
        pnl = g["action"] * (fill - g["entry"]) * (size * g["ratio"] + extra)
        fee = leg_fee(g, "SELL" if g["action"] > 0 else "BUY", max(fill, 0.05), size, extra) \
            if side_fee and (fill > 0 or g["type"] == "FUT") else 0.0
        cash += pnl - fee
        total_charges += fee
        book["fees"] += fee
        book["realised"] += pnl
        g["pnl"] = g.get("pnl", 0.0) + pnl
        g["paid"] = g.get("paid", 0.0) + fee
        return fill

    def close_leg(g, price, side_fee=True):
        g["open"], g["exit"] = False, settle_leg(g, price, book["qty"], side_fee, g.get("extra", 0))

    def mtm(spot, stamp):
        return sum(g["action"] * (pricer.price(g, spot, stamp, g["expiry"]) - g["entry"]) * units(g)
                   for g in book["legs"] if g["open"])

    def first(g) -> float:
        """A leg's first entry price: profit levels are measured from it."""
        return g.get("first", g["entry"])

    def per_lot(spot, stamp, unit=None) -> float | None:
        """The open legs' profit for one lot of the position, from the first entry: rupees, or % of their premium
        (the margin when nil)."""
        unit = unit or steps.unit
        open_legs = [g for g in book["legs"] if g["open"]]
        if not open_legs:
            return None
        prices = {id(g): pricer.price(g, spot, stamp, g["expiry"]) for g in open_legs}
        pnl = sum(g["action"] * (prices[id(g)] - first(g)) * lot_size * g["ratio"] for g in open_legs)
        if unit == "rs":
            return pnl
        base = abs(sum(-g["action"] * g["ratio"] * first(g) for g in open_legs if g["type"] != "FUT")) * lot_size
        base = base or book["margin"] / book["lots"]
        return pnl / base * 100 if base else None

    def book_part(i, spot, stamp, n):
        """Close ``n`` lots of every open leg: the sold legs and their hedges together."""
        nonlocal steps_booked
        before = book["realised"] - book["fees"]
        for g in book["legs"]:
            if g["open"]:
                settle_leg(g, pricer.price(g, spot, stamp, g["expiry"]), n * lot_size)
                if g["type"] != "FUT":
                    pricer.count()
        book["lots"] -= n
        book["qty"] = book["lots"] * lot_size
        steps_booked += 1
        book["partials"].append({"date": stamp.strftime("%Y-%m-%d %H:%M"), "lots": n, "quantity": n * lot_size,
                                 "price": round(spot, 2), "pnl": round(book["realised"] - book["fees"] - before, 2),
                                 "why": f"profit step {book['done']}"})

    def addable() -> bool:
        """Adds are made only to the first entry as it was: every leg open, none stopped or entered again, no
        profit step booked."""
        return (book["done"] == 0 and not book["stopped"] and not book["reentries"]
                and all(g["open"] for g in book["legs"]))

    def add_record(stamp, lots_added, why, price=None):
        book["adds"].append({"date": stamp.strftime("%Y-%m-%d %H:%M"), "lots": lots_added,
                             "quantity": lots_added * lot_size, **({"price": round(price, 2)} if price else {}),
                             "why": why})

    def grow(g, mid, add_units):
        """Open ``add_units`` more of leg ``g`` at its model price ``mid``; its entry becomes the average."""
        nonlocal cash, total_charges
        fill = fill_at(mid, g["action"] > 0, g["type"])
        g.setdefault("first", g["entry"])
        before = units(g)
        g["entry"] = (g["entry"] * before + fill * add_units) / (before + add_units)
        fee = charge(g["type"], "BUY" if g["action"] > 0 else "SELL", add_units, fill)
        slipped(mid, fill, add_units)
        if g["type"] != "FUT":
            pricer.count()
        g["paid"] = g.get("paid", 0.0) + fee
        cash -= fee
        total_charges += fee
        book["fees"] += fee
        return fill

    def add_position(i, spot, stamp) -> None:
        """Add the next level's lots of every leg, bought legs first, when equity covers the larger position."""
        nonlocal adds_made, adds_skipped
        n = adds.lots()[book["adds_done"]]
        book["adds_done"] += 1
        mids = {id(g): pricer.price(g, spot, stamp, g["expiry"]) for g in book["legs"]}
        need = estimate_margin([{**g, "entry": mids[id(g)]} for g in book["legs"]], spot,
                               (book["lots"] + n) * lot_size, margin_pct, underlying, stamp)
        if need > cash + mtm(spot, stamp):
            adds_skipped += 1
            add_record(stamp, 0, f"add {book['adds_done']} skipped: margin short")
            return
        for g in sorted(book["legs"], key=lambda x: x["action"] < 0):        # bought legs first
            grow(g, mids[id(g)], n * lot_size * g["ratio"])
        book["lots"] += n
        book["bought"] += n
        book["qty"] = book["lots"] * lot_size
        book["margin"] = need
        adds_made += 1
        book["floor"] = floor_after(book["risk"], adds.stop_after)
        add_record(stamp, n, f"add {book['adds_done']}: {n} lot{'s' if n != 1 else ''} of every leg", spot)

    def add_leg(i, g, spot, stamp) -> None:
        """Add the next level's lots of one bought option leg, when equity covers its premium."""
        nonlocal adds_made, adds_skipped
        n = adds.lots()[g.get("adds_done", 0)]
        g["adds_done"] = g.get("adds_done", 0) + 1
        mid = pricer.price(g, spot, stamp, g["expiry"])
        premium = n * lot_size * fill_at(mid, True, g["type"])
        if book["margin"] + premium > cash + mtm(spot, stamp):
            adds_skipped += 1
            add_record(stamp, 0, f"add {g['adds_done']} to the bought {g['strike']:g} {g['type']} skipped: money short")
            return
        fill = grow(g, mid, n * lot_size)
        g["extra"] = g.get("extra", 0) + n * lot_size
        book["margin"] += premium
        adds_made += 1
        book["floor"] = floor_after(book["risk"], adds.stop_after)
        add_record(stamp, n, f"add {g['adds_done']}: {n} lot{'s' if n != 1 else ''} of the bought {g['strike']:g} "
                             f"{g['type']}", fill)

    def take_adds(i, stamp) -> None:
        if not adds.active or not addable() or (intraday and not night and stamp.time() >= t_exit):
            return
        spot = closes[i]
        if adds.scope == "position":
            while book["adds_done"] < len(adds.levels):
                profit = per_lot(spot, stamp, adds.unit)
                if profit is None or not adds.due(profit, book["adds_done"]):
                    return
                add_position(i, spot, stamp)
            return
        for g in [x for x in book["legs"] if x["action"] > 0 and x["type"] != "FUT" and x["open"]]:
            while g.get("adds_done", 0) < len(adds.levels):
                price = pricer.price(g, spot, stamp, g["expiry"])
                start = first(g)
                gain = ((price - start) / start * 100 if start else 0.0) if adds.unit == "pct" \
                    else (price - start) * lot_size * g["ratio"]
                if gain < adds.levels[g.get("adds_done", 0)]:
                    break
                add_leg(i, g, spot, stamp)

    def trade_facts(running: dict | None = None) -> dict:
        """What the result page filters and explains a trade by: its cost by part, the day it was entered on, its legs."""
        legs = []
        for g in book["legs"]:
            if "at_time" not in g:
                continue                            # it never entered
            out = running.get(id(g)) if running and g["open"] else g.get("exit")
            legs.append({"side": "BUY" if g["action"] > 0 else "SELL", "type": g["type"], "strike": g["strike"],
                         "expiry": f"{g['expiry']:%Y-%m-%d}", "quantity": units(g), "entry": round(g["entry"], 2),
                         "entry_time": f"{g['at_time']:%Y-%m-%d %H:%M}", "exit": None if out is None else round(out, 2)})
        return {"charges": round(book["fees"], 2), "brokerage": round(spent["brokerage"], 2),
                "slippage": round(spent["slippage"], 2), "dte": book["dte"], "vix": book["vix"], "legs": legs}

    def close_book(i, spot, stamp, reason, at_expiry=False):
        nonlocal book, inside
        if inside is not None and not at_expiry:
            spot, fills = inside                         # the whole position's stop or target, inside the candle
        else:
            fills = None
        inside = None
        if any(g.get("enter") for g in book["legs"]) and not any(g["open"] or "exit" in g for g in book["legs"]):
            held["enter"].add(stamp.normalize())        # every leg waited and none entered: no trade
            book = None
            return
        what = ("stop" if reason in STOP_REASONS else "target" if reason in ("target", "target in ₹") else "")
        rule = play.again(what) if intraday and not night and not at_expiry else None
        if rule and again_today[what] < rule["times"]:
            again_today[what] += 1
            again_today["next"] = {"after": stamp + candle + pd.Timedelta(minutes=rule["wait"]), "what": what,
                                   "strikes": {g["idx"]: g["strike"] for g in book["legs"] if g["type"] != "FUT"}
                                   if rule["mode"] == "same" else None,
                                   "flip": book["flip"] != (rule["mode"] == "opposite")}
        for g in book["legs"]:
            if g["open"]:
                if fills is not None:
                    close_leg(g, fills[id(g)])
                    if g["type"] != "FUT":
                        pricer.count()
                elif at_expiry and g["expiry"] > book["expiry"]:
                    # A later-expiry leg of a calendar or diagonal is sold back at the near expiry's close.
                    close_leg(g, pricer.price(g, spot, book["expiry"], g["expiry"]))
                    pricer.count()
                elif at_expiry:
                    price = (max(spot - g["strike"], 0) if g["type"] == "CE" else max(g["strike"] - spot, 0)
                             if g["type"] == "PE" else spot)
                    close_leg(g, price, side_fee=g["type"] == "FUT")
                    if g["type"] != "FUT" and pricer.used is not None:
                        pricer.used["expiry"] += 1
                else:
                    close_leg(g, pricer.price(g, spot, stamp, g["expiry"]))
                    if g["type"] != "FUT":
                        pricer.count()
        pnl = book["realised"] - book["fees"]
        strikes = _label([g for g in book["legs"] if not g.get("wait")] or book["legs"], book["expiry"])
        fmt = "%Y-%m-%d %H:%M" if intraday else "%Y-%m-%d"
        trades.append({"contract": f"{underlying} {book['expiry']:%d %b} {strikes}", "entry_date": stamps[book["opened_i"]].strftime(fmt),
                       "exit_date": stamp.strftime(fmt), "quantity": qty, "lots": lots, "entry_price": round(book["net_open"] / qty, 2),
                       "exit_price": round(spot, 2), "pnl": round(pnl, 2),
                       "return_pct": round(pnl / book["margin"] * 100, 2) if book["margin"] else None,
                       "days": int((stamp - stamps[book["opened_i"]]).days), "exit": reason, "legs_stopped": book["stopped"],
                       "reentries": book["reentries"], "margin": round(book["margin"], 0), "open": False, **trade_facts(),
                       **({"entry_after": book["entry_after"]} if book.get("entry_after") else {}),
                       **({"slots_locked": book["slot_locks"]} if book.get("slot_locks") else {}),
                       **({"partials": book["partials"]} if book["partials"] else {}),
                       **({"adds": book["adds"]} if book["adds"] else {})})
        if book["bought"] != lots:
            trades[-1].update(lots=book["bought"], quantity=book["bought"] * lot_size)
        book = None

    def in_scope(g) -> bool:
        if g.get("rules") is not None:
            return g["type"] != "FUT"          # its own rules, whichever side it is
        return g["type"] != "FUT" and (leg_scope == "all" or (g["action"] < 0) == (leg_scope == "sold"))

    def premium_range(g, i, stamp) -> tuple[float, float, float]:
        """The leg's premium at this candle's open, lowest and highest point."""
        return pricer.range(g, stamp, opens[i], lows[i], highs[i])

    def reopen(g, i, stamp, price_mid):
        """Open the leg again (a re-entry), as a new leg of the same book."""
        nonlocal cash, total_charges
        leg = {k: v for k, v in g.items() if k not in ("exit", "rearm", "first", "extra", "adds_done", "pnl", "paid", "cost_i")}
        leg["entry"] = fill_at(price_mid, g["action"] > 0, g["type"])
        leg["mid"] = leg["best"] = price_mid
        slipped(price_mid, leg["entry"], book["qty"] * leg["ratio"])
        leg["open"], leg["at_time"] = True, stamps[i]
        leg[g["rearm"]["count"]] -= 1
        leg["reopened_i"] = i
        fee = leg_fee(leg, "BUY" if leg["action"] > 0 else "SELL", leg["entry"])
        leg["paid"] = fee
        cash -= fee
        total_charges += fee
        book["fees"] += fee
        book["reentries"] += 1
        g["rearm"] = None
        book["legs"].append(leg)

    def check_reentries(i, stamp):
        """Legs stopped out earlier that may enter again on this candle."""
        for g in list(book["legs"]):
            rearm = g.get("rearm")
            if not rearm or rearm["after"] >= i:
                continue
            if g.get("until") is not None and stamp.time() >= g["until"]:
                g["rearm"] = None                   # past the leg's own exit time: no re-entry
                continue
            if not play.may_reenter(f"{stamp:%H:%M}"):
                g["rearm"] = None
                continue
            if stamp < rearm["not_before"]:
                continue
            if rearm["mode"] in ("at_once", "same_strike"):
                # Straight away: at the same strike, or the one the entry rule picks from the index now.
                strike = g["strike"] if rearm["mode"] == "same_strike" else leg_strike(g, opens[i], stamp, g["expiry"])
                if not strike:
                    continue
                fresh = {**g, "strike": strike}
                reopen(fresh, i, stamp, pricer.price(fresh, opens[i], stamp, g["expiry"]))
                pricer.count()
                g["rearm"] = None
                continue
            # When the premium is back at the earlier entry price: the same strike, filled at that price.
            first, low, high = premium_range(g, i, stamp)
            level = rearm["price"]
            if rearm["up"] and high >= level:
                reopen(g, i, stamp, max(first, level))
                pricer.count()
            elif not rearm["up"] and low <= level:
                reopen(g, i, stamp, min(first, level))
                pricer.count()

    def rearm_after(g, i, stamp, target: bool) -> None:
        """Let a leg closed by its stoploss (or ``target``) enter again, when its rules say so."""
        rules, count = rules_of(g), "targets_left" if target else "reentries_left"
        if g.get(count, 0) <= 0:
            return
        g["rearm"] = {"price": g["mid"], "after": i, "count": count, "up": (g["action"] > 0) != target,
                      "mode": rules.target_mode if target else rules.reentry_mode,
                      "not_before": stamp + pd.Timedelta(minutes=rules.target_wait if target else rules.reentry_wait)
                      + candle if intraday else stamp}

    def leg_closed(g, i) -> None:
        """One leg hit its own stoploss or target: the other legs' stoploss moves to their entry price."""
        if not play.others_cost:
            return
        for x in book["legs"]:
            if x is g or not x["open"] or x["type"] == "FUT" or legplay.covers(x, book["legs"], lambda y: y["open"]):
                continue
            if play.others_cost == "all" or (in_scope(x) and rules_of(x).stop_loss):
                x.setdefault("cost_i", i)

    def path_exit(i, stamp, base, targets: bool) -> str | None:
        """The whole position's stoploss (and, with ``targets``, its target) reached inside the candle, as the live
        algo watching the price would see it. The open legs are priced along the index's move from the open to the
        candle's low and high (the model's move, anchored to each leg's price at the close); the first level the
        profit and loss crosses closes every leg at the prices there, or at the open's when it opened past it.
        Sets ``inside`` (the index level and the legs' prices) for ``close_book``."""
        nonlocal inside
        down = [(lvl, why) for lvl, why in ((-stop_rs if stop_rs else None, "stoploss in ₹"),
                                            (-stop_pct / 100 * base if stop_pct else None, "stoploss"),
                                            (book["floor"], "stoploss moved after adding")) if lvl is not None]
        up = [(lvl, why) for lvl, why in ((target_rs if target_rs else None, "target in ₹"),
                                          (target_pct / 100 * base if target_pct else None, "target")) if lvl is not None]
        if not targets:
            up = []
        if not down and not up:
            return None
        legs_open = [g for g in book["legs"] if g["open"]]
        anchor = {id(g): pricer.price(g, closes[i], stamp, g["expiry"]) for g in legs_open}
        model = {id(g): _Pricer.price(pricer, g, closes[i], stamp, g["expiry"]) for g in legs_open}

        def prices_at(x):
            return {id(g): max(anchor[id(g)] + _Pricer.price(pricer, g, x, stamp, g["expiry"]) - model[id(g)],
                               0.0 if g["type"] != "FUT" else -math.inf) for g in legs_open}

        def running(x):
            at = prices_at(x)
            return book["realised"] + sum(g["action"] * (at[id(g)] - g["entry"]) * units(g) for g in legs_open)

        start, ends = opens[i], (lows[i], highs[i])
        at_start = running(start)
        for levels, worse in ((down, lambda a, b: a <= b), (up, lambda a, b: a >= b)):
            if not levels:
                continue
            # The first level crossed: the highest loss level on the way down, the lowest target on the way up.
            level, why = max(levels) if levels is down else min(levels)
            if worse(at_start, level):
                inside = (start, prices_at(start))
                return why
            hit = [x for x in ends if worse(running(x), level)]
            if not hit:
                continue
            far = min(hit, key=running) if levels is down else max(hit, key=running)
            lo, hi = start, far
            for _ in range(40):                          # the index level where the profit crosses the level
                mid = (lo + hi) / 2
                if worse(running(mid), level):
                    hi = mid
                else:
                    lo = mid
            inside = (hi, prices_at(hi))
            return why
        return None

    def leg_price(g, i, x, stamp) -> float:
        """A leg's premium with the index at ``x`` inside candle ``i``: the model's move from the close, anchored to
        the leg's price at the close (as ``path_exit``)."""
        anchor = pricer.price(g, closes[i], stamp, g["expiry"])
        moved = _Pricer.price(pricer, g, x, stamp, g["expiry"]) - _Pricer.price(pricer, g, closes[i], stamp, g["expiry"])
        return max(anchor + moved, 0.0) if g["type"] != "FUT" else anchor + moved

    def index_where(g, i, stamp, level) -> float:
        """The index level inside candle ``i`` where leg ``g``'s premium reaches ``level`` (the candle's close when
        the model does not cross it)."""
        start = opens[i]
        for end in (lows[i], highs[i]):
            a, b = leg_price(g, i, start, stamp) - level, leg_price(g, i, end, stamp) - level
            if a * b > 0:
                continue
            lo, hi = start, end
            for _ in range(40):
                mid = (lo + hi) / 2
                if (leg_price(g, i, lo, stamp) - level) * (leg_price(g, i, mid, stamp) - level) <= 0:
                    hi = mid
                else:
                    lo = mid
            return hi
        return closes[i]

    def slot_locks(i, stamp) -> None:
        """Lock profit for each leg time slot: the legs sharing their own times count on their own (realised plus
        open, after charges), and only they close when their profit falls to the locked level. Whole-day legs (no
        own times, such as hedges) are left out and stay open."""
        slots: dict = {}
        for g in book["legs"]:
            key = slot_of(g)
            if key is not None and not g.get("wait") and ("paid" in g):
                slots.setdefault(key, []).append(g)
        peaks, done = book.setdefault("slot_peak", {}), book.setdefault("slot_done", set())
        sells = any(g["action"] < 0 for g in book["legs"])
        for key, group in slots.items():
            if key in done or not any(g["open"] or g.get("rearm") for g in group):
                continue
            if sells and all(g["action"] > 0 for g in group):
                continue                     # hedges with their own times: not a slot of their own, they stay open
            net = sum(g.get("pnl", 0.0) - g.get("paid", 0.0) for g in group) + sum(
                g["action"] * (pricer.price(g, closes[i], stamp, g["expiry"]) - g["entry"]) * units(g)
                for g in group if g["open"])
            peaks[key] = max(peaks.get(key, 0.0), net)
            locked = lock.level(peaks[key])
            if locked is not None and net <= locked:
                done.add(key)
                book["slot_locks"] = book.get("slot_locks", 0) + 1
                for g in group:
                    g["rearm"] = None
                    if g["open"]:
                        close_leg(g, pricer.price(g, closes[i], stamp, g["expiry"]))
                        if g["type"] != "FUT":
                            pricer.count()

    def check_stops(i, stamp):
        """Each leg's own exit rules (at the candle's worst point), then the whole position's stop and target."""
        nonlocal inside
        if leg_exits.active or own_rules:
            for g in list(book["legs"]):
                ruled, at_cost = in_scope(g) and rules_of(g).active, g.get("cost_i", i) < i
                if not (g["open"] and (ruled or at_cost)) or g.get("reopened_i") == i:
                    continue
                side = g["action"]
                first, low, high = premium_range(g, i, stamp)
                stop, kind, goal = (rules_of(g) if ruled else ExitRules()).levels(g["mid"], g["best"], side)
                if at_cost:
                    stop, kind = legplay.cost_stop(stop, kind, g["mid"], side)
                worst, best_now = (low, high) if side > 0 else (high, low)
                stop_hit = stop is not None and (worst - stop) * side <= 0
                goal_hit = not stop_hit and goal is not None and (best_now - goal) * side >= 0
                paired = False                   # closed together with the sold legs it covers (``side``)
                if side > 0 and (stop_hit or goal_hit):
                    if hedge_exit == "all":
                        if any(x["open"] and x["action"] < 0 and x["type"] != "FUT" for x in book["legs"]):
                            # A bought leg covers a sold one: never closed alone (as the live algo does), so all go.
                            return f"{kind if stop_hit else 'target'} on a bought leg"
                    else:
                        covered = [x for x in book["legs"] if x["open"] and x["action"] < 0 and x["type"] == g["type"]]
                        if covered and hedge_exit == "hold":
                            # It covers a sold leg: its own rule waits until it no longer does (as the live algo).
                            g["best"] = max(g["best"], high)
                            continue
                        if covered:
                            # Its side closes: the sold legs of its type first, at the index level where its own
                            # level was reached, then the bought leg itself.
                            level = stop if stop_hit else goal
                            gapped = ((first - stop) * side <= 0) if stop_hit else ((first - goal) * side >= 0)
                            x_at = opens[i] if gapped else index_where(g, i, stamp, level)
                            for x in covered:
                                close_leg(x, leg_price(x, i, x_at, stamp))
                                pricer.count()
                            paired = True
                if stop_hit or goal_hit:
                    pricer.count()
                if (stop_hit or goal_hit) and play.on_leg_close == "all":
                    # Every leg goes with it, at the index level where this leg's own level was reached.
                    level = stop if stop_hit else goal
                    gapped = (first - level) * side * (1 if stop_hit else -1) <= 0
                    x_at = opens[i] if gapped else index_where(g, i, stamp, level)
                    others = {id(x): leg_price(x, i, x_at, stamp) for x in book["legs"] if x["open"] and x is not g}
                    close_leg(g, first if gapped else level)
                    book["stopped"] += 1 if stop_hit else 0
                    for x in book["legs"]:
                        x["rearm"], x["wait"] = None, False
                    inside = (x_at, others)
                    return f"{kind if stop_hit else 'target'} on one leg closes every leg"
                if stop_hit:
                    gapped = (first - stop) * side <= 0
                    close_leg(g, first if gapped else stop)
                    book["stopped"] += 1
                    if kind == "stoploss" and not paired:
                        rearm_after(g, i, stamp, target=False)
                    leg_closed(g, i)
                elif goal_hit:
                    gapped = (first - goal) * side >= 0
                    close_leg(g, first if gapped else goal)
                    if not paired:
                        rearm_after(g, i, stamp, target=True)
                    leg_closed(g, i)
                else:
                    g["best"] = max(g["best"], high) if side > 0 else min(g["best"], low)
        if book and lock.active and lock.per == "slot":
            slot_locks(i, stamp)
        whole_lock = lock.active and lock.per == "position"
        if book and (stop_pct or target_pct or stop_rs or target_rs or steps.active or book["floor"] is not None
                     or whole_lock):
            base = book["margin"] if on_capital else abs(book["net_open"]) or book["margin"]
            # Inside the candle: the stoploss always; the target once no profit step is left to take on the way up.
            why = path_exit(i, stamp, base, targets=book["done"] >= len(plan))
            if why:
                return why
            running = book["realised"] + mtm(closes[i], stamp)
            if whole_lock:
                # After the charges paid so far, as the live algo counts it.
                net = running - book["fees"]
                book["peak"] = max(book["peak"], net)
                locked = lock.level(book["peak"])
                if locked is not None and net <= locked:
                    return "profit lock"
            if stop_rs and running <= -stop_rs:
                return "stoploss in ₹"
            if stop_pct and running <= -stop_pct / 100 * base:
                return "stoploss"
            if book["floor"] is not None and running <= book["floor"]:
                return "stoploss moved after adding"
            if steps.active:
                profit = per_lot(closes[i], stamp)
                moved = steps.lock(book["done"])
                if profit is not None and moved is not None and profit <= moved:
                    return steps.lock_name(book["done"])
                while profit is not None and book["done"] < len(plan) and profit >= steps.levels[book["done"]]:
                    n = plan[book["done"]]
                    book["done"] += 1
                    if n >= book["lots"]:
                        return f"profit step {book['done']}"
                    book_part(i, closes[i], stamp, n)
                running = book["realised"] + mtm(closes[i], stamp)
            if target_rs and running >= target_rs:
                return "target in ₹"
            if target_pct and running >= target_pct / 100 * base:
                return "target"
        if adds.active and book:
            take_adds(i, stamp)
        return None

    def live(b) -> bool:
        """Whether the position still has an open leg, a stopped leg waiting to re-enter, or a leg waiting for its
        own entry time."""
        return any(g["open"] or g.get("rearm") or g.get("wait") for g in b["legs"])

    days_index = stamps.normalize()
    # "Exit days before expiry" counts trading sessions to the expiry day, holidays left out, as the F&O algo does.
    busday_holidays = sorted(str(pd.Timestamp(d).date()) for d in holidays)
    tried_day, stopped_i = None, None
    session_no = np.cumsum(np.r_[True, days_index[1:] != days_index[:-1]]) if len(bars) else np.zeros(0, int)
    t_last = pd.Timestamp("2000-01-01 15:25").time()          # an overnight entry opens up to here
    opened_session = None

    def dte_ok(stamp) -> bool:
        """Whether today is one of the chosen days to expiry (counted to the nearest expiry, as listed when known)."""
        if not dte:
            return True
        return dte_allowed(dte, days_to_expiry(stamp))

    def days_to_expiry(stamp) -> int:
        """Trading days from today to the nearest expiry, holidays left out: 0 on expiry day."""
        day = stamp.normalize()
        if day not in dte_today:
            nearest = pick_expiry(stamp, day, 0.0)
            dte_today[day] = int(np.busday_count(day.date(), nearest.date(), holidays=busday_holidays))
        return dte_today[day]

    def moved_enough(i, stamp) -> bool:
        """With an entry that waits for the combined premium to move: pick the strikes at the entry time, then hold
        the entry until their premium at a candle's open has moved enough."""
        nonlocal armed
        if not play.move:
            return True
        day = stamp.normalize()
        picks = [x for x in specs if x["type"] != "FUT"]
        dates = series_expiries(stamp, {x["series"] for x in picks})

        def premium(strikes) -> float:
            return legplay.combined([(x, pricer.price({"type": x["type"], "strike": strikes[n]}, opens[i], stamp,
                                                      dates[x["series"]])) for n, x in enumerate(specs) if x["type"] != "FUT"])

        if armed is None or armed["day"] != day:
            strikes = {n: leg_strike(x, opens[i], stamp, dates[x["series"]]) for n, x in enumerate(specs) if x["type"] != "FUT"}
            if not all(strikes.values()):
                held["leg_price"].add(day)
                return False
            armed = {"day": day, "strikes": strikes, "start": premium(strikes)}
            held["move"].add(day)
            return False
        if not legplay.move_reached(play.move, armed["start"], premium(armed["strikes"])):
            return False
        held["move"].discard(day)
        return True

    for i in range(len(bars)):
        stamp, spot = stamps[i], closes[i]
        if minutes is not None:
            pricer.bar = (stamp, int(candle.total_seconds() // 60), opens[i], closes[i])
        if night:
            moment = stamp.time()
            if book is not None and moment >= t_entry:
                tried_day = days_index[i]           # still holding at today's entry time: no second entry today
            if book is None and t_entry <= moment <= t_last and stamp.weekday() in weekdays and tried_day != days_index[i] \
                    and dte_ok(stamp) and entry_ok(stamp, opens[i]):
                if open_book(i, opens[i], stamp) is not False:
                    tried_day = days_index[i]           # held by a leg's entry prices: tried again next candle
                if book is not None:
                    opened_session = session_no[i]
            if book is not None:
                check_reentries(i, stamp)
                reason = check_stops(i, stamp) or vix_exit(i, stamp)
                later = session_no[i] > opened_session
                expired = stamp >= book["expiry"]
                if reason or expired or not live(book) or (later and (moment >= t_exit or session_no[i] > opened_session + 1)):
                    close_book(i, spot, stamp, reason or ("expiry" if expired else
                                                          "next-day exit" if live(book) else "all legs stopped"),
                               at_expiry=expired)
        elif intraday:
            moment = stamp.time()
            if again_today["day"] != days_index[i]:
                again_today.update(day=days_index[i], stop=0, target=0, next=None, opened=False)
            if book is None and t_entry <= moment < t_exit and stamp.weekday() in weekdays and tried_day != days_index[i] \
                    and dte_ok(stamp) and entry_ok(stamp, opens[i]) and moved_enough(i, stamp) \
                    and open_book(i, opens[i], stamp, (armed or {}).get("strikes")) is not False:
                tried_day, armed = days_index[i], None          # one entry a day (a price hold tries again)
            elif book is None and again_today["next"] and moment < t_exit and stamp >= again_today["next"]["after"]:
                step_in = again_today["next"]
                if not play.may_reenter(f"{moment:%H:%M}"):
                    again_today["next"] = None
                elif entry_ok(stamp, opens[i]):
                    again_today["opened"] = True
                    if open_book(i, opens[i], stamp, step_in["strikes"], step_in["flip"]) is not False:
                        again_today["next"] = None
                        if book is not None:
                            book["entry_after"] = step_in["what"]
                            positions_again += 1
            if book is not None:
                if moment < t_exit:
                    timed_legs(i, stamp, after_stops=False)
                    check_reentries(i, stamp)
                reason = check_stops(i, stamp)
                if book is not None and not reason:
                    timed_legs(i, stamp, after_stops=True)
                    reason = vix_exit(i, stamp)
                last_of_day = i + 1 == len(bars) or days_index[i + 1] != days_index[i]
                expired = stamp >= book["expiry"]
                if reason or moment >= t_exit or last_of_day or expired or not live(book):
                    close_book(i, spot, stamp, reason or ("expiry" if expired else "time exit" if live(book) or (
                        moment >= t_given_exit and any(g.get("filled") for g in book["legs"])) else
                                                          "every leg exited on its own rules"), at_expiry=expired)
        else:
            if book is not None:
                expiry_day = book["expiry"].normalize()
                if stamp.normalize() >= expiry_day:
                    settle = closes[i] if stamp.normalize() == expiry_day else opens[i]
                    close_book(i, settle, stamp, "expiry", at_expiry=True)
                else:
                    check_reentries(i, stamp + pd.Timedelta(hours=15, minutes=30))
                    reason = check_stops(i, stamp + pd.Timedelta(hours=15, minutes=30))
                    if book is not None and not reason:
                        reason = vix_exit(i, stamp)
                    days_left = np.busday_count(stamp.date(), expiry_day.date(), holidays=busday_holidays)
                    if reason:
                        close_book(i, spot, stamp + pd.Timedelta(hours=15, minutes=30), reason)
                        stopped_i = i
                    elif exit_days_before and not exit_expiry and days_left <= exit_days_before:
                        close_book(i, spot, stamp + pd.Timedelta(hours=15, minutes=30), "days before expiry")
                    elif book["exit_on"] is not None and stamp.date() >= book["exit_on"]:
                        close_book(i, spot, stamp + pd.Timedelta(hours=15, minutes=30),
                                   f"exit day ({exit_expiry_words(exit_expiry, exit_days_before)})" if exit_expiry else
                                   f"exit day ({WEEKDAY_NAMES[exit_weekday]})")
                    elif mode == "signal" and i > 0 and not want[i - 1]:
                        close_book(i, opens[i], stamp + pd.Timedelta(hours=9, minutes=15), "signal")
                    elif not live(book):
                        close_book(i, spot, stamp + pd.Timedelta(hours=15, minutes=30), "all legs stopped")
                        stopped_i = i
            if book is None:
                go = (mode == "positional" and stamp.weekday() in weekdays and dte_ok(stamp)) \
                    or (mode == "signal" and i > 0 and want[i - 1])
                # A stop or target closes the position for the day, as the live algo does: a signal entry waits for
                # the next candle rather than opening again at this candle's open.
                if go and stopped_i != i \
                        and not (trades and trades[-1]["exit_date"] == stamp.strftime("%Y-%m-%d") and mode == "positional") \
                        and entry_ok(stamp + pd.Timedelta(hours=9, minutes=15), opens[i]):
                    open_book(i, opens[i], stamp + pd.Timedelta(hours=9, minutes=15))
        if book is not None:
            in_market += 1
        equity[i] = cash + (mtm(spot, stamp if intraday else stamp + pd.Timedelta(hours=15, minutes=30)) if book else 0.0)

    if book is not None:
        last = stamps[-1] if intraday else stamps[-1] + pd.Timedelta(hours=15, minutes=30)
        running = book["realised"] + mtm(closes[-1], last) - book["fees"]
        strikes = _label(book["legs"], book["expiry"])
        trades.append({"contract": f"{underlying} {book['expiry']:%d %b} {strikes}", "entry_date": stamps[book["opened_i"]].strftime("%Y-%m-%d"),
                       "exit_date": None, "quantity": qty, "lots": lots, "entry_price": round(book["net_open"] / qty, 2), "exit_price": round(closes[-1], 2),
                       "pnl": round(running, 2), "return_pct": round(running / book["margin"] * 100, 2) if book["margin"] else None,
                       "days": int((stamps[-1] - stamps[book["opened_i"]]).days), "exit": "open", "legs_stopped": book["stopped"],
                       "reentries": book["reentries"], "margin": round(book["margin"], 0), "open": True,
                       **trade_facts({id(g): pricer.price(g, closes[-1], last, g["expiry"]) for g in book["legs"]}),
                       **({"partials": book["partials"]} if book["partials"] else {}),
                       **({"adds": book["adds"]} if book["adds"] else {})})
        if book["bought"] != lots:
            trades[-1].update(lots=book["bought"], quantity=book["bought"] * lot_size)
    curve = pd.Series(equity, index=stamps)
    hold = capital * bars["Close"] / bars["Close"].iloc[0]
    if intraday:
        curve, hold = curve.groupby(days_index).last(), hold.groupby(days_index).last()
        in_market = int(round(in_market / len(bars) * len(curve)))
    metrics = _metrics(curve, trades, params, total_charges, in_market)
    metrics.update(skipped_entries=skipped, legs_stopped=sum(t["legs_stopped"] for t in trades),
                   reentries=sum(t.get("reentries", 0) for t in trades), steps_booked=steps_booked,
                   adds_made=adds_made, adds_skipped=adds_skipped,
                   days_held_vix=len(held["vix"]), days_held_premium=len(held["premium"]),
                   days_held_leg_price=len(held["leg_price"]), positions_again=positions_again,
                   avg_margin=round(float(np.mean([t["margin"] for t in trades])), 0) if trades else None)
    return {"strategy": {"name": f"{name} · {mode}"}, "structure": structure, "mode": mode,
            "legs": [leg_out(x) for x in shown], "legs_text": legs_text(shown),
            "params": {"capital": capital, "risk_free_rate_pct": risk_free_rate_pct,
                       "exchange": exchange, **_schedule_params(mode, *given_times, weekdays, dte, min_days,
                                                                exit_days_before),
                       "margin_pct": margin_pct, "skew": skew, "lots": lots, "lot_size": lot_size, "k": k, "w": w, "expiry_kind": expiry_kind,
                       "expiry_ahead": ahead, "leg_sl_pct": leg_sl_pct, "stop_pct": stop_pct, "target_pct": target_pct, "pct_of": pct_of, "iv_scale": iv_scale,
                       "stop_rs": stop_rs, "target_rs": target_rs, "steps": steps.as_dict() if steps.active else None,
                       "adds": adds.as_dict() if adds.active else None,
                       "leg_exits": leg_exits.as_dict(), "leg_scope": leg_scope, "rr": rr or 0.0,
                       "hedge_exit": hedge_exit, "lock": lock.as_dict() if lock.active else None, "slippage_pct": slippage_pct, "slippage_pts": slip_pts,
                       "play": play.as_dict() if play.active else None,
                       "entry_filter": entry_filter.as_dict() if entry_filter.active else None,
                       **({"exit_expiry": exit_expiry_words(exit_expiry)} if exit_expiry else {}),
                       **({"exit_weekday": exit_weekday} if exit_weekday is not None else {})},
            "simulated": pricer.used is None or pricer.used["model"] > 0, "pricing": pricer.used, "warnings": gaps,
            "notes": ([f"Entry conditions: {entry_filter.text(premium_words)}. India VIX here is the day's: an entry reads "
                       f"the previous session's close, the close-all band the day's close. Days an entry was held back: "
                       f"{len(held['vix'])} by VIX, {len(held['premium'])} by the premium."] if entry_filter.active else [])
            + ([f"Days an entry was held back by a leg's entry prices: {len(held['leg_price'])}."]
               if any(x.get("min_price") or x.get("max_price") or x.get("price_rule") for x in specs) else [])
            + ([f"Entered the whole position again {positions_again} times. Each entry has its own stoploss, so one day "
                f"can lose several times that amount."] if play.after_stop or play.after_target else [])
            + ([f"Days the combined premium never moved enough to enter: {len(held['move'])}."] if play.move else [])
            + ([f"Days no waiting leg entered: {len(held['enter'])}."] if held["enter"] else [])
            + (["The ATM strike is taken from the future's fair price (index plus interest to the month's expiry): real "
                "futures prices are not in the index's candles."] if play.atm_from == "futures" else [])
            + (["Positional backtests run on day candles: they enter at the open and leave at the close of the exit "
                "day; the algo uses your entry and exit times."] if exit_weekday is not None or exit_expiry else [])
            + ([f"Entries not made because {exit_expiry_words(exit_expiry, exit_days_before)} was not after the entry "
                f"day: {len(held['exit_day'])}."] if held["exit_day"] else []),
            "symbol": underlying, "skipped_entries": skipped,
            "period": {"start": curve.index[0].strftime("%Y-%m-%d"), "end": curve.index[-1].strftime("%Y-%m-%d"),
                       "bars": len(bars), "days": len(curve)},
            "metrics": metrics, "buy_hold": _curve_stats(hold, params), "trades": trades, "equity": _points(curve),
            "buy_hold_equity": _points(hold), "benchmark_equity": None, "benchmark": None}


# -- payoff analyser ------------------------------------------------------------------------------------------------

def analyse(underlying: str, structure: str, *, spot: float, iv: float, days: float, far_days: float | None = None,
            k: int = 2, w: int = 4, lots: int = 1, lot_size: int = 65, margin_pct: float = 11.3,
            premiums: list | None = None, labels: list | None = None, rate: float = RATE, points: int = 241,
            legs=None, series_days: dict | None = None) -> dict:
    """Legs, premiums, payoff, breakevens, maximum profit and loss, Greeks and margin of one structure, now.

    Premiums are Black-Scholes at ``iv`` (a fraction, 0.14 for 14%) unless ``premiums`` gives one per leg (for example
    the last prices from the option chain; ``None`` in the list keeps the model price). A given option premium is
    valued at its own implied volatility (Greeks and today's curve), falling back to ``iv`` when no volatility gives
    that price. ``labels`` names where each given premium came from (default "given"). ``days`` is the calendar days
    to the near expiry; calendars and diagonals also need ``far_days`` (default ``days`` + 7 for weekly, + 28 beyond).
    The expiry payoff is at the near expiry; a later-expiry leg is valued then at ``iv``. Rupee figures are for
    ``lots`` × ``lot_size``. ``legs``: your own legs (see ``own_legs``) in place of the structure's.
    ``series_days``: calendar days to the expiry of each leg that names its own (``SERIES``, like "m2"); the payoff
    is then at the earliest leg's expiry.
    """
    legs, shifted = expiry_shift(legs, 0)
    if shifted:
        # Every option leg on the far expiry: the position is all on that one, so it is the expiry the payoff is at.
        days = far_days if far_days is not None else days + (7 if days <= 7 else 28)
        far_days = None
    specs = legs_for(structure, k, w, legs)
    spec = STRUCTURES.get(structure, {"name": strategy_name(structure, legs), "about": legs_text(specs)})
    if not spot > 0:
        raise ValueError("spot must be above zero")
    if not 0.01 <= iv <= 3:
        raise ValueError("volatility must be between 1% and 300%")
    if not 0 <= days <= 400:
        raise ValueError("days to expiry must be 0-400")
    if lots < 1 or lot_size < 1 or not 0 <= k <= 40 or not 1 <= w <= 60:
        raise ValueError("lots ≥ 1; short distance 0-40 strikes; wing 1-60 strikes")
    if legs is None and k < spec.get("min_k", 0):
        raise ValueError(f"{spec['name']} needs the legs at least {spec['min_k']} strike from the money (k); "
                         "at 0 it is a straddle.")
    has_far = any(x["series"] == "far" for x in specs)
    if has_far:
        far_days = far_days if far_days is not None else days + (7 if days <= 7 else 28)
        if not far_days > days:
            raise ValueError("the far expiry must be after the near one")
    if premiums is not None and (not isinstance(premiums, list) or len(premiums) != len(specs)):
        raise ValueError(f"premiums needs one value per leg ({len(specs)})")
    if labels is not None and (not isinstance(labels, list) or len(labels) != len(specs)):
        raise ValueError(f"labels needs one value per leg ({len(specs)})")
    step = STRIKE_STEP.get(underlying, 50)
    qty = lots * lot_size
    atm = round(spot / step) * step
    series_days = dict(series_days or {})
    for x in specs:
        own = x["type"] != "FUT" and x["series"] not in ("near", "far")
        if own and (not isinstance(series_days.get(x["series"]), (int, float)) or not 0 <= series_days[x["series"]] <= 400):
            raise ValueError(f"days to the {SERIES[x['series']].lower()} expiry are needed (0-400)")

    def days_of(series: str) -> float:
        return far_days if series == "far" else days if series == "near" else float(series_days[series])

    # The payoff is at the earliest leg's expiry; the legs on later ones are valued then.
    horizon = min((days_of(x["series"]) for x in specs if x["type"] != "FUT"), default=days)
    t_near = horizon / 365

    def years_left(leg, after_near: bool) -> float:
        total = days_of(leg["series"]) / 365
        return max(total - (t_near if after_near else 0.0), 0.0)

    def value(leg, s: float, years: float) -> float:
        if leg["type"] == "FUT":
            return s * (1 + rate * years)
        return bs_price(s, leg["strike"], years, leg["vol"], leg["type"], rate)

    legs = []
    for n, x in enumerate(specs):
        if x["type"] != "FUT" and atm + x["n"] * step <= 0:
            raise ValueError(f"{strike_words(x['n'])} is below zero at this index level. Choose a strike nearer the money.")
        leg = {**x, "strike": float(atm + x["n"] * step) if x["type"] != "FUT" else 0.0, "vol": iv,
               "implied": None}
        years = years_left(leg, False)
        model = value(leg, spot, years)
        given = premiums[n] if premiums is not None else None
        if given is not None:
            if isinstance(given, bool) or not isinstance(given, (int, float)) or given < 0:
                raise ValueError("each premium must be a number ≥ 0")
            label = labels[n] if labels is not None and labels[n] else "given"
            leg["entry"], leg["source"] = float(given), str(label)
            if leg["type"] != "FUT":
                leg["implied"] = implied_vol(float(given), spot, leg["strike"], years, leg["type"])
                if leg["implied"] and 0.01 <= leg["implied"] <= 3:
                    leg["vol"] = leg["implied"]
                else:
                    leg["implied"] = None
        else:
            leg["entry"], leg["source"] = model, "model"
        leg["days"] = days_of(x["series"]) if x["type"] != "FUT" else days
        greeks = (bs_greeks(spot, leg["strike"], years, leg["vol"], leg["type"], rate) if leg["type"] != "FUT"
                  else {"delta": 1.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0})
        leg["greeks"] = greeks
        legs.append(leg)

    def pnl_at(s: float, after_near: bool) -> float:
        """Position P&L in rupees at index level s: at the near expiry, or now (today's prices at s)."""
        total = 0.0
        for g in legs:
            years = years_left(g, after_near)
            worth = (_intrinsic(g["type"], g["strike"], s) if g["type"] != "FUT" and years <= 0 else value(g, s, years))
            total += g["action"] * g["ratio"] * (worth - g["entry"])
        return total * qty

    strikes = sorted({g["strike"] for g in legs if g["type"] != "FUT"})
    # Chart range: the strikes plus about four standard deviations of the move to the near expiry (at least 3%).
    reach = max(4 * spot * iv * math.sqrt(max(horizon, 1.0) / 365), 0.03 * spot, 2 * step)
    low = max(min(strikes + [spot]) - reach, step)
    high = max(strikes + [spot]) + reach
    grid = sorted(set(np.linspace(low, high, points).round(2).tolist()) | set(strikes) | {round(spot, 2)})
    at_expiry = [pnl_at(s, True) for s in grid]
    today = [pnl_at(s, False) for s in grid]

    # Breakevens: where the expiry P&L crosses zero (straight-line interpolation between grid points).
    breakevens = []
    for a, b, pa, pb in zip(grid, grid[1:], at_expiry, at_expiry[1:], strict=False):
        if pa == 0 and (not breakevens or abs(breakevens[-1] - a) > 1e-6):
            breakevens.append(a)
        elif pa * pb < 0:
            breakevens.append(a + (b - a) * (-pa) / (pb - pa))

    # Beyond the strikes the expiry P&L is a straight line (or flattens for a later-expiry leg); its slope far out
    # says whether profit or loss is unlimited on a rise. A fall stops at zero, so that end is always finite.
    far_up = max(strikes + [spot]) * 4
    slope_up = (pnl_at(far_up, True) - pnl_at(far_up * 0.99, True)) / (far_up * 0.01)
    floor = pnl_at(0.01, True)
    unlimited_profit = slope_up > 1e-3 * qty
    unlimited_loss = slope_up < -1e-3 * qty
    finite = at_expiry + [floor, pnl_at(far_up, True)]
    max_profit = None if unlimited_profit else max(finite)
    max_loss = None if unlimited_loss else min(finite)
    # Where on the index each extreme sits, as runs of levels {"from", "to"} at the near expiry. "from" 0 means the
    # run reaches down to a crash; "to" None means it carries on above the chart (flat beyond the last strike).
    levels = [(0.0, floor)] + list(zip(grid, at_expiry, strict=True)) + [(None, pnl_at(far_up, True))]

    def where(best: float | None) -> list[dict]:
        if best is None:
            return []
        tol = 0.01 + 1e-6 * abs(best)
        runs, run = [], None
        for lvl, p in levels:
            if abs(p - best) <= tol:
                run = run or {"from": lvl, "to": lvl}
                run["to"] = None if lvl is None else round(lvl, 2)
            elif run:
                runs.append(run)
                run = None
        if run:
            runs.append(run)
        return [r for r in runs if r["from"] is not None]   # far-out only: not a level a trader can act on

    # Chance of profit at the near expiry: lognormal index at iv with drift r (risk-neutral), over the profit zones.
    pop = None
    if t_near > 0:
        sd = iv * np.sqrt(t_near)
        mu = np.log(spot) + (rate - iv * iv / 2) * t_near

        def below(x):
            return 0.0 if x <= 0 else float(0.5 * (1 + math.erf((math.log(x) - mu) / (sd * math.sqrt(2)))))

        edges = [0.0] + breakevens + [math.inf]
        pop = 0.0
        for a, b in zip(edges, edges[1:], strict=False):
            mid = (a + b) / 2 if b != math.inf else max(a * 1.5, high * 1.5)
            if pnl_at(max(mid, 0.01), True) > 0:
                pop += (1.0 if b == math.inf else below(b)) - below(a)
        pop = round(pop * 100, 1)

    # Expected move: the index range one standard deviation either side of spot by the near expiry at the title IV
    # (lognormal, about a 68% chance of finishing inside).
    move = None
    if t_near > 0 and iv > 0:
        sd = iv * math.sqrt(t_near)
        move = {"low": round(spot * math.exp(-sd), 2), "high": round(spot * math.exp(sd), 2), "pct": round(sd * 100, 2)}

    net = sum(-g["action"] * g["ratio"] * g["entry"] for g in legs if g["type"] != "FUT")
    greeks = {name: round(sum(g["action"] * g["ratio"] * g["greeks"][name] for g in legs) * qty, 2)
              for name in ("delta", "gamma", "theta", "vega")}
    margin = estimate_margin([{**g, "years": g["days"] / 365} for g in legs], spot, qty, margin_pct, underlying)
    return {
        "structure": structure, "name": strategy_name(structure, legs), "about": spec["about"], "underlying": underlying,
        "legs_text": legs_text(specs),
        "spot": round(spot, 2), "atm": atm, "step": step, "iv_pct": round(iv * 100, 2), "days": days,
        "far_days": far_days if has_far else None, "horizon_days": horizon,
        "series_days": {x["series"]: days_of(x["series"]) for x in specs if x["type"] != "FUT"
                        and x["series"] not in ("near", "far")} or None, "lots": lots, "lot_size": lot_size, "quantity": qty,
        "legs": [{"side": "BUY" if g["action"] > 0 else "SELL", "type": g["type"], "strike": g["strike"] or None, "strikes": g["n"],
                  "lots": g["ratio"] * lots, "quantity": g["ratio"] * qty, "expiry": g["series"],
                  "days": g["days"], "premium": round(g["entry"], 2), "source": g["source"],
                  "iv_pct": None if g["type"] == "FUT" else round(g["vol"] * 100, 2), "iv_implied": g["implied"] is not None,
                  "delta": round(g["greeks"]["delta"], 4), "gamma": round(g["greeks"]["gamma"], 5),
                  "theta": round(g["greeks"]["theta"], 2), "vega": round(g["greeks"]["vega"], 2)} for g in legs],
        "net_premium": round(net, 2), "net_rupees": round(net * qty, 2),
        "credit": net > 0, "max_profit": None if max_profit is None else round(max_profit, 2),
        "max_loss": None if max_loss is None else round(max_loss, 2),
        "unlimited_profit": unlimited_profit, "unlimited_loss": unlimited_loss,
        "max_profit_at": where(max_profit), "max_loss_at": where(max_loss),
        "expected_move": move,
        "breakevens": [round(b, 2) for b in breakevens], "pop_pct": pop, "greeks": greeks,
        "margin": round(margin, 0),
        "reward_risk": (round(max_profit / -max_loss, 2) if max_profit is not None and max_loss not in (None, 0) and max_loss < 0
                        else None),
        "payoff": [{"spot": round(s, 2), "expiry": round(e, 2), "today": round(t, 2)} for s, e, t in zip(grid, at_expiry, today, strict=True)],
        "notes": (["Premiums are Black-Scholes at one volatility for every strike unless you type them in; real "
                   "out-of-the-money puts are dearer (skew)."] if any(g["source"] == "model" for g in legs) else [])
                 + ["Margin is an estimate. Check the broker's margin calculator (SPAN + exposure) before trading."]
                 + (["The later-expiry leg is valued at the near expiry at today's volatility; a fall in volatility "
                     "hurts a calendar or diagonal."] if has_far or len({x["series"] for x in specs if x["type"] != "FUT"}) > 1 else []),
    }
