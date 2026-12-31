"""Sharpe and Calmar on backtests, and of paper and live algos beside the backtest they came from."""

import math
from datetime import timedelta

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("mcp")

from desk import algoratios
from desk.algopnl import AlgoPnl
from desk.algoratios import AlgoRatios, capital_of, daily, ratios, snapshot
from desk.backtest import BacktestParams, _curve_stats, calmar_ratio, checks
from desk.optimiser import score
from desk.pnl import Ledger
from tests.test_desk_fno_algos import CONDOR, Clock, _isolated, setup  # noqa: F401
from tests.test_desk_markets import client  # noqa: F401  (the fixture)

pytestmark = pytest.mark.unit
SENT = {"sharpe": 1.2, "calmar": 1.9, "cagr_pct": 20.0, "max_drawdown_pct": -10.5, "trades": 40, "capital": 200000,
        "size": 2, "start": "2025-01-01", "end": "2026-06-30", "short": False}


def weekdays(first, count):
    return [d.strftime("%Y-%m-%d") for d in pd.bdate_range(first, periods=count)]


# -- backtests ---------------------------------------------------------------------------------------------------------

def test_calmar_is_yearly_return_over_the_worst_fall():
    index = pd.date_range("2024-01-01", "2025-12-31", freq="B")
    curve = pd.Series(np.linspace(100000, 144000, len(index)), index=index)
    curve.iloc[100:110] *= 0.9
    stats = _curve_stats(curve, BacktestParams(capital=100000))
    assert stats["calmar"] == pytest.approx(stats["cagr_pct"] / -stats["max_drawdown_pct"], abs=0.01) and stats["calmar"] > 1
    assert calmar_ratio(12, -0.4) is None and calmar_ratio(-5, -10) == -0.5
    assert score({"cagr_pct": 12, "max_drawdown_pct": -0.4}, "calmar") == -math.inf
    assert score({"cagr_pct": 12, "max_drawdown_pct": -6}, "calmar") == 2


def test_a_curve_that_lost_everything_has_no_sharpe():
    curve = pd.Series([100.0, 50.0, -20.0, 10.0], index=pd.bdate_range("2026-01-01", periods=4))
    stats = _curve_stats(curve, BacktestParams(capital=100))
    assert stats["sharpe"] is None and stats["sortino"] is None


def test_a_short_test_is_said_to_be_short():
    assert checks([1.0] * 40, 1000, 1040, 0.5, 6.5)["short_period"] and checks([1.0] * 40, 1000, 1040, 0.5, 6.5)["months"] == 6
    assert not checks([1.0] * 40, 1000, 1040, 0.997, 6.5)["short_period"]


def test_a_stock_backtest_and_its_workbook_carry_calmar(client):  # noqa: F811
    import io

    import openpyxl

    r = client.post("/api/backtest/strategy", json={"symbol": "reliance", "start": "2023-06-01", "end": "2026-11-01",
                                                    "strategy": "ema_cross"}).json()
    assert "calmar" in r["metrics"] and "calmar" in r["buy_hold"]
    book = openpyxl.load_workbook(io.BytesIO(client.post("/api/backtest/export.xlsx", json={"result": r}).content))
    rows = {row[0].value: row[1].value for row in book["Summary"].iter_rows(min_col=1, max_col=2)}
    assert rows["Calmar ratio"] == (r["metrics"]["calmar"] if r["metrics"]["calmar"] is not None else "–")


# -- algos -------------------------------------------------------------------------------------------------------------

def test_what_the_page_sends_is_checked():
    assert snapshot(SENT)["capital"] == 200000 and snapshot({**SENT, "sharpe": None})["sharpe"] is None
    assert snapshot(None) is None and snapshot({**SENT, "size": 0}) is None and snapshot({**SENT, "capital": "x"}) is None
    assert snapshot({**SENT, "sharpe": float("nan")})["sharpe"] is None


def test_the_capital_follows_the_size():
    assert capital_of("fno", {"lots": 3, "backtest": snapshot(SENT)})[0] == 300000
    assert capital_of("stock", {"budget": 50000})[0] == 50000
    history = [{"margin": 80000, "lots": 1}, {"margin": 150000, "lots": 2}, {"pnl": 5}]
    assert capital_of("fno", {"lots": 2, "history": history, "book": None})[0] == 160000
    assert capital_of("fno", {"lots": 2, "history": [], "book": None})[0] is None


ALGO = {"id": "a", "name": "A", "mode": "paper", "lots": 1, "created": "2026-09-01 09:00:00"}


def fill(at, mode="paper"):
    return {"time_ist": at, "mode": mode, "source": "fno:A"}


def test_an_open_position_counts_day_by_day_and_older_trades_on_their_close():
    d = weekdays("2026-09-07", 8)
    record = {"lines": [{"opened": f"{d[3]} 10:00", "closed": f"{d[5]} 11:00", "days": {d[3]: -500.0, d[4]: 900.0, d[5]: 400.0}}], "ran": {}}
    closed = [{"time_ist": f"{d[0]} 14:00:00", "opened_at": f"{d[0]} 10:00:00", "pnl": 100.0},
              {"time_ist": f"{d[0]} 14:00:01", "opened_at": f"{d[0]} 10:00:01", "pnl": 50.0},
              {"time_ist": f"{d[5]} 11:00:20", "opened_at": f"{d[3]} 10:00:00", "pnl": 400.0},       # in the line already
              {"time_ist": "2026-08-20 11:00:20", "opened_at": "2026-08-20 10:00:00", "pnl": 9999.0}]    # an older algo's
    out = daily("fno", ALGO, record, [fill(f"{d[3]} 10:00:05")], closed, d[7])
    assert out["days"] == [(d[0], 150.0), (d[1], 0.0), (d[2], 0.0), (d[3], -500.0), (d[4], 1400.0), (d[5], -500.0), (d[6], 0.0)]
    assert out["trades"] == 2 and out["unpriced"] == 0 and not out["from_later"]


def test_paper_and_live_results_are_kept_apart_and_stopped_days_left_out():
    d = weekdays("2026-09-07", 6)
    record = {"lines": [{"opened": f"{d[0]} 10:00", "closed": f"{d[0]} 11:00", "days": {d[0]: 700.0}},
                        {"opened": f"{d[4]} 10:00", "closed": f"{d[4]} 11:00", "days": {d[4]: -100.0}}],
              "ran": {d[0]: {"mode": "paper", "size": 1, "total": None}, d[2]: {"mode": "live", "size": 1, "total": None},
                      d[4]: {"mode": "live", "size": 2, "total": None}}}
    fills = [fill(f"{d[0]} 10:00:05"), fill(f"{d[4]} 10:00:05", "live")]
    assert daily("fno", ALGO, record, fills, [], d[5])["days"] == [(d[0], 700.0)]
    live = daily("fno", {**ALGO, "mode": "live"}, record, fills, [], d[5])
    assert live["days"] == [(d[2], 0.0), (d[4], -50.0)]                    # traded with 2 lots, 1 now


def test_days_held_without_a_price_move_the_start_later():
    d = weekdays("2026-06-01", 70)
    closed = [{"time_ist": f"{d[4]} 14:00:00", "opened_at": f"{d[0]} 10:00:00", "pnl": 100.0}]
    ran = {x: {"mode": "paper", "size": 1, "total": None} for x in d[5:69]}
    algo = {**ALGO, "created": "2026-05-01"}
    out = daily("fno", algo, {"lines": [], "ran": ran}, [], closed, d[69])
    assert out["from_later"] and out["days"][0][0] == d[5] and out["unpriced"] == 0 and out["trades"] == 0
    line = {"opened": f"{d[10]} 10:00", "closed": f"{d[13]} 10:00", "days": {d[10]: 5.0, d[12]: 9.0, d[13]: 7.0}}
    out = daily("fno", algo, {"lines": [line], "ran": ran}, [], [], d[69])
    assert out["unpriced"] == 1 and not out["from_later"]


def test_crypto_reads_its_running_total_in_rupees():
    ran = {f"2026-09-0{n}": {"mode": m, "size": 1000.0, "total": t} for n, m, t in
           [(4, "paper", 10.0), (5, "paper", 4.0), (6, "live", 9.0), (7, "live", 8.0)]}
    algo = {"id": "a", "name": "A", "mode": "live", "budget": 1000.0, "trades": []}
    assert daily("delta", algo, {"lines": [], "ran": ran}, [], [], "2026-09-08", 80)["days"] == [("2026-09-06", 400.0), ("2026-09-07", -80.0)]


def test_the_same_daily_results_give_the_backtest_figures():
    rng = np.random.default_rng(3)
    d = weekdays("2026-01-01", 120)
    pnl = rng.normal(150, 1500, 120)
    own = ratios(list(zip(d, pnl, strict=True)), 100000, 6.5)
    curve = pd.Series(100000 + np.concatenate([[0], np.cumsum(pnl)]), index=pd.bdate_range(end=d[-1], periods=121))
    want = _curve_stats(curve, BacktestParams(capital=100000))
    assert {k: own[k] for k in ("sharpe", "calmar", "cagr_pct", "max_drawdown_pct")} == {k: want[k] for k in ("sharpe", "calmar", "cagr_pct", "max_drawdown_pct")}
    assert own["sharpe_range"][0] < own["sharpe"] < own["sharpe_range"][1]
    assert own["sharpe_range"][1] - own["sharpe_range"][0] == pytest.approx(2 * 1.96 * math.sqrt(252 / 120), abs=0.2)


class Settings:
    def get(self, key):
        return {"risk_free_rate_pct": 6.5, "delta_exchange": {}}[key]


def test_ratios_wait_for_60_days_and_the_worst_fall_does_not(tmp_path):
    clock = Clock("2026-06-01 10:00")
    log, ledger = AlgoPnl(tmp_path / "p.db", now=clock), Ledger(tmp_path / "f.jsonl", now=clock)
    algo = {**ALGO, "created": "2026-05-01 09:00:00", "backtest": snapshot({**SENT, "capital": 100000, "size": 1, "max_drawdown_pct": -2.0})}
    rng = np.random.default_rng(1)

    def run(days):
        for _ in range(days):
            while clock.now.weekday() > 4:
                clock.now += timedelta(days=1)
            log.ran("fno:a", "paper", 1)
            key = clock.now.strftime("%Y-%m-%d %H:%M:%S")
            log.record("fno:a", key, 0.0)
            clock.now += timedelta(hours=2)
            log.finish("fno:a", key, float(rng.normal(-300, 900)), "done")
            clock.now += timedelta(hours=22)
        return AlgoRatios(log, ledger, Settings(), now=clock).view("fno", dict(algo))

    early = run(20)
    assert not early["ready"] and early["days"] == 20 and early["trades"] == 20 and "sharpe" not in early
    assert early["max_drawdown_pct"] < -2 and early["deeper_fall"]
    later = run(45)
    assert later["ready"] and later["days"] == 65 and later["against"] == "worse" and later["calmar"] < 0
    algo["rules_changed"] = "2026-07-01"
    assert "against" not in AlgoRatios(log, ledger, Settings(), now=clock).view("fno", dict(algo))
    log.forget("fno:a")
    assert log.days("fno:a") == {"lines": [], "ran": {}}


def test_an_option_algo_keeps_its_backtest_and_notes_a_change_of_rules(tmp_path):
    engine, _, _ = setup(tmp_path, Clock("2026-11-17 10:00"))
    engine.pnl_log = AlgoPnl(tmp_path / "p.db", now=engine._now)
    algo = engine.create({**CONDOR, "backtest": SENT})
    assert algo["backtest"]["sharpe"] == 1.2 and algo["rules_changed"] is None
    assert engine.update(algo["id"], {**CONDOR, "lots": 3})["rules_changed"] is None
    assert engine.update(algo["id"], {**CONDOR, "lots": 3, "max_loss": 1234})["rules_changed"] == "2026-11-17"
    assert engine.get(algo["id"])["backtest"]["calmar"] == 1.9
    engine.set_enabled(algo["id"], True)
    engine.track_stopped("paper", lambda name: None)
    assert engine.pnl_log.days(f"fno:{algo['id']}")["ran"]["2026-11-17"] == {"mode": "paper", "size": 3.0, "total": None}


def test_a_broken_record_never_hides_the_algos(tmp_path):
    (tmp_path / "p.db").write_text("not a database, and long enough to be read as a broken one " * 40)
    clock = Clock("2026-11-17 10:00")
    log = AlgoPnl(tmp_path / "p.db", now=clock)
    log.ran("fno:a", "paper", 1)
    rows = AlgoRatios(log, Ledger(tmp_path / "f.jsonl", now=clock), Settings(), now=clock).attach("fno", [dict(ALGO)])
    assert rows[0]["name"] == "A" and "ratios" not in rows[0]


def test_the_lists_of_algos_carry_their_ratios(client):  # noqa: F811
    made = client.post("/api/algos", json={"name": "R", "symbol": "RELIANCE", "strategy": "ema_cross", "budget": 50000,
                                           "backtest": {**SENT, "capital": 100000, "size": 100000}}).json()
    assert made["backtest"]["capital"] == 100000, made
    row = client.get("/api/algos").json()["algos"][0]["ratios"]
    assert row["capital"] == 50000 and not row["ready"] and row["min_days"] == algoratios.MIN_DAYS
    assert client.get(f"/api/algos/{made['id']}/detail").json()["algo"]["ratios"]["backtest"]["calmar"] == 1.9
