"""Market conditions an option strategy enters and stays in on: an India VIX range, and a straddle premium range.

Shared by the option strategy backtest (``optstrat.run_structure``) and the F&O algos (``fnoalgo``), so both read
the same rules the same way:

- **Enter while India VIX is in a range** (``vix_min`` to ``vix_max``): no new entry while VIX is outside it; the
  algo keeps checking until its last entry time, and enters once VIX is back inside.
- **Close everything when India VIX leaves an outer band** (below ``vix_exit_below`` or above ``vix_exit_above``):
  every leg is closed and no new entry is made that day; the next entry waits for VIX to be back in the entry range.
  The outer band sits outside the entry range (11-19 to enter, out below 10 or above 20), so a VIX hovering at an
  edge does not open and close the position over and over.
- **Enter while the straddle premium is in a range** (``premium_min`` to ``premium_max``): the at-the-money call
  plus put of one expiry (``premium_series``, ``optstrat.SERIES``; next monthly by default), in rupees per unit
  (index points, as the option chain shows a premium), not per lot. Checked at entry only.

A bound of 0 is no bound. All rules are AND: every one set must pass to enter.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

VIX_TOP = 100.0
PREMIUM_TOP = 100_000.0


@dataclass(frozen=True)
class EntryFilter:
    vix_min: float = 0.0
    vix_max: float = 0.0
    vix_exit_below: float = 0.0
    vix_exit_above: float = 0.0
    premium_series: str = "m2"
    premium_min: float = 0.0
    premium_max: float = 0.0

    @property
    def vix_entry(self) -> bool:
        return bool(self.vix_min or self.vix_max)

    @property
    def vix_exit(self) -> bool:
        return bool(self.vix_exit_below or self.vix_exit_above)

    @property
    def uses_vix(self) -> bool:
        return self.vix_entry or self.vix_exit

    @property
    def premium(self) -> bool:
        return bool(self.premium_min or self.premium_max)

    @property
    def active(self) -> bool:
        return self.uses_vix or self.premium

    def as_dict(self) -> dict:
        return asdict(self)

    def vix_blocks_entry(self, vix: float | None) -> str | None:
        """Why VIX holds an entry back now, or None when it does not."""
        if not self.vix_entry:
            return None
        if vix is None:
            return "no India VIX price"
        if (self.vix_min and vix < self.vix_min) or (self.vix_max and vix > self.vix_max):
            return f"India VIX {vix:.2f} is outside {self.vix_range_text()}"
        return None

    def vix_closes(self, vix: float | None) -> str | None:
        """Why VIX closes the position now, or None."""
        if not self.vix_exit or vix is None:
            return None
        if self.vix_exit_above and vix > self.vix_exit_above:
            return f"India VIX {vix:.2f} went above {self.vix_exit_above:g}"
        if self.vix_exit_below and vix < self.vix_exit_below:
            return f"India VIX {vix:.2f} went below {self.vix_exit_below:g}"
        return None

    def premium_blocks_entry(self, premium: float | None, words: str) -> str | None:
        """Why the straddle premium holds an entry back, or None. ``words`` names the expiry, like "next monthly"."""
        if not self.premium:
            return None
        if premium is None:
            return f"no price for the {words} at-the-money call and put"
        if (self.premium_min and premium < self.premium_min) or (self.premium_max and premium > self.premium_max):
            return f"{words} ATM call + put is ₹{premium:,.2f}, outside {self.premium_range_text()}"
        return None

    def vix_range_text(self) -> str:
        return _range(self.vix_min, self.vix_max, "")

    def premium_range_text(self) -> str:
        return _range(self.premium_min, self.premium_max, "₹")

    def text(self, series_words: str) -> str:
        """The rules in plain words, for the algo list and the backtest's notes."""
        out = []
        if self.vix_entry:
            out.append(f"enter while India VIX is {self.vix_range_text()}")
        if self.vix_exit:
            band = " or ".join(x for x in (f"below {self.vix_exit_below:g}" if self.vix_exit_below else "",
                                           f"above {self.vix_exit_above:g}" if self.vix_exit_above else "") if x)
            out.append(f"close all if India VIX goes {band}")
        if self.premium:
            out.append(f"enter while {series_words} ATM call + put is {self.premium_range_text()}")
        return "; ".join(out)


NONE = EntryFilter()


def _range(low: float, high: float, unit: str) -> str:
    if low and high:
        return f"{unit}{low:g} to {unit}{high:g}"
    return f"at least {unit}{low:g}" if low else f"at most {unit}{high:g}"


def from_payload(raw, series_check=None) -> EntryFilter:
    """The filter a form sends (a dict, or None for none), checked; raises ValueError in plain words.
    ``series_check(series)`` checks the premium expiry choice (``optstrat.check_series`` for the underlying)."""
    if raw in (None, "", {}):
        return NONE
    if not isinstance(raw, dict):
        raise ValueError("Entry conditions must be a set of numbers.")

    def number(key, top, label):
        value = raw.get(key, 0)
        if value in (None, ""):
            return 0.0
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= top:
            raise ValueError(f"{label} must be a number from 0 to {top:,.0f} (0 or blank for none).")
        return float(value)

    out = EntryFilter(vix_min=number("vix_min", VIX_TOP, "Enter when India VIX is from"),
                      vix_max=number("vix_max", VIX_TOP, "Enter when India VIX is up to"),
                      vix_exit_below=number("vix_exit_below", VIX_TOP, "Close all when India VIX goes below"),
                      vix_exit_above=number("vix_exit_above", VIX_TOP, "Close all when India VIX goes above"),
                      premium_series=str(raw.get("premium_series") or "m2"),
                      premium_min=number("premium_min", PREMIUM_TOP, "ATM call + put premium from"),
                      premium_max=number("premium_max", PREMIUM_TOP, "ATM call + put premium up to"))
    if out.vix_min and out.vix_max and out.vix_min > out.vix_max:
        raise ValueError("The India VIX entry range must go from the lower number to the higher one, like 11 to 19.")
    if out.premium_min and out.premium_max and out.premium_min > out.premium_max:
        raise ValueError("The ATM call + put premium range must go from the lower number to the higher one, like "
                         "800 to 1200.")
    if out.vix_exit_below and out.vix_exit_above and out.vix_exit_below >= out.vix_exit_above:
        raise ValueError("Close all when India VIX goes below a number lower than the one it closes above.")
    # The close band must sit outside the entry range, or a position would open and close straight away.
    if out.vix_exit_below and out.vix_min and out.vix_exit_below > out.vix_min:
        raise ValueError(f"Close below {out.vix_exit_below:g} is inside the entry range from {out.vix_min:g}: it "
                         f"would close what it just opened. Choose a close level at or below {out.vix_min:g}.")
    if out.vix_exit_above and out.vix_max and out.vix_exit_above < out.vix_max:
        raise ValueError(f"Close above {out.vix_exit_above:g} is inside the entry range up to {out.vix_max:g}: it "
                         f"would close what it just opened. Choose a close level at or above {out.vix_max:g}.")
    if out.vix_exit_below and not out.vix_min:
        out = EntryFilter(**{**out.as_dict(), "vix_min": out.vix_exit_below})   # never enter where it would close
    if out.vix_exit_above and not out.vix_max:
        out = EntryFilter(**{**out.as_dict(), "vix_max": out.vix_exit_above})
    if series_check is not None:
        out = EntryFilter(**{**out.as_dict(), "premium_series": series_check(out.premium_series)})
    if not out.premium:
        out = EntryFilter(**{**out.as_dict(), "premium_series": "m2"})
    return out


def from_saved(saved) -> EntryFilter:
    """An algo's stored filter (a dict, or None before this existed)."""
    return EntryFilter(**saved) if isinstance(saved, dict) else NONE
