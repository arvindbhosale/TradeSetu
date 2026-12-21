"""Index stocks flow: desk/indexflow.py."""

import csv
import io
import json
from datetime import date, datetime

import pytest

from desk import market
from desk.indexflow import (
    IndexFlow,
    IndexFlowError,
    Weights,
    agreement,
    effective_weights,
    parse_nse_rows,
    summarise,
    weights_from_rows,
    workbook,
)

IST = market.IST
FUT = {"exchange": "NFO", "tradingsymbol": "NIFTY26DECFUT", "lot_size": 65, "expiry": "2026-12-29"}


class FakeListener:
    def __init__(self, keys):
        self.keys = list(keys)
        self.closed = False

    def set_keys(self, keys):
        self.keys = list(keys)

    def close(self):
        self.closed = True


class FakeStream:
    def __init__(self):
        self.hooks, self.listeners = [], []

    def on_tick(self, hook):
        self.hooks.append(hook)

    def listen(self, keys):
        self.listeners.append(FakeListener(keys))
        return self.listeners[-1]

    def status(self):
        return {"state": "live", "reason": ""}

    def push(self, key, tick):
        for hook in self.hooks:
            hook(key, tick)


class Clock:
    def __init__(self, at):
        self.at = at

    def __call__(self):
        return self.at


def at(hh, mm, ss=0):
    return datetime(2026, 12, 21, hh, mm, ss, tzinfo=IST)


def make(tmp_path, nse=None, bse_members=None):
    clock = Clock(at(9, 10))
    stream = FakeStream()
    weights = Weights(tmp_path / "indexflow" / "weights.json", nse=nse, bse_members=bse_members, now=clock)
    flow = IndexFlow(stream, weights, lambda name, day: FUT if name == "NIFTY" else (_ for _ in ()).throw(ValueError("none")),
                     tmp_path / "indexflow", now=clock)
    return flow, stream, clock


def nse_row(sym, ffmc, last, prev, stamp="2026-12-21 15:30:00"):
    return {"priority": 0, "symbol": sym, "ffmc": ffmc, "lastPrice": last, "previousClose": prev, "lastUpdateTime": stamp}


# -- weights ------------------------------------------------------------------------------------------------------

def test_effective_weights_follow_price_since_they_were_read():
    w = effective_weights({"A": [50, 100.0], "B": [50, 100.0]}, {"A": 110.0, "B": 90.0})
    assert w["A"] == pytest.approx(0.55) and w["B"] == pytest.approx(0.45)
    # No price kept (typed by the user): used as typed.
    assert effective_weights({"A": [30, None], "B": [10, None]}, {"A": 5.0}) == {"A": 0.75, "B": 0.25}
    assert effective_weights({}, {}) == {}


def test_nse_rows_both_shapes_and_previous_close_weights():
    new = {"data": {"aduCount": {}, "data": [{"priority": 1, "symbol": "NIFTY 50", "ffmc": None, "lastPrice": 1},
                                             nse_row("HDFCBANK", 300.0, 110.0, 100.0), nse_row("M&M", 100.0, 50.0, 50.0),
                                             nse_row("bad sym", 5.0, 1.0, 1.0)]}}
    old = {"data": [nse_row("HDFCBANK", 300.0, 110.0, 100.0)]}
    rows = parse_nse_rows(new)
    assert [r["symbol"] for r in rows] == ["HDFCBANK", "M&M"]
    assert parse_nse_rows(old)[0]["symbol"] == "HDFCBANK"
    # During the day NSE's market cap is at today's price: weights move back to the previous close.
    w, as_of = weights_from_rows(rows, None, date(2026, 12, 21), intraday=True)
    assert w["HDFCBANK"][0] == pytest.approx(300 * 100 / 110 / (300 * 100 / 110 + 100) * 100, abs=1e-3)
    assert w["HDFCBANK"][1] == 100.0 and as_of == "close before 2026-12-21"
    # Before the open the data is the last close's.
    w, as_of = weights_from_rows(rows, None, date(2026, 12, 22), intraday=False)
    assert w["HDFCBANK"] == [75.0, 110.0] and as_of == "2026-12-21"


def test_weights_built_in_lists_and_own_list(tmp_path):
    flow, _, _ = make(tmp_path)
    w = flow.weights
    assert len(w.members("NIFTY")) == 50 and len(w.members("SENSEX")) == 30
    assert w.get("NIFTY")["mode"] == "exchange"
    own = w.set_own("NIFTY", "HDFCBANK 12.5\nICICIBANK, 10\n\nnse:reliance\t7%")
    assert own["mode"] == "own" and set(own["stocks"]) == {"HDFCBANK", "ICICIBANK", "RELIANCE"}
    assert own["stocks"]["RELIANCE"] == [7.0, None]
    for bad, why in (("HDFCBANK", "SYMBOL WEIGHT"), ("HDFCBANK x\nA 1", "number"), ("HDFCBANK 0\nA 1", "above 0"),
                     ("A 1\nA 2", "twice"), ("A 1", "at least 2"), ("bad! 1\nA 1", "not an NSE symbol")):
        with pytest.raises(IndexFlowError, match=why):
            w.set_own("NIFTY", bad)
    with pytest.raises(IndexFlowError):
        w.set_own("BANKNIFTY", "A 1\nB 1")
    # Kept on disk.
    again = Weights(tmp_path / "indexflow" / "weights.json")
    assert again.get("NIFTY")["mode"] == "own"


def test_weights_refresh_from_nse_and_keep_last_on_failure(tmp_path):
    calls = []
    nifty = [nse_row(f"S{i}", 100.0 + i, 10.0, 10.0, "2026-12-19 15:30:00") for i in range(48)] + \
            [nse_row("HDFCBANK", 1000.0, 10.0, 10.0, "2026-12-19 15:30:00"), nse_row("SBIN", 500.0, 10.0, 10.0, "2026-12-19 15:30:00")]

    class Nse:
        fail = False

        def json(self, path, params):
            calls.append((path, params))
            if self.fail:
                raise OSError("refused")
            if path.startswith("NextApi"):
                if params["symbol"] == "NIFTY 100":
                    return {"data": {"data": [nse_row("EXTRA", 50.0, 10.0, 10.0, "2026-12-19 15:30:00")]}}
                raise OSError("new address down")         # the older address answers instead
            return {"data": nifty}

    nse = Nse()
    flow, _, clock = make(tmp_path, nse=nse, bse_members=lambda: ["HDFCBANK.NS", "SBIN.NS", "EXTRA.NS"] + [f"S{i}.NS" for i in range(25)])
    clock.at = at(8, 30)
    w = flow.weights
    assert w.due()
    w.refresh()
    nifty_w = w.get("NIFTY")
    assert nifty_w["checked"] == "2026-12-21" and nifty_w["as_of"] == "2026-12-19" and len(nifty_w["stocks"]) == 50
    assert sum(v[0] for v in nifty_w["stocks"].values()) == pytest.approx(100, abs=0.01)
    sensex = w.get("SENSEX")
    assert set(sensex["stocks"]) >= {"HDFCBANK", "SBIN", "EXTRA"} and len(sensex["stocks"]) == 28
    assert sensex["stocks"]["HDFCBANK"][0] > sensex["stocks"]["SBIN"][0]
    assert not w.due()
    # Next day NSE refuses: the last list stays and the reason is shown.
    clock.at = datetime(2026, 12, 22, 8, 30, tzinfo=IST)
    nse.fail = True
    w.refresh()
    assert w.get("NIFTY")["stocks"] == nifty_w["stocks"] and "Could not read" in w.get("NIFTY")["error"]
    # Own lists are not overwritten by the daily read.
    nse.fail = False
    w.set_own("SENSEX", "HDFCBANK 60\nSBIN 40")
    w.refresh(force=True)
    assert w.get("SENSEX")["mode"] == "own" and set(w.get("SENSEX")["stocks"]) == {"HDFCBANK", "SBIN"}
    back = w.use_exchange("SENSEX")
    assert back["mode"] == "exchange" and len(back["stocks"]) == 28


# -- recording ----------------------------------------------------------------------------------------------------

def record_day(tmp_path):
    flow, stream, clock = make(tmp_path)
    flow.weights.set_own("NIFTY", "AAA 60\nBBB 40")
    flow.set_prefs({"indexes": ["NIFTY"]})
    clock.at = at(9, 14)
    flow.tick()
    keys = set(stream.listeners[-1].keys)
    assert keys == {"NSE:NIFTY 50", "NSE:AAA", "NSE:BBB", "NFO:NIFTY26DECFUT"}

    def push(key, when, **tick):
        clock.at = when
        stream.push(key, tick)

    # 09:15 — everyone opens at the previous close. Index 1000 = 0.6 × A + 0.4 × B in returns.
    push("NSE:NIFTY 50", at(9, 15, 1), ltp=1000.0, close=1000.0)
    push("NSE:AAA", at(9, 15, 1), ltp=100.0, close=100.0, volume=1000, bid=99.9, ask=100.0, buy_qty=5000, sell_qty=7000)
    push("NSE:BBB", at(9, 15, 1), ltp=200.0, close=200.0, volume=500, bid=199.9, ask=200.0)
    push("NFO:NIFTY26DECFUT", at(9, 15, 1), ltp=1005.0, close=1001.0, volume=650, bid=1004.9, ask=1005.0)
    # AAA: 1000 shares traded at the offer (bought), price up 1 %.
    push("NSE:AAA", at(9, 15, 2), ltp=101.0, close=100.0, volume=2000, bid=100.9, ask=101.0, buy_qty=6000, sell_qty=4000)
    # BBB: 500 sold at the bid, price down 0.5 %.
    push("NSE:BBB", at(9, 15, 2), ltp=199.0, close=200.0, volume=1000, bid=199.0, ask=199.1)
    push("NFO:NIFTY26DECFUT", at(9, 15, 3), ltp=1007.0, volume=1300, bid=1006.9, ask=1007.0)
    push("NSE:NIFTY 50", at(9, 15, 3), ltp=1004.0, close=1000.0)
    # 09:16 — AAA is sold heavily but its price holds: selling absorbed.
    for i in range(5):
        push("NSE:AAA", at(9, 16, 10 + i), ltp=101.0, close=100.0, volume=2000 + 400_000 * (i + 1), bid=101.0, ask=101.1)
    push("NSE:NIFTY 50", at(9, 16, 20), ltp=1004.0, close=1000.0)
    clock.at = at(9, 17, 5)
    flow.tick()                       # the clock closes the quiet minute
    return flow, stream, clock


def test_records_minutes_seconds_and_meta(tmp_path):
    flow, _, _ = record_day(tmp_path)
    folder = tmp_path / "indexflow" / "2026-12-21"
    lines = [json.loads(x) for x in (folder / "minutes.jsonl").read_text().splitlines()]
    assert [x["t"] for x in lines] == ["09:15", "09:16"]
    a = lines[0]["s"]["AAA"]
    assert a[:4] == [100.0, 101.0, 100.0, 101.0] and a[4] == 1000 and a[5] == 0 and a[6] == 101000.0
    assert a[8:] == [6000, 4000]
    b = lines[0]["s"]["BBB"]
    assert b[4] == 0 and b[5] == 500 and b[7] == 99500.0
    assert lines[0]["i"]["NIFTY"] == [1000.0, 1004.0, 1000.0, 1004.0]
    assert lines[0]["f"]["NIFTY"][4] == 650                     # the future's 650 at the offer
    # The first 400,000 traded at the offer seen before (bought), the next 1,600,000 at the bid (sold).
    assert lines[1]["s"]["AAA"][4:6] == [400_000, 1_600_000]
    meta = json.loads((folder / "meta.json").read_text())
    assert meta["prev"]["AAA"] == 100.0 and meta["prev"]["#NIFTY"] == 1000.0
    assert meta["indexes"]["NIFTY"]["future"] == "NFO:NIFTY26DECFUT" and meta["indexes"]["NIFTY"]["lot_size"] == 65
    rows = list(csv.reader(io.StringIO((folder / "seconds.csv").read_text())))
    assert rows[0][0] == "time" and rows[1][1] == "NIFTY"
    # Second 09:15:02: A +1 % × 0.6 × 1000 = 6, B −0.5 % × 0.4 × 1000 = −2 → 4 points, as the index.
    second = next(r for r in rows if r[0] == "09:15:02")
    assert float(second[5]) == pytest.approx(4.0)
    assert flow.days() == ["2026-12-21"]


def test_view_points_lean_flags_and_agreement(tmp_path):
    flow, _, clock = record_day(tmp_path)
    view = flow.build("NIFTY", window=1)
    t = view["totals"]
    assert t["index_points"] == pytest.approx(4.0) and t["stock_points"] == pytest.approx(4.0) and t["gap"] == pytest.approx(0)
    rows = {r["symbol"]: r for r in view["rows"]}
    assert rows["AAA"]["points"] == pytest.approx(6.0) and rows["BBB"]["points"] == pytest.approx(-2.0)
    assert rows["AAA"]["flag"] == "selling absorbed"           # sold hard in the last minute, price did not fall
    assert rows["BBB"]["flag"] == ""
    assert view["series"][0]["future_delta"] == 650 and t["future_lots"] == pytest.approx(10.0)
    assert t["win_lean"] < 0 and t["future_win_lots"] == 0
    assert view["rows"][0]["symbol"] == "AAA"                  # biggest impact first
    assert agreement({"future_win_lots": 5, "win_lean": -30}, 20).startswith("Disagree")
    assert agreement({"future_win_lots": 5, "win_lean": 30}, 20).startswith("Agree")
    assert agreement({"future_win_lots": None, "win_lean": 30}, 20) == ""
    with pytest.raises(IndexFlowError):
        flow.build("BANKNIFTY")
    with pytest.raises(IndexFlowError):
        flow.build("NIFTY", day="21-12-2026")
    empty = flow.build("NIFTY", day="2026-12-18")
    assert empty["rows"][0]["price"] is None and "Nothing was recorded" in " ".join(empty["notes"])


def test_off_and_keep_days(tmp_path):
    flow, stream, clock = make(tmp_path)
    flow.set_prefs({"on": False})
    clock.at = at(10, 0)
    flow.tick()
    assert not stream.listeners
    with pytest.raises(IndexFlowError):
        flow.set_prefs({"keep_days": "x"})
    for d in ("2026-12-10", "2026-12-11", "2026-12-12"):
        (tmp_path / "indexflow" / d).mkdir(parents=True)
        (tmp_path / "indexflow" / d / "minutes.jsonl").write_text("")
    flow.set_prefs({"keep_days": 2})
    flow.prune(date(2026, 12, 21))
    assert flow.days() == ["2026-12-12", "2026-12-11"]
    assert IndexFlow(stream, flow.weights, lambda n, d: FUT, tmp_path / "indexflow").prefs == {"on": False, "indexes": ["NIFTY", "SENSEX"], "keep_days": 2}


def test_summarise_handles_empty_day():
    view = summarise("NIFTY", {}, [], 15, 20, 0.05)
    assert view["rows"] == [] and view["totals"]["agree"] == ""


def test_excel_workbook(tmp_path):
    from openpyxl import load_workbook

    flow, _, _ = record_day(tmp_path)
    data = workbook(flow, "NIFTY", "2026-12-21", "2026-12-21")
    wb = load_workbook(io.BytesIO(data), read_only=True)
    assert wb.sheetnames == ["About", "Minutes", "Stocks by minute", "Day summary", "Future by minute", "Weights", "Seconds"]
    minutes = list(wb["Minutes"].iter_rows(values_only=True))
    assert minutes[0][0] == "Day" and len(minutes) == 3 and minutes[1][3] == pytest.approx(4.0)
    stocks = list(wb["Stocks by minute"].iter_rows(values_only=True))
    assert len(stocks) == 1 + 3 and stocks[1][2] == "AAA"
    assert len(list(wb["Seconds"].iter_rows(values_only=True))) > 3
    with pytest.raises(IndexFlowError, match="Nothing was recorded"):
        workbook(flow, "NIFTY", "2026-12-01", "2026-12-05")
    with pytest.raises(IndexFlowError):
        workbook(flow, "NIFTY", "bad", "")


def test_routes(tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from desk.server import create_app
    from desk.settings import Settings

    app = create_app(settings=Settings(tmp_path / "s.json"), token="t", fetch=lambda symbol, interval="1d": None)
    flow, _, _ = record_day(tmp_path)
    app.state.index_flow = flow
    with TestClient(app, headers={"X-Desk-Token": "t"}) as client:
        view = client.get("/api/tools/indexflow?name=NIFTY&day=2026-12-21&window=1").json()
        assert view["totals"]["stock_points"] == pytest.approx(4.0) and view["label"] == "Nifty 50"
        assert client.get("/api/tools/indexflow?name=XYZ").status_code == 400
        saved = client.put("/api/tools/indexflow/weights", json={"name": "SENSEX", "text": "HDFCBANK 60\nSBIN 40"}).json()
        assert saved["mode"] == "own"
        assert client.put("/api/tools/indexflow/weights", json={"name": "SENSEX", "text": "HDFCBANK"}).status_code == 400
        assert client.get("/api/tools/indexflow/weights?name=SENSEX").json()["stocks"]["SBIN"] == [40.0, None]
        assert client.put("/api/tools/indexflow/prefs", json={"keep_days": 30}).json()["keep_days"] == 30
        r = client.get("/api/tools/indexflow/export.xlsx?name=NIFTY&start=2026-12-21")
        assert r.status_code == 200 and "nifty-stocks-flow-2026-12-21.xlsx" in r.headers["content-disposition"]
        assert client.get("/api/tools/indexflow/export.xlsx?name=NIFTY&start=2026-11-01").status_code == 400
