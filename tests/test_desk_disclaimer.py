"""Risk disclaimer: accepted once per version, recorded with time, same text in the Windows installer."""

import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from desk import disclaimer as dis
from desk.settings import Settings

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("BHARAT_DESK_HOME", str(tmp_path / "desk"))


def test_accept_records_version_time_and_history(tmp_path):
    store = dis.Disclaimer(tmp_path / "disclaimer.json")
    assert store.status()["accepted"] is False and store.status()["accepted_at"] is None
    out = store.accept(dis.VERSION, who="arvind", client="1.2.3.4", agent="UA")
    assert out["accepted"] is True and out["accepted_at"]
    record = json.loads((tmp_path / "disclaimer.json").read_text())
    assert record["version"] == dis.VERSION and record["history"][-1]["user"] == "arvind"
    with pytest.raises(ValueError):
        store.accept(dis.VERSION + 1)


def test_new_version_asks_again(tmp_path, monkeypatch):
    store = dis.Disclaimer(tmp_path / "disclaimer.json")
    store.accept(dis.VERSION)
    monkeypatch.setattr(dis, "VERSION", dis.VERSION + 1)
    assert store.status()["accepted"] is False
    store.accept(dis.VERSION)
    assert store.status()["accepted"] is True
    assert len(json.loads((tmp_path / "disclaimer.json").read_text())["history"]) == 2


def test_broken_file_means_not_accepted(tmp_path):
    (tmp_path / "disclaimer.json").write_text("{not json")
    assert dis.Disclaimer(tmp_path / "disclaimer.json").status()["accepted"] is False


def test_installer_text_matches_the_app():
    """Raise VERSION and run `python -c "from desk.disclaimer import plain_text; ..."` to refresh DISCLAIMER.txt."""
    shipped = (ROOT / "desktop/app/src-tauri/DISCLAIMER.txt").read_bytes().decode("ascii")
    assert shipped == dis.plain_text()
    conf = json.loads((ROOT / "desktop/app/src-tauri/tauri.conf.json").read_text())
    assert conf["bundle"]["licenseFile"] == "DISCLAIMER.txt"


def test_api_state_and_accept(tmp_path):
    from fastapi.testclient import TestClient

    from desk.server import create_app

    app = create_app(settings=Settings(tmp_path / "settings.json"), token="t",
                     fetch=lambda symbol, interval="1d": None)
    with TestClient(app, headers={"X-Desk-Token": "t"}) as client:
        info = client.get("/api/state").json()["disclaimer"]
        assert info["accepted"] is False and info["version"] == dis.VERSION and len(info["points"]) == 7
        assert client.post("/api/disclaimer/accept", json={"version": 0}).status_code >= 400
        assert client.post("/api/disclaimer/accept", json={"version": dis.VERSION}).json()["accepted"] is True
        assert client.get("/api/state").json()["disclaimer"]["accepted"] is True
