"""The market structure scanner: a list of stocks and indices read on 15-minute, 1-hour, daily and weekly candles,
the trend of each, and a Telegram message when a new break of structure or change of character closes.

Each timeframe is read again once a candle of it has closed (a minute and a half after, so the broker has the
candle): every 15 minutes in market hours, every hour (and at 15:30), at 15:45 for the day (the exchange's
closing price comes out after 15:30), and on Friday at 15:45 for the week. Only a break on one of the two newest closed candles is sent, so a desk that was off does not send old
news; each break is sent once.
"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from tradingagents.dataflows.symbols import kite_instrument, normalize_symbol, safe_ticker_component

from . import data, market, structure as sx
from .settings import home

logger = logging.getLogger(__name__)

MAX_SYMBOLS = 50
# How long after a candle's end it is read: the broker has an intraday candle a little after the bell; the day's
# close is the exchange's closing price (the last half hour's average), published some minutes after 15:30.
GRACE = {"15m": timedelta(seconds=90), "1h": timedelta(seconds=90), "1d": timedelta(minutes=15), "1w": timedelta(minutes=15)}
DEFAULT_SYMBOLS = ["^NSEI", "^NSEBANK", "RELIANCE.NS", "HDFCBANK.NS", "ICICIBANK.NS", "INFY.NS", "TCS.NS"]
KITE_GAP = 0.35                         # Kite allows three history requests a second
KEEP_SENT = 3000


def symbols_of(raw) -> list[str]:
    """A clean list of NSE/BSE stocks and indices (NIFTY, BANKNIFTY, ^NSEI ...) from text or a list."""
    if isinstance(raw, str):
        raw = raw.replace(",", " ").split()
    if not isinstance(raw, list):
        raise ValueError("Give the symbols as a list")
    if len(raw) > MAX_SYMBOLS:
        raise ValueError(f"The structure scanner follows {MAX_SYMBOLS} symbols at most (the broker serves three "
                         f"candle requests a second)")
    out = []
    for item in raw:
        text = str(item).strip()
        if not text:
            continue
        try:
            symbol = safe_ticker_component(normalize_symbol(text))
        except ValueError:
            raise ValueError(f"“{text[:30]}” is not a valid symbol") from None
        if symbol not in data.KITE_INDEX and not kite_instrument(symbol):
            raise ValueError(f"{symbol} is not an NSE/BSE stock or a known index")
        if symbol not in out:
            out.append(symbol)
    return out


def display(symbol: str) -> str:
    names = {"^NSEI": "NIFTY 50", "^NSEBANK": "NIFTY BANK", "^BSESN": "SENSEX", "^INDIAVIX": "INDIA VIX"}
    if symbol in names:
        return names[symbol]
    if symbol in data.KITE_INDEX:
        return data.KITE_INDEX[symbol].split(":", 1)[1]
    return symbol[:-3] if symbol.endswith((".NS", ".BO")) else symbol


class StructureWatch:
    def __init__(self, kite, notifier, path: Path | None = None, fetch=None, now=market.now_ist,
                 is_trading_day=market.is_trading_day, background: bool = True, sleep=time.sleep):
        self.kite, self.notifier, self.fetch, self._now = kite, notifier, fetch, now
        self._trading, self._background, self._sleep = is_trading_day, background, sleep
        self.path = path or home() / "structure_watch.json"
        self._lock = threading.RLock()
        self._running: threading.Thread | None = None
        self._state = {"symbols": list(DEFAULT_SYMBOLS), "timeframes": list(sx.TIMEFRAMES), "params": dict(sx.DEFAULTS),
                       "watch": False, "alerts": False, "alert_timeframes": list(sx.TIMEFRAMES), "alert_kinds": ["bos", "choch"],
                       "rows": {}, "seen": {}, "sent": [], "checked": {}, "scanned_at": None, "last_alert": None}
        with contextlib.suppress(OSError, json.JSONDecodeError):
            stored = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(stored, dict):
                self._state.update({k: stored[k] for k in self._state if k in stored})

    def _save(self) -> None:
        with contextlib.suppress(OSError):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._state, indent=1), encoding="utf-8")
            tmp.replace(self.path)

    # -- settings ------------------------------------------------------------------------------------------

    def configure(self, payload: dict) -> dict:
        """Change the list, the timeframes, the swing settings or the alerts. A change to the list or the swing
        settings reads everything again on the next tick (and sends nothing for what it finds then)."""
        with self._lock:
            reset = False
            if "symbols" in payload:
                symbols = symbols_of(payload["symbols"])
                if not symbols:
                    raise ValueError("Add at least one stock or index")
                reset = reset or symbols != self._state["symbols"]
                self._state["symbols"] = symbols
            for key, allowed in (("timeframes", sx.TIMEFRAMES), ("alert_timeframes", sx.TIMEFRAMES),
                                 ("alert_kinds", sx.KIND_WORDS)):
                if key in payload:
                    value = payload[key]
                    if not isinstance(value, list) or any(v not in allowed for v in value):
                        raise ValueError(f"{key.replace('_', ' ')} must be some of {', '.join(allowed)}")
                    self._state[key] = [v for v in allowed if v in value]
            if not self._state["timeframes"]:
                raise ValueError("Pick at least one timeframe")
            if "params" in payload:
                params = sx.clean(payload["params"])
                reset = reset or params != self._state["params"]
                self._state["params"] = params
            if "watch" in payload:
                self._state["watch"] = bool(payload["watch"])
            if "alerts" in payload:
                self._state["alerts"] = bool(payload["alerts"])
            if reset:
                self._state["rows"], self._state["seen"], self._state["checked"] = {}, {}, {}
            self._save()
        return self.view()

    # -- reading -------------------------------------------------------------------------------------------

    def _due(self, now: datetime) -> list[tuple[str, datetime]]:
        out = []
        for tf in self._state["timeframes"]:
            boundary = sx.last_boundary(tf, now)
            if now - boundary < GRACE[tf]:
                boundary = sx.last_boundary(tf, boundary - timedelta(minutes=1))     # wait for the broker's candle
            if self._state["checked"].get(tf) != boundary.strftime("%Y-%m-%d %H:%M"):
                out.append((tf, boundary))
        return out

    def scan(self, due: list[tuple[str, datetime]] | None = None, force: bool = False) -> dict:
        """Read the list on the timeframes that are due (``due``, or every one when ``force``), update the table
        and send what is new."""
        now = self._now().replace(tzinfo=None)
        with self._lock:
            symbols, params = list(self._state["symbols"]), dict(self._state["params"])
            if force:
                due = [(tf, sx.last_boundary(tf, now)) for tf in self._state["timeframes"]]
            elif due is None:
                due = self._due(now)
        fresh, failed = [], []
        for tf, boundary in due:
            for symbol in symbols:
                try:
                    bars, source = sx.load(self.kite, symbol, tf, now, fetch=self.fetch)
                    row = sx.status(bars, tf, params)
                    row["source"] = source["name"] + (f" ({source['kite_error']})" if source["kite_error"] else "")
                    result = sx.analyse(bars, params)
                    fresh += self._new_events(symbol, tf, bars, result)
                except Exception as exc:  # noqa: BLE001 - one symbol's failure does not stop the scan
                    row = {"tf": tf, "label": sx.TIMEFRAMES[tf]["label"], "error": str(exc)[:200]}
                    failed.append(f"{display(symbol)} {sx.TIMEFRAMES[tf]['short']}: {str(exc)[:120]}")
                with self._lock:
                    self._state["rows"].setdefault(symbol, {})[tf] = row
                if getattr(self.kite, "connected", False):
                    self._sleep(KITE_GAP)
            with self._lock:
                self._state["checked"][tf] = boundary.strftime("%Y-%m-%d %H:%M")
        with self._lock:
            self._state["rows"] = {s: r for s, r in self._state["rows"].items() if s in symbols}
            if due:
                self._state["scanned_at"] = self._now().strftime("%Y-%m-%d %H:%M:%S")
            self._save()
        sent = self._send(fresh) if fresh else None
        return {"read": [tf for tf, _ in due], "new": fresh, "failed": failed, "sent": sent}

    def _new_events(self, symbol: str, tf: str, bars, result: dict) -> list[dict]:
        """Breaks on the two newest closed candles not reported before. The first read of a symbol and timeframe
        only notes where it stands."""
        key = f"{symbol}|{tf}"
        with self._lock:
            known = key in self._state["seen"]
            self._state["seen"][key] = bars.index[-1].isoformat()
            sent = set(self._state["sent"])
        out = []
        for ev in result["events"]:
            if ev["first"] or ev["at"] < len(bars) - 2:
                continue
            row = sx.event_row(ev, bars, tf)
            mark = f"{symbol}|{tf}|{row['time']}|{ev['kind']}|{ev['dir']}"
            if mark in sent:
                continue
            out.append({**row, "symbol": symbol, "name": display(symbol), "tf": tf, "id": mark,
                        "trend_after": result["trend"][-1]})
        if not known and out:
            with self._lock:           # the first look only notes what is there: those breaks are not news to send
                self._state["sent"] = (self._state["sent"] + [e["id"] for e in out])[-KEEP_SENT:]
            return []
        return out

    def _send(self, events: list[dict]) -> dict:
        """Record every new break; send the ones the alert settings ask for, in one message."""
        with self._lock:
            alerts, tfs, kinds = self._state["alerts"], self._state["alert_timeframes"], self._state["alert_kinds"]
            rows = {s: dict(r) for s, r in self._state["rows"].items()}
        lines = []
        for e in events:
            other = summary_for(rows.get(e["symbol"], {}))
            line = (f"{e['name']} · {sx.TIMEFRAMES[e['tf']]['label']}: {e['text']} — closed {e['close']:,.2f} "
                    f"{'above' if e['dir'] == 'up' else 'below'} {e['level']:,.2f} ({e['time']})")
            self.notifier.record(f"{e['name']}: {e['text']} ({sx.TIMEFRAMES[e['tf']]['label']})", line, "info")
            if e["tf"] in tfs and e["kind"] in kinds:
                lines.append(line + (f"\n   {other}" if other else ""))
        outcome = {"lines": len(lines), "error": None, "sent": False}
        target = self.notifier.telegram_target(require_alerts=False) if alerts and lines else None
        if alerts and lines and not target:
            outcome["error"] = "no Telegram chat linked"
        if target:
            text = "📐 Market structure\n" + "\n".join(lines)
            self.notifier.deliver(target, text)
            outcome["error"] = self.notifier.last_error
            outcome["sent"] = outcome["error"] is None
        with self._lock:
            self._state["sent"] = (self._state["sent"] + [e["id"] for e in events])[-KEEP_SENT:]
            if lines:
                self._state["last_alert"] = {"at": self._now().strftime("%Y-%m-%d %H:%M"), **outcome}
            self._save()
        return outcome

    # -- the clock -----------------------------------------------------------------------------------------

    def busy(self) -> bool:
        return self._running is not None and self._running.is_alive()

    def _start(self, **kwargs) -> bool:
        if self.busy():
            return False

        def run():
            try:
                self.scan(**kwargs)
            except Exception:  # noqa: BLE001 - tried again on a later tick
                logger.exception("structure scan failed")

        if not self._background:
            run()
            return True
        self._running = threading.Thread(target=run, name="desk-structure", daemon=True)
        self._running.start()
        return True

    def scan_now(self) -> bool:
        """Read every timeframe now, in the background."""
        return self._start(force=True)

    def tick(self) -> None:
        if not self._state["watch"] or self.busy():
            return
        now = self._now().replace(tzinfo=None)
        due = self._due(now)
        if not due:
            return
        if not self._trading(now):
            # A holiday: no candle closed today, so today's closes are noted as looked at without reading.
            # A week still closes on a Friday holiday (its last candle is Thursday's), so the week is read.
            idle = [(tf, b) for tf, b in due if b.date() == now.date() and tf != "1w"]
            if idle:
                with self._lock:
                    for tf, boundary in idle:
                        self._state["checked"][tf] = boundary.strftime("%Y-%m-%d %H:%M")
                    self._save()
                due = [x for x in due if x not in idle]
            if not due:
                return
        self._start(due=due)

    # -- the screen ----------------------------------------------------------------------------------------

    def view(self) -> dict:
        with self._lock:
            state = json.loads(json.dumps({k: v for k, v in self._state.items() if k not in ("sent", "seen")}))
        rows = []
        for symbol in state["symbols"]:
            r = state["rows"].get(symbol, {})
            rows.append({"symbol": symbol, "name": display(symbol), "timeframes": r, "summary": summary_for(r)})
        state["rows"] = rows
        state["busy"] = self.busy()
        state["defaults"] = dict(sx.DEFAULTS)
        state["timeframe_labels"] = {k: v["label"] for k, v in sx.TIMEFRAMES.items()}
        state["describe"] = sx.describe(state["params"])
        state["telegram"] = self.notifier.telegram_target(require_alerts=False) is not None
        return state


def summary_for(rows: dict) -> str:
    return sx.summary({tf: r for tf, r in rows.items() if isinstance(r, dict)})

