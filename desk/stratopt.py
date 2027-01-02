"""Strategy optimizer: about a thousand variations of one strategy (desk/variants.py), and an honest answer to whether
any of them is better.

Trying a thousand variations always finds one that looks good, so the search is built around that:

* The history is split by date. Variations are chosen on the first part. The last part is **locked**: the worker
  processes are never given it. Only the few best open it, once, and nothing is chosen with what it shows.
* A third of the tests is spread evenly over all settings and filters. Part of the rest moves towards the regions where
  results are good and steady. The last part tests the neighbours of the best ones: a variation goes forward only when
  most settings next to it made money too. A lone peak is luck.
* A variation needs ``MIN_TRADES`` trades to be judged, and must make money after every charge.
* How often "the best of these" turns out below average on months it was not chosen on is worked out from all of them
  (``luck.overfitting_score``) and shown as the chance that the best pick is luck.
* Each time the same locked months are opened again they are worth less. The desk counts it and says so.

Every test runs on the backtest's own engines (``backtest.run_strategy``, ``futures.run_futures``) with the charges and
the slippage those use.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import logging
import math
import os
import random
import sys
import time
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path

import numpy as np
import pandas as pd

from . import custom, data, variants
from .backtest import MIN_TRADES, SKIP_CHECKS, BacktestParams, run_strategy
from .luck import overfitting_score
from .risk import ExitRules
from .strategies import STRATEGIES, Strategy
from .variants import Base

logger = logging.getLogger(__name__)

TESTS = (300, 1000, 3000)
LOCKED_PCT = 30.0
LOCKED_MIN_TRADES = 10
MIN_DAYS = 90                        # trading days of candles, both parts together
FINALISTS = 5
STEADY = 0.6                         # share of the neighbours that must also make money
MIN_NEIGHBOURS = 3
BATCH = 32
MAX_FILTERS = 2
HEAT = 5                             # the map around the best variation is at most 5 × 5
DEEPER = 2.0                         # a fall in the locked part this many times the one it was chosen on: failed
OTHER_STOCKS = ("RELIANCE.NS", "HDFCBANK.NS", "ICICIBANK.NS", "INFY.NS", "SBIN.NS", "TCS.NS")
_EMPTY = ("none",)


class Cancelled(Exception):
    """The feature was switched off while it ran."""


# -- the search space ---------------------------------------------------------------------------------------------

def _values(raw, label: str, lo: float, hi: float, whole: bool = False) -> list:
    """``[from, to, step]`` as a list of values."""
    if (not isinstance(raw, (list, tuple)) or len(raw) != 3
            or any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) for x in raw)):
        raise ValueError(f"{label}: enter From, To and Step")
    start, stop, step = (float(x) for x in raw)
    if stop < start:
        raise ValueError(f"{label}: To must be at least From")
    if start < lo or stop > hi:
        raise ValueError(f"{label}: stay between {lo:g} and {hi:g}")
    if stop > start and step <= 0:
        raise ValueError(f"{label}: Step must be above 0")
    count = 1 if stop == start else int(math.floor((stop - start) / step + 1e-9)) + 1
    if count > variants.MAX_VALUES:
        raise ValueError(f"{label}: {count} values is too many. Use a larger step (at most {variants.MAX_VALUES} values).")
    found = [start + i * step for i in range(count)]
    return sorted({int(round(v)) if whole else round(v, 4) for v in found})


def axes_of(base: Base, raw: dict, *, trade_end: str | None) -> list[dict]:
    """What varies: ``{"key", "label", "values"}`` each, in the order the page shows them. ``trade_end``: no new trade
    from this time today (None: day candles or positional, where the time of day is not varied)."""
    out: list[dict] = []
    known = {s.key: s for s in base.settings_cache()}
    chosen = raw.get("settings") or {}
    if not isinstance(chosen, dict):
        raise ValueError("settings must be an object")
    if len(chosen) > variants.MAX_RANGE_SETTINGS:
        raise ValueError(f"Change at most {variants.MAX_RANGE_SETTINGS} of the strategy's settings at once")
    for key, span in chosen.items():
        if key not in known:
            raise ValueError(f"{base.name} has no setting {key!r}. Choose the strategy again.")
        s = known[key]
        out.append({"key": f"set:{key}", "label": s.label, "values": _values(span, s.label, s.lo, s.hi, s.whole)})
    sizes = raw.get("intervals") or []
    if not isinstance(sizes, list) or any(i not in data.INTERVALS for i in sizes):
        raise ValueError("Candle size: choose from the list")
    if sizes:
        sizes = [i for i in data.INTERVALS if i in sizes]
        if ("1d" in sizes) != (base.interval == "1d"):
            raise ValueError("Candle size: day candles and intraday candles cannot be tested together")
        out.append({"key": "interval", "label": "Candle size", "values": sizes})
    if raw.get("stops"):
        out.append({"key": "stop", "label": "Stoploss", "values": _values(raw["stops"], "Stoploss", 0.05, 50)})
    targets = []
    if raw.get("rr"):
        has_stop = bool(raw.get("stops")) or bool(base.stop) or bool(base.plan and base.plan["stop"]["kind"] != "none")
        if not has_stop:
            raise ValueError("Risk:reward needs a stoploss: the target is that many times the stoploss. Tick Stoploss, or "
                             "enter the strategy's own stoploss.")
        targets += [("rr", v) for v in _values(raw["rr"], "Risk:reward", 0.25, 20)]
    if raw.get("targets"):
        targets += [("pct", v) for v in _values(raw["targets"], "Target", 0.05, 50)]
    if raw.get("no_target"):
        targets.insert(0, _EMPTY)
    if targets:
        out.append({"key": "target", "label": "Risk:reward" if raw.get("rr") and not raw.get("targets") else "Target", "values": targets})
    until = raw.get("until") or []
    if until:
        if trade_end is None:
            raise ValueError("The last time to buy can only be changed for intraday trades")
        if not base.spec or not base.room():
            raise ValueError("The last time to buy cannot be changed for this strategy: its rules cannot take another one")
        if not isinstance(until, list) or len(until) > 12:
            raise ValueError("Last time to buy: enter up to 12 times")
        times = sorted({f"{variants.hhmm(str(t)) // 100:02d}:{variants.hhmm(str(t)) % 100:02d}" for t in until})
        if times[0] < "09:30" or times[-1] > trade_end:
            raise ValueError(f"Last time to buy: from 09:30 to {trade_end}, the end of your trade window in Settings")
        out.append({"key": "until", "label": "No new trade from", "values": times})
    return out


def filters_of(base: Base, raw: dict, has_until: bool) -> tuple[list[str], int]:
    """(filters to try, how many at most at once)."""
    chosen = raw.get("filters") or []
    if not isinstance(chosen, list):
        raise ValueError("filters must be a list")
    known = {f["key"]: f for f in base.filters()}
    for key in chosen:
        if key not in known:
            raise ValueError(f"Unknown filter: {key}")
        if known[key]["why_not"]:
            raise ValueError(f"{known[key]['name']}: {known[key]['why_not']}")
    most = raw.get("max_filters", MAX_FILTERS)
    if isinstance(most, bool) or most not in (0, 1, 2):
        raise ValueError("Add at most none, 1 or 2 filters")
    chosen = [k for k in variants.FILTERS if k in chosen]
    most = min(most, len(chosen), base.room() - bool(has_until)) if chosen else 0
    return (chosen if most > 0 else []), max(0, most)


class Space:
    """Every combination. A point is ``(index of each setting's value, filters added)``."""

    def __init__(self, base: Base, axes: list[dict], filters: list[str], most: int):
        self.base, self.axes, self.filters = base, axes, filters
        self.sets = [c for n in range(most + 1) for c in itertools.combinations(filters, n)]
        self.size = math.prod(len(a["values"]) for a in axes) * len(self.sets)

    def variation(self, point: tuple) -> dict:
        v = variants.original(self.base)
        for axis, i in zip(self.axes, point[0], strict=True):
            value = axis["values"][i]
            if axis["key"].startswith("set:"):
                v["set"][axis["key"][4:]] = value
            else:
                v[axis["key"]] = list(value) if axis["key"] == "target" else value
        v["filters"] = list(point[1])
        return v

    def all(self):
        for idx in itertools.product(*(range(len(a["values"])) for a in self.axes)):
            for chosen in self.sets:
                yield (idx, chosen)

    def near(self, point: tuple) -> list[tuple]:
        """The points one step away: one setting moved to its next value, or one filter taken off."""
        idx, chosen = point
        out = []
        for a, axis in enumerate(self.axes):
            for move in (-1, 1):
                i = idx[a] + move
                if 0 <= i < len(axis["values"]) and (axis["key"] != "target"
                                                    or axis["values"][i][0] == axis["values"][idx[a]][0]):
                    out.append(((*idx[:a], i, *idx[a + 1:]), chosen))
        out += [(idx, tuple(f for f in chosen if f != gone)) for gone in chosen]
        return out

    def spread(self, count: int, rng: random.Random) -> list[tuple]:
        """Points spread evenly: every value of every setting, and every filter, comes up about equally often."""
        columns = []
        for axis in self.axes:
            n = len(axis["values"])
            column = [i % n for i in range(count)]
            rng.shuffle(column)
            columns.append(column)
        by_size: dict[int, list] = {}
        for chosen in self.sets:
            by_size.setdefault(len(chosen), []).append(chosen)
        sets = []
        for i in range(count):
            group = by_size[i % len(by_size)]
            sets.append(group[(i // len(by_size)) % len(group)])
        rng.shuffle(sets)
        return [(tuple(c[i] for c in columns), sets[i]) for i in range(count)]

    def move(self, point: tuple, rng: random.Random) -> tuple:
        """A point a step or two from this one."""
        idx, chosen = list(point[0]), point[1]
        for _ in range(rng.choice((1, 1, 2))):
            if self.filters and rng.random() < 0.3:
                same = [s for s in self.sets if len(set(s) ^ set(chosen)) in (1, 2)]
                chosen = rng.choice(same) if same else chosen
            elif self.axes:
                a = rng.randrange(len(self.axes))
                idx[a] = min(len(self.axes[a]["values"]) - 1, max(0, idx[a] + rng.choice((-2, -1, 1, 2))))
        return tuple(idx), chosen


# -- one test (runs in a worker process) --------------------------------------------------------------------------

_JOB: dict = {}


def _start_worker(bars: dict, cfg: dict) -> None:
    with contextlib.suppress(Exception):
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x00004000)   # below normal
        else:
            os.nice(10)                  # live prices and orders go first
    _JOB.update(bars=bars, cfg=cfg, caches={})


def _search_job(builds: list[dict]) -> list[dict]:
    """``builds`` on the part variations are chosen on. Indicators are kept, so the same EMA is worked out once."""
    out = []
    for built in builds:
        interval = built["interval"]
        cache = _JOB["caches"].setdefault(interval, {})
        if len(cache) > 150:
            cache.clear()
        out.append(evaluate(_JOB["bars"][interval], built, _JOB["cfg"], cache=cache))
    return out


def _final_job(bars: pd.DataFrame, built: dict, cfg: dict, cut) -> dict:
    return evaluate(bars, built, cfg, cut=cut)


def _flat_first(raw: np.ndarray) -> np.ndarray:
    """A trade already on when the part starts is not this part's: it counts once the strategy has gone flat."""
    out = raw.copy()
    if len(out) and out[0]:
        changed = np.flatnonzero(out != out[0])
        out[:changed[0] if len(changed) else len(out)] = 0
    return out


def _precomputed(name: str, index, hold, enter=None, two_sided=None) -> Strategy:
    return Strategy("optimizer", name, "", (), lambda bars: pd.Series(hold, index=index), source="custom",
                    entries=None if enter is None else (lambda bars: pd.Series(enter, index=index)))


def evaluate(bars: pd.DataFrame, built: dict, cfg: dict, *, cache: dict | None = None, cut=None) -> dict:
    """One variation's figures on ``bars``. ``cut``: trade only from this date; candles before it settle the averages."""
    cache = {} if cache is None else cache
    token = SKIP_CHECKS.set(True)
    try:
        return _evaluate(bars, built, cfg, cache, cut)
    except ValueError as exc:
        return {"error": str(exc), "trades": 0, "ret": 0.0, "before": 0.0, "sharpe": None, "fall": 0.0, "win": None,
                "pf": None, "charges": 0.0, "days": None}
    finally:
        SKIP_CHECKS.reset(token)


def _evaluate(bars, built, cfg, cache, cut) -> dict:
    spec, intraday = built["spec"], built["interval"] != "1d"
    exits = ExitRules(unit="pct", stop_loss=built["stop"], target=built["target"])
    own_plan = bool(spec and spec.get("plan"))
    first = 0 if cut is None else int(np.searchsorted(bars.index, pd.Timestamp(cut)))
    shown = bars if first == 0 else bars.iloc[first:]
    if cfg["kind"] == "futures":
        if spec:
            signal = custom.positions(spec, bars, cache)
            if cfg["direction"] == "both":
                signal = signal - custom.short_positions(spec, bars, cache)
        else:
            signal = STRATEGIES[built["key"]].signal(bars, built["params"])
        two_sided = bool(spec) or bool(signal.attrs.get("two_sided"))
        raw = signal.to_numpy(int)[first:]
        signal = pd.Series(_flat_first(raw) if first else raw, index=shown.index)
        if two_sided:
            signal.attrs["two_sided"] = True
        from .futures import run_futures
        result = run_futures(shown, signal, stop_pct=built["stop"], target_pct=built["target"], direction=cfg["direction"],
                             intraday=intraday, holidays=frozenset(cfg["holidays"]), **cfg["futures"])
    else:
        params = BacktestParams(**{**cfg["stock"], "intraday": intraday}, exits=ExitRules() if own_plan else exits)
        if own_plan:
            strategy = custom.as_strategy("optimizer", spec)
            result = run_strategy(bars, strategy, {}, params, trade_from=cut)
        else:
            if spec:
                hold = custom.positions(spec, bars, cache).to_numpy(int)[first:]
                enter = custom._passes(spec["entry"], bars, cache).to_numpy(bool)[first:]
            else:
                hold, enter = STRATEGIES[built["key"]].positions(bars, built["params"]).to_numpy(int)[first:], None
            hold = _flat_first(hold) if first else hold
            result = run_strategy(shown, _precomputed(built["key"], shown.index, hold, enter), {}, params)
    m = result["metrics"]
    capital = result["params"]["capital"]
    values = np.array([v for _, v in result["equity"]], dtype=float)
    daily = np.diff(np.r_[capital, values]) / np.r_[capital, values[:-1]]
    return {"trades": m["trades"] + m["open_trades"], "ret": float(m["total_return_pct"]),
            "before": round(float(m["total_return_pct"]) + float(m["total_charges"]) / capital * 100, 2),
            "sharpe": None if m.get("sharpe") is None else float(m["sharpe"]), "fall": float(m["max_drawdown_pct"]),
            "win": m["win_rate_pct"], "pf": m["profit_factor"], "charges": float(m["total_charges"]),
            "days": ([d for d, _ in result["equity"]], daily.astype(np.float32))}


# -- the search ---------------------------------------------------------------------------------------------------

def _rank(row: dict) -> float:
    """Return for the ups and downs taken, held back when there are too few trades to say."""
    value = row["sharpe"] if row["sharpe"] is not None and math.isfinite(row["sharpe"]) else -99.0
    return value if row["trades"] >= MIN_TRADES else -99.0 + row["trades"] / MIN_TRADES


class Search:
    def __init__(self, base: Base, space: Space, bars: dict[str, pd.DataFrame], cut: pd.Timestamp, cfg: dict, *,
                 tests: int, workers: int = 1, log: Callable = lambda m: None, progress: Callable = lambda p: None,
                 stopped: Callable = lambda: False, cancelled: Callable = lambda: False, blocked: Callable = lambda: False,
                 seed: int = 7):
        self.base, self.space, self.bars, self.cut, self.cfg = base, space, bars, cut, cfg
        self.tests, self.workers, self.log, self.progress = tests, workers, log, progress
        self.stopped, self.cancelled, self.blocked = stopped, cancelled, blocked
        self.rng = random.Random(seed)
        self.rows: dict[tuple, dict] = {}
        self.skipped: set[tuple] = set()            # numbers that do not go together
        self.even: list[tuple] = []                 # the evenly spread tests: what helps is read from these
        self.seeing = {k: b[b.index < cut] for k, b in bars.items()}
        self.pool: ProcessPoolExecutor | None = None
        self.began = time.monotonic()
        self.waited = 0.0
        self.total = min(tests, space.size)
        self.now = ""
        self.finishing = False                      # stopped by the user: only what the results need is still run

    # running
    def _open_pool(self) -> None:
        if self.workers > 1:
            import multiprocessing
            self.pool = ProcessPoolExecutor(max_workers=self.workers, mp_context=multiprocessing.get_context("spawn"),
                                            initializer=_start_worker, initargs=(self.seeing, self.cfg))

    def _each(self, fn, jobs: list[tuple]) -> list:
        """``fn(*job)`` for each job, in the workers; in this process when they cannot be started."""
        if self.pool is not None:
            try:
                return [f.result() for f in [self.pool.submit(fn, *job) for job in jobs]]
            except BrokenProcessPool:
                logger.warning("optimizer worker processes failed; continuing in one process", exc_info=True)
                self.log("Worker processes failed; continuing in one process (slower).")
                self.pool.shutdown(wait=False, cancel_futures=True)
                self.pool = None
        if fn is _search_job and _JOB.get("bars") is not self.seeing:
            _JOB.update(bars=self.seeing, cfg=self.cfg, caches={})
        return [fn(*job) for job in jobs]

    def _wait_turn(self) -> None:
        """Hold while the market is open and a live algo runs; give up at once when the feature is switched off."""
        if self.cancelled():
            raise Cancelled("The strategy optimizer was switched off in Settings → Features.")
        began, told = time.monotonic(), False
        while self.blocked() and not self.stopped():
            if self.cancelled():
                raise Cancelled("The strategy optimizer was switched off in Settings → Features.")
            if not told:
                self.log("Paused: the market is open and a live algo is running. It goes on by itself afterwards.")
                told = True
            self.report(paused=True)
            time.sleep(2)
        self.waited += time.monotonic() - began if told else 0.0

    def report(self, paused: bool = False) -> None:
        rows = self.rows.values()
        done = len(self.rows)
        spent = time.monotonic() - self.began - self.waited
        enough = [r for r in rows if r["trades"] >= MIN_TRADES]
        self.progress({"done": done, "total": self.total, "now": self.now, "paused": paused, "enough": len(enough),
                       "profitable": sum(1 for r in enough if r["ret"] > 0),
                       "seconds_left": round(spent / done * max(0, self.total - done)) if done and spent > 1 else None})

    def test(self, points: list[tuple]) -> int:
        """Run the new ones among ``points``; how many were run."""
        ran = 0
        found_new: dict[tuple, dict] = {}
        for p in points:
            if p in self.rows or p in self.skipped or p in found_new:
                continue
            built = variants.build(self.base, self.space.variation(p))
            if built is None:
                self.skipped.add(p)
            else:
                found_new[p] = built
        fresh = list(found_new.items())
        for at in range(0, len(fresh), BATCH):
            self._wait_turn()
            if self.stopped() and not self.finishing:
                break
            part = fresh[at:at + BATCH][:max(0, self.total - len(self.rows))]
            if not part:
                break
            self.now = ", ".join(variants.text(self.base, self.space.variation(part[0][0])))
            self.report()
            size = max(1, math.ceil(len(part) / (self.workers * 2)))
            chunks = [part[i:i + size] for i in range(0, len(part), size)]
            for chunk, found in zip(chunks, self._each(_search_job, [([b for _, b in c],) for c in chunks]), strict=True):
                for (p, _), row in zip(chunk, found, strict=True):
                    self.rows[p] = row
                    ran += 1
            self.report()
        return ran

    # choosing
    def smooth(self, point: tuple) -> float:
        """Its own score and its neighbours', half each: a steady region beats a lone peak."""
        own = _rank(self.rows[point])
        near = [_rank(self.rows[p]) for p in self.space.near(point) if p in self.rows]
        return own if not near else (own + sum(near) / len(near)) / 2

    def steady(self, point: tuple) -> dict:
        near = [self.rows[p] for p in self.space.near(point) if p in self.rows and not self.rows[p].get("error")]
        good = sum(1 for r in near if r["ret"] > 0)
        return {"good": good, "of": len(near), "ok": len(near) >= MIN_NEIGHBOURS and good / len(near) >= STEADY}

    def can_go_on(self, row: dict) -> bool:
        return row["trades"] >= MIN_TRADES and row["ret"] > 0

    def room(self) -> int:
        return self.total - len(self.rows)

    def run(self) -> None:
        if self.space.size <= self.tests:
            self.log(f"Testing all {self.space.size:,} variations")
            self.test(list(self.space.all()))
            self.even = list(self.rows)
            self.total = len(self.rows)
            return
        last = max(40, self.tests // 5)                   # for the neighbours of the best ones
        self.log(f"Spreading {self.tests // 3:,} tests evenly over {self.space.size:,} possible variations")
        while len(self.rows) < self.tests // 3 and not self.stopped():
            ran = self.test(self.space.spread(self.tests // 3 - len(self.rows), self.rng))
            if not ran:
                break
        self.even = list(self.rows)
        self.log("Moving closer to where results are good and steady")
        self._closer(self.tests - last)
        self.log("Testing the settings next to the best ones")
        self._neighbours(self.tests)
        self._closer(self.tests)

    def _closer(self, until: int) -> None:
        dry = 0
        while len(self.rows) < until and dry < 20 and not self.stopped():
            best = sorted(self.rows, key=self.smooth, reverse=True)[:25]
            batch: dict[tuple, None] = {}
            for _ in range(BATCH * 6):
                if len(batch) >= min(BATCH, until - len(self.rows)):
                    break
                p = self.space.move(best[min(int(self.rng.expovariate(1 / 6)), len(best) - 1)], self.rng)
                if p not in self.rows and p not in self.skipped:
                    batch[p] = None
            if len(batch) < BATCH // 4:
                for p in self.space.spread(BATCH, self.rng):
                    batch[p] = None
            dry = 0 if self.test(list(batch)[:max(0, until - len(self.rows))]) else dry + 1

    def _neighbours(self, until: int, most: int = 60) -> None:
        done: set[tuple] = set()
        for _ in range(most):
            if len(self.rows) >= until or (self.stopped() and not self.finishing):
                return
            able = [p for p, r in self.rows.items() if p not in done and self.can_go_on(r)]
            if not able:
                return
            best = max(able, key=self.smooth)
            done.add(best)
            self.test(self.space.near(best)[:max(0, until - len(self.rows))])

    def finalists(self) -> list[tuple]:
        out: list[tuple] = []
        for p in sorted((p for p, r in self.rows.items() if self.can_go_on(r) and self.steady(p)["ok"]),
                        key=self.smooth, reverse=True):
            if not any(p in self.space.near(q) for q in out):
                out.append(p)
            if len(out) == FINALISTS:
                break
        return out

    def map_around(self, point: tuple) -> dict | None:
        """Two settings around ``point``, everything else as it has it: its strategy number and its stoploss when both
        vary, else the two with the most values."""
        axes = [(i, a) for i, a in enumerate(self.space.axes) if len(a["values"]) > 1 and a["key"] != "interval"]
        if len(axes) < 2:
            return None
        order = sorted(axes, key=lambda x: (not x[1]["key"].startswith("set:"), x[1]["key"] != "stop", -len(x[1]["values"])))
        first = order[0]
        second = next((x for x in order[1:] if x[1]["key"] == "stop"), order[1])

        def window(i, axis):
            n, at = len(axis["values"]), point[0][i]
            low = max(0, min(at - HEAT // 2, n - HEAT))
            return list(range(low, min(n, low + HEAT)))

        rows, columns = window(*second), window(*first)

        def at(r, c):
            idx = list(point[0])
            idx[second[0]], idx[first[0]] = r, c
            return tuple(idx), point[1]

        if self.space.size > self.tests:                  # the map is on top of the number asked for
            self.total = max(self.total, len(self.rows) + HEAT * HEAT)
        if not self.stopped():
            self.test([at(r, c) for r in rows for c in columns])
        cells = [[(lambda row: None if row is None or row.get("error") else round(row["ret"], 1))(self.rows.get(at(r, c)))
                  for c in columns] for r in rows]
        return {"x": {"label": first[1]["label"], "values": [value_text(first[1], c) for c in columns]},
                "y": {"label": second[1]["label"], "values": [value_text(second[1], r) for r in rows]},
                "cells": cells, "at": [rows.index(point[0][second[0]]), columns.index(point[0][first[0]])]}


def value_text(axis: dict, i: int) -> str:
    value = axis["values"][i]
    if axis["key"] == "stop":
        return f"{value:g}%"
    if axis["key"] == "target":
        return "None" if value[0] == "none" else variants.rr_text(value[1]) if value[0] == "rr" else f"{value[1]:g}%"
    if axis["key"] == "interval":
        return data.INTERVALS[value]["label"]
    return value if isinstance(value, str) else f"{value:g}"


# -- what it means ------------------------------------------------------------------------------------------------

def effects(search: Search) -> list[dict]:
    """The average change in return (in points of %) that came with each filter and each value, on the evenly spread
    tests only: the rest were aimed at good regions, so their averages would flatter whatever was there."""
    rows = [(p, search.rows[p]) for p in search.even if p in search.rows and not search.rows[p].get("error")]
    if len(rows) < 30:
        return []
    out = []
    for key in search.space.filters:
        a = [r["ret"] for p, r in rows if key in p[1]]
        b = [r["ret"] for p, r in rows if key not in p[1]]
        if len(a) >= 8 and len(b) >= 8:
            out.append({"label": f"+ {variants.FILTERS[key][0]}", "points": round(float(np.mean(a) - np.mean(b)), 1), "tests": len(a)})
    for n, axis in enumerate(search.space.axes):
        if len(axis["values"]) < 2:
            continue
        # Many values are read as thirds of the range: one value alone has too few tests.
        size = len(axis["values"])
        parts = [[i] for i in range(size)] if size <= 4 or axis["key"] == "target" else [list(x) for x in np.array_split(np.arange(size), 3)]
        for part in parts:
            a = [r["ret"] for p, r in rows if p[0][n] in part]
            b = [r["ret"] for p, r in rows if p[0][n] not in part]
            if len(a) >= 8 and len(b) >= 8:
                name = value_text(axis, int(part[0])) + ("" if len(part) == 1 else f" to {value_text(axis, int(part[-1]))}")
                out.append({"label": f"{axis['label']} {name}", "points": round(float(np.mean(a) - np.mean(b)), 1), "tests": len(a)})
    out.sort(key=lambda x: -x["points"])
    return out if len(out) <= 10 else out[:5] + out[-5:]


def histogram(values: list[float], bins: int = 20) -> dict | None:
    if len(values) < 10:
        return None
    lo, hi = (float(x) for x in np.percentile(values, [1, 99]))
    lo, hi = min(lo, 0.0), max(hi, 0.0)
    size = _round_up((hi - lo) / bins)
    lo, hi = math.floor(lo / size) * size, math.ceil(hi / size) * size
    if hi <= lo:
        hi = lo + size
    edges = np.arange(lo, hi + size / 2, size)
    counts, _ = np.histogram(np.clip(values, lo, hi - size * 1e-6), bins=edges)
    return {"from": round(lo, 4), "step": size, "counts": [int(c) for c in counts]}


def _round_up(x: float) -> float:
    x = max(x, 0.01)
    base = 10 ** math.floor(math.log10(x))
    return round(next(m * base for m in (1, 2, 2.5, 5, 10) if m * base >= x * 0.999), 6)


def luck_of(search: Search) -> dict | None:
    points = [p for p, r in search.rows.items() if r["trades"] >= MIN_TRADES and r["days"]]
    if len(points) > 400:
        even = set(search.even)
        points = [p for p in points if p in even][:300] + sorted((p for p in points if p not in even), key=lambda p: -_rank(search.rows[p]))[:100]
    if len(points) < 10:
        return None
    frame = pd.DataFrame({i: pd.Series(search.rows[p]["days"][1], index=search.rows[p]["days"][0]) for i, p in enumerate(points)})
    return overfitting_score(frame.sort_index())


def judge(chosen_on: dict, locked: dict, safe_pct: float = 0.0) -> tuple[bool, str]:
    """``safe_pct``: what a fixed deposit pays a year."""
    if locked.get("error"):
        return False, f"Could not be tested on the locked months: {locked['error']}"
    if locked["trades"] < LOCKED_MIN_TRADES:
        return False, f"Only {locked['trades']} trades in the locked months, too few to judge"
    if locked["ret"] <= 0:
        return False, "Lost money in the locked months"
    if abs(locked["fall"]) > max(5.0, DEEPER * abs(chosen_on["fall"])):
        return False, f"Fell {abs(locked['fall']):.1f}% in the locked months, more than {DEEPER:g} times the fall it was chosen on"
    years = (pd.Timestamp(locked["days"][0][-1]) - pd.Timestamp(locked["days"][0][0])).days / 365.25 if locked.get("days") else 0
    if locked["ret"] < safe_pct * years:
        return True, "Made money in the locked months too, but less than a fixed deposit would have"
    return True, "Made money in the locked months too"


def why_nothing(search: Search, ran: list[dict]) -> dict:
    """In plain words, where the variations stopped and what could be tried."""
    rows = [r for r in search.rows.values() if not r.get("error")]
    enough = [r for r in rows if r["trades"] >= MIN_TRADES]
    good = [r for r in enough if r["ret"] > 0]
    capital = search.cfg["capital"]
    reasons, ideas = [], []
    if not enough:
        most = max((r["trades"] for r in rows), default=0)
        reasons.append(f"No variation made {MIN_TRADES} trades. The most was {most}.")
        ideas.append("Use a longer history or smaller candles, so there are enough trades to judge.")
    else:
        before = sum(1 for r in enough if r["before"] > 0)
        cost = float(np.median([r["charges"] for r in enough])) / capital * 100
        if not good:
            reasons.append(f"Before charges, {before:,} of {len(enough):,} made money. After charges, none did.")
        reasons.append(f"Charges alone took {cost:.1f}% of the capital in a typical variation "
                       f"({float(np.median([r['trades'] for r in enough])):,.0f} trades).")
        if before > len(enough) * 0.2 and len(good) < before / 2:
            ideas.append("Trade less often: try bigger candles, or a wider stoploss and target. Charges are eating the profit.")
        if before <= len(enough) * 0.2:
            ideas.append("Change the idea itself. Most variations lost money even before charges, so better settings will not fix it.")
        if good and not ran:
            reasons.append(f"{len(good):,} made money, but not together with most of the settings next to them. That is how luck looks.")
            ideas.append("Use a longer history: a real edge shows in a whole region of settings.")
    for x in ran:
        reasons.append(f"{x['name']}: {x['why'][:1].lower()}{x['why'][1:]}.")
    if search.cfg["kind"] == "stock":
        ideas.append("Try the same strategy on index futures, where charges are a smaller part of each trade.")
    return {"reasons": reasons, "ideas": ideas}


def _public(row: dict) -> dict:
    return {k: (round(v, 2) if isinstance(v, float) else v) for k, v in row.items() if k not in ("days",)}


def optimise(base: Base, space: Space, bars: dict[str, pd.DataFrame], cut, cfg: dict, *, tests: int,
             others: dict[str, Callable] | None = None, on_open: Callable = lambda: None, **run) -> dict:
    """The whole run. ``others``: name -> callable(interval) giving another stock's candles. ``on_open`` is called just
    before the locked part is opened, and not at all when nothing was good enough to open it."""
    search = Search(base, space, bars, pd.Timestamp(cut), cfg, tests=tests, **run)
    began = time.monotonic()
    search._open_pool()
    try:
        search.run()
        early = search.stopped()
        if early:
            search.log("Stopped. Checking the settings next to the best ones, then showing the results so far.")
            search.finishing = True
            search.total = min(space.size, len(search.rows) + 2 * BATCH)
            search._neighbours(search.total, most=8)
        if not search.rows:
            raise ValueError("No variation was tested. Nothing to show.")
        picks = search.finalists()
        around = search.map_around(picks[0]) if picks else None
        cut = pd.Timestamp(cut)
        finals, original = [], None
        first = variants.build(base, variants.original(base))
        jobs = [(search.seeing[base.interval], first, cfg, None)] if first else []
        if picks:
            on_open()
            search.log(f"Opening the locked months for the best {len(picks)}")
            if first:
                jobs.append((bars[base.interval], first, cfg, cut))
            builds = [variants.build(base, space.variation(p)) for p in picks]
            jobs += [(bars[b["interval"]], b, cfg, cut) for b in builds]
        found = search._each(_final_job, jobs)
        if first:
            original = {"text": variants.text(base, variants.original(base)), "chosen": _public(found[0]),
                        "locked": _public(found[1]) if picks else None}
            found = found[2:] if picks else found[1:]
        for n, (p, row) in enumerate(zip(picks, found, strict=False)):
            ok, why = judge(search.rows[p], row, cfg.get("safe_pct", 0.0))
            v = space.variation(p)
            finals.append({"name": f"Variation {'ABCDE'[n]}", "text": variants.text(base, v), "passed": ok, "why": why,
                           "chosen": _public(search.rows[p]), "locked": _public(row), "steady": search.steady(p),
                           "others": [], "build": variants.build(base, v)})
        if finals and others and not search.stopped():
            search.now = "The best ones on other instruments"
            search.log(f"Checking the best {len(finals)} on {len(others)} others")
            search.report()
            _check_others(search, finals, others, cfg)
    finally:
        if search.pool is not None:
            search.pool.shutdown(wait=False, cancel_futures=True)
        _JOB.clear()
    finals.sort(key=lambda f: not f["passed"])
    rows = search.rows
    enough = [r for r in rows.values() if r["trades"] >= MIN_TRADES]
    passed = sum(1 for f in finals if f["passed"])
    steady = sum(1 for p, r in rows.items() if search.can_go_on(r) and search.steady(p)["ok"])
    out = {
        "strategy": base.name, "words": base.words(), "tested": len(rows), "possible": space.size, "stopped_early": early,
        "seconds": round(time.monotonic() - began), "min_trades": MIN_TRADES,
        "period": {"from": min(b.index[0] for b in bars.values()).strftime("%Y-%m-%d"), "cut": cut.strftime("%Y-%m-%d") if hasattr(cut, "strftime") else str(cut),
                   "to": max(b.index[-1] for b in bars.values()).strftime("%Y-%m-%d")},
        "funnel": {"tested": len(rows), "enough": len(enough), "profitable": sum(1 for r in enough if r["ret"] > 0),
                   "steady": steady, "opened": len(finals), "passed": passed},
        "finals": finals, "passed": passed, "original": original, "map": around,
        "histogram": histogram([r["ret"] for r in enough]), "effects": effects(search), "luck": luck_of(search),
        "nothing": None if passed else why_nothing(search, finals),
        "changed": [{"label": a["label"], "values": [value_text(a, i) for i in range(len(a["values"]))]} for a in space.axes],
        "filters": [variants.FILTERS[f][0] for f in space.filters],
        "rows": [{"text": variants.text(base, space.variation(p)), **_public(r)}
                 for p, r in sorted(rows.items(), key=lambda x: -_rank(x[1]))],
    }
    return out


def _check_others(search: Search, finals: list[dict], others: dict[str, Callable], cfg: dict) -> None:
    for name, load in others.items():
        if search.stopped():
            return
        search._wait_turn()
        jobs, who = [], []
        for f in finals:
            try:
                frame = load(f["build"]["interval"])
            except Exception as exc:  # noqa: BLE001 - one stock without candles does not end the run
                search.log(f"{name}: no candles ({str(exc)[:120]})")
                break
            one = {**cfg, **({"futures": {**cfg["futures"], **frame[1]}} if cfg["kind"] == "futures" else {})}
            jobs.append((frame[0], f["build"], one, None))
            who.append(f)
        for f, row in zip(who, search._each(_final_job, jobs), strict=True):
            if not row.get("error") and row["trades"]:
                f["others"].append({"name": name, "ret": round(row["ret"], 2), "trades": row["trades"]})


def split(bars: dict[str, pd.DataFrame], locked_pct: float = LOCKED_PCT) -> tuple[dict[str, pd.DataFrame], pd.Timestamp]:
    """The candle sizes cut to the same dates, and the first day of the locked part."""
    first, last = max(b.index[0].normalize() for b in bars.values()), min(b.index[-1].normalize() for b in bars.values())
    bars = {k: b[(b.index >= first) & (b.index < last + pd.Timedelta(days=1))] for k, b in bars.items()}
    days = sorted(set.intersection(*(set(b.index.normalize()) for b in bars.values())))
    if len(days) < MIN_DAYS:
        raise ValueError(f"Only {len(days)} trading days of candles were found; the optimizer needs at least {MIN_DAYS}, and a "
                         f"year or more to say anything. Free prices go back only about 60 days on small candles: log in "
                         f"to your broker, choose bigger candles, or a longer history.")
    return bars, days[int(round(len(days) * (1 - locked_pct / 100)))]


# -- how often the same locked months have been opened ------------------------------------------------------------

def opened_before(path: Path, instrument: str, cut: str, end: str) -> list[dict]:
    """Earlier runs on ``instrument`` whose locked months share at least half of these."""
    a, b = pd.Timestamp(cut), pd.Timestamp(end)
    out = []
    for run in _history(path):
        with contextlib.suppress(Exception):
            shared = (min(b, pd.Timestamp(run["end"])) - max(a, pd.Timestamp(run["cut"]))).days
            if run["instrument"] == instrument and shared >= 0.5 * max(1, (b - a).days):
                out.append(run)
    return out


def remember_opening(path: Path, instrument: str, cut: str, end: str, strategy: str, at: str) -> None:
    runs = [*_history(path), {"instrument": instrument, "cut": cut, "end": end, "strategy": strategy, "at": at}][-500:]
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(runs), encoding="utf-8")
    temp.replace(path)


def _history(path: Path) -> list[dict]:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        return found if isinstance(found, list) else []
    except (OSError, ValueError):
        return []


__all__ = ["optimise", "Space", "axes_of", "filters_of", "split", "opened_before", "remember_opening"]
