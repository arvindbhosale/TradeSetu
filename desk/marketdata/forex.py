"""Currency prices and candles for practice (paper) trading, from Yahoo Finance's public chart data.

Practice only: the desk places no real currency orders. Offshore currency trading (MT4/MT5 brokers and the like)
is not legal for residents of India, and Indian currency derivatives need an underlying exposure, so currencies are
offered here to learn on with practice money, never to trade.

No key is needed. Yahoo's currency prices are spot rates from banks and brokers, usually a little behind the
market, and carry no volume. Currencies trade from Monday morning in Asia to Friday evening in New York; outside
that the last price is Friday's, and ``session`` and each quote's ``closed`` say so.
"""
from __future__ import annotations

import threading
import time
from datetime import UTC, datetime

from . import IST_OFFSET, MAX_BARS, TIMEFRAMES, MarketDataError, check_timeframe, merge_rows

# Pairs the symbol search offers: symbol, base currency, price currency, name. A price is how many units of the
# price currency one unit of the base buys (USDINR 84.5: one US dollar is 84.5 rupees).
PAIRS = [
    ("USDINR", "USD", "INR", "US dollar / Indian rupee"),
    ("EURINR", "EUR", "INR", "Euro / Indian rupee"),
    ("GBPINR", "GBP", "INR", "British pound / Indian rupee"),
    ("JPYINR", "JPY", "INR", "Japanese yen / Indian rupee"),
    ("AEDINR", "AED", "INR", "UAE dirham / Indian rupee"),
    ("SGDINR", "SGD", "INR", "Singapore dollar / Indian rupee"),
    ("AUDINR", "AUD", "INR", "Australian dollar / Indian rupee"),
    ("CADINR", "CAD", "INR", "Canadian dollar / Indian rupee"),
    ("CHFINR", "CHF", "INR", "Swiss franc / Indian rupee"),
    ("EURUSD", "EUR", "USD", "Euro / US dollar"),
    ("GBPUSD", "GBP", "USD", "British pound / US dollar"),
    ("USDJPY", "USD", "JPY", "US dollar / Japanese yen"),
    ("AUDUSD", "AUD", "USD", "Australian dollar / US dollar"),
    ("NZDUSD", "NZD", "USD", "New Zealand dollar / US dollar"),
    ("USDCAD", "USD", "CAD", "US dollar / Canadian dollar"),
    ("USDCHF", "USD", "CHF", "US dollar / Swiss franc"),
    ("USDSGD", "USD", "SGD", "US dollar / Singapore dollar"),
    ("USDHKD", "USD", "HKD", "US dollar / Hong Kong dollar"),
    ("USDCNH", "USD", "CNH", "US dollar / Chinese yuan (offshore)"),
    ("USDZAR", "USD", "ZAR", "US dollar / South African rand"),
    ("USDMXN", "USD", "MXN", "US dollar / Mexican peso"),
    ("USDTRY", "USD", "TRY", "US dollar / Turkish lira"),
    ("EURGBP", "EUR", "GBP", "Euro / British pound"),
    ("EURJPY", "EUR", "JPY", "Euro / Japanese yen"),
    ("GBPJPY", "GBP", "JPY", "British pound / Japanese yen"),
    ("EURCHF", "EUR", "CHF", "Euro / Swiss franc"),
    ("EURAUD", "EUR", "AUD", "Euro / Australian dollar"),
    ("GBPAUD", "GBP", "AUD", "British pound / Australian dollar"),
    ("AUDJPY", "AUD", "JPY", "Australian dollar / Japanese yen"),
    ("CHFJPY", "CHF", "JPY", "Swiss franc / Japanese yen"),
    ("CADJPY", "CAD", "JPY", "Canadian dollar / Japanese yen"),
    ("NZDJPY", "NZD", "JPY", "New Zealand dollar / Japanese yen"),
]
BY_SYMBOL = {p[0]: p for p in PAIRS}

YAHOO_HOSTS = ("https://query1.finance.yahoo.com", "https://query2.finance.yahoo.com")
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"

# Yahoo's candle size and how far back for each chart timeframe; 4 hours is built from 1 hour.
YAHOO_TF = {"1m": ("1m", "5d"), "5m": ("5m", "1mo"), "15m": ("15m", "1mo"), "1h": ("60m", "6mo"),
            "4h": ("60m", "1y"), "1d": ("1d", "5y"), "1w": ("1wk", "10y")}
MONDAY_UTC = 4 * 86400                        # 1970-01-05 00:00 UTC, a Monday
QUOTE_SECONDS = 15                            # a quote is reused for this long (paper book, watchlist, chart)
CANDLE_SECONDS = 15
STALE_SECONDS = 30 * 60                       # a last price older than this on a weekday: treat as closed


def pair(symbol: str) -> tuple:
    symbol = (symbol or "").strip().upper().replace("/", "").replace("-", "").replace("=X", "")
    found = BY_SYMBOL.get(symbol)
    if found is None:
        raise ValueError(f"{symbol or 'That symbol'} is not in the currency list. Pick one from the search.")
    return found


def session(now: float) -> dict:
    """Currencies trade from Sunday 22:00 to Friday 22:00 UTC (Monday 03:30 to Saturday 03:30 India time)."""
    at = datetime.fromtimestamp(now, UTC)
    day, hour = at.weekday(), at.hour
    closed = day == 5 or (day == 4 and hour >= 22) or (day == 6 and hour < 22)
    return {"open": not closed,
            "note": "Currencies trade around the clock from Monday 03:30 to Saturday 03:30 India time."
            + (" Closed now for the weekend." if closed else "")}


def _get_json(url: str, params: dict):
    import httpx

    response = httpx.get(url, params=params, timeout=8, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        payload = response.json()
    except ValueError:
        payload = None
    return response.status_code, payload


def _chart(get, yahoo_symbol: str, interval: str, span: str) -> dict:
    errors = []
    for host in YAHOO_HOSTS:
        try:
            status, payload = get(f"{host}/v8/finance/chart/{yahoo_symbol}",
                                  {"interval": interval, "range": span, "includePrePost": "false"})
        except Exception as exc:  # noqa: BLE001 - reported, then the next host
            errors.append(f"{host.split('//')[1]}: {type(exc).__name__}: {str(exc)[:100]}")
            continue
        result = None
        if isinstance(payload, dict):
            chart = payload.get("chart") or {}
            result = (chart.get("result") or [None])[0]
            if result is None and chart.get("error"):
                errors.append(f"{host.split('//')[1]}: {str((chart['error'] or {}).get('description', ''))[:120]}")
                continue
        if status != 200 or not isinstance(result, dict):
            errors.append(f"{host.split('//')[1]}: HTTP {status}" + (" (rate limit)" if status == 429 else ""))
            continue
        return result
    raise MarketDataError("Yahoo Finance did not answer: " + "; ".join(errors), "Yahoo Finance")


def _number(value):
    if value is None:
        return None
    number = float(value)
    return None if number != number else number


class ForexFeed:
    """Candles and last prices of currency pairs from Yahoo Finance, cached briefly so the chart, the watchlist
    and the paper book polling together cost few requests."""

    name = "Yahoo Finance"

    def __init__(self, get=None, now=None):
        self.get = get or _get_json
        self.now = now or time.time
        self._cache: dict = {}
        self._lock = threading.Lock()

    def candles(self, symbol: str, timeframe: str) -> dict:
        check_timeframe(timeframe)
        symbol, base, quote, name = pair(symbol)
        key = ("candles", symbol, timeframe)
        with self._lock:
            cached = self._cache.get(key)
            if cached and self.now() - cached[0] < CANDLE_SECONDS:
                return cached[1]
        interval, span = YAHOO_TF[timeframe]
        result = _chart(self.get, f"{symbol}=X", interval, span)
        stamps = result.get("timestamp") or []
        quotes = ((result.get("indicators") or {}).get("quote") or [{}])[0]
        rows = []
        for i, stamp in enumerate(stamps):
            try:
                o, h, low, c = (_number((quotes.get(k) or [])[i]) for k in ("open", "high", "low", "close"))
            except (IndexError, TypeError, ValueError):
                continue
            if None in (o, h, low, c) or min(o, h, low, c) <= 0:
                continue
            rows.append({"time": int(stamp) + IST_OFFSET, "open": o, "high": max(h, o, c), "low": min(low, o, c),
                         "close": c, "volume": 0.0})
        if timeframe == "4h":
            rows = merge_rows(rows, 14400, IST_OFFSET)
        if not rows:
            raise MarketDataError(f"Yahoo Finance returned no candles for {symbol}.", self.name)
        meta = result.get("meta") or {}
        last = _number(meta.get("regularMarketPrice"))
        if last and timeframe not in ("1d", "1w") and rows[-1]["close"] != last:
            rows[-1]["close"] = last
            rows[-1]["high"], rows[-1]["low"] = max(rows[-1]["high"], last), min(rows[-1]["low"], last)
        out = {"symbol": symbol, "name": f"{name} ({base}/{quote})", "candles": rows[-MAX_BARS:],
               "source": self.name, "quote_currency": quote,
               "notes": ["Currency prices come from Yahoo Finance and are usually a little behind the market. "
                         "Practice (paper) trading only."],
               "session_offset": IST_OFFSET, "session": session(self.now()),
               "live": {"kind": "refetch", "every": CANDLE_SECONDS},
               "seconds": TIMEFRAMES[timeframe]["seconds"],
               "anchor": (MONDAY_UTC + IST_OFFSET) if timeframe == "1w" else IST_OFFSET}
        with self._lock:
            self._cache[key] = (self.now(), out)
        return out

    def _quote(self, symbol: str) -> dict:
        """{price, change_pct, source, time, closed} for any Yahoo currency symbol (without "=X"); raises."""
        now = self.now()
        with self._lock:
            cached = self._cache.get(("quote", symbol))
            if cached and now - cached[0] < QUOTE_SECONDS:
                return cached[1]
        meta = _chart(self.get, f"{symbol}=X", "1d", "5d").get("meta") or {}
        last = _number(meta.get("regularMarketPrice"))
        if not last or last <= 0:
            raise MarketDataError(f"Yahoo Finance sent no price for {symbol}.", self.name)
        previous = _number(meta.get("chartPreviousClose") or meta.get("previousClose"))
        stamp = int(meta.get("regularMarketTime") or 0)
        closed = not session(now)["open"] or (stamp > 0 and now - stamp > STALE_SECONDS)
        out = {"price": last, "change_pct": (last / previous - 1) * 100 if previous else None, "source": self.name,
               "time": stamp or None, "closed": closed}
        with self._lock:
            self._cache[("quote", symbol)] = (now, out)
        return out

    def tickers(self, symbols: list[str]) -> dict:
        """Last price of each pair in the list: {symbol: {price, change_pct, source, time, closed} | {error}}."""
        out = {}
        for raw in dict.fromkeys(symbols):
            symbol = pair(raw)[0]
            try:
                out[symbol] = self._quote(symbol)
            except MarketDataError as exc:
                out[symbol] = {"error": str(exc)}
        return out

    def rates(self, currencies: list[str], account: str = "INR") -> dict:
        """One unit of each currency in ``account`` (rupees): {currency: {"rate": float} | {"error": str}}."""
        out = {}
        for currency in dict.fromkeys(currencies):
            if currency == account:
                out[currency] = {"rate": 1.0}
                continue
            yahoo = "CNYINR" if currency == "CNH" and account == "INR" else f"{currency}{account}"
            try:
                out[currency] = {"rate": self._quote(yahoo)["price"]}
            except MarketDataError as exc:
                try:            # through the US dollar: USDINR / USDXXX
                    out[currency] = {"rate": self._quote(f"USD{account}")["price"] / self._quote(f"USD{currency}")["price"]}
                except MarketDataError:
                    out[currency] = {"error": str(exc)}
        return out
