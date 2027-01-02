"""Python strategies you write or upload, run by the desk on a schedule.

Each script is a plain ``.py`` file that runs in a process of its own and trades through the desk's API with a
key made for that run (``desk.sdk.TradeSetu`` reads it from the environment), so every order it sends passes the
same checks, limits and approval as any order from outside (``desk/automation.py``). A script cannot reach the
broker directly: the process gets no broker keys and none of the desk's own environment, only:

    TRADESETU_URL, TRADESETU_API_KEY, TRADESETU_SCRIPT   and the secrets you give that script.

What this is not: a sandbox. A script is code running as your user on this computer; it can read files the desk
can read. That is why scripts run on the desktop app, and on a server only when whoever runs the server allows it
with ``DESK_ALLOW_SCRIPTS=1``. Run only code you have read.

The desktop app ships its own Python: a script can import what the app bundles (pandas, numpy, httpx and the desk
itself), not packages from pip. Where the desk runs from source, the script runs on the same Python.

Schedule: a start and a stop time (IST) on chosen weekdays, on trading days only by default. A script started by
the schedule that stops early (it finished, or failed) is not started again that day; its log says why.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import uuid
from pathlib import Path

from . import market

logger = logging.getLogger(__name__)

MAX_SCRIPTS = 20
MAX_RUNNING = 5
MAX_CODE_BYTES = 200_000
MAX_LOG_BYTES = 2_000_000          # the log starts afresh past this, at the next start
LOG_LINES = 400
STOP_WAIT = 5.0
SECRET_NAME = re.compile(r"[A-Z][A-Z0-9_]{0,39}")
TIME = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
KEEP_ENV = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE",
            "APPDATA", "LOCALAPPDATA", "LANG", "LC_ALL", "TZ", "COMSPEC", "PATHEXT", "NUMBER_OF_PROCESSORS")
RESERVED = ("TRADESETU_URL", "TRADESETU_API_KEY", "TRADESETU_SCRIPT", "PYTHONPATH", "PYTHONHOME", "PATH")

EXAMPLE = '''"""Example: buy 1 RELIANCE (paper) when the 5-minute close crosses above the 20 EMA, sell when it crosses back.
Edit, save, then Start. Every order goes through the desk's checks and limits."""
import time

from desk.sdk import TradeSetu

desk = TradeSetu()                  # the URL and the key come from the desk
SYMBOL, QTY, MODE = "NSE:RELIANCE", 1, "paper"
holding = False

while True:
    bars = desk.candles(SYMBOL, "5m")
    closes = [b["close"] for b in bars]
    if len(closes) > 21:
        ema = closes[0]
        k = 2 / 21
        emas = []
        for c in closes:
            ema = c * k + ema * (1 - k)
            emas.append(ema)
        above_now, above_before = closes[-2] > emas[-2], closes[-3] > emas[-3]    # closed candles only
        if above_now and not above_before and not holding:
            print("buy:", desk.buy(SYMBOL, QTY, product="MIS", mode=MODE))
            holding = True
        elif not above_now and above_before and holding:
            print("sell:", desk.sell(SYMBOL, QTY, product="MIS", mode=MODE))
            holding = False
    time.sleep(60)
'''


class ScriptError(Exception):
    """A script request the desk refused (nothing was started, stopped or saved)."""


def _fernet(folder: Path):
    """The key that encrypts a script's secrets at rest. It sits beside them, so this keeps secrets out of a copied
    or backed-up ``meta.json`` and out of sight on screen; it does not stop someone who can read the whole folder."""
    from cryptography.fernet import Fernet

    path = folder / ".secret-key"
    if not path.exists():
        folder.mkdir(parents=True, exist_ok=True)
        path.write_bytes(Fernet.generate_key())
        with contextlib.suppress(OSError):
            path.chmod(0o600)
    return Fernet(path.read_bytes().strip())


def runner_command(script: Path) -> list[str]:
    """How to start a script: the desktop app's own backend program re-entered with ``--run-script``, or the
    Python the desk runs on."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--run-script", str(script)]
    return [sys.executable, "-u", str(script)]


def check_schedule(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    start, stop = str(raw.get("start") or "09:20"), str(raw.get("stop") or "15:15")
    if not TIME.fullmatch(start) or not TIME.fullmatch(stop):
        raise ScriptError("Start and stop times are HH:MM, IST.")
    if stop <= start:
        raise ScriptError("The stop time must be after the start time.")
    days = raw.get("days", [0, 1, 2, 3, 4])
    if not isinstance(days, list) or not all(isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 6 for d in days):
        raise ScriptError("Days are 0 (Monday) to 6 (Sunday).")
    return {"on": bool(raw.get("on", False)), "start": start, "stop": stop, "days": sorted(set(days)),
            "trading_days_only": bool(raw.get("trading_days_only", True))}


class ScriptHost:
    def __init__(self, folder: Path, automation, base_url=lambda: "", allowed: bool = True, now=market.now_ist,
                 notify=None):
        self.folder = Path(folder)
        self.automation, self.base_url, self.allowed = automation, base_url, allowed
        self._now, self._notify = now, notify or (lambda title, body, level: None)
        self._lock = threading.RLock()
        self._running: dict[str, dict] = {}            # id -> {"process", "log", "started", "by"}
        self._last: dict[str, dict] = {}               # id -> how the last run ended
        self._auto_day: dict[str, str] = {}            # id -> the day the schedule last started it

    # -- files ------------------------------------------------------------------------------------------------------
    def _dir(self, script_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{10}", str(script_id or "")):
            raise ScriptError("No such script.")
        path = self.folder / script_id
        if not (path / "meta.json").exists():
            raise ScriptError("No such script.")
        return path

    def _meta(self, script_id: str) -> dict:
        return json.loads((self._dir(script_id) / "meta.json").read_text(encoding="utf-8"))

    def _write_meta(self, path: Path, meta: dict) -> None:
        tmp = path / "meta.tmp"
        tmp.write_text(json.dumps(meta, indent=1), encoding="utf-8")
        with contextlib.suppress(OSError):
            tmp.chmod(0o600)
        tmp.replace(path / "meta.json")

    def ids(self) -> list[str]:
        if not self.folder.exists():
            return []
        return sorted(p.name for p in self.folder.iterdir() if (p / "meta.json").exists())

    def _status(self, script_id: str) -> dict:
        with self._lock:
            run = self._running.get(script_id)
            if run:
                return {"running": True, "pid": run["process"].pid, "started": run["started"], "by": run["by"]}
            return {"running": False, **self._last.get(script_id, {})}

    def listing(self) -> list[dict]:
        self.reap()
        out = []
        for script_id in self.ids():
            with contextlib.suppress(OSError, ValueError, ScriptError):
                meta = self._meta(script_id)
                out.append({k: meta.get(k) for k in ("id", "name", "schedule", "live", "updated")}
                           | {"secrets": sorted(meta.get("secrets") or {}), **self._status(script_id)})
        return out

    def get(self, script_id: str) -> dict:
        path = self._dir(script_id)
        meta = self._meta(script_id)
        return {**{k: meta.get(k) for k in ("id", "name", "schedule", "live", "updated")},
                "secrets": sorted(meta.get("secrets") or {}),
                "code": (path / "main.py").read_text(encoding="utf-8"), **self._status(script_id)}

    def save(self, raw: dict) -> dict:
        """Create or change a script: its name, code, schedule, whether it may trade live, and its secrets
        (a secret sent as null or "" is removed; secrets not named are kept)."""
        if not isinstance(raw, dict):
            raise ScriptError("Send the script as an object.")
        name = " ".join(str(raw.get("name") or "").split())[:40]
        if not name:
            raise ScriptError("Give the script a name.")
        code = raw.get("code")
        if not isinstance(code, str) or not code.strip():
            raise ScriptError("The script is empty.")
        if len(code.encode("utf-8")) > MAX_CODE_BYTES:
            raise ScriptError(f"A script can be up to {MAX_CODE_BYTES // 1000} KB.")
        try:
            compile(code, f"{name}.py", "exec")
        except SyntaxError as exc:
            raise ScriptError(f"Python syntax error on line {exc.lineno}: {exc.msg}") from None
        schedule = check_schedule(raw.get("schedule"))
        secrets_in = raw.get("secrets") or {}
        if not isinstance(secrets_in, dict):
            raise ScriptError("Secrets are NAME: value pairs.")
        with self._lock:
            script_id = raw.get("id")
            if script_id:
                path = self._dir(script_id)
                meta = self._meta(script_id)
            else:
                if len(self.ids()) >= MAX_SCRIPTS:
                    raise ScriptError(f"Up to {MAX_SCRIPTS} scripts.")
                script_id = uuid.uuid4().hex[:10]
                path = self.folder / script_id
                path.mkdir(parents=True)
                meta = {"id": script_id, "secrets": {}}
            fernet = _fernet(self.folder)
            stored = dict(meta.get("secrets") or {})
            for key, value in secrets_in.items():
                key = str(key).strip().upper()
                if not SECRET_NAME.fullmatch(key) or key in RESERVED:
                    raise ScriptError(f"“{key[:40]}” cannot be a secret's name: use capitals, digits and _, like "
                                      f"MY_TOKEN, and not {', '.join(RESERVED)}.")
                if value in (None, ""):
                    stored.pop(key, None)
                else:
                    stored[key] = fernet.encrypt(str(value).encode()).decode()
            if len(stored) > 20:
                raise ScriptError("Up to 20 secrets a script.")
            meta.update(name=name, schedule=schedule, live=bool(raw.get("live", False)), secrets=stored,
                        updated=self._now().strftime("%Y-%m-%d %H:%M:%S"))
            (path / "main.py").write_text(code, encoding="utf-8")
            self._write_meta(path, meta)
        return self.get(script_id)

    def delete(self, script_id: str) -> None:
        path = self._dir(script_id)
        self.stop(script_id, quiet=True)
        shutil.rmtree(path, ignore_errors=True)
        with self._lock:
            self._last.pop(script_id, None)
            self._auto_day.pop(script_id, None)

    def log(self, script_id: str, lines: int = LOG_LINES) -> str:
        path = self._dir(script_id) / "run.log"
        try:
            with path.open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                handle.seek(max(0, size - 200_000))
                text = handle.read().decode("utf-8", "replace")
        except OSError:
            return ""
        return "\n".join(text.splitlines()[-lines:])

    # -- running ----------------------------------------------------------------------------------------------------
    def _check_allowed(self) -> None:
        if not self.allowed:
            raise ScriptError("Python scripts are switched off on this server. They run on the desktop app; on a "
                              "server, whoever runs it can allow them with DESK_ALLOW_SCRIPTS=1.")
        if not self.automation.cfg["enabled"]:
            raise ScriptError("Turn on “Orders from outside” at the top of this page first: scripts trade through it.")

    def start(self, script_id: str, by: str = "you") -> dict:
        self._check_allowed()
        path = self._dir(script_id)
        meta = self._meta(script_id)
        self.reap()
        with self._lock:
            if script_id in self._running:
                raise ScriptError(f"“{meta['name']}” is already running.")
            if len(self._running) >= MAX_RUNNING:
                raise ScriptError(f"Up to {MAX_RUNNING} scripts run at once. Stop one first.")
            base = self.base_url()
            if not base:
                raise ScriptError("The desk does not know its own address yet; try again in a moment.")
            fernet = _fernet(self.folder)
            env = {k: os.environ[k] for k in KEEP_ENV if k in os.environ}
            for key, token in (meta.get("secrets") or {}).items():
                with contextlib.suppress(Exception):
                    env[key] = fernet.decrypt(token.encode()).decode()
            key = self.automation.session_key(script_id, meta["name"], meta.get("live", False))
            env.update(TRADESETU_URL=base, TRADESETU_API_KEY=key, TRADESETU_SCRIPT=meta["name"],
                       PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
            if not getattr(sys, "frozen", False):
                # From source: the script imports the desk (desk.sdk) from where this desk runs.
                env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
            log_path = path / "run.log"
            with contextlib.suppress(OSError):
                if log_path.stat().st_size > MAX_LOG_BYTES:
                    log_path.unlink()
            log = log_path.open("ab")
            stamp = self._now().strftime("%Y-%m-%d %H:%M:%S")
            log.write(f"\n--- started {stamp} IST by {by} ---\n".encode())
            log.flush()
            kwargs = {"cwd": str(path), "env": env, "stdout": log, "stderr": subprocess.STDOUT,
                      "stdin": subprocess.DEVNULL}
            if os.name == "nt":
                kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            else:
                kwargs["start_new_session"] = True
            try:
                process = subprocess.Popen(runner_command(path / "main.py"), **kwargs)  # noqa: S603 - the user's own script
            except OSError as exc:
                log.close()
                self.automation.drop_session_key(script_id)
                raise ScriptError(f"The script could not start: {exc}") from None
            self._running[script_id] = {"process": process, "log": log, "started": stamp, "by": by,
                                        "name": meta["name"]}
        logger.info("script %s (%s) started by %s, pid %s", meta["name"], script_id, by, process.pid)
        return self._status(script_id)

    def stop(self, script_id: str, quiet: bool = False, why: str = "stopped") -> dict:
        with self._lock:
            run = self._running.pop(script_id, None)
        if run is None:
            if quiet:
                return {"running": False}
            raise ScriptError("This script is not running.")
        self.automation.drop_session_key(script_id)
        process = run["process"]
        with contextlib.suppress(OSError):
            process.terminate()
        try:
            process.wait(STOP_WAIT)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                process.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(STOP_WAIT)
        self._ended(script_id, run, why)
        return self._status(script_id)

    def _ended(self, script_id: str, run: dict, why: str) -> None:
        code = run["process"].returncode
        stamp = self._now().strftime("%Y-%m-%d %H:%M:%S")
        with contextlib.suppress(OSError, ValueError):
            run["log"].write(f"--- {why} {stamp} IST (exit code {code}) ---\n".encode())
            run["log"].close()
        with self._lock:
            self._last[script_id] = {"ended": stamp, "exit_code": code, "why": why}

    def reap(self) -> None:
        """Notice scripts that ended by themselves; a failure is an alert."""
        with self._lock:
            done = [(i, r) for i, r in self._running.items() if r["process"].poll() is not None]
            for script_id, _ in done:
                self._running.pop(script_id, None)
        for script_id, run in done:
            self.automation.drop_session_key(script_id)
            code = run["process"].returncode
            self._ended(script_id, run, "finished" if code == 0 else "failed")
            if code != 0:
                self._notify(f"Script “{run['name']}” stopped with an error",
                             f"Exit code {code}. Open Automation → its log to see why.", "bad")

    def stop_all(self, why: str = "stopped (desk closing)") -> None:
        with self._lock:
            ids = list(self._running)
        for script_id in ids:
            self.stop(script_id, quiet=True, why=why)

    def tick(self) -> None:
        """Start and stop scripts on their schedules. The algo engine calls this every few seconds."""
        self.reap()
        if not self.allowed:
            return
        now = self._now()
        day, clock = now.strftime("%Y-%m-%d"), now.strftime("%H:%M")
        for script_id in self.ids():
            try:
                meta = self._meta(script_id)
            except (OSError, ValueError, ScriptError):
                continue
            schedule = meta.get("schedule") or {}
            with self._lock:
                running = self._running.get(script_id)
            if running and running["by"] == "schedule" and (clock >= schedule.get("stop", "23:59") or not schedule.get("on")):
                self.stop(script_id, quiet=True, why="stopped by schedule")
                continue
            if running or not schedule.get("on") or self._auto_day.get(script_id) == day:
                continue
            if now.weekday() not in schedule.get("days", []):
                continue
            if schedule.get("trading_days_only", True) and not market.is_trading_day(now):
                continue
            if not schedule["start"] <= clock < schedule["stop"]:
                continue
            self._auto_day[script_id] = day
            try:
                self.start(script_id, by="schedule")
            except ScriptError as exc:
                self._notify(f"Script “{meta.get('name')}” did not start", str(exc), "bad")


def run_script(path: str) -> None:
    """The desktop backend re-entered as a script runner (``desk-backend --run-script main.py``)."""
    import runpy

    script = Path(path).resolve()
    sys.argv = [str(script)]
    sys.path.insert(0, str(script.parent))
    runpy.run_path(str(script), run_name="__main__")

