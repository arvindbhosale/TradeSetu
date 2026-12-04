"""Exits that must not get lost: a refused Pro Scalper exit is tried again (and said once) instead of leaving the
trade "exiting" with nothing watching it, the daily loss limit keeps closing until every trade is out, and a closing
order from an owner (F&O algo, Pro Scalper, chart order) counts only its own position, not other owners' trades
of the same contract, manual and chart orders included."""

import pytest

from desk.broker import OrderRejected
from tests.test_desk_scalper import (  # noqa: F401 - the fixture is autouse
    _isolated,
    buy_ce,
    live_ready,
    make,
)

pytestmark = pytest.mark.unit

KEY = "NFO:NIFTY26D0824500CE"
SELL_OPEN = {"exchange": "NFO", "tradingsymbol": "NIFTY26D0824500CE", "side": "SELL", "quantity": 65,
             "product": "NRML", "order_type": "LIMIT", "price": 119.9, "intent": "open"}
BUY = {"exchange": "NFO", "tradingsymbol": "NIFTY26D0824500CE", "side": "BUY", "quantity": 65,
       "product": "NRML", "order_type": "LIMIT", "price": 120.1}
SELL_GTT = {"exchange": "NFO", "tradingsymbol": "NIFTY26D0824500CE", "side": "SELL", "quantity": 65,
            "product": "NRML", "kind": "single", "trigger": 80, "limit": 79}


def wire(desk, scalper, fno=None):
    """The server's wiring: the F&O algos' claims (here a dict by source) plus Pro Scalper's."""
    fno = fno or {}
    desk.algo_claims = lambda i, s, m: sum(q for src, q in fno.items() if src != s and i == KEY) + scalper.claimed(i, s, m)


# -- Pro Scalper: a refused exit is tried again, never stuck -----------------------------------------------------

def test_live_exit_refused_leaves_the_trade_open_and_retries(tmp_path):
    scalper, desk, kite, stream, clock = live_ready(tmp_path, safety_stop_pct=0)
    scalper.order(buy_ce(mode="live", stop={"unit": "points", "value": 20}))
    scalper._on_order(kite.fill("O1", 120.15))
    scalper.step()
    kite.refuse = "Too many requests"
    stream.set("NSE:NIFTY 50", 24489.0)
    stream.set(KEY, 110.0, 109.9, 110.1)
    scalper.step()
    [p] = scalper.state["positions"]
    assert p["state"] == "open" and not scalper.state["working"]
    alerts = [n for n in desk.notifier.sent if "NOT closed" in n[0]]
    assert len(alerts) == 1 and "keeps trying" in alerts[0][1]
    scalper.step()                                        # inside the wait: not sent again, not said again
    assert len([n for n in desk.notifier.sent if "NOT closed" in n[0]]) == 1
    kite.refuse = None
    clock.advance(3)
    scalper.step()
    assert p["state"] == "exiting" and scalper.state["working"][0]["purpose"] == "exit"
    exit_order = kite.orders_list[-1]
    scalper._on_order(kite.fill(exit_order["order_id"], 109.9))
    scalper.step()
    assert not scalper.state["positions"]


def test_a_trade_left_exiting_with_no_exit_order_is_open_again(tmp_path):
    scalper, desk, kite, stream, clock = live_ready(tmp_path, safety_stop_pct=0)
    scalper.order(buy_ce(mode="live"))
    scalper._on_order(kite.fill("O1", 120.15))
    scalper.step()
    scalper.state["positions"][0]["state"] = "exiting"    # as an older version left it
    scalper.step()
    assert scalper.state["positions"][0]["state"] == "open"
    assert scalper.exit(scalper.state["positions"][0]["id"])["ok"]


def test_loss_limit_exit_refused_is_tried_again_until_out(tmp_path):
    scalper, desk, kite, stream, clock = make(tmp_path)
    scalper.set_prefs({"daily_loss_limit": 1000})
    scalper.arm("paper")
    scalper.order(buy_ce(lots=2))
    real, calls = desk.auto_place, {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OrderRejected(["Could not read your positions to check this order."])
        return real(*args, **kwargs)

    desk.auto_place = flaky
    stream.set(KEY, 110.0, 109.9, 110.1)
    scalper.step()
    assert scalper.view("paper")["locked"] and scalper.state["positions"]
    assert any("NOT closed" in n[0] and "daily loss limit" in n[1] for n in desk.notifier.sent)
    clock.advance(3)
    scalper.step()
    assert not scalper.state["positions"] and scalper.state["closed"][-1]["exit_reason"] == "daily loss limit"


def test_exit_all_reports_what_it_could_not_close(tmp_path):
    scalper, desk, kite, stream, clock = make(tmp_path)
    scalper.arm("paper")
    scalper.order(buy_ce())
    stream.set(KEY, 120.0, None, None)
    stream.ticks.pop(KEY)                                 # no price to exit at
    out = scalper.exit_all("paper")
    assert not out["ok"] and out["exited"] == 0 and "NIFTY26D0824500CE" in out["failed"][0]


# -- owners of the same contract -------------------------------------------------------------------------------

def test_algo_buys_back_its_short_while_you_hold_a_manual_buy_of_that_strike(tmp_path):
    scalper, desk, *_ = make(tmp_path)
    desk.auto_place(SELL_OPEN, "paper", "fno:straddle", allow_short=True, fill_price=119.9)
    wire(desk, scalper, {"fno:straddle": -65})
    desk.auto_place(BUY, "paper", "manual", fill_price=120.1)
    assert desk.paper.quantity(KEY) == 0
    desk.auto_place({**BUY, "intent": "close"}, "paper", "fno:straddle", fill_price=120.1)
    assert desk.paper.quantity(KEY) == 65                                   # your buy is what is left


def test_scalper_exit_goes_through_a_chart_order_short_of_the_same_strike(tmp_path):
    scalper, desk, *_ = make(tmp_path)
    wire(desk, scalper)
    scalper.arm("paper")
    position = scalper.order(buy_ce())["position"]
    desk.auto_place(SELL_OPEN, "paper", "chart:c1", allow_short=True, fill_price=119.9)
    assert desk.paper.quantity(KEY) == 0
    scalper.exit(position["id"])
    assert not scalper.state["positions"] and desk.paper.quantity(KEY) == -65   # the chart short is untouched


def test_chart_order_stoploss_gtt_is_placed_while_an_algo_is_short_that_strike(tmp_path):
    scalper, desk, *_ = make(tmp_path)
    desk.auto_place(SELL_OPEN, "paper", "fno:straddle", allow_short=True, fill_price=119.9)
    wire(desk, scalper, {"fno:straddle": -65})
    desk.auto_place(BUY, "paper", "chart:c1", fill_price=120.1)
    review = desk.gtt_preview(SELL_GTT, "paper", protective=True, source="chart:c1")
    assert review["ok"], review["errors"]
    assert not desk.gtt_preview({**SELL_GTT, "quantity": 130}, "paper", protective=True, source="chart:c1")["ok"]
    # Without an owner the account's net still rules.
    assert not desk.gtt_preview(SELL_GTT, "paper", protective=True)["ok"]


def test_a_buy_made_outside_the_desk_still_blocks_a_short_sale(tmp_path):
    """The algo thinks it is short 65, but the contract was bought back in the Kite app (no fill in the desk's
    ledger): the account holds 0, so the algo's buy would open a long and is refused."""
    scalper, desk, kite, *_ = live_ready(tmp_path)
    wire(desk, scalper, {"fno:straddle": -65})
    with pytest.raises(OrderRejected, match="would open a long"):
        desk.auto_place({**BUY, "intent": "close"}, "live", "fno:straddle")
    # and a manual sell never writes an option, whoever else holds the strike
    with pytest.raises(OrderRejected, match="write"):
        desk.auto_place({**BUY, "side": "SELL", "product": "MIS"}, "paper", "manual", fill_price=119.9)
