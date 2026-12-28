"""Everything the desk has stored, as one file to download, and the way back in on another server.

The file is an ordinary zip: ``desk/`` (settings, books, algos, journals, option prices, stock candles, index
flow ...), ``results/``, ``cache/`` and ``memory/``, plus ``README.txt`` and ``manifest.json``. Rules it keeps:

* **Built on disk, never in memory**, on one low-priority thread, and stopped before the disk gets full: the
  same disk holds the live books.
* **Databases are copied through SQLite** inside one read transaction, so a copy taken while the recorder writes
  is a complete database of one moment, and the recorder is not held up. Each copy is checked.
* **No secrets in the open part.** Broker and AI keys, the Telegram bot token and PIN and webhook addresses are
  taken out. Asked for, they go into ``keys.enc``, encrypted with a password. Sign-in state (two-factor, passkeys,
  remembered browsers, the day's broker login) belongs to one server and is never included. A new file that holds
  a secret must be added to ``SIGN_IN_FILES`` or ``_split``.
* **A restored desk is on hold**: nothing trades, no broker connects and nothing can be changed until the user
  says the old desk is switched off. Two desks running the same live algos would send every order twice.

A restore is unpacked beside the data and swapped in at the next start (``apply_pending``), before anything has
read the old files. What was there before is kept in ``backup/previous`` until the next restore.
"""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath

from . import APP_NAME, __version__, market
from .settings import DEFAULT_MCP_CONFIG, home

logger = logging.getLogger(__name__)

FORMAT = "desk-backup"
FORMAT_VERSION = 1
FOLDER = "backup"                       # inside home(): this module's own files, never part of a backup
KEEP_SECONDS = 24 * 3600                # a finished file is removed from the server after this
RESERVE_BYTES = 500 * 1024 * 1024       # disk space the desk keeps for itself, whatever is asked
CHUNK = 1024 * 1024
UPLOAD_CHUNK_MAX = 16 * 1024 * 1024
MIN_PASSWORD = 10
SQLITE_MAGIC = b"SQLite format 3\x00"
STORED = {".gz", ".zip", ".xlsx", ".png", ".jpg", ".pdf", ".parquet"}      # compressed already

SIGN_IN_FILES = {"two_factor.json", "passkeys.json", "remembered-devices.json", "kite-session.json",
                 "broker-sessions.json"}
# What to set again on a new server; only whether each is set goes in the file, never its value.
ENV_NAMES = ("DESK_DOMAIN", "DESK_ALLOWED_HOSTS", "DESK_PUBLIC_URL", "DESK_ADMIN_USER", "DESK_ADMIN_PASSWORD",
             "DESK_ADMIN_PASSWORD_HASH", "DESK_EXCHANGE_PROXY", "DESK_KITE_MCP_URL", "DESK_ALLOW_SCRIPTS")
ON_HOLD = ("This desk was restored from a backup and is on hold, so it cannot trade beside the old one. "
           "Open Settings → Your data and press Start this desk first.")

README = """{app} backup, made {made} IST

desk/      settings, paper and live books, algos, journals, and everything recorded:
           option_history.db   option prices, day by day and minute by minute (SQLite)
           algo_pnl.db         each algo trade's P&L, minute by minute (SQLite)
           sim_history.db      1-minute prices downloaded for the Option Simulator (SQLite)
           prices/             stock and index candles
           indexflow/          index stocks flow, one folder a day
results/   AI analysis reports
cache/     data the AI analysis downloaded
memory/    what the AI analysis remembers

The .db files open in any SQLite program (for example DB Browser for SQLite); .json, .jsonl and .csv files open
in a text editor or Excel.

NOT in this file: {left_out}

To move to a new server
1. Deploy the desk there. Settings that live in the hosting panel are not in this file; set them again:
   {env}
2. New desk: Settings > Your data > Restore from a backup file. Choose this zip.
3. Switch the old desk off, then press "Start this desk" on the new one. It does not trade before that.
4. Register the new server's IP address with your broker and log in to the broker.
"""


class BackupError(ValueError):
    pass


class Stopped(Exception):
    """The user pressed Cancel."""


# -- what is stored where -----------------------------------------------------------------------------------------

def roots() -> dict[str, Path]:
    """The folders a backup covers, by the name each has inside the file."""
    base = Path.home() / ".tradingagents"
    found = {"desk": home(),
             "results": Path(os.environ.get("TRADINGAGENTS_RESULTS_DIR") or base / "logs"),
             "cache": Path(os.environ.get("TRADINGAGENTS_CACHE_DIR") or base / "cache"),
             "memory": Path(os.environ.get("TRADINGAGENTS_MEMORY_LOG_PATH") or base / "memory" / "trading_memory.md").parent}
    out: dict[str, Path] = {}
    for name, path in found.items():
        path = path.resolve()
        if not any(path == p or p in path.parents for p in out.values()):       # inside one already listed
            out[name] = path
    return out


def _memory_name() -> str:
    return Path(os.environ.get("TRADINGAGENTS_MEMORY_LOG_PATH") or "trading_memory.md").stem


def _entries(name: str, root: Path) -> list[Path]:
    """The top-level files and folders of ``root`` that belong to the desk."""
    if not root.is_dir():
        return []
    items = sorted(root.iterdir())
    if name == "desk":
        items = [p for p in items if p.name != FOLDER]
    elif name == "memory":                 # the log's path is the user's choice: take the log, not its neighbours
        items = [p for p in items if p.name.startswith(_memory_name())]
    return items


def _is_sqlite(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            return f.read(16) == SQLITE_MAGIC
    except OSError:
        return False


def _files(name: str, root: Path):
    """(path, name in the zip, size) of every file to keep. Links are not followed."""
    for top in _entries(name, root):
        walk = [top] if not top.is_dir() else (Path(d) / f for d, _, fs in os.walk(top) for f in sorted(fs))
        for path in walk:
            if path.is_symlink() or not path.is_file() or path.suffix == ".tmp":
                continue
            if name == "desk" and path.parent == root and path.name in SIGN_IN_FILES:
                continue
            base = re.sub(r"-(wal|shm|journal)$", "", path.name)
            if base != path.name and _is_sqlite(path.with_name(base)):
                continue                   # a database's working files: their content is in its copy
            with contextlib.suppress(OSError):
                yield path, f"{name}/{path.relative_to(root).as_posix()}", path.stat().st_size


def inventory() -> dict:
    """What a backup would hold now: total size and the biggest parts."""
    parts: dict[str, list[int]] = {}
    for name, root in roots().items():
        for _, arc, size in _files(name, root):
            bits = arc.split("/")
            key = "/".join(bits[:2]) + ("/" if len(bits) > 2 else "") if name == "desk" else bits[0] + "/"
            part = parts.setdefault(key, [0, 0])
            part[0] += size
            part[1] += 1
    rows = [{"name": k, "bytes": b, "files": n} for k, (b, n) in parts.items()]
    rows.sort(key=lambda r: -r["bytes"])
    return {"bytes": sum(r["bytes"] for r in rows), "files": sum(r["files"] for r in rows), "parts": rows[:12],
            "more_parts": max(0, len(rows) - 12), "free": shutil.disk_usage(home()).free}


# -- secrets ------------------------------------------------------------------------------------------------------

_SECRET_SETTINGS = {"api_keys": {}, "broker_keys": {}, "kite_connect": {"api_key": "", "api_secret": ""}}
_SECRET_NAME = re.compile(r"secret|token|passw|passphrase|credential|private_key|api_key|_keys?$", re.I)


def _dump(value) -> bytes:
    return json.dumps(value, indent=1).encode()


def _split(arc: str, raw: bytes) -> tuple[bytes | None, object]:
    """A file as it may be read by anyone (None: leave it out) and what was taken from it (None: nothing)."""
    if arc == "desk/scripts/.secret-key":
        return None, raw.decode("ascii", "replace")
    if arc not in ("desk/settings.json", "desk/telegram-control.json", "desk/automation.json"):
        return raw, None
    try:
        doc = json.loads(raw)
        if not isinstance(doc, dict):
            raise ValueError
    except ValueError:
        return None, None                  # unreadable, so what it holds cannot be checked
    taken: dict = {}
    if arc == "desk/settings.json":
        for key in list(doc):
            if key == "delta_exchange" and isinstance(doc[key], dict):
                taken[key] = {k: doc[key].get(k, "") for k in ("api_key", "api_secret")}
                doc[key] = {**doc[key], "api_key": "", "api_secret": ""}
            elif key == "mcp":
                if doc[key] != DEFAULT_MCP_CONFIG:       # may carry a login in an address, header or argument
                    taken[key] = doc.pop(key)
            elif key in _SECRET_SETTINGS or _SECRET_NAME.search(key):
                taken[key] = doc.pop(key)
                if key in _SECRET_SETTINGS:
                    doc[key] = _SECRET_SETTINGS[key]
    elif arc == "desk/telegram-control.json":
        if doc.get("pin_hash"):            # a short PIN is quickly guessed from its hash
            taken = {k: doc.get(k, "") for k in ("pin_hash", "pin_salt")} | {"enabled": bool(doc.get("enabled"))}
            doc.update(pin_hash="", pin_salt="", enabled=False)       # never on without the PIN it had
    else:
        hooks = [h for h in doc.get("hooks") or [] if isinstance(h, dict)]
        taken = {str(h.get("id")): h["token"] for h in hooks if h.get("token")}
        for hook in hooks:
            hook["token"] = ""
    return _dump(doc), taken or None


def _join(arc: str, raw: bytes | None, taken, current: bytes | None) -> bytes | None:
    """The file to write on restore: the open part with its secrets put back. Without them (``taken`` None) the
    settings keep the keys this desk already has."""
    if arc == "desk/scripts/.secret-key":
        return str(taken).encode() if taken else None
    if raw is None:
        return None
    try:
        doc = json.loads(raw)
    except ValueError:
        return raw
    if arc == "desk/settings.json":
        if taken is None and current:
            taken = _split(arc, current)[1]
        for key, value in (taken or {}).items():
            doc[key] = {**doc.get(key, {}), **value} if key == "delta_exchange" else value
    elif arc == "desk/telegram-control.json":
        doc.update(taken or {})
    elif arc == "desk/automation.json":
        for hook in doc.get("hooks") or []:
            hook["token"] = (taken or {}).get(str(hook.get("id"))) or secrets.token_urlsafe(24)
    return _dump(doc)


SPLIT_FILES = ("desk/settings.json", "desk/telegram-control.json", "desk/automation.json", "desk/scripts/.secret-key")


def _cipher(password: str, salt: bytes):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    return AESGCM(Scrypt(salt=salt, length=32, n=2 ** 15, r=8, p=1).derive(password.strip().encode()))


def lock_keys(taken: dict, password: str) -> bytes:
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    sealed = _cipher(password, salt).encrypt(nonce, json.dumps(taken).encode(), FORMAT.encode())
    return _dump({"scheme": "scrypt-32768-8-1/aes-256-gcm",
                  **{k: base64.b64encode(v).decode() for k, v in (("salt", salt), ("nonce", nonce), ("data", sealed))}})


def unlock_keys(raw: bytes, password: str) -> dict:
    from cryptography.exceptions import InvalidTag

    try:
        doc = {k: base64.b64decode(v) for k, v in json.loads(raw).items() if k != "scheme"}
        return json.loads(_cipher(password, doc["salt"]).decrypt(doc["nonce"], doc["data"], FORMAT.encode()))
    except InvalidTag:
        raise BackupError("That password does not open the keys in this file. Use the one given when it was made, or "
                          "leave the box empty to restore without the keys.") from None
    except (ValueError, KeyError, TypeError):
        raise BackupError("The keys in this file are damaged. Leave the password empty to restore without them.") from None


# -- files --------------------------------------------------------------------------------------------------------

def gb(n: float) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"


def _room(need: int, doing: str) -> None:
    free = shutil.disk_usage(home()).free
    if free < need + RESERVE_BYTES:
        raise BackupError(f"Not enough free disk space on the server to {doing}: it needs about "
                          f"{gb(need + RESERVE_BYTES)} and has {gb(free)}. Nothing was changed.")


def _gentle() -> None:
    """Let the trading threads go first. On Linux a thread has its own priority; elsewhere this does nothing."""
    with contextlib.suppress(Exception):
        os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 15)


def copy_database(source: Path, target: Path, step=lambda pages: None) -> None:
    """A complete copy of a SQLite database as it is now, while others write to it.

    The open read transaction pins one moment for the whole copy: without it every write by the recorder would
    start the copy again. Pausing between steps keeps the disk free for the desk.
    """
    src = sqlite3.connect(f"{source.resolve().as_uri()}?mode=rw", uri=True, timeout=30, isolation_level=None)
    try:
        dst = sqlite3.connect(target)
        try:
            src.execute("PRAGMA query_only=ON")
            src.execute("BEGIN")
            src.execute("SELECT count(*) FROM sqlite_master").fetchone()
            size = src.execute("PRAGMA page_size").fetchone()[0]
            last = [None]

            def progress(_status, remaining, total):
                done = total - remaining
                step((done - (last[0] or 0)) * size)
                last[0] = done
                time.sleep(0.002)

            src.backup(dst, pages=1024, progress=progress)
        finally:
            dst.close()
    finally:
        src.close()


def check_database(path: Path) -> str | None:
    """None when the database is sound, else what is wrong."""
    try:
        with contextlib.closing(sqlite3.connect(path)) as db:
            result = db.execute("PRAGMA quick_check(1)").fetchone()[0]
        return None if result == "ok" else str(result)[:200]
    except sqlite3.Error as exc:
        return str(exc)[:200]


def _whole_lines(path: Path, size: int) -> int:
    """How much of a file that grows line by line to copy: up to its last finished line."""
    if path.suffix not in (".jsonl", ".csv") or not size:
        return size
    with path.open("rb") as f:
        start = max(0, size - 65536)
        f.seek(start)
        tail = f.read(size - start)
    cut = tail.rfind(b"\n")
    recent = time.time() - path.stat().st_mtime < 10
    return start + cut + 1 if recent and cut >= 0 else size


def _read_small(path: Path) -> bytes:
    """A small file, whole. A JSON file caught half written is read again."""
    for _ in range(5):
        raw = path.read_bytes()
        if path.suffix != ".json":
            return raw
        try:
            json.loads(raw)
            return raw
        except ValueError:
            time.sleep(0.05)
    return raw


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(_dump(value))
    os.replace(tmp, path)


def _read_json(path: Path) -> dict | None:
    with contextlib.suppress(OSError, ValueError):
        doc = json.loads(path.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else None
    return None


def _remove(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    else:
        with contextlib.suppress(OSError):
            path.unlink()


# -- the hold after a restore -------------------------------------------------------------------------------------

def hold() -> dict | None:
    """Set from a restore until the user starts this desk: where the data came from, else None."""
    return _read_json(home() / FOLDER / "hold.json")


def release_hold() -> None:
    (home() / FOLDER / "hold.json").unlink(missing_ok=True)


# -- swapping a restore in, at start ------------------------------------------------------------------------------

def _move(source: Path, target: Path) -> None:
    _remove(target)                        # half a copy from an earlier try
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(source, target)


def apply_pending() -> bool:
    """Put an unpacked restore in place. Called first thing at start, before any file is read.

    Safe to be killed at any point: it carries on where it stopped at the next start.
    """
    folder = home() / FOLDER
    ready = _read_json(folder / "ready.json")
    if not ready:
        return False
    incoming, previous, places = folder / "incoming", folder / "previous", roots()
    if ready.get("step") != "place":
        if ready.get("step") != "aside":
            _remove(previous)
            ready["step"] = "aside"
            _write_json(folder / "ready.json", ready)
        for name, root in places.items():
            for item in _entries(name, root):
                if not (name == "desk" and item.name in SIGN_IN_FILES):      # this server's own sign-in stays
                    _move(item, previous / name / item.name)
        _write_json(folder / "hold.json", ready["hold"])      # before any restored file is in place
        ready["step"] = "place"
        _write_json(folder / "ready.json", ready)
    for name, root in places.items():
        if (incoming / name).is_dir():
            root.mkdir(parents=True, exist_ok=True)
            for item in sorted((incoming / name).iterdir()):
                _move(item, root / item.name)
    (folder / "ready.json").unlink()
    _remove(incoming)
    logger.warning("Restored the backup made %s. The desk is on hold until it is started in Settings → Your data.",
                   ready["hold"].get("made"))
    return True


# -- the jobs behind Settings → Your data -------------------------------------------------------------------------

class Backups:
    """One backup or restore at a time, with its progress."""

    def __init__(self, live_names=lambda: [], restart=None):
        self.folder = home() / FOLDER
        self.live_names, self._restart = live_names, restart or self._stop_process
        self._lock = threading.RLock()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._since_look = 0
        self.job: dict = {"kind": None, "running": False, "step": "", "done": 0, "total": 0, "error": None}
        if not (self.folder / "ready.json").exists():
            for left in ("work", "incoming"):              # a run cut off by a restart
                _remove(self.folder / left)

    # -- state ----------------------------------------------------------------------------------------------------
    def _file(self) -> dict | None:
        """The finished backup waiting to be downloaded."""
        info = _read_json(self.folder / "file.json")
        if not info:
            return None
        if time.time() > info["expires"] or not (self.folder / "out" / info["name"]).is_file():
            self.delete()
            return None
        return info

    def tick(self) -> None:
        self._file()                       # removes an old one

    def status(self) -> dict:
        info = self._file()
        with self._lock:
            job = dict(self.job)
        return {"job": job, "file": {**{k: v for k, v in info.items() if k != "token"}, "url": f"/dl/backup/{info['token']}"}
                if info else None, "upload": self._upload(), "hold": hold(), "live": self._live()}

    def _live(self) -> list[str]:
        try:
            return list(self.live_names())
        except Exception:  # noqa: BLE001 - shown as information; the start and restore checks call it again
            return []

    def path_of(self, token: str) -> Path | None:
        """The file behind a download link, or None."""
        info = self._file()
        return self.folder / "out" / info["name"] if info and secrets.compare_digest(info["token"], str(token)) else None

    def delete(self) -> None:
        _remove(self.folder / "out")
        _remove(self.folder / "file.json")

    def cancel(self) -> None:
        self._cancel.set()

    def _run(self, kind: str, work) -> None:
        with self._lock:
            if self.job["running"]:
                raise BackupError("A backup or restore is already running.")
            self._cancel.clear()
            self.job = {"kind": kind, "running": True, "step": "Starting", "done": 0, "total": 0, "error": None}

        def run():
            _gentle()
            error = None
            try:
                work()
            except Stopped:
                error = "Cancelled."
            except BackupError as exc:
                error = str(exc)
            except Exception as exc:  # noqa: BLE001 - shown on the page
                logger.exception("%s failed", kind)
                error = f"The {kind} failed: {str(exc)[:200] or type(exc).__name__}"
            finally:
                _remove(self.folder / "work")
                with self._lock:
                    self.job.update(running=False, error=error, step="" if error else "Done")

        self._thread = threading.Thread(target=run, name=f"desk-{kind}", daemon=True)
        self._thread.start()

    def wait(self, seconds: float = 60) -> None:
        if self._thread:
            self._thread.join(seconds)

    def _advance(self, count: int) -> None:
        """Count work done; stop when cancelled or, looked at every 32 MB, when the disk is nearly full."""
        if self._cancel.is_set():
            raise Stopped
        self.job["done"] += count
        self._since_look += count
        if self._since_look >= 32 * CHUNK:
            self._since_look = 0
            if shutil.disk_usage(self.folder).free < RESERVE_BYTES:
                raise BackupError("Stopped: the server's disk is nearly full. The unfinished file was removed; free "
                                  "some space and try again.")

    # -- backup ---------------------------------------------------------------------------------------------------
    def start(self, password: str = "") -> None:
        """Build the file. With ``password`` the keys go in too, locked with it."""
        if password and len(password.strip()) < MIN_PASSWORD:
            raise BackupError(f"The password for the keys must be at least {MIN_PASSWORD} characters.")
        self._run("backup", lambda: self._build(password))

    def _build(self, password: str) -> None:
        self.delete()                      # the previous one: two would need twice the disk
        items = [item for name, root in roots().items() for item in _files(name, root)]
        databases = [i for i in items if _is_sqlite(i[0])]
        chosen = {i[1] for i in databases}
        total = sum(i[2] for i in items)
        # Books, algos and settings first and together, so they are of one moment; the big databases last.
        items = sorted((i for i in items if i[1] not in chosen), key=lambda i: (i[1].count("/") > 1, i[1])) + databases
        _room(int(max((i[2] for i in databases), default=0) + total * 0.6), "build the file")
        self.job.update(step="Packing files", total=total + sum(i[2] for i in databases))
        made = market.now_ist()
        name = f"{re.sub(r'[^A-Za-z0-9]+', '-', APP_NAME)}-backup-{made:%Y-%m-%d-%H%M}.zip"
        work = self.folder / "work"
        work.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(self.folder, 0o700)
        taken: dict = {}
        warnings: list[str] = []
        listed: list[dict] = []
        with zipfile.ZipFile(work / name, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as out:
            for path, arc, size in items:
                if arc in SPLIT_FILES:
                    raw, secret = _split(arc, _read_small(path))
                    if secret is not None:
                        taken[arc] = secret
                    if raw is not None:
                        self._add_bytes(out, arc, raw, path)
                        listed.append({"name": arc, "bytes": len(raw)})
                    elif secret is None:
                        warnings.append(f"{arc} could not be read as settings, so it was left out.")
                    self._advance(size)
                    continue
                try:
                    if arc in chosen:
                        kept = self._add_database(out, path, arc, work, warnings)
                    elif size <= CHUNK:
                        raw = _read_small(path)
                        if path.suffix in (".jsonl", ".csv"):
                            raw = raw[:_whole_lines(path, len(raw))]
                        self._add_bytes(out, arc, raw, path)
                        kept = len(raw)
                        self._advance(size)
                    else:
                        kept = _whole_lines(path, path.stat().st_size)
                        self._add_file(out, path, arc, kept)
                except FileNotFoundError:
                    continue               # a cache file replaced or removed meanwhile
                listed.append({"name": arc, "bytes": kept})
            if password:
                out.writestr("keys.enc", lock_keys(taken, password))
            left_out = "the day's broker login, two-factor, passkeys and remembered browsers" + (
                ". Your keys are in keys.enc, locked with the password you gave." if password else
                "; broker and AI keys, the Telegram bot token and PIN, and webhook addresses.")
            env = [n for n in ENV_NAMES if os.environ.get(n)]
            out.writestr("README.txt", README.format(app=APP_NAME, made=f"{made:%d %b %Y %H:%M}", left_out=left_out,
                                                     env=", ".join(env) or "none were set"))
            manifest = {"format": FORMAT, "version": FORMAT_VERSION, "app": APP_NAME, "app_version": __version__,
                        "made": f"{made:%Y-%m-%d %H:%M}", "keys": bool(password), "env": env, "warnings": warnings,
                        "files": listed}
            out.writestr("manifest.json", _dump(manifest))
        self.job["step"] = "Finishing"
        (self.folder / "out").mkdir(exist_ok=True)
        done = self.folder / "out" / name
        os.replace(work / name, done)
        _write_json(self.folder / "file.json", {
            "name": name, "bytes": done.stat().st_size, "stored": sum(f["bytes"] for f in listed), "files": len(listed),
            "made": manifest["made"], "keys": bool(password), "warnings": warnings, "token": secrets.token_urlsafe(32),
            "expires": time.time() + KEEP_SECONDS})

    @staticmethod
    def _info(arc: str, path: Path) -> zipfile.ZipInfo:
        moment = datetime.fromtimestamp(max(path.stat().st_mtime, 315619200)).timetuple()[:6]      # zip starts in 1980
        info = zipfile.ZipInfo(arc, moment)
        info.compress_type = zipfile.ZIP_STORED if path.suffix.lower() in STORED else zipfile.ZIP_DEFLATED
        info.external_attr = 0o600 << 16
        return info

    def _add_bytes(self, out, arc: str, raw: bytes, path: Path) -> None:
        out.writestr(self._info(arc, path), raw)

    def _add_file(self, out, path: Path, arc: str, size: int, stamp: Path | None = None) -> None:
        info = self._info(arc, stamp or path)
        info.file_size = size              # tells zipfile when the large-file format is needed
        with path.open("rb") as source, out.open(info, "w", force_zip64=size > 2 ** 30) as target:
            left = size
            while left and (block := source.read(min(CHUNK, left))):
                target.write(block)
                left -= len(block)
                self._advance(len(block))
                time.sleep(0.001)          # other threads get their turn

    def _add_database(self, out, path: Path, arc: str, work: Path, warnings: list[str]) -> int:
        copy = work / "copy.db"
        _remove(copy)
        self.job["step"] = f"Copying {path.name}"
        try:
            copy_database(path, copy, self._advance)
            problem = check_database(copy)
        except sqlite3.Error as exc:
            problem = str(exc)
            shutil.copyfile(path, copy)    # damaged: its bytes are still worth keeping
        if problem:
            warnings.append(f"{path.name} is damaged on this server ({problem}). It is in the file as it is.")
        self.job["step"] = f"Packing {path.name}"
        size = copy.stat().st_size
        self._add_file(out, copy, arc, size, stamp=path)
        _remove(copy)
        return size

    # -- restore: the upload --------------------------------------------------------------------------------------
    def _upload(self) -> dict | None:
        info, part = _read_json(self.folder / "upload.json"), self.folder / "upload.part"
        return {**info, "received": part.stat().st_size if part.exists() else 0} if info else None

    def upload_begin(self, name: str, size) -> dict:
        """Start sending a file, or carry on with the same one where it stopped."""
        if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
            raise BackupError("That file is empty.")
        with self._lock:
            if self.job["running"]:
                raise BackupError("A backup or restore is already running.")
            current = self._upload()
            if not current or (current["name"], current["size"]) != (str(name)[:200], size):
                self.upload_drop()
                _room(size, "receive the file")
                _write_json(self.folder / "upload.json", {"name": str(name)[:200], "size": size})
            return self._upload()

    def upload_chunk(self, offset: int, raw: bytes) -> dict:
        """Add the next piece. A piece sent twice (its answer was lost) changes nothing."""
        with self._lock:
            current = self._upload()
            if not current or self.job["running"]:
                raise BackupError("Choose the backup file again.")
            if offset != current["received"]:
                return current             # the page carries on from "received"
            if offset + len(raw) > current["size"]:
                raise BackupError("More was sent than the file holds. Choose the file again.")
            if shutil.disk_usage(self.folder).free < RESERVE_BYTES + len(raw):
                raise BackupError("The server's disk is nearly full.")
            with (self.folder / "upload.part").open("ab") as f:
                f.write(raw)
            return {**current, "received": offset + len(raw)}

    def upload_drop(self) -> None:
        with self._lock:
            if self.job["running"] and self.job["kind"] == "restore":
                raise BackupError("The restore is running.")
            for left in ("upload.part", "upload.json"):
                _remove(self.folder / left)

    # -- restore: check, unpack, swap -----------------------------------------------------------------------------
    @contextlib.contextmanager
    def _uploaded(self):
        current = self._upload()
        if not current or current["received"] != current["size"]:
            raise BackupError("The file has not fully arrived. Choose it again to carry on.")
        try:
            with zipfile.ZipFile(self.folder / "upload.part") as z:
                manifest = json.loads(z.read("manifest.json"))
                if manifest["format"] != FORMAT:
                    raise KeyError
                if manifest["version"] > FORMAT_VERSION:
                    raise BackupError("This backup was made by a newer version of the desk. Update this desk first.")
                yield z, manifest
        except (zipfile.BadZipFile, KeyError, TypeError, json.JSONDecodeError):
            raise BackupError("This is not a backup made by the desk, or it is damaged. Nothing was changed.") from None

    def describe(self) -> dict:
        """What the uploaded file holds."""
        with self._uploaded() as (z, manifest):
            self._members(z, manifest)
            return {k: manifest.get(k) for k in ("app", "app_version", "made", "keys", "env", "warnings")} | {
                "files": len(manifest["files"]), "bytes": sum(f["bytes"] for f in manifest["files"])}

    @staticmethod
    def _members(z: zipfile.ZipFile, manifest: dict) -> list[zipfile.ZipInfo]:
        """The files to unpack: exactly those the manifest lists, each inside its folder."""
        found = {i.filename: i for i in z.infolist()}
        out = []
        for row in manifest["files"]:
            info, parts = found.get(row["name"]), PurePosixPath(row["name"]).parts
            if info is None or info.file_size != row["bytes"]:
                raise BackupError(f"The backup is incomplete: {row['name']} is missing or cut short. Nothing was changed.")
            if (len(parts) < 2 or parts[0] not in ("desk", "results", "cache", "memory") or ".." in parts
                    or re.search(r"[\\:\x00]", row["name"]) or row["name"].startswith("/")
                    or (parts[0] == "desk" and (parts[1] == FOLDER or parts[1] in SIGN_IN_FILES))):
                raise BackupError("The backup names a file outside the desk's folders. Nothing was changed.")
            out.append(info)
        return out

    def restore(self, password: str = "") -> None:
        """Unpack the uploaded file, then restart into it. Refused while anything live runs here."""
        live = list(self.live_names())     # an error here must stop the restore, so it is not caught
        if live:
            raise BackupError(f"This desk is trading live ({', '.join(live[:5])}). Stop that first: a restore replaces "
                              "everything on this desk.")
        with self._uploaded() as (z, manifest):
            members = self._members(z, manifest)
            taken = {}
            if password and manifest.get("keys"):
                taken = unlock_keys(z.read("keys.enc"), password)
        size = sum(i.file_size for i in members)
        _room(size, "unpack the backup")
        self._run("restore", lambda: self._unpack(taken, size))

    def _unpack(self, taken: dict, size: int) -> None:
        incoming, places = self.folder / "incoming", roots()
        _remove(incoming)
        self.job.update(step="Unpacking", total=size)
        try:
            with self._uploaded() as (z, manifest):
                for info in self._members(z, manifest):
                    target = incoming / info.filename
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with z.open(info) as source, target.open("wb") as f:      # reading to the end checks the CRC
                        while block := source.read(CHUNK):
                            f.write(block)
                            self._advance(len(block))
                    stamp = time.mktime((*info.date_time, 0, 0, -1))
                    os.utime(target, (stamp, stamp))
                    if _is_sqlite(target) and (problem := check_database(target)):
                        manifest["warnings"].append(f"{target.name}: {problem}")
            for arc in SPLIT_FILES:
                name, rest = arc.split("/", 1)
                target, here = incoming / arc, places[name] / rest
                raw = target.read_bytes() if target.exists() else None
                joined = _join(arc, raw, taken.get(arc), here.read_bytes() if here.exists() else None)
                if joined is not None:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(joined)
                    with contextlib.suppress(OSError):
                        os.chmod(target, 0o600)
        except BaseException:
            _remove(incoming)
            raise
        _write_json(self.folder / "ready.json", {"hold": {
            "made": manifest["made"], "app": manifest["app"], "keys": bool(taken), "warnings": manifest["warnings"]}})
        for left in ("upload.part", "upload.json"):
            _remove(self.folder / left)
        self.job["step"] = "Restarting"
        self._restart()

    @staticmethod
    def _stop_process() -> None:
        """End this process; Docker (or the desktop app) starts it again and the restore is swapped in."""
        import signal

        def end():
            time.sleep(2)                  # the page reads "Restarting" first
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(10)                 # open streams can keep a polite stop waiting for ever
            os._exit(0)

        threading.Thread(target=end, name="desk-restart", daemon=True).start()
