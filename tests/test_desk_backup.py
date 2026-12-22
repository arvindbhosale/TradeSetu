"""All data as one file, and the way back on another server: desk/backup.py."""

import copy
import json
import sqlite3
import threading
import time
import zipfile

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

import tradingagents.dataflows.config as config_module  # noqa: E402
from desk import backup  # noqa: E402
from desk.app import _start_engines  # noqa: E402
from desk.auth import Auth, hash_password  # noqa: E402
from desk.server import create_app  # noqa: E402
from desk.settings import DEFAULTS, Settings  # noqa: E402

pytestmark = pytest.mark.unit
PASSWORD = "correct horse battery"
CANARY = "canary-secret"


def use(monkeypatch, root):
    monkeypatch.setenv("BHARAT_DESK_HOME", str(root / "desk"))
    monkeypatch.setenv("TRADINGAGENTS_RESULTS_DIR", str(root / "results"))
    monkeypatch.setenv("TRADINGAGENTS_CACHE_DIR", str(root / "cache"))
    monkeypatch.setenv("TRADINGAGENTS_MEMORY_LOG_PATH", str(root / "memory" / "trading_memory.md"))
    return root


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    use(monkeypatch, tmp_path / "old")
    monkeypatch.setattr(backup, "RESERVE_BYTES", 0)
    saved = copy.deepcopy(config_module._config)
    yield
    config_module._config = saved


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def fill(root, rows=20_000):
    desk = root / "desk"
    put(desk / "settings.json", json.dumps({
        "max_order_value": 77_000.0, "api_keys": {"TELEGRAM_BOT_TOKEN": CANARY + "1"},
        "broker_keys": {"kotak": {"totp_secret": CANARY + "2"}}, "kite_connect": {"api_key": "k", "api_secret": CANARY + "3"},
        "delta_exchange": {"api_key": CANARY + "4", "api_secret": CANARY + "5", "testnet": False, "inr_rate": 91.0},
        "mcp": {"mcpServers": {"kite": {"url": "https://x/?key=" + CANARY + "6"}}}, "some_future_token": CANARY + "7"}))
    put(desk / "telegram-control.json", json.dumps({"enabled": True, "pin_hash": CANARY + "8", "pin_salt": "s"}))
    for name in backup.SIGN_IN_FILES:
        put(desk / name, json.dumps({"secret": CANARY + "9"}))
    put(desk / "algos.json", "[]")
    put(desk / "fills.jsonl", '{"a": 1}\n{"b": 2}\n')
    put(desk / "prices" / "RELIANCE.csv", "Date,Close\n2026-12-21,1500\n")
    put(desk / "indexflow" / "2026-12-21" / "minutes.jsonl", "{}\n")
    put(root / "results" / "INFY" / "report.md", "report")
    put(root / "cache" / "x.csv", "a\n")
    put(root / "memory" / "trading_memory.md", "memory")
    put(root / "memory" / "holiday-photo.txt", "not the desk's")
    db = sqlite3.connect(desk / "option_history.db")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("CREATE TABLE a (n INTEGER PRIMARY KEY, x TEXT)")
    db.execute("CREATE TABLE b (n INTEGER PRIMARY KEY, x TEXT)")
    for table in "ab":
        db.executemany(f"INSERT INTO {table} VALUES (?, ?)", ((i, "x" * 200) for i in range(rows)))
    db.commit()
    return db


def make(password=""):
    jobs = backup.Backups()
    jobs.start(password)
    jobs.wait()
    assert jobs.job["error"] is None, jobs.job
    return jobs, backup.home() / backup.FOLDER / "out" / jobs.status()["file"]["name"]


def restore(monkeypatch, root, file, password=""):
    """What the page does on a new server, then the restart."""
    use(monkeypatch, root)
    restarted = []
    jobs = backup.Backups(restart=lambda: restarted.append(True))
    raw = file.read_bytes()
    at = jobs.upload_begin(file.name, len(raw))["received"]
    while at < len(raw):
        at = jobs.upload_chunk(at, raw[at:at + 100_000])["received"]
    jobs.describe()
    jobs.restore(password)
    jobs.wait()
    assert jobs.job["error"] is None, jobs.job
    assert restarted and backup.apply_pending() and not backup.apply_pending()
    return root


def test_the_file_holds_everything_and_no_secret(tmp_path):
    fill(tmp_path / "old").close()
    jobs, file = make()
    with zipfile.ZipFile(file) as z:
        names = set(z.namelist())
        everything = b"".join(z.read(n) for n in names)
        manifest = json.loads(z.read("manifest.json"))
    assert {"desk/option_history.db", "desk/prices/RELIANCE.csv", "desk/fills.jsonl", "desk/algos.json", "desk/settings.json",
            "desk/indexflow/2026-12-21/minutes.jsonl", "results/INFY/report.md", "cache/x.csv",
            "memory/trading_memory.md", "README.txt"} <= names
    assert CANARY.encode() not in everything
    assert not any(n.endswith(("-wal", "-shm", ".tmp")) or "holiday" in n or n.startswith("desk/backup") for n in names)
    assert not manifest["warnings"] and "keys.enc" not in names
    assert {f["name"] for f in manifest["files"]} == names - {"README.txt", "manifest.json"}
    assert jobs.status()["file"]["files"] == len(manifest["files"])


def test_no_known_setting_is_mistaken_for_a_secret():
    open_part, taken = backup._split("desk/settings.json", json.dumps(DEFAULTS).encode())
    assert set(taken) == {"api_keys", "broker_keys", "kite_connect", "delta_exchange"}
    assert json.loads(open_part) == DEFAULTS


def test_a_copy_taken_while_the_recorder_writes_is_one_moment(tmp_path):
    db = fill(tmp_path / "old")
    db.close()
    path, stop, written = tmp_path / "old" / "desk" / "option_history.db", threading.Event(), []

    def record():
        mine = sqlite3.connect(path, timeout=5)
        n = 1_000_000
        while not stop.is_set():
            with mine:                                   # both tables in one transaction, always equal
                for table in "ab":
                    mine.execute(f"INSERT INTO {table} VALUES (?, 'new')", (n,))
            n += 1
            written.append(n)
        mine.close()

    writer = threading.Thread(target=record)
    writer.start()
    try:
        while len(written) < 5:
            time.sleep(0.001)
        before = len(written)
        backup.copy_database(path, tmp_path / "copy.db")
        during = len(written) - before
    finally:
        stop.set()
        writer.join()
    assert during > 0                                    # the recorder was not held up
    assert backup.check_database(tmp_path / "copy.db") is None
    with sqlite3.connect(tmp_path / "copy.db") as made:
        a, b = (made.execute(f"SELECT count(*), max(n) FROM {t}").fetchone() for t in "ab")
    assert a == b and a[0] >= 20_000 + 5


def test_a_new_server_gets_everything_back_and_waits(tmp_path, monkeypatch):
    fill(tmp_path / "old").close()
    _, file = make(PASSWORD)
    with zipfile.ZipFile(file) as z:
        assert CANARY.encode() not in b"".join(z.read(n) for n in z.namelist())
    put(tmp_path / "new" / "desk" / "two_factor.json", '{"mine": 1}')
    put(tmp_path / "new" / "desk" / "algos.json", '["what was here"]')
    new = restore(monkeypatch, tmp_path / "new", file, PASSWORD)
    for name in ("fills.jsonl", "algos.json", "prices/RELIANCE.csv", "indexflow/2026-12-21/minutes.jsonl"):
        assert (new / "desk" / name).read_bytes() == (tmp_path / "old" / "desk" / name).read_bytes()
    old_settings, settings = (json.loads((tmp_path / r / "desk" / "settings.json").read_text()) for r in ("old", "new"))
    assert settings == old_settings                      # keys included
    assert json.loads((new / "desk" / "telegram-control.json").read_text())["pin_hash"] == CANARY + "8"
    assert (new / "results" / "INFY" / "report.md").read_text() == "report"
    assert (new / "memory" / "trading_memory.md").read_text() == "memory"
    with sqlite3.connect(new / "desk" / "option_history.db") as db:
        assert db.execute("SELECT count(*) FROM a").fetchone() == (20_000,)
    assert json.loads((new / "desk" / "two_factor.json").read_text()) == {"mine": 1}      # this server's sign-in
    assert not (new / "desk" / "kite-session.json").exists()
    assert (new / "desk" / "backup" / "previous" / "desk" / "algos.json").read_text() == '["what was here"]'
    assert backup.hold()["keys"] is True


def test_without_keys_the_new_desk_keeps_its_own_and_telegram_stays_off(tmp_path, monkeypatch):
    fill(tmp_path / "old").close()
    _, file = make()
    put(tmp_path / "new" / "desk" / "settings.json", json.dumps({"api_keys": {"TELEGRAM_BOT_TOKEN": "own"}}))
    new = restore(monkeypatch, tmp_path / "new", file)
    settings = Settings()
    assert settings.get("api_keys") == {"TELEGRAM_BOT_TOKEN": "own"} and settings.get("max_order_value") == 77_000
    assert settings.get("delta_exchange")["inr_rate"] == 91.0
    assert json.loads((new / "desk" / "telegram-control.json").read_text())["enabled"] is False     # it had a PIN


def test_webhooks_come_back_with_an_address_only_the_keys_carry():
    raw = json.dumps({"hooks": [{"id": "h1", "token": CANARY}], "keys": [{"hash": "x"}]}).encode()
    open_part, taken = backup._split("desk/automation.json", raw)
    assert CANARY.encode() not in open_part
    assert json.loads(backup._join("desk/automation.json", open_part, taken, None)) == json.loads(raw)
    fresh = json.loads(backup._join("desk/automation.json", open_part, None, None))["hooks"][0]["token"]
    assert len(fresh) > 20 and fresh != CANARY


def test_a_wrong_password_a_foreign_file_and_a_cut_file_change_nothing(tmp_path, monkeypatch):
    fill(tmp_path / "old", rows=10).close()
    _, file = make(PASSWORD)
    use(monkeypatch, tmp_path / "new")
    jobs = backup.Backups(restart=lambda: pytest.fail("must not restart"))

    def send(raw):
        jobs.upload_drop()
        jobs.upload_begin("f.zip", len(raw))
        jobs.upload_chunk(0, raw)

    raw = file.read_bytes()
    send(raw)
    with pytest.raises(backup.BackupError, match="does not open the keys"):
        jobs.restore("wrong password")
    send(b"PK not a zip")
    with pytest.raises(backup.BackupError, match="not a backup made by the desk"):
        jobs.restore()
    for evil in ("desk/../../etc/x", "desk/backup/hold.json", "desk/two_factor.json", "other/x", "desk/a\\b"):
        bad = tmp_path / "bad.zip"
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr(evil, "x")
            z.writestr("manifest.json", json.dumps({"format": backup.FORMAT, "version": 1, "files": [{"name": evil, "bytes": 1}]}))
        send(bad.read_bytes())
        with pytest.raises(backup.BackupError, match="outside|incomplete"):
            jobs.restore()
    with zipfile.ZipFile(file) as z:                      # one damaged byte inside a stored file
        at = z.getinfo("desk/option_history.db").header_offset + 200
    send(raw[:at] + bytes([raw[at] ^ 0xFF]) + raw[at + 1:])
    jobs.restore()
    jobs.wait()
    assert "Nothing was changed" in jobs.job["error"] or "failed" in jobs.job["error"]
    assert not backup.apply_pending() and not (tmp_path / "new" / "desk" / "backup" / "incoming").exists()


def test_an_upload_carries_on_where_it_stopped():
    jobs = backup.Backups()
    assert jobs.upload_begin("a.zip", 10)["received"] == 0
    assert jobs.upload_chunk(0, b"12345")["received"] == 5
    assert jobs.upload_chunk(0, b"12345")["received"] == 5              # the answer was lost, sent again
    assert backup.Backups().upload_begin("a.zip", 10)["received"] == 5  # after a restart
    assert jobs.upload_begin("b.zip", 10)["received"] == 0              # another file starts over
    with pytest.raises(backup.BackupError, match="More was sent"):
        jobs.upload_chunk(0, b"x" * 11)


@pytest.mark.parametrize("stop_at", range(1, 12))
def test_a_swap_cut_off_anywhere_finishes_at_the_next_start(tmp_path, monkeypatch, stop_at):
    root = tmp_path / "old"
    for name in ("algos.json", "paper.json", "settings.json"):
        put(root / "desk" / name, "old")
        put(root / "desk" / "backup" / "incoming" / "desk" / name, "new")
    put(root / "desk" / "backup" / "ready.json", json.dumps({"hold": {"made": "x"}}))
    calls, real = [0], backup._move

    def move(source, target):
        calls[0] += 1
        if calls[0] == stop_at:
            raise KeyboardInterrupt
        real(source, target)

    monkeypatch.setattr(backup, "_move", move)
    try:
        backup.apply_pending()
    except KeyboardInterrupt:
        if any((root / "desk" / n).exists() and (root / "desk" / n).read_text() == "new" for n in ("algos.json", "paper.json")):
            assert backup.hold()                         # never restored data without the hold
        monkeypatch.setattr(backup, "_move", real)
        assert backup.apply_pending()
    for name in ("algos.json", "paper.json", "settings.json"):
        assert (root / "desk" / name).read_text() == "new"
        assert (root / "desk" / "backup" / "previous" / "desk" / name).read_text() == "old"


def test_a_full_disk_stops_it_and_leaves_nothing(tmp_path, monkeypatch):
    fill(tmp_path / "old", rows=10).close()
    monkeypatch.setattr(backup, "RESERVE_BYTES", 10 ** 18)
    jobs = backup.Backups()
    jobs.start()
    jobs.wait()
    assert "Not enough free disk space" in jobs.job["error"]
    assert not jobs.status()["file"] and not (tmp_path / "old" / "desk" / "backup" / "work").exists()


def test_a_line_being_written_is_left_for_next_time(tmp_path):
    path = tmp_path / "fills.jsonl"
    path.write_text('{"a": 1}\n{"b": ')
    assert backup._whole_lines(path, path.stat().st_size) == 9


def hosted_client():
    app = create_app(auth=Auth("admin", hash_password(PASSWORD)), allowed_hosts=["testserver"])
    client = TestClient(app)
    assert client.post("/api/login", json={"username": "admin", "password": PASSWORD}).status_code == 200
    page = client.get("/").text
    client.headers["X-Desk-Token"] = page.split('name="desk-token" content="')[1].split('"')[0]
    return app, client


def test_the_page_makes_the_file_and_a_broken_download_carries_on(tmp_path):
    fill(tmp_path / "old", rows=10).close()
    app, client = hosted_client()
    assert client.post("/api/backup", json={"password": "not it at all"}).status_code == 400
    assert client.post("/api/backup", json={"password": PASSWORD}).status_code == 200
    app.state.backups.wait()
    file = client.get("/api/backup").json()["file"]
    assert file["keys"] and "token" not in file
    outside = TestClient(app)                            # the link works without the sign-in, a guess does not
    whole = outside.get(file["url"])
    assert whole.status_code == 200 and len(whole.content) == file["bytes"]
    assert file["name"] in whole.headers["content-disposition"]
    rest = outside.get(file["url"], headers={"Range": "bytes=1000-", "If-Range": whole.headers["etag"]})
    assert rest.status_code == 206 and whole.content[:1000] + rest.content == whole.content
    assert outside.get("/dl/backup/guess").status_code == 404
    assert outside.get("/api/backup").status_code == 401
    assert client.delete("/api/backup").json()["file"] is None
    assert outside.get(file["url"]).status_code == 404


def test_a_restored_desk_does_nothing_until_it_is_started(tmp_path, monkeypatch):
    put(tmp_path / "old" / "desk" / "backup" / "hold.json", json.dumps({"made": "x", "keys": False, "warnings": []}))
    app, client = hosted_client()
    started = []
    for name in ("algos", "chain_recorder", "scalper", "overnight_buy", "price_alerts", "telegram_control"):
        monkeypatch.setattr(getattr(app.state, name), "start", lambda name=name: started.append(name))
    monkeypatch.setattr(app.state.sectors, "start", lambda: None)
    monkeypatch.setattr("desk.app._start_indices", lambda app: None)
    _start_engines(app)
    assert not started
    assert client.get("/api/state").json()["hold"]["made"] == "x"
    for path in ("/api/kite/connect", "/api/kite/login", "/api/algos", "/api/orders", "/api/scalper/exit-all"):
        assert client.post(path, json={}).status_code == 423, path
    assert client.get("/broker/login").status_code == 423
    assert client.post("/hook/x", json={}).status_code == 423 and client.post("/api/v1/orders", json={}).status_code == 423
    assert client.put("/api/settings", json={"position_pct": 4.0}).status_code == 200
    assert client.post("/api/restore/start", json={}).status_code == 400 and not started
    assert client.post("/api/restore/start", json={"old_desk_off": True}).json()["hold"] is None
    assert len(started) == 6 and backup.hold() is None
    assert client.post("/api/algos", json={}).status_code != 423


def test_a_restore_is_refused_while_live_algos_run():
    with pytest.raises(backup.BackupError, match="trading live"):
        backup.Backups(live_names=lambda: ["Condor"]).restore()
