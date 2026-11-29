"""Paper short selling (crypto and currencies), the currency paper book in rupees, the currency feed, and the
full Binance coin list."""
from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from desk.cryptopaper import FEE, CryptoPaper, PaperError
from desk.forexpaper import FEE as FX_FEE, MARGIN_PCT, ForexPaper
from desk.marketdata import MarketDataError
from desk.marketdata.crypto import CryptoFeed, catalog, pair, tickers
from desk.marketdata.forex import ForexFeed, session


class Prices:
    def __init__(self, closed=False, **prices):
        self.prices, self.closed = prices, closed

    def __call__(self, symbols):
        return {s: ({"price": self.prices[s], "closed": self.closed} if s in self.prices else {"error": "feed down"})
                for s in symbols}


@pytest.fixture
def book(tmp_path):
    prices = Prices(BTCUSDT=100.0, ETHUSDT=10.0)
    return CryptoPaper(tmp_path / "p.json", prices, now=lambda: 1000.0, start_worker=False), prices


# -- crypto: short selling -------------------------------------------------------------------------------------

def test_short_sell_profits_when_the_price_falls_and_buy_buys_it_back(book):
    paper, prices = book
    r = paper.place({"symbol": "BTCUSDT", "side": "SELL", "short": True, "quantity": 2})
    assert r["filled"] and r["trade"]["action"] == "short"
    view = paper.view()
    pos = view["positions"][0]
    assert pos["side"] == "short" and pos["quantity"] == 2 and pos["avg"] == 100.0
    assert view["free_cash"] == pytest.approx(10_000 - 200 - 200 * FEE)      # the sale's value is set aside
    prices.prices["BTCUSDT"] = 80.0
    view = paper.view()
    assert view["positions"][0]["unrealized"] == pytest.approx(40.0)
    assert view["positions"][0]["unrealized_pct"] == pytest.approx(20.0)
    r = paper.place({"symbol": "BTCUSDT", "side": "BUY", "quantity": 2})
    assert r["trade"]["action"] == "cover" and r["trade"]["realized"] == pytest.approx(40.0)
    view = paper.view()
    assert view["positions"] == [] and view["pnl"] == pytest.approx(40.0 - 0.2 - 0.16)
    assert view["free_cash"] == pytest.approx(view["equity"])


def test_shorts_add_up_and_many_trades_on_many_coins(book):
    paper, prices = book
    paper.place({"symbol": "BTCUSDT", "side": "SHORT", "quantity": 1})
    prices.prices["BTCUSDT"] = 110.0
    paper.place({"symbol": "BTCUSDT", "side": "SHORT", "quantity": 1})
    paper.place({"symbol": "ETHUSDT", "side": "BUY", "quantity": 10})
    view = paper.view()
    btc = next(p for p in view["positions"] if p["symbol"] == "BTCUSDT")
    assert btc["quantity"] == 2 and btc["avg"] == pytest.approx(105.0) and btc["side"] == "short"
    assert {p["side"] for p in view["positions"]} == {"short", "long"}


def test_short_sell_needs_cash_and_no_long_and_sell_never_shorts_by_itself(book):
    paper, _ = book
    with pytest.raises(PaperError, match="Not enough paper cash"):
        paper.place({"symbol": "BTCUSDT", "side": "SHORT", "quantity": 100})       # 10,000 + fee
    paper.place({"symbol": "BTCUSDT", "side": "BUY", "quantity": 1})
    with pytest.raises(PaperError, match="Sell those first"):
        paper.place({"symbol": "BTCUSDT", "side": "SHORT", "quantity": 1})
    with pytest.raises(PaperError, match="choose Short sell"):
        paper.place({"symbol": "BTCUSDT", "side": "SELL", "quantity": 2})


def test_a_buy_bigger_than_the_short_buys_it_back_then_opens_a_long(book):
    paper, _ = book
    paper.place({"symbol": "BTCUSDT", "side": "SHORT", "quantity": 1})
    r = paper.place({"symbol": "BTCUSDT", "side": "BUY", "quantity": 3})
    assert [t["action"] for t in r["trades"]] == ["cover", "buy"]
    pos = paper.view()["positions"][0]
    assert pos["side"] == "long" and pos["quantity"] == 2 and pos["avg"] == 100.0


def test_short_stoploss_above_and_target_below(book):
    paper, prices = book
    with pytest.raises(PaperError, match="short sale the stoploss"):
        paper.place({"symbol": "BTCUSDT", "side": "SHORT", "quantity": 1, "stop": 90})
    r = paper.place({"symbol": "BTCUSDT", "side": "SHORT", "quantity": 1, "stop": 110, "target": 90})
    assert r["bracket"]["side"] == "short"
    with pytest.raises(PaperError, match="held for your stoploss and target"):
        paper.place({"symbol": "BTCUSDT", "side": "BUY", "quantity": 1})
    prices.prices["BTCUSDT"] = 89.0
    fills = paper.check()
    assert fills[0]["kind"] == "target" and fills[0]["price"] == 90.0 and fills[0]["action"] == "cover"
    assert paper.view()["positions"] == [] and paper.view()["brackets"] == []
    # the stoploss buys back at the last price
    paper.place({"symbol": "BTCUSDT", "side": "SHORT", "quantity": 1, "stop": 95})
    prices.prices["BTCUSDT"] = 96.0
    fills = paper.check()
    assert fills[0]["kind"] == "stoploss" and fills[0]["price"] == 96.0


def test_a_buy_with_levels_on_a_short_is_refused(book):
    paper, _ = book
    paper.place({"symbol": "BTCUSDT", "side": "SHORT", "quantity": 1})
    with pytest.raises(PaperError, match="buys back 1"):
        paper.place({"symbol": "BTCUSDT", "side": "BUY", "quantity": 1, "stop": 90})


def test_protect_a_short_and_move_its_levels(book):
    paper, _ = book
    paper.place({"symbol": "BTCUSDT", "side": "SHORT", "quantity": 1})
    with pytest.raises(PaperError, match="short sale the target"):
        paper.protect({"symbol": "BTCUSDT", "target": 120})
    b = paper.protect({"symbol": "BTCUSDT", "stop": 120, "target": 80})
    assert b["side"] == "short" and b["quantity"] == 1
    with pytest.raises(PaperError, match="already has a stoploss"):
        paper.protect({"symbol": "BTCUSDT", "stop": 130})
    with pytest.raises(PaperError, match="short sale the stoploss"):
        paper.change_bracket(b["id"], {"stop": 90})
    assert paper.change_bracket(b["id"], {"stop": 115, "target": 85})["stop"] == 115


def test_limit_short_waits_holds_cash_and_fills_at_its_price(book):
    paper, prices = book
    r = paper.place({"symbol": "BTCUSDT", "side": "SHORT", "type": "LIMIT", "quantity": 50, "price": 110,
                     "stop": 120, "target": 100})
    assert not r["filled"] and r["order"]["reserved"] == pytest.approx(50 * 110 * (1 + FEE))
    with pytest.raises(PaperError, match="Not enough paper cash"):
        paper.place({"symbol": "ETHUSDT", "side": "BUY", "quantity": 500})
    prices.prices["BTCUSDT"] = 111.0
    fills = paper.check()
    assert fills[0]["price"] == 110.0 and fills[0]["action"] == "short"
    view = paper.view()
    assert view["orders"] == [] and view["brackets"][0]["side"] == "short"


def test_margin_call_closes_a_short_when_the_price_doubles(book):
    paper, prices = book
    paper.place({"symbol": "BTCUSDT", "side": "SHORT", "quantity": 1})
    prices.prices["BTCUSDT"] = 199.0
    assert paper.check() == []
    prices.prices["BTCUSDT"] = 200.0
    fills = paper.check()
    assert fills[0]["kind"] == "margin call" and fills[0]["realized"] == pytest.approx(-100.0)
    assert paper.view()["positions"] == []


def test_a_book_saved_before_short_selling_keeps_its_money(tmp_path):
    path = tmp_path / "p.json"
    path.write_text(json.dumps({"start": 10_000, "cash": 10_000 - 200.2, "realized": 0.0, "fees": 0.2, "created": 1,
                                "positions": {"BTCUSDT": {"quantity": 2.0, "avg": 100.0}},
                                "orders": [{"id": "a", "symbol": "BTCUSDT", "side": "SELL", "quantity": 1.0,
                                            "price": 150.0, "reserved": 0.0, "created": 2}],
                                "trades": [], "brackets": [{"id": "b", "symbol": "BTCUSDT", "quantity": 1.0,
                                                            "stop": 90.0, "target": None, "entry": 100.0,
                                                            "created": 3}]}))
    paper = CryptoPaper(path, Prices(BTCUSDT=100.0), start_worker=False)
    view = paper.view()
    assert view["equity"] == pytest.approx(10_000 - 0.2) and view["free_cash"] == pytest.approx(10_000 - 200.2)
    assert view["brackets"][0]["side"] == "long"
    with pytest.raises(PaperError, match="free to sell"):           # one coin waits to sell, one is guarded
        paper.place({"symbol": "BTCUSDT", "side": "SELL", "quantity": 1})


# -- currencies -------------------------------------------------------------------------------------------------

class Rates:
    def __init__(self, **rates):
        self.rates = rates

    def __call__(self, currencies):
        return {c: ({"rate": self.rates[c]} if c in self.rates else {"error": "no rate"}) for c in currencies}


@pytest.fixture
def fx(tmp_path):
    prices = Prices(USDINR=84.0, EURUSD=1.10)
    rates = Rates(USD=84.0)
    return ForexPaper(tmp_path / "fx.json", prices, rates, now=lambda: 1000.0, start_worker=False), prices, rates


def test_currency_buy_and_short_on_margin_in_rupees(fx):
    paper, prices, rates = fx
    paper.place({"symbol": "USDINR", "side": "BUY", "quantity": 10_000})
    view = paper.view()
    value = 10_000 * 84.0
    assert view["account"] == "INR" and view["positions"][0]["margin"] == pytest.approx(value * MARGIN_PCT)
    assert view["free_cash"] == pytest.approx(1_000_000 - value * FX_FEE - value * MARGIN_PCT)
    prices.prices["USDINR"] = 84.5
    assert paper.view()["positions"][0]["unrealized"] == pytest.approx(5_000.0)
    # EURUSD is priced in dollars: profit is turned into rupees at the dollar's rate
    paper.place({"symbol": "EURUSD", "side": "SHORT", "quantity": 10_000})
    prices.prices["EURUSD"] = 1.09
    eur = next(p for p in paper.view()["positions"] if p["symbol"] == "EURUSD")
    assert eur["side"] == "short" and eur["unrealized"] == pytest.approx(0.01 * 10_000 * 84.0)
    r = paper.place({"symbol": "EURUSD", "side": "BUY", "quantity": 10_000})
    assert r["trade"]["realized"] == pytest.approx(8_400.0)


def test_currency_needs_a_rate_and_an_open_market(fx):
    paper, prices, rates = fx
    prices.prices["USDJPY"] = 150.0
    with pytest.raises(PaperError, match="No live JPY to INR rate"):
        paper.place({"symbol": "USDJPY", "side": "BUY", "quantity": 1000})
    prices.closed = True
    with pytest.raises(PaperError, match="closed now"):
        paper.place({"symbol": "USDINR", "side": "BUY", "quantity": 1000})
    r = paper.place({"symbol": "USDINR", "side": "BUY", "type": "LIMIT", "quantity": 1000, "price": 83})
    assert not r["filled"]
    with pytest.raises(ValueError, match="not in the currency list"):
        paper.place({"symbol": "XAUUSD", "side": "BUY", "quantity": 1})


def test_currency_margin_call_at_a_five_percent_move(fx):
    paper, prices, _ = fx
    paper.place({"symbol": "USDINR", "side": "BUY", "quantity": 100_000})
    prices.prices["USDINR"] = 84.0 * (1 - MARGIN_PCT) + 0.01
    assert paper.check() == []
    prices.prices["USDINR"] = 84.0 * (1 - MARGIN_PCT)
    assert paper.check()[0]["kind"] == "margin call"


# -- feeds ------------------------------------------------------------------------------------------------------

def yahoo(price=84.2, stamp=1_700_000_000, closes=(84.0, 84.1, None, 84.2)):
    return {"chart": {"result": [{"meta": {"regularMarketPrice": price, "chartPreviousClose": 84.0,
                                           "regularMarketTime": stamp},
                                  "timestamp": [stamp - 3600 * (len(closes) - i) for i in range(len(closes))],
                                  "indicators": {"quote": [{"open": list(closes), "high": list(closes),
                                                            "low": list(closes), "close": list(closes)}]}}],
                      "error": None}}


def test_forex_feed_candles_quotes_rates_and_failures():
    now = 1_700_000_000 + 60          # a Tuesday
    calls = []

    def http(url, params):
        calls.append(url)
        if "query1" in url:
            return 429, None
        if "JPYINR" in url:
            return 404, {"chart": {"result": None, "error": {"description": "No data found"}}}
        if "USDJPY" in url:
            return 200, yahoo(price=150.0)
        return 200, yahoo()

    feed = ForexFeed(http, now=lambda: now)
    out = feed.candles("usd/inr", "1h")
    assert out["symbol"] == "USDINR" and len(out["candles"]) == 3 and out["live"]["kind"] == "refetch"
    assert out["session"]["open"] and out["candles"][-1]["close"] == 84.2
    q = feed.tickers(["USDINR"])["USDINR"]
    assert q["price"] == 84.2 and q["change_pct"] == pytest.approx(0.238, abs=1e-3) and not q["closed"]
    assert feed.rates(["INR"])["INR"] == {"rate": 1.0}
    assert feed.rates(["JPY"])["JPY"]["rate"] == pytest.approx(84.2 / 150.0)       # through the dollar
    assert any("query2" in c for c in calls)

    def down(url, params):
        raise OSError("offline")

    with pytest.raises(MarketDataError, match="Yahoo Finance did not answer"):
        ForexFeed(down, now=lambda: now).candles("EURUSD", "1d")
    assert "error" in ForexFeed(down, now=lambda: now).tickers(["EURUSD"])["EURUSD"]


def test_forex_weekend_is_closed():
    saturday = datetime(2026, 11, 28, 12, tzinfo=UTC).timestamp()
    sunday_late = datetime(2026, 11, 29, 22, 30, tzinfo=UTC).timestamp()
    assert not session(saturday)["open"] and session(sunday_late)["open"]


def test_every_binance_usdt_coin_is_offered_busiest_first():
    def http(url, params):
        return 200, [{"symbol": "PEPEUSDT", "quoteVolume": "900"}, {"symbol": "BTCUSDT", "quoteVolume": "5000"},
                     {"symbol": "USDCUSDT", "quoteVolume": "9999"}, {"symbol": "ETHBTC", "quoteVolume": "50"},
                     {"symbol": "DEADUSDT", "quoteVolume": "0"}]

    feed = CryptoFeed(http, now=lambda: 1.0)
    assert [c["symbol"] for c in catalog(feed)] == ["BTCUSDT", "PEPEUSDT"]
    assert catalog(feed)[0]["name"] == "Bitcoin"
    assert pair("pepe/usdt") == ("PEPEUSDT", "PEPE", "PEPE", None)
    with pytest.raises(ValueError, match="not in the crypto list"):
        pair("USDCUSDT")

    def down(url, params):
        raise OSError("offline")

    assert any(c["symbol"] == "BTCUSDT" for c in catalog(CryptoFeed(down, now=lambda: 1.0)))


def test_one_unlisted_coin_does_not_blank_the_others():
    def http(url, params):
        symbols = json.loads(params["symbols"])
        if "NOPEUSDT" in symbols:
            return 400, {"code": -1121, "msg": "Invalid symbol."}
        return 200, [{"symbol": s, "lastPrice": "10", "openPrice": "10"} for s in symbols]

    out = tickers(CryptoFeed(http, now=lambda: 5000.0), ["BTCUSDT", "NOPEUSDT"])
    assert out["BTCUSDT"]["price"] == 10.0 and "does not list NOPEUSDT" in out["NOPEUSDT"]["error"]


# -- through the API ----------------------------------------------------------------------------------------------

def test_api_currencies_chart_watchlist_and_both_paper_books(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("BHARAT_DESK_HOME", str(tmp_path / "home"))      # its paper books stay out of other tests

    from desk.server import create_app
    from desk.settings import Settings

    settings = Settings(tmp_path / "settings.json")
    settings.update({"enforce_trade_window": False})
    app = create_app(settings=settings, token="t")
    tuesday = datetime(2026, 11, 24, 10, tzinfo=UTC).timestamp()
    app.state.forex = ForexFeed(lambda url, params: (200, yahoo(stamp=int(tuesday) - 60)), now=lambda: tuesday)
    app.state.fxpaper.prices = lambda symbols: app.state.forex.tickers(symbols)
    app.state.fxpaper.rates = lambda currencies: app.state.forex.rates(currencies)
    app.state.fxpaper._start_worker = False
    app.state.cpaper.prices = Prices(BTCUSDT=100.0)
    app.state.cpaper._start_worker = False
    with TestClient(app, headers={"X-Desk-Token": "t"}) as client:
        catalog_ = client.get("/api/md/catalog").json()
        assert any(p["symbol"] == "EURUSD" for p in catalog_["forex"])
        out = client.get("/api/md/candles?venue=forex&symbol=USDINR&tf=1h").json()
        assert out["market"] == "forex" and out["candles"] and out["session"]["open"]
        r = client.post("/api/fxpaper/order", json={"symbol": "USDINR", "side": "SELL", "short": True, "quantity": 1000})
        assert r.status_code == 200 and r.json()["book"]["positions"][0]["side"] == "short"
        assert r.json()["book"]["account"] == "INR"
        r = client.post("/api/cpaper/order", json={"symbol": "BTCUSDT", "side": "SELL", "short": True, "quantity": 1,
                                                   "stop": 110, "target": 90})
        assert r.status_code == 200 and r.json()["bracket"]["side"] == "short"
        client.put("/api/md/watchlist", json={"items": [{"venue": "forex", "symbol": "USDINR"}]})
        assert client.get("/api/md/prices").json()["prices"]["forex:USDINR"]["price"] == 84.2
        assert client.post("/api/fxpaper/reset", json={}).json()["free_cash"] == 1_000_000
