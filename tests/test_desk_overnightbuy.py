"""Overnight Option Buying (desk/overnightbuy.py): marks, buys on the jump, stoplosses, next-day exit. Paper only."""

from __future__ import annotations

import json
from datetime import date, datetime

import pytest

from desk import market
from desk.broker import OrderRejected
from desk.kite import KiteError
from desk.overnightbuy import OvernightBuy, check_rules, pick_expiry, trading_days_between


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
        self.desk, self.expiries, self.quotes, self.atm = FakeDesk(), list(expiries), {}, 26100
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
        return {"expiry": expiry, "expiries": self.expiries, "spot": 26000.0, "atm": self.atm, "spot_key": "NSE:NIFTY 50", "rows": rows}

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
    for bad in ({"mode": "live"}, {"lots": 0}, {"lots": 1.5}, {"underlying": "RELIANCE"},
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


# -- live (real money) ---------------------------------------------------------------------------------------------
class FakeKite:
    def __init__(self):
        self.connected = True
        self.tools = {t: {} for t in ("get_quotes", "place_gtt_order", "delete_gtt_order", "modify_order", "cancel_order")}
        self.book, self.modified, self.cancelled = {}, [], []

    def orders(self):
        return list(self.book.values())

    def modify_order(self, order_id, variety="regular", **changes):
        self.modified.append((order_id, changes))
        self.book[order_id]["price"] = changes.get("price")

    def cancel_order(self, order_id, variety="regular"):
        self.cancelled.append(order_id)

    def fill(self, order_id, status="COMPLETE", filled=None, average=None):
        order = self.book[order_id]
        order.update(status=status, filled_quantity=order["quantity"] if filled is None else filled,
                     average_price=order["price"] if average is None else average)


class LiveDesk(FakeDesk):
    def __init__(self):
        super().__init__()
        self.kite, self.gtts, self.live_enabled = FakeKite(), {}, True
        self.settings = type("S", (), {"get": lambda _s, key: self.live_enabled if key == "live_enabled" else None})()
        self.gtt_refuse = False

    def auto_place(self, raw, mode, source, fill_price=None, **kw):
        placed = super().auto_place(raw, mode, source, fill_price, **kw)
        if mode == "live":
            order_id = f"O{len(self.orders)}"
            self.kite.book[order_id] = {"order_id": order_id, "status": "OPEN", "quantity": raw["quantity"],
                                        "price": raw["price"], "filled_quantity": 0, "average_price": 0}
            return {"ok": True, "order_id": order_id}
        return placed

    def auto_gtt(self, raw, mode, source, protective=False):
        if self.gtt_refuse:
            raise OrderRejected(["GTT refused"])
        gtt_id = f"G{len(self.gtts) + 1}"
        self.gtts[gtt_id] = {**raw, "status": "active", "protective": protective}
        return {"ok": True, "order_id": gtt_id}

    def cancel_gtt(self, mode, gtt_id):
        if self.gtts[gtt_id]["status"] != "active":
            raise KiteError("GTT is not active")
        self.gtts[gtt_id]["status"] = "deleted"

    def gtt_status(self, mode, gtt_id):
        g = self.gtts.get(gtt_id)
        if not g:
            return None
        return {"status": g["status"], "raw": {"orders": [{"result": {"order_result": {"order_id": g.get("order")}}}]}}


def make_live(tmp_path, when="2026-12-03 09:20"):
    bot, scalper, clock = make(tmp_path, when=when)
    scalper.desk = bot.desk = LiveDesk()
    bot.set_settings({"daily_loss_limit": 5000, "mode": "live", "phrase": "trade overnight live"})
    bot.step(clock["now"])
    return bot, scalper, clock


def at_s(clock, when):
    clock["now"] = datetime.strptime(when, "%Y-%m-%d %H:%M:%S").replace(tzinfo=market.IST)
    return clock["now"]


def test_switching_to_live_needs_the_phrase_a_loss_limit_live_enabled_and_kite(tmp_path):
    bot, scalper, _ = make(tmp_path)
    scalper.desk = bot.desk = LiveDesk()
    with pytest.raises(ValueError, match="daily loss limit"):
        bot.set_settings({"mode": "live", "phrase": "TRADE OVERNIGHT LIVE"})
    with pytest.raises(ValueError, match="Type"):
        bot.set_settings({"mode": "live", "daily_loss_limit": 3000, "phrase": "yes"})
    bot.desk.live_enabled = False
    with pytest.raises(ValueError, match="switched off in Settings"):
        bot.set_settings({"mode": "live", "daily_loss_limit": 3000, "phrase": "TRADE OVERNIGHT LIVE"})
    bot.desk.live_enabled = True
    del bot.desk.kite.tools["place_gtt_order"]
    with pytest.raises(ValueError, match="place gtt order"):
        bot.set_settings({"mode": "live", "daily_loss_limit": 3000, "phrase": "TRADE OVERNIGHT LIVE"})
    bot.desk.kite.tools["place_gtt_order"] = {}
    assert bot.set_settings({"mode": "live", "daily_loss_limit": 3000, "phrase": "TRADE OVERNIGHT LIVE"})["mode"] == "live"
    with pytest.raises(ValueError, match="daily loss limit"):
        bot.set_settings({"daily_loss_limit": 0})
    assert bot.set_settings({"mode": "paper"})["mode"] == "paper"            # back to paper needs no phrase


def test_live_buy_is_a_limit_at_the_ask_followed_to_the_fill_then_a_gtt_stoploss(tmp_path):
    bot, scalper, clock = make_live(tmp_path)
    scalper.set(CE, 95.0)
    bot.step(at_s(clock, "2026-12-03 10:00:00"))
    buy = scalper.desk.orders[0]
    assert buy["mode"] == "live" and buy["order_type"] == "LIMIT" and buy["price"] == 95.35 and buy["product"] == "NRML"
    assert bot.state["day"]["sides"]["CE"]["state"] == "buying" and not bot.state["positions"]
    bot.step(at_s(clock, "2026-12-03 10:00:03"))
    assert not scalper.desk.kite.modified                             # waits 15 s before moving the price
    scalper.desk.kite.fill("O1", average=95.3)
    bot.step(at_s(clock, "2026-12-03 10:00:06"))
    (p,) = bot.state["positions"]
    assert p["mode"] == "live" and p["fill"] == 95.3 and p["stop"] == 47.65 and p["gtt"] == "G1"
    gtt = scalper.desk.gtts["G1"]
    assert gtt["side"] == "SELL" and gtt["trigger"] == 47.65 and gtt["limit"] == 45.25 and gtt["protective"]
    assert bot.claimed(CE, "", "live") == 65 and bot.claimed(CE, "", "paper") == 0
    # While the GTT is active the desk does not sell on the stoploss itself.
    scalper.set(CE, 47.0)
    bot.step(at_s(clock, "2026-12-03 11:00:00"))
    assert bot.state["positions"] and len(scalper.desk.orders) == 1


def test_unfilled_live_buy_is_moved_once_then_cancelled_and_a_part_fill_is_kept(tmp_path):
    bot, scalper, clock = make_live(tmp_path)
    scalper.set(CE, 95.0)
    bot.step(at_s(clock, "2026-12-03 10:00:00"))
    scalper.set(CE, 96.0)
    bot.step(at_s(clock, "2026-12-03 10:00:16"))
    assert scalper.desk.kite.modified == [("O1", {"order_type": "LIMIT", "quantity": 65, "price": 96.35})]
    bot.step(at_s(clock, "2026-12-03 10:00:32"))
    assert scalper.desk.kite.cancelled == ["O1"]
    scalper.desk.kite.fill("O1", status="CANCELLED", filled=0)
    bot.step(at_s(clock, "2026-12-03 10:00:35"))
    assert bot.state["day"]["sides"]["CE"]["state"] == "not_filled" and not bot.state["positions"]
    # The put: a part fill before the cancel is the trade.
    scalper.set(PE, 88.0)
    bot.step(at_s(clock, "2026-12-03 10:05:00"))
    bot.state["settings"]["lots"] = 2                      # (already sent for 1 lot; the part fill decides the size)
    scalper.desk.kite.book["O2"]["quantity"] = 130
    scalper.desk.kite.fill("O2", status="CANCELLED", filled=65, average=88.3)
    bot.step(at_s(clock, "2026-12-03 10:05:03"))
    (p,) = bot.state["positions"]
    assert p["side"] == "PE" and p["quantity"] == 65 and p["lots"] == 1 and p["fill"] == 88.3
    assert scalper.desk.gtts["G1"]["quantity"] == 65


def test_live_buy_waits_for_bid_and_ask_and_does_not_chase_past_10_percent(tmp_path):
    bot, scalper, clock = make_live(tmp_path)
    scalper.quotes[CE] = {"ltp": 95.0, "bid": None, "ask": None, "source": "last"}
    bot.step(at_s(clock, "2026-12-03 10:00:00"))
    side = bot.state["day"]["sides"]["CE"]
    assert side["state"] == "waiting" and "no buyers" in side["note"] and not scalper.desk.orders
    scalper.set(CE, 105.0)                                 # trigger 94.5, cap 103.95
    bot.step(at_s(clock, "2026-12-03 10:00:05"))
    assert "more than 10%" in bot.state["day"]["sides"]["CE"]["note"] and not scalper.desk.orders
    scalper.set(CE, 99.0, spread=8.0)                     # bid 95, ask 103: an 8% gap
    bot.step(at_s(clock, "2026-12-03 10:00:10"))
    assert "gap between buyers" in bot.state["day"]["sides"]["CE"]["note"]
    scalper.set(CE, 103.6)                                 # ask 103.85
    bot.step(at_s(clock, "2026-12-03 10:00:15"))
    assert scalper.desk.orders[0]["price"] == 103.95       # ask + 2 ticks, capped at 10% above the trigger


def test_gtt_stoploss_fired_at_kite_is_followed_to_its_fill(tmp_path):
    bot, scalper, clock = make_live(tmp_path)
    scalper.set(CE, 95.0)
    bot.step(at_s(clock, "2026-12-03 10:00:00"))
    scalper.desk.kite.fill("O1")
    bot.step(at_s(clock, "2026-12-03 10:00:03"))
    g = scalper.desk.gtts["G1"]
    g.update(status="triggered", order="GO1")
    scalper.desk.kite.book["GO1"] = {"order_id": "GO1", "status": "COMPLETE", "quantity": 65, "price": 45.25,
                                     "filled_quantity": 65, "average_price": 46.1}
    bot.step(at_s(clock, "2026-12-03 10:00:40"))
    assert not bot.state["positions"]
    (c,) = bot.state["closed"]
    assert c["mode"] == "live" and c["exit_price"] == 46.1 and c["reason"] == "Stoploss (GTT at Kite)"
    assert bot.state["day"]["stops"] == 1 and bot.view()["live_summary"]["trades"] == 1
    assert bot.view()["summary"]["trades"] == 0


def test_live_next_day_exit_deletes_the_gtt_then_sells_and_moves_lower_until_filled(tmp_path):
    bot, scalper, clock = make_live(tmp_path)
    scalper.set(CE, 95.0)
    bot.step(at_s(clock, "2026-12-03 10:00:00"))
    scalper.desk.kite.fill("O1")
    bot.step(at_s(clock, "2026-12-03 10:00:03"))
    scalper.set(CE, 120.0)
    bot.step(at_s(clock, "2026-12-04 09:25:00"))
    assert scalper.desk.gtts["G1"]["status"] == "deleted"
    sell = scalper.desk.orders[-1]
    assert sell["side"] == "SELL" and sell["mode"] == "live" and sell["price"] == 119.65 and sell["intent"] == "close"
    bot.step(at_s(clock, "2026-12-04 09:25:11"))
    assert scalper.desk.kite.modified[-1][1]["price"] == 119.55             # bid − (2 + 2) ticks
    assert len(scalper.desk.orders) == 2                                    # moved, never a second sell
    scalper.desk.kite.fill("O2", average=119.6)
    bot.step(at_s(clock, "2026-12-04 09:25:14"))
    (c,) = bot.state["closed"]
    assert c["exit_price"] == 119.6 and c["reason"] == "09:25 next-day exit" and c["mode"] == "live"


def test_live_exit_refused_when_the_gtt_cannot_be_deleted_and_gtt_failure_is_alerted(tmp_path):
    bot, scalper, clock = make_live(tmp_path)
    scalper.desk.gtt_refuse = True
    scalper.set(CE, 95.0)
    bot.step(at_s(clock, "2026-12-03 10:00:00"))
    scalper.desk.kite.fill("O1")
    bot.step(at_s(clock, "2026-12-03 10:00:03"))
    (p,) = bot.state["positions"]
    assert p["gtt"] is None and "NO stoploss at Kite" in " ".join(scalper.desk.notes)
    scalper.set(CE, 47.0)                                       # no GTT: the desk sells on the stoploss itself
    bot.step(at_s(clock, "2026-12-03 11:00:00"))
    assert scalper.desk.orders[-1]["side"] == "SELL" and bot.state["positions"][0]["exit"]


def test_daily_loss_limit_stops_new_live_buys(tmp_path):
    bot, scalper, clock = make_live(tmp_path)
    bot.state["closed"].append({"mode": "live", "net": -6000.0, "sold_at": "2026-12-03 09:25:30", "side": "CE"})
    scalper.set(CE, 95.0)
    bot.step(at_s(clock, "2026-12-03 10:00:00"))
    assert not scalper.desk.orders and "daily loss limit" in bot.state["day"]["sides"]["CE"]["note"]
    assert "daily loss limit hit" in " ".join(scalper.desk.notes)


# -- your own setup --------------------------------------------------------------------------------------------------
def test_a_file_saved_before_the_own_setup_runs_as_it_did(tmp_path):
    """Settings, today's marks and a carried trade written by the version before: same buys, same stoploss, same sale."""
    old = {"settings": {"enabled": True, "lots": 2, "underlying": "NIFTY", "skip_vix_rise": True, "skip_before_expiry": True,
                        "one_stop_a_day": False, "mode": "paper", "daily_loss_limit": 0.0, "max_above_trigger_pct": 10.0,
                        "max_spread_pct": 5.0, "buffer_ticks": 2,
                        "rules": {"target_price": 60.0, "low": 45.0, "high": 80.0, "rise_pct": 40.0, "stop_pct": 30.0,
                                  "mark_at": "09:30", "exit_at": "09:45", "vix_rise_pct": 4.0}},
           "day": {"date": "2026-12-04", "marked_at": "09:30", "stops": 0, "notes": [], "expiry": "2026-12-08", "sides": {
               "PE": {"key": PE, "tradingsymbol": PE[4:], "exchange": "NFO", "strike": 25750, "lot_size": 65,
                      "expiry": "2026-12-08", "price_at_mark": 58.0, "trigger": 81.2, "state": "waiting"}}},
           "positions": [{"id": "old1", "mode": "paper", "side": "CE", "key": CE, "tradingsymbol": CE[4:], "exchange": "NFO",
                          "expiry": "2026-12-08", "quantity": 65, "lots": 1, "lot_size": 65, "price_at_mark": 63.0,
                          "trigger": 94.5, "day": "2026-12-03", "bought_at": "2026-12-03 11:00:00", "fill": 95.0,
                          "stop": 47.5, "slippage": 0.5, "buy_charges": 25.0}], "closed": []}
    (tmp_path / "overnightbuy.json").write_text(json.dumps(old))
    clock = {}
    scalper = FakeScalper()
    bot = OvernightBuy(scalper, None, path=tmp_path / "overnightbuy.json", now=lambda: clock["now"])
    rules = bot.settings()["rules"]
    assert {k: rules[k] for k in old["settings"]["rules"]} == old["settings"]["rules"]
    assert (rules["entry_by"], rules["pick_by"], rules["target_by"], rules["hold_days"]) == ("rise_pct", "price", "none", 1)
    scalper.set(CE, 300.0)                                      # no target: a big rise is not sold early
    scalper.set(PE, 80.0)
    bot.step(at(clock, "2026-12-04 09:44"))
    assert not scalper.desk.orders and bot.view()["positions"][0]["sell_on"] == "2026-12-04"
    scalper.set(PE, 82.0)
    bot.step(at(clock, "2026-12-04 09:45"))
    sell, buy = scalper.desk.orders
    assert sell["side"] == "SELL" and bot.state["closed"][0]["reason"] == "09:45 next-day exit"
    assert buy["side"] == "BUY" and buy["quantity"] == 130
    (p,) = bot.state["positions"]
    assert p["stop"] == round(82.25 * 0.7, 2) and p["target"] is None and p["sell_on"] == "2026-12-07"


def test_pick_expiry():
    listed = ["2026-12-08", "2026-12-15", "2026-12-22", "2026-12-29", "2027-01-05", "2027-01-28"]
    assert [pick_expiry(listed, "2026-12-03", k) for k in ("nearest", "next", "monthly", "next_monthly")] == [
        "2026-12-08", "2026-12-15", "2026-12-29", "2027-01-28"]
    assert [pick_expiry(listed, "2026-12-29", k) for k in ("nearest", "next", "monthly", "next_monthly")] == [
        "2027-01-05", "2027-01-28", "2027-01-28", ""]
    assert pick_expiry(["2026-12-08"], "2026-12-08", "nearest") == ""


def test_strikes_from_the_index_calls_only_and_the_monthly_expiry(tmp_path):
    bot, scalper, clock = make(tmp_path, expiries=("2026-12-08", "2026-12-15", "2026-12-29"))
    bot.set_settings({"underlying": "BANKNIFTY", "sides": "CE", "rules": {"pick_by": "strike", "strike_steps": 1, "expiry": "monthly"}})
    bot.step(clock["now"])
    day = bot.state["day"]
    assert day["expiry"] == "2026-12-29" and list(day["sides"]) == ["CE"] and day["sides"]["CE"]["strike"] == 26200
    # A put one strike out of the money is one strike below; past the end of the list there is no price.
    scalper.atm = 25900
    bot.set_settings({"sides": "PE", "rules": {"expiry": "nearest"}})
    assert bot.mark(clock["now"])["sides"]["PE"]["strike"] == 25800
    bot.set_settings({"rules": {"strike_steps": 9}})
    assert bot.mark(clock["now"])["sides"]["PE"]["state"] == "no_price"


@pytest.mark.parametrize(("rules", "trigger", "not_yet", "reached"), [
    ({"entry_by": "rise_points", "rise_points": 20}, 83.0, 82.9, 83.0),
    ({"entry_by": "fall_pct", "fall_pct": 20}, 50.4, 50.5, 50.4),
    ({"entry_by": "fall_points", "fall_points": 10}, 53.0, 53.1, 53.0),
    ({"entry_by": "at_once"}, 63.0, None, 63.0)])
def test_ways_to_buy(tmp_path, rules, trigger, not_yet, reached):
    bot, scalper, clock = make(tmp_path)
    bot.set_settings({"sides": "CE", "rules": rules})
    bot.step(clock["now"])
    assert bot.state["day"]["sides"]["CE"]["trigger"] == trigger and not bot.state["positions"]
    if not_yet:
        scalper.set(CE, not_yet)
        bot.step(at(clock, "2026-12-03 10:00"))
        assert not bot.state["positions"]
    scalper.set(CE, reached)
    bot.step(at(clock, "2026-12-03 10:01"))
    assert bot.state["positions"][0]["fill"] == round(reached + 0.25, 2)


def test_changing_the_buy_rule_after_the_marks_does_not_turn_a_waiting_buy_around(tmp_path):
    bot, scalper, clock = make(tmp_path)
    bot.step(clock["now"])
    assert bot.view()["setup_changed"] is None
    bot.set_settings({"rules": {"entry_by": "fall_pct"}})
    scalper.set(CE, 63.0)                                       # below 94.5: a fall rule would buy here
    bot.step(at(clock, "2026-12-03 10:00"))
    assert not bot.state["positions"] and "next trading day" in bot.view()["setup_changed"]


def test_points_stoploss_target_and_holding_for_days(tmp_path):
    bot, scalper, clock = make(tmp_path, when="2026-12-09 09:20", expiries=("2026-12-15", "2026-12-22"))
    bot.set_settings({"sides": "CE", "rules": {"stop_by": "points", "stop_points": 20, "target_by": "points",
                                               "target_points": 40, "hold_days": 3}})
    bot.step(clock["now"])
    key = bot.state["day"]["sides"]["CE"]["key"]
    scalper.set(key, 95.0)
    bot.step(at(clock, "2026-12-09 10:00"))
    (p,) = bot.state["positions"]
    assert (p["fill"], p["stop"], p["target"], p["sell_on"]) == (95.25, 75.25, 135.25, "2026-12-14")
    # The open trade keeps its plan when the setup changes.
    bot.set_settings({"enabled": False, "rules": {"hold_days": 1, "exit_at": "10:30", "target_by": "none"}})
    bot.step(at(clock, "2026-12-10 11:00"))
    scalper.quotes[key] = {"ltp": 136.0, "bid": 120.0, "ask": 137.0}      # a stray trade: buyers do not pay the target
    bot.step(at(clock, "2026-12-11 11:00"))
    assert bot.state["positions"]
    again = OvernightBuy(scalper, None, path=tmp_path / "overnightbuy.json", now=lambda: clock["now"])
    bot.step(at(clock, "2026-12-14 09:25"))
    assert bot.state["closed"][0]["reason"] == "09:25 exit, 3 trading days after buying"
    scalper.set(key, 136.0)
    again.step(at(clock, "2026-12-11 12:00"))
    assert again.state["closed"][0]["reason"] == "Target" and again.state["closed"][0]["exit_price"] == 135.75


def test_a_rupee_stoploss_bigger_than_the_price_still_leaves_one(tmp_path):
    bot, scalper, clock = make(tmp_path)
    bot.set_settings({"sides": "CE", "rules": {"stop_by": "points", "stop_points": 500}})
    bot.step(clock["now"])
    scalper.set(CE, 95.0)
    bot.step(at(clock, "2026-12-03 10:00"))
    assert bot.state["positions"][0]["stop"] == round(95.25 * 0.05, 2)


def test_skips_weekday_vix_range_expiry_days_and_a_sale_after_expiry(tmp_path):
    bot, _, clock = make(tmp_path)                              # Thursday, 3 trading days to expiry, VIX 12.2
    for change, words in (({"weekdays": [0, 1]}, "Thursday"),
                          ({"weekdays": [3], "rules": {"vix_low": 13}}, "outside your range"),
                          ({"rules": {"vix_low": 0, "vix_high": 12}}, "outside your range"),
                          ({"rules": {"vix_high": 0, "expiry_days": 3}}, "only 3 trading days"),
                          ({"rules": {"expiry_days": 1, "hold_days": 4}}, "comes before the selling day")):
        bot.set_settings(change)
        assert words in bot.mark(clock["now"])["skip"]
    bot.set_settings({"rules": {"hold_days": 3}})
    assert "skip" not in bot.mark(clock["now"])


def test_only_one_buy_a_day_and_last_buy_time(tmp_path):
    bot, scalper, clock = make(tmp_path)
    bot.set_settings({"one_buy_a_day": True, "rules": {"last_entry": "11:00"}})
    bot.step(clock["now"])
    scalper.set(CE, 95.0)
    scalper.set(PE, 88.0)
    bot.step(at(clock, "2026-12-03 11:01"))
    assert not bot.state["positions"]
    bot.step(at(clock, "2026-12-03 11:00"))
    assert [p["side"] for p in bot.state["positions"]] == ["CE"]
    assert "already bought" in bot.state["day"]["sides"]["PE"]["note"]


def test_moving_the_marking_time_ahead_marks_again_only_before_a_buy(tmp_path):
    bot, scalper, clock = make(tmp_path, when="2026-12-03 11:00")
    bot.step(clock["now"])
    assert bot.state["day"]["skip"].startswith("Missed")
    bot.set_settings({"rules": {"mark_at": "11:30"}})
    bot.step(at(clock, "2026-12-03 11:30"))
    assert bot.state["day"]["marked_at"] == "11:30"
    scalper.set(CE, 95.0)
    bot.step(at(clock, "2026-12-03 11:40"))
    bot.set_settings({"rules": {"mark_at": "14:00"}})
    bot.step(at(clock, "2026-12-03 14:00"))
    assert bot.state["day"]["marked_at"] == "11:30" and len(bot.state["positions"]) == 1


def test_own_setup_is_checked(tmp_path):
    bot, _, _ = make(tmp_path)
    for bad in ({"sides": "XX"}, {"weekdays": []}, {"weekdays": [5]}, {"weekdays": [True]}, {"weekdays": 3},
                {"rules": {"pick_by": "x"}}, {"rules": {"entry_by": ["at_once"]}}, {"rules": {"strike_steps": 1.5}},
                {"rules": {"hold_days": 0}}, {"rules": {"hold_days": 6}}, {"rules": {"fall_pct": 100}},
                {"rules": {"target_points": float("nan")}}, {"rules": {"stop_points": 0}}, {"rules": {"last_entry": "15:30"}},
                {"rules": {"mark_at": "12:00", "last_entry": "11:00"}}, {"rules": {"vix_low": 20, "vix_high": 15}},
                {"one_buy_a_day": True, "rules": {"entry_by": "at_once"}}):
        with pytest.raises(ValueError):
            bot.set_settings(bad)
    view = bot.view()
    assert view["original_setup"] and "SENSEX" in view["underlyings"]
    bot.set_settings({"sides": "PE"})
    assert not bot.view()["original_setup"]


def test_live_target_deletes_the_gtt_before_it_sells(tmp_path):
    bot, scalper, clock = make_live(tmp_path)
    bot.set_settings({"one_buy_a_day": True, "rules": {"target_by": "pct", "target_pct": 20}})
    scalper.set(CE, 95.0)
    scalper.set(PE, 88.0)
    bot.step(at_s(clock, "2026-12-03 10:00:00"))
    assert len(scalper.desk.orders) == 1 and bot.state["day"]["sides"]["PE"]["state"] == "waiting"   # the call is working
    scalper.desk.kite.fill("O1", average=95.0)
    bot.step(at_s(clock, "2026-12-03 10:00:03"))
    assert bot.state["positions"][0]["target"] == 114.0 and bot.state["day"]["sides"]["PE"]["state"] == "skipped"
    scalper.quotes[CE] = {"ltp": 115.0, "bid": None, "ask": 116.0}
    bot.step(at_s(clock, "2026-12-03 10:30:00"))
    assert len(scalper.desk.orders) == 1 and scalper.desk.gtts["G1"]["status"] == "active"
    scalper.set(CE, 115.0)
    bot.step(at_s(clock, "2026-12-03 10:30:05"))
    assert scalper.desk.gtts["G1"]["status"] == "deleted" and scalper.desk.orders[-1]["side"] == "SELL"
    bot.step(at_s(clock, "2026-12-03 10:30:07"))
    assert len(scalper.desk.orders) == 2                        # one sell only
    scalper.desk.kite.fill("O2", average=114.7)
    bot.step(at_s(clock, "2026-12-03 10:30:10"))
    assert bot.state["closed"][0]["reason"] == "Target" and bot.state["closed"][0]["mode"] == "live"


def test_live_target_when_the_stoploss_gtt_already_fired_follows_that_sell(tmp_path):
    bot, scalper, clock = make_live(tmp_path)
    bot.set_settings({"rules": {"target_by": "pct", "target_pct": 20}})
    scalper.set(CE, 95.0)
    bot.step(at_s(clock, "2026-12-03 10:00:00"))
    scalper.desk.kite.fill("O1", average=95.0)
    bot.step(at_s(clock, "2026-12-03 10:00:03"))
    bot.step(at_s(clock, "2026-12-03 10:00:05"))               # the GTT was just checked: active
    scalper.desk.gtts["G1"].update(status="triggered", order="GO1")
    scalper.set(CE, 116.0)
    bot.step(at_s(clock, "2026-12-03 10:00:08"))
    assert len(scalper.desk.orders) == 1 and bot.state["positions"][0]["exit"]["id"] == "GO1"
