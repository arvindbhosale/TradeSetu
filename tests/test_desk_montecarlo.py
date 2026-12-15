"""Monte Carlo on closed trades (desk/montecarlo.py) and where backtests carry it."""
import numpy as np
import pandas as pd

from desk import deltabacktest, montecarlo
from desk.backtest import checks


def test_too_few_trades_or_no_capital_gives_nothing():
    assert montecarlo.simulate([100, -50, 20, 10], 10_000) is None
    assert montecarlo.simulate([100] * 10, 0) is None


def test_repeatable_and_brackets_the_actual_result():
    pnls = list(np.random.default_rng(3).normal(200, 1500, 400))
    a, b = montecarlo.simulate(pnls, 100_000), montecarlo.simulate(pnls, 100_000)
    assert a == b
    final = 100_000 + sum(pnls)
    assert a["final"]["low"] <= final <= a["final"]["high"]
    assert a["drawdown_pct"]["bad"] <= a["drawdown_pct"]["median"] <= 0
    assert a["losing_streak"]["bad"] >= a["losing_streak"]["median"] >= 1
    fan = a["fan"]
    assert fan["trade"][0] == 0 and fan["trade"][-1] == 400 and len(fan["trade"]) <= montecarlo.FAN_POINTS + 1
    assert fan["actual"][0] == 100_000 and round(fan["actual"][-1], 2) == round(final, 2)
    for i in range(len(fan["trade"])):
        assert fan["p5"][i] <= fan["p25"][i] <= fan["p50"][i] <= fan["p75"][i] <= fan["p95"][i]


def test_losing_runs_kept_show_the_deeper_fall_of_clustered_losses():
    pnls = ([-3000] * 8 + [800] * 40) * 5                     # every loss comes in a run of 8
    mc = montecarlo.simulate(pnls, 100_000)
    assert mc["actual"]["losing_streak"] == 8
    assert mc["streaks"]["drawdown_pct"]["bad"] < mc["drawdown_pct"]["bad"] * 1.2     # random order breaks the runs up
    assert mc["streaks"]["losing_streak"]["median"] > mc["losing_streak"]["median"]


def test_ruin_chances():
    safe = montecarlo.simulate([1000] * 50, 100_000)
    assert safe["fall_quarter_pct"] == safe["fall_half_pct"] == safe["wiped_pct"] == safe["loss_chance_pct"] == 0
    broke = montecarlo.simulate([-30_000, -30_000, 5_000, 5_000, -30_000, 5_000], 50_000)
    assert broke["wiped_pct"] > 50 and broke["fall_half_pct"] >= broke["wiped_pct"]
    assert broke["drawdown_pct"]["bad"] >= -100


def test_backtest_checks_carry_the_new_figures():
    pnls = list(np.random.default_rng(5).normal(100, 900, 60))
    mc = checks(pnls, 100_000, 100_000 + sum(pnls), 2.0, 6.5)["monte_carlo"]
    for key in ("streaks", "fan", "actual", "fall_half_pct", "losing_streak", "below_safe_pct"):
        assert key in mc


def test_delta_backtest_report_has_monte_carlo():
    trades = [{"pnl_inr": v} for v in [500, -200, 300, -100, 250, -400, 600]]
    equity = [(pd.Timestamp("2026-01-01") + pd.Timedelta(hours=i), float(i)) for i in range(7)]
    out = deltabacktest._report(trades, equity, {"budget": 10_000}, 85.0, 0)
    assert out["monte_carlo"]["trades"] == 7
    assert deltabacktest._report(trades[:3], equity, {"budget": 10_000}, 85.0, 0)["monte_carlo"] is None
