"""Option strategy setups saved by name in one JSON file. The backtest page and the F&O algo page share them."""

from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime
from pathlib import Path

from . import optstrat

MAX_SETUPS = 200
MAX_SIZE = 64 * 1024            # characters of one setup: the biggest real one is a few thousand


def check_setup(raw) -> dict:
    """A setup as the page sends it. Its rules are checked in full when it runs; here only that it can be opened."""
    if not isinstance(raw, dict):
        raise ValueError("The setup is not readable.")
    if raw.get("structure") not in optstrat.STRUCTURES and raw.get("structure") != optstrat.CUSTOM:
        raise ValueError("The setup names no option strategy this desk has.")
    if not isinstance(raw.get("underlying"), str) or not raw["underlying"]:
        raise ValueError("The setup names no index.")
    if not isinstance(raw.get("legs"), list) or not raw["legs"]:
        raise ValueError("Add at least one leg before saving.")
    if len(json.dumps(raw)) > MAX_SIZE:
        raise ValueError("The setup is too big to save.")
    return raw


class SetupStore:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self._lock = threading.Lock()

    def all(self) -> list[dict]:
        """Every saved setup, the latest first."""
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [r for r in rows if isinstance(r, dict) and isinstance(r.get("setup"), dict)] if isinstance(rows, list) else []

    def save(self, item: dict) -> dict:
        """Keep a setup; an ``id`` already saved is replaced."""
        name = str(item.get("name") or "").strip()[:80]
        if not name:
            raise ValueError("Give the setup a name.")
        setup = check_setup(item.get("setup"))
        with self._lock:
            rows = self.all()
            known = {r.get("id") for r in rows}
            entry = {"id": item["id"] if item.get("id") in known else uuid.uuid4().hex[:12], "name": name, "setup": setup,
                     "saved": datetime.now().isoformat(timespec="seconds")}
            rows = [r for r in rows if r.get("id") != entry["id"]]
            if len(rows) >= MAX_SETUPS:
                raise ValueError(f"At most {MAX_SETUPS} setups can be saved. Delete one first.")
            self._write([entry, *rows])
        return entry

    def delete(self, item_id: str) -> bool:
        with self._lock:
            rows = self.all()
            keep = [r for r in rows if r.get("id") != item_id]
            if len(keep) == len(rows):
                return False
            self._write(keep)
        return True

    def _write(self, rows: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        part = self.path.with_suffix(".part")
        part.write_text(json.dumps(rows, indent=1), encoding="utf-8")
        part.replace(self.path)                     # whole or not at all: a crash never leaves half a file
