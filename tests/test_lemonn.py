"""Lemonn: browser sign-in with an Ed25519 signature, symbols, orders, account figures, candles and the price loop."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519

from desk.brokers import BROKERS, Switch, lemonn, lemonnfeed
from desk.brokers.instruments import MasterCache
from desk.kite import KiteError
from desk.livefeed import KiteStream, feed_for
from tests.test_brokers import adapter
from tests.test_upstox import wait_for

IST = timezone(timedelta(hours=5, minutes=30))
SEED = "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"   # RFC 8032 test key 1


def ms(day):
    return int(datetime(day.year, day.month, day.day, 15, 30, tzinfo=IST).timestamp() * 1000)


def rows():
    def fo(kind, strike, day, weekly, token, under="NIFTY", seg="NSE_FO"):
        return {"segment": seg, "instrument_type": kind, "instrument_key": f"{seg}|{token}", "exchange_token": token,
                "trading_symbol": "x", "underlying_symbol": under, "expiry": ms(day), "strike_price": strike,
                "lot_size": 75 if under == "NIFTY" else 20, "tick_size": 5.0, "weekly": weekly}
    return [
        {"segment": "NSE_EQ", "instrument_type": "EQ", "instrument_key": "NSE_EQ|INE002A01018", "exchange_token": "2885",
         "trading_symbol": "RELIANCE", "name": "RELIANCE INDUSTRIES LTD", "lot_size": 1, "tick_size": 10.0,
         "isin": "INE002A01018"},
        {"segment": "BSE_EQ", "instrument_type": "EQ", "instrument_key": "BSE_EQ|INE002A01018", "exchange_token": "500325",
         "trading_symbol": "RELIANCE", "name": "RELIANCE INDUSTRIES LTD", "lot_size": 1, "tick_size": 5.0},
        {"segment": "NSE_INDEX", "instrument_type": "INDEX", "instrument_key": "NSE_INDEX|Nifty 50",
         "trading_symbol": "NIFTY", "name": "Nifty 50"},
        {"segment": "BSE_INDEX", "instrument_type": "INDEX", "instrument_key": "BSE_INDEX|SENSEX",
         "trading_symbol": "SENSEX", "name": "SENSEX"},
        fo("FUT", 0, date(2025, 11, 25), False, "52175"),
        fo("CE", 24000, date(2025, 11, 25), False, "52176"),
        fo("PE", 24000, date(2025, 11, 18), True, "2885"),          # same number as RELIANCE's NSE token
        fo("CE", 84600, date(2026, 1, 1), True, "1144102", "SENSEX", "BSE_FO"),
        fo("FUT", 0, date(2025, 12, 18), False, "9", "CRUDEOIL", "MCX_FO"),
    ]


CREDS = {"api_key": "pub-key", "secret_key": SEED, "client_id": "CS33220410",
         "redirect_uri": "http://127.0.0.1:47800/broker/callback"}


def broker_with(tmp_path, answers, token="tok"):
    return adapter(lemonn.Lemonn, list(lemonn.contracts(rows())), answers, dict(CREDS), tmp_path, token=token)


def ok(data):
    return 200, {"status": "success", "message": "ok", "data": data}


def test_lemonn_is_listed_and_names_contracts_as_kite_does(tmp_path):
    assert BROKERS["lemonn"]["cls"] is lemonn.Lemonn and lemonn.Lemonn.login_kind == "oauth"
    broker, _ = broker_with(tmp_path, {})
    monthly = broker.instrument("NFO:NIFTY25NOV24000CE")["_native"]
    assert monthly == {"exchange": "NFO", "token": "52176", "symbol": "NIFTY", "expiry": "25-11-2025",
                       "contract": "OPT", "strike": "24000", "option": "CE"}
    assert broker.instrument("NFO:NIFTY25N1824000PE")["_native"]["expiry"] == "18-11-2025"
    assert broker.instrument("BFO:SENSEX2610184600CE")["_native"]["token"] == "1144102"
    assert broker.instrument("NSE:NIFTY 50")["_native"] == {"exchange": "NSE", "token": "26000", "symbol": "NIFTY 50",
                                                            "index": True}
    assert broker.instrument("BSE:SENSEX")["_native"]["token"] == "1"
    assert broker.instrument("MCX:CRUDEOIL25DECFUT") is None              # Lemonn has no MCX


def test_lemonn_login_link_and_signed_session_token(tmp_path):
    answers = {("POST", "/api-trading/api/v1/generate_session_token"): ok({"access_token": "acc-1"})}
    broker, http = broker_with(tmp_path, answers, token=None)
    link = broker.login()["url"]
    assert link.startswith("https://lemonn-pro.lemonn.co.in/login?api_key=pub-key&state=lemonn-")
    broker.complete_login({"request_token": "req-9"})                    # Lemonn may not send the state back
    method, url, sent = http.sent[-1]
    assert url == "https://cs-prod.lemonn.co.in/api-trading/api/v1/generate_session_token"
    headers = sent["headers"]
    assert headers["x-api-key"] == "pub-key" and headers["x-request-token"] == "req-9"
    key = ed25519.Ed25519PrivateKey.from_private_bytes(bytes.fromhex(SEED)).public_key()
    key.verify(bytes.fromhex(headers["x-signature"]), b"req-9pub-key")   # raises if the signature is wrong
    assert "x-auth-key" not in headers
    assert broker.token == "acc-1"
    assert broker.headers()["x-auth-key"] == "acc-1" and broker.headers()["x-client-id"] == "CS33220410"
    saved = json.loads((tmp_path / "sessions.json").read_text())["lemonn"]
    assert saved["token"] == "acc-1"


def test_lemonn_login_refuses_a_redirect_not_started_here_or_a_wrong_state(tmp_path):
    broker, _ = broker_with(tmp_path, {}, token=None)
    with pytest.raises(KiteError, match="not started from this desk"):
        broker.complete_login({"request_token": "r"})
    broker.login()
    with pytest.raises(KiteError, match="stale"):
        broker.complete_login({"request_token": "r", "state": "lemonn-forged"})


def test_lemonn_wrong_ip_does_not_sign_out(tmp_path):
    answers = {("GET", "/api-trading/api/v2/funds"): (401, {"status": "error", "error_code": "IP_NOT_ALLOWED",
                                                            "message": "Request IP not in whitelist"})}
    broker, _ = broker_with(tmp_path, answers)
    with pytest.raises(KiteError, match="static IP|IP registered"):
        broker.margins()
    assert broker.token == "tok"
    answers[("GET", "/api-trading/api/v2/funds")] = (401, {"status": "error", "error_code": "INVALID_ACCESS_TOKEN",
                                                           "message": "Invalid access token"})
    with pytest.raises(KiteError) as caught:
        broker.margins()
    assert caught.value.needs_login and broker.token is None


def test_lemonn_orders_go_out_in_lemonn_fields(tmp_path):
    answers = {("POST", "/api-trading/api/v2/orders"): ok({"orderId": "AACKY00001;8", "orderStatus": "PENDING"}),
               ("POST", "/api-trading/api/v2/orders/cancel"): ok({"orderId": "AACKY00001;8"}),
               ("POST", "/api-trading/api/v2/orders/modify"): ok({"orderId": "AACKY00001;8", "orderStatus": "MODIFIED"})}
    broker, http = broker_with(tmp_path, answers)
    answer = broker.place_order({"variety": "regular", "exchange": "BFO", "tradingsymbol": "SENSEX2610184600CE",
                                 "transaction_type": "SELL", "quantity": 20, "product": "NRML", "order_type": "SL",
                                 "price": 270.5, "trigger_price": 260, "validity": "DAY", "tag": "tradesetu"})
    assert answer["order_id"] == "AACKY00001;8"
    body, headers = http.sent[-1][2]["json"], http.sent[-1][2]["headers"]
    assert body == {"clientId": "CS33220410", "transactionType": "SELL", "exchangeSegment": "BFO",
                    "productType": "MARGIN", "orderType": "STOP_LOSS", "validity": "DAY", "symbol": "SENSEX",
                    "quantity": "20", "afterMarketOrder": False, "tag": "tradesetu", "contractType": "OPT",
                    "expiry": "01-01-2026", "strikePrice": "84600", "optionType": "CE", "price": "270.50",
                    "triggerPrice": "260.00"}
    assert headers["x-api-key"] == "pub-key" and headers["x-auth-key"] == "tok" and headers["x-client-id"] == "CS33220410"
    broker.place_order({"exchange": "NSE", "tradingsymbol": "RELIANCE", "transaction_type": "BUY", "quantity": 1,
                        "product": "CNC", "order_type": "MARKET", "variety": "amo"})
    body = http.sent[-1][2]["json"]
    assert body["symbol"] == "RELIANCE" and body["productType"] == "DELIVERY" and body["orderType"] == "MARKET"
    assert "price" not in body and "contractType" not in body and body["afterMarketOrder"] is True
    broker.modify_order("AACKY00001;8", price=271, trigger_price=261)
    assert http.sent[-1][2]["json"] == {"orderId": "AACKY00001;8", "price": "271.00", "triggerPrice": "261.00"}
    broker.cancel_order("AACKY00001;8")
    assert http.sent[-1][2]["json"] == {"orderId": "AACKY00001;8"}
    with pytest.raises(KiteError, match="index"):
        broker.place_order({"exchange": "NSE", "tradingsymbol": "NIFTY 50", "transaction_type": "BUY", "quantity": 1})


def book(order_id="AACKY00001;8", status="PENDING", kind="SL", qty=20, traded=0, price="270.5", trig="260"):
    return {"orderType": kind, "isOrderOpen": status == "PENDING", "orderTime": "2026-01-05 09:15:09",
            "exchOrdNo": "13000001", "price": price, "errorReason": "", "orderQty": qty, "trigPrice": trig,
            "isAmoOrder": False, "productType": "MARGIN", "pendingQty": qty - traded, "orderID": order_id,
            "symbol": {"token": "1144102", "symbol": "SENSEX", "exchange": "BFO"}, "transactionType": "SELL",
            "tradeQty": traded, "validity": "DAY", "status": status}


def test_lemonn_order_book_trade_book_positions_and_funds_speak_kite(tmp_path):
    answers = {
        ("GET", "/api-trading/api/v2/orderbook"): ok({"orders": [
            book("A;1", "EXECUTED", "RL", 20, 20, "679"), book("A;2", "PENDING", "SL"), book("A;3", "REJECTED", "RL")]}),
        ("GET", "/api-trading/api/v2/tradebook"): ok({"trades": [
            {"transactionType": "SELL", "orderID": "A;1", "tradeNo": "6", "price": "680", "tradeQty": 10,
             "symbol": {"token": "1144102", "symbol": "SENSEX", "exchange": "BFO"}, "productType": "MARGIN",
             "tradeTimeStamp": "2025-08-11 09:15:09", "exchOrdNo": "1"},
            {"transactionType": "SELL", "orderID": "A;1", "tradeNo": "7", "price": "678", "tradeQty": 10,
             "symbol": {"token": "1144102", "symbol": "SENSEX", "exchange": "BFO"}, "productType": "MARGIN",
             "tradeTimeStamp": "2025-08-11 09:15:10", "exchOrdNo": "1"}]}),
        ("GET", "/api-trading/api/v2/positions"): ok({"positions": [
            {"symbol": {"token": "1144102", "symbol": "SENSEX", "exchange": "BFO"}, "quantity": -20, "buyQuantity": 0,
             "sellQuantity": 20, "buyValue": 0, "sellValue": 13580, "averageBuyPrice": 0, "averageSellPrice": 679,
             "isCarryForward": False, "productType": "NRML", "quantityDaily": -20},
            {"symbol": {"token": "2885", "symbol": "RELIANCE", "exchange": "NSE"}, "quantity": 0, "buyQuantity": 1,
             "sellQuantity": 1, "buyValue": 1500, "sellValue": 1510, "averageBuyPrice": 1500, "averageSellPrice": 1510,
             "isCarryForward": False, "productType": "MIS", "quantityDaily": 0}]}),
        ("POST", "/api-trading/api/v2/market-data/ltp"): ok({"1144102": {"last_price": "650"}}),
        ("GET", "/api-trading/api/v2/funds"): ok({"funds": {"netAvailableFunds": "45000.00", "totalUtilization": "5000",
                                                            "cashDeposit": "50000", "collateral": "0", "mtmPAndL": "10"}}),
        ("GET", "/api-trading/api/v2/holdings"): ok({"holdings": [
            {"symbol": {"token": "500325", "symbol": "RELIANCE", "isin": "INE002A01018", "exchange": "BSE"},
             "quantity": 100, "averagePrice": 2500.5, "lastPrice": 2550, "profitAndLoss": 4950}]}),
    }
    broker, _ = broker_with(tmp_path, answers)
    done, waiting, refused = broker.orders()
    assert (done["tradingsymbol"], done["exchange"], done["status"], done["filled_quantity"]) == \
        ("SENSEX2610184600CE", "BFO", "COMPLETE", 20)
    assert done["average_price"] == 679.0 and done["order_type"] == "LIMIT" and done["product"] == "NRML"
    assert (waiting["status"], waiting["pending_quantity"], waiting["order_type"], waiting["trigger_price"]) == \
        ("OPEN", 20, "SL", 260.0)
    assert refused["status"] == "REJECTED" and refused["pending_quantity"] == 0
    trades = broker.trades()
    assert [t["trade_id"] for t in trades] == ["6", "7"] and trades[0]["tradingsymbol"] == "SENSEX2610184600CE"
    short, closed = broker.positions()
    assert (short["tradingsymbol"], short["quantity"], short["average_price"], short["product"]) == \
        ("SENSEX2610184600CE", -20, 679.0, "NRML")
    assert short["last_price"] == 650.0 and short["pnl"] == pytest.approx(13580 - 20 * 650)
    assert closed["tradingsymbol"] == "RELIANCE" and closed["exchange"] == "NSE" and closed["pnl"] == pytest.approx(10)
    funds = broker.margins()["equity"]
    assert funds["available"]["cash"] == 50000 and funds["net"] == 45000 and funds["utilised"]["debits"] == 5000
    [holding] = broker.holdings()
    assert (holding["exchange"], holding["tradingsymbol"], holding["quantity"], holding["pnl"]) == \
        ("BSE", "RELIANCE", 100, 4950)


def test_lemonn_quotes_ask_by_token_without_mixing_equal_numbers(tmp_path):
    seen = []

    def answer(body):
        seen.append(body)
        out = {}
        for group, tokens in body.items():
            for t in tokens:
                out[str(t)] = {"last_price": "11" if group == "NSE_FNO_TOKEN" else "1500", "close": "1490",
                               "open": "1495", "high": "1510", "low": "1480", "volume": "100", "open_interest": "7"}
        return ok(out)

    class Http:
        def __init__(self):
            self.sent = []

        def __call__(self, method, url, **kw):
            self.sent.append((method, url, kw))
            if url.endswith("/market-data/ltp"):
                return answer(kw["json"])
            if url.endswith("/market-data/depth"):
                return ok({str(t): {"buy": [{"price": "1499.9", "quantity": "8", "orders": "3"}],
                                    "sell": [{"price": "1500.1", "quantity": "5", "orders": "1"}],
                                    "total_buy_quantity": "885", "total_sell_quantity": "119"}
                           for tokens in kw["json"].values() for t in tokens})
            return 404, {"status": "error", "message": "no fake"}

    broker = lemonn.Lemonn(session_path=tmp_path / "s.json", http=Http())
    broker.masters = MasterCache(lambda: list(lemonn.contracts(rows())))
    broker.connect(dict(CREDS))
    broker.token = "tok"
    prices = broker.ltp(["NSE:RELIANCE", "NFO:NIFTY25N1824000PE", "NSE:NIFTY 50"])
    assert prices == {"NSE:RELIANCE": 1500.0, "NFO:NIFTY25N1824000PE": 11.0, "NSE:NIFTY 50": 1500.0}
    assert len(seen) == 2                       # token 2885 twice: two calls, never one ambiguous answer
    assert seen[0] == {"NSE_EQ_TOKEN": [2885, 26000]} and seen[1] == {"NSE_FNO_TOKEN": [2885]}
    quote = broker.quotes(["NSE:RELIANCE"])["NSE:RELIANCE"]
    assert quote["last_price"] == 1500 and quote["ohlc"]["close"] == 1490 and quote["oi"] == 7
    assert quote["depth"]["buy"][0] == {"price": 1499.9, "quantity": 8, "orders": 3}
    assert quote["buy_quantity"] == 885


def test_lemonn_change_of_order_type_replaces_the_order_and_keeps_the_old_id(tmp_path):
    state = {"orders": [book("S;1", "PENDING", "SL", 20)], "placed": 0}

    def place():
        state["placed"] += 1
        state["orders"].append(book("N;1", "PENDING", "RL", 20, price="640", trig="0"))
        return ok({"orderId": "N;1"})

    def cancel():
        state["orders"][0] = book("S;1", "CANCELLED", "SL", 20)
        return ok({"orderId": "S;1"})

    class Http:
        sent = []

        def __call__(self, method, url, **kw):
            self.sent.append((method, url, kw))
            if url.endswith("/orderbook"):
                return ok({"orders": list(state["orders"])})
            if url.endswith("/orders/cancel"):
                return cancel()
            if url.endswith("/orders"):
                return place()
            if url.endswith("/orders/modify"):
                return ok({"orderId": kw["json"]["orderId"]})
            return ok({"trades": []})

    http = Http()
    broker = lemonn.Lemonn(session_path=tmp_path / "s.json", http=http)
    broker.masters = MasterCache(lambda: list(lemonn.contracts(rows())))
    broker.connect(dict(CREDS))
    broker.token = "tok"
    answer = broker.modify_order("S;1", order_type="LIMIT", quantity=20, price=640)
    assert answer["order_id"] == "S;1" and answer["replaced_by"] == "N;1" and state["placed"] == 1
    placed = [s for s in http.sent if s[1].endswith("/orders")][-1][2]["json"]
    assert placed["orderType"] == "LIMIT" and placed["price"] == "640.00" and placed["transactionType"] == "SELL"
    [order] = broker.orders()                      # the new order, under the id the desk knows
    assert order["order_id"] == "S;1" and order["order_type"] == "LIMIT" and order["status"] == "OPEN"
    broker.modify_order("S;1", order_type="LIMIT", quantity=20, price=630)   # same type: a plain change, new id
    assert http.sent[-1][2]["json"]["orderId"] == "N;1" and state["placed"] == 1
    broker.cancel_order("S;1")
    assert http.sent[-1][2]["json"] == {"orderId": "N;1"}
    again = lemonn.Lemonn(session_path=tmp_path / "s.json", http=http)        # a restart keeps the link for the day
    assert again._current("S;1") == "N;1"


def test_lemonn_change_of_type_on_a_filled_order_is_refused(tmp_path):
    answers = {("GET", "/api-trading/api/v2/orderbook"): ok({"orders": [book("S;1", "EXECUTED", "SL", 20, 20)]})}
    broker, http = broker_with(tmp_path, answers)
    with pytest.raises(KiteError, match="complete"):
        broker.modify_order("S;1", order_type="LIMIT", quantity=20, price=640)
    assert not any(s[1].endswith("/orders/cancel") for s in http.sent)


def test_lemonn_candles_and_day_candles_from_hourly(tmp_path):
    points = [{"epochTime": int(datetime(2025, 6, 25, h, 15, tzinfo=IST).timestamp() * 1000),
               "timestamp": f"2025-06-25T{h:02d}:15:00", "open": str(100 + h), "high": str(110 + h),
               "low": str(90 + h), "close": str(105 + h), "volume": "10"} for h in (9, 10, 11)]
    answers = {("POST", "/api-trading/api/v2/market-data/historical-chart"): ok({"points": points})}
    broker, http = broker_with(tmp_path, answers)
    bars = broker.candles("NSE:RELIANCE", "1h", datetime(2025, 6, 25), datetime(2025, 6, 25, 15, 30))
    assert [b["date"] for b in bars][0] == "2025-06-25T09:15:00+0530" and bars[0]["open"] == 109
    sent = http.sent[-1][2]["json"]
    assert sent["token"] == "2885" and sent["exchange"] == "NSE" and sent["interval"] == "60m"
    [day] = broker.candles("NSE:RELIANCE", "1d", datetime(2025, 6, 25), datetime(2025, 6, 25))
    assert (day["open"], day["high"], day["low"], day["close"], day["volume"]) == (109, 121, 99, 116, 30)
    assert day["date"] == "2025-06-25T00:00:00+0530"


class FakeBroker:
    def __init__(self, rows_):
        self._rows, self.calls = rows_, 0

    def rows(self, keys):
        return {k: self._rows[k] for k in keys if k in self._rows}

    def _market(self, path, rows_):
        self.calls += 1
        return {k: {"last_price": "101.5", "close": "100", "open": "99", "volume": "5"} for k in rows_}


def test_lemonn_price_loop_reads_like_a_socket_and_keeps_its_pace():
    now = [0.0]
    slept = []
    socket = lemonnfeed.PollSocket(FakeBroker({"NSE:RELIANCE": {}}), clock=lambda: now[0],
                                   sleep=lambda s: (slept.append(s), now.__setitem__(0, now[0] + s)))
    with pytest.raises(TimeoutError):
        socket.recv(0.5)                           # nothing subscribed yet
    socket.send({"add": ["NSE:RELIANCE"], "drop": []})
    [tick] = json.loads(socket.recv(0.5))
    assert tick == {"token": "NSE:RELIANCE", "mode": "quote", "ltp": 101.5, "open": 99.0, "close": 100.0,
                    "volume": 5.0, "change": 1.5, "change_pct": 1.5}
    with pytest.raises(TimeoutError):
        socket.recv(0.5)                           # the next round is a second after the last
    assert json.loads(socket.recv(0.6))
    assert lemonnfeed.round_gap(50) == 1.0 and lemonnfeed.round_gap(300) == pytest.approx(2.0)


def test_lemonn_stream_runs_on_the_price_loop(tmp_path):
    answers = {("POST", "/api-trading/api/v2/market-data/ltp"): ok({"2885": {"last_price": "1501.5", "close": "1500"}})}
    broker, _ = broker_with(tmp_path, answers)
    switch = Switch(kite=type("K", (), {"connected": False, "disconnect": lambda self: None, "status": lambda self: {}})())
    switch._adapters["lemonn"] = broker
    switch.use("lemonn")
    assert isinstance(feed_for(switch), lemonnfeed.LemonnFeed)
    stream = KiteStream(switch, connect=lambda *a, **k: pytest.fail("Lemonn has no WebSocket"))
    listener = stream.listen(["NSE:RELIANCE"])
    try:
        assert wait_for(lambda: stream.price("NSE:RELIANCE") == 1501.5)
        assert stream.state == "live"
        assert listener.take()["NSE:RELIANCE"]["change"] == 1.5
    finally:
        listener.close()
        stream.stop()


def test_lemonn_candles_fall_back_to_one_day_at_a_time_and_say_why(tmp_path, monkeypatch):
    monkeypatch.setattr(lemonn, "_now_naive", lambda: datetime(2025, 6, 29, 17, 31))      # a Sunday evening
    asked = []

    class Http:
        def __call__(self, method, url, **kw):
            body = kw["json"]
            asked.append((body["start_time"], body["end_time"]))
            if body["start_time"][:10] != body["end_time"][:10]:
                return 400, {"status": "error", "error_code": "VALIDATION_ERROR", "message": "",
                             "details": {"range": "max 1 day"}}
            day = body["start_time"][:10]
            return ok({"points": [{"timestamp": f"{day}T{h:02d}:15:00", "open": "1", "high": "2", "low": "0.5",
                                   "close": "1.5", "volume": "1"} for h in (9, 10)]})

    broker = lemonn.Lemonn(session_path=tmp_path / "s.json", http=Http())
    broker.masters = MasterCache(lambda: list(lemonn.contracts(rows())))
    broker.connect(dict(CREDS))
    broker.token = "tok"
    bars = broker.candles("NSE:RELIANCE", "1d", datetime(2025, 6, 19, 17, 31), datetime(2025, 6, 29, 17, 31))
    assert [b["date"][:10] for b in bars] == ["2025-06-19", "2025-06-20", "2025-06-23", "2025-06-24", "2025-06-25",
                                              "2025-06-26", "2025-06-27"]
    assert asked[0] == ("2025-06-19T09:15:00", "2025-06-29T15:30:00")          # the whole range first, refused
    assert ("2025-06-27T09:15:00", "2025-06-27T15:30:00") in asked and not any("06-28" in a[0] for a in asked)
    asked.clear()
    broker.candles("NSE:RELIANCE", "1d", datetime(2025, 6, 26, 9, 0), datetime(2025, 6, 27, 16, 0))
    assert asked == [("2025-06-26T09:15:00", "2025-06-26T15:30:00"), ("2025-06-27T09:15:00", "2025-06-27T15:30:00")]


def test_lemonn_error_shows_lemonns_details():
    body = {"status": "error", "error_code": "VALIDATION_ERROR", "message": "", "details": {"interval": "bad"}}
    assert lemonn.Lemonn.message(body) == 'VALIDATION_ERROR {"interval": "bad"}'
