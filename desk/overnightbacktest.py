"""Backtest of Overnight Option Buying: the strategy itself, run over past minutes.

The rules are not written a second time: ``run`` drives ``overnightbuy.OvernightBuy`` minute by minute with a past
clock, so a setup is picked, bought, stopped out and sold by the code that trades it on paper and live.

Prices come from what the desk has stored (``simulator.SimHistory``'s 1-minute prices, then the chain recorder's
snapshots). Where neither has the option, it is priced with the simulator's volatility model from the index at that
minute, and the trade is marked as estimated: the result keeps trades on stored prices apart from those, because an
estimated price can be well off for the cheap options this strategy buys.

What a past minute cannot show: each minute has one price, so a spike or a stoploss touch inside a minute is missed;
there are no past buyers' and sellers' prices, so ``slippage_pct`` stands in for them (paid on every buy and sell) and
the check on the gap between them is not applied. Charges are today's rates and the lot size is today's.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta

import pandas as pd

from . import market
from .options import STRIKE_STEP, bs_price
from .overnightbuy import CHAIN_STRIKES, OvernightBuy
from .simulator import LAST_MIN, OPEN_MIN, STALE_MINUTES, Simulator, hhmm, minute_of

NEAR_BUCKET, FAR_BUCKET = 5, 30     # minutes a volatility read is reused: the option's own expiry, borrowed from another
SETUP_KEYS = ("underlying", "sides", "weekdays", "one_buy_a_day", "one_stop_a_day", "skip_vix_rise", "skip_before_expiry",
              "rules", "lots", "max_above_trigger_pct")
MAX_SLIPPAGE_PCT = 5.0
FEW_TRADES = 30


class _Desk:
    """Fills every paper order at the price asked for: the strategy asks for the sellers' or buyers' price."""

    notifier = None
    kite = None

    @staticmethod
    def auto_place(raw, mode, source, fill_price=None, **_):
        return {"ok": True, "fill_price": fill_price}


class _Past:
    """The scalper's part (chain and quotes) at a past minute."""

    stream = None

    def __init__(self, sim: Simulator, underlying: str, lot_size: int, slippage_pct: float):
        self.desk, self.sim, self.underlying = _Desk(), sim, underlying
        self.lot_size, self.slip = lot_size, slippage_pct / 100
        self.moment = pd.Timestamp(0)
        self.source: dict[str, str] = {}               # option -> where its newest price came from
        self._contracts: dict[str, tuple] = {}
        self._closes: dict = {}
        self._frames: dict = {}
        self._recorded = False
        self._levels: dict = {}
        self._spot = None

    # -- the clock
    def open_day(self, day: date, levels: dict, recorded: bool) -> None:
        self._levels, self._recorded = levels, recorded
        self._frames.clear()
        self._closes.clear()

    def at(self, moment: pd.Timestamp) -> None:
        self.moment, self._spot = moment, self._levels[hhmm(minute_of(moment))]

    # -- prices
    def _stored(self, strike: float, kind: str, expiry: date) -> tuple[float, str] | None:
        key = (strike, kind, expiry)
        if key not in self._closes:
            self._closes[key] = self.sim.history.closes(self.underlying, self.moment.date(), expiry, strike, kind)
        closes = self._closes[key]
        if closes is not None:
            slot = minute_of(self.moment) - OPEN_MIN
            for k in range(min(slot, len(closes) - 1), max(slot - STALE_MINUTES, 0) - 1, -1):
                if closes[k] > 0:
                    return float(closes[k]) / 100, "stored"
        if self._recorded:
            price = self.sim.chain_history.snapshot(self.underlying, self.moment.to_pydatetime(), expiry, strike, kind)
            if price:
                return float(price), "stored"
        return None

    def _frame(self, expiry: date) -> tuple[dict, float]:
        """The volatility to price ``expiry`` with, read at most a few minutes before now (never after)."""
        minute = minute_of(self.moment)
        own = self.sim.history.expiry_on(self.underlying, self.moment.date()) == expiry
        size = NEAR_BUCKET if own else FAR_BUCKET
        key = (expiry, minute // size)
        if key not in self._frames:
            frame = self.sim.frame(self.underlying, self.moment, expiry, self._spot)
            base, _ = self.sim.base_vol(self.moment)
            self._frames[key] = (frame, self.sim._fallbacks(self.underlying, self.moment, {expiry: frame}, self._spot, base)[expiry])
        return self._frames[key]

    def _price(self, strike: float, kind: str, expiry: date) -> tuple[float, str]:
        stored = self._stored(strike, kind, expiry)
        if stored:
            return stored
        years = max((pd.Timestamp(expiry) + pd.Timedelta(hours=15, minutes=30) - self.moment).total_seconds(), 0) / (365 * 86400)
        frame, fallback = self._frame(expiry)
        vol = self.sim.sigma({**frame, "spot": self._spot, "years": years}, strike, fallback)
        return round(max(bs_price(self._spot, strike, years, vol, kind), 0.05), 2), "estimated"

    def chain(self, name: str, expiry: str = "", around: int = 10) -> dict:
        expiries = [d.isoformat() for d in self.sim.expiries(self.underlying, self.moment)]
        if not expiry:
            return {"expiries": expiries}
        day, step = date.fromisoformat(expiry), STRIKE_STEP.get(self.underlying, 50)
        atm = round(self._spot / step) * step
        rows = []
        for n in range(-CHAIN_STRIKES, CHAIN_STRIKES + 1):
            strike = float(atm + n * step)
            row = {"strike": strike}
            for kind in ("CE", "PE"):
                symbol = f"{self.underlying} {day:%d %b %Y} {strike:g} {kind}"
                key = f"PAST:{symbol}"
                self._contracts[key] = (strike, kind, day)
                price, self.source[key] = self._price(strike, kind, day)
                row[kind.lower()] = {"key": key, "exchange": market_exchange(self.underlying), "tradingsymbol": symbol,
                                     "strike": strike, "type": kind, "expiry": expiry, "lot_size": self.lot_size, "ltp": price}
            rows.append(row)
        return {"expiry": expiry, "expiries": expiries, "spot": self._spot, "atm": float(atm), "rows": rows}

    def quote(self, key: str) -> dict:
        price, self.source[key] = self._price(*self._contracts[key])
        return {"ltp": price, "bid": price * (1 - self.slip), "ask": price * (1 + self.slip), "source": self.source[key]}


def market_exchange(underlying: str) -> str:
    from .fno import exchange_of
    return exchange_of(underlying)


class _Replay(OvernightBuy):
    """The strategy, noting whether each trade's prices were stored or estimated. ``stored_only`` buys on stored
    prices alone: a buy on an estimate sold at a real price would show the estimate's error as profit or loss."""

    stored_only = False

    def _new_position(self, kind, side, quote, now, mode):
        position = super()._new_position(kind, side, quote, now, mode)
        return {**position, "marked_on": side.get("marked_on"), "bought_on": quote["source"]}

    def mark(self, now):
        day = super().mark(now)
        for side in day["sides"].values():
            if side.get("key"):
                side["marked_on"] = self.scalper.source[side["key"]]
                if self.stored_only and side["state"] == "waiting" and side["marked_on"] != "stored":
                    side.update(state="no_stored_price")
        return day

    def _quote(self, key):
        quote = super()._quote(key)
        if self.stored_only and quote and quote["source"] != "stored" and all(p["key"] != key for p in self.state["positions"]):
            return None
        return quote

    def _closed(self, position, exit_price, ltp, now, reason):
        position["sold_on"] = self.scalper.source[position["key"]]
        position["stored"] = all(position.get(k) == "stored" for k in ("marked_on", "bought_on", "sold_on"))
        super()._closed(position, exit_price, ltp, now, reason.replace(" (late: the desk was off)", ""))


def _summary(trades: list[dict]) -> dict:
    """Totals of closed trades in the order they were sold."""
    nets = [t["net"] for t in trades]
    wins, losses = [n for n in nets if n > 0], [n for n in nets if n <= 0]
    total = peak = fall = 0.0
    losing = longest = 0
    for n in nets:
        total += n
        peak = max(peak, total)
        fall = max(fall, peak - total)
        losing = losing + 1 if n <= 0 else 0
        longest = max(longest, losing)
    best = sum(sorted(nets, reverse=True)[:5])
    return {"trades": len(nets), "net": round(total, 2), "charges": round(sum(t["charges"] for t in trades), 2),
            "win_rate": round(len(wins) / len(nets) * 100, 1) if nets else None,
            "average": round(total / len(nets), 2) if nets else None,
            "average_win": round(sum(wins) / len(wins), 2) if wins else None,
            "average_loss": round(sum(losses) / len(losses), 2) if losses else None,
            "profit_factor": round(sum(wins) / -sum(losses), 2) if sum(losses) < 0 else None,
            "drawdown": round(fall, 2), "losing_streak": longest,
            "best": max(nets, default=None), "worst": min(nets, default=None),
            "without_best_5": round(total - best, 2) if len(nets) > 5 else None}


def _groups(trades: list[dict], key) -> list[dict]:
    found: dict = {}
    for t in trades:
        found.setdefault(key(t), []).append(t)
    return [{"name": k, **_summary(v)} for k, v in sorted(found.items())]


def _why(reason: str) -> str:
    if reason.startswith("Stoploss same day"):
        return "Stoploss, same day"
    if reason.startswith("Stoploss"):
        return "Stoploss, a later day"
    return "Target" if reason == "Target" else "Selling time"


def run(setup: dict, history, chain_history, *, start: date, end: date, today: date, levels=None, vix_closes=(),
        holidays=frozenset(), lot_size: int, slippage_pct: float = 0.5, stored_only: bool = True,
        progress=None, stopped=None) -> dict:
    """Run ``setup`` (the page's settings) from ``start`` to ``end``.

    ``levels(day)`` gives a day's index candles as (frame, label) where ``history`` has none; ``vix_closes`` is India
    VIX's daily closes [(date, close)], oldest first, also used to know which weekdays the exchange was closed.
    ``stored_only`` buys only on days with stored option prices; a sale the day after may still need an estimate.
    """
    if not start <= end:
        raise ValueError("The start date must be before the end date.")
    if not 0 <= slippage_pct <= MAX_SLIPPAGE_PCT:
        raise ValueError(f"Slippage must be 0% to {MAX_SLIPPAGE_PCT:g}% of the option's price.")
    vix_closes = list(vix_closes)
    vix_days = {d for d, _ in vix_closes}
    first_vix, last_vix = (vix_closes[0][0], vix_closes[-1][0]) if vix_closes else (None, None)
    underlying = str(setup.get("underlying") or "NIFTY")

    def session(day: date) -> bool:
        if day.weekday() >= 5:
            return False
        if day in vix_days or history.has_day(underlying, day):
            return True
        return not (first_vix and first_vix <= day <= last_vix) and day.isoformat() not in holidays

    closed_days = {d.date().isoformat() for d in pd.bdate_range(start - timedelta(days=10), end + timedelta(days=100))
                   if not session(d.date())}
    before: dict[date, float] = {}
    for (_, close), (day, _) in zip(vix_closes, vix_closes[1:], strict=False):
        before[day] = close / 100

    def vix(day: date) -> float | None:
        if day in before:
            return before[day]
        return next((c / 100 for d, c in reversed(vix_closes) if d < day), None)

    sim = Simulator(history, chain_history, spot_source=lambda _u, d: levels(d) if levels else (None, ""), vix=vix,
                    holidays=lambda: closed_days, now=lambda: pd.Timestamp(today))
    past = _Past(sim, underlying, lot_size, slippage_pct)
    clock = {"now": datetime(start.year, start.month, start.day, tzinfo=market.IST)}
    seen: list = []
    bot = _Replay(past, lambda: seen, now=lambda: clock["now"], session=session, keep_closed=10**9)
    # The gap check needs real buyers' and sellers' prices, which are not in the past data.
    bot.set_settings({**{k: setup[k] for k in SETUP_KEYS if k in setup}, "mode": "paper", "enabled": True, "max_spread_pct": 50})
    settings, bot.stored_only = bot.settings(), stored_only

    days = [d.date() for d in pd.bdate_range(start, end) if d.date() < today and session(d.date())]
    counts, dropped, curve, at_vix = Counter(), 0, [], 0
    for n, day in enumerate(days):
        if stopped and stopped():
            break
        if progress and n % 5 == 0:
            progress(n, len(days))
        recorded = chain_history is not None and chain_history.has_snapshots(underlying, day)
        buys = not stored_only or recorded or history.has_day(underlying, day)
        carried = bool(bot.state["positions"])
        if not buys and not carried:
            counts["no_stored_prices"] += 1
            continue
        prices, _ = sim.spot_day(underlying, day)
        minutes = sorted(m for m in prices if OPEN_MIN <= m // 100 * 60 + m % 100 <= LAST_MIN)
        if not minutes:
            if day not in vix_days:
                counts["no_index_prices" if buys else "no_stored_prices"] += 1
                continue                # most likely a holiday the VIX closes do not reach: a carried trade goes on
            # A carried trade cannot be followed through a day with no index price: it is left out, and said.
            dropped += len(bot.state["positions"])
            bot.state["positions"] = []
            counts["no_index_prices" if buys else "no_stored_prices"] += 1
            continue
        while at_vix < len(vix_closes) and vix_closes[at_vix][0] < day:
            seen.append(vix_closes[at_vix])
            at_vix += 1
        bot.state["settings"]["enabled"] = buys
        bot.state["day"] = {}
        bot.state.pop("day_error", None)
        past.open_day(day, prices, recorded)
        mark_at = int(settings["rules"]["mark_at"].replace(":", ""))
        for m in minutes:
            marked = bot.state["day"].get("date") == day.isoformat()
            waiting = any(s.get("state") == "waiting" for s in (bot.state["day"].get("sides") or {}).values())
            if not bot.state["positions"] and (marked and not waiting or not marked and (m < mark_at or not buys)):
                if marked or not buys:
                    break
                continue
            clock["now"] = datetime(day.year, day.month, day.day, m // 100, m % 100, tzinfo=market.IST)
            past.at(pd.Timestamp(day) + pd.Timedelta(hours=m // 100, minutes=m % 100))
            bot.step(clock["now"])
        if not buys:
            counts["no_stored_prices"] += 1
            continue
        _count_day(bot.state["day"], day, counts)
    if progress:
        progress(len(days), len(days))
    if days and not counts["days"] and not (stopped and stopped()):
        raise ValueError(f"No stored option prices of {underlying} between {start:%d %b %Y} and {end:%d %b %Y}."
                         if stored_only else
                         f"No minute prices of {underlying} between {start:%d %b %Y} and {end:%d %b %Y}. Log in to your broker "
                         "(Kite has years of them).")
    trades = list(reversed(bot.state["closed"]))
    total = 0.0
    for t in trades:
        total += t["net"]
        curve.append({"time": t["sold_at"][:10], "value": round(total, 2)})
        t["why"] = _why(t["reason"])
    summary = _summary(trades)
    stored, estimated = [t for t in trades if t["stored"]], [t for t in trades if not t["stored"]]
    notes = []
    if summary["trades"] and summary["trades"] < FEW_TRADES:
        notes.append(f"Only {summary['trades']} trades: too few to tell skill from luck.")
    if estimated and stored_only:
        notes.append(f"{len(estimated)} of {len(trades)} trades were sold at an estimated price: the option had moved out of "
                     "the stored strikes by then.")
    elif estimated:
        notes.append(f"{len(estimated)} of {len(trades)} trades used an estimated option price. Estimates can be well off "
                     "for cheap options: trust the trades on stored prices more.")
    if counts["no_stored_option"]:
        notes.append(f"{counts['no_stored_option']} calls or puts were not tested because their price was not stored. The "
                     "downloaded prices hold only the nearest weekly expiry, so buys on expiry day are among them.")
    if summary["without_best_5"] is not None and summary["net"] > 0 > summary["without_best_5"]:
        notes.append("Without its 5 best trades this setup lost money.")
    if (settings["skip_vix_rise"] or settings["rules"]["vix_low"] or settings["rules"]["vix_high"]) and len(vix_closes) < 2:
        notes.append("India VIX could not be read, so the VIX rules were not applied.")
    if dropped:
        notes.append(f"{dropped} trades left out: no index prices on a day they were held.")
    return {"settings": settings, "start": start.isoformat(), "end": end.isoformat(), "lot_size": lot_size,
            "slippage_pct": slippage_pct, "stored_only": stored_only, "summary": summary,
            "stored": _summary(stored), "estimated": _summary(estimated), "counts": dict(counts), "dropped": dropped,
            "still_open": len(bot.state["positions"]), "stopped": bool(stopped and stopped()),
            "by_year": _groups(trades, lambda t: t["sold_at"][:4]),
            "by_side": _groups(trades, lambda t: "Calls" if t["side"] == "CE" else "Puts"),
            "by_exit": _groups(trades, lambda t: t["why"]),
            "by_weekday": sorted(_groups(trades, lambda t: date.fromisoformat(t["day"]).strftime("%A")),
                                 key=lambda g: ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"].index(g["name"])),
            "most_used": max((t["fill"] * t["quantity"] for t in trades), default=0), "equity": curve, "notes": notes,
            "trades": trades}


def _count_day(day_state: dict, day: date, counts: Counter) -> None:
    """Add what became of one day's marks to ``counts``."""
    if day_state.get("date") != day.isoformat() or str(day_state.get("skip", "")).startswith("Missed"):
        counts["not_marked"] += 1
        return
    counts["days"] += 1
    skip = day_state.get("skip")
    if skip:
        counts["skipped_weekday" if skip.startswith("No buys") else "skipped_expiry" if skip.startswith("Expiry")
               else "skipped_vix"] += 1
        return
    for side in day_state["sides"].values():
        state = side.get("state")
        if state == "waiting":
            counts["jumped_past" if side.get("held") else "never_reached"] += 1
        elif state == "no_stored_price":
            counts["no_stored_option"] += 1
        elif state in ("out_of_range", "no_price"):
            counts["out_of_range"] += 1


CSV_FIELDS = ["bought_at", "tradingsymbol", "side", "expiry", "quantity", "price_at_mark", "trigger", "fill", "stop", "target",
              "sold_at", "exit_price", "reason", "gross", "charges", "net", "prices"]


def csv_rows(result: dict) -> list[dict]:
    return [{**{k: t.get(k) for k in CSV_FIELDS}, "prices": "stored" if t["stored"] else "estimated"} for t in result["trades"]]
