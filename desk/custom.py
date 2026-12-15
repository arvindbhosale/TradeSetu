"""Strategies the user builds from rules: indicators, price levels, price action, time, any timeframe.

A custom strategy has a Buy side (``entry``/``exit``) and, optionally, a Sell-short side
(``short_entry``/``short_exit``). Each side is an entry group and an exit group. Each rule compares one indicator
with another indicator or a number (``RSI(14) < 30``, ``Close crosses above SMA(50)``), or the candle's price action
with a level (``Price bounces up from Support zone``). A group passes when ALL or ANY of its rules (or one level of
sub-groups) do. A side goes in when its entry group passes and out when its exit group passes; exit wins a tie.

Every side of a rule can read a bigger timeframe (only its last FINISHED candle, see ``on_timeframe``), look back
N candles, and carry simple maths (× a number, + a number, + k × ATR). A rule can also be required on any of, or on
each of, the last N candles.

Without a ``plan`` a strategy acts at the next candle's open and runs anywhere a built-in strategy does. With a plan
(``desk/ruleplan.py``) it enters at a price level and exits at its own stoploss and target.
"""

from __future__ import annotations

import contextlib
import json
import re
import threading
import uuid
from pathlib import Path

import pandas as pd

from . import indicators as ind
from .settings import home
from .strategies import STRATEGIES, Strategy, _latch

OPS = {
    ">": "is above", "<": "is below", ">=": "is at or above", "<=": "is at or below",
    "crosses_above": "crosses above", "crosses_below": "crosses below",
    "is_one_of": "is one of",
}
TIME_OPS = {">": "is after", "<": "is before", ">=": "is at or after", "<=": "is at or before"}
# Price action against a level, for "Price (this candle)" on the left.
PA_OPS = {
    "touches": "touches",
    "bounces_up": "bounces up from",
    "turns_down": "turns down from",
    "breaks_above": "closes above (breaks)",
    "breaks_below": "closes below (breaks)",
    "retests_up": "retests from above after breaking up through",
    "retests_down": "retests from below after breaking down through",
}
WHEN = {"now": "on this candle", "within": "on any of the last N candles", "in_a_row": "on each of the last N candles"}
# Rule timeframes: "" is the strategy's own candles. A bigger one reads its last FINISHED candle only.
TIMEFRAMES = {"": "this candle size", "5m": "5 minutes", "15m": "15 minutes", "30m": "30 minutes", "1h": "1 hour",
              "1d": "1 day", "1w": "1 week"}
TF_MINUTES = {"5m": 5, "15m": 15, "30m": 30, "1h": 60}
MAX_RULES = 12
MAX_STRATEGIES = 50
PREFIX = "custom:"


def _number(value, label: str, lo: float, hi: float, integer: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or not lo <= value <= hi:
        raise ValueError(f"{label} must be a number from {lo:g} to {hi:g}")
    if integer and float(value) != int(value):
        raise ValueError(f"{label} must be a whole number")
    return int(value) if integer else float(value)


def _side(raw, label: str) -> dict:
    if not isinstance(raw, dict):
        raise ValueError(f"{label} is missing")
    if "value" in raw and raw.get("indicator") in (None, "", "value"):
        value = raw["value"]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or abs(value) > 1e12:
            raise ValueError(f"{label}: enter a number")
        return {"value": float(value)}
    key = raw.get("indicator")
    if key not in ind.OPERANDS:
        raise ValueError(f"{label}: choose an indicator")
    operand = ind.OPERANDS[key]
    out = {"indicator": key, "params": ind.resolve_params(operand, raw.get("params"))}
    tf = raw.get("tf") or ""
    if tf not in TIMEFRAMES:
        raise ValueError(f"{label}: unknown timeframe {tf!r}")
    if tf:
        if operand.kind not in ("number", "pattern"):
            raise ValueError(f"{label}: {operand.label} has no timeframe of its own")
        if operand.intraday and tf in ("1d", "1w"):
            raise ValueError(f"{label}: {operand.label} needs intraday candles, not {TIMEFRAMES[tf]}")
        out["tf"] = tf
    ago = raw.get("ago", 0) or 0
    if ago:
        if operand.kind in ("time", "weekday", "candle"):
            raise ValueError(f"{label}: {operand.label} cannot look back")
        out["ago"] = _number(ago, f"{label}: candles ago", 0, 200, True)
    if operand.kind == "number":
        times, plus, plus_atr = raw.get("times", 1), raw.get("plus", 0), raw.get("plus_atr", 0)
        times = 1 if times in (None, "") else times
        if times != 1:
            out["times"] = _number(times, f"{label}: times", -1000, 1000)
        if plus not in (None, "", 0):
            out["plus"] = _number(plus, f"{label}: plus", -1e9, 1e9)
        if plus_atr not in (None, "", 0):
            out["plus_atr"] = _number(plus_atr, f"{label}: plus × ATR", -50, 50)
    return out


def _is_clock(value: float) -> bool:
    hhmm = int(value)
    return hhmm == value and 0 <= hhmm // 100 <= 23 and 0 <= hhmm % 100 <= 59


def _days(raw, where: str) -> list[int]:
    days = raw.get("days") if isinstance(raw, dict) else raw
    if (not isinstance(days, list) or not days
            or not all(isinstance(d, int) and not isinstance(d, bool) and 1 <= d <= 7 for d in days)):
        raise ValueError(f"{where}: tick at least one day")
    return sorted(set(days))


def _patterns(raw, where: str) -> list[str]:
    from .candles import PATTERNS
    chosen = raw.get("patterns") if isinstance(raw, dict) else raw
    if (not isinstance(chosen, list) or not chosen or len(chosen) > len(PATTERNS)
            or not all(isinstance(k, str) and k in PATTERNS for k in chosen)):
        raise ValueError(f"{where}: tick at least one candle pattern")
    return [k for k in PATTERNS if k in chosen]


def _when(raw, where: str) -> dict | None:
    if raw in (None, "", {}) or (isinstance(raw, dict) and raw.get("mode", "now") == "now"):
        return None
    if not isinstance(raw, dict) or raw.get("mode") not in WHEN:
        raise ValueError(f"{where}: choose when the rule must hold")
    return {"mode": raw["mode"], "bars": _number(raw.get("bars"), f"{where}: number of candles", 1, 100, True)}


def _rule(rule, where: str) -> dict:
    if not isinstance(rule, dict):
        raise ValueError(f"{where}: choose a comparison")
    left = _side(rule.get("left"), f"{where}, left side")
    if "value" in left:
        raise ValueError(f"{where}: the left side must be an indicator")
    kind = ind.OPERANDS[left["indicator"]].kind
    op = rule.get("op")
    when = _when(rule.get("when"), where)
    extra = {"when": when} if when else {}
    if kind == "candle":
        if op not in PA_OPS:
            raise ValueError(f"{where}: Price (this candle) takes touches, bounces up from, turns down from, "
                             f"closes above/below or retests")
        right = _side(rule.get("right"), f"{where}, right side")
        if right.get("indicator") and ind.OPERANDS[right["indicator"]].kind != "number":
            raise ValueError(f"{where}: compare the candle with a price level")
        out = {"left": left, "op": op, "right": right, **extra}
        if op in ("retests_up", "retests_down"):
            out["within"] = _number(rule.get("within", 10), f"{where}: break within (candles)", 1, 100, True)
        return out
    if op not in OPS:
        raise ValueError(f"{where}: choose a comparison")
    if kind == "pattern":
        if op != "is_one_of":
            raise ValueError(f"{where}: Candle pattern takes \"is one of\"")
        return {"left": left, "op": "is_one_of", "right": {"patterns": _patterns(rule.get("right"), where)}, **extra}
    if kind == "weekday":
        if op != "is_one_of":
            raise ValueError(f"{where}: Day of week takes \"is one of\"")
        return {"left": left, "op": "is_one_of", "right": {"days": _days(rule.get("right"), where)}, **extra}
    if op == "is_one_of":
        raise ValueError(f"{where}: \"is one of\" is for Day of week and Candle pattern")
    right = _side(rule.get("right"), f"{where}, right side")
    if kind == "time":
        if op not in TIME_OPS:
            raise ValueError(f"{where}: Time of day takes after or before, not crosses")
        if "value" not in right or not _is_clock(right["value"]):
            raise ValueError(f"{where}: enter a time like 09:20")
    elif right.get("indicator") and ind.OPERANDS[right["indicator"]].kind != "number":
        raise ValueError(f"{where}: {ind.OPERANDS[right['indicator']].label} can only be on the left side")
    return {"left": left, "op": op, "right": right, **extra}


def _group(raw, label: str, required: bool, depth: int = 0, count: list | None = None) -> dict:
    count = count if count is not None else [0]
    if raw is None and not required:
        return {"match": "all", "rules": []}
    if not isinstance(raw, dict):
        raise ValueError(f"{label} rules are missing")
    match = raw.get("match", "all")
    if match not in ("all", "any"):
        raise ValueError(f"{label}: match must be all or any")
    rules = raw.get("rules")
    if rules is None and not required:
        rules = []
    if not isinstance(rules, list) or (required and not rules):
        raise ValueError(f"Add at least one {label} rule")
    out = []
    for number, rule in enumerate(rules, 1):
        where = f"{label} rule {number}"
        if isinstance(rule, dict) and "rules" in rule:
            if depth:
                raise ValueError(f"{where}: a group inside a group is not allowed")
            sub = _group(rule, f"{label} group {number}", True, depth + 1, count)
            out.append(sub)
            continue
        count[0] += 1
        if count[0] > MAX_RULES:
            raise ValueError(f"{label}: at most {MAX_RULES} rules")
        out.append(_rule(rule, where))
    return {"match": match, "rules": out}


def validate(raw: dict) -> dict:
    """A clean spec from untrusted input; raises ValueError naming the problem.

    ``entry``/``exit`` are the Buy rules, ``short_entry``/``short_exit`` the Sell-short rules (optional). A side is
    on when its entry group has rules; at least one side must be on, and each side that is on needs exit rules
    unless ``plan`` gives it a stoploss or target.
    """
    if not isinstance(raw, dict):
        raise ValueError("the strategy must be an object")
    name = " ".join(str(raw.get("name", "")).split())
    if not 1 <= len(name) <= 50 or not re.fullmatch(r"[\w &+\-.,()%/]+", name):
        raise ValueError("Give the strategy a name of up to 50 letters, digits or spaces")
    from . import ruleplan
    plan = ruleplan.validate(raw.get("plan"))
    has_exit = bool(plan and (plan["stop"]["kind"] != "none" or plan["target"]["kind"] != "none"
                              or plan.get("exit_at")))
    count = [0]
    entry = _group(raw.get("entry"), "Buy", False, count=count)
    short_entry = _group(raw.get("short_entry"), "Sell short", False, count=count)
    if not entry["rules"] and not short_entry["rules"]:
        raise ValueError("Add at least one Buy rule or one Sell-short rule")
    out = {"name": name}
    for key, group, exit_key, label in (("entry", entry, "exit", "Buy"), ("short_entry", short_entry, "short_exit",
                                                                            "Sell short")):
        exit_label = "Sell" if label == "Buy" else "Buy back"
        if group["rules"]:
            out[key] = group
            out[exit_key] = _group(raw.get(exit_key), exit_label, not has_exit, count=count)
        elif key == "entry":
            out["entry"] = group
            out["exit"] = {"match": "any", "rules": []}
    if plan:
        out["plan"] = plan
    return out


# -- evaluation ---------------------------------------------------------------------------------------------------

def _bar_minutes(bars: pd.DataFrame) -> int:
    """The strategy's own candle size in minutes; 0 for day candles."""
    index = bars.index
    if not len(index) or bool((index == index.normalize()).all()):
        return 0
    from .levels import _bar_length
    return max(1, int(_bar_length(index) / pd.Timedelta(minutes=1)))


def _ohlcv(frame: pd.DataFrame, key) -> pd.DataFrame:
    how = {"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}
    cols = [c for c in how if c in frame.columns]
    out = frame[cols].groupby(key).agg({c: how[c] for c in cols})
    if "Volume" not in out:
        out["Volume"] = 0.0
    return out


def on_timeframe(bars: pd.DataFrame, tf: str, fn, ago: int = 0):
    """``fn`` worked out on ``tf`` candles built from ``bars``, laid back on ``bars``: each candle sees the newest
    ``tf`` candle that has FINISHED by its close (``ago`` more back), never the one still forming.

    Intraday sizes finish when a candle's end reaches the bigger candle's end; one the session cuts short (the
    last hour of the day) counts from the next session's first candle. A day or week counts from the first candle
    of the next one, so on intraday candles "1 day" is yesterday's day candle."""
    base = _bar_minutes(bars)
    if not tf or (tf == "1d" and base == 0):
        out = fn(bars)
        return out.shift(ago) if ago else out
    if tf in TF_MINUTES:
        size = TF_MINUTES[tf]
        if base == 0:
            raise ValueError(f"A rule on {TIMEFRAMES[tf]} candles needs intraday candles. Choose a candle size of "
                             f"{TIMEFRAMES[tf]} or smaller.")
        if size < base:
            raise ValueError(f"A rule on {TIMEFRAMES[tf]} candles needs candles of {TIMEFRAMES[tf]} or smaller")
        if size % base:
            raise ValueError(f"{TIMEFRAMES[tf]} is not a whole number of {base}-minute candles")
        if size == base:
            out = fn(bars)
            return out.shift(ago) if ago else out
        from .data import bucket_starts
        key = bucket_starts(bars.index, size)
        big = _ohlcv(bars, key)
        values = fn(big)
        if ago:
            values = values.shift(ago)
        ends = key + pd.Timedelta(minutes=size)
        done = (bars.index + pd.Timedelta(minutes=base)) >= ends
        current = values.reindex(key)
        previous = values.shift(1).reindex(key)
        mask = pd.Series(done, index=bars.index)
        if isinstance(current, pd.DataFrame):
            current.index = previous.index = bars.index
            return current.where(mask, previous, axis=0)
        return pd.Series(current.to_numpy(), index=bars.index).where(mask, pd.Series(previous.to_numpy(),
                                                                                         index=bars.index))
    from .levels import _period_key
    key = _period_key(bars.index, "D" if tf == "1d" else "W")
    big = _ohlcv(bars, key)
    values = fn(big).shift(1 + ago)
    out = values.reindex(key)
    out.index = bars.index
    return out


def _series(side: dict, bars: pd.DataFrame, cache: dict):
    if "value" in side:
        return pd.Series(side["value"], index=bars.index)
    key = json.dumps(side, sort_keys=True)
    if key in cache:
        return cache[key]
    operand = ind.OPERANDS[side["indicator"]]

    def fn(frame):
        out = ind.compute(frame, side["indicator"], side["params"])
        if operand.kind != "number":
            return out
        if side.get("times", 1) != 1:
            out = out * side["times"]
        if side.get("plus"):
            out = out + side["plus"]
        if side.get("plus_atr"):
            out = out + side["plus_atr"] * ind.atr(frame, 14)
        return out

    cache[key] = on_timeframe(bars, side.get("tf", ""), fn, side.get("ago", 0))
    return cache[key]


def _held(signal: pd.Series, when: dict | None) -> pd.Series:
    if not when:
        return signal
    window = signal.astype(float).rolling(when["bars"], min_periods=1 if when["mode"] == "within" else when["bars"])
    out = window.max() > 0 if when["mode"] == "within" else window.min() > 0
    return out.fillna(False).astype(bool)


def _price_action(rule: dict, bars: pd.DataFrame, level: pd.Series) -> pd.Series:
    op = rule["op"]
    high, low, close = bars["High"], bars["Low"], bars["Close"]
    prev_close, prev_level = close.shift(1), level.shift(1)
    known = level.notna()
    if op == "touches":
        out = (low <= level) & (high >= level)
    elif op == "bounces_up":
        out = (low <= level) & (close > level)
    elif op == "turns_down":
        out = (high >= level) & (close < level)
    elif op == "breaks_above":
        out = (close > level) & (prev_close <= prev_level)
    elif op == "breaks_below":
        out = (close < level) & (prev_close >= prev_level)
    else:
        up = op == "retests_up"
        broke = ((close > level) & (prev_close <= prev_level)) if up else ((close < level) & (prev_close >= prev_level))
        # A break on an EARLIER candle (not this one) within the window, then this candle comes back to the level
        # and closes on the broken side.
        recent = broke.shift(1).fillna(False).astype(float).rolling(rule["within"], min_periods=1).max() > 0
        back = ((low <= level) & (close > level)) if up else ((high >= level) & (close < level))
        out = recent & back
    return (out & known).fillna(False).astype(bool)


def _rule_signal(rule: dict, bars: pd.DataFrame, cache: dict) -> pd.Series:
    op = rule["op"]
    if op in PA_OPS:
        return _held(_price_action(rule, bars, _series(rule["right"], bars, cache)), rule.get("when"))
    left = _series(rule["left"], bars, cache)
    if op == "is_one_of" and "patterns" in rule["right"]:
        out = left[rule["right"]["patterns"]].fillna(False).astype(bool).any(axis=1)
        return _held(out.astype(bool), rule.get("when"))
    if op == "is_one_of":
        return _held(left.isin([float(d) for d in rule["right"]["days"]]).astype(bool), rule.get("when"))
    right = _series(rule["right"], bars, cache)
    if op == ">":
        out = left > right
    elif op == "<":
        out = left < right
    elif op == ">=":
        out = left >= right
    elif op == "<=":
        out = left <= right
    else:
        above = left > right
        before = above.shift(1)
        known = left.notna() & right.notna() & left.shift(1).notna() & right.shift(1).notna()
        out = (above & (before == False) if op == "crosses_above"      # noqa: E712 - elementwise
               else (~above) & (before == True)) & known               # noqa: E712
    return _held(out.where(left.notna() & right.notna(), False).astype(bool), rule.get("when"))


def _passes(group: dict, bars: pd.DataFrame, cache: dict) -> pd.Series:
    signals = [(_passes(rule, bars, cache) if "rules" in rule else _rule_signal(rule, bars, cache))
               for rule in group["rules"]]
    if not signals:
        return pd.Series(False, index=bars.index)
    combined = signals[0]
    for signal in signals[1:]:
        combined = (combined & signal) if group["match"] == "all" else (combined | signal)
    return combined.astype(bool)


def positions(spec: dict, bars: pd.DataFrame, cache: dict | None = None) -> pd.Series:
    """1 while the Buy side holds, else 0."""
    cache = {} if cache is None else cache
    if not spec["entry"]["rules"]:
        return pd.Series(0, index=bars.index)
    return _latch(_passes(spec["entry"], bars, cache), _passes(spec["exit"], bars, cache))


def short_positions(spec: dict, bars: pd.DataFrame, cache: dict | None = None) -> pd.Series:
    """1 while the Sell-short side holds, else 0."""
    cache = {} if cache is None else cache
    if not spec.get("short_entry", {}).get("rules"):
        return pd.Series(0, index=bars.index)
    return _latch(_passes(spec["short_entry"], bars, cache), _passes(spec["short_exit"], bars, cache))


def direction(spec: dict, bars: pd.DataFrame) -> pd.Series:
    """+1 long, -1 short, 0 flat per candle. When both sides hold at once the strategy stays flat."""
    cache: dict = {}
    return positions(spec, bars, cache) - short_positions(spec, bars, cache)


# -- text ---------------------------------------------------------------------------------------------------------

def _text(side: dict, kind: str = "number") -> str:
    if "days" in side:
        return ", ".join(ind.WEEKDAYS[d] for d in side["days"])
    if "patterns" in side:
        from .candles import PATTERNS
        return ", ".join(PATTERNS[k][0] for k in side["patterns"])
    if "value" in side:
        if kind == "time":
            return f"{int(side['value']) // 100:02d}:{int(side['value']) % 100:02d}"
        return f"{side['value']:g}"
    operand = ind.OPERANDS[side["indicator"]]
    args = ", ".join(f"{v:g}" for v in side["params"].values())
    out = f"{operand.label}({args})" if args else operand.label
    if side.get("tf"):
        out += f" on {TIMEFRAMES[side['tf']]}"
    if side.get("ago"):
        out += f" {side['ago']} candle{'s' if side['ago'] > 1 else ''} ago"
    if side.get("times", 1) != 1:
        out = f"{out} × {side['times']:g}"
    if side.get("plus"):
        out += f" {'+' if side['plus'] > 0 else '−'} {abs(side['plus']):g}"
    if side.get("plus_atr"):
        out += f" {'+' if side['plus_atr'] > 0 else '−'} {abs(side['plus_atr']):g} × ATR"
    return out


def _rule_text(r: dict) -> str:
    kind = ind.OPERANDS[r["left"]["indicator"]].kind
    if r["op"] in PA_OPS:
        text = f"Price {PA_OPS[r['op']]} {_text(r['right'])}"
        if r.get("within"):
            text += f" (break within {r['within']} candles)"
    else:
        word = TIME_OPS[r["op"]] if kind == "time" else OPS[r["op"]]
        text = f"{_text(r['left'])} {word} {_text(r['right'], kind)}"
    when = r.get("when")
    if when:
        text += f" [{'on any of' if when['mode'] == 'within' else 'on each of'} the last {when['bars']} candles]"
    return text


def describe_group(group: dict) -> str:
    joiner = " AND " if group["match"] == "all" else " OR "
    return joiner.join(f"({describe_group(r)})" if "rules" in r else _rule_text(r) for r in group["rules"])


def _sides(group: dict):
    for rule in group["rules"]:
        if "rules" in rule:
            yield from _sides(rule)
        else:
            yield rule, rule["left"]
            yield rule, rule["right"]


def _groups(spec: dict):
    for key in ("entry", "exit", "short_entry", "short_exit"):
        if spec.get(key):
            yield spec[key]


def warmup(spec: dict) -> tuple[int, int, int, bool]:
    """(candles of the strategy's own size, minutes of candles, calendar days, needs intraday candles) a live algo
    must load so every rule has settled: three times the longest whole-number setting, on each rule's timeframe."""
    own = minutes = days = 0
    intraday = False
    for group in _groups(spec):
        for rule, side in _sides(group):
            key = side.get("indicator")
            if not key:
                continue
            operand = ind.OPERANDS[key]
            intraday = intraday or operand.intraday or side.get("tf") in TF_MINUTES
            sizes = {k: v for k, v in side["params"].items() if k not in ("step", "minutes", "tolerance", "touches")}
            if "lookback" in sizes:
                sizes["lookback"] = -(-sizes["lookback"] // 3) + sizes.get("width", 0)
            longest = max([int(v) for v in sizes.values() if float(v).is_integer()] + [1])
            if key == "atr" or side.get("plus_atr") or key.startswith("zone_"):
                longest = max(longest, 14)
            need = (3 * longest + side.get("ago", 0) + (rule.get("when") or {}).get("bars", 0)
                    + rule.get("within", 0) + 2)
            days = max(days, operand.history_days)
            tf = side.get("tf", "")
            if tf == "1d":
                days = max(days, int(need * 1.5) + 5)
            elif tf == "1w":
                days = max(days, int(need * 7.5) + 10)
            elif tf in TF_MINUTES:
                minutes = max(minutes, need * TF_MINUTES[tf])
            else:
                own = max(own, need)
    return own, minutes, days, intraday


def describe(spec: dict) -> str:
    parts = []
    if spec["entry"]["rules"]:
        parts.append(f"Buy when {describe_group(spec['entry'])}.")
        if spec["exit"]["rules"]:
            parts.append(f"Sell when {describe_group(spec['exit'])}.")
    if spec.get("short_entry", {}).get("rules"):
        parts.append(f"Sell short when {describe_group(spec['short_entry'])}.")
        if spec["short_exit"]["rules"]:
            parts.append(f"Buy back when {describe_group(spec['short_exit'])}.")
    if spec.get("plan"):
        from . import ruleplan
        parts.append(ruleplan.describe(spec["plan"]))
    return " ".join(parts)


def as_strategy(strategy_id: str, spec: dict) -> Strategy:
    own, minutes, days, intraday = warmup(spec)
    shorts = bool(spec.get("short_entry", {}).get("rules"))
    engine = None
    if spec.get("plan"):
        from . import ruleplan
        engine = ruleplan.engine(spec)
    return Strategy(PREFIX + strategy_id, spec["name"], describe(spec), (), lambda bars: positions(spec, bars),
                    intraday_only=intraday, source="custom", history_days=days,
                    entries=lambda bars: _passes(spec["entry"], bars, {}),
                    shorts=(lambda bars: short_positions(spec, bars)) if shorts else None,
                    short_entries=(lambda bars: _passes(spec["short_entry"], bars, {})) if shorts else None,
                    warmup_bars=own, warmup_minutes=minutes, engine=engine, spec=spec)


class CustomStrategies:
    def __init__(self, path: Path | None = None):
        self.path = path or home() / "custom_strategies.json"
        self._lock = threading.RLock()
        self._specs: dict[str, dict] = {}
        with contextlib.suppress(OSError, json.JSONDecodeError, ValueError):
            stored = json.loads(self.path.read_text(encoding="utf-8"))
            for strategy_id, spec in stored.items():
                with contextlib.suppress(ValueError):       # an indicator this version dropped
                    self._specs[strategy_id] = validate(spec)

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._specs, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def save(self, raw: dict, strategy_id: str | None = None) -> dict:
        spec = validate(raw)
        with self._lock:
            if strategy_id is not None and strategy_id not in self._specs:
                raise ValueError("no such custom strategy")
            if any(other["name"].lower() == spec["name"].lower() and key != strategy_id
                   for key, other in self._specs.items()):
                raise ValueError("A custom strategy with that name already exists")
            if strategy_id is None:
                if len(self._specs) >= MAX_STRATEGIES:
                    raise ValueError(f"At most {MAX_STRATEGIES} custom strategies")
                strategy_id = uuid.uuid4().hex[:10]
            self._specs[strategy_id] = spec
            self._save()
            return self.view(strategy_id)

    def delete(self, strategy_id: str) -> None:
        with self._lock:
            if strategy_id not in self._specs:
                raise ValueError("no such custom strategy")
            del self._specs[strategy_id]
            self._save()

    def view(self, strategy_id: str) -> dict:
        spec = self._specs[strategy_id]
        out = {"id": strategy_id, "key": PREFIX + strategy_id, **json.loads(json.dumps(spec)),
               "entry_text": describe_group(spec["entry"]), "exit_text": describe_group(spec["exit"])}
        if spec.get("short_entry"):
            out["short_entry_text"] = describe_group(spec["short_entry"])
            out["short_exit_text"] = describe_group(spec["short_exit"])
        if spec.get("plan"):
            from . import ruleplan
            out["plan_text"] = ruleplan.describe(spec["plan"])
        return out

    def list(self) -> list[dict]:
        with self._lock:
            return [self.view(key) for key in self._specs]

    def strategy(self, key: str) -> Strategy:
        """The built-in or custom strategy for ``key``; raises ValueError."""
        if key in STRATEGIES:
            return STRATEGIES[key]
        with self._lock:
            if key.startswith(PREFIX) and key[len(PREFIX):] in self._specs:
                return as_strategy(key[len(PREFIX):], self._specs[key[len(PREFIX):]])
        raise ValueError(f"unknown strategy: {key}")

    def all(self) -> list[Strategy]:
        with self._lock:
            return list(STRATEGIES.values()) + [as_strategy(k, s) for k, s in self._specs.items()]


def inline(raw: dict) -> Strategy:
    """A strategy from rules typed on the Backtest screen, not saved. Raises ValueError naming the problem."""
    if not isinstance(raw, dict):
        raise ValueError("the rules must be an object")
    spec = validate({**raw, "name": raw.get("name") or "My rules"})
    return as_strategy("rules", spec)
