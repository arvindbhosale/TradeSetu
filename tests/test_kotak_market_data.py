"""Kotak Neo charts and prices as Kotak's servers answer them: empty ranges as 400 faults, 429 under load, a
five-year limit and per-interval range limits, index names, and quotes and candles sent with the consumer key alone."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from desk.brokers import kotak
from tests.test_brokers_kotak_shoonya import kotak_broker

HISTORY = "/market-data/1.0/historical/details"
NO_DATA = (400, {"status": "ERROR", "fault": {"code": 400, "message": "No data found"}})


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(kotak._time, "sleep", lambda s: None)
    monkeypatch.setattr(kotak, "CANDLE_PACE", kotak._Pace(0.0001, 1000))


class Script:
    """Answers candle requests one by one from a function of the request's params."""

    def __init__(self, answer):
        self.answer, self.sent = answer, []

    def __call__(self, method, url, **kw):
        self.sent.append((method, url, kw))
        if url.split("?")[0].endswith(HISTORY):
            return self.answer(kw.get("params") or {}, len(self.sent))
        return 404, {"stat": "Not_Ok", "emsg": f"no fake for {url}"}


def candle(day: str, close: float = 100.0):
    return [f"{day}T09:15:00+0530", close, close + 1, close - 1, close, 10]


def scripted(tmp_path, answer):
    broker, _ = kotak_broker(tmp_path, {})
    script = Script(answer)
    broker._http = script
    return broker, script


def test_an_empty_weekend_range_is_no_candles_not_a_failed_chart(tmp_path):
    def answer(params, _):
        if params["fromdate"] >= "2026-12-12":        # the last range lands on Saturday 12 and Sunday 13 Dec
            return NO_DATA
        return 200, {"status": "success", "data": {"candles": [candle(params["fromdate"])]}}

    broker, script = scripted(tmp_path, answer)
    rows = broker.candles("NSE:RELIANCE", "5m", datetime(2026, 11, 1), datetime(2026, 12, 13, 15, 30))
    assert rows and all(r["date"] < "2026-12-12" for r in rows)
    assert len(script.sent) == 2


def test_candles_go_with_the_consumer_key_alone(tmp_path):
    broker, script = scripted(tmp_path, lambda p, _: (200, {"status": "success", "data": {"candles": []}}))
    broker.candles("NSE:RELIANCE", "5m", datetime(2026, 12, 15), datetime(2026, 12, 17, 15, 30))
    headers = script.sent[-1][2]["headers"]
    assert headers["Authorization"] == "ck"
    assert not {"Auth", "Sid", "neo-fin-key"} & set(headers)
    # account calls still carry the session
    broker._http = lambda m, u, **kw: (script.sent.append((m, u, kw)), (200, {"stat": "Ok", "data": []}))[1]
    broker.positions()
    assert script.sent[-1][2]["headers"]["Auth"] == "trade-tok" and script.sent[-1][2]["headers"]["Sid"] == "sid-1"


def test_day_candles_stay_inside_five_years_and_180_day_ranges(tmp_path):
    broker, script = scripted(tmp_path, lambda p, _: (200, {"status": "success", "data": {"candles": [candle(p["todate"])]}}))
    now = datetime.now()
    broker.candles("NSE:RELIANCE", "1d", now - timedelta(days=1990), now)
    ranges = [(datetime.fromisoformat(kw["params"]["fromdate"]), datetime.fromisoformat(kw["params"]["todate"]))
              for _, _, kw in script.sent]
    assert all(kw["params"]["interval"] == "D" for _, _, kw in script.sent)
    assert ranges[0][0].date() > (now - timedelta(days=5 * 365 + 2)).date()
    assert all((b - a).days < 180 for a, b in ranges)


def test_hourly_candles_use_kotak_90_day_ranges(tmp_path):
    broker, script = scripted(tmp_path, lambda p, _: (200, {"status": "success", "data": {"candles": []}}))
    broker.candles("NSE:RELIANCE", "1h", datetime(2026, 1, 1), datetime(2026, 12, 17))
    assert script.sent[0][2]["params"]["interval"] == "60min"
    assert len(script.sent) == 4            # 350 days in ranges of 89 days, not 13 ranges of 29


def test_too_many_requests_is_tried_again(tmp_path):
    def answer(params, count):
        if count <= 2:
            return 429, {"fault": {"code": 429, "message": "too many request received"}}
        return 200, {"status": "success", "data": {"candles": [candle("2026-12-17")]}}

    broker, script = scripted(tmp_path, answer)
    rows = broker.candles("NSE:RELIANCE", "5m", datetime(2026, 12, 17), datetime(2026, 12, 17, 15, 30))
    assert len(rows) == 1 and len(script.sent) == 3


def test_a_real_refusal_says_what_kotak_said(tmp_path):
    broker, _ = scripted(tmp_path, lambda p, _: (400, {"status": "ERROR", "fault": {"code": 400,
                                                                                     "message": "Invalid neosymbol"}}))
    with pytest.raises(kotak.KiteError, match="Invalid neosymbol"):
        broker.candles("NSE:RELIANCE", "5m", datetime(2026, 12, 17), datetime(2026, 12, 17, 15, 30))


def test_index_candles_try_the_upper_case_name(tmp_path):
    def answer(params, _):
        if params["neosymbol"] == "nse_cm|INDIA VIX":
            return 200, {"status": "success", "data": {"candles": [candle("2026-12-17", 14.0)]}}
        return 400, {"status": "ERROR", "fault": {"code": 400, "message": "Invalid neosymbol"}}

    broker, script = scripted(tmp_path, answer)
    rows = broker.candles("NSE:INDIA VIX", "1d", datetime(2026, 12, 10), datetime(2026, 12, 17))
    assert rows[-1]["close"] == 14.0
    assert [kw["params"]["neosymbol"] for _, _, kw in script.sent] == ["nse_cm|India VIX", "nse_cm|INDIA VIX"]


def test_index_quote_is_matched_when_kotak_echoes_another_spelling(tmp_path):
    answers = {("GET", "/all"): (200, [{"exchange": "nse_cm", "exchange_token": "26000", "display_symbol": "NIFTY",
                                        "ltp": "25950.5", "ohlc": {"close": "25900"}}])}
    broker, http = kotak_broker(tmp_path, answers)
    assert broker.ltp(["NSE:NIFTY 50"]) == {"NSE:NIFTY 50": 25950.5}
    assert "nse_cm|Nifty%2050" in http.sent[-1][1]
    assert not {"Auth", "Sid"} & set(http.sent[-1][2]["headers"])


def test_positions_show_when_quotes_are_refused(tmp_path):
    answers = {("GET", "/quick/user/positions"): (200, {"stat": "Ok", "data": [
                   {"exSeg": "nse_cm", "tok": "2885", "trdSym": "RELIANCE-EQ", "prod": "CNC", "flBuyQty": "10",
                    "flSellQty": "0", "buyAmt": "15000", "sellAmt": "0"}]}),
               ("GET", "/all"): (200, {"stat": "Not_Ok", "emsg": "Invalid scrip", "stCode": 1009})}
    broker, _ = kotak_broker(tmp_path, answers)
    [position] = broker.positions()
    assert position["quantity"] == 10 and position["last_price"] is None


def test_index_rows_in_the_cash_file_do_not_shadow_the_named_indices():
    text = ("pSymbol,pExchSeg,pTrdSymbol,pSymbolName,pGroup,pISIN,lLotSize,dTickSize \n"
            "500325,bse_cm,RELIANCE,RELIANCE,A,INE002A01018,1,5\n"
            "1,bse_cm,SENSEX,SENSEX,,,1,1\n")
    rows = list(kotak.contracts(text, "bse_cm"))
    assert [(r.symbol, r.kind) for r in rows] == [("RELIANCE", "EQ")]


def test_pace_spaces_steady_requests(monkeypatch):
    slept, clock = [], [0.0]
    monkeypatch.setattr(kotak._time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(kotak._time, "sleep", lambda s: slept.append(s))
    pace = kotak._Pace(1.0, 2)
    for _ in range(4):
        pace.wait()
    assert slept == [pytest.approx(1.0), pytest.approx(2.0)]

