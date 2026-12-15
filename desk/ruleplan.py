"""How a rule strategy enters and exits at price levels: its "plan" (desk/custom.py builds the signals).

Without a plan a rule strategy buys at the next candle's open and sells when its exit rules say so. A plan adds:

* **Entry**: at the next candle's open (``next_open``), or with an order at a level worked out on the signal candle:
  a **stop** order (Buy above the level: a breakout; Sell short below it) or a **limit** order (Buy at or under the
  level: a pullback; Sell short at or over it). The order stays out for ``valid`` candles. It fills at the level, or
  at the open when a candle opens past it.
* **Stoploss**: none, % or points from the entry, ``value`` × ATR(14) of the signal candle, or a level (for example
  the swing low, the signal candle's low, the support zone) read on the signal candle.
* **Target**: none, % or points, ``value`` × the planned risk (R: entry to stoploss), or a level.
* **Stoploss to cost** once the price has gone ``to_cost_r`` × the risk in the trade's favour (from the next candle).
* **Per day**: at most ``max_trades_day`` trades, and none after ``max_losses_day`` losing trades.
* The strategy's exit rules still apply: when they pass on a candle's close the trade is closed at the next open.

One trade at a time. Inside one candle the order of its high and low is unknown: when a candle reaches both the
stoploss and the target (or, on the candle an order fills, the stoploss) the stoploss is taken, the worse case, and
the result counts how often that was assumed.

``walk`` reads finished candles only and is shared by the backtest (``run``) and live algos (``live_state``), so
both see the same signals, the same levels and the same one-trade-at-a-time rule.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

ENTRIES = {"next_open": "At the next candle's open", "stop": "Order at a level: Buy above it (breakout), Sell short below it",
           "limit": "Order at a level: Buy at or under it (pullback), Sell short at or over it"}
STOPS = {"none": "None", "pct": "% from the entry", "points": "Points from the entry", "atr": "× ATR from the entry",
         "level": "At a price level"}
TARGETS = {"none": "None", "pct": "% from the entry", "points": "Points from the entry",
           "r": "× the risk (R)", "level": "At a price level"}


def _level(raw, label: str) -> dict:
    from . import indicators as ind
    from .custom import _side
    side = _side(raw, label)
    if "value" in side:
        return side
    if ind.OPERANDS[side["indicator"]].kind != "number":
        raise ValueError(f"{label}: choose a price level")
    return side


def _num(raw, label: str, lo: float, hi: float, integer: bool = False):
    from .custom import _number
    return _number(raw, label, lo, hi, integer)


def _exit_part(raw, label: str, kinds: dict) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    kind = raw.get("kind") or "none"
    if kind not in kinds:
        raise ValueError(f"{label}: choose one of {', '.join(kinds.values())}")
    out: dict = {"kind": kind}
    if kind in ("pct", "points", "atr", "r"):
        top = {"pct": 50, "points": 1e6, "atr": 20, "r": 20}[kind]
        out["value"] = _num(raw.get("value"), f"{label} ({kinds[kind]})", 0.01, top)
    if kind == "level":
        out["level"] = _level(raw.get("level"), f"{label} level for a Buy")
        out["short_level"] = _level(raw.get("short_level") or raw.get("level"), f"{label} level for a Sell short")
    return out


def validate(raw) -> dict | None:
    """A clean plan, or None for no plan (next open entry, exit rules only); raises ValueError."""
    if raw in (None, {}, ""):
        return None
    if not isinstance(raw, dict):
        raise ValueError("The entry and exit plan must be an object")
    entry_raw = raw.get("entry") if isinstance(raw.get("entry"), dict) else {}
    kind = entry_raw.get("kind") or "next_open"
    if kind not in ENTRIES:
        raise ValueError("Entry: at the next open, or with an order at a level")
    entry: dict = {"kind": kind}
    if kind != "next_open":
        entry["level"] = _level(entry_raw.get("level"), "Entry level for a Buy")
        entry["short_level"] = _level(entry_raw.get("short_level") or entry_raw.get("level"), "Entry level for a Sell short")
        entry["valid"] = _num(entry_raw.get("valid", 3), "Order stays out for (candles)", 1, 100, True)
    out = {"entry": entry, "stop": _exit_part(raw.get("stop"), "Stoploss", STOPS),
           "target": _exit_part(raw.get("target"), "Target", TARGETS)}
    if out["target"]["kind"] == "r" and out["stop"]["kind"] == "none":
        raise ValueError("A target in R (× the risk) needs a stoploss")
    to_cost = raw.get("to_cost_r", 0) or 0
    if to_cost:
        if out["stop"]["kind"] == "none":
            raise ValueError("Stoploss to cost needs a stoploss")
        out["to_cost_r"] = _num(to_cost, "Stoploss to cost after (× risk)", 0.1, 20)
    for key, label in (("max_trades_day", "Trades a day at most"), ("max_losses_day", "Stop for the day after losses")):
        value = raw.get(key, 0) or 0
        if value:
            out[key] = _num(value, label, 1, 50, True)
    if (kind == "next_open" and out["stop"]["kind"] == "none" and out["target"]["kind"] == "none"
            and len(out) == 3):
        return None                                   # nothing beyond the default
    return out


def describe(plan: dict) -> str:
    from .custom import _text
    e = plan["entry"]
    parts = []
    if e["kind"] == "next_open":
        parts.append("Enter at the next open")
    else:
        word = "above" if e["kind"] == "stop" else "at or under"
        parts.append(f"Enter with an order: Buy {word} {_text(e['level'])}"
                     + (f" / Sell short {'below' if e['kind'] == 'stop' else 'at or over'} {_text(e['short_level'])}"
                        if e["short_level"] != e["level"] else "") + f", for {e['valid']} candle{'s' if e['valid'] > 1 else ''}")
    for key, label in (("stop", "stoploss"), ("target", "target")):
        part = plan[key]
        if part["kind"] == "none":
            continue
        if part["kind"] == "level":
            text = _text(part["level"]) + ("" if part["short_level"] == part["level"] else f" (short: {_text(part['short_level'])})")
        else:
            unit = {"pct": "%", "points": " points", "atr": " × ATR", "r": " × risk"}[part["kind"]]
            text = f"{part['value']:g}{unit}"
        parts.append(f"{label} {text}")
    if plan.get("to_cost_r"):
        parts.append(f"stoploss to cost after {plan['to_cost_r']:g} × risk")
    if plan.get("max_trades_day"):
        parts.append(f"at most {plan['max_trades_day']} trade{'s' if plan['max_trades_day'] > 1 else ''} a day")
    if plan.get("max_losses_day"):
        parts.append(f"stop for the day after {plan['max_losses_day']} loss{'es' if plan['max_losses_day'] > 1 else ''}")
    return "; ".join(parts) + "."


# -- the walk -----------------------------------------------------------------------------------------------------

def _clock(text: str):
    return pd.Timestamp(f"2000-01-01 {text}").time()


def signals(spec: dict, bars: pd.DataFrame) -> dict:
    """Per candle (all from finished candles): the Buy/Sell-short entry and exit conditions, and the plan's levels."""
    from . import custom, indicators as ind
    cache: dict = {}
    n = len(bars)
    false = np.zeros(n, dtype=bool)

    def group(key):
        g = spec.get(key)
        return custom._passes(g, bars, cache).to_numpy(bool) if g and g["rules"] else false

    plan = spec.get("plan") or {"entry": {"kind": "next_open"}, "stop": {"kind": "none"}, "target": {"kind": "none"}}

    def series(side):
        return custom._series(side, bars, cache).to_numpy(float) if side else None

    out = {"long_in": group("entry"), "long_out": group("exit"), "short_in": group("short_entry"),
           "short_out": group("short_exit"), "plan": plan,
           "atr": ind.atr(bars, 14).to_numpy(float)}
    for key in ("entry", "stop", "target"):
        part = plan[key]
        if part.get("level"):
            out[f"{key}_level"] = {1: series(part["level"]), -1: series(part["short_level"])}
    return out


def _risk_levels(plan: dict, sig: dict, k: int, side: int, entry: float) -> tuple[float | None, float | None, str]:
    """Stoploss and target for an entry at ``entry`` from the signal candle ``k``; ``why`` when it is not taken."""
    stop_part, target_part = plan["stop"], plan["target"]
    stop = None
    if stop_part["kind"] == "pct":
        stop = entry * (1 - side * stop_part["value"] / 100)
    elif stop_part["kind"] == "points":
        stop = entry - side * stop_part["value"]
    elif stop_part["kind"] == "atr":
        a = sig["atr"][k]
        if math.isnan(a):
            return None, None, "ATR not ready"
        stop = entry - side * stop_part["value"] * a
    elif stop_part["kind"] == "level":
        stop = float(sig["stop_level"][side][k])
        if math.isnan(stop):
            return None, None, "stoploss level not known yet"
        if side * (entry - stop) <= 0:
            return None, None, "price already past the stoploss level"
    target = None
    if target_part["kind"] == "pct":
        target = entry * (1 + side * target_part["value"] / 100)
    elif target_part["kind"] == "points":
        target = entry + side * target_part["value"]
    elif target_part["kind"] == "r":
        target = entry + side * target_part["value"] * abs(entry - stop)
    elif target_part["kind"] == "level":
        target = float(sig["target_level"][side][k])
        if math.isnan(target):
            return None, None, "target level not known yet"
        if side * (target - entry) <= 0:
            return None, None, "price already past the target level"
    return stop, target, ""


def walk(bars: pd.DataFrame, spec: dict, *, may_long: bool = True, may_short: bool = True, intraday: bool = False,
         window: tuple[str, str, str] | None = None, start: int = 0, sig: dict | None = None) -> dict:
    """Trades the plan makes on ``bars`` (finished candles), in prices (no sizing, no charges).

    ``window`` (trade start, trade end, square-off as HH:MM) makes trades intraday: entries only inside it, the trade
    closed at the square-off, never carried overnight. Returns ``trades`` (each with ``side``, ``signal_i``,
    ``entry_i``, ``entry``, ``stop``, ``target``, ``exit_i``, ``exit``, ``reason``, ``how``), ``open`` (the trade
    still open after the last candle, or None), ``pending`` (an order or next-open entry the last candle left waiting:
    ``side``, ``signal_i``, ``kind``, ``level``, ``left`` candles) and ``stats``.
    """
    sig = sig or signals(spec, bars)
    plan = sig["plan"]
    entry_kind = plan["entry"]["kind"]
    valid = plan["entry"].get("valid", 1)
    n = len(bars)
    opens, highs, lows, closes = (bars[c].to_numpy(float) for c in ("Open", "High", "Low", "Close"))
    index = bars.index
    days = index.normalize() if intraday else None
    times = index.time if intraday else None
    w_start = w_end = close_at = None
    if window:
        w_start, w_end, close_at = (_clock(t) for t in window)
    stats = {"signals": 0, "orders": 0, "expired": 0, "assumed_stop_first": 0, "skipped": {}}
    trades: list[dict] = []
    pos = None                      # the open trade
    order = None                    # {side, signal_i, kind, level, left}
    day_trades = day_losses = 0
    day_key = None

    def skip(why: str) -> None:
        stats["skipped"][why] = stats["skipped"].get(why, 0) + 1

    def close(i: int, price: float, reason: str) -> None:
        nonlocal pos, day_losses
        pos.update(exit_i=i, exit=float(price), reason=reason)
        if pos["side"] * (pos["exit"] - pos["entry"]) <= 0:
            day_losses += 1
        trades.append(pos)
        pos = None

    def open_at(i: int, side: int, price: float, k: int, how: str) -> bool:
        nonlocal pos, day_trades
        stop, target, why = _risk_levels(plan, sig, k, side, price)
        if why:
            skip(why)
            return False
        pos = {"side": side, "signal_i": k, "entry_i": i, "entry": float(price), "stop": stop, "target": target,
               "risk": abs(price - stop) if stop is not None else None, "how": how, "exit_i": None, "exit": None,
               "reason": None, "to_cost": False}
        day_trades += 1
        return True

    def exits_in(i: int, from_open: bool) -> None:
        """The stoploss and target inside candle ``i`` (gap at the open first when ``from_open``)."""
        side, stop, target = pos["side"], pos["stop"], pos["target"]
        if from_open:
            if stop is not None and side * (opens[i] - stop) <= 0:
                close(i, opens[i], "stoploss (gap)")
                return
            if target is not None and side * (opens[i] - target) >= 0:
                close(i, opens[i], "target (gap)")
                return
        hit_stop = stop is not None and (lows[i] <= stop if side > 0 else highs[i] >= stop)
        hit_target = target is not None and (highs[i] >= target if side > 0 else lows[i] <= target)
        if hit_stop and hit_target:
            stats["assumed_stop_first"] += 1
            close(i, stop, "stoploss")
        elif hit_stop:
            close(i, stop, "stoploss to cost" if pos["to_cost"] else "stoploss")
        elif hit_target:
            close(i, target, "target")

    for i in range(n):
        if intraday:
            if day_key is None or days[i] != day_key:
                if pos is not None and i > 0:
                    close(i - 1, closes[i - 1], "square-off")
                order = None
                day_key, day_trades, day_losses = days[i], 0, 0
            if pos is not None and close_at is not None and times[i] >= close_at:
                close(i, opens[i], "square-off")
        elif day_key is None or index[i].normalize() != day_key:
            day_key, day_trades, day_losses = index[i].normalize(), 0, 0
        may_enter = i >= start and (w_start is None or w_start <= times[i] < w_end)
        capped = ((plan.get("max_trades_day") and day_trades >= plan["max_trades_day"])
                  or (plan.get("max_losses_day") and day_losses >= plan["max_losses_day"]))

        # 1. The order or next-open entry left by the candles before.
        if pos is None and order is not None:
            side, k = order["side"], order["signal_i"]
            if not may_enter or capped:
                if not may_enter and i >= start:
                    skip("outside the trade window")
                order = None
            elif order["kind"] == "next_open":
                if open_at(i, side, opens[i], k, "next open"):
                    exits_in(i, False)
                order = None
            else:
                level = order["level"]
                filled = None
                if order["kind"] == "stop":
                    if side * (opens[i] - level) >= 0:
                        filled = (opens[i], "gap past the level")
                    elif (highs[i] >= level) if side > 0 else (lows[i] <= level):
                        filled = (level, "at the level")
                else:
                    if side * (opens[i] - level) <= 0:
                        filled = (opens[i], "opened past the level")
                    elif (lows[i] <= level) if side > 0 else (highs[i] >= level):
                        filled = (level, "at the level")
                if filled:
                    order_kind, order = order["kind"], None
                    if open_at(i, side, filled[0], k, filled[1]):
                        if filled[1] == "at the level":
                            # Filled inside the candle: whether the stoploss came after the fill is unknown, so a
                            # stoploss inside this candle is taken (the worse case). A target beyond a breakout level
                            # can only come after the fill; after a pullback fill it is left to the next candles.
                            stop, target = pos["stop"], pos["target"]
                            hit_stop = stop is not None and (lows[i] <= stop if side > 0 else highs[i] >= stop)
                            hit_target = (order_kind == "stop" and target is not None
                                          and (highs[i] >= target if side > 0 else lows[i] <= target))
                            if hit_stop:
                                stats["assumed_stop_first"] += 1
                                close(i, stop, "stoploss")
                            elif hit_target:
                                close(i, target, "target")
                        else:
                            exits_in(i, False)
                else:
                    order["left"] -= 1
                    if order["left"] <= 0:
                        stats["expired"] += 1
                        order = None
        elif pos is not None:
            # 2. The open trade: its exit rules from the last candle (at this open), then stoploss and target.
            if i > 0 and (sig["long_out"][i - 1] if pos["side"] > 0 else sig["short_out"][i - 1]) \
                    and pos["entry_i"] < i:
                close(i, opens[i], "exit rule")
            else:
                exits_in(i, True)

        # 3. After the close: stoploss to cost, then a new signal.
        if pos is not None and plan.get("to_cost_r") and pos["risk"] and not pos["to_cost"]:
            best = highs[i] if pos["side"] > 0 else lows[i]
            if pos["side"] * (best - pos["entry"]) >= plan["to_cost_r"] * pos["risk"] and pos["exit_i"] is None:
                pos["stop"], pos["to_cost"] = pos["entry"], True
        if pos is None and order is None and i >= start:
            want = 0
            if may_long and sig["long_in"][i] and not sig["long_out"][i]:
                want = 1
            if may_short and sig["short_in"][i] and not sig["short_out"][i]:
                want = 0 if want else -1
            if want:
                stats["signals"] += 1
                if entry_kind == "next_open":
                    order = {"side": want, "signal_i": i, "kind": "next_open", "level": None, "left": 1}
                else:
                    level = float(sig["entry_level"][want][i])
                    if not math.isnan(level):
                        order = {"side": want, "signal_i": i, "kind": entry_kind, "level": level, "left": valid}
                        stats["orders"] += 1
                    else:
                        skip("entry level not known yet")
    pending = None
    if order is not None:
        pending = {**order, "at": index[order["signal_i"]]}
    return {"trades": trades, "open": pos, "pending": pending, "stats": stats}


# -- the backtest ---------------------------------------------------------------------------------------------------

def run(spec: dict, bars: pd.DataFrame, resolved: dict, params, benchmark: pd.Series | None = None, schedule=None,
        finer=None, trade_from=None, strategy=None, bigger=None) -> dict:
    """Backtest a rule strategy with a plan on ``bars`` (``params``: ``backtest.BacktestParams``). The result has the
    stock backtest's layout plus ``plan`` (signals, orders, skips, stoploss-first assumptions)."""
    from .backtest import _curve_stats, _metrics, _points
    from .charges import DEFAULT_SCHEDULE, order_charges

    schedule = schedule or DEFAULT_SCHEDULE
    if params.rules().active or params.trailing_stop_pct or (params.steps and params.steps.active) \
            or (params.adds and params.adds.active):
        raise ValueError(f"{spec['name']} has its own stoploss and target in its plan. Clear the stoploss, target, "
                         f"trailing stoploss, profit steps and adds on the Backtest screen to run it.")
    same_day = not params.holds_overnight
    product = "MIS" if same_day else "CNC"
    intraday = params.intraday
    has_short = bool(spec.get("short_entry", {}).get("rules"))
    may_short = has_short and product == "MIS"
    stamp = "%Y-%m-%d %H:%M" if intraday else "%Y-%m-%d"
    index = bars.index
    n = len(bars)
    start = 0
    if trade_from is not None:
        start = int(np.searchsorted(index.normalize(), pd.Timestamp(trade_from).normalize()))
        if n - start < 30:
            raise ValueError(f"only {n - start} candles from {pd.Timestamp(trade_from):%d %b %Y}; a backtest needs at least 30")
    window = (params.trade_start, params.trade_end, params.square_off) if same_day else None
    walked = walk(bars, spec, may_long=bool(spec["entry"]["rules"]), may_short=may_short, intraday=intraday and same_day,
                  window=window, start=start)
    slip = params.slippage_bps / 10_000
    closes = bars["Close"].to_numpy(float)
    highs, lows = bars["High"].to_numpy(float), bars["Low"].to_numpy(float)
    sessions = np.cumsum(np.r_[True, index.normalize()[1:] != index.normalize()[:-1]]) if n else np.array([])
    max_hold = params.max_hold_days if params.holds_overnight else 0

    cash = float(params.capital)
    total_charges = 0.0
    trades: list[dict] = []
    sim = list(walked["trades"]) + ([walked["open"]] if walked["open"] else [])
    for t in sim:
        if max_hold and t["exit_i"] is not None:
            limit = next((j for j in range(t["entry_i"] + 1, n) if sessions[j] - sessions[t["entry_i"]] >= max_hold), None)
            if limit is not None and limit < t["exit_i"]:
                t.update(exit_i=limit, exit=float(bars["Open"].iloc[limit]), reason=f"held {max_hold} days")
    equity = np.full(n, np.nan)
    in_market = 0
    k = 0
    order_trades = sorted(sim, key=lambda t: t["entry_i"])
    pos = None
    for i in range(n):
        while pos is None and k < len(order_trades) and order_trades[k]["entry_i"] == i:
            t = order_trades[k]
            k += 1
            side = t["side"]
            fill = t["entry"] * (1 + slip * side)
            budget = min(cash, cash * params.allocation_pct / 100)
            shares = int(budget // fill)
            fee = 0.0
            while shares > 0:
                fee = order_charges("BUY" if side > 0 else "SELL", shares, fill, product, params.exchange, schedule).total
                if shares * fill + fee <= budget:
                    break
                shares -= 1
            if shares <= 0:
                walked["stats"]["skipped"]["cash too small for one share"] = \
                    walked["stats"]["skipped"].get("cash too small for one share", 0) + 1
                continue
            cash -= fee
            total_charges += fee
            pos = {"t": t, "qty": shares, "fill": fill, "fee": fee, "worst": fill, "best": fill}
        if pos is not None:
            t, side = pos["t"], pos["t"]["side"]
            pos["worst"], pos["best"] = min(pos["worst"], lows[i]), max(pos["best"], highs[i])
            if t["exit_i"] == i:
                fill = t["exit"] * (1 - slip * side)
                same = product == "CNC" and sessions[i] == sessions[t["entry_i"]]
                paid_in = pos["fee"]
                if same:
                    due = order_charges("BUY", pos["qty"], pos["fill"], "MIS", params.exchange, schedule).total
                    cash += pos["fee"] - due
                    total_charges -= pos["fee"] - due
                    paid_in = due
                fee = order_charges("SELL" if side > 0 else "BUY", pos["qty"], fill, "MIS" if same else product,
                                    params.exchange, schedule).total
                gross = side * pos["qty"] * (fill - pos["fill"])
                cash += gross - fee
                total_charges += fee
                trades.append(_row(t, pos, index, stamp, fill, gross - fee - paid_in, paid_in, False))
                pos = None
                equity[i] = cash
                continue
            in_market += 1
            equity[i] = cash + side * pos["qty"] * (closes[i] - pos["fill"])
        else:
            equity[i] = cash
    if pos is not None:
        t, side = pos["t"], pos["t"]["side"]
        pnl = side * pos["qty"] * (closes[-1] - pos["fill"]) - pos["fee"]
        trades.append(_row(t, pos, index, stamp, closes[-1], pnl, pos["fee"], True))

    dates = index[start:]
    curve = pd.Series(equity[start:], index=dates).ffill().fillna(params.capital)
    hold = params.capital * bars["Close"].iloc[start:] / bars["Close"].iloc[start]
    in_market_days = in_market
    if intraday:
        day = dates.normalize()
        curve, hold = curve.groupby(day).last(), hold.groupby(day).last()
        in_market_days = int(round(in_market / max(len(dates), 1) * len(curve)))
    reasons: dict[str, int] = {}
    for t in trades:
        reasons[t["exit"]] = reasons.get(t["exit"], 0) + 1
    closed = [t for t in trades if not t["open"]]
    rs = [t["r_multiple"] for t in closed if t["r_multiple"] is not None]
    stats = walked["stats"]
    stats["average_r"] = round(float(np.mean(rs)), 2) if rs else None
    stats["long_trades"] = sum(1 for t in closed if t["side"] == "LONG")
    stats["short_trades"] = sum(1 for t in closed if t["side"] == "SHORT")
    stats["rules"] = describe(spec["plan"])
    notes = []
    if has_short and not may_short:
        notes.append("The Sell-short rules were not traded: a delivery (positional) trade cannot sell short. Choose "
                     "an intraday trade to test them.")
    if stats["assumed_stop_first"]:
        notes.append(f"{stats['assumed_stop_first']} candle(s) reached the stoploss and the target (or the entry) in "
                     f"an unknown order: the stoploss was taken first, the worse case. Smaller candles make this rarer.")
    if stats["expired"]:
        notes.append(f"{stats['expired']} order(s) were not filled in time and lapsed.")
    stats["notes"] = notes
    out = {
        "strategy": {"key": getattr(strategy, "key", "custom"), "name": spec["name"], "params": dict(resolved)},
        "params": params.as_dict(),
        "period": {"start": dates[0].strftime("%Y-%m-%d"), "end": dates[-1].strftime("%Y-%m-%d"),
                   "bars": len(dates), "days": len(curve)},
        "trade_type": params.trade_type,
        "metrics": {**_metrics(curve, trades, params, total_charges, in_market_days), "reentries": 0,
                    "steps_booked": 0, "adds_made": 0, "adds_skipped": 0,
                    "exits": {"by_reason": reasons, "rules": stats["rules"], "unit": "price", "stop_loss": 0, "target": 0,
                              "deepest_fall_pct": min((t["worst_pct"] for t in trades), default=None),
                              "highest_rise_pct": max((t["best_pct"] for t in trades), default=None),
                              "stop_unused": False, "target_unused": False}},
        "buy_hold": _curve_stats(hold, params),
        "trades": trades,
        "equity": _points(curve),
        "buy_hold_equity": _points(hold),
        "benchmark_equity": None, "benchmark": None,
        "plan": stats,
    }
    if benchmark is not None:
        bench = benchmark.reindex(curve.index).ffill().dropna()
        if len(bench) >= 2 and bench.index[0] <= curve.index[min(5, len(curve) - 1)]:
            scaled = params.capital * bench / bench.iloc[0]
            out["benchmark_equity"] = _points(scaled)
            out["benchmark"] = _curve_stats(scaled, params)
    return out


def _row(t: dict, pos: dict, index, stamp: str, fill: float, pnl: float, paid_in: float, still_open: bool) -> dict:
    side = t["side"]
    entry = pos["fill"]
    lo, hi = min(pos["worst"], fill), max(pos["best"], fill)
    risk = abs(t["entry"] - t["stop"]) * pos["qty"] if t["stop"] is not None else 0
    end = index[-1] if still_open else index[t["exit_i"]]
    return {
        "entry_date": index[t["entry_i"]].strftime(stamp), "exit_date": None if still_open else end.strftime(stamp),
        "quantity": pos["qty"], "entry_price": round(entry, 2), "exit_price": round(float(fill), 2),
        "pnl": round(float(pnl), 2), "return_pct": round(float(pnl / (pos["qty"] * entry + paid_in) * 100), 2),
        "days": int((end - index[t["entry_i"]]).days), "exit": "open" if still_open else t["reason"],
        "open": still_open, "reentry": False,
        "worst_pct": round(((lo / entry - 1) if side > 0 else (1 - hi / entry)) * 100, 2),
        "best_pct": round(((hi / entry - 1) if side > 0 else (1 - lo / entry)) * 100, 2),
        "r_multiple": round(float(pnl / risk), 2) if risk > 0 and not still_open else None,
        "side": "LONG" if side > 0 else "SHORT", "signal": index[t["signal_i"]].strftime(stamp),
        "stop": None if t["stop"] is None else round(t["stop"], 2),
        "target": None if t["target"] is None else round(t["target"], 2), "how": t["how"],
    }


def engine(spec: dict):
    """The stock-backtest engine for this rule strategy (``Strategy.engine``)."""
    def run_it(bars, resolved, params, benchmark=None, schedule=None, **kw):
        return run(spec, bars, resolved, params, benchmark, schedule, **kw)
    return run_it


# -- live -----------------------------------------------------------------------------------------------------------

def live_state(spec: dict, bars: pd.DataFrame, *, may_long: bool = True, may_short: bool = True,
               intraday: bool = False, window: tuple[str, str, str] | None = None) -> dict:
    """What a live algo should do after the last FINISHED candle in ``bars``: the same walk as the backtest.

    ``pending`` (an entry due now: ``kind`` next_open, or an order at ``level`` with ``left`` candles), with the
    signal candle's id; ``sim_open`` when the walk is inside a trade (a live algo that is flat then waits, as the
    backtest takes one trade at a time); and the levels a fill at a given price gets (``levels_for``)."""
    sig = signals(spec, bars)
    walked = walk(bars, spec, may_long=may_long, may_short=may_short, intraday=intraday, window=window, sig=sig)
    pending = walked["pending"]
    out = {"pending": None, "sim_open": walked["open"] is not None, "last": bars.index[-1] if len(bars) else None}
    if pending:
        k = pending["signal_i"]
        out["pending"] = {"side": pending["side"], "kind": pending["kind"], "level": pending["level"],
                          "left": pending["left"], "signal": bars.index[k].strftime("%Y-%m-%d %H:%M"), "signal_i": k}
        out["_sig"] = sig
    out["exit_long"] = bool(sig["long_out"][-1]) if len(bars) else False
    out["exit_short"] = bool(sig["short_out"][-1]) if len(bars) else False
    return out


def levels_for(spec: dict, state: dict, price: float) -> tuple[float | None, float | None, str]:
    """Stoploss and target for a live fill at ``price`` on ``state``'s pending entry (as the backtest sets them)."""
    pending = state["pending"]
    plan = spec.get("plan") or {"stop": {"kind": "none"}, "target": {"kind": "none"}}
    return _risk_levels(plan, state["_sig"], pending["signal_i"], pending["side"], price)


def is_finite(x) -> bool:
    return x is not None and isinstance(x, (int, float)) and math.isfinite(x)
