"""Overnight Option Buying (desk/overnightbuy.py): marks, buys on the jump, stoplosses, next-day exit. Paper only."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from desk import market
from desk.broker import OrderRejected
from desk.overnightbuy import OvernightBuy, check_rules, trading_days_between


class FakeDesk:
    def __init__(self):
        self.orders, self.refuse, self.notes = [], False, []
        self.notifier = type("N", (), {"notify": lambda _s, title, body="", level="info", key=None: self.notes.append(title)})()

    def auto_place(self, raw, mode, source, fill_price=None, **_):
        if self.refuse:
            raise OrderRejected(["The kill switch is on."])
        self.orders.append({**raw, "mode": mode, "source": source, "fill": fill_price})
        return {"ok": True, "fill_price": fill_price}


class FakeScalper:
    """A NIFTY chain: CE strikes above 26,000 and PE strikes below, priced by distance."""

    def __init__(self, expiries=("2026-12-08", "2026-12-15")):
        self.desk, self.expiries, self.quotes = FakeDesk(), list(expiries), {}
        self.prices = {"CE": {26100: 120.0, 26200: 80.0, 26250: 63.0, 26300: 48.0},
                       "PE": {25900: 110.0, 25800: 70.0, 25750: 58.0, 25700: 40.0}}

    def chain(self, name, expiry="", around=10):
        expiry = expiry or self.expiries[0]
        rows = []
        for strike in sorted({*self.prices["CE"], *self.prices["PE"]}):
            row = {"strike": strike}
            for kind in ("CE", "PE"):
                if strike in self.prices[kind]:
                    sym = f"NIFTY{expiry.replace('-', '')}{strike}{kind}"
                    row[kind.lower()] = {"key": f"NFO:{sym}", "exchange": "NFO", "tradingsymbol": sym, "strike": strike,
                                         "type": kind, "expiry": expiry, "lot_size": 65, "ltp": self.prices[kind][strike]}
            rows.append(row)
        return {"expiry": expiry, "expiries": self.expiries, "spot": 26000.0, "spot_key": "NSE:NIFTY 50", "rows": rows}

    def quote(self, key):
        return self.quotes.get(key)

    def set(self, key, ltp, spread=0.5):
        self.quotes[key] = {"ltp": ltp, "bid": ltp - spread / 2, "ask": ltp + spread / 2, "source": "stream"}


def make(tmp_path, when="2026-12-03 09:20", vix=((date(2026, 12, 1), 12.0), (date(2026, 12, 2), 12.2)), **kw):
    clock = {"now": datetime.strptime(when, "%Y-%m-%d %H:%M").replace(tzinfo=market.IST)}
    scalper = FakeScalper(**kw)
    bot = OvernightBuy(scalper, (lambda: list(vix)) if vix is not None else None, path=tmp_path / "overnightbuy.json",
                       now=lambda: clock["now"])
    bot.set_settings({"enabled": True})
    return bot, scalper, clock


def at(clock, when):
    clock["now"] = datetime.strptime(when, "%Y-%m-%d %H:%M").replace(tzinfo=market.IST)
    return clock["now"]


CE = "NFO:NIFTY2026120826250CE"
PE = "NFO:NIFTY2026120825750PE"


def test_marks_the_options_closest_to_62_5_inside_the_range(tmp_path):
    bot, _, clock = make(tmp_path)
    bot.step(clock["now"])
    day = bot.state["day"]
    assert day["expiry"] == "2026-12-08" and day["days_to_expiry"] == 3 and "rose 1.7%" in day["vix"]
    ce, pe = day["sides"]["CE"], day["sides"]["PE"]
    assert ce["key"] == CE and ce["price_at_mark"] == 63.0 and ce["trigger"] == 94.5 and ce["state"] == "waiting"
    assert pe["key"] == PE and pe["trigger"] == 87.0 and pe["state"] == "waiting"


def test_out_of_range_side_is_not_traded(tmp_path):
    bot, scalper, clock = make(tmp_path)
    scalper.prices["PE"] = {25900: 110.0, 25800: 80.0, 25700: 45.0}
    bot.step(clock["now"])
    assert bot.state["day"]["sides"]["PE"]["state"] == "out_of_range"


def test_buys_at_the_ask_on_the_jump_and_sells_at_9_25_next_day(tmp_path):
    bot, scalper, clock = make(tmp_path)
    bot.step(clock["now"])
    scalper.set(CE, 94.0)
    bot.step(at(clock, "2026-12-03 10:40"))
    assert not bot.state["positions"]
    scalper.set(CE, 95.0)
    bot.step(at(clock, "2026-12-03 10:41"))
    (p,) = bot.state["positions"]
    buy = scalper.desk.orders[0]
    assert buy["side"] == "BUY" and buy["product"] == "NRML" and buy["mode"] == "paper" and buy["quantity"] == 65
    assert p["fill"] == 95.25 and p["stop"] == 47.62 and p["slippage"] == 0.75 and p["ltp_at_trigger"] == 95.0
    assert bot.claimed(CE, "", "paper") == 65 and bot.claimed(CE, f"overnight:{p['id']}", "paper") == 0
    assert bot.claimed(CE, "", "live") == 0
    # The same day after 15:29: held. Next morning before 9:25: held. At 9:25: sold at the bid.
    bot.step(at(clock, "2026-12-03 15:29"))
    scalper.set(CE, 120.0)
    bot.step(at(clock, "2026-12-04 09:19"))
    assert bot.state["positions"]
    bot.set_settings({"enabled": False})                  # switched off: a carried trade is still sold
    bot.step(at(clock, "2026-12-04 09:25"))
    assert not bot.state["positions"]
    (c,) = bot.state["closed"]
    assert c["reason"] == "09:25 next-day exit" and c["exit_price"] == 119.75 and c["net"] < c["gross"] == pytest.approx(24.5 * 65)
    assert scalper.desk.orders[-1]["side"] == "SELL" and scalper.desk.orders[-1]["intent"] == "close"


def test_a_side_is_bought_once_and_after_a_stoploss_the_other_side_may_buy(tmp_path):
    bot, scalper, clock = make(tmp_path)
    bot.step(clock["now"])
    scalper.set(CE, 95.0)
    bot.step(at(clock, "2026-12-03 10:00"))
    scalper.set(CE, 47.0)
    bot.step(at(clock, "2026-12-03 11:00"))
    assert bot.state["closed"][0]["reason"] == "Stoploss same day" and bot.state["day"]["stops"] == 1
    scalper.set(CE, 96.0)
    bot.step(at(clock, "2026-12-03 12:00"))
    assert not bot.state["positions"]                     # the call is not bought again
    scalper.set(PE, 88.0)
    bot.step(at(clock, "2026-12-03 13:00"))
    assert [p["side"] for p in bot.state["positions"]] == ["PE"]


def test_one_stoploss_a_day_stops_new_buys(tmp_path):
    bot, scalper, clock = make(tmp_path)
    bot.set_settings({"one_stop_a_day": True})
    bot.step(clock["now"])
    scalper.set(CE, 95.0)
    bot.step(at(clock, "2026-12-03 10:00"))
    scalper.set(CE, 40.0)
    bot.step(at(clock, "2026-12-03 11:00"))
    scalper.set(PE, 90.0)
    bot.step(at(clock, "2026-12-03 12:00"))
    assert not bot.state["positions"] and bot.state["day"]["sides"]["PE"]["state"] == "skipped"


def test_gap_open_below_the_stoploss_sells_at_the_open(tmp_path):
    bot, scalper, clock = make(tmp_path)
    bot.step(clock["now"])
    scalper.set(PE, 88.0)
    bot.step(at(clock, "2026-12-03 14:00"))
    scalper.set(PE, 30.0)
    bot.step(at(clock, "2026-12-04 09:15"))
    (c,) = bot.state["closed"]
    assert c["reason"].startswith("Stoploss next morning (opened below it)") and c["exit_price"] == 29.75


def test_expiry_day_uses_next_week_and_day_before_expiry_is_skipped(tmp_path):
    bot, _, clock = make(tmp_path, when="2026-12-08 09:20")
    bot.step(clock["now"])
    assert bot.state["day"]["expiry"] == "2026-12-15" and bot.state["day"]["sides"]["CE"]["state"] == "waiting"
    bot2, _, clock2 = make(tmp_path / "b", when="2026-12-07 09:20")
    bot2.step(clock2["now"])
    assert "next trading day" in bot2.state["day"]["skip"] and bot2.state["day"]["sides"]["CE"]["state"] == "skipped"
    bot2.set_settings({"skip_before_expiry": False})
    bot2.state["day"] = {}
    bot2.step(clock2["now"])
    assert bot2.state["day"]["sides"]["CE"]["state"] == "waiting"


def test_vix_rise_skips_the_day_and_unreadable_vix_is_said(tmp_path):
    bot, _, clock = make(tmp_path, vix=((date(2026, 12, 1), 12.0), (date(2026, 12, 2), 13.0)))
    bot.step(clock["now"])
    assert "rose 8.3%" in bot.state["day"]["skip"]

    def broken():
        raise ValueError("no data")
    bot2, _, clock2 = make(tmp_path / "b")
    bot2.vix_closes = broken
    bot2.step(clock2["now"])
    assert "VIX skip not applied" in bot2.state["day"]["notes"][0] and bot2.state["day"]["sides"]["CE"]["state"] == "waiting"


def test_desk_started_late_misses_the_day(tmp_path):
    bot, _, clock = make(tmp_path, when="2026-12-03 09:36")
    bot.step(clock["now"])
    assert bot.state["day"]["skip"].startswith("Missed") and not bot.state["day"]["sides"]


def test_refused_buy_is_told_and_refused_sell_is_retried(tmp_path):
    bot, scalper, clock = make(tmp_path)
    bot.step(clock["now"])
    scalper.desk.refuse = True
    scalper.set(CE, 95.0)
    bot.step(at(clock, "2026-12-03 10:00"))
    assert bot.state["day"]["sides"]["CE"]["state"] == "refused"
    scalper.desk.refuse = False
    scalper.set(PE, 90.0)
    bot.step(at(clock, "2026-12-03 10:01"))
    scalper.desk.refuse = True
    bot.step(at(clock, "2026-12-04 09:25"))
    assert bot.state["positions"]
    scalper.desk.refuse = False
    bot.step(at(clock, "2026-12-04 09:26"))
    assert not bot.state["positions"]


def test_carried_trade_survives_a_restart(tmp_path):
    bot, scalper, clock = make(tmp_path)
    bot.step(clock["now"])
    scalper.set(CE, 95.0)
    bot.step(at(clock, "2026-12-03 10:00"))
    again = OvernightBuy(scalper, None, path=tmp_path / "overnightbuy.json", now=lambda: clock["now"])
    assert again.state["positions"][0]["key"] == CE and again.settings()["enabled"] is True
    scalper.set(CE, 100.0)
    again.step(at(clock, "2026-12-04 09:40"))
    assert again.state["closed"][0]["reason"].endswith("(late: the desk was off)")
    assert again.view()["summary"]["trades"] == 1


def test_settings_are_checked(tmp_path):
    bot, _, _ = make(tmp_path)
    for bad in ({"mode": "live"}, {"lots": 0}, {"lots": 1.5}, {"underlying": "BANKNIFTY"},
                {"rules": {"low": 70, "target_price": 62.5}}, {"rules": {"stop_pct": 100}}, {"rules": {"exit_at": "25:00"}}):
        with pytest.raises(ValueError):
            bot.set_settings(bad)
    assert bot.set_settings({"lots": 2, "rules": {"rise_pct": 40}})["rules"]["rise_pct"] == 40
    assert check_rules({})["target_price"] == 62.5


def test_trading_days_between():
    assert trading_days_between(date(2026, 12, 3), date(2026, 12, 8)) == 3
    assert trading_days_between(date(2026, 12, 7), date(2026, 12, 8)) == 1


def test_api_routes(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("mcp")
    from fastapi.testclient import TestClient

    from desk.server import create_app
    from desk.settings import Settings

    monkeypatch.setenv("BHARAT_DESK_HOME", str(tmp_path))
    app = create_app(settings=Settings(tmp_path / "settings.json"), token="t")
    with TestClient(app, headers={"X-Desk-Token": "t"}) as client:
        view = client.get("/api/overnight-buy").json()
        assert view["settings"]["enabled"] is False and view["mode"] == "paper" and view["summary"]["trades"] == 0
        saved = client.put("/api/overnight-buy", json={"enabled": True, "lots": 2}).json()
        assert saved["settings"]["lots"] == 2
        assert client.put("/api/overnight-buy", json={"mode": "live"}).status_code == 400
        assert client.post("/api/overnight-buy/exit", json={"id": "nope"}).status_code == 400
