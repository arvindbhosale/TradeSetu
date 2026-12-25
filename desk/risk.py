"""Exit rules for one open position or option leg: stoploss, target, trailing stoploss, stoploss to cost, re-entry.

One set of rules serves the stock backtest, the stock algos, the option strategy backtest and the F&O algos, so a
backtest and the algo made from it exit the same way.

Every distance is in the rules' ``unit``: ``pct`` (percent of the entry price) or ``points`` (rupees per share, or
premium points per option). ``side`` is +1 for a buy (a rise is profit) and -1 for a sell (a fall is profit).

- **Stoploss**: exit when the price moves ``stop_loss`` against the entry.
- **Target**: exit when the price moves ``target`` in favour.
- **Trailing stoploss** (needs a stoploss): each time the price moves ``trail_every`` further in favour, the
  stoploss moves ``trail_by`` in favour. Buy at 100, stoploss 10, every 10 move it 5: at 110 the stoploss is 95,
  at 120 it is 100. It never moves back.
- **Stoploss to cost**: once the price has moved ``cost_after`` in favour, the stoploss moves to the entry price.
- **Re-entry** after a plain stoploss (not a trailed one, not one at cost), up to ``reentry`` times:
  ``back_to_entry`` waits until the price is back at the earlier entry price and enters there again;
  ``at_once`` enters again straight away (an option leg is then opened at the strike the entry rule picks now);
  ``same_strike`` (option legs) enters again straight away at the same strike. ``reentry_wait`` minutes pass first.
- **Re-entry after a target** (option legs): the same, with ``target_reentry``, ``target_mode`` and ``target_wait``.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

UNITS = ("pct", "points")
REENTRY_MODES = ("back_to_entry", "at_once")
MAX_REENTRY = 5
LEG_REENTRY_MODES = (*REENTRY_MODES, "same_strike")
MAX_REENTRY_WAIT = 240


@dataclass(frozen=True)
class ExitRules:
    unit: str = "pct"
    stop_loss: float = 0.0
    target: float = 0.0
    trail_every: float = 0.0
    trail_by: float = 0.0
    cost_after: float = 0.0
    reentry: int = 0
    reentry_mode: str = "back_to_entry"
    reentry_wait: int = 0
    target_reentry: int = 0
    target_mode: str = "at_once"
    target_wait: int = 0

    @property
    def active(self) -> bool:
        return bool(self.stop_loss or self.target or self.cost_after)

    def validate(self, what: str = "") -> ExitRules:
        where = f"{what}: " if what else ""
        if self.unit not in UNITS:
            raise ValueError(f"{where}choose % or points for the stoploss and target")
        top = 1000.0 if self.unit == "pct" else 1e7
        for label, value in (("Stoploss", self.stop_loss), ("Target", self.target),
                             ("Trailing stoploss: price move", self.trail_every),
                             ("Trailing stoploss: move stoploss by", self.trail_by),
                             ("Stoploss to cost", self.cost_after)):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
                    or not 0 <= value <= top:
                raise ValueError(f"{where}{label} must be between 0 and {top:g} (0 for none)")
        if self.unit == "pct" and self.stop_loss >= 100 and what.lower().startswith("stock"):
            raise ValueError(f"{where}a stock's stoploss must be under 100%")
        if bool(self.trail_every) != bool(self.trail_by):
            raise ValueError(f"{where}a trailing stoploss needs both boxes: how far the price moves, and how far the "
                             f"stoploss follows")
        if self.trail_every and not self.stop_loss:
            raise ValueError(f"{where}a trailing stoploss needs a stoploss to start from")
        if self.trail_by > self.trail_every:
            raise ValueError(f"{where}the trailing stoploss cannot move further than the price did")
        if isinstance(self.reentry, bool) or not isinstance(self.reentry, int) or not 0 <= self.reentry <= MAX_REENTRY:
            raise ValueError(f"{where}re-entries must be a whole number from 0 to {MAX_REENTRY}")
        if self.reentry and not self.stop_loss:
            raise ValueError(f"{where}re-entry happens after a stoploss: set a stoploss first")
        leg = what.lower().startswith(("leg", "each leg"))
        if self.reentry_mode not in (LEG_REENTRY_MODES if leg else REENTRY_MODES) or self.target_mode not in LEG_REENTRY_MODES:
            raise ValueError(f"{where}re-entry must be 'when price comes back' or 'straight away'")
        if not leg and (self.target_reentry or self.reentry_wait):
            raise ValueError(f"{where}re-entry after a target, and a wait before re-entry, are for option legs")
        for value, top in ((self.target_reentry, MAX_REENTRY), (self.reentry_wait, MAX_REENTRY_WAIT),
                           (self.target_wait, MAX_REENTRY_WAIT)):
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= top:
                raise ValueError(f"{where}re-entries after a target go from 0 to {MAX_REENTRY}, and the wait from 0 to "
                                 f"{MAX_REENTRY_WAIT} minutes")
        if self.target_reentry and not self.target:
            raise ValueError(f"{where}re-entry after a target needs a target")
        return self

    def distance(self, entry: float, value: float) -> float:
        return entry * value / 100 if self.unit == "pct" else value

    def levels(self, entry: float, best: float, side: int = 1) -> tuple[float | None, str, float | None]:
        """``(stop, kind, target)`` for a position entered at ``entry`` whose most favourable price so far is
        ``best`` (the highest for a buy, the lowest for a sell). ``kind`` is the stoploss's name for the exit:
        stoploss, trailing stoploss or stoploss at cost. ``stop`` or ``target`` is None when not set."""
        gain = (best - entry) * side
        stop, kind = None, "stoploss"
        if self.stop_loss:
            stop = entry - side * self.distance(entry, self.stop_loss)
            if self.trail_every and gain > 0:
                steps = math.floor(gain / self.distance(entry, self.trail_every) + 1e-9)
                if steps:
                    stop += side * steps * self.distance(entry, self.trail_by)
                    kind = "trailing stoploss"
        if self.cost_after and gain >= self.distance(entry, self.cost_after) - 1e-9 \
                and (stop is None or (entry - stop) * side > 0):
            stop, kind = entry, "stoploss at cost"
        target = entry + side * self.distance(entry, self.target) if self.target else None
        return stop, kind, target

    def text(self) -> str:
        if not (self.active or self.trail_every):
            return "no stoploss or target"
        u = "%" if self.unit == "pct" else " pts"
        parts = []
        if self.stop_loss:
            parts.append(f"stoploss {self.stop_loss:g}{u}")
        if self.target:
            parts.append(f"target {self.target:g}{u}")
        if self.trail_every:
            parts.append(f"trail: every {self.trail_every:g}{u} move stoploss {self.trail_by:g}{u}")
        if self.cost_after:
            parts.append(f"stoploss to cost after {self.cost_after:g}{u}")
        if self.reentry:
            parts.append(f"re-enter up to {self.reentry}× {REENTRY_WORDS[self.reentry_mode]}"
                         + (f" after {self.reentry_wait} min" if self.reentry_wait else ""))
        if self.target_reentry:
            parts.append(f"after the target re-enter up to {self.target_reentry}× {REENTRY_WORDS[self.target_mode]}"
                         + (f" after {self.target_wait} min" if self.target_wait else ""))
        return ", ".join(parts)

    def as_dict(self) -> dict:
        """The rules as saved; the newer re-entry fields only when used, so older saved rules compare equal."""
        out = asdict(self)
        for key in ("reentry_wait", "target_reentry", "target_wait"):
            if not out[key]:
                out.pop(key)
        if not self.target_reentry:
            out.pop("target_mode")
        return out


REENTRY_WORDS = {"back_to_entry": "when price comes back", "at_once": "straight away",
                 "same_strike": "straight away at the same strike"}


def _number(raw: dict, key: str, label: str, integer: bool = False):
    value = raw.get(key, 0)
    if value in (None, ""):
        return 0 if integer else 0.0
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    if integer:
        if int(value) != value:
            raise ValueError(f"{label} must be a whole number")
        return int(value)
    return float(value)


def from_payload(raw: dict | None, what: str = "", legacy: dict | None = None) -> ExitRules:
    """ExitRules from a request's ``exits`` object, checked. ``legacy`` maps old percent fields still sent by
    saved algos and scripts: ``{"stop_loss": 2.0, "target": 4.0}`` is used when ``raw`` is missing."""
    if raw is None:
        raw = {"unit": "pct", **(legacy or {})}
    if not isinstance(raw, dict):
        raise ValueError("exits must be an object")
    rules = ExitRules(unit=str(raw.get("unit") or "pct"),
                      stop_loss=_number(raw, "stop_loss", "Stoploss"), target=_number(raw, "target", "Target"),
                      trail_every=_number(raw, "trail_every", "Trailing stoploss"),
                      trail_by=_number(raw, "trail_by", "Trailing stoploss"),
                      cost_after=_number(raw, "cost_after", "Stoploss to cost"),
                      reentry=_number(raw, "reentry", "Re-entries", integer=True),
                      reentry_mode=str(raw.get("reentry_mode") or "back_to_entry"),
                      reentry_wait=_number(raw, "reentry_wait", "Minutes before re-entry", integer=True),
                      target_reentry=_number(raw, "target_reentry", "Re-entries after a target", integer=True),
                      target_mode=str(raw.get("target_mode") or "at_once"),
                      target_wait=_number(raw, "target_wait", "Minutes before re-entry", integer=True))
    return rules.validate(what)


NONE = ExitRules()

MAX_RR = 20.0


def reward_targets(rr, stop_pct: float, stop_rs: float, target_pct: float, target_rs: float) -> tuple[float, float]:
    """The whole position's target from a risk:reward ratio (``rr``: 2 is 1:2), as ``(target_pct, target_rs)``.

    The risk is the % stoploss when one is set (the target is then ``rr`` times it, in the same %), else the
    stoploss in rupees (maximum loss): the target is ``rr`` times that many rupees. Without ``rr`` the targets are
    returned as given. A ratio needs a stoploss, and replaces a target: both together are refused."""
    if rr in (None, "", 0):
        return target_pct, target_rs
    if isinstance(rr, bool) or not isinstance(rr, (int, float)) or not math.isfinite(rr) or not 0 < rr <= MAX_RR:
        raise ValueError(f"Risk:reward must be above 0 and at most 1:{MAX_RR:g} (0 for none)")
    if target_pct or target_rs:
        raise ValueError("Set a target or a risk:reward, not both: the risk:reward works out the target for you")
    if not (stop_pct or stop_rs):
        raise ValueError("Risk:reward needs a stoploss (% or maximum loss in ₹): the target is that risk times the "
                         "ratio")
    if stop_pct:
        return round(rr * stop_pct, 4), 0.0
    return 0.0, round(rr * stop_rs, 2)


@dataclass(frozen=True)
class ProfitLock:
    """Lock profit on a whole option strategy, in rupees: once its profit reaches ``at``, close everything if it
    falls back to ``keep``; then for every ``every`` more profit, raise the locked amount by ``by``. Reach ₹2,000,
    lock ₹750, every ₹500 more lock ₹250 more: at a ₹3,000 best the position closes if it falls to ₹1,250."""
    at: float = 0.0
    keep: float = 0.0
    every: float = 0.0
    by: float = 0.0
    per: str = "position"       # "slot": each group of legs with the same own times counts and closes on its own

    @property
    def active(self) -> bool:
        return self.at > 0

    def level(self, peak: float) -> float | None:
        """The locked profit for a best profit so far of ``peak``; None until it reaches ``at``."""
        if not self.active or peak < self.at:
            return None
        steps = math.floor((peak - self.at) / self.every + 1e-9) if self.every else 0
        return self.keep + steps * self.by

    def text(self) -> str:
        out = f"at ₹{self.at:,.0f} profit lock ₹{self.keep:,.0f}"
        if self.every:
            out += f", then every ₹{self.every:,.0f} more lock ₹{self.by:,.0f} more"
        if self.per == "slot":
            out += ", each leg time slot on its own"
        return out

    def as_dict(self) -> dict:
        return asdict(self)


NO_LOCK = ProfitLock()
LOCK_PER = ("position", "slot")


def slot_of(g: dict):
    """The time slot a leg belongs to for a per-slot lock: its own entry and exit time, None for a leg with neither
    (a whole-day leg such as a hedge, left out of the lock)."""
    at, until = g.get("at"), g.get("until")
    if (at is None and until is None) or g.get("filled"):
        return None
    return f"{at or ''}-{until or ''}"


def lock_from_payload(raw) -> ProfitLock:
    """A ProfitLock from ``{"at", "keep", "every", "by"}`` (rupees), checked; empty or None is off."""
    if not raw:
        return NO_LOCK
    if not isinstance(raw, dict):
        raise ValueError("Lock profit must be an object")
    lock = ProfitLock(*(_number(raw, k, label) for k, label in (
        ("at", "Lock profit: profit reaches"), ("keep", "Lock profit: lock"), ("every", "Lock profit: every"),
        ("by", "Lock profit: lock more by"))), per=str(raw.get("per") or "position"))
    if lock.per not in LOCK_PER:
        raise ValueError("Lock profit counts the whole position or each leg time slot")
    for label, value in (("reaches", lock.at), ("lock", lock.keep), ("every", lock.every), ("more by", lock.by)):
        if not 0 <= value <= 1e8:
            raise ValueError(f"Lock profit: {label} must be between ₹0 and ₹10 crore")
    if not lock.at:
        if lock.keep or lock.every or lock.by:
            raise ValueError("Lock profit needs the profit that starts it (When profit reaches ₹)")
        return NO_LOCK
    if lock.keep >= lock.at:
        raise ValueError("Lock profit: the amount locked must be below the profit that starts it")
    if bool(lock.every) != bool(lock.by):
        raise ValueError("Lock profit: fill both 'every ₹ more' and 'lock ₹ more', or neither")
    if lock.by > lock.every:
        raise ValueError("Lock profit: the lock cannot rise by more than the profit did")
    return lock
