"""Crypto algos on Delta Exchange India, against a fake Delta API."""
from __future__ import annotations

import json
import urllib.parse
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from desk import delta as delta_module
from desk.delta import DeltaClient, DeltaError, round_tick, signature
from desk.deltaalgo import DeltaAlgoError, DeltaAlgos, arm_phrase
from desk.market import IST
from desk.settings import DEFAULTS, Settings
from desk.strategies import Param, Strategy


class FakeDelta:
    """Enough of Delta India's REST API for the algos: one perpetual, BTCUSD (0.001 BTC a contract)."""

    def __init__(self, clock):
        self.clock = clock
        self.price = 50_000.0
        self.closes: list[float] = []            # candle closes, newest last; the last is the forming candle
        self.position, self.entry = 0, None
        self.orders, self.brackets, self.cancels, self.leverage = [], [], [], []
        self.fail_bracket = False
        self.error: dict | None = None
        self.headers: list[dict] = []

    option_mark = 500.0
    option_quotes = {"best_bid": "490", "best_ask": "510"}

    def option_ticker(self, sym):
        return {"symbol": sym, "product_id": 900 + len(sym), "mark_price": str(self.option_mark),
                "spot_price": str(self.price), "quotes": {**self.option_quotes, "mark_iv": "0.55"},
                "greeks": {"delta": "0.5" if sym[0] == "C" else "-0.5", "theta": "-40"}, "oi_contracts": "120"}

    def __call__(self, method, url, headers, body):
        self.headers.append(headers)
        parsed = urllib.parse.urlparse(url)
        path, query = parsed.path, dict(urllib.parse.parse_qsl(parsed.query))
        if "api-key" in headers:
            if self.error:
                return 401, {"success": False, "error": self.error}
            assert headers["signature"] == signature("s3cretkey99", method, headers["timestamp"], path,
                                                     "?" + parsed.query if parsed.query else "", body)
        data = json.loads(body) if body else {}
        ok = lambda result: (200, {"success": True, "result": result})  # noqa: E731
        if path.startswith("/v2/products/C-BTC-") or path.startswith("/v2/products/P-BTC-"):
            sym = path.rsplit("/", 1)[1]
            return ok({"id": 900 + len(sym), "symbol": sym, "contract_value": "0.001", "tick_size": "0.1",
                       "contract_type": "call_options" if sym[0] == "C" else "put_options", "state": "live",
                       "initial_margin": "0.5", "taker_commission_rate": "0.0001", "strike_price": sym.split("-")[2],
                       "underlying_asset": {"symbol": "BTC"}, "product_specs": {"premium_commission_rate": "0.035"}})
        if path == "/v2/tickers" and query.get("contract_types") == "call_options,put_options":
            return ok([self.option_ticker(f"{k}-BTC-{strike}-{day}") for day in ("061226", "131226")
                       for strike in (49000, 50000, 51000) for k in ("C", "P")] + [self.option_ticker("C-BTC-50000-011226")])
        if path.startswith("/v2/tickers/C-BTC-") or path.startswith("/v2/tickers/P-BTC-"):
            return ok(self.option_ticker(path.rsplit("/", 1)[1]))
        if path == "/v2/products/BTCUSD":
            return ok({"id": 27, "symbol": "BTCUSD", "contract_value": "0.001", "tick_size": "0.5",
                       "contract_type": "perpetual_futures", "state": "live", "initial_margin": "0.5",
                       "taker_commission_rate": "0.0005"})
        if path.startswith("/v2/products/") and path.endswith("/leverage"):
            self.leverage.append(data["leverage"])
            return ok({})
        if path == "/v2/tickers/BTCUSD":
            return ok({"mark_price": str(self.price), "close": self.price})
        if path == "/v2/history/candles":
            minutes = delta_module.RESOLUTIONS[query["resolution"]]
            end = int(query["end"]) // (minutes * 60) * minutes * 60
            rows = [{"time": end - i * minutes * 60, "open": c, "high": c + 10, "low": c - 10, "close": c,
                     "volume": 5} for i, c in enumerate(reversed(self.closes))]
            return ok(rows)
        if path == "/v2/positions":
            return ok({"size": self.position, "entry_price": None if self.entry is None else str(self.entry)})
        if path == "/v2/orders" and method == "POST":
            signed = data["size"] if data["side"] == "buy" else -data["size"]
            if data.get("reduce_only"):
                assert abs(self.position + signed) < abs(self.position) or self.position + signed == 0
            self.position += signed
            fill = float(data["limit_price"]) if data.get("order_type") == "limit_order" else self.price
            self.entry = fill if self.position else None
            self.orders.append(data)
            return ok({"id": len(self.orders), "state": "closed", "unfilled_size": 0,
                       "average_fill_price": str(fill)})
        if path == "/v2/positions/margined":
            return ok([{"product_symbol": "BTCUSD", "product_id": 27, "size": self.position,
                        "entry_price": str(self.entry), "margin": "10", "product": {"contract_value": "0.001"}}]
                      if self.position else [])
        if path == "/v2/orders/bracket":
            if self.fail_bracket:
                return 400, {"success": False, "error": {"code": "bracket_order_position_exists"}}
            self.brackets.append(data)
            return ok({})
        if path == "/v2/orders/all":
            self.cancels.append(data)
            return ok({})
        if path == "/v2/fills":
            return ok([{"price": str(self.price), "size": "1", "side": "sell", "created_at": "2099-01-01T00:00:00Z"}])
        if path == "/v2/wallet/balances":
            return ok([{"asset_symbol": "USD", "balance": "120.5", "available_balance": "100", "position_margin": "20",
                        "order_margin": "0.5"}])
        raise AssertionError(f"unexpected {method} {path}")


def flip(bars: pd.DataFrame, fast: int = 2) -> pd.Series:
    """Long while the close is above the previous close."""
    return (bars["Close"] > bars["Close"].shift(1)).astype(int)


STRAT = Strategy("flip", "Up candle", "", (Param("fast", "Fast", 2, 1, 10),), flip)


class Library:
    def strategy(self, key):
        if key != "flip":
            raise ValueError(key)
        return STRAT


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 6, 3, 0, 30, tzinfo=IST)      # a Sunday: crypto still trades

    def __call__(self):
        return self.now


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("BHARAT_DESK_HOME", str(tmp_path))
    clock = Clock()
    fake = FakeDelta(lambda: clock.now.timestamp())
    fake.closes = list(np.linspace(100, 101, 60)) + [100.5]     # rising, then a forming candle
    settings = Settings(tmp_path / "settings.json")
    settings.update({"delta_exchange": {"api_key": "key12345", "api_secret": "s3cretkey99", "testnet": True,
                                        "inr_rate": 90}})
    engine = DeltaAlgos(settings, Library(), path=tmp_path / "delta.json", now=clock,
                        client_factory=lambda cfg: DeltaClient(cfg["api_key"], cfg["api_secret"], cfg["testnet"],
                                                               transport=fake, clock=lambda: clock.now.timestamp()))
    return engine, fake, clock, settings


def make(engine, **over):
    raw = {"name": "BTC flip", "symbol": "btcusd", "strategy": "flip", "interval": "5m", "direction": "both",
           "mode": "paper", "budget": 2_000, "leverage": 10, "stop_loss_pct": 1, "target_pct": 2}
    raw.update(over)
    return engine.create(raw)


def next_candle(clock, fake, close):
    """One more finished 5-minute candle closing at ``close``."""
    fake.closes[-1] = close
    fake.closes.append(close)
    clock.now += timedelta(minutes=5)


def test_signature_matches_deltas_reference_client():
    # The reference client signs method + timestamp + path + "?k=v&..." + compact JSON body.
    assert signature("s", "GET", "1", "/v2/x", "?a=1", "") == \
        __import__("hmac").new(b"s", b"GET1/v2/x?a=1", "sha256").hexdigest()
    assert delta_module.query_string({"a": 1, "b": "x y"}) == "?a=1&b=x+y"
    assert delta_module.body_string({"a": 1, "b": True}) == '{"a":1,"b":true}'
    assert round_tick(50123.3, 0.5) == 50123.5 and round_tick(0.123456, 0.0001) == 0.1235


def test_ip_whitelist_error_in_plain_words(rig):
    engine, fake, *_ = rig
    fake.error = {"code": "ip_not_whitelisted_for_api_key", "context": {"client_ip": "203.0.113.7"}}
    with pytest.raises(DeltaError) as err:
        engine.client().wallet()
    assert "203.0.113.7" in str(err.value) and "whitelist" in str(err.value)


def test_settings_mask_the_secret_and_check_the_rate(rig):
    *_, settings = rig
    public = settings.public()["delta_exchange"]
    assert public["api_secret"].startswith("•") and public["api_key"] == "key12345" and public["inr_rate"] == 90
    settings.update({"delta_exchange": {"api_secret": public["api_secret"]}})       # masked value sent back
    assert settings.get("delta_exchange")["api_secret"] == "s3cretkey99"
    with pytest.raises(ValueError):
        settings.update({"delta_exchange": {"inr_rate": 5}})
    assert DEFAULTS["delta_exchange"]["testnet"] is False


def test_paper_waits_for_a_fresh_signal_then_flips_long_and_short(rig):
    engine, fake, clock, _ = rig
    algo = make(engine)
    engine.set_enabled(algo["id"], True)
    # The strategy already says buy (rising candles), but not on a new signal: wait.
    out = engine.evaluate(algo["id"])
    assert out["algo"]["position"] == 0 and "Waiting for a new signal" in out["algo"]["log"][-1]["message"]
    # A down candle: a fresh sell signal, short.
    next_candle(clock, fake, 99.0)
    out = engine.evaluate(algo["id"])["algo"]
    # 2,000 ÷ 90 × 10 = $222.2 of exposure; one contract is 0.001 × 50,000 = $50 → 4 contracts.
    assert out["position"] == -4 and out["entry_price"] == 50_000
    assert out["stop"] == pytest.approx(50_500) and out["target"] == pytest.approx(49_000)
    # An up candle: close the short and go long, on the same candle.
    next_candle(clock, fake, 100.0)
    fake.price = 49_900.0
    out = engine.evaluate(algo["id"])["algo"]
    assert out["position"] == 4 and len(out["trades"]) == 1
    trade = out["trades"][0]
    assert trade["side"] == "Short" and trade["pnl_usd"] > 0
    # Stoploss: 1% below 49,900, watched on the mark price.
    fake.price = 49_300.0
    out = engine.evaluate(algo["id"])["algo"]
    assert out["position"] == 0 and "stoploss" in out["trades"][-1]["reason"]
    listed = engine.list()[0]
    assert listed["realised_inr"] == pytest.approx(listed["realised_usd"] * 90, abs=0.01)


def test_long_only_never_shorts_and_budget_too_small_is_reported(rig):
    engine, fake, clock, _ = rig
    algo = make(engine, direction="long", budget=100, leverage=1)
    engine.set_enabled(algo["id"], True)
    engine.evaluate(algo["id"])
    next_candle(clock, fake, 99.0)                     # sell signal: long-only stays flat
    assert engine.evaluate(algo["id"])["algo"]["position"] == 0
    next_candle(clock, fake, 100.0)                    # buy signal, but ₹100 is not one $50 contract (₹4,500)
    out = engine.evaluate(algo["id"])
    assert out["status"].startswith("Blocked") and "one contract" in out["status"]


def test_stoploss_beyond_liquidation_is_refused(rig):
    engine, *_ = rig
    with pytest.raises(DeltaAlgoError, match="liquidate"):
        make(engine, leverage=50, stop_loss_pct=3)


def test_live_needs_phrase_and_one_algo_per_contract(rig):
    engine, fake, clock, settings = rig
    algo = make(engine, mode="live")
    with pytest.raises(DeltaAlgoError, match="ARM LIVE"):
        engine.set_enabled(algo["id"], True, "yes")
    with pytest.raises(DeltaAlgoError, match="switched off"):
        engine.set_enabled(algo["id"], True, arm_phrase(algo["name"]))
    with pytest.raises(DeltaAlgoError, match="already trades BTCUSD"):
        make(engine, name="Second", mode="live")


def test_live_places_order_and_bracket_and_books_a_close_done_by_delta(rig):
    engine, fake, clock, settings = rig
    settings.update({"live_enabled": True})
    algo = make(engine, mode="live")
    engine.set_enabled(algo["id"], True, arm_phrase(algo["name"]))
    engine.evaluate(algo["id"])
    next_candle(clock, fake, 99.0)
    out = engine.evaluate(algo["id"])["algo"]
    assert fake.position == -4 and out["position"] == -4 and fake.leverage == ["10"]
    order = fake.orders[-1]
    assert order["side"] == "sell" and order["order_type"] == "market_order" and not order["reduce_only"]
    bracket = fake.brackets[-1]
    assert bracket["stop_loss_order"]["stop_price"] == "50500" and bracket["take_profit_order"]["stop_price"] == "49000"
    assert out["bracket"] is True
    # Delta's stoploss closes it while the app is away: the next check books it and clears leftover stops.
    fake.position, fake.price = 0, 50_500.0
    out = engine.evaluate(algo["id"])["algo"]
    assert out["position"] == 0 and "closed on Delta" in out["trades"][-1]["reason"]
    assert fake.cancels and fake.cancels[-1]["cancel_stop_orders"] is True


def test_live_mismatch_blocks_and_exit_closes_reduce_only(rig):
    engine, fake, clock, settings = rig
    settings.update({"live_enabled": True})
    algo = make(engine, mode="live")
    engine.set_enabled(algo["id"], True, arm_phrase(algo["name"]))
    engine.evaluate(algo["id"])
    next_candle(clock, fake, 99.0)
    engine.evaluate(algo["id"])
    fake.position = -7                                 # traded by hand on Delta
    out = engine.evaluate(algo["id"])
    assert out["status"].startswith("Blocked") and "expected -4" in out["status"]
    fake.position = -4
    out = engine.request_exit(algo["id"])
    assert out["position"] == 0 and out["enabled"] is False and fake.position == 0
    assert fake.orders[-1]["reduce_only"] is True and fake.orders[-1]["side"] == "buy"


def test_bracket_refused_falls_back_to_watching_the_price(rig):
    engine, fake, clock, settings = rig
    settings.update({"live_enabled": True})
    fake.fail_bracket = True
    algo = make(engine, mode="live")
    engine.set_enabled(algo["id"], True, arm_phrase(algo["name"]))
    engine.evaluate(algo["id"])
    next_candle(clock, fake, 99.0)
    out = engine.evaluate(algo["id"])["algo"]
    assert out["position"] == -4 and out["bracket"] is False
    fake.price = 50_600.0                               # above the 50,500 stoploss: the app closes it itself
    out = engine.evaluate(algo["id"])["algo"]
    assert out["position"] == 0 and fake.position == 0 and "stoploss" in out["trades"][-1]["reason"]


def test_daily_loss_limit_stops_new_trades(rig):
    engine, fake, clock, _ = rig
    algo = make(engine, day_loss_limit=500)
    engine.set_enabled(algo["id"], True)
    engine.evaluate(algo["id"])
    next_candle(clock, fake, 99.0)
    engine.evaluate(algo["id"])                         # short 4 at 50,000
    fake.price = 50_400.0                               # -$1.6 a contract-ish move: 4 × 0.001 × 400 = $1.6 = ₹144
    engine.get(algo["id"])["day_usd"] = -10.0           # a bad day so far: ₹900 lost
    out = engine.evaluate(algo["id"])["algo"]
    assert out["position"] == 0 and out["day_stopped"]
    next_candle(clock, fake, 100.0)
    out = engine.evaluate(algo["id"])["algo"]
    assert out["position"] == 0 and "daily loss limit" in out["log"][-1]["message"]


def test_stale_candles_are_not_traded(rig):
    engine, fake, clock, _ = rig
    algo = make(engine)
    engine.set_enabled(algo["id"], True)
    real = fake.__call__

    def old_candles(method, url, headers, body):
        status, payload = real(method, url, headers, body)
        if "/history/candles" in url:
            payload["result"] = payload["result"][4:]   # the newest four missing: 20+ minutes old
        return status, payload

    engine._client = None
    engine._factory = lambda cfg: DeltaClient("key12345", "s3cretkey99", True, transport=old_candles,
                                              clock=lambda: clock.now.timestamp())
    out = engine.evaluate(algo["id"])
    assert out["status"].startswith("Blocked") and "stale" in out["status"]


def test_api_routes(tmp_path, monkeypatch):
    monkeypatch.setenv("BHARAT_DESK_HOME", str(tmp_path))
    from fastapi.testclient import TestClient

    from desk.server import create_app

    app = create_app(settings=Settings(tmp_path / "settings.json"), token="t", fetch=lambda *a, **k: None)
    client = TestClient(app)
    headers = {"X-Desk-Token": "t"}
    got = client.get("/api/delta-algos", headers=headers)
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["algos"] == [] and body["has_keys"] is False and body["inr_rate"] == 85.0
    bad = client.post("/api/delta-algos", json={"name": "x", "symbol": "BTCUSD", "strategy": "nope"}, headers=headers)
    assert bad.status_code == 400 and "strategy" in bad.json()["error"].lower()


def test_gold_tokens_are_listed_first():
    rows = [{"symbol": s, "description": s, "mark_price": "1", "turnover_usd": t}
            for s, t in (("DOGEUSD", 9e9), ("PAXGUSD", 1), ("BTCUSD", 5), ("XAUTUSD", 2))]
    client = DeltaClient(transport=lambda *a: (200, {"success": True, "result": rows}))
    assert [r["symbol"] for r in client.perpetuals()] == ["BTCUSD", "XAUTUSD", "PAXGUSD", "DOGEUSD"]


# -- backtest, charts feed, P&L page --------------------------------------------------------------------------------

def _bars(closes, start="2026-11-01 05:30", minutes=15):
    idx = pd.date_range(start, periods=len(closes), freq=f"{minutes}min")
    c = np.asarray(closes, float)
    return pd.DataFrame({"Open": c, "High": c * 1.001, "Low": c * 0.999, "Close": c, "Volume": 1.0}, index=idx)


PRODUCT = {"contract_value": 0.001, "taker_fee": 0.0005, "max_leverage": 100, "tick_size": 0.5}


def test_backtest_trades_like_the_algo():
    from desk import deltabacktest

    closes = [50_000.0] * 5 + [50_100, 50_000, 50_200, 50_300, 49_000, 49_100]
    bars = _bars(closes)
    held = flip(bars)
    cfg = {"direction": "both", "budget": 2_000, "leverage": 10, "stop_loss_pct": 1, "target_pct": 0, "day_loss_limit": 0}
    out = deltabacktest.run(bars, held, cfg, PRODUCT, 90, bars.index[0])
    sides = [t["side"] for t in out["trades"]]
    # Up at bar 5 (long), down at 6 (short), up at 7 (long), down at 9 (short; the 49,000 drop also hits the long's
    # stoploss inside that candle first), up at 10 (long), closed at the end.
    assert sides[:3] == ["Long", "Short", "Long"]
    assert any(t["reason"] == "stoploss" for t in out["trades"])
    assert out["count"] == len(out["trades"]) and out["equity"]
    # 2,000 ÷ 90 × 10 = $222 → 4 contracts at $50 each.
    assert out["trades"][0]["contracts"] == 4


def test_backtest_long_only_and_daily_limit():
    from desk import deltabacktest

    bars = _bars([100.0, 100, 101, 99, 102, 98, 103, 97])
    cfg = {"direction": "long", "budget": 10_000, "leverage": 1, "stop_loss_pct": 0, "target_pct": 0, "day_loss_limit": 1}
    out = deltabacktest.run(bars, flip(bars), cfg, {**PRODUCT, "contract_value": 1}, 90, bars.index[0])
    assert all(t["side"] == "Long" for t in out["trades"])
    assert out["count"] == 1                      # the first losing trade hits the ₹1 limit: no more that day


def test_chart_feed_and_routes(tmp_path, monkeypatch):
    monkeypatch.setenv("BHARAT_DESK_HOME", str(tmp_path))
    from fastapi.testclient import TestClient

    from desk.server import create_app

    clock = Clock()
    fake = FakeDelta(lambda: clock.now.timestamp())
    fake.closes = list(np.linspace(100, 110, 400))
    app = create_app(settings=Settings(tmp_path / "settings.json"), token="t", fetch=lambda *a, **k: None)
    app.state.delta_public = DeltaClient(transport=fake, clock=lambda: clock.now.timestamp())
    # The fake's options expire on 6 and 13 Dec 2026: read the chain at the test clock, not the real one.
    from types import SimpleNamespace

    from desk import deltaoptions
    monkeypatch.setattr(deltaoptions, "time", SimpleNamespace(time=lambda: clock.now.timestamp()))
    client = TestClient(app)
    headers = {"X-Desk-Token": "t"}
    got = client.get("/api/md/candles?venue=delta&symbol=btcusd&tf=15m", headers=headers)
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["market"] == "delta" and body["live"]["kind"] == "delta" and body["live"]["channel"] == "candlestick_15m"
    assert body["live"]["url"] == "wss://socket.india.delta.exchange" and len(body["candles"]) == 400
    week = client.get("/api/md/candles?venue=delta&symbol=BTCUSD&tf=1w", headers=headers).json()
    assert week["live"]["kind"] == "refetch" and week["candles"]
    csp = client.get("/", headers=headers).headers.get("content-security-policy", "")
    assert "wss://socket.india.delta.exchange" in csp
    bt = client.post("/api/delta/backtest", headers=headers, json={
        "symbol": "BTCUSD", "strategy": "ema_cross", "interval": "15m", "direction": "both", "budget": 5000,
        "leverage": 5, "stop_loss_pct": 1, "target_pct": 2, "from": "2026-12-04", "to": "2026-12-06"})
    assert bt.status_code == 200, bt.text
    assert {"total_inr", "trades", "equity", "win_rate"} <= set(bt.json())
    pnl = client.get("/api/delta/pnl", headers=headers).json()
    assert pnl["account"] is None and [t["mode"] for t in pnl["totals"]] == ["paper", "live"]
    order = client.post("/api/dpaper/order", headers=headers, json={"symbol": "BTCUSD", "side": "BUY", "quantity": 0.002})
    assert order.status_code == 200, order.text
    assert order.json()["book"]["positions"][0]["quantity"] == 0.002
    assert client.get("/api/delta/pnl", headers=headers).json()["chart_paper"]["positions"] == 1
    refused = client.post("/api/delta/order/preview", headers=headers, json={"symbol": "BTCUSD", "side": "buy", "quantity": 0.001})
    assert refused.status_code == 400 and "API key" in refused.json()["error"]
    assert client.get("/api/delta/positions", headers=headers).json() == {"positions": [], "keys": False, "live_enabled": False}
    chain = client.get("/api/delta/options/chain?underlying=BTC", headers=headers)
    assert chain.status_code == 200, chain.text
    assert chain.json()["rows"] and chain.json()["rate"] == 85
    pay = client.post("/api/delta/options/payoff", headers=headers, json={"spot": 50000, "legs": [
        {"kind": "C", "side": "buy", "strike": 50000, "premium": 500, "coins": 0.01}]}).json()
    assert pay["max_loss"] == -5
    paper = client.post("/api/dopaper/order", headers=headers, json={"symbol": "C-BTC-50000-131226", "side": "BUY",
                                                                     "contracts": 2})
    assert paper.status_code == 200, paper.text
    assert client.get("/api/delta/pnl", headers=headers).json()["options_paper"]["positions"] == 1
    assert client.post("/api/delta/options/order/preview", headers=headers,
                       json={"symbol": "C-BTC-50000-131226", "side": "buy", "contracts": 1}).status_code == 400


def test_delta_paper_book_in_rupees(tmp_path):
    from desk.deltapaper import DeltaPaper, PaperError, whole_contracts

    clock = Clock()
    fake = FakeDelta(lambda: clock.now.timestamp())
    client = DeltaClient(transport=fake, clock=lambda: clock.now.timestamp())
    book = DeltaPaper(tmp_path / "dp.json", lambda: client, lambda: 90.0, start_worker=False)
    assert whole_contracts(0.005, 0.001) == 5 and whole_contracts(0.0055, 0.001) is None
    with pytest.raises(PaperError, match="multiple of 0.001"):
        book.place({"symbol": "BTCUSD", "side": "BUY", "quantity": 0.0055})
    book.place({"symbol": "btcusd", "side": "SHORT", "quantity": 0.01, "stop": 51_000, "target": 49_000})
    fake.price = 49_500.0
    view = book.view()
    pos = view["positions"][0]
    assert view["account"] == "INR" and pos["side"] == "short" and pos["quantity"] == 0.01
    assert pos["unrealized"] == pytest.approx(500 * 0.01 * 90)          # $5 at ₹90
    assert pos["margin"] == pytest.approx(0.01 * 49_500 * 90 * 0.10)
    fake.price = 48_900.0
    book.check()                                                        # the target buys it back
    assert book.view()["positions"] == [] and book.view()["realized"] == pytest.approx(0.01 * 1_000 * 90)   # filled at the target


def test_live_chart_order_and_close(rig):
    from desk import deltatrade
    from desk.deltatrade import DeltaTradeError

    engine, fake, _, _ = rig
    client = engine.client()
    fake.price = 50_000.0
    plan = deltatrade.preview(client, [], {"symbol": "BTCUSD", "side": "buy", "quantity": 0.003, "stop": 49_000,
                                           "target": 52_000}, 90.0)
    assert plan["contracts"] == 3 and plan["phrase"] == "BUY 3 BTCUSD" and plan["value_inr"] == 13_500
    with pytest.raises(DeltaTradeError, match="Live trading is off"):
        deltatrade.place(client, [], {"symbol": "BTCUSD", "side": "buy", "quantity": 0.003}, 90.0, False)
    with pytest.raises(DeltaTradeError, match='Type "BUY 3 BTCUSD"'):
        deltatrade.place(client, [], {"symbol": "BTCUSD", "side": "buy", "quantity": 0.003}, 90.0, True)
    assert deltatrade.preview(client, [], {"symbol": "BTCUSD", "side": "buy", "quantity": 0.001,
                                           "stop": 49_000.3}, 90.0)["stop"] == 49_000.5       # tick 0.5
    with pytest.raises(DeltaTradeError, match="stoploss must be below"):
        deltatrade.preview(client, [], {"symbol": "BTCUSD", "side": "buy", "quantity": 0.003, "stop": 50_500}, 90.0)
    owned = [{"mode": "live", "symbol": "BTCUSD", "enabled": True, "name": "BTC trend"}]
    with pytest.raises(DeltaTradeError, match="BTC trend"):
        deltatrade.preview(client, owned, {"symbol": "BTCUSD", "side": "buy", "quantity": 0.003}, 90.0)
    out = deltatrade.place(client, [], {"symbol": "BTCUSD", "side": "buy", "quantity": 0.003, "stop": 49_000,
                                        "target": 52_000, "confirm": "buy 3 btcusd"}, 90.0, True)
    assert fake.position == 3 and out["bracket"] == {"stop": 49_000, "target": 52_000} and out["warning"] is None
    assert fake.brackets[-1]["stop_loss_order"]["stop_price"] == "49000"
    fake.price = 50_100.0
    rows = deltatrade.positions(client, 90.0)
    assert rows[0]["size"] == 3 and rows[0]["open_inr"] == pytest.approx(100 * 3 * 0.001 * 90)
    deltatrade.close(client, [], "BTCUSD", True)
    assert fake.position == 0 and fake.orders[-1]["reduce_only"] and fake.cancels


def test_live_order_bracket_refused_is_reported(rig):
    from desk import deltatrade

    engine, fake, _, _ = rig
    fake.fail_bracket = True
    out = deltatrade.place(engine.client(), [], {"symbol": "BTCUSD", "side": "sell", "quantity": 0.002,
                                                 "stop": 51_000, "confirm": "SELL 2 BTCUSD"}, 90.0, True)
    assert fake.position == -2 and out["bracket"] is None and "without them" in out["warning"]


def test_option_chain_payoff_and_fee():
    from desk import deltaoptions as dop

    clock = Clock()
    fake = FakeDelta(lambda: clock.now.timestamp())
    client = DeltaClient(transport=fake, clock=lambda: clock.now.timestamp())
    assert dop.parse_symbol("P-ETH-3000-131226") == {"kind": "P", "underlying": "ETH", "strike": 3000.0,
                                                    "expiry": "2026-12-13"}
    # 6 Dec 2026 03:00 IST: the 1 Dec expiry is gone, the 6 Dec one (17:30 IST) is the nearest
    out = dop.chain(client, "btc", now=clock.now.timestamp())
    assert out["expiries"] == ["2026-12-06", "2026-12-13"] and out["expiry"] == "2026-12-06"
    assert [r["strike"] for r in out["rows"]] == [49000, 50000, 51000] and out["atm"] == 50000
    call = out["rows"][1]["call"]
    assert call["bid"] == 490 and call["ask"] == 510 and call["iv"] == 55.0 and call["delta"] == 0.5
    assert dop.chain(client, "BTC", "2026-12-13", now=clock.now.timestamp())["expiry"] == "2026-12-13"
    with pytest.raises(dop.OptionError):
        dop.chain(client, "SOL")
    # notional fee 0.01% x 50,000 = $5 per coin; cap 3.5% x $100 premium = $3.5 per coin -> cap, plus GST
    assert dop.fee_usd(50_000, 100, 0.01, 0.0001, 0.035) == pytest.approx(3.5 * 0.01 * 1.18)
    # long straddle at 50,000 for 500 + 500: max loss 1,000 a coin, unlimited profit, breakevens 49,000 / 51,000
    legs = [{"kind": "C", "side": "buy", "strike": 50000, "premium": 500, "coins": 1},
            {"kind": "P", "side": "buy", "strike": 50000, "premium": 500, "coins": 1}]
    pay = dop.payoff(legs, 50_000)
    assert pay["max_loss"] == -1000 and pay["max_profit"] is None and pay["net_premium"] == -1000
    assert pay["breakevens"] == pytest.approx([49_000, 51_000])
    short_call = dop.payoff([{"kind": "C", "side": "sell", "strike": 50000, "premium": 500, "coins": 2}], 50_000)
    assert short_call["max_profit"] == 1000 and short_call["max_loss"] is None


def test_option_paper_book(tmp_path):
    from desk.deltaoptions import DeltaOptionsPaper, PaperError

    clock = Clock()
    fake = FakeDelta(lambda: clock.now.timestamp())
    client = DeltaClient(transport=fake, clock=lambda: clock.now.timestamp())
    book = DeltaOptionsPaper(tmp_path / "o.json", lambda: client, lambda: 90.0, start_worker=False)
    out = book.place({"symbol": "C-BTC-50000-131226", "side": "BUY", "contracts": 10, "target": 700})
    assert out["filled"] and out["trade"]["quantity"] == 0.01 and out["trade"]["price"] == 500
    fee = out["trade"]["fee"]
    assert fee == pytest.approx(min(0.0001 * 50_000, 0.035 * 500) * 0.01 * 1.18 * 90)
    view = book.view()
    assert view["positions"][0]["margin"] == pytest.approx(500 * 0.01 * 90)          # the premium
    fake.option_mark = 720.0
    book.check()                                                                     # the target sells
    assert book.view()["positions"] == [] and book.view()["realized"] == pytest.approx(200 * 0.01 * 90)
    # writing a put holds its premium plus 10% of spot as margin
    fake.option_mark = 500.0
    book.place({"symbol": "P-BTC-50000-131226", "side": "SHORT", "contracts": 10})
    pos = book.view()["positions"][0]
    assert pos["side"] == "short" and pos["margin"] == pytest.approx((500 + 5_000) * 0.01 * 90)
    with pytest.raises(PaperError):
        book.place({"symbol": "BTCUSD", "side": "BUY", "contracts": 1})


def test_live_option_order_and_close(rig):
    from desk import deltaoptions as dop

    engine, fake, _, _ = rig
    client = engine.client()
    plan = dop.preview(client, {"symbol": "C-BTC-50000-131226", "side": "buy", "contracts": 4, "stop": 300}, 90.0)
    assert plan["price"] == 510 and plan["phrase"] == "BUY 4 C-BTC-50000-131226" and plan["stop"] == 300
    assert plan["premium_inr"] == pytest.approx(510 * 0.004 * 90)
    with pytest.raises(dop.OptionError, match="stoploss must be below"):
        dop.preview(client, {"symbol": "C-BTC-50000-131226", "side": "buy", "contracts": 1, "stop": 600}, 90.0)
    with pytest.raises(dop.OptionError, match="Live trading is off"):
        dop.place(client, {"symbol": "C-BTC-50000-131226", "side": "buy", "contracts": 1}, 90.0, False)
    with pytest.raises(dop.OptionError, match="Type"):
        dop.place(client, {"symbol": "C-BTC-50000-131226", "side": "buy", "contracts": 1}, 90.0, True)
    out = dop.place(client, {"symbol": "C-BTC-50000-131226", "side": "buy", "contracts": 4, "stop": 300,
                             "confirm": "buy 4 c-btc-50000-131226"}, 90.0, True)
    sent = fake.orders[-1]
    assert sent["order_type"] == "limit_order" and sent["time_in_force"] == "ioc" and sent["limit_price"] == "510"
    assert out["filled"] == 4 and out["bracket"] == {"stop": 300, "target": None} and out["warning"] is None
    fake.option_quotes = {"best_bid": None, "best_ask": "520"}
    with pytest.raises(dop.OptionError, match="Nobody is buying"):
        dop.preview(client, {"symbol": "C-BTC-50000-131226", "side": "sell", "contracts": 1}, 90.0)
    fake.option_quotes = {"best_bid": "480", "best_ask": "520"}
    done = dop.close(client, "C-BTC-50000-131226", True)
    assert done["closed"] == 4 and fake.position == 0 and fake.orders[-1]["reduce_only"]
    assert fake.orders[-1]["limit_price"] == "480"


def test_option_algo_paper_buys_put_then_call_and_exits_on_premium(rig):
    engine, fake, clock, _ = rig
    algo = make(engine, instrument="option", direction="both", stop_loss_pct=30, target_pct=60)
    assert "buys ATM calls and puts" in algo["log"][-1]["message"]
    engine.set_enabled(algo["id"], True)
    engine.evaluate(algo["id"])
    next_candle(clock, fake, 99.0)                                    # sell signal: buy the ATM put
    out = engine.evaluate(algo["id"])["algo"]
    # ₹2,000 ÷ 90 = $22.2; one contract at the $510 ask is 0.001 × 510 = $0.51 → 43 contracts
    assert out["held"] == "P-BTC-50000-061226" and out["position"] == -43 and out["entry_price"] == 510
    assert out["stop"] == pytest.approx(357) and out["target"] == pytest.approx(816)
    next_candle(clock, fake, 100.0)                                   # buy signal: sell the put at the bid, buy a call
    out = engine.evaluate(algo["id"])["algo"]
    assert out["held"] == "C-BTC-50000-061226" and out["position"] == 43
    put = out["trades"][-1]
    assert put["side"].startswith("Put") and put["exit"] == 490 and put["pnl_usd"] < 0
    fake.option_quotes = {"best_bid": "350", "best_ask": "360"}       # premium falls through the stoploss
    out = engine.evaluate(algo["id"])["algo"]
    assert out["position"] == 0 and out["held"] is None and "stoploss" in out["trades"][-1]["reason"]


def test_option_algo_settings(rig):
    engine, fake, clock, _ = rig
    with pytest.raises(DeltaAlgoError, match="BTCUSD or ETHUSD"):
        make(engine, instrument="option", symbol="XAUTUSD")
    algo = make(engine, instrument="option", option_min_hours=24, option_offset=1, direction="long")
    engine.set_enabled(algo["id"], True)
    engine.evaluate(algo["id"])
    next_candle(clock, fake, 99.0)
    next_candle(clock, fake, 100.0)                                   # buy signal
    out = engine.evaluate(algo["id"])["algo"]
    assert out["held"] == "C-BTC-51000-131226"                        # next week, one strike out of the money


def test_option_algo_live_ioc_order_bracket_and_close(rig):
    engine, fake, clock, settings = rig
    settings.update({"live_enabled": True})
    algo = make(engine, instrument="option", direction="long", mode="live", budget=900)
    engine.set_enabled(algo["id"], True, arm_phrase(algo["name"]))
    engine.evaluate(algo["id"])
    next_candle(clock, fake, 99.0)
    engine.evaluate(algo["id"])
    next_candle(clock, fake, 100.0)
    out = engine.evaluate(algo["id"])["algo"]
    order = fake.orders[-1]
    # ₹900 ÷ 90 = $10 ÷ $0.51 → 19 contracts, at the ask, fill-or-cancel
    assert order["order_type"] == "limit_order" and order["time_in_force"] == "ioc" and order["size"] == 19
    assert order["limit_price"] == "510" and out["position"] == 19 and fake.position == 19
    assert out["entry_price"] == 510 and fake.brackets[-1]["stop_loss_order"]["stop_price"] == "504.9"
    engine.request_exit(algo["id"])
    out = engine.evaluate(algo["id"])["algo"]
    sell = fake.orders[-1]
    assert sell["side"] == "sell" and sell["reduce_only"] and sell["limit_price"] == "490"
    assert fake.position == 0 and out["position"] == 0 and not out["enabled"]
