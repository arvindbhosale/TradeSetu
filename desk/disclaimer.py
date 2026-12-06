"""Risk disclaimer the user must accept once before using the desk.

The accepted version and time are kept in ``disclaimer.json`` in the desk home. When the
wording changes, raise ``VERSION`` so everyone is asked again: an acceptance on record then
always matches the text the user actually read. The same text goes into the Windows
installer (``desktop/app/src-tauri/DISCLAIMER.txt``); a test keeps the two in step.
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from pathlib import Path

VERSION = 1
DATED = "6 Dec 2026"
TITLE = "Before you use TradeSetu"

POINTS: list[tuple[str, str]] = [
    ("Not advice.", "TradeSetu is software for learning and research. Nothing in it (backtests, signals, "
     "AI reports, built-in strategies) is advice to buy, sell or hold anything."),
    ("Not SEBI registered.", "The makers and contributors of TradeSetu are not registered with SEBI as "
     "investment advisers, research analysts, stock brokers or algo providers."),
    ("Your trades, your decision.", "Every order goes from your own broker account and API keys, and you set "
     "up and switch on every algo. You must follow SEBI, exchange and broker rules (static IP, algo approval "
     "where needed)."),
    ("You can lose money.", "Futures and options can lose more than you put in. SEBI found that about 9 out of "
     "10 individual F&O traders lost money. Trade only money you can afford to lose."),
    ("Backtests and paper trades are not real results.", "Past results do not promise future profit."),
    ("Software can fail.", "Bugs, wrong data, internet, broker or exchange outages can cause wrong, late or "
     "missed orders. Keep a Stoploss at your broker and watch your positions."),
    ("No warranty, no liability.", "TradeSetu is free and given \"as is\" (MIT licence). To the fullest extent "
     "the law allows, the makers and contributors are not responsible for any loss or damage from using it."),
]

AGREE = ("I have read and understood this. I take all the risk of my trades and agree that the makers and "
         "contributors of TradeSetu are not responsible for my losses.")


def plain_text() -> str:
    """The disclaimer as plain text, as the installer shows it."""
    lines = [TITLE, "", f"Version {VERSION}, {DATED}", ""]
    for number, (head, body) in enumerate(POINTS, 1):
        lines += [f"{number}. {head} {body}", ""]
    lines += ["By clicking I Agree you confirm: " + AGREE, ""]
    return "\r\n".join(lines)


class Disclaimer:
    """Who accepted which version, and when. One record per desk."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def status(self) -> dict:
        record = self._load()
        accepted = record.get("version") == VERSION
        return {"version": VERSION, "dated": DATED, "title": TITLE, "agree": AGREE,
                "points": [{"head": h, "body": b} for h, b in POINTS],
                "accepted": accepted, "accepted_at": record.get("accepted_at") if accepted else None}

    def accept(self, version: int, who: str = "", client: str = "", agent: str = "") -> dict:
        if version != VERSION:
            raise ValueError("The disclaimer has changed. Reload the page and read the new text.")
        with self._lock:
            record = self._load()
            history = record.get("history") if isinstance(record.get("history"), list) else []
            entry = {"version": VERSION, "accepted_at": datetime.now(UTC).isoformat(timespec="seconds"),
                     "user": who, "client": client, "agent": agent[:200]}
            record = {"version": VERSION, "accepted_at": entry["accepted_at"], "history": (history + [entry])[-50:]}
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(record, indent=2), encoding="utf-8")
            tmp.replace(self.path)
        return self.status()
