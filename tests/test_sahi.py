"""Sahi: sign-in with a TOTP key, symbols, orders in paise, account figures, candles, margin and the live stream."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

import pytest

from desk.brokers import BROKERS, Switch, sahi, sahifeed
from desk.kite import KiteError
from desk.livefeed import KiteStream, feed_for
from tests.test_brokers import adapter
from tests.test_kotak_full import FakeSocket
from tests.test_upstox import wait_for

IST = timezone(timedelta(hours=5, minutes=30))
CSV = ("id,isin,symbol,company_name,series,underlying_symbol,exchange,segment,token,instrument_type,option_type,"
       "expiry_date,strike_price,lot_size,tick_size,freeze_quantity,price_precision,price_multiplier\n"
       "10854,,,Nifty 50,,,NSE,NSE,26000,IDX,,,0.00,0,0.00,0,0,0\n"
       "12027,INE002A01018,RELIANCE,Reliance Industries,EQ,,NSE,NSE,2885,STK,,,0.00,1,0.10,0,2,1\n"
       "12028,INE000X01010,ABCGS,Some Bond,GS,,NSE,NSE,1,STK,,,0.00,1,0.01,0,2,1\n"
       "1963491,,NIFTY25NOV25F,,,NIFTY,NSE,NFO,61697,FUTIDX,,25-11-2025,-0.01,75,0.10,1800,2,1\n"
       "1914891,,NIFTY25NOV25C24000,,,NIFTY,NSE,NFO,51440,OPTIDX,CE,25-11-2025,24000.00,75,0.05,1800,2,1\n"
       "5000001,,GOLD,,,GOLD,MCX,MCX,1,FUTBLN,,05-12-2025,0,1,1,0,2,100\n")


def sahi_broker(tmp_path, answers, token="tok", creds=None):
    return adapter(sahi.Sahi, list(sahi.contracts(CSV)), answers,
                   creds or {"key_id": "pk_1", "secret": "sahi_sk_1", "totp_secret": "JBSWY3DPEHPK3PXP"},
                   tmp_path, token=token)


def test_sahi_is_listed_and_symbols_map_to_kite_names():
    assert BROKERS["sahi"]["cls"] is sahi.Sahi
    rows = {(c.exchange, c.kind): c for c in sahi.contracts(CSV)}
    assert ("MCX", "FUT") not in rows and len([c for c in sahi.contracts(CSV) if c.kind == "EQ"]) == 1
    option = rows[("NFO", "CE")]
    assert (option.strike, option.expiry, option.lot_size, option.underlying) == (24000.0, date(2025, 11, 25), 75, "NIFTY")


def test_sahi_signs_in_with_key_secret_and_totp(tmp_path):
    answers = {("POST", "/api/v1/apikeys/token"): (200, {"access_token": "jwt-1", "token_type": "Bearer"})}
    broker, http = sahi_broker(tmp_path, answers, token=None)
    broker.login()
    method, url, sent = http.sent[-1]
    assert url == "https://apis.sahi.com/api/v1/apikeys/token"
    assert sent["json"]["key_id"] == "pk_1" and sent["json"]["secret"] == "sahi_sk_1" and len(sent["json"]["totp"]) == 6
    assert broker.token == "jwt-1" and broker.headers()["Authorization"] == "Bearer jwt-1"
    assert broker.instrument("NFO:NIFTY25NOV24000CE")["_native"]["symbol"] == "NIFTY25NOV25C24000"
    assert broker.instrument("NSE:NIFTY 50")


def test_sahi_orders_are_in_paise_and_read_back_in_kite_shape(tmp_path):
    answers = {("POST", "/v1/orders"): (201, {"order_ids": ["2611"]}),
               ("PUT", "/v1/orders/2611"): (200, {"order_id": "2611"}),
               ("DELETE", "/v1/orders/2611"): (204, None),
               ("GET", "/v1/orders"): (200, {"orders": [
                   {"order_id": "2611", "exchange_segment": "NFO", "symbol": "NIFTY25NOV25C24000", "txn_type": "S",
                    "order_type": "SL-LMT", "product": "M", "validity": "DAY", "qty": 75, "filled_qty": 0,
                    "price": 9900, "trigger_price": 10000, "avg_price": 0, "status": "Open",
                    "rejection_reason": None, "placed_at": 1763611200000}]})}
    broker, http = sahi_broker(tmp_path, answers)
    placed = broker.place_order({"exchange": "NFO", "tradingsymbol": "NIFTY25NOV24000CE", "transaction_type": "SELL",
                                 "quantity": 75, "product": "NRML", "order_type": "SL", "price": 99.0,
                                 "trigger_price": 100.0})
    assert placed["order_id"] == "2611"
    body = http.sent[-1][2]["json"]
    assert body == {"exchange_segment": "NFO", "symbol": "NIFTY25NOV25C24000", "txn_type": "S", "qty": 75,
                    "order_type": "SL-LMT", "product": "M", "validity": "DAY", "price": 9900, "trigger_price": 10000}
    [order] = broker.orders()
    assert (order["tradingsymbol"], order["status"], order["order_type"], order["trigger_price"], order["product"]) == \
        ("NIFTY25NOV24000CE", "OPEN", "SL", 100.0, "NRML")
    broker.modify_order("2611", price=98.5, trigger_price=99.5)
    assert http.sent[-1][2]["json"] == {"price": 9850, "trigger_price": 9950}
    broker.cancel_order("2611")
    assert http.sent[-1][:2] == ("DELETE", "https://direct.sahi.com/v1/orders/2611")


def test_sahi_refused_ip_is_not_a_session_end(tmp_path):
    answers = {("POST", "/v1/orders"): (403, {"code": "IP_NOT_ALLOWED", "message": "not allowed"})}
    broker, _ = sahi_broker(tmp_path, answers)
    with pytest.raises(KiteError, match="static IP"):
        broker.place_order({"exchange": "NSE", "tradingsymbol": "RELIANCE", "transaction_type": "BUY", "quantity": 1,
                            "product": "CNC", "order_type": "LIMIT", "price": 2500})
    assert broker.token == "tok"


def test_sahi_positions_funds_holdings(tmp_path):
    answers = {
        ("GET", "/v1/positions"): (200, {"positions": [
            {"exchange_segment": "NFO", "symbol": "NIFTY25NOV25C24000", "instrument_id": 1914891, "product": "M",
             "net_qty": -75, "net_avg_price": 12000, "cf_buy_qty": 0, "cf_sell_qty": 0, "total_buy_qty": 0,
             "total_buy_amt": 0, "total_sell_qty": 75, "total_sell_amt": 900000, "total_sell_avg_price": 12000,
             "realised_pnl": 0}]}),
        ("GET", "/v1/marketdata/ltp"): (200, {"data": {"1914891": {"last_trade_price": 10000},
                                                        "12027": {"last_trade_price": 251000}}}),
        ("GET", "/v1/funds"): (200, {"available": {"stocks_delivery": 10500000, "intraday_and_fno_selling": 11500000,
                                                  "options_buying": {"equity_fno": 11000000}},
                                    "balance": {"collateral": 2000000},
                                    "utilised": {"span": 800000, "exposure": 200000}}),
        ("GET", "/v1/holdings"): (200, {"holdings": [
            {"isin": "INE002A01018", "instrument_ids": [12027], "t1_qty": 2, "dp_qty": 10, "holding_avg_price": 245050,
             "authorised_qty": 10}]}),
    }
    broker, _ = sahi_broker(tmp_path, answers)
    [p] = broker.positions()
    assert (p["tradingsymbol"], p["quantity"], p["average_price"], p["product"]) == ("NIFTY25NOV24000CE", -75, 120.0, "NRML")
    assert p["pnl"] == pytest.approx(9000 - 75 * 100)
    funds = broker.margins()["equity"]
    assert (funds["net"], funds["available"]["cash"], funds["available"]["collateral"], funds["utilised"]["debits"]) == \
        (115000.0, 105000.0, 20000.0, 10000.0)
    [h] = broker.holdings()
    assert (h["tradingsymbol"], h["quantity"], h["t1_quantity"], h["average_price"]) == ("RELIANCE", 10, 2, 2450.5)
    assert h["pnl"] == pytest.approx((2510 - 2450.5) * 12)


def test_sahi_quotes_candles_and_trades(tmp_path):
    t0 = int(datetime(2025, 11, 20, 9, 15, tzinfo=IST).timestamp() * 1000)
    calls = {"n": 0}
    answers = {
        ("GET", "/v1/marketdata/quotes"): (200, {"data": {"12027": {
            "last_trade_price": 251000, "open_price": 250000, "high_price": 252000, "low_price": 249000,
            "prev_close_price": 249500, "volume_today": 1000, "best_buys": [{"price": 250990, "qty": 5, "num_orders": 1}],
            "best_sells": [{"price": 251010, "qty": 3, "num_orders": 1}]}}}),
        ("GET", "/v1/orders"): (200, {"orders": [{"order_id": "9", "exchange_segment": "NSE", "symbol": "RELIANCE",
                                                   "txn_type": "B", "qty": 2, "filled_qty": 2, "status": "Completed"}]}),
        ("GET", "/v1/orders/9/trades"): (200, {"trades": [{"exchange_trade_id": "T1", "qty": 2, "price": 250000,
                                                           "traded_at": t0}]}),
    }
    broker, http = sahi_broker(tmp_path, answers)
    q = broker.quotes(["NSE:RELIANCE"])["NSE:RELIANCE"]
    assert q["last_price"] == 2510.0 and q["ohlc"]["close"] == 2495.0 and q["depth"]["buy"][0]["price"] == 2509.9

    def candles(method, url, **kw):
        http.sent.append((method, url, kw))
        calls["n"] += 1
        if calls["n"] == 1:          # the newest page first, then one more page back
            return 200, {"candles": [[t0 + 60000, 25100, 25200, 25000, 25150, 10]], "has_more": True}
        return 200, {"candles": [[t0, 25000, 25100, 24900, 25100, 5]], "has_more": False}
    real = broker._http
    broker._http = lambda m, u, **kw: candles(m, u, **kw) if u.endswith("/candles") else real(m, u, **kw)
    rows = broker.candles("NSE:RELIANCE", "1m", datetime(2025, 11, 20, tzinfo=IST), datetime(2025, 11, 20, 15, 30, tzinfo=IST))
    assert [r["date"] for r in rows] == ["2025-11-20T09:15:00+0530", "2025-11-20T09:16:00+0530"]
    assert rows[0]["open"] == 250.0 and calls["n"] == 2
    [trade] = broker.trades()
    assert (trade["trade_id"], trade["tradingsymbol"], trade["average_price"], trade["quantity"]) == ("T1", "RELIANCE", 2500.0, 2)


def test_sahi_basket_margin_feeds_the_desk_margin(tmp_path):
    from desk import margin

    answers = {("POST", "/v1/margins/basket"): (200, {"required_margin": 9000000, "available_margin": 25000000}),
               ("POST", "/v1/margins/order"): (200, {"required_margin": 7500000, "available_margin": 25000000})}
    broker, _ = sahi_broker(tmp_path, answers)
    assert "get_basket_margins" in broker.tools
    switch = Switch(kite=type("K", (), {"connected": False, "disconnect": lambda self: None, "status": lambda self: {}})())
    switch._adapters["sahi"] = broker
    switch.use("sahi")
    got = margin.basket(switch, [{"exchange": "NFO", "tradingsymbol": "NIFTY25NOV24000CE", "side": "SELL", "quantity": 75},
                                 {"exchange": "NFO", "tradingsymbol": "NIFTY25NOVFUT", "side": "BUY", "quantity": 75}], "NRML")
    assert (got["owner"], got["total"], got["without_hedge"], got["hedge_benefit"]) == ("Sahi", 90000.0, 150000.0, 60000.0)


# -- live stream ----------------------------------------------------------------------------------------------

def tick(instrument_id, ltp, close, bids=((25099, 75),), asks=((25101, 150),)):
    v = sahifeed._varint

    def f(n, value):
        return v(n << 3) + v(value)

    def level(price, qty):
        body = f(1, price) + f(2, qty) + f(3, 1)
        return v(11 << 3 | 2) + v(len(body)) + body
    body = f(1, instrument_id) + f(2, 3) + f(4, ltp) + f(6, 5000) + f(10, 1200) + f(15, close) + f(16, close)
    body += b"".join(level(p, q) for p, q in bids)
    body += b"".join(v(12 << 3 | 2) + v(len(x)) + x for x in [f(1, p) + f(2, q) for p, q in asks])
    return v(4 << 3 | 2) + v(len(body)) + body


def test_feed_messages_read_as_ticks():
    [t] = sahifeed.parse_message(tick(1914891, 12050, 11000))
    assert (t["token"], t["ltp"], t["close"], t["bid"], t["ask"], t["oi"]) == ("1914891", 120.5, 110.0, 250.99, 251.01, 1200)
    assert sahifeed.parse_message(sahifeed._field(5, sahifeed._field(2, b"bad id"))) == []
    from desk.brokers.upstoxfeed import fields
    sub = fields(fields(sahifeed.subscribe([12027, 1914891]))[1][0])
    assert sub[1] == [3] and sub[2]                      # depth mode, packed ids


def test_stream_runs_on_sahi_with_a_bearer_header(tmp_path):
    broker, _ = sahi_broker(tmp_path, {})
    switch = Switch(kite=type("K", (), {"connected": False, "disconnect": lambda self: None, "status": lambda self: {}})())
    switch._adapters["sahi"] = broker
    switch.use("sahi")
    assert isinstance(feed_for(switch), sahifeed.SahiFeed)
    sockets, seen = [], []

    class Binary(FakeSocket):
        def send(self, data):
            self.sent.append(bytes(data))

    def connect(url, headers=None):
        seen.append((url, headers))
        sockets.append(Binary())
        return sockets[-1]
    stream = KiteStream(switch, connect=connect)
    try:
        screen = stream.listen(["NFO:NIFTY25NOV24000CE"])
        assert wait_for(lambda: sockets and sockets[0].sent)
        assert seen == [(sahifeed.STREAM_URL, {"Authorization": "Bearer tok"})]
        sockets[0].incoming.put(tick(1914891, 12050, 11000))
        assert wait_for(lambda: stream.price("NFO:NIFTY25NOV24000CE") == 120.5)
        screen.close()
    finally:
        stream.stop()


def test_sahi_regular_key_signs_in_without_totp(tmp_path):
    answers = {("POST", "/api/v1/apikeys/token"): (200, {"access_token": "jwt-2"})}
    broker, http = sahi_broker(tmp_path, answers, token=None, creds={"key_id": "pk_1", "secret": "s"})
    broker.login()
    assert "totp" not in http.sent[-1][2]["json"] and broker.token == "jwt-2"
    json.dumps(broker.status())
