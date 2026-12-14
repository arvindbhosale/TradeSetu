"""Support and resistance levels a strategy rule can name. Every value on candle ``t`` uses candles up to ``t`` only.

A fixed set of level types, each with its own settings:

* **Swing high / swing low**: the newest candle whose high (low) is above (below) the ``width`` candles on each side
  of it. It is known only once those later candles have closed, so it appears ``width`` candles after it formed.
* **Previous day / week / month high, low, close**, and **today's high / low so far** (intraday candles).
* **Opening range high / low**: the range of the first ``minutes`` of the session, known once that time has passed.
* **Round number above / below**: the nearest multiple of ``step`` above and below the previous candle's close.
* **Resistance zone / support zone**: swing highs and lows of the last ``lookback`` candles that lie within
  ``tolerance`` × ATR of each other are grouped; a group with at least ``touches`` swings is a zone at their average
  price. Resistance is the nearest zone above the previous candle's close, support the nearest below it.
* **Structure trend**: +1 in an uptrend, -1 in a downtrend, 0 before the first break (break of structure /
  change of character, ``desk/structure.py``).

Levels that sit above or below "the price" are measured from the PREVIOUS candle's close, so on the candle that
breaks a level the level is still the one it broke: ``Close crosses above Resistance zone`` fires on the breakout.
"""

from __future__ import annotations

import numpy as np
import pandas as pd


def _intraday(bars: pd.DataFrame) -> bool:
    index = bars.index
    return bool(len(index)) and not bool((index == index.normalize()).all())


def pivots(bars: pd.DataFrame, width: int) -> tuple[np.ndarray, np.ndarray]:
    """Per candle: the newest swing high and swing low known by its close (NaN before the first)."""
    hi, lo = bars["High"].to_numpy(float), bars["Low"].to_numpy(float)
    n = len(bars)
    high_at, low_at = np.full(n, np.nan), np.full(n, np.nan)
    for i in range(width, n - width):
        left_h, right_h = hi[i - width:i], hi[i + 1:i + width + 1]
        if hi[i] > left_h.max() and hi[i] >= right_h.max():
            high_at[i + width] = hi[i]
        left_l, right_l = lo[i - width:i], lo[i + 1:i + width + 1]
        if lo[i] < left_l.min() and lo[i] <= right_l.min():
            low_at[i + width] = lo[i]
    return (pd.Series(high_at).ffill().to_numpy(), pd.Series(low_at).ffill().to_numpy())


def swing_high(bars: pd.DataFrame, width: int = 3) -> pd.Series:
    return pd.Series(pivots(bars, width)[0], index=bars.index)


def swing_low(bars: pd.DataFrame, width: int = 3) -> pd.Series:
    return pd.Series(pivots(bars, width)[1], index=bars.index)


def _period_key(index: pd.DatetimeIndex, freq: str) -> pd.Index:
    return index.normalize() if freq == "D" else index.to_period(freq).start_time


def previous_period(bars: pd.DataFrame, freq: str, column: str) -> pd.Series:
    """The previous day's / week's / month's high, low or close, on every candle of the current one."""
    from .indicators import _first_period_complete
    key = _period_key(bars.index, freq)
    how = {"High": "max", "Low": "min", "Close": "last"}[column]
    per = bars[column].groupby(key).agg(how)
    previous = per.shift(1)
    if len(per) > 1 and not _first_period_complete(bars, bars.index.to_period(freq)):
        previous.iloc[1] = np.nan          # the data starts part-way into its first period
    return pd.Series(previous.reindex(key).to_numpy(float), index=bars.index)


def day_so_far(bars: pd.DataFrame, column: str) -> pd.Series:
    """Today's high (or low) up to and including this candle."""
    day = bars.index.normalize()
    grouped = bars[column].groupby(day)
    return (grouped.cummax() if column == "High" else grouped.cummin()).astype(float)


def opening_range(bars: pd.DataFrame, minutes: int, column: str) -> pd.Series:
    """The high (low) of the session's first ``minutes``, from the candle that closes the range onward."""
    if not _intraday(bars):
        return pd.Series(np.nan, index=bars.index)
    index = bars.index
    day = index.normalize()
    first = pd.Series(index, index=index).groupby(day).transform("min")
    end = first + pd.Timedelta(minutes=minutes)
    step = _bar_length(index)
    inside = (index < end).to_numpy()
    values = bars[column].where(inside)
    grouped = values.groupby(day)
    so_far = grouped.cummax() if column == "High" else grouped.cummin()
    known = (index + step >= end).to_numpy()
    return so_far.where(known).groupby(day).ffill().astype(float)


def _bar_length(index: pd.DatetimeIndex) -> pd.Timedelta:
    if len(index) < 2:
        return pd.Timedelta(minutes=1)
    gaps = pd.Series(index[1:] - index[:-1])
    gaps = gaps[(gaps > pd.Timedelta(0)) & (gaps < pd.Timedelta(hours=6))]
    return gaps.min() if len(gaps) else pd.Timedelta(days=1)


def round_level(bars: pd.DataFrame, step: float, above: bool) -> pd.Series:
    prev = bars["Close"].shift(1)
    base = np.floor(prev / step) * step
    return (base + step if above else base).where(prev.notna()).astype(float)


def zones(bars: pd.DataFrame, width: int = 3, lookback: int = 200, tolerance: float = 0.5, touches: int = 2,
          above: bool = True) -> pd.Series:
    """Nearest resistance (``above``) or support zone, against the previous candle's close."""
    from .indicators import atr as _atr
    hi, lo = bars["High"].to_numpy(float), bars["Low"].to_numpy(float)
    close = bars["Close"].to_numpy(float)
    size = _atr(bars, 14).to_numpy(float)
    n = len(bars)
    # Swings as they become known: (known at, formed at, price).
    found: list[tuple[int, int, float]] = []
    for i in range(width, n - width):
        if hi[i] > hi[i - width:i].max() and hi[i] >= hi[i + 1:i + width + 1].max():
            found.append((i + width, i, hi[i]))
        if lo[i] < lo[i - width:i].min() and lo[i] <= lo[i + 1:i + width + 1].min():
            found.append((i + width, i, lo[i]))
    found.sort()
    out = np.full(n, np.nan)
    centres: np.ndarray = np.array([])
    k = 0
    built_for = -1
    for t in range(1, n):
        changed = False
        while k < len(found) and found[k][0] <= t:
            k += 1
            changed = True
        oldest = t - lookback
        if changed or (built_for >= 0 and t - built_for >= max(1, lookback // 10)):
            # Rebuilt when a swing is added, and now and then as old swings leave the lookback.
            prices = sorted(p for known, formed, p in found[:k] if formed >= oldest)
            band = tolerance * size[t] if size[t] == size[t] else np.nan
            groups: list[list[float]] = []
            if band == band:
                for p in prices:
                    if groups and p - groups[-1][-1] <= band:
                        groups[-1].append(p)
                    else:
                        groups.append([p])
            centres = np.array([sum(g) / len(g) for g in groups if len(g) >= touches])
            built_for = t
        if not len(centres):
            continue
        ref = close[t - 1]
        if above:
            pick = centres[centres > ref]
            out[t] = pick.min() if len(pick) else np.nan
        else:
            pick = centres[centres < ref]
            out[t] = pick.max() if len(pick) else np.nan
    return pd.Series(out, index=bars.index)


def structure_trend(bars: pd.DataFrame, width: int = 3) -> pd.Series:
    from . import structure
    trend = structure.analyse(bars, {"width": width})["trend"]
    return pd.Series([1.0 if t == "up" else -1.0 if t == "down" else 0.0 for t in trend], index=bars.index)
