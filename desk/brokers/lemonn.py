"""Lemonn, over its API Trading Platform (partner documentation PDF, Dec 2026; base ``https://cs-prod.lemonn.co.in``).

Sign-in, once a day, through Lemonn's own page:

1. Make an app at ``lemonn-pro.lemonn.co.in/dashboards``: it gives an API key and a secret key (an Ed25519
   private key in hex, shown once), and takes the redirect URL and the static IP.
2. The desk opens ``https://lemonn-pro.lemonn.co.in/login?api_key=...``; the user signs in there with mobile
   number, OTP and PIN, and Lemonn redirects back with a request token (single use, 5 minutes).
3. The desk signs ``request_token + api_key`` with the secret key (Ed25519) and sends it to
   ``POST /api-trading/api/v1/generate_session_token`` (headers ``x-api-key``, ``x-request-token``,
   ``x-signature``). The answer holds the access token.

Every other call carries ``x-api-key``, ``x-auth-key`` (the access token) and ``x-client-id``, and is accepted only
from the IP registered on the app. Answers are ``{"status": "success", "data": ...}`` or ``{"status": "error",
"error_code", "message"}``. Prices are rupees, sent as text.

Lemonn publishes no instrument file. Its API names a cash-market instrument by symbol and a derivative by
(underlying, expiry dd-mm-yyyy, strike, CE/PE), and answers with the exchange token. So the desk reads the
public instrument file Upstox publishes (every NSE/BSE contract with its exchange token, lot and tick) and keeps
Lemonn's fields beside each contract. Lemonn has no MCX, no GTT, no live stream yet (its WebSocket is "work in
progress"): prices are asked for every second instead (:mod:`desk.brokers.lemonnfeed`) and GTTs are kept by the
desk (:mod:`desk.brokers.localgtt`).

Not documented by Lemonn, so read defensively here: the name of the request token on the redirect, where the
access token sits in the session answer, how long it lasts, index prices (the market-data calls list only equity
and F&O groups; indices are asked for by their exchange token in the equity group), the order book's
``orderType`` codes and every order status other than EXECUTED.
"""

from __future__ import annotations

import contextlib
import gzip
import json
import time as _time
from datetime import date, datetime, timedelta, timezone

from ..kite import KiteError
from .base import RestBroker, ist_stamp, kite_quote, margins_shape
from .instruments import Contract, number, parse_date, strike_text
from .lemonnfeed import LemonnFeed
from .upstox import INSTRUMENTS_URL, SEGMENTS

API_URL = "https://cs-prod.lemonn.co.in"
LOGIN_URL = "https://lemonn-pro.lemonn.co.in/login"
PREFIX = "/api-trading/api/v2"
SESSION_PATH = "/api-trading/api/v1/generate_session_token"
EXCHANGES = ("NSE", "BSE", "NFO", "BFO")
# The market-data request groups, by exchange (token form).
GROUPS = {"NSE": "NSE_EQ_TOKEN", "BSE": "BSE_EQ_TOKEN", "NFO": "NSE_FNO_TOKEN", "BFO": "BSE_FNO_TOKEN"}
BATCH = 100                                       # Lemonn: at most 100 instruments a market-data call
ORDER_TYPES = {"MARKET": "MARKET", "LIMIT": "LIMIT", "SL": "STOP_LOSS", "SL-M": "STOP_LOSS_MARKET"}
# Lemonn's order book writes order types as codes; RL (regular limit) is the one its documentation shows.
KITE_ORDER_TYPES = {"RL": "LIMIT", "LIMIT": "LIMIT", "L": "LIMIT", "LMT": "LIMIT", "RL-MKT": "MARKET",
                    "MKT": "MARKET", "MARKET": "MARKET", "M": "MARKET", "SL": "SL", "SL-L": "SL", "STOP_LOSS": "SL",
                    "STOPLOSS": "SL", "SL-LMT": "SL", "SL-M": "SL-M", "SL-MKT": "SL-M", "STOP_LOSS_MARKET": "SL-M"}
PRODUCTS = {"CNC": "DELIVERY", "MIS": "INTRADAY", "NRML": "MARGIN", "MTF": "MTF"}
KITE_PRODUCTS = {"DELIVERY": "CNC", "INTRADAY": "MIS", "MARGIN": "NRML", "MTF": "MTF", "CNC": "CNC", "MIS": "MIS",
                 "NRML": "NRML"}
OPEN_WORDS = ("PENDING", "OPEN", "TRIGGER_PENDING", "TRIGGER PENDING", "MODIFIED", "PARTIALLY_EXECUTED",
              "PARTIALLY EXECUTED", "PARTIAL", "AMO", "PLACED", "NEW")
DONE_WORDS = {"EXECUTED": "COMPLETE", "COMPLETE": "COMPLETE", "COMPLETED": "COMPLETE", "FILLED": "COMPLETE",
              "TRADED": "COMPLETE", "CANCELLED": "CANCELLED", "CANCELED": "CANCELLED", "EXPIRED": "CANCELLED",
              "REJECTED": "REJECTED", "FAILED": "REJECTED"}
SIZES = {1: "1m", 5: "5m", 15: "15m", 30: "30m", 60: "60m"}
# Exchange tokens of the indices, as the exchanges' broadcast numbers them (used when the instrument file has none).
INDEX_TOKENS = {"NIFTY 50": "26000", "NIFTY BANK": "26009", "NIFTY FIN SERVICE": "26037", "NIFTY MID SELECT": "26074",
                "NIFTY NEXT 50": "26013", "INDIA VIX": "26017", "SENSEX": "1", "BANKEX": "12"}
DAY_BY_DAY_LIMIT = 60                             # most calendar days asked one day at a time
LOGIN_WAIT = 600.0                                # a redirect back is taken this long after Log in was pressed
_IST = timezone(timedelta(hours=5, minutes=30))


def _today() -> str:
    from .base import ist_now

    return ist_now().strftime("%Y-%m-%d")


def _now_naive() -> datetime:
    from .base import ist_now

    return ist_now().replace(tzinfo=None)


def money(value) -> str:
    """A price as Lemonn takes it: text, no trailing zeros past paise."""
    return f"{number(value):.2f}"


def expiry_text(day: date) -> str:
    return day.strftime("%d-%m-%Y")


def contracts(raw: list[dict]):
    """Upstox's public instrument file (NSE/BSE only) as contracts keyed ``EXCHANGE:exchange_token`` for Lemonn."""
    from .instruments import index_symbol

    rows = sorted((r for r in raw if isinstance(r, dict)), key=lambda r: r.get("instrument_type") != "EQ")
    for r in rows:
        segment, kind = str(r.get("segment") or ""), str(r.get("instrument_type") or "").upper()
        exchange = SEGMENTS.get(segment)
        if exchange not in EXCHANGES:
            continue
        token = str(r.get("exchange_token") or "").strip()
        if segment.endswith("_INDEX"):
            name = index_symbol(str(r.get("name") or ""), str(r.get("trading_symbol") or ""))
            token = INDEX_TOKENS.get(name) or (token if token.isdigit() else "")
            if not token:
                continue
            yield Contract(exchange=exchange, kind="INDEX", key=f"{exchange}:IDX:{token}", symbol=name, name=name,
                           native={"exchange": exchange, "token": token, "symbol": name, "index": True})
            continue
        if not token.isdigit():
            continue
        lot, tick = int(number(r.get("lot_size"), 1)) or 1, (number(r.get("tick_size"), 5.0) / 100) or 0.05
        if segment.endswith("_EQ"):
            symbol = str(r.get("trading_symbol") or "").upper()
            if not symbol:
                continue
            yield Contract(exchange=exchange, kind="EQ", key=f"{exchange}:{token}", symbol=symbol,
                           name=str(r.get("name") or ""), lot_size=lot, tick_size=tick, isin=str(r.get("isin") or ""),
                           native={"exchange": exchange, "token": token, "symbol": symbol})
            continue
        if kind not in ("FUT", "CE", "PE"):
            continue
        expiry, underlying = parse_date(r.get("expiry")), str(r.get("underlying_symbol") or "").upper()
        if not expiry or not underlying:
            continue
        strike = number(r.get("strike_price")) if kind != "FUT" else 0.0
        native = {"exchange": exchange, "token": token, "symbol": underlying, "expiry": expiry_text(expiry),
                  "contract": "FUT" if kind == "FUT" else "OPT"}
        if kind != "FUT":
            native.update(strike=strike_text(strike), option=kind)
        yield Contract(exchange=exchange, kind=kind, key=f"{exchange}:{token}", underlying=underlying, name=underlying,
                       expiry=expiry, strike=strike, lot_size=lot, tick_size=tick,
                       freeze_quantity=int(number(r.get("freeze_quantity"))),
                       weekly=r.get("weekly") if isinstance(r.get("weekly"), bool) else None, native=native)


def batches(rows: dict[str, dict]) -> list[dict[str, str]]:
    """Kite names split into market-data calls of at most 100, each token used once per call (Lemonn answers by the
    token text, so the same number in two groups of one call could not be told apart). Each: name -> token."""
    out: list[dict[str, str]] = []
    for name, row in rows.items():
        token = str(row["_native"]["token"])
        for chunk in out:
            if len(chunk) < BATCH and token not in chunk.values():
                chunk[name] = token
                break
        else:
            out.append({name: token})
    return out


def request_body(rows: dict[str, dict], chunk: dict[str, str]) -> dict:
    body: dict[str, list] = {}
    for name, token in chunk.items():
        body.setdefault(GROUPS[rows[name]["_native"]["exchange"]], []).append(int(token))
    return body


class Lemonn(RestBroker):
    name, label = "lemonn", "Lemonn"
    base_url = API_URL
    login_kind = "oauth"
    session_note = "for the day"
    live_feed = LemonnFeed
    resting_stops = True            # no GTT at Lemonn: a desk GTT's stoploss rests at Lemonn as an SL order
    fields = (
        {"key": "api_key", "label": "API key", "required": True, "secret": False,
         "hint": "Lemonn API dashboard (lemonn-pro.lemonn.co.in/dashboards) → your app."},
        {"key": "secret_key", "label": "Secret key", "required": True, "secret": True,
         "hint": "Shown once when the app is made (a long hex text). Lemonn cannot show it again."},
        {"key": "client_id", "label": "Client ID", "required": True, "secret": False,
         "hint": "Your Lemonn client ID, shown next to your app on the API dashboard."},
        {"key": "redirect_uri", "label": "Redirect URL", "required": False, "secret": False,
         "hint": "Leave empty to use this desk's own address; the app on Lemonn's dashboard must have the same URL."},
    )
    minutes = (1, 5, 15, 30, 60)
    candle_days, day_candle_days = 30, 90

    def headers(self) -> dict:
        out = {**super().headers(), "User-Agent": "TradeSetu-desk/1", "x-api-key": self.creds.get("api_key", "")}
        if self.token:
            out["x-auth-key"] = self.token
            out["x-client-id"] = self.creds.get("client_id", "")
        return out

    def unauthorized_means_session(self, body) -> bool:
        """Lemonn answers a wrong IP or API key with 401 too: only a bad or ended access token means sign in again."""
        code = str((body or {}).get("error_code") or "").upper() if isinstance(body, dict) else ""
        return code not in ("IP_NOT_ALLOWED", "IP_NOT_WHITELISTED", "INVALID_API_KEY", "INVALID_SIGNATURE")

    def forbidden_means_session(self, body) -> bool:
        """A 403 from Lemonn is a closed market or an order it will not touch, not an ended session."""
        return False

    def request(self, method: str, path: str, **kw):
        try:
            return super().request(method, path, **kw)
        except KiteError as exc:
            text = str(exc)
            if "IP_NOT_ALLOWED" in text or "IP_NOT_WHITELISTED" in text or "whitelist" in text.lower():
                raise KiteError(f"{exc} Lemonn accepts calls only from the IP registered on your API app. Add this "
                                "machine's public IP on Lemonn's API dashboard.", needs_login=False) from exc
            raise

    @staticmethod
    def message(body) -> str:
        if isinstance(body, dict) and body.get("error_code"):
            parts = [body.get("error_code"), body.get("message") or body.get("error")]
            details = body.get("details") or body.get("errors")
            if details:
                parts.append(json.dumps(details, ensure_ascii=False, default=str)[:200])
            return " ".join(str(x) for x in parts if x)[:400]
        return RestBroker.message(body)

    def _data(self, method: str, path: str, **kw):
        body = self.request(method, PREFIX + path, **kw)
        return body.get("data") if isinstance(body, dict) else None

    # -- sign-in -----------------------------------------------------------

    def login(self) -> dict:
        from urllib.parse import urlencode

        self._login_started = _time.monotonic()
        query = urlencode({"api_key": self.creds["api_key"], "state": self.new_state()})
        return {"url": f"{LOGIN_URL}?{query}",
                "message": "Open the link and sign in to Lemonn (mobile number, OTP and PIN). You will come back "
                           "here signed in."}

    def check_state(self, params: dict) -> None:
        """Lemonn may not send the ``state`` back. When it does, it must match; when it does not, the redirect is
        taken only shortly after Log in was pressed here (the request token is also useless without the secret)."""
        if params.get("state"):
            super().check_state(params)
            return
        started = getattr(self, "_login_started", None)
        if started is None or _time.monotonic() - started > LOGIN_WAIT:
            raise KiteError("This Lemonn sign-in was not started from this desk, or took too long. Press Log in again.")

    def complete_login(self, params: dict) -> dict:
        self.check_state(params)
        self._login_started = None
        token = next((str(params[k]) for k in ("request_token", "requestToken", "request-token", "token", "code")
                      if params.get(k)), "")
        if not token:
            raise KiteError("Lemonn did not send a request token back. Press Log in again.")
        signature = self.signature(token)
        self.token = None
        body = self.request("POST", SESSION_PATH, auth=False,
                            headers={"x-request-token": token, "x-signature": signature}) or {}
        access = self._access_token(body)
        if not access:
            raise KiteError(f"Lemonn did not give an access token: {self.message(body) or 'unknown answer'}")
        self._save_token(access)
        return {}

    def signature(self, request_token: str) -> str:
        """Ed25519 signature of ``request_token + api_key`` with the secret key, as hex."""
        from cryptography.hazmat.primitives.asymmetric import ed25519

        try:
            key = ed25519.Ed25519PrivateKey.from_private_bytes(bytes.fromhex(self.creds["secret_key"].strip()))
        except (ValueError, KeyError) as exc:
            raise KiteError("The Lemonn secret key must be the hex text Lemonn showed when the app was made "
                            "(64 characters).") from exc
        return key.sign((request_token + self.creds["api_key"]).encode("utf-8")).hex()

    @staticmethod
    def _access_token(body) -> str | None:
        for place in (body, (body or {}).get("data") if isinstance(body, dict) else None):
            if isinstance(place, dict):
                for key in ("access_token", "accessToken", "auth_key", "authKey", "token", "session_token"):
                    if place.get(key) and isinstance(place[key], str):
                        return place[key]
        if isinstance(body, dict) and isinstance(body.get("data"), str) and body["data"]:
            return body["data"]
        return None

    # -- instruments ---------------------------------------------------------

    def _load_instruments(self):
        raw = self.download(INSTRUMENTS_URL)
        return list(contracts(json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)))

    def _names(self, symbol: dict) -> tuple[str, str]:
        symbol = symbol if isinstance(symbol, dict) else {}
        exchange = str(symbol.get("exchange") or "").upper()
        token = str(symbol.get("token") or "")
        return self.kite_names(self.by_key(f"{exchange}:{token}"), str(symbol.get("symbol") or token), exchange)

    # -- account -------------------------------------------------------------

    def _native_profile(self) -> dict:
        user = self.creds.get("client_id")
        return {"user_id": user, "user_name": user, "email": None, "broker": "LEMONN"}

    def _native_margins(self) -> dict:
        f = (self._data("GET", "/funds") or {}).get("funds") or {}
        out = margins_shape(number(f.get("netAvailableFunds")), number(f.get("totalUtilization")))
        out["equity"]["available"].update(cash=number(f.get("cashDeposit")), collateral=number(f.get("collateral")),
                                           opening_balance=number(f.get("deposit")))
        out["equity"]["utilised"].update(exposure=number(f.get("exposureMargin")),
                                         m2m_realised=number(f.get("bookedPAndL")),
                                         m2m_unrealised=number(f.get("mtmPAndL")))
        return out

    def _native_holdings(self) -> list:
        out = []
        for h in (self._data("GET", "/holdings") or {}).get("holdings") or []:
            exchange, symbol = self._names(h.get("symbol"))
            out.append({"tradingsymbol": symbol, "exchange": exchange, "isin": (h.get("symbol") or {}).get("isin"),
                        "product": "CNC", "quantity": int(number(h.get("quantity"))), "t1_quantity": 0,
                        "average_price": number(h.get("averagePrice")), "last_price": number(h.get("lastPrice")),
                        "close_price": None, "pnl": number(h.get("profitAndLoss"))})
        return out

    def _native_positions(self) -> list:
        out = []
        for r in (self._data("GET", "/positions") or {}).get("positions") or []:
            exchange, symbol = self._names(r.get("symbol"))
            net = int(number(r.get("quantity")))
            buy_value, sell_value = number(r.get("buyValue")), number(r.get("sellValue"))
            buy_avg, sell_avg = number(r.get("averageBuyPrice")), number(r.get("averageSellPrice"))
            product = KITE_PRODUCTS.get(str(r.get("productType") or "").upper(), str(r.get("productType") or ""))
            carried = int(number(r.get("quantity")) - number(r.get("quantityDaily"))) if r.get("isCarryForward") else 0
            out.append({"tradingsymbol": symbol, "exchange": exchange, "quantity": net,
                        "average_price": (buy_avg if net > 0 else sell_avg) if net else 0.0,
                        "overnight_quantity": carried, "buy_quantity": int(number(r.get("buyQuantity"))),
                        "sell_quantity": int(number(r.get("sellQuantity"))), "buy_price": buy_avg, "sell_price": sell_avg,
                        "buy_value": buy_value, "sell_value": sell_value, "multiplier": 1.0, "product": product,
                        "last_price": None, "_cash": sell_value - buy_value})
        open_names = [f"{p['exchange']}:{p['tradingsymbol']}" for p in out if p["quantity"]]
        last = self.ltp(open_names) if open_names else {}
        for p in out:
            price = last.get(f"{p['exchange']}:{p['tradingsymbol']}")
            p["last_price"] = price
            p["pnl"] = p.pop("_cash") + (p["quantity"] * price if price is not None else 0.0)
            p["m2m"] = p["pnl"]
            if p["quantity"] == 0:
                p["realised"] = p["pnl"]
        return out

    @staticmethod
    def _status(r: dict) -> str:
        word = str(r.get("status") or "").strip().upper()
        if word in DONE_WORDS:
            return DONE_WORDS[word]
        if word in OPEN_WORDS or r.get("isOrderOpen"):
            return "TRIGGER PENDING" if "TRIGGER" in word else "OPEN"
        return "OPEN"            # unknown: keep watching it rather than assume a fill

    def _order(self, r: dict, fills: dict) -> dict:
        exchange, symbol = self._names(r.get("symbol"))
        status, order_id = self._status(r), str(r.get("orderID") or r.get("orderId") or "")
        qty, filled = int(number(r.get("orderQty"))), int(number(r.get("tradeQty")))
        if status == "COMPLETE" and not filled:
            filled = qty
        pending = int(number(r.get("pendingQty"))) if status in ("OPEN", "TRIGGER PENDING") else 0
        if status in ("OPEN", "TRIGGER PENDING") and not pending:
            pending = max(qty - filled, 0)
        kind = KITE_ORDER_TYPES.get(str(r.get("orderType") or "").upper(), str(r.get("orderType") or ""))
        average = fills.get(order_id) or (number(r.get("price")) if filled else 0.0)
        return {"order_id": order_id, "exchange_order_id": r.get("exchOrdNo"), "tradingsymbol": symbol,
                "exchange": exchange, "transaction_type": str(r.get("transactionType") or "").upper(),
                "quantity": qty, "filled_quantity": filled, "pending_quantity": pending,
                "price": number(r.get("price")), "average_price": average, "trigger_price": number(r.get("trigPrice")),
                "status": status, "status_message": r.get("errorReason") or r.get("reason") or None, "order_type": kind,
                "product": KITE_PRODUCTS.get(str(r.get("productType") or "").upper(), r.get("productType")),
                "validity": r.get("validity"), "variety": "amo" if r.get("isAmoOrder") else "regular", "tag": None,
                "order_timestamp": r.get("orderTime"), "exchange_update_timestamp": r.get("exchOrderTime")}

    def _fills(self) -> dict[str, float]:
        """Average fill price of each order, from the day's trade book."""
        totals: dict[str, list[float]] = {}
        for t in self._trade_rows():
            qty, price = number(t.get("tradeQty")), number(t.get("price"))
            if qty > 0:
                slot = totals.setdefault(str(t.get("orderID") or ""), [0.0, 0.0])
                slot[0] += qty * price
                slot[1] += qty
        return {k: round(v[0] / v[1], 4) for k, v in totals.items() if v[1]}

    def _native_orders(self) -> list:
        rows = (self._data("GET", "/orderbook") or {}).get("orders") or []
        filled = any(number(r.get("tradeQty")) > 0 or str(r.get("status") or "").upper() == "EXECUTED" for r in rows)
        fills = self._fills() if filled else {}
        return self._aliased([self._order(r, fills) for r in rows])

    # -- changing an order's type ---------------------------------------------
    #
    # Lemonn's modify takes price, trigger, quantity and validity, not the order type. The desk turns a stoploss
    # order into a limit order (to exit now, or when the target is reached) by changing its type and expects the
    # same order id afterwards. Here that is done by cancelling the order and placing the new one, and the new order
    # is reported under the old id from then on (orders, trades, further changes and cancels), for the day.

    def _alias_path(self):
        return self._session_path.with_name("lemonn-order-ids.json")

    def _aliases(self) -> dict[str, str]:
        day = _today()
        cached = getattr(self, "_alias_cache", None)
        if cached is None or cached[0] != day:
            try:
                saved = json.loads(self._alias_path().read_text(encoding="utf-8"))
                cached = (day, dict(saved.get("ids") or {}) if saved.get("day") == day else {})
            except (OSError, ValueError, AttributeError):
                cached = (day, {})
            self._alias_cache = cached
        return cached[1]

    def _remember(self, old_id: str, new_id: str) -> None:
        aliases = self._aliases()
        for key, value in list(aliases.items()):
            if value == old_id:                        # changed twice: the first id follows the newest order
                aliases[key] = new_id
        aliases[old_id] = new_id
        with contextlib.suppress(OSError):
            self._alias_path().write_text(json.dumps({"day": _today(), "ids": aliases}), encoding="utf-8")

    def _current(self, order_id: str) -> str:
        return self._aliases().get(order_id, order_id)

    def _aliased(self, rows: list[dict], key: str = "order_id") -> list[dict]:
        aliases = self._aliases()
        if not aliases:
            return rows
        newest = {new: old for old, new in aliases.items() if new not in aliases}
        replaced = set(aliases)
        out = []
        for r in rows:
            rid = str(r.get(key) or "")
            if rid in replaced:
                continue                               # the cancelled original: its replacement stands in for it
            out.append({**r, key: newest[rid]} if rid in newest else r)
        return out

    def _trade_rows(self) -> list[dict]:
        out, page = [], 1
        while page <= 20:
            trades = (self._data("GET", "/tradebook", params={"limit": 100, "offset": page}) or {}).get("trades") or []
            out.extend(t for t in trades if isinstance(t, dict))
            if len(trades) < 100:
                return out
            page += 1
        return out

    def _native_trades(self) -> list:
        return self._aliased(self._trade_list())

    def _trade_list(self) -> list:
        out = []
        for t in self._trade_rows():
            exchange, symbol = self._names(t.get("symbol"))
            stamp = t.get("tradeTimeStamp")
            out.append({"trade_id": str(t.get("tradeNo") or ""), "order_id": str(t.get("orderID") or ""),
                        "exchange_order_id": t.get("exchOrdNo"), "tradingsymbol": symbol, "exchange": exchange,
                        "transaction_type": str(t.get("transactionType") or "").upper(),
                        "product": KITE_PRODUCTS.get(str(t.get("productType") or "").upper(), t.get("productType")),
                        "quantity": int(number(t.get("tradeQty"))), "average_price": number(t.get("price")),
                        "fill_timestamp": stamp, "exchange_timestamp": stamp})
        return out

    # -- market data ---------------------------------------------------------

    def _market(self, path: str, rows: dict[str, dict]) -> dict[str, dict]:
        """name -> Lemonn's entry, from ``/market-data/ltp`` or ``/market-data/depth``, 100 at a time."""
        out = {}
        for chunk in batches(rows):
            data = self._data("POST", path, json_body=request_body(rows, chunk)) or {}
            by_token = {token: name for name, token in chunk.items()}
            for key, entry in (data.items() if isinstance(data, dict) else ()):
                name = by_token.get(str(key))
                if name and isinstance(entry, dict):
                    out[name] = entry
        return out

    def ltp(self, instruments: list[str]) -> dict[str, float]:
        known = self.rows(list(dict.fromkeys(instruments)))
        if not known:
            return {}
        return {name: price for name, q in self._market("/market-data/ltp", known).items()
                if (price := number(q.get("last_price"))) > 0}

    def _native_quotes(self, rows: dict[str, dict]) -> dict[str, dict]:
        prices = self._market("/market-data/ltp", rows)
        trade = {n: r for n, r in rows.items() if not r["_native"].get("index")}
        books = self._market("/market-data/depth", trade) if trade else {}
        out = {}
        for name, row in rows.items():
            q, book = prices.get(name), books.get(name)
            if q is None and book is None:
                continue
            q = q or {}

            def depth(levels):
                return [{"price": number(d.get("price")), "quantity": int(number(d.get("quantity"))),
                         "orders": int(number(d.get("orders")))} for d in levels or [] if isinstance(d, dict)]
            out[name] = kite_quote(row, q.get("last_price"), q.get("open"), q.get("high"), q.get("low"), q.get("close"),
                                   q.get("volume"), q.get("open_interest"), q.get("average_traded_price"),
                                   (book or {}).get("total_buy_quantity"), (book or {}).get("total_sell_quantity"),
                                   bids=depth((book or {}).get("buy")) if book else None,
                                   asks=depth((book or {}).get("sell")) if book else None)
        return out

    def _native_candles(self, row: dict, minutes: int | None, start, end, oi: bool) -> list:
        """Candles from ``/market-data/historical-chart``. Lemonn has no day candles: they are made from hourly ones.

        Lemonn does not document how long one request may span or whether a range may reach past the close. A
        request it refuses as invalid is sent again one trading day at a time (09:15 to 15:30, never past now), and
        from then on this desk asks day by day."""
        size = SIZES[60 if minutes is None else minutes]
        now = _now_naive()
        low = start if isinstance(start, datetime) else datetime(start.year, start.month, start.day, 9, 15)
        high = end if isinstance(end, datetime) else datetime(end.year, end.month, end.day, 15, 30)
        if minutes is None:                       # day candles: whole sessions, from the first day to the last
            low, high = low.replace(hour=9, minute=15, second=0), high.replace(hour=15, minute=30, second=0)
        high = min(high, now)
        if high <= low:
            return []
        if not getattr(self, "_day_by_day", False):
            try:
                return self._shape(self._chart(row, size, low, high), minutes)
            except KiteError as exc:
                if "VALIDATION" not in str(exc).upper():
                    raise
                self._day_by_day, first = True, exc
        else:
            first = None
        rows, errors = [], []
        day = max(low.date(), (high - timedelta(days=DAY_BY_DAY_LIMIT)).date())
        while day <= high.date():
            if day.weekday() < 5:
                a = max(low, datetime(day.year, day.month, day.day, 9, 15))
                b = min(high, datetime(day.year, day.month, day.day, 15, 30))
                if b > a:
                    try:
                        rows.extend(self._chart(row, size, a, b))
                    except KiteError as exc:
                        if "VALIDATION" not in str(exc).upper():
                            raise
                        errors.append(exc)
            day += timedelta(days=1)
        if not rows and (errors or first):
            raise errors[-1] if errors else first
        return self._shape(rows, minutes)

    def _chart(self, row: dict, size: str, low: datetime, high: datetime) -> list:
        native = row["_native"]
        data = self._data("POST", "/market-data/historical-chart", json_body={
            "token": str(native["token"]), "exchange": native["exchange"], "interval": size,
            "start_time": low.strftime("%Y-%m-%dT%H:%M:%S"), "end_time": high.strftime("%Y-%m-%dT%H:%M:%S")})
        points = data
        if isinstance(data, dict):
            points = next((data[k] for k in ("points", "candles", "data") if isinstance(data.get(k), list)), [])
        out = []
        for c in points if isinstance(points, list) else []:
            if not isinstance(c, dict):
                continue
            when = c.get("epochTime") or c.get("timestamp")
            if when in (None, ""):
                continue
            out.append({"date": ist_stamp(when), "open": number(c.get("open")), "high": number(c.get("high")),
                        "low": number(c.get("low")), "close": number(c.get("close")), "volume": number(c.get("volume"))})
        return out

    @staticmethod
    def _shape(rows: list, minutes: int | None) -> list:
        if minutes is not None:
            return rows
        days: dict[str, dict] = {}
        for r in sorted(rows, key=lambda r: r["date"]):
            day = r["date"][:10]
            if day not in days:
                days[day] = {**r, "date": f"{day}T00:00:00+0530"}
            else:
                d = days[day]
                d.update(high=max(d["high"], r["high"]), low=min(d["low"], r["low"]), close=r["close"],
                         volume=d["volume"] + r["volume"])
        return list(days.values())

    # -- orders --------------------------------------------------------------

    def _native_place(self, row: dict, order: dict) -> dict:
        native = row["_native"]
        if native.get("index"):
            raise KiteError("An index cannot be traded.")
        kind = ORDER_TYPES.get(str(order.get("order_type") or "LIMIT"), "LIMIT")
        product = PRODUCTS.get(str(order.get("product") or "CNC"), "DELIVERY")
        validity = str(order.get("validity") or "DAY").upper()
        body = {"clientId": self.creds.get("client_id", ""), "transactionType": order["transaction_type"],
                "exchangeSegment": native["exchange"], "productType": product, "orderType": kind,
                "validity": validity if validity in ("DAY", "IOC") else "DAY", "symbol": native["symbol"],
                "quantity": str(int(order["quantity"])), "afterMarketOrder": order.get("variety") == "amo"}
        if order.get("tag"):
            body["tag"] = str(order["tag"])[:20]
        if native.get("contract"):
            body.update(contractType=native["contract"], expiry=native["expiry"])
            if native["contract"] == "OPT":
                body.update(strikePrice=native["strike"], optionType=native["option"])
        if kind in ("LIMIT", "STOP_LOSS"):
            body["price"] = money(order.get("price"))
        if kind in ("STOP_LOSS", "STOP_LOSS_MARKET"):
            body["triggerPrice"] = money(order.get("trigger_price"))
        if int(number(order.get("disclosed_quantity"))) > 0:
            body["disclosedQuantity"] = str(int(number(order["disclosed_quantity"])))
        data = self._data("POST", "/orders", json_body=body) or {}
        order_id = data.get("orderId") or data.get("orderID")
        if not order_id:
            raise KiteError("Lemonn did not return an order id. Check the order book before trying again.")
        return {"order_id": str(order_id), "broker": data}

    def _native_cancel(self, order_id: str) -> dict:
        self._data("POST", "/orders/cancel", json_body={"orderId": self._current(order_id)})
        return {"order_id": order_id}

    def _native_modify(self, order_id: str, changes: dict) -> dict:
        wanted = str(changes.get("order_type") or "")
        if wanted:
            current = self._current(order_id)
            row = next((r for r in (self._data("GET", "/orderbook") or {}).get("orders") or []
                        if str(r.get("orderID") or r.get("orderId") or "") == current), None)
            if row is None:
                raise KiteError(f"Lemonn does not list order {order_id} today.")
            old = self._order(row, {})
            if old["status"] not in ("OPEN", "TRIGGER PENDING"):
                raise KiteError(f"Order {order_id} is {old['status'].lower()} at Lemonn; it cannot be changed.")
            if old["order_type"] != wanted:
                return self._replace(order_id, current, old, changes)
        body: dict = {"orderId": self._current(order_id)}
        if changes.get("quantity"):
            body["quantity"] = str(int(changes["quantity"]))
        if changes.get("price") is not None and str(changes.get("order_type") or "") not in ("MARKET", "SL-M"):
            body["price"] = money(changes["price"])
        if changes.get("trigger_price") is not None:
            body["triggerPrice"] = money(changes["trigger_price"])
        if changes.get("validity"):
            body["validity"] = str(changes["validity"]).upper()
        if len(body) == 1:
            raise KiteError("Nothing to change on the order.")
        data = self._data("POST", "/orders/modify", json_body=body) or {}
        return {"order_id": order_id, "broker": data}

    def _replace(self, order_id: str, current: str, old: dict, changes: dict) -> dict:
        """Cancel the open order and place one of the new type for what is still unfilled (see above)."""
        quantity = min(int(changes.get("quantity") or old["quantity"]), old["pending_quantity"] or old["quantity"])
        self._data("POST", "/orders/cancel", json_body={"orderId": current})   # refused if it filled meanwhile
        new = {"exchange": old["exchange"], "tradingsymbol": old["tradingsymbol"],
               "transaction_type": old["transaction_type"], "quantity": quantity, "product": old["product"],
               "order_type": changes["order_type"], "validity": changes.get("validity") or "DAY",
               "price": changes.get("price") if changes.get("price") is not None else old["price"],
               "trigger_price": changes.get("trigger_price") if changes.get("trigger_price") is not None
               else old["trigger_price"]}
        try:
            placed = self._native_place(self.row(f"{new['exchange']}:{new['tradingsymbol']}"), new)
        except KiteError as exc:
            raise KiteError(f"Lemonn cannot change an order's type, so order {order_id} was cancelled to place a "
                            f"{new['order_type']} order, and Lemonn refused that: {exc}. No order is working for "
                            f"{new['tradingsymbol']} now.") from exc
        self._remember(order_id, placed["order_id"])
        return {"order_id": order_id, "broker": placed.get("broker"), "replaced_by": placed["order_id"]}

    # -- margin --------------------------------------------------------------

    def order_margin(self, order: dict) -> dict:
        """Lemonn's margin for one order (``/margin-info``): required, available and shortfall in rupees."""
        native = self.row(f"{order['exchange']}:{order['tradingsymbol']}")["_native"]
        body = {"symbol": native["symbol"], "exchange": native["exchange"],
                "transactionType": order["transaction_type"], "price": money(order.get("price")),
                "quantity": str(int(order["quantity"])),
                "productType": "DELIVERY" if str(order.get("product")) == "CNC" else "MARGIN"}
        if native.get("contract"):
            body.update(contractType=native["contract"], expiry=native["expiry"])
            if native["contract"] == "OPT":
                body.update(strikePrice=native["strike"], optionType=native["option"])
        data = self._data("POST", "/margin-info", json_body=body) or {}
        return {"required": number(data.get("approximateMargin")), "available": number(data.get("availableMargin")),
                "shortfall": number(data.get("shortFall"))}


__all__ = ["Lemonn", "contracts", "batches", "request_body", "API_URL", "LOGIN_URL"]
