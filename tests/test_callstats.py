"""Broker call counting (desk/callstats.py): kinds, parts of the desk, 429s, busiest minute/second, saved file."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone

import pytest

from desk import callstats
from desk.callstats import CallStats
from desk.kite import KiteError
from tests.test_brokers_kotak_shoonya import kotak_broker

IST = timezone(timedelta(hours=5, minutes=30))


class Clock:
    def __init__(self, when: datetime):
        self.now = when.timestamp()

    def __call__(self):
        return self.now


def at(hh, mm, ss=0, day=17):
    return datetime(2026, 12, day, hh, mm, ss, tzinfo=IST)


def row(snapshot, kind, broker="kotak"):
    return next(r for r in snapshot["rows"] if r["kind"] == kind and r["broker"] == broker)


def test_counts_by_kind_minute_second_and_429(tmp_path):
    clock = Clock(at(10, 0, 0))
    stats = CallStats(tmp_path, clock)
    with callstats.kind("candles"):
        for _ in range(3):
            stats.record("kotak", 200, 0.1)
        stats.record("kotak", 429, 0.05, message="Too many requests")
    clock.now += 1
    with callstats.kind("orders"):
        stats.record("kotak", 200, 0.2)
    clock.now += 60
    stats.record("kotak", 500, 0.1, kind_name="quotes", message="boom")
    snap = stats.snapshot()
    candles = row(snap, "candles")
    assert candles["today"] == 4 and candles["limited"] == 1 and candles["failed"] == 0
    assert candles["peak_second"] == 4 and candles["peak_second_at"] == "10:00:00"
    assert candles["peak_minute"] == 4 and candles["peak_minute_at"] == "10:00" and candles["last_minute"] == 4
    assert row(snap, "orders")["today"] == 1
    assert row(snap, "quotes")["failed"] == 1 and row(snap, "quotes")["this_minute"] == 1
    assert snap["refusals"][0]["kind"] == "candles" and "Too many" in snap["refusals"][0]["message"]
    assert [r["kind"] for r in snap["rows"]] == ["orders", "quotes", "candles"]


def test_outer_kind_wins_and_unmarked_is_other(tmp_path):
    stats = CallStats(tmp_path, Clock(at(10, 0)))
    with callstats.kind("orders"), callstats.kind("account"):     # place_order reading the book stays an order
        stats.record("kite", 200)
    stats.record("kite", 200)
    snap = stats.snapshot()
    assert row(snap, "orders", "kite")["today"] == 1 and row(snap, "other", "kite")["today"] == 1
    assert callstats.current_kind() is None


def test_part_of_desk_comes_from_the_thread(tmp_path):
    stats = CallStats(tmp_path, Clock(at(10, 0)))
    for name in ("desk-algos", "pro-scalper", "gtt-kotak", "AnyIO worker thread"):
        t = threading.Thread(target=lambda: stats.record("kotak", 200, kind_name="quotes"), name=name)
        t.start()
        t.join()
    features = {f["feature"]: f["calls"] for f in stats.snapshot()["features"]}
    assert features == {"Algos": 1, "Pro Scalper": 1, "Desk-kept GTTs": 1, "Screens and charts": 1}
    assert callstats.feature_of("Thread-7 (run)") == "run"


def test_saved_each_minute_carried_over_a_restart_and_new_day(tmp_path):
    clock = Clock(at(10, 0))
    stats = CallStats(tmp_path, clock)
    stats.record("kotak", 200, kind_name="candles")           # first call writes the file
    path = tmp_path / "2026-12-17.json"
    assert json.loads(path.read_text())["kinds"]["kotak"]["candles"]["calls"] == 1
    stats.record("kotak", 200, kind_name="candles")           # within the minute: not written again
    assert json.loads(path.read_text())["kinds"]["kotak"]["candles"]["calls"] == 1
    stats.flush()
    restarted = CallStats(tmp_path, clock)                     # the desk restarts: carries on from the file
    restarted.record("kotak", 429, kind_name="candles", message="Too many requests")
    snap = restarted.snapshot()
    assert row(snap, "candles")["today"] == 3 and row(snap, "candles")["limited"] == 1
    clock.now = at(9, 15, day=18).timestamp()                  # next day: yesterday saved, today starts empty
    restarted.record("kotak", 200, kind_name="quotes")
    assert json.loads(path.read_text())["kinds"]["kotak"]["candles"]["calls"] == 3
    snap = restarted.snapshot()
    assert snap["day"] == "2026-12-18" and [r["kind"] for r in snap["rows"]] == ["quotes"]


def test_old_files_pruned(tmp_path):
    (tmp_path / "2026-11-01.json").write_text("{}")
    (tmp_path / "2026-12-10.json").write_text("{}")
    stats = CallStats(tmp_path, Clock(at(10, 0)))
    stats.record("kite", 200, kind_name="quotes")
    assert not (tmp_path / "2026-11-01.json").exists() and (tmp_path / "2026-12-10.json").exists()


def test_a_broken_counter_never_breaks_the_call(tmp_path, monkeypatch):
    stats = CallStats(tmp_path, Clock(at(10, 0)))
    monkeypatch.setattr(stats, "_record", lambda *a: 1 / 0)
    stats.record("kite", 200)                                   # no exception


def test_kotak_requests_are_counted_by_kind(tmp_path, monkeypatch):
    stats = CallStats(tmp_path / "calls", Clock(at(10, 0)))
    monkeypatch.setattr(callstats, "STATS", stats)
    answers = {("GET", "/all"): (200, [{"exchange_token": "2885", "exchange": "nse_cm", "ltp": "1510.5",
                                        "ohlc": {"open": "1500", "high": "1520", "low": "1495", "close": "1490"},
                                        "last_volume": "100", "open_int": "0", "depth": {"buy": [], "sell": []}}]),
               ("GET", "/market-data/1.0/historical/details"): (200, {"status": "success", "data": {"candles": [
                   ["2025-11-14T09:15:00+0530", 100, 101, 99, 100.5, 10, 0]]}})}
    broker, _ = kotak_broker(tmp_path, answers)
    stats_before = sum(r["today"] for r in stats.snapshot()["rows"])
    broker.ltp(["NSE:RELIANCE"])
    broker.candles("NSE:RELIANCE", "5m", datetime(2025, 11, 14, 9, 15), datetime(2025, 11, 14, 15, 30))
    snap = stats.snapshot()
    assert row(snap, "quotes")["today"] >= 1 and row(snap, "candles")["today"] >= 1
    assert sum(r["today"] for r in snap["rows"]) - stats_before >= 2


def test_kite_direct_requests_are_counted(tmp_path, monkeypatch):
    from desk.kiteconnect import KiteDirect

    stats = CallStats(tmp_path / "calls", Clock(at(10, 0)))
    monkeypatch.setattr(callstats, "STATS", stats)

    def http(method, url, **kw):
        if "/quote" in url:
            return 429, {"status": "error", "message": "Too many requests", "error_type": "NetworkException"}, None
        return 200, {"status": "success", "data": []}, None

    kite = KiteDirect(session_path=tmp_path / "kite.json", http=http)
    kite.api_key, kite.token, kite._connected = "k", "t", True
    monkeypatch.setattr(KiteDirect, "signed_in", property(lambda self: True))
    kite.positions()
    with pytest.raises(KiteError):
        kite.quotes(["NSE:RELIANCE"])
    snap = stats.snapshot()
    assert row(snap, "account", "kite")["today"] == 1
    assert row(snap, "quotes", "kite")["limited"] == 1


def test_settings_endpoint_shows_today(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from desk.server import create_app
    from desk.settings import Settings

    stats = CallStats(tmp_path / "calls")
    monkeypatch.setattr(callstats, "STATS", stats)
    monkeypatch.setenv("BHARAT_DESK_HOME", str(tmp_path))
    app = create_app(settings=Settings(tmp_path / "settings.json"), token="t", fetch=lambda *a, **k: None)
    stats.record("kotak", 429, kind_name="candles", message="Too many requests")
    out = TestClient(app).get("/api/broker/calls", headers={"X-Desk-Token": "t"})
    assert out.status_code == 200, out.text
    body = out.json()
    assert body["rows"][0]["kind"] == "candles" and body["rows"][0]["limited"] == 1 and body["active"] == "kite"
