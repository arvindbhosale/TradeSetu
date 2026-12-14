"""Telegram control: only the linked chat, two taps for every order and never twice, the PIN, late messages,
closing through the owner (algo, Pro Scalper, chart order), Close all with the kill switch, live closing orders
chased at Kite, an expired Kite login answered, Stoploss to cost, presets through Pro Scalper, P&L alerts and the
day's summary."""

import json

import pytest

from desk.kite import KiteError
from desk.notify import TelegramLink
from desk.telegramcontrol import TelegramControl, check_preset

from .test_desk_scalper import (  # noqa: F401 - the fixture isolates the desk home
    _isolated,
    buy_ce,
    make,
)

pytestmark = pytest.mark.unit

CHAT = 777000111
CE = "NFO:NIFTY26D0824500CE"


class Notes:
    def __init__(self):
        self.sent, self.recorded = [], []

    def notify(self, title, text="", level="info", key=None):
        self.sent.append((title, text, level))
        return True

    def record(self, title, body="", level="info"):
        self.recorded.append((title, body, level))


class Telegram:
    """Telegram's API as the bot sees it: what was sent, edited, deleted."""

    def __init__(self):
        self.calls, self.updates, self.next_id = [], [], 100

    def __call__(self, method, params):
        self.calls.append((method, params))
        if method == "getUpdates":
            out, self.updates = self.updates, []
            return out
        if method in ("sendMessage", "editMessageText"):
            self.next_id += 1
            return {"message_id": self.next_id, "chat": {"id": params["chat_id"]}, "text": params["text"]}
        return True

    def texts(self):
        return [p["text"] for m, p in self.calls if m in ("sendMessage", "editMessageText")]

    def last(self):
        return self.texts()[-1]

    def buttons(self):
        """The inline buttons of the latest message that has any."""
        for method, params in reversed(self.calls):
            markup = params.get("reply_markup") or {}
            if method in ("sendMessage", "editMessageText") and markup.get("inline_keyboard"):
                return [b for row in markup["inline_keyboard"] for b in row]
        return []


class FakeAlgos:
    def __init__(self, rows=None):
        self.rows, self.exits = rows or [], []

    def list(self):
        return [dict(r) for r in self.rows]

    def request_exit(self, algo_id, reason=""):
        self.exits.append(algo_id)
        return {}


class Bot:
    def __init__(self, tmp_path, live_rows=None, **settings):
        self.scalper, self.desk, self.kite, self.stream, self.clock = make(tmp_path, **settings)
        self.desk.notifier = Notes()
        self.desk.settings.update({"telegram_chat_id": str(CHAT),
                                   "api_keys": {**self.desk.settings.all()["api_keys"], "TELEGRAM_BOT_TOKEN": "1:abc"}})
        self.tg = Telegram()
        self.algos, self.fno = FakeAlgos(), FakeAlgos()
        self.sleeps = []
        self.control = TelegramControl(self.desk.settings, self.desk, algos=self.algos, fno_algos=self.fno,
                                       scalper=self.scalper, call=self.tg, path=tmp_path / "tg.json",
                                       now=self.clock, wall=lambda: self.clock.epoch, sleep=self.sleep,
                                       login_link=lambda: "https://desk.example/broker/login",
                                       is_trading_day=lambda moment: True, background=False)
        self.control.update({"enabled": True})
        self.on_sleep = None
        self.update_id = 0

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        if self.on_sleep:
            self.on_sleep()

    def say(self, text, chat=CHAT, age=0):
        self.update_id += 1
        self.control.handle({"update_id": self.update_id, "message": {
            "message_id": self.update_id, "date": self.clock.epoch - age, "text": text,
            "chat": {"id": chat, "type": "private"}, "from": {"id": chat, "first_name": "X"}}})

    def tap(self, label, chat=CHAT):
        button = next(b for b in self.tg.buttons() if b["text"].startswith(label))
        self.tap_data(button["callback_data"], chat)
        return button["callback_data"]

    def tap_data(self, data, chat=CHAT):
        self.update_id += 1
        self.control.handle({"update_id": self.update_id, "callback_query": {
            "id": str(self.update_id), "data": data, "from": {"id": chat},
            "message": {"message_id": 5, "chat": {"id": chat, "type": "private"}}}})

    def paper_buy(self, lots=1):
        self.desk.auto_place({"exchange": "NFO", "tradingsymbol": "NIFTY26D0824500CE", "side": "BUY",
                              "quantity": 65 * lots, "product": "NRML", "order_type": "LIMIT", "price": 120.1,
                              "intent": "open"}, "paper", "manual", fill_price=120.1)


def orders(desk):
    return [r for r in desk.journal_rows(500) if r.get("ok")]


def test_only_the_linked_private_chat_is_answered(tmp_path):
    bot = Bot(tmp_path)
    bot.say("/positions", chat=12345)
    assert bot.tg.texts() == []
    assert bot.desk.notifier.sent[-1][0] == "Someone else wrote to your Telegram bot"
    bot.control.handle({"update_id": 99, "message": {"message_id": 1, "date": bot.clock.epoch, "text": "/positions",
                                                     "chat": {"id": CHAT, "type": "group"}, "from": {"id": CHAT}}})
    assert bot.tg.texts() == []
    bot.say("/positions")
    assert "no open positions" in bot.tg.last()


def test_a_stranger_cannot_use_buttons_made_for_you(tmp_path):
    bot = Bot(tmp_path)
    bot.paper_buy()
    bot.say("/positions")
    bot.tap("Close", chat=999)
    assert all(m != "sendMessage" or p["chat_id"] == str(CHAT) for m, p in bot.tg.calls)
    assert len(orders(bot.desk)) == 1


def test_close_asks_first_then_sends_once(tmp_path):
    bot = Bot(tmp_path)
    bot.paper_buy()
    bot.say("📋 Positions")
    assert "NIFTY26D0824500CE" in bot.tg.last() and "qty +65" in bot.tg.last()
    bot.tap("Close NIFTY26D0824500CE")
    assert "SELL 65" in bot.tg.last() and len(orders(bot.desk)) == 1            # only asked
    yes = bot.tap("Yes, close")
    assert "✅ SELL 65 NIFTY26D0824500CE filled" in bot.tg.last()
    assert bot.desk.paper.quantity(CE) == 0
    rows = orders(bot.desk)
    assert len(rows) == 2 and {(r["intent"], r["source"]) for r in rows} == {("open", "manual"), ("close", "manual")}
    bot.tap_data(yes)                                                         # a second tap, or Telegram again
    assert "expired or was already used" in bot.tg.last()
    assert len(orders(bot.desk)) == 2


def test_cancel_kills_the_yes_and_confirmations_expire(tmp_path):
    bot = Bot(tmp_path)
    bot.paper_buy()
    bot.say("/positions")
    bot.tap("Close NIFTY")
    yes = next(b["callback_data"] for b in bot.tg.buttons() if b["text"].startswith("Yes"))
    bot.tap("Cancel")
    bot.tap_data(yes)
    assert "expired or was already used" in bot.tg.last()
    bot.say("/positions")
    bot.tap("Close NIFTY")
    bot.clock.advance(61)
    bot.tap("Yes, close")
    assert "expired" in bot.tg.last() and bot.desk.paper.quantity(CE) == 65


def test_late_message_is_not_acted_on(tmp_path):
    bot = Bot(tmp_path)
    bot.paper_buy()
    bot.say("/closeall", age=600)
    assert "reached the desk late" in bot.tg.last()
    assert not bot.tg.buttons()


def test_pin_locks_orders_and_is_deleted(tmp_path):
    bot = Bot(tmp_path)
    bot.control.update({"pin": "4321"})
    bot.paper_buy()
    bot.say("/positions")
    bot.tap("Close NIFTY")
    assert "Send your PIN first" in bot.tg.last()
    bot.say("1111")
    assert "Wrong PIN (4 tries left). Your order is kept" in bot.tg.last()
    bot.say("4321")
    assert ("deleteMessage", {"chat_id": CHAT, "message_id": bot.update_id}) in bot.tg.calls
    assert "Unlocked" in bot.tg.texts()[-2]
    assert "close NIFTY" in bot.tg.last()                                    # the kept close comes back to confirm
    bot.tap("Yes, close")
    assert bot.desk.paper.quantity(CE) == 0
    # The PIN is kept only as a salted hash. The salt and hash are random hex and can hold "4321" by chance, so
    # they are left out of the text search.
    saved = json.loads((tmp_path / "tg.json").read_text())
    salt, digest = saved.pop("pin_salt"), saved.pop("pin_hash")
    assert digest and digest != "4321" and salt and "4321" not in json.dumps(saved)


def test_five_wrong_pins_lock_for_half_an_hour(tmp_path):
    bot = Bot(tmp_path)
    bot.control.update({"pin": "4321"})
    for _ in range(5):
        bot.say("0000")
    assert "locked for 30 min" in bot.tg.last()
    bot.say("4321")
    assert "Too many wrong PINs" in bot.tg.last()
    bot.clock.advance(1801)
    bot.say("4321")
    assert "Unlocked" in bot.tg.last()


def test_scalper_trade_is_closed_by_pro_scalper_not_twice(tmp_path):
    bot = Bot(tmp_path)
    bot.scalper.arm("paper")
    bot.scalper.order(buy_ce(stop={"unit": "premium", "value": 20}))
    bot.say("/positions")
    bot.tap("Close NIFTY")
    assert "exits through Pro Scalper" in bot.tg.last()
    bot.tap("Yes, close")
    assert "Pro Scalper is exiting its trade" in bot.tg.last()
    assert bot.desk.paper.quantity(CE) == 0
    assert len(orders(bot.desk)) == 2                                         # its buy and its own sell


def test_algo_owned_position_exits_through_the_algo(tmp_path):
    bot = Bot(tmp_path)
    bot.paper_buy(lots=2)
    bot.fno.rows = [{"id": "f1", "name": "Condor", "mode": "paper",
                     "book": {"legs": [{"instrument": CE, "open_qty": 65, "action": 1}]}}]
    bot.say("/positions")
    bot.tap("Close NIFTY")
    assert "closes ALL its legs" in bot.tg.last()
    bot.tap("Yes, close")
    assert bot.fno.exits == ["f1"]
    assert bot.desk.paper.quantity(CE) == 65                                  # only the manual 65 sold here
    assert "SELL 65" in bot.tg.last()


def test_close_all_turns_the_kill_switch_on(tmp_path):
    bot = Bot(tmp_path)
    bot.paper_buy()
    bot.desk.auto_place({"exchange": "NFO", "tradingsymbol": "NIFTY26D0824500PE", "side": "BUY", "quantity": 65,
                         "product": "NRML", "order_type": "LIMIT", "price": 100.1, "intent": "open"}, "paper",
                        "manual", fill_price=100.1)
    bot.algos.rows = [{"id": "a1", "name": "Swing", "mode": "live", "symbol": "RELIANCE", "position": 10,
                       "pending": None}]
    bot.say("🛑 Close all")
    assert "close ALL 2 open positions" in bot.tg.last()
    bot.tap("Yes, close all")
    assert bot.desk.settings.get("kill_switch")
    assert bot.desk.paper.quantity(CE) == 0 and bot.desk.paper.quantity("NFO:NIFTY26D0824500PE") == 0
    assert bot.algos.exits == []                                              # a live algo, not this account


def test_live_close_is_repriced_until_it_fills(tmp_path):
    bot = Bot(tmp_path)
    bot.control.update({"mode": "live"})
    bot.kite.orders_list.append({"order_id": "X1", "status": "COMPLETE", "filled_quantity": 65, "quantity": 65,
                                 "average_price": 110, "exchange": "NFO", "tradingsymbol": "NIFTY26D0824500CE",
                                 "product": "NRML", "transaction_type": "BUY"})
    looks = []

    def fill_on_second_look():
        looks.append(1)
        if len(looks) == 2:
            bot.kite.fill("O2", 118.5)

    bot.on_sleep = fill_on_second_look
    bot.say("/positions")
    bot.tap("Close NIFTY")
    bot.tap("Yes, close")
    sent = bot.kite.orders_list[1]
    assert sent["transaction_type"] == "SELL" and sent["quantity"] == 65 and sent["product"] == "NRML"
    assert sent["order_id"] == "O2"
    assert ("modify", "O2", {"order_type": "LIMIT", "quantity": 65, "price": 117.5}) in bot.kite.calls
    assert "✅ SELL 65 NIFTY26D0824500CE filled at about ₹118.50" in bot.tg.last()


def test_live_close_left_open_says_so(tmp_path):
    bot = Bot(tmp_path)
    bot.control.update({"mode": "live"})
    bot.kite.orders_list.append({"order_id": "X1", "status": "COMPLETE", "filled_quantity": 65, "quantity": 65,
                                 "average_price": 110, "exchange": "NFO", "tradingsymbol": "NIFTY26D0824500CE",
                                 "product": "NRML", "transaction_type": "BUY"})
    bot.say("/positions")
    bot.tap("Close NIFTY")
    bot.tap("Yes, close")
    assert "STILL OPEN at your broker" in bot.tg.last()


def test_expired_kite_login_is_answered_with_the_link(tmp_path):
    bot = Bot(tmp_path)
    bot.control.update({"mode": "live"})

    def expired():
        raise KiteError("TokenException: session expired", needs_login=True)

    bot.kite.positions = expired
    bot.say("/pnl")
    assert "broker login has expired" in bot.tg.last() and "https://desk.example/broker/login" in bot.tg.last()


def test_live_refusal_is_reported(tmp_path):
    bot = Bot(tmp_path)
    bot.control.update({"mode": "live"})
    bot.kite.orders_list.append({"order_id": "X1", "status": "COMPLETE", "filled_quantity": 65, "quantity": 65,
                                 "average_price": 110, "exchange": "NFO", "tradingsymbol": "NIFTY26D0824500CE",
                                 "product": "NRML", "transaction_type": "BUY"})
    bot.say("/positions")
    bot.tap("Close NIFTY")
    bot.kite.refuse = "Insufficient funds"
    bot.tap("Yes, close")
    assert "❌ NIFTY26D0824500CE" in bot.tg.last() and "Insufficient funds" in bot.tg.last()


def test_stoploss_to_cost_on_a_scalper_trade(tmp_path):
    bot = Bot(tmp_path)
    bot.scalper.arm("paper")
    bot.scalper.order(buy_ce(stop={"unit": "points", "value": 20}))
    bot.say("/positions")
    bot.tap("Stoploss to cost")
    assert "No price" not in bot.tg.last()
    assert "not past its cost" in bot.tg.last()                               # price is still at cost
    bot.stream.set(CE, 140.0, 139.9, 140.1)
    bot.tap("Stoploss to cost")
    assert "Yes, move" in [b["text"] for b in bot.tg.buttons()]
    bot.tap("Yes, move")
    position = bot.scalper.view("paper")["positions"][0]
    assert position["stop"]["unit"] == "premium"
    assert 120.1 < position["stop_level"] < 121.5                             # cost plus both sides' charges
    assert "stoploss now" in bot.tg.last()


def test_preset_buys_through_pro_scalper_after_confirm(tmp_path):
    bot = Bot(tmp_path)
    bot.control.update({"presets": [{"name": "Nifty ATM CE", "underlying": "NIFTY", "kind": "ce", "offset": 0,
                                     "lots": 1, "stop": {"unit": "premium", "value": 20},
                                     "target": {"unit": "premium", "value": 60}}]})
    bot.say("/presets")
    bot.tap("Nifty ATM CE")
    assert "Arm Pro Scalper" in bot.tg.last()                                 # refused before asking
    bot.scalper.arm("paper")
    bot.tap("Nifty ATM CE")
    assert "BUY 1 lot (65) NIFTY26D0824500CE" in bot.tg.last()
    bot.tap("Yes, buy")
    assert "✅ Bought 65 NIFTY26D0824500CE" in bot.tg.last()
    position = bot.scalper.view("paper")["positions"][0]
    assert position["stop_level"] == pytest.approx(100.1) and position["target_level"] == pytest.approx(180.1)


def test_preset_needs_a_stoploss():
    with pytest.raises(ValueError, match="needs a stoploss"):
        check_preset({"underlying": "NIFTY", "kind": "ce", "offset": 0, "lots": 1})
    with pytest.raises(ValueError):
        check_preset({"underlying": "RELIANCE", "kind": "ce", "lots": 1, "stop": {"unit": "premium", "value": 5}})


def test_pnl_alert_is_sent_once_a_day_with_close_all(tmp_path):
    bot = Bot(tmp_path)
    bot.paper_buy()
    bot.say("/alerts 0 500")
    assert "loss ₹500.00" in bot.tg.last()
    bot.stream.set(CE, 100.0, 99.9, 100.1)                                    # −20 × 65 = −₹1,300
    bot.control.tick()
    assert "past your loss alert" in bot.tg.last()
    assert [b["text"] for b in bot.tg.buttons()] == ["📋 Positions", "🛑 Close all"]
    count = len(bot.tg.texts())
    bot.clock.advance(120)
    bot.control.tick()
    assert len(bot.tg.texts()) == count


def test_day_summary_once_after_its_time(tmp_path):
    bot = Bot(tmp_path)
    bot.paper_buy()
    bot.stream.set(CE, 130.0, 130.0, 130.1)
    bot.say("/positions")
    bot.tap("Close NIFTY")
    bot.tap("Yes, close")
    count = len(bot.tg.texts())
    bot.control.tick()
    assert len(bot.tg.texts()) == count                                       # 10:00, before 15:45
    bot.clock.advance(6 * 3600)
    bot.control.tick()
    text = bot.tg.last()
    assert "Day summary" in text and "PAPER" in text and "from 1 trade (1 won, 0 lost)" in text
    bot.clock.advance(600)
    bot.control.tick()
    assert bot.tg.last() == text and len(bot.tg.texts()) == count + 1


def test_poll_marks_messages_read_before_acting(tmp_path):
    bot = Bot(tmp_path)
    bot.tg.updates = [{"update_id": 41, "message": {"message_id": 1, "date": bot.clock.epoch, "text": "/status",
                                                    "chat": {"id": CHAT, "type": "private"}, "from": {"id": CHAT}}}]
    assert bot.control.poll() == 1
    assert bot.control.runtime["offset"] == 42
    assert "Account controlled: 📝 PAPER" in bot.tg.last()
    again = TelegramControl(bot.desk.settings, bot.desk, call=bot.tg, path=tmp_path / "tg.json", background=False)
    assert again.runtime["offset"] == 42


def test_link_start_is_handed_over_while_control_reads(tmp_path):
    bot = Bot(tmp_path)
    link = TelegramLink(call=lambda token, method, params: {"username": "deskbot"} if method == "getMe" else [])
    bot.control.link = link
    link.busy = lambda: True
    code = link.begin("1:abc")["code"]
    assert link.check("1:abc") == {"linked": False}
    bot.say(f"/start {code}", chat=555)
    found = link.check("1:abc")
    assert found["linked"] and found["chat_id"] == "555"
    assert bot.desk.notifier.sent == []                                       # not taken for a stranger


# -- buying any strike from the chat ------------------------------------------------------------------------------

def test_buy_step_by_step_with_stoploss_target_and_to_cost(tmp_path):
    bot = Bot(tmp_path)
    bot.scalper.arm("paper")
    bot.say("🟢 Buy")
    bot.tap("NIFTY")
    bot.tap("CE")
    bot.tap("08 Dec")
    assert "24500 ATM · ₹120.1" in [b["text"] for b in bot.tg.buttons()]
    bot.tap("24500 ATM")
    bot.tap("2")
    bot.tap("Buy now")
    bot.tap("20 pts")
    bot.tap("60 pts")
    bot.tap("+20")
    text = bot.tg.last()
    assert "BUY 2 lots (130) NIFTY26D0824500CE" in text and "when up 20 pts" in text
    assert bot.scalper.view("paper")["positions"] == []                        # only asked
    bot.tap("Yes, buy")
    position = bot.scalper.view("paper")["positions"][0]
    assert position["quantity"] == 130 and position["to_cost"] == 20
    assert position["stop_level"] == pytest.approx(100.1) and position["target_level"] == pytest.approx(180.1)
    assert "Stoploss moves to cost at +20" in bot.tg.last()


def test_typed_strike_is_not_taken_as_the_pin(tmp_path):
    bot = Bot(tmp_path)
    bot.control.update({"pin": "4321", "unlock_minutes": 1})
    bot.scalper.arm("paper")
    bot.say("/buy nifty pe")
    bot.say("4321")                                                           # asked first
    bot.tap("08 Dec")
    bot.clock.advance(61)                                                     # the unlock runs out meanwhile
    bot.say("24500")                                                          # five digits: a strike here
    assert not any(m == "deleteMessage" and a["message_id"] == bot.update_id for m, a in bot.tg.calls)
    assert "How many lots" in bot.tg.last()
    bot.say("2")
    bot.say("now")
    bot.say("₹1500")
    bot.say("none")
    bot.say("off")
    assert "BUY 2 lots (130) NIFTY26D0824500PE" in bot.tg.last() and "₹1,500 on the trade" in bot.tg.last()
    bot.tap("Yes, buy")
    assert "Nothing was sent. 🔒 Send your PIN first" in bot.tg.last()
    assert bot.scalper.view("paper")["positions"] == []
    bot.say("4321")                                                           # now it is the PIN
    assert "Unlocked" in bot.tg.texts()[-2]
    assert "BUY 2 lots (130) NIFTY26D0824500PE" in bot.tg.last()            # same order, no steps again
    bot.tap("Yes, buy")
    assert bot.scalper.view("paper")["positions"][0]["quantity"] == 130


def test_buy_asks_the_pin_before_the_first_step(tmp_path):
    bot = Bot(tmp_path)
    bot.control.update({"pin": "4321"})
    bot.scalper.arm("paper")
    bot.say("🟢 Buy")
    assert "Send your PIN first" in bot.tg.last() and not bot.tg.buttons()
    bot.say("4321")
    assert "which index?" in bot.tg.last()
    bot.tap("NIFTY")
    bot.tap("CE")
    bot.tap("08 Dec")
    bot.tap("24500 ATM")
    bot.tap("1")
    bot.tap("Buy now")
    bot.tap("20 pts")
    bot.tap("No target")
    bot.tap("Off")
    bot.tap("Yes, buy")                                                       # still unlocked: no PIN again
    assert bot.scalper.view("paper")["positions"][0]["quantity"] == 65


def test_one_line_buy_waits_for_the_pin_and_a_new_command_drops_it(tmp_path):
    bot = Bot(tmp_path)
    bot.control.update({"pin": "4321"})
    bot.scalper.arm("paper")
    bot.say("/buy nifty 24500 ce 1 sl 20 tgt 60 cost 15")
    assert "Send your PIN first" in bot.tg.last()
    bot.say("4321")
    assert "BUY 1 lot (65) NIFTY26D0824500CE" in bot.tg.last()
    bot.say("/lock")
    bot.say("/buy nifty 24500 ce 1 sl 20")
    bot.say("📊 P&L")                                                         # something else: the buy is dropped
    bot.say("4321")
    assert "Unlocked" in bot.tg.last()


def test_kept_order_expires_and_five_wrong_pins_drop_it(tmp_path):
    bot = Bot(tmp_path)
    bot.control.update({"pin": "4321"})
    bot.scalper.arm("paper")
    bot.say("/buy nifty 24500 ce 1 sl 20")
    bot.clock.advance(181)
    bot.say("4321")
    assert "Unlocked" in bot.tg.last()                                        # too late: nothing comes back
    bot.say("/lock")
    bot.say("/buy nifty 24500 ce 1 sl 20")
    for _ in range(5):
        bot.say("0000")
    assert "locked for 30 min" in bot.tg.last()
    bot.say("/buy nifty 24500 ce 1 sl 20")
    assert "Too many wrong PINs" in bot.tg.last()


def test_one_line_buy_and_bad_strike(tmp_path):
    bot = Bot(tmp_path)
    bot.scalper.arm("paper")
    bot.say("/buy nifty 26000 ce 1 sl 20")
    assert "has no 26000 CE" in bot.tg.last()
    bot.say("/buy nifty 24500 ce 1 sl 20 tgt 60 cost 15")
    assert "BUY 1 lot (65) NIFTY26D0824500CE" in bot.tg.last()
    bot.tap("Yes, buy")
    assert bot.scalper.view("paper")["positions"][0]["to_cost"] == 15


def test_stoploss_moves_to_cost_by_itself_once(tmp_path):
    bot = Bot(tmp_path)
    bot.scalper.arm("paper")
    bot.scalper.order(buy_ce(stop={"unit": "points", "value": 20}, to_cost=20))
    bot.stream.set(CE, 135.0, 134.9, 135.1)
    bot.scalper._check_positions()
    assert bot.scalper.view("paper")["positions"][0]["stop"]["unit"] == "points"   # +15: not yet
    bot.stream.set(CE, 141.0, 140.9, 141.1)
    bot.scalper._check_positions()
    position = bot.scalper.view("paper")["positions"][0]
    assert position["stop"]["unit"] == "premium" and 120.1 < position["stop_level"] < 121.5
    assert position["to_cost_done"]
    assert any("moved to cost" in title for title, _, _ in bot.desk.notifier.sent)
    bot.stream.set(CE, 121.0, 120.9, 121.1)
    bot.scalper._check_positions()
    assert bot.scalper.view("paper")["positions"] == []                       # the cost stop closed it


def test_change_stoploss_and_target_from_positions(tmp_path):
    bot = Bot(tmp_path)
    bot.scalper.arm("paper")
    bot.scalper.order(buy_ce(stop={"unit": "premium", "value": 20}, target={"unit": "premium", "value": 60}))
    bot.say("/positions")
    assert "Pro Scalper: stoploss ₹100.10 · target ₹180.10" in bot.tg.last()
    bot.tap("Change stoploss")
    bot.say("125")
    assert "would be hit at once" in bot.tg.last()
    bot.say("/positions")
    bot.tap("Change stoploss")
    bot.say("110.5")
    assert "stoploss now ₹110.50" in bot.tg.last()
    bot.say("/positions")
    bot.tap("Change target")
    bot.say("none")
    position = bot.scalper.view("paper")["positions"][0]
    assert position["stop_level"] == 110.5 and position["target"] is None


def test_buy_when_the_premium_reaches_a_price(tmp_path):
    bot = Bot(tmp_path)
    bot.scalper.arm("paper")
    bot.say("🟢 Buy")
    bot.tap("NIFTY")
    bot.tap("CE")
    bot.tap("08 Dec")
    bot.tap("24500 ATM")
    bot.tap("1")
    assert "Buy now, or wait for a premium price?" in bot.tg.last()
    bot.say("135")
    bot.tap("20 pts")
    bot.tap("No target")
    bot.tap("Off")
    text = bot.tg.last()
    assert "WAIT, then buy when the premium goes above ₹135" in text and "about ₹115" in text
    bot.tap("Yes, buy")
    assert "⏳ Waiting: buys NIFTY26D0824500CE when the premium goes above ₹135" in bot.tg.last()
    bot.scalper.step()
    assert bot.scalper.view("paper")["positions"] == []                        # not there yet
    bot.stream.set(CE, 135.5, 135.4, 135.6)
    bot.scalper.step()
    [position] = bot.scalper.view("paper")["positions"]
    assert position["quantity"] == 65 and position["avg"] == 135.6
    assert position["stop_level"] == pytest.approx(115.6)
    assert bot.scalper.view("paper")["triggers"][0]["state"] == "fired"


def test_one_line_below_entry_is_listed_and_cancelled(tmp_path):
    bot = Bot(tmp_path)
    bot.scalper.arm("paper")
    bot.say("/buy nifty 24500 ce 1 above 110 sl 20 tgt 40 cost off")
    assert "already above ₹110" in bot.tg.last()
    bot.say("/buy nifty 24500 ce 1 below 100 sl 20 tgt 40 cost off")
    assert "comes down to" not in bot.tg.last() and "goes down to ₹100" in bot.tg.last()
    bot.tap("Yes, buy")
    assert "comes down to ₹100" in bot.tg.last()
    bot.say("📋 Positions")
    assert "⏳ Waiting: buy 1 lot NIFTY26D0824500CE when the premium is below ₹100" in bot.tg.last()
    bot.tap("Cancel waiting")
    assert "Cancelled the waiting buy" in bot.tg.last()
    bot.stream.set(CE, 99.0, 98.9, 99.1)
    bot.scalper.step()
    assert bot.scalper.view("paper")["positions"] == []
