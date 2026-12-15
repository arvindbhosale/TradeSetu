"""Option algo entries are checked on one snapshot of bid, ask and last price before any order goes out, paper fills
at the bid or ask, and live entry orders are repriced once and then given up (2 Dec 2026: a sold put logged at an old
last price of 139.75 while its neighbour was at 238.90 hit the maximum loss a minute later)."""

from datetime import timedelta

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("mcp")

from desk import quotecheck
from desk.fnoalgo import arm_phrase
from tests.test_desk_fno_algos import CONDOR, NEAR, Clock, Market, StubKite, journal, setup, symbol

pytestmark = pytest.mark.unit


class QuoteKite(StubKite):
    """A Kite that also gives quotes: bid and ask half a rupee either side of the price, unless set per leg."""

    def __init__(self, prices, clock):
        super().__init__(prices)
        self.clock, self.quote, self.tools = clock, {}, {**self.tools, "get_quotes": {}}

    def quotes(self, instruments):
        out = {}
        for name in instruments:
            price = self.prices.price(name)
            bid, ask = self.quote.get(name, (price - 0.5, price + 0.5))
            out[name] = {"last_price": price, "timestamp": self.clock().strftime("%Y-%m-%d %H:%M:%S"),
                         "depth": {"buy": [{"price": bid, "quantity": 650 if bid else 0}],
                                   "sell": [{"price": ask, "quantity": 650 if ask else 0}]}}
        return out


def leg(strike, kind, expiry=NEAR, action=-1):
    name = symbol(expiry, strike, kind)
    return {"instrument": f"NFO:{name}", "tradingsymbol": name, "type": kind, "strike": float(strike),
            "expiry": expiry, "action": action, "quantity": 65, "mult": 1, "tick": 0.05}


# -- the checks on their own ----------------------------------------------------------------------------------------

def test_the_2_dec_prices_break_the_strike_order():
    sold, bought = leg(25450, "PE"), leg(25500, "PE", action=1)
    bad = quotecheck.strike_problems([sold, bought], {sold["instrument"]: 139.75, bought["instrument"]: 238.90})
    assert len(bad) == 1 and "25450PE at 139.75 is 99.15 below" in bad[0] and "at most 50" in bad[0]
    assert quotecheck.strike_problems([sold, bought], {sold["instrument"]: 222.0, bought["instrument"]: 238.5}) == []
    # Calls go the other way: the higher strike is the cheaper one.
    low, high = leg(25900, "CE", action=1), leg(25950, "CE")
    assert quotecheck.strike_problems([low, high], {low["instrument"]: 286.45, high["instrument"]: 261.95}) == []
    assert "costs more than" in quotecheck.strike_problems([low, high], {low["instrument"]: 250.0,
                                                                         high["instrument"]: 262.0})[0]
    # Different expiries are not compared.
    other = leg(25500, "PE", expiry="2026-12-29", action=1)
    assert quotecheck.strike_problems([sold, other], {sold["instrument"]: 139.75, other["instrument"]: 238.9}) == []


def test_quotes_without_buyers_old_or_with_a_wide_gap_are_refused():
    now = Clock("2026-12-02 09:20")()
    g = leg(25450, "PE")

    def q(bid, ask, age=0):
        return {"ltp": 0, "bid": bid, "ask": ask, "time": now - timedelta(seconds=age)}

    assert quotecheck.quote_problems([g], {g["instrument"]: q(221.5, 222.5)}, now, 5) == []
    assert "no buyers" in quotecheck.quote_problems([g], {g["instrument"]: q(0, 222.5)}, now, 5)[0]
    assert "no sellers" in quotecheck.quote_problems([g], {g["instrument"]: q(221.5, 0)}, now, 5)[0]
    assert "the quote is old" in quotecheck.quote_problems([g], {g["instrument"]: q(221.5, 222.5, 90)}, now, 5)[0]
    assert "more than 5%" in quotecheck.quote_problems([g], {g["instrument"]: q(200, 240)}, now, 5)[0]
    assert "no quote" in quotecheck.quote_problems([g], {}, now, 5)[0]
    # A cheap far option: 0.15 on 1.20 is 12%, but only 3 ticks, so it passes.
    assert quotecheck.quote_problems([g], {g["instrument"]: q(1.10, 1.25)}, now, 5) == []


def test_kite_quote_times_are_read_in_both_shapes():
    assert quotecheck.parse({"timestamp": "2026-12-02 09:19:58"})["time"].strftime("%H:%M:%S") == "09:19:58"
    assert quotecheck.parse({"timestamp": "2026-12-02T03:49:58Z"})["time"].strftime("%H:%M:%S") == "09:19:58"
    assert quotecheck.parse({"timestamp": "0001-01-01T00:00:00Z"})["time"] is None
    raw = {"last_price": 139.75, "depth": {"buy": [{"price": 0, "quantity": 0}, {"price": 221.5, "quantity": 75}],
                                           "sell": [{"price": 222.5, "quantity": 65}]}}
    q = quotecheck.parse(raw)
    assert (q["bid"], q["ask"]) == (221.5, 222.5)
    assert quotecheck.mark(q, 139.75) == 222.0            # an old last trade outside bid and ask: the middle
    assert quotecheck.mark(q, 222.2) == 222.2             # inside: the last trade, as Kite shows it


# -- in the algo ----------------------------------------------------------------------------------------------------

def test_paper_fills_at_the_bid_and_ask_not_an_old_last_price(tmp_path):
    clock = Clock("2026-11-17 09:35")
    kite = QuoteKite(Market(), clock)
    engine, desk, prices = setup(tmp_path, clock, kite=kite)
    kite.prices = prices
    sold_put = f"NFO:{symbol(NEAR, 24800, 'PE')}"
    true = prices.price(sold_put)
    prices.override[sold_put] = 30.0                        # an old last trade, far from where buyers are
    kite.quote[sold_put] = (true - 0.5, true + 0.5)
    algo = engine.create({**CONDOR, "max_loss": 5000})
    engine.set_enabled(algo["id"], True)
    out = engine.evaluate(algo["id"])
    assert out["algo"]["book"]["phase"] == "open", out["status"]
    fills = {r["tradingsymbol"]: (r["side"], r["fill_price"]) for r in journal(desk)}
    assert fills[symbol(NEAR, 24800, "PE")] == ("SELL", pytest.approx(true - 0.5))      # at the bid, not 30
    bought = symbol(NEAR, 25400, "CE")
    assert fills[bought] == ("BUY", pytest.approx(prices.price(f"NFO:{bought}") + 0.5))  # at the ask
    # The old last trade does not show as a profit while bid and ask say otherwise.
    assert abs(out["algo"]["book"]["pnl"]) < 400          # half the gaps and charges; the old price would show +2,500


def test_an_entry_is_held_on_bad_prices_then_skipped_for_the_day(tmp_path):
    clock = Clock("2026-11-17 09:35")
    kite = QuoteKite(Market(), clock)
    engine, desk, prices = setup(tmp_path, clock, kite=kite)
    kite.prices = prices
    wing = f"NFO:{symbol(NEAR, 24600, 'PE')}"
    kite.quote[wing] = (prices.price(wing) - 0.5, 0)        # nobody selling the wing
    algo = engine.create({**CONDOR, "max_loss": 5000})
    engine.set_enabled(algo["id"], True)
    out = engine.evaluate(algo["id"])
    assert out["algo"]["book"] is None and out["status"].startswith("Running: entry held")
    assert "no sellers" in out["algo"]["log"][-1]["message"] and journal(desk) == []
    clock.set("2026-11-17 09:38")
    assert engine.evaluate(algo["id"])["algo"]["book"] is None
    clock.set("2026-11-17 09:41")
    out = engine.evaluate(algo["id"])
    assert out["status"] == "Running: done for today" and out["algo"]["blocked_day"] == "2026-11-17"
    assert out["algo"]["log"][-1]["message"].startswith("Entry skipped today")
    kite.quote.clear()                                       # good prices later the same day: still no entry
    clock.set("2026-11-17 10:00")
    assert engine.evaluate(algo["id"])["algo"]["book"] is None and journal(desk) == []


def test_prices_that_recover_let_the_entry_through(tmp_path):
    clock = Clock("2026-11-17 09:35")
    kite = QuoteKite(Market(), clock)
    engine, _, prices = setup(tmp_path, clock, kite=kite)
    kite.prices = prices
    wing = f"NFO:{symbol(NEAR, 24600, 'PE')}"
    kite.quote[wing] = (1.0, 40.0)                           # a gap far wider than 5%
    algo = engine.create({**CONDOR, "max_loss": 5000})
    engine.set_enabled(algo["id"], True)
    assert "more than 5%" in engine.evaluate(algo["id"])["status"]
    kite.quote.clear()
    clock.set("2026-11-17 09:37")
    out = engine.evaluate(algo["id"])
    assert out["algo"]["book"]["phase"] == "open" and "guard_since" not in out["algo"]


def test_without_quotes_the_strike_order_is_checked_on_last_prices(tmp_path):
    clock = Clock("2026-11-17 09:35")
    engine, desk, prices = setup(tmp_path, clock)            # no Kite quotes: the paper desk's last prices
    prices.override[f"NFO:{symbol(NEAR, 25200, 'CE')}"] = 10.0  # below the 25400 CE (about 20): impossible
    algo = engine.create(CONDOR)
    engine.set_enabled(algo["id"], True)
    out = engine.evaluate(algo["id"])
    assert out["algo"]["book"] is None and "should cost less" in out["status"] + out["algo"]["log"][-1]["message"]
    assert journal(desk) == []


def test_a_gap_that_eats_too_much_of_the_max_loss_holds_the_entry(tmp_path):
    clock = Clock("2026-11-17 09:35")
    kite = QuoteKite(Market(), clock)
    engine, _, prices = setup(tmp_path, clock, kite=kite)
    kite.prices = prices
    for strike, kind in ((25200, "CE"), (24800, "PE")):
        name = f"NFO:{symbol(NEAR, strike, kind)}"
        kite.quote[name] = (prices.price(name) - 1.5, prices.price(name) + 1.5)   # 3 on 70: under 5%
    algo = engine.create({**CONDOR, "max_loss": 500})        # half-gaps ≈ ₹260 at entry, over 25% of ₹500
    engine.set_enabled(algo["id"], True)
    out = engine.evaluate(algo["id"])
    assert out["algo"]["book"] is None and "maximum loss" in out["status"]
    engine.update(algo["id"], {**CONDOR, "max_loss": 500, "spread_cost_pct": 0})       # 0 turns the check off
    assert engine.evaluate(algo["id"])["algo"]["book"]["phase"] == "open"


def test_a_live_entry_leg_is_repriced_once_then_the_entry_is_unwound(tmp_path):
    clock = Clock("2026-11-17 09:35")
    kite = QuoteKite(Market(), clock)
    engine, _, prices = setup(tmp_path, clock, kite=kite, live_enabled=True)
    kite.prices = prices
    algo = engine.create({**CONDOR, "mode": "live", "max_loss": 3000})
    engine.set_enabled(algo["id"], True, arm_phrase(algo["name"]))
    engine.evaluate(algo["id"])
    assert [p["transaction_type"] for p in kite.placed] == ["BUY", "BUY"]          # bought legs first
    wing = kite.placed[0]
    assert wing["price"] >= prices.price(f"NFO:{wing['tradingsymbol']}") + 0.5     # from the ask, plus the buffer
    kite.fill(wing["order_id"])
    clock.now += timedelta(seconds=20)                                              # next check: still unfilled
    engine.evaluate(algo["id"])
    assert kite.cancelled == [kite.placed[1]["order_id"]]
    engine.evaluate(algo["id"])                                                     # sent once more, new price
    assert len(kite.placed) == 3 and kite.placed[2]["tradingsymbol"] == kite.placed[1]["tradingsymbol"]
    clock.now += timedelta(seconds=20)
    engine.evaluate(algo["id"])
    assert kite.cancelled[-1] == kite.placed[2]["order_id"]
    out = engine.evaluate(algo["id"])                                               # given up: the filled wing is sold
    assert "did not fill after 2 tries" in " ".join(e["message"] for e in out["algo"]["log"])
    assert kite.placed[-1]["transaction_type"] == "SELL" and kite.placed[-1]["tradingsymbol"] == wing["tradingsymbol"]
    assert not any(p["transaction_type"] == "SELL" for p in kite.placed[:-1])      # no option was ever sold short


def test_a_hedge_worth_a_few_paise_is_still_closed(tmp_path):
    # 15 Dec 2026: an iron fly's bought put at 0.15 (bid 0.10) could not be sold. The algo priced its sell at 0.10,
    # 33% under the last price, and the desk's 25% band refused it on every try: the exit was stuck.
    clock = Clock("2026-11-17 09:35")
    kite = QuoteKite(Market(), clock)
    engine, desk, prices = setup(tmp_path, clock, kite=kite)
    kite.prices = prices
    algo = engine.create({**CONDOR, "max_loss": 50000})
    engine.set_enabled(algo["id"], True)
    book = engine.evaluate(algo["id"])["algo"]["book"]
    assert book["phase"] == "open"
    clock.set("2026-11-17 14:00")
    for g in book["legs"]:
        if g["action"] > 0:
            prices.override[g["instrument"]] = 0.15
            kite.quote[g["instrument"]] = (0.10, 0.20)
    out = engine.request_exit(algo["id"])
    assert out["book"] is None and not out["enabled"], out["log"][-3:]
    sold = {r["tradingsymbol"]: r["fill_price"] for r in journal(desk) if r["side"] == "SELL" and r["fill_price"] < 1}
    assert len(sold) == 2 and all(p == pytest.approx(0.10) for p in sold.values())


def test_the_price_band_still_stops_a_typed_close_far_from_the_price(tmp_path):
    clock = Clock("2026-11-17 09:35")
    engine, desk, prices = setup(tmp_path, clock)
    name = symbol(NEAR, 24600, "PE")
    prices.override[f"NFO:{name}"] = 40.0
    order = {"exchange": "NFO", "tradingsymbol": name, "side": "SELL", "quantity": 65, "product": "NRML",
             "order_type": "LIMIT", "price": 20.0, "variety": "regular", "intent": "close"}
    errors = desk.preview(order, "paper", source="manual")["errors"]
    assert any("below the last price" in e for e in errors)
    # Within 4 ticks of the last price is never "too far", whatever the percentage.
    prices.override[f"NFO:{name}"] = 0.15
    errors = desk.preview({**order, "price": 0.05}, "paper", source="manual")["errors"]
    assert not any("below the last price" in e for e in errors)
