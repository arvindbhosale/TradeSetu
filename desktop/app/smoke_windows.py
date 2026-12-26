"""Start the built Windows app and use it: the User manual and Trading notes links must open their page in a window
of the app, and the notes PDF must reach Downloads.

    python desktop/app/smoke_windows.py desktop/app/src-tauri/target/release/tradesetu.exe

Drives the real windows through UI Automation (`pip install pywinauto`), the way a screen reader would.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from pywinauto import Desktop

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from desk import disclaimer  # noqa: E402

LOG = Path(os.environ.get("LOCALAPPDATA", "")) / "in.tradesetu.desktop" / "logs" / "backend.log"
PID = 0


def windows() -> list:
    return [w for w in Desktop(backend="uia").windows(process=PID) if w.rectangle().width() > 100]


def pages(title: str) -> list:
    """The web pages shown in the app's windows whose title starts with `title`."""
    found = []
    for window in windows():
        found += [d for d in window.descendants(control_type="Document") if d.window_text().startswith(title)]
    return found


def link(title: str, text: str):
    for page in pages(title):
        for a in page.descendants(control_type="Hyperlink"):
            if a.window_text().strip() == text:
                return a
    return None


def wait_for(what: str, check, seconds: float):
    deadline, problem = time.time() + seconds, None
    while time.time() < deadline:
        try:
            found = check()
        except Exception as err:  # noqa: BLE001 - a window can change while it is read; try again
            found, problem = None, err
        if found:
            print(f"ok: {what}", flush=True)
            return found
        time.sleep(1)
    print(f"FAILED: {what} (last problem: {problem!r})")
    print("pages open in the app:", [d.window_text() for d in pages("")])
    if LOG.exists():
        lines = LOG.read_text(encoding="utf-8", errors="replace").splitlines()
        print("\n".join([line for line in lines if "[TradeSetu app]" in line] + ["log ends:"] + lines[-15:]))
    sys.exit(1)


def main(exe: str) -> None:
    global PID
    home = Path(tempfile.mkdtemp())
    for folder in (home, home / "desk"):        # the first-start question is not what is tested here
        folder.mkdir(exist_ok=True)
        (folder / "disclaimer.json").write_text(json.dumps({"version": disclaimer.VERSION}), encoding="utf-8")
    downloads = Path.home() / "Downloads"
    before = set(downloads.glob("trading-notes*.pdf"))
    app = subprocess.Popen([exe], env={**os.environ, "TRADESETU_HOME": str(home), "BHARAT_DESK_HOME": str(home)})
    PID = app.pid
    try:
        manual = wait_for("the desk opens", lambda: link("", "User manual"), 150)
        manual.invoke()
        wait_for("User manual opens in its own window", lambda: pages("User manual"), 40)
        assert len(windows()) == 2, f"{len(windows())} windows"
        wait_for("the desk still answers", lambda: link("", "Trading notes"), 20).invoke()
        wait_for("Trading notes open in their own window", lambda: pages("Trading notes"), 40)
        wait_for("the PDF link is there", lambda: link("Trading notes", "Download PDF"), 40).invoke()
        saved = wait_for("the notes PDF is saved to Downloads",
                         lambda: set(downloads.glob("trading-notes*.pdf")) - before, 60)
        time.sleep(2)
        assert next(iter(saved)).read_bytes()[:5] == b"%PDF-", "the saved file is not a PDF"
        assert app.poll() is None, "the app closed"
    finally:
        app.terminate()


if __name__ == "__main__":
    main(sys.argv[1])
