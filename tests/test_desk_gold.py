"""Gold (USD) for learning: COMEX futures history from Yahoo (GC=F), the PAXG token live from Binance (Coinbase
when Binance fails), the futures' trading hours, practice trading in the currency paper book, and no real order."""
from __future__ import annotations

from datetime import UTC, datetime

import pytest

from desk.forexpaper import ForexPaper
from desk.marketdata import MarketDataError
from desk.marketdata.forex import ForexFeed, catalog, gold_session, pair

TUESDAY = datetime(2026, 11, 24, 10, tzinfo=UTC).timestamp()     # 05:00 New York: futures open


def yahoo(price=4040.0, stamp=int(TUESDAY) - 60, closes=(4030.0, 4035.0, None, 4040.0)):
    return {"chart": {"result": [{"meta": {"regularMarketPrice": price, "chartPreviousClose": 4000.0,
                                           "regularMarketTime": stamp},
                                  "timestamp": [stamp - 3600 * (len(closes) - i) for i in range(len(closes))],
                                  "indicators": {"quote": [{"open": list(closes), "high": list(closes),
                                                            "low": list(closes), "close": list(closes),
                                                            "volume": [10, 20, None, 30]}]}}],
                      "error": None}}


def kline(t, price):
    return [t * 1000, str(price), str(price + 2), str(price - 2), str(price + 1), "5.5"]


class Http:
    """Answers Yahoo, Binance and Coinbase the way they answer, and records every URL asked for."""

    def __init__(self, paxg=4010.0, binance=True, coinbase=True, futures=4040.0, stamp=int(TUESDAY) - 60):
        self.paxg, self.binance, self.coinbase, self.futures, self.stamp = paxg, binance, coinbase, futures, stamp
        self.urls: list[str] = []

    def __call__(self, url, params):
        self.urls.append(url)
        if "yahoo" in url:
            return 200, yahoo(price=self.futures, stamp=self.stamp)
        if "binance" in url:
            if not self.binance:
                raise OSError("offline")
            if url.endswith("/klines"):
                return 200, [kline(1_764_000_000 + 3600 * i, self.paxg - 3 + i) for i in range(3)]
            return 200, [{"symbol": "PAXGUSDT", "lastPrice": str(self.paxg), "openPrice": "4000"}]
        if "coinbase" in url:
            if not self.coinbase:
                raise OSError("offline")
            if url.endswith("/candles"):
                return 200, [[1_764_000_000, 3990, 4020, 4000, 4005, 1.0]]
            return 200, {"last": str(self.paxg), "open": "4000"}
        raise AssertionError(url)


def feed(http, now=TUESDAY):
    return ForexFeed(http, now=lambda: now)


# -- the symbols ----------------------------------------------------------------------------------------------

def test_gold_is_offered_first_with_its_unit_and_plain_names():
    items = catalog()
    assert [i["symbol"] for i in items[:2]] == ["XAUUSD", "PAXGUSD"]
    assert items[0]["unit"] == "troy ounces" and "not spot" in items[0]["name"]
    assert "1 token = 1 troy ounce" in items[1]["unit"]
    assert next(i for i in items if i["symbol"] == "USDINR")["unit"] is None
    assert pair("xau/usd")[0] == "XAUUSD" and pair("PAXGUSD")[1] == "PAXG"


# -- futures hours -------------------------------------------------------------------------------------------------

def test_gold_futures_hours_daily_pause_and_weekend_in_india_time():
    monday_pause = datetime(2026, 11, 30, 22, 30, tzinfo=UTC).timestamp()       # 17:30 New York (winter)
    s = gold_session(monday_pause)
    assert not s["open"] and "daily pause" in s["note"] and "from 03:30 to 04:30 India time" in s["note"]
    assert gold_session(datetime(2026, 11, 30, 23, 5, tzinfo=UTC).timestamp())["open"]       # 18:05 New York
    assert not gold_session(datetime(2026, 11, 28, 12, tzinfo=UTC).timestamp())["open"]      # Saturday
    assert not gold_session(datetime(2026, 11, 29, 22, 30, tzinfo=UTC).timestamp())["open"]  # Sunday 17:30 NY
    assert gold_session(datetime(2026, 11, 29, 23, 30, tzinfo=UTC).timestamp())["open"]      # Sunday 18:30 NY
    assert not gold_session(datetime(2026, 11, 27, 22, 30, tzinfo=UTC).timestamp())["open"]  # Friday 17:30 NY
    summer = gold_session(datetime(2026, 7, 1, 21, 30, tzinfo=UTC).timestamp())               # 17:30 New York (EDT)
    assert not summer["open"] and "from 02:30 to 03:30 India time" in summer["note"]


# -- candles and prices -----------------------------------------------------------------------------------------

def test_futures_candles_come_from_gc_f_say_what_they_are_and_how_far_from_paxg():
    http = Http(paxg=4010.0, futures=4040.0)
    out = feed(http).candles("XAUUSD", "1h")
    assert any("GC=F" in u for u in http.urls) and not any("XAUUSD=X" in u for u in http.urls)
    assert out["symbol"] == "XAUUSD" and out["unit"] == "troy ounces" and out["quote_currency"] == "USD"
    assert len(out["candles"]) == 3 and out["candles"][-1]["close"] == 4040.0 and out["candles"][0]["volume"] == 10
    assert out["live"]["kind"] == "refetch" and out["session"]["open"]
    text = " ".join(out["notes"])
    assert "10 minutes late" in text and "Not spot gold" in text and "next contract" in text
    assert "futures are 0.75% above the token" in text and "wider than usual" not in text


def test_a_wide_futures_to_token_gap_is_called_out_and_a_missing_token_price_is_left_out():
    text = " ".join(feed(Http(paxg=3900.0, futures=4040.0)).candles("XAUUSD", "1d")["notes"])
    assert "3.59% above" in text and "wider than usual" in text
    text = " ".join(feed(Http(binance=False, coinbase=False)).candles("XAUUSD", "1d")["notes"])
    assert "PAXG token" not in text and "Not spot gold" in text


def test_paxg_candles_are_live_from_binance_and_fall_back_to_coinbase():
    out = feed(Http()).candles("PAXGUSD", "15m")
    assert out["source"] == "Binance" and out["live"] == {
        "kind": "binance", "url": "wss://data-stream.binance.vision/ws/paxgusdt@kline_15m"}
    assert out["session"]["open"] and out["candles"][-1]["volume"] == 5.5 and "token, not the metal" in out["notes"][0]
    out = feed(Http(binance=False)).candles("PAXGUSD", "1h")
    assert out["source"] == "Coinbase" and out["live"]["product"] == "PAXG-USD"
    assert "Showing Coinbase PAXG-USD" in out["notes"][-1]
    with pytest.raises(MarketDataError, match="Fallback failed too"):
        feed(Http(binance=False, coinbase=False)).candles("PAXGUSD", "1h")


def test_gold_prices_closed_in_the_pause_or_when_stale_and_the_token_never_closes():
    http = Http()
    got = feed(http).tickers(["XAUUSD", "PAXGUSD"])
    assert got["XAUUSD"]["price"] == 4040.0 and not got["XAUUSD"]["closed"]
    assert got["PAXGUSD"]["price"] == 4010.0 and got["PAXGUSD"]["closed"] is False
    pause = datetime(2026, 11, 30, 22, 30, tzinfo=UTC).timestamp()
    assert feed(Http(stamp=int(pause) - 60), now=pause).tickers(["XAUUSD"])["XAUUSD"]["closed"]
    stale = feed(Http(stamp=int(TUESDAY) - 3600)).tickers(["XAUUSD"])["XAUUSD"]
    assert stale["closed"]
    assert "error" in feed(Http(binance=False, coinbase=False)).tickers(["PAXGUSD"])["PAXGUSD"]


# -- practice trading ----------------------------------------------------------------------------------------------

def test_gold_paper_trades_in_ounces_with_dollar_profit_in_rupees(tmp_path):
    prices = {"XAUUSD": {"price": 4000.0, "closed": False}, "PAXGUSD": {"price": 3990.0, "closed": False}}
    paper = ForexPaper(tmp_path / "fx.json", lambda symbols: {s: prices[s] for s in symbols},
                       lambda currencies: {c: {"rate": 85.0} for c in currencies}, now=lambda: TUESDAY,
                       start_worker=False)
    r = paper.place({"symbol": "XAUUSD", "side": "BUY", "quantity": 2})
    assert r["filled"]
    r = paper.place({"symbol": "PAXGUSD", "side": "SELL", "short": True, "quantity": 1})
    assert r["filled"]
    prices["XAUUSD"]["price"], prices["PAXGUSD"]["price"] = 4050.0, 3970.0
    rows = {p["symbol"]: p for p in paper.view()["positions"]}
    assert rows["XAUUSD"]["quantity"] == 2 and rows["PAXGUSD"]["side"] == "short"
    assert rows["XAUUSD"]["unrealized"] == pytest.approx(2 * 50 * 85.0, rel=1e-6)
    assert rows["PAXGUSD"]["unrealized"] == pytest.approx(20 * 85.0, rel=1e-6)
    prices["XAUUSD"]["closed"] = True
    with pytest.raises(Exception, match="closed"):
        paper.place({"symbol": "XAUUSD", "side": "BUY", "quantity": 1})


def test_api_gold_chart_paper_order_and_no_real_order(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("BHARAT_DESK_HOME", str(tmp_path / "home"))

    from desk.server import create_app
    from desk.settings import Settings

    settings = Settings(tmp_path / "settings.json")
    settings.update({"enforce_trade_window": False})
    app = create_app(settings=settings, token="t")
    app.state.forex = ForexFeed(Http(), now=lambda: TUESDAY)
    app.state.fxpaper.prices = lambda symbols: app.state.forex.tickers(symbols)
    app.state.fxpaper.rates = lambda currencies: {c: {"rate": 85.0} for c in currencies}
    app.state.fxpaper._start_worker = False
    with TestClient(app, headers={"X-Desk-Token": "t"}) as client:
        forex = client.get("/api/md/catalog").json()["forex"]
        assert forex[0]["symbol"] == "XAUUSD" and forex[0]["unit"] == "troy ounces"
        out = client.get("/api/md/candles?venue=forex&symbol=XAUUSD&tf=1h").json()
        assert out["market"] == "forex" and out["candles"] and "Not spot gold" in " ".join(out["notes"])
        out = client.get("/api/md/candles?venue=forex&symbol=PAXGUSD&tf=1h").json()
        assert out["live"]["kind"] == "binance"
        r = client.post("/api/fxpaper/order", json={"symbol": "XAUUSD", "side": "BUY", "quantity": 1})
        assert r.status_code == 200 and r.json()["book"]["positions"][0]["symbol"] == "XAUUSD"
        for path in ("/api/chart-orders/preview", "/api/chart-orders/size"):          # a live order needs a preview first
            r = client.post(path, json={"mode": "live", "symbol": "XAUUSD", "side": "BUY", "quantity": 1,
                                        "price": 4000, "entry": 4000, "stop": 3990, "order_type": "LIMIT"})
            assert r.status_code >= 400 and "learning only" in r.text, (path, r.text)
        r = client.get("/api/chart-orders?symbol=PAXGUSD")
        assert r.status_code >= 400 and "learning only" in r.text
