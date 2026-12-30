"""Backtest a crypto algo on Delta Exchange India candles, trading exactly as ``deltaalgo.DeltaAlgos`` does.

Same rules as the live algo: entries only on the candle where the signal changes, at that candle's close; an exit or
opposite signal closes at the close; Buy only / Sell only / Both; contracts from the rupee budget, leverage and Delta's
rupee rate; stoploss and target as % of the entry price, checked on each later candle's high and low (both inside
one candle counts as the stoploss, the worse case; a candle that opens beyond a level fills at its open); the daily
loss limit per IST calendar day; Delta's taker fee plus 18% GST on every fill. Funding is not included.
"""
from __future__ import annotations

import math

import pandas as pd

from . import montecarlo
from .backtest import MIN_TRADES, MIN_YEARS, BacktestParams, _curve_stats
from .deltaalgo import GST, _sign, _wanted

WARMUP_BARS = 300


def run(bars: pd.DataFrame, held: pd.Series, cfg: dict, product: dict, rate: float, start: pd.Timestamp) -> dict:
    """``bars`` IST-indexed OHLC (warm-up included), ``held`` the strategy's 0/1 per bar, ``cfg`` the algo's
    settings (direction, budget, leverage, stop_loss_pct, target_pct, day_loss_limit)."""
    cv, fee_rate = product["contract_value"], product["taker_fee"] * (1 + GST)
    leverage = min(cfg["leverage"], product.get("max_leverage") or cfg["leverage"])
    stop_pct, target_pct, limit = cfg["stop_loss_pct"], cfg["target_pct"], cfg.get("day_loss_limit") or 0
    o, h, low, c = (bars[k].to_numpy(float) for k in ("Open", "High", "Low", "Close"))
    two_sided = bool(held.attrs.get("two_sided"))       # the strategy's own Sell-short rules decide the shorts
    sig = held.reindex(bars.index).fillna(0).astype(int).to_numpy()
    idx = bars.index
    pos, entry, entry_at, entry_fee, stop, target = 0, 0.0, None, 0.0, None, None
    trades, equity, booked = [], [], 0.0
    day, day_usd, stopped_day = None, 0.0, None
    skipped_small = 0

    def close_at(i: int, price: float, why: str) -> None:
        nonlocal pos, booked, day_usd
        n, side = abs(pos), _sign(pos)
        fee = n * cv * price * fee_rate
        gross = (price - entry) * side * n * cv
        booked += gross - fee
        day_usd += gross - fee
        trades.append({"side": "Long" if side > 0 else "Short", "contracts": n, "entry": entry, "exit": price,
                       "opened": entry_at, "closed": idx[i].strftime("%Y-%m-%d %H:%M"),
                       "pnl_inr": round((gross - fee - entry_fee) * rate, 2), "reason": why})
        pos = 0

    first = max(1, int(idx.searchsorted(start)))
    for i in range(first, len(idx)):
        today = idx[i].strftime("%Y-%m-%d")
        if today != day:
            day, day_usd = today, 0.0
        # Stoploss and target inside this candle (the position was opened at an earlier close).
        if pos:
            side = _sign(pos)
            if stop is not None and (low[i] - stop if side > 0 else stop - h[i]) <= 0:
                close_at(i, o[i] if (o[i] - stop) * side <= 0 else stop, "stoploss")
            elif target is not None and (h[i] - target if side > 0 else target - low[i]) >= 0:
                close_at(i, o[i] if (o[i] - target) * side >= 0 else target, "target")
        if limit and day_usd * rate <= -limit and stopped_day != today:
            stopped_day = today
            if pos:
                close_at(i, c[i], "daily loss limit")
        want = _wanted(cfg["direction"], int(sig[i]), two_sided)
        if pos and want != _sign(pos):
            close_at(i, c[i], "signal")
        fresh = sig[i] != sig[i - 1]
        if want and not pos and fresh and stopped_day != today:
            n = int(math.floor(cfg["budget"] / rate * leverage / (cv * c[i]) + 1e-9))
            if n < 1:
                skipped_small += 1
            else:
                pos, entry, entry_at = want * n, c[i], idx[i].strftime("%Y-%m-%d %H:%M")
                entry_fee = n * cv * entry * fee_rate
                booked -= entry_fee
                day_usd -= entry_fee
                stop = entry * (1 - want * stop_pct / 100) if stop_pct else None
                target = entry * (1 + want * target_pct / 100) if target_pct else None
        open_usd = (c[i] - entry) * _sign(pos) * abs(pos) * cv if pos else 0.0
        equity.append((idx[i], (booked + open_usd) * rate))
    if pos:
        close_at(len(idx) - 1, c[-1], "end of test")
        equity[-1] = (idx[-1], booked * rate)
    return _report(trades, equity, cfg, rate, skipped_small)


def _report(trades: list[dict], equity: list, cfg: dict, rate: float, skipped: int) -> dict:
    curve = pd.Series([v for _, v in equity], index=[t for t, _ in equity], dtype=float)
    drawdown = float((curve - curve.cummax()).min()) if len(curve) else 0.0
    wins = [t for t in trades if t["pnl_inr"] > 0]
    total = round(sum(t["pnl_inr"] for t in trades), 2)
    step = max(1, len(curve) // 600)
    # The account at the end of each day, on the budget: crypto trades every day, so a year is 365 of them.
    value = pd.concat([pd.Series([0.0], index=[curve.index[0].normalize() - pd.Timedelta(days=1)]),
                       curve.groupby(curve.index.normalize()).last()]) + cfg["budget"] if len(curve) else None
    stats = _curve_stats(value, BacktestParams(capital=cfg["budget"], risk_free_rate_pct=cfg.get("risk_free_rate_pct", 6.5)),
                         365) if value is not None else {}
    years = (value.index[-1] - value.index[0]).days / 365.25 if value is not None else 0.0
    return {"trades": trades[-500:], "count": len(trades), "wins": len(wins),
            "win_rate": round(100 * len(wins) / len(trades), 1) if trades else 0.0, "total_inr": total,
            "return_pct": round(100 * total / cfg["budget"], 1), "max_drawdown_inr": round(drawdown, 2),
            "best_inr": max((t["pnl_inr"] for t in trades), default=0.0),
            "worst_inr": min((t["pnl_inr"] for t in trades), default=0.0),
            "equity": [{"time": int(pd.Timestamp(t).value // 1_000_000_000), "value": round(float(v), 2)}
                       for t, v in curve.iloc[::step].items()],
            **{k: stats.get(k) for k in ("sharpe", "calmar", "cagr_pct", "max_drawdown_pct")},
            "few_trades": len(trades) < MIN_TRADES, "short_period": years < MIN_YEARS, "months": round(years * 12, 1),
            "skipped_small": skipped, "rate": rate,
            "monte_carlo": montecarlo.simulate([t["pnl_inr"] for t in trades], cfg["budget"])}
