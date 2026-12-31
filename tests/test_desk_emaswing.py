"""EMA swing with trailing stoploss (desk/emaswing.py): its rules, the index futures backtest, and the paper futures algo
that trades the same signals, stoploss and target as the backtest."""

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from desk import data, emaswing, futures as fut
from desk.algo import AlgoError
from desk.server import create_app
from desk.settings import Settings
from desk.strategies import STRATEGIES
from tests.test_desk_fno_algos import (  # noqa: F401 - the fixture keeps the home apart
    Clock,
    _isolated,
    journal,
    setup,
)

pytestmark = pytest.mark.unit


def candles(start="2026-08-24", end="2026-11-27", seed=3, step=22.0):
    """15-minute NIFTY candles that trend and turn; the 15:15 candle stands still while the closing auction ran."""
    rng = np.random.default_rng(seed)
    stamps = [d + pd.Timedelta(minutes=555 + 15 * i) for d in pd.bdate_range(start, end) for i in range(25)]
    n = len(stamps)
    drift = 9 * np.sign(np.sin(np.arange(n) / 16.0))
    closes, opens, highs, lows, last = [], [], [], [], 25000.0
    for i, stamp in enumerate(stamps):
        if emaswing.AUCTION_FROM <= stamp < emaswing.AUCTION_TO and (stamp.hour, stamp.minute) == (15, 15):
            o = h = low = c = last
        else:
            o = last + rng.normal(0, 3)
            c = o + drift[i] + rng.normal(0, step)
            h, low = max(o, c) + abs(rng.normal(0, 6)), min(o, c) - abs(rng.normal(0, 6))
        opens.append(o), highs.append(h), lows.append(low), closes.append(c)
        last = c
    return pd.DataFrame({"Open": opens, "High": highs, "Low": lows, "Close": closes, "Volume": 0.0},
                        index=pd.DatetimeIndex(stamps)).round(2)


def backtest(bars, **more):
    levels = emaswing.walk(bars)
    return fut.run_futures(bars, levels["side"], levels=levels, **{
        "underlying": "NIFTY", "lot_size": 65, "capital": 5_000_000, "direction": "both", "intraday": True,
        "positional": True, "continuous": False, "slippage_pct": 0.0, **more})


ALGO = {"name": "Nifty EMA swing", "kind": "futures", "direction": "both", "underlying": "NIFTY", "strategy": "ema_swing",
        "interval": "15m", "trade_type": "positional", "mode": "paper", "exit_time": "15:10"}


def replay(tmp_path, bars, first, last, algo=ALGO):
    """The algo run over ``bars`` as they form, from ``first`` to ``last``: each candle's open, then its extremes (the
    one against the position first)."""
    clock = Clock(f"{first} 09:15")
    engine, desk, prices = setup(tmp_path, clock, enforce_trade_window=False, max_order_value=5_000_000.0,
                                 max_orders_per_day=500)
    engine.fetch = lambda symbol, interval="1d": bars[bars.index <= pd.Timestamp(clock.now.replace(tzinfo=None))]
    made = engine.create(algo)
    engine.set_enabled(made["id"], True)
    for stamp, row in bars.loc[first:last].iterrows():
        book = engine.get(made["id"])["book"]
        for minute, price in ((0, row["Open"]), (5, None), (10, None)):
            if price is None:
                book = engine.get(made["id"])["book"]
                against = "High" if book and book["direction"] < 0 else "Low"
                price = row[against if minute == 5 else ("Low" if against == "High" else "High")]
            clock.set((stamp + pd.Timedelta(minutes=minute)).strftime("%Y-%m-%d %H:%M"))
            prices.spot = float(price)
            for _ in range(2):                       # a close and the entry after it are two checks
                engine.evaluate(made["id"])
    return engine, desk, engine.get(made["id"])


# -- the rules ----------------------------------------------------------------------------------------------------

def test_the_signal_the_stoploss_and_the_target_follow_the_script():
    bars = candles()
    found = emaswing.walk(bars)
    use = bars[~emaswing.dead_candles(bars)]
    close = use["Close"]
    e = {n: close.ewm(span=n, adjust=False).mean() for n in (8, 9, 20, 21, 200)}
    up = (e[8] > e[9]) & (e[9] > e[20]) & (e[20] > e[21]) & (close > e[200])
    band = close.rolling(21).std(ddof=0)
    signals = found[found["signal"]]
    assert len(signals) >= 8 and set(signals["side"]) == {1, -1}
    for stamp, row in signals.iterrows():
        assert up[stamp] == (row["side"] > 0)
        assert row["stop"] == pytest.approx(e[21][stamp] - row["side"] * band[stamp])
        assert row["target"] == pytest.approx(close[stamp] + 6 * (close[stamp] - row["stop"]))
    assert set(found["exit"]) >= {"", "stoploss", "trailing stoploss"}
    assert not found["signal"].iloc[:200].any()                   # the 200 EMA has not settled


def test_it_never_looks_ahead_and_a_shorter_history_gives_the_same_trades():
    bars = candles(start="2026-03-02")
    full = emaswing.walk(bars)
    cut = emaswing.walk(bars.iloc[:2000])
    pd.testing.assert_frame_equal(full.iloc[:2000], cut)
    recent = bars.iloc[-1500:]
    late, same = emaswing.walk(recent).iloc[-600:], full.iloc[-600:]
    assert (late["side"] == same["side"]).all() and (late["signal"] == same["signal"]).all()
    assert np.allclose(late["stop"], same["stop"], atol=0.05, equal_nan=True)


def test_the_closing_auction_candle_is_left_out_only_while_trading_stopped_at_15_15():
    index = pd.DatetimeIndex(["2026-07-31 15:15", "2026-08-03 15:00", "2026-08-03 15:15", "2026-12-04 15:15",
                              "2026-12-07 15:15"])
    bars = pd.DataFrame({"Close": 1.0}, index=index)
    assert list(emaswing.dead_candles(bars)) == [False, False, True, True, False]
    bars = candles()
    wild = bars.copy()
    wild.loc[emaswing.dead_candles(bars), ["High", "Close"]] += 500        # the auction's jump
    pd.testing.assert_frame_equal(emaswing.walk(bars), emaswing.walk(wild))


def test_settings_that_make_no_sense_are_refused():
    with pytest.raises(ValueError, match="must go up"):
        emaswing.walk(candles(), ema1=30)
    with pytest.raises(ValueError, match="under Buy"):
        emaswing.walk(candles(), rsi_buy=50, rsi_sell=50)


def test_other_engines_refuse_it_in_plain_words():
    strategy = STRATEGIES["ema_swing"]
    with pytest.raises(ValueError, match="only in the index futures backtest"):
        strategy.positions(candles())
    with pytest.raises(ValueError, match="only in the index futures backtest"):
        strategy.engine(candles())
    assert strategy.describe()["futures_only"] and strategy.describe()["own_levels"]


# -- the backtest -------------------------------------------------------------------------------------------------

def test_the_backtest_enters_at_the_next_open_and_exits_at_the_strategys_levels():
    bars = candles()
    levels, result = emaswing.walk(bars), backtest(bars)
    at = {t.strftime("%Y-%m-%d %H:%M"): i for i, t in enumerate(bars.index)}
    trades = result["trades"]
    assert len(trades) >= 8 and {t["side"] for t in trades} == {"LONG", "SHORT"}
    for t in trades:
        i, side = at[t["entry_date"]], 1 if t["side"] == "LONG" else -1
        signal = levels.iloc[i - 1]
        assert signal["signal"] and signal["side"] == side and t["entry_price"] == bars["Open"].iloc[i]
        if t["exit"] == "stoploss":
            j = at[t["exit_date"]]
            worst = min if side > 0 else max
            assert t["exit_price"] == pytest.approx(worst(signal["stop"], bars["Open"].iloc[j]), abs=0.01)
        elif t["exit"] == "trailing stoploss":
            assert t["exit_price"] == bars["Open"].iloc[at[t["exit_date"]]]
    assert result["metrics"]["gapped_entries"] + len(trades) == int(levels["signal"].iloc[:-1].sum())


def test_an_open_past_the_stoploss_is_not_entered_and_a_running_trade_is_not_joined():
    bars = candles()
    levels = emaswing.walk(bars)
    i = int(np.flatnonzero(levels["signal"] & (levels["side"] > 0))[1])
    gap = bars.copy()
    gap.iloc[i + 1, gap.columns.get_loc("Open")] = gap.iloc[i + 1, gap.columns.get_loc("Low")] = levels["stop"].iloc[i] - 5
    out = fut.run_futures(gap, levels["side"], levels=levels, underlying="NIFTY", lot_size=65, capital=5_000_000,
                          direction="both", intraday=True, positional=True, continuous=False)
    assert out["metrics"]["gapped_entries"] == 1
    assert bars.index[i + 1].strftime("%Y-%m-%d %H:%M") not in [t["entry_date"] for t in out["trades"]]
    longs = backtest(bars, direction="long")
    assert {t["side"] for t in longs["trades"]} == {"LONG"}


def client(tmp_path, monkeypatch, bars):
    monkeypatch.setattr(data, "bars_for", lambda symbol, interval, start, end, fetch=None: bars[start:end])
    app = create_app(settings=Settings(tmp_path / "settings.json"), token="t", fetch=lambda *a, **k: None)
    return TestClient(app, headers={"X-Desk-Token": "t"})


def test_the_backtest_page_runs_it_with_candles_from_before_the_start_date(tmp_path, monkeypatch):
    web = client(tmp_path, monkeypatch, candles())
    body = {"underlying": "NIFTY", "start": "2026-10-26", "end": "2026-11-27", "interval": "15m", "trade_type": "positional",
            "strategy": "ema_swing", "direction": "both", "lots": 1, "lot_size": 65, "capital": 5_000_000}
    r = web.post("/api/backtest/futures", json=body)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["trades"] and min(t["entry_date"] for t in out["trades"]) >= "2026-10-26"
    assert "next month's contract is not included" in out["data_note"]
    for change, words in (({"trade_type": "intraday"}, "holds overnight"), ({"interval": "1d"}, "intraday candles"),
                          ({"stop_pct": 1}, "own stoploss and target"), ({"rr": 2}, "own stoploss and target")):
        r = web.post("/api/backtest/futures", json={**body, **change})
        assert r.status_code == 400 and words in r.text


# -- the algo -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("change, words", [
    ({"mode": "live", "max_loss": 5000}, "paper mode only"), ({"interval": "1d"}, "intraday candles"),
    ({"trade_type": "intraday"}, "holds overnight"), ({"underlying": "GOLDM"}, "index futures only"),
    ({"stop_pct": 1}, "own stoploss and target"), ({"target": 5000}, "own stoploss and target"),
    ({"kind": "structure", "structure": "bull_call_spread", "schedule": "signal"}, "only in the index futures"),
])
def test_an_algo_it_cannot_run_is_refused(tmp_path, change, words):
    engine, _, _ = setup(tmp_path, Clock("2026-11-16 09:20"))
    with pytest.raises(AlgoError, match=words):
        engine.create({**ALGO, **change})


@pytest.mark.parametrize("seed, step", [(19, 34.0), (31, 22.0)])
def test_the_paper_algo_takes_the_backtests_trades(tmp_path, seed, step):
    bars = candles(seed=seed, step=step)
    first, last = "2026-11-02", "2026-11-20"                     # before the November contract's expiry day
    _, desk, algo = replay(tmp_path, bars, first, last)
    expected = [t for t in backtest(bars.loc[:last])["trades"] if t["entry_date"] >= first]
    done = algo["history"]
    closed = [t for t in expected if not t["open"]]
    assert len(closed) >= 6 and {t["exit"] for t in closed} >= {"stoploss", "trailing stoploss"}
    assert [h["opened"] for h in done] == [t["entry_date"] for t in closed]
    for h, t in zip(done, closed, strict=True):
        assert h["reason"].startswith(t["exit"]), (h, t)
        assert h["closed"][:13] == t["exit_date"][:13]
    assert bool(algo["book"]) == expected[-1]["open"]
    assert {r["product"] for r in journal(desk)} == {"NRML"}


def test_it_does_not_join_a_running_trade_or_enter_twice_and_follows_the_index_levels(tmp_path):
    bars = candles()
    levels = emaswing.walk(bars)
    spots = [i for i in np.flatnonzero(levels["signal"]) if bars.index[i] >= pd.Timestamp("2026-11-02")
             and (levels["side"].iloc[i:i + 4] == levels["side"].iloc[i]).all() and bars.index[i].hour in (10, 11, 12, 13)]
    i = spots[0]
    clock = Clock((bars.index[i] + pd.Timedelta(minutes=31)).strftime("%Y-%m-%d %H:%M"))      # one candle late
    engine, _, prices = setup(tmp_path, clock, enforce_trade_window=False, max_order_value=5_000_000.0)
    engine.fetch = lambda symbol, interval="1d": bars[bars.index <= pd.Timestamp(clock.now.replace(tzinfo=None))]
    prices.spot = float(bars["Close"].iloc[i])
    algo = engine.create(ALGO)
    engine.set_enabled(algo["id"], True)
    assert engine.evaluate(algo["id"])["algo"]["book"] is None                            # running, not joined
    engine.get(algo["id"])["last_signal"] = None
    clock.set((bars.index[i] + pd.Timedelta(minutes=16)).strftime("%Y-%m-%d %H:%M"))      # just after the signal
    book = engine.evaluate(algo["id"])["algo"]["book"]
    side = int(levels["side"].iloc[i])
    assert book["direction"] == side and book["levels"]["stop"] == pytest.approx(levels["stop"].iloc[i], abs=0.01)
    prices.spot = book["levels"]["stop"] - side                                           # the index touches it
    out = engine.evaluate(algo["id"])["algo"]
    assert out["book"] is None and out["history"][-1]["reason"].startswith("stoploss: NIFTY")
    assert out["blocked_day"] is None                                                     # the next signal may trade today
    prices.spot = float(bars["Close"].iloc[i])
    assert engine.evaluate(algo["id"])["algo"]["book"] is None                            # the same signal is not used twice


def test_an_index_already_past_the_stoploss_is_not_entered(tmp_path):
    bars = candles()
    levels = emaswing.walk(bars)
    i = next(i for i in np.flatnonzero(levels["signal"]) if bars.index[i] >= pd.Timestamp("2026-11-02")
             and bars.index[i].hour in (10, 11, 12, 13))
    clock = Clock((bars.index[i] + pd.Timedelta(minutes=16)).strftime("%Y-%m-%d %H:%M"))
    engine, _, prices = setup(tmp_path, clock, enforce_trade_window=False, max_order_value=5_000_000.0)
    engine.fetch = lambda symbol, interval="1d": bars[bars.index <= pd.Timestamp(clock.now.replace(tzinfo=None))]
    prices.spot = float(levels["stop"].iloc[i] - levels["side"].iloc[i])
    algo = engine.create(ALGO)
    engine.set_enabled(algo["id"], True)
    out = engine.evaluate(algo["id"])["algo"]
    assert out["book"] is None and "already past the stoploss" in out["log"][-1]["message"]


def test_the_trade_goes_on_in_the_next_contract_at_expiry(tmp_path):
    bars = candles()
    expiry = pd.Timestamp("2026-11-24")
    # A quiet climb over the expiry day keeps one buy open: no candle closes the trade.
    start = bars.index.searchsorted(pd.Timestamp("2026-11-19 09:15"))
    path = bars["Close"].iloc[start - 1] + np.r_[-np.linspace(0, 500, 40), np.linspace(-480, 700, len(bars) - start - 40)]
    bars = bars.copy()
    for col, off in (("Open", -4), ("High", 5), ("Low", -9), ("Close", 0)):
        bars.iloc[start:, bars.columns.get_loc(col)] = path + off
    levels = emaswing.walk(bars, rr=50)
    day = levels.loc["2026-11-24 14:45":"2026-11-25 10:00"]
    assert (day["side"] == 1).all() and day["since"].nunique() == 1                         # one trade all day
    _, _, algo = replay(tmp_path, bars, "2026-11-20", "2026-11-25", {**ALGO, "strategy_params": {"rr": 50}})
    rolled = [h for h in algo["history"] if h["reason"].startswith("expiry")]
    assert len(rolled) == 1 and rolled[0]["closed"].startswith(expiry.strftime("%Y-%m-%d"))
    assert rolled[0]["legs"] == ["NIFTY26NOVFUT"]
    assert algo["book"]["legs"][0]["tradingsymbol"] == "NIFTY26DECFUT" and algo["book"]["direction"] == 1


def test_the_enforced_trade_window_is_named_when_the_algo_is_made(tmp_path):
    engine, _, _ = setup(tmp_path, Clock("2026-11-16 09:20"), enforce_trade_window=True)
    assert any("signals outside it are missed" in e["message"] for e in engine.create(ALGO)["log"])
