"""What every non-Kite broker shares: the Kite-shaped surface the desk calls, over the broker's REST API.

The desk was written against :class:`desk.kite.KiteMCP`: methods such as ``holdings()`` or ``quotes()`` and
``call(tool)`` for the MCP tool names (``search_instruments``, ``get_trades``), with answers in Kite's
shape. A :class:`RestBroker` answers the same way, so nothing else in the desk changes with the broker.

An adapter implements the ``_native_*`` methods and the instrument file reader; this class does the
symbol translation (Kite names in, Kite names out), sessions, errors and candle resampling.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import threading
import time as _time
from datetime import datetime, timedelta
from pathlib import Path

from .. import callstats
from ..kite import KiteError, _resampled_rows
from .instruments import Master, MasterCache
from .localgtt import LocalGtt

logger = logging.getLogger(__name__)

# The Kite MCP tools a REST broker stands in for. GTTs are kept by the desk itself (localgtt.py): it watches the
# price and sends the limit order, so they work only while the desk runs.
TOOLS = ("login", "get_profile", "get_margins", "get_holdings", "get_positions", "get_orders", "get_trades",
         "get_ltp", "get_quotes", "get_historical_data", "search_instruments", "place_order", "cancel_order",
         "get_gtts", "place_gtt_order", "delete_gtt_order", "modify_gtt_order")
AUTO_LOGIN_GAP = 120.0              # seconds between automatic sign-in tries (TOTP brokers)

ORDER_STATUS = {
    # Kite's words: COMPLETE, OPEN, CANCELLED, REJECTED, TRIGGER PENDING. Anything unknown stays OPEN so the
    # desk keeps watching it rather than assuming a fill.
    "COMPLETE": "COMPLETE", "COMPLETED": "COMPLETE", "TRADED": "COMPLETE", "EXECUTED": "COMPLETE", "FILLED": "COMPLETE",
    "CANCELLED": "CANCELLED", "CANCELED": "CANCELLED", "EXPIRED": "CANCELLED",
    "REJECTED": "REJECTED", "FAILED": "REJECTED",
    "TRIGGER PENDING": "TRIGGER PENDING", "TRIGGER_PENDING": "TRIGGER PENDING",
}


def kite_status(raw) -> str:
    text = str(raw or "").strip().upper()
    return ORDER_STATUS.get(text, "OPEN")


def next_at(now: datetime, hour: int, minute: int = 0) -> datetime:
    """The next ``hour:minute`` on the clock after ``now`` (same day if still ahead, else tomorrow)."""
    end = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return end if now < end else end + timedelta(days=1)


def ist_now() -> datetime:
    from .. import market

    return market.now_ist()


class RestBroker:
    """Base for a broker reached over its own REST API. Subclasses set the class attributes below."""

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        callstats.track_methods(cls)          # requests a subclass method sends are counted under its kind

    name = ""                 # registry key, e.g. "upstox"
    label = ""                # shown to the user, e.g. "Upstox"
    base_url = ""
    fields: tuple = ()        # credential fields: dicts {key, label, secret, required, hint}
    login_kind = "token"      # "oauth" (browser redirect), "totp" (desk signs in itself) or "token" (pasted)
    session_note = "until the next morning"   # how long one sign-in lasts, for the morning reminder
    minutes = (1,)            # intraday candle sizes the broker serves natively, in minutes
    resting_stops = False     # a GTT's stoploss leg rests at the broker as an SL order (localgtt.py)
    candle_days = 30          # most days of intraday candles per request
    day_candle_days = 365     # most days of day candles per request

    def __init__(self, session_path=None, http=None):
        from ..settings import home

        self.creds: dict = {}
        self.token: str | None = None
        self._token_until: datetime | None = None
        self.error: str | None = None
        self._connected = False
        self._lock = threading.RLock()
        self._session_path = session_path or home() / "broker-sessions.json"
        self._http = http                    # injected in tests: callable(method, url, **kw) -> (status, json)
        self.masters = MasterCache(self._load_instruments)
        self.tools = {}
        self.local_gtt = LocalGtt(self, None if session_path is None else Path(session_path).with_name("broker-gtts.json"))
        self._auto_login_at = float("-inf")      # never tried; 0 would mean "when the machine booted"
        self._auto_login_failed: str | None = None

    # -- lifecycle ---------------------------------------------------------

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def can_trade(self) -> bool:
        return self._connected and "place_order" in self.tools

    def status(self) -> dict:
        return {
            "connected": self.connected, "can_trade": self.can_trade, "tools": sorted(self.tools),
            "missing_order_tools": [], "transport": "rest", "endpoint": self.base_url, "fallback_from": None,
            "error": self.error, "broker": self.name, "broker_label": self.label, "signed_in": bool(self.token),
            "login_kind": self.login_kind, "session_until": self.session_until(),
        }

    def session_until(self) -> str | None:
        """When today's sign-in ends, as "03:30 AM, 13 Dec" (IST), or None when not signed in."""
        if not self.token:
            return None
        until = getattr(self, "_token_until", None)
        if until is None:
            return None
        return until.strftime("%I:%M %p, %d %b").lstrip("0")

    @classmethod
    def browser_login(cls, entry: dict) -> bool:
        """True when these saved credentials sign in through the broker's web page (a link can be sent)."""
        return cls.login_kind == "oauth"

    def token_ends(self, now: datetime) -> datetime | None:
        """When a token issued at ``now`` (IST) stops working; None to keep it for the calendar day only."""
        return None

    def connect(self, entry: dict, timeout: float = 60.0) -> dict:
        """Take the broker's credentials from Settings. Signing in is :meth:`login`."""
        with self._lock:
            entry = {k: str(v).strip() for k, v in (entry or {}).items() if v is not None}
            missing = [f["label"] for f in self.fields if f.get("required") and not entry.get(f["key"])]
            if missing:
                self.error = f"{self.label} needs {', '.join(missing)} in Settings → Broker."
                raise KiteError(self.error)
            self.creds, self.error = entry, None
            tools = TOOLS + (("modify_order",) if type(self)._native_modify is not RestBroker._native_modify else ()) \
                + (("get_basket_margins",) if hasattr(self, "basket_margins") else ())
            self.tools = {tool: {"description": "", "schema": {}} for tool in tools}
            self._connected = True
            self._auto_login_failed = None
            self.token = entry.get("access_token") or self._saved_token()
            self.local_gtt.start()
            return self.status()

    def disconnect(self) -> None:
        with self._lock:
            self._connected, self.tools = False, {}
            self.local_gtt.stop()

    def auto_login(self) -> bool:
        """Sign in again without the user, for brokers whose sign-in needs no browser (TOTP). Stops after a refusal
        until the credentials are saved again or the user signs in, so a wrong MPIN is not tried over and over."""
        if self.login_kind != "totp" or not self._connected or self._auto_login_failed:
            return False
        if any(f.get("required") and not self.creds.get(f["key"]) for f in self.fields):
            return False
        now = _time.monotonic()
        if now - self._auto_login_at < AUTO_LOGIN_GAP:
            return False
        self._auto_login_at = now
        try:
            self.login()
        except KiteError as exc:
            if not getattr(exc, "needs_login", False) and "did not answer" not in str(exc):
                self._auto_login_failed = str(exc)
            logger.warning("%s automatic sign-in failed: %s", self.label, exc)
            return False
        logger.info("%s signed in again automatically", self.label)
        return bool(self.token)

    def _saved_token(self) -> str | None:
        """The session token from an earlier sign-in while it is still good. Broker sessions end every night."""
        with contextlib.suppress(OSError, ValueError, TypeError):
            saved = json.loads(self._session_path.read_text(encoding="utf-8")).get(self.name) or {}
            if not saved.get("token"):
                return None
            now = ist_now()
            if saved.get("until"):
                until = datetime.fromisoformat(saved["until"])
                if now < until:
                    self._token_until = until
                    return saved["token"]
                return None
            if saved.get("day") == now.strftime("%Y-%m-%d"):
                return saved["token"]
        return None

    def _save_token(self, token: str, extra: dict | None = None) -> None:
        now = ist_now()
        self.token, self._auto_login_failed = token, None
        self._token_until = self.token_ends(now)
        self._write_session({"token": token, "day": now.strftime("%Y-%m-%d"),
                             **({"until": self._token_until.isoformat()} if self._token_until else {}), **(extra or {})})

    def _write_session(self, entry: dict | None) -> None:
        try:
            data = json.loads(self._session_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if entry is None:
            data.pop(self.name, None)
        else:
            data[self.name] = entry
        tmp = self._session_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        with contextlib.suppress(OSError):
            os.chmod(tmp, 0o600)
        os.replace(tmp, self._session_path)

    def logout(self) -> dict:
        """End today's sign-in here (and at the broker where it offers that)."""
        with self._lock:
            if self.token:
                with contextlib.suppress(KiteError):
                    self._native_logout()
            self.token, self._token_until = None, None
            self._write_session(None)
            return self.status()

    def _native_logout(self) -> None:
        return None

    def stream_url(self) -> str | None:
        """The address of the broker's live price WebSocket for this sign-in; None when the desk cannot stream it."""
        return None

    def login(self) -> dict:
        """Start a sign-in. OAuth brokers answer with a link; the others sign in here and say so."""
        raise NotImplementedError

    def complete_login(self, params: dict) -> dict:
        """Finish an OAuth sign-in with the query the broker redirected back with."""
        raise KiteError(f"{self.label} does not sign in through a browser redirect.")

    def new_state(self) -> str:
        """A one-time value for an OAuth sign-in: the redirect back must carry it (no forged sign-ins)."""
        import secrets

        self._oauth_state = f"{self.name}-{secrets.token_urlsafe(16)}"
        return self._oauth_state

    def check_state(self, params: dict) -> None:
        import hmac

        expected, self._oauth_state = getattr(self, "_oauth_state", None), None
        if not expected or not hmac.compare_digest(str(params.get("state") or ""), expected):
            raise KiteError(f"This {self.label} sign-in link is stale or was not started from this desk. "
                            f"Press Log in again.")

    # -- HTTP --------------------------------------------------------------

    def headers(self) -> dict:
        return {"Accept": "application/json", "Content-Type": "application/json"}

    def request(self, method: str, path: str, *, params=None, json_body=None, data=None, headers=None,
                auth: bool = True, base: str | None = None, timeout: float = 30.0, content: str | None = None,
                retry: bool = True):
        """One API call; returns the decoded JSON. Raises KiteError (``needs_login`` on 401/403). A TOTP broker whose
        session has ended signs in again by itself and the call is sent once more."""
        if auth and not self.token and not self.auto_login():
            raise KiteError(f"Not signed in to {self.label}. Press Log in on the Trade tab.", needs_login=True)
        url = (base or self.base_url) + path
        sent = {**self.headers(), **(headers or {})}
        started = _time.monotonic()
        if self._http is not None:
            extra = {"content": content} if content is not None else {}
            try:
                status, body = self._http(method, url, params=params, json=json_body, data=data, headers=sent, **extra)
            except Exception as exc:
                callstats.record(self.name, 0, _time.monotonic() - started, message=str(exc))
                raise
        else:
            import httpx

            try:
                response = httpx.request(method, url, params=params, json=json_body, data=data, headers=sent,
                                         timeout=timeout, content=content)
            except httpx.HTTPError as exc:
                callstats.record(self.name, 0, _time.monotonic() - started, message=str(exc))
                raise KiteError(f"{self.label} did not answer: {exc}") from exc
            status = response.status_code
            try:
                body = response.json()
            except ValueError:
                body = {"message": response.text[:300]}
        callstats.record(self.name, status, _time.monotonic() - started,
                         message=self.message(body) if status >= 400 or status == 200 and self.failed(body) else "")
        if (status == 401 and self.unauthorized_means_session(body)) or (status == 403 and self.forbidden_means_session(body)) \
                or self.session_expired(status, body):
            self.token = None
            if auth and retry and self.auto_login():
                return self.request(method, path, params=params, json_body=json_body, data=data, headers=headers,
                                    auth=auth, base=base, timeout=timeout, content=content, retry=False)
            raise KiteError(f"{self.label} session expired or was refused: {self.message(body)}. Log in again.",
                            needs_login=True)
        if status >= 400 or self.failed(body):
            raise KiteError(f"{self.label}: {self.message(body) or f'HTTP {status}'}")
        return body

    def session_expired(self, status: int, body) -> bool:
        return False

    def unauthorized_means_session(self, body) -> bool:
        """Whether an HTTP 401 means the session ended (almost always) rather than, say, a refused IP."""
        return True

    def forbidden_means_session(self, body) -> bool:
        """Whether an HTTP 403 means the session ended (most brokers) rather than a refused IP or permission."""
        return True

    def failed(self, body) -> bool:
        return isinstance(body, dict) and str(body.get("status", "")).lower() in ("error", "failure", "false")

    @staticmethod
    def message(body) -> str:
        if not isinstance(body, dict):
            return str(body)[:300]
        for key in ("message", "errorMessage", "error_message", "remarks", "emsg"):
            if body.get(key):
                return str(body[key])[:300]
        errors = body.get("errors") or body.get("error")
        if isinstance(errors, list) and errors and isinstance(errors[0], dict):
            return str(errors[0].get("message") or errors[0])[:300]
        if isinstance(errors, dict):
            return str(errors.get("message") or errors.get("displayMessage") or errors)[:300]
        return ""

    # -- instruments ---------------------------------------------------------

    def _load_instruments(self):
        raise NotImplementedError

    def download(self, url: str, timeout: float = 120.0) -> bytes:
        """A public instrument file, cached on disk for the day."""
        import hashlib

        from ..settings import home

        folder = home() / "instruments"
        folder.mkdir(exist_ok=True)
        day = ist_now().strftime("%Y-%m-%d")
        path = folder / f"{self.name}-{hashlib.sha1(url.encode()).hexdigest()[:10]}-{day}"
        if path.exists() and path.stat().st_size:
            return path.read_bytes()
        import httpx

        try:
            response = httpx.get(url, timeout=timeout, follow_redirects=True)
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise KiteError(f"Could not download {self.label}'s instrument list: {exc}") from exc
        for old in folder.glob(f"{self.name}-*"):
            if not old.name.endswith(day):          # earlier days only: other files of today stay cached
                with contextlib.suppress(OSError):
                    old.unlink()
        path.write_bytes(response.content)
        return response.content

    def master(self) -> Master:
        return self.masters.get(ist_now().strftime("%Y-%m-%d"))

    def row(self, instrument: str) -> dict:
        found = self.master().get(instrument)
        if not found:
            raise KiteError(f"{self.label} does not list {instrument}.")
        return found

    def rows(self, instruments: list[str]) -> dict[str, dict]:
        """Kite name → row for the instruments the broker lists (unknown ones are left out)."""
        master, out = self.master(), {}
        for instrument in instruments:
            found = master.get(instrument)
            if found:
                out[instrument] = found
        return out

    def by_key(self, key) -> dict | None:
        return self.master().by_key.get(str(key))

    def kite_names(self, row: dict, native_symbol: str = "", exchange: str = "") -> tuple[str, str]:
        """(exchange, tradingsymbol) as Kite spells them, for a row of the broker's own answer."""
        if row:
            return row["exchange"], row["tradingsymbol"]
        return exchange, native_symbol

    # -- the Kite-shaped surface ---------------------------------------------

    def call(self, tool: str, arguments: dict | None = None, timeout: float = 45.0):
        if not self._connected:
            raise KiteError(f"not connected to {self.label}")
        if tool not in self.tools:
            raise KiteError(f'{self.label} has no "{tool}" here')
        args = arguments or {}
        if tool == "search_instruments":
            return self.master().search(args.get("query", ""), args.get("filter_on", "id"))
        if tool == "get_trades":
            return self.trades()
        if tool == "get_gtts":
            return self.gtts()
        if tool == "get_basket_margins" and hasattr(self, "basket_margins"):
            return self.basket_margins(list(args.get("orders") or []))
        if tool == "place_gtt_order":
            return self.place_gtt(args)
        if tool == "delete_gtt_order":
            return self.delete_gtt(args.get("trigger_id"))
        if tool == "modify_gtt_order":
            args = dict(args)
            return self.modify_gtt(args.pop("trigger_id", None), args)
        if tool == "get_historical_data":
            raise KiteError("Use candles() with a Kite instrument name for this broker.")
        simple = {"get_profile": self.profile, "get_margins": self.margins, "get_holdings": self.holdings,
                  "get_positions": self.positions, "get_orders": self.orders, "login": self.login}
        if tool in simple:
            return simple[tool]()
        if tool == "get_ltp":
            return {k: {"last_price": v} for k, v in self.ltp(args.get("instruments") or []).items()}
        if tool == "get_quotes":
            return self.quotes(args.get("instruments") or [])
        if tool == "place_order":
            return self.place_order(args)
        if tool == "cancel_order":
            return self.cancel_order(args.get("order_id"), args.get("variety", "regular"))
        if tool == "modify_order":
            args = dict(args)
            order_id, variety = args.pop("order_id", None), args.pop("variety", "regular")
            return self.modify_order(order_id, variety, **args)
        raise KiteError(f'{self.label} has no "{tool}" here')

    def profile(self) -> dict:
        return self._native_profile()

    def margins(self) -> dict:
        return self._native_margins()

    def holdings(self) -> list:
        return self._native_holdings()

    def positions(self) -> list:
        return self._native_positions()

    def orders(self) -> list:
        return self._native_orders()

    def trades(self) -> list:
        return self._native_trades()

    def gtts(self) -> list:
        return self.local_gtt.rows()

    def place_gtt(self, args: dict):
        return self.local_gtt.place(args)

    def delete_gtt(self, trigger_id):
        return self.local_gtt.delete(trigger_id)

    def modify_gtt(self, trigger_id, args: dict):
        return self.local_gtt.modify(trigger_id, args)

    def ltp(self, instruments: list[str]) -> dict[str, float]:
        if not instruments:
            return {}
        return {k: float(q["last_price"]) for k, q in self.quotes(instruments).items()
                if isinstance(q.get("last_price"), (int, float)) and q["last_price"] > 0}

    def quotes(self, instruments: list[str]) -> dict[str, dict]:
        known = self.rows(list(dict.fromkeys(instruments)))
        return self._native_quotes(known) if known else {}

    def place_order(self, order: dict):
        if order.get("variety") not in (None, "", "regular", "amo"):
            raise KiteError(f"{self.label}: only regular and after-market orders are supported here.")
        row = self.row(f"{order.get('exchange')}:{order.get('tradingsymbol')}")
        return self._native_place(row, order)

    def cancel_order(self, order_id: str, variety: str = "regular"):
        return self._native_cancel(str(order_id))

    def modify_order(self, order_id: str, variety: str = "regular", **changes):
        """Change an open order's price, trigger, type or quantity (Kite's ``modify_order`` arguments)."""
        if "modify_order" not in self.tools:
            raise KiteError(f"{self.label}: changing an open order is not supported here. Cancel it and place a new one.")
        return self._native_modify(str(order_id), changes)

    def instrument(self, name: str) -> dict | None:
        """The broker's row for a Kite instrument name, or None when it does not list it."""
        return self.master().get(str(name).strip().upper())

    def candles(self, instrument: str, interval: str, start, end, continuous: bool = False, oi: bool = False) -> list:
        """Candles in Kite's row shape (``date`` with +05:30, open, high, low, close, volume[, oi])."""
        from .. import data

        row = self.row(instrument)
        spec = data.INTERVALS[interval]
        if interval == "1d":
            native = None
        else:
            native = max((m for m in self.minutes if spec["minutes"] % m == 0), default=None)
            if native is None:
                raise KiteError(f"{self.label} has no candles that make {spec['label']} ones.")
            start = start.replace(hour=0, minute=0, second=0, microsecond=0)
        step = self.candle_span(native)
        rows, cursor = [], start
        while cursor <= end:
            stop = min(cursor + timedelta(days=step), end)
            rows.extend(self._native_candles(row, native, cursor, stop, oi))
            cursor = stop + timedelta(seconds=1)
            if stop >= end:
                break
        seen, unique = set(), []
        for r in sorted(rows, key=lambda r: r["date"]):
            if r["date"] not in seen:
                seen.add(r["date"])
                unique.append(r)
        if native and native != spec["minutes"]:
            return _resampled_rows(unique, spec["minutes"])
        return unique

    def candle_span(self, minutes: int | None) -> int:
        """Most days one candle request may cover: ``minutes`` is the broker's interval, None for day candles."""
        return self.day_candle_days if minutes is None else self.candle_days

    # -- adapter hooks -------------------------------------------------------

    def _native_profile(self) -> dict: raise NotImplementedError
    def _native_margins(self) -> dict: raise NotImplementedError
    def _native_holdings(self) -> list: raise NotImplementedError
    def _native_positions(self) -> list: raise NotImplementedError
    def _native_orders(self) -> list: raise NotImplementedError
    def _native_trades(self) -> list: raise NotImplementedError
    def _native_quotes(self, rows: dict[str, dict]) -> dict[str, dict]: raise NotImplementedError
    def _native_place(self, row: dict, order: dict) -> dict: raise NotImplementedError
    def _native_cancel(self, order_id: str) -> dict: raise NotImplementedError
    def _native_modify(self, order_id: str, changes: dict) -> dict: raise NotImplementedError
    def _native_candles(self, row: dict, minutes: int | None, start, end, oi: bool) -> list: raise NotImplementedError


callstats.track_methods(RestBroker)


def margins_shape(equity_available: float | None, equity_used: float | None = None,
                  commodity_available: float | None = None, commodity_used: float | None = None) -> dict:
    """Funds in Kite's ``get_margins`` shape (``equity`` and ``commodity`` segments)."""
    def segment(available, used):
        available = float(available or 0)
        return {"enabled": True, "net": available, "available": {"cash": available, "live_balance": available},
                "utilised": {"debits": float(used or 0)}}
    out = {"equity": segment(equity_available, equity_used)}
    if commodity_available is not None:
        out["commodity"] = segment(commodity_available, commodity_used)
    return out


def ist_stamp(value) -> str:
    """A candle time as Kite writes it, ``2025-11-14T09:15:00+0530``, from epoch seconds/ms or ISO text."""
    from .instruments import _IST

    if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
        number = float(value)
        stamp = datetime.fromtimestamp(number / 1000 if number > 1e11 else number, tz=_IST)
    else:
        text = str(value).strip().replace("Z", "+00:00")
        stamp = datetime.fromisoformat(text)
        stamp = stamp.replace(tzinfo=_IST) if stamp.tzinfo is None else stamp.astimezone(_IST)
    return stamp.strftime("%Y-%m-%dT%H:%M:%S+0530")


def kite_quote(row: dict, last=None, open_=None, high=None, low=None, close=None, volume=None, oi=None,
               average=None, buy_qty=None, sell_qty=None, lower=None, upper=None, last_time=None,
               bids=None, asks=None) -> dict:
    """A quote in Kite's ``get_quotes`` shape."""
    def num(v):
        try:
            return float(v) if v is not None and v != "" else None
        except (TypeError, ValueError):
            return None
    quote = {"instrument_token": row.get("instrument_token"), "last_price": num(last),
             "ohlc": {"open": num(open_), "high": num(high), "low": num(low), "close": num(close)},
             "volume": num(volume), "oi": num(oi), "average_price": num(average), "buy_quantity": num(buy_qty),
             "sell_quantity": num(sell_qty), "lower_circuit_limit": num(lower), "upper_circuit_limit": num(upper),
             "last_trade_time": last_time or ""}
    if quote["last_price"] is not None and quote["ohlc"]["close"]:
        quote["net_change"] = round(quote["last_price"] - quote["ohlc"]["close"], 4)
    if bids is not None or asks is not None:
        quote["depth"] = {"buy": bids or [], "sell": asks or []}
    return quote

