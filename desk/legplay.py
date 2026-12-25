"""How the legs of an option strategy work together, and how it enters again.

Shared by the option strategy backtest (``optstrat.run_structure``) and the F&O algos (``fnoalgo``), so an algo made
from a backtest does the same things.

- ``Play``: the strategy's own choices. The at-the-money strike from the index or its future; whether a leg that hits
  its stoploss or target closes only itself or every leg; the other legs' stoploss to their entry price then; no
  re-entry after a time; entering only once the combined premium has moved; entering the whole position again after
  its stoploss or its target.
- A leg's ``enter``: the leg waits for a breakout of its opening range, or for its price to move.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

ATM_FROM = ("index", "futures")
ON_LEG_CLOSE = ("leg", "all")
OTHERS_COST = ("", "all", "stoploss")
AGAIN_MODES = {"fresh": "at new strikes", "same": "at the same strikes", "opposite": "as the opposite position"}
MAX_AGAIN = 5
MAX_WAIT = 240

_HHMM = re.compile(r"([01]?\d|2[0-3]):[0-5]\d")


def clock(value, label: str) -> str:
    """"9:45" as "09:45"; empty stays empty."""
    text = str(value or "").strip()
    if not text:
        return ""
    if not _HHMM.fullmatch(text):
        raise ValueError(f"{label} must be a time like 14:30.")
    return text.zfill(5)


def _amount(value, label: str, top: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 < value <= top:
        raise ValueError(f"{label} must be above 0 and at most {top:g}.")
    return float(value)


def whole(value, label: str, low: int, high: int) -> int:
    if value in (None, ""):
        value = low
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value) or not low <= value <= high:
        raise ValueError(f"{label} must be a whole number from {low} to {high}.")
    return int(value)


# -- a leg that waits before it enters --------------------------------------------------------------------------------


def _move(raw: dict, label: str) -> dict:
    way, unit = str(raw.get("way") or "up"), str(raw.get("unit") or "pct")
    if way not in ("up", "down") or unit not in ("pct", "rs"):
        raise ValueError(f"{label}: choose rises or falls, and % or ₹.")
    by = _amount(raw.get("by"), f"{label}: the price move", 1000 if unit == "pct" else 100_000)
    if way == "down" and unit == "pct" and by >= 100:
        raise ValueError(f"{label}: a price cannot fall by 100% or more.")
    return {"way": way, "by": by, "unit": unit}


def leg_enter(raw, label: str) -> dict | None:
    """A leg's ``enter`` setting, checked: ``{"kind": "range", "until", "side": high|low, "of": premium|index}`` or
    ``{"kind": "move", "way": up|down, "by", "unit": pct|rs}``. None when it enters with the strategy."""
    if not raw:
        return None
    if not isinstance(raw, dict) or raw.get("kind") not in ("range", "move"):
        raise ValueError(f"{label}: enter on a range breakout or after a price move.")
    if raw["kind"] == "move":
        return {"kind": "move", **_move(raw, label)}
    until = clock(raw.get("until"), f"{label}: the end of the range")
    side, of = str(raw.get("side") or "high"), str(raw.get("of") or "premium")
    if not until:
        raise ValueError(f"{label}: a range breakout needs the time its range ends.")
    if side not in ("high", "low") or of not in ("premium", "index"):
        raise ValueError(f"{label}: choose the high or low of the option price or the index.")
    return {"kind": "range", "until": until, "side": side, "of": of}


def _by(e: dict) -> str:
    return f"{e['by']:g}%" if e["unit"] == "pct" else f"₹{e['by']:g}"


def enter_words(e: dict) -> str:
    if e["kind"] == "move":
        return f"enters after its premium {'rises' if e['way'] == 'up' else 'falls'} {_by(e)}"
    what = "index" if e["of"] == "index" else "option price"
    return f"enters {'above the high' if e['side'] == 'high' else 'below the low'} of the {what} until {e['until']}"


def moved_level(e: dict, start: float) -> float:
    """The price a ``way``/``by``/``unit`` move from ``start`` reaches."""
    step = start * e["by"] / 100 if e["unit"] == "pct" else e["by"]
    return start + step if e["way"] == "up" else start - step


def watch(e: dict, seen: dict, now: str, first: float, low: float, high: float) -> tuple[float, int] | None:
    """Follow a waiting leg through one candle (or one live price, where all three are equal). ``seen`` keeps what it
    has seen. Returns ``(level, way)`` when the price goes through its level in this candle, else None."""
    if e["kind"] == "move":
        level = moved_level(e, seen.setdefault("start", first))
        way = 1 if e["way"] == "up" else -1
        return (level, way) if (high >= level if way > 0 else low <= level) else None
    if now < e["until"]:
        seen["high"], seen["low"] = max(seen.get("high", high), high), min(seen.get("low", low), low)
        return None
    level = seen.get(e["side"])
    if level is None:
        return None                          # nothing was seen of its range: no breakout to trade
    way = 1 if e["side"] == "high" else -1
    return (level, way) if (high > level if way > 0 else low < level) else None


def check_enters(specs: list[dict], mode: str, entry_time: str, exit_time: str) -> list[str]:
    """Waiting legs: intraday only, a range that ends inside the leg's own time. Returns warnings where a sold leg can
    be open while the bought legs that cover it are still waiting."""
    if not any(x.get("enter") for x in specs):
        return []
    if mode != "intraday":
        raise ValueError("A leg that enters on a range breakout or a price move is for intraday strategies.")
    for n, x in enumerate(specs, 1):
        e = x.get("enter")
        if e and e["kind"] == "range":
            start, end = x.get("at") or entry_time, x.get("until") or exit_time
            if not start < e["until"] < end:
                raise ValueError(f"Leg {n}: its range must end after its entry time {start} and before its exit "
                                 f"time {end}.")
    out = []
    for n, x in enumerate(specs, 1):
        if x["action"] > 0 or x["type"] == "FUT":
            continue
        cover = [y for y in specs if y["action"] > 0 and y["type"] == x["type"]]
        if cover and all(y.get("enter") for y in cover):
            kind = "call" if x["type"] == "CE" else "put"
            out.append(f"Leg {n} sells a {kind}, but the bought {kind} waits for its own entry and may never open: "
                       f"until then the sold {kind} is uncovered (naked) and needs much more margin.")
    return out


# -- the whole strategy -----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Play:
    atm_from: str = "index"
    on_leg_close: str = "leg"
    others_cost: str = ""
    no_reentry_after: str = ""
    move: dict | None = None
    after_stop: dict | None = None          # {"times", "mode", "wait"}
    after_target: dict | None = None

    @property
    def active(self) -> bool:
        return self != NO_PLAY

    def as_dict(self) -> dict:
        """Only what is switched on, so an algo saved without these settings compares equal."""
        out = {}
        for key in ("atm_from", "on_leg_close", "others_cost", "no_reentry_after", "move", "after_stop", "after_target"):
            if getattr(self, key) != getattr(NO_PLAY, key):
                out[key] = getattr(self, key)
        return out

    def again(self, what: str) -> dict | None:
        """The re-entry rule after ``what`` (stop or target) closed the whole position."""
        return {"stop": self.after_stop, "target": self.after_target}.get(what)

    def may_reenter(self, now: str) -> bool:
        return not self.no_reentry_after or now < self.no_reentry_after

    def text(self) -> str:
        parts = []
        if self.atm_from == "futures":
            parts.append("ATM strike from the future")
        if self.on_leg_close == "all":
            parts.append("a leg's stoploss or target closes every leg")
        if self.others_cost:
            parts.append(("the other legs' stoploss moves" if self.others_cost == "all" else
                          "the stoploss of other legs that have one moves") + " to their entry price when a leg closes")
        if self.move:
            parts.append(f"enters after the combined premium {'rises' if self.move['way'] == 'up' else 'falls'} "
                         f"{_by(self.move)}")
        for rule, word in ((self.after_stop, "stoploss"), (self.after_target, "target")):
            if rule:
                parts.append(f"after the whole position's {word}, enters again up to {rule['times']}× "
                             f"{AGAIN_MODES[rule['mode']]}" + (f" after {rule['wait']} min" if rule["wait"] else ""))
        if self.no_reentry_after:
            parts.append(f"no re-entry after {self.no_reentry_after}")
        return "; ".join(parts)


NO_PLAY = Play()


def _again(raw, label: str) -> dict | None:
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise ValueError(f"{label} is not readable.")
    times = whole(raw.get("times"), f"{label}: times", 0, MAX_AGAIN)
    if not times:
        return None
    mode = str(raw.get("mode") or "fresh")
    if mode not in AGAIN_MODES:
        raise ValueError(f"{label}: enter at new strikes, the same strikes, or as the opposite position.")
    return {"times": times, "mode": mode, "wait": whole(raw.get("wait"), f"{label}: minutes to wait", 0, MAX_WAIT)}


def from_payload(raw, mode: str = "intraday") -> Play:
    """A Play from a request or a saved algo, checked for the schedule ``mode``."""
    if not raw:
        return NO_PLAY
    if not isinstance(raw, dict):
        raise ValueError("How the legs work together must be an object.")
    play = Play(atm_from=str(raw.get("atm_from") or "index"), on_leg_close=str(raw.get("on_leg_close") or "leg"),
                others_cost=str(raw.get("others_cost") or ""),
                no_reentry_after=clock(raw.get("no_reentry_after"), "No re-entry after"),
                move=_move(raw["move"], "Enter after the combined premium moves") if raw.get("move") else None,
                after_stop=_again(raw.get("after_stop"), "Enter again after the stoploss"),
                after_target=_again(raw.get("after_target"), "Enter again after the target"))
    if play.atm_from not in ATM_FROM:
        raise ValueError("The ATM strike is taken from the index or its future.")
    if play.on_leg_close not in ON_LEG_CLOSE or play.others_cost not in OTHERS_COST:
        raise ValueError("When one leg closes: choose that leg or every leg, and which other legs' stoploss moves.")
    if play.on_leg_close == "all" and play.others_cost:
        raise ValueError("When one leg closes every leg, no other leg is left to move a stoploss on. Choose one.")
    if mode != "intraday" and (play.move or play.after_stop or play.after_target or play.no_reentry_after):
        raise ValueError("Entering the whole position again, entering after the combined premium moves and no "
                         "re-entry after a time are for intraday strategies.")
    return play


def check_again(play: Play, stop: bool, target: bool) -> None:
    """Entering again after a stoploss or target needs that stoploss or target on the whole position."""
    if play.after_stop and not stop:
        raise ValueError("Enter again after the stoploss needs a stoploss on the whole position.")
    if play.after_target and not target:
        raise ValueError("Enter again after the target needs a target on the whole position.")


def flipped(specs: list[dict]) -> list[dict]:
    """The opposite position: every bought leg sold and every sold leg bought."""
    return [{**x, "action": -x["action"]} for x in specs]


def turns_over(play: Play) -> bool:
    """Whether a re-entry may open the opposite position."""
    return any(rule and rule["mode"] == "opposite" for rule in (play.after_stop, play.after_target))


def combined(legs: list[tuple[dict, float]]) -> float:
    """The net premium of ``(leg, price)`` pairs for one lot: received when above 0, paid when below."""
    return sum(-g["action"] * g["ratio"] * price for g, price in legs if g["type"] != "FUT")


def move_reached(move: dict, start: float, now: float) -> bool:
    """Whether the combined premium went from ``start`` to ``now`` by the move asked for. The size of the premium
    counts, whether it is received or paid."""
    side = 1 if start > 0 else -1
    level = moved_level(move, abs(start))
    return now * side >= level if move["way"] == "up" else now * side <= level


def cost_stop(stop: float | None, kind: str, entry: float, side: int) -> tuple[float, str]:
    """A leg's stoploss once it has moved to its entry price (kept where it is when already better)."""
    if stop is None or (entry - stop) * side > 0:
        return entry, "stoploss at cost"
    return stop, kind


def covers(g: dict, legs: list[dict], is_open) -> bool:
    """Whether bought leg ``g`` covers a sold leg of its type that is open: such a hedge keeps its own rules."""
    return g["action"] > 0 and any(x is not g and x["action"] < 0 and x["type"] == g["type"] and is_open(x) for x in legs)
