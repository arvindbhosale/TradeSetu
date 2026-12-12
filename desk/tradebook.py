"""Trades the desk did not place: the broker's trade book of the day, and older trades from a tradebook file.

Every Indian broker the desk connects to (Zerodha Kite, Upstox, Dhan, Angel One, Fyers, Groww) answers the same
"today's trades" call. A trade whose order this desk placed is booked under its algo or order by
``Desk.sync_live_fills``; the rest are booked here, so the journal and Your results see the whole account:

- the order a triggered live GTT sends (the broker gives it a new order id) goes under the source that placed the GTT;
- a trade that closes what one desk source holds (say, an algo's position closed in the broker's app) goes under that
  source, so the position shows closed rather than a second, opposite position;
- anything else goes under ``outside`` ("Placed outside TradeSetu").

Brokers only list today's trades, so history comes from a tradebook file: Zerodha Console's tradebook download
(Reports > Tradebook > CSV), or a plain CSV with the columns in ``SIMPLE_COLUMNS``. A trade already in the ledger (the
same exchange trade number on the same day for the same contract) is never added twice.
"""

from __future__ import annotations

import csv
import io
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from . import mcx

OUTSIDE = "outside"
DERIVATIVES = ("NFO", "BFO", "MCX")
IST = timezone(timedelta(hours=5, minutes=30))
MAX_ROWS = 50_000
MAX_BYTES = 20 * 1024 * 1024
# Columns of the plain CSV (any order, any case; extra columns are ignored). ``product`` (MIS / CNC / NRML) and
# ``trade_id`` are optional: without a trade number a row is matched by its time, contract, side, quantity and price.
SIMPLE_COLUMNS = ("time", "exchange", "symbol", "side", "quantity", "price", "product", "trade_id")
_STAMPS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S.%f",
           "%d-%m-%Y %H:%M:%S", "%d-%m-%YT%H:%M:%S", "%d/%m/%Y %H:%M:%S", "%d-%b-%Y %H:%M:%S", "%d %b %Y %H:%M:%S",
           "%d-%m-%Y %H:%M", "%d/%m/%Y %H:%M", "%Y-%m-%d %H:%M")
_DAYS = ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d-%b-%Y", "%d %b %Y")


def parse_stamp(value) -> datetime | None:
    """An exchange or order time as a naive IST datetime. Brokers write it many ways: Kite and Dhan
    ``2026-12-12 10:15:30``, Fyers and Angel One ``12-Dec-2026 10:15:30``, Groww and Upstox ISO with a zone, some
    epoch seconds or milliseconds. Day-first, as Indian brokers write dates. None when it cannot be read."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.astimezone(IST).replace(tzinfo=None) if value.tzinfo else value
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
        number = float(value)
        if number <= 0:
            return None
        return datetime.fromtimestamp(number / 1000 if number > 1e11 else number, tz=IST).replace(tzinfo=None)
    text = str(value).strip()
    for pattern in _STAMPS:
        try:
            return datetime.strptime(text, pattern)
        except ValueError:
            continue
    try:
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp.astimezone(IST).replace(tzinfo=None) if stamp.tzinfo else stamp


def _day(value) -> date | None:
    text = str(value or "").strip()
    for pattern in _DAYS:
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    stamp = parse_stamp(text)
    return stamp.date() if stamp else None


def dedupe_keys(fills: list[dict]) -> set[tuple]:
    """What identifies a recorded fill across sources: (day, contract, exchange trade number). Exchange trade numbers
    are unique on one exchange on one day only, so the number alone is not enough."""
    out = set()
    for fill in fills:
        raw = str(fill.get("trade_id") or "")
        if not raw:
            continue
        out.add((str(fill.get("time_ist", ""))[:10], fill.get("tradingsymbol"), raw.rsplit("|", 1)[-1]))
    return out


def owners(held: dict[str, int], side: str, quantity: int) -> list[tuple[str, int]]:
    """Who a trade the desk did not place belongs to: [(source, quantity)]. ``held``: each source's signed quantity of
    the contract before it. A trade that reduces a position closes it: the position held ``outside`` first, else the
    one desk source holding it (with several, which one closed is unknowable, so it stays ``outside``). What is left
    over opens (or adds to) a position ``outside``."""
    sign = 1 if side == "BUY" else -1
    out: list[tuple[str, int]] = []
    left = quantity
    against = {name: q for name, q in held.items() if q * sign < 0}
    order = ([OUTSIDE] if OUTSIDE in against else []) + (
        [name for name in against if name != OUTSIDE] if len([n for n in against if n != OUTSIDE]) == 1 else [])
    for name in order:
        take = min(left, abs(against[name]))
        if take:
            out.append((name, take))
            left -= take
        if not left:
            break
    if left:
        if out and out[-1][0] == OUTSIDE:
            out[-1] = (OUTSIDE, out[-1][1] + left)
        else:
            out.append((OUTSIDE, left))
    return out


def gtt_sources(gtts: list[dict], journal: list[dict]) -> dict[str, dict]:
    """Order id -> the desk's journal row of the live GTT that sent it. Kite lists, for a triggered GTT, the order
    each leg sent (``orders[].result.order_result.order_id``)."""
    placed = {str(row.get("order_id")): row for row in journal
              if row.get("gtt") and row.get("mode") == "live" and row.get("ok") and row.get("order_id")}
    out: dict[str, dict] = {}
    for gtt in gtts or []:
        row = placed.get(str(gtt.get("id")))
        if not row:
            continue
        for leg in gtt.get("orders") or []:
            result = (leg or {}).get("result") or {}
            order_id = ((result.get("order_result") or {}).get("order_id")) if isinstance(result, dict) else None
            if order_id:
                out[str(order_id)] = row
    return out


# -- tradebook files ------------------------------------------------------------------------------------------------

class FileError(ValueError):
    """The file is not a tradebook this desk can read."""


def _exchange(exchange: str, segment: str) -> str | None:
    exchange, segment = exchange.strip().upper(), segment.strip().upper()
    if exchange in ("NFO", "BFO", "MCX"):
        return exchange
    if segment in ("FO", "F&O", "FNO", "NFO", "BFO", "DERIVATIVES"):
        return "BFO" if exchange in ("BSE", "BFO") else "NFO"
    if segment in ("COM", "MCX", "COMMODITY"):
        return "MCX"
    if segment in ("CDS", "CUR", "CURRENCY", "MF"):
        return None                      # currency futures and mutual funds are not traded on this desk
    if exchange in ("NSE", "BSE"):
        return exchange
    if not exchange and segment in ("", "EQ", "EQUITY"):
        return "NSE"                     # Console leaves the exchange out of some older equity rows
    return None


def _number(text) -> float:
    try:
        return float(str(text).replace(",", "").strip())
    except ValueError:
        return 0.0


def read_file(raw: bytes) -> tuple[list[dict], list[str]]:
    """Fills from a tradebook CSV, oldest first, and a line per row skipped (and why). Raises FileError when the file
    is not a tradebook."""
    if len(raw) > MAX_BYTES:
        raise FileError(f"The file is over {MAX_BYTES // (1024 * 1024)} MB. Download one financial year at a time.")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    rows = list(csv.reader(io.StringIO(text)))
    head_at = next((i for i, row in enumerate(rows[:20]) if {c.strip().lower() for c in row} & {"symbol", "tradingsymbol"}), None)
    if head_at is None:
        raise FileError("No header row with a 'symbol' column. Use Zerodha Console's tradebook CSV (Reports > Tradebook "
                        "> Download CSV) or a CSV with the columns " + ", ".join(SIMPLE_COLUMNS) + ".")
    head = [c.strip().lower() for c in rows[head_at]]
    col = {name: i for i, name in enumerate(head)}

    def get(row, *names):
        for name in names:
            i = col.get(name)
            if i is not None and i < len(row):
                return row[i].strip()
        return ""

    fills, skipped = [], []
    for number, row in enumerate(rows[head_at + 1:head_at + 1 + MAX_ROWS], start=head_at + 2):
        if not any(c.strip() for c in row):
            continue
        symbol = get(row, "symbol", "tradingsymbol").upper()
        exchange = _exchange(get(row, "exchange"), get(row, "segment"))
        side = get(row, "trade_type", "side", "transaction_type", "buy/sell", "type").upper()
        side = {"B": "BUY", "S": "SELL"}.get(side, side)
        quantity, price = _number(get(row, "quantity", "qty")), _number(get(row, "price", "trade_price", "average_price"))
        stamp = parse_stamp(get(row, "order_execution_time", "time", "trade_time", "datetime", "exchange_timestamp"))
        if stamp is None:
            day = _day(get(row, "trade_date", "date"))
            stamp = datetime.combine(day, datetime.min.time()).replace(hour=9, minute=15) if day else None
        if not symbol or side not in ("BUY", "SELL") or quantity <= 0 or price <= 0 or stamp is None:
            skipped.append(f"Row {number}: missing symbol, side, quantity, price or time.")
            continue
        if exchange is None:
            skipped.append(f"Row {number}: {symbol} is in a segment this desk does not trade (currency or mutual funds).")
            continue
        if exchange == mcx.EXCHANGE:
            # Tradebook files do not say whether an MCX quantity is in lots or units, and a wrong guess multiplies
            # the P&L; the day's broker sync books MCX trades correctly.
            skipped.append(f"Row {number}: {symbol} is an MCX trade; MCX is not read from files.")
            continue
        if quantity != int(quantity):
            skipped.append(f"Row {number}: {symbol} has a part quantity ({quantity:g}).")
            continue
        product = get(row, "product").upper()
        if product not in ("MIS", "CNC", "NRML"):
            product = "NRML" if exchange in DERIVATIVES else "CNC"
        fills.append({"time_ist": stamp.strftime("%Y-%m-%d %H:%M:%S"), "exchange": exchange, "tradingsymbol": symbol,
                      "side": side, "quantity": int(quantity), "price": round(price, 4), "product": product,
                      "trade_id": get(row, "trade_id", "trade_no", "exchange_trade_id")})
    fills.sort(key=lambda f: f["time_ist"])
    return fills, skipped


def _shorts(fills: list[dict]) -> None:
    """Mark the intraday short sales of shares: a sale, with no shares held from the file, bought back the same day.
    A sale with no buy back that day is of shares bought before the file starts (a delivery sale), not a short."""
    held: dict[tuple, int] = defaultdict(int)
    for i, fill in enumerate(fills):
        key = (fill["exchange"], fill["tradingsymbol"])
        if fill["exchange"] in DERIVATIVES:
            continue
        if fill["side"] == "BUY":
            held[key] += fill["quantity"]
            continue
        if held[key] >= fill["quantity"]:
            held[key] -= fill["quantity"]
            continue
        day = fill["time_ist"][:10]
        later_buy = any(f["side"] == "BUY" and (f["exchange"], f["tradingsymbol"]) == key and f["time_ist"][:10] == day
                        for f in fills[i + 1:])
        if later_buy and held[key] <= 0:
            fill["short"] = True
            fill["product"] = "MIS"
        held[key] = max(held[key] - fill["quantity"], 0)


def import_fills(ledger, fills: list[dict], mode: str = "live") -> dict:
    """Add a tradebook file's fills to ``mode``'s ledger, oldest first. Returns counts and what was skipped."""
    recorded = [f for f in ledger.fills() if f.get("mode") == mode]
    keys = dedupe_keys(recorded)
    # Without a trade number a row matches on everything it has.
    loose = {(f["time_ist"], f.get("tradingsymbol"), f.get("side"), int(f.get("quantity") or 0),
              round(float(f.get("price") or 0), 2)) for f in recorded}
    by_contract: dict[tuple, list[dict]] = defaultdict(list)
    for fill in recorded:
        by_contract[(fill.get("exchange"), fill.get("tradingsymbol"))].append(fill)
    _shorts(fills)
    added = duplicate = refused = 0
    first = last = None
    for fill in fills:
        day = fill["time_ist"][:10]
        if fill["trade_id"] and (day, fill["tradingsymbol"], fill["trade_id"]) in keys:
            duplicate += 1
            continue
        if not fill["trade_id"] and (fill["time_ist"], fill["tradingsymbol"], fill["side"], fill["quantity"],
                                     round(fill["price"], 2)) in loose:
            duplicate += 1
            continue
        contract = (fill["exchange"], fill["tradingsymbol"])
        held: dict[str, int] = defaultdict(int)
        for f in by_contract[contract]:
            if f["time_ist"] <= fill["time_ist"]:
                source = str(f.get("source") or "manual")
                held[source] += int(f.get("quantity") or 0) * (1 if f.get("side") == "BUY" else -1)
        held = {k: v for k, v in held.items() if v}
        ok_any = False
        split = owners(held, fill["side"], fill["quantity"])
        for n, (source, quantity) in enumerate(split):
            base = fill["trade_id"] or f"{fill['time_ist']}|{fill['side']}|{fill['quantity']}|{fill['price']}"
            trade_id = f"file|{day}|{fill['tradingsymbol']}|{n}|{base}" if len(split) > 1 else f"file|{day}|{fill['tradingsymbol']}|{base}"
            ok = ledger.add(mode, source, fill["exchange"], fill["tradingsymbol"], fill["side"], quantity, fill["price"],
                            fill["product"], trade_id=trade_id, time_ist=fill["time_ist"],
                            short=bool(fill.get("short")) and source == OUTSIDE, origin="file")
            if ok:
                ok_any = True
                by_contract[contract].append({"time_ist": fill["time_ist"], "source": source, "side": fill["side"],
                                              "quantity": quantity})
        if ok_any:
            added += 1
            keys.add((day, fill["tradingsymbol"], fill["trade_id"]))
            first = min(first or day, day)
            last = max(last or day, day)
        else:
            refused += 1            # an MCX contract whose lot size is no longer known, or a repeated row
    return {"added": added, "duplicates": duplicate, "refused": refused, "from": first, "to": last}
