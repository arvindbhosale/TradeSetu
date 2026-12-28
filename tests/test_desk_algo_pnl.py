"""The P&L line of algo trades: a point a minute from entry to close, across days, restarts and stopped algos."""

from datetime import datetime, timedelta

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("mcp")

from desk import market
from desk.algopnl import AlgoPnl, thin
from desk.openpeaks import OpenPeaks
from desk.pnl import Ledger

from .test_desk_fno_algos import CONDOR, Clock, _isolated, setup  # noqa: F401

pytestmark = pytest.mark.unit
IST = market.IST


class At:
    def __init__(self, *when):
        self.now = datetime(*when, tzinfo=IST)

    def __call__(self):
        return self.now


def test_the_line_runs_over_days_to_the_booked_result(tmp_path):
    clock = At(2026, 11, 16, 10, 0)
    log = AlgoPnl(tmp_path / "p.db", now=clock)
    for day, hour, pnl in [(16, 10, -40), (16, 15, 200), (17, 10, 1200), (17, 15, 1000), (18, 10, 300), (18, 14, -500)]:
        clock.now = datetime(2026, 11, day, hour, 0, tzinfo=IST)
        assert log.record("fno:a", "k1", pnl, 25000 + hour)
    assert not log.record("fno:a", "k1", 9999)                         # one point a minute
    clock.now += timedelta(minutes=5)
    log.finish("fno:a", "k1", -520, "Exit pressed")
    log.close()
    view = AlgoPnl(tmp_path / "p.db", now=clock).view("fno:a")         # a restart reads the same line
    assert [(d["day"][-2:], d["end"], d["change"], d["high"], d["low"]) for d in view["days"]] == [
        ("16", 200, 200, 200, -40), ("17", 1000, 800, 1200, 1000), ("18", -520, -1520, 300, -520)]
    assert view["high"] == {"at": "2026-11-17 10:00", "pnl": 1200} and view["low"]["pnl"] == -520
    assert view["trade"]["closed"] == "2026-11-18 14:05" and view["trade"]["reason"] == "Exit pressed"
    assert [bool(p.get("gap")) for p in view["points"]] == [False, True, False, True, False, True, False]
    log.record("fno:a", "k1", 77)                                      # closed: nothing is added after it
    assert log.view("fno:a")["count"] == 7
    log.record("fno:a", "k2", 5)
    assert [t["key"] for t in log.view("fno:a")["trades"]] == ["k2", "k1"]
    assert log.view("fno:a", "k1")["last"]["pnl"] == -520 and log.view("fno:b")["points"] == []
    log.forget("fno:a")
    assert log.view("fno:a")["trades"] == []


def test_old_closed_trades_are_dropped_and_open_ones_kept(tmp_path):
    clock = At(2025, 1, 6, 10, 0)
    log = AlgoPnl(tmp_path / "p.db", now=clock)
    log.record("fno:a", "old", 1)
    log.finish("fno:a", "old", 1)
    log.record("fno:b", "held", 1)
    clock.now = datetime(2026, 11, 16, 10, 0, tzinfo=IST)
    log.record("fno:c", "new", 1)
    log.finish("fno:c", "new", 1)
    assert [len(log.view(s)["trades"]) for s in ("fno:a", "fno:b", "fno:c")] == [0, 1, 1]


def test_thinning_keeps_the_peaks_the_ends_and_the_breaks():
    points = [{"i": i, "pnl": float(i % 7)} for i in range(5000)]
    points[1234]["pnl"], points[4321]["pnl"], points[2000]["gap"] = 900.0, -900.0, True
    out = thin(points, 200)
    assert len(out) <= 210 and {900.0, -900.0} <= {p["pnl"] for p in out}
    assert out[0]["i"] == 0 and out[-1]["i"] == 4999 and [p["i"] for p in out] == sorted({p["i"] for p in out})
    assert sum(bool(p.get("gap")) for p in out) == 1


def test_an_unwritable_file_never_reaches_the_trade(tmp_path):
    (tmp_path / "p.db").write_text("not a database, and long enough to be read as a broken one " * 40)
    log = AlgoPnl(tmp_path / "p.db", now=At(2026, 11, 16, 10, 0))
    assert log.record("fno:a", "k", 1) is False
    log.finish("fno:a", "k", 1)


def test_an_option_algo_records_from_entry_to_close_also_while_stopped(tmp_path):
    clock = Clock("2026-11-17 10:00")
    engine, desk, prices = setup(tmp_path, clock)
    engine.pnl_log = log = AlgoPnl(tmp_path / "p.db", now=clock)
    peaks = OpenPeaks(desk, tmp_path / "peaks.json", now=clock)
    peaks.samplers.append(engine.track_stopped)
    algo = engine.create({**CONDOR, "be_alert": False})
    source = f"fno:{algo['id']}"
    engine.set_enabled(algo["id"], True)
    engine.evaluate(algo["id"], force=True)
    book = engine.get(algo["id"])["book"]
    view = log.view(source)
    assert view["count"] == 1 and view["last"]["pnl"] == book["pnl"] and view["last"]["price"]      # the index beside it
    assert log.running(source, engine.track_key(book))["count"] == 1
    clock.now += timedelta(minutes=1)
    engine.evaluate(algo["id"])
    engine.set_enabled(algo["id"], False, force=True)
    clock.now += timedelta(minutes=1)
    peaks.tick()
    assert log.view(source)["count"] == 3
    clock.now += timedelta(minutes=1)
    engine.request_exit(algo["id"])
    engine.evaluate(algo["id"])
    closed, view = engine.get(algo["id"]), log.view(source)
    assert closed["book"] is None and view["trade"]["closed"] and view["last"]["pnl"] == closed["history"][-1]["pnl"]


def test_a_stock_algo_counts_booked_shares_and_ends_on_its_sale(tmp_path):
    clock = At(2026, 11, 16, 10, 0)
    ledger, log = Ledger(tmp_path / "fills.jsonl", now=clock), AlgoPnl(tmp_path / "p.db", now=clock)
    algo, price = {"id": "s1", "name": "Rel", "mode": "paper", "position": 10}, {"NSE:RELIANCE": 1010.0}

    def sample():
        log.sample_stocks([algo], ledger, "paper", price.get)
        return log.view("stock:s1")

    ledger.add("paper", "algo:Rel", "NSE", "RELIANCE", "BUY", 10, 1000.0, "CNC")
    charges = ledger.legs("algo:Rel")[0]["charges"]
    assert sample()["last"] == {"i": 0, "at": "2026-11-16 10:00", "pnl": round(100 - charges, 2), "price": 1010.0}
    clock.now += timedelta(minutes=30)
    ledger.add("paper", "algo:Rel", "NSE", "RELIANCE", "SELL", 4, 1010.0, "CNC")
    price["NSE:RELIANCE"], algo["position"] = 1020.0, 6
    charges = ledger.legs("algo:Rel")[0]["charges"]
    assert sample()["last"]["pnl"] == pytest.approx(40 + 120 - charges, abs=0.02)
    clock.now = datetime(2026, 11, 16, 18, 0, tzinfo=IST)
    assert sample()["count"] == 2                                      # nothing after the close
    clock.now = datetime(2026, 11, 17, 10, 0, tzinfo=IST)
    algo["position"] = 0
    assert sample()["trade"]["closed"] is None                         # sold, its fill not in the journal yet
    ledger.add("paper", "algo:Rel", "NSE", "RELIANCE", "SELL", 6, 990.0, "CNC")
    clock.now += timedelta(minutes=2)
    view, leg = sample(), ledger.legs("algo:Rel")[0]
    assert view["trade"]["closed"] == "2026-11-17 10:00"
    assert view["last"]["pnl"] == pytest.approx(leg["realized"], abs=0.02)
    clock.now += timedelta(minutes=30)
    ledger.add("paper", "algo:Rel", "NSE", "RELIANCE", "BUY", 5, 1000.0, "CNC")
    algo["position"] = 5
    view = sample()                                                    # the next trade starts its own line
    assert len(view["trades"]) == 2 and view["count"] == 1 and view["last"]["pnl"] > 0
