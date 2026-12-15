"""Monte Carlo on a backtest's closed trades: what other orders and mixes of the same trades would have done.

Two kinds of draw, ``runs`` times each, as many trades as the backtest had:

* **Random order** – every trade drawn on its own, at random with repeats (a plain bootstrap). It answers "how much of the
  result is the lucky order of the trades".
* **Losing runs kept** – runs of consecutive trades drawn together (a circular block bootstrap, blocks of about the cube
  root of the trade count, at least 3). Option selling and option buying both lose in clusters (a volatile week hits
  every trade in it), which a plain shuffle breaks up, so it understates the fall. Keeping runs together shows it.

Each draw keeps each trade's rupee result, so it ignores that a strategy may size from its capital; it cannot produce a
loss bigger than the worst trade in the test, so a strategy that never met a crash still looks safe here.
"""
from __future__ import annotations

import numpy as np

RUNS = 1000
FAN_POINTS = 60                 # points along the trade count for the range-of-paths chart
FAN_QUANTILES = (5, 25, 50, 75, 95)


def _block_size(n: int) -> int:
    return max(3, int(round(n ** (1 / 3))))


def _blocks(rng, pnls: np.ndarray, runs: int) -> np.ndarray:
    """Circular block bootstrap: ``runs`` rows of ``len(pnls)`` trades made from runs of consecutive trades."""
    n = len(pnls)
    size = min(_block_size(n), n)
    count = -(-n // size)
    starts = rng.integers(0, n, size=(runs, count))
    index = (starts[:, :, None] + np.arange(size)[None, None, :]) % n
    return pnls[index.reshape(runs, -1)[:, :n]]


def _falls(capital: float, equity: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Deepest fall from a peak of each run, in % of the peak and in rupees."""
    runs = equity.shape[0]
    peaks = np.maximum.accumulate(np.concatenate([np.full((runs, 1), capital), equity], axis=1), axis=1)[:, 1:]
    rupees = (equity - peaks).min(axis=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        share = np.where(peaks > 0, (equity - peaks) / peaks, -1.0).min(axis=1) * 100
    return np.maximum(share, -100.0), rupees


def _longest_losing(draws: np.ndarray) -> np.ndarray:
    """Longest run of losing trades in each row."""
    losing = draws <= 0
    best = np.zeros(draws.shape[0], dtype=int)
    current = np.zeros(draws.shape[0], dtype=int)
    for column in losing.T:
        current = np.where(column, current + 1, 0)
        best = np.maximum(best, current)
    return best


def _pct(values, q) -> float:
    return round(float(np.percentile(values, q)), 2)


def _summary(capital: float, safe_final: float, draws: np.ndarray) -> tuple[dict, np.ndarray]:
    equity = capital + np.cumsum(draws, axis=1)
    share, rupees = _falls(capital, equity)
    finals = equity[:, -1]
    streaks = _longest_losing(draws)
    return {
        "drawdown_pct": {"median": _pct(share, 50), "bad": _pct(share, 5)},      # 5th percentile: 1 run in 20 worse
        "drawdown_rs": {"median": _pct(rupees, 50), "bad": _pct(rupees, 5)},
        "final": {"low": _pct(finals, 5), "median": _pct(finals, 50), "high": _pct(finals, 95)},
        "loss_chance_pct": round(float((finals < capital).mean() * 100), 1),
        "below_safe_pct": round(float((finals < safe_final).mean() * 100), 1),
        "fall_quarter_pct": round(float((share <= -25).mean() * 100), 1),
        "fall_half_pct": round(float((share <= -50).mean() * 100), 1),
        "wiped_pct": round(float((equity.min(axis=1) <= 0).mean() * 100), 1),
        "losing_streak": {"median": int(np.percentile(streaks, 50)), "bad": int(np.ceil(np.percentile(streaks, 95)))},
    }, equity


def simulate(pnls, capital: float, safe_final: float | None = None, runs: int = RUNS, seed: int = 7) -> dict | None:
    """Monte Carlo of the closed trades' rupee results ``pnls`` on ``capital``. ``None`` with fewer than 5 trades."""
    values = np.asarray([float(p) for p in pnls], dtype=float)
    if len(values) < 5 or not capital > 0:
        return None
    safe = capital if safe_final is None else float(safe_final)
    rng = np.random.default_rng(seed)
    shuffled, equity = _summary(capital, safe, rng.choice(values, size=(runs, len(values)), replace=True))
    streaky, _ = _summary(capital, safe, _blocks(rng, values, runs))
    actual = capital + np.cumsum(values)
    n = len(values)
    at = sorted({int(round(i)) for i in np.linspace(0, n, min(FAN_POINTS, n) + 1)})
    start = np.full((runs, 1), capital)
    paths = np.concatenate([start, equity], axis=1)[:, at]
    fan = {"trade": at, "actual": [round(float(v), 2) for v in np.concatenate([[capital], actual])[at]]}
    for q in FAN_QUANTILES:
        fan[f"p{q}"] = [round(float(v), 2) for v in np.percentile(paths, q, axis=0)]
    real_share, real_rupees = _falls(capital, actual[None, :])
    return {
        "runs": runs, "trades": n, "block": min(_block_size(n), n),
        **shuffled,                                                   # random order (kept at the top level as before)
        "streaks": streaky,                                           # losing runs kept together
        "actual": {"drawdown_pct": round(float(real_share[0]), 2), "drawdown_rs": round(float(real_rupees[0]), 2),
                   "losing_streak": int(_longest_losing(values[None, :])[0])},
        "fan": fan,
    }
