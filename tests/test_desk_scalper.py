"""Pro Scalper: paper fills at the bid/ask, stoploss and target in index points / premium / rupees, entry triggers on
the index, live working orders (fill, reprice, cancel), the exchange safety stoploss turned into the exit, the safety
stoploss filling on its own, the daily loss lock, the pause after losses, freeze splits and the arming rules."""

import copy
from datetime import datetime

import pytest

import tradingagents.dataflows.config as config_module
from desk import market
from desk.broker import Desk, OrderRejected, PaperBook
from desk.kite import KiteError
from desk.scalper import ARM_PHRASE, Scalper, ScalperError, bias_of
from desk.settings import Settings

pytestmark = pytest.mark.unit

EXPIRY = "2026-12-08"
SPOT_KEY = "NSE:NIFTY 50"


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("BHARAT_DESK_HOME", str(tmp_path / "desk"))
    saved = copy.deepcopy(config_module._config)
    config_module.set_config({"default_exchange": "NSE"})
    yield
    config_module._config = saved


class Clock:
    def __init__(self, text="2026-12-01 10:00"):
        self.now = datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=market.IST)
        self.epoch = 1_000_000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        from datetime import timedelta

        self.now += timedelta(seconds=seconds)
        self.epoch += seconds


class FakeStream:
    """Prices the test sets, as Kite's stream would give them."""

    def __init__(self):
        self.ticks, self.live = {}, True
        self.tick_hooks, self.order_hooks = [], []

    def set(self, key, ltp, bid=None, ask=None):
        self.ticks[key] = {"ltp": ltp, "bid": bid, "ask": ask}

    def latest(self, key, max_age=5):
        return dict(self.ticks[key]) if self.live and key in self.ticks else None

    def price(self, key, max_age=5):
        tick = self.latest(key)
        return tick["ltp"] if tick else None

    def status(self):
        return {"state": "live" if self.live else "off", "reason": "" if self.live else "stream is off"}

    def on_tick(self, hook):
        self.tick_hooks.append(hook)

    def on_order(self, hook):
        self.order_hooks.append(hook)

    def listen(self, keys):
        class L:
            def set_keys(self, keys):
                pass

        return L()


def contract(strike, kind, symbol=None):
    return {"exchange": "NFO", "tradingsymbol": symbol or f"NIFTY26D08{int(strike)}{kind}", "underlying": "NIFTY",
            "strike": float(strike), "type": kind, "expiry": EXPIRY, "lot_size": 65, "tick_size": 0.05}


class FakeDerivatives:
    def __init__(self):
        self.rows = [contract(k, t) for k in range(24000, 25050, 50) for t in ("CE", "PE")]
        self.fut = {"exchange": "NFO", "tradingsymbol": "NIFTY26DECFUT", "underlying": "NIFTY", "strike": None,
                    "type": "FUT", "expiry": "2026-12-29", "lot_size": 65, "tick_size": 0.1}
        self.by = {(c["exchange"], c["tradingsymbol"]): c for c in [*self.rows, self.fut]}

    def contracts(self, name):
        return list(self.rows) if name == "NIFTY" else []

    def futures(self):
        return [self.fut]

    def contract(self, exchange, symbol):
        return self.by.get((exchange, symbol))

    def underlyings(self):
        return [{"name": "NIFTY", "exchange": "NFO", "lot_size": 65, "expiries": [EXPIRY]}]

    def view(self):
        return {"stocks": [], "fetched": "2026-12-01"}


class FakeKite:
    def __init__(self):
        self.connected, self.can_trade = True, True
        self.tools = dict.fromkeys(("place_order", "get_ltp", "get_orders", "cancel_order", "modify_order",
                                    "get_positions"))
        self.orders_list, self.calls = [], []
        self.refuse = None

    def ltp(self, instruments):
        return {}

    def place_order(self, args):
        if self.refuse:
            raise KiteError(self.refuse)
        order_id = f"O{len(self.orders_list) + 1}"
        self.orders_list.append({"order_id": order_id, "status": "TRIGGER PENDING" if args.get("order_type") == "SL"
                                 else "OPEN", "filled_quantity": 0, "average_price": 0, **args})
        return {"order_id": order_id}

    def orders(self):
        return [dict(o) for o in self.orders_list]

    def order(self, order_id):
        return next(o for o in self.orders_list if o["order_id"] == order_id)

    def fill(self, order_id, price, quantity=None):
        row = self.order(order_id)
        row.update(status="COMPLETE", filled_quantity=quantity or int(row["quantity"]), average_price=price)
        return {"order_id": order_id, "status": "COMPLETE", "filled_quantity": row["filled_quantity"],
                "average_price": price}

    def modify_order(self, order_id, variety="regular", **changes):
        row = self.order(order_id)
        if row["status"] not in ("OPEN", "TRIGGER PENDING"):
            raise KiteError("order is not open")
        self.calls.append(("modify", order_id, changes))
        row.update(changes)
        if changes.get("order_type") == "LIMIT":
            row["status"] = "OPEN"

    def cancel_order(self, order_id, variety="regular"):
        self.calls.append(("cancel", order_id))
        self.order(order_id)["status"] = "CANCELLED"

    def positions(self):
        net = {}
        for o in self.orders_list:
            if o["status"] == "COMPLETE":
                key = (o["exchange"], o["tradingsymbol"], o["product"])
                net[key] = net.get(key, 0) + int(o["filled_quantity"]) * (1 if o["transaction_type"] == "BUY" else -1)
        return [{"exchange": e, "tradingsymbol": t, "product": p, "quantity": q} for (e, t, p), q in net.items()]


class Notes:
    def __init__(self):
        self.sent = []

    def notify(self, title, text="", level="info"):
        self.sent.append((title, text, level))


def make(tmp_path, **settings):
    clock = Clock()
    cfg = Settings(tmp_path / "settings.json")
    cfg.update({"live_enabled": True, "max_order_value": 5_000_000, "max_orders_per_day": 200, **settings})
    kite, stream, derivatives = FakeKite(), FakeStream(), FakeDerivatives()
    desk = Desk(cfg, kite, PaperBook(1_000_000, tmp_path / "paper.json"), tmp_path / "orders.jsonl",
                price_lookup=lambda s: None, now=clock)
    desk.notifier = Notes()
    desk.contract_lookup = derivatives.contract
    desk.live_price = stream.price
    stream.set(SPOT_KEY, 24510.0)
    stream.set("NFO:NIFTY26D0824500CE", 120.0, 119.9, 120.1)
    stream.set("NFO:NIFTY26D0824500PE", 100.0, 99.9, 100.1)
    scalper = Scalper(desk, derivatives, stream, path=tmp_path / "scalper.json", clock=lambda: clock.epoch,
                      monotonic=lambda: clock.epoch)
    scalper.set_prefs({"daily_loss_limit": 5000})
    return scalper, desk, kite, stream, clock


def buy_ce(mode="paper", lots=1, **extra):
    return {"mode": mode, "kind": "ce", "key": "NFO:NIFTY26D0824500CE", "action": "buy", "lots": lots,
            "spot_key": SPOT_KEY, **extra}


# -- the chain and strikes -------------------------------------------------------------------------------------

def test_chain_centres_on_atm_and_strike_offsets_go_out_of_the_money(tmp_path):
    scalper, *_ = make(tmp_path)
    chain = scalper.chain("NIFTY", around=3)
    assert chain["atm"] == 24500 and chain["step"] == 50 and chain["expiry"] == EXPIRY
    assert [r["strike"] for r in chain["rows"]] == [24350, 24400, 24450, 24500, 24550, 24600, 24650]
    assert chain["rows"][3]["ce"]["key"] == "NFO:NIFTY26D0824500CE" and chain["freeze"] == 1800
    # Time to expiry for the likely-premium estimate: trading sessions after today (Tue 1 Dec -> Tue 8 Dec).
    assert chain["sessions_left"] == 5 and chain["today_trading"] is True
    market.set_holidays(["2026-12-04"])
    try:
        assert scalper.chain("NIFTY")["sessions_left"] == 4
    finally:
        market.set_holidays([])
    assert scalper.strike_for("NIFTY", "ce", EXPIRY, 2)["strike"] == 24600       # OTM call: higher
    assert scalper.strike_for("NIFTY", "pe", EXPIRY, 2)["strike"] == 24400       # OTM put: lower
    assert scalper.strike_for("NIFTY", "pe", EXPIRY, -1)["strike"] == 24550      # ITM put: higher


def test_bias():
    assert bias_of("ce", "long") == "up" and bias_of("pe", "long") == "down"
    assert bias_of("ce", "short") == "down" and bias_of("fut", "short") == "down"


# -- arming ------------------------------------------------------------------------------------------------------

def test_orders_need_arming_and_live_needs_phrase_limit_and_stream(tmp_path):
    scalper, desk, kite, stream, clock = make(tmp_path)
    with pytest.raises(OrderRejected, match="Arm Pro Scalper"):
        scalper.order(buy_ce())
    with pytest.raises(ScalperError, match="exactly"):
        scalper.arm("live", "arm")
    scalper.set_prefs({"daily_loss_limit": 0})
    with pytest.raises(ScalperError, match="daily loss limit"):
        scalper.arm("live", ARM_PHRASE)
    scalper.set_prefs({"daily_loss_limit": 3000})
    stream.live = False
    with pytest.raises(ScalperError, match="live price stream"):
        scalper.arm("live", ARM_PHRASE)
    stream.live = True
    assert scalper.arm("live", ARM_PHRASE.lower())["armed"] is True
    clock.advance(86400)
    assert scalper.armed("live") is False                                       # once a day


# -- paper -------------------------------------------------------------------------------------------------------

def test_paper_buy_fills_at_the_ask_and_stoploss_in_index_points_exits_at_the_bid(tmp_path):
    scalper, desk, kite, stream, clock = make(tmp_path)
    scalper.arm("paper")
    out = scalper.order(buy_ce(stop={"unit": "points", "value": 20}, target={"unit": "points", "value": 40}))
    position = out["position"]
    assert position["avg"] == 120.1 and position["quantity"] == 65
    assert position["stop_level"] == 24490.0 and position["target_level"] == 24550.0
    assert desk.paper.quantity("NFO:NIFTY26D0824500CE") == 65
    stream.set(SPOT_KEY, 24495.0)
    scalper.step()
    assert scalper.state["positions"]                                          # not yet
    stream.set(SPOT_KEY, 24489.0)
    stream.set("NFO:NIFTY26D0824500CE", 112.0, 111.9, 112.1)
    scalper.step()
    assert not scalper.state["positions"]
    closed = scalper.state["closed"][-1]
    assert closed["exit_price"] == 111.9 and "stoploss 24,490.00 on NIFTY 50" in closed["exit_reason"]
    assert closed["pnl"] < (111.9 - 120.1) * 65                                 # charges taken off
    assert desk.paper.quantity("NFO:NIFTY26D0824500CE") == 0
    stats = scalper.view("paper")["stats"]
    assert stats["trades"] == 1 and stats["losses"] == 1


def test_pe_buy_points_stop_sits_above_the_index(tmp_path):
    scalper, *_ = make(tmp_path)
    scalper.arm("paper")
    p = scalper.order({**buy_ce(stop={"unit": "points", "value": 30}), "kind": "pe",
                       "key": "NFO:NIFTY26D0824500PE"})["position"]
    assert p["bias"] == "down" and p["stop_level"] == 24540.0


def test_premium_and_rupee_targets(tmp_path):
    scalper, desk, kite, stream, clock = make(tmp_path)
    scalper.arm("paper")
    scalper.order(buy_ce(target={"unit": "premium", "value": 10}))
    scalper.order(buy_ce(target={"unit": "rupees", "value": 300}))
    stream.set("NFO:NIFTY26D0824500CE", 125.0, 124.9, 125.1)                  # +4.8 a share = +312 on a lot
    scalper.step()
    assert len(scalper.state["positions"]) == 1 and scalper.state["positions"][0]["target"]["unit"] == "premium"
    stream.set("NFO:NIFTY26D0824500CE", 130.2, 130.15, 130.25)
    scalper.step()
    assert not scalper.state["positions"]


def test_paper_safety_stop_watches_the_premium(tmp_path):
    scalper, desk, kite, stream, clock = make(tmp_path)
    scalper.arm("paper")
    p = scalper.order(buy_ce())["position"]
    assert p["safety"] == 84.05                                                 # 30% below 120.10
    stream.set("NFO:NIFTY26D0824500CE", 84.0, 83.9, 84.1)
    scalper.step()
    assert "safety stoploss" in scalper.state["closed"][-1]["exit_reason"]


def test_premium_price_levels_set_the_premium_and_ignore_the_index(tmp_path):
    scalper, desk, kite, stream, clock = make(tmp_path)
    scalper.arm("paper")
    p = scalper.order(buy_ce(stop={"unit": "price", "value": 100}, target={"unit": "price", "value": 150}))["position"]
    assert p["stop_level"] == 100.0 and p["target_level"] == 150.0
    assert p["stop"] == {"unit": "premium", "value": 20.1} and p["target"]["unit"] == "premium"
    stream.set(SPOT_KEY, 24300.0)                                               # the index falls far: no exit
    stream.set("NFO:NIFTY26D0824500CE", 101.0, 100.9, 101.1)
    scalper.step()
    assert scalper.state["positions"]
    stream.set("NFO:NIFTY26D0824500CE", 150.0, 149.95, 150.05)
    scalper.step()
    assert "target 150.00 on the premium" in scalper.state["closed"][-1]["exit_reason"]


def test_premium_price_on_the_wrong_side_of_the_ask_is_refused(tmp_path):
    scalper, *_ = make(tmp_path)
    scalper.arm("paper")
    with pytest.raises(OrderRejected, match="Stoploss 125.00 must be below the ask 120.10"):
        scalper.order(buy_ce(stop={"unit": "price", "value": 125}))
    with pytest.raises(OrderRejected, match="Target 110.00 must be above the ask"):
        scalper.order(buy_ce(target={"unit": "price", "value": 110}))
    with pytest.raises(OrderRejected, match="must be above the bid"):
        scalper.order({**buy_ce(stop={"unit": "price", "value": 110}), "action": "sell"})
    assert not scalper.state["positions"]


def test_premium_price_cannot_go_on_a_trigger(tmp_path):
    scalper, *_ = make(tmp_path)
    scalper.arm("paper")
    with pytest.raises(ScalperError, match="can't be used on a trigger"):
        scalper.add_trigger({**buy_ce(stop={"unit": "price", "value": 100}), "level": 24600, "direction": "above",
                             "strike_mode": "fixed"})


def test_edit_moves_index_levels_to_the_premium(tmp_path):
    scalper, desk, kite, stream, clock = make(tmp_path)
    scalper.arm("paper")
    p = scalper.order(buy_ce(stop={"unit": "points", "value": 20}, target={"unit": "points", "value": 40}))["position"]
    with pytest.raises(ScalperError, match="would be hit at once"):
        scalper.set_premium_levels(p["id"], {"stop": 121, "target": 150})
    with pytest.raises(ScalperError, match="would be hit at once"):
        scalper.set_premium_levels(p["id"], {"stop": 100, "target": 119})
    out = scalper.set_premium_levels(p["id"], {"stop": "100", "target": "150"})["position"]
    assert out["stop"]["unit"] == out["target"]["unit"] == "premium"
    assert out["stop_level"] == 100.0 and out["target_level"] == 150.0
    stream.set(SPOT_KEY, 24400.0)                                               # past the old index stop
    scalper.step()
    assert scalper.state["positions"]
    out = scalper.set_premium_levels(p["id"], {"stop": "100", "target": ""})["position"]
    assert out["target"] is None and out["target_level"] is None


def test_wide_premium_stop_keeps_the_paper_safety_beyond_it(tmp_path):
    scalper, desk, kite, stream, clock = make(tmp_path)
    scalper.arm("paper")
    p = scalper.order(buy_ce(stop={"unit": "price", "value": 70}))["position"]
    assert p["safety"] < 70                                                     # not 84.05: beyond your stoploss
    stream.set("NFO:NIFTY26D0824500CE", 80.0, 79.9, 80.1)
    scalper.step()
    assert scalper.state["positions"]
    q = scalper.order(buy_ce())["position"]
    assert q["safety"] == 56.05                                                 # 30% below 80.10
    scalper.set_premium_levels(q["id"], {"stop": 50})
    assert scalper.state["positions"][-1]["safety"]["trigger"] < 50


def test_lot_limits_spread_cap_and_premium_cap(tmp_path):
    scalper, desk, kite, stream, clock = make(tmp_path)
    scalper.arm("paper")
    with pytest.raises(OrderRejected, match="above your limit of 2"):
        scalper.order(buy_ce(lots=3))
    scalper.order(buy_ce(lots=2))
    scalper.order(buy_ce(lots=2))
    with pytest.raises(OrderRejected, match="open lots"):
        scalper.order(buy_ce(lots=1))
    scalper.exit_all("paper")
    scalper.set_prefs({"max_spread_pct": 0.1})
    stream.set("NFO:NIFTY26D0824500CE", 120.0, 119.0, 121.0)
    with pytest.raises(ScalperError, match="spread"):
        scalper.order(buy_ce())
    scalper.set_prefs({"max_spread_pct": 0})
    with pytest.raises(OrderRejected, match="most-I'll-pay"):
        scalper.order(buy_ce(max_premium=110))


def test_daily_loss_limit_locks_and_exits(tmp_path):
    scalper, desk, kite, stream, clock = make(tmp_path)
    scalper.set_prefs({"daily_loss_limit": 1000})
    scalper.arm("paper")
    scalper.order(buy_ce(lots=2))
    stream.set("NFO:NIFTY26D0824500CE", 110.0, 109.9, 110.1)                  # about -1,315 open
    scalper.step()
    view = scalper.view("paper")
    assert view["locked"] and not view["positions"]
    with pytest.raises(OrderRejected, match="daily loss limit"):
        scalper.order(buy_ce())


def test_pause_after_losing_streak(tmp_path):
    scalper, desk, kite, stream, clock = make(tmp_path)
    scalper.set_prefs({"pause_after_losses": 2, "pause_minutes": 5, "daily_loss_limit": 100000})
    scalper.arm("paper")
    for _ in range(2):
        p = scalper.order(buy_ce())["position"]
        scalper.exit(p["id"])                                                   # exit at the bid: a small loss
    with pytest.raises(OrderRejected, match="Paused"):
        scalper.order(buy_ce())
    clock.advance(301)
    scalper.order(buy_ce())


def test_reverse_paper_ce_to_pe(tmp_path):
    scalper, *_ = make(tmp_path)
    scalper.arm("paper")
    p = scalper.order(buy_ce())["position"]
    out = scalper.reverse(p["id"], {})
    assert out["position"]["kind"] == "pe" and out["position"]["key"] == "NFO:NIFTY26D0824500PE"
    assert [x["kind"] for x in scalper.state["positions"]] == ["pe"]


def test_flip_preview_changes_nothing(tmp_path):
    scalper, *_ = make(tmp_path)
    scalper.arm("paper")
    p = scalper.order(buy_ce(lots=2))["position"]
    plan = scalper.reverse(p["id"], {"preview": True})["plan"]
    assert plan["close"]["tradingsymbol"] == "NIFTY26D0824500CE" and plan["open"]["action"] == "buy"
    assert plan["open"]["tradingsymbol"] == "NIFTY26D0824500PE" and plan["open"]["lots"] == 2
    assert plan["open"]["price"] == 100.1 and plan["blocks"] == []
    assert [x["kind"] for x in scalper.state["positions"]] == ["ce"]


def test_flip_refused_up_front_leaves_the_trade_open(tmp_path):
    scalper, *_ = make(tmp_path)
    scalper.set_prefs({"max_trades_per_day": 1})
    scalper.arm("paper")
    p = scalper.order(buy_ce())["position"]
    with pytest.raises(OrderRejected, match="Not flipped: NIFTY26D0824500CE stays open.*1 trades today"):
        scalper.reverse(p["id"], {})
    [still] = scalper.state["positions"]
    assert still["id"] == p["id"] and still["state"] == "open" and not scalper.state["closed"]


def test_flip_ignores_a_picked_strike_of_another_index(tmp_path):
    scalper, *_ = make(tmp_path)
    scalper.arm("paper")
    p = scalper.order(buy_ce())["position"]
    plan = scalper.reverse(p["id"], {"key": "NFO:NIFTY26D0824400PE", "preview": True})["plan"]
    assert plan["open"]["tradingsymbol"] == "NIFTY26D0824400PE"                 # the picked PE, same index
    plan = scalper.reverse(p["id"], {"key": "NFO:BANKNIFTY26D0852000PE", "preview": True})["plan"]
    assert plan["open"]["tradingsymbol"] == "NIFTY26D0824500PE"                 # unknown/other index: ATM


def test_flip_frees_the_lots_it_closes(tmp_path):
    scalper, *_ = make(tmp_path)
    scalper.set_prefs({"max_open_lots": 2})
    scalper.arm("paper")
    p = scalper.order(buy_ce(lots=2))["position"]
    assert scalper.reverse(p["id"], {})["position"]["lots"] == 2


def test_flip_refused_when_closing_at_a_loss_would_start_the_pause(tmp_path):
    scalper, desk, kite, stream, clock = make(tmp_path)
    scalper.set_prefs({"pause_after_losses": 1})
    scalper.arm("paper")
    p = scalper.order(buy_ce())["position"]
    stream.set("NFO:NIFTY26D0824500CE", 110.0, 109.9, 110.1)
    with pytest.raises(OrderRejected, match="starts your"):
        scalper.reverse(p["id"], {})
    assert scalper.state["positions"][0]["state"] == "open"


def test_freeze_split(tmp_path):
    scalper, desk, *_ = make(tmp_path)
    scalper.set_prefs({"max_lots_per_order": 40, "max_open_lots": 100})
    scalper.arm("paper")
    scalper.order(buy_ce(lots=30))                                              # 1,950 > 1,800 freeze
    assert scalper.state["positions"][0]["quantity"] == 1950
    assert desk.paper.quantity("NFO:NIFTY26D0824500CE") == 1950
    assert scalper._parts(scalper.state["positions"][0], 1950) == [1755, 195]


# -- triggers ----------------------------------------------------------------------------------------------------

def test_trigger_fires_once_on_touch_and_buys_atm(tmp_path):
    scalper, desk, kite, stream, clock = make(tmp_path)
    scalper.arm("paper")
    with pytest.raises(ScalperError, match="already above"):
        scalper.add_trigger({"mode": "paper", "direction": "above", "level": 24500, "kind": "ce",
                             "strike_mode": "atm", "underlying": "NIFTY", "expiry": EXPIRY, "lots": 1})
    scalper.add_trigger({"mode": "paper", "direction": "above", "level": 24550, "kind": "ce", "strike_mode": "atm",
                         "underlying": "NIFTY", "expiry": EXPIRY, "lots": 1,
                         "stop": {"unit": "points", "value": 25}})
    scalper.step()
    assert not scalper.state["positions"]
    stream.set(SPOT_KEY, 24552.0)
    stream.set("NFO:NIFTY26D0824550CE", 98.0, 97.9, 98.1)
    scalper.step()
    [p] = scalper.state["positions"]
    assert p["key"] == "NFO:NIFTY26D0824550CE" and p["avg"] == 98.1 and p["stop_level"] == 24527.0
    assert scalper.state["triggers"][0]["state"] == "fired"
    scalper.step()
    assert len(scalper.state["positions"]) == 1


def test_trigger_on_one_minute_close(tmp_path):
    scalper, desk, kite, stream, clock = make(tmp_path)
    scalper.arm("paper")
    scalper.add_trigger({**buy_ce(), "direction": "below", "level": 24480, "strike_mode": "fixed",
                         "confirm": "close1m"})
    stream.set(SPOT_KEY, 24470.0)
    scalper.step()                                                              # touched, the minute is not over
    stream.set(SPOT_KEY, 24490.0)
    scalper.step()
    clock.advance(61)
    scalper.step()                                                              # that minute closed at 24,490: no
    assert scalper.state["triggers"][0]["state"] == "waiting"
    stream.set(SPOT_KEY, 24475.0)
    scalper.step()
    clock.advance(60)
    scalper.step()
    assert scalper.state["triggers"][0]["state"] == "fired"


def test_skipped_trigger_says_why(tmp_path):
    scalper, desk, kite, stream, clock = make(tmp_path)
    scalper.arm("paper")
    scalper.add_trigger({**buy_ce(max_premium=100), "direction": "above", "level": 24520, "strike_mode": "fixed"})
    stream.set(SPOT_KEY, 24521.0)
    scalper.step()
    trigger = scalper.state["triggers"][0]
    assert trigger["state"] == "skipped" and "most-I'll-pay" in trigger["note"]
    assert desk.notifier.sent[-1][2] == "bad"


# -- live --------------------------------------------------------------------------------------------------------

def live_ready(tmp_path, **prefs):
    scalper, desk, kite, stream, clock = make(tmp_path)
    scalper.set_prefs({"daily_loss_limit": 5000, **prefs})
    scalper.arm("live", ARM_PHRASE)
    return scalper, desk, kite, stream, clock


def test_live_entry_fills_then_safety_stop_is_placed_and_exit_modifies_it(tmp_path):
    scalper, desk, kite, stream, clock = live_ready(tmp_path)
    out = scalper.order(buy_ce(mode="live", stop={"unit": "points", "value": 20}))
    assert out["working"]["price"] == 120.2                                     # ask + 2 ticks
    entry = kite.orders_list[0]
    assert entry["order_type"] == "LIMIT" and entry["transaction_type"] == "BUY" and entry["product"] == "MIS"
    scalper._on_order(kite.fill("O1", 120.15))
    scalper.step()
    [p] = scalper.state["positions"]
    assert p["avg"] == 120.15 and p["state"] == "open"
    safety = kite.orders_list[1]
    assert safety["order_type"] == "SL" and safety["transaction_type"] == "SELL"
    assert safety["trigger_price"] == 84.1 and safety["price"] == 79.85
    # the index stop hits: the safety order itself becomes the exit, no second sell
    stream.set(SPOT_KEY, 24489.0)
    stream.set("NFO:NIFTY26D0824500CE", 110.0, 109.9, 110.1)
    scalper.step()
    assert len(kite.orders_list) == 2
    assert kite.calls[-1][0] == "modify" and kite.calls[-1][1] == "O2"
    assert kite.calls[-1][2]["order_type"] == "LIMIT" and kite.calls[-1][2]["price"] == 109.8
    scalper._on_order(kite.fill("O2", 109.85))
    scalper.step()
    assert not scalper.state["positions"] and scalper.state["closed"][-1]["exit_price"] == 109.85


def test_live_safety_stop_moves_beyond_a_wider_premium_stoploss(tmp_path):
    scalper, desk, kite, stream, clock = live_ready(tmp_path)
    scalper.order(buy_ce(mode="live"))
    scalper._on_order(kite.fill("O1", 120.15))
    scalper.step()
    [p] = scalper.state["positions"]
    assert p["safety"]["trigger"] == 84.1
    scalper.set_premium_levels(p["id"], {"stop": 70, "target": 150})
    assert kite.calls[-1][0] == "modify" and kite.calls[-1][1] == "O2"
    assert kite.calls[-1][2]["order_type"] == "SL" and kite.calls[-1][2]["trigger_price"] < 70
    assert p["safety"]["trigger"] == kite.calls[-1][2]["trigger_price"]


def test_live_entry_is_repriced_then_cancelled(tmp_path):
    scalper, desk, kite, stream, clock = live_ready(tmp_path, reprice_ms=1000, reprice_times=2)
    scalper.order(buy_ce(mode="live"))
    stream.set("NFO:NIFTY26D0824500CE", 121.0, 120.9, 121.1)
    clock.advance(1.1)
    scalper.step()
    assert kite.calls[-1] == ("modify", "O1", {"order_type": "LIMIT", "quantity": 65, "price": 121.2})
    clock.advance(1.1)
    scalper.step()
    clock.advance(1.1)
    scalper.step()
    assert kite.calls[-1] == ("cancel", "O1")
    clock.advance(1.1)                                                          # the order book is read again
    scalper.step()
    assert not scalper.state["working"] and not scalper.state["positions"]
    assert "not bought" in desk.notifier.sent[-1][0]


def test_live_safety_stop_filling_alone_closes_the_trade(tmp_path):
    scalper, desk, kite, stream, clock = live_ready(tmp_path)
    scalper.order(buy_ce(mode="live"))
    scalper._on_order(kite.fill("O1", 120.1))
    scalper.step()
    scalper._on_order(kite.fill("O2", 84.0))
    scalper.step()
    assert not scalper.state["positions"]
    assert "safety stoploss" in scalper.state["closed"][-1]["exit_reason"]


def test_live_reverse_waits_for_the_exit(tmp_path):
    scalper, desk, kite, stream, clock = live_ready(tmp_path)
    scalper.order(buy_ce(mode="live"))
    scalper._on_order(kite.fill("O1", 120.1))
    scalper.step()
    p = scalper.state["positions"][0]
    assert scalper.reverse(p["id"], {})["reverse"] == "after the exit fills"
    assert len(kite.orders_list) == 2                                           # nothing new yet
    scalper._on_order(kite.fill("O2", 119.8))
    scalper.step()
    assert kite.orders_list[-1]["tradingsymbol"] == "NIFTY26D0824500PE"


def test_live_flip_refused_after_the_exit_says_so(tmp_path):
    scalper, desk, kite, stream, clock = live_ready(tmp_path)
    scalper.order(buy_ce(mode="live"))
    scalper._on_order(kite.fill("O1", 120.1))
    scalper.step()
    p = scalper.state["positions"][0]
    scalper.reverse(p["id"], {})
    scalper.set_prefs({"max_trades_per_day": 1})                                # a limit reached while the exit works
    scalper._on_order(kite.fill("O2", 119.8))
    scalper.step()
    assert not scalper.state["positions"] and len(kite.orders_list) == 2
    title, text, level = desk.notifier.sent[-1]
    assert "half done" in title and level == "bad"
    assert "NIFTY26D0824500CE was closed, but the new buy of NIFTY26D0824500PE was refused" in text
    assert "no position" in scalper.state["closed"][-1]["log"][-1]


def test_live_flip_dropped_when_the_exit_does_not_fill(tmp_path):
    scalper, desk, kite, stream, clock = live_ready(tmp_path)
    scalper.order(buy_ce(mode="live"))
    scalper._on_order(kite.fill("O1", 120.1))
    scalper.step()
    p = scalper.state["positions"][0]
    scalper.reverse(p["id"], {})
    row = kite.order("O2")
    row.update(status="CANCELLED", filled_quantity=0, average_price=0)
    scalper._on_order(dict(row))
    scalper.step()
    assert scalper.state["positions"][0]["state"] == "open" and not scalper.state.get("pending_reverse")
    scalper.exit(p["id"])
    scalper._on_order(kite.fill(kite.orders_list[-1]["order_id"], 119.0))
    scalper.step()
    assert not scalper.state["positions"]
    assert all(o["tradingsymbol"] != "NIFTY26D0824500PE" for o in kite.orders_list)


def test_live_orders_pause_when_stream_drops(tmp_path):
    scalper, desk, kite, stream, clock = live_ready(tmp_path)
    stream.live = False
    with pytest.raises(OrderRejected, match="live stream"):
        scalper.order(buy_ce(mode="live"))


def test_live_empty_book_is_not_sent(tmp_path):
    scalper, desk, kite, stream, clock = live_ready(tmp_path)
    stream.set("NFO:NIFTY26D0824500CE", 120.0, None, None)
    with pytest.raises(ScalperError, match="empty order book"):
        scalper.order(buy_ce(mode="live"))
    assert not kite.orders_list


def test_square_off_closes_everything(tmp_path):
    scalper, desk, kite, stream, clock = make(tmp_path)
    scalper.arm("paper")
    scalper.order(buy_ce())
    clock.now = clock.now.replace(hour=15, minute=19)
    scalper.step()
    assert not scalper.state["positions"]
    assert "square-off" in scalper.state["closed"][-1]["exit_reason"]


def test_state_survives_a_restart(tmp_path):
    scalper, desk, kite, stream, clock = make(tmp_path)
    scalper.arm("paper")
    scalper.order(buy_ce())
    again = Scalper(desk, scalper.derivatives, stream, path=tmp_path / "scalper.json",
                    clock=lambda: clock.epoch, monotonic=lambda: clock.epoch)
    assert len(again.state["positions"]) == 1 and again.armed("paper")


def test_prefs_are_checked(tmp_path):
    scalper, *_ = make(tmp_path)
    with pytest.raises(ScalperError):
        scalper.set_prefs({"max_lots_per_order": 0})
    with pytest.raises(ScalperError):
        scalper.set_prefs({"trigger_confirm": "soon"})
    assert scalper.set_prefs({"sell_hotkeys": 1, "unknown": 5})["sell_hotkeys"] is True


# -- the routes --------------------------------------------------------------------------------------------------

def test_routes(tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from desk.server import create_app

    app = create_app(settings=Settings(tmp_path / "s.json"), token="t", fetch=lambda symbol, interval="1d": None)
    with TestClient(app, headers={"X-Desk-Token": "t"}) as client:
        view = client.get("/api/scalper?mode=paper").json()
        assert view["armed"] is False and view["stream"]["state"] == "off"
        assert "Kite Connect" in view["stream"]["reason"]
        assert client.get("/api/scalper?mode=other").status_code == 400
        assert client.post("/api/scalper/arm", json={"mode": "paper"}).json()["armed"] is True
        refused = client.post("/api/scalper/arm", json={"mode": "live", "phrase": ARM_PHRASE})
        assert refused.status_code == 400
        assert client.put("/api/scalper/prefs", json={"daily_loss_limit": 2500}).json()["prefs"][
            "daily_loss_limit"] == 2500
        order = client.post("/api/scalper/order", json=buy_ce())
        assert order.status_code == 400 and "not a contract the desk knows" in order.json()["error"]
        assert client.get("/api/live/status").json()["state"] == "off"
        assert client.get("/api/live/stream").status_code == 400
        assert client.get("/api/live/stream", headers={"X-Desk-Token": "wrong"}).status_code in (401, 403)


def test_moving_a_trigger(tmp_path):
    scalper, desk, kite, stream, clock = make(tmp_path)
    scalper.arm("paper")
    t = scalper.add_trigger({**buy_ce(), "direction": "above", "level": 24550, "strike_mode": "fixed"})["trigger"]
    assert scalper.move_trigger(t["id"], 24600)["trigger"]["level"] == 24600
    with pytest.raises(ScalperError, match="already above"):
        scalper.move_trigger(t["id"], 24500)


def test_exit_works_when_an_fno_algo_is_short_the_same_strike(tmp_path):
    """The paper book nets owners: an algo short 65 + a Pro Scalper buy of 65 shows 0 held. The scalper's exit
    must still go through (it closes its own buy) and leave the algo's short in the book."""
    scalper, desk, kite, stream, clock = make(tmp_path)
    key = "NFO:NIFTY26D0824500CE"
    desk.auto_place({"exchange": "NFO", "tradingsymbol": "NIFTY26D0824500CE", "side": "SELL", "quantity": 65,
                     "product": "NRML", "order_type": "LIMIT", "price": 119.9, "intent": "open"}, "paper", "fno:straddle",
                    allow_short=True, fill_price=119.9)
    algo_short = {key: -65}
    desk.algo_claims = lambda i, s, m: (algo_short.get(i, 0) if s != "fno:straddle" else 0) + scalper.claimed(i, s, m)
    scalper.arm("paper")
    position = scalper.order(buy_ce())["position"]
    assert desk.paper.quantity(key) == 0                                       # netted
    scalper.exit(position["id"])
    assert not scalper.state["positions"] and scalper.state["closed"][-1]["exit_price"] == 119.9
    assert desk.paper.quantity(key) == -65                                     # the algo's short is untouched
    # A plain sell of that strike is still refused: it would write a second option.
    with pytest.raises(OrderRejected, match="write"):
        desk.auto_place({"exchange": "NFO", "tradingsymbol": "NIFTY26D0824500CE", "side": "SELL", "quantity": 65,
                         "product": "MIS", "order_type": "LIMIT", "price": 119.9}, "paper", "manual", fill_price=119.9)


def test_algo_can_close_its_short_while_a_scalper_buy_masks_it(tmp_path):
    scalper, desk, kite, stream, clock = make(tmp_path)
    key = "NFO:NIFTY26D0824500CE"
    desk.auto_place({"exchange": "NFO", "tradingsymbol": "NIFTY26D0824500CE", "side": "SELL", "quantity": 65,
                     "product": "NRML", "order_type": "LIMIT", "price": 119.9, "intent": "open"}, "paper", "fno:straddle",
                    allow_short=True, fill_price=119.9)
    desk.algo_claims = lambda i, s, m: ((-65 if i == key else 0) if s != "fno:straddle" else 0) + scalper.claimed(i, s, m)
    scalper.arm("paper")
    scalper.order(buy_ce())
    desk.auto_place({"exchange": "NFO", "tradingsymbol": "NIFTY26D0824500CE", "side": "BUY", "quantity": 65,
                     "product": "NRML", "order_type": "LIMIT", "price": 120.1, "intent": "close"}, "paper", "fno:straddle",
                    fill_price=120.1)
    assert desk.paper.quantity(key) == 65 and scalper.state["positions"]        # the scalper's buy is what is left
