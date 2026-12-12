"""Dhan, Fyers, Angel One and Groww brought to the Upstox level: modify, sign-in that lasts, Dhan's API-key sign-in."""

from __future__ import annotations

from datetime import datetime

import pytest

from desk.brokers import angelone, dhan, fyers, groww
from desk.brokers.base import next_at
from desk.kite import KiteError
from tests.test_brokers import adapter, angel_rows, dhan_csv, fyers_files, groww_csv


def test_next_at_rolls_to_tomorrow_once_past():
    assert next_at(datetime(2026, 12, 12, 5, 0), 6, 30) == datetime(2026, 12, 12, 6, 30)
    assert next_at(datetime(2026, 12, 12, 9, 0), 6, 30) == datetime(2026, 12, 13, 6, 30)
    assert next_at(datetime(2026, 12, 12, 9, 0), 0, 0) == datetime(2026, 12, 13, 0, 0)


def test_dhan_signs_in_with_api_key_through_consent(tmp_path):
    answers = {("POST", "/app/generate-consent"): (200, {"consentAppId": "c-1", "consentAppStatus": "GENERATED",
                                                          "status": "success"}),
               ("GET", "/app/consumeApp-consent"): (200, {"dhanClientId": "1100", "dhanClientName": "A",
                                                          "accessToken": "tok-24h"})}
    broker, http = adapter(dhan.Dhan, [], answers, {"client_id": "1100", "api_key": "k", "api_secret": "s"},
                           tmp_path, token=None)
    assert broker.status()["login_kind"] == "oauth"
    login = broker.login()
    method, url, sent = http.sent[-1]
    assert url == dhan.AUTH_URL + "/app/generate-consent" and sent["params"] == {"client_id": "1100"}
    assert sent["headers"]["app_id"] == "k" and sent["headers"]["app_secret"] == "s"
    assert login["url"].endswith("consentApp-login?consentAppId=c-1")
    broker.complete_login({"tokenId": "t-9"})
    assert broker.token == "tok-24h" and http.sent[-1][2]["params"] == {"tokenId": "t-9"}
    assert broker.session_until()
    # The redirect can be used only once.
    with pytest.raises(KiteError, match="not started"):
        broker.complete_login({"tokenId": "t-9"})


def test_dhan_pasted_token_still_works_and_needs_something():
    broker = dhan.Dhan(session_path=None, http=lambda *a, **k: (200, {}))
    with pytest.raises(KiteError, match="API key and secret, or an access token"):
        broker.connect({"client_id": "1100"})


def test_dhan_modify_fills_the_rest_from_the_order(tmp_path):
    answers = {("GET", "/orders/55"): (200, {"orderId": "55", "orderType": "STOP_LOSS", "quantity": 75, "price": 100.0,
                                             "triggerPrice": 99.0, "validity": "DAY"}),
               ("PUT", "/orders/55"): (200, {"orderId": "55", "orderStatus": "PENDING"})}
    broker, http = adapter(dhan.Dhan, [], answers, {"client_id": "1100", "access_token": "x"}, tmp_path, token="x")
    assert "modify_order" in broker.status()["tools"]
    assert broker.modify_order("55", price=101.0)["order_id"] == "55"
    body = http.sent[-1][2]["json"]
    assert (body["orderType"], body["quantity"], body["price"], body["triggerPrice"]) == ("STOP_LOSS", 75, 101.0, 99.0)


def test_dhan_static_ip_refusal_says_what_to_do(tmp_path):
    answers = {("POST", "/orders"): (400, {"errorCode": "DH-905", "errorMessage": "Invalid IP"})}
    broker, _ = adapter(dhan.Dhan, list(dhan.contracts(dhan_csv())), answers,
                        {"client_id": "1100", "access_token": "x"}, tmp_path, token="x")
    with pytest.raises(KiteError, match="static IP"):
        broker.place_order({"exchange": "NFO", "tradingsymbol": "NIFTY25NOV24000CE", "transaction_type": "BUY",
                            "quantity": 75, "product": "NRML", "order_type": "LIMIT", "price": 150.0})


def test_fyers_modify_sends_only_what_changed(tmp_path):
    answers = {("PATCH", "/orders/sync"): (200, {"s": "ok", "id": "808"})}
    broker, http = adapter(fyers.Fyers, [], answers, {"app_id": "A-100", "secret_key": "s"}, tmp_path)
    broker.modify_order("808", order_type="SL", price=101.0, trigger_price=100.5)
    assert http.sent[-1][2]["json"] == {"id": "808", "type": 4, "limitPrice": 101.0, "stopPrice": 100.5}
    assert fyers.Fyers().token_ends(datetime(2026, 12, 12, 10, 0)) == datetime(2026, 12, 13, 6, 30)


def test_angel_one_modify_and_cancel_keep_the_orders_variety(tmp_path):
    book = [{"orderid": "9", "variety": "STOPLOSS", "ordertype": "STOPLOSS_LIMIT", "producttype": "INTRADAY",
             "duration": "DAY", "price": 80.0, "triggerprice": 79.0, "quantity": "75", "tradingsymbol": "X",
             "symboltoken": "52177", "exchange": "NFO"}]
    answers = {("GET", "/order/v1/getOrderBook"): (200, {"status": True, "data": book}),
               ("POST", "/order/v1/modifyOrder"): (200, {"status": True, "data": {"orderid": "9"}}),
               ("POST", "/order/v1/cancelOrder"): (200, {"status": True, "data": {"orderid": "9"}})}
    broker, http = adapter(angelone.AngelOne, list(angelone.contracts(angel_rows())), answers,
                           {"api_key": "key", "client_code": "A123", "pin": "1", "totp_secret": "JBSWY3DPEHPK3PXP"},
                           tmp_path)
    broker.modify_order("9", trigger_price=78.0)
    body = http.sent[-1][2]["json"]
    assert (body["variety"], body["ordertype"], body["price"], body["triggerprice"], body["quantity"]) == \
        ("STOPLOSS", "STOPLOSS_LIMIT", "80.0", "78.0", "75")
    broker.cancel_order("9")
    assert http.sent[-1][2]["json"] == {"variety": "STOPLOSS", "orderid": "9"}
    with pytest.raises(KiteError, match="no open order"):
        broker.modify_order("10", price=1)


def test_groww_modify_uses_the_orders_segment(tmp_path):
    answers = {("GET", "/order/list"): (200, {"status": "SUCCESS", "payload": {"order_list": [
                   {"groww_order_id": "G1", "trading_symbol": "RELIANCE", "exchange": "NSE", "segment": "CASH",
                    "order_status": "OPEN", "quantity": 5, "price": 1500.0, "order_type": "LIMIT",
                    "transaction_type": "BUY", "product": "CNC"}]}}),
               ("POST", "/order/modify"): (200, {"status": "SUCCESS", "payload": {"groww_order_id": "G1"}})}
    broker, http = adapter(groww.Groww, list(groww.contracts(groww_csv())), answers, {"access_token": "t"}, tmp_path)
    assert broker.modify_order("G1", price=1490.0)["order_id"] == "G1"
    body = http.sent[-1][2]["json"]
    assert (body["segment"], body["order_type"], body["quantity"], body["price"]) == ("CASH", "LIMIT", 5, 1490.0)
