"""My strategy in Pro Scalper: the builder's strategy on index options, CE on the Buy side, PE on the Sell-short side."""

from datetime import datetime

import pandas as pd
import pytest

from desk import market
from desk.custom import CustomStrategies
from desk.rulewatch import RulesWatch
from tests.test_desk_emaretest import FakeScalper


def _frame(rows, day="2026-12-07"):
    """Two flat days, then today's 5-minute candles."""
    flat = []
    for d in ("2026-12-03", "2026-12-04"):
        flat += [(pd.Timestamp(d) + pd.Timedelta(hours=9, minutes=15 + 5 * k), (25000, 25002, 24998, 25000)) for k in range(75)]
    today = [(pd.Timestamp(day) + pd.Timedelta(hours=9, minutes=15 + 5 * k), r) for k, r in enumerate(rows)]
    index = pd.DatetimeIndex([t for t, _ in flat + today])
    return pd.DataFrame([dict(zip(("Open", "High", "Low", "Close"), r, strict=True)) for _, r in flat + today],
                        index=index).assign(Volume=0.0)


UP = {"left": {"indicator": "close"}, "op": "crosses_above", "right": {"indicator": "prev_day_high"}}
DOWN = {"left": {"indicator": "close"}, "op": "crosses_below", "right": {"indicator": "prev_day_low"}}
PLAN = {"entry": {"kind": "stop", "level": {"indicator": "high"}, "short_level": {"indicator": "low"}, "valid": 2},
        "stop": {"kind": "points", "value": 20}, "target": {"kind": "r", "value": 2}}


def _watch(tmp_path, rows, spot, now="2026-12-07 09:31"):
    library = CustomStrategies(tmp_path / "custom.json")
    saved = library.save({"name": "PDH break", "entry": {"match": "all", "rules": [UP]},
                          "short_entry": {"match": "all", "rules": [DOWN]}, "plan": PLAN})
    clock = {"now": datetime.strptime(now, "%Y-%m-%d %H:%M").replace(tzinfo=market.IST)}
    frame = {"f": _frame(rows)}
    scalper = FakeScalper(spot)
    w = RulesWatch(scalper, lambda instrument, interval, start, end: frame["f"], library,
                   path=tmp_path / "rulewatch.json", now=lambda: clock["now"])
    w.set_settings({"enabled": True, "strategy": saved["key"], "start": "09:15"})
    return w, scalper, clock, frame


def test_buy_side_order_fills_when_the_index_passes_the_level(tmp_path, monkeypatch):
    monkeypatch.setattr(market, "HOLIDAYS", set())
    rows = [(25000, 25001, 24999, 25000), (25000, 25010, 24999, 25008)]          # 09:20 closes above yesterday's 25002
    w, scalper, clock, _ = _watch(tmp_path, rows, spot=25009.0, now="2026-12-07 09:26")
    v = w.view()
    assert v["pending"]["side"] == 1 and v["pending"]["level"] == 25010 and v["ready"] is False
    scalper.spot = 25011.0
    v = w.view()
    assert v["ready"] and v["plan"]["option"] == "CE" and v["plan"]["stop"] == pytest.approx(24991)
    w.take("paper", v["pending"]["signal"])
    raw, note = scalper.orders[0]
    assert raw["kind"] == "ce" and raw["stop"] == {"unit": "points", "value": 20.0}
    assert raw["target"] == {"unit": "points", "value": 40.0} and note.startswith("My strategy PDH break: Buy")
    with pytest.raises(ValueError, match="already open"):
        w.take("paper")


def test_sell_short_side_buys_a_put_and_auto_live_needs_the_switch(tmp_path, monkeypatch):
    monkeypatch.setattr(market, "HOLIDAYS", set())
    rows = [(25000, 25001, 24999, 25000), (25000, 25001, 24990, 24992)]          # closes below yesterday's 24998
    w, scalper, clock, _ = _watch(tmp_path, rows, spot=24989.0, now="2026-12-07 09:26")
    w.set_settings({"when": "auto"})
    scalper.is_armed = {"live": True}
    w.tick()
    assert not scalper.orders                                       # live needs "Place live trades by itself"
    w.set_settings({"live_auto": True})
    w.tick()
    raw, note = scalper.orders[0]
    assert raw["mode"] == "live" and raw["kind"] == "pe" and "Sell short" in note


def test_exit_rule_sells_and_signals_are_not_taken_twice(tmp_path, monkeypatch):
    monkeypatch.setattr(market, "HOLIDAYS", set())
    library_rows = [(25000, 25001, 24999, 25000), (25000, 25010, 24999, 25008)]
    w, scalper, clock, frame = _watch(tmp_path, library_rows, spot=25011.0, now="2026-12-07 09:26")
    spec = w.library.list()[0]
    w.library.save({**{k: spec[k] for k in ("name", "entry", "short_entry", "plan")},
                    "exit": {"match": "any", "rules": [{"left": {"indicator": "close"}, "op": "<", "right": {"value": 25005}}]}},
                   spec["id"])
    w._cache = None
    w.take("paper")
    scalper.state["positions"][0]["opened"] = "09:26:00"
    frame["f"] = _frame(library_rows + [(25011, 25015, 25000, 25003)])
    clock["now"] = clock["now"].replace(minute=31)
    w._cache = None
    w.tick()
    assert scalper.exits and "exit rule on the 09:25 candle" in scalper.exits[0][1]
    with pytest.raises(ValueError, match="No entry is due"):
        w.take("paper")


def test_settings_are_checked(tmp_path, monkeypatch):
    monkeypatch.setattr(market, "HOLIDAYS", set())
    w, *_ = _watch(tmp_path, [(25000, 25001, 24999, 25000)], spot=25000.0)
    for bad in ({"when": "always"}, {"lots": 0}, {"underlying": "XYZ"}, {"timeframe": "2h"},
                {"strategy": "ema_cross"}, {"start": "15:20"}):
        with pytest.raises(ValueError):
            w.set_settings(bad)
