"""Trades placed outside the desk, tradebook files, habits that cost money, the P&L calendar data and the weekly
review."""

import copy
import sys
from datetime import date, datetime

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("mcp")

import tradingagents.dataflows.config as config_module
from desk import behaviour, market, results, tradebook, weekly
from desk.broker import Desk, PaperBook
from desk.kite import KiteMCP
from desk.notify import Notifier
from desk.pnl import Ledger
from desk.settings import Settings

pytestmark = pytest.mark.unit
FAKE = {"command": sys.executable, "args": ["-m", "desk.dev.fake_kite_mcp"]}


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADESETU_HOME", str(tmp_path / "desk"))
    saved = copy.deepcopy(config_module._config)
    config_module.set_config({"default_exchange": "NSE"})
    yield
    config_module._config = saved


class Clock:
    def __init__(self, text):
        self.now = datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=market.IST)

    def __call__(self):
        return self.now


def make_desk(tmp_path, clock, kite=None, **settings):
    cfg = Settings(tmp_path / "settings.json")
    if settings:
        cfg.update(settings)
    notifier = Notifier(cfg, tmp_path / "alerts.jsonl", send=lambda *a: None, now=clock)
    return Desk(cfg, kite or KiteMCP(), PaperBook(1_000_000, tmp_path / "paper.json"), tmp_path / "orders.jsonl",
                price_lookup=lambda s: 1400.0, now=clock, notifier=notifier)


def live_order(desk, **changes):
    raw = {"exchange": "NSE", "tradingsymbol": "RELIANCE", "side": "BUY", "quantity": 3, "product": "CNC",
           "order_type": "LIMIT", "price": 1400.0, "variety": "regular", **changes}
    review = desk.preview(raw, "live")
    assert review["ok"], review["errors"]
    return desk.place(review["token"], review["phrase"])


def outside(kite, side, quantity, symbol="RELIANCE", price=1500.0, product="CNC"):
    kite.call("place_order", {"variety": "regular", "exchange": "NSE", "tradingsymbol": symbol, "transaction_type": side,
                              "quantity": quantity, "product": product, "order_type": "LIMIT", "price": price})


@pytest.fixture
def kite():
    k = KiteMCP()
    k.connect(FAKE)
    k.login()
    yield k
    k.disconnect()


# -- the day's trade book -------------------------------------------------------------------------------------------

def test_a_close_in_the_brokers_app_closes_the_desks_position(tmp_path, kite):
    desk = make_desk(tmp_path, Clock("2026-11-16 10:00"), kite=kite, live_enabled=True)
    live_order(desk)
    assert desk.sync_live_fills() == 1
    outside(kite, "SELL", 3, price=1450.0)
    assert desk.sync_live_fills() == 1
    report = desk.pnl("live")
    assert report["open"] == []                        # not a long under manual and a short under outside
    assert [(c["source"], c["symbol"], c["quantity"]) for c in report["closed"]] == [("manual", "RELIANCE", 3)]
    origins = [f.get("origin") for f in desk.ledger.fills()]
    assert origins == [None, "broker"]


def test_outside_trades_can_be_switched_off(tmp_path, kite):
    desk = make_desk(tmp_path, Clock("2026-11-16 10:00"), kite=kite, live_enabled=True, journal_outside_trades=False)
    outside(kite, "BUY", 9, symbol="INFY")
    assert desk.sync_live_fills() == 0 and desk.ledger.fills() == []


def test_an_outside_position_never_lets_an_owner_sell_more(tmp_path, kite):
    desk = make_desk(tmp_path, Clock("2026-11-16 10:00"), kite=kite, live_enabled=True)
    outside(kite, "BUY", 9, symbol="INFY")
    desk.sync_live_fills()
    assert desk.ledger.open_by_source("live", "NSE", "INFY") == {"outside": 9}
    assert desk.held_by_others("NSE:INFY", "algo:x", "live") == 0


def test_the_loss_limit_leaves_outside_trades_out(tmp_path):
    desk = make_desk(tmp_path, Clock("2026-11-16 14:00"), daily_loss_limit=1000.0)
    desk.ledger.add("live", "outside", "NSE", "TCS", "BUY", 100, 3000.0, "MIS", charges=0, trade_id="a")
    desk.ledger.add("live", "outside", "NSE", "TCS", "SELL", 100, 2950.0, "MIS", charges=0, trade_id="b")   # −5,000
    assert desk.check_loss_limit() == []
    assert not desk.settings.get("kill_switch")
    desk.ledger.add("live", "manual", "NSE", "INFY", "BUY", 10, 1500.0, "MIS", charges=0, trade_id="c")
    desk.ledger.add("live", "manual", "NSE", "INFY", "SELL", 10, 1390.0, "MIS", charges=0, trade_id="d")     # −1,100
    assert desk.check_loss_limit() == ["live"]


def test_owners_of_a_trade_the_desk_did_not_place():
    assert tradebook.owners({}, "BUY", 5) == [("outside", 5)]
    assert tradebook.owners({"algo:a": 5}, "SELL", 5) == [("algo:a", 5)]
    assert tradebook.owners({"algo:a": 5}, "SELL", 8) == [("algo:a", 5), ("outside", 3)]
    assert tradebook.owners({"algo:a": 5, "manual": 2}, "SELL", 5) == [("outside", 5)]       # which one is unknowable
    assert tradebook.owners({"outside": 3, "algo:a": 5}, "SELL", 4) == [("outside", 3), ("algo:a", 1)]
    assert tradebook.owners({"algo:a": 5}, "BUY", 2) == [("outside", 2)]                       # adds, does not close


def test_a_triggered_gtt_order_belongs_to_the_gtt_owner():
    journal = [{"gtt": True, "mode": "live", "ok": True, "order_id": "77", "source": "chart:abc", "product": "CNC"},
               {"gtt": True, "mode": "paper", "ok": True, "order_id": "78", "source": "x"}]
    gtts = [{"id": 77, "status": "triggered", "orders": [{"result": {"order_result": {"order_id": "9001"}}}]},
            {"id": 78, "orders": [{"result": {"order_result": {"order_id": "9002"}}}]},
            {"id": 79, "orders": [{"result": None}]}]
    assert {k: v["source"] for k, v in tradebook.gtt_sources(gtts, journal).items()} == {"9001": "chart:abc"}


@pytest.mark.parametrize("text,expected", [
    ("2026-12-12 10:15:30", "2026-12-12 10:15:30"), ("12-Dec-2026 10:15:30", "2026-12-12 10:15:30"),
    ("2026-12-12T04:45:30Z", "2026-12-12 10:15:30"), ("2026-12-12T10:15:30+05:30", "2026-12-12 10:15:30"),
    ("12-12-2026 10:15:30", "2026-12-12 10:15:30"), ("nonsense", None)])
def test_broker_times_are_read_in_ist(text, expected):
    stamp = tradebook.parse_stamp(text)
    assert (stamp.strftime("%Y-%m-%d %H:%M:%S") if stamp else None) == expected


# -- tradebook files ------------------------------------------------------------------------------------------------

CONSOLE = """﻿symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,trade_id,order_id,order_execution_time
TCS,INE467B01029,2026-11-02,NSE,EQ,EQ,buy,false,10.000000,3000.000000,111,1,2026-11-02T09:20:00
TCS,INE467B01029,2026-11-02,NSE,EQ,EQ,sell,false,10.000000,3050.000000,112,2,2026-11-02T11:00:00
INFY,INE009A01021,2026-11-03,NSE,EQ,EQ,sell,false,5.000000,1500.000000,113,3,2026-11-03T09:30:00
INFY,INE009A01021,2026-11-03,NSE,EQ,EQ,buy,false,5.000000,1480.000000,114,4,2026-11-03T10:30:00
WIPRO,INE075A01022,2026-11-04,NSE,EQ,EQ,sell,false,7.000000,250.000000,115,5,2026-11-04T10:00:00
"NIFTY26NOV24500CE",,04-11-2026,NFO,FO,,sell,false,75,120.5,"5001",6,04-11-2026 14:10:00
"NIFTY26NOV24500CE",,05-11-2026,NFO,FO,,buy,false,75,100.5,"5002",7,05-11-2026 10:10:00
USDINR26NOVFUT,,2026-11-04,NSE,CDS,,buy,false,1,84.1,116,8,2026-11-04T10:00:00
GOLDM26DECFUT,,2026-11-04,MCX,COM,,buy,false,1,77000,117,9,2026-11-04T10:00:00
"""


def test_a_console_tradebook_is_read_and_paired(tmp_path):
    fills, skipped = tradebook.read_file(CONSOLE.encode())
    assert len(fills) == 7 and len(skipped) == 2                 # currency and MCX rows are not read
    ledger = Ledger(tmp_path / "fills.jsonl")
    out = tradebook.import_fills(ledger, fills)
    assert out["added"] == 7 and out["duplicates"] == 0 and (out["from"], out["to"]) == ("2026-11-02", "2026-11-05")
    closed = {(c["symbol"], c["side"]): c for c in ledger.closed_trades("live")}
    assert set(closed) == {("TCS", "LONG"), ("INFY", "SHORT"), ("NIFTY26NOV24500CE", "SHORT")}
    assert closed[("INFY", "SHORT")]["pnl"] > 0                   # an intraday short, sold 1,500, bought back 1,480
    assert all(c["source"] == "outside" for c in closed.values())
    # WIPRO: a sale of shares bought before the file starts. No buy to pair it with, so no trade.
    assert ledger.report("live")["open"] == []
    again = tradebook.import_fills(ledger, tradebook.read_file(CONSOLE.encode())[0])
    assert again["added"] == 0 and again["duplicates"] == 7


def test_a_file_trade_already_synced_from_the_broker_is_skipped(tmp_path):
    ledger = Ledger(tmp_path / "fills.jsonl")
    ledger.add("live", "algo:a", "NSE", "TCS", "BUY", 10, 3000.0, "CNC", trade_id="111", time_ist="2026-11-02 09:20:00")
    out = tradebook.import_fills(ledger, tradebook.read_file(CONSOLE.encode())[0])
    assert out["duplicates"] == 1
    # The TCS sale in the file closes the algo's position, so it is the algo's trade, not an outside short.
    tcs = [c for c in ledger.closed_trades("live") if c["symbol"] == "TCS"]
    assert [(c["source"], c["quantity"]) for c in tcs] == [("algo:a", 10)]


def test_a_plain_csv_is_read():
    text = ("Time,Exchange,Symbol,Side,Quantity,Price,Product\n"
            "2026-11-02 09:20:00,NSE,SBIN,B,10,800,MIS\n2026-11-02 10:20:00,NSE,SBIN,SELL,10,810,MIS\n")
    fills, skipped = tradebook.read_file(text.encode())
    assert [(f["side"], f["product"], f["trade_id"]) for f in fills] == [("BUY", "MIS", ""), ("SELL", "MIS", "")]
    assert skipped == []


def test_a_file_that_is_not_a_tradebook_is_refused():
    with pytest.raises(tradebook.FileError):
        tradebook.read_file(b"date,open,high,low,close\n2026-11-02,1,2,0.5,1.5\n")


# -- habits that cost money -----------------------------------------------------------------------------------------

def t(key, opened, closed, pnl, value=10_000.0, symbol="TCS", exchange="NSE", side="LONG", best=None, note=None):
    return {"key": key, "status": "Closed", "opened_at": opened, "closed_at": closed, "pnl": pnl, "value": value,
            "symbol": symbol, "exchange": exchange, "side": side, "best_open": best, "note": note, "source": "manual"}


def by_key(out):
    return {c["key"]: c for c in out["checks"]}


def test_bigger_size_after_losses_in_a_row():
    trades = [t("a", "2026-11-02 09:20:00", "2026-11-02 09:40:00", -500),
              t("b", "2026-11-02 10:00:00", "2026-11-02 10:30:00", -400),
              t("c", "2026-11-02 11:00:00", "2026-11-02 11:30:00", -2000, value=30_000.0),
              t("d", "2026-11-03 10:00:00", "2026-11-03 10:30:00", 300)]
    found = by_key(behaviour.checks(trades))["bigger_after_losses"]
    assert found["found"] and found["keys"] == ["c"] and found["pnl"] == -2000 and found["cost"] == 2000


def test_quick_trade_after_a_loss_and_too_many_trades():
    day = [t(str(i), f"2026-11-02 1{i}:00:00", f"2026-11-02 1{i}:10:00", -100 if i % 2 else 50) for i in range(7)]
    day.append(t("q", "2026-11-02 11:15:00", "2026-11-02 11:20:00", -300))     # 5 minutes after "1" closed at a loss
    out = by_key(behaviour.checks(day))
    assert "q" in out["quick_after_loss"]["keys"]
    assert out["too_many"]["trades"] == 3 and {b["name"] for b in out["too_many"]["days"]} == {"6 to 10 trades"}


def test_trading_after_the_loss_limit():
    trades = [t("a", "2026-11-02 09:20:00", "2026-11-02 09:40:00", -1200),
              t("b", "2026-11-02 10:00:00", "2026-11-02 10:30:00", -300),
              t("c", "2026-11-03 10:00:00", "2026-11-03 10:30:00", -300)]
    assert by_key(behaviour.checks(trades))["after_loss_limit"].get("off")
    found = by_key(behaviour.checks(trades, loss_limit=1000))["after_loss_limit"]
    assert found["keys"] == ["b"] and found["limit_days"] == 1


def test_losers_held_longer_and_profit_given_back():
    trades = [t("w1", "2026-11-02 09:20:00", "2026-11-02 09:30:00", 400),
              t("w2", "2026-11-02 10:00:00", "2026-11-02 10:10:00", 300),
              t("l1", "2026-11-02 11:00:00", "2026-11-02 12:30:00", -500, best=900.0),
              t("l2", "2026-11-03 11:00:00", "2026-11-03 13:00:00", -200, best=100.0)]
    out = by_key(behaviour.checks(trades))
    assert out["held_losers"]["found"] and out["held_losers"]["loss_minutes"] > out["held_losers"]["win_minutes"]
    assert out["gave_back"]["keys"] == ["l1"] and out["gave_back"]["given_back"] == 1400 + 300


def test_results_report_carries_the_habits():
    trades = [t("a", "2026-11-02 09:20:00", "2026-11-02 09:40:00", -500)]
    report = results.report(trades, loss_limit=100)
    assert report["habits"]["trades"] == 1 and not report["habits"]["enough"]


# -- the weekly review ----------------------------------------------------------------------------------------------

def test_the_week_reviewed():
    assert weekly.week_of(date(2026, 12, 12)) == (date(2026, 12, 7), date(2026, 12, 13))     # Saturday: this week
    assert weekly.week_of(date(2026, 12, 14)) == (date(2026, 12, 7), date(2026, 12, 13))     # Monday: last week
    trades = [t("a", "2026-12-07 09:20:00", "2026-12-07 09:40:00", 1500, note={"setup": "Breakout", "followed_plan": "yes"}),
              t("b", "2026-12-08 09:20:00", "2026-12-08 09:40:00", -400, note={"setup": "Gap and go", "mistakes": ["Revenge trade"]}),
              t("c", "2026-12-01 09:20:00", "2026-12-01 09:40:00", 200)]
    text = weekly.review_text({"live": trades}, date(2026, 12, 7), date(2026, 12, 13))
    assert "Booked: +₹1,100 from 2 trades (1 won, 1 lost)" in text
    assert "Week before: +₹200" in text and "Best setup: Breakout +₹1,500" in text
    assert "Revenge trade ×1" in text and "Not reviewed yet: 1 of 2" in text and "PAPER" not in text
    assert weekly.review_text({"live": trades}, date(2026, 11, 2), date(2026, 11, 8)) == ""


def test_the_weekly_review_is_sent_once_on_saturday(tmp_path):
    from desk.telegramcontrol import TelegramControl

    clock = Clock("2026-12-11 18:00")
    settings = Settings(tmp_path / "settings.json")
    settings.update({"telegram_chat_id": "123", "api_keys": {**settings.all()["api_keys"], "TELEGRAM_BOT_TOKEN": "1:a"}})
    sent = []
    control = TelegramControl(settings, None, path=tmp_path / "tg.json", now=clock, background=False,
                              is_trading_day=lambda moment: False)
    control.update({"enabled": True, "summary": False})
    control.send = lambda text, *a, **k: sent.append(text)
    control.journal_trades = lambda mode: [t("a", "2026-12-08 09:20:00", "2026-12-08 09:40:00", 700)] if mode == "live" else []
    control.tick()
    assert sent == []                                                 # Friday evening: not yet
    clock.now = clock.now.replace(day=12, hour=10, minute=5)
    control.tick()
    control.tick()
    assert len(sent) == 1 and "Week review 07 Dec to 13 Dec 2026" in sent[0]


def test_api_loads_a_tradebook_file(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from desk.server import create_app
    monkeypatch.setenv("BHARAT_DESK_HOME", str(tmp_path))
    app = create_app(settings=Settings(tmp_path / "settings.json"), token="t", fetch=lambda s, interval="1d": None)
    with TestClient(app, headers={"X-Desk-Token": "t"}) as client:
        out = client.post("/api/journal/tradebook", json={"text": CONSOLE}).json()
        assert (out["read"], out["added"], out["skipped"]) == (7, 7, 2)
        bad = client.post("/api/journal/tradebook", json={"text": "a,b\n1,2\n"})
        assert bad.status_code == 400 and "symbol" in bad.text
        journal = client.get("/api/journal?mode=live").json()
    assert {t["source"] for t in journal["trades"]} == {"outside"}
    assert [c["key"] for c in journal["results"]["habits"]["checks"]][:2] == ["bigger_after_losses", "quick_after_loss"]
