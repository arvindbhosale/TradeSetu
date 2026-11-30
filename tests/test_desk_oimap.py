"""Option OI map (desk/oimap.py) and the estimated crypto liquidation map (desk/liqmap.py)."""

from datetime import datetime

import pytest

from desk import market
from desk.kite import KiteError
from desk.liqmap import LiquidationMap, estimate
from desk.oimap import OIMap, bucket_stamp, levels, session_day, summary

IST = market.IST
STRIKES = [24300.0 + 50 * i for i in range(11)]          # 24,300 … 24,800


def contracts(expiry="2026-12-02"):
    rows = []
    for k in STRIKES:
        for kind in ("CE", "PE"):
            rows.append({"exchange": "NFO", "tradingsymbol": f"NIFTY26D02{int(k)}{kind}", "underlying": "NIFTY",
                         "type": kind, "strike": k, "expiry": expiry, "lot_size": 65})
    rows.append({"exchange": "NFO", "tradingsymbol": "NIFTY26DECFUT", "underlying": "NIFTY", "type": "FUT",
                 "strike": None, "expiry": "2026-12-30", "lot_size": 65})
    return rows


class FakeDerivatives:
    def __init__(self, rows):
        self.rows = rows

    def chain(self, name):
        if name != "NIFTY":
            raise KiteError(f"{name} has no futures or options in Kite's list.")
        return list(self.rows)


def oi_for(symbol, minute):
    """Calls pile up at 24,700, puts at 24,400 until 12:00 and at 24,500 after."""
    strike = int(symbol[10:15])
    kind = symbol[-2:]
    if kind == "CE":
        return 1_000_000 + (5_000_000 if strike == 24700 else 0) + minute * 1000
    base = 4_000_000 if strike == 24400 else 0
    if strike == 24500:
        base = 6_000_000 if minute >= 165 else 1_000_000      # 165 minutes after 09:15 is 12:00
    return 1_000_000 + base


class FakeKite:
    connected = True
    tools = {"get_historical_data": {}, "get_quotes": {}}

    def __init__(self, fail_candles=False):
        self.fail_candles = fail_candles
        self.candle_calls = []
        self.quote_calls = 0

    def candles(self, instrument, interval, start, end, continuous=False, oi=False):
        self.candle_calls.append((instrument, interval))
        if self.fail_candles and instrument.startswith("NFO:"):
            raise KiteError("Insufficient permission for that call.")
        step = {"5m": 5, "15m": 15, "30m": 30}[interval]
        rows = []
        for minute in range(0, 375, step):
            t = datetime.combine(start, market.OPEN).replace(hour=9 + (15 + minute) // 60, minute=(15 + minute) % 60)
            if t > datetime(2026, 11, 30, 14, 52):
                break
            price = 24430 + minute * 0.4
            row = {"date": t.strftime("%Y-%m-%dT%H:%M:%S+0530"), "open": price, "high": price + 5,
                   "low": price - 5, "close": price, "volume": 0}
            if oi and instrument.startswith("NFO:"):
                row["oi"] = oi_for(instrument.split(":")[1], minute)
            rows.append(row)
        return rows

    def ltp(self, names):
        return dict.fromkeys(names, 24537.9)

    def quotes(self, names):
        self.quote_calls += 1
        return {n: {"oi": oi_for(n.split(":")[1], 330) + 7} for n in names}


def at(h, m):
    return lambda: datetime(2026, 11, 30, h, m, tzinfo=IST)


def test_session_day_and_buckets():
    assert session_day(datetime(2026, 11, 30, 10, 0, tzinfo=IST)).isoformat() == "2026-11-30"      # Monday, open
    assert session_day(datetime(2026, 11, 30, 8, 0, tzinfo=IST)).isoformat() == "2026-11-27"       # before the open
    assert session_day(datetime(2026, 11, 29, 12, 0, tzinfo=IST)).isoformat() == "2026-11-27"      # Sunday
    assert bucket_stamp(datetime(2026, 11, 30, 14, 52), 15) == "2026-11-30 14:45"
    assert bucket_stamp(datetime(2026, 11, 30, 9, 15), 30) == "2026-11-30 09:15"
    assert bucket_stamp(datetime(2026, 11, 30, 9, 44), 30) == "2026-11-30 09:15"


def test_levels_and_summary():
    strikes = [24600.0, 24500.0, 24400.0]
    ce = [[10, 30], [5, 5], [1, None]]
    pe = [[0, 1], [2, 40], [9, 20]]
    marks = levels(strikes, ce, pe)
    assert marks == [{"calls": 24600.0, "puts": 24400.0}, {"calls": 24600.0, "puts": 24500.0}]
    s = summary(strikes, ce, pe, marks)
    assert s["resistance"] == 24600.0 and s["resistance_oi"] == 30 and s["resistance_change"] == 20
    assert s["support"] == 24500.0 and s["support_first"] == 24400.0 and s["support_change"] == 38
    assert s["calls"] == 36 and s["puts"] == 61 and s["puts_per_call"] == round(61 / 36, 2)


def test_map_from_kite_candles_with_live_column():
    kite = FakeKite()
    oimap = OIMap(kite, FakeDerivatives(contracts()), now=at(14, 52), clock_now=lambda: 1000.0)
    out = oimap.build("NIFTY", step="15m", width=3)
    assert out["strikes"] == [24700.0, 24650.0, 24600.0, 24550.0, 24500.0, 24450.0, 24400.0]   # nearest 7, high first
    assert out["times"][0] == "2026-11-30 09:15" and out["times"][-1] == "2026-11-30 14:45"
    assert out["live"] and out["live_column"] == "2026-11-30 14:45" and out["source"] == "Kite candles"
    assert out["lot_size"] == 65 and out["expiry"] == "2026-12-02" and out["expiries"] == ["2026-12-02"]
    row_700 = out["ce"][0]
    assert row_700[0] == 6_000_000 and row_700[-1] == oi_for("NIFTY26D0224700CE", 330) + 7     # live quote wins
    assert out["levels"][0] == {"calls": 24700.0, "puts": 24400.0}
    assert out["levels"][-1] == {"calls": 24700.0, "puts": 24500.0}                            # support moved up
    s = out["summary"]
    assert s["resistance"] == 24700.0 and s["support"] == 24500.0 and s["support_first"] == 24400.0
    assert out["spot"] == 24537.9 and out["spot_line"][-1] == 24537.9 and out["spot_line"][0] == 24430
    calls = len(kite.candle_calls)
    assert calls == 1 + 14                                    # the index, then 7 strikes × CE and PE
    oimap.build("NIFTY", step="15m", width=3)
    assert len(kite.candle_calls) == calls and kite.quote_calls == 1      # nothing new closed: all from memory


def test_new_candle_fetches_again_and_past_day_is_kept():
    kite = FakeKite()
    clock = {"now": datetime(2026, 11, 30, 14, 52, tzinfo=IST)}
    oimap = OIMap(kite, FakeDerivatives(contracts()), now=lambda: clock["now"], clock_now=lambda: 0.0)
    oimap.build("NIFTY", step="15m", width=2)
    first = len(kite.candle_calls)
    clock["now"] = datetime(2026, 11, 30, 15, 1, tzinfo=IST)                # the 14:45 candle has closed
    oimap.build("NIFTY", step="15m", width=2)
    assert len(kite.candle_calls) == 2 * first
    past = oimap.build("NIFTY", step="15m", width=2, day="2026-11-27")
    assert not past["live"] and past["live_column"] is None and past["day"] == "2026-11-27"
    n = len(kite.candle_calls)
    oimap.build("NIFTY", step="15m", width=2, day="2026-11-27")
    assert len(kite.candle_calls) == n
    with pytest.raises(ValueError):
        oimap.build("NIFTY", day="2026-12-01")
    with pytest.raises(ValueError):
        oimap.build("NIFTY", step="2h")


def test_falls_back_to_recorded_snapshots(tmp_path):
    from desk.chainhistory import ChainHistory

    history = ChainHistory(tmp_path / "h.db")
    chain = {"spot": 24540, "rows": [{"strike": k, "CE": {"ltp": 10, "oi": 100 + i}, "PE": {"ltp": 12, "oi": 200 - i}}
                                     for i, k in enumerate(STRIKES)]}
    history.record("NIFTY", datetime(2026, 11, 30, 9, 20), "2026-12-02", chain)
    history.record("NIFTY", datetime(2026, 11, 30, 9, 35), "2026-12-02", chain)
    kite = FakeKite(fail_candles=True)
    oimap = OIMap(kite, FakeDerivatives(contracts()), history, now=at(9, 40), clock_now=lambda: 0.0)
    out = oimap.build("NIFTY", step="15m", width=2)
    assert out["source"] == "recorded snapshots" and out["notes"]
    assert out["times"][:2] == ["2026-11-30 09:15", "2026-11-30 09:30"]
    nothing = OIMap(FakeKite(fail_candles=True), FakeDerivatives(contracts()), None, now=at(9, 40))
    with pytest.raises(KiteError, match="historical data add-on"):
        nothing.build("NIFTY")


def test_needs_kite_and_known_underlying():
    kite = FakeKite()
    kite.connected = False
    with pytest.raises(KiteError, match="Connect Kite"):
        OIMap(kite, FakeDerivatives(contracts()), now=at(10, 0)).build("NIFTY")
    with pytest.raises(KiteError):
        OIMap(FakeKite(), FakeDerivatives(contracts()), now=at(10, 0)).build("NOSUCH")


# -- crypto estimate ----------------------------------------------------------------------------------------------

def bar(t, o, h, low, c, oi):
    return {"t": t * 3_600_000, "open": o, "high": h, "low": low, "close": c, "oi": oi}


def test_estimate_places_levels_and_wipes_them_when_price_reaches():
    bars = [bar(0, 100, 101, 99, 100, 1000), bar(1, 100, 101, 99, 100, 2000)]      # 1,000 coins opened near 100
    bars += [bar(2 + i, 100, 100.5, 99.5, 100, 2000) for i in range(4)]
    out = estimate(bars, 5, rows=200, leverage=((10, 1.0),), maintenance=0.0, reach=0.15)
    # 10x: longs out near 90, shorts near 110, half each of 1,000 × 100
    assert out["below"]["price"] == pytest.approx(90, abs=0.3) and out["below"]["usd"] == pytest.approx(50_000, rel=0.01)
    assert out["above"]["price"] == pytest.approx(110, abs=0.3) and out["above"]["usd"] == pytest.approx(50_000, rel=0.01)
    crash = bars + [bar(9, 100, 100, 89, 95, 2000)]
    after = estimate(crash, 5, rows=200, leverage=((10, 1.0),), maintenance=0.0, reach=0.15)
    assert after["below"] is None and after["forced_longs_usd"] == pytest.approx(50_000, rel=0.01)
    shrink = bars + [bar(9, 100, 100.5, 99.5, 100, 1500)]                         # a quarter of positions closed
    assert estimate(shrink, 5, rows=200, leverage=((10, 1.0),), maintenance=0.0, reach=0.15)["above"]["usd"] == pytest.approx(37_500, rel=0.01)


def test_liquidation_map_uses_binance_then_bybit():
    calls = []

    def get(url, params):
        calls.append(url)
        if "binance" in url:
            return 451, {"msg": "restricted location"}
        if "kline" in url:
            return 200, {"result": {"list": [[str(t * 3_600_000), "100", "101", "99", "100", "1", "1"]
                                             for t in range(200, 0, -1)]}}
        return 200, {"result": {"list": [{"timestamp": str(t * 3_600_000), "openInterest": str(1000 + t)}
                                         for t in range(200, 0, -1)]}}

    out = LiquidationMap(get=get, now=lambda: 0.0).build("BTCUSDT", "2d")
    assert out["source"] == "Bybit" and out["estimate"] and len(out["times"]) == 48 and len(out["grid"][0]) == 48
    assert any("binance" in c for c in calls)
    with pytest.raises(ValueError):
        LiquidationMap(get=get).build("BTCUSDT", "3d")
