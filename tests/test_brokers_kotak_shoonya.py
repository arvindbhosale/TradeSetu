"""Kotak Neo and Shoonya (Noren OAuth): sign-in, symbols, orders, candles, in Kite's shape."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import pytest

from desk.brokers import BROKERS, kotak, noren
from desk.kite import KiteError
from tests.test_brokers import adapter

IST = timezone(timedelta(hours=5, minutes=30))


def kotak_files():
    expiry = int(datetime(2025, 11, 25, 14, 30, tzinfo=IST).timestamp())
    cm = ("pSymbol,pExchSeg,pTrdSymbol,pSymbolName,pGroup,pInstType,pOptionType,dStrikePrice;,lLotSize,pExpiryDate,dTickSize\n"
          "2885,nse_cm,RELIANCE-EQ,RELIANCE,EQ,,,,1,,5\n"
          "9999,nse_cm,ABC-GS,ABC,GS,,,,1,,5\n")
    fo = ("pSymbol,pExchSeg,pTrdSymbol,pSymbolName,pGroup,pInstType,pOptionType,dStrikePrice;,lLotSize,pExpiryDate,dTickSize\n"
          f"52176,nse_fo,NIFTY25NOV24000CE,NIFTY,,OPTIDX,CE,2400000,75,{expiry},5\n"
          f"52175,nse_fo,NIFTY25NOVFUT,NIFTY,,FUTIDX,XX,-1,75,{expiry - 315511200},10\n")
    return cm, fo


def test_kotak_symbol_files_map_to_kite_names():
    cm, fo = kotak_files()
    rows = {(c.exchange, c.kind, c.symbol): c for c in [*kotak.contracts(cm, "nse_cm"), *kotak.contracts(fo, "nse_fo")]}
    assert ("NSE", "EQ", "RELIANCE") in rows and not any(k[2].startswith("ABC") for k in rows)
    option = next(c for c in rows.values() if c.kind == "CE")
    assert option.strike == 24000.0 and option.expiry == date(2025, 11, 25) and option.lot_size == 75
    future = next(c for c in rows.values() if c.kind == "FUT")
    assert future.expiry == date(2025, 11, 25)              # the 1980-based epoch is moved ten years on


def kotak_broker(tmp_path, answers, token="trade-tok"):
    cm, fo = kotak_files()
    broker, http = adapter(kotak.KotakNeo, [*kotak.index_contracts(), *kotak.contracts(cm, "nse_cm"),
                                            *kotak.contracts(fo, "nse_fo")], answers,
                           {"consumer_key": "ck", "mobile_number": "+919800000000", "ucc": "AB123", "mpin": "123456",
                            "totp_secret": "JBSWY3DPEHPK3PXP"}, tmp_path, token=token)
    broker.sid, broker.server = "sid-1", "https://e21.kotaksecurities.com"
    return broker, http


def test_kotak_signs_in_with_totp_then_mpin_and_uses_the_given_server(tmp_path):
    answers = {("POST", "/login/1.0/tradeApiLogin"): (200, {"data": {"token": "view", "sid": "s1", "status": "success"}}),
               ("POST", "/login/1.0/tradeApiValidate"): (200, {"data": {"token": "trade", "sid": "s2",
                                                                       "baseUrl": "https://e21.kotaksecurities.com/"}})}
    broker, http = kotak_broker(tmp_path, answers, token=None)
    broker.login()
    first, second = http.sent[-2][2], http.sent[-1][2]
    assert first["json"]["ucc"] == "AB123" and len(first["json"]["totp"]) == 6
    assert first["headers"]["Authorization"] == "ck" and first["headers"]["neo-fin-key"] == "neotradeapi"
    assert second["json"] == {"mpin": "123456"} and second["headers"]["Auth"] == "view" and second["headers"]["sid"] == "s1"
    assert broker.token == "trade" and broker.server == "https://e21.kotaksecurities.com"
    # A restart picks the day's sign-in up again, with its session id and server.
    again = kotak.KotakNeo(session_path=tmp_path / "sessions.json", http=http)
    again.connect({"consumer_key": "ck", "mobile_number": "+9198", "ucc": "AB123", "mpin": "1", "totp_secret": "JBSWY3DPEHPK3PXP"})
    assert again.token == "trade" and again.sid == "s2" and again.server == "https://e21.kotaksecurities.com"


def test_kotak_orders_are_form_posts_with_jdata(tmp_path):
    answers = {("POST", "/quick/order/rule/ms/place"): (200, {"stat": "Ok", "nOrdNo": "2511250001"}),
               ("GET", "/quick/user/orders"): (200, {"stat": "Ok", "data": [
                   {"nOrdNo": "2511250001", "ordSt": "open", "exSeg": "nse_fo", "tok": "52176", "trdSym": "NIFTY25NOV24000CE",
                    "trnsTp": "B", "qty": "75", "fldQty": "0", "prc": "120.5", "avgPrc": "0", "trgPrc": "0", "prcTp": "L",
                    "prod": "NRML"}]}),
               ("POST", "/quick/order/vr/modify"): (200, {"stat": "Ok", "nOrdNo": "2511250001"}),
               ("POST", "/quick/order/rule/ms/plac"): (400, {}),
               ("POST", "/quick/order/cancel"): (200, {"stat": "Ok", "result": "2511250001"})}
    broker, http = kotak_broker(tmp_path, answers)
    placed = broker.place_order({"exchange": "NFO", "tradingsymbol": "NIFTY25NOV24000CE", "transaction_type": "BUY",
                                 "quantity": 75, "product": "NRML", "order_type": "LIMIT", "price": 120.5})
    method, url, sent = http.sent[-1]
    assert url == "https://e21.kotaksecurities.com/quick/order/rule/ms/place" and placed["order_id"] == "2511250001"
    body = json.loads(sent["data"]["jData"])
    assert (body["es"], body["ts"], body["tt"], body["pt"], body["qt"], body["pr"]) == \
        ("nse_fo", "NIFTY25NOV24000CE", "B", "L", "75", "120.5")
    assert sent["headers"]["Sid"] == "sid-1" and sent["headers"]["Auth"] == "trade-tok"
    [order] = broker.orders()
    assert (order["tradingsymbol"], order["status"], order["order_type"]) == ("NIFTY25NOV24000CE", "OPEN", "LIMIT")
    broker.modify_order("2511250001", price=121.0)
    body = json.loads(http.sent[-1][2]["data"]["jData"])
    assert (body["no"], body["pr"], body["qt"], body["pt"]) == ("2511250001", "121.0", "75", "L")
    broker.cancel_order("2511250001")
    assert json.loads(http.sent[-1][2]["data"]["jData"]) == {"on": "2511250001", "am": "NO"}
    with pytest.raises(KiteError, match="index cannot"):
        broker.place_order({"exchange": "NSE", "tradingsymbol": "NIFTY 50", "transaction_type": "BUY", "quantity": 1})


def test_kotak_quotes_and_candles(tmp_path):
    answers = {("GET", "/all"): (200, [{"exchange_token": "2885", "exchange": "nse_cm", "ltp": "1510.5",
                                        "ohlc": {"open": "1500", "high": "1520", "low": "1495", "close": "1490"},
                                        "last_volume": "100", "open_int": "0", "depth": {"buy": [], "sell": []}}]),
               ("GET", "/market-data/1.0/historical/details"): (200, {"status": "success", "data": {"candles": [
                   ["2025-11-14T09:15:00+0530", 100, 101, 99, 100.5, 10, 0]]}})}
    broker, http = kotak_broker(tmp_path, answers)
    assert broker.ltp(["NSE:RELIANCE"]) == {"NSE:RELIANCE": 1510.5}
    assert "nse_cm|2885" in http.sent[-1][1]
    rows = broker.candles("NSE:RELIANCE", "5m", datetime(2025, 11, 14, 9, 15), datetime(2025, 11, 14, 15, 30))
    params = http.sent[-1][2]["params"]
    assert (params["neosymbol"], params["interval"]) == ("nse_cm|2885", "5min")
    assert rows[0]["date"] == "2025-11-14T09:15:00+0530" and rows[0]["close"] == 100.5


def noren_file():
    return ("Exchange,Token,LotSize,Symbol,TradingSymbol,Expiry,Instrument,OptionType,StrikePrice,TickSize\n"
            "NSE,2885,1,RELIANCE,RELIANCE-EQ,,EQ,XX,0,0.05\n"
            "NSE,26000,1,Nifty 50,Nifty 50,,INDEX,XX,0,0.05\n"
            "NFO,52176,75,NIFTY,NIFTY25NOV25C24000,25-NOV-2025,OPTIDX,CE,24000,0.05\n")


def shoonya(tmp_path, answers, token="acc"):
    broker, http = adapter(noren.Shoonya, list(noren.contracts(noren_file())), answers,
                           {"user_id": "FA123", "api_key": "CID", "api_secret": "SEC"}, tmp_path, token=token)
    return broker, http


def test_noren_symbol_file_maps_to_kite_names():
    rows = {(c.exchange, c.kind, c.symbol) for c in noren.contracts(noren_file())}
    assert {("NSE", "EQ", "RELIANCE"), ("NSE", "INDEX", "NIFTY 50")} <= rows
    option = next(c for c in noren.contracts(noren_file()) if c.kind == "CE")
    assert (option.underlying, option.strike, option.expiry) == ("NIFTY", 24000.0, date(2025, 11, 25))


def test_shoonya_oauth_sign_in_with_checksum(tmp_path):
    answers = {("POST", "/GenAcsTok"): (200, {"stat": "Ok", "access_token": "acc-1", "USERID": "FA123", "actid": "FA123",
                                              "refresh_token": "r", "susertoken": "s"})}
    broker, http = shoonya(tmp_path, answers, token=None)
    assert BROKERS["shoonya"]["cls"].login_kind == "oauth"
    url = broker.login()["url"]
    assert parse_qs(urlsplit(url).query) == {"client_id": ["CID"]}
    broker.complete_login({"code": "x1y2"})
    method, sent_url, sent = http.sent[-1]
    assert sent_url == noren.Shoonya.api_host + "/GenAcsTok"
    values = json.loads(sent["content"].removeprefix("jData="))
    assert values["checksum"] == hashlib.sha256(b"CIDSECx1y2").hexdigest() and values["code"] == "x1y2"
    assert broker.token == "acc-1" and broker.actid == "FA123"
    with pytest.raises(KiteError, match="not started"):
        broker.complete_login({"code": "again"})


def test_shoonya_orders_quotes_and_candles(tmp_path):
    answers = {("POST", "/PlaceOrder"): (200, {"stat": "Ok", "norenordno": "2511250009"}),
               ("POST", "/OrderBook"): (200, [{"stat": "Ok", "norenordno": "2511250009", "exch": "NFO", "token": "52176",
                                               "tsym": "NIFTY25NOV25C24000", "trantype": "S", "qty": "75", "fillshares": "0",
                                               "prc": "120.50", "prctyp": "LMT", "prd": "M", "status": "OPEN"}]),
               ("POST", "/ModifyOrder"): (200, {"stat": "Ok", "result": "2511250009"}),
               ("POST", "/GetQuotes"): (200, {"stat": "Ok", "lp": "1510.50", "o": "1500", "h": "1520", "l": "1495",
                                              "c": "1490", "v": "100", "bp1": "1510.4", "bq1": "5"}),
               ("POST", "/TPSeries"): (200, [{"stat": "Ok", "time": "14-11-2025 09:15:00", "into": "100", "inth": "101",
                                              "intl": "99", "intc": "100.5", "intv": "10"}])}
    broker, http = shoonya(tmp_path, answers)
    broker.uid = broker.actid = "FA123"
    broker.place_order({"exchange": "NFO", "tradingsymbol": "NIFTY25NOV24000CE", "transaction_type": "SELL",
                        "quantity": 75, "product": "NRML", "order_type": "LIMIT", "price": 120.5})
    sent = http.sent[-1][2]
    values = json.loads(sent["content"].removeprefix("jData="))
    assert sent["headers"]["Authorization"] == "Bearer acc"
    assert (values["tsym"], values["trantype"], values["prd"], values["prctyp"], values["uid"]) == \
        ("NIFTY25NOV25C24000", "S", "M", "LMT", "FA123")
    [order] = broker.orders()
    assert (order["tradingsymbol"], order["status"], order["product"]) == ("NIFTY25NOV24000CE", "OPEN", "NRML")
    assert "_tsym" not in order
    broker.modify_order("2511250009", price=121)
    values = json.loads(http.sent[-1][2]["content"].removeprefix("jData="))
    assert (values["norenordno"], values["exch"], values["prc"], values["qty"]) == ("2511250009", "NFO", "121", "75")
    assert broker.ltp(["NSE:RELIANCE"]) == {"NSE:RELIANCE": 1510.5}
    rows = broker.candles("NSE:RELIANCE", "5m", datetime(2025, 11, 14, 9, 15), datetime(2025, 11, 14, 15, 30))
    assert json.loads(http.sent[-1][2]["content"].removeprefix("jData="))["intrv"] == "5"
    assert rows[0]["date"] == "2025-11-14T09:15:00+0530" and rows[0]["close"] == 100.5
