"""EMA Retest: the cross, the pullback candle, the entry on its break, the stoplosses (a close beyond the EMA, the EMA
price, the pullback candle), the 1:3 target, the cut-off time, the backtest on the index and on options, and the Pro
Scalper helper (ready only once the index breaks the trigger, the levels sent, the close-beyond-EMA exit, placing by
itself on paper only)."""

from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from desk import emaretest as er, market
from desk.emaretest import EmaRetestWatch, Rules, day_walk

pytestmark = pytest.mark.unit

FLAT = 25000.0
CROSS = (24990, 25015, 24988, 25010)          # opens below the EMA (25,000), closes above
PULL = (25012, 25016, 25004, 25006)           # red, closes above the EMA: trigger 25,016
BREAK = (25008, 25020, 25007, 25018)          # breaks 25,016
TARGET = (25018, 25065, 25017, 25060)         # reaches the 1:3 target (≈ 25,059.7)


def frame(day: str, candles, fill_to: int = 75, prev: str | None = "2026-12-04") -> pd.DataFrame:
    """A flat day at 25,000 (so the 20 EMA sits there), then ``day``'s 5-minute candles from 09:15, the rest quiet."""
    rows = list(candles)
    last = rows[-1][3] if rows else FLAT
    while len(rows) < fill_to:
        rows.append((last, last, last, last))
    today = pd.DataFrame(rows, index=pd.date_range(f"{day} 09:15", periods=len(rows), freq="5min"),
                         columns=["Open", "High", "Low", "Close"])
    if not prev:
        return today
    flat = pd.DataFrame(FLAT, index=pd.date_range(f"{prev} 09:15", periods=75, freq="5min"),
                        columns=["Open", "High", "Low", "Close"])
    return pd.concat([flat, today])


def walk(candles, rules=None, fill_to=75, **kw):
    rules = rules or Rules()
    f = frame("2026-12-07", candles, fill_to=fill_to)
    ema = er.ema_of(f["Close"], rules.ema)
    mask = f.index.date == f.index[-1].date()
    return day_walk(f[mask], ema[mask].to_numpy(), rules, **kw)["setups"]


def test_buy_setup_enters_on_the_break_and_books_the_target():
    s = walk([CROSS, PULL, BREAK, TARGET])[0]
    assert s["state"] == "traded" and s["side"] == 1 and s["option"] == "CE"
    assert (s["signal_at"], s["pull_at"], s["entry_at"]) == ("09:15", "09:20", "09:25")
    assert s["trigger"] == 25016 and s["entry"] == 25016
    ema1 = 25000 + 2 / 21 * 10
    ema1 += 2 / 21 * (25006 - ema1)
    assert s["ema_ref"] == pytest.approx(ema1, abs=0.01)                     # the EMA known at the entry
    assert s["risk"] == pytest.approx(25016 - ema1, abs=0.01)
    assert s["target"] == pytest.approx(25016 + 3 * (25016 - ema1), abs=0.02)
    assert s["reason"] == "target" and s["exit"] == s["target"] and s["exit_at"] == "09:30"


def test_a_close_below_the_ema_cancels_before_the_entry_and_can_start_a_sell():
    setups = walk([CROSS, PULL, (25005, 25010, 24990, 24995)])
    assert setups[0]["state"] == "cancelled" and "before the entry" in setups[0]["note"]
    assert setups[1]["side"] == -1 and setups[1]["signal_at"] == "09:25"


def test_no_red_candle_within_two_candles_lapses():
    green = (25010, 25014, 25009, 25013)
    setups = walk([CROSS, green, green, PULL, BREAK])
    assert setups[0]["state"] == "lapsed" and "within 2 candles" in setups[0]["note"]
    assert all(s["state"] != "traded" for s in setups)
    assert walk([CROSS, green, green, PULL, BREAK], Rules.of({"pullback": 3}))[0]["state"] == "traded"


def test_close_stop_sells_at_the_close_beyond_the_ema_and_fixed_stops_differ():
    below = (25018, 25025, 24995, 24998)
    s = walk([CROSS, PULL, BREAK, below])[0]
    assert s["reason"] == "closed beyond the EMA" and s["exit"] == 24998
    assert s["hard"] == pytest.approx(25016 - 2 * s["risk"], abs=0.01)
    # The EMA price as a fixed stoploss: touched inside the same candle (low 24,995 < ≈25,001).
    s = walk([CROSS, PULL, BREAK, below], Rules.of({"stop": "ema"}))[0]
    assert s["reason"] == "stoploss" and s["exit"] == s["stop"]
    # The pullback candle's low (25,004) as the stoploss: risk 12, target 25,052.
    s = walk([CROSS, PULL, BREAK, TARGET], Rules.of({"stop": "candle"}))[0]
    assert s["risk"] == 12 and s["target"] == 25052 and s["reason"] == "target"


def test_emergency_stop_inside_a_candle():
    crash = (25018, 25019, 24950, 24960)
    s = walk([CROSS, PULL, BREAK, crash])[0]
    assert s["reason"] == "emergency stoploss" and s["exit"] == s["hard"]


def test_entry_on_a_close_and_the_cut_off_time():
    s = walk([CROSS, PULL, BREAK, TARGET], Rules.of({"entry": "close"}))[0]
    assert s["entry"] == 25018 and s["entry_at"] == "09:25"
    setups = walk([CROSS, PULL, BREAK, TARGET], Rules.of({"last_entry": "09:25"}))
    assert setups[0]["state"] == "lapsed" and "09:25" in setups[0]["note"]


def test_sell_side_mirror_and_sides_filter():
    mirror = [(2 * FLAT - o, 2 * FLAT - lo, 2 * FLAT - hi, 2 * FLAT - c) for o, hi, lo, c in [CROSS, PULL, BREAK, TARGET]]
    s = walk(mirror)[0]
    assert s["side"] == -1 and s["option"] == "PE" and s["entry"] == 2 * FLAT - 25016 and s["reason"] == "target"
    assert walk(mirror, Rules.of({"sides": "buy"})) == []


def test_live_walk_leaves_the_last_setup_running():
    s = walk([CROSS, PULL], fill_to=2, live=True, square_off=None)
    assert s[-1]["state"] == "waiting" and s[-1]["trigger"] == 25016


def test_rules_are_checked():
    for bad in ({"ema": 1}, {"pullback": 0}, {"stop": "wick"}, {"timeframe": "7m"}, {"rr": 0}, {"min_risk": 50, "max_risk": 10},
                {"start": "14:00", "last_entry": "13:30"}, {"max_trades": 1.5}):
        with pytest.raises(ValueError):
            Rules.of(bad)
    assert Rules.of({"rr": 2, "max_trades": 3}).max_trades == 3


def test_monthly_expiry(monkeypatch):
    monkeypatch.setattr(market, "HOLIDAYS", set())
    from datetime import date
    assert er.monthly_expiry(date(2025, 7, 10)) == date(2025, 7, 31)          # last Thursday
    assert er.monthly_expiry(date(2026, 12, 7)) == date(2026, 12, 29)         # last Tuesday
    assert er.monthly_expiry(date(2026, 12, 30)) == date(2027, 1, 26)
    assert er.strike_of(25016, "CE", 0, 50) == 25000 and er.strike_of(25016, "CE", -2, 50) == 24900
    assert er.strike_of(25016, "PE", 1, 50) == 24950


def _days():
    parts = [frame("2026-10-01", [], prev=None)]
    for d in pd.bdate_range("2026-10-05", "2026-10-16"):
        parts.append(frame(d.strftime("%Y-%m-%d"), [CROSS, PULL, BREAK, TARGET, (25060, 25060, 25000, 25000)] +
                           [(25000, 25000, 25000, 25000)] * 3, prev=None))
    return pd.concat(parts)


def test_backtest_on_the_index_and_on_options(monkeypatch):
    monkeypatch.setattr(market, "HOLIDAYS", set())
    bars = _days()
    out = er.run(bars, Rules(), trade_on="index", lots=1, lot_size=65, first_day="2026-10-05")
    assert len(out["trades"]) == 10 and all(t["exit"] == "target" for t in out["trades"])
    t = out["trades"][0]
    assert t["points"] == pytest.approx(3 * (25016 - t["stop"]), abs=0.1) and t["pnl"] == pytest.approx(t["points"] * 65)
    vix = pd.Series(12.0, index=pd.date_range("2026-09-01", "2026-12-31", freq="B"))
    out = er.run(bars, Rules(), trade_on="options", vix=vix, offset=-1, first_day="2026-10-05")
    t = out["trades"][0]
    assert t["contract"].endswith("24950 CE") and t["pnl"] > 0 and out["emaretest"]["by_side"][0]["name"] == "Buy"


# -- the Pro Scalper helper ------------------------------------------------------------------------------------------

class FakeScalper:
    def __init__(self, spot):
        self.spot, self.orders, self.exits, self.is_armed = spot, [], [], {"paper": True}
        self.state = {"positions": []}
        self.desk = type("D", (), {"notifier": None})()

    def chain(self, name, expiry="", around=10):
        return {"expiry": "2026-12-08", "spot_key": "NSE:NIFTY 50", "spot": self.spot, "rows": []}

    def strike_for(self, name, kind, expiry, offset, spot=None):
        strike = er.strike_of(spot, kind.upper(), offset, 50)
        return {"exchange": "NFO", "tradingsymbol": f"NIFTY26D08{strike:g}{kind.upper()}", "strike": strike}

    def price(self, key):
        return self.spot

    def quote(self, key):
        return {"ltp": 200.0, "bid": 199.9, "ask": 200.1}

    def armed(self, mode):
        return self.is_armed.get(mode, False)

    def order(self, raw, source_note=""):
        self.orders.append((raw, source_note))
        self.state["positions"].append({"id": "p1", "state": "open", "note": source_note, "bias": "up",
                                        "opened": "09:26:00", "tradingsymbol": raw["key"], "mode": raw["mode"]})
        return {"position": {"quantity": 65, "tradingsymbol": raw["key"].split(":")[1], "avg": 200.1}}

    def exit(self, position_id, reason=""):
        self.exits.append((position_id, reason))
        for p in self.state["positions"]:
            if p["id"] == position_id:
                p["state"] = "closed"


def watch(tmp_path, candles, now="2026-12-07 09:26", spot=25010.0):
    f = frame("2026-12-07", candles, fill_to=len(candles))
    clock = {"now": datetime.strptime(now, "%Y-%m-%d %H:%M").replace(tzinfo=market.IST)}
    scalper = FakeScalper(spot)
    w = EmaRetestWatch(scalper, lambda instrument, interval, start, end: f, path=tmp_path / "emaretest.json",
                       now=lambda: clock["now"])
    w.set_settings({"enabled": True})
    return w, scalper, clock


def test_ready_only_once_the_index_breaks_the_trigger_and_take_sends_index_levels(tmp_path, monkeypatch):
    monkeypatch.setattr(market, "HOLIDAYS", set())
    w, scalper, _ = watch(tmp_path, [CROSS, PULL, BREAK])
    v = w.view()
    assert v["current"]["state"] == "waiting" and v["ready"] is False and "plan" not in v
    with pytest.raises(ValueError, match="Not yet"):
        w.take("paper")
    scalper.spot = 25017.0
    v = w.view()
    assert v["ready"] is True and v["plan"]["strike"] == 25000 and v["plan"]["key"] == "NFO:NIFTY26D0825000CE"
    w.set_settings({"lots": 2})
    w.take("paper", v["current"]["id"])
    raw, note = scalper.orders[0]
    ema = w.read()["ema"]
    risk = 25017 - ema
    assert raw["kind"] == "ce" and raw["lots"] == 2
    assert raw["stop"]["value"] == pytest.approx(2 * risk, abs=0.02)        # the emergency stoploss
    assert raw["target"]["value"] == pytest.approx(3 * risk, abs=0.02)
    assert note.startswith("EMA Retest: Buy setup 09:15") and "[2026-12-07 09:15 B]" in note
    with pytest.raises(ValueError, match="already taken|already open"):
        w.take("paper")


def test_tick_sells_on_a_close_below_the_ema(tmp_path, monkeypatch):
    monkeypatch.setattr(market, "HOLIDAYS", set())
    w, scalper, clock = watch(tmp_path, [CROSS, PULL, BREAK, (25018, 25025, 24995, 24998)], spot=25017.0)
    w.take("paper")
    clock["now"] = clock["now"].replace(minute=34)                           # the 09:30 candle is not finished
    w.tick()
    assert not scalper.exits
    clock["now"] = clock["now"].replace(minute=35)
    w.tick()
    assert scalper.exits and "09:30 candle closed below the EMA" in scalper.exits[0][1]


def test_place_by_itself_is_paper_only_and_needs_arming(tmp_path, monkeypatch):
    monkeypatch.setattr(market, "HOLIDAYS", set())
    w, scalper, _ = watch(tmp_path, [CROSS, PULL, BREAK], spot=25017.0)
    w.tick()
    assert not scalper.orders                                                 # ask me: never by itself
    w.set_settings({"when": "auto"})
    scalper.is_armed = {"paper": False, "live": True}
    w.tick()
    assert not scalper.orders
    scalper.is_armed = {"paper": True}
    w.tick()
    w.tick()
    assert len(scalper.orders) == 1 and scalper.orders[0][0]["mode"] == "paper"


def test_skip_and_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(market, "HOLIDAYS", set())
    w, scalper, _ = watch(tmp_path, [CROSS, PULL, BREAK], spot=25017.0)
    w.skip()
    w.set_settings({"when": "auto"})
    w.tick()
    assert not scalper.orders and "ready" in w.view() and w.view()["ready"] is False
    for bad in ({"when": "always"}, {"lots": 0}, {"underlying": "SENSEX"}, {"offset": 9}):
        with pytest.raises(ValueError):
            w.set_settings(bad)
    again = EmaRetestWatch(scalper, w.candles, path=tmp_path / "emaretest.json", now=w.now)
    assert again.settings()["when"] == "auto" and list(again._marks().values())[0]["what"] == "skipped"


def test_api_backtest_and_scalper_routes(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("mcp")
    from fastapi.testclient import TestClient

    from desk.server import create_app
    from desk.settings import Settings

    monkeypatch.setenv("BHARAT_DESK_HOME", str(tmp_path))
    bars = _days()

    def fetch(symbol, interval="1d"):
        if interval == "5m":
            return bars.assign(Volume=0)
        idx = pd.date_range("2026-01-01", "2026-12-31", freq="B")
        return pd.DataFrame({"Open": 12.0, "High": 12.0, "Low": 12.0, "Close": np.linspace(12, 13, len(idx)), "Volume": 0},
                            index=idx)

    app = create_app(settings=Settings(tmp_path / "settings.json"), token="t", fetch=fetch)
    with TestClient(app, headers={"X-Desk-Token": "t"}) as client:
        view = client.get("/api/scalper/emaretest").json()
        assert view["settings"]["enabled"] is False and view["settings"]["rules"]["rr"] == 3
        saved = client.put("/api/scalper/emaretest", json={"rules": {"stop": "ema"}, "offset": -1}).json()
        assert saved["settings"]["rules"]["stop"] == "ema" and saved["settings"]["offset"] == -1
        assert client.put("/api/scalper/emaretest", json={"when": "sometimes"}).status_code == 400
        for trade_on in ("index", "options"):
            r = client.post("/api/backtest/emaretest", json={"start": "2026-10-05", "end": "2026-10-16", "capital": 200000,
                                                             "trade_on": trade_on})
            assert r.status_code == 200, r.text
            out = r.json()
            assert out["emaretest"]["trade_on"] == trade_on and out["trades"] and "20 EMA" in out["data_note"]
        assert client.post("/api/backtest/emaretest", json={"start": "2026-10-05", "end": "2026-10-16",
                                                            "rules": {"rr": 0}}).status_code == 400
