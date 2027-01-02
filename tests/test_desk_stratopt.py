"""Strategy optimizer: variations of one strategy, the search, the locked months, the workbook and the API."""

import io
import json
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import openpyxl
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from desk import custom, data, market, stratopt, variants
from desk.backtest import BacktestParams, run_strategy
from desk.server import create_app
from desk.settings import Settings
from desk.strategies import STRATEGIES

HEADERS = {"X-Desk-Token": "t"}
DAYS, PER_DAY = 200, 75


class Library:
    def strategy(self, key):
        return STRATEGIES[key]


def candles(seed: int = 1, edge: float = 0.0, days: int = DAYS, end: str = "2026-12-31") -> pd.DataFrame:
    """5-minute candles of pure chance; with ``edge`` each day also drifts one way, which a trend rule can catch."""
    rng = np.random.default_rng(seed)
    moves = rng.normal(0, 0.00035, (days * PER_DAY, 4)) + np.repeat(rng.choice([-1, 1], days) * edge / PER_DAY / 4, PER_DAY)[:, None]
    path = 1000 * np.exp(np.cumsum(moves.ravel())).reshape(-1, 4)
    index = pd.DatetimeIndex([d + pd.Timedelta(minutes=555 + 5 * i) for d in pd.bdate_range(end=end, periods=days) for i in range(PER_DAY)])
    return pd.DataFrame({"Open": path[:, 0], "High": path.max(1), "Low": path.min(1), "Close": path[:, -1],
                         "Volume": rng.integers(1000, 9000, len(path)).astype(float)}, index=index)


def setup(base, raw, bars):
    axes = stratopt.axes_of(base, raw, trade_end="15:00")
    filters, most = stratopt.filters_of(base, raw, any(a["key"] == "until" for a in axes))
    return stratopt.Space(base, axes, filters, most), *stratopt.split(bars)


def cross(**more):
    return variants.base(Library(), "example:ema_vwap", {}, "5m", futures=False, shorts=False, **{"stop": 0.5, "rr": 2, **more})


CFG = {"kind": "stock", "capital": 1e5, "stock": {"capital": 1e5, "slippage_bps": 5}, "holidays": [], "direction": "long"}
RAW = {"settings": {"ema.period.@9": [5, 13, 4]}, "stops": [0.4, 0.8, 0.4], "rr": [1, 3, 1], "no_target": True,
       "until": ["13:00"], "filters": ["ema200", "adx25"], "max_filters": 1}


# -- variations ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("key", sorted(variants.AS_RULES))
def test_built_in_strategies_written_as_rules_hold_the_same_candles(key):
    bars = candles(4, 0.01, days=60)
    rules = custom.inline({**variants.as_rules(key), "name": "x"})
    mine, theirs = rules.signal(bars), STRATEGIES[key].signal(bars)
    assert theirs.abs().sum() > 0
    pd.testing.assert_series_equal(mine.clip(lower=0).astype(float), theirs.clip(lower=0).astype(float), check_names=False)


def test_risk_reward_filters_and_time_are_built_into_the_variation():
    base = cross()
    v = {**variants.original(base), "set": {"ema.period.@9": 11}, "stop": 0.4, "target": ["rr", 3], "until": "13:00", "filters": ["ema200"]}
    built = variants.build(base, v)
    assert (built["stop"], built["rr"], built["target"]) == (0.4, 3.0, 1.2)           # 1:3 on 0.4% sells at +1.2%
    assert len(built["spec"]["entry"]["rules"]) == 3 and '"period": 9' not in json.dumps(built["spec"])
    assert "Risk:reward 1:3" in variants.text(base, v) and "EMA length 11" in variants.text(base, v)
    run = run_strategy(candles(2, 0.01, 60), custom.inline(built["spec"]), {}, BacktestParams(capital=1e5, intraday=True))
    assert run["trades"] and all(str(t["entry_date"])[11:16] <= "13:00" for t in run["trades"])
    assert variants.build(cross(stop=0), {**v, "stop": variants.OWN}) is None          # risk:reward needs a stoploss


def test_a_fast_average_stays_shorter_than_the_slow_one():
    base = variants.base(Library(), "ema_cross", {}, "5m", futures=False, shorts=False)
    keys = [s.key for s in base.settings_cache()]
    v = {**variants.original(base), "set": dict(zip(keys, (30, 20), strict=True))}
    assert variants.build(base, v) is None


def test_bad_ranges_are_refused():
    base = cross()
    for raw in ({"settings": {"ema.period.@9": [5, 2000, 1]}}, {"stops": [0, 1, 0.2]}, {"rr": [1, 3, 0]}, {"settings": {"nope": [1, 2, 1]}},
                {"intervals": ["7m"]}, {"until": ["25:00"]}):
        with pytest.raises(ValueError):
            stratopt.axes_of(base, raw, trade_end="15:00")
    with pytest.raises(ValueError):
        stratopt.filters_of(base, {"filters": ["nope"]}, False)


# -- the search ---------------------------------------------------------------------------------------------------

def search(bars, tests=40, raw=RAW, **more):
    base = cross()
    space, cut_bars, cut = setup(base, raw, {"5m": bars})
    return stratopt.optimise(base, space, cut_bars, cut, CFG, tests=tests, **more)


def test_a_real_edge_passes_and_the_locked_months_are_opened_once():
    opened = []
    found = search(candles(1, 0.03), on_open=lambda: opened.append(1))
    f = found["funnel"]
    assert opened == [1] and 1 <= f["passed"] <= f["opened"] <= stratopt.FINALISTS
    assert f["tested"] == len(found["rows"]) >= f["enough"] >= f["profitable"]
    best = found["finals"][0]
    assert best["passed"] and best["locked"]["ret"] > 0 and best["build"]["spec"]
    assert found["original"]["locked"]["trades"] > 0 and found["nothing"] is None


def test_chance_prices_are_told_as_nothing_held_up():
    opened = []
    found = search(candles(3), on_open=lambda: opened.append(1))
    assert found["passed"] == 0 and found["nothing"]["reasons"]
    assert bool(opened) == bool(found["funnel"]["opened"])


def test_variations_are_chosen_without_seeing_the_locked_months():
    """Other prices after the cut change no row of the search."""
    first, other = candles(1, 0.03), candles(1, 0.03)
    _, _, cut = setup(cross(), RAW, {"5m": first})
    late = other.index >= cut
    other.loc[late, ["Open", "High", "Low", "Close"]] *= np.linspace(1, 0.5, late.sum())[:, None]
    a, b = search(first), search(other)
    assert a["rows"] == b["rows"] and [f["text"] for f in sorted(a["finals"], key=lambda f: f["name"])] == [
        f["text"] for f in sorted(b["finals"], key=lambda f: f["name"])]


def test_stop_keeps_the_results_and_off_ends_the_run():
    bars, seen = candles(1, 0.03, 120), []
    found = search(bars, tests=300, raw={**RAW, "settings": {"ema.period.@9": [5, 23, 2]}, "max_filters": 2},
                   progress=seen.append, stopped=lambda: bool(seen and seen[-1]["done"] >= 32))
    assert found["stopped_early"] and 32 <= found["tested"] < 200
    with pytest.raises(stratopt.Cancelled):
        search(bars, cancelled=lambda: True)


def test_it_waits_while_a_live_algo_needs_the_computer(monkeypatch):
    waits = []
    # Only this module's clock: patching time.sleep itself also reaches threads other tests left running.
    monkeypatch.setattr(stratopt, "time", SimpleNamespace(sleep=waits.append, monotonic=time.monotonic))
    said = []
    search(candles(1, 0.03, 120), tests=5, blocked=lambda: len(waits) < 3, log=said.append)
    assert len(waits) == 3 and any(m.startswith("Paused: the market is open") for m in said)


def test_judge_and_short_history():
    good = {"trades": 30, "ret": 5.0, "fall": -3.0}
    assert stratopt.judge(good, good)[0]
    assert not stratopt.judge(good, {**good, "ret": -0.1})[0]
    assert not stratopt.judge(good, {**good, "trades": 2})[0]
    assert not stratopt.judge(good, {**good, "fall": -20.0})[0]
    with pytest.raises(ValueError, match="trading days"):
        stratopt.split({"5m": candles(days=40)})


def test_opening_the_same_locked_months_again_is_counted(tmp_path):
    path = tmp_path / "runs.json"
    stratopt.remember_opening(path, "TCS.NS", "2026-06-01", "2026-12-31", "A", "2027-01-02 10:00")
    assert len(stratopt.opened_before(path, "TCS.NS", "2026-07-01", "2026-12-31")) == 1
    assert not stratopt.opened_before(path, "INFY.NS", "2026-07-01", "2026-12-31")
    assert not stratopt.opened_before(path, "TCS.NS", "2025-01-01", "2025-06-01")
    path.write_text("{broken")
    assert stratopt.opened_before(path, "TCS.NS", "2026-07-01", "2026-12-31") == []


# -- the API ------------------------------------------------------------------------------------------------------

BODY = {"strategy": "example:ema_vwap", "kind": "stock", "symbol": "RELIANCE", "interval": "5m", "trade_type": "intraday", "start": "2026-01-01",
        "end": "2026-12-31", "capital": 100000, "now": {"stop": 0.5, "rr": 2}, "tests": 300, "others": True, **RAW}


@pytest.fixture
def client(tmp_path, monkeypatch):
    for name in ("BHARAT_DESK_HOME", "TRADESETU_HOME"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv("DESK_SCAN_WORKERS", "1")
    bars = candles(1, 0.03)
    daily = bars.groupby(bars.index.normalize()).agg({"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"})
    monkeypatch.setattr(data, "bars_for", lambda symbol, interval="1d", *a, **k: daily if interval == "1d" else bars)
    app = create_app(settings=Settings(tmp_path / "settings.json"), token="t", fetch=lambda *a, **k: daily)
    return TestClient(app, headers=HEADERS)


def finish(client, job):
    for _ in range(600):
        view = client.get(f"/api/jobs/{job['id']}").json()
        if view["status"] not in ("queued", "running"):
            return view
        time.sleep(0.1)
    raise AssertionError("the run did not end")


def test_setup_run_workbook_and_a_paper_algo(client):
    about = client.post("/api/optimizer/setup", json=BODY).json()
    assert about["settings"][0]["key"] == "ema.period.@9" and about["until"] == "15:00" and about["opened_before"] == []
    started = client.post("/api/optimizer", json=BODY)
    assert started.status_code == 200, started.text
    view = finish(client, started.json()["job"])
    assert view["status"] == "done", view["error"]
    result = view["result"]
    assert result["passed"] >= 1 and "rows" not in result and len(result["finals"][0]["others"]) == 5
    book = openpyxl.load_workbook(io.BytesIO(client.get(result["workbook"]).content))
    assert book.sheetnames == ["Best variations", "Read me", "What helped", "All variations"]
    assert book["All variations"].max_row > result["tested"]
    assert client.get("/api/optimizer/000000000000.xlsx").status_code == 404
    assert len(client.post("/api/optimizer/setup", json=BODY).json()["opened_before"]) == 1

    b = result["finals"][0]["build"]
    saved = client.post("/api/strategies", json={**b["spec"], "name": "Variation A"}).json()
    made = client.post("/api/algos", json={"name": "From the optimizer", "symbol": result["instrument"], "strategy": saved["key"], "strategy_params": {},
                                          "interval": b["interval"], "trade_type": "intraday", "budget": 50000, "mode": "paper",
                                          "exits": {"unit": "pct", "stop_loss": b["stop"], "target": b["target"]}})
    assert made.status_code == 200, made.text


def test_bad_requests_say_what_is_wrong(client):
    for change, words in (({"tests": 500}, "variations"), ({"now": {"target": 1, "rr": 2}}, "not both"), ({"now": 3}, "object"),
                          ({"end": "2025-01-01"}, "after the start"), ({"kind": "options"}, "index future"), ({"strategy": "nope"}, ""),
                          ({"settings": {}, "stops": None, "rr": None, "no_target": False, "until": [], "filters": []}, "Nothing to test")):
        answer = client.post("/api/optimizer", json={**BODY, **change})
        assert answer.status_code == 400 and words in answer.json()["error"], (change, answer.text)


def test_it_does_not_start_in_market_hours_while_a_live_algo_runs(client, monkeypatch):
    state = client.app.state
    monkeypatch.setattr(state.desk, "_now", lambda: datetime(2026, 12, 30, 11, 0, tzinfo=market.IST))
    assert client.get("/api/optimizer/options").json()["busy"] == ""                     # nothing is live
    state.algos.extra_live.append(lambda: ["Nifty straddle"])
    answer = client.post("/api/optimizer", json=BODY)
    assert answer.status_code == 400 and "Nifty straddle is running live" in answer.json()["error"]
    monkeypatch.setattr(state.desk, "_now", lambda: datetime(2026, 12, 30, 16, 0, tzinfo=market.IST))
    assert client.get("/api/optimizer/options").json()["busy"] == ""


def test_the_switch_is_on_by_default_and_off_refuses_it(client):
    rows = client.get("/api/features").json()["features"]
    assert next(f for f in rows if f["id"] == "optimizer")["state"] == "on"
    assert client.get("/api/optimizer/options").status_code == 200
    client.put("/api/features", json={"changes": {"optimizer": False}, "when_closed": False})
    for path in ("/api/optimizer", "/api/optimizer/setup"):
        answer = client.post(path, json=BODY)
        assert answer.status_code == 409 and "switched off in Settings" in answer.json()["error"]
    client.put("/api/features", json={"changes": {"optimizer": True}, "when_closed": False})
    assert client.post("/api/optimizer/setup", json=BODY).status_code == 200


def test_the_page_loads_it_and_the_offline_copy_has_it(client):
    page, worker = client.get("/").text, client.get("/sw.js").text
    static = Path(data.__file__).parent / "static"
    for name in ("optimizer.js", "optimizer.css"):
        assert f"/static/{name}" in page and f"/static/{name}" in worker and (static / name).exists()
    assert 'value="optimizer"' in page and 'id="bt-optimizer"' in page
