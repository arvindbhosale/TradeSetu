"""Variations of one strategy, for the strategy optimizer (desk/stratopt.py).

A variation never changes what the strategy is. It changes the numbers the rules already have (an EMA's length, an RSI
level), the candle size, the stoploss and the target (in % or as a risk:reward), stops buying earlier in the day, and
adds filters from a fixed list to the entry. Everything except the candle size, the stoploss and the target is written
into the rules themselves (``desk/custom.py``), so a variation saved as a strategy trades exactly as it was tested, in
the backtest and in an algo.

Most built-in strategies are not made of rules. The ones below are rewritten as rules that give the same position on
every candle (tests/test_desk_stratopt.py checks it); the others can have their settings changed but take no filters.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field

from . import custom, data, indicators as ind
from .strategies import STRATEGIES

OWN = "own"                          # a stoploss, target or time left as the strategy has it
MAX_VALUES = 40                      # of one setting
MAX_RANGE_SETTINGS = 12


def _s(key: str, params: dict | None = None, **more) -> dict:
    return {"indicator": key, **({"params": params} if params else {}), **more}


def _r(left: dict, op: str, right) -> dict:
    return {"left": left, "op": op, "right": right if isinstance(right, dict) else {"value": right}}


CLOSE, VWAP = _s("close"), _s("vwap")


def _cross(kind: str):
    def rules(p):
        f, s = _s(kind, {"period": p["fast"]}), _s(kind, {"period": p["slow"]})
        return [_r(f, ">", s)], [_r(f, "<=", s)], [_r(f, "<", s)], [_r(f, ">=", s)]
    return rules


def _vwap_trend(p):
    f, s = _s("ema", {"period": p["fast"]}), _s("ema", {"period": p["slow"]})
    return ([_r(CLOSE, ">", VWAP), _r(f, ">", s)], [_r(CLOSE, "<=", VWAP), _r(f, "<=", s)],
            [_r(CLOSE, "<", VWAP), _r(f, "<", s)], [_r(CLOSE, ">=", VWAP), _r(f, ">=", s)])


def _adx_trend(p):
    n = {"period": p["period"]}
    adx, plus, minus = _s("adx", n), _s("plus_di", n), _s("minus_di", n)
    return ([_r(adx, ">", p["threshold"]), _r(plus, ">", minus)], [_r(plus, "<", minus)],
            [_r(adx, ">", p["threshold"]), _r(minus, ">", plus)], [_r(minus, "<", plus)])


def _donchian(p):
    return ([_r(CLOSE, ">", _s("donchian_high", {"period": p["entry"]}))], [_r(CLOSE, "<", _s("donchian_low", {"period": p["exit"]}))],
            [_r(CLOSE, "<", _s("donchian_low", {"period": p["entry"]}))], [_r(CLOSE, ">", _s("donchian_high", {"period": p["exit"]}))])


def _rsi_reversion(p):
    rsi = _s("rsi", {"period": p["period"]})
    return [_r(rsi, "<", p["buy_below"])], [_r(rsi, ">", p["sell_above"])], None, None


def _bollinger_reversion(p):
    return ([_r(CLOSE, "<", _s("bb_lower", {"period": p["period"], "width": p["width"]}))],
            [_r(CLOSE, ">", _s("bb_mid", {"period": p["period"]}))], None, None)


def _bollinger_rsi(p):
    rsi = _s("rsi", {"period": 14})
    return ([_r(CLOSE, "<", _s("bb_lower", {"period": p["period"], "width": p["width"]})), _r(rsi, "<", p["buy_rsi"])],
            [_r(rsi, ">", p["sell_rsi"])], None, None)


def _rsi2_vwap(p):
    rsi = _s("rsi", {"period": 2})
    return ([_r(CLOSE, ">", VWAP), _r(rsi, "<", p["buy_below"])], [_r(rsi, ">", p["sell_above"]), _r(CLOSE, "<", VWAP)],
            None, None)


AS_RULES = {"sma_cross": _cross("sma"), "ema_cross": _cross("ema"), "vwap_trend": _vwap_trend, "adx_trend": _adx_trend,
            "donchian": _donchian, "rsi_reversion": _rsi_reversion, "bollinger_reversion": _bollinger_reversion,
            "bollinger_rsi": _bollinger_rsi, "rsi2_vwap_scalp": _rsi2_vwap}

# The strategy the optimizer was asked for first; offered in its list, and nowhere else, until it is saved.
_E9 = _s("ema", {"period": 9})
EXAMPLES = {"example:ema_vwap": {
    "name": "9 EMA crosses VWAP",
    "entry": {"match": "all", "rules": [_r(_E9, "crosses_above", VWAP)]},
    "exit": {"match": "any", "rules": [_r(_E9, "crosses_below", VWAP)]},
    "short_entry": {"match": "all", "rules": [_r(_E9, "crosses_below", VWAP)]},
    "short_exit": {"match": "any", "rules": [_r(_E9, "crosses_above", VWAP)]}}}


def as_rules(key: str, params: dict | None = None) -> dict | None:
    """A built-in strategy as rules, or None when it is not made of ones the rule builder has."""
    if key not in AS_RULES:
        return None
    strategy = STRATEGIES[key]
    entry, leave, short, cover = AS_RULES[key](strategy.resolve(params))
    raw = {"name": "My rules", "entry": {"match": "all", "rules": entry}, "exit": {"match": "any", "rules": leave}}
    if short:
        raw.update(short_entry={"match": "all", "rules": short}, short_exit={"match": "any", "rules": cover})
    return {**custom.validate(raw), "name": strategy.name}


def can_sell_short(library, key: str) -> bool:
    """Whether an index future can also be sold short on it: by its own Sell-short rules, or for a built-in strategy
    that is not made of rules, whenever it is not long."""
    if key in EXAMPLES:
        return True
    if key in AS_RULES:
        return AS_RULES[key](STRATEGIES[key].resolve(None))[2] is not None
    strategy = library.strategy(key)
    return strategy.shorts is not None if strategy.spec else True


# -- filters ------------------------------------------------------------------------------------------------------

def _candle(up: bool) -> dict:
    return {**_r(CLOSE, ">" if up else "<", _s("open")), "when": {"mode": "in_a_row", "bars": 2}}


# key: (name, plain meaning, Buy rule, Sell-short rule, needs volume, needs intraday candles)
FILTERS = {
    "ema200": ("Above 200 EMA", "The price is above its 200-candle average",
               _r(CLOSE, ">", _s("ema", {"period": 200})), _r(CLOSE, "<", _s("ema", {"period": 200})), False, False),
    "adx25": ("ADX above 25", "The price is trending, not moving sideways",
              _r(_s("adx", {"period": 14}), ">", 25), _r(_s("adx", {"period": 14}), ">", 25), False, False),
    "volume": ("Volume above average", "More shares changed hands than in the 20 candles before",
               _r(_s("volume"), ">", _s("volume_sma", {"period": 20})), _r(_s("volume"), ">", _s("volume_sma", {"period": 20})),
               True, False),
    "rsi55": ("RSI above 55", "The price has been rising more than falling",
              _r(_s("rsi", {"period": 14}), ">", 55), _r(_s("rsi", {"period": 14}), "<", 45), False, False),
    "vwap_rising": ("VWAP rising", "VWAP is higher than 3 candles ago",
                    _r(VWAP, ">", _s("vwap", ago=3)), _r(VWAP, "<", _s("vwap", ago=3)), True, True),
    "trend_1h": ("1-hour trend is up", "The last finished 1-hour candle closed above its 20 EMA",
                 _r(_s("close", tf="1h"), ">", _s("ema", {"period": 20}, tf="1h")),
                 _r(_s("close", tf="1h"), "<", _s("ema", {"period": 20}, tf="1h")), False, True),
    "two_candles": ("2 candles in a row", "This candle and the one before it both closed higher than they opened",
                    _candle(True), _candle(False), False, False),
    "near_vwap": ("Not too far from VWAP", "The price is less than 0.5% above VWAP",
                  _r(CLOSE, "<", _s("vwap", times=1.005)), _r(CLOSE, ">", _s("vwap", times=0.995)), True, True),
}
SHORT_NAMES = {"ema200": "Above 200 EMA (below it to sell short)", "rsi55": "RSI above 55 (below 45 to sell short)",
               "vwap_rising": "VWAP rising (falling to sell short)", "trend_1h": "1-hour trend is up (down to sell short)",
               "near_vwap": "Not too far from VWAP"}


def count_rules(spec: dict) -> int:
    return sum(1 for group in custom._groups(spec) for _ in _leaves(group))


def _leaves(group: dict):
    for rule in group["rules"]:
        if "rules" in rule:
            yield from _leaves(rule)
        else:
            yield rule


def takes_filters(group: dict) -> bool:
    """A rule can be added to "all of these", or around a plain "any of these": groups nest one deep."""
    return group["match"] == "all" or not any("rules" in r for r in group["rules"])


def _add(group: dict, rules: list[dict]) -> dict:
    if not rules:
        return group
    if group["match"] == "all":
        return {"match": "all", "rules": [*group["rules"], *rules]}
    return {"match": "all", "rules": [{"match": "any", "rules": group["rules"]}, *rules]}


# -- the numbers in the rules -------------------------------------------------------------------------------------

_FAMILY = {"bb_upper": "bb", "bb_mid": "bb", "bb_lower": "bb", "plus_di": "adx", "minus_di": "adx",
           "stoch_k": "stoch", "stoch_d": "stoch"}
_WORD = {"bb": "Bollinger", "adx": "ADX", "stoch": "Stochastic", "donchian_high": "Highest high", "donchian_low": "Lowest low"}


def _sites(spec: dict):
    """(key, side dict, where the number is, label, value, minimum, maximum, whole) for each number in the rules."""
    for group in custom._groups(spec):
        for rule in _leaves(group):
            for side in (rule["left"], rule["right"]):
                key = side.get("indicator")
                if not key:
                    continue
                operand, family = ind.OPERANDS[key], _FAMILY.get(key, key)
                name = _WORD.get(family, operand.label.split(" (")[0])
                for pname, plabel, _, lo, hi, whole in operand.params:
                    word = "length" if plabel in ("Period", "Bars") else plabel.lower()
                    label = f"{name} {word}" + (f" on {custom.TIMEFRAMES[side['tf']]}" if side.get("tf") else "")
                    value = side["params"][pname]
                    yield f"{family}.{pname}.{side.get('tf', '')}@{value:g}", side["params"], pname, label, value, lo, hi, whole
            left = ind.OPERANDS[rule["left"]["indicator"]]
            if "value" in rule["right"] and left.kind == "number":
                value = rule["right"]["value"]
                family = _FAMILY.get(left.key, left.key)
                bound = (0, 100) if left.key in ("rsi", "adx", "plus_di", "minus_di", "stoch_k", "stoch_d") else (-1e9, 1e9)
                yield (f"{family}.level.{rule['left'].get('tf', '')}@{value:g}", rule["right"], "value",
                       f"{left.label.split(' (')[0]} level", value, *bound, False)


def _nice(step: float, whole: bool) -> float:
    if whole and step <= 1:
        return 1
    base = 10 ** math.floor(math.log10(step))
    found = next(m * base for m in (1, 2, 2.5, 5, 10) if m * base >= step * 0.999)
    return max(1, round(found)) if whole else round(found, 6)


def suggest(value: float, lo: float, hi: float, whole: bool, level: bool = False) -> list[float]:
    """A first range for a number: about ten values around it."""
    if level and (lo, hi) == (0, 100):
        return [max(lo, value - 10), min(hi, value + 10), 5]
    if value == 0:
        return [0, 0, 1]
    size = abs(value)
    low, high = (value - size / 2, value + size * (1.75 if size < 30 else 1)) if not level else (value - size / 2, value + size / 2)
    step = _nice((high - low) / 10, whole)
    low = max(lo, math.floor(low / step + 0.5) * step if step > 2 or not whole else math.ceil(low))
    high = min(hi, low + math.floor((high - low) / step + 1e-9) * step)
    clean = (lambda v: int(round(v))) if whole else (lambda v: round(v, 4))
    return [clean(low), clean(high), clean(step)]


@dataclass(frozen=True)
class Setting:
    key: str
    label: str
    now: float
    lo: float
    hi: float
    whole: bool
    level: bool = False

    def view(self) -> dict:
        return {"key": self.key, "label": self.label, "now": self.now, "min": self.lo, "max": self.hi, "whole": self.whole,
                "range": suggest(self.now, self.lo, self.hi, self.whole, self.level)}


@dataclass
class Base:
    """The strategy as it is now, and everything a variation of it is measured against."""
    name: str
    key: str
    interval: str
    spec: dict | None = None             # as rules; None: a built-in that only takes its own settings
    params: dict = field(default_factory=dict)
    stop: float = 0.0                    # stoploss, % (a strategy with a plan has it there)
    target: float = 0.0                  # target, %
    rr: float = 0.0                      # or target as a risk:reward: this many times the stoploss
    shorts: bool = False                 # the Sell-short rules trade too (index futures)
    _settings: list | None = field(default=None, repr=False, compare=False)

    @property
    def plan(self) -> dict | None:
        return (self.spec or {}).get("plan")

    def settings(self) -> list[Setting]:
        out: dict[str, Setting] = {}
        if self.spec:
            for key, _, pname, label, value, lo, hi, whole in _sites(self.spec):
                out.setdefault(key, Setting(key, label, value, lo, hi, whole, pname == "value"))
        else:
            for p in STRATEGIES[self.key].params:
                if not p.choices:
                    out[p.name] = Setting(p.name, p.label, self.params[p.name], p.minimum, p.maximum, p.integer)
        found = list(out.values())
        labels = [s.label for s in found]
        return [s if labels.count(s.label) == 1 else Setting(s.key, f"{s.label} (now {s.now:g})", s.now, s.lo, s.hi, s.whole, s.level)
                for s in found]

    def settings_cache(self) -> list[Setting]:
        if self._settings is None:
            self._settings = self.settings()
        return self._settings

    def groups(self) -> list[str]:
        return ["entry", "short_entry"] if self.shorts else ["entry"]

    def room(self) -> int:
        """How many rules can still be added to each side."""
        if not self.spec or not all(takes_filters(self.spec[g]) for g in self.groups()):
            return 0
        return (custom.MAX_RULES - count_rules(self.spec)) // len(self.groups())

    def filters(self) -> list[dict]:
        out = []
        have = json.dumps(self.spec, sort_keys=True) if self.spec else ""
        for key, (name, about, rule, _, volume, intraday) in FILTERS.items():
            why = ""
            if not self.spec:
                why = "This strategy is not made of rules, so filters cannot be added to it."
            elif not self.room():
                why = "This strategy's rules have no room for another one."
            elif intraday and self.interval == "1d":
                why = "Needs intraday candles."
            elif json.dumps(custom._rule(rule, ""), sort_keys=True) in have:
                why = "The strategy already has this rule."
            out.append({"key": key, "name": SHORT_NAMES.get(key, name) if self.shorts else name, "about": about,
                        "volume": volume, "why_not": why})
        return out

    def needs_volume(self) -> bool:
        if self.spec:
            keys = {side.get("indicator") for g in custom._groups(self.spec) for _, side in custom._sides(g)}
            for part in (self.plan or {}).values():
                if isinstance(part, dict):
                    keys |= {(part.get(k) or {}).get("indicator") for k in ("level", "short_level")}
            return bool(keys & {"vwap", "volume", "volume_sma"})
        return self.key in ("volume_breakout", "vwap_bounce", "vwap_trend", "rsi2_vwap_scalp", "oneil")

    def words(self) -> str:
        return custom.describe(self.spec) if self.spec else STRATEGIES[self.key].description


def base(library, key: str, params: dict | None, interval: str, *, futures: bool, shorts: bool,
         stop: float = 0.0, target: float = 0.0, rr: float = 0.0) -> Base:
    """The chosen strategy, checked; raises ValueError saying why it cannot be optimised."""
    if interval not in data.INTERVALS:
        raise ValueError(f"Candle size must be one of {', '.join(data.INTERVALS)}")
    strategy = None
    if key in EXAMPLES:
        spec, name = custom.validate(EXAMPLES[key]), EXAMPLES[key]["name"]
    else:
        strategy = library.strategy(key)
        name = strategy.name
        spec = json.loads(json.dumps(strategy.spec)) if strategy.spec else as_rules(key, params)
    if spec is None:
        if strategy.engine is not None or strategy.levels is not None:
            raise ValueError(f"{name} buys and sells at its own price levels, with its own stoploss and target, so the "
                             f"optimizer cannot change it. Choose another strategy.")
        if strategy.overnight or key == "buy_hold":
            raise ValueError(f"{name} has no entry rules to change. Choose another strategy.")
        if shorts and not futures:
            raise ValueError("Shares are only bought here. Choose Buy only.")
        resolved = strategy.resolve(params)
        if strategy.intraday_only and interval == "1d":
            raise ValueError(f"{name} needs intraday candles")
        return Base(name, key, interval, None, resolved, stop, target, rr, shorts)
    if not spec["entry"]["rules"]:
        raise ValueError(f"{name} has only Sell-short rules. The optimizer needs Buy rules.")
    if futures and spec.get("plan"):
        raise ValueError(f"{name} enters or exits at price levels from its plan. Index futures cannot run that yet: test "
                         f"it on a stock, or remove the plan on the Strategies tab.")
    if shorts and not spec.get("short_entry"):
        raise ValueError(f"{name} has no Sell-short rules. Choose Buy only, or add them on the Strategies tab.")
    if not shorts:
        spec.pop("short_entry", None)
        spec.pop("short_exit", None)
    if interval == "1d" and custom.warmup(spec)[3]:
        raise ValueError(f"{name} needs intraday candles")
    if spec.get("plan"):
        stop = target = rr = 0.0
    return Base(name, key, interval, spec, {}, stop, target, rr, shorts)


# -- building one -------------------------------------------------------------------------------------------------

def hhmm(text: str) -> int:
    try:
        hours, minutes = text.split(":")
        value = int(hours) * 100 + int(minutes)
    except (ValueError, AttributeError):
        raise ValueError(f"{text!r} is not a time as HH:MM") from None
    if not custom._is_clock(value):
        raise ValueError(f"{text!r} is not a time as HH:MM")
    return value


def last_signal(until: str, minutes: int) -> int:
    """A buy fills at the open after its signal candle. So that none fills at ``until`` or later, the signal candle
    must start before this time (HHMM)."""
    value = hhmm(until)
    total = value // 100 * 60 + value % 100 - minutes
    return total // 60 * 100 + total % 60


def build(base: Base, v: dict) -> dict | None:
    """What ``v`` trades: ``{"key", "spec", "params", "interval", "stop", "target", "rr"}``, or None when its numbers do
    not go together (a fast average longer than the slow one, a risk:reward without a stoploss).

    ``v``: ``{"set": {key: value}, "interval", "stop": OWN | %, "target": OWN | ["none"] | ["pct", x] | ["rr", x],
    "until": OWN | "HH:MM", "filters": [keys]}``."""
    interval = v["interval"]
    spec, params = None, {}
    if base.spec:
        if not _ordered(base.settings_cache(), v["set"]):
            return None
        spec = json.loads(json.dumps(base.spec))
        for key, holder, name, _, _, _, _, whole in list(_sites(spec)):
            if key in v["set"]:
                holder[name] = int(v["set"][key]) if whole else float(v["set"][key])
        minutes = data.INTERVALS[interval]["minutes"]
        for group, column in zip(base.groups(), (2, 3), strict=False):
            extra = [FILTERS[f][column] for f in v["filters"]]
            if v["until"] != OWN:
                extra.append(_r(_s("time"), "<", last_signal(v["until"], minutes)))
            spec[group] = _add(spec[group], extra)
    else:
        params = {**base.params, **v["set"]}
        try:
            STRATEGIES[base.key].resolve(params)
        except ValueError:
            return None
    stop, target, rr = base.stop if v["stop"] == OWN else v["stop"], 0.0, 0.0
    if spec and spec.get("plan"):
        plan = spec["plan"]
        if v["stop"] != OWN:
            plan["stop"] = {"kind": "pct", "value": v["stop"]}
        if v["target"] != OWN:
            kind, value = (*v["target"], None)[:2]
            plan["target"] = {"kind": "none"} if kind == "none" else {"kind": "r" if kind == "rr" else "pct", "value": value}
        if plan["target"]["kind"] == "r" and plan["stop"]["kind"] == "none":
            return None
        stop = 0.0
    else:
        if v["target"] == OWN:
            target, rr = base.target, base.rr
        elif v["target"][0] != "none":
            target, rr = (0.0, v["target"][1]) if v["target"][0] == "rr" else (v["target"][1], 0.0)
        if rr and not stop:
            return None
    if spec:
        try:
            spec = custom.validate({**spec, "name": "My rules"})
        except ValueError:
            return None
    return {"key": base.key, "spec": spec, "params": params, "interval": interval, "stop": float(stop),
            "target": round(rr * stop, 4) if rr else float(target), "rr": float(rr)}


def _ordered(settings: list[Setting], chosen: dict) -> bool:
    """Two numbers of the same kind keep their order: a 9 EMA stays shorter than the 21 EMA it is compared with."""
    kinds: dict[str, list[Setting]] = {}
    for s in settings:
        kinds.setdefault(s.key.split("@")[0], []).append(s)
    for group in kinds.values():
        row = sorted(group, key=lambda s: s.now)
        values = [chosen.get(s.key, s.now) for s in row]
        if any(b <= a for a, b in zip(values, values[1:], strict=False)):
            return False
    return True


def original(base: Base) -> dict:
    return {"set": {}, "interval": base.interval, "stop": OWN, "target": OWN, "until": OWN, "filters": []}


def rr_text(value: float) -> str:
    return f"1:{value:g}"


def text(base: Base, v: dict) -> list[str]:
    """The variation in short plain pieces: what differs from the strategy as it is, plus its exits."""
    out = []
    for s in base.settings_cache():
        if s.key in v["set"]:
            name, two = s.label.split(" (now")[0], " (now" in s.label      # two EMA lengths: say which one this was
            out.append(f"{name} {v['set'][s.key]:g}" + (f" (was {s.now:g})" if two else ""))
    out.append(f"{data.INTERVALS[v['interval']]['label'].replace('minutes', 'minute').replace('1 day', 'Day')} candles")
    plan = base.plan
    if v["stop"] != OWN:
        out.append(f"Stoploss {v['stop']:g}%")
    elif plan:
        out.append("The strategy's own stoploss" if plan["stop"]["kind"] != "none" else "No stoploss")
    else:
        out.append(f"Stoploss {base.stop:g}%" if base.stop else "No stoploss")
    if v["target"] != OWN:
        kind = v["target"][0]
        out.append("No target" if kind == "none" else f"Risk:reward {rr_text(v['target'][1])}" if kind == "rr"
                   else f"Target {v['target'][1]:g}%")
    elif plan:
        out.append("The strategy's own target" if plan["target"]["kind"] != "none" else "No target")
    else:
        out.append(f"Risk:reward {rr_text(base.rr)}" if base.rr else f"Target {base.target:g}%" if base.target else "No target")
    if v["until"] != OWN:
        out.append(f"No new trade from {v['until']}")
    return out + [f"+ {FILTERS[f][0]}" for f in v["filters"]]
