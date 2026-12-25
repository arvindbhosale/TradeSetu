"""Manual backtests on the Option Simulator (desk/simlog.py): recording a trade, keeping it, and the results."""

import io
import json
from datetime import date

import pytest
from openpyxl import load_workbook

from desk import simlog
from desk.charges import order_charges
from tests.test_desk_simulator import EXPIRY, day_file, history, sim  # noqa: F401  (fixtures)


def leg(side="S", strike=26000, entry_at="2026-01-07T10:16", entry=134.9, lots=1, kind="CE", exits=(), **more):
    return {"id": "a", "side": side, "lots": lots, "kind": kind, "strike": strike, "expiry": EXPIRY.isoformat(),
            "entry": entry, "entry_at": entry_at, "exits": list(exits), **more}


def test_open_lots_close_at_the_clock_with_charges_and_sources(sim):  # noqa: F811
    got = simlog.record(sim, "NIFTY", "2026-01-07T11:00", [leg()], 65)
    row = got["rows"][0]
    exit_price = row["exits"][0]["price"]
    assert row["exits"][0] == {"lots": 1, "price": exit_price, "at": "2026-01-07T11:00", "src": "real"}
    assert got["pnl"] == pytest.approx((134.9 - exit_price) * 65, abs=0.01)
    fees = order_charges("SELL", 65, 134.9, "NRML", "NFO").total + order_charges("BUY", 65, exit_price, "NRML", "NFO").total
    assert got["charges"] == pytest.approx(fees, abs=0.01)
    assert row["entry_src"] == "real" and not got["model"] and got["margin"] > 50_000
    assert row["delta"] < 0 and (got["opened"], got["closed"]) == ("2026-01-07T10:16", "2026-01-07T11:00")


def test_part_exits_typed_prices_and_model_prices(sim):  # noqa: F811
    part = {"lots": 1, "price": 5.0, "at": "2026-01-07T10:30"}
    got = simlog.record(sim, "NIFTY", "2026-01-07T11:00", [leg(lots=3, exits=[part]), leg("B", 27500, entry=1.0), leg(on=False)], 65)
    assert len(got["rows"]) == 2 and [x["lots"] for x in got["rows"][0]["exits"]] == [1, 2]
    assert got["rows"][0]["exits"][0]["src"] == "typed"
    assert got["model"]                       # 27,500 is outside the stored strikes


def test_a_bought_option_left_to_expire_pays_stt_only(sim, monkeypatch):  # noqa: F811
    real = sim.spot_at
    monkeypatch.setattr(sim, "spot_at", lambda u, m: (26200.0, "test") if m.date() >= EXPIRY else real(u, m))
    got = simlog.record(sim, "NIFTY", "2026-01-14T10:00", [leg("B")], 65)
    row = got["rows"][0]
    assert row["exits"][0] == {"lots": 1, "price": 200.0, "at": "2026-01-13T15:29", "src": "expired"}
    assert got["charges"] == pytest.approx(order_charges("BUY", 65, 134.9, "NRML", "NFO").total + 200 * 65 * 0.0015, abs=0.01)
    future = simlog.record(sim, "NIFTY", "2026-01-14T10:00", [leg("B", 0, entry=26100, kind="FUT")], 65)
    assert future["pnl"] == pytest.approx(100 * 65)


@pytest.mark.parametrize("legs,at", [([], "2026-01-07T11:00"), (None, "2026-01-07T11:00"), ([leg(on=False)], "2026-01-07T11:00"),
                                     ([leg()], "2026-01-07T10:16"), ([leg()], "2026-01-07T10:00"), (["x"], "2026-01-07T11:00"),
                                     ([leg(exits=[{"lots": 1, "price": 1, "at": "2026-01-07T10:00"}])], "2026-01-07T11:00")])
def test_unfinished_or_bad_trades_are_refused(sim, legs, at):  # noqa: F811
    with pytest.raises(ValueError):
        simlog.record(sim, "NIFTY", at, legs, 65)


def trade(pnl, opened, closed, margin=100_000.0, charges=0.0, **more):
    row = {"side": "S", "lots": 1, "kind": "CE", "strike": 26000.0, "expiry": "2026-03-31", "entry": 100.0, "entry_at": opened, "entry_src": "real",
           "exits": [{"lots": 1, "price": 90.0, "at": closed, "src": "real"}], "exit": 90.0, "exit_at": closed, "points": 10.0, "pct": 10.0,
           "delta": -0.5, "pnl": pnl, "charges": charges}
    return {"id": f"{opened}{pnl}", "name": "", "notes": "", "underlying": "NIFTY", "lot_size": 65, "multiplier": 1, "legs": [], "at": closed,
            "opened": opened, "closed": closed, "rows": [row], "pnl": pnl, "charges": charges, "margin": margin, "model": False, **more}


def day(n, clock="15:00", month=1):
    return f"2026-{month:02d}-{n:02d}T{clock}"


def test_results_over_the_period():
    pnls = [1000, 2000, -500, -1500, -1000, 0, -200, 4000]
    trades = [trade(p, day(i + 1, "10:00"), day(i + 1)) for i, p in enumerate(pnls)]
    r = simlog.results(list(reversed(trades)), charges=False)          # whatever the order they were added in
    s = r["stats"]
    assert (s["trades"], s["won"], s["lost"], s["flat"]) == (8, 3, 4, 1)
    assert s["pnl"] == 3800 and s["average"] == 475 and s["best"] == 4000 and s["worst"] == -1500
    assert s["won_pct"] == 37.5 and s["lost_pct"] == 50 and s["average_win"] == 2333.33 and s["average_loss"] == -800
    assert s["drawdown"] == -3200 and s["drawdown_from"] == day(2) and s["drawdown_to"] == day(7)
    assert (s["longest_win"], s["longest_loss"]) == (2, 3)             # the trade at zero ends a run
    assert s["margin"] == 100_000 and s["return_pct"] == 3.8 and s["profit_factor"] == 2.19
    assert (s["from"], s["to"]) == (day(1, "10:00"), day(8)) and r["curve"][-1]["total"] == 3800
    assert any("too few" in n for n in r["notes"]) and any("One trade made" in n for n in r["notes"])


def test_charges_can_turn_a_win_into_a_loss_and_months_add_up():
    trades = [trade(50, day(5, "10:00"), day(5), charges=80), trade(500, day(30, "10:00"), day(2, month=2), charges=80)]
    after, before = simlog.results(trades), simlog.results(trades, charges=False)
    assert after["stats"]["won"] == 1 and before["stats"]["won"] == 2
    assert after["stats"]["pnl"] == 390 and after["stats"]["charges"] == before["stats"]["charges"] == 160
    assert [(m["month"], m["pnl"]) for m in after["months"]] == [("2026-01", -30), ("2026-02", 420)]


def test_overlapping_trades_need_the_sum_of_their_margins():
    held = [trade(-1000, day(1), day(9)), trade(-1000, day(5), day(9)), trade(1000, day(9), day(10))]
    r = simlog.results(held, charges=False)
    assert r["stats"]["margin"] == 200_000                             # the third opens as the first two close
    assert [p["trades"] for p in r["curve"]] == [0, 2, 1] and r["stats"]["drawdown"] == -2000


def test_model_price_part_is_told_apart_and_empty_backtest():
    r = simlog.results([trade(100, day(1), day(2)), trade(900, day(3), day(4), model=True)])
    assert any("1 of 2 trades use model prices" in n and "₹900" in n and "₹100" in n for n in r["notes"])
    assert simlog.results([])["stats"] is None
    assert any("Every trade uses model" in n for n in simlog.results([trade(1, day(1), day(2), model=True)])["notes"])
    assert [simlog._rupees(v) for v in (0, 950, -1234, 120060, 12345678)] == ["₹0", "₹950", "−₹1,234", "₹1,20,060", "₹1,23,45,678"]


def test_store_keeps_moves_copies_and_refuses_doubles(tmp_path):
    store = simlog.SimTests(tmp_path / "t.json")
    a, b = store.create("Condor")["id"], store.create("Straddle")["id"]
    with pytest.raises(ValueError, match="already have"):
        store.create(" condor ")
    one = store.put_trade(a, trade(100, day(1), day(2)), "first")
    with pytest.raises(ValueError, match="already in"):
        store.put_trade(a, trade(100, day(1), day(2)))
    changed = store.put_trade(a, trade(100, day(1), day(2)), "renamed", "why", one["id"])
    assert changed["id"] == one["id"] and len(store.get(a)["trades"]) == 1
    store.change_trade(a, one["id"], copy_to=b)
    assert store.get(b)["trades"][0]["id"] != one["id"]
    with pytest.raises(ValueError, match="already in"):
        store.change_trade(a, one["id"], move_to=b)
    store.delete_trade(b, store.get(b)["trades"][0]["id"])
    store.change_trade(a, one["id"], move_to=b, notes="moved")
    assert not store.get(a)["trades"] and store.get(b)["trades"][0]["notes"] == "moved"
    store.delete(a)
    with pytest.raises(KeyError):
        store.get(a)
    assert [p.name for p in tmp_path.iterdir()] == ["t.json"]


def test_a_damaged_file_is_never_overwritten(tmp_path):
    path = tmp_path / "t.json"
    path.write_text('{"tests": [')
    with pytest.raises(ValueError, match="could not be read"):
        simlog.SimTests(path).create("x")
    assert path.read_text() == '{"tests": ['


def test_workbook_has_every_trade_and_no_formula_from_a_name():
    test = {"name": "=1+1", "trades": [trade(100, day(1), day(2), charges=10), trade(-50, day(3), day(4))]}
    wb = load_workbook(io.BytesIO(simlog.workbook(test)))
    assert wb.sheetnames == ["Results", "Trades", "Positions", "Months"]
    assert wb["Results"]["A1"].data_type == "s"
    assert [wb["Trades"].cell(r, 7).value for r in (5, 6)] == [90, -50]
    load_workbook(io.BytesIO(simlog.workbook({"name": "empty", "trades": []})))


def test_api(tmp_path):
    from fastapi.testclient import TestClient

    from desk.server import create_app
    from desk.settings import Settings

    app = create_app(settings=Settings(tmp_path / "settings.json"), token="t", fetch=lambda *a, **k: None)
    app.state.sim_history.path = tmp_path / "sim.db"
    app.state.sim_history.store("NIFTY", app.state.sim_history.parse(day_file(date(2026, 1, 7)), lambda d: EXPIRY))
    with TestClient(app, headers={"X-Desk-Token": "t"}) as client:
        test = client.post("/api/sim/tests", json={"name": "Condor / 2026"}).json()["id"]
        body = {"underlying": "NIFTY", "at": "2026-01-07T11:00", "legs": [leg()], "lot_size": 65, "name": "one"}
        added = client.post(f"/api/sim/tests/{test}/trades", json=body).json()
        assert added["trades"] == 1 and added["name"] == "Condor / 2026"
        assert client.post(f"/api/sim/tests/{test}/trades", json=body).status_code == 400
        assert client.post("/api/sim/tests/nope/trades", json=body).status_code == 404
        got = client.get(f"/api/sim/tests/{test}").json()
        assert got["stats"]["trades"] == 1 and got["stats"]["pnl"] == added["pnl"]
        assert client.get(f"/api/sim/tests/{test}?charges=false").json()["stats"]["pnl"] == added["trade"]["pnl"]
        file = client.get(f"/api/sim/tests/{test}/export.xlsx")
        assert file.status_code == 200 and 'filename="manual-backtest-condor-2026.xlsx"' in file.headers["content-disposition"]
        trade_url = f"/api/sim/tests/{test}/trades/{added['trade']['id']}"
        assert client.post(trade_url, json={"notes": "n"}).json()["notes"] == "n"
        assert client.post(f"/api/sim/tests/{test}", json={"name": "B"}).json()["name"] == "B"
        assert client.delete(trade_url).status_code == 200 and client.delete(trade_url).status_code == 404
        assert client.delete(f"/api/sim/tests/{test}").status_code == 200
        assert client.get("/api/sim/tests").json() == {"items": []}
        assert json.dumps(got)
