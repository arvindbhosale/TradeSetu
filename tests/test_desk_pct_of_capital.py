"""An option strategy's whole-position % stoploss and target can be of the capital deployed (the margin blocked,
fixed once every leg has filled) instead of the premium, in the F&O algo and in the option strategy backtest."""

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("mcp")

from desk import optstrat
from desk.algo import AlgoError
from tests.test_desk_fno_algo_steps import decay
from tests.test_desk_fno_algos import CONDOR, Clock, setup
from tests.test_desk_scaleout import days

pytestmark = pytest.mark.unit

VIX = pd.Series(14.0, index=pd.date_range("2025-12-01", "2026-12-01"))


def test_percent_of_capital_is_checked_and_described(tmp_path):
    engine, _, _ = setup(tmp_path, Clock("2026-11-17 09:00"))
    with pytest.raises(AlgoError, match="premium or of the capital"):
        engine.create({**CONDOR, "pct_of": "margin"})
    with pytest.raises(AlgoError, match="Stoploss, % of capital"):
        engine.create({**CONDOR, "pct_of": "capital", "stop_pct": 101})
    algo = engine.create({**CONDOR, "pct_of": "capital", "stop_pct": 2, "target_pct": 150})   # above 100% is allowed
    assert algo["pct_of"] == "capital" and algo["target_pct"] == 150
    assert "whole position stoploss 2% of capital, target 150% of capital" in algo["log"][-1]["message"]
    assert engine.create({**CONDOR, "name": "Plain"})["pct_of"] == "premium"
    fut = engine.create({"name": "Fut", "kind": "futures", "underlying": "NIFTY", "strategy": "sma_cross",
                         "pct_of": "capital", "stop_pct": 1})
    assert fut["pct_of"] == "premium"                               # a future's % stays of its price


def test_capital_is_fixed_at_the_fills_with_the_bought_legs_slippage(tmp_path):
    clock = Clock("2026-11-17 09:35")
    engine, _, prices = setup(tmp_path, clock)
    algo = engine.create({**CONDOR, "pct_of": "capital", "stop_pct": 2, "target_pct": 1})
    engine.set_enabled(algo["id"], True)
    out = engine.evaluate(algo["id"])["algo"]
    book = out["book"]
    slip = sum((g["avg"] - g["ltp"]) * g["quantity"] for g in book["legs"] if g["action"] > 0)
    assert book["capital"] == round(book["margin"] + slip, 0)
    assert any("Capital deployed ₹" in m["message"] and "stoploss −₹" in m["message"] for m in out["log"])
    fixed = book["capital"]
    clock.set("2026-11-17 10:00")
    decay(prices, book, 0.99)                                       # prices move: the capital does not
    assert engine.evaluate(algo["id"])["algo"]["book"]["capital"] == fixed


@pytest.mark.parametrize(("factor", "word"), [(0.2, "target"), (1.9, "stoploss")])
def test_a_condor_closes_at_its_percent_of_capital(tmp_path, factor, word):
    clock = Clock("2026-11-17 09:35")
    engine, desk, prices = setup(tmp_path, clock)
    algo = engine.create({**CONDOR, "pct_of": "capital", "stop_pct": 3, "target_pct": 2})
    engine.set_enabled(algo["id"], True)
    book = engine.evaluate(algo["id"])["algo"]["book"]
    capital = book["capital"]
    clock.set("2026-11-17 10:30")
    decay(prices, book, 0.99)                                       # a small move: neither level
    assert engine.evaluate(algo["id"])["algo"]["book"] is not None
    gross = sum((round(g["avg"] * factor, 2) - g["avg"]) * g["quantity"] * (1 if g["action"] > 0 else -1)
                for g in book["legs"])
    assert (gross >= 0.02 * capital) if word == "target" else (gross <= -0.03 * capital)
    decay(prices, book, factor)
    out = engine.evaluate(algo["id"])
    assert out["algo"]["book"] is None
    reason = out["algo"]["history"][-1]["reason"]
    assert reason.startswith(f"{word}: ") and f"of capital ₹{capital:,.0f}" in reason
    assert desk.pnl("paper")["open"] == []


def test_preview_says_what_the_percent_of_capital_comes_to(tmp_path):
    engine, _, _ = setup(tmp_path, Clock("2026-11-17 09:35"))
    out = engine.preview({**CONDOR, "pct_of": "capital", "stop_pct": 2, "target_pct": 1})
    note = next(n for n in out["notes"] if n.startswith("Capital deployed"))
    assert f"stoploss about −₹{0.02 * out['margin']:,.0f}" in note and "fixed once every leg has filled" in note


def test_backtest_stoploss_in_percent_of_capital_is_of_the_margin():
    closes = np.full(40, 24000.0)
    highs = closes.copy()
    highs[8] = 24_900                                    # a spike that the close gives back
    common = {"structure": "short_straddle", "mode": "positional", "lot_size": 65, "lots": 1, "k": 0,
              "capital": 5_000_000, "weekdays": (0, 1, 2, 3, 4), "min_days": 10, "slippage_pct": 0,
              "stop_pct": 8, "pct_of": "capital"}
    r = optstrat.run_structure("NIFTY", days(closes, highs=highs), VIX, **common)
    hit = [t for t in r["trades"] if t["exit"] == "stoploss"]
    assert hit and hit[0]["exit_date"] == str(days(closes).index[8].date())
    assert hit[0]["pnl"] == pytest.approx(-0.08 * hit[0]["margin"], rel=0.1)       # before charges, so about
    assert r["params"]["pct_of"] == "capital"
    with pytest.raises(ValueError, match="pct_of"):
        optstrat.run_structure("NIFTY", days(closes), VIX, **{**common, "pct_of": "margin"})
    with pytest.raises(ValueError, match="Stop must be between 0 and 100"):
        optstrat.run_structure("NIFTY", days(closes), VIX, **{**common, "stop_pct": 150})
