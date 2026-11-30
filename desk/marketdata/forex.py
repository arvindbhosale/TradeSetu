"""Currency prices and candles for practice (paper) trading, from Yahoo Finance's public chart data.

Practice only: the desk places no real currency orders. Offshore currency trading (MT4/MT5 brokers and the like)
is not legal for residents of India, and Indian currency derivatives need an underlying exposure, so currencies are
offered here to learn on with practice money, never to trade.

No key is needed. Yahoo's currency prices are spot rates from banks and brokers, usually a little behind the
market, and carry no volume. Currencies trade from Monday morning in Asia to Friday evening in New York; outside
that the last price is Friday's, and ``session`` and each quote's ``closed`` say so.

Gold (US dollars an ounce) is here too, for learning only, the same way: practice money, no real gold order.
Free data has no true spot gold price, so two gold charts are offered and each says what it is:

- ``XAUUSD``: COMEX gold futures (Yahoo's ``GC=F``). Long, clean history, but about 10 minutes late, with a
  one-hour pause each day and a closed weekend. Yahoo joins one contract to the next, so the chart can jump on
  the day it moves to the next contract (about every two months); that jump is not a real move. A futures price
  also sits above spot by the cost of carrying gold until the contract ends.
- ``PAXGUSD``: the PAX Gold token on Binance (Coinbase when Binance fails). Each token is one troy ounce of
  London gold; it trades all day, every day and follows spot gold closely, but it is a token, not the metal, and
  it can sit a little above or below spot, most of all at the weekend when the gold market is shut.

The two are never spliced into one chart: they are different prices, and joining them would draw a jump on the
newest candle that never happened. The futures chart says how far apart they are now.
"""
from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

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
# Gold, learning only. Same shape as a pair; the quantity is in troy ounces (one PAXG token is one ounce).
GOLD = [
    ("XAUUSD", "XAU", "USD", "Gold (USD), COMEX futures, about 10 minutes late, not spot"),
    ("PAXGUSD", "PAXG", "USD", "Gold token PAXG (USD), live all week, follows spot gold"),
]
UNITS = {"XAUUSD": "troy ounces", "PAXGUSD": "PAXG tokens (1 token = 1 troy ounce)"}
INSTRUMENTS = GOLD + PAIRS                     # what the Currencies chart offers, gold first
BY_SYMBOL = {p[0]: p for p in INSTRUMENTS}
GOLD_FUTURES = "GC=F"                         # Yahoo's front-month COMEX gold future, contracts joined end to end
PAXG_BINANCE, PAXG_COINBASE = "PAXGUSDT", "PAXG-USD"
PAXG_QUOTE_SECONDS = 3                         # the token is live, so its price is reused only briefly
GAP_WARN_PCT = 1.5                             # futures vs token wider than this is called out as unusual
NEW_YORK = ZoneInfo("America/New_York")
IST = ZoneInfo("Asia/Kolkata")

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


def catalog() -> list[dict]:
    """The Currencies chart's symbol list: gold first, then the currency pairs."""
    return [{"symbol": p[0], "base": p[1], "quote": p[2], "name": p[3], "unit": UNITS.get(p[0])} for p in INSTRUMENTS]


def session(now: float) -> dict:
    """Currencies trade from Sunday 22:00 to Friday 22:00 UTC (Monday 03:30 to Saturday 03:30 India time)."""
    at = datetime.fromtimestamp(now, UTC)
    day, hour = at.weekday(), at.hour
    closed = day == 5 or (day == 4 and hour >= 22) or (day == 6 and hour < 22)
    return {"open": not closed,
            "note": "Currencies trade around the clock from Monday 03:30 to Saturday 03:30 India time."
            + (" Closed now for the weekend." if closed else "")}


def gold_session(now: float) -> dict:
    """COMEX gold futures trade from Sunday 18:00 to Friday 17:00 New York time, with a pause from 17:00 to 18:00
    every weekday evening. The India-time hours shift by an hour when the US changes its clocks. Exchange
    holidays are not listed; a quote that has not moved for half an hour counts as closed (see ``_quote``)."""
    at = datetime.fromtimestamp(now, NEW_YORK)
    day, minutes = at.weekday(), at.hour * 60 + at.minute
    weekend = day == 5 or (day == 4 and minutes >= 17 * 60) or (day == 6 and minutes < 18 * 60)
    pause = not weekend and 17 * 60 <= minutes < 18 * 60
    ist = at.replace(hour=17, minute=0, second=0, microsecond=0).astimezone(IST)
    start, end = ist.strftime("%H:%M"), (ist.replace(hour=(ist.hour + 1) % 24)).strftime("%H:%M")
    note = (f"Gold futures trade from Monday {end} to Saturday {start} India time, with a one-hour pause every day "
            f"from {start} to {end} India time. Prices are about 10 minutes late.")
    if weekend:
        note += " Closed now for the weekend."
    elif pause:
        note += " In the daily pause now."
    return {"open": not (weekend or pause), "note": note}


PAXG_SESSION = {"open": True, "note": "The PAXG gold token trades all day, every day."}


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
    """Candles and last prices of currency pairs and gold, cached briefly so the chart, the watchlist and the paper
    book polling together cost few requests. Currencies and gold futures come from Yahoo Finance; the PAXG gold
    token from ``crypto`` (a ``CryptoFeed``: Binance, then Coinbase)."""

    name = "Yahoo Finance"

    def __init__(self, get=None, now=None, crypto=None):
        from .crypto import CryptoFeed

        self.get = get or _get_json
        self.now = now or time.time
        self.crypto = crypto if crypto is not None else CryptoFeed(get, now)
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
        if symbol == "PAXGUSD":
            out = self._paxg_candles(timeframe)
        else:
            out = self._yahoo_candles(symbol, timeframe)
        out = {"symbol": symbol, "name": name if symbol in UNITS else f"{name} ({base}/{quote})",
               "quote_currency": quote, "unit": UNITS.get(symbol), "session_offset": IST_OFFSET,
               "seconds": TIMEFRAMES[timeframe]["seconds"],
               "anchor": (MONDAY_UTC + IST_OFFSET) if timeframe == "1w" else IST_OFFSET, **out}
        out["candles"] = out["candles"][-MAX_BARS:]
        with self._lock:
            self._cache[key] = (self.now(), out)
        return out

    def _yahoo_candles(self, symbol: str, timeframe: str) -> dict:
        gold = symbol == "XAUUSD"
        interval, span = YAHOO_TF[timeframe]
        result = _chart(self.get, GOLD_FUTURES if gold else f"{symbol}=X", interval, span)
        stamps = result.get("timestamp") or []
        quotes = ((result.get("indicators") or {}).get("quote") or [{}])[0]
        rows = []
        for i, stamp in enumerate(stamps):
            try:
                o, h, low, c = (_number((quotes.get(k) or [])[i]) for k in ("open", "high", "low", "close"))
                volume = _number((quotes.get("volume") or [])[i]) if gold else None
            except (IndexError, TypeError, ValueError):
                continue
            if None in (o, h, low, c) or min(o, h, low, c) <= 0:
                continue
            rows.append({"time": int(stamp) + IST_OFFSET, "open": o, "high": max(h, o, c), "low": min(low, o, c),
                         "close": c, "volume": volume or 0.0})
        if timeframe == "4h":
            rows = merge_rows(rows, 14400, IST_OFFSET)
        if not rows:
            raise MarketDataError(f"Yahoo Finance returned no candles for {symbol}.", self.name)
        meta = result.get("meta") or {}
        last = _number(meta.get("regularMarketPrice"))
        if last and timeframe not in ("1d", "1w") and rows[-1]["close"] != last:
            rows[-1]["close"] = last
            rows[-1]["high"], rows[-1]["low"] = max(rows[-1]["high"], last), min(rows[-1]["low"], last)
        if not gold:
            notes = ["Currency prices come from Yahoo Finance and are usually a little behind the market. "
                     "Practice (paper) trading only."]
            return {"candles": rows, "source": self.name, "notes": notes, "session": session(self.now()),
                    "live": {"kind": "refetch", "every": CANDLE_SECONDS}}
        notes = ["Gold futures (COMEX, Yahoo GC=F), about 10 minutes late. Not spot gold: a futures price sits above "
                 "spot by the cost of carrying gold to the contract's end. For learning only, practice money.",
                 "Yahoo joins one contract to the next, so the chart can jump on the day it moves to the next "
                 "contract (about every two months). That jump is not a real move."]
        gap = self.gold_gap(last or rows[-1]["close"])
        if gap:
            notes.append(gap)
        return {"candles": rows, "source": "Yahoo Finance (COMEX futures)", "notes": notes,
                "session": gold_session(self.now()), "live": {"kind": "refetch", "every": CANDLE_SECONDS}}

    def _paxg_candles(self, timeframe: str) -> dict:
        from .crypto import BINANCE_WS, COINBASE_WS

        notes = ["PAX Gold token (PAXG): each token is one troy ounce of London gold. It trades all day, every day "
                 "and follows spot gold closely, but it is a token, not the metal, and can sit a little above or "
                 "below spot, most of all at the weekend. Priced in USDT, shown as US dollars (they differ by well "
                 "under 1%). For learning only, practice money."]
        try:
            rows = self.crypto.binance.candles(PAXG_BINANCE, timeframe)
            return {"candles": rows, "source": "Binance", "notes": notes, "session": PAXG_SESSION,
                    "live": {"kind": "binance", "url": f"{BINANCE_WS}/{PAXG_BINANCE.lower()}@kline_{timeframe}"}}
        except MarketDataError as exc:
            try:
                rows = self.crypto.coinbase.candles(PAXG_COINBASE, timeframe)
            except MarketDataError as exc2:
                raise MarketDataError(f"{exc} Fallback failed too. {exc2}", "Coinbase") from exc2
            notes.append(f"{exc} Showing Coinbase {PAXG_COINBASE} prices instead.")
            return {"candles": rows, "source": "Coinbase", "notes": notes, "session": PAXG_SESSION,
                    "live": {"kind": "coinbase", "url": COINBASE_WS, "product": PAXG_COINBASE}}

    def gold_gap(self, futures: float) -> str | None:
        """A line saying how far the futures price is from the PAXG token now, or None when PAXG has no price."""
        try:
            token = self._price("PAXGUSD")["price"]
        except MarketDataError:
            return None
        pct = (futures / token - 1) * 100
        line = (f"Now: futures {futures:,.2f}, PAXG token {token:,.2f}, so futures are {abs(pct):.2f}% "
                f"{'above' if pct >= 0 else 'below'} the token (the futures price is also about 10 minutes older).")
        if abs(pct) > GAP_WARN_PCT:
            line += " That gap is wider than usual; one of the two prices may be stale or the market closed."
        return line

    def _quote(self, symbol: str, yahoo: str | None = None, gold: bool = False) -> dict:
        """{price, change_pct, source, time, closed} for a Yahoo symbol (a currency pair without "=X" by default);
        raises ``MarketDataError``."""
        now = self.now()
        yahoo = yahoo or f"{symbol}=X"
        with self._lock:
            cached = self._cache.get(("quote", yahoo))
            if cached and now - cached[0] < QUOTE_SECONDS:
                return cached[1]
        meta = _chart(self.get, yahoo, "1d", "5d").get("meta") or {}
        last = _number(meta.get("regularMarketPrice"))
        if not last or last <= 0:
            raise MarketDataError(f"Yahoo Finance sent no price for {symbol}.", self.name)
        previous = _number(meta.get("chartPreviousClose") or meta.get("previousClose"))
        stamp = int(meta.get("regularMarketTime") or 0)
        market = gold_session(now) if gold else session(now)
        closed = not market["open"] or (stamp > 0 and now - stamp > STALE_SECONDS)
        out = {"price": last, "change_pct": (last / previous - 1) * 100 if previous else None, "source": self.name,
               "time": stamp or None, "closed": closed}
        with self._lock:
            self._cache[("quote", yahoo)] = (now, out)
        return out

    def _paxg_quote(self) -> dict:
        from .crypto import _ticker_coinbase, _tickers_binance

        now = self.now()
        with self._lock:
            cached = self._cache.get(("quote", PAXG_BINANCE))
            if cached and now - cached[0] < PAXG_QUOTE_SECONDS:
                return cached[1]
        try:
            got = _tickers_binance(self.crypto.binance.get, [PAXG_BINANCE]).get(PAXG_BINANCE) or {}
            if "price" not in got:
                raise MarketDataError(got.get("error") or "Binance sent no PAXG price.", "Binance")
        except MarketDataError as exc:
            try:
                got = _ticker_coinbase(self.crypto.coinbase.get, PAXG_COINBASE)
            except MarketDataError as exc2:
                raise MarketDataError(f"{exc} {exc2}", "Coinbase") from exc2
        out = {**got, "time": int(now), "closed": False}
        with self._lock:
            self._cache[("quote", PAXG_BINANCE)] = (now, out)
        return out

    def _price(self, symbol: str) -> dict:
        if symbol == "PAXGUSD":
            return self._paxg_quote()
        if symbol == "XAUUSD":
            return self._quote(symbol, GOLD_FUTURES, gold=True)
        return self._quote(symbol)

    def tickers(self, symbols: list[str]) -> dict:
        """Last price of each pair (or gold) in the list: {symbol: {price, change_pct, source, time, closed} | {error}}."""
        out = {}
        for raw in dict.fromkeys(symbols):
            symbol = pair(raw)[0]
            try:
                out[symbol] = self._price(symbol)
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
