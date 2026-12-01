"""Order flow (estimate): desk/orderflow.py."""

from datetime import datetime

import pytest

from desk import market
from desk.orderflow import (
    OrderFlow,
    OrderFlowError,
    candles_from,
    footprint,
    nice_step,
    split_move,
    split_quote,
)

IST = market.IST
DEC = {"exchange": "NFO", "tradingsymbol": "NIFTY26DECFUT", "underlying": "NIFTY", "type": "FUT",
       "expiry": "2026-12-29", "lot_size": 65, "tick_size": 0.05}
JAN = {**DEC, "tradingsymbol": "NIFTY27JANFUT", "expiry": "2027-01-26"}


class FakeDerivatives:
    def chain(self, name):
        if name not in ("NIFTY", "BANKNIFTY"):
            raise OrderFlowError(f"{name} has no futures")
        rows = [DEC, JAN] if name == "NIFTY" else [{**DEC, "tradingsymbol": "BANKNIFTY26DECFUT", "lot_size": 30}]
        return [*rows, {"type": "CE", "expiry": "2026-12-01", "strike": 24600.0}]


class FakeListener:
    def __init__(self, keys):
        self.keys = list(keys)
        self.closed = False

    def set_keys(self, keys):
        self.keys = list(keys)

    def close(self):
        self.closed = True


class FakeStream:
    def __init__(self):
        self.hooks = []
        self.listeners = []

    def on_tick(self, hook):
        self.hooks.append(hook)

    def listen(self, keys):
        self.listeners.append(FakeListener(keys))
        return self.listeners[-1]

    def status(self):
        return {"state": "live", "reason": ""}

    def push(self, key, tick):
        for hook in self.hooks:
            hook(key, tick)


class Clock:
    def __init__(self, at):
        self.at = at

    def __call__(self):
        return self.at


def make(tmp_path, at=datetime(2026, 12, 1, 10, 0, 0, tzinfo=IST)):
    clock = Clock(at)
    stream = FakeStream()
    flow = OrderFlow(stream, FakeDerivatives(), tmp_path / "orderflow", now=clock)
    return flow, stream, clock


def tick(volume, ltp, bid=None, ask=None):
    return {"volume": volume, "ltp": ltp, "bid": bid, "ask": ask, "mode": "full"}


# -- the split ------------------------------------------------------------------------------------------------------

def test_split_by_bid_and_offer():
    assert split_quote(100.0, 99.95, 100.0) == 1.0          # at the offer: a buyer paid it
    assert split_quote(99.95, 99.95, 100.0) == 0.0          # at the bid: a seller hit it
    assert split_quote(100.2, 99.95, 100.0) == 1.0          # through the offer
    assert split_quote(99.98, 99.9, 100.0) == 1.0           # inside the spread, nearer the offer
    assert split_quote(99.92, 99.9, 100.0) == 0.0
    assert split_quote(99.95, 99.9, 100.0) is None          # exactly in the middle
    assert split_quote(100.0, None, None) is None
    assert (split_move(1), split_move(-1), split_move(0)) == (1.0, 0.0, 0.5)


def test_nice_step_is_a_round_multiple_of_the_tick():
    assert nice_step(4.1, 0.05) == 5
    assert nice_step(0.3, 0.05) == 0.5
    assert nice_step(0.01, 0.05) == 0.05
    assert nice_step(0.3, 0.1) == 0.5
    assert nice_step(7, 1) == 10


# -- recording --------------------------------------------------------------------------------------------------------

def test_recording_puts_new_volume_at_the_last_price(tmp_path):
    flow, stream, clock = make(tmp_path)
    flow.tick()
    assert stream.listeners[0].keys == ["NFO:BANKNIFTY26DECFUT", "NFO:NIFTY26DECFUT"]
    key = "NFO:NIFTY26DECFUT"
    stream.push(key, tick(1_000_000, 24630, 24629.9, 24630))         # first update: only the starting volume
    clock.at = clock.at.replace(second=1)
    stream.push(key, tick(1_000_650, 24630, 24629.9, 24630))         # 650 at the offer: Buy
    clock.at = clock.at.replace(second=2)
    stream.push(key, tick(1_001_950, 24629.9, 24629.9, 24630))       # 1,300 at the bid: Sell
    clock.at = clock.at.replace(second=3)
    stream.push(key, tick(1_001_950, 24629.9, 24629.9, 24630))       # no new volume: nothing
    stream.push("NFO:OTHERFUT", tick(5, 1))                           # not recorded
    book = flow._books[("2026-12-01", "NIFTY")]
    rows = book["minutes"]["10:00"]["rows"]
    assert rows["2463000"][:2] == [650, 0]
    assert rows["2462990"][:2] == [0, 1300]
    assert book["updates"] == 4 and book["started"] == "10:00:00"
    flow.save()
    assert (tmp_path / "orderflow" / "2026-12-01" / "NIFTY.json").exists()
    again = OrderFlow(None, FakeDerivatives(), tmp_path / "orderflow", now=clock)
    view = again.build("NIFTY", tf=1, step=0.05, unit="quantity")
    candle = view["candles"][0]
    assert candle["t"] == "10:00" and candle["volume"] == 1950 and candle["delta"] == -650
    assert candle["rows"][0] == [24630.0, 0, 650, 0] and candle["rows"][1][:3] == [24629.9, 1300, 0]
    assert again.build("NIFTY", tf=1, step=0.05)["candles"][0]["volume"] == 30      # in lots of 65


def test_price_move_split_is_kept_alongside(tmp_path):
    flow, stream, clock = make(tmp_path)
    flow.tick()
    key = "NFO:NIFTY26DECFUT"
    stream.push(key, tick(100, 24600))
    clock.at = clock.at.replace(second=1)
    stream.push(key, tick(165, 24601))                    # no bid/offer: up move = Buy either way
    clock.at = clock.at.replace(second=2)
    stream.push(key, tick(230, 24601, 24600, 24602))      # middle of the spread: quote unsure, move says up
    rows = flow._books[("2026-12-01", "NIFTY")]["minutes"]["10:00"]["rows"]["2460100"]
    assert rows == [130, 0, 130, 0]


def test_a_day_stays_with_its_contract_and_pauses_are_counted(tmp_path):
    flow, stream, clock = make(tmp_path)
    flow.record("NIFTY", DEC, tick(100, 24600), clock.at)
    clock.at = clock.at.replace(minute=1)
    flow.record("NIFTY", DEC, tick(165, 24601), clock.at)
    flow.record("NIFTY", JAN, tick(999, 24700), clock.at)             # another contract the same day: ignored
    book = flow._books[("2026-12-01", "NIFTY")]
    assert book["contract"] == "NFO:NIFTY26DECFUT" and book["pauses"] == 1 and book["paused_seconds"] == 60
    flow.record("NIFTY", DEC, tick(200, 24601), datetime(2026, 12, 1, 15, 40, tzinfo=IST))   # after the close
    assert book["updates"] == 2


def test_roll_to_next_month(tmp_path):
    flow, _, _ = make(tmp_path)
    assert flow.contract("NIFTY", datetime(2026, 12, 25).date())["tradingsymbol"] == "NIFTY26DECFUT"
    assert flow.contract("NIFTY", datetime(2026, 12, 26).date())["tradingsymbol"] == "NIFTY27JANFUT"
    flow.set_roll_days(0)
    assert flow.contract("NIFTY", datetime(2026, 12, 29).date())["tradingsymbol"] == "NIFTY26DECFUT"


def test_listening_only_in_market_hours_and_watching_more(tmp_path):
    flow, stream, clock = make(tmp_path, datetime(2026, 12, 1, 8, 0, tzinfo=IST))
    flow.tick()
    assert stream.listeners == []
    clock.at = clock.at.replace(hour=9, minute=5)
    flow.tick()
    listener = stream.listeners[0]
    flow.watch("banknifty")                                            # already there: no change
    flow.watch("SENSEX")                                               # no futures in the fake: reported, not recorded
    assert flow.prefs["names"][0] == "SENSEX" and "SENSEX has no futures" in flow.status()["problem"]
    clock.at = clock.at.replace(hour=15, minute=40)
    flow.tick()
    assert listener.closed
    stored = OrderFlow(None, FakeDerivatives(), tmp_path / "orderflow", now=clock)
    assert stored.prefs["names"] == ["SENSEX", "NIFTY", "BANKNIFTY"]


# -- footprints ---------------------------------------------------------------------------------------------------------

def minutes_with(rows_by_minute):
    """{"HH:MM": (o, h, l, c, {price: (buy, sell)})} → the recorder's minutes."""
    out = {}
    for stamp, (o, h, lo, c, rows) in rows_by_minute.items():
        out[stamp] = {"o": o, "h": h, "l": lo, "c": c,
                      "rows": {str(round(p * 100)): [b, s, b, s] for p, (b, s) in rows.items()}}
    return out


def test_candles_group_minutes_from_0915():
    minutes = minutes_with({"09:15": (100, 102, 99, 101, {100: (10, 5)}), "09:17": (101, 104, 100, 103, {100: (1, 1)}),
                            "09:20": (103, 103, 98, 99, {99: (0, 7)})})
    c = candles_from(minutes, 5)
    assert [x["t"] for x in c] == ["09:15", "09:20"]
    assert (c[0]["o"], c[0]["h"], c[0]["l"], c[0]["c"]) == (100, 104, 99, 103)
    assert c[0]["rows"][10000] == [11, 6, 11, 6]


def test_strong_rows_make_a_zone_until_price_trades_through():
    # Candle 1: heavy buying at 100, 105, 110 against little selling one row lower: a buyers zone 100–115.
    first = {95: (20, 30), 100: (300, 20), 105: (320, 25), 110: (280, 30), 115: (40, 60)}
    minutes = minutes_with({"09:15": (96, 118, 95, 117, first),
                            "09:20": (117, 125, 112, 120, {115: (50, 50), 120: (50, 50)}),
                            "09:25": (120, 121, 97, 98, {100: (10, 90), 110: (10, 80)})})
    fp = footprint(candles_from(minutes, 5), 5, 1, "quote", 3.0, 50, 3, "touch")
    rows = {r[0]: r for r in fp["candles"][0]["rows"]}
    assert rows[100][3] & 1 and rows[105][3] & 1 and rows[110][3] & 1 and not rows[115][3] & 1
    zone = fp["zones"][0]
    assert (zone["kind"], zone["lo"], zone["hi"], zone["start"], zone["end"], zone["ended"]) == \
        ("buyers", 100, 115, 0, 2, "09:25")
    assert fp["candles"][0]["poc"] == 105 and fp["candles"][0]["delta"] == 960 - 165
    assert fp["candles"][2]["cum"] == fp["candles"][0]["delta"] + 0 - 150
    held = footprint(candles_from(minutes, 5), 5, 1, "quote", 3.0, 50, 3, "close")
    assert held["zones"][0]["end"] == 2                               # closed at 98, below 100
    smaller = footprint(candles_from(minutes, 5), 5, 1, "quote", 3.0, 50, 4, "touch")
    assert smaller["zones"] == []                                     # only 3 strong rows: no 4-row zone
    assert fp["profile"][0][0] == 120


def test_sellers_zone_and_auto_minimum():
    rows = {100: (30, 40), 105: (20, 250), 110: (15, 300), 115: (10, 260), 120: (12, 20)}
    fp = footprint(candles_from(minutes_with({"10:00": (121, 122, 100, 101, rows)}), 5), 5, 1, "quote", 3.0, None, 3,
                   "touch")
    assert fp["min_size"] >= 1
    assert [z["kind"] for z in fp["zones"]] == ["sellers"] and fp["zones"][0]["lo"] == 105


def test_build_picks_a_step_and_reports_an_empty_day(tmp_path):
    flow, stream, clock = make(tmp_path)
    view = flow.build("NIFTY", tf=5)
    assert view["candles"] == [] and any("Nothing recorded yet" in n for n in view["notes"])
    assert view["contract"] == "NFO:NIFTY26DECFUT" and view["lot_size"] == 65
    with pytest.raises(OrderFlowError):
        flow.build("NIFTY", tf=2)
    with pytest.raises(OrderFlowError):
        flow.build("NIFTY", day="yesterday")
    price, volume = 24600.0, 1000
    flow.record("NIFTY", DEC, tick(volume, price), clock.at)
    for second in range(1, 240):
        clock.at = datetime(2026, 12, 1, 10, second // 60, second % 60, tzinfo=IST)
        price += 0.5 if (second // 20) % 2 == 0 else -0.35
        volume += 130
        flow.record("NIFTY", DEC, tick(volume, round(price, 2), round(price - 0.05, 2), round(price, 2)), clock.at)
    view = flow.build("NIFTY", tf=1)
    assert len(view["candles"]) == 4 and view["auto_step"] and view["step"] in (0.5, 1, 2, 2.5)
    assert all(c["volume"] > 0 for c in view["candles"])
    assert view["days"] == [] and view["recording"]
    flow.save()
    assert flow.days("NIFTY") == ["2026-12-01"]
    flow.build("BANKNIFTY", tf=15, step=10, ratio=99, stack=1, zone_end="close", method="move", unit="quantity")


def test_prune_keeps_the_last_ten_days(tmp_path):
    flow, _, clock = make(tmp_path)
    for d in range(1, 13):
        (tmp_path / "orderflow" / f"2026-11-{d:02d}").mkdir(parents=True)
    flow.prune(clock.at.date())
    assert len([p for p in (tmp_path / "orderflow").iterdir() if p.is_dir()]) == 10


def test_routes(tmp_path):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from desk.server import create_app
    from desk.settings import Settings

    app = create_app(settings=Settings(tmp_path / "s.json"), token="t", fetch=lambda symbol, interval="1d": None)
    flow, _, _ = make(tmp_path)
    app.state.order_flow = flow
    with TestClient(app, headers={"X-Desk-Token": "t"}) as client:
        view = client.get("/api/tools/orderflow?name=NIFTY&tf=5").json()
        assert view["name"] == "NIFTY" and view["candles"] == []
        assert client.get("/api/tools/orderflow?tf=7").status_code == 400
        status = client.put("/api/tools/orderflow/prefs", json={"roll_days": 5, "stop": "BANKNIFTY"}).json()
        assert status["roll_days"] == 5 and "BANKNIFTY" not in status["names"]
        assert client.get("/api/tools/orderflow/status").json()["stream"]["state"] == "live"
