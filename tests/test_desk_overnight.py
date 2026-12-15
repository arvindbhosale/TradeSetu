"""Buy today, sell tomorrow (BTST) and sell today, buy tomorrow (STBT): the time-based strategy for stocks and
futures, the F&O algos' "enter today, exit tomorrow" schedule (index and stock, futures and any option strategy),
and option strategies held overnight in the backtest."""

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("mcp")

from desk.algo import AlgoError  # noqa: E402
from desk.backtest import BacktestParams, run_strategy  # noqa: E402
from desk.strategies import STRATEGIES, overnight_holds  # noqa: E402
from tests.test_desk_fno_algos import (  # noqa: E402
    CONDOR,
    NEXT,
    Clock,
    Contracts,
    OfflineKite,
    setup,
)

pytestmark = pytest.mark.unit


def minute_bars(days=6, start="2026-11-16", step=5, base=1000.0, drift=None):
    stamps = [d + pd.Timedelta(minutes=9 * 60 + 15 + step * k) for d in pd.bdate_range(start, periods=days)
              for k in range(375 // step)]
    idx = pd.DatetimeIndex(stamps)
    close = base + (np.arange(len(idx)) * 0.1 if drift is None else drift(idx))
    return pd.DataFrame({"Open": close, "High": close + 0.5, "Low": close - 0.5, "Close": close, "Volume": 1e4},
                        index=idx)


# -- the strategy --------------------------------------------------------------------------------------------------

def test_holds_from_the_entry_time_to_the_next_days_exit_time():
    bars = minute_bars(3)
    held = overnight_holds(bars, 1515, 930)
    on = held[held == 1].index
    # The candle ending at 15:15 (stamped 15:10) turns it on: the engines fill at the next open, 15:15.
    assert on[0] == pd.Timestamp("2026-11-16 15:10")
    # Off from the candle ending at 09:30 the next day (stamped 09:25): the exit fills at 09:30.
    assert held[pd.Timestamp("2026-11-17 09:20")] == 1 and held[pd.Timestamp("2026-11-17 09:25")] == 0
    # It enters again that afternoon.
    assert held[pd.Timestamp("2026-11-17 15:10")] == 1 and held[pd.Timestamp("2026-11-17 15:05")] == 0


def test_an_exit_after_the_entry_time_trades_every_other_day():
    held = overnight_holds(minute_bars(5), 1000, 1400)
    starts = held.index[(held == 1) & (held.shift(fill_value=0) == 0)]
    assert [s.strftime("%m-%d") for s in starts] == ["11-16", "11-18", "11-20"]


def test_the_day_move_filter():
    # Up on every day: "only on a down day" never enters, "only on an up day" does.
    bars = minute_bars(4)
    assert overnight_holds(bars, 1515, 930, when=2).sum() == 0
    assert overnight_holds(bars, 1515, 930, when=1, move_pct=0.1).sum() > 0
    assert overnight_holds(bars, 1515, 930, when=1, move_pct=50).sum() == 0


def test_stock_backtest_buys_at_the_entry_time_and_sells_next_day():
    bars = minute_bars(6)
    params = BacktestParams(intraday=True, positional=True, slippage_bps=0)
    result = run_strategy(bars, "overnight", {"enter_at": 1515, "exit_at": 930}, params)
    closed = [t for t in result["trades"] if not t.get("open")]
    assert len(closed) >= 4
    first = closed[0]
    assert first["entry_date"].endswith("15:15") and first["exit_date"].endswith("09:30")
    assert first["entry_date"][:10] == "2026-11-16" and first["exit_date"][:10] == "2026-11-17"


def test_stock_backtest_refuses_sell_today_and_intraday():
    bars = minute_bars(4)
    with pytest.raises(ValueError, match="cannot be held short overnight"):
        run_strategy(bars, "overnight", {"side": -1}, BacktestParams(intraday=True, positional=True))
    with pytest.raises(ValueError, match="Positional"):
        run_strategy(bars, "overnight", None, BacktestParams(intraday=True))


def test_sell_today_is_a_short_signal_for_futures():
    bars = minute_bars(3)
    strategy = STRATEGIES["overnight"]
    signal = strategy.signal(bars, {"side": -1})
    assert signal.attrs.get("two_sided") and signal.min() == -1 and signal.max() == 0
    assert strategy.signal(bars, {"side": 1}).min() == 0


def test_futures_backtest_shorts_overnight():
    from desk.futures import run_futures
    bars = minute_bars(6, drift=lambda idx: -np.arange(len(idx)) * 0.5)      # falling: a short makes money
    signal = STRATEGIES["overnight"].signal(bars, {"side": -1})
    result = run_futures(bars, signal, underlying="NIFTY", lot_size=65, direction="both", intraday=True,
                         positional=True, capital=1_000_000)
    closed = [t for t in result["trades"] if not t.get("open")]
    assert closed and all(t["pnl"] > 0 for t in closed)


def test_a_stock_algo_refuses_sell_today(tmp_path):
    from desk.algo import AlgoEngine
    from desk.broker import Desk, PaperBook
    from desk.settings import Settings
    desk = Desk(Settings(tmp_path / "s.json"), OfflineKite(), PaperBook(100000, tmp_path / "p.json"), tmp_path / "o.jsonl")
    engine = AlgoEngine(desk, tmp_path / "algos.json")
    base = {"name": "BTST", "symbol": "RELIANCE.NS", "strategy": "overnight", "interval": "5m",
            "trade_type": "positional", "budget": 50000}
    assert engine.create(base)["product"] == "CNC"
    with pytest.raises(AlgoError, match="short overnight"):
        engine.create({**base, "name": "STBT", "strategy_params": {"side": -1}})
    with pytest.raises(AlgoError, match="Positional"):
        engine.create({**base, "name": "Same day", "trade_type": "intraday"})


# -- F&O algos: enter today, exit tomorrow -------------------------------------------------------------------------

def test_an_overnight_condor_skips_todays_expiry_and_exits_next_morning(tmp_path):
    clock = Clock("2026-11-24 15:15")                      # NIFTY's weekly expiry day
    engine, desk, prices = setup(tmp_path, clock, enforce_trade_window=False)
    algo = engine.create({**CONDOR, "name": "Overnight condor", "schedule": "overnight", "entry_time": "15:15",
                          "exit_time": "09:30"})
    assert "exit next trading day at 09:30" in algo["log"][0]["message"]
    engine.set_enabled(algo["id"], True)
    book = engine.evaluate(algo["id"])["algo"]["book"]
    assert book["phase"] == "open" and book["near"] == NEXT          # not the contract that expires today
    assert {r["product"] for r in desk.journal_rows(50)} == {"NRML"}
    clock.set("2026-11-24 18:00")
    assert engine.evaluate(algo["id"])["status"] == "Running: market closed"
    clock.set("2026-11-25 09:25")
    assert engine.evaluate(algo["id"])["algo"]["book"]["phase"] == "open"
    clock.set("2026-11-25 09:30")
    out = engine.evaluate(algo["id"])["algo"]
    assert out["book"] is None and out["history"][-1]["reason"] == "next-day exit at 09:30"
    clock.set("2026-11-25 15:15")                          # and in again that afternoon
    assert engine.evaluate(algo["id"])["algo"]["book"]["phase"] == "open"


def test_the_trade_window_warning(tmp_path):
    engine, desk, prices = setup(tmp_path, Clock("2026-11-17 15:15"))
    algo = engine.create({**CONDOR, "name": "Overnight condor", "schedule": "overnight", "entry_time": "15:15",
                          "exit_time": "09:30"})
    assert "Trade window (09:30-15:00) is enforced" in algo["log"][-1]["message"]
    engine.set_enabled(algo["id"], True)
    assert engine.evaluate(algo["id"])["status"].startswith("Running: waiting for the trade window")


def test_a_stop_the_morning_after_does_not_block_that_evenings_entry(tmp_path):
    clock = Clock("2026-11-17 15:15")
    engine, desk, prices = setup(tmp_path, clock, enforce_trade_window=False)
    algo = engine.create({**CONDOR, "name": "Overnight condor", "schedule": "overnight", "entry_time": "15:15",
                          "exit_time": "14:00", "max_loss": 2000})
    engine.set_enabled(algo["id"], True)
    engine.evaluate(algo["id"])
    clock.set("2026-11-18 09:20")
    prices.spot = 25600                                    # a big move: the maximum loss is hit
    out = engine.evaluate(algo["id"])["algo"]
    assert out["book"] is None and out["history"][-1]["reason"].startswith("maximum loss")
    assert out["blocked_day"] != "2026-11-18"
    clock.set("2026-11-18 15:15")
    prices.spot = 25000
    assert engine.evaluate(algo["id"])["algo"]["book"]["phase"] == "open"


def test_a_missed_exit_closes_at_once(tmp_path):
    clock = Clock("2026-11-17 15:15")
    engine, desk, prices = setup(tmp_path, clock, enforce_trade_window=False)
    algo = engine.create({**CONDOR, "name": "Overnight condor", "schedule": "overnight", "entry_time": "15:15",
                          "exit_time": "11:00"})
    engine.set_enabled(algo["id"], True)
    engine.evaluate(algo["id"])
    clock.set("2026-11-19 09:20")                          # the desk was off all of the 18th
    out = engine.evaluate(algo["id"])["algo"]
    assert out["book"] is None and out["history"][-1]["reason"].startswith("held since 2026-11-17")


def test_sell_today_buy_tomorrow_on_index_futures_rolls_past_todays_expiry(tmp_path):
    clock = Clock("2026-11-24 15:15")                      # the November future expires today
    engine, desk, prices = setup(tmp_path, clock, max_order_value=5_000_000.0, enforce_trade_window=False)
    algo = engine.create({"name": "Nifty STBT", "kind": "futures", "direction": "short", "underlying": "NIFTY",
                          "schedule": "overnight", "entry_time": "15:15", "exit_time": "09:30", "mode": "paper"})
    assert algo["schedule"] == "overnight" and "sell today at 15:15" in algo["log"][0]["message"]
    engine.set_enabled(algo["id"], True)
    leg = engine.evaluate(algo["id"])["algo"]["book"]["legs"][0]
    assert leg["tradingsymbol"] == "NIFTY26DECFUT" and leg["action"] == -1
    assert desk.paper.quantity("NFO:NIFTY26DECFUT") == -65
    clock.set("2026-11-25 09:30")
    assert engine.evaluate(algo["id"])["algo"]["book"] is None
    assert desk.paper.quantity("NFO:NIFTY26DECFUT") == 0


class StockContracts(Contracts):
    """Adds one F&O stock, read the way the desk reads a stock's chain from Kite."""

    def __init__(self):
        super().__init__()
        self.stock = [{"exchange": "NFO", "tradingsymbol": "RELIANCE26DECFUT", "underlying": "RELIANCE", "type": "FUT",
                       "strike": None, "expiry": "2026-12-29", "lot_size": 500}]
        self.stock += [{"exchange": "NFO", "tradingsymbol": f"RELIANCE26DEC{k}{t}", "underlying": "RELIANCE",
                        "type": t, "strike": float(k), "expiry": "2026-12-29", "lot_size": 500}
                       for k in range(1400, 1610, 10) for t in ("CE", "PE")]
        self.by.update({(c["exchange"], c["tradingsymbol"]): c for c in self.stock})

    def stock_names(self):
        return {"RELIANCE"}

    def chain(self, name):
        return list(self.stock) if name == "RELIANCE" else []


def test_stock_futures_sell_today_buy_tomorrow_and_a_stock_iron_condor(tmp_path):
    clock = Clock("2026-11-17 15:15")
    engine, desk, prices = setup(tmp_path, clock, max_order_value=5_000_000.0, enforce_trade_window=False)
    engine.derivatives = StockContracts()
    stock_prices = {"NSE:RELIANCE": 1500.0, "NFO:RELIANCE26DECFUT": 1505.0}
    for k in range(1400, 1610, 10):
        stock_prices[f"NFO:RELIANCE26DEC{k}CE"] = max(1500 - k, 0) + 12.0
        stock_prices[f"NFO:RELIANCE26DEC{k}PE"] = max(k - 1500, 0) + 12.0
    prices.override.update(stock_prices)
    with pytest.raises(AlgoError, match="enters today and exits tomorrow"):
        engine.create({"name": "Rel fut", "kind": "futures", "direction": "short", "underlying": "RELIANCE",
                       "strategy": "sma_cross", "mode": "paper"})
    with pytest.raises(AlgoError, match="not in the F&O stock list"):
        engine.create({**CONDOR, "name": "X", "underlying": "NOSUCH", "schedule": "overnight"})
    fut = engine.create({"name": "Rel STBT", "kind": "futures", "direction": "short", "underlying": "RELIANCE",
                         "schedule": "overnight", "entry_time": "15:15", "exit_time": "09:30", "mode": "paper"})
    assert fut["expiry_kind"] == "monthly" and fut["margin_pct"] == 20.0
    leg = engine.plan(engine.get(fut["id"]), -1)["legs"][0]
    assert leg["tradingsymbol"] == "RELIANCE26DECFUT" and leg["quantity"] == 500 and leg["action"] == -1
    condor = engine.create({**CONDOR, "name": "Rel condor", "underlying": "RELIANCE", "schedule": "overnight",
                            "entry_time": "15:15", "exit_time": "09:30", "k": 2, "w": 2})
    plan = engine.plan(engine.get(condor["id"]))
    assert plan["atm"] == 1500 and sorted(g["strike"] for g in plan["legs"]) == [1460, 1480, 1520, 1540]


# -- option strategies held overnight in the backtest --------------------------------------------------------------

def test_structure_backtest_enters_today_and_exits_next_day():
    from desk.optstrat import run_structure
    bars = minute_bars(15, start="2026-10-05", base=24000.0, drift=lambda idx: np.sin(np.arange(len(idx)) / 40) * 30)
    vix = pd.Series(14.0, index=pd.bdate_range("2026-10-01", periods=30))
    r = run_structure("NIFTY", bars, vix, structure="iron_condor", mode="overnight", lot_size=65, capital=2_000_000,
                      entry_time="15:15", exit_time="09:30", k=2, w=4)
    closed = [t for t in r["trades"] if not t.get("open")]
    assert len(closed) >= 12
    for t in closed:
        assert t["entry_date"].endswith("15:15") and t["exit_date"].endswith("09:30") and t["exit"] == "next-day exit"
        assert t["exit_date"][:10] > t["entry_date"][:10]
        expiry = pd.Timestamp(" ".join(t["contract"].split()[1:3]) + " 2026")
        assert expiry.normalize() > pd.Timestamp(t["entry_date"][:10])         # never the expiry of the entry day
    # Exit after the entry time: one trade every other day.
    alt = run_structure("NIFTY", bars, vix, structure="long_straddle", mode="overnight", lot_size=65, capital=2_000_000,
                        entry_time="10:00", exit_time="14:00")
    days = [t["entry_date"][:10] for t in alt["trades"]]
    assert len(days) == len(set(days)) and all(t["exit_date"] is None or t["exit_date"].endswith("14:00")
                                               for t in alt["trades"])
    with pytest.raises(ValueError, match="day candles"):
        daily = bars.groupby(bars.index.normalize()).last()
        run_structure("NIFTY", daily, vix, structure="iron_condor", mode="overnight", lot_size=65)
