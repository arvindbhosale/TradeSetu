"""Previous Day Breakout: yesterday's body levels, breakout / trap / gap-fill setups on finished 5-minute candles, the
stoploss and 1:2 target, the strike table by days left to expiry, the option backtest, and the Pro Scalper helper
(the plan, one trade a day, placing by itself on paper only)."""

from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest

from desk import market, prevday
from desk.prevday import PrevDayWatch, Rules, scan, strike_of

pytestmark = pytest.mark.unit


def day_frame(day: str, candles: list[tuple[float, float, float, float]], fill_to: int = 75) -> pd.DataFrame:
    """5-minute candles from 09:15; the rest of the day is filled with quiet candles at the last close."""
    rows = list(candles)
    last = rows[-1][3]
    while len(rows) < fill_to:
        rows.append((last, last + 1, last - 1, last))
    index = pd.date_range(f"{day} 09:15", periods=len(rows), freq="5min")
    return pd.DataFrame(rows, index=index, columns=["Open", "High", "Low", "Close"])


def yesterday(day="2026-11-30") -> pd.DataFrame:
    """Bodies between 24,900 and 25,000; wicks out to 24,880 and 25,020."""
    rows = [(24950, 24960, 24940, 24955)] * 20 + [(24960, 25020, 24955, 25000)] + [(24950, 24955, 24880, 24900)] + \
           [(24930, 24940, 24920, 24935)] * 53
    return day_frame(day, rows)


def test_levels_come_from_candle_bodies_or_full_candles():
    prev = yesterday()
    assert prevday.yesterday_levels(prev, "body") == (25000.0, 24900.0)
    assert prevday.yesterday_levels(prev, "wick") == (25020.0, 24880.0)


def test_breakout_needs_two_closes_above_and_a_good_second_candle():
    today = day_frame("2026-12-01", [(24950, 24960, 24945, 24955),
                                     (24990, 25012, 24985, 25010),       # first close above 25,000
                                     (25010, 25030, 25008, 25028)])      # second, green, small top wick
    found = scan(today, yesterday(), Rules())
    s = found["setup"]
    assert found["opened"] == "inside" and s["kind"] == "breakout" and s["option"] == "CE" and s["at"] == "09:25"
    assert s["entry"] == 25028
    # swing low of the last three candles 24,945 -> 83 points x 1.15 is over 50, so the setup candle's low: 20 x 1.15
    assert s["risk"] == pytest.approx(23.0) and s["stop"] == pytest.approx(25005.0) and s["target"] == pytest.approx(25074.0)


def test_a_bad_second_candle_is_not_a_breakout_and_a_good_candle_back_inside_is_a_trap():
    rows = [(24950, 24960, 24945, 24955), (24990, 25012, 24985, 25010),
            (25010, 25030, 25005, 25012),          # still above, but a long top wick: not good
            (25005, 25008, 24975, 24978)]          # red, closes back inside, small bottom wick: a trap
    today = day_frame("2026-12-01", rows)
    assert scan(today, yesterday(), Rules())["setup"] is None                    # trap is off by default
    s = scan(today, yesterday(), Rules.of({"setups": ["breakout", "trap"]}))["setup"]
    assert s["kind"] == "trap" and s["option"] == "PE" and s["at"] == "09:30"


def test_one_big_candle_is_enough():
    today = day_frame("2026-12-01", [(24950, 24960, 24945, 24955), (24955, 25032, 24954, 25030)])
    s = scan(today, yesterday(), Rules())["setup"]
    assert s["kind"] == "breakout" and s["at"] == "09:20"
    assert s["risk"] == pytest.approx(37.5 * 1.15, abs=0.01)                             # half the 75-point body, plus 15%


def test_gap_fill_before_11_with_room_left_to_yesterdays_close():
    rows = [(25080, 25090, 25060, 25070),                 # gap up; first body 25,070-25,080
            (25070, 25072, 25040, 25042)]                 # red, closes below the body; 107 points to 24,935
    found = scan(day_frame("2026-12-01", rows), yesterday(), Rules())
    assert found["opened"] == "gap_up" and found["first_body"] == {"high": 25080.0, "low": 25070.0}
    assert found["setup"]["kind"] == "gap" and found["setup"]["option"] == "PE"
    near = [(24960, 24970, 24950, 24965), (24965, 24966, 24955, 24956)]   # opened above 25,000? no: inside
    assert scan(day_frame("2026-12-01", near), yesterday(), Rules())["opened"] == "inside"
    small = [(25010, 25020, 25000, 25015), (25008, 25009, 24958, 24960)]   # 25 points left: too small
    found = scan(day_frame("2026-12-01", small), yesterday(), Rules())
    assert found["setup"] is None and "nearly filled" in found["status"]
    late = [(25080, 25090, 25060, 25070)] + [(25070, 25075, 25065, 25071)] * 25 + [(25070, 25072, 25040, 25042)]
    assert scan(day_frame("2026-12-01", late), yesterday(), Rules())["setup"] is None   # after 11:00


def test_strikes_follow_the_table():
    assert strike_of(25028, "CE", "itm150") == 24850 and strike_of(25028, "PE", "itm150") == 25200
    assert strike_of(25028, "CE", "atm_otm") == 25050 and strike_of(25028, "CE", "atm_itm") == 25000
    assert strike_of(25028, "PE", "atm_otm") == 25000 and strike_of(25028, "PE", "otm100") == 24900
    assert strike_of(25028, "CE", "atm") == 25050 and strike_of(25012, "CE", "atm") == 25000


def test_expiry_and_days_left(monkeypatch):
    monkeypatch.setattr(market, "HOLIDAYS", set())
    assert prevday.weekly_expiry(date(2025, 8, 25)) == date(2025, 8, 28)          # Thursday
    assert prevday.weekly_expiry(date(2026, 12, 2)) == date(2026, 12, 8)          # Tuesday
    tue = date(2026, 12, 8)
    assert [prevday.days_left_row(d, tue) for d in (date(2026, 12, 8), date(2026, 12, 7), date(2026, 12, 4),
                                                    date(2026, 12, 3), date(2026, 12, 2))] == [0, 1, 2, 3, 4]
    monkeypatch.setattr(market, "HOLIDAYS", {"2026-12-08"})
    assert prevday.weekly_expiry(date(2026, 12, 7)) == date(2026, 12, 7)          # holiday: Monday expiry


def test_rules_are_checked():
    with pytest.raises(ValueError, match="at least one setup"):
        Rules.of({"setups": []})
    with pytest.raises(ValueError, match="Target"):
        Rules.of({"rr": 50})
    with pytest.raises(ValueError, match="strike"):
        Rules.of({"table": {"0": "itm999"}})
    with pytest.raises(ValueError, match="smallest stoploss"):
        Rules.of({"min_risk": 60, "max_risk": 40})
    r = Rules.of({"table": {"0": "atm"}, "setups": ["trap", "breakout"]})
    assert r.table[0] == "atm" and r.table[1] == "itm100" and r.setups == ("breakout", "trap")


def _days(n=12):
    """A quiet day, then a breakout day that runs to its target, repeated."""
    frames, d = [], pd.Timestamp("2026-10-05")
    while len(frames) < n:
        if d.weekday() < 5:
            if len(frames) % 2 == 0:
                frames.append(yesterday(d.strftime("%Y-%m-%d")))
            else:
                rows = [(24950, 24960, 24945, 24955), (24990, 25012, 24985, 25010), (25010, 25030, 25008, 25028)] + \
                       [(25028 + 5 * k, 25034 + 5 * k, 25026 + 5 * k, 25033 + 5 * k) for k in range(20)]
                frames.append(day_frame(d.strftime("%Y-%m-%d"), rows))
        d += pd.Timedelta(days=1)
    return pd.concat(frames)


def test_backtest_buys_the_strike_from_the_table_and_books_the_target(monkeypatch):
    monkeypatch.setattr(market, "HOLIDAYS", set())
    bars = _days()
    vix = pd.Series(12.0, index=pd.date_range("2026-09-01", "2026-12-31"))
    r = prevday.run(bars, vix, Rules(), lots=1, lot_size=65, capital=200_000)
    trades = r["trades"]
    assert len(trades) == 6 and all(t["exit"] == "target" and t["option"] == "CE" for t in trades)
    assert all(t["r_multiple"] == pytest.approx(2.0) and t["pnl"] > 0 for t in trades)
    first = trades[0]                                   # Tue 6 Oct 2026: expiry day -> 150 ITM -> 24,850 CE
    assert first["entry_date"] == "2026-10-06 09:30" and first["contract"].endswith("24850 CE")
    assert first["strike_rule"] == "150 ITM" and first["days_left"] == 0
    assert {g["name"] for g in r["prevday"]["by_setup"]} == {"Breakout"}
    assert r["metrics"]["trades"] == 6 and r["equity"]
    later = prevday.run(bars, vix, Rules(), first_day="2026-10-12")
    assert all(t["entry_date"] >= "2026-10-12" for t in later["trades"]) and len(later["trades"]) == 4


def test_backtest_stoploss_and_square_off(monkeypatch):
    monkeypatch.setattr(market, "HOLIDAYS", set())
    prev = yesterday("2026-12-01")
    falls = [(24950, 24960, 24945, 24955), (24990, 25012, 24985, 25010), (25010, 25030, 25008, 25028),
             (25028, 25029, 24990, 24995)]
    bars = pd.concat([prev, day_frame("2026-12-02", falls)])
    vix = pd.Series(12.0, index=pd.date_range("2026-11-01", "2026-12-31"))
    t = prevday.run(bars, vix, Rules())["trades"][0]
    assert t["exit"] == "stoploss" and t["spot_exit"] == pytest.approx(25005.0) and t["pnl"] < 0
    flat = [(24950, 24960, 24945, 24955), (24990, 25012, 24985, 25010), (25010, 25030, 25008, 25028)]
    bars = pd.concat([prev, day_frame("2026-12-02", flat)])
    t = prevday.run(bars, vix, Rules())["trades"][0]
    assert t["exit"] == "square-off" and t["exit_date"] == "2026-12-02 15:15"


# -- the Pro Scalper helper ------------------------------------------------------------------------------------------

class FakeScalper:
    def __init__(self, spot=25030.0):
        self.spot, self.orders, self.is_armed = spot, [], {"paper": True}
        self.desk = type("D", (), {"notifier": None})()

    def chain(self, name, expiry="", around=10):
        rows = []
        for k in range(24600, 25500, 50):
            rows.append({"strike": float(k), **{kind: {"key": f"NFO:NIFTY26D08{k}{kind.upper()}",
                                                         "tradingsymbol": f"NIFTY26D08{k}{kind.upper()}"} for kind in ("ce", "pe")}})
        return {"expiry": "2026-12-08", "spot_key": "NSE:NIFTY 50", "spot": self.spot, "rows": rows}

    def price(self, key):
        return self.spot

    def quote(self, key):
        return {"ltp": 200.0, "bid": 199.9, "ask": 200.1}

    def armed(self, mode):
        return self.is_armed.get(mode, False)

    def order(self, raw, source_note=""):
        self.orders.append((raw, source_note))
        return {"position": {"quantity": 65, "tradingsymbol": raw["key"].split(":")[1], "avg": 200.1}}


def watch(tmp_path, now="2026-12-07 09:31", spot=25030.0):
    today = day_frame("2026-12-07", [(24950, 24960, 24945, 24955), (24990, 25012, 24985, 25010),
                                     (25010, 25030, 25008, 25028), (25028, 25036, 25020, 25031)], fill_to=4)
    frame = pd.concat([yesterday("2026-12-04"), today])
    clock = {"now": datetime.strptime(now, "%Y-%m-%d %H:%M").replace(tzinfo=market.IST)}
    scalper = FakeScalper(spot)
    w = PrevDayWatch(scalper, lambda instrument, start, end: frame, path=tmp_path / "prevday.json", now=lambda: clock["now"])
    return w, scalper, clock


def test_watch_reads_finished_candles_only_and_plans_the_strike(tmp_path, monkeypatch):
    monkeypatch.setattr(market, "HOLIDAYS", set())
    w, scalper, clock = watch(tmp_path, now="2026-12-07 09:29")
    w.set_settings({"enabled": True})
    v = w.view("paper")
    assert v["today"]["high"] == 25000 and v["today"]["setup"] is None        # the 09:25 candle is not finished
    clock["now"] = clock["now"].replace(minute=31)
    v = w.view("paper")
    s, plan = v["today"]["setup"], v["plan"]
    assert s["at"] == "09:25" and s["option"] == "CE"
    # Monday before Tuesday's expiry: 100 ITM from the strike below 25,030 -> 24,900 CE
    assert plan["row"] == 1 and plan["rule"] == "100 ITM" and plan["strike"] == 24900
    assert plan["key"] == "NFO:NIFTY26D0824900CE"


def test_take_places_one_trade_a_day_with_index_point_levels(tmp_path, monkeypatch):
    monkeypatch.setattr(market, "HOLIDAYS", set())
    w, scalper, clock = watch(tmp_path)
    w.set_settings({"enabled": True, "lots": 2})
    w.take("paper", "09:25")
    raw, note = scalper.orders[0]
    assert raw["kind"] == "ce" and raw["lots"] == 2 and raw["action"] == "buy"
    assert raw["stop"] == {"unit": "points", "value": pytest.approx(25030 - 25005)}
    assert raw["target"] == {"unit": "points", "value": pytest.approx(25074 - 25030)}
    assert note.startswith("Previous Day Breakout: Breakout 09:25")
    with pytest.raises(ValueError, match="one trade a day"):
        w.take("paper", "09:25")
    assert w.view()["done"]["what"] == "bought"
    again = PrevDayWatch(scalper, w.candles, path=tmp_path / "prevday.json", now=w.now)
    assert again._done_today()["what"] == "bought" and again.settings()["lots"] == 2


def test_take_refuses_when_the_index_is_already_past_a_level(tmp_path, monkeypatch):
    monkeypatch.setattr(market, "HOLIDAYS", set())
    w, scalper, _ = watch(tmp_path, spot=25080.0)
    w.set_settings({"enabled": True})
    with pytest.raises(ValueError, match="past the target"):
        w.take("paper", "09:25")
    with pytest.raises(ValueError, match="setup changed"):
        w.take("paper", "09:20")
    assert not scalper.orders


def test_place_by_itself_is_paper_only_and_needs_arming(tmp_path, monkeypatch):
    monkeypatch.setattr(market, "HOLIDAYS", set())
    w, scalper, _ = watch(tmp_path)
    w.set_settings({"enabled": True, "when": "ask"})
    w.tick()
    assert not scalper.orders                                  # ask me: never by itself
    w.set_settings({"when": "auto"})
    scalper.is_armed = {"paper": False, "live": True}
    w.tick()
    assert not scalper.orders                                  # paper not armed; live is never used
    scalper.is_armed = {"paper": True}
    w.tick()
    assert len(scalper.orders) == 1 and scalper.orders[0][0]["mode"] == "paper"
    w.tick()
    assert len(scalper.orders) == 1


def test_skip_ends_the_day(tmp_path, monkeypatch):
    monkeypatch.setattr(market, "HOLIDAYS", set())
    w, scalper, _ = watch(tmp_path)
    w.set_settings({"enabled": True, "when": "auto"})
    w.skip()
    w.tick()
    assert not scalper.orders and w.view()["done"]["what"] == "skipped"
    assert "plan" not in w.view()


def test_settings_are_checked(tmp_path):
    w, *_ = watch(tmp_path)
    with pytest.raises(ValueError):
        w.set_settings({"when": "always"})
    with pytest.raises(ValueError):
        w.set_settings({"lots": 0})
    out = w.set_settings({"rules": {"rr": 1.5}})
    assert out["rules"]["rr"] == 1.5 and out["rules"]["setups"] == ["breakout", "gap"]


def test_api_backtest_and_scalper_routes(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("mcp")
    from fastapi.testclient import TestClient

    from desk.server import create_app
    from desk.settings import Settings

    monkeypatch.setenv("TRADESETU_HOME", str(tmp_path))
    bars = _days()

    def fetch(symbol, interval="1d"):
        if symbol == "^INDIAVIX":
            idx = pd.date_range("2026-01-01", "2026-12-31", freq="B")
            return pd.DataFrame({"Open": 12.0, "High": 12.0, "Low": 12.0, "Close": 12.0, "Volume": 0}, index=idx)
        if interval == "5m":
            return bars.assign(Volume=0)
        idx = pd.date_range("2026-01-01", "2026-12-31", freq="B")
        return pd.DataFrame({"Open": 1.0, "High": 1.0, "Low": 1.0, "Close": np.linspace(1, 2, len(idx)), "Volume": 0}, index=idx)

    app = create_app(settings=Settings(tmp_path / "settings.json"), token="t", fetch=fetch)
    with TestClient(app, headers={"X-Desk-Token": "t"}) as client:
        view = client.get("/api/scalper/prevday").json()
        assert view["settings"]["enabled"] is False and view["strikes"]["itm150"] == "150 ITM"
        saved = client.put("/api/scalper/prevday", json={"rules": {"table": {"4": "atm"}}}).json()
        assert saved["settings"]["rules"]["table"]["4"] == "atm"
        assert client.put("/api/scalper/prevday", json={"when": "sometimes"}).status_code == 400
        r = client.post("/api/backtest/prevday", json={"start": "2026-10-05", "end": "2026-10-30", "capital": 200000,
                                                       "rules": {"setups": ["breakout"]}})
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["prevday"]["by_year"][0]["name"] == "2026" and out["trades"] and "Black-Scholes" in out["data_note"]
        assert client.post("/api/backtest/prevday", json={"start": "2026-10-05", "end": "2026-10-30",
                                                          "rules": {"setups": []}}).status_code == 400
