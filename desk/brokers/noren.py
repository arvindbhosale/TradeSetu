"""Brokers on the Noren OMS (Shoonya by Finvasia), over its REST API with the 2026 OAuth sign-in.

Sign-in: the broker's OAuth page (``?client_id=``) sends the browser back with ``code``; ``GenAcsTok`` turns it
into an access token with checksum SHA-256(client id + secret + code). Later calls carry
``Authorization: Bearer <token>`` and a raw ``jData=<json>`` body, as Noren's own OAuth SDK
(``NorenRestApiOAuth``) sends them.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile
from datetime import datetime, timedelta
from urllib.parse import quote_plus, urlencode

from ..kite import KiteError
from .base import RestBroker, ist_stamp, kite_quote, kite_status, margins_shape, next_at
from .instruments import Contract, number, parse_date

EXCHANGES = {"NSE": "NSE", "BSE": "BSE", "NFO": "NFO", "BFO": "BFO", "MCX": "MCX"}
PRODUCTS = {"CNC": "C", "MIS": "I", "NRML": "M"}
KITE_PRODUCTS = {"C": "CNC", "I": "MIS", "M": "NRML", "H": "CO", "B": "BO"}
ORDER_TYPES = {"LIMIT": "LMT", "MARKET": "MKT", "SL": "SL-LMT", "SL-M": "SL-MKT"}
KITE_ORDER_TYPES = {v: k for k, v in ORDER_TYPES.items()}
STATUS = {"COMPLETE": "COMPLETE", "OPEN": "OPEN", "PENDING": "OPEN", "REJECTED": "REJECTED", "CANCELED": "CANCELLED",
          "CANCELLED": "CANCELLED", "TRIGGER_PENDING": "TRIGGER PENDING"}
INDEX_NAMES = {"Nifty 50": "NIFTY 50", "Nifty Bank": "NIFTY BANK", "Nifty Fin Services": "NIFTY FIN SERVICE",
               "NIFTY MID SELECT": "NIFTY MID SELECT", "SENSEX": "SENSEX", "BANKEX": "BANKEX"}


def contracts(text: str):
    """A Noren ``<EXCH>_symbols.txt`` file (Exchange, Token, LotSize, Symbol, TradingSymbol, Expiry, Instrument,
    OptionType, StrikePrice, TickSize) as contracts."""
    for raw in csv.DictReader(io.StringIO(text.lstrip("﻿"))):
        r = {str(k or "").strip(): str(v or "").strip() for k, v in raw.items()}
        exchange, token, trading = r.get("Exchange", "").upper(), r.get("Token"), r.get("TradingSymbol", "").upper()
        if exchange not in EXCHANGES or not token or not trading:
            continue
        inst, option = r.get("Instrument", "").upper(), r.get("OptionType", "").upper()
        common = {"key": f"{exchange}|{token}", "lot_size": int(number(r.get("LotSize"), 1)) or 1,
                  "tick_size": number(r.get("TickSize"), 0.05) or 0.05,
                  "native": {"exchange": exchange, "token": token, "symbol": trading}}
        if exchange in ("NSE", "BSE"):
            if inst == "INDEX" or exchange == "NSE" and r.get("Symbol") in INDEX_NAMES:
                name = INDEX_NAMES.get(r.get("Symbol") or "", trading)
                common["native"]["index"] = True
                yield Contract(exchange=exchange, kind="INDEX", symbol=name, name=name, **common)
                continue
            symbol = trading
            if exchange == "NSE":
                base, _, series = trading.rpartition("-")
                if series not in ("EQ", "BE", "BZ", "SM", "ST") or not base:
                    continue
                symbol = base if series == "EQ" else trading
            yield Contract(exchange=exchange, kind="EQ", symbol=symbol, name=r.get("Symbol", "").upper(), **common)
            continue
        if inst.startswith("FUT"):
            kind = "FUT"
        elif inst.startswith("OPT") and option in ("CE", "PE"):
            kind = option
        else:
            continue
        expiry = parse_date(r.get("Expiry"))
        if not expiry:
            continue
        yield Contract(exchange=exchange, kind=kind, symbol=trading, underlying=r.get("Symbol", "").upper(),
                       name=r.get("Symbol", "").upper(), expiry=expiry,
                       strike=number(r.get("StrikePrice")) if kind != "FUT" else 0.0, **common)


class NorenBroker(RestBroker):
    """The Noren OMS REST API. A broker sets its hosts and label."""

    login_kind = "oauth"
    session_note = "until the next morning"
    api_host = ""
    oauth_url = ""
    symbols_url = ""                       # with {exchange}
    minutes = (1, 3, 5, 10, 15, 30, 60, 120, 240)
    candle_days, day_candle_days = 60, 1000

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.uid = self.actid = None

    @property
    def host(self) -> str:
        return (self.creds.get("api_host") or self.api_host).rstrip("/")

    def headers(self) -> dict:
        out = {"Accept": "application/json", "Content-Type": "application/json; charset=utf-8"}
        if self.token:
            out["Authorization"] = f"Bearer {self.token}"
        return out

    def token_ends(self, now):
        return next_at(now, 5, 0)

    def failed(self, body) -> bool:
        return isinstance(body, dict) and str(body.get("stat", "")).lower() == "not_ok" \
            and "no data" not in str(body.get("emsg", "")).lower()

    def session_expired(self, status: int, body) -> bool:
        return isinstance(body, dict) and "session expired" in str(body.get("emsg", "")).lower()

    @staticmethod
    def message(body) -> str:
        if isinstance(body, dict) and body.get("emsg"):
            return str(body["emsg"])[:300]
        return RestBroker.message(body)

    def connect(self, entry: dict, timeout: float = 60.0) -> dict:
        out = super().connect(entry, timeout)
        saved = self._saved_entry()
        if self.token and saved.get("token") == self.token:
            self.uid, self.actid = saved.get("uid"), saved.get("actid")
        self.uid = self.uid or self.creds.get("user_id")
        self.actid = self.actid or self.uid
        return out

    def _saved_entry(self) -> dict:
        try:
            return json.loads(self._session_path.read_text(encoding="utf-8")).get(self.name) or {}
        except (OSError, ValueError, TypeError, AttributeError):
            return {}

    # -- sign-in -----------------------------------------------------------

    def login(self) -> dict:
        # Noren's page takes only client_id and sends no state back, so the desk remembers that it started a
        # sign-in and takes only the first code that comes back after it.
        self.new_state()
        url = f"{(self.creds.get('oauth_url') or self.oauth_url).rstrip('?')}?{urlencode({'client_id': self.creds['api_key']})}"
        return {"url": url, "message": f"Open the link and sign in to {self.label}. You will come back here signed in."}

    def complete_login(self, params: dict) -> dict:
        expected, self._oauth_state = getattr(self, "_oauth_state", None), None
        if not expected:
            raise KiteError(f"This {self.label} sign-in was not started from this desk, or is stale. Press Log in again.")
        code = params.get("code")
        if not code:
            raise KiteError(f"{self.label} did not send a sign-in code back.")
        checksum = hashlib.sha256(f"{self.creds['api_key']}{self.creds['api_secret']}{code}".encode()).hexdigest()
        body = self.request("POST", "/GenAcsTok", auth=False, base=self.host, content="jData=" + json.dumps(
            {"code": code, "checksum": checksum, "uid": self.creds.get("user_id", "")})) or {}
        token = body.get("access_token") if isinstance(body, dict) else None
        if not token:
            raise KiteError(f"{self.label} did not return an access token: {self.message(body)}")
        self.uid = body.get("USERID") or body.get("uid") or self.creds.get("user_id")
        self.actid = body.get("actid") or self.uid
        self._save_token(token, {"uid": self.uid, "actid": self.actid})
        return {"user_id": self.uid, "user_name": body.get("uname")}

    def _post(self, path: str, values: dict | None = None):
        values = {"uid": self.uid or "", **(values or {})}
        return self.request("POST", path, base=self.host, content="jData=" + json.dumps(values))

    @staticmethod
    def _rows(body) -> list:
        return body if isinstance(body, list) else []

    # -- instruments ---------------------------------------------------------

    def _load_instruments(self):
        out = []
        for exchange in EXCHANGES:
            blob = self.download(self.symbols_url.format(exchange=exchange))
            try:
                with zipfile.ZipFile(io.BytesIO(blob)) as z:
                    text = z.read(z.namelist()[0]).decode("utf-8", "replace")
            except zipfile.BadZipFile:
                text = blob.decode("utf-8", "replace")
            out.extend(contracts(text))
        return out

    def _names(self, r: dict) -> tuple[str, str]:
        exchange, token = str(r.get("exch") or "").upper(), r.get("token")
        row = self.by_key(f"{exchange}|{token}") if token else None
        return self.kite_names(row, str(r.get("tsym") or ""), exchange)

    # -- account -------------------------------------------------------------

    def _native_profile(self) -> dict:
        return {"user_id": self.uid, "user_name": self.uid, "broker": self.label.upper()}

    def _native_margins(self) -> dict:
        data = self._post("/Limits", {"actid": self.actid}) or {}
        cash = number(data.get("cash")) + number(data.get("payin")) + number(data.get("collateral"))
        return margins_shape(cash - number(data.get("marginused")), number(data.get("marginused")))

    def _native_holdings(self) -> list:
        out = []
        for r in self._rows(self._post("/Holdings", {"actid": self.actid, "prd": "C"})):
            listing = next((x for x in r.get("exch_tsym") or [] if x.get("exch") == "NSE"), None) \
                or ((r.get("exch_tsym") or [{}])[0])
            exchange, symbol = self._names(listing)
            quantity = int(number(r.get("holdqty")) + number(r.get("btstqty")) + number(r.get("npoadqty"))
                           - number(r.get("usedqty")))
            average = number(r.get("upldprc"))
            out.append({"tradingsymbol": symbol, "exchange": exchange, "isin": listing.get("isin"), "product": "CNC",
                        "quantity": max(quantity, 0), "t1_quantity": int(number(r.get("btstqty"))),
                        "average_price": average, "last_price": None, "pnl": 0.0})
        return out

    def _native_positions(self) -> list:
        out = []
        for r in self._rows(self._post("/PositionBook", {"actid": self.actid})):
            exchange, symbol = self._names(r)
            out.append({"tradingsymbol": symbol, "exchange": exchange, "quantity": int(number(r.get("netqty"))),
                        "average_price": number(r.get("netavgprc")), "last_price": number(r.get("lp")),
                        "product": KITE_PRODUCTS.get(str(r.get("prd")), r.get("prd")),
                        "multiplier": number(r.get("mult"), 1.0) or 1.0,
                        "pnl": number(r.get("rpnl")) + number(r.get("urmtom"))})
        return out

    def _native_orders(self) -> list:
        out = []
        for r in self._rows(self._post("/OrderBook")):
            exchange, symbol = self._names(r)
            raw = str(r.get("status") or "").upper()
            out.append({"order_id": str(r.get("norenordno")), "tradingsymbol": symbol, "exchange": exchange,
                        "transaction_type": "BUY" if str(r.get("trantype")).upper() == "B" else "SELL",
                        "quantity": int(number(r.get("qty"))), "filled_quantity": int(number(r.get("fillshares"))),
                        "price": number(r.get("prc")), "average_price": number(r.get("avgprc")),
                        "trigger_price": number(r.get("trgprc")), "status": STATUS.get(raw, kite_status(raw)),
                        "status_message": r.get("rejreason"),
                        "order_type": KITE_ORDER_TYPES.get(str(r.get("prctyp")), r.get("prctyp")),
                        "product": KITE_PRODUCTS.get(str(r.get("prd")), r.get("prd")), "tag": r.get("remarks"),
                        "order_timestamp": r.get("norentm"), "_tsym": r.get("tsym"), "_exch": r.get("exch")})
        return out

    def orders(self) -> list:
        return [{k: v for k, v in o.items() if not k.startswith("_")} for o in super().orders()]

    def _native_trades(self) -> list:
        out = []
        for r in self._rows(self._post("/TradeBook", {"actid": self.actid})):
            exchange, symbol = self._names(r)
            out.append({"trade_id": str(r.get("flid") or ""), "order_id": str(r.get("norenordno")),
                        "tradingsymbol": symbol, "exchange": exchange,
                        "transaction_type": "BUY" if str(r.get("trantype")).upper() == "B" else "SELL",
                        "quantity": int(number(r.get("flqty"))), "average_price": number(r.get("flprc"))})
        return out

    # -- market data ---------------------------------------------------------

    def _native_quotes(self, rows: dict[str, dict]) -> dict[str, dict]:
        out = {}
        for name, row in rows.items():        # Noren quotes one instrument per call
            native = row["_native"]
            q = self._post("/GetQuotes", {"exch": native["exchange"], "token": native["token"]}) or {}
            if not isinstance(q, dict) or q.get("lp") is None:
                continue
            bids = [{"price": number(q.get(f"bp{i}")), "quantity": int(number(q.get(f"bq{i}")))} for i in range(1, 6)]
            asks = [{"price": number(q.get(f"sp{i}")), "quantity": int(number(q.get(f"sq{i}")))} for i in range(1, 6)]
            out[name] = kite_quote(row, number(q.get("lp")), number(q.get("o")), number(q.get("h")), number(q.get("l")),
                                   number(q.get("c")), number(q.get("v")), number(q.get("oi")), number(q.get("ap")),
                                   number(q.get("tbq")), number(q.get("tsq")), number(q.get("lc")), number(q.get("uc")),
                                   q.get("ltt"), bids, asks)
        return out

    def _native_candles(self, row: dict, minutes: int | None, start, end, oi: bool) -> list:
        native = row["_native"]
        if minutes is None:
            body = self._post("/EODChartData", {"sym": f"{native['exchange']}:{native['symbol']}",
                                                "from": str(int(start.timestamp())),
                                                "to": str(int((end + timedelta(days=1)).timestamp()))})
            items = [json.loads(x) if isinstance(x, str) else x for x in self._rows(body)]
        else:
            items = self._rows(self._post("/TPSeries", {"exch": native["exchange"], "token": native["token"],
                                                        "st": str(int(start.timestamp())), "et": str(int(end.timestamp())),
                                                        "intrv": str(minutes)}))
        out = []
        for c in items:
            try:
                stamp = datetime.strptime(str(c.get("time")), "%d-%m-%Y %H:%M:%S") if c.get("time") else c.get("ssboe")
                item = {"date": ist_stamp(stamp.strftime("%Y-%m-%dT%H:%M:%S+0530") if isinstance(stamp, datetime) else stamp),
                        "open": float(c["into"]), "high": float(c["inth"]), "low": float(c["intl"]),
                        "close": float(c["intc"]), "volume": float(c.get("intv") or 0)}
            except (KeyError, TypeError, ValueError):
                continue
            if oi and c.get("oi") is not None:
                item["oi"] = float(c["oi"])
            if minutes is None:
                item["date"] = item["date"][:10] + "T00:00:00+0530"
            out.append(item)
        return out

    # -- orders --------------------------------------------------------------

    def _native_place(self, row: dict, order: dict) -> dict:
        native = row["_native"]
        if native.get("index"):
            raise KiteError("An index cannot be traded.")
        order_type = ORDER_TYPES.get(str(order.get("order_type") or "LIMIT"), "LMT")
        body = {"ordersource": "API", "actid": self.actid, "trantype": "B" if order["transaction_type"] == "BUY" else "S",
                "prd": PRODUCTS.get(str(order.get("product")), "C"), "exch": native["exchange"],
                "tsym": quote_plus(native["symbol"]), "qty": str(int(order["quantity"])), "dscqty": "0",
                "prctyp": order_type, "prc": str(order.get("price") or 0) if order_type in ("LMT", "SL-LMT") else "0",
                "trgprc": str(order.get("trigger_price") or 0) if order_type.startswith("SL") else "0",
                "ret": order.get("validity") or "DAY", "remarks": str(order.get("tag") or "")[:20],
                "amo": "Yes" if order.get("variety") == "amo" else "No"}
        answer = self._post("/PlaceOrder", body) or {}
        return {"order_id": str(answer.get("norenordno")) if answer.get("norenordno") else None, "broker": answer}

    def _native_cancel(self, order_id: str) -> dict:
        return {"order_id": order_id, "broker": self._post("/CancelOrder", {"norenordno": order_id})}

    def _native_modify(self, order_id: str, changes: dict) -> dict:
        current = next((o for o in self._native_orders() if o["order_id"] == order_id), None)
        if current is None:
            raise KiteError(f"{self.label} has no open order {order_id}.")
        order_type = ORDER_TYPES.get(str(changes.get("order_type") or current.get("order_type") or "LIMIT"), "LMT")
        body = {"norenordno": order_id, "exch": current["_exch"], "tsym": quote_plus(str(current["_tsym"])),
                "qty": str(int(changes.get("quantity") or current["quantity"])), "prctyp": order_type,
                "prc": str(changes.get("price", current.get("price")) or 0) if order_type in ("LMT", "SL-LMT") else "0",
                "ret": changes.get("validity") or "DAY"}
        if order_type.startswith("SL"):
            body["trgprc"] = str(changes.get("trigger_price", current.get("trigger_price")) or 0)
        answer = self._post("/ModifyOrder", body) or {}
        return {"order_id": str(answer.get("result") or order_id), "broker": answer}


class Shoonya(NorenBroker):
    name, label = "shoonya", "Shoonya (Finvasia)"
    api_host = "https://api.shoonya.com/NorenWClientAPI"
    oauth_url = "https://trade.shoonya.com/OAuthlogin/authorize/oauth"
    symbols_url = "https://api.shoonya.com/{exchange}_symbols.txt.zip"
    base_url = api_host
    fields = (
        {"key": "user_id", "label": "Shoonya user ID", "required": True, "secret": False},
        {"key": "api_key", "label": "Client ID (API key)", "required": True, "secret": False,
         "hint": "trade.shoonya.com → profile → API Key. Register this desk's redirect URL there."},
        {"key": "api_secret", "label": "Secret code", "required": True, "secret": True},
        {"key": "oauth_url", "label": "Sign-in page (advanced)", "required": False, "secret": False,
         "hint": f"Leave empty for {oauth_url}. Change only if Shoonya's API page shows another address."},
        {"key": "api_host", "label": "API address (advanced)", "required": False, "secret": False,
         "hint": f"Leave empty for {api_host}."},
    )
