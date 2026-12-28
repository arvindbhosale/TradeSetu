"""Adjusting a running option algo: close some of its legs and add others inside the same trade.

The algo carries on with the new legs. What the closed legs booked stays in the trade: the maximum loss, the target and
the % stoploss (of the first entry's premium or capital) are never reset, so an adjustment cannot make a trade lose more
than it was first allowed to. The breakevens follow by themselves (``breakeven.find`` counts booked profit and loss).

- **Order of work** (``_work_adjust``): buy the new bought legs, buy back the sold legs being closed, sell the new sold
  legs, then sell the bought legs no longer wanted. No sale goes out before its cover is held. A step that cannot be
  done stops the adjustment there, keeps what filled and says so. It runs inside ``_watch``, after every rule that
  closes the whole position, so those still act between two steps.
- **Limits**: no more sold than at the first entry, ``MAX_ADJUSTMENTS`` adjustments that add legs in one trade, no sold
  leg left without cover in live unless Settings allow it, and nothing that would set off the stoploss at once.
  Closing legs only is always allowed under the kill switch and does not count.
- After the first one, profit steps and automatic adds stop: both are counted in lots of the first legs. A leg waiting
  to re-enter after its stoploss no longer does, or it would come back on top of its replacement.
- **What the first legs would have made** (``shadow``) is followed to the end of the trade under the whole position's
  own stoploss and target, so the history shows whether adjusting paid.
- **Legs closed in the broker's app**: a live algo's legs are compared with the broker's positions about once a minute.
  A leg the broker no longer holds is reported, and ``match_broker`` books it closed at the broker's trade price.
"""

from __future__ import annotations

import contextlib
import copy
import logging
from datetime import timedelta

from . import breakeven, mcx, optstrat, quotecheck, risk, scalein, scaleout
from .algo import AlgoError
from .broker import OrderRejected, fees
from .kite import KiteError
from .margin import MarginUnavailable, basket, why_not
from .options import EXPIRY_CLOSE, SPOT

logger = logging.getLogger(__name__)

MAX_ADJUSTMENTS = 2                      # adjustments that add legs, in one trade
MAX_NEW_LEGS = 4
MAX_OPEN_LEGS = 10
OPEN_TRIES = 2                           # unfilled attempts on a new leg before the adjustment stops there
CLOSE_TRIES = 4                          # ... on a leg being closed
CHAIN_STRIKES = 20                       # strikes shown each side of the money
CHECK_EVERY = timedelta(seconds=55)      # how often a live algo's legs are compared with the broker's positions
PHRASE = "ADJUST"


def _sign(g: dict) -> int:
    return 1 if g["action"] > 0 else -1


def _short_units(legs: list[tuple[dict, int]]) -> int:
    """How much of the sold options no bought option of the same type (or long future, for calls) covers."""
    net = {"CE": 0, "PE": 0}
    for g, quantity in legs:
        net["CE" if g["type"] == "FUT" else g["type"]] += _sign(g) * quantity
    return sum(max(-v, 0) for v in net.values())


def payoff_range(legs: list[dict]) -> tuple[float | None, float | None]:
    """The least and most the open legs and what is already booked make at expiry; None where there is no limit.
    For legs on one expiry."""
    held = [g for g in legs if g["open_qty"]]
    booked = sum(g["realized"] - g["charges"] for g in legs)

    def worth(g, s):
        if g["type"] == "FUT":
            return s
        return max(s - g["strike"], 0.0) if g["type"] == "CE" else max(g["strike"] - s, 0.0)

    at = [booked + sum(_sign(g) * (worth(g, s) - g["avg"]) * g["open_qty"] * g.get("mult", 1) for g in held)
          for s in sorted({0.0, *(float(g["strike"]) for g in held if g["type"] != "FUT")})]
    slope = sum(_sign(g) * g["open_qty"] for g in held if g["type"] != "PE")
    return (None if slope < 0 else min(at)), (None if slope > 0 else max(at))


class LegAdjust:
    """The part of ``FnoAlgoEngine`` that changes the legs of an open trade."""

    # -- what can be adjusted -------------------------------------------------------------------------------------

    def _adjust_refused(self, algo: dict) -> str | None:
        book = algo["book"]
        if algo["kind"] != "structure":
            return "Only option strategies can be adjusted. A futures algo has one leg: use Exit."
        if not book:
            return "This algo holds nothing to adjust."
        if algo["exit_requested"] or book["phase"] == "closing":
            return "This algo is closing its legs."
        if not algo["enabled"]:
            return "This algo is stopped, so nothing would watch the new legs. Start it first."
        if book.get("adjusting"):
            return "An adjustment is already being worked on."
        if book["phase"] != "open" or any(g["pending"] or g["closing"] or g.get("late") for g in book["legs"]) \
                or any(g.get("reentry") and g["open_qty"] < g["quantity"] for g in book["legs"]):
            return "An order of this algo is still being worked on. Try again once it has filled."
        if book.get("gap"):
            return "The broker's positions do not match this algo's legs. Press Match with broker first."
        if not self._session_open(algo):
            return "The market is closed."
        return None

    def _open_refused(self, algo: dict) -> str | None:
        """Why no new leg can be opened now (closing legs may still go through)."""
        book, now = algo["book"], self._now()
        if len([a for a in book.get("adjustments") or [] if a["added"]]) >= MAX_ADJUSTMENTS:
            return f"New legs have been added {MAX_ADJUSTMENTS} times in this trade, the most allowed. You can still close legs."
        if self.desk.settings.get("kill_switch"):
            return "The kill switch is on, so no new leg can be opened. You can still close legs."
        if algo.get("hold_until") and now.strftime("%Y-%m-%d") <= algo["hold_until"]:
            return "New entries of this algo are held, so no new leg can be opened. You can still close legs."
        if self.desk.flattening(algo["mode"], now.strftime("%Y-%m-%d")):
            return "The daily loss limit was hit, so no new leg can be opened. You can still close legs."
        if now.strftime("%H:%M") >= self.entry_until(algo) and self._leaves_by_clock(algo):
            return "It is past this algo's exit time, so no new leg can be opened."
        window = self._window(algo)
        if self.desk.settings.get("enforce_trade_window") and not window["entries"]:
            return (f"Outside the trade window ({window['trade_start']}-{window['trade_end']}) in Settings, so no new leg "
                    f"can be opened. You can still close legs.")
        return None

    def _underlying_name(self, algo: dict) -> str | None:
        if self._metal(algo):
            future = self._future(algo, after=algo["book"]["near"])
            return future and f"{mcx.EXCHANGE}:{future['tradingsymbol']}"
        return SPOT.get(algo["underlying"], f"NSE:{algo['underlying']}")

    def _adjust_expiries(self, algo: dict) -> list[str]:
        today = self._now().strftime("%Y-%m-%d")
        dates = sorted({c["expiry"] for c in self._options(algo) if c["expiry"] >= today})
        return [d for d in dates if not self._exit_due(algo, d)][:8]

    def adjust_view(self, algo_id: str, expiry: str = "") -> dict:
        """What the Adjust screen starts from: the open legs with their prices, and the option prices of one expiry."""
        with self._lock:
            algo = self.get(algo_id)
            refused = self._adjust_refused(algo)
            if refused:
                raise AlgoError(refused)
            book = algo["book"]
            dates = self._adjust_expiries(algo)
            if expiry not in dates:
                expiry = book["near"] if book["near"] in dates else (dates[0] if dates else "")
            name = self._underlying_name(algo)
            spot = self._prices([name]).get(name) if name else None
            rows = [c for c in self._options(algo) if c["expiry"] == expiry]
            strikes = sorted({c["strike"] for c in rows})
            if spot and strikes:
                mid = min(range(len(strikes)), key=lambda i: abs(strikes[i] - spot))
                strikes = strikes[max(mid - CHAIN_STRIKES, 0):mid + CHAIN_STRIKES + 1]
            wanted = {(c["strike"], c["type"]): f"{c['exchange']}:{c['tradingsymbol']}" for c in rows if c["strike"] in set(strikes)}
            held = [(i, g) for i, g in enumerate(book["legs"]) if g["open_qty"]]
            prices = self._prices([*wanted.values(), *(g["instrument"] for _, g in held)])
            legs = [{"leg": i, "side": "BUY" if g["action"] > 0 else "SELL", "symbol": g["tradingsymbol"], "type": g["type"],
                     "strike": g["strike"], "expiry": g["expiry"], "lots": g["open_qty"] // g["lot_size"], "avg": round(g["avg"], 2),
                     "last": prices.get(g["instrument"]),
                     "pnl": round((prices[g["instrument"]] - g["avg"]) * g["open_qty"] * g.get("mult", 1) * _sign(g), 2)
                     if prices.get(g["instrument"]) else None} for i, g in held]
            return {"id": algo_id, "name": algo["name"], "mode": algo["mode"], "underlying": algo["underlying"], "spot": spot,
                    "legs": legs, "expiries": dates, "expiry": expiry,
                    "chain": [{"strike": k, "CE": prices.get(wanted.get((k, "CE"))), "PE": prices.get(wanted.get((k, "PE")))}
                              for k in strikes],
                    "no_new_legs": self._open_refused(algo),
                    "used": len([a for a in book.get("adjustments") or [] if a["added"]]), "most": MAX_ADJUSTMENTS}

    # -- working one out ------------------------------------------------------------------------------------------

    def _new_leg(self, algo: dict, n: int, raw: dict, contracts: dict) -> dict:
        if not isinstance(raw, dict):
            raise AlgoError(f"New leg {n} is not a leg.")
        side, kind = str(raw.get("side", "")).upper(), str(raw.get("type", "")).upper()
        if side not in ("BUY", "SELL") or kind not in ("CE", "PE"):
            raise AlgoError(f"New leg {n}: choose Buy or Sell, and Call (CE) or Put (PE).")
        try:
            strike, lots, stop = float(raw.get("strike") or 0), float(raw.get("lots") or 0), float(raw.get("stop_loss") or 0)
        except (TypeError, ValueError):
            raise AlgoError(f"New leg {n}: the strike, lots and stoploss must be numbers.") from None
        if lots != lots or lots != int(lots) or not 1 <= lots <= 1000:
            raise AlgoError(f"New leg {n}: lots must be a whole number of 1 or more.")
        expiry = str(raw.get("expiry") or "")
        c = contracts.get((strike, kind, expiry))
        if c is None:
            raise AlgoError(f"New leg {n}: no {algo['underlying']} {strike:g} {kind} for {expiry or 'that expiry'} is listed.")
        if self._exit_due(algo, expiry):
            raise AlgoError(f"New leg {n}: the {expiry} expiry is already inside this algo's exit rule, so it would be "
                            f"closed at once. Choose a later expiry.")
        exits = {}
        if stop:
            try:
                rules = risk.ExitRules(unit="pct", stop_loss=stop).validate(f"New leg {n}")
            except ValueError as exc:
                raise AlgoError(str(exc)) from None
            exits = {"exits": rules.as_dict()}
        lot = int(c.get("lot_size") or 1)
        return {"mult": mcx.multiplier(c["exchange"], c["tradingsymbol"], lot), "exchange": c["exchange"],
                "tradingsymbol": c["tradingsymbol"], "instrument": f"{c['exchange']}:{c['tradingsymbol']}", "type": kind,
                "strike": strike, "expiry": expiry, "series": "added", "action": 1 if side == "BUY" else -1, "ratio": 1,
                "lot_size": lot, "quantity": int(lots) * lot, "freeze": int(c.get("freeze_quantity") or 0),
                "tick": float(c.get("tick_size") or (1.0 if self._metal(algo) else 0.05)), "open_qty": 0, "avg": 0.0,
                "realized": 0.0, "charges": 0.0, "pending": [], "tries": 0, "closing": False, "stopped": False,
                # Not one of the strategy's own legs: no place in its plan, and no re-entry from the shared leg rules.
                "index": None, "reentries_left": 0, "targets_left": 0, "added": True, **exits}

    @staticmethod
    def _sold_first(book: dict) -> dict[str, int]:
        """The quantity sold of each type by the entry's own legs, those still waiting included and a re-entered leg
        counted once."""
        if book.get("sold_first"):
            return book["sold_first"]
        most: dict = {}
        for g in book["legs"]:
            if g["action"] < 0 and g["type"] != "FUT" and not g.get("added"):
                most[(g["index"], g["type"])] = max(most.get((g["index"], g["type"]), 0), g["quantity"])
        return {t: sum(q for (_, kind), q in most.items() if kind == t) for t in ("CE", "PE")}

    def _legs_margin(self, algo: dict, legs: list[tuple[dict, int]], prices: dict, spot: float) -> tuple[float, str]:
        """The margin the ``(leg, quantity)`` position blocks: the broker's figure when it gives one, else an estimate."""
        legs = [(g, q) for g, q in legs if q]
        if not legs:
            return 0.0, "nothing open"
        kite = self.desk.kite
        if not why_not(kite):
            with contextlib.suppress(MarginUnavailable):
                got = basket(kite, [{"exchange": g["exchange"], "tradingsymbol": g["tradingsymbol"],
                                     "side": "BUY" if g["action"] > 0 else "SELL", "quantity": q,
                                     "price": prices[g["instrument"]]} for g, q in legs],
                             product=self._product(algo))
                return float(got["total"]), f"{got.get('owner') or 'Zerodha'}'s figure"
        lot = legs[0][0]["lot_size"]
        rows = [{"action": g["action"], "type": g["type"], "strike": g["strike"], "expiry": g["expiry"], "ratio": q / lot,
                 "entry": prices[g["instrument"]]} for g, q in legs]
        return optstrat.estimate_margin(rows, spot, lot, algo["margin_pct"], algo["underlying"],
                                        self._now().strftime("%Y-%m-%d")) * legs[0][0].get("mult", 1), "estimate"

    def _step_floor(self, algo: dict, prices: dict) -> float | None:
        """The rupee level of a stoploss a profit step had moved. The steps stop with the first adjustment, that
        protection must not."""
        book, steps = algo["book"], scaleout.of(algo.get("steps"))
        level = steps.lock(book.get("steps_done", 0)) if steps.active else None
        if level is None:
            return None
        now = self.step_profit(algo, steps, prices)
        pnl = self.mtm(algo, prices)
        if now is None or pnl is None:
            return None
        lots = book.get("lots_open", algo["lots"])
        if steps.unit == "pct":
            base = abs(sum(-g["action"] * g["ratio"] * (g.get("first") or g["avg"]) * g["lot_size"] * g.get("mult", 1)
                           for g in book["legs"] if g["open_qty"] and g["type"] != "FUT"))
            base = base or (book.get("margin") or 0) / max(lots, 1)
            return pnl - (now - level) / 100 * base * lots
        return pnl - (now - level) * lots

    def _adjust_levels(self, algo: dict, pnl: float, gross: float, step_floor: float | None) -> float | None:
        """The highest P&L (after charges) at which a rule closes the whole position; None without such a rule."""
        book, levels = algo["book"], []
        if algo["max_loss"]:
            levels.append(-float(algo["max_loss"]))
        if algo.get("stop_pct"):                             # counted before charges
            levels.append(-self.pct_risk(algo) - (gross - pnl))
        for level in (book.get("floor"), step_floor):
            if level is not None:
                levels.append(level)
        lock = risk.ProfitLock(**algo["lock"]) if algo.get("lock") else risk.NO_LOCK
        if lock.active and lock.per != "slot":
            kept = lock.level(max(book.get("peak", 0.0), pnl))
            if kept is not None:
                levels.append(kept)
        return max(levels) if levels else None

    def _adjust_plan(self, algo: dict, raw: dict) -> dict:
        """Check an adjustment and work out the position after it. Raises AlgoError when it is not allowed."""
        refused = self._adjust_refused(algo)
        if refused:
            raise AlgoError(refused)
        book = algo["book"]
        close, add = raw.get("close") or [], raw.get("add") or []
        if not isinstance(close, list) or not isinstance(add, list) or len(add) > MAX_NEW_LEGS:
            raise AlgoError(f"Choose the legs to close and up to {MAX_NEW_LEGS} new legs.")
        closing: dict[int, int] = {}                         # leg -> quantity left open
        for row in close:
            try:
                i, lots = int(row["leg"]), row.get("lots")
                g = book["legs"][i] if i >= 0 else None
                lots = None if lots in (None, "") else float(lots)
            except (KeyError, IndexError, TypeError, ValueError, AttributeError):
                raise AlgoError("A leg to close is not one of this algo's legs. Open Adjust again.") from None
            if g is None or not g["open_qty"] or i in closing or (row.get("symbol") and row["symbol"] != g["tradingsymbol"]):
                raise AlgoError("A leg to close is no longer open. Open Adjust again.")
            held = g["open_qty"] / g["lot_size"]
            if lots is not None and not (lots == int(lots) and 1 <= lots <= held):
                raise AlgoError(f"{g['tradingsymbol']}: close 1 to {held:g} whole lots.")
            closing[i] = 0 if lots is None else int(g["open_qty"] - lots * g["lot_size"])
        contracts = {(c["strike"], c["type"], c["expiry"]): c for c in self._options(algo)} if add else {}
        new = [self._new_leg(algo, n, x, contracts) for n, x in enumerate(add, 1)]
        if not closing and not new:
            raise AlgoError("Tick a leg to close, or add a new leg.")
        if new:
            refused = self._open_refused(algo)
            if refused:
                raise AlgoError(refused)
        after = [(g, closing.get(i, g["open_qty"])) for i, g in enumerate(book["legs"])]
        kept = [(g, q) for g, q in after if q]
        waiting = [g for g in book["legs"] if g.get("wait")]
        if not kept and not new and not waiting:
            raise AlgoError("This closes every leg. Use Exit for that.")
        if len(kept) + len(new) > MAX_OPEN_LEGS:
            raise AlgoError(f"At most {MAX_OPEN_LEGS} open legs in one algo.")
        for n, g in enumerate(new, 1):
            same = next((x for i, x in enumerate(book["legs"]) if x["instrument"] == g["instrument"] and x["open_qty"]
                         and (x["action"] != g["action"] or i in closing)), None)
            if same is not None or any(x is not g and x["instrument"] == g["instrument"] for x in new):
                raise AlgoError(f"New leg {n}: {g['tradingsymbol']} is already in this adjustment or held the other way. "
                                f"Change the lots of one leg instead.")
        # Sold quantity and cover, a sold leg still waiting for its own time counted as if it were open.
        total = [*kept, *((g, g["quantity"]) for g in new), *((g, g["quantity"]) for g in waiting if g["action"] < 0)]
        first, sold = self._sold_first(book), {"CE": 0, "PE": 0}
        for g, q in total:
            if g["action"] < 0 and g["type"] != "FUT":
                sold[g["type"]] += q
        lot = (new or [g for g, _ in kept] or book["legs"])[0]["lot_size"]
        warnings = []
        if any(g["action"] < 0 for g in new):
            if sum(sold.values()) > sum(first.values()):
                raise AlgoError(f"This would leave {sum(sold.values()) / lot:g} lots sold against {sum(first.values()) / lot:g} at "
                                f"the entry. An adjustment cannot sell more than the trade started with.")
            for kind, word in (("CE", "calls"), ("PE", "puts")):
                if sold[kind] > first[kind]:
                    warnings.append(f"{sold[kind] / lot:g} lots of {word} sold against {first[kind] / lot:g} at the entry: a move "
                                    f"{'up' if kind == 'CE' else 'down'} now hurts more than it did.")
        bare = _short_units(total)
        before = _short_units([*((g, g["open_qty"]) for g in book["legs"]),
                               *((g, g["quantity"]) for g in waiting if g["action"] < 0)])
        if bare > before and algo["mode"] == "live" and not self.desk.settings.get("fno_naked_live"):
            raise AlgoError("This leaves a sold option without a bought one to cover it: its loss has no limit. Add a bought "
                            "leg of the same type, or allow naked F&O shorts in Settings.")
        if bare:
            warnings.append(f"{bare / lot:g} lot{'s' if bare != lot else ''} sold with no bought option to cover "
                            f"{'them' if bare != lot else 'it'}: the loss is unlimited or very large in a fast move.")

        name = self._underlying_name(algo)
        names = [*(g["instrument"] for g in book["legs"] if g["open_qty"]), *(g["instrument"] for g in new)]
        prices = self._marks([*names, *([name] if name else [])])
        missing = [x.split(":")[-1] for x in [*names, name or algo["underlying"]] if not prices.get(x)]
        if missing:
            raise AlgoError(f"No live price for {', '.join(missing)}. {self._price_error or 'Try again'}.")
        spot, quotes = prices[name], self._quotes(names)
        for g in new:
            g["ltp"] = prices[g["instrument"]]
        if new:
            bad = self.entry_problems(algo, {"legs": new, "quotes": {g["instrument"]: quotes[g["instrument"]] for g in new
                                                                     if g["instrument"] in quotes}})
            if bad:
                raise AlgoError(f"The prices of the new legs are not safe to trade on: {'; '.join(bad[:3])}.")

        # The position after it, filled at the bid and ask of now.
        product = self._product(algo)

        def cost(g, side, quantity, price):
            with contextlib.suppress(ValueError):
                return fees(side, quantity, price, product, g["exchange"], g["tradingsymbol"]).total
            return 0.0

        final, orders = [], []
        for g, left in after:
            cut, x = g["open_qty"] - left, {**g, "open_qty": left}
            if cut:
                side = "SELL" if g["action"] > 0 else "BUY"
                price = quotecheck.fill_price(quotes.get(g["instrument"]), side) or prices[g["instrument"]]
                x["realized"] = g["realized"] + (price - g["avg"]) * cut * g.get("mult", 1) * _sign(g)
                x["charges"] = g["charges"] + cost(g, side, cut, price)
                orders.append({"step": 2 if side == "BUY" else 4, "side": side, "symbol": g["tradingsymbol"],
                               "lots": cut // g["lot_size"], "quantity": cut, "price": price, "opens": False})
            final.append(x)
        for g in new:
            side = "BUY" if g["action"] > 0 else "SELL"
            price = quotecheck.fill_price(quotes.get(g["instrument"]), side) or prices[g["instrument"]]
            final.append({**g, "open_qty": g["quantity"], "avg": price, "charges": cost(g, side, g["quantity"], price)})
            orders.append({"step": 1 if side == "BUY" else 3, "side": side, "symbol": g["tradingsymbol"],
                           "lots": g["quantity"] // g["lot_size"], "quantity": g["quantity"], "price": price, "opens": True})
        orders.sort(key=lambda o: o["step"])
        booked = sum(g["realized"] - g["charges"] for g in final)
        live = sum((prices[g["instrument"]] - g["avg"]) * g["open_qty"] * g.get("mult", 1) * _sign(g) for g in final if g["open_qty"])
        pnl = booked + live
        gross = sum(g["realized"] for g in final) + live
        step_floor = self._step_floor(algo, prices)
        level = self._adjust_levels(algo, pnl, gross, step_floor)
        room = None if level is None else pnl - level
        if new and room is not None and room <= 0:
            raise AlgoError(f"The trade would stand at −₹{abs(pnl):,.0f} after this, already past its stoploss of "
                            f"₹{level:,.0f}, and close at once. Use Exit instead." if pnl < 0 else
                            f"The trade would stand at ₹{pnl:,.0f} after this, below the ₹{level:,.0f} it has locked, and "
                            f"close at once. Use Exit instead.")

        margin_now, _ = self._legs_margin(algo, [(g, g["open_qty"]) for g in book["legs"]], prices, spot)
        margin, source = self._legs_margin(algo, [(g, g["open_qty"]) for g in final], prices, spot)
        funds = self._funds(algo)
        if new:
            if funds is None:
                raise AlgoError("Could not read your available funds, so new legs cannot be checked.")
            # Paper funds already leave this algo's own margin out; the broker's have it blocked. New hedges are paid
            # for before anything is released.
            need = margin if algo["mode"] == "paper" else margin - margin_now
            hedges = sum(o["price"] * o["quantity"] * new[0].get("mult", 1) for o in orders if o["step"] == 1)
            free = funds - margin_now if algo["mode"] == "paper" else funds
            if need > funds or hedges > free:
                raise AlgoError(f"This needs ₹{max(need, hedges):,.0f} ({'premium of the new bought legs' if need <= funds else source}) "
                                f"and ₹{max(funds if need > funds else free, 0):,.0f} is available.")

        now = self._now()
        close_at = mcx.CLOSE_SUMMER if self._metal(algo) else EXPIRY_CLOSE
        points = breakeven.find(final, prices, spot, now, close_at) if any(g["open_qty"] for g in final) else []
        dates = {g["expiry"] for g in final if g["open_qty"]}
        worst, best = payoff_range(final) if len(dates) == 1 else (None, None)
        goal_pct, goal_rs = self._targets(algo)
        goal = goal_rs or (goal_pct / 100 * self._pct_base(algo) if goal_pct else 0)
        if goal and len(dates) == 1 and best is not None and best < goal:
            warnings.append(f"The ₹{goal:,.0f} target can no longer be reached: with the booked result this position makes at "
                            f"most ₹{best:,.0f} at expiry.")
        lock = algo.get("lock") or {}
        if new and lock.get("per") == "slot":
            warnings.append("Lock profit works for each time slot here, and the new legs belong to none: it does not cover them.")
        if waiting:
            warnings.append(f"{len(waiting)} leg{'s' if len(waiting) > 1 else ''} of the strategy still wait"
                            f"{'' if len(waiting) > 1 else 's'} to enter on {'their' if len(waiting) > 1 else 'its'} own rule.")
        if any(g.get("rearm") for g in book["legs"]):
            warnings.append("A leg closed by its stoploss or target was waiting to enter again. It no longer will.")
        if not book.get("adjustments") and (scaleout.of(algo.get("steps")).active or scalein.of(algo.get("adds")).active):
            warnings.append("Profit steps and automatic adds stop for the rest of this trade.")
        early = min(dates, default=None)
        if early and early < (book.get("near") or early):
            warnings.append(f"Every leg now closes by the {early} expiry, the earliest one held.")
        return {"closing": closing, "new": new, "orders": orders, "warnings": warnings, "spot": spot, "booked": round(booked, 2),
                "pnl_now": round(self.mtm(algo, prices) or 0.0, 2), "pnl": round(pnl, 2), "level": level, "room": room,
                "margin": round(margin, 0), "margin_now": round(margin_now, 0), "margin_source": source, "funds": funds,
                "breakevens": None if points is None else [p["level"] for p in points],
                "breakevens_now": [p["level"] for p in (breakeven.find(book["legs"], prices, spot, now, close_at) or [])],
                "estimate": breakeven.estimated(final), "expiry": early, "worst": worst, "best": best,
                "one_expiry": len(dates) == 1, "step_floor": step_floor, "prices": prices}

    def adjust_preview(self, algo_id: str, raw: dict) -> dict:
        """The position after an adjustment, without sending anything."""
        with self._lock:
            plan = self._adjust_plan(self.get(algo_id), raw)
        return {k: v for k, v in plan.items() if k not in ("closing", "new", "step_floor", "prices")}

    # -- doing it -------------------------------------------------------------------------------------------------

    def adjust(self, algo_id: str, raw: dict) -> dict:
        """Close and add legs of a running algo. The plan is checked again at the prices of now."""
        with self._lock:
            algo = self.get(algo_id)
            if algo["mode"] == "live" and str(raw.get("phrase", "")).strip().upper() != PHRASE:
                raise AlgoError(f'Type "{PHRASE}" to send live orders.')
            plan = self._adjust_plan(algo, raw)
            book = algo["book"]
            if "shadow" not in book:
                book["shadow"] = {"booked": round(sum(g["realized"] - g["charges"] for g in book["legs"]), 2),
                                  "pnl": plan["pnl_now"], "why": None,
                                  "legs": [{k: g.get(k) for k in ("instrument", "exchange", "tradingsymbol", "action", "avg", "expiry", "mult")}
                                           | {"open_qty": g["open_qty"]} for g in book["legs"] if g["open_qty"]]}
            book.setdefault("sold_first", self._sold_first(book))
            book.setdefault("margin_first", book.get("margin"))
            for i, left in plan["closing"].items():
                book["legs"][i].update(adj_to=left, tries=0)
            for g in plan["new"]:
                book["legs"].append({**g, "adj_open": True})
            for g in book["legs"]:
                g.pop("rearm", None)
            if plan["step_floor"] is not None and plan["step_floor"] > (book["floor"] if book.get("floor") is not None else float("-inf")):
                book["floor"], book["floor_from"] = round(plan["step_floor"], 2), "a profit step"
            words = "; ".join(f"{'buy' if o['side'] == 'BUY' else 'sell'} {o['quantity']} {o['symbol']}" for o in plan["orders"])
            book["adjusting"] = {"time": self._now().strftime("%Y-%m-%d %H:%M"), "refused": 0,
                                 "before": {str(i): book["legs"][i]["open_qty"] for i in plan["closing"]},
                                 "margin": plan["margin"]}
            self._log(algo, f"Adjusting: {words}.")
            self._retry_at.pop(algo_id, None)
            self._save()
            return self.evaluate(algo_id)["algo"]

    def _drop_adjust(self, algo: dict) -> None:
        """The algo was stopped or started: an adjustment left half done is not carried on with."""
        if (algo.get("book") or {}).get("adjusting"):
            algo["book"]["adjusting"]["stop"] = "the algo was stopped"

    def _work_adjust(self, algo: dict) -> tuple[str, bool]:
        """The next orders of an adjustment, one step at a time (see the module's order of work)."""
        book = algo["book"]
        adj = book["adjusting"]
        while True:
            if adj.get("stop"):
                return self._end_adjust(algo, adj["stop"])
            opening = [g for g in book["legs"] if g.get("adj_open") and g["open_qty"] < g["quantity"]]
            closing = [g for g in book["legs"] if g.get("adj_to") is not None and g["open_qty"] > g["adj_to"]]
            group = ([g for g in opening if g["action"] > 0] or [g for g in closing if g["action"] < 0]
                     or [g for g in opening if g["action"] < 0] or closing)
            if not group:
                return self._end_adjust(algo)
            opens = bool(group[0].get("adj_open"))
            if opens and self._leaves_by_clock(algo) and self._now().strftime("%H:%M") >= self.entry_until(algo):
                return self._end_adjust(algo, "the exit time was reached")
            for g in group:
                if g["pending"]:
                    continue
                if g["tries"] >= (OPEN_TRIES if opens else CLOSE_TRIES):
                    return self._end_adjust(algo, f"{g['tradingsymbol']} did not fill after {g['tries']} tries")
                quantity = g["quantity"] - g["open_qty"] if opens else g["open_qty"] - g["adj_to"]
                side = "BUY" if (g["action"] > 0) == opens else "SELL"
                try:
                    self._send(algo, g, side, quantity, "open" if opens else "close")
                except OrderRejected as exc:
                    adj["refused"] += 1
                    if any(x["pending"] for x in book["legs"]):
                        adj["stop"] = f"{g['tradingsymbol']} was refused ({exc})"     # once the others have settled
                        return "Running: adjusting, waiting for fills", True
                    if opens or adj["refused"] >= CLOSE_TRIES:
                        return self._end_adjust(algo, f"{g['tradingsymbol']} was refused ({exc})")
                    self._log(algo, f"Closing order refused ({g['tradingsymbol']}: {exc}). Trying again.")
                    return "Blocked: closing order refused", False
            if any(g["pending"] for g in group):
                return "Running: adjusting, waiting for fills", True

    def _end_adjust(self, algo: dict, why: str | None = None) -> tuple[str, bool]:
        self._settle_adjust(algo, why)
        return self._watch(algo)

    def _settle_adjust(self, algo: dict, why: str | None = None) -> None:
        """Record what the adjustment did. With ``why`` it stopped part way: what filled is kept, nothing more is sent."""
        book = algo["book"]
        adj = book.pop("adjusting")
        closed, added = [], []
        for i, g in enumerate(book["legs"]):
            if g.pop("adj_to", None) is not None:
                cut = adj["before"][str(i)] - g["open_qty"]
                if cut > 0:
                    closed.append(f"{g['tradingsymbol']} × {cut // g['lot_size']}")
                    if g["open_qty"]:
                        g["quantity"] = g["open_qty"]
                    else:
                        g["by_hand"] = True
                g["tries"] = 0
            if g.pop("adj_open", None) and g["open_qty"]:
                g["quantity"], g["first"], g["tries"] = g["open_qty"], g["avg"], 0
                added.append(f"{g['tradingsymbol']} × {g['open_qty'] // g['lot_size']} at {g['avg']:,.2f}")
        book["legs"] = [g for g in book["legs"] if not (g.get("added") and not (g["open_qty"] or g["charges"] or g["pending"]))]
        near = [g["expiry"] for g in book["legs"] if (g["open_qty"] or g.get("wait")) and g["type"] != "FUT"]
        if near:
            book["near"] = min(near)
        if closed or added:
            book.setdefault("adjustments", []).append({"time": adj["time"], "closed": closed, "added": added, "stopped": why})
            book["margin"] = adj["margin"] if not why else max(adj["margin"], book.get("margin") or 0)
        elif not book.get("adjustments"):
            book.pop("shadow", None)
        done = "; ".join(x for x in (f"closed {', '.join(closed)}" if closed else "", f"added {', '.join(added)}" if added else "") if x)
        booked = sum(g["realized"] - g["charges"] for g in book["legs"])
        if why:
            bare = _short_units([(g, g["open_qty"]) for g in book["legs"]])
            text = (f"Adjustment stopped part way: {why}. Done so far: {done or 'nothing'}. Nothing more is sent; the algo goes on "
                    f"watching the legs it holds." + (" A sold leg is not covered by a bought one." if bare else ""))
            self._log(algo, text)
            self.desk.notifier.notify(f"F&O algo “{algo['name']}”: adjustment not completed", f"{text} · {algo['mode']}", "bad")
        else:
            text = f"Adjusted: {done}. Booked so far ₹{booked:,.0f}; the stoploss and target stay on the whole trade."
            self._log(algo, text)
            self.desk.notifier.notify(f"F&O algo “{algo['name']}” adjusted", f"{text} · {algo['mode']}", "good")

    # -- what the first legs would have made ----------------------------------------------------------------------

    @staticmethod
    def _shadow_names(book: dict) -> list[str]:
        shadow = book.get("shadow")
        return [g["instrument"] for g in shadow["legs"]] if shadow and not shadow["why"] else []

    def _follow_shadow(self, algo: dict, prices: dict) -> None:
        """Value the legs as they were before the first adjustment, and stop at the whole position's own stoploss or
        target. A comparison only: it never holds up or closes anything."""
        shadow = algo["book"].get("shadow")
        if not shadow or shadow["why"] or any(not prices.get(g["instrument"]) for g in shadow["legs"]):
            return
        product = self._product(algo)
        gross = out = 0.0
        for g in shadow["legs"]:
            last = prices[g["instrument"]]
            gross += (last - g["avg"]) * g["open_qty"] * (g.get("mult") or 1) * _sign(g)
            with contextlib.suppress(ValueError):
                out += fees("SELL" if g["action"] > 0 else "BUY", g["open_qty"], last, product, g["exchange"], g["tradingsymbol"]).total
        pnl = shadow["booked"] + gross
        shadow["pnl"] = round(pnl - out, 2)
        (goal_pct, goal), base = self._targets(algo), self._pct_base(algo)
        if (algo["max_loss"] and pnl <= -algo["max_loss"]) or (algo.get("stop_pct") and pnl <= -self.pct_risk(algo)):
            shadow["why"] = "stoploss"
        elif (goal and pnl >= goal) or (goal_pct and pnl >= goal_pct / 100 * base):
            shadow["why"] = "target"
        elif any(self._exit_due(algo, g["expiry"]) for g in shadow["legs"]):
            shadow["why"] = "expiry"

    @staticmethod
    def _shadow_result(book: dict) -> dict:
        shadow = book.get("shadow")
        if not shadow or not book.get("adjustments"):
            return {}
        return {"unadjusted": shadow["pnl"], "unadjusted_why": shadow["why"]}

    # -- legs closed in the broker's app --------------------------------------------------------------------------

    def _broker_gaps(self, algo: dict) -> list[dict]:
        """The algo's live legs the broker holds less of than the algo does. Raises KiteError."""
        rows, source = self.desk.kite.positions(), f"fno:{algo['name']}"
        want: dict[str, int] = {}
        for g in algo["book"]["legs"]:
            if g["open_qty"]:
                want[g["instrument"]] = want.get(g["instrument"], 0) + _sign(g) * g["open_qty"]
        out = []
        for name, mine in want.items():
            if not mine:
                continue
            exchange, symbol = name.split(":", 1)
            total = sum(int(r.get("quantity") or 0) for r in rows if str(r.get("tradingsymbol", "")).upper() == symbol
                        and str(r.get("exchange", "")).upper() == exchange)
            have = (total - self.desk.held_by_others(name, source, "live")) * (1 if mine > 0 else -1)
            have = min(max(have, 0), abs(mine))
            if have < abs(mine):
                out.append({"instrument": name, "symbol": symbol, "side": "BUY" if mine > 0 else "SELL", "algo": abs(mine), "broker": have})
        return out

    def _check_broker(self, algo: dict) -> None:
        """Compare a live algo's legs with the broker's positions about once a minute, and say so when a leg is gone.
        Seen twice before it counts: a broker's position list can run behind a fill."""
        book, now = algo["book"], self._now()
        checked = self.__dict__.setdefault("_broker_checked", {})
        last = checked.get(algo["id"])
        if last and timedelta(0) <= now - last < CHECK_EVERY:
            return
        checked[algo["id"]] = now
        try:
            gaps = self._broker_gaps(algo)
        except Exception:  # noqa: BLE001 - a check that cannot be made must never hold up a stoploss
            logger.warning("could not compare the legs of %s with the broker", algo["name"], exc_info=True)
            return
        if not gaps:
            book.pop("gap", None)
            book.pop("gap_seen", None)
            return
        if book.get("gap_seen") != gaps:
            book["gap_seen"] = gaps
            return
        if book.get("gap") == gaps:
            return
        book["gap"] = gaps
        text = "; ".join(f"{x['symbol']}: the algo has {x['algo']} {'bought' if x['side'] == 'BUY' else 'sold'}, the broker "
                         f"{x['broker'] or 'none'}" for x in gaps)
        text += (". If you closed it in the broker's app, open the algo's Details and press Match with broker. Until then the "
                 "algo's P&L, stoploss and breakevens count legs that are not there.")
        self._log(algo, f"Legs do not match the broker. {text}")
        self.desk.notifier.notify(f"F&O algo “{algo['name']}”: legs do not match the broker", text, "bad")

    def _outside_price(self, name: str, side: str, quantity: int) -> tuple[float, str]:
        """The average price of today's latest trades that closed ``quantity`` outside the desk, else the last price."""
        exchange, symbol = name.split(":", 1)
        kite = self.desk.kite
        if "get_trades" in kite.tools:
            with contextlib.suppress(Exception):
                trades = kite.call("get_trades")
                trades = trades if isinstance(trades, list) else (trades or {}).get("data") or []
                ours = {str(r.get("order_id")) for r in self.desk.journal_rows(5000) if r.get("mode") == "live" and r.get("ok")}
                rows = [t for t in trades if str(t.get("tradingsymbol", "")).upper() == symbol
                        and str(t.get("exchange", "")).upper() == exchange
                        and str(t.get("transaction_type", "")).upper() == side and str(t.get("order_id")) not in ours]
                rows.sort(key=lambda t: str(t.get("fill_timestamp") or t.get("exchange_timestamp") or ""), reverse=True)
                left, value = quantity, 0.0
                for t in rows:
                    take = min(left, int(float(t.get("quantity") or 0)))
                    value += take * float(t.get("average_price") or 0)
                    left -= take
                    if not left:
                        break
                if not left and value > 0:
                    return value / quantity, "the broker's trade price"
        price = self._prices([name]).get(name)
        if not price:
            raise AlgoError(f"No trade and no live price for {symbol}, so its close cannot be booked. Try again.")
        return price, "the last price, as the broker listed no trade for it"

    def match_broker(self, algo_id: str) -> dict:
        """Book as closed the legs the broker no longer holds. Sends no order."""
        with self._lock:
            algo = self.get(algo_id)
            book = algo["book"]
            if not book or algo["mode"] != "live":
                raise AlgoError("Only a live algo that holds legs can be matched with the broker.")
            if book.get("adjusting") or any(g["pending"] for g in book["legs"]):
                raise AlgoError("An order of this algo is still being worked on. Try again once it has filled.")
            try:
                gaps = self._broker_gaps(algo)
            except KiteError as exc:
                raise AlgoError(f"Could not read the broker's positions: {exc}") from None
            priced = [(x, *self._outside_price(x["instrument"], "SELL" if x["side"] == "BUY" else "BUY", x["algo"] - x["broker"]))
                      for x in gaps]
            product = self._product(algo)
            for x, price, source in priced:
                left, side = x["algo"] - x["broker"], "SELL" if x["side"] == "BUY" else "BUY"
                self._log(algo, f"Closed outside the algo: {left} {x['symbol']} booked at {price:,.2f} ({source}).")
                for g in book["legs"]:
                    if left and g["instrument"] == x["instrument"] and g["open_qty"] and (g["action"] > 0) == (x["side"] == "BUY"):
                        cut = min(left, g["open_qty"])
                        self._fill(algo, g, side, cut, price, product)
                        left -= cut
                        g.pop("rearm", None)
                        if g["open_qty"]:
                            g["quantity"] = g["open_qty"]
                        else:
                            g["by_hand"] = True
            book.pop("gap", None)
            book.pop("gap_seen", None)
            if not gaps:
                self._log(algo, "The algo's legs match the broker's positions.")
            elif _short_units([(g, g["open_qty"]) for g in book["legs"]]):
                self._log(algo, "A sold leg is not covered by a bought one now.")
            self._save()
            if algo["enabled"] or algo["exit_requested"]:
                return self.evaluate(algo_id)["algo"]
            return copy.deepcopy(algo)
