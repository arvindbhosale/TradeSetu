"""Market structure: swing highs and lows, break of structure and change of character, with no look-ahead.

The rules, in plain words:

* **Swing high**: a candle whose high is above the highs of the ``width`` candles before it and not below the
  highs of the ``width`` candles after it (a swing low the same, upside down). It is known only when those
  ``width`` later candles have closed, so every swing carries the candle it became known on (``at``).
* **Too small to count**: a swing counts only if the move to it from the last swing the other way is at least
  ``atr_mult`` times the ATR (average true range over ``atr_period`` candles) on the swing's candle. This skips
  the small wiggles inside a sideways range. Two swing highs in a row keep the higher one (the leg went on).
* **Breaks** are on the candle's close (``confirm`` "close", the default) or on its high or low ("wick"), and
  each swing level breaks once.

  - Uptrend: a close above the top of the current up leg (the highest swing high since the last upward break)
    is a **break of structure** up. A close below the last swing low is a **change of character** down.
  - Downtrend: a close below the bottom of the current down leg is a break of structure down. A close above the
    last swing high is a change of character up.
  - Before the first break there is no trend; the first break sets it (``first`` is True on that event).

Every value on candle ``t`` uses candles up to ``t`` only: a break is dated on the candle that closed through
the level, and a swing appears only from the candle it became known on. ``trend_on`` lines a higher
timeframe's trend up with lower timeframe candles using only the higher candles that had closed by then.

``analyse`` is the engine; ``load`` gets candles (Kite first, Yahoo when Kite cannot serve them); ``status``
says where a chart stands now; ``study`` counts what followed past breaks.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta

import numpy as np
import pandas as pd

from . import data, indicators as ind

DEFAULTS = {"width": 3, "atr_mult": 1.0, "atr_period": 14, "confirm": "close"}
LIMITS = {"width": (1, 10, int), "atr_mult": (0.0, 5.0, float), "atr_period": (2, 100, int)}
CONFIRM = {"close": "Candle close", "wick": "Candle high or low"}

# The timeframes the tracker reads, the candles it is built from, and how far back it asks for them.
TIMEFRAMES = {
    "15m": {"label": "15 minutes", "short": "15m", "base": "15m", "minutes": 15, "kite_days": 120},
    "1h": {"label": "1 hour", "short": "1h", "base": "1h", "minutes": 60, "kite_days": 365},
    "1d": {"label": "Daily", "short": "Daily", "base": "1d", "minutes": 375, "kite_days": 1990},
    "1w": {"label": "Weekly", "short": "Weekly", "base": "1d", "minutes": 375 * 5, "kite_days": 1990},
}
SESSION_OPEN = timedelta(hours=9, minutes=15)     # NSE and BSE
SESSION_CLOSE = timedelta(hours=15, minutes=30)
KIND_WORDS = {"bos": "Break of structure", "choch": "Change of character"}
DIR_WORDS = {"up": "up", "down": "down"}


def clean(raw) -> dict:
    """Settings with known keys only, each within its limits; anything missing takes the default."""
    raw = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULTS)
    for key, (low, high, kind) in LIMITS.items():
        value = raw.get(key, DEFAULTS[key])
        if isinstance(value, str):
            try:
                value = float(value)
            except ValueError:
                raise ValueError(f"{key.replace('_', ' ')} must be a number") from None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or not low <= value <= high:
            raise ValueError(f"Market structure: {_NAMES[key]} must be from {low:g} to {high:g}")
        if kind is int and float(value) != int(value):
            raise ValueError(f"Market structure: {_NAMES[key]} must be a whole number")
        out[key] = kind(value)
    confirm = raw.get("confirm", DEFAULTS["confirm"])
    if confirm not in CONFIRM:
        raise ValueError("Market structure: a break is confirmed by the candle's close or its high or low")
    out["confirm"] = confirm
    return out


_NAMES = {"width": "candles each side of a swing", "atr_mult": "smallest swing (times ATR)", "atr_period": "ATR candles"}


def describe(params: dict | None = None) -> str:
    p = clean(params)
    size = "any size" if p["atr_mult"] == 0 else f"at least {p['atr_mult']:g} × ATR({p['atr_period']})"
    return (f"Swing: {p['width']} candles each side, move {size}. Breaks on the "
            f"{'close' if p['confirm'] == 'close' else 'high or low'}.")


# -- the engine ------------------------------------------------------------------------------------------

def analyse(bars: pd.DataFrame, params: dict | None = None) -> dict:
    """Swings, breaks and the trend after every candle of ``bars`` (Open, High, Low, Close).

    Returns ``swings`` (the swings that stand, oldest first: kind high/low, ``i`` its candle, ``at`` the candle
    it became known on, price, label HH/LH/HL/LL against the swing before it of the same kind, broken),
    ``events`` (kind bos/choch, dir up/down, ``at`` the candle that broke, ``level``, ``swing`` the broken
    swing's candle, ``first``), ``trend`` (one entry per candle: "up", "down" or None) and ``levels`` (the
    prices a close must cross for the next break up or down, as they stand after the last candle).
    """
    p = clean(params)
    n = len(bars)
    o = bars["Open"].to_numpy(float)
    hi = bars["High"].to_numpy(float)
    lo = bars["Low"].to_numpy(float)
    cl = bars["Close"].to_numpy(float)
    atr = ind.atr(bars[["High", "Low", "Close"]].astype(float), p["atr_period"]).to_numpy(float) if n else np.array([])
    w, mult, wick = p["width"], p["atr_mult"], p["confirm"] == "wick"

    zig: list[dict] = []
    last = {"high": None, "low": None}         # the newest swing of each kind
    leg = {"high": None, "low": None}          # top of the up leg (uptrend) / bottom of the down leg (downtrend)
    trend: str | None = None
    trends: list[str | None] = [None] * n
    events: list[dict] = []

    def levels() -> tuple[dict | None, dict | None]:
        up = leg["high"] if trend == "up" else last["high"]
        down = leg["low"] if trend == "down" else last["low"]
        return (up if up is not None and not up["broken"] else None,
                down if down is not None and not down["broken"] else None)

    def add(kind: str, i: int, t: int) -> None:
        high = kind == "high"
        price = float(hi[i] if high else lo[i])
        size = atr[i]
        if size != size:                       # the ATR has not settled yet
            return
        prev = zig[-1] if zig else None
        if prev is not None:
            if prev["kind"] == kind:
                if not (price > prev["price"] if high else price < prev["price"]):
                    return
                zig.pop()                      # the same leg went further: keep the farther swing
            else:
                move = price - prev["price"] if high else prev["price"] - price
                if move <= 0 or move < mult * size:
                    return
        before = next((z for z in reversed(zig) if z["kind"] == kind), None)
        label = None
        if before is not None:
            label = ("HH" if price > before["price"] else "LH") if high else ("HL" if price > before["price"] else "LL")
        entry = {"kind": kind, "i": i, "at": t, "price": price, "label": label, "broken": False}
        zig.append(entry)
        last[kind] = entry
        if (high and trend == "up") or (not high and trend == "down"):
            mark = leg[kind]
            if mark is None or (price > mark["price"] if high else price < mark["price"]):
                leg[kind] = entry

    for t in range(n):
        up, down = levels()
        hits = []
        if up is not None and (hi[t] if wick else cl[t]) > up["price"]:
            hits.append(("up", up))
        if down is not None and (lo[t] if wick else cl[t]) < down["price"]:
            hits.append(("down", down))
        if len(hits) == 2 and cl[t] >= o[t]:
            hits.reverse()                     # a green candle that crossed both: it went down first, then up
        for direction, swing in hits:
            swing["broken"] = True
            events.append({"at": t, "kind": "bos" if trend in (None, direction) else "choch", "dir": direction,
                           "level": swing["price"], "swing": swing["i"], "swing_label": swing["label"],
                           "first": trend is None})
            trend = direction
            leg["high"] = leg["low"] = None    # a new leg starts at the break
        trends[t] = trend
        i = t - w
        if i >= w:
            is_high = hi[i] > hi[i - w:i].max() and hi[i] >= hi[i + 1:t + 1].max()
            is_low = lo[i] < lo[i - w:i].min() and lo[i] <= lo[i + 1:t + 1].min()
            order = ("high", "low") if not zig or zig[-1]["kind"] == "low" else ("low", "high")
            for kind in order:
                if (is_high if kind == "high" else is_low):
                    add(kind, i, t)

    up, down = levels()
    return {"swings": [dict(z) for z in zig], "events": events, "trend": trends, "params": p,
            "levels": {"up": None if up is None else {"price": up["price"], "swing": up["i"], "label": up["label"]},
                       "down": None if down is None else {"price": down["price"], "swing": down["i"], "label": down["label"]}}}


def trend_series(bars: pd.DataFrame, params: dict | None = None) -> pd.Series:
    """The trend after each candle closed ("up", "down" or None), indexed like ``bars``."""
    return pd.Series(analyse(bars, params)["trend"], index=bars.index, dtype=object)


# -- time: when a candle closes ----------------------------------------------------------------------------

def bar_end(index: pd.DatetimeIndex, tf: str) -> pd.DatetimeIndex:
    """When each candle of ``tf`` closes (IST wall clock). A day closes at 15:30; a week on its Friday at 15:30
    (a little late when Friday is a holiday, never early); an intraday candle after its minutes, or at 15:30 for
    the session's last, shorter one."""
    index = pd.DatetimeIndex(index)
    day = index.normalize()
    if tf == "1d":
        return day + SESSION_CLOSE
    if tf == "1w":
        monday = day - pd.to_timedelta(day.weekday, unit="D")
        return monday + pd.Timedelta(days=4) + SESSION_CLOSE
    end = index + pd.Timedelta(minutes=TIMEFRAMES[tf]["minutes"])
    return end.where(end <= day + SESSION_CLOSE, day + SESSION_CLOSE)


def closed(frame: pd.DataFrame, tf: str, now: datetime) -> pd.DataFrame:
    """``frame`` without the candles that had not closed by ``now`` (the forming one)."""
    if frame.empty:
        return frame
    cut = pd.Timestamp(now.replace(tzinfo=None) if getattr(now, "tzinfo", None) else now)
    return frame[bar_end(frame.index, tf) <= cut]


def trend_on(index: pd.DatetimeIndex, tf: str, higher: pd.DataFrame, higher_tf: str,
             params: dict | None = None) -> pd.Series:
    """The higher timeframe's trend as known when each candle of ``index`` (timeframe ``tf``) closed.

    For a 15-minute candle closing at 11:30 on a Wednesday the daily trend is the one after Tuesday's close and
    the weekly trend the one after last Friday's close: a higher candle counts only once it has closed. This is
    the filter other strategies use ("trade only with the daily trend"). None where no trend was set yet.
    """
    if higher.empty or not len(index):
        return pd.Series([None] * len(index), index=index, dtype=object)
    trends = analyse(higher, params)["trend"]
    ends = bar_end(higher.index, higher_tf).to_numpy()
    order = np.argsort(ends, kind="stable")
    ends, trends = ends[order], [trends[k] for k in order]
    mine = bar_end(pd.DatetimeIndex(index), tf).to_numpy()
    pos = np.searchsorted(ends, mine, side="right") - 1
    return pd.Series([trends[k] if k >= 0 else None for k in pos], index=index, dtype=object)


def last_boundary(tf: str, now: datetime) -> datetime:
    """The newest time a candle of ``tf`` closed at, on or before ``now`` (weekends skipped; holidays are not,
    which only costs a look that finds nothing new)."""
    now = now.replace(tzinfo=None, second=0, microsecond=0) if getattr(now, "tzinfo", None) else now.replace(second=0, microsecond=0)
    day = datetime(now.year, now.month, now.day)

    def previous_close(d: datetime) -> datetime:
        d -= timedelta(days=1)
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        return d + SESSION_CLOSE

    if tf == "1w":
        friday = day - timedelta(days=(day.weekday() - 4) % 7)
        end = friday + SESSION_CLOSE
        return end if end <= now else end - timedelta(days=7)
    if day.weekday() >= 5:
        return previous_close(day)
    if tf == "1d":
        return day + SESSION_CLOSE if now >= day + SESSION_CLOSE else previous_close(day)
    if now >= day + SESSION_CLOSE:
        return day + SESSION_CLOSE              # the session's last candle, shorter or not, closed at 15:30
    step = timedelta(minutes=TIMEFRAMES[tf]["minutes"])
    first = day + SESSION_OPEN + step
    if now < first:
        return previous_close(day)
    k = (now - day - SESSION_OPEN) // step
    return day + SESSION_OPEN + k * step


# -- candles -----------------------------------------------------------------------------------------------

def weekly(daily: pd.DataFrame) -> pd.DataFrame:
    """Day candles merged into weeks labelled with their Monday."""
    from .marketdata import weekly as merge

    return merge(daily)


def load(kite, symbol: str, tf: str, now: datetime, fetch=None, start: str | None = None,
         raw: bool = False) -> tuple[pd.DataFrame, dict]:
    """Closed candles of ``tf`` for ``symbol`` and where they came from: the broker (Kite) when it is logged in
    and serves them, else Yahoo. ``start`` (a date) reaches further back than the tracker's own window, for the
    study. ``raw``: ``symbol`` is the broker's own EXCHANGE:NAME (a contract), which only the broker serves.
    Raises ``data.NoData`` when neither serves them, with both reasons."""
    spec = TIMEFRAMES[tf]
    base = spec["base"]
    naive = now.replace(tzinfo=None) if getattr(now, "tzinfo", None) else now
    first = start or (naive - timedelta(days=spec["kite_days"])).strftime("%Y-%m-%d")
    end = naive.strftime("%Y-%m-%d")
    broker = getattr(kite, "label", None) or "Kite"
    frame, source, reason = None, None, None
    if kite is not None and getattr(kite, "connected", False):
        try:
            frame = data.kite_range(kite, symbol, base, first, end, raw=raw,
                                    reference=None if raw else (lambda: data.history(symbol, fetch=fetch)))
            source = broker
        except Exception as exc:  # noqa: BLE001 - KiteError, NoData or transport: say why, then try Yahoo
            reason = (f"{broker} needs a login" if getattr(exc, "needs_login", False)
                      else f"{broker} could not serve them: {str(exc)[:160]}")
    else:
        reason = f"{broker} is not logged in"
    if frame is None and raw:
        raise data.NoData(f"{reason}. {symbol} comes from the broker only.")
    if frame is None:
        try:
            frame = data.history(symbol, start=first, fetch=fetch) if base == "1d" else \
                data.candles(symbol, base, fetch=fetch)
        except data.NoData as exc:
            raise data.NoData(f"{reason}; Yahoo: {exc}") from exc
        if base != "1d":
            frame = frame[frame.index >= pd.Timestamp(first)]
        source = "Yahoo"
    if tf == "1w":
        frame = weekly(frame)
    frame = closed(frame, tf, naive)
    if frame.empty:
        raise data.NoData(f"no closed {spec['label'].lower()} candles for {symbol}")
    return frame, {"name": source, "kite_error": reason if source == "Yahoo" else None,
                   "first": frame.index[0].strftime("%Y-%m-%d %H:%M"), "last": frame.index[-1].strftime("%Y-%m-%d %H:%M"),
                   "candles": int(len(frame))}


# -- where a chart stands --------------------------------------------------------------------------------

def _stamp(ts: pd.Timestamp, tf: str) -> str:
    return ts.strftime("%Y-%m-%d") if tf in ("1d", "1w") else ts.strftime("%Y-%m-%d %H:%M")


def event_row(ev: dict, bars: pd.DataFrame, tf: str) -> dict:
    """One break in words and numbers, for the screen and Telegram."""
    at = bars.index[ev["at"]]
    return {"kind": ev["kind"], "dir": ev["dir"], "first": ev["first"], "time": _stamp(at, tf),
            "end": bar_end(pd.DatetimeIndex([at]), tf)[0].strftime("%Y-%m-%d %H:%M"),
            "level": round(ev["level"], 2), "close": round(float(bars["Close"].iloc[ev["at"]]), 2),
            "swing_time": _stamp(bars.index[ev["swing"]], tf), "ago": int(len(bars) - 1 - ev["at"]),
            "text": f"{KIND_WORDS[ev['kind']]} {DIR_WORDS[ev['dir']]}"}


def status(bars: pd.DataFrame, tf: str, params: dict | None = None, recent: int = 5) -> dict:
    """The trend now, the break that set it, the last few breaks and the prices the next ones need."""
    result = analyse(bars, params)
    events = result["events"]
    trend = result["trend"][-1] if len(bars) else None
    setter = next((e for e in reversed(events) if e["dir"] == trend), None) if trend else None
    since_turn = next((e for e in reversed(events) if e["kind"] == "choch" or e["first"]), None)
    lv = result["levels"]

    def level(side: str) -> dict | None:
        x = lv[side]
        if x is None:
            return None
        kind = "bos" if trend in (None, side) else "choch"
        return {"price": round(x["price"], 2), "kind": kind, "since": _stamp(bars.index[x["swing"]], tf),
                "text": f"{KIND_WORDS[kind]} {side} on a close {'above' if side == 'up' else 'below'} {x['price']:,.2f}"}

    return {"tf": tf, "label": TIMEFRAMES[tf]["label"] if tf in TIMEFRAMES else tf, "trend": trend,
            "last": event_row(setter, bars, tf) if setter else None,
            "turn": event_row(since_turn, bars, tf) if since_turn else None,
            "recent": [event_row(e, bars, tf) for e in events[-recent:]][::-1],
            "next_up": level("up"), "next_down": level("down"),
            "close": round(float(bars["Close"].iloc[-1]), 2) if len(bars) else None,
            "as_of": _stamp(bars.index[-1], tf) if len(bars) else None, "candles": int(len(bars))}


def summary(rows: dict[str, dict]) -> str:
    """'Daily: uptrend, 1h: change of character down' from a symbol's timeframes (newest break first when it
    is a change of character, so a turn is not hidden behind the older trend)."""
    parts = []
    for tf in TIMEFRAMES:
        r = rows.get(tf)
        if not r or r.get("error"):
            continue
        name = TIMEFRAMES[tf]["short"]
        last = r.get("last")
        if r["trend"] is None:
            parts.append(f"{name}: no trend yet")
        elif last and last["kind"] == "choch" and last["ago"] <= 3:
            parts.append(f"{name}: change of character {last['dir']}")
        else:
            parts.append(f"{name}: {'uptrend' if r['trend'] == 'up' else 'downtrend'}")
    return ", ".join(parts)


# -- the study: what followed past breaks -----------------------------------------------------------------

HORIZONS = (1, 3, 5, 10, 20)
MIN_CASES = 30
GROUPS = {
    "choch_up": "Change of character up", "choch_down": "Change of character down",
    "bos_up": "Break of structure up", "bos_down": "Break of structure down",
}


def _round(v: float, dp: int) -> float:
    return math.floor(v * 10 ** dp + 0.5) / 10 ** dp


def _verdict(cases: int, days: int, with_pct: float | None, normal_pct: float | None, min_cases: int) -> dict:
    """How the share that went the break's way compares with any day's. Breaks across a list of stocks bunch
    on the same days (a market-wide fall turns many stocks at once), so the test counts distinct days, not
    cases: fewer, but honest."""
    if cases < min_cases or with_pct is None or normal_pct is None or days < 2:
        return {"key": "few", "text": "Too few cases", "z": None}
    p0 = min(max(normal_pct / 100, 0.01), 0.99)
    z = (with_pct / 100 - p0) / math.sqrt(p0 * (1 - p0) / days)
    if z >= 3:
        return {"key": "more", "text": "Went that way more often than normal", "z": _round(z, 2)}
    if z <= -3:
        return {"key": "less", "text": "Went that way less often than normal", "z": _round(z, 2)}
    if z >= 2:
        return {"key": "maybe_more", "text": "A little more often, could be luck", "z": _round(z, 2)}
    if z <= -2:
        return {"key": "maybe_less", "text": "A little less often, could be luck", "z": _round(z, 2)}
    return {"key": "none", "text": "No clear edge", "z": _round(z, 2)}


def _stats(moves: list[float], sign: int, dates: list, failed: list[bool] | None = None) -> dict:
    if not moves:
        return {"cases": 0, "days": 0, "with_pct": None, "up_pct": None, "avg_pct": None, "median_pct": None,
                "worst_pct": None, "best_pct": None, "failed_pct": None}
    m = np.asarray(moves, float)
    out = {"cases": int(len(m)), "days": int(len(set(dates))),
           "with_pct": _round(float(((m * sign) > 0).sum()) / len(m) * 100, 1),
           "up_pct": _round(float((m > 0).sum()) / len(m) * 100, 1),
           "avg_pct": _round(float(m.mean()) * 100, 2), "median_pct": _round(float(np.median(m)) * 100, 2),
           "worst_pct": _round(float(m.min()) * 100, 2), "best_pct": _round(float(m.max()) * 100, 2),
           "failed_pct": None}
    if failed is not None:
        out["failed_pct"] = _round(sum(failed) / len(failed) * 100, 1)
    return out


def study(frames: dict[str, pd.DataFrame], params: dict | None = None, horizons=HORIZONS,
          min_cases: int = MIN_CASES, start: str | None = None) -> dict:
    """What followed each daily break, across ``frames`` (symbol -> day candles).

    A break is known at the close of its day, so each case is bought (or sold) at the **next day's open** and
    measured to the close ``h`` days after the break. "Failed" is a close back through the broken level within
    those days. The normal day is every day measured the same way (next open to the close ``h`` days later).
    Each break is also split by the weekly trend known at the time (from weeks that had closed).
    ``start`` leaves out breaks before that date (the candles before it still warm the swings up).
    """
    horizons = tuple(sorted({int(h) for h in horizons}))
    cut = pd.Timestamp(start) if start else None
    keys = list(GROUPS) + [f"{g}_{w}" for g in ("choch_up", "choch_down") for w in ("with", "against", "none")]
    cases: dict[str, dict[int, dict[str, list]]] = {k: {h: {"m": [], "d": [], "f": []} for h in horizons} for k in keys}
    normal: dict[int, dict[str, list]] = {h: {"m": [], "d": []} for h in horizons}
    seen = dict.fromkeys(keys, 0)
    recent: list[dict] = []
    used = 0
    for symbol, bars in frames.items():
        if len(bars) < 60:
            continue
        used += 1
        result = analyse(bars, params)
        weeks = trend_on(bars.index, "1d", weekly(bars), "1w", params)
        op, cl, n = bars["Open"].to_numpy(float), bars["Close"].to_numpy(float), len(bars)
        days = bars.index
        live = np.ones(n, bool) if cut is None else (days >= cut)
        for h in horizons:
            for t in range(n - h):
                if live[t]:
                    normal[h]["m"].append(cl[t + h] / op[t + 1] - 1)
                    normal[h]["d"].append(days[t])
        for ev in result["events"]:
            t = ev["at"]
            if ev["first"] or not live[t]:
                continue
            key = f"{ev['kind']}_{ev['dir']}"
            sign = 1 if ev["dir"] == "up" else -1
            groups = [key]
            if ev["kind"] == "choch":
                wk = weeks.iloc[t]
                groups.append(f"{key}_{'none' if wk is None else 'with' if wk == ev['dir'] else 'against'}")
            for g in groups:
                seen[g] += 1
            row = {"symbol": symbol, "date": days[t].strftime("%Y-%m-%d"), "kind": ev["kind"], "dir": ev["dir"],
                   "level": round(ev["level"], 2), "close": round(float(cl[t]), 2),
                   "weekly": weeks.iloc[t], "entry": round(float(op[t + 1]), 2) if t + 1 < n else None, "after": {}}
            for h in horizons:
                if t + h >= n:
                    continue
                move = cl[t + h] / op[t + 1] - 1
                back = cl[t + 1:t + h + 1]
                failed = bool((back < ev["level"]).any() if sign > 0 else (back > ev["level"]).any())
                for g in groups:
                    cases[g][h]["m"].append(move)
                    cases[g][h]["d"].append(days[t])
                    cases[g][h]["f"].append(failed)
                row["after"][str(h)] = _round(move * 100, 2)
            recent.append(row)
    base = {str(h): {"up": _stats(normal[h]["m"], 1, normal[h]["d"]), "down": _stats(normal[h]["m"], -1, normal[h]["d"])}
            for h in horizons}
    out_groups = []
    for k in keys:
        direction = "up" if "_up" in k else "down"
        sign = 1 if direction == "up" else -1
        after = {}
        for h in horizons:
            c = cases[k][h]
            s = _stats(c["m"], sign, c["d"], c["f"])
            s["verdict"] = _verdict(s["cases"], s["days"], s["with_pct"], base[str(h)][direction]["with_pct"], min_cases)
            after[str(h)] = s
        parent = k.rsplit("_", 1)[0] if k.count("_") == 2 else None
        name = GROUPS.get(k) or f"{GROUPS[parent]}, weekly trend " + {"with": "the same way", "against": "the other way",
                                                                    "none": "not set"}[k.rsplit("_", 1)[1]]
        out_groups.append({"key": k, "name": name, "dir": direction, "parent": parent, "seen": seen[k], "after": after})
    recent.sort(key=lambda r: r["date"], reverse=True)
    return {"groups": out_groups, "normal": base, "horizons": list(horizons), "stocks": used,
            "recent": recent[:300], "params": clean(params), "min_cases": min_cases,
            "tested": len(keys) * len(horizons)}
