"""The P&L screens stay quick: open positions priced in one batch, no Yahoo wait for F&O, the ledger read once."""

import json

from desk.broker import Desk, PaperBook
from desk.pnl import Ledger
from desk.settings import Settings


class Kite:
    connected, tools = True, ("get_ltp",)

    def __init__(self, answer):
        self.answer, self.calls = answer, []

    def ltp(self, instruments):
        self.calls.append(list(instruments))
        return {k: v for k, v in self.answer.items() if k in instruments}


def _desk(tmp_path, kite, yahoo):
    return Desk(Settings(tmp_path / "settings.json"), kite, PaperBook(1_000_000, tmp_path / "paper.json"),
                tmp_path / "orders.jsonl", price_lookup=yahoo, ledger=Ledger(tmp_path / "fills.jsonl"))


def test_screen_prices_ask_kite_once_and_yahoo_only_for_shares(tmp_path):
    asked = []

    def yahoo(symbol):
        asked.append(symbol)
        raise ValueError("no data")

    kite = Kite({"NSE:TCS": 3000.0})
    desk = _desk(tmp_path, kite, yahoo)
    out = desk.screen_prices(["NSE:TCS", "NFO:NIFTY26DEC24000CE", "NSE:INFY", "NSE:TCS"])
    assert out == {"NSE:TCS": 3000.0, "NFO:NIFTY26DEC24000CE": None, "NSE:INFY": None}
    assert kite.calls == [["NSE:TCS", "NFO:NIFTY26DEC24000CE", "NSE:INFY"]]      # one call for all of them
    assert asked == ["INFY.NS"]                                                    # never Yahoo for an option
    desk.screen_prices(["NFO:NIFTY26DEC24000CE", "NSE:INFY", "NSE:TCS"])
    assert kite.calls[-1] == ["NSE:TCS"] and asked == ["INFY.NS"]                 # a miss is not asked again soon
    desk.live_price = lambda instrument: 99.0 if instrument == "NSE:TCS" else None
    assert desk.screen_prices(["NSE:TCS"]) == {"NSE:TCS": 99.0} and len(kite.calls) == 2   # the stream needs no call


def test_pnl_prices_open_positions_in_one_batch(tmp_path):
    kite = Kite({"NSE:TCS": 110.0, "NSE:INFY": 90.0})
    desk = _desk(tmp_path, kite, None)
    desk.ledger.add("paper", "manual", "NSE", "TCS", "BUY", 10, 100.0, charges=0)
    desk.ledger.add("paper", "manual", "NSE", "INFY", "BUY", 10, 100.0, charges=0)
    report = desk.pnl("paper")
    assert report["unrealized"] == 0.0 and len(kite.calls) == 1


def test_ledger_reads_and_walks_once_until_a_fill_is_added(tmp_path, monkeypatch):
    ledger = Ledger(tmp_path / "fills.jsonl")
    ledger.add("paper", "manual", "NSE", "TCS", "BUY", 10, 100.0, charges=0)
    ledger.add("paper", "manual", "NSE", "TCS", "SELL", 10, 110.0, charges=0)
    walks = []
    real = ledger._walk_fills
    monkeypatch.setattr(ledger, "_walk_fills", lambda mode, fills: walks.append(mode) or real(mode, fills))
    assert ledger.report("paper")["realized"] == 100.0
    ledger.report("paper")
    rows = ledger.closed_trades("paper")
    assert walks == ["paper"]
    rows[0]["pnl"] = -1                                         # a caller's change does not reach the kept walk
    assert ledger.closed_trades("paper")[0]["pnl"] == 100.0
    fills = ledger.fills()
    fills[0]["price"] = 1
    assert ledger.fills()[0]["price"] == 100.0
    ledger.add("paper", "manual", "NSE", "TCS", "BUY", 5, 100.0, charges=0)
    assert ledger.report("paper")["open"][0]["quantity"] == 5 and walks == ["paper", "paper"]
    with open(ledger.path, "a", encoding="utf-8") as handle:       # written by something else: seen too
        handle.write(json.dumps({"time_ist": "2999-01-01 10:00:00", "mode": "paper", "source": "manual", "exchange": "NSE",
                                 "tradingsymbol": "TCS", "side": "SELL", "quantity": 5, "price": 120.0,
                                 "product": "CNC", "charges": 0}) + "\n")
    assert ledger.report("paper")["open"] == []


def test_journal_can_send_results_without_its_trades(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from desk.server import create_app
    monkeypatch.setenv("BHARAT_DESK_HOME", str(tmp_path))
    settings = Settings(tmp_path / "settings.json")
    app = create_app(settings=settings, token="t", fetch=lambda s, interval="1d": None)
    app.state.desk.ledger.add("paper", "manual", "NSE", "TCS", "BUY", 10, 100.0, charges=0)
    app.state.desk.ledger.add("paper", "manual", "NSE", "TCS", "SELL", 10, 110.0, charges=0)
    with TestClient(app, headers={"X-Desk-Token": "t"}) as client:
        full = client.get("/api/journal?mode=paper").json()
        short = client.get("/api/journal?mode=paper&rows=0").json()
    assert len(full["trades"]) == 1 and short["trades"] == []
    assert short["results"]["overall"]["trades"] == full["results"]["overall"]["trades"] == 1
