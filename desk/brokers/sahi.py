"""Sahi, over its public trading API (docs.sahi.com; endpoints and fields as in Sahi's official ``sahiapi`` 0.5 SDK).

Sign-in needs no browser. In Sahi → API keys, create a **TOTP** key: it gives a key id (``pk_...``), a secret
(``sahi_sk_...``, shown once) and a TOTP secret. The desk sends the key id, the secret and the current TOTP code to
``POST https://apis.sahi.com/api/v1/apikeys/token`` and gets a Bearer token that lasts until 06:00 IST. A REGULAR key
(no TOTP) works too, once the key is approved for the day in Sahi's dashboard.

Every other call goes to ``https://direct.sahi.com/v1``. Prices go both ways as whole paise (₹2,499.50 is
``249950``); quantities are units; times are epoch milliseconds. Instruments are named by the ``id`` of Sahi's
scrip master (``assets.sahi.com/external/instruments.csv``) for market data and by (segment, symbol) for orders.
Placing, changing and cancelling orders is accepted only from the static IP registered with Sahi.
"""

from __future__ import annotations

import csv
import io
from datetime import date, datetime, timedelta, timezone

from ..kite import KiteError
from .base import RestBroker, ist_stamp, kite_quote, margins_shape, next_at
from .instruments import Contract, number
from .sahifeed import SahiFeed
from .totp import totp

API_URL = "https://direct.sahi.com"
AUTH_URL = "https://apis.sahi.com"
SCRIP_MASTER_URL = "https://assets.sahi.com/external/instruments.csv"
ORDER_TYPES = {"LIMIT": "LMT", "MARKET": "MKT", "SL": "SL-LMT", "SL-M": "SL-MKT"}
KITE_ORDER_TYPES = {v: k for k, v in ORDER_TYPES.items()}
PRODUCTS = {"CNC": "C", "MIS": "I", "NRML": "M", "MTF": "F"}
KITE_PRODUCTS = {v: k for k, v in PRODUCTS.items()}
STATUS = {"Open": "OPEN", "OpenPartial": "OPEN", "Completed": "COMPLETE", "Cancelled": "CANCELLED",
          "Rejected": "REJECTED", "PartialFilled": "CANCELLED"}   # PartialFilled: part filled, the rest is gone
SIZES = {1: "1m", 3: "3m", 5: "5m", 15: "15m", 30: "30m", 60: "1h"}
EQUITY_SERIES = ("EQ", "BE", "BZ", "SM", "ST")
_IST = timezone(timedelta(hours=5, minutes=30))


def paise(rupees) -> int:
    return int(round(number(rupees) * 100))


def rupees(value) -> float:
    return number(value) / 100


def _ms(moment) -> int:
    if isinstance(moment, datetime):
        return int((moment if moment.tzinfo else moment.replace(tzinfo=_IST)).timestamp() * 1000)
    return int(datetime(moment.year, moment.month, moment.day, tzinfo=_IST).timestamp() * 1000)


def _clock(ms) -> str | None:
    """Epoch ms as Kite's order time text, ``2025-11-14 09:15:02`` (IST)."""
    value = number(ms)
    if value <= 0:
        return None
    return datetime.fromtimestamp(value / 1000, _IST).strftime("%Y-%m-%d %H:%M:%S")


def _expiry(text: str) -> date | None:
    try:
        return datetime.strptime(str(text).strip(), "%d-%m-%Y").date()
    except ValueError:
        return None


def contracts(text: str):
    """Sahi's scrip master (one CSV for every segment) as contracts. MCX/NCOM are skipped: not tradable on Sahi yet."""
    for raw in csv.DictReader(io.StringIO(text.lstrip("﻿"))):
        r = {str(k or "").strip(): str(v or "").strip() for k, v in raw.items()}
        key, segment, kind = r.get("id"), r.get("segment", "").upper(), r.get("instrument_type", "").upper()
        if not key or segment not in ("NSE", "BSE", "NFO", "BFO"):
            continue
        native = {"segment": segment, "symbol": r.get("symbol", ""), "id": key}
        lot, tick = int(number(r.get("lot_size"), 1)) or 1, number(r.get("tick_size"), 0.05) or 0.05
        if kind == "IDX":
            name = r.get("company_name", "")
            if name:
                yield Contract(exchange=segment, kind="INDEX", key=key, symbol=name.upper(), name=name.upper(),
                               native={**native, "index": True})
            continue
        if kind in ("STK", "ETF"):
            series = r.get("series", "").upper()
            symbol = r.get("symbol", "").upper()
            if not symbol or (segment == "NSE" and series and series not in EQUITY_SERIES):
                continue
            kite = symbol if segment == "BSE" or series in ("", "EQ") else f"{symbol}-{series}"
            yield Contract(exchange=segment, kind="EQ", key=key, symbol=kite, name=r.get("company_name", "").upper(),
                           lot_size=lot, tick_size=tick, isin=r.get("isin", ""), native=native)
            continue
        if kind.startswith("FUT"):
            option = "FUT"
        elif kind.startswith("OPT") and r.get("option_type", "").upper() in ("CE", "PE"):
            option = r["option_type"].upper()
        else:
            continue
        expiry = _expiry(r.get("expiry_date", ""))
        if not expiry or not r.get("symbol"):
            continue
        yield Contract(exchange=segment, kind=option, key=key, symbol=r["symbol"].upper(),
                       underlying=r.get("underlying_symbol", "").upper(), name=r.get("underlying_symbol", "").upper(),
                       expiry=expiry, strike=number(r.get("strike_price")) if option != "FUT" else 0.0,
                       lot_size=lot, tick_size=tick, freeze_quantity=int(number(r.get("freeze_quantity"))),
                       native=native)


class Sahi(RestBroker):
    name, label = "sahi", "Sahi"
    base_url = API_URL
    login_kind = "totp"
    session_note = "until 6 AM"
    live_feed = SahiFeed
    resting_stops = True            # no GTT at Sahi: a desk GTT's stoploss rests at Sahi as an SL order
    fields = (
        {"key": "key_id", "label": "API key id", "required": True, "secret": False,
         "hint": "Sahi → API keys → create a key with TOTP. Starts with pk_."},
        {"key": "secret", "label": "API secret", "required": True, "secret": True,
         "hint": "Shown once when the key is made. Starts with sahi_sk_."},
        {"key": "totp_secret", "label": "TOTP secret", "required": False, "secret": True,
         "hint": "The text under the QR code when you made the TOTP key. Leave empty for a key you approve each "
                 "day in Sahi."},
    )
    minutes = (1, 3, 5, 15, 30, 60)
    candle_days, day_candle_days = 30, 3000

    def headers(self) -> dict:
        out = {**super().headers(), "User-Agent": "TradeSetu-desk/1"}
        if self.token:
            out["Authorization"] = f"Bearer {self.token}"
        return out

    def token_ends(self, now):
        return next_at(now, 6, 0)

    def forbidden_means_session(self, body) -> bool:
        """A 403 from Sahi is a refused IP, scope or key, not an ended session."""
        return False

    def failed(self, body) -> bool:
        return False                      # Sahi says no with an HTTP status and {"code", "message"}

    def request(self, method: str, path: str, **kw):
        try:
            return super().request(method, path, **kw)
        except KiteError as exc:
            if "IP_NOT_ALLOWED" in str(exc) or "not allowed from this ip" in str(exc).lower():
                raise KiteError(f"{exc} Sahi accepts orders only from the static IP registered in Sahi → API keys. "
                                "Register this machine's public IP there.") from exc
            raise

    @staticmethod
    def message(body) -> str:
        if isinstance(body, dict) and (body.get("code") or body.get("message")):
            return " ".join(str(x) for x in (body.get("code"), body.get("message")) if x)[:300]
        return RestBroker.message(body)

    # -- sign-in -----------------------------------------------------------

    def login(self) -> dict:
        body = {"key_id": self.creds["key_id"], "secret": self.creds["secret"]}
        if self.creds.get("totp_secret"):
            try:
                body["totp"] = totp(self.creds["totp_secret"])
            except (ValueError, TypeError) as exc:
                raise KiteError("The Sahi TOTP secret is not valid base32 text.") from exc
        self.token = None
        answer = self.request("POST", "/api/v1/apikeys/token", auth=False, base=AUTH_URL, json_body=body) or {}
        token = answer.get("access_token") if isinstance(answer, dict) else None
        if not token:
            raise KiteError(f"Sahi did not give a token: {self.message(answer) or 'check the key id and secret'}")
        self._save_token(str(token))
        return {"url": None, "message": "Signed in to Sahi."}

    # -- instruments ---------------------------------------------------------

    def _load_instruments(self):
        return list(contracts(self.download(SCRIP_MASTER_URL).decode("utf-8", "replace")))

    def _by_native(self) -> dict:
        """(segment, Sahi symbol) -> row, built once per day's instrument list (orders name no instrument id)."""
        master = self.master()
        cached = getattr(self, "_native_index", None)
        if cached is None or cached[0] is not master:
            cached = (master, {(r["_native"].get("segment"), r["_native"].get("symbol")): r for r in master.rows
                               if r["_native"].get("symbol")})
            self._native_index = cached
        return cached[1]

    def _names(self, segment: str, symbol: str, instrument_id=None) -> tuple[str, str]:
        row = self.by_key(str(instrument_id)) if instrument_id else None
        if row is None:
            row = self._by_native().get((segment, symbol))
        return self.kite_names(row, symbol, segment)

    # -- account -------------------------------------------------------------

    def _native_profile(self) -> dict:
        p = self.request("GET", "/v1/profile") or {}
        user = p.get("client_id") or p.get("user_id") or p.get("ucc") or self.creds.get("key_id")
        return {"user_id": user, "user_name": p.get("name") or p.get("user_name") or user, "email": p.get("email"),
                "broker": "SAHI"}

    def _native_margins(self) -> dict:
        f = self.request("GET", "/v1/funds") or {}
        available, balance, used = f.get("available") or {}, f.get("balance") or {}, f.get("utilised") or {}
        blocked = sum(number(used.get(k)) for k in ("span", "exposure", "delivery_margin", "intraday_margin"))
        out = margins_shape(rupees(available.get("intraday_and_fno_selling")), blocked / 100)
        out["equity"]["available"].update(cash=rupees(available.get("stocks_delivery")),
                                           collateral=rupees(balance.get("collateral")),
                                           option_buying=rupees((available.get("options_buying") or {}).get("equity_fno")))
        out["equity"]["utilised"].update(span=rupees(used.get("span")), exposure=rupees(used.get("exposure")),
                                         m2m_realised=-rupees(used.get("mtm_loss")))
        return out

    def _native_holdings(self) -> list:
        body = self.request("GET", "/v1/holdings") or {}
        out = []
        for h in body.get("holdings") or []:
            ids = [str(i) for i in h.get("instrument_ids") or []]
            rows = [r for r in (self.by_key(i) for i in ids) if r]
            row = next((r for r in rows if r["exchange"] == "NSE"), rows[0] if rows else None)
            exchange, symbol = self.kite_names(row, str(h.get("isin") or ""), "NSE")
            out.append({"tradingsymbol": symbol, "exchange": exchange, "isin": h.get("isin"), "product": "CNC",
                        "quantity": int(number(h.get("dp_qty"))), "t1_quantity": int(number(h.get("t1_qty"))),
                        "authorised_quantity": int(number(h.get("authorised_qty"))),
                        "average_price": rupees(h.get("holding_avg_price")), "last_price": None, "close_price": None,
                        "pnl": 0.0})
        last = self.ltp([f"{h['exchange']}:{h['tradingsymbol']}" for h in out]) if out else {}
        for h in out:
            price = last.get(f"{h['exchange']}:{h['tradingsymbol']}")
            if price is not None:
                h["last_price"] = price
                h["pnl"] = (price - h["average_price"]) * (h["quantity"] + h["t1_quantity"])
        return out

    def _native_positions(self) -> list:
        body = self.request("GET", "/v1/positions") or {}
        out = []
        for r in body.get("positions") or []:
            exchange, symbol = self._names(str(r.get("exchange_segment") or ""), str(r.get("symbol") or ""),
                                           r.get("instrument_id"))
            net = int(number(r.get("net_qty")))
            buy_amt, sell_amt = rupees(r.get("total_buy_amt")), rupees(r.get("total_sell_amt"))
            out.append({"tradingsymbol": symbol, "exchange": exchange, "quantity": net,
                        "average_price": rupees(r.get("net_avg_price")) if net else 0.0,
                        "overnight_quantity": int(number(r.get("cf_buy_qty")) - number(r.get("cf_sell_qty"))),
                        "buy_quantity": int(number(r.get("total_buy_qty"))), "sell_quantity": int(number(r.get("total_sell_qty"))),
                        "buy_price": rupees(r.get("total_buy_avg_price")), "sell_price": rupees(r.get("total_sell_avg_price")),
                        "buy_value": buy_amt, "sell_value": sell_amt, "multiplier": 1.0,
                        "product": KITE_PRODUCTS.get(str(r.get("product") or ""), str(r.get("product") or "")),
                        "realised": rupees(r.get("realised_pnl")), "last_price": None, "_cash": sell_amt - buy_amt})
        open_names = [f"{p['exchange']}:{p['tradingsymbol']}" for p in out if p["quantity"]]
        last = self.ltp(open_names) if open_names else {}
        for p in out:
            price = last.get(f"{p['exchange']}:{p['tradingsymbol']}")
            p["last_price"] = price
            p["pnl"] = p.pop("_cash") + (p["quantity"] * price if price is not None else 0.0)
            p["m2m"] = p["pnl"]
        return out

    def _order(self, r: dict) -> dict:
        exchange, symbol = self._names(str(r.get("exchange_segment") or ""), str(r.get("symbol") or ""))
        return {"order_id": str(r.get("order_id")), "exchange_order_id": r.get("exchange_order_id"),
                "tradingsymbol": symbol, "exchange": exchange,
                "transaction_type": "BUY" if str(r.get("txn_type")).upper() == "B" else "SELL",
                "quantity": int(number(r.get("qty"))), "filled_quantity": int(number(r.get("filled_qty"))),
                "pending_quantity": max(int(number(r.get("qty")) - number(r.get("filled_qty"))), 0)
                if r.get("status") in ("Open", "OpenPartial") else 0,
                "price": rupees(r.get("price")), "average_price": rupees(r.get("avg_price")),
                "trigger_price": rupees(r.get("trigger_price")), "status": STATUS.get(str(r.get("status")), "OPEN"),
                "status_message": r.get("rejection_reason"),
                "order_type": KITE_ORDER_TYPES.get(str(r.get("order_type")), r.get("order_type")),
                "product": KITE_PRODUCTS.get(str(r.get("product") or ""), r.get("product")), "validity": r.get("validity"),
                "variety": "regular", "tag": None, "order_timestamp": _clock(r.get("placed_at") or r.get("created_at")),
                "exchange_update_timestamp": _clock(r.get("last_modified_at"))}

    def _native_orders(self) -> list:
        return [self._order(r) for r in (self.request("GET", "/v1/orders") or {}).get("orders") or []]

    def _native_trades(self) -> list:
        """Sahi has no day trade book: the fills of each order that filled, one call per order."""
        out = []
        for order in self._native_orders():
            if order["filled_quantity"] <= 0:
                continue
            body = self.request("GET", f"/v1/orders/{order['order_id']}/trades") or {}
            for t in body.get("trades") or []:
                out.append({"trade_id": str(t.get("exchange_trade_id") or ""), "order_id": order["order_id"],
                            "exchange_order_id": t.get("exchange_order_id"), "tradingsymbol": order["tradingsymbol"],
                            "exchange": order["exchange"], "transaction_type": order["transaction_type"],
                            "product": order["product"], "quantity": int(number(t.get("qty"))),
                            "average_price": rupees(t.get("price")), "fill_timestamp": _clock(t.get("traded_at")),
                            "exchange_timestamp": _clock(t.get("traded_at"))})
        return out

    # -- market data ---------------------------------------------------------

    def _native_quotes(self, rows: dict[str, dict]) -> dict[str, dict]:
        out, names = {}, list(rows)
        for start in range(0, len(names), 100):
            chunk = {str(rows[n]["_native"]["id"]): n for n in names[start:start + 100]}
            body = self.request("GET", "/v1/marketdata/quotes", params=[("i", k) for k in chunk]) or {}
            data = body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), dict) else body
            for key, q in (data or {}).items():
                name = chunk.get(str(key))
                if not name or not isinstance(q, dict):
                    continue

                def depth(levels):
                    return [{"price": rupees(d.get("price")), "quantity": int(number(d.get("qty"))),
                             "orders": int(number(d.get("num_orders")))} for d in levels or []]
                out[name] = kite_quote(
                    rows[name], rupees(q.get("last_trade_price")), rupees(q.get("open_price")),
                    rupees(q.get("high_price")), rupees(q.get("low_price")), rupees(q.get("prev_close_price")),
                    q.get("volume_today"), q.get("open_interest"), rupees(q.get("average_price")),
                    q.get("total_buy_qty"), q.get("total_sell_qty"), rupees(q.get("dpr_lower")),
                    rupees(q.get("dpr_upper")), _clock(q.get("last_trade_time")) or "",
                    depth(q.get("best_buys")), depth(q.get("best_sells")))
        return out

    def ltp(self, instruments: list[str]) -> dict[str, float]:
        known = self.rows(list(dict.fromkeys(instruments)))
        out, names = {}, list(known)
        for start in range(0, len(names), 100):
            chunk = {str(known[n]["_native"]["id"]): n for n in names[start:start + 100]}
            body = self.request("GET", "/v1/marketdata/ltp", params=[("i", k) for k in chunk]) or {}
            for key, q in (body.get("data") or {}).items():
                price = rupees((q or {}).get("last_trade_price")) if isinstance(q, dict) else 0
                if chunk.get(str(key)) and price > 0:
                    out[chunk[str(key)]] = price
        return out

    def _native_candles(self, row: dict, minutes: int | None, start, end, oi: bool) -> list:
        size = "1d" if minutes is None else SIZES[minutes]
        low, high, out = _ms(start), _ms(end) + (86_399_999 if not isinstance(end, datetime) else 0), []
        while True:
            body = self.request("GET", "/v1/marketdata/candles", params={
                "instrument_id": row["_native"]["id"], "size": size, "from": low, "to": high,
                "oi": str(bool(oi)).lower()}) or {}
            candles = [c for c in body.get("candles") or [] if isinstance(c, list) and len(c) >= 6]
            for c in candles:
                item = {"date": ist_stamp(c[0]), "open": rupees(c[1]), "high": rupees(c[2]), "low": rupees(c[3]),
                        "close": rupees(c[4]), "volume": float(c[5] or 0)}
                if oi and len(c) > 6 and c[6] is not None:
                    item["oi"] = float(c[6])
                if minutes is None:
                    item["date"] = item["date"][:10] + "T00:00:00+0530"
                out.append(item)
            if not body.get("has_more") or not candles:
                return out
            high = int(candles[0][0]) - 1             # page back past Sahi's 2500 candles a call
            if high < low:
                return out

    # -- orders --------------------------------------------------------------

    def _native_place(self, row: dict, order: dict) -> dict:
        native = row["_native"]
        if native.get("index") or not native.get("symbol"):
            raise KiteError("An index cannot be traded.")
        kite_type = str(order.get("order_type") or "LIMIT")
        order_type = ORDER_TYPES.get(kite_type, "LMT")
        body = {"exchange_segment": native["segment"], "symbol": native["symbol"],
                "txn_type": "B" if order["transaction_type"] == "BUY" else "S", "qty": int(order["quantity"]),
                "order_type": order_type, "product": PRODUCTS.get(str(order.get("product") or "CNC"), "C"),
                "validity": "IOC" if str(order.get("validity")).upper() == "IOC" else "DAY",
                "price": paise(order.get("price")) if order_type in ("LMT", "SL-LMT") else 0}
        if order_type in ("SL-LMT", "SL-MKT"):
            body["trigger_price"] = paise(order.get("trigger_price"))
        if order.get("variety") == "amo":
            body["variant"] = "AMO"
        answer = self.request("POST", "/v1/orders", json_body=body) or {}
        ids = answer.get("order_ids") or []
        return {"order_id": str(ids[0]) if ids else None, "broker": answer}

    def _native_cancel(self, order_id: str) -> dict:
        self.request("DELETE", f"/v1/orders/{order_id}")
        return {"order_id": order_id}

    def _native_modify(self, order_id: str, changes: dict) -> dict:
        body: dict = {}
        if changes.get("quantity"):
            body["qty"] = int(changes["quantity"])
        if changes.get("order_type"):
            body["order_type"] = ORDER_TYPES.get(str(changes["order_type"]), "LMT")
        if changes.get("price") is not None and body.get("order_type") not in ("MKT", "SL-MKT"):
            body["price"] = paise(changes["price"])
        if changes.get("trigger_price") is not None:
            body["trigger_price"] = paise(changes["trigger_price"])
        if changes.get("validity"):
            body["validity"] = str(changes["validity"]).upper()
        if not body:
            raise KiteError("Nothing to change on the order.")
        answer = self.request("PUT", f"/v1/orders/{order_id}", json_body=body) or {}
        return {"order_id": str(answer.get("order_id") or order_id), "broker": answer}

    # -- margin --------------------------------------------------------------

    def basket_margins(self, orders: list[dict]) -> dict:
        """Sahi's margin for up to 10 legs together (hedge benefit included), in Kite's ``get_basket_margins`` shape:
        ``final`` for the basket, ``initial`` for the legs as separate orders."""
        if not 0 < len(orders) <= 10:
            raise KiteError("Sahi works out the margin for 1 to 10 legs at a time.")
        legs = []
        for o in orders:
            native = self.row(f"{o['exchange']}:{o['tradingsymbol']}")["_native"]
            kind = "LMT" if str(o.get("order_type")) == "LIMIT" and number(o.get("price")) > 0 else "MKT"
            legs.append({"exchange_segment": native["segment"], "symbol": native["symbol"],
                         "txn_type": "B" if o["transaction_type"] == "BUY" else "S", "qty": int(o["quantity"]),
                         "order_type": kind, "product": PRODUCTS.get(str(o.get("product") or "NRML"), "M"),
                         "validity": "DAY", "price": paise(o.get("price")) if kind == "LMT" else 0})
        basket = self.request("POST", "/v1/margins/basket", json_body={"legs": legs}) or {}
        each = [rupees((self.request("POST", "/v1/margins/order", json_body=leg) or {}).get("required_margin"))
                for leg in legs]
        return {"final": {"total": rupees(basket.get("required_margin"))}, "initial": {"total": sum(each)},
                "orders": [{"total": m} for m in each], "available": rupees(basket.get("available_margin"))}
