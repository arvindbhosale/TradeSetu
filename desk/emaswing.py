"""EMA swing with trailing stoploss: an index futures strategy on 15-minute candles, held overnight.

The rules (a Sell short is the mirror image):

1. **Buy** when, on a finished candle, EMA 8 > EMA 9 > EMA 20 > EMA 21, the close is above EMA 200 and RSI(14) is above
   60, and one candle earlier not all of that was true. Never while a buy is already open.
2. **Stoploss** at the lower Bollinger band of the signal candle (1 deviation around the 21 EMA), fixed for the trade.
   It works as soon as the price touches it.
3. **Target** ``rr`` (6) times the risk, the distance from the signal candle's close to the stoploss, also on touch.
4. **Trailing stoploss**: a candle closes with EMA 8 on the other side of EMA 20. Only finished candles count.

``walk`` reads the candles once and is shared by the futures backtest (``futures.run_futures``) and the futures algo
(``fnoalgo``), so both see the same signals, stoploss and target. It holds the trade from the signal candle's close, as
the chart script does. Nobody can trade at a price that is already the close, so the backtest and the algo enter at the
next candle's open; the stoploss and target prices stay those of the signal candle.

The dead last candle: from 3 August to 4 December 2026 NSE stopped continuous trading at 15:15 for its closing auction,
and from 7 December it runs to 15:30 again. In that period a feed may still send a 15:15 candle, whose price stands still
until the auction's result. Charts leave it out. It is left out of the averages here too, or the EMA, RSI and bands
drift away from the chart's.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

NAME = "EMA swing with trailing stoploss"
KEY = "ema_swing"
AUCTION_FROM, AUCTION_TO = pd.Timestamp("2026-08-03"), pd.Timestamp("2026-12-05")    # the days trading stopped at 15:15
AUCTION_AT = pd.Timedelta(hours=15, minutes=15)
HISTORY_DAYS = 150                               # calendar days of candles that settle a 200 EMA and the trades before now


def dead_candles(bars: pd.DataFrame) -> np.ndarray:
    """True on the candles that start in the closing auction of the days when trading stopped at 15:15."""
    stamps = bars.index
    return np.asarray((stamps >= AUCTION_FROM) & (stamps < AUCTION_TO) & (stamps - stamps.normalize() >= AUCTION_AT))


def _ema(close: pd.Series, length: int) -> pd.Series:
    return close.ewm(span=length, adjust=False).mean()


def _rsi(close: pd.Series, length: int) -> pd.Series:
    move = close.diff()
    up = move.clip(lower=0).ewm(alpha=1 / length, adjust=False).mean()
    down = (-move.clip(upper=0)).ewm(alpha=1 / length, adjust=False).mean()
    return 100 - 100 / (1 + up / down)


def walk(bars: pd.DataFrame, ema1: int = 8, ema2: int = 9, ema3: int = 20, ema4: int = 21, trend: int = 200,
         rsi_len: int = 14, rsi_buy: float = 60, rsi_sell: float = 40, rr: float = 6.0, trail: int = 1,
         band_len: int = 21, band_dev: float = 1.0) -> pd.DataFrame:
    """The strategy after each candle's close, on the index of ``bars``:

    ``side`` +1 long, -1 short, 0 flat; ``stop`` and ``target`` of the open trade; ``signal`` True on the candle whose
    close opened it; ``since`` that candle's place in ``bars`` (-1 when flat); ``exit`` why a trade ended on this candle."""
    if not ema1 < ema2 < ema3 < ema4 < trend:
        raise ValueError("The EMA lengths must go up: fast, second, third, fourth, trend")
    if rsi_sell >= rsi_buy:
        raise ValueError("Sell when RSI is below must be under Buy when RSI is above")
    n = len(bars)
    side, since, signal = np.zeros(n, dtype=int), np.full(n, -1), np.zeros(n, dtype=bool)
    stops, targets = np.full(n, np.nan), np.full(n, np.nan)
    out = pd.DataFrame({"side": side, "stop": stops, "target": targets, "signal": signal, "since": since,
                        "exit": np.full(n, "", dtype=object)},
                       index=bars.index)
    alive = np.flatnonzero(~dead_candles(bars)) if n else np.array([], dtype=int)
    if len(alive) <= trend:
        return out
    use = bars.iloc[alive]
    close = use["Close"].astype(float)
    a, b, c, d = (_ema(close, x) for x in (ema1, ema2, ema3, ema4))
    rsi, slow = _rsi(close, rsi_len), _ema(close, trend)
    middle, spread = _ema(close, band_len), band_dev * close.rolling(band_len).std(ddof=0)
    low_band, high_band = (middle - spread).to_numpy(), (middle + spread).to_numpy()
    ready = np.arange(len(use)) >= trend
    buy = ((a > b) & (b > c) & (c > d) & (close > slow) & (rsi > rsi_buy)).to_numpy() & ready
    sell = ((a < b) & (b < c) & (c < d) & (close < slow) & (rsi < rsi_sell)).to_numpy() & ready
    buy, sell = buy & ~np.r_[False, buy[:-1]], sell & ~np.r_[False, sell[:-1]]
    gap = (a - c).to_numpy()
    highs, lows, closes = use["High"].to_numpy(float), use["Low"].to_numpy(float), close.to_numpy()

    pos, stop, goal, opened, why = 0, np.nan, np.nan, -1, np.full(n, "", dtype=object)
    for i, at in enumerate(alive):
        if pos:
            if (lows[i] <= stop) if pos > 0 else (highs[i] >= stop):      # both in one candle: the worse one
                why[at] = "stoploss"
            elif (highs[i] >= goal) if pos > 0 else (lows[i] <= goal):
                why[at] = "target"
            elif trail and gap[i] * pos < 0:
                why[at] = "trailing stoploss"
            if why[at]:
                pos, stop, goal, opened = 0, np.nan, np.nan, -1
        wanted = 1 if buy[i] else -1 if sell[i] else 0
        if wanted and wanted != pos:
            band = low_band[i] if wanted > 0 else high_band[i]
            if (closes[i] - band) * wanted > 0:
                why[at] = why[at] or ("opposite signal" if pos else "")
                pos, stop, goal, opened = wanted, band, closes[i] + rr * (closes[i] - band), at
                signal[at] = True
        side[at], stops[at], targets[at], since[at] = pos, stop, goal, opened
    # A dead candle changes nothing: the trade stands as the last live candle left it.
    last = np.maximum.accumulate(np.where(np.isin(np.arange(n), alive), np.arange(n), 0))
    out["side"], out["stop"], out["target"], out["since"] = side[last], stops[last], targets[last], since[last]
    out["signal"], out["exit"] = signal, why
    return out
