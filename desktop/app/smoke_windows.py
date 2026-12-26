"""Start the built Windows app and use it: the User manual and Trading notes links must open their page in a window
of the app, and the notes PDF must reach Downloads.

    python desktop/app/smoke_windows.py desktop/app/src-tauri/target/release/tradesetu.exe

Talks to the app's WebView2 over its remote debugging port. Needs `websockets`.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from websockets.sync.client import connect

PORT = 9333
LOG = Path(os.environ.get("LOCALAPPDATA", "")) / "in.tradesetu.desktop" / "logs" / "backend.log"


def pages() -> list[dict]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json", timeout=3) as r:
            return [p for p in json.load(r) if p.get("type") == "page"]
    except OSError:
        return []


def evaluate(page: dict, script: str):
    with connect(page["webSocketDebuggerUrl"], max_size=None) as ws:
        ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate",
                            "params": {"expression": script, "returnByValue": True, "userGesture": True}}))
        while True:
            answer = json.loads(ws.recv(timeout=20))
            if answer.get("id") == 1:
                return answer["result"].get("result", {}).get("value")


def wait_for(what: str, check, seconds: float):
    deadline = time.time() + seconds
    while time.time() < deadline:
        found = check()
        if found:
            print(f"ok: {what}", flush=True)
            return found
        time.sleep(0.5)
    log = LOG.read_text(encoding="utf-8", errors="replace")[-4000:] if LOG.exists() else "(no log)"
    sys.exit(f"FAILED: {what}\nopen pages: {[p['url'] for p in pages()]}\napp log:\n{log}")


def page_with(selector: str, path: str):
    for page in pages():
        if page["url"].split("#")[0].endswith(path) and page["url"].startswith("http://127.0.0.1:"):
            try:
                if evaluate(page, f"!!document.querySelector({selector!r})"):
                    return page
            except (OSError, TimeoutError):
                pass
    return None


def main(exe: str) -> None:
    home = tempfile.mkdtemp()
    downloads = Path.home() / "Downloads"
    before = set(downloads.glob("trading-notes*.pdf"))
    env = {**os.environ, "TRADESETU_HOME": home, "BHARAT_DESK_HOME": home,
           "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": f"--remote-debugging-port={PORT}"}
    app = subprocess.Popen([exe], env=env)
    try:
        desk = wait_for("the desk opens", lambda: page_with('a[href="/manual"]', "/"), 150)
        evaluate(desk, "document.querySelector('a[href=\"/manual\"]').click()")
        wait_for("User manual opens in its own window", lambda: page_with("main.manual h2", "/manual"), 30)
        evaluate(desk, "document.querySelector('a[href=\"/notes\"]').click()")
        notes = wait_for("Trading notes open in their own window", lambda: page_with("main.manual h2", "/notes"), 30)
        evaluate(notes, "document.querySelector('a.manual-pdf').click()")
        saved = wait_for("the notes PDF is saved to Downloads",
                         lambda: set(downloads.glob("trading-notes*.pdf")) - before, 60)
        time.sleep(2)
        assert next(iter(saved)).read_bytes()[:5] == b"%PDF-", "the saved file is not a PDF"
        assert page_with('a[href="/manual"]', "/"), "the desk itself is gone"
    finally:
        app.terminate()


if __name__ == "__main__":
    main(sys.argv[1])
