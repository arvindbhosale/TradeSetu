"""Market structure: swings, break of structure and change of character with no look-ahead, the higher timeframe
filter, candle close times, the scanner and its Telegram alerts, the study, the API, and the browser's copy
matching the desk's."""

import json
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from desk import structure as sx
from desk.chartstore import clean_layout
from desk.structwatch import StructureWatch, symbols_of

ROOT = Path(__file__).resolve().parents[1]


def walk(n=1200, seed=1, drift=0.0002, vol=0.015, end="2026-11-27", freq="B") -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(drift, vol, n)))
    o = np.r_[c[0], c[:-1]] * np.exp(rng.normal(0, vol / 3, n))
    h = np.maximum(o, c) * np.exp(np.abs(rng.normal(0, vol / 2, n)))
    lo = np.minimum(o, c) * np.exp(-np.abs(rng.normal(0, vol / 2, n)))
    index = pd.bdate_range(end=end, periods=n) if freq == "B" else pd.date_range(end=end, periods=n, freq=freq)
    return pd.DataFrame({"Open": o, "High": h, "Low": lo, "Close": c, "Volume": 1000.0}, index=index)


def path(points, per=6, start="2024-01-01") -> pd.DataFrame:
    """Candles whose closes run in straight lines through ``points``, each candle 0.3 above and below."""
    c = []
    for a, b in zip(points[:-1], points[1:], strict=True):
        c += list(np.linspace(a, b, per, endpoint=False))
    c = np.array([*c, points[-1]])
    o = np.r_[c[0], c[:-1]]
    return pd.DataFrame({"Open": o, "High": np.maximum(o, c) + 0.3, "Low": np.minimum(o, c) - 0.3, "Close": c, "Volume": 1.0},
                        index=pd.bdate_range(start, periods=len(c)))


# -- the rules -----------------------------------------------------------------------------------------------

def test_uptrend_break_then_change_of_character_then_downtrend_breaks():
    bars = path([100, 110, 105, 115, 108, 120, 112, 104, 109, 100, 106, 96])
    r = sx.analyse(bars)
    kinds = [(e["kind"], e["dir"], e["first"]) for e in r["events"]]
    assert kinds == [("bos", "up", True), ("choch", "down", False), ("bos", "down", False), ("bos", "down", False)]
    first, turn = r["events"][0], r["events"][1]
    # The first break is the close above the 115 swing high; the turn is the close below the 108 swing low.
    assert first["level"] == pytest.approx(115.3) and turn["level"] == pytest.approx(107.7)
    for e in r["events"]:
        close = bars["Close"].iloc[e["at"]]
        assert close > e["level"] if e["dir"] == "up" else close < e["level"]
        prev = bars["Close"].iloc[e["at"] - 1]
        assert not (prev > e["level"] if e["dir"] == "up" else prev < e["level"])   # the first close through it
    assert r["trend"][-1] == "down"
    assert [s["label"] for s in r["swings"][2:]] == ["HH", "LL", "LH", "LL", "LH"]
    assert r["levels"]["up"]["price"] == pytest.approx(106.3) and r["levels"]["down"] is None


def test_a_lower_high_in_an_uptrend_is_not_a_break_of_structure():
    # The up leg tops at 120; then a lower high at 117, higher lows, and a close above 118.5 but under 120: no
    # break, though price closed above two swing highs. Only the close above 120 is one.
    bars = path([100, 104, 101, 106, 103, 112, 106, 120, 113, 117, 115, 118.5, 116, 124])
    r = sx.analyse(bars)
    assert [(e["kind"], round(e["level"], 1)) for e in r["events"]] == [("bos", 106.3), ("bos", 112.3), ("bos", 120.3)]
    assert [s["label"] for s in r["swings"]][-4:] == ["LH", "HL", "HH", "HL"]     # 118.8 is higher than 117.3
    assert r["trend"][-1] == "up"


def test_after_a_turn_down_a_close_back_above_the_top_turns_it_up_again():
    bars = path([100, 104, 101, 106, 103, 110, 104, 116, 107, 101, 112, 119])
    r = sx.analyse(bars)
    assert [(e["kind"], e["dir"], round(e["level"], 1)) for e in r["events"]] == [
        ("bos", "up", 106.3), ("bos", "up", 110.3), ("choch", "down", 103.7), ("choch", "up", 116.3)]


def test_swings_need_a_move_of_one_atr():
    bars = walk(800, seed=3)
    few, every = sx.analyse(bars, {"atr_mult": 2.0}), sx.analyse(bars, {"atr_mult": 0.0, "width": 1})
    assert len(few["swings"]) < len(sx.analyse(bars)["swings"]) < len(every["swings"])
    for prev, swing in zip(few["swings"], few["swings"][1:], strict=False):
        atr = sx.ind.atr(bars, 14).iloc[swing["i"]]
        assert abs(swing["price"] - prev["price"]) >= 2.0 * atr
    zig = sx.analyse(bars)["swings"]
    assert all(a["kind"] != b["kind"] for a, b in zip(zig, zig[1:], strict=False))     # highs and lows alternate


def test_breaks_on_the_wick_come_no_later_than_on_the_close():
    bars = walk(600, seed=11)
    close, wick = sx.analyse(bars), sx.analyse(bars, {"confirm": "wick"})
    assert len(wick["events"]) >= 1 and len(close["events"]) >= 1
    first_close, first_wick = close["events"][0], wick["events"][0]
    assert first_wick["at"] <= first_close["at"]


@pytest.mark.parametrize("params", [None, {"width": 2, "atr_mult": 0.5}, {"confirm": "wick", "width": 5}])
def test_structure_never_looks_ahead(params):
    bars = walk(700, seed=5)
    full = sx.analyse(bars, params)
    for cut in (90, 233, 480, 699):
        part = sx.analyse(bars.iloc[:cut], params)
        assert part["trend"] == full["trend"][:cut]
        assert part["events"] == [e for e in full["events"] if e["at"] < cut]
        # A swing is only on the list once the candles after it have closed.
        assert all(s["at"] - s["i"] == part["params"]["width"] and s["at"] < cut for s in part["swings"])


def test_settings_are_checked():
    assert sx.clean(None) == sx.DEFAULTS
    assert sx.clean({"width": "4"})["width"] == 4
    for bad in ({"width": 0}, {"width": 2.5}, {"atr_mult": 9}, {"atr_period": True}, {"confirm": "open"}):
        with pytest.raises(ValueError):
            sx.clean(bad)


# -- time ------------------------------------------------------------------------------------------------------

def test_candle_close_times_and_the_forming_candle():
    idx = pd.DatetimeIndex(["2026-11-27 14:15", "2026-11-27 15:15"])
    assert list(sx.bar_end(idx, "1h")) == [pd.Timestamp("2026-11-27 15:15"), pd.Timestamp("2026-11-27 15:30")]
    assert sx.bar_end(pd.DatetimeIndex(["2026-11-25"]), "1w")[0] == pd.Timestamp("2026-11-27 15:30")   # Wed → Friday
    frame = pd.DataFrame({"Close": [1.0, 2.0, 3.0]}, index=pd.DatetimeIndex(["2026-11-27 11:15", "2026-11-27 12:15", "2026-11-27 13:15"]))
    assert len(sx.closed(frame, "1h", datetime(2026, 11, 27, 13, 20))) == 2
    days = pd.DataFrame({"Close": [1.0, 2.0]}, index=pd.DatetimeIndex(["2026-11-26", "2026-11-27"]))
    assert len(sx.closed(days, "1d", datetime(2026, 11, 27, 15, 29))) == 1
    assert len(sx.closed(days, "1d", datetime(2026, 11, 27, 15, 30))) == 2


@pytest.mark.parametrize(("tf", "now", "want"), [
    ("15m", "2026-11-27 09:20", "2026-11-26 15:30"), ("15m", "2026-11-27 09:31", "2026-11-27 09:30"),
    ("15m", "2026-11-27 15:29", "2026-11-27 15:15"), ("15m", "2026-11-27 18:00", "2026-11-27 15:30"),
    ("1h", "2026-11-27 15:20", "2026-11-27 15:15"), ("1h", "2026-11-27 15:31", "2026-11-27 15:30"),
    ("1d", "2026-11-27 15:00", "2026-11-26 15:30"), ("1d", "2026-11-28 10:00", "2026-11-27 15:30"),
    ("15m", "2026-11-30 08:00", "2026-11-27 15:30"), ("1w", "2026-11-27 15:29", "2026-11-20 15:30"),
    ("1w", "2026-11-29 12:00", "2026-11-27 15:30"), ("1w", "2026-11-25 12:00", "2026-11-20 15:30"),
])
def test_last_candle_close(tf, now, want):
    assert sx.last_boundary(tf, datetime.fromisoformat(now)) == datetime.fromisoformat(want)


def test_higher_timeframe_trend_only_from_closed_candles():
    daily = walk(400, seed=21, end="2026-11-27")
    trend = sx.trend_series(daily)
    day = daily.index[-5]
    prev = daily.index[-6]
    intraday = pd.DatetimeIndex([day + pd.Timedelta(hours=9, minutes=15), day + pd.Timedelta(hours=14, minutes=15),
                                 day + pd.Timedelta(hours=15, minutes=15)])
    got = sx.trend_on(intraday, "1h", daily, "1d")
    # Morning and afternoon hours see yesterday's close; the 15:15 candle closes with the day and sees today's.
    assert list(got) == [trend[prev], trend[prev], trend[day]]
    weeks = sx.weekly(daily)
    on_days = sx.trend_on(daily.index, "1d", weeks, "1w")
    wk = sx.trend_series(weeks)
    for d in daily.index[-15:]:
        monday = d.normalize() - pd.Timedelta(days=d.weekday())
        expect_week = monday if d.weekday() == 4 else monday - pd.Timedelta(days=7)
        assert on_days[d] == (wk[expect_week] if expect_week in wk.index else None), d


# -- the scanner -----------------------------------------------------------------------------------------------

class FakeNotifier:
    def __init__(self):
        self.sent, self.log, self.last_error = [], [], None

    def telegram_target(self, require_alerts=True):
        return ("token", "chat")

    def deliver(self, target, text):
        self.sent.append(text)

    def record(self, title, body="", level="info"):
        self.log.append(title)


def scripted_daily(n_extra: int) -> pd.DataFrame:
    """An uptrend with a clear last swing low, then ``n_extra`` candles of the final fall through it."""
    pts = [100, 110, 105, 115, 108, 120, 113]
    base = path(pts, per=6, start="2026-06-01")
    fall = path([113, 104], per=6, start=(base.index[-1] + pd.offsets.BDay()).strftime("%Y-%m-%d")).iloc[1:1 + n_extra]
    return pd.concat([base, fall])


def test_scanner_notes_first_then_sends_a_new_change_of_character_once(tmp_path):
    state = {"n": 0}

    def fetch(symbol, interval="1d"):
        return scripted_daily(state["n"])

    clock = {"now": datetime(2026, 11, 27, 18, 0)}
    notifier = FakeNotifier()
    watch = StructureWatch(None, notifier, path=tmp_path / "w.json", fetch=fetch, now=lambda: clock["now"],
                           background=False, sleep=lambda s: None)
    watch.configure({"symbols": ["RELIANCE.NS"], "timeframes": ["1d"], "alerts": True, "watch": True})
    bars = scripted_daily(6)
    turn_at = next(e["at"] for e in sx.analyse(bars)["events"] if e["kind"] == "choch")
    state["n"] = turn_at - len(scripted_daily(0)) + 1          # the fall up to and including the turn candle
    done = watch.scan(force=True)
    assert done["new"] == [] and notifier.sent == []           # first look: noted, not sent
    row = watch.view()["rows"][0]["timeframes"]["1d"]
    assert row["last"]["kind"] == "choch" and row["source"].startswith("Yahoo") and "not logged in" in row["source"]
    # Read again after a change of settings resets what was seen: still silent the first time.
    state["n"] += 1
    done = watch.scan(force=True)
    assert notifier.sent == []
    # A fresh symbol list starts silent; a new break on the newest candle then goes out once.
    watch2 = StructureWatch(None, notifier, path=tmp_path / "w2.json", fetch=fetch, now=lambda: clock["now"],
                            background=False, sleep=lambda s: None)
    watch2.configure({"symbols": ["RELIANCE.NS"], "timeframes": ["1d"], "alerts": True, "watch": True})
    state["n"] = turn_at - len(scripted_daily(0))               # one candle before the turn
    watch2.scan(force=True)
    assert notifier.sent == []
    state["n"] += 1
    done = watch2.scan(force=True)
    assert len(done["new"]) == 1 and done["new"][0]["kind"] == "choch" and done["new"][0]["dir"] == "down"
    assert len(notifier.sent) == 1 and "Change of character down" in notifier.sent[0] and "RELIANCE" in notifier.sent[0]
    watch2.scan(force=True)
    assert len(notifier.sent) == 1                              # sent once


def test_scanner_waits_for_the_candle_and_skips_holidays(tmp_path):
    calls = []

    def fetch(symbol, interval="1d"):
        calls.append(interval)
        return walk(300, seed=2, end="2026-11-27")

    clock = {"now": datetime(2026, 11, 27, 15, 35)}
    watch = StructureWatch(None, FakeNotifier(), path=tmp_path / "w.json", fetch=fetch, now=lambda: clock["now"],
                           background=False, sleep=lambda s: None, is_trading_day=lambda d: d.day != 26)
    watch.tick()
    assert calls == []                                          # off until the user turns it on
    watch.configure({"symbols": ["TCS.NS"], "timeframes": ["1d"], "watch": True})
    watch.tick()                                                # 15:35: today's close is not out yet → yesterday's
    assert watch._state["checked"]["1d"] == "2026-11-26 15:30" and len(calls) == 1
    watch.tick()
    assert len(calls) == 1
    clock["now"] = datetime(2026, 11, 27, 15, 46)
    watch.tick()
    assert watch._state["checked"]["1d"] == "2026-11-27 15:30" and len(calls) == 2
    # A holiday: today's candles never close, so nothing is read for them.
    clock["now"] = datetime(2026, 11, 26, 16, 0)
    watch._state["checked"] = {}
    watch.tick()
    assert watch._state["checked"]["1d"] == "2026-11-26 15:30" and len(calls) == 2


def test_symbol_list_is_checked():
    assert symbols_of("NSE:RELIANCE, ^NSEI BSE:TCS ^NSEI") == ["RELIANCE.NS", "^NSEI", "TCS.BO"]
    with pytest.raises(ValueError):
        symbols_of(["X" + str(i) + ".NS" for i in range(51)])
    with pytest.raises(ValueError):
        symbols_of(["AAPL"])


# -- the study ------------------------------------------------------------------------------------------------

def test_study_buys_at_the_next_open_and_counts_failures():
    bars = path([100, 110, 105, 115, 108, 120, 113, 104, 109, 100, 112, 96, 118], per=6)
    r = sx.study({"A.NS": bars}, horizons=(1, 5), min_cases=1)
    events = [e for e in sx.analyse(bars)["events"] if not e["first"]]
    assert sum(g["seen"] for g in r["groups"] if g["parent"] is None) == len(events)
    for row in r["recent"]:
        e = next(e for e in events if bars.index[e["at"]].strftime("%Y-%m-%d") == row["date"] and e["kind"] == row["kind"])
        t = e["at"]
        assert row["entry"] == pytest.approx(round(bars["Open"].iloc[t + 1], 2))
        if "5" in row["after"]:
            assert row["after"]["5"] == pytest.approx(round((bars["Close"].iloc[t + 5] / bars["Open"].iloc[t + 1] - 1) * 100, 2), abs=0.011)


def test_study_on_random_walks_finds_no_edge():
    frames = {f"S{k}.NS": walk(1500, seed=100 + k, drift=0.0) for k in range(8)}
    r = sx.study(frames, horizons=(5, 10))
    keys = [a["verdict"]["key"] for g in r["groups"] for a in g["after"].values()]
    strong = [k for k in keys if k in ("more", "less")]
    assert len(strong) <= 1, strong
    assert r["stocks"] == 8 and r["normal"]["5"]["up"]["cases"] > 8000


# -- the API and the chart's saved settings -------------------------------------------------------------------

@pytest.fixture
def client(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from desk.server import create_app
    from desk.settings import Settings

    monkeypatch.setenv("BHARAT_DESK_HOME", str(tmp_path / "desk"))

    def fetch(symbol, interval="1d"):
        if interval == "1d":
            return walk(1500, seed=sum(map(ord, symbol)), end="2026-11-27")
        return walk(1500, seed=7, end="2026-11-27 15:15", freq="15min" if interval == "15m" else "1h")

    app = create_app(settings=Settings(tmp_path / "settings.json"), token="t", fetch=fetch)
    app.state.indices._state.setdefault("lists", {})["nifty50"] = [{"symbol": f"S{k}.NS", "name": f"S{k}"} for k in range(4)]
    with TestClient(app, headers={"X-Desk-Token": "t"}) as test_client:
        yield test_client
    app.state.price_alerts.stop()
    app.state.kite.disconnect()


def test_api_structure_list_symbol_and_study(client):
    view = client.get("/api/structure").json()
    assert view["watch"] is False and view["timeframes"] == ["15m", "1h", "1d", "1w"]
    assert "error" in client.put("/api/structure", json={"symbols": "^GSPC"}).json()
    assert "error" in client.put("/api/structure", json={"params": {"width": 0}}).json()
    saved = client.put("/api/structure", json={"symbols": "RELIANCE.NS ^NSEI", "alert_kinds": ["choch"]}).json()
    assert saved["symbols"] == ["RELIANCE.NS", "^NSEI"] and saved["alert_kinds"] == ["choch"]
    one = client.get("/api/structure/symbol", params={"symbol": "RELIANCE.NS"}).json()
    assert [r["tf"] for r in one["rows"]] == ["15m", "1h", "1d", "1w"]
    assert all(r["source"].startswith("Yahoo") for r in one["rows"]), one["rows"]
    assert one["summary"]
    started = client.post("/api/structure/study", json={"source": "nifty50", "years": 4, "days": 7}).json()
    job_id = started["job"]["id"]
    for _ in range(300):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in ("done", "error"):
            break
        time.sleep(0.1)
    assert job["status"] == "done", job.get("error")
    r = job["result"]
    assert r["stocks"] == 4 and r["days"] == 7 and 7 in r["horizons"] and "next day's open" in r["note"]
    assert "error" in client.post("/api/structure/study", json={"source": "nifty50", "days": 0}).json()


def test_chart_layout_keeps_structure_settings():
    out = clean_layout({"structure": {"on": True, "swings": False, "width": 3, "atrMult": 1.5, "confirm": "wick"}})
    assert out["structure"] == {"on": True, "swings": False, "width": 3, "atrMult": 1.5, "confirm": "wick"}
    with pytest.raises(ValueError):
        clean_layout({"structure": {"on": [1]}})


# -- the browser's copy ---------------------------------------------------------------------------------------

@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("params", [{}, {"width": 2, "atr_mult": 0.5, "atr_period": 10}, {"confirm": "wick", "width": 4, "atr_mult": 0}])
def test_js_structure_matches_the_python_one(params):
    bars = walk(1500, seed=9)
    rows = [{"time": int(t.value // 10**9), "open": r.Open, "high": r.High, "low": r.Low, "close": r.Close, "volume": r.Volume}
            for t, r in zip(bars.index, bars.itertuples(), strict=True)]
    js_params = {{"width": "width", "atr_mult": "atrMult", "atr_period": "atrPeriod", "confirm": "confirm"}[k]: v for k, v in params.items()}
    module = (ROOT / "desk/static/chartdesk/structure.js").as_uri()
    script = """
      import * as s from "MODULE";
      import { readFileSync } from "node:fs";
      const { bars, params } = JSON.parse(readFileSync(0, "utf8"));
      console.log(JSON.stringify(s.analyse(bars, params)));
    """.replace("MODULE", module)
    done = subprocess.run(["node", "--input-type=module", "-e", script], input=json.dumps({"bars": rows, "params": js_params}),
                          capture_output=True, text=True, check=True)
    js = json.loads(done.stdout)
    py = sx.analyse(bars, params)
    assert len(py["events"]) > 20
    assert js["trend"] == py["trend"]
    assert [(e["at"], e["kind"], e["dir"], e["swing"], e["first"]) for e in js["events"]] == \
        [(e["at"], e["kind"], e["dir"], e["swing"], e["first"]) for e in py["events"]]
    assert [(s["kind"], s["i"], s["at"], s["label"], s["broken"]) for s in js["swings"]] == \
        [(s["kind"], s["i"], s["at"], s["label"], s["broken"]) for s in py["swings"]]
    for a, b in zip(js["events"], py["events"], strict=True):
        assert a["level"] == pytest.approx(b["level"], rel=1e-12)
    for side in ("up", "down"):
        assert (js["levels"][side] is None) == (py["levels"][side] is None)
