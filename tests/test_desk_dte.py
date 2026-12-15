"""Days to expiry (DTE) entry filter for option strategy backtests and F&O algos, and the option backtest's settings
as the Excel export lists them. A "DTE 1-4" strategy skips expiry day whichever weekday the expiry falls on: SENSEX
weeklies expired on Friday until 2024, Tuesday from January to August 2025 and Thursday from September 2025."""

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("mcp")

from desk.algo import AlgoError  # noqa: E402
from desk.optstrat import check_dte, dte_allowed, run_structure  # noqa: E402
from tests.test_desk_fno_algos import CONDOR, Clock, setup  # noqa: E402
from tests.test_desk_overnight import minute_bars  # noqa: E402

pytestmark = pytest.mark.unit


def sensex(start, days=15):
    bars = minute_bars(days, start=start, base=80000.0, drift=lambda idx: np.sin(np.arange(len(idx)) / 40) * 60)
    vix = pd.Series(14.0, index=pd.bdate_range(pd.Timestamp(start) - pd.Timedelta(days=5), periods=days + 10))
    return bars, vix


def entry_weekdays(result):
    return {pd.Timestamp(t["entry_date"][:10]).day_name() for t in result["trades"]}


def test_check_dte():
    assert check_dte(None) == () and check_dte([]) == ()
    assert check_dte(list(range(8))) == ()                  # every box ticked: any day
    assert check_dte([4, 1, 1, 2]) == (1, 2, 4)
    for bad in ([8], [-1], ["1"], [True], "1,2"):
        with pytest.raises(ValueError, match="Days to expiry"):
            check_dte(bad)
    assert dte_allowed((), 9) and dte_allowed((7,), 12) and not dte_allowed((1, 2), 0)


@pytest.mark.parametrize("start, expiry_day", [("2024-11-04", "Friday"), ("2025-03-03", "Tuesday"),
                                               ("2025-10-06", "Thursday")])
def test_overnight_dte_1_to_4_never_enters_on_expiry_day(start, expiry_day):
    bars, vix = sensex(start)
    kw = {"structure": "iron_fly", "mode": "overnight", "lot_size": 20, "capital": 2_000_000, "entry_time": "15:15",
          "exit_time": "09:30", "w": 30}
    every = run_structure("SENSEX", bars, vix, **kw)
    assert expiry_day in entry_weekdays(every)              # without the filter it trades on expiry day too
    dte = run_structure("SENSEX", bars, vix, dte=[1, 2, 3, 4], **kw)
    days = entry_weekdays(dte)
    assert expiry_day not in days and len(days) == 4
    for t in dte["trades"]:                                 # the nearest expiry, never the next week's
        expiry = pd.Timestamp(" ".join(t["contract"].split()[1:3]) + " " + t["entry_date"][:4])
        assert 0 < (expiry - pd.Timestamp(t["entry_date"][:10])).days < 7
    only_expiry = run_structure("SENSEX", bars, vix, dte=[0], **kw)
    assert entry_weekdays(only_expiry) == {expiry_day}


def test_dte_in_positional_and_intraday_and_not_signal():
    bars, vix = sensex("2025-10-06", days=30)
    intraday = run_structure("SENSEX", bars, vix, structure="short_straddle", mode="intraday", lot_size=20,
                             capital=2_000_000, entry_time="09:30", exit_time="15:00", dte=[0])
    assert entry_weekdays(intraday) == {"Thursday"}
    daily = bars.groupby(bars.index.normalize()).agg({"Open": "first", "High": "max", "Low": "min", "Close": "last",
                                                      "Volume": "sum"})
    positional = run_structure("SENSEX", daily, vix, structure="iron_condor", mode="positional", lot_size=20,
                               capital=2_000_000, dte=[3])
    assert entry_weekdays(positional) == {"Monday"}
    with pytest.raises(ValueError, match="not signal"):
        run_structure("NIFTY", daily, vix, structure="bull_call_spread", mode="signal", lot_size=65,
                      signal=pd.Series(1, index=daily.index), dte=[1])


def test_settings_list_the_option_backtest_schedule_not_stock_fields():
    bars, vix = sensex("2025-10-06", days=5)
    r = run_structure("SENSEX", bars, vix, structure="iron_fly", mode="overnight", lot_size=20,
                      capital=2_000_000, entry_time="15:15", exit_time="09:30", weekdays=(0, 1, 2, 4), dte=[1, 2, 3, 4])
    p = r["params"]
    assert p["entry_time"] == "15:15" and p["exit_time"] == "09:30 next trading day"
    assert p["weekdays"] == "Mon, Tue, Wed, Fri" and p["dte"] == "1, 2, 3, 4" and p["exchange"] == "BFO"
    for stock_only in ("trade_start", "trade_end", "square_off", "slippage_bps", "allocation_pct", "intraday",
                       "positional", "late_candles"):
        assert stock_only not in p


def test_fno_algo_enters_only_on_chosen_days_to_expiry(tmp_path):
    clock = Clock("2026-11-17 09:35")                       # nearest expiry Tuesday 24 Nov: 5 trading days left
    engine, desk, prices = setup(tmp_path, clock)
    algo = engine.create({**CONDOR, "name": "DTE condor", "dte": [1, 2]})
    assert algo["dte"] == [1, 2]
    engine.set_enabled(algo["id"], True)
    assert engine.evaluate(algo["id"])["algo"]["book"] is None
    clock.set("2026-11-20 09:35")                           # Friday: 2 trading days to Tuesday
    assert engine.evaluate(algo["id"])["algo"]["book"] is not None
    assert engine.create({**CONDOR, "name": "Any day", "dte": list(range(8))})["dte"] == []
    with pytest.raises(AlgoError, match="not signals"):
        engine.create({**CONDOR, "name": "Sig", "structure": "bull_put_spread", "schedule": "signal",
                       "strategy": "sma_cross", "dte": [1]})
