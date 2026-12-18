"""Kotak Neo, over the Neo Trade API v2 (endpoints read from Kotak's official ``kotakneoapi`` SDK 3.0).

Kotak signs in without a browser: the consumer key from the Neo app (Invest → Trade API), the registered
mobile number and client code (UCC), a TOTP from the key registered on Kotak's Trade API page, then the MPIN.
The answer names the server (``baseUrl``) that takes the rest of the day's calls. Order bodies are form posts
with the JSON under ``jData``, as Kotak asks.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import threading
import time as _time
from datetime import date, datetime, timedelta, timezone

from ..kite import KiteError
from .base import RestBroker, ist_stamp, kite_quote, kite_status, margins_shape, next_at
from .instruments import Contract, number
from .kotakfeed import DEFAULT_URL as FEED_URL, KotakFeed
from .totp import totp

LOGIN_URL = "https://mis.kotaksecurities.com"
CONFIG_URL = "https://lapi.kotaksecurities.com/5config/config"   # names each data centre's live feed address
FIN_KEY = "neotradeapi"
ORDER_SOURCE = "NEOTRADEAPI"
SEGMENTS = {"nse_cm": "NSE", "bse_cm": "BSE", "nse_fo": "NFO", "bse_fo": "BFO", "mcx_fo": "MCX"}
NATIVE_SEGMENT = {v: k for k, v in SEGMENTS.items()}
ORDER_TYPES = {"LIMIT": "L", "MARKET": "MKT", "SL": "SL", "SL-M": "SL-M"}
KITE_ORDER_TYPES = {v: k for k, v in ORDER_TYPES.items()}
INTERVALS = {1: "1min", 3: "3min", 5: "5min", 10: "10min", 15: "15min", 30: "30min", 60: "60min"}
# Days one candle request may span, by Kotak interval (a wider one is refused outright, not cut). One day short of
# Kotak's published 30/60/90/180, because both ends of the range count.
CANDLE_SPAN = {1: 29, 3: 29, 5: 29, 10: 59, 15: 59, 30: 89, 60: 89, None: 179}
CANDLE_YEARS = 5                 # Kotak refuses a from-date five years back or older
CANDLE_GAP = 1.0                 # seconds between candle requests: Kotak answers 429 to a faster steady pace
CANDLE_BURST = 3                 # requests let through back to back before the pace applies
RETRIES_429 = 4                  # tries again after 1, 2, 4 and 8 s (Kotak sends no Retry-After)
# An empty range (weekend, holiday, today before the open) comes back as a 400 fault with one of these texts.
NO_DATA = ("no data found", "data not available", "no data is available", "market has not yet opened")
# Kotak quotes and candles take an index by its name in place of a token. Names are matched case by case: candles
# sometimes know only the upper-case spelling (INDIA VIX), so that is tried next.
INDICES = (("NSE", "NIFTY 50", "nse_cm", "Nifty 50"), ("NSE", "NIFTY BANK", "nse_cm", "Nifty Bank"),
           ("NSE", "NIFTY FIN SERVICE", "nse_cm", "Nifty Fin Service"),
           ("NSE", "NIFTY MID SELECT", "nse_cm", "Nifty Mid Select"), ("NSE", "NIFTY NEXT 50", "nse_cm", "Nifty Next 50"),
           ("NSE", "INDIA VIX", "nse_cm", "India VIX"), ("BSE", "SENSEX", "bse_cm", "SENSEX"),
           ("BSE", "BANKEX", "bse_cm", "BANKEX"))
_IST = timezone(timedelta(hours=5, minutes=30))
logger = logging.getLogger(__name__)


class _Pace:
    """Kotak's candle requests, kept under its rate for the whole desk (charts, ticker strip and algos share it)."""

    def __init__(self, gap: float, burst: int):
        self.gap, self.burst = gap, burst
        self._lock = threading.Lock()
        self._tokens, self._at = float(burst), _time.monotonic()

    def wait(self) -> None:
        with self._lock:
            now = _time.monotonic()
            self._tokens = min(self.burst, self._tokens + (now - self._at) / self.gap)
            self._at = now
            self._tokens -= 1
            delay = -self._tokens * self.gap if self._tokens < 0 else 0.0
        if delay > 0:
            _time.sleep(delay)


CANDLE_PACE = _Pace(CANDLE_GAP, CANDLE_BURST)


def _expiry(value) -> date | None:
    """Expiry from the scrip master's epoch seconds. Some files count from 1980 (ten years short): add them back."""
    stamp = number(value, 0)
    if stamp <= 0:
        return None
    day = datetime.fromtimestamp(stamp, _IST).date()
    if day.year < 2020:
        day = datetime.fromtimestamp(stamp + 315511200, _IST).date()
    return day


def ist_now_date() -> date:
    return datetime.now(_IST).date()


def _tick(value) -> float:
    tick = number(value, 5)
    return (tick / 100 if tick >= 1 else tick) or 0.05


def contracts(text: str, segment: str):
    """One of Kotak's scrip master CSVs (columns ``pSymbol``, ``pTrdSymbol``, ...) as contracts."""
    exchange = SEGMENTS.get(segment)
    if not exchange:
        return
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    for raw in reader:
        r = {str(k or "").strip().rstrip(";"): str(v or "").strip() for k, v in raw.items()}
        token, trading = r.get("pSymbol"), r.get("pTrdSymbol", "").upper()
        name = r.get("pSymbolName", "").upper()
        if not token or not trading:
            continue
        if segment.endswith("_cm"):
            if "pISIN" in r and not r["pISIN"]:
                continue        # an index row (no ISIN): indices come from INDICES, by the name Kotak answers to
            group = r.get("pGroup", "").upper()
            if exchange == "NSE":
                if group not in ("EQ", "BE", "BZ", "SM", "ST"):
                    continue
                symbol = name if group == "EQ" else f"{name}-{group}"
            else:
                symbol = trading
            yield Contract(exchange=exchange, kind="EQ", key=f"{segment}|{token}", symbol=symbol, name=name,
                           lot_size=int(number(r.get("lLotSize"), 1)) or 1, tick_size=_tick(r.get("dTickSize")),
                           isin=r.get("pISIN", ""), native={"segment": segment, "token": token, "symbol": trading})
            continue
        inst, option = r.get("pInstType", "").upper(), r.get("pOptionType", "").upper()
        if inst.startswith("FUT"):
            kind = "FUT"
        elif inst.startswith("OPT") and option in ("CE", "PE"):
            kind = option
        else:
            continue
        expiry = _expiry(r.get("pExpiryDate") or r.get("lExpiryDate"))
        if not expiry:
            continue
        yield Contract(exchange=exchange, kind=kind, key=f"{segment}|{token}", symbol=trading, underlying=name,
                       name=name, expiry=expiry, strike=number(r.get("dStrikePrice")) / 100 if kind != "FUT" else 0.0,
                       lot_size=int(number(r.get("lLotSize"), 1)) or 1, tick_size=_tick(r.get("dTickSize")),
                       native={"segment": segment, "token": token, "symbol": trading})


def index_contracts():
    for exchange, symbol, segment, native_name in INDICES:
        yield Contract(exchange=exchange, kind="INDEX", key=f"{segment}|{native_name}", symbol=symbol, name=symbol,
                       native={"segment": segment, "token": native_name, "symbol": native_name, "index": True})


class KotakNeo(RestBroker):
    name, label = "kotak", "Kotak Neo"
    base_url = LOGIN_URL
    login_kind = "totp"
    session_note = "until midnight"
    fields = (
        {"key": "consumer_key", "label": "Consumer key", "required": True, "secret": True,
         "hint": "Neo app → Invest → Trade API → Generate application."},
        {"key": "mobile_number", "label": "Registered mobile number", "required": True, "secret": False,
         "hint": "With country code, for example +919876543210."},
        {"key": "ucc", "label": "Client code (UCC)", "required": True, "secret": False},
        {"key": "mpin", "label": "MPIN", "required": True, "secret": True},
        {"key": "totp_secret", "label": "TOTP secret", "required": True, "secret": True,
         "hint": "The text under the QR code when you register TOTP on Kotak's Trade API page."},
    )
    minutes = (1, 3, 5, 10, 15, 30, 60)
    candle_days, day_candle_days = 29, 179
    live_feed = KotakFeed
    resting_stops = True      # Kotak has no GTT or OCO: the stoploss of a desk GTT rests at Kotak as an SL order

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.sid: str | None = None
        self.server: str | None = None
        self.feed_url: str | None = None
        self._local = threading.local()

    def headers(self) -> dict:
        """The consumer key, and the session (Auth, Sid) once signed in. Quotes, candles and the symbol files go
        with the consumer key alone, as Kotak's SDK sends them (:meth:`_market`)."""
        out = {**super().headers(), "Authorization": self.creds.get("consumer_key", "")}
        if self.token and not getattr(getattr(self, "_local", None), "market", False):
            out.update({"Auth": self.token, "Sid": self.sid or "", "neo-fin-key": FIN_KEY})
        return out

    @staticmethod
    def message(body) -> str:
        """Kotak's error text: ``emsg``, or ``fault.message`` on the market-data endpoints."""
        if isinstance(body, dict):
            fault = body.get("fault")
            if isinstance(fault, dict) and fault.get("message"):
                return str(fault["message"])[:300]
        return RestBroker.message(body)

    def token_ends(self, now):
        return next_at(now, 0, 0)

    def session_expired(self, status: int, body) -> bool:
        """Kotak answers an ended session with an error body, sometimes under HTTP 200."""
        text = self.message(body).lower() if isinstance(body, dict) else ""
        code = str(body.get("code") or body.get("errorCode") or "") if isinstance(body, dict) else ""
        return code in ("900901", "900902") or ("session" in text and ("invalid" in text or "expired" in text)) \
            or ("token" in text and ("invalid" in text or "expired" in text))

    def failed(self, body) -> bool:
        return isinstance(body, dict) and (str(body.get("stat", "")).lower() == "not_ok" or bool(body.get("error"))
                                           or str(body.get("status", "")).lower() == "error" or bool(body.get("fault")))

    def connect(self, entry: dict, timeout: float = 60.0) -> dict:
        out = super().connect(entry, timeout)
        saved = self._saved_entry()
        if self.token and saved.get("token") == self.token:
            self.sid, self.server = saved.get("sid"), saved.get("server")
            self.feed_url = saved.get("feed_url")
        if not (self.sid and self.server):
            self.token = None
            out["signed_in"] = False
        return out

    def _saved_entry(self) -> dict:
        try:
            return json.loads(self._session_path.read_text(encoding="utf-8")).get(self.name) or {}
        except (OSError, ValueError, TypeError, AttributeError):
            return {}

    # -- sign-in -----------------------------------------------------------

    def login(self) -> dict:
        try:
            code = totp(self.creds["totp_secret"])
        except (ValueError, TypeError) as exc:
            raise KiteError("The Kotak Neo TOTP secret is not valid base32 text.") from exc
        self.token = None
        first = self.request("POST", "/login/1.0/tradeApiLogin", auth=False, base=LOGIN_URL, json_body={
            "mobileNumber": self.creds["mobile_number"], "ucc": self.creds["ucc"], "totp": code},
            headers={"neo-fin-key": FIN_KEY}) or {}
        view = first.get("data") or {}
        if not view.get("token"):
            raise KiteError(f"Kotak Neo refused the sign-in: {self.message(first) or 'check mobile number, UCC and TOTP'}")
        second = self.request("POST", "/login/1.0/tradeApiValidate", auth=False, base=LOGIN_URL,
                              json_body={"mpin": self.creds["mpin"]},
                              headers={"sid": view.get("sid", ""), "Auth": view["token"], "neo-fin-key": FIN_KEY}) or {}
        trade = second.get("data") or {}
        if not trade.get("token"):
            raise KiteError(f"Kotak Neo refused the MPIN: {self.message(second)}")
        self.sid, self.server = trade.get("sid"), (trade.get("baseUrl") or LOGIN_URL).rstrip("/")
        self.feed_url = self._feed_address(trade.get("dataCenter"), trade.get("feedUrl"))
        self._save_token(trade["token"], {"sid": self.sid, "server": self.server, "feed_url": self.feed_url})
        return {"url": None, "message": f"Signed in to Kotak Neo as {self.creds['ucc']}."}

    def _feed_address(self, data_centre, given) -> str:
        """The live feed address for the account's data centre (as Kotak's SDK finds it), else the one sign-in gave."""
        if data_centre:
            try:
                body = self.request("GET", "", auth=False, base=CONFIG_URL, timeout=5.0,
                                    params={"appVersion": "3.0.13", "platform": "api", "environment": "prod"}) or {}
                configs = ((body.get("data") or {}).get("configs") or {}) if isinstance(body, dict) else {}
                source = configs.get(f"{data_centre}_broadcast_source")
                found = configs.get(f"{data_centre}_{source}_broadcast_endpoint") if source else None
                if found:
                    return str(found)
            except KiteError:
                pass
        return str(given or FEED_URL)

    def _api(self, method: str, path: str, form: dict | None = None, params=None):
        """An account or order call: the session (Auth, Sid) goes with it."""
        kw = {"params": params, "base": self.server or LOGIN_URL}
        if form is not None:
            kw.update(data={"jData": json.dumps(form)}, headers={"Content-Type": "application/x-www-form-urlencoded"})
        return self.request(method, path, **kw)

    def _market(self, path: str, params=None, base: str | None = None, pace: _Pace | None = None):
        """A quote, candle or symbol-file call (the consumer key alone, no session needed), tried again after
        Kotak's "too many requests"."""
        self._local.market = True
        try:
            for attempt in range(RETRIES_429 + 1):
                if pace:
                    pace.wait()
                try:
                    return self.request("GET", path, params=params, auth=False, base=base or self.server or LOGIN_URL)
                except KiteError as exc:
                    text = str(exc).lower()
                    if attempt == RETRIES_429 or not ("429" in text or "too many" in text):
                        raise
                _time.sleep(2 ** attempt)
            return None
        finally:
            self._local.market = False

    @staticmethod
    def _rows(body) -> list:
        if isinstance(body, list):
            return body
        data = body.get("data") if isinstance(body, dict) else None
        return data if isinstance(data, list) else []

    # -- instruments ---------------------------------------------------------

    def _load_instruments(self):
        body = self._market("/script-details/1.0/masterscrip/file-paths", base=LOGIN_URL) or {}
        paths = ((body.get("data") or {}).get("filesPaths") or []) if isinstance(body, dict) else []
        out = list(index_contracts())
        for segment in SEGMENTS:
            url = next((p for p in paths if segment in str(p).lower()), None)
            if url:
                out.extend(contracts(self.download(url).decode("utf-8", "replace"), segment))
        return out

    def _names(self, r: dict) -> tuple[str, str]:
        segment = str(r.get("exSeg") or r.get("exchangeSegment") or "").lower()
        token = r.get("tok") or r.get("instrumentToken")
        row = self.by_key(f"{segment}|{token}") if segment and token else None
        return self.kite_names(row, str(r.get("trdSym") or r.get("symbol") or ""), SEGMENTS.get(segment, ""))

    # -- account -------------------------------------------------------------

    def _native_profile(self) -> dict:
        return {"user_id": self.creds.get("ucc"), "user_name": self.creds.get("ucc"), "broker": "KOTAK NEO"}

    def _native_margins(self) -> dict:
        data = self._api("POST", "/quick/user/limits", {"seg": "ALL", "exch": "ALL", "prod": "ALL"}) or {}
        net, collateral = number(data.get("Net")), number(data.get("Collateral"))
        out = margins_shape(net, number(data.get("MarginUsed")))
        out["equity"]["available"].update(cash=net - collateral, collateral=collateral)
        out["equity"]["utilised"]["m2m_unrealised"] = number(data.get("UnrealizedMtomPrsnt"))
        out["equity"]["utilised"]["m2m_realised"] = number(data.get("RealizedMtomPrsnt"))
        return out

    def _native_holdings(self) -> list:
        out = []
        for r in self._rows(self._api("GET", "/portfolio/v1/holdings")):
            # Kotak's holdings carry the exchange token as exchangeIdentifier (instrumentToken is its own number).
            exchange, symbol = self._names({**r, "tok": r.get("exchangeIdentifier") or r.get("instrumentToken"),
                                            "symbol": r.get("displaySymbol") or r.get("symbol")})
            quantity, average = int(number(r.get("quantity"))), number(r.get("averagePrice"))
            value = number(r.get("mktValue"))
            close = number(r.get("closingPrice")) or (value / quantity if quantity else 0.0)
            out.append({"tradingsymbol": symbol, "exchange": exchange or "NSE", "isin": r.get("isin"), "product": "CNC",
                        "quantity": quantity, "t1_quantity": 0, "average_price": average, "last_price": close,
                        "close_price": close, "pnl": number(r.get("mktValue")) - number(r.get("holdingCost"))})
        return out

    @staticmethod
    def _factor(r: dict) -> float:
        """Kotak's amounts are in price × quantity × this (lot multiplier and the price/quantity fractions)."""
        def part(a, b):
            top, bottom = number(r.get(a), 1.0) or 1.0, number(r.get(b), 1.0) or 1.0
            return top / bottom
        return (number(r.get("multiplier"), 1.0) or 1.0) * part("genNum", "genDen") * part("prcNum", "prcDen")

    def _native_positions(self) -> list:
        out = []
        for r in self._rows(self._api("GET", "/quick/user/positions")):
            exchange, symbol = self._names(r)
            factor = self._factor(r)
            cf_bought, cf_sold = number(r.get("cfBuyQty")), number(r.get("cfSellQty"))
            day_bought, day_sold = number(r.get("flBuyQty")), number(r.get("flSellQty"))
            bought, sold = cf_bought + day_bought, cf_sold + day_sold
            # Carried positions are valued at Kotak's previous close (upldPrc) when it gives one, like its own app.
            carried = number(r.get("upldPrc"))
            cf_buy_amt = carried * cf_bought * factor if carried > 0 else number(r.get("cfBuyAmt"))
            cf_sell_amt = carried * cf_sold * factor if carried > 0 else number(r.get("cfSellAmt"))
            buy_amt, sell_amt = cf_buy_amt + number(r.get("buyAmt")), cf_sell_amt + number(r.get("sellAmt"))
            net = int(bought - sold)
            buy_price = buy_amt / (bought * factor) if bought else 0.0
            sell_price = sell_amt / (sold * factor) if sold else 0.0
            out.append({"tradingsymbol": symbol, "exchange": exchange, "quantity": net,
                        "average_price": buy_price if net > 0 else sell_price if net < 0 else 0.0,
                        "overnight_quantity": int(cf_bought - cf_sold), "buy_quantity": int(bought),
                        "sell_quantity": int(sold), "buy_price": buy_price, "sell_price": sell_price,
                        "buy_value": buy_amt, "sell_value": sell_amt, "product": str(r.get("prod") or "").upper(),
                        "last_price": None, "multiplier": factor, "_cash": sell_amt - buy_amt})
        open_names = [f"{p['exchange']}:{p['tradingsymbol']}" for p in out if p["quantity"]]
        try:
            last = self.ltp(open_names) if open_names else {}
        except KiteError as exc:          # positions still show, without a live price, when quotes are refused
            logger.warning("Kotak Neo prices for open positions failed: %s", exc)
            last = {}
        for p in out:
            price = last.get(f"{p['exchange']}:{p['tradingsymbol']}")
            p["last_price"] = price
            p["pnl"] = p.pop("_cash") + (p["quantity"] * price * p["multiplier"] if price is not None else 0.0)
            p["m2m"] = p["pnl"]
        return out

    def _native_orders(self) -> list:
        out = []
        for r in self._rows(self._api("GET", "/quick/user/orders")):
            exchange, symbol = self._names(r)
            out.append({"order_id": str(r.get("nOrdNo")), "tradingsymbol": symbol, "exchange": exchange,
                        "transaction_type": "BUY" if str(r.get("trnsTp")).upper().startswith("B") else "SELL",
                        "quantity": int(number(r.get("qty"))), "filled_quantity": int(number(r.get("fldQty"))),
                        "price": number(r.get("prc")), "average_price": number(r.get("avgPrc")),
                        "trigger_price": number(r.get("trgPrc")), "status": kite_status(r.get("ordSt")),
                        "status_message": r.get("rejRsn"), "order_type": KITE_ORDER_TYPES.get(str(r.get("prcTp")), r.get("prcTp")),
                        "product": str(r.get("prod") or "").upper(), "tag": r.get("GuiOrdId") or r.get("ig"),
                        "order_timestamp": r.get("ordDtTm") or r.get("ordEntTm")})
        return out

    def _native_trades(self) -> list:
        out = []
        for r in self._rows(self._api("GET", "/quick/user/trades")):
            exchange, symbol = self._names(r)
            out.append({"trade_id": str(r.get("flId") or ""), "order_id": str(r.get("nOrdNo")), "tradingsymbol": symbol,
                        "exchange": exchange, "transaction_type": "BUY" if str(r.get("trnsTp")).upper().startswith("B") else "SELL",
                        "quantity": int(number(r.get("fldQty"))), "average_price": number(r.get("avgPrc")),
                        "product": str(r.get("prod") or "").upper(),
                        "fill_timestamp": r.get("exTm") or r.get("flDt"), "exchange_timestamp": r.get("exTm"),
                        "order_timestamp": r.get("ordEntTm")})
        return out

    # -- market data ---------------------------------------------------------

    def _native_quotes(self, rows: dict[str, dict]) -> dict[str, dict]:
        from urllib.parse import quote

        out, names, failure = {}, list(rows), None
        for start in range(0, len(names), 50):
            chunk = {f"{rows[n]['_native']['segment']}|{rows[n]['_native']['token']}": n for n in names[start:start + 50]}
            path = f"/script-details/1.0/quotes/neosymbol/{quote(','.join(chunk), safe='|,')}/all"
            try:
                body = self._market(path)
            except KiteError as exc:      # one refused batch (an unknown code) must not blank every other price
                logger.warning("Kotak Neo quotes refused for %d instruments: %s", len(chunk), exc)
                failure = exc
                continue
            answers = [q for q in (body if isinstance(body, list) else self._rows(body)) if isinstance(q, dict)]
            for position, q in enumerate(answers):
                name = self._quote_owner(q, chunk, position, len(answers))
                if not name or name in out:
                    continue
                ohlc, depth = q.get("ohlc") or {}, q.get("depth") or {}
                out[name] = kite_quote(
                    rows[name], number(q.get("ltp")), number(ohlc.get("open")), number(ohlc.get("high")),
                    number(ohlc.get("low")), number(ohlc.get("close")), number(q.get("last_volume")),
                    number(q.get("open_int")), number(q.get("avg_cost")), number(q.get("total_buy")),
                    number(q.get("total_sell")), number(q.get("low_price_range")), number(q.get("high_price_range")),
                    q.get("lstup_time"),
                    [{"price": number(d.get("price")), "quantity": int(number(d.get("quantity")))} for d in depth.get("buy") or []],
                    [{"price": number(d.get("price")), "quantity": int(number(d.get("quantity")))} for d in depth.get("sell") or []])
        if not out and failure is not None:
            raise failure
        return out

    @staticmethod
    def _quote_owner(q: dict, chunk: dict[str, str], position: int, answered: int) -> str | None:
        """Which asked-for instrument a quote row answers. Kotak echoes the segment and token, but for an index it
        may echo another spelling or a number, so the row's place in the answer settles it when all came back."""
        segment, token = str(q.get("exchange") or "").lower(), str(q.get("exchange_token") or "")
        name = chunk.get(f"{segment}|{token}")
        if name:
            return name
        lowered = {k.lower(): n for k, n in chunk.items()}
        name = lowered.get(f"{segment}|{token}".lower()) or next(
            (n for k, n in lowered.items() if token and k.endswith(f"|{token.lower()}")), None)
        if name:
            return name
        if answered == len(chunk):
            return list(chunk.values())[position]
        return None

    def _native_candles(self, row: dict, minutes: int | None, start, end, oi: bool) -> list:
        native = row["_native"]
        earliest = datetime.combine(ist_now_date() - timedelta(days=365 * CANDLE_YEARS), datetime.min.time())
        if end < earliest:
            return []
        start = max(start, earliest)
        names = [native["token"]]
        if native.get("index") and str(native["token"]).upper() != str(native["token"]):
            names.append(str(native["token"]).upper())
        params = {"interval": "D" if minutes is None else INTERVALS[minutes],
                  "fromdate": f"{start:%Y-%m-%d}", "todate": f"{end:%Y-%m-%d}"}
        body, refused = None, None
        for name in names:
            try:
                body = self._market("/market-data/1.0/historical/details", base=self.server or LOGIN_URL,
                                    params={"neosymbol": f"{native['segment']}|{name}", **params}, pace=CANDLE_PACE) or {}
                break
            except KiteError as exc:
                if any(marker in str(exc).lower() for marker in NO_DATA):
                    return []           # a weekend, a holiday or today before the open: no candles, not an error
                refused = exc
        if body is None:
            raise refused or KiteError("Kotak Neo sent no candles.")
        data = body.get("data") if isinstance(body, dict) else None
        out = []
        for c in (data or {}).get("candles") or []:
            if isinstance(c, list) and len(c) >= 5 and c[1] is not None:
                item = {"date": ist_stamp(c[0]), "open": float(c[1]), "high": float(c[2]), "low": float(c[3]),
                        "close": float(c[4]), "volume": float(c[5] if len(c) > 5 and c[5] is not None else 0)}
                if oi and len(c) > 6 and c[6] is not None:
                    item["oi"] = float(c[6])
                if minutes is None:
                    item["date"] = item["date"][:10] + "T00:00:00+0530"
                out.append(item)
        return out

    def candle_span(self, minutes: int | None) -> int:
        return CANDLE_SPAN.get(minutes, CANDLE_SPAN[1])

    # -- orders --------------------------------------------------------------

    def _native_place(self, row: dict, order: dict) -> dict:
        native = row["_native"]
        if native.get("index"):
            raise KiteError("An index cannot be traded.")
        order_type = ORDER_TYPES.get(str(order.get("order_type") or "LIMIT"), "L")
        body = {"am": "YES" if order.get("variety") == "amo" else "NO", "dq": "0", "es": native["segment"], "mp": "0",
                "pc": str(order.get("product") or "CNC"), "pr": str(order.get("price") or 0) if order_type in ("L", "SL") else "0",
                "pt": order_type, "qt": str(int(order["quantity"])), "rt": order.get("validity") or "DAY",
                "tp": str(order.get("trigger_price") or 0) if order_type in ("SL", "SL-M") else "0",
                "ts": native["symbol"], "tt": "B" if order["transaction_type"] == "BUY" else "S",
                "ig": str(order.get("tag") or "")[:20], "os": ORDER_SOURCE}
        answer = self._api("POST", "/quick/order/rule/ms/place", body) or {}
        return {"order_id": str(answer.get("nOrdNo")) if answer.get("nOrdNo") else None, "broker": answer}

    def _native_cancel(self, order_id: str) -> dict:
        return {"order_id": order_id, "broker": self._api("POST", "/quick/order/cancel", {"on": order_id, "am": "NO"})}

    def _native_modify(self, order_id: str, changes: dict) -> dict:
        current = next((o for o in self._native_orders() if o["order_id"] == order_id), None)
        if current is None:
            raise KiteError(f"Kotak Neo has no open order {order_id}.")
        kite_type = str(changes.get("order_type") or current.get("order_type") or "LIMIT")
        order_type = ORDER_TYPES.get(kite_type, "L")
        body = {"mp": "0", "dq": "0", "vd": changes.get("validity") or "DAY", "am": "NO", "no": order_id,
                "pt": order_type, "qt": str(int(changes.get("quantity") or current.get("quantity") or 0)),
                "pr": str(changes.get("price", current.get("price")) or 0) if order_type in ("L", "SL") else "0",
                "tp": str(changes.get("trigger_price", current.get("trigger_price")) or 0) if order_type in ("SL", "SL-M") else "0",
                "os": ORDER_SOURCE}
        answer = self._api("POST", "/quick/order/vr/modify", body) or {}
        return {"order_id": str(answer.get("nOrdNo") or order_id), "broker": answer}
