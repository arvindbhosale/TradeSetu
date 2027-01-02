"""The desk's local HTTP API and the page it serves.

Bound to 127.0.0.1 only. Every /api call must carry the session token the page
was served with, and name a local Host: a web page open in the same browser
cannot read the token, so it cannot place an order through this server, and a
DNS-rebinding page fails the Host check.
"""

from __future__ import annotations

import contextlib
import functools
import hmac
import html
import json
import logging
import math
import os
import random
import re
import secrets
import time
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

import tradingagents
from tradingagents.dataflows.config import set_config
from tradingagents.dataflows.date_window import get_current_date
from tradingagents.dataflows.symbols import kite_instrument, normalize_symbol, safe_ticker_component
from tradingagents.llm_clients.api_key_env import PROVIDER_API_KEY_ENV
from tradingagents.portfolio import PortfolioContext, Position

from . import (
    APP_NAME,
    __version__,
    backup as backup_module,
    charts,
    custom as custom_module,
    data,
    deltaoptions,
    deltatrade,
    entryfilter,
    indicators,
    jobs as jobs_module,
    legplay,
    margin as zerodha_margin,
    market,
    mcx,
    replay as replay_module,
    results,
    risk,
    ruleplan as ruleplan_module,
    scalein,
    scaleout,
    simlog,
    simstrategies,
)
from .algo import AlgoEngine, AlgoError, arm_phrase
from .algopnl import AlgoPnl
from .algoratios import AlgoRatios
from .auth import (
    COOKIE,
    REMEMBER_COOKIE,
    REMEMBER_DAYS,
    SESSION_SECONDS,
    Auth,
    RememberedDevices,
    device_name,
)
from .automation import Automation, AutomationError, instrument_of, order_from, split_symbol
from .backtest import BacktestParams, run_strategy
from .broker import Desk, OrderRejected
from .brokers import BROKERS, Switch, catalog as broker_catalog, rest_broker_entry
from .chainhistory import (
    DEFAULT_UNDERLYINGS as HISTORY_DEFAULT,
    INDEX_OPTIONS as HISTORY_UNDERLYINGS,
    ChainHistory,
    Recorder,
)
from .chartorders import ChartOrders
from .chartstore import ChartStore
from .cryptopaper import CryptoPaper
from .custom import OPS as RULE_OPS, TIME_OPS as RULE_TIME_OPS, CustomStrategies
from .delta import DeltaClient, DeltaError
from .deltaalgo import DeltaAlgos
from .deltapaper import DeltaPaper
from .disclaimer import Disclaimer
from .emaretest import EmaRetestWatch
from .features import SETTING_KEYS as FEATURE_KEYS, Features, connect as connect_features
from .financials import Financials, peer_rows
from .fno import BSE_INDICES, Derivatives, exchange_of
from .fnoalgo import FnoAlgoEngine, arm_phrase as fno_arm_phrase
from .forexpaper import ForexPaper
from .fundamentals import LABELS as FUNDAMENTAL_LABELS, Fundamentals
from .indexflow import IndexFlow, Weights, workbook as indexflow_workbook
from .indices import Indices
from .kite import KiteError, KiteMCP
from .kiteconnect import kite_entry, request_token_from
from .kitereminder import KiteReminder
from .liqmap import LiquidationMap
from .livefeed import KiteStream
from .marketdata import (
    TIMEFRAMES as CHART_TIMEFRAMES,
    MarketDataError,
    broker as md_broker,
    rows_from_frame as md_rows,
    weekly as md_weekly,
)
from .marketdata.crypto import CryptoFeed, catalog as crypto_catalog, tickers as crypto_tickers
from .marketdata.csvfeed import Imports as ChartImports
from .marketdata.deltafeed import DeltaFeed
from .marketdata.forex import BY_SYMBOL as FX_SYMBOLS, ForexFeed, catalog as fx_catalog
from .markettools import MarketTools, finite
from .notify import TelegramLink
from .nse import NseClient, exchange_proxy as nse_proxy
from .oimap import OIMap
from .openpeaks import OpenPeaks
from .optimiser import OBJECTIVES, optimise
from .orderflow import OrderFlow
from .orderwins import OrderWins
from .overnightbuy import OvernightBuy
from .passkeys import PasskeyError, Passkeys, relying_party
from .prevday import PrevDayWatch
from .rulewatch import RulesWatch
from .scalper import Scalper
from .scanner import Scanner
from .scripthost import EXAMPLE as SCRIPT_EXAMPLE, ScriptError, ScriptHost
from .sectors import Sectors
from .settings import Settings, home
from .setups import SetupStore
from .simulator import SimHistory, SimStore, Simulator
from .spanmargin import default_margin_pct
from .stockinfo import stock_view
from .structwatch import StructureWatch
from .supervisor import Supervisor
from .telegramcontrol import TelegramControl
from .ticker import Ticker
from .tradenotes import MISTAKES, TradeNotes

logger = logging.getLogger(__name__)

# Every plain ``def`` route runs on one shared pool of worker threads. Starlette's default is 40. In market hours
# the pages, phone app, charts and algos keep many of those threads waiting on Kite, NSE, BSE or Yahoo (up to a
# minute each), and once all 40 wait, every other request queues behind them: the container health check then
# times out, Docker marks the desk unhealthy and the panel's Traefik drops it, which the browser shows as
# "404 page not found". Waiting threads cost little memory, so give them room.
WORKER_THREADS = 200
SLOW_REQUEST_SECONDS = 15.0       # log any request slower than this, with how many worker threads were busy


def worker_threads_busy() -> tuple[int, int]:
    import anyio.to_thread
    limiter = anyio.to_thread.current_default_thread_limiter()
    return int(limiter.borrowed_tokens), int(limiter.total_tokens)


@contextlib.asynccontextmanager
async def _lifespan(_app):
    import anyio.to_thread
    anyio.to_thread.current_default_thread_limiter().total_tokens = WORKER_THREADS
    yield
STATIC = Path(__file__).parent / "static"
MAX_GRID_CELLS = 60
XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
HANDOFF_SECONDS = 300            # a phone download link lasts five minutes
HANDOFF_MAX_BYTES = 25 * 1024 * 1024
HANDOFF_MAX_FILES = 20


def create_app(settings: Settings | None = None, kite: KiteMCP | None = None,
               desk: Desk | None = None, token: str | None = None, fetch=None,
               auth: Auth | None = None, allowed_hosts: list[str] | None = None,
               kite_proxy: str | None = None) -> FastAPI:
    """Build the app. ``fetch`` replaces the Yahoo price download (tests).

    Two ways to run it. On a desktop (``auth`` None) it answers only local
    Hosts and trusts the token baked into the page it serves. Hosted (``auth``
    given) it serves a sign-in page and trusts a session cookie plus a CSRF
    header; ``allowed_hosts`` then limits the Host names it answers to, and
    ``kite_proxy`` is the internal kite-mcp-server whose login pages it relays.
    """
    settings = settings or Settings()
    settings.export_keys()
    set_config({"default_exchange": settings.get("default_exchange")})
    kite = kite or Switch()
    if isinstance(kite, Switch):
        kite.use(settings.get("broker"))
    desk = desk or Desk(settings, kite, price_lookup=lambda symbol: data.last_close(symbol, fetch=fetch))
    token = token or secrets.token_urlsafe(32)
    runner = jobs_module.Jobs()
    scan_runner = jobs_module.Jobs("desk-scan")      # long CPU work of its own, so it never queues an agent run
    notes = TradeNotes(desk.ledger.path.parent / "trade_notes.json", now=desk._now)
    library = CustomStrategies()
    algos = AlgoEngine(desk, fetch=fetch, library=library)
    peaks = OpenPeaks(desk, desk.ledger.path.parent / "open_peaks.json", now=desk._now)
    algos.extra_ticks.append(peaks.tick)
    features = Features(settings, desk.notifier)         # Settings → Features: what runs and what does not
    algos.extra_ticks.append(features.tick)
    algos.gate, algos.runs = features.gate("stalgo"), lambda: features.runs("stalgo")
    scanner = Scanner(desk, fetch=fetch)
    algos.extra_ticks.append(features.job("scanner", scanner.tick))
    sectors = Sectors(kite, fetch=fetch, settings=settings)
    derivatives = Derivatives(kite)
    desk.contract_lookup = derivatives.contract
    fundamentals = Fundamentals(fetch=(lambda symbol: {}) if fetch is not None else None)
    offline_json = (lambda url, params: (_ for _ in ()).throw(OSError("offline"))) if fetch is not None else None
    indices = Indices(sectors, fundamentals, kite, fetch=fetch,
                      download=(lambda url: (_ for _ in ()).throw(OSError("offline"))) if fetch is not None else None,
                      get_json=offline_json)
    financials = Financials(NseClient(get_json=offline_json, download=lambda url: (_ for _ in ()).throw(OSError("offline")))
                            if fetch is not None else None)
    tools = MarketTools(sectors, indices, fundamentals, fetch=fetch, get_json=offline_json,
                        download=(lambda url: (_ for _ in ()).throw(OSError("offline"))) if fetch is not None else None,
                        results=financials.results, nse=financials.client)
    ticker = Ticker(indices, lambda: settings.get("ticker_indices"),
                    board_on=lambda: features.runs("board", "tools"))
    sectors.extra = []                      # filled from index lists so contributor prices stay warm
    first_oi: dict = {"day": None, "values": {}}
    algos.extra_ticks.append(derivatives.tick)

    def option_settlement_spot(underlying: str, expiry: str):
        import pandas as pd

        from . import options as opt
        with contextlib.suppress(Exception):
            if kite.connected:
                frame = data.kite_bars(kite, opt.SPOT[underlying], "1d", market.now_ist(), raw=True)
                day = frame[frame.index.normalize() == pd.Timestamp(expiry)]
                if len(day):
                    return float(day["Close"].iloc[-1])
        with contextlib.suppress(Exception):
            if underlying in opt.YAHOO_SPOT:
                frame = data.history(opt.YAHOO_SPOT[underlying], fetch=fetch)
                day = frame[frame.index.normalize() == pd.Timestamp(expiry)]
                if len(day):
                    return float(day["Close"].iloc[-1])
        return None

    def settle_paper_options():
        desk.settle_paper_options(option_settlement_spot)

    algos.extra_ticks.append(settle_paper_options)
    fno_algos = FnoAlgoEngine(desk, derivatives, fetch=fetch, library=library)
    algos.extra_ticks.append(features.job("foalgo", fno_algos.tick))
    fno_algos.gate = features.gate("foalgo")
    algo_pnl = AlgoPnl(desk.ledger.path.parent / "algo_pnl.db", now=desk._now)     # each algo trade's P&L by the minute
    fno_algos.pnl_log = algo_pnl
    algo_ratios = AlgoRatios(algo_pnl, desk.ledger, settings, now=desk._now)      # their Sharpe and Calmar, beside the backtest's
    peaks.samplers += [fno_algos.track_stopped,
                       lambda mode, price_of: algo_pnl.sample_stocks(algos.list(), desk.ledger, mode, price_of)]
    chain_history = ChainHistory(desk.ledger.path.parent / "option_history.db",
                                 client=NseClient(get_json=offline_json, download=lambda url: (_ for _ in ()).throw(OSError("offline")))
                                 if fetch is not None else None, now=lambda: market.now_ist().replace(tzinfo=None))
    chain_recorder = Recorder(chain_history, kite, derivatives, settings)    # own thread: started by desk.app
    sim_history = SimHistory(desk.ledger.path.parent / "sim_history.db",
                             opener=(lambda url: (_ for _ in ()).throw(OSError("offline"))) if fetch is not None else None,
                             now=lambda: market.now_ist().replace(tzinfo=None))
    option_setups = SetupStore(desk.ledger.path.parent / "option-setups.json")
    sim_saved = SimStore(desk.ledger.path.parent / "simulations.json")
    sim_tests = simlog.SimTests(desk.ledger.path.parent / "sim_backtests.json")
    simulator = Simulator(sim_history, chain_history, kite, derivatives,
                          spot_source=lambda und, day: _sim_spot(kite, fetch, und, day),
                          vix=lambda day: _sim_vix(fetch, day), holidays=lambda: frozenset(market.HOLIDAYS),
                          now=lambda: pd_now_ist())
    app_oi_map = OIMap(kite, derivatives, chain_history)
    app_liq_map = LiquidationMap(get=offline_json)
    algos.extra_live.append(fno_algos.live_names)
    delta_algos = DeltaAlgos(settings, library, notifier=desk.notifier, path=desk.ledger.path.parent / "delta_algos.json")
    delta_algos.pnl_log = algo_pnl
    algos.extra_ticks.append(features.job("crypto", delta_algos.tick))
    delta_algos.gate = features.gate("crypto")
    delta_feed = DeltaFeed(lambda: app.state.delta_public)       # Delta's real market, no key: charts, backtests
    algos.extra_ticks.append(desk.close_paper_mcx)
    chart_orders = ChartOrders(desk, desk.ledger.path.parent / "chart_orders.json", derivatives)
    algos.extra_ticks.append(chart_orders.tick)
    algos.extra_live.append(lambda: [f"chart order {i['tradingsymbol']}" for i in chart_orders.view()["items"]
                                     if i["mode"] == "live" and i["state"] in ("armed", "waiting", "protected")])
    # Kite's live price stream: one WebSocket for every screen and for the desk's own price checks.
    stream = KiteStream(kite)
    desk.live_price = stream.price
    scalper = Scalper(desk, derivatives, stream, path=desk.ledger.path.parent / "scalper.json")
    scalper.gate = features.gate("scalper")
    desk.algo_claims = lambda instrument, source, mode: (fno_algos.claimed(instrument, source, mode)
                                                         + scalper.claimed(instrument, source, mode))
    index_contract = desk.contract_lookup
    desk.contract_lookup = lambda exchange, symbol: index_contract(exchange, symbol) or scalper.contract(exchange, symbol)
    algos.extra_live.append(lambda: [f"Pro Scalper {p['tradingsymbol']}" for p in scalper.state["positions"]
                                     if p["mode"] == "live"])
    chart_orders.attach_stream(stream)

    def nifty_5m(instrument: str, start: str, end: str):
        """5-minute index candles for Previous Day Breakout: Kite first (today's included), else Yahoo."""
        if kite.connected:
            with contextlib.suppress(KiteError, data.NoData):
                frame = _kite_range_raw(kite, instrument, "5m", start, end)
                if len(frame):
                    return frame
        return data.bars_for("^NSEI", "5m", start, end, fetch=fetch)

    prevday_watch = PrevDayWatch(scalper, nifty_5m, path=desk.ledger.path.parent / "prevday.json")
    algos.extra_ticks.append(features.job("scalper", prevday_watch.tick))

    def index_candles(instrument: str, interval: str, start: str, end: str):
        """Index candles for EMA Retest: Kite first (today's included), else Yahoo."""
        from .options import SPOT, YAHOO_SPOT
        if kite.connected:
            with contextlib.suppress(KiteError, data.NoData):
                frame = _kite_range_raw(kite, instrument, interval, start, end)
                if len(frame):
                    return frame
        name = next((k for k, v in SPOT.items() if v == instrument), "")
        if name not in YAHOO_SPOT:
            raise ValueError(f"No candles for {instrument}: log in to Kite.")
        return data.bars_for(YAHOO_SPOT[name], interval, start, end, fetch=fetch)

    emaretest_watch = EmaRetestWatch(scalper, index_candles, path=desk.ledger.path.parent / "emaretest.json")
    algos.extra_ticks.append(features.job("scalper", emaretest_watch.tick))
    rules_watch = RulesWatch(scalper, index_candles, library, path=desk.ledger.path.parent / "rulewatch.json")
    algos.extra_ticks.append(features.job("scalper", rules_watch.tick))

    def vix_closes():
        """India VIX daily closes (date, close), oldest first: Kite first, else Yahoo."""
        today = market.now_ist().date()
        start, end = (today - timedelta(days=14)).isoformat(), today.isoformat()
        frame = None
        if kite.connected:
            with contextlib.suppress(KiteError, data.NoData):
                frame = _kite_range_raw(kite, "NSE:INDIA VIX", "1d", start, end)
        if frame is None or not len(frame):
            frame = data.bars_for("^INDIAVIX", "1d", start, end, fetch=fetch)
        return [(stamp.date(), float(close)) for stamp, close in frame["Close"].dropna().items()]

    overnight_buy = OvernightBuy(scalper, vix_closes, path=desk.ledger.path.parent / "overnightbuy.json")
    overnight_buy.gate = features.gate("overnight")
    desk.algo_claims = lambda instrument, source, mode: (fno_algos.claimed(instrument, source, mode)
                                                         + scalper.claimed(instrument, source, mode)
                                                         + overnight_buy.claimed(instrument, source, mode))
    # Order flow (estimate): records the futures in its list from the stream while the market is open.
    order_flow = OrderFlow(stream, derivatives, desk.ledger.path.parent / "orderflow")
    algos.extra_ticks.append(features.job("oflow", order_flow.tick))
    # Index stocks flow: records every Nifty 50 / Sensex stock, the index and its future while the market is open.
    index_weights = Weights(desk.ledger.path.parent / "indexflow" / "weights.json",
                            nse=financials.client if fetch is None else None,
                            bse_members=lambda: [r["symbol"] for r in indices.constituents("bsesensex")])
    index_flow = IndexFlow(stream, index_weights, order_flow.contract, desk.ledger.path.parent / "indexflow")
    algos.extra_ticks.append(features.job("iflow", index_flow.tick))

    def supervisor_ask(prompt: str) -> str:
        from tradingagents.llm_clients import create_tier_client

        reply = create_tier_client({**settings.agent_config(), "llm_max_retries": 1, "max_tokens": 1000},
                                   "quick").get_llm().invoke(prompt)
        content = reply.content
        if isinstance(content, list):          # providers that answer in blocks
            content = "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
        return str(content)

    supervisor = Supervisor(desk, algos, fno_algos, ask=supervisor_ask, llm_problem=lambda: llm_ready())
    algos.extra_ticks.append(features.job("sup", supervisor.tick))
    hosted = auth is not None
    passkeys = Passkeys(home() / "passkeys.json", auth.username) if hosted else None
    remembered = RememberedDevices(home() / "remembered-devices.json", auth._hash,
                                   on_event=lambda title, body: desk.notifier.notify(title, body, "warn")) \
        if hosted else None
    telegram_link = TelegramLink()

    def public_base() -> str:
        return (os.environ.get("DESK_PUBLIC_URL") or "").strip().rstrip("/") or reminder.link_base()

    reminder = KiteReminder(settings, kite, desk.notifier, nse=financials.client,
                            link=lambda: (public_base() + "/broker/login") if public_base() else "")
    algos.extra_ticks.append(reminder.tick)
    # Telegram control: positions, P&L, Close / Close all, Stoploss to cost and order presets from the bot chat.
    telegram_control = TelegramControl(settings, desk, algos=algos, fno_algos=fno_algos, scalper=scalper,
                                       chart_orders=chart_orders, link=telegram_link,
                                       path=desk.ledger.path.parent / "telegram-control.json",
                                       login_link=lambda: (public_base() + "/broker/login") if public_base() else "",
                                       is_trading_day=reminder.is_trading_day)
    telegram_link.busy = telegram_control.polling
    algos.extra_ticks.append(features.job("tg", telegram_control.tick))

    def order_revenue(symbol: str) -> float | None:
        """Yearly revenue in ₹ crore when the desk has it (fetched in the background otherwise)."""
        if not symbol:
            return None
        if not fundamentals.fresh(symbol):
            fundamentals.queue([symbol])
        revenue = (fundamentals.get(symbol) or {}).get("revenue")
        return round(float(revenue) / 1e7, 2) if revenue else None

    def order_ask(prompt: str) -> str:
        if not settings.get("order_scan_ai"):
            raise RuntimeError("AI reading of order filings is off in Settings")
        from tradingagents.llm_clients import create_tier_client

        reply = create_tier_client({**settings.agent_config(), "llm_max_retries": 1, "max_tokens": 400},
                                   "quick").get_llm().invoke(prompt)
        content = reply.content
        if isinstance(content, list):
            content = "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
        return str(content)

    order_wins = OrderWins(settings, desk.notifier, nse=financials.client,
                           bse_json=offline_json, download=(lambda url: (_ for _ in ()).throw(OSError("offline")))
                           if fetch is not None else None,
                           ask=order_ask, llm_problem=lambda: (llm_ready() or (None if settings.get("order_scan_ai")
                                                                               else "AI reading is off")),
                           revenue=order_revenue, is_trading_day=reminder.is_trading_day)
    algos.extra_ticks.append(features.job("wins", order_wins.tick))
    structure_watch = StructureWatch(kite, desk.notifier, fetch=fetch, is_trading_day=reminder.is_trading_day)
    algos.extra_ticks.append(features.job("struct", structure_watch.tick))
    local_hosts = ("127.0.0.1", "localhost", "::1", "testserver")
    allowed = {h.strip().lower() for h in (allowed_hosts or []) if h.strip()}

    app = FastAPI(title=APP_NAME, docs_url=None, redoc_url=None, openapi_url=None, lifespan=_lifespan)
    app.state.token, app.state.settings, app.state.kite, app.state.desk = token, settings, kite, desk
    app.state.chain_history, app.state.chain_recorder = chain_history, chain_recorder
    app.state.algos, app.state.auth, app.state.scanner = algos, auth, scanner
    app.state.sectors, app.state.indices, app.state.fundamentals = sectors, indices, fundamentals
    app.state.ticker = ticker
    app.state.derivatives = derivatives
    app.state.oi_map = app_oi_map
    app.state.sim_history, app.state.simulator = sim_history, simulator
    app.state.liq_map = app_liq_map
    app.state.order_flow = order_flow
    app.state.index_flow = index_flow
    app.state.tools = tools
    app.state.financials = financials
    app.state.fno_algos = fno_algos
    app.state.delta_algos = delta_algos
    app.state.delta_feed = delta_feed
    app.state.delta_public = DeltaClient()
    # Delta paper trading from the chart: Delta's public mark prices, rupees at the Settings rate.
    app.state.dpaper = DeltaPaper(home() / "delta_paper.json", lambda: app.state.delta_public, delta_algos.rate)
    app.state.dopaper = deltaoptions.DeltaOptionsPaper(home() / "delta_options_paper.json",
                                                      lambda: app.state.delta_public, delta_algos.rate)
    app.state.supervisor = supervisor
    app.state.reminder, app.state.remembered = reminder, remembered
    app.state.telegram_control = telegram_control
    # Orders from outside (API keys, webhooks, Python scripts) and approval before they go: desk/automation.py.
    automation = Automation(desk, home())
    automation.on_waiting.append(lambda item, text: features.runs("tg") and telegram_control.ask_approval(
        text, item["id"], 60 * int(automation.cfg["approval_minutes"]),
        lambda approve: automation.decide(item["id"], approve, by="Telegram")))
    app.state.self_url = ""                  # set by desk.app once it knows its port; scripts call back on it
    script_host = ScriptHost(home() / "scripts", automation, base_url=lambda: app.state.self_url,
                             allowed=not hosted or os.environ.get("DESK_ALLOW_SCRIPTS", "").strip() == "1",
                             now=desk._now, notify=lambda title, body, level: desk.notifier.notify(title, body, level))
    algos.extra_ticks.append(features.job("auto", script_host.tick))
    app.state.automation, app.state.script_host = automation, script_host
    app.state.order_wins = order_wins
    app.state.stream, app.state.scalper = stream, scalper
    app.state.overnight_buy = overnight_buy
    app.state.features = features
    connect_features(features, algos=algos, fno_algos=fno_algos, delta_algos=delta_algos, scanner=scanner, scalper=scalper,
                     overnight_buy=overnight_buy, chart_orders=chart_orders, order_flow=order_flow, index_flow=index_flow,
                     script_host=script_host, automation=automation,
                     books={"crypto": lambda: [app.state.cpaper, app.state.dpaper, app.state.dopaper],
                            "cur": lambda: [app.state.fxpaper]})
    features.engine("rec", chain_recorder, "trading")
    features.engine("scalper", scalper, "trading")
    features.engine("overnight", overnight_buy, "trading")
    features.engine("tg", telegram_control, "trading")
    features.engine(("board", "tools"), sectors, "data")
    app.state.structure_watch = structure_watch

    def _secure(request: Request) -> bool:
        return request.headers.get("x-forwarded-proto", request.url.scheme) == "https"

    def _set_device_cookie(response, request: Request, value: str) -> None:
        # Lax, not Strict: the link in the morning Telegram reminder is a visit from another site, and a Strict
        # cookie would not come with it. The device cookie only ever buys a new session on a page load; every
        # /api call still needs the session's own request token.
        response.set_cookie(REMEMBER_COOKIE, value, max_age=REMEMBER_DAYS * 86400, httponly=True, samesite="lax",
                            secure=_secure(request), path="/")

    # After a restore the desk only shows its data until the user starts it: the old desk may still be trading.
    held = {"on": backup_module.hold() is not None}

    def allowed_on_hold(method: str, path: str) -> bool:
        if path.startswith(("/broker/", "/kite/", "/hook/", "/api/v1/")):
            return False                         # broker sign-ins, webhooks and API programs
        return method in ("GET", "HEAD") or path.startswith((
            "/api/backup", "/api/restore", "/api/login", "/api/logout", "/api/passkey", "/api/2fa", "/api/devices",
            "/api/disclaimer", "/api/settings", "/api/download/handoff"))

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]").lower()
        path = request.url.path
        if path == "/healthz":
            return await call_next(request)      # the container health check, by IP
        if (not hosted and host not in local_hosts) or (hosted and allowed and host not in allowed
                                                        and host not in local_hosts):
            return JSONResponse({"error": "forbidden host"}, status_code=403)
        if path.startswith(("/api/v1/", "/hook/")):
            if held["on"]:
                return JSONResponse({"error": backup_module.ON_HOLD, "on_hold": True}, status_code=423)
            # Programs, not browsers: an API key (scripts, Amibroker, Excel) or a webhook's secret URL
            # (TradingView, ChartInk). No session, no page token; desk/automation.py checks each.
            if path.startswith("/api/v1/"):
                sent = request.headers.get("x-api-key", "")
                bearer = request.headers.get("authorization", "")
                if not sent and bearer.lower().startswith("bearer "):
                    sent = bearer[7:]
                caller = automation.caller(sent)
                if caller is None:
                    return JSONResponse({"error": "Missing or unknown API key (send it as the X-API-Key header)."},
                                        status_code=401)
                request.state.api_caller = caller
            if off := features.refuse_request(request.method, path):
                return JSONResponse({"error": off, "feature_off": True}, status_code=409)
            response = await call_next(request)
            response.headers["Cache-Control"] = "no-store"
            response.headers["X-Content-Type-Options"] = "nosniff"
            return response
        device_cookie = None                     # a new device cookie to send back ("" to clear it)
        if hosted:
            session = auth.session(request.cookies.get(COOKIE))
            if not session and request.method == "GET" and REMEMBER_COOKIE in request.cookies \
                    and path != "/sw.js" and not path.startswith(("/api/", "/static/", "/kite/")):
                # "Keep me signed in on this device": a page load from a remembered browser gets a new session.
                used = remembered.use(request.cookies.get(REMEMBER_COOKIE), request.headers.get("user-agent", ""),
                                      request.client.host if request.client else "unknown")
                if used:
                    session, device_cookie = auth.remembered_session(), used[1] or None
                    request.state.new_session = session
                else:
                    device_cookie = ""
            request.state.session = session
            # /broker/callback: a broker's sign-in page redirecting back. No session cookie comes with a
            # cross-site redirect; the one-time OAuth state it must carry is the check instead.
            # /dl/<token>: a file handed to the phone's own browser to save (the app's WebView cannot); the
            # long random token, made by a signed-in request a few minutes ago, is the check.
            public = path in ("/login", "/api/login", "/api/passkey/options", "/api/passkey/login", "/sw.js",
                              "/broker/callback") \
                or path.startswith(("/static/", "/kite/", "/dl/"))
            if not session and not public:
                if path.startswith("/api/"):
                    return JSONResponse({"error": "Sign in again.", "signed_out": True}, status_code=401)
                # The reminder's link: sign in, then carry on to the Kite login.
                after = "/login?next=/broker/login" if path == "/broker/login" else "/login"
                redirect = RedirectResponse(after, status_code=303)
                if device_cookie == "":
                    redirect.delete_cookie(REMEMBER_COOKIE, path="/")
                return redirect
            if session and path.startswith("/api/") and not public and not hmac.compare_digest(
                    request.headers.get("x-desk-token", ""), session["csrf"]):
                return JSONResponse({"error": "missing or wrong request token"}, status_code=403)
        elif path.startswith("/api/"):
            sent = request.headers.get("x-desk-token", "")
            if not hmac.compare_digest(sent, token):
                return JSONResponse({"error": "missing or wrong session token"}, status_code=401)
        if held["on"] and not allowed_on_hold(request.method, path):
            return JSONResponse({"error": backup_module.ON_HOLD, "on_hold": True}, status_code=423)
        if path.startswith("/api/") and (off := features.refuse_request(request.method, path)):
            return JSONResponse({"error": off, "feature_off": True}, status_code=409)
        started = time.monotonic()
        response = await call_next(request)
        took = time.monotonic() - started
        if took >= SLOW_REQUEST_SECONDS:
            busy, total = worker_threads_busy()
            logger.warning("slow request: %s %s took %.1fs (worker threads busy %d/%d)",
                           request.method, path, took, busy, total)
        fresh = getattr(request.state, "new_session", None) if hosted else None
        if fresh:
            response.set_cookie(COOKIE, fresh["id"], max_age=SESSION_SECONDS, httponly=True, samesite="strict",
                                secure=_secure(request), path="/")
        if device_cookie:
            _set_device_cookie(response, request, device_cookie)
        elif device_cookie == "":
            response.delete_cookie(REMEMBER_COOKIE, path="/")
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if hosted and request.headers.get("x-forwarded-proto", request.url.scheme) == "https":
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        if path.startswith("/kite/"):
            return response                       # Zerodha's own pages carry their own policy
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "connect-src 'self' wss://data-stream.binance.vision wss://ws-feed.exchange.coinbase.com wss://socket.india.delta.exchange; manifest-src 'self'; worker-src 'self'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'none'")
        return response

    @app.exception_handler(OrderRejected)
    async def rejected(_, exc: OrderRejected):
        return JSONResponse({"error": str(exc), "errors": exc.reasons}, status_code=422)

    @app.exception_handler(KiteError)
    async def kite_failed(_, exc: KiteError):
        return JSONResponse({"error": str(exc), "needs_login": exc.needs_login}, status_code=502)

    @app.exception_handler(MarketDataError)
    async def market_data_failed(_, exc: MarketDataError):
        return JSONResponse({"error": str(exc), "provider": exc.provider, "needs_login": exc.needs_login},
                            status_code=502)

    @app.exception_handler(data.NoData)
    async def no_data(_, exc: data.NoData):
        return JSONResponse({"error": str(exc)}, status_code=404)

    @app.exception_handler(AlgoError)
    async def algo_failed(_, exc: AlgoError):
        return JSONResponse({"error": str(exc)}, status_code=400)

    @app.exception_handler(ValueError)
    async def bad_value(_, exc: ValueError):
        return JSONResponse({"error": str(exc)}, status_code=400)

    def body_of(payload) -> dict:
        if not isinstance(payload, dict):
            raise ValueError("the request body must be a JSON object")
        return payload

    def symbol_of(raw) -> str:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("Enter a symbol, e.g. RELIANCE, TCS.NS, BSE:TCS or NIFTY")
        try:
            return safe_ticker_component(normalize_symbol(raw))
        except ValueError:
            raise ValueError(f"“{raw.strip()[:40]}” is not a valid symbol. Use an NSE symbol (RELIANCE), "
                             f"a BSE one (BSE:RELIANCE), or an index (NIFTY, SENSEX).") from None

    def date_of(raw, label: str) -> str:
        try:
            if datetime.strptime(str(raw), "%Y-%m-%d").strftime("%Y-%m-%d") != str(raw):
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError(f"{label} must be a date as YYYY-MM-DD") from None
        return str(raw)

    def llm_ready() -> str | None:
        provider = settings.get("llm_provider")
        if provider not in PROVIDER_API_KEY_ENV:
            return f"Unknown LLM provider: {provider}"
        env = PROVIDER_API_KEY_ENV[provider]
        import os
        url = settings.get("backend_url")
        if provider == "openai_compatible" and not url:
            return ("Set the Endpoint URL of your AI service in Settings (its base address, usually ending "
                    "in /v1), and its model name in both model boxes.")
        if url:
            host = url.split("/")[2] if url.startswith(("http://", "https://")) and len(url.split("/")) > 2 else ""
            if not host or "example" in host:
                return f"The Endpoint URL “{url}” is not a real address. Enter your AI service's base URL in Settings."
        if provider == "openai_compatible" and not settings.get("quick_think_llm"):
            return "Enter the model name your AI service expects in both model boxes in Settings."
        if env and provider != "openai_compatible" and not os.environ.get(env):
            return f"Add your {provider} API key ({env}) in Settings before running the agents."
        return None

    # -- page ---------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        reminder.remember_base(str(request.base_url).rstrip("/"))
        page = (STATIC / "index.html").read_text(encoding="utf-8")
        return page.replace("__DESK_TOKEN__", request.state.session["csrf"] if hosted else token)

    @app.get("/charts", response_class=HTMLResponse)
    def chart_window(request: Request):
        # The chart window: one chart popped out of the Charts tab, or several in one window.
        page = (STATIC / "charts.html").read_text(encoding="utf-8")
        return page.replace("__DESK_TOKEN__", request.state.session["csrf"] if hosted else token)

    @app.get("/manual", response_class=HTMLResponse)
    def manual():
        return _manual_page()

    @app.get("/notes", response_class=HTMLResponse)
    def notes_view():
        return notes_page()

    # /dl/: the phone app cannot save files, so it opens links under /dl/ in the phone's own browser, which is not
    # signed in. Nothing private is in the notes (the same file is already public under /static/).
    @app.get("/dl/trading-notes.pdf")
    @app.get("/notes.pdf")
    def notes_pdf():
        path = STATIC / "notes" / NOTES_PDF
        if not path.exists():
            raise HTTPException(404, "The PDF of the notes has not been built.")
        return FileResponse(path, media_type="application/pdf", filename=NOTES_PDF)

    @app.get("/sw.js")
    def service_worker():
        # Served from the root so its scope is the whole app, not just /static/.
        return Response((STATIC / "sw.js").read_text(encoding="utf-8"), media_type="text/javascript",
                        headers={"Service-Worker-Allowed": "/"})

    @app.get("/healthz")
    async def healthz():
        # async on purpose: it answers on the event loop, never queued behind busy worker threads (see
        # WORKER_THREADS). A health check that times out makes the panel's proxy drop the whole site.
        return {"ok": True}

    if hosted:
        @app.get("/login", response_class=HTMLResponse)
        def login_page(request: Request, next: str = ""):
            if request.state.session:
                return RedirectResponse("/broker/login" if next == "/broker/login" else "/", status_code=303)
            return (STATIC / "login.html").read_text(encoding="utf-8")

        @app.post("/api/login")
        def login(payload: dict, request: Request):
            payload = body_of(payload)
            client = request.client.host if request.client else "unknown"
            try:
                session = auth.login(str(payload.get("username", "")), str(payload.get("password", "")), client,
                                     str(payload.get("code", "")))
            except PermissionError as exc:
                return JSONResponse({"error": str(exc)}, status_code=429)
            except LookupError as exc:
                return JSONResponse({"error": str(exc), "needs_code": True}, status_code=401)
            if not session:
                second = auth.two_factor is not None and auth.two_factor.enabled
                return JSONResponse({"error": "Wrong username, password or code." if second
                                     else "Wrong username or password.", "needs_code": second}, status_code=401)
            return _sign_in(request, session, bool(payload.get("remember")))

        def _client(request: Request) -> str:
            return request.client.host if request.client else "unknown"

        def _sign_in(request: Request, session: dict, remember: bool = False) -> JSONResponse:
            response = JSONResponse({"ok": True, "remembered": remember})
            response.set_cookie(COOKIE, session["id"], max_age=SESSION_SECONDS, httponly=True,
                                samesite="strict", secure=_secure(request), path="/")
            if remember:
                agent, client = request.headers.get("user-agent", ""), _client(request)
                remembered.remove(remembered.device_of(request.cookies.get(REMEMBER_COOKIE)) or "")
                _set_device_cookie(response, request, remembered.add(agent, client))
                desk.notifier.notify("Keep me signed in turned on",
                                     f"{device_name(agent)} from {client} stays signed in for {REMEMBER_DAYS} days. "
                                     f"Remove it in Settings → Sign-in and devices if that was not you.", "info")
            return response

        @app.post("/api/passkey/options")
        def passkey_options(request: Request):
            wait = auth.locked_for(_client(request))
            if wait:
                return JSONResponse({"error": f"Too many failed sign-ins. Try again in {wait // 60 + 1} minutes."}, status_code=429)
            if not passkeys.count():
                return JSONResponse({"error": "No passkey has been added yet. Sign in with your password, then add one in Settings."},
                                    status_code=404)
            rp_id, origin = relying_party(request, os.environ.get("DESK_PUBLIC_URL", ""))
            return passkeys.authentication_options(rp_id, origin)

        @app.post("/api/passkey/login")
        def passkey_login(payload: dict, request: Request):
            payload, client = body_of(payload), _client(request)
            wait = auth.locked_for(client)
            if wait:
                return JSONResponse({"error": f"Too many failed sign-ins. Try again in {wait // 60 + 1} minutes."}, status_code=429)
            try:
                used = passkeys.authenticate(str(payload.get("token", "")), payload.get("credential") or {})
            except PasskeyError as exc:
                auth.failed(client, f"passkey: {exc}")
                return JSONResponse({"error": str(exc)}, status_code=401)
            desk.notifier.notify("Signed in with a passkey", f"{used['name']} from {client}.", "info")
            return _sign_in(request, auth.passkey_session(client), bool(payload.get("remember")))

        @app.post("/api/logout")
        def logout(request: Request):
            # Signing out also forgets this device: "Keep me signed in" has to be ticked again.
            auth.logout(request.cookies.get(COOKIE))
            remembered.remove(remembered.device_of(request.cookies.get(REMEMBER_COOKIE)) or "")
            response = JSONResponse({"ok": True})
            response.delete_cookie(COOKIE, path="/")
            response.delete_cookie(REMEMBER_COOKIE, path="/")
            return response

    # -- remembered devices ("Keep me signed in on this device") -------------------------

    @app.get("/api/devices")
    def device_list(request: Request):
        if not hosted:
            return {"available": False, "devices": []}
        current = remembered.device_of(request.cookies.get(REMEMBER_COOKIE))
        return {"available": True, "days": REMEMBER_DAYS, "devices": remembered.listing(current)}

    @app.delete("/api/devices/{device_id}")
    def device_remove(device_id: str, request: Request):
        if not hosted:
            raise ValueError("Signed-in devices apply to the hosted desk only.")
        current = remembered.device_of(request.cookies.get(REMEMBER_COOKIE))
        if not remembered.remove(device_id):
            raise ValueError("That device is no longer remembered.")
        response = JSONResponse({"available": True, "days": REMEMBER_DAYS,
                                 "devices": remembered.listing(None if device_id == current else current)})
        if device_id == current:
            response.delete_cookie(REMEMBER_COOKIE, path="/")
        return response

    @app.delete("/api/devices")
    def device_remove_all():
        if not hosted:
            raise ValueError("Signed-in devices apply to the hosted desk only.")
        removed = remembered.remove_all()
        response = JSONResponse({"available": True, "days": REMEMBER_DAYS, "devices": [], "removed": removed})
        response.delete_cookie(REMEMBER_COOKIE, path="/")
        return response

    # -- passkeys --------------------------------------------------------------

    def passkey_store():
        if not hosted:
            raise ValueError("Passkeys apply to the hosted desk only.")
        return passkeys

    @app.get("/api/passkeys")
    def passkey_list():
        if not hosted:
            return {"available": False, "passkeys": []}
        return {"available": True, "passkeys": passkeys.listing()}

    @app.post("/api/passkeys/options")
    def passkey_register_options(payload: dict, request: Request):
        store = passkey_store()
        if not auth.check_password(body_of(payload).get("password", "")):
            raise ValueError("Enter your current password to add a passkey.")
        rp_id, origin = relying_party(request, os.environ.get("DESK_PUBLIC_URL", ""))
        return store.registration_options(rp_id, origin)

    @app.post("/api/passkeys")
    def passkey_register(payload: dict):
        payload = body_of(payload)
        added = passkey_store().register(str(payload.get("token", "")), payload.get("credential") or {},
                                         str(payload.get("name", "")))
        desk.notifier.notify("Passkey added", f"{added['name']} can now sign in to the desk.", "warn")
        return {"added": added, "passkeys": passkeys.listing()}

    @app.delete("/api/passkeys/{key_id}")
    def passkey_remove(key_id: str):
        if not passkey_store().remove(key_id):
            raise ValueError("No such passkey.")
        desk.notifier.notify("Passkey removed", "It can no longer sign in.", "warn")
        return {"passkeys": passkeys.listing()}

    # -- two-factor sign-in ---------------------------------------------------

    def second_factor():
        if not hosted or auth.two_factor is None:
            raise ValueError("Two-factor sign-in applies to the hosted desk only.")
        return auth.two_factor

    @app.get("/api/2fa")
    def two_factor_status():
        if not hosted or auth.two_factor is None:
            return {"available": False, "enabled": False}
        return {"available": True, "enabled": auth.two_factor.enabled, "recovery_left": auth.two_factor.recovery_left()}

    @app.post("/api/2fa/setup")
    def two_factor_setup(payload: dict):
        second = second_factor()
        if second.enabled:
            raise ValueError("Two-factor sign-in is already on. Turn it off first to set it up again.")
        if not auth.check_password(body_of(payload).get("password", "")):
            raise ValueError("Enter your current password to set up two-factor sign-in.")
        import segno

        started = second.begin(auth.username)
        import io

        drawing = io.BytesIO()
        # With the SVG namespace, so the browser draws it when the page inserts it as a parsed document.
        segno.make(started["uri"], error="m").save(drawing, kind="svg", xmldecl=False, svgns=True, nl=False,
                                                    scale=5, border=2, dark="#000", light="#fff")
        started["qr_svg"] = drawing.getvalue().decode()
        return started

    @app.post("/api/2fa/enable")
    def two_factor_enable(payload: dict):
        codes = second_factor().confirm(str(body_of(payload).get("code", "")))
        desk.notifier.notify("Two-factor sign-in switched ON", "Sign-in now needs a code from your authenticator app.", "good")
        return {"enabled": True, "recovery_codes": codes}

    @app.post("/api/2fa/disable")
    def two_factor_disable(payload: dict):
        second, payload = second_factor(), body_of(payload)
        if not auth.check_password(payload.get("password", "")) or not second.verify(str(payload.get("code", ""))):
            raise ValueError("Enter your password and a current code (or a recovery code) to turn two-factor off.")
        second.disable()
        desk.notifier.notify("Two-factor sign-in switched OFF", "Sign-in needs only the password again.", "warn")
        return {"enabled": False}

    if kite_proxy:
        import httpx

        @app.get("/kite/{page}")
        def kite_relay(page: str, request: Request):
            """Relay the Kite sign-in pages of the internal kite-mcp-server.

            Only these two paths are reachable from outside; its MCP endpoint,
            which has no authentication of its own, stays on the private network.
            """
            if page not in ("authorize", "callback"):
                raise HTTPException(404, "not found")
            try:
                upstream = httpx.get(f"{kite_proxy.rstrip('/')}/{page}", params=dict(request.query_params),
                                     timeout=30, follow_redirects=False)
            except httpx.HTTPError as exc:
                raise HTTPException(502, f"the Kite server is not answering: {exc}") from exc
            headers = {k: v for k, v in upstream.headers.items() if k.lower() in ("content-type", "location")}
            return Response(upstream.content, status_code=upstream.status_code, headers=headers)

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    # -- state and settings ---------------------------------------------------

    disclaimer = Disclaimer(home() / "disclaimer.json")

    @app.post("/api/disclaimer/accept")
    def disclaimer_accept(payload: dict, request: Request):
        try:
            version = int(body_of(payload).get("version", 0))
        except (TypeError, ValueError):
            version = 0
        return disclaimer.accept(version, who=auth.username if hosted else "local",
                                 client=request.client.host if request.client else "",
                                 agent=request.headers.get("user-agent", ""))

    @app.get("/api/state")
    def state():
        return {
            "disclaimer": disclaimer.status(),
            "app": APP_NAME, "version": __version__, "engine": tradingagents.__version__,
            "today": get_current_date(), "settings": settings.public(),
            "providers": dict(PROVIDER_API_KEY_ENV.items()),
            "kite": kite.status(), "brokers": broker_catalog(), "session": market.session_status(), "llm_problem": llm_ready(),
            "hosted": hosted, "user": auth.username if hosted else None, "hold": backup_module.hold(),
            "window": desk.window_status(), "llm_presets": LLM_PRESETS, "llm_models": _llm_models(),
            "trend_methods": __import__("desk.trend", fromlist=["METHODS"]).METHODS,
            "fundamental_labels": FUNDAMENTAL_LABELS, "optimise_objectives": OBJECTIVES,
            "structures": _structures(), "screens": _screens(), "portfolios": _portfolios(),
            "features": features.summary(),
            "strategies": [s.describe() for s in library.all()],
            "indicators": indicators.describe(), "candle_patterns": _candle_patterns(), "rule_ops": RULE_OPS, "rule_time_ops": RULE_TIME_OPS,
            "rule_pa_ops": custom_module.PA_OPS, "rule_when": custom_module.WHEN, "rule_timeframes": custom_module.TIMEFRAMES,
            "plan_choices": {"entries": ruleplan_module.ENTRIES, "stops": ruleplan_module.STOPS, "targets": ruleplan_module.TARGETS},
            "chart_overlays": charts.OVERLAYS, "chart_panels": charts.PANELS,
            "intervals": {key: spec["label"] for key, spec in data.INTERVALS.items()},
        }

    @app.put("/api/settings")
    def put_settings(payload: dict):
        changes = body_of(payload)
        if any(key in changes for key in FEATURE_KEYS):
            raise ValueError("Features are switched in Settings → Features (/api/features).")
        if changes.get("crypto_enabled") is False and settings.get("crypto_enabled"):
            busy = [a["name"] for a in app.state.delta_algos.list() if a["enabled"] or a["position"]]
            if busy:
                raise ValueError(f"Crypto cannot be switched off while {len(busy)} crypto algo"
                                 f"{'s run or hold' if len(busy) > 1 else ' runs or holds'} a position "
                                 f"({', '.join(busy[:5])}). Stop them in Algos → Crypto (Delta) first.")
        updated = settings.update(changes)
        set_config({"default_exchange": settings.get("default_exchange")})
        if isinstance(kite, Switch):
            kite.use(settings.get("broker"))      # a different broker: the old connection closes
        return {"settings": updated, "llm_problem": llm_ready()}

    @app.get("/api/features")
    def features_view():
        return features.view()

    @app.put("/api/features")
    def features_change(payload: dict):
        """Switch features: {"changes": {id: true|false}, "when_closed": bool}. One that holds a position or has an
        order waiting is left as it is and comes back in ``blocked``, unless ``when_closed``."""
        body = body_of(payload)
        return features.change(body.get("changes"), body.get("when_closed") is True)

    @app.post("/api/llm/test")
    def llm_test():
        """Send one tiny request to the configured AI service and report what came back."""
        if problem := llm_ready():
            return {"ok": False, "error": problem}
        config = settings.agent_config()
        where = config.get("backend_url") or f"the default address of {config['llm_provider']}"
        out = {}
        for tier in ("quick", "deep"):
            model = config[f"{tier}_think_llm"]
            try:
                from tradingagents.llm_clients import create_tier_client

                reply = create_tier_client({**config, "llm_max_retries": 0, "max_tokens": 64}, tier).get_llm().invoke(
                    "Reply with the single word OK.")
                text = reply.content if isinstance(reply.content, str) else str(reply.content)
                out[tier] = {"ok": True, "model": model, "reply": text.strip()[:80]}
            except Exception as exc:  # noqa: BLE001 - the point is to show the user this error
                detail = f"{type(exc).__name__}: {exc}"[:400]
                hint = ""
                low = detail.lower()
                if "connection" in low or "timeout" in low:
                    hint = (f"The desk's server could not reach {where}. Check the address; from a server, "
                            f"'localhost' means the server itself, not your computer.")
                elif "401" in low or "auth" in low or "api key" in low:
                    hint = "The service refused the key. Paste the key again and save."
                elif "404" in low or "model" in low:
                    hint = f"The service does not know the model “{model}”. Use the exact model name it lists."
                elif "429" in low or "rate" in low or "quota" in low:
                    hint = "The service is rate-limiting this key. Free tiers often cannot carry a full analysis."
                out[tier] = {"ok": False, "model": model, "error": detail, "hint": hint}
        return {"ok": all(t["ok"] for t in out.values()), "endpoint": where, **out}

    # -- alerts and P&L --------------------------------------------------------

    @app.get("/api/alerts")
    def alerts():
        return {"alerts": desk.notifier.recent(), "last_error": desk.notifier.last_error}

    @app.post("/api/alerts/test")
    def alerts_test():
        return desk.notifier.test()

    def bot_token() -> str:
        return settings.all()["api_keys"].get("TELEGRAM_BOT_TOKEN", "")

    @app.post("/api/telegram/link")
    def telegram_link_start():
        """Start linking a Telegram chat: a link that opens the bot with a one-time code."""
        return telegram_link.begin(bot_token())

    @app.post("/api/telegram/link/check")
    def telegram_link_check():
        found = telegram_link.check(bot_token())
        if found["linked"]:
            settings.update({"telegram_chat_id": found["chat_id"]})
            desk.notifier.deliver((bot_token(), found["chat_id"]),
                                  f"✅ Linked to your {APP_NAME}. Alerts and the morning Kite login reminder come here.")
        return found

    @app.get("/api/telegram/control")
    def telegram_control_view():
        return telegram_control.view()

    @app.put("/api/telegram/control")
    def telegram_control_update(payload: dict):
        return telegram_control.update(body_of(payload))

    @app.post("/api/telegram/control/hello")
    def telegram_control_hello():
        """Send the bot's menu to the linked chat, to check that control works end to end."""
        if not (bot_token() and settings.get("telegram_chat_id")):
            raise ValueError("Save the bot token and link your Telegram chat first.")
        telegram_control.cmd_help()
        error = telegram_control.status.get("error")
        return {"ok": not error, "error": error}

    @app.get("/api/order-wins")
    def order_wins_view(days: int = 7, all: bool = False):  # noqa: A002 - the query word the screen sends
        return finite(order_wins.view(max(1, min(days, 45)), all))

    @app.post("/api/order-wins/scan")
    def order_wins_scan():
        return {"started": order_wins.scan_now(), "busy": order_wins.busy()}

    @app.post("/api/order-wins/send")
    def order_wins_send():
        """Send the order wins not reported yet to Telegram now."""
        if order_wins.busy():
            raise HTTPException(409, "A scan is running. Try again in a minute.")
        now = market.now_ist()
        return order_wins.report("morning" if now.hour < 12 else "evening")

    # -- market structure: the scanner, one symbol on every timeframe, and the study ------------------------
    @app.get("/api/structure")
    def structure_view():
        return finite(structure_watch.view())

    @app.put("/api/structure")
    def structure_configure(payload: dict):
        return finite(structure_watch.configure(body_of(payload)))

    @app.post("/api/structure/scan")
    def structure_scan():
        return {"started": structure_watch.scan_now(), "busy": structure_watch.busy()}

    @app.get("/api/structure/symbol")
    def structure_symbol(symbol: str = "", width: int = 3, atr_mult: float = 1.0, atr_period: int = 14,
                         confirm: str = "close"):
        """One symbol on 15-minute, 1-hour, daily and weekly candles (Kite first, Yahoo when Kite cannot)."""
        from . import structure as sx
        params = sx.clean({"width": width, "atr_mult": atr_mult, "atr_period": atr_period, "confirm": confirm})
        instrument, raw, name = chart_instrument(symbol)
        if raw:
            desk_symbol = {v: k for k, v in data.KITE_INDEX.items()}.get(instrument)
            if desk_symbol:
                instrument, raw = desk_symbol, False
        now = market.now_ist()
        rows = {}
        for tf in sx.TIMEFRAMES:
            try:
                bars, source = sx.load(kite, instrument, tf, now, fetch=fetch, raw=raw)
                row = sx.status(bars, tf, params)
                row["source"] = source["name"] + (f" ({source['kite_error']})" if source["kite_error"] else "")
            except Exception as exc:  # noqa: BLE001 - one timeframe's failure is shown in its row
                row = {"tf": tf, "label": sx.TIMEFRAMES[tf]["label"], "error": str(exc)[:200]}
            rows[tf] = row
        return finite({"symbol": instrument, "name": name, "rows": list(rows.values()), "summary": sx.summary(rows),
                       "params": params})

    @app.post("/api/structure/study")
    def structure_study(payload: dict):
        """What followed each daily break of structure and change of character, across the scanner's list or an
        NSE index's stocks, measured from the next day's open."""
        import time as time_module
        from datetime import timedelta as _td

        from . import aiscan, structure as sx
        payload = body_of(payload)
        params = sx.clean(payload.get("params"))
        source = str(payload.get("source") or "watch")
        if source == "watch":
            symbols, title = list(structure_watch.view()["symbols"]), "your list"
        else:
            entry = indices.entry(source)
            if entry is None or not entry[3] or entry[3] == "bse":
                raise ValueError("Choose your list or an NSE index with a published stock list")
            symbols = [r["symbol"] for r in indices.constituents(source)]
            if not symbols:
                raise ValueError(f"The stock list of {entry[1]} has not loaded yet. Open Indices, wait a moment and try again.")
            title = entry[1]
        years = int(_number(payload, "years", 8))
        if not 2 <= years <= 11:
            raise ValueError("Years of history must be from 2 to 11")
        ahead = int(_number(payload, "days", 10))
        if not 1 <= ahead <= 60:
            raise ValueError("Days ahead must be from 1 to 60")
        min_cases = int(_number(payload, "min_cases", sx.MIN_CASES))
        if not 5 <= min_cases <= 500:
            raise ValueError("Fewest cases to trust must be from 5 to 500")
        now = market.now_ist().replace(tzinfo=None)
        start = (now - _td(days=365 * years)).strftime("%Y-%m-%d")
        warm = (now - _td(days=365 * years + 180)).strftime("%Y-%m-%d")   # half a year to find the first swings
        end = now.strftime("%Y-%m-%d")
        cache = aiscan.PriceCache(home() / "scan_cache")

        def load(symbol: str):
            key = f"structure-{symbol}"
            hit = cache.get(key, warm, end)
            if hit:
                return hit[0], hit[1]
            bars, src = sx.load(kite, symbol, "1d", now, fetch=fetch, start=warm)
            cache.put(key, warm, end, bars, src["name"])
            if src["name"] != "Yahoo":
                time_module.sleep(0.35)               # brokers cap history requests (Kite: three a second)
            return bars, src["name"]

        def work(job):
            frames, skipped, sources = {}, [], {}
            job.progress = {"done": 0, "total": len(symbols)}
            for i, symbol in enumerate(symbols, 1):
                if job.stop_requested:
                    job.log(f"Stopped after {i - 1} symbols; counting those.")
                    break
                try:
                    frames[symbol], name = load(symbol)
                    sources[name] = sources.get(name, 0) + 1
                except Exception as exc:  # noqa: BLE001 - one missing stock does not stop the study
                    skipped.append(symbol)
                    job.log(f"{symbol}: skipped ({str(exc)[:80]})")
                job.progress = {"done": i, "total": len(symbols)}
            horizons = sorted({*sx.HORIZONS, ahead})
            result = sx.study(frames, params, horizons=horizons, min_cases=min_cases, start=start)
            result.update(title=title, skipped=skipped, start=start, end=end, days=ahead,
                          sources=", ".join(f"{k}: {v}" for k, v in sorted(sources.items())),
                          note=(f"Day candles {start} to {end} ({', '.join(f'{v} from {k}' for k, v in sorted(sources.items()))}). "
                                + ("The stock list is today's, so stocks that dropped out of it are missing; that "
                                   "flatters the results a little. " if source != "watch" else "")
                                + "Each case is bought (or sold) at the next day's open, after the break was known "
                                  "at the close, and measured to the close the given days later. Costs are not "
                                  "taken off."))
            job.log("Done")
            return result

        job = scan_runner.submit("structure", f"Market structure study: {title}", work)
        return {"job": job.view()}

    @app.get("/api/kite/reminder")
    def kite_reminder_status():
        return {**reminder.status(), "telegram": bool(desk.notifier.telegram_target(require_alerts=False)),
                "link": bool(public_base())}

    @app.get("/api/pnl")
    def pnl(mode: str = "paper"):
        if mode not in ("paper", "live"):
            raise ValueError("mode must be paper or live")
        if mode == "live":
            desk.sync_live_fills(max_age=10)
        report = desk.pnl(mode)
        report["loss_limit"] = settings.get("daily_loss_limit")
        return report

    @app.get("/api/funds")
    def funds(mode: str = "paper"):
        if mode not in ("paper", "live"):
            raise ValueError("mode must be paper or live")
        return desk.funds(mode)

    # -- futures and options --------------------------------------------------

    @app.get("/api/fno")
    def fno_view():
        if derivatives.stale() and kite.connected:
            with contextlib.suppress(KiteError):
                derivatives.refresh()
        return derivatives.view()

    @app.post("/api/fno/refresh")
    def fno_refresh():
        return derivatives.refresh()

    @app.get("/api/margin/underlyings")
    def margin_underlyings():
        if derivatives.stale() and kite.connected:
            with contextlib.suppress(KiteError):
                derivatives.refresh()
        return {"underlyings": derivatives.margin_underlyings(), "available": zerodha_margin.why_not(kite) is None,
                "reason": zerodha_margin.why_not(kite)}

    @app.get("/api/margin/contracts")
    def margin_contracts(underlying: str):
        return {"underlying": underlying.strip().upper(), "contracts": derivatives.chain(underlying)}

    @app.post("/api/margin")
    def margin_calculate(payload: dict):
        """Zerodha's margin for legs picked in the calculator: {legs: [{underlying, tradingsymbol, side, lots}],
        product, mode}. Lots become quantities from the contract's lot size."""
        body = body_of(payload)
        mode = body.get("mode", "paper")
        if mode not in ("paper", "live"):
            raise ValueError("mode must be paper or live")
        product = str(body.get("product") or "NRML").upper()
        if product not in ("NRML", "MIS"):
            raise ValueError("product must be NRML or MIS")
        raw = body.get("legs")
        if not isinstance(raw, list) or not raw:
            raise ValueError("Add at least one leg.")
        legs = []
        for item in raw:
            if not isinstance(item, dict):
                raise ValueError("each leg must be an object")
            symbol = str(item.get("tradingsymbol", "")).strip().upper()
            contract = next((c for c in derivatives.chain(str(item.get("underlying", ""))) if c["tradingsymbol"] == symbol), None)
            if contract is None:
                raise ValueError(f"{symbol or 'A leg'} is not a live contract of {item.get('underlying')}.")
            try:
                lots = int(item.get("lots"))
            except (TypeError, ValueError):
                raise ValueError(f"Lots for {symbol} must be a whole number.") from None
            if not 1 <= lots <= 500:
                raise ValueError(f"Lots for {symbol} must be between 1 and 500.")
            side = str(item.get("side", "")).upper()
            if side not in ("BUY", "SELL"):
                raise ValueError(f"Choose Buy or Sell for {symbol}.")
            legs.append({"exchange": contract["exchange"], "tradingsymbol": symbol, "side": side, "lots": lots,
                         "quantity": lots * int(contract.get("lot_size") or 1)})
        try:
            result = zerodha_margin.basket(kite, legs, product=product)
        except zerodha_margin.MarginUnavailable as exc:
            return JSONResponse({"error": str(exc), "needs_login": exc.needs_login}, status_code=409)
        for row, leg in zip(result["legs"], legs, strict=True):
            row["lots"] = leg["lots"]
        segment = "commodity" if all(g["exchange"] == "MCX" for g in legs) else "equity"
        if any(g["exchange"] == "MCX" for g in legs) and segment == "equity":
            funds, funds_note = None, "MCX and NSE/BSE legs use different Kite funds; compare each part separately."
        elif mode == "live":
            funds = desk._live_cash(segment)
            funds_note = None if funds is not None else "Kite did not report your available funds."
        else:
            funds, funds_note = desk.paper.cash, None
        return {**result, "mode": mode, "funds": funds, "funds_note": funds_note,
                "short": funds is not None and result["total"] > funds}

    # -- sectors -------------------------------------------------------------

    @app.get("/api/sectors")
    def sector_cards():
        return sectors.cards()

    @app.get("/api/sectors/{sector_id}")
    def sector_detail(sector_id: str):
        return sectors.detail(sector_id, fundamentals)

    @app.post("/api/sectors")
    def sector_create(payload: dict):
        payload = body_of(payload)
        if payload.get("reset"):
            sectors.reset()
            return sectors.cards()
        return sectors.save_sector(payload.get("name", ""), payload.get("stocks"))

    @app.put("/api/sectors/{sector_id}")
    def sector_update(sector_id: str, payload: dict):
        payload = body_of(payload)
        return sectors.save_sector(payload.get("name", ""), payload.get("stocks"), sector_id)

    @app.delete("/api/sectors/{sector_id}")
    def sector_delete(sector_id: str):
        sectors.delete(sector_id)
        return {"ok": True}

    @app.get("/api/symbol")
    def symbol(q: str):
        canonical = symbol_of(q)
        instrument = kite_instrument(canonical)
        return {"symbol": canonical,
                "kite": {"exchange": instrument[0], "tradingsymbol": instrument[1]} if instrument else None}

    # -- backtest -------------------------------------------------------------

    def trade_type_of(payload: dict, interval: str) -> str:
        """Intraday or positional. Left out, it follows the candle: day candles positional, intraday candles
        intraday, as every run and algo before the choice existed."""
        kind = str(payload.get("trade_type") or ("positional" if interval == "1d" else "intraday")).lower()
        if kind not in ("intraday", "positional"):
            raise ValueError("Trade type must be intraday or positional")
        if kind == "intraday" and interval == "1d":
            raise ValueError("An intraday trade needs minute or hourly candles. Day candles are positional.")
        return kind

    def hold_days_of(payload: dict) -> int:
        value = payload.get("max_hold_days") or 0
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != int(value):
            raise ValueError("Sell after (days held) must be a whole number of days")
        return int(value)

    def late_of(payload: dict) -> dict:
        """Buy late: up to this many candles after a buy signal, unless the price has run this % past it."""
        late = payload.get("late_candles") or 0
        if isinstance(late, bool) or not isinstance(late, (int, float)) or late != int(late):
            raise ValueError("Buy late must be a whole number of candles")
        pct = payload.get("late_max_pct")
        pct = 1.0 if pct in (None, "") else pct
        if isinstance(pct, bool) or not isinstance(pct, (int, float)):
            raise ValueError("The late-buy price limit must be a number")
        return {"late_candles": int(late), "late_max_pct": float(pct)}

    @app.post("/api/backtest/strategy")
    def backtest_strategy(payload: dict):
        payload = body_of(payload)
        canonical = symbol_of(payload.get("symbol"))
        start = date_of(payload.get("start"), "Start date")
        end = date_of(payload.get("end"), "End date")
        if end <= start:
            raise ValueError("End date must be after the start date")
        cfg = settings.all()
        interval = str(payload.get("interval", "1d"))
        if interval not in data.INTERVALS:
            raise ValueError(f"interval must be one of {', '.join(data.INTERVALS)}")
        # Rules typed on the Backtest screen ("Buy when / Sell when") need not be saved first.
        strategy = (custom_module.inline(payload["rules"]) if payload.get("rules")
                    else library.strategy(str(payload.get("strategy", ""))))
        exits = risk.from_payload(payload.get("exits"), "Stock", legacy={
            "stop_loss": _number(payload, "stop_loss_pct", 0.0), "target": _number(payload, "target_pct", 0.0)})
        params = BacktestParams(
            capital=_number(payload, "capital", cfg["paper_capital"]),
            allocation_pct=_number(payload, "allocation_pct", 100.0),
            exits=exits,
            trailing_stop_pct=_number(payload, "trailing_stop_pct", 0.0),
            slippage_bps=_number(payload, "slippage_bps", cfg["slippage_bps"]),
            risk_free_rate_pct=cfg["risk_free_rate_pct"],
            exchange="BSE" if canonical.endswith(".BO") else "NSE",
            intraday=interval != "1d", positional=trade_type_of(payload, interval) == "positional",
            max_hold_days=hold_days_of(payload), **late_of(payload),
            trade_start=str(payload.get("trade_start") or cfg["trade_start"]),
            trade_end=str(payload.get("trade_end") or cfg["trade_end"]),
            square_off=str(payload.get("square_off") or cfg["square_off"]),
        )
        own_levels = getattr(strategy, "engine", None) is not None
        rule_plan = own_levels and getattr(strategy, "spec", None) is not None     # a rule strategy with a plan
        warm_from = None
        if own_levels:
            import pandas as pd

            from . import mothercandle

            if rule_plan:
                per_day = max(1, 375 // data.INTERVALS[interval]["minutes"])
                days = max(strategy.history_days, -(-strategy.live_bars(data.INTERVALS[interval]["minutes"]) // per_day)
                           * 7 // 5 + 3)
            else:
                days = mothercandle.warmup_days(interval, strategy.resolve(payload.get("strategy_params")))
            warm_from = (pd.Timestamp(start) - pd.Timedelta(days=days)).strftime("%Y-%m-%d")
        bars, source = stock_bars(canonical, interval, start, end, warmup_from=warm_from)
        index_symbol = "^BSESN" if canonical.endswith(".BO") else "^NSEI"
        benchmark, benchmark_note = None, None
        if canonical != index_symbol:
            try:
                benchmark = data.history(index_symbol, start, end, fetch=fetch)["Close"]
            except data.NoData as exc:
                benchmark_note = f"Benchmark unavailable: {exc}"
        steps = scaleout.from_payload(payload.get("steps"), "stock")
        adds = scalein.from_payload(payload.get("adds"), "stock")
        if rule_plan:
            result = run_strategy(bars, strategy, payload.get("strategy_params"),
                                  replace(params, steps=steps if steps.active else None, adds=adds if adds.active else None),
                                  benchmark, trade_from=start)
        elif own_levels:
            bigger, bigger_note = own_level_bigger(canonical, interval, strategy, payload.get("strategy_params"),
                                                   warm_from or start)
            result = own_level_run(canonical, interval, bars, strategy, payload.get("strategy_params"),
                                   replace(params, steps=steps if steps.active else None,
                                           adds=adds if adds.active else None), benchmark, start, bigger=bigger)
            if bigger_note:
                result["mother"]["notes"].append(bigger_note)
        else:
            result = scalein.run_all(lambda s, a: run_strategy(
                bars, strategy, payload.get("strategy_params"),
                replace(params, steps=s if s.active else None, adds=a if a.active else None), benchmark), steps, adds)
        result["symbol"], result["interval"] = canonical, interval
        checks = result.get("metrics", {}).get("checks")
        if isinstance(checks, dict):
            from . import reliability
            checks.update(reliability.check(bars, result, getattr(strategy, "spec", None)))
        result["benchmark_name"] = {"^NSEI": "Nifty 50", "^BSESN": "Sensex"}[index_symbol] if result["benchmark"] else None
        result["benchmark_note"] = benchmark_note
        result["data_note"], result["data_source"] = source["note"], source
        return result

    def own_level_bigger(canonical: str, interval: str, strategy, strategy_params, first: str):
        """Day candles for the bigger trend of an intraday mother candle test (the broker first, Yahoo otherwise),
        and a note saying where they came from. None on day candles (their weeks are built from the candles
        themselves) or with the trend filter off."""
        import pandas as pd

        from . import mothercandle, structure

        if interval == "1d" or not strategy.resolve(strategy_params).get("trend"):
            return None, None
        since = (pd.Timestamp(first) - pd.Timedelta(days=mothercandle.TREND_DAILY_DAYS)).strftime("%Y-%m-%d")
        try:
            days, meta = structure.load(kite, canonical, "1d", datetime.now(), fetch=fetch, start=since)
        except data.NoData as exc:
            return None, (f"Day candles for the bigger trend could not be loaded ({str(exc)[:160]}); the trend is read "
                          f"on days built from the test's own candles, so it is not known for the first weeks.")
        return days, f"The bigger trend is the daily market structure on {meta['candles']:,} day candles from {meta['name']}."

    def own_level_run(canonical: str, interval: str, bars, strategy, strategy_params, params, benchmark, start: str,
                      bigger=None):
        """A strategy that trades at its own levels (mother candle): run it, then settle its ambiguous candles on
        smaller candles (your broker first, Yahoo for the days it still keeps) and run it again, at most three times, since
        a settled candle can change which candles come later."""
        import pandas as pd

        from . import mothercandle

        finer_size = mothercandle.finer_interval(interval)
        loaded: dict[str, pd.DataFrame] = {}
        tried: set[str] = set()
        sources: set[str] = set()
        problems: list[str] = []
        factors = bars.attrs.get("adjusted") or []
        status = kite.status() if kite.connected else {}
        broker = "Kite" if status.get("broker", "kite") == "kite" else (status.get("broker_label") or "Your broker")
        result = run_strategy(bars, strategy, strategy_params, params, benchmark, trade_from=start, bigger=bigger)
        for _ in range(3):
            wanted = [d for d in dict.fromkeys(t[:10] for t in result["mother"]["unresolved"]) if d not in tried]
            if not wanted or not finer_size:
                break
            for day in wanted[:FINER_DAYS_MAX - len(tried)]:
                tried.add(day)
                frame, served = None, ""
                if kite.connected:
                    try:
                        frame, served = data.kite_range(kite, canonical, finer_size, day, day), broker
                    except (KiteError, data.NoData) as exc:
                        problems.append(f"{broker}: {str(exc)[:120]}")
                if frame is None:
                    with contextlib.suppress(data.NoData):
                        frame, served = data.bars_for(canonical, finer_size, day, day, fetch=fetch), "Yahoo"
                if frame is not None and not frame.empty:
                    # Earlier prices of the candles were divided at each split or bonus the broker had not adjusted.
                    ratio = 1.0
                    for when, r in factors:
                        if pd.Timestamp(day) < pd.Timestamp(when):
                            ratio *= r
                    if ratio != 1.0:
                        frame = frame.assign(**{c: frame[c] / ratio for c in ("Open", "High", "Low", "Close")})
                    loaded[day] = frame
                    sources.add(served)
            if not loaded:
                break
            finer = pd.concat(loaded.values()).sort_index()
            result = run_strategy(bars, strategy, strategy_params, params, benchmark, finer=finer, trade_from=start,
                                  bigger=bigger)
            if len(tried) >= FINER_DAYS_MAX:
                break
        label = data.INTERVALS[finer_size]["label"] if finer_size else ""
        result["mother"]["finer"] = {
            "interval": finer_size, "label": label, "days_asked": len(tried), "days_loaded": len(loaded),
            "source": ", ".join(sorted(sources)) or None, "problem": problems[0] if problems else None}
        if tried and len(loaded) < len(tried):
            result["mother"]["notes"].append(
                f"{label.capitalize()} candles were found for {len(loaded)} of the {len(tried)} days with such candles"
                + (" (your broker is not logged in; Yahoo keeps only recent ones)" if not kite.connected else "") + ".")
        return result

    def stock_bars(canonical: str, interval: str, start: str, end: str, warmup_from: str | None = None):
        """A stock's candles for a backtest: Kite first when it is logged in, the free feed (Yahoo) otherwise, and
        a ``source`` saying which one served them and whether they cover the dates asked for. ``warmup_from``:
        load from this earlier date as well (for indicators that need history before the test starts)."""
        import pandas as pd

        label = data.INTERVALS[interval]["label"]
        bars, kite_reason, notes = None, None, []
        status = kite.status() if kite.connected else {}
        broker = "Kite" if status.get("broker", "kite") == "kite" else (status.get("broker_label") or "Your broker")
        load_from = warmup_from or start
        if kite.connected:
            try:
                bars = data.kite_range(kite, canonical, interval, load_from, end,
                                       reference=lambda: data.history(canonical, fetch=fetch))
                name = broker
                if bars.attrs.get("from_clipped") is not None:
                    notes.append(f"{name} keeps {label} candles from {data.KITE_INTRADAY_FROM:%d %b %Y}, so the test starts there.")
                for day, ratio in bars.attrs.get("adjusted") or []:
                    notes.append(f"The price opened {(1 - 1 / ratio) * 100:.0f}% lower on {day}, a split or bonus {name} had not "
                                 f"adjusted; earlier prices are divided by {ratio:.3g} so it does not read as a loss.")
            except (KiteError, data.NoData) as exc:
                kite_reason = (f"{broker} needs a login on the Trade tab" if getattr(exc, "needs_login", False)
                               else f"{broker} could not serve them: {str(exc)[:160]}")
        else:
            kite_reason = "your broker is not logged in"
        if bars is None:
            bars = data.bars_for(canonical, interval, load_from, end, fetch=fetch)
            name = "Yahoo"
            if bars.attrs.get("note"):
                notes.append(bars.attrs["note"])
        shown = bars[bars.index >= pd.Timestamp(start)] if warmup_from else bars
        if shown.empty:
            raise data.NoData(f"no {label} candles for {canonical} from {start}")
        first, last = shown.index[0], shown.index[-1]
        # Short: the candles start more than a week after the start date, or stop more than a week before the end.
        short = first.normalize() > pd.Timestamp(start) + pd.Timedelta(days=7) \
            or last.normalize() < min(pd.Timestamp(end), pd.Timestamp.now().normalize()) - pd.Timedelta(days=7)
        head = f"Prices from {name}: {len(shown):,} {label} candles, {first:%d %b %Y} to {last:%d %b %Y}."
        if name == "Yahoo":
            head = (f"Prices from Yahoo ({kite_reason}): {len(shown):,} {label} candles, {first:%d %b %Y} to {last:%d %b %Y}."
                    + (f" Yahoo keeps only {_PERIOD_WORDS.get(data.INTERVALS[interval]['period'], data.INTERVALS[interval]['period'])}"
                       f" of {label} candles." if interval != "1d" else ""))
        if short:
            head += f" You asked for {pd.Timestamp(start):%d %b %Y} to {pd.Timestamp(end):%d %b %Y}: the results cover only the dates above."
        if warmup_from and len(bars) > len(shown):
            head += f" {len(bars) - len(shown):,} earlier candles only warm up the average candle size and the trend."
        return bars, {"name": name, "first": first.strftime("%Y-%m-%d"), "last": last.strftime("%Y-%m-%d"),
                      "start": start, "end": end, "short": bool(short), "kite_error": kite_reason if kite.connected else None,
                      "note": " ".join([head, *notes])}

    @app.get("/api/strategies")
    def strategy_list():
        return {"strategies": [s.describe() for s in library.all()], "custom": library.list()}

    @app.post("/api/strategies")
    def strategy_create(payload: dict):
        return library.save(body_of(payload))

    @app.put("/api/strategies/{strategy_id}")
    def strategy_update(strategy_id: str, payload: dict):
        return library.save(body_of(payload), strategy_id)

    @app.delete("/api/strategies/{strategy_id}")
    def strategy_delete(strategy_id: str):
        in_use = [a["name"] for a in algos.list() if a["strategy"] == f"custom:{strategy_id}"]
        if in_use:
            raise ValueError(f"Used by algo {', '.join(in_use)}. Delete the algo first.")
        library.delete(strategy_id)
        return {"ok": True}

    @app.post("/api/backtest/agents")
    def backtest_agents(payload: dict):
        payload = body_of(payload)
        if problem := llm_ready():
            raise ValueError(problem)
        raw = payload.get("symbols")
        if isinstance(raw, str):
            raw = [part for part in raw.replace(",", " ").split() if part]
        if not isinstance(raw, list) or not raw:
            raise ValueError("Give at least one symbol")
        symbols = list(dict.fromkeys(symbol_of(s) for s in raw))
        start = date_of(payload.get("start"), "Start date")
        end = date_of(payload.get("end"), "End date")
        every = int(_number(payload, "every_n_days", 7))
        from tradingagents.backtest import iter_grid
        dates = [d for d in iter_grid(start, end, every) if datetime.strptime(d, "%Y-%m-%d").weekday() < 5]
        if not dates:
            raise ValueError("No weekdays fall in that range")
        cells = len(symbols) * len(dates)
        if cells > MAX_GRID_CELLS:
            raise ValueError(f"{cells} agent runs is above the limit of {MAX_GRID_CELLS}. Each run makes "
                             f"dozens of LLM calls; narrow the range, widen the step, or use fewer symbols.")
        config, analysts = settings.agent_config(), settings.get("analysts")
        job = runner.submit("agent_backtest", f"Agent backtest: {', '.join(symbols)} × {len(dates)} dates",
                            lambda job: jobs_module.agent_backtest(job, config, analysts, symbols, dates))
        return {"job": job.view(), "cells": cells}

    # -- charts and algos -------------------------------------------------------

    @app.get("/api/chart")
    def chart(symbol: str = "", interval: str = "1d", overlays: str = "", panels: str = "", start: str = "",
              instrument: str = ""):
        if not settings.get("charts_enabled"):
            raise ValueError("Charts are switched off in Settings.")
        if interval not in data.INTERVALS:
            raise ValueError(f"interval must be one of {', '.join(data.INTERVALS)}")
        if symbol.upper().startswith("IDX:"):
            index_id = symbol[4:].lower()
            entry = indices.entry(index_id)
            if entry is None:
                raise ValueError("no such index")
            instrument = indices.kite_name(index_id) or ""
            if not instrument:
                if entry[5]:
                    symbol = entry[5]
                else:
                    raise ValueError(f"Kite has not named {entry[1]} yet. Connect and log in to Kite, then reopen it.")
        if instrument:
            # An index or a futures and options contract, by its Kite name: Kite only.
            import re
            if not re.fullmatch(r"(NSE|BSE|NFO|BFO|MCX):[A-Z0-9 &\-]{1,40}", instrument.strip().upper()):
                raise ValueError("instrument must be EXCHANGE:NAME, for example NSE:NIFTY 50 or NFO:NIFTY25NOV24500CE")
            instrument = instrument.strip().upper()
            if not kite.connected:
                raise ValueError("This chart comes from Kite. Open Trade, press Connect and log in to Kite.")
            try:
                bars = data.kite_bars(kite, instrument, interval, market.now_ist(), raw=True)
            except (KiteError, data.NoData) as exc:
                reason = "Log in to Kite on the Trade tab." if getattr(exc, "needs_login", False) else str(exc)[:200]
                raise ValueError(f"Kite could not serve this chart. {reason}") from exc
            out = charts.build(bars, interval, [o for o in overlays.split(",") if o],
                               [p for p in panels.split(",") if p], date_of(start, "Start date") if start else None)
            out.update(symbol=instrument, note=None, source="Kite", session=market.session_status(), live_price=None)
            with contextlib.suppress(Exception):
                out["live_price"] = kite.ltp([instrument]).get(instrument)
            return out
        canonical = symbol_of(symbol)
        source, note = "Kite", None
        try:
            if not kite.connected:
                raise KiteError("Kite is not connected. Open Trade, press Connect and log in to Kite.")
            bars = data.kite_bars(kite, canonical, interval, market.now_ist())
        except (KiteError, data.NoData) as exc:
            if settings.get("chart_source") != "kite_then_yahoo":
                reason = "Log in to Kite on the Trade tab." if getattr(exc, "needs_login", False) else str(exc)
                raise ValueError(
                    f"Charts use Kite's data. {reason} Kite serves candles only on the paid Kite Connect plan "
                    f"(the free Personal API has no market data). To fall back to delayed Yahoo data, switch it "
                    f"on in Settings.") from exc
            bars = data.bars_for(canonical, interval, fetch=fetch)
            source, note = "Yahoo (delayed)", f"Kite could not serve this chart ({str(exc)[:120]}); showing delayed Yahoo data."
        out = charts.build(bars, interval, [o for o in overlays.split(",") if o],
                           [p for p in panels.split(",") if p], date_of(start, "Start date") if start else None)
        out["symbol"], out["note"], out["source"] = canonical, note or bars.attrs.get("note"), source
        out["session"] = market.session_status()
        instrument = kite_instrument(canonical)
        out["live_price"] = None
        if instrument and kite.connected:
            price, source = desk.last_price(f"{instrument[0]}:{instrument[1]}")
            if price and source.startswith("Kite"):
                out["live_price"] = price
        return out

    # -- live charts (Charts tab): crypto public data or the connected broker, never Yahoo -------------------
    app.state.crypto = CryptoFeed()

    def chart_broker() -> str:
        status = kite.status() or {}
        return "Kite" if status.get("broker", "kite") == "kite" else (status.get("broker_label") or "Your broker")

    def chart_instrument(symbol: str) -> tuple[str, bool, str]:
        """An NSE/BSE chart symbol as (what the broker is asked for, raw EXCHANGE:NAME?, display name)."""
        symbol = (symbol or "").strip()
        if not symbol:
            raise ValueError("Enter a symbol.")
        if symbol.upper().startswith("IDX:"):
            entry = indices.entry(symbol[4:].lower())
            if entry is None:
                raise ValueError("no such index")
            name = indices.kite_name(entry[0])
            if not name:
                broker = chart_broker()
                raise MarketDataError(f"{broker} has not named {entry[1]} yet. Connect and log in to {broker}, then "
                                      f"reopen it.", broker, needs_login=True)
            return name, True, entry[1]
        if re.fullmatch(r"(NSE|BSE|NFO|BFO|MCX):[A-Z0-9 &\-]{1,40}", symbol.upper()):
            return symbol.upper(), True, symbol.upper()
        canonical = symbol_of(symbol)
        return canonical, False, canonical

    app.state.chartstore = ChartStore(home() / "charts.json")
    app.state.imports = ChartImports(home() / "chart_imports")
    app.state.cpaper = CryptoPaper(home() / "crypto_paper.json", lambda symbols: crypto_tickers(app.state.crypto, symbols))
    # Currencies and gold: practice (paper) trading only, priced by Yahoo Finance (gold also by the PAXG token on
    # Binance). No real currency or gold order exists.
    app.state.forex = ForexFeed(crypto=app.state.crypto)
    app.state.fxpaper = ForexPaper(home() / "forex_paper.json", lambda symbols: app.state.forex.tickers(symbols),
                                   lambda currencies: app.state.forex.rates(currencies))

    @app.get("/api/md/catalog")
    def md_catalog():
        return {"timeframes": {k: v["label"] for k, v in CHART_TIMEFRAMES.items()},
                "crypto": crypto_catalog(app.state.crypto),
                "forex": fx_catalog(),
                "delta": delta_feed.catalog(),
                "indices": [{"symbol": "IDX:" + e[0], "name": e[1]} for e in indices.entries()],
                "imports": app.state.imports.list(),
                "markets": {"crypto": bool(settings.get("crypto_enabled")),
                            "currency": bool(settings.get("currency_enabled"))}}

    @app.get("/api/md/candles")
    def md_candles(venue: str = "crypto", symbol: str = "", tf: str = "1h"):
        if not settings.get("charts_enabled"):
            raise ValueError("Charts are switched off in Settings.")
        if venue in ("crypto", "delta") and not settings.get("crypto_enabled"):
            raise ValueError("Crypto is switched off in Settings → Features.")
        if venue == "forex" and not settings.get("currency_enabled"):
            raise ValueError("Currencies are switched off in Settings → Features.")
        if venue == "crypto":
            out = app.state.crypto.candles(symbol, tf)
            return {**out, "market": "crypto", "tf": tf, "session": {"open": True, "note": "Crypto trades all day, every day."}}
        if venue == "forex":
            out = app.state.forex.candles(symbol, tf)
            return {**out, "market": "forex", "tf": tf}
        if venue == "delta":
            out = app.state.delta_feed.candles(symbol, tf)
            return {**out, "market": "delta", "tf": tf}
        if venue == "imported":
            out = app.state.imports.candles(symbol, tf)
            return {**out, "symbol": symbol.strip().upper(), "market": "imported", "tf": tf,
                    "session": {"open": False, "note": "Imported prices are not live."}}
        if venue != "india":
            raise ValueError("venue must be crypto, forex, delta, india or imported")
        instrument, raw, name = chart_instrument(symbol)
        out = md_broker.candles(kite, instrument, tf, market.now_ist(), raw, chart_broker())
        live = {"kind": "poll", "every": 3}
        if stream.available()[0]:
            pair = (instrument.split(":", 1) if raw else kite_instrument(instrument)) or None
            if pair:
                live = {"kind": "kite", "key": f"{pair[0]}:{pair[1]}".upper(), "every": 3}
        return {**out, "symbol": symbol.strip().upper(), "name": name, "market": "india", "tf": tf,
                "live": live, "session": market.session_status()}

    # -- Kite's live stream, read by the screens -----------------------------------------------------------------
    LIVE_KEY = re.compile(r"(NSE|BSE|NFO|BFO|MCX|CDS|BCD):[A-Z0-9 &\-]{1,40}")
    LIVE_FIELDS = ("ltp", "bid", "ask", "change", "change_pct", "open", "high", "low", "close", "volume", "oi",
                   "buy_qty", "sell_qty", "avg")

    def live_tick(tick: dict) -> dict:
        out = {k: tick[k] for k in LIVE_FIELDS if tick.get(k) is not None}
        out["at"] = int((tick.get("at") or 0) * 1000)
        for side in ("bids", "asks"):
            if tick.get(side):
                out[side] = [[level["price"], level["qty"]] for level in tick[side][:5]]
        return out

    @app.get("/api/live/status")
    def live_status():
        return stream.status()

    @app.get("/api/live/stream")
    async def live_stream(request: Request):
        """Ticks for the instruments in ``?i=NSE:NIFTY 50&i=NFO:...``, one JSON object a line, as Kite pushes them.
        A line comes at least every 5 s (the stream's status), so the screen can tell a quiet market from a drop."""
        import asyncio
        import json as json_module

        keys = []
        for raw in request.query_params.getlist("i")[:300]:
            key = raw.strip().upper()
            if LIVE_KEY.fullmatch(key):
                keys.append(key)
        if not keys:
            raise ValueError("Name the instruments: ?i=NSE:NIFTY 50")
        deep = {k.strip().upper() for k in request.query_params.getlist("depth")}

        feed = app.state.stream

        async def lines():
            listener = await asyncio.to_thread(feed.listen, keys)
            try:
                status = {**feed.status(), "unknown": feed.unknown(keys)}
                yield json_module.dumps({"type": "status", **status}) + "\n"
                quiet = 0.0
                while True:
                    await asyncio.sleep(0.1)          # at most ten lines a second, however fast Kite pushes
                    if await request.is_disconnected():
                        return
                    if listener.event.is_set():
                        ticks = listener.take()
                        if ticks:
                            body = {k: live_tick(t) if k in deep else
                                    {f: v for f, v in live_tick(t).items() if f not in ("bids", "asks")}
                                    for k, t in ticks.items()}
                            yield json_module.dumps({"type": "ticks", "ticks": body}) + "\n"
                            quiet = 0.0
                            continue
                    quiet += 0.1
                    if quiet >= 5:
                        quiet = 0.0
                        yield json_module.dumps({"type": "status", **feed.status()}) + "\n"
            finally:
                listener.close()

        return StreamingResponse(lines(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    # -- Pro Scalper ------------------------------------------------------------------------------------------
    def scalp_mode(mode: str) -> str:
        if mode not in ("paper", "live"):
            raise ValueError("mode must be paper or live")
        return mode

    @app.get("/api/scalper")
    def scalper_view(mode: str = "paper"):
        return scalper.view(scalp_mode(mode))

    @app.get("/api/scalper/underlyings")
    def scalper_underlyings():
        return scalper.underlyings()

    @app.get("/api/scalper/chain")
    def scalper_chain(name: str, expiry: str = "", around: int = 10):
        return scalper.chain(name, expiry, around)

    @app.get("/api/scalper/strike")
    def scalper_strike(name: str, kind: str, expiry: str, offset: int = 0):
        if kind not in ("ce", "pe"):
            raise ValueError("kind must be ce or pe")
        contract = scalper.strike_for(name, kind, expiry, offset)
        return scalper._contract_view(contract)

    @app.post("/api/scalper/ticket")
    def scalper_ticket(payload: dict):
        return scalper.ticket(body_of(payload))

    @app.post("/api/scalper/order")
    def scalper_order(payload: dict):
        return scalper.order(body_of(payload))

    @app.get("/api/scalper/prevday")
    def scalper_prevday(mode: str = "paper"):
        return prevday_watch.view(scalp_mode(mode))

    @app.put("/api/scalper/prevday")
    def scalper_prevday_settings(payload: dict):
        return {"settings": prevday_watch.set_settings(body_of(payload))}

    @app.post("/api/scalper/prevday/take")
    def scalper_prevday_take(payload: dict):
        payload = body_of(payload)
        lots = payload.get("lots")
        return prevday_watch.take(scalp_mode(str(payload.get("mode"))), str(payload.get("at") or ""),
                                  int(lots) if lots else None)

    @app.post("/api/scalper/prevday/skip")
    def scalper_prevday_skip(payload: dict | None = None):
        return prevday_watch.skip()

    @app.get("/api/overnight-buy")
    def overnight_buy_view():
        return {**overnight_buy.view(), "history": sim_history.status()["stored"]}

    @app.post("/api/overnight-buy/backtest")
    def overnight_buy_backtest(payload: dict):
        """Run the setup on the page (saved or not) over past minutes, as a job the page follows."""
        from . import options as opt, overnightbacktest
        payload = body_of(payload)
        setup = payload.get("setup")
        if not isinstance(setup, dict):
            raise ValueError("Send the setup as an object.")
        # The same checks as Save, before the job starts.
        checked = OvernightBuy(scalper).set_settings({k: setup[k] for k in overnightbacktest.SETUP_KEYS if k in setup})
        underlying = checked["underlying"]
        start = datetime.strptime(date_of(payload.get("start"), "From"), "%Y-%m-%d").date()
        end = datetime.strptime(date_of(payload.get("end"), "To"), "%Y-%m-%d").date()
        today = market.now_ist().date()
        if start > end or end > today:
            raise ValueError("From must be before To, and To no later than today.")
        if (end - start).days > 366 * 10:
            raise ValueError("Test 10 years at most.")
        slippage, stored_only = _number(payload, "slippage_pct", 0.5), payload.get("stored_only") is not False
        contracts = derivatives.contracts(underlying)
        lot = contracts[0]["lot_size"] if contracts else opt.LOT_DEFAULT[underlying]

        def work(job):
            closes = []
            with contextlib.suppress(data.NoData, KeyError):
                frame = data.history("^INDIAVIX", fetch=fetch)["Close"].dropna()
                closes = [(stamp.date(), float(close)) for stamp, close in frame.items()]
            loaded: dict = {}

            def levels(day):
                if stored_only:
                    return _sim_spot(kite, fetch, underlying, day)
                if not loaded:
                    job.log("Loading index candles")
                    loaded["bars"] = _minute_range(kite, fetch, underlying, start, min(end + timedelta(days=12), today))
                bars, label = loaded["bars"]
                return (None, "") if bars is None else (bars[bars.index.normalize() == pd_ts(str(day)).normalize()], label)

            def progress(done, total):
                job.progress = {"done": done, "total": total}
            return overnightbacktest.run(
                checked, sim_history, chain_history, start=start, end=end, today=today, levels=levels, vix_closes=closes,
                holidays=frozenset(market.HOLIDAYS), lot_size=int(lot), slippage_pct=slippage, stored_only=stored_only,
                progress=progress, stopped=lambda: job.stop_requested)

        job = scan_runner.submit("overnight", f"Overnight buying backtest: {underlying}", work)
        return {"job": job.view()}

    @app.get("/api/overnight-buy/backtest/{job_id}.csv")
    def overnight_buy_backtest_csv(job_id: str):
        from . import overnightbacktest, taxreport as tax
        job = find_job(job_id)
        if job.kind != "overnight" or not job.result:
            raise HTTPException(404, "That backtest has no trades to download.")
        name = f"overnight-buying-{job.result['settings']['underlying']}-{job.result['start']}-to-{job.result['end']}.csv"
        return Response(tax.to_csv(overnightbacktest.csv_rows(job.result), overnightbacktest.CSV_FIELDS), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.put("/api/overnight-buy")
    def overnight_buy_settings(payload: dict):
        return {"settings": overnight_buy.set_settings(body_of(payload))}

    @app.post("/api/overnight-buy/exit")
    def overnight_buy_exit(payload: dict):
        return overnight_buy.exit_now(str(body_of(payload).get("id") or ""))

    @app.get("/api/scalper/emaretest")
    def scalper_emaretest(mode: str = "paper"):
        return emaretest_watch.view(scalp_mode(mode))

    @app.put("/api/scalper/emaretest")
    def scalper_emaretest_settings(payload: dict):
        return {"settings": emaretest_watch.set_settings(body_of(payload))}

    @app.post("/api/scalper/emaretest/take")
    def scalper_emaretest_take(payload: dict):
        payload = body_of(payload)
        lots = payload.get("lots")
        return emaretest_watch.take(scalp_mode(str(payload.get("mode"))), str(payload.get("id") or ""),
                                    int(lots) if lots else None)

    @app.get("/api/scalper/rules")
    def scalper_rules(mode: str = "paper"):
        return rules_watch.view(scalp_mode(mode))

    @app.put("/api/scalper/rules")
    def scalper_rules_settings(payload: dict):
        return {"settings": rules_watch.set_settings(body_of(payload))}

    @app.post("/api/scalper/rules/take")
    def scalper_rules_take(payload: dict):
        payload = body_of(payload)
        lots = payload.get("lots")
        return rules_watch.take(scalp_mode(str(payload.get("mode"))), str(payload.get("signal") or ""),
                                int(lots) if lots else None)

    @app.post("/api/scalper/rules/skip")
    def scalper_rules_skip(payload: dict | None = None):
        return rules_watch.skip(str((body_of(payload) if payload else {}).get("signal") or ""))

    @app.post("/api/scalper/emaretest/skip")
    def scalper_emaretest_skip(payload: dict | None = None):
        return emaretest_watch.skip(str((body_of(payload) if payload else {}).get("id") or ""))

    @app.post("/api/scalper/arm")
    def scalper_arm(payload: dict):
        payload = body_of(payload)
        return scalper.arm(scalp_mode(str(payload.get("mode"))), str(payload.get("phrase") or ""))

    @app.post("/api/scalper/disarm")
    def scalper_disarm(payload: dict):
        return scalper.disarm(scalp_mode(str(body_of(payload).get("mode"))))

    @app.put("/api/scalper/prefs")
    def scalper_prefs(payload: dict):
        return {"prefs": scalper.set_prefs(body_of(payload))}

    @app.post("/api/scalper/triggers")
    def scalper_trigger_add(payload: dict):
        return scalper.add_trigger(body_of(payload))

    @app.put("/api/scalper/triggers/{trigger_id}")
    def scalper_trigger_move(trigger_id: str, payload: dict):
        return scalper.move_trigger(trigger_id, body_of(payload).get("level"))

    @app.delete("/api/scalper/triggers/{trigger_id}")
    def scalper_trigger_cancel(trigger_id: str):
        return scalper.cancel_trigger(trigger_id)

    @app.post("/api/scalper/positions/{position_id}/exit")
    def scalper_exit(position_id: str):
        return scalper.exit(position_id)

    @app.post("/api/scalper/positions/{position_id}/reverse")
    def scalper_reverse(position_id: str, payload: dict | None = None):
        return scalper.reverse(position_id, payload or {})

    @app.put("/api/scalper/positions/{position_id}/levels")
    def scalper_levels(position_id: str, payload: dict):
        return scalper.set_levels(position_id, body_of(payload))

    @app.put("/api/scalper/positions/{position_id}/premium-levels")
    def scalper_premium_levels(position_id: str, payload: dict):
        return scalper.set_premium_levels(position_id, body_of(payload))

    @app.post("/api/scalper/exit-all")
    def scalper_exit_all(payload: dict):
        return scalper.exit_all(scalp_mode(str(body_of(payload).get("mode"))))

    @app.post("/api/scalper/cancel-orders")
    def scalper_cancel_orders(payload: dict):
        return scalper.cancel_orders(scalp_mode(str(body_of(payload).get("mode"))))

    @app.get("/api/md/quote")
    def md_quote(symbol: str = ""):
        """The last traded price of an NSE/BSE chart symbol, from the broker only."""
        instrument, raw, _ = chart_instrument(symbol)
        broker = chart_broker()
        if not raw:
            pair = kite_instrument(instrument)
            if not pair:
                raise MarketDataError(f"{broker} has no instrument for {instrument}.", broker)
            instrument = f"{pair[0]}:{pair[1]}"
        if not kite.connected:
            raise MarketDataError(f"Live prices come from your broker. Open Trade, press Connect and log in to {broker}.",
                                  broker, needs_login=True)
        try:
            price = kite.ltp([instrument]).get(instrument)
        except KiteError as exc:
            raise MarketDataError(f"{broker} could not give the live price. {str(exc)[:200]}", broker,
                                  needs_login=exc.needs_login) from exc
        if not price:
            raise MarketDataError(f"{broker} gave no live price for {instrument}.", broker)
        return {"price": price, "session": market.session_status()}

    # -- price alerts: a share, a future or a coin reaching a price, to the alert log and Telegram ----------
    def _india_prices(instruments: list[str]) -> dict:
        if not kite.connected:
            raise MarketDataError("connect and log in to your broker on the Trade tab", "Broker", needs_login=True)
        return kite.ltp(instruments)

    def _crypto_prices(symbols: list[str]) -> dict:
        return crypto_tickers(app.state.crypto, symbols)

    from .pricealerts import CONDITIONS as ALERT_CONDITIONS, MARKETS as ALERT_MARKETS, PriceAlerts
    app.state.price_alerts = PriceAlerts(home() / "price_alerts.json", desk.notifier.notify, _india_prices, _crypto_prices)
    features.engine("alerts", app.state.price_alerts, "trading")

    @app.get("/api/price-alerts")
    def price_alerts_list():
        return {**app.state.price_alerts.list(), "markets": ALERT_MARKETS, "conditions": ALERT_CONDITIONS,
                "telegram": bool(settings.get("alerts_enabled"))}

    @app.post("/api/price-alerts")
    def price_alerts_add(payload: dict):
        from .marketdata.crypto import pair as crypto_pair
        payload = body_of(payload)
        kind, current = str(payload.get("market", "")), None
        raw_symbol = str(payload.get("symbol") or "").strip()
        if kind == "crypto":
            instrument = crypto_pair(raw_symbol)[0]
            label = instrument
            with contextlib.suppress(Exception):
                got = app.state.price_alerts.crypto_prices([instrument]).get(instrument) or {}
                current = float(got["price"]) if got.get("price") else None
        elif kind == "india":
            instrument, raw, label = chart_instrument(raw_symbol)
            if not raw:
                found = kite_instrument(instrument)
                if not found:
                    raise ValueError(f"No broker instrument for {instrument}.")
                instrument = f"{found[0]}:{found[1]}"
                label = found[1] if found[0] == "NSE" else instrument
            if kite.connected:
                with contextlib.suppress(Exception):
                    value = kite.ltp([instrument]).get(instrument)
                    current = float(value) if value else None
        else:
            raise ValueError("Choose Indian market or Crypto")
        alert = app.state.price_alerts.add({**payload, "label": label}, instrument=instrument, current=current)
        return {"alert": alert, **app.state.price_alerts.list()}

    @app.delete("/api/price-alerts/{alert_id}")
    def price_alerts_remove(alert_id: str):
        if not re.fullmatch(r"[0-9a-f]{10}", alert_id) or not app.state.price_alerts.remove(alert_id):
            raise HTTPException(404, "no such alert")
        return app.state.price_alerts.list()

    @app.post("/api/price-alerts/clear")
    def price_alerts_clear():
        app.state.price_alerts.clear_done()
        return app.state.price_alerts.list()

    # -- Charts tab: watchlist, drawings, imported files, crypto paper trading ---------------------------
    @app.get("/api/md/watchlist")
    def md_watchlist():
        return {"items": app.state.chartstore.watchlist()}

    @app.put("/api/md/watchlist")
    def md_watchlist_set(payload: dict):
        return {"items": app.state.chartstore.set_watchlist(body_of(payload).get("items"))}

    @app.get("/api/md/prices")
    def md_prices():
        """The watchlist's last prices: crypto from the exchange, NSE/BSE from the broker, imports' last close."""
        off = ({"crypto", "delta"} if not settings.get("crypto_enabled") else set()) \
            | ({"forex"} if not settings.get("currency_enabled") else set())
        items = [i for i in app.state.chartstore.watchlist() if i["venue"] not in off]   # hidden markets: no fetches
        out: dict[str, dict] = {}
        crypto = [i["symbol"] for i in items if i["venue"] == "crypto"]
        if crypto:
            try:
                for symbol, value in crypto_tickers(app.state.crypto, crypto).items():
                    out[f"crypto:{symbol}"] = value
            except ValueError as exc:
                for symbol in crypto:
                    out[f"crypto:{symbol}"] = {"error": str(exc)}
        for symbol in [i["symbol"] for i in items if i["venue"] == "delta"]:
            try:
                out[f"delta:{symbol}"] = {"price": app.state.delta_feed.price(symbol)}
            except MarketDataError as exc:
                out[f"delta:{symbol}"] = {"error": str(exc)}
        forex = [i["symbol"] for i in items if i["venue"] == "forex"]
        for symbol in forex:
            try:
                out[f"forex:{symbol}"] = app.state.forex.tickers([symbol])[symbol.replace("/", "")]
            except (ValueError, KeyError) as exc:
                out[f"forex:{symbol}"] = {"error": str(exc)}
        india = [i["symbol"] for i in items if i["venue"] == "india"]
        if india:
            broker = chart_broker()
            names: dict[str, str] = {}
            for symbol in india:
                try:
                    instrument, raw, _ = chart_instrument(symbol)
                    if not raw:
                        pair = kite_instrument(instrument)
                        if not pair:
                            raise ValueError(f"{broker} has no instrument for {instrument}.")
                        instrument = f"{pair[0]}:{pair[1]}"
                    names[symbol] = instrument
                except (ValueError, MarketDataError) as exc:
                    out[f"india:{symbol}"] = {"error": str(exc)}
            if names and not kite.connected:
                for symbol in names:
                    out[f"india:{symbol}"] = {"error": f"Log in to {broker} for live prices."}
            elif names:
                try:
                    quotes = kite.quotes(sorted(set(names.values())))
                except Exception as exc:  # noqa: BLE001 - shown against each symbol
                    quotes, failure = {}, str(exc)[:160]
                else:
                    failure = f"{broker} gave no price."
                for symbol, instrument in names.items():
                    q = quotes.get(instrument) or {}
                    last = q.get("last_price")
                    close = (q.get("ohlc") or {}).get("close")
                    out[f"india:{symbol}"] = ({"price": float(last), "source": broker,
                                               "change_pct": (last / close - 1) * 100 if close else None}
                                              if last else {"error": failure})
        for item in items:
            if item["venue"] == "imported":
                try:
                    rows = app.state.imports.candles(item["symbol"], "1d")["candles"]
                    prev = rows[-2]["close"] if len(rows) > 1 else None
                    out[f"imported:{item['symbol']}"] = {"price": rows[-1]["close"], "source": "Imported file",
                                                         "change_pct": (rows[-1]["close"] / prev - 1) * 100 if prev else None,
                                                         "stale": True}
                except (ValueError, MarketDataError) as exc:
                    out[f"imported:{item['symbol']}"] = {"error": str(exc)}
        return {"prices": out, "session": market.session_status()}

    @app.get("/api/md/layout")
    def md_layout(view: str = "live"):
        return {"layout": app.state.chartstore.layout(view)}

    @app.put("/api/md/layout")
    def md_layout_set(payload: dict):
        body = body_of(payload)
        return {"layout": app.state.chartstore.set_layout(str(body.get("view", "")), body.get("layout"))}

    @app.get("/api/md/grid")
    def md_grid():
        return {"grid": app.state.chartstore.grid()}

    @app.put("/api/md/grid")
    def md_grid_set(payload: dict):
        return {"grid": app.state.chartstore.set_grid(body_of(payload).get("grid"))}

    @app.get("/api/md/drawings")
    def md_drawings(venue: str = "", symbol: str = ""):
        return {"items": app.state.chartstore.drawings(venue, symbol)}

    @app.put("/api/md/drawings")
    def md_drawings_set(payload: dict):
        body = body_of(payload)
        return {"items": app.state.chartstore.set_drawings(str(body.get("venue", "")), body.get("symbol"), body.get("items"))}

    @app.get("/api/md/imports")
    def md_imports():
        return {"items": app.state.imports.list()}

    @app.post("/api/md/imports")
    def md_import(payload: dict):
        body = body_of(payload)
        return app.state.imports.save(str(body.get("symbol", "")), str(body.get("text", "")))

    @app.delete("/api/md/imports/{symbol}")
    def md_import_delete(symbol: str):
        app.state.imports.delete(symbol)
        return {"items": app.state.imports.list()}

    # -- replay charts: past candles one at a time, practice trades kept apart from paper and live -------------
    def replay_charges(session: dict, trade: dict) -> float:
        """Round-trip charges of a practice trade as the paper desk would book them."""
        from . import sizing
        from .cryptopaper import FEE as CRYPTO_FEE
        qty, entry, exit_price = trade["qty"], trade["entry"], trade["exit"]
        if session["venue"] == "crypto":
            return (entry + exit_price) * qty * CRYPTO_FEE
        side = "BUY" if trade["side"] == "long" else "SELL"
        if session["venue"] == "imported":
            exchange, tradingsymbol = "NSE", session["symbol"]
        else:
            if session["symbol"].startswith("IDX:"):
                return 0.0                      # an index is not traded; practice on it has no charges
            instrument, raw, _ = chart_instrument(session["symbol"])
            if raw:
                exchange, tradingsymbol = instrument.split(":", 1)
            else:
                pair = kite_instrument(instrument)
                if not pair:
                    return 0.0
                exchange, tradingsymbol = pair
        derivative = exchange in ("NFO", "BFO", "MCX")
        product = "NRML" if derivative else ("MIS" if trade["product"] == "intraday" else "CNC")
        return sizing.round_trip_charges(side, max(1, int(round(qty))), entry, exit_price, product, exchange,
                                         tradingsymbol)

    app.state.replays = replay_module.ReplayStore(home() / "replay_sessions.json", replay_charges)

    def replay_rows(venue: str, symbol: str, tf: str, cut: int, warm: int, ahead: int) -> tuple[dict, list[dict]]:
        """(chart info, candles) around ``cut`` for a replay, from the same source as the live chart."""
        seconds = CHART_TIMEFRAMES[tf]["seconds"]
        if venue == "crypto":
            from .marketdata.crypto import pair as crypto_pair
            pair_symbol, coin, name, _ = crypto_pair(symbol)
            first = cut - market_ist_offset() - warm * seconds
            rows = app.state.crypto.binance.history(pair_symbol, tf, first, warm + ahead)
            info = {"symbol": pair_symbol, "name": f"{name} ({coin}/USDT)", "source": "Binance",
                    "session_offset": market_ist_offset(),
                    "anchor": (4 * 86400 + market_ist_offset()) if tf == "1w" else market_ist_offset()}
            return info, rows
        if venue == "imported":
            out = app.state.imports.history(symbol, tf)
            return {k: v for k, v in out.items() if k != "candles"}, out["candles"]
        instrument, raw, name = chart_instrument(symbol)
        broker = chart_broker()
        if not kite.connected:
            raise MarketDataError("Replay of NSE/BSE charts uses your broker's history. Open Trade, press Connect "
                                  f"and log in to {broker}.", broker, needs_login=True)
        interval, merge = md_broker.BASE[tf]
        at = pd.Timestamp(cut, unit="s")
        today = pd.Timestamp(market.now_ist().replace(tzinfo=None)).normalize()
        first = (at - pd.Timedelta(days=replay_module.WARM_DAYS[tf])) if warm else at
        last = min(at + pd.Timedelta(days=replay_module.AHEAD_DAYS[tf]), today)
        continuous = interval == "1d" and (raw and instrument.split(":", 1)[0] in ("NFO", "BFO", "MCX")
                                           and instrument.endswith("FUT"))
        try:
            frame = data.kite_range(kite, instrument, interval, first.strftime("%Y-%m-%d"), last.strftime("%Y-%m-%d"),
                                    raw=raw, continuous=continuous)
        except data.NoData as exc:
            raise MarketDataError(f"{broker} has no candles for this replay: {exc}", broker) from exc
        except KiteError as exc:
            raise MarketDataError(f"{broker} could not serve the replay. {str(exc)[:200]}", broker,
                                  needs_login=exc.needs_login) from exc
        if merge == "week":
            frame = md_weekly(frame)
        elif merge:
            frame = data.resample(frame, merge)
        info = {"symbol": symbol.strip().upper(), "name": name, "source": broker, "session_offset": 0,
                "anchor": md_broker.ANCHOR.get(tf, md_broker.SESSION_OPEN)}
        notes = []
        if frame.attrs.get("adjusted"):
            notes.append("Prices before " + ", ".join(d for d, _ in frame.attrs["adjusted"])
                         + " were adjusted for a split or bonus.")
        info["notes"] = notes
        return info, md_rows(frame, limit=None)

    def market_ist_offset() -> int:
        from .marketdata import IST_OFFSET
        return IST_OFFSET

    @app.get("/api/md/replay")
    def md_replay(venue: str = "india", symbol: str = "", tf: str = "5m", start: str = "", after: int | None = None):
        """Candles for a replay: a warm-up before ``start`` and the candles after it (``start_index`` is how many
        are shown at first). ``start=random`` picks a random date (blind mode). ``after`` (a bar time) loads the
        next candles once a replay reaches the end of what it has."""
        if not settings.get("charts_enabled"):
            raise ValueError("Charts are switched off in Settings.")
        if venue not in ("india", "crypto", "imported"):
            raise ValueError("venue must be india, crypto or imported")
        if tf not in CHART_TIMEFRAMES:
            raise ValueError("unknown candle size")
        if not symbol.strip():
            raise ValueError("Enter a symbol.")
        today = pd.Timestamp(market.now_ist().replace(tzinfo=None))
        seconds = CHART_TIMEFRAMES[tf]["seconds"]
        if after is not None:
            info, rows = replay_rows(venue, symbol, tf, int(after) + 1, 0, replay_module.AHEAD_BARS)
            rows = [r for r in rows if r["time"] > int(after)][:replay_module.AHEAD_BARS]
            return {**info, "candles": rows, "start_index": 0, "seconds": seconds, "tf": tf, "market": venue,
                    "live": {"kind": "none"}, "more": bool(rows) and rows[-1]["time"] + seconds < epoch_now(today)}
        rng = random.Random()
        tries = 4 if start == "random" else 1
        span = None
        if start == "random" and venue == "imported":
            whole = app.state.imports.history(symbol, tf)["candles"]
            if len(whole) < 120:
                raise ValueError("This imported file is too short for a random replay.")
            span = (pd.Timestamp(whole[60]["time"], unit="s"), pd.Timestamp(whole[-60]["time"], unit="s"))
        problem = ""
        for _ in range(tries):
            if start == "random":
                stamp = replay_module.random_start(venue, tf, today, rng, *(span or (None, None)))
            else:
                stamp = replay_module.parse_start(start, tf, venue)
                replay_module.check_start(stamp, venue, tf, today)
            cut = replay_module.epoch(stamp)
            info, rows = replay_rows(venue, symbol, tf, cut, replay_module.WARM_BARS, replay_module.AHEAD_BARS)
            candles, shown = replay_module.window(rows, cut, seconds)
            if shown >= 20 and len(candles) - shown >= 20:
                notes = list(info.pop("notes", []) or [])
                if shown < 100:
                    notes.append(f"Only {shown} candles before the start: long indicators need a while to settle.")
                return {**info, "candles": candles, "start_index": shown, "start": cut, "seconds": seconds,
                        "tf": tf, "market": venue, "notes": notes, "live": {"kind": "none"},
                        "more": candles[-1]["time"] + seconds < epoch_now(today)}
            problem = (f"{shown} candles before {stamp:%d %b %Y %H:%M} and {len(candles) - shown} after it"
                       if candles else f"no candles around {stamp:%d %b %Y}")
        raise ValueError(f"Not enough history to replay from there ({problem}). "
                         + ("Try again for another date, or another stock." if start == "random"
                            else "Pick another date; it may be before this stock listed, or a holiday stretch."))

    def epoch_now(today: pd.Timestamp) -> int:
        return replay_module.epoch(today)

    @app.get("/api/replay/sessions")
    def replay_sessions():
        return app.state.replays.list()

    @app.post("/api/replay/sessions")
    def replay_session_save(payload: dict):
        return {"session": app.state.replays.save(body_of(payload)), **app.state.replays.list()}

    @app.get("/api/replay/sessions/{sid}")
    def replay_session_get(sid: str):
        try:
            found = app.state.replays.get(sid)
        except KeyError:
            raise HTTPException(404, "no such practice session") from None
        if found.get("blind") and not found.get("ended"):
            found = {**found, "symbol": "Hidden", "name": "Hidden until you end it"}
        return {"session": found}

    @app.delete("/api/replay/sessions/{sid}")
    def replay_session_delete(sid: str):
        if not app.state.replays.delete(sid):
            raise HTTPException(404, "no such practice session")
        return app.state.replays.list()

    def paper_routes(prefix: str, book_of) -> None:
        """The paper book API: /api/cpaper (crypto, USDT) and /api/fxpaper (currencies, rupees). Practice only."""

        @app.get(f"/api/{prefix}")
        def paper_view():
            return book_of().view()

        @app.post(f"/api/{prefix}/order")
        def paper_order(payload: dict):
            result = book_of().place(body_of(payload))
            return {**result, "book": book_of().view()}

        @app.delete(f"/api/{prefix}/order/{{order_id}}")
        def paper_cancel(order_id: str):
            book_of().cancel(order_id)
            return book_of().view()

        @app.post(f"/api/{prefix}/reset")
        def paper_reset(payload: dict):
            return book_of().reset(body_of(payload).get("balance"))

        @app.post(f"/api/{prefix}/protect")
        def paper_protect(payload: dict):
            bracket = book_of().protect(body_of(payload))
            return {"bracket": bracket, "book": book_of().view()}

        @app.put(f"/api/{prefix}/bracket/{{bracket_id}}")
        def paper_bracket_change(bracket_id: str, payload: dict):
            bracket = book_of().change_bracket(bracket_id, body_of(payload))
            return {"bracket": bracket, "book": book_of().view()}

        @app.delete(f"/api/{prefix}/bracket/{{bracket_id}}")
        def paper_bracket_cancel(bracket_id: str):
            book_of().cancel_bracket(bracket_id)
            return book_of().view()

    paper_routes("cpaper", lambda: app.state.cpaper)
    paper_routes("fxpaper", lambda: app.state.fxpaper)
    paper_routes("dpaper", lambda: app.state.dpaper)
    paper_routes("dopaper", lambda: app.state.dopaper)

    # -- orders from the chart (NSE/BSE): a buy with its stoploss and target, moved by dragging its lines ------
    app.state.chart_orders = chart_orders

    def chart_order_instrument(symbol: str) -> tuple[str, str]:
        symbol = (symbol or "").strip().upper()
        if not symbol:
            raise ValueError("Enter a symbol.")
        if symbol.startswith("IDX:"):
            raise ValueError("An index cannot be bought or sold. Open a share to trade it from the chart.")
        if symbol.replace("/", "") in FX_SYMBOLS:
            raise ValueError(f"{symbol} is for learning only: gold and currencies can be traded with practice money "
                             f"on the Currencies chart, never for real from the desk.")
        if ":" in symbol:
            exchange, name = symbol.split(":", 1)
            if exchange not in ("NSE", "BSE"):
                raise ValueError("Chart orders are for NSE and BSE shares and index futures.")
            return exchange, name
        pair = kite_instrument(symbol_of(symbol))
        if not pair:
            raise ValueError(f"{symbol} is not an NSE/BSE share that can be ordered.")
        return pair[0], pair[1]

    ROLL_DAYS = 3        # an index chart trades the near-month future, or the next one within 3 days of expiry

    def index_chart(symbol: str) -> str | None:
        """The Kite name of the index a chart shows (``IDX:nifty50`` or ``NSE:NIFTY 50``), or None for a share."""
        from . import options as opt

        symbol = (symbol or "").strip().upper()
        if symbol.startswith("IDX:"):
            entry = indices.entry(symbol[4:].lower())
            if entry is None:
                raise ValueError("No such index.")
            spot_key = (indices.kite_name(entry[0]) or "").upper()
            if spot_key not in opt.SPOT.values():        # Kite's names not read yet: the catalogue's names
                spot_key = next((f"{x}:{n.upper()}" for n in entry[4] for x in ("NSE", "BSE")
                                 if f"{x}:{n.upper()}" in opt.SPOT.values()), spot_key or f"NSE:{entry[4][0].upper()}")
            return spot_key
        if symbol in opt.SPOT.values():
            return symbol
        names = {f"{x}:{n.upper()}" for e in indices.entries() for n in e[4] for x in ("NSE", "BSE")}
        return symbol if symbol in names else None

    def chart_index_future(symbol: str) -> dict:
        """The future an index chart trades: its contract, the index and future prices, and the basis (future minus
        index) by which chart levels on the index are moved to the future."""
        from . import options as opt

        spot_key = index_chart(symbol)
        underlying = next((u for u, key in opt.SPOT.items() if key == spot_key), None)
        if not underlying:
            raise ValueError("This index has no futures to trade. Index futures trade for NIFTY, BANKNIFTY, FINNIFTY, "
                             "MIDCPNIFTY, NIFTYNXT50, SENSEX and BANKEX.")
        if derivatives.stale() and kite.connected:
            with contextlib.suppress(KiteError):
                derivatives.refresh()
        today = market.now_ist().date()
        rows = [c for c in derivatives.futures() if c["underlying"] == underlying]
        future = next((c for c in rows if (pd_ts(c["expiry"]).date() - today).days >= ROLL_DAYS), rows[0] if rows else None)
        if future is None:
            raise ValueError(f"Kite has listed no {underlying} futures yet. Connect Kite and refresh F&O.")
        fut_key = f"{future['exchange']}:{future['tradingsymbol']}"
        fut_ltp, spot_ltp = desk.last_price(fut_key)[0], desk.last_price(spot_key)[0]
        basis = round(fut_ltp - spot_ltp, 2) if fut_ltp and spot_ltp else None
        return {"chart": spot_key, "underlying": underlying, "spot": spot_key, "spot_price": spot_ltp,
                "exchange": future["exchange"], "tradingsymbol": future["tradingsymbol"], "expiry": future["expiry"],
                "lot_size": int(future.get("lot_size") or 1), "future_price": fut_ltp, "basis": basis}

    def shifted(payload: dict, basis: float) -> dict:
        """Chart levels drawn on an index, moved onto its future."""
        out = dict(payload)
        for key in ("stop", "target", "trigger", "price", "entry"):
            value = out.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
                out[key] = market.round_to_tick(value + basis)
        split = out.get("split")
        if isinstance(split, dict) and isinstance(split.get("target"), (int, float)) and split["target"] > 0:
            out["split"] = {**split, "target": market.round_to_tick(split["target"] + basis)}
        return out

    @app.get("/api/chart-orders")
    def chart_orders_list(symbol: str = ""):
        if not symbol:
            return chart_orders.view()
        if index_chart(symbol):
            try:
                future = chart_index_future(symbol)
            except ValueError as exc:
                return {**chart_orders.view(chart=index_chart(symbol)), "future": None, "index_error": str(exc)}
            return {**chart_orders.view(chart=future["chart"]), "future": future,
                    "exchange": future["exchange"], "tradingsymbol": future["tradingsymbol"]}
        exchange, name = chart_order_instrument(symbol)
        return {**chart_orders.view(exchange, name), "exchange": exchange, "tradingsymbol": name}

    @app.post("/api/chart-orders/preview")
    def chart_order_preview(payload: dict):
        payload = body_of(payload)
        symbol = str(payload.get("symbol", ""))
        future = None
        if index_chart(symbol):
            future = chart_index_future(symbol)
            if future["basis"] is None:
                raise ValueError(f"No price for {future['tradingsymbol']} or the index yet, so the chart levels cannot "
                                 f"be moved onto the future. Connect Kite and try again.")
            payload = shifted(payload, future["basis"])
            exchange, name = future["exchange"], future["tradingsymbol"]
        else:
            exchange, name = chart_order_instrument(symbol)
        order = {"exchange": exchange, "tradingsymbol": name, "side": payload.get("side"),
                 "quantity": payload.get("quantity"), "product": payload.get("product", "MIS"),
                 "order_type": payload.get("order_type", "LIMIT"), "price": payload.get("price") or 0,
                 "short": payload.get("short") is True}
        review = chart_orders.preview({"mode": str(payload.get("mode", "paper")), "order": order,
                                       "stop": payload.get("stop"), "target": payload.get("target"),
                                       "trigger": payload.get("trigger"), "split": payload.get("split"),
                                       "trail": payload.get("trail"), "breakeven": payload.get("breakeven"),
                                       "stop_buffer_pct": payload.get("stop_buffer_pct"),
                                       "chart": future["chart"] if future else None,
                                       "basis": future["basis"] if future else None})
        return {**review, "future": future}

    @app.post("/api/chart-orders/size")
    def chart_order_size(payload: dict):
        """Quantity for a ₹ risk per trade, and reward to risk before and after charges, for the ticket."""
        from .chartorders import ratio_after_charges, size_for_risk

        payload = body_of(payload)
        symbol = str(payload.get("symbol", ""))
        lot, future = 1, None
        if index_chart(symbol):
            future = chart_index_future(symbol)
            payload = shifted(payload, future["basis"] or 0.0)
            exchange, name, lot, product = future["exchange"], future["tradingsymbol"], future["lot_size"], "NRML"
        else:
            exchange, name = chart_order_instrument(symbol)
            product = "MIS" if str(payload.get("product", "MIS")).upper() == "MIS" else "CNC"
        side = "SELL" if str(payload.get("side", "BUY")).upper() in ("SELL", "SHORT") else "BUY"

        def price(key):
            v = payload.get(key)
            return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0 else None

        entry, stop, target = price("entry"), price("stop"), price("target")
        if not entry or not stop or (stop >= entry if side == "BUY" else stop <= entry):
            raise ValueError("Set an entry and a stoploss on the loss side of it.")
        factor = ChartOrders.desk_multiplier(exchange, name)
        rupees, quantity = price("risk"), None
        if rupees:
            quantity = size_for_risk(rupees, side, entry, stop, lot, product, exchange, name, factor)
        given = payload.get("quantity")
        q = quantity if quantity else int(given) if isinstance(given, (int, float)) and not isinstance(given, bool) and given > 0 else lot
        rr = ratio_after_charges(side, q, entry, stop, target, product, exchange, name, factor) if target else None
        from .sizing import trade_risk

        return {"quantity": quantity, "lot": lot, "for_quantity": q,
                "loss": round(trade_risk(side, q, entry, stop, product, exchange, name, factor), 2),
                "reward": rr, "future": future}

    @app.post("/api/chart-orders/place")
    def chart_order_place(payload: dict):
        payload = body_of(payload)
        return chart_orders.place(str(payload.get("token", "")), str(payload.get("phrase", "")))

    def onto_future(item_id: str, payload: dict) -> dict:
        """A dragged line on an index chart: move it onto the future by the basis the order was placed with."""
        item = next((i for i in chart_orders.view()["items"] if i["id"] == item_id), None)
        if item and item.get("chart") and item.get("basis") is not None:
            return shifted(payload, float(item["basis"]))
        return payload

    @app.post("/api/chart-orders/{item_id}/change/preview")
    def chart_order_change_preview(item_id: str, payload: dict):
        return chart_orders.change_preview(item_id, onto_future(item_id, body_of(payload)))

    @app.post("/api/chart-orders/{item_id}/change")
    def chart_order_change(item_id: str, payload: dict):
        return chart_orders.change(str(body_of(payload).get("token", "")))

    @app.delete("/api/chart-orders/{item_id}")
    def chart_order_remove(item_id: str):
        return chart_orders.remove(item_id)

    # -- crypto algos on Delta Exchange India ---------------------------------------------------------

    @app.get("/api/delta-algos")
    def delta_algo_list():
        cfg = settings.get("delta_exchange")
        return {"algos": algo_ratios.attach("delta", delta_algos.list()), "inr_rate": delta_algos.rate(), "testnet": bool(cfg.get("testnet")),
                "has_keys": bool(cfg.get("api_key") and cfg.get("api_secret")),
                "live_enabled": bool(settings.get("live_enabled"))}

    @app.get("/api/delta/contracts")
    def delta_contracts():
        try:
            return {"contracts": delta_algos.client().perpetuals()[:150]}
        except DeltaError as exc:
            raise ValueError(str(exc)) from None

    @app.get("/api/delta/contract")
    def delta_contract(symbol: str):
        client = delta_algos.client()
        try:
            product, price = client.product(symbol), client.price(symbol)
        except DeltaError as exc:
            raise ValueError(str(exc)) from None
        rate = delta_algos.rate()
        return {**product, "price": price, "inr_rate": rate,
                "one_contract_usd": product["contract_value"] * price,
                "one_contract_inr": round(product["contract_value"] * price * rate, 2)}

    @app.post("/api/delta/check")
    def delta_check():
        """Try the saved key: the wallet, as Delta reports it."""
        try:
            wallet = delta_algos.client().wallet()
        except DeltaError as exc:
            return {"ok": False, "error": str(exc)}
        rate = delta_algos.rate()
        return {"ok": True, "wallet": wallet, "balance_inr": round(wallet["balance"] * rate, 2),
                "available_inr": round(wallet["available"] * rate, 2)}

    @app.post("/api/delta/backtest")
    def delta_backtest(payload: dict):
        """Backtest a crypto algo on Delta's candles, trading as the live algo does."""
        import pandas as pd

        from . import deltabacktest
        from .delta import RESOLUTIONS
        body = body_of(payload)
        cfg = delta_algos._config({**body, "name": "Backtest", "mode": "paper"}, own_id="backtest")
        try:
            start = pd.Timestamp(str(body.get("from", "")))
            end = pd.Timestamp(str(body.get("to", ""))) + pd.Timedelta(days=1)
        except ValueError:
            raise ValueError("Give the From and To dates.") from None
        if not start < end:
            raise ValueError("From must be before To.")
        step = RESOLUTIONS[cfg["interval"]] * 60
        ist = pd.Timedelta(hours=5, minutes=30)
        utc_start = (start - ist).timestamp() - step * deltabacktest.WARMUP_BARS
        utc_end = min((end - ist).timestamp(), market.now_ist().timestamp())
        try:
            product = app.state.delta_public.product(cfg["symbol"])
            bars = app.state.delta_public.candles_range(cfg["symbol"], cfg["interval"], utc_start, utc_end)
        except DeltaError as exc:
            raise ValueError(str(exc)) from None
        bars = bars[bars.index + pd.Timedelta(seconds=step) <= market.now_ist().replace(tzinfo=None)]
        if len(bars) < 50:
            raise ValueError(f"Delta has only {len(bars)} {cfg['interval']} candles for {cfg['symbol']} in that period.")
        strategy = library.strategy(cfg["strategy"])
        held = strategy.signal(bars, cfg["params"])
        cfg["risk_free_rate_pct"] = float(settings.get("risk_free_rate_pct"))
        out = deltabacktest.run(bars, held, cfg, product, delta_algos.rate(), start)
        shown = bars[bars.index >= start]
        return {**out, "config": cfg, "candles": len(shown),
                "first": shown.index[0].strftime("%d %b %Y %H:%M") if len(shown) else None,
                "last": shown.index[-1].strftime("%d %b %Y %H:%M") if len(shown) else None}

    @app.get("/api/delta/pnl")
    def delta_pnl():
        """The crypto P&L page: every crypto algo's booked P&L (paper and live) and, with a key, the Delta account."""
        rate = delta_algos.rate()
        algos_now = delta_algos.list()
        account = None
        if delta_algos.client().has_keys:
            client = delta_algos.client()
            account = {"error": None}
            try:
                wallet = client.wallet()
                positions = deltatrade.positions(client, rate)
                fills = client.fills(50)
                for f in fills:
                    f["commission_inr"] = round(f["commission"] * rate, 2)
                account.update(wallet=wallet, balance_inr=round(wallet["balance"] * rate, 2),
                               available_inr=round(wallet["available"] * rate, 2), positions=positions, fills=fills,
                               testnet=client.testnet)
            except DeltaError as exc:
                account["error"] = str(exc)
        rows = []
        for mode in ("paper", "live"):
            mine = [a for a in algos_now if a["mode"] == mode]
            rows.append({"mode": mode, "booked_inr": round(sum(a["realised_inr"] for a in mine), 2),
                         "today_inr": round(sum(a["day_inr"] for a in mine), 2),
                         "trades": sum(len(a["trades"]) for a in mine), "algos": len(mine)})
        def summary(book):
            out = {k: book.get(k) for k in ("equity", "pnl", "pnl_pct", "realized", "fees", "start")}
            out["positions"] = len(book["positions"])
            return out
        return {"rate": rate, "totals": rows, "algos": algos_now, "account": account,
                "chart_paper": summary(app.state.dpaper.view()), "options_paper": summary(app.state.dopaper.view())}

    # -- Delta options: chain, payoff, paper and live orders ------------------------------------------------
    @app.get("/api/delta/options/chain")
    def delta_option_chain(underlying: str = "BTC", expiry: str = ""):
        out = deltaoptions.chain(app.state.delta_public, underlying, expiry or None)
        first = next((side["symbol"] for r in out["rows"] for side in (r["call"], r["put"]) if side), None)
        try:
            cv = app.state.delta_public.product(first)["contract_value"] if first else None
        except DeltaError:
            cv = None
        return {**out, "rate": delta_algos.rate(), "contract_value": cv}

    @app.post("/api/delta/options/payoff")
    def delta_option_payoff(payload: dict):
        body = body_of(payload)
        try:
            spot = float(body.get("spot"))
        except (TypeError, ValueError):
            raise ValueError("spot must be a number") from None
        return {**deltaoptions.payoff(list(body.get("legs") or []), spot), "rate": delta_algos.rate()}

    @app.post("/api/delta/options/order/preview")
    def delta_option_preview(payload: dict):
        return deltaoptions.preview(delta_algos.client(), body_of(payload), delta_algos.rate())

    @app.post("/api/delta/options/order")
    def delta_option_order(payload: dict):
        """A real Delta option order (typed phrase required)."""
        return deltaoptions.place(delta_algos.client(), body_of(payload), delta_algos.rate(),
                                  bool(settings.get("live_enabled")))

    @app.post("/api/delta/options/close")
    def delta_option_close(payload: dict):
        return deltaoptions.close(delta_algos.client(), str(body_of(payload).get("symbol", "")),
                                  bool(settings.get("live_enabled")))

    @app.get("/api/delta/positions")
    def delta_positions():
        """The Delta account's open positions, for the chart's live ticket."""
        client = delta_algos.client()
        try:
            return {"positions": deltatrade.positions(client, delta_algos.rate()), "keys": client.has_keys,
                    "live_enabled": bool(settings.get("live_enabled"))}
        except DeltaError as exc:
            return {"positions": [], "keys": client.has_keys, "error": str(exc)}

    @app.post("/api/delta/order/preview")
    def delta_order_preview(payload: dict):
        return deltatrade.preview(delta_algos.client(), delta_algos.list(), body_of(payload), delta_algos.rate())

    @app.post("/api/delta/order")
    def delta_order(payload: dict):
        """A real Delta order from the chart (typed phrase required)."""
        return deltatrade.place(delta_algos.client(), delta_algos.list(), body_of(payload), delta_algos.rate(),
                                bool(settings.get("live_enabled")))

    @app.post("/api/delta/close")
    def delta_close(payload: dict):
        return deltatrade.close(delta_algos.client(), delta_algos.list(), str(body_of(payload).get("symbol", "")),
                                bool(settings.get("live_enabled")))

    @app.post("/api/delta-algos")
    def delta_algo_create(payload: dict):
        return delta_algos.create(body_of(payload))

    @app.put("/api/delta-algos/{algo_id}")
    def delta_algo_update(algo_id: str, payload: dict):
        return delta_algos.update(algo_id, body_of(payload))

    @app.post("/api/delta-algos/{algo_id}/start")
    def delta_algo_start(algo_id: str, payload: dict):
        return delta_algos.set_enabled(algo_id, True, str(body_of(payload).get("phrase", "")))

    @app.post("/api/delta-algos/{algo_id}/stop")
    def delta_algo_stop(algo_id: str):
        return delta_algos.set_enabled(algo_id, False)

    @app.post("/api/delta-algos/{algo_id}/run")
    def delta_algo_run(algo_id: str):
        return delta_algos.evaluate(algo_id, force=True)

    @app.post("/api/delta-algos/{algo_id}/exit")
    def delta_algo_exit(algo_id: str):
        return delta_algos.request_exit(algo_id)

    @app.post("/api/delta-algos/{algo_id}/clear")
    def delta_algo_clear(algo_id: str):
        return delta_algos.forget_position(algo_id)

    @app.delete("/api/delta-algos/{algo_id}")
    def delta_algo_delete(algo_id: str):
        delta_algos.delete(algo_id)
        algo_pnl.forget(f"delta:{algo_id}")
        return {"ok": True}

    @app.get("/api/algos")
    def algo_list():
        rows = algos.list()
        for row in rows:
            if row["position"]:
                with contextlib.suppress(Exception):
                    legs = desk.ledger.legs(f"algo:{row['name']}", modes=(row["mode"],))
                    row["pnl_line"] = algo_pnl.running(f"stock:{row['id']}", next(
                        (g["opened_at"] for g in legs if g["status"] == "Active"), None))
        return {"algos": algo_ratios.attach("stock", rows), "run_after_ist": "15:50"}

    @app.get("/api/algo-pnl/{kind}/{algo_id}")
    def algo_pnl_line(kind: str, algo_id: str, trade: str | None = None):
        """One trade's P&L from entry to now or its close; the latest trade when none is named."""
        if kind not in ("stock", "fno"):
            raise AlgoError("no such algo")
        return algo_pnl.view(f"{kind}:{algo_id}", trade or None)

    @app.post("/api/algos")
    def algo_create(payload: dict):
        return algos.create(body_of(payload))

    @app.put("/api/algos/{algo_id}")
    def algo_update(algo_id: str, payload: dict):
        return algos.update(algo_id, body_of(payload))

    def algo_detail(algo: dict, source: str, orders: list[dict]) -> dict:
        """What one algo bought and sold, at what price, its booked and open P&L, and its orders still out."""
        if algo["mode"] == "live":
            with contextlib.suppress(Exception):
                desk.sync_live_fills()
        algo_ratios.attach("stock" if source.startswith("algo:") else "fno", [algo])
        legs = desk.ledger.legs(source, lambda instrument: desk.last_price(instrument)[0])
        held = [g for g in legs if g["status"] == "Active"]
        priced = [g["unrealized"] for g in held if g["unrealized"] is not None]
        unrealized = round(sum(priced), 2) if len(priced) == len(held) else None     # a held leg without a price
        realized = round(sum(g["realized"] for g in legs), 2)
        return {"algo": algo, "legs": legs, "orders": orders, "can_edit": not (algo["enabled"] and algo["mode"] == "live"),
                "daily": peaks.source(algo["mode"], source),
                "totals": {"realized": realized, "unrealized": unrealized,
                           "total": None if unrealized is None else round(realized + unrealized, 2),
                           "charges": round(sum(g["charges"] for g in legs), 2), "held": len(held),
                           "closed": len(legs) - len(held)}}

    @app.get("/api/algos/{algo_id}/detail")
    def algo_detail_view(algo_id: str):
        algo = next((a for a in algos.list() if a["id"] == algo_id), None)
        if algo is None:
            raise AlgoError("no such algo")
        orders = []
        if algo["pending"]:
            p = algo["pending"]
            orders.append({"symbol": algo["symbol"], "side": p["side"], "quantity": p["quantity"], "price": p["price"],
                           "order_id": p["order_id"], "status": "Sent, waiting to fill", "time_ist": p["placed"]})
        if algo["queued"]:
            q = algo["queued"]
            orders.append({"symbol": algo["symbol"], "side": q["side"], "quantity": None, "price": None, "order_id": None,
                           "status": "Waiting for the trade window", "time_ist": None})
        if algo["protect"]:
            orders.append({"symbol": algo["symbol"], "side": "SELL", "quantity": algo["position"], "price": algo.get("stop_level"),
                           "order_id": algo["protect"], "status": "Target / stoploss order (GTT) active", "time_ist": None})
        return algo_detail(algo, f"algo:{algo['name']}", orders)

    @app.post("/api/algos/{algo_id}/start")
    def algo_start(algo_id: str, payload: dict):
        return algos.set_enabled(algo_id, True, str(body_of(payload).get("phrase", "")))

    @app.post("/api/algos/{algo_id}/stop")
    def algo_stop(algo_id: str):
        return algos.set_enabled(algo_id, False)

    @app.post("/api/algos/{algo_id}/run")
    def algo_run(algo_id: str):
        return algos.evaluate(algo_id, force=True)

    @app.post("/api/algos/{algo_id}/clear")
    def algo_clear(algo_id: str):
        cleared = algos.forget_position(algo_id)
        algo_pnl.finish_open(f"stock:{algo_id}", "position cleared by hand")
        return cleared

    @app.delete("/api/algos/{algo_id}")
    def algo_delete(algo_id: str):
        algos.delete(algo_id)
        algo_pnl.forget(f"stock:{algo_id}")
        return {"ok": True}

    @app.post("/api/algos/{algo_id}/exit")
    def algo_exit(algo_id: str):
        return algos.request_exit(algo_id)

    @app.post("/api/algo-exits")
    def algo_exit_many(payload: dict):
        """Exit several algos at once: the ids given (``stock`` and ``fno`` lists), or every algo of ``mode``
        (paper, live or all) that holds something. Each is closed as its own Exit button would; one that cannot be
        closed now does not stop the others."""
        body = body_of(payload)
        mode = str(body.get("mode") or "")
        if mode and mode not in ("paper", "live", "all"):
            raise ValueError("mode must be paper, live or all")
        if mode:
            stock = [a["id"] for a in algos.list() if (mode == "all" or a["mode"] == mode)
                     and (a["position"] or a["pending"]) and not a.get("exit_requested")]
            fno = [a["id"] for a in fno_algos.list() if (mode == "all" or a["mode"] == mode)
                   and a["book"] and not a.get("exit_requested")]
        else:
            stock = [str(i) for i in body.get("stock") or []]
            fno = [str(i) for i in body.get("fno") or []]
        if len(stock) + len(fno) > 100:
            raise ValueError("too many algos in one request")
        out = []
        for kind, ids, engine in (("fno", fno, fno_algos), ("stock", stock, algos)):
            for algo_id in ids:
                try:
                    algo = engine.request_exit(algo_id, "Exit pressed (several at once)")
                    out.append({"kind": kind, "id": algo_id, "name": algo["name"], "ok": True, "status": algo["status"]})
                except (AlgoError, ValueError, KiteError, OrderRejected) as exc:
                    out.append({"kind": kind, "id": algo_id, "ok": False, "error": str(exc)})
        return {"results": out}

    @app.post("/api/algos/{algo_id}/release")
    def algo_release(algo_id: str):
        return algos.release_hold(algo_id)

    @app.post("/api/fno-algos/{algo_id}/release")
    def fno_algo_release(algo_id: str):
        return fno_algos.release_hold(algo_id)

    # -- supervisor: watches the algos, may hold entries or close positions, never opens one ----

    @app.get("/api/supervisor")
    def supervisor_status():
        return supervisor.status()

    @app.post("/api/supervisor/review")
    def supervisor_review():
        return supervisor.review(background=True)

    @app.post("/api/explain")
    def explain_view(payload: dict):
        """Explain this: the option chain or OI map the page shows, in plain English or Hindi (describe only)."""
        from . import explain as ex

        def ask(prompt: str) -> str:
            from tradingagents.llm_clients import create_tier_client

            reply = create_tier_client({**settings.agent_config(), "llm_max_retries": 1, "max_tokens": 600},
                                       "quick").get_llm().invoke(prompt)
            content = reply.content
            if isinstance(content, list):
                content = "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
            return str(content)

        use_ai = bool(payload.get("ai", True))
        return finite(ex.explain(str(payload.get("kind") or ""), payload.get("data"), str(payload.get("language") or "en"),
                                 ask=ask if use_ai else None, llm_problem=llm_ready if use_ai else None))

    @app.post("/api/supervisor/check")
    def supervisor_check():
        return {"actions": supervisor.check_rules()}

    @app.get("/api/algos/{algo_id}/phrase")
    def algo_phrase(algo_id: str):
        return {"phrase": arm_phrase(algos.get(algo_id)["name"])}

    # -- F&O algos: option strategies and index futures, paper and live ---------------

    @app.get("/api/fno-algos")
    def fno_algo_list():
        rows = fno_algos.list()
        for row in rows:
            if row["book"] and row["book"].get("pnl") is None:
                with contextlib.suppress(Exception):
                    row["book"]["pnl"] = fno_algos.mtm(fno_algos.get(row["id"]))
            if row["book"]:
                with contextlib.suppress(Exception):
                    row["pnl_line"] = algo_pnl.running(f"fno:{row['id']}", fno_algos.track_key(row["book"]))
        return {"algos": algo_ratios.attach("fno", rows), "kite_connected": kite.connected, "can_trade": kite.can_trade,
                "naked_live": settings.get("fno_naked_live")}

    @app.post("/api/fno-algos")
    def fno_algo_create(payload: dict):
        return fno_algos.create(body_of(payload))

    @app.get("/api/fno-algos/expiries")
    def fno_algo_expiries(underlying: str = "NIFTY", expiry_kind: str = "weekly", min_days: float = 0):
        return {"expiries": fno_algos.listed_expiries(underlying, expiry_kind, min_days)}

    @app.post("/api/fno-algos/preview")
    def fno_algo_preview(payload: dict):
        return fno_algos.preview(body_of(payload))

    @app.put("/api/fno-algos/{algo_id}")
    def fno_algo_update(algo_id: str, payload: dict):
        return fno_algos.update(algo_id, body_of(payload))

    @app.get("/api/fno-algos/{algo_id}/detail")
    def fno_algo_detail_view(algo_id: str):
        algo = next((a for a in fno_algos.list() if a["id"] == algo_id), None)
        if algo is None:
            raise AlgoError("no such F&O algo")
        orders = []
        if algo["book"]:
            for g in algo["book"]["legs"]:
                for p in g["pending"]:
                    orders.append({"symbol": g["tradingsymbol"], "side": p["side"], "quantity": p["quantity"],
                                   "price": p["price"], "order_id": p["order_id"], "status": "Sent, waiting to fill",
                                   "time_ist": p["placed"]})
        return algo_detail(algo, f"fno:{algo['name']}", orders)

    @app.post("/api/fno-algos/{algo_id}/start")
    def fno_algo_start(algo_id: str, payload: dict):
        return fno_algos.set_enabled(algo_id, True, str(body_of(payload).get("phrase", "")))

    @app.post("/api/fno-algos/{algo_id}/stop")
    def fno_algo_stop(algo_id: str, payload: dict):
        return fno_algos.set_enabled(algo_id, False, force=bool(body_of(payload).get("force")))

    @app.post("/api/fno-algos/{algo_id}/exit")
    def fno_algo_exit(algo_id: str):
        return fno_algos.request_exit(algo_id)

    @app.get("/api/fno-algos/{algo_id}/adjust")
    def fno_algo_adjust_view(algo_id: str, expiry: str = ""):
        return finite(fno_algos.adjust_view(algo_id, expiry))

    @app.post("/api/fno-algos/{algo_id}/adjust/preview")
    def fno_algo_adjust_preview(algo_id: str, payload: dict):
        return finite(fno_algos.adjust_preview(algo_id, body_of(payload)))

    @app.post("/api/fno-algos/{algo_id}/adjust")
    def fno_algo_adjust(algo_id: str, payload: dict):
        return fno_algos.adjust(algo_id, body_of(payload))

    @app.post("/api/fno-algos/{algo_id}/match-broker")
    def fno_algo_match_broker(algo_id: str):
        return fno_algos.match_broker(algo_id)

    @app.post("/api/fno-algos/{algo_id}/run")
    def fno_algo_run(algo_id: str):
        algo = fno_algos.get(algo_id)
        if not algo["enabled"]:
            raise AlgoError("Start the algo first.")
        return fno_algos.evaluate(algo_id, force=True)

    @app.post("/api/fno-algos/{algo_id}/clear")
    def fno_algo_clear(algo_id: str):
        return fno_algos.forget_book(algo_id)

    @app.delete("/api/fno-algos/{algo_id}")
    def fno_algo_delete(algo_id: str):
        fno_algos.delete(algo_id)
        return {"ok": True}

    @app.get("/api/fno-algos/{algo_id}/margin")
    def fno_algo_margin(algo_id: str):
        return fno_algos.margin_check(algo_id)

    @app.get("/api/fno-algos/{algo_id}/phrase")
    def fno_algo_phrase(algo_id: str):
        return {"phrase": fno_arm_phrase(fno_algos.get(algo_id)["name"])}

    # -- analysis -------------------------------------------------------------

    @app.post("/api/analyze")
    def analyze(payload: dict):
        payload = body_of(payload)
        if problem := llm_ready():
            raise ValueError(problem)
        canonical = symbol_of(payload.get("symbol"))
        date = date_of(payload.get("date") or get_current_date(), "Date")
        if date > get_current_date():
            raise ValueError("The analysis date cannot be in the future")
        portfolio = _portfolio(desk, kite) if payload.get("use_portfolio") else None
        config, analysts = settings.agent_config(), settings.get("analysts")
        job = runner.submit("analysis", f"{canonical} · {date}",
                            lambda job: jobs_module.analyze(job, config, analysts, canonical, date, portfolio))
        return {"job": job.view()}

    @app.get("/api/jobs")
    def list_jobs():
        return {"jobs": scan_runner.list() + runner.list()}

    def find_job(job_id: str):
        job = runner.get(job_id) or scan_runner.get(job_id)
        if not job:
            raise HTTPException(404, "no such job")
        return job

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        return find_job(job_id).view()

    @app.post("/api/jobs/{job_id}/stop")
    def stop_job(job_id: str):
        job = find_job(job_id)
        if job.status in ("queued", "running"):
            job.stop_requested = True
            job.log("Stopping…")
        return job.view(full=False)

    # -- AI strategy scan --------------------------------------------------------

    def scan_indices() -> list[dict]:
        out = []
        for entry in indices.entries():
            if not entry[3] or entry[3] == "bse":
                continue
            out.append({"id": entry[0], "name": entry[1], "group": entry[2], "stocks": len(indices.constituents(entry[0]))})
        return out

    @app.get("/api/scan/options")
    def scan_options():
        from . import aiscan
        return {"indices": scan_indices(), "depths": {k: v[0] for k, v in aiscan.DEPTHS.items()},
                "strategies": len(aiscan.strategy_keys()) - 1,
                "settings": {k: len(aiscan.candidates(k)) for k in aiscan.DEPTHS}, "max_stocks": aiscan.MAX_STOCKS,
                "workers": _scan_workers()}

    @app.post("/api/scan")
    def scan_start(payload: dict):
        import time as time_module

        from . import aiscan, xlsxexport
        payload = body_of(payload)
        index_id = str(payload.get("index", ""))
        entry = indices.entry(index_id)
        if entry is None or not entry[3] or entry[3] == "bse":
            raise ValueError("Choose an NSE index with a published stock list")
        rows = indices.constituents(index_id)
        if not rows:
            raise ValueError(f"The stock list of {entry[1]} has not loaded yet. Open Indices, wait a moment and try again.")
        start, end = date_of(payload.get("start"), "Start date"), date_of(payload.get("end"), "End date")
        if end <= start:
            raise ValueError("End date must be after the start date")
        depth = str(payload.get("depth", "standard"))
        if depth not in aiscan.DEPTHS:
            raise ValueError(f"depth must be one of {', '.join(aiscan.DEPTHS)}")
        oos_pct = _number(payload, "oos_pct", 30.0)
        cfg = settings.all()
        params = BacktestParams(capital=_number(payload, "capital", max(cfg["paper_capital"], 20_000.0 * len(rows))),
                                slippage_bps=_number(payload, "slippage_bps", cfg["slippage_bps"]),
                                risk_free_rate_pct=cfg["risk_free_rate_pct"])
        params.validate()
        aiscan._cut_date(start, end, oos_pct)          # refuse a short period now, not inside the job
        if params.capital / len(rows) < aiscan.MIN_STOCK_CAPITAL:
            raise ValueError(f"Use at least ₹{aiscan.MIN_STOCK_CAPITAL * len(rows):,.0f} for {len(rows)} stocks "
                             f"(₹{aiscan.MIN_STOCK_CAPITAL:,.0f} a stock).")
        cache = aiscan.PriceCache(home() / "scan_cache")

        def load(symbol: str):
            hit = cache.get(symbol, start, end)
            if hit:
                return hit[0], f"{hit[1]} (saved copy)"
            bars, source = stock_bars(symbol, "1d", start, end)
            cache.put(symbol, start, end, bars, source["name"])
            if source["name"] != "Yahoo":
                time_module.sleep(0.35)               # brokers cap history requests (Kite: three a second)
            return bars, source["name"]

        def work(job):
            job.progress = {"done": 0, "total": len(rows)}

            def progress(done, total):
                job.progress = {"done": done, "total": total}

            result = aiscan.scan(rows, load, params, start=start, end=end, depth=depth, oos_pct=oos_pct,
                                 index_name=entry[1], log=job.log, progress=progress,
                                 stopped=lambda: job.stop_requested, workers=_scan_workers())
            job.log("Writing the Excel workbook")
            folder = home() / "scans"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{job.id}.xlsx").write_bytes(xlsxexport.scan_workbook(result, APP_NAME))
            for old in sorted(folder.glob("*.xlsx"), key=os.path.getmtime)[:-20]:
                old.unlink(missing_ok=True)            # keep the last 20 workbooks
            result.pop("runs")                         # every run is in the workbook; the page shows the summary
            result["workbook"] = f"/api/scan/{job.id}.xlsx"
            job.log("Done")
            return result

        job = scan_runner.submit("scan", f"AI scan: {entry[1]}, {len(rows)} stocks", work)
        return {"job": job.view()}

    @app.get("/api/scan/{job_id}.xlsx")
    def scan_workbook(job_id: str):
        if not re.fullmatch(r"[0-9a-f]{12}", job_id):
            raise HTTPException(404, "no such scan")
        path = home() / "scans" / f"{job_id}.xlsx"
        if not path.exists():
            raise HTTPException(404, "That scan's workbook is no longer kept. Run the scan again.")
        return Response(path.read_bytes(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="ai-strategy-scan-{job_id}.xlsx"'})

    # -- broker ---------------------------------------------------------------

    @app.get("/api/brokers")
    def brokers_list():
        return {"brokers": broker_catalog(), "active": settings.get("broker")}

    @app.get("/api/broker/calls")
    def broker_calls():
        """Today's requests to the broker by kind and by part of the desk, and any "too many requests" answers.
        Only counted; nothing is held back. Also saved each minute to <home>/broker-calls/<day>.json."""
        from . import callstats

        return {**callstats.STATS.snapshot(), "active": settings.get("broker") or "kite"}

    def callback_url(request: Request) -> str:
        """Where a broker's sign-in page sends the browser back: the desk's public address when one is set."""
        base = (os.environ.get("DESK_PUBLIC_URL") or "").strip().rstrip("/") or str(request.base_url).rstrip("/")
        return base + "/broker/callback"

    def connect_rest_broker(name: str, redirect: str):
        entry = rest_broker_entry(settings, name, redirect)
        return kite.connect(entry)

    @app.post("/api/kite/connect")
    def kite_connect(request: Request):
        name = settings.get("broker")
        if isinstance(kite, Switch):
            kite.use(name)
            if name != "kite":
                return connect_rest_broker(name, callback_url(request))
        return kite.connect(kite_entry(settings, callback_url(request)))

    @app.get("/broker/login")
    def broker_login(request: Request):
        """Open Zerodha's login page for this desk in one step (the morning reminder links here)."""
        try:
            broker = settings.all().get("broker", "kite")
            if broker != "kite":
                if not isinstance(kite, Switch) or not getattr(BROKERS.get(broker, {}).get("cls"), "login_kind", "") == "oauth":
                    raise KiteError("This desk's broker signs in from the Trade tab, not from this link.")
                kite.use(broker)
                if not kite.connected:
                    connect_rest_broker(broker, callback_url(request))
                login = kite.login()
                if login.get("url"):
                    return RedirectResponse(login["url"], status_code=303)
                raise KiteError(login.get("message") or "This desk's broker signs in from the Trade tab.")
            if not kite.connected:
                base = (os.environ.get("DESK_PUBLIC_URL") or "").strip().rstrip("/") or str(request.base_url).rstrip("/")
                entry = kite_entry(settings, base + "/broker/callback")
                if not entry.get("api_key"):
                    # A Kite MCP server may need its own sign-in window; that is done from the Trade tab.
                    raise KiteError("Open the desk, press Connect on the Trade tab, then Log in to Kite.")
                if isinstance(kite, Switch):
                    kite.use("kite")
                kite.connect(entry)
            login = kite.login()
            if login.get("url"):
                return RedirectResponse(login["url"], status_code=303)
            text, ok = login.get("message") or "Already logged in to Kite for today.", True
        except (KiteError, ValueError) as exc:
            text, ok = str(exc), False
        body = (f"<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width'><title>Kite login</title>"
                f"<body style='font-family:system-ui;max-width:36rem;margin:3rem auto;padding:0 1rem'>"
                f"<h1>{'Kite' if ok else 'Kite login did not start'}</h1><p>{html.escape(text)}</p>"
                f"<p><a href='/'>Open the desk</a></p>")
        return HTMLResponse(body, status_code=200 if ok else 400)

    @app.post("/api/kite/session")
    def kite_session(payload: dict):
        """Finish a Kite login by hand: the address Kite redirected to, pasted (when that page did not load)."""
        if isinstance(kite, Switch) and kite.name != "kite":
            from urllib.parse import parse_qsl, urlsplit

            url = str(body_of(payload).get("url") or "").strip()
            kite.complete_login(dict(parse_qsl(urlsplit(url).query)))
            return kite.status()
        if not getattr(kite, "is_direct", False):
            raise KiteError("Save your Kite Connect API key and secret in Settings → Broker, then Connect.")
        return kite.direct.exchange(request_token_from(str(body_of(payload).get("url") or "")))

    @app.post("/api/kite/logout")
    def kite_logout():
        if getattr(kite, "is_direct", False):
            kite.direct.logout()
        elif isinstance(kite, Switch) and kite.name != "kite" and hasattr(kite.active, "logout"):
            kite.active.logout()
        return kite.status()

    @app.get("/broker/callback")
    def broker_callback(request: Request):
        """Where Upstox and Fyers send the browser back after their sign-in page."""
        import html

        params = dict(request.query_params)
        try:
            if not isinstance(kite, Switch):
                raise KiteError("This desk is not set up for broker sign-in redirects.")
            kite.complete_login(params)
            text, ok = f"Signed in to {kite.status().get('broker_label')}. Return to TradeSetu and press Refresh.", True
        except KiteError as exc:
            text, ok = str(exc), False
        body = (f"<!doctype html><meta charset=utf-8><title>TradeSetu sign-in</title>"
                f"<body style='font-family:system-ui;max-width:36rem;margin:3rem auto;padding:0 1rem'>"
                f"<h1>{'Signed in' if ok else 'Sign-in failed'}</h1><p>{html.escape(text)}</p><p><a href='/'>Back to TradeSetu</a></p>")
        return HTMLResponse(body, status_code=200 if ok else 400)

    @app.post("/api/kite/disconnect")
    def kite_disconnect():
        kite.disconnect()
        return kite.status()

    @app.post("/api/kite/login")
    def kite_login():
        return kite.login()

    @app.get("/api/kite/account")
    def kite_account():
        out = {"status": kite.status(), "market_data": _market_data(kite)}
        for key, call in (("profile", kite.profile), ("margins", kite.margins), ("holdings", kite.holdings),
                          ("positions", kite.positions), ("orders", kite.orders)):
            try:
                out[key] = call()
            except KiteError as exc:
                if exc.needs_login:
                    raise
                out[key], out.setdefault("errors", {})[key] = None, str(exc)
        if out.get("profile"):
            indices.kick()                       # signed in: index levels from Kite now, not at the next tick
        return out

    @app.get("/api/paper")
    def paper():
        return desk.paper.snapshot()

    @app.post("/api/paper/reset")
    def paper_reset():
        desk.paper.reset(settings.get("paper_capital"))
        return desk.paper.snapshot()

    # -- orders ---------------------------------------------------------------

    @app.post("/api/order/plan")
    def order_plan(payload: dict):
        payload = body_of(payload)
        mode = payload.get("mode", "paper")
        if mode not in ("paper", "live"):
            raise ValueError("mode must be paper or live")
        return desk.plan(symbol_of(payload.get("symbol")), str(payload.get("rating", "")), mode)

    @app.post("/api/order/preview")
    def order_preview(payload: dict):
        payload = body_of(payload)
        return desk.preview(body_of(payload.get("order")), str(payload.get("mode", "paper")), stop=payload.get("stop"),
                            manual=True)

    @app.post("/api/order/size")
    def order_size(payload: dict):
        from . import sizing
        payload = body_of(payload)
        cfg = settings.all()
        if payload.get("risk_pct") in (None, ""):
            payload = {**payload, "risk_pct": cfg["risk_per_trade_pct"]}
        capital = payload.get("capital")
        if capital in (None, "", 0):
            capital = cfg["risk_capital"] or cfg["paper_capital"]
        if isinstance(capital, bool) or not isinstance(capital, (int, float)):
            raise ValueError("Capital must be a number")
        return sizing.size(payload, float(capital), cfg["max_order_value"])

    @app.post("/api/order/place")
    def order_place(payload: dict):
        payload = body_of(payload)
        return desk.place(str(payload.get("token", "")), str(payload.get("phrase", "")))

    # -- automation: orders from outside, approvals, Python scripts (desk/automation.py, desk/scripthost.py) ----

    @app.exception_handler(AutomationError)
    async def automation_refused(_, exc: AutomationError):
        return JSONResponse({"error": str(exc)}, status_code=422)

    @app.exception_handler(ScriptError)
    async def script_refused(_, exc: ScriptError):
        return JSONResponse({"error": str(exc)}, status_code=422)

    @app.get("/api/automation")
    def automation_view():
        return {**automation.view(), "scripts": script_host.listing(), "scripts_allowed": script_host.allowed,
                "hosted": hosted, "public_url": public_base()}

    @app.put("/api/automation/config")
    def automation_config(payload: dict):
        return automation.update(body_of(payload))

    @app.post("/api/automation/keys")
    def automation_key_create(payload: dict):
        payload = body_of(payload)
        return automation.create_key(payload.get("name"), bool(payload.get("live")))

    @app.post("/api/automation/keys/revoke")
    def automation_key_revoke(payload: dict):
        automation.revoke_key(str(body_of(payload).get("id", "")))
        return {"ok": True}

    @app.post("/api/automation/hooks")
    def automation_hook_save(payload: dict):
        return automation.save_hook(body_of(payload))

    @app.post("/api/automation/hooks/delete")
    def automation_hook_delete(payload: dict):
        automation.delete_hook(str(body_of(payload).get("id", "")))
        return {"ok": True}

    @app.post("/api/automation/approvals/{item_id}")
    def automation_decide(item_id: str, payload: dict):
        return automation.decide(item_id, bool(body_of(payload).get("approve")), by="the app")

    @app.get("/api/automation/scripts/example")
    def automation_script_example():
        return {"code": SCRIPT_EXAMPLE}

    @app.post("/api/automation/scripts")
    def automation_script_save(payload: dict):
        return script_host.save(body_of(payload))

    @app.get("/api/automation/scripts/{script_id}")
    def automation_script_get(script_id: str):
        return script_host.get(script_id)

    @app.get("/api/automation/scripts/{script_id}/log")
    def automation_script_log(script_id: str):
        return {"log": script_host.log(script_id), **script_host.get(script_id) | {"code": None}}

    @app.post("/api/automation/scripts/{script_id}/{action}")
    def automation_script_action(script_id: str, action: str):
        if action == "start":
            return script_host.start(script_id, by="you")
        if action == "stop":
            return script_host.stop(script_id)
        if action == "delete":
            script_host.delete(script_id)
            return {"ok": True}
        raise ValueError("action must be start, stop or delete")

    # The outside API (/api/v1): an API key in X-API-Key, checked by the guard above.
    def caller_of(request: Request) -> dict:
        return request.state.api_caller

    def mode_of(mode: str) -> str:
        if mode not in ("paper", "live"):
            raise ValueError("mode must be paper or live")
        return mode

    @app.get("/api/v1/ping")
    def v1_ping(request: Request):
        who = caller_of(request)
        return {"ok": True, "name": who["name"], "live": who["live"], "enabled": automation.cfg["enabled"],
                "time_ist": desk._now().strftime("%Y-%m-%d %H:%M:%S"), "session": market.session_status()}

    @app.get("/api/v1/quote")
    def v1_quote(symbol: str = ""):
        instrument = instrument_of(symbol)
        price, source = desk.last_price(instrument)
        return {"symbol": instrument, "price": price, "source": source}

    @app.get("/api/v1/candles")
    def v1_candles(symbol: str = "", interval: str = "5m"):
        instrument = instrument_of(symbol)
        out = chart(interval=interval, instrument=instrument) if not instrument.startswith(("NSE:", "BSE:")) else \
            chart(symbol=instrument.split(":", 1)[1] + (".BO" if instrument.startswith("BSE:") else ""), interval=interval)
        return {"symbol": instrument, "interval": interval, "source": out.get("source"), "candles": out["candles"]}

    @app.get("/api/v1/positions")
    def v1_positions(mode: str = "paper"):
        return pnl(mode_of(mode))

    @app.get("/api/v1/funds")
    def v1_funds(mode: str = "paper"):
        return desk.funds(mode_of(mode))

    @app.get("/api/v1/orders")
    def v1_orders(request: Request):
        source = caller_of(request)["source"]
        return {"orders": [row for row in desk.journal_rows(500) if row.get("source") == source]}

    @app.post("/api/v1/order")
    def v1_order(request: Request, payload: dict):
        payload, who = body_of(payload), caller_of(request)
        exchange, tradingsymbol = split_symbol(payload.get("symbol") or payload.get("tradingsymbol"),
                                               str(payload.get("exchange") or ""))
        raw = order_from(payload.get("action") or payload.get("side"), exchange, tradingsymbol,
                         payload.get("quantity"), str(payload.get("product") or ""), payload.get("price"),
                         str(payload.get("order_type") or "LIMIT"), payload.get("trigger_price"))
        return automation.submit(raw, str(payload.get("mode") or "paper"), who["source"], who["live"],
                                 label=("Script" if who["source"].startswith("script:") else "API key") + f" “{who['name']}”")

    @app.get("/api/v1/approval/{item_id}")
    def v1_approval(item_id: str):
        item = automation.approval(item_id)
        if item is None:
            raise ValueError("No such approval.")
        return item

    @app.post("/hook/{secret}")
    async def webhook(secret: str, request: Request):
        raw = await request.body()
        if len(raw) > 20_000:
            return JSONResponse({"error": "too large"}, status_code=413)
        try:
            body = json.loads(raw.decode("utf-8") or "null")
        except ValueError:
            body = None
        try:
            results = await run_in_threadpool(automation.handle_hook, secret, body)
        except LookupError:
            return JSONResponse({"error": "not found"}, status_code=404)
        return {"results": results}

    # -- GTT -----------------------------------------------------------------

    @app.post("/api/gtt/preview")
    def gtt_preview(payload: dict):
        payload = body_of(payload)
        return desk.gtt_preview(body_of(payload.get("gtt")), str(payload.get("mode", "paper")))

    @app.get("/api/gtt")
    def gtt_list(mode: str = "paper"):
        if mode == "paper":
            return {"mode": mode, "gtts": list(reversed(desk.paper.gtts()))}
        rows = []
        for row in kite.gtts():
            condition, order = row.get("condition") or {}, ((row.get("orders") or [{}])[0])
            rows.append({"id": str(row.get("id")), "status": str(row.get("status", "")).lower(),
                         "kind": "oco" if row.get("type") == "two-leg" else "single",
                         "exchange": condition.get("exchange"), "tradingsymbol": condition.get("tradingsymbol"),
                         "side": order.get("transaction_type"), "quantity": order.get("quantity"),
                         "triggers": condition.get("trigger_values") or [], "created": row.get("created_at")})
        return {"mode": mode, "gtts": rows}

    @app.post("/api/gtt/cancel")
    def gtt_cancel(payload: dict):
        payload = body_of(payload)
        mode = str(payload.get("mode", "paper"))
        if mode not in ("paper", "live"):
            raise ValueError("mode must be paper or live")
        desk.cancel_gtt(mode, str(payload.get("id", "")))
        return {"ok": True}

    # -- scanner -------------------------------------------------------------

    @app.get("/api/scanner")
    def scanner_view():
        return scanner.view()

    @app.put("/api/scanner")
    def scanner_configure(payload: dict):
        payload = body_of(payload)
        if payload.get("reset_universe"):
            return scanner.reset_universe()
        return scanner.configure(payload.get("universe"), payload.get("params"))

    @app.post("/api/scanner/scan")
    def scanner_scan():
        job = runner.submit("scan", "Breakout scan", lambda job: scanner.scan(
            lambda done, total, symbol: job.log(f"[{done}/{total}] {symbol}")))
        return {"job": job.view()}

    @app.post("/api/scanner/place")
    def scanner_place(payload: dict):
        payload = body_of(payload)
        mode = str(payload.get("mode", "paper"))
        if mode == "live" and " ".join(str(payload.get("phrase", "")).upper().split()) != "PLACE LIVE GTT":
            raise ValueError('Type "PLACE LIVE GTT" to place these orders with real money.')
        keys = payload.get("keys")
        if keys is not None and not (isinstance(keys, list) and all(isinstance(k, str) for k in keys)):
            raise ValueError("keys must be a list")
        return scanner.place(mode, keys)

    @app.post("/api/scanner/live")
    def scanner_live(payload: dict):
        return scanner.set_live(bool(body_of(payload).get("live")))

    @app.post("/api/scanner/cancel")
    def scanner_cancel(payload: dict):
        return scanner.cancel(str(body_of(payload).get("key", "")))

    @app.post("/api/scanner/forget")
    def scanner_forget(payload: dict):
        return scanner.forget(str(body_of(payload).get("key", "")))

    # -- indices, stock details, fundamentals ------------------------------------

    @app.get("/api/ticker")
    def ticker_strip():
        """The index strip along the top of every page."""
        if not settings.get("ticker_show"):
            return {"state": "hidden", "items": [], "every": 300}
        return {**ticker.snapshot(), "broker": chart_broker()}

    @app.get("/api/ticker/choices")
    def ticker_choices():
        return {"choices": ticker.choices(), "chosen": settings.get("ticker_indices")}

    @app.get("/api/indices")
    def index_cards():
        return indices.cards(settings.get("trend_rule"))

    @app.get("/api/tools/pulse")
    def tool_pulse():
        return finite(tools.pulse())

    @app.get("/api/tools/deals")
    def tool_deals(days: int = 5, min_value: float = 0.0):
        return finite(tools.deals(max(1, min(days, 30)), max(0.0, min_value)))

    @app.get("/api/tools/drift")
    def tool_drift(min_move: float = 4.0):
        return finite(tools.drift(max(1.0, min(min_move, 30.0))))

    @app.get("/api/tools/rotation")
    def tool_rotation(period: str = "weekly"):
        return finite(tools.rotation(period != "daily"))

    @app.get("/api/tools/radar")
    def tool_radar():
        return finite(tools.radar())

    # ---- Option simulator: a past minute's option chain, positions built from it, their payoff (no orders)

    @app.get("/api/sim/chain")
    def sim_chain(underlying: str = "NIFTY", at: str = "", step: str = "", expiry: str | None = None,
                  width: int = 15, atm: str = "spot"):
        if not at:
            at = pd_now_ist().strftime("%Y-%m-%dT%H:%M")
        return simulator.chain(underlying, at, step, expiry or None, width, atm)

    @app.post("/api/sim/analyse")
    def sim_analyse(payload: dict):
        payload = body_of(payload)
        return simulator.analyse(str(payload.get("underlying", "NIFTY")), payload.get("at"), payload.get("legs") or [],
                                 payload.get("target_at") or None, _number(payload, "iv_change", 0),
                                 _number(payload, "spot_change", 0), int(_number(payload, "lot_size", 0)) or None,
                                 int(_number(payload, "multiplier", 1)), iv_crush=_number(payload, "iv_crush", 4),
                                 risk_basis=payload.get("risk_basis"), day_table=bool(payload.get("day_table")))

    @app.get("/api/sim/strategies")
    def sim_strategies():
        return {"items": simstrategies.catalogue()}

    @app.post("/api/sim/strategy")
    def sim_strategy(payload: dict):
        payload = body_of(payload)
        return simulator.build_strategy(str(payload.get("underlying", "NIFTY")), payload.get("at"), str(payload.get("expiry", "")),
                                        str(payload.get("strategy", "")), _number(payload, "rr", 0) or None, payload.get("basis"),
                                        _number(payload, "atm", 0) or None, int(_number(payload, "lot_size", 0)) or None,
                                        int(_number(payload, "multiplier", 1)), payload.get("params"))

    @app.post("/api/sim/mtm")
    def sim_mtm(payload: dict):
        payload = body_of(payload)
        return simulator.mtm(str(payload.get("underlying", "NIFTY")), payload.get("at"), payload.get("legs") or [],
                             int(_number(payload, "lot_size", 0)) or None, int(_number(payload, "multiplier", 1)),
                             step=int(_number(payload, "step", 0)))

    @app.get("/api/sim/straddle")
    def sim_straddle(underlying: str = "NIFTY", at: str = "", step: int = 5, expiry: str | None = None):
        if not at:
            at = pd_now_ist().strftime("%Y-%m-%dT%H:%M")
        return simulator.straddle(underlying, at, step, expiry or None)

    @app.post("/api/sim/as-strategy")
    def sim_as_strategy(payload: dict):
        payload = body_of(payload)
        return simulator.as_strategy(str(payload.get("underlying", "NIFTY")), payload.get("legs") or [])

    @app.get("/api/sim/saved")
    def sim_saved_list():
        return {"items": sim_saved.all()}

    @app.post("/api/sim/saved")
    def sim_saved_add(payload: dict):
        return sim_saved.save(body_of(payload))

    @app.delete("/api/sim/saved/{item_id}")
    def sim_saved_delete(item_id: str):
        if not sim_saved.delete(item_id):
            raise HTTPException(404, "No saved simulation with that id.")
        return {"deleted": item_id}

    # Manual backtests: replayed trades kept in named backtests, and their results (desk/simlog.py)

    def sim_test_or_404(call):
        try:
            return call()
        except KeyError as exc:
            raise HTTPException(404, str(exc.args[0])) from None

    @app.get("/api/sim/tests")
    def sim_tests_list():
        return {"items": sim_tests.list()}

    @app.post("/api/sim/tests")
    def sim_tests_create(payload: dict):
        return sim_tests.create(body_of(payload).get("name"))

    @app.get("/api/sim/tests/{test_id}")
    def sim_tests_results(test_id: str, charges: bool = True):
        test = sim_test_or_404(lambda: sim_tests.get(test_id))
        return finite({"id": test["id"], "name": test["name"], **simlog.results(test["trades"], charges)})

    @app.post("/api/sim/tests/{test_id}")
    def sim_tests_rename(test_id: str, payload: dict):
        return sim_test_or_404(lambda: {"id": test_id, "name": sim_tests.rename(test_id, body_of(payload).get("name"))["name"]})

    @app.delete("/api/sim/tests/{test_id}")
    def sim_tests_delete(test_id: str):
        sim_test_or_404(lambda: sim_tests.delete(test_id))
        return {"deleted": test_id}

    @app.get("/api/sim/tests/{test_id}/export.xlsx")
    def sim_tests_export(test_id: str, charges: bool = True):
        test = sim_test_or_404(lambda: sim_tests.get(test_id))
        name = re.sub(r"[^A-Za-z0-9]+", "-", test["name"]).strip("-").lower() or "trades"
        return Response(simlog.workbook(test, charges, APP_NAME), media_type=XLSX_TYPE,
                        headers={"Content-Disposition": f'attachment; filename="manual-backtest-{name}.xlsx"'})

    @app.post("/api/sim/tests/{test_id}/trades")
    def sim_tests_add(test_id: str, payload: dict):
        payload = body_of(payload)
        sim_test_or_404(lambda: sim_tests.get(test_id))
        trade = simlog.record(simulator, str(payload.get("underlying", "NIFTY")), payload.get("at"), payload.get("legs"),
                              int(_number(payload, "lot_size", 0)) or None, int(_number(payload, "multiplier", 1)))
        entry = sim_test_or_404(lambda: sim_tests.put_trade(test_id, trade, payload.get("name"), payload.get("notes"),
                                                            str(payload.get("trade_id") or "")))
        test = sim_tests.get(test_id)
        return finite({"trade": entry, "name": test["name"], **simlog.brief(test["trades"])})

    @app.post("/api/sim/tests/{test_id}/trades/{trade_id}")
    def sim_tests_change(test_id: str, trade_id: str, payload: dict):
        payload = body_of(payload)
        return finite(sim_test_or_404(lambda: sim_tests.change_trade(
            test_id, trade_id, payload.get("name"), payload.get("notes"), payload.get("move_to"), payload.get("copy_to"))))

    @app.delete("/api/sim/tests/{test_id}/trades/{trade_id}")
    def sim_tests_remove(test_id: str, trade_id: str):
        sim_test_or_404(lambda: sim_tests.delete_trade(test_id, trade_id))
        return {"deleted": trade_id}

    @app.get("/api/sim/history")
    def sim_history_status():
        return sim_history.status()

    @app.post("/api/sim/history/import")
    def sim_history_import(payload: dict):
        from . import optstrat
        from .simulator import DATA_YEARS
        payload = body_of(payload)
        underlyings = payload.get("underlyings") or ["NIFTY"]
        years = payload.get("years") or []
        if not isinstance(underlyings, list) or not underlyings or not set(underlyings) <= set(DATA_YEARS):
            raise ValueError(f"underlyings must be some of {', '.join(DATA_YEARS)}")
        allowed = sorted({y for u in underlyings for y in DATA_YEARS[u]})
        if not isinstance(years, list) or not years or not all(isinstance(y, int) and y in allowed for y in years):
            raise ValueError(f"years must be some of {', '.join(map(str, allowed))}")
        import pandas as pd
        holidays = frozenset(market.HOLIDAYS)
        return sim_history.start_import(sorted(set(years)), underlyings, lambda und, day: optstrat.expiry_after(
            und, pd.Timestamp(day), "weekly", 0.0, holidays).date())

    @app.post("/api/sim/history/stop")
    def sim_history_stop():
        sim_history.stop()
        return sim_history.job

    @app.get("/api/tools/oimap/underlyings")
    def oimap_underlyings():
        """Indices and F&O stocks the OI map can show, with expiries for the indices (a stock's come with its map)."""
        if derivatives.stale() and kite.connected:
            with contextlib.suppress(KiteError):
                derivatives.refresh()
        stocks = [u["name"] for u in derivatives.margin_underlyings() if u.get("group") == "Stocks"]
        return {"indices": derivatives.underlyings(), "stocks": stocks, "connected": kite.connected}

    @app.get("/api/tools/oimap")
    def oimap(name: str = "NIFTY", expiry: str | None = None, step: str = "15m", width: int = 10, days: int = 10,
              day: str | None = None):
        return finite(app.state.oi_map.build(name, expiry, step, width, days, day))

    @app.get("/api/tools/orderflow")
    def orderflow(name: str = "NIFTY", tf: int = 5, step: float = 0, ratio: float = 3.0, stack: int = 3,
                  min_size: float = 0, end: str = "touch", method: str = "quote", unit: str = "lots",
                  day: str | None = None):
        return finite(app.state.order_flow.build(name, tf, step, ratio, stack, min_size, end, method, unit, day))

    @app.get("/api/tools/orderflow/status")
    def orderflow_status():
        return finite(app.state.order_flow.status())

    @app.put("/api/tools/orderflow/prefs")
    def orderflow_prefs(payload: dict):
        body = body_of(payload)
        flow = app.state.order_flow
        if "roll_days" in body:
            flow.set_roll_days(int(body["roll_days"]))
        if body.get("stop"):
            flow.unwatch(str(body["stop"]))
        if body.get("record"):
            flow.watch(str(body["record"]))
        return finite(flow.status())

    @app.get("/api/tools/indexflow")
    def indexflow(name: str = "NIFTY", day: str | None = None, window: int = 15, lean: float = 20.0, band: float = 0.05):
        return finite(app.state.index_flow.build(name, day, window, lean, band))

    @app.put("/api/tools/indexflow/prefs")
    def indexflow_prefs(payload: dict):
        return finite(app.state.index_flow.set_prefs(body_of(payload)))

    @app.get("/api/tools/indexflow/weights")
    def indexflow_weights(name: str = "NIFTY"):
        entry = app.state.index_flow.weights.get(name.upper())
        if not entry:
            raise ValueError("Pick Nifty 50 or Sensex.")
        return finite(entry)

    @app.put("/api/tools/indexflow/weights")
    def indexflow_weights_save(payload: dict):
        body = body_of(payload)
        weights = app.state.index_flow.weights
        name = str(body.get("name") or "NIFTY").upper()
        if body.get("use") == "exchange":
            return finite(weights.use_exchange(name))
        return finite(weights.set_own(name, body.get("text") if "text" in body else body.get("stocks")))

    @app.get("/api/tools/indexflow/export.xlsx")
    def indexflow_export(name: str = "NIFTY", start: str = "", end: str = ""):
        data_ = indexflow_workbook(app.state.index_flow, name, start, end or start, app_name=APP_NAME)
        tag = start if not end or end == start else f"{start}_to_{end}"
        return Response(data_, media_type=XLSX_TYPE,
                        headers={"Content-Disposition": f'attachment; filename="{name.lower()}-stocks-flow-{tag}.xlsx"'})

    @app.get("/api/tools/liqmap")
    def liqmap(symbol: str = "BTCUSDT", span: str = "2d"):
        return finite(app.state.liq_map.build(symbol, span))

    def last_price(symbol: str) -> float | None:
        frame = sectors.bars(symbol)
        if frame is not None and len(frame):
            return round(float(frame["Close"].iloc[-1]), 2)
        return None

    @app.get("/api/financials")
    def stock_financials(symbol: str, basis: str = ""):
        """Quarterly results, profit and loss, balance sheet, cash flow, ratios (NSE filings) and peers."""
        canonical = symbol_of(symbol)
        if not kite_instrument(canonical):
            raise ValueError(f"{canonical} is not an NSE/BSE stock")
        price = last_price(canonical)
        if price is None:
            with contextlib.suppress(Exception):
                price = data.last_close(canonical, fetch=fetch)
        out = financials.view(canonical, basis or None, price)
        peers = peer_rows(canonical, indices.industry_of(), tools._names(), fundamentals.get, last_price)
        if peers["missing"]:
            fundamentals.queue(peers["missing"])
        out["peers"] = peers
        return finite(out)

    @app.post("/api/financials/refresh")
    def refresh_financials(payload: dict):
        body = body_of(payload)
        canonical = symbol_of(str(body.get("symbol", "")))
        if not kite_instrument(canonical):
            raise ValueError(f"{canonical} is not an NSE/BSE stock")
        financials.forget_listing(canonical)
        financials.request(canonical, str(body.get("basis") or "") or None)
        return {"queued": True}

    @app.get("/api/indices/{index_id}")
    def index_detail(index_id: str):
        return indices.detail(index_id, settings.get("trend_rule"))

    @app.get("/api/stock")
    def stock_detail(symbol: str):
        canonical = symbol_of(symbol)
        if not kite_instrument(canonical):
            raise ValueError(f"{canonical} is not an NSE/BSE stock")
        out = stock_view(canonical, kite, fundamentals, indices.industry_of(), settings.get("trend_rule"), fetch=fetch)
        out["sectors"] = sectors.sector_of().get(canonical, [])
        return out

    @app.put("/api/trend-rule")
    def set_trend_rule(payload: dict):
        settings.update({"trend_rule": body_of(payload)})
        return {"rule": settings.get("trend_rule"), "text": __import__("desk.trend", fromlist=["describe"]).describe(settings.get("trend_rule"))}

    # -- optimiser -------------------------------------------------------------

    @app.post("/api/optimise")
    def optimise_start(payload: dict):
        payload = body_of(payload)
        canonical = symbol_of(payload.get("symbol"))
        start, end = date_of(payload.get("start"), "Start date"), date_of(payload.get("end"), "End date")
        interval = str(payload.get("interval", "1d"))
        if interval not in data.INTERVALS:
            raise ValueError(f"interval must be one of {', '.join(data.INTERVALS)}")
        strategy = library.strategy(str(payload.get("strategy", "")))
        ranges = payload.get("ranges") or {}
        if not isinstance(ranges, dict):
            raise ValueError("ranges must be an object")
        cfg = settings.all()
        params = BacktestParams(capital=_number(payload, "capital", cfg["paper_capital"]),
                                stop_loss_pct=_number(payload, "stop_loss_pct", 0.0),
                                slippage_bps=cfg["slippage_bps"], risk_free_rate_pct=cfg["risk_free_rate_pct"],
                                exchange="BSE" if canonical.endswith(".BO") else "NSE", intraday=interval != "1d",
                                positional=trade_type_of(payload, interval) == "positional",
                                max_hold_days=hold_days_of(payload), **late_of(payload),
                                trade_start=cfg["trade_start"], trade_end=cfg["trade_end"], square_off=cfg["square_off"])
        params.validate()
        from .optimiser import grid
        grid(strategy, ranges)                       # refuse a bad grid now, not inside the job
        objective = str(payload.get("objective", "sharpe"))
        folds, train_pct = int(_number(payload, "folds", 4)), _number(payload, "train_pct", 70)
        min_trades = int(_number(payload, "min_trades", 3))

        def work(job):
            bars, source = stock_bars(canonical, interval, start, end)
            job.log(source["note"])
            result = optimise(bars, strategy, ranges, params, objective, folds, train_pct, min_trades, progress=job.log)
            result.update(symbol=canonical, strategy=strategy.name, interval=interval)
            return result

        job = runner.submit("optimise", f"Optimise {strategy.name} on {canonical}", work)
        return {"job": job.view()}

    # -- strategy optimizer (Backtest > Strategy optimizer) --------------------------------------------------

    optimizer_opened, optimizer_speed = home() / "optimizer_runs.json", home() / "optimizer_speed.json"

    def optimizer_busy() -> str:
        """Why no variation may be tested now: the market is open and a live algo needs the computer. Empty when it may."""
        now = desk._now()
        if not market.is_trading_day(now) or not market.OPEN <= now.time() < market.CLOSE:
            return ""
        names = everything_live()
        return (f"The market is open and {names[0]} is running live{f' with {len(names) - 1} more' if len(names) > 1 else ''}. "
                f"The optimizer waits, so it cannot slow an order down. Start it after 15:30.") if names else ""

    def optimizer_base(payload: dict):
        """(the strategy to improve, index future or stock, positional or not), checked."""
        from . import options as opt, variants
        kind = str(payload.get("kind", "stock"))
        if kind not in ("stock", "futures"):
            raise ValueError("Test on a stock or an index future")
        interval = str(payload.get("interval", "5m"))
        if interval not in data.INTERVALS:
            raise ValueError(f"interval must be one of {', '.join(data.INTERVALS)}")
        positional = trade_type_of(payload, interval) == "positional"
        if kind == "futures" and str(payload.get("underlying", "")).upper() not in opt.SPOT:
            raise ValueError(f"Choose an index: {', '.join(opt.SPOT)}")
        now = payload.get("now") or {}                  # the strategy's own stoploss and target today
        if not isinstance(now, dict):
            raise ValueError("now must be an object")
        levels = [_number(now, key, 0.0) for key in ("stop", "target", "rr")]
        if not 0 <= levels[0] <= 50 or not 0 <= levels[1] <= 50 or not 0 <= levels[2] <= 20:
            raise ValueError("Stoploss and target must be 0 to 50%, and risk:reward at most 1:20")
        if levels[1] and levels[2]:
            raise ValueError("Set a target or a risk:reward, not both")
        params = payload.get("strategy_params")
        if params is not None and not isinstance(params, dict):
            raise ValueError("strategy_params must be an object")
        return variants.base(library, str(payload.get("strategy", "")), params, interval, futures=kind == "futures",
                             shorts=kind == "futures" and payload.get("direction") == "both", stop=levels[0],
                             target=levels[1], rr=levels[2]), kind, positional

    def optimizer_locked(payload: dict) -> tuple[str, str, str, list[dict]]:
        """(instrument, first locked day, last day, earlier runs that opened about the same locked months)."""
        from . import stratopt
        start, end = date_of(payload.get("start"), "Start date"), date_of(payload.get("end"), "End date")
        if end <= start:
            raise ValueError("End date must be after the start date")
        name = (str(payload.get("underlying", "")).upper() if payload.get("kind") == "futures"
                else symbol_of(payload.get("symbol")))
        first, last = pd.Timestamp(start), min(pd.Timestamp(end), pd.Timestamp(desk._now().date()))
        cut = (first + (last - first) * (1 - stratopt.LOCKED_PCT / 100)).strftime("%Y-%m-%d")
        return name, cut, end, stratopt.opened_before(optimizer_opened, name, cut, end)

    features.describe("optimizer", lambda: [{"name": j["title"], "note": "testing now: it is stopped and its results are lost",
                                             "holds": False} for j in scan_runner.list() if j["kind"] == "optimizer"
                                            and j["status"] in ("queued", "running")])

    @app.get("/api/optimizer/options")
    def optimizer_options():
        from . import options as opt, stratopt, variants
        return {"examples": [{"key": k, "name": v["name"]} for k, v in variants.EXAMPLES.items()], "tests": stratopt.TESTS,
                "max_filters": stratopt.MAX_FILTERS, "locked_pct": stratopt.LOCKED_PCT, "min_trades": stratopt.MIN_TRADES,
                "max_values": variants.MAX_VALUES, "underlyings": list(opt.SPOT), "workers": _scan_workers(),
                "speed": _read_json(optimizer_speed, {}).get("per_candle", 4.5e-6), "busy": optimizer_busy()}

    @app.post("/api/optimizer/setup")
    def optimizer_setup(payload: dict):
        """What can be changed about the chosen strategy, in the words and with the first ranges the page shows."""
        from . import variants
        payload = body_of(payload)
        base, _, positional = optimizer_base(payload)
        found = optimizer_locked(payload) if payload.get("start") and (payload.get("symbol") or payload.get("kind") == "futures") else None
        plan = base.plan
        cfg = settings.all()
        return {"name": base.name, "words": base.words(), "settings": [s.view() for s in base.settings_cache()],
                "filters": base.filters(), "room": base.room(), "needs_volume": base.needs_volume(),
                "plan": {k: plan[k]["kind"] != "none" for k in ("stop", "target")} if plan else None,
                "can_sell_short": variants.can_sell_short(library, base.key),
                "until": None if positional or base.interval == "1d" or not base.room() else cfg["trade_end"],
                "opened_before": [{k: r[k] for k in ("strategy", "at")} for r in found[3]] if found else [],
                "busy": optimizer_busy()}

    @app.post("/api/optimizer")
    def optimizer_start(payload: dict):
        from . import options as opt, stratopt, variants, xlsxexport
        payload = body_of(payload)
        if (why := optimizer_busy()):
            raise ValueError(why)
        base, kind, positional = optimizer_base(payload)
        tests = payload.get("tests", 1000)
        if isinstance(tests, bool) or tests not in stratopt.TESTS:
            raise ValueError(f"Test {', '.join(f'{n:,}' for n in stratopt.TESTS)} variations")
        instrument, _, end, before = optimizer_locked(payload)
        start = date_of(payload.get("start"), "Start date")
        cfg = settings.all()
        intraday = base.interval != "1d" and not positional
        axes = stratopt.axes_of(base, payload, trade_end=cfg["trade_end"] if intraday else None)
        filters, most = stratopt.filters_of(base, payload, any(a["key"] == "until" for a in axes))
        space = stratopt.Space(base, axes, filters, most)
        if space.size < 2:
            raise ValueError("Nothing to test: tick at least one setting with more than one value, or one filter")
        sizes = next((a["values"] for a in axes if a["key"] == "interval"), [])
        sizes = [base.interval, *[i for i in sizes if i != base.interval]]
        capital = _number(payload, "capital", cfg["paper_capital"])
        window = {"trade_start": cfg["trade_start"], "trade_end": cfg["trade_end"], "square_off": cfg["square_off"]}
        also = bool(payload.get("others"))
        run = {"kind": kind, "capital": capital, "direction": "both" if base.shorts else "long", "holidays": sorted(market.HOLIDAYS),
               "safe_pct": cfg["risk_free_rate_pct"]}
        if kind == "stock":
            run["stock"] = {"capital": capital, "slippage_bps": cfg["slippage_bps"], "risk_free_rate_pct": cfg["risk_free_rate_pct"],
                            "exchange": "BSE" if instrument.endswith(".BO") else "NSE", "positional": positional, **window}
            BacktestParams(**run["stock"], intraday=base.interval != "1d").validate()
        else:
            lots = int(_number(payload, "lots", 1))
            if not 1 <= lots <= 50:
                raise ValueError("Lots must be from 1 to 50")
            run["futures"] = {"lots": lots, "capital": capital, "margin_pct": 12.0, "slippage_pct": 0.02, "carry_pct": 7.0,
                              "positional": positional, "strategy_name": base.name,
                              "risk_free_rate_pct": cfg["risk_free_rate_pct"], **window}

        def candles(name: str, interval: str):
            """(candles, futures settings of this index, a note on where the prices came from)"""
            if kind == "stock":
                bars, source = stock_bars(name, interval, start, end)
                return bars, {}, source["note"]
            front = next((c for c in derivatives.futures() if c["underlying"] == name), None)
            bars, source, continuous = futures_candles(name, interval, start, end, front)
            bars = bars[(bars.index >= pd_ts(start)) & (bars.index < pd_ts(end) + pd.Timedelta(days=1))]
            lot = (front or {}).get("lot_size") or opt.LOT_DEFAULT.get(name, 50)
            return bars, {"underlying": name, "lot_size": int(lot), "exchange": exchange_of(name), "continuous": continuous}, f"Prices: {source}."

        def work(job):
            began = time.monotonic()
            job.progress = {"done": 0, "total": min(tests, space.size), "now": "Loading candles"}
            bars = {}
            for interval in sizes:
                bars[interval], own, note = candles(instrument, interval)
                job.log(note)
                if kind == "futures":
                    run["futures"].update(own)
            dry = [k for k, b in bars.items() if "Volume" not in b or not b["Volume"].sum() > 0]
            use = space
            if dry:
                if base.needs_volume():
                    raise ValueError(f"{base.name} uses VWAP or volume, and the candles found for {instrument} have no volume "
                                     f"(an index itself is not traded). Test it on a stock, or on index futures for the life of "
                                     f"the current contract.")
                kept = [f for f in filters if not variants.FILTERS[f][4]]
                if len(kept) < len(filters):
                    job.log("Left out the filters that need volume: these candles have none.")
                    use = stratopt.Space(base, axes, kept, min(most, len(kept)))
            bars, cut = stratopt.split(bars)
            if kind == "futures":
                need = float(bars[base.interval]["Close"].max()) * run["futures"]["lot_size"] * run["futures"]["lots"] * 0.12
                if need > capital:
                    raise ValueError(f"₹{capital:,.0f} does not cover the margin of {run['futures']['lots']} lot(s) of {instrument} "
                                     f"(about ₹{need:,.0f}). Enter more capital.")
            loaded = time.monotonic()
            last = min(b.index[-1] for b in bars.values()).strftime("%Y-%m-%d")

            def opened():
                stratopt.remember_opening(optimizer_opened, instrument, cut.strftime("%Y-%m-%d"), last, base.name,
                                          desk._now().strftime("%Y-%m-%d %H:%M"))

            others = {}
            if also:
                names = [n for n in (stratopt.OTHER_STOCKS if kind == "stock" else opt.SPOT) if n != instrument][:5]
                others = {n.removesuffix(".NS"): functools.lru_cache(maxsize=3)(lambda interval, n=n: candles(n, interval)[:2])
                          for n in names}
            result = stratopt.optimise(
                base, use, bars, cut, run, tests=tests, others=others, on_open=opened, workers=_scan_workers(), log=job.log,
                progress=lambda p: setattr(job, "progress", p), stopped=lambda: job.stop_requested,
                cancelled=lambda: features.state("optimizer") == "off", blocked=lambda: bool(optimizer_busy()))
            count = sum(len(b) for b in bars.values()) / len(bars)
            if result["tested"] >= 100:
                with contextlib.suppress(OSError):
                    optimizer_speed.write_text(json.dumps({"per_candle": (time.monotonic() - loaded) * _scan_workers()
                                                           / result["tested"] / count}))
            result.update(kind=kind, instrument=instrument, interval=base.interval, trade_type="positional" if positional else "intraday",
                          capital=capital, lots=run.get("futures", {}).get("lots"), direction=run["direction"],
                          opened_before=[{k: r[k] for k in ("strategy", "at")} for r in before] if result["funnel"]["opened"] else [],
                          slippage=f"{cfg['slippage_bps']:g} basis points" if kind == "stock" else "0.02%")
            folder = home() / "optimizer"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{job.id}.xlsx").write_bytes(xlsxexport.optimizer_workbook(result, APP_NAME))
            for old in sorted(folder.glob("*.xlsx"), key=os.path.getmtime)[:-20]:
                old.unlink(missing_ok=True)
            result.pop("rows")                          # every variation is in the workbook
            result["workbook"] = f"/api/optimizer/{job.id}.xlsx"
            job.log(f"Done in {round(time.monotonic() - began)} seconds")
            return result

        job = scan_runner.submit("optimizer", f"Optimize {base.name} on {instrument.removesuffix('.NS')}", work)
        return {"job": job.view()}

    @app.get("/api/optimizer/{job_id}.xlsx")
    def optimizer_workbook(job_id: str):
        if not re.fullmatch(r"[0-9a-f]{12}", job_id):
            raise HTTPException(404, "no such run")
        path = home() / "optimizer" / f"{job_id}.xlsx"
        if not path.exists():
            raise HTTPException(404, "That run's workbook is no longer kept. Run the optimizer again.")
        return Response(path.read_bytes(), media_type=XLSX_TYPE,
                        headers={"Content-Disposition": f'attachment; filename="strategy-optimizer-{job_id}.xlsx"'})

    # -- pair trading and the signal test (Backtest > More tools) ----------------------------------------

    @app.get("/api/pairs/options")
    def pairs_options():
        from . import factortest, pairs
        return {"examples": [{"a": a, "b": b, "group": g} for a, b, g in pairs.EXAMPLES],
                "signals": {k: {"name": v[0], "text": v[1]} for k, v in factortest.SIGNALS.items()},
                "indices": scan_indices()}

    @app.post("/api/pairs/backtest")
    def pairs_backtest(payload: dict):
        from . import pairs
        payload = body_of(payload)
        first, second = symbol_of(payload.get("a")), symbol_of(payload.get("b"))
        if first == second:
            raise ValueError("Choose two different stocks")
        start, end = date_of(payload.get("start"), "Start date"), date_of(payload.get("end"), "End date")
        if end <= start:
            raise ValueError("End date must be after the start date")
        lookback = int(_number(payload, "lookback", 60))
        # Fetch the look-back before the start too, so the first day of the test already has a usable gap.
        from datetime import date as _date, timedelta as _td
        early = (_date.fromisoformat(start) - _td(days=int(lookback * 1.6) + 10)).isoformat()
        bars_a, source_a = stock_bars(first, "1d", early, end)
        bars_b, _ = stock_bars(second, "1d", early, end)
        result = pairs.backtest(bars_a, bars_b, lookback=lookback, entry_z=_number(payload, "entry_z", 2.0),
                                exit_z=_number(payload, "exit_z", 0.5), stop_z=_number(payload, "stop_z", 4.0),
                                max_days=int(_number(payload, "max_days", 0)), capital=_number(payload, "capital", 1_000_000),
                                cost_pct=_number(payload, "cost_pct", 0.05),
                                risk_free_rate_pct=float(settings.get("risk_free_rate_pct")),
                                names=(first.removesuffix(".NS"), second.removesuffix(".NS")), start=start)
        result["data_note"] = f"Daily prices from {source_a['name']}."
        return result

    @app.post("/api/signal-test")
    def signal_test_start(payload: dict):
        import time as time_module

        from . import aiscan, factortest
        payload = body_of(payload)
        index_id = str(payload.get("index", "nifty500"))
        entry = indices.entry(index_id)
        if entry is None or not entry[3] or entry[3] == "bse":
            raise ValueError("Choose an NSE index with a published stock list")
        rows = indices.constituents(index_id)
        if not rows:
            raise ValueError(f"The stock list of {entry[1]} has not loaded yet. Open Indices, wait a moment and try again.")
        signal = str(payload.get("signal", ""))
        if signal not in factortest.SIGNALS:
            raise ValueError("Choose a signal")
        start, end = date_of(payload.get("start"), "Start date"), date_of(payload.get("end"), "End date")
        if end <= start:
            raise ValueError("End date must be after the start date")
        hold, groups = int(_number(payload, "hold", 5)), int(_number(payload, "groups", 5))
        cost_pct = _number(payload, "cost_pct", 0.2)
        from datetime import date as _date, timedelta as _td
        early = (_date.fromisoformat(start) - _td(days=420)).isoformat()      # a year of warm-up for 12-month signals
        cache = aiscan.PriceCache(home() / "scan_cache")

        def load(symbol: str):
            hit = cache.get(symbol, early, end)
            if hit:
                return hit[0]
            bars, source = stock_bars(symbol, "1d", early, end)
            cache.put(symbol, early, end, bars, source["name"])
            if source["name"] != "Yahoo":
                time_module.sleep(0.35)               # brokers cap history requests (Kite: three a second)
            return bars

        def work(job):
            closes, names, skipped = {}, {}, []
            job.progress = {"done": 0, "total": len(rows)}
            for i, row in enumerate(rows, 1):
                if job.stop_requested:
                    job.log(f"Stopped after {i - 1} stocks; testing on those.")
                    break
                symbol = row["symbol"]
                try:
                    closes[symbol] = load(symbol)["Close"]
                    names[symbol] = row.get("name") or symbol
                except Exception as exc:  # noqa: BLE001 - one missing stock does not stop the test
                    skipped.append(symbol)
                    job.log(f"{symbol}: skipped ({str(exc)[:80]})")
                job.progress = {"done": i, "total": len(rows)}
                if i % 50 == 0:
                    job.log(f"Prices loaded for {i} of {len(rows)} stocks")
            job.log(f"Ranking {len(closes)} stocks every {hold} trading days")
            result = factortest.run(closes, signal, start=start, end=end, hold=hold, groups=groups, cost_pct=cost_pct,
                                    names=names)
            result.update(index_name=entry[1], skipped=skipped)
            job.log("Done")
            return result

        job = scan_runner.submit("signal", f"Signal test: {factortest.SIGNALS[signal][0]} on {entry[1]}", work)
        return {"job": job.view()}

    @app.post("/api/patterns/pooled")
    def patterns_pooled(payload: dict):
        """Candle pattern odds with the cases of every stock in an NSE index added together, on day candles
        up to ``end`` (a replay passes its cut, so nothing after it is read)."""
        import time as time_module

        from . import aiscan, candles
        payload = body_of(payload)
        index_id = str(payload.get("index", "nifty50"))
        entry = indices.entry(index_id)
        if entry is None or not entry[3] or entry[3] == "bse":
            raise ValueError("Choose an NSE index with a published stock list")
        rows = indices.constituents(index_id)
        if not rows:
            raise ValueError(f"The stock list of {entry[1]} has not loaded yet. Open Indices, wait a moment and try again.")
        filters = candles.clean_filters(payload.get("filters"))
        min_cases = int(_number(payload, "min_cases", candles.MIN_CASES))
        if not 5 <= min_cases <= 500:
            raise ValueError("Fewest cases to trust must be from 5 to 500")
        end = date_of(payload.get("end") or market.now_ist().strftime("%Y-%m-%d"), "End date")
        years = int(_number(payload, "years", 6))
        if not 1 <= years <= 15:
            raise ValueError("Years of history must be from 1 to 15")
        from datetime import date as _date, timedelta as _td
        start = (_date.fromisoformat(end) - _td(days=365 * years)).isoformat()
        cache = aiscan.PriceCache(home() / "scan_cache")

        def load(symbol: str):
            hit = cache.get(symbol, start, end)
            if hit:
                return hit[0]
            bars, source = stock_bars(symbol, "1d", start, end)
            cache.put(symbol, start, end, bars, source["name"])
            if source["name"] != "Yahoo":
                time_module.sleep(0.35)               # brokers cap history requests (Kite: three a second)
            return bars

        def work(job):
            frames, skipped = {}, []
            job.progress = {"done": 0, "total": len(rows)}
            for i, row in enumerate(rows, 1):
                if job.stop_requested:
                    job.log(f"Stopped after {i - 1} stocks; counting those.")
                    break
                try:
                    bars = load(row["symbol"])
                    frames[row["symbol"]] = bars[bars.index <= pd_ts(end)]
                except Exception as exc:  # noqa: BLE001 - one missing stock does not stop the count
                    skipped.append(row["symbol"])
                    job.log(f"{row['symbol']}: skipped ({str(exc)[:80]})")
                job.progress = {"done": i, "total": len(rows)}
            result = candles.pooled(frames, filters=filters, min_cases=min_cases)
            result.update(index_name=entry[1], skipped=skipped, start=start, end=end,
                          note=(f"Day candles from {start} to {end}. The stock list is today's {entry[1]}, so stocks "
                                "that dropped out of it are missing; that flatters patterns a little."))
            job.log("Done")
            return result

        job = scan_runner.submit("patterns", f"Candle patterns across {entry[1]}", work)
        return {"job": job.view()}

    # -- options ----------------------------------------------------------------

    @app.get("/api/futures")
    def index_futures():
        """Index futures with Kite's live quote, the index level and the basis (future minus spot)."""
        from . import options as opt

        if derivatives.stale() and kite.connected:
            with contextlib.suppress(KiteError):
                derivatives.refresh()
        rows = derivatives.futures()
        if not rows:
            return {"futures": [], "connected": kite.connected,
                    "note": "Connect Kite on the Trade tab to load index futures." if not kite.connected else
                    "Kite returned no index futures yet. Press Refresh from Kite below."}
        names = [f"{r['exchange']}:{r['tradingsymbol']}" for r in rows]
        spots = sorted({opt.SPOT[r["underlying"]] for r in rows if r["underlying"] in opt.SPOT})
        quotes = {}
        with contextlib.suppress(KiteError):
            quotes = kite.quotes(names + spots)
        today = pd_ts(market.now_ist().strftime("%Y-%m-%d"))
        out = []
        for r, name in zip(rows, names, strict=True):
            q = quotes.get(name) or {}
            spot = (quotes.get(opt.SPOT.get(r["underlying"], "")) or {}).get("last_price")
            last, close = q.get("last_price"), (q.get("ohlc") or {}).get("close")
            days = max(int((pd_ts(r["expiry"]) - today).days), 0)
            basis = round(last - spot, 2) if last and spot else None
            out.append({**r, "instrument": name, "ltp": last, "change_pct": round((last / close - 1) * 100, 2) if last and close else None,
                        "oi": q.get("oi"), "volume": q.get("volume"), "spot": spot, "basis": basis, "days": days,
                        "basis_annual_pct": round(basis / spot * 365 / days * 100, 2) if basis is not None and days else None})
        return {"futures": out, "connected": kite.connected, "note": None}

    @app.get("/api/options/underlyings")
    def option_underlyings():
        if derivatives.stale() and kite.connected:
            with contextlib.suppress(KiteError):
                derivatives.refresh()
        return {"underlyings": derivatives.underlyings(), "connected": kite.connected}

    @app.get("/api/options/chain")
    def option_chain(underlying: str, expiry: str = "", width: int = 12):
        from . import options as opt
        underlying = underlying.strip().upper()
        if underlying not in opt.SPOT:
            raise ValueError(f"underlying must be one of {', '.join(opt.SPOT)}")
        if not kite.connected or "get_quotes" not in kite.tools:
            raise ValueError("The option chain is read live from Kite. Open Trade, press Connect and log in to Kite.")
        contracts = derivatives.contracts(underlying)
        if not contracts:
            derivatives.refresh()
            contracts = derivatives.contracts(underlying)
        if not contracts:
            raise ValueError(f"Kite listed no {underlying} options. Refresh the contract list from Kite.")
        expiries = sorted({c["expiry"] for c in contracts if c["expiry"] >= market.now_ist().strftime("%Y-%m-%d")})
        if not expiries:
            raise ValueError(f"Every {underlying} expiry in the contract list has passed. Refresh the contract list from Kite.")
        expiry = expiry or expiries[0]
        if expiry not in expiries:
            raise ValueError("That expiry is not listed.")
        spot_name = opt.SPOT[underlying]
        spot = kite.ltp([spot_name]).get(spot_name)
        if not spot:
            raise ValueError(f"Kite gave no price for {spot_name}.")
        width = max(3, min(int(width), 30))
        near = sorted({c["strike"] for c in contracts if c["expiry"] == expiry}, key=lambda k: abs(k - spot))[: 2 * width + 1]
        wanted = [f"{c['exchange']}:{c['tradingsymbol']}" for c in contracts if c["expiry"] == expiry and c["strike"] in near]
        quotes = {}
        for begin in range(0, len(wanted), 500):
            quotes.update(kite.quotes(wanted[begin:begin + 500]))
        today = market.now_ist().strftime("%Y-%m-%d")
        if first_oi["day"] != today:
            first_oi.update(day=today, values={})
        for name, quote in quotes.items():
            if quote.get("oi") is not None:
                first_oi["values"].setdefault(name, quote["oi"])
        chain = opt.build_chain(contracts, quotes, spot, expiry, market.now_ist(), width, first_oi["values"])
        chain.update(underlying=underlying, spot_instrument=spot_name, expiries=expiries,
                     lot_size=contracts[0]["lot_size"], session=market.session_status())
        return chain

    # -- MCX gold and silver --------------------------------------------------

    def _mcx_contracts():
        if derivatives.stale() and kite.connected:
            with contextlib.suppress(KiteError):
                derivatives.refresh()

    def _mcx_future_row(c: dict, quote: dict, cfg: dict, now) -> dict:
        last, close = quote.get("last_price"), (quote.get("ohlc") or {}).get("close")
        days = mcx.days_to_expiry(c["expiry"], now)
        value = last * c["multiplier"] if last else None
        return {**c, "instrument": f"{c['exchange']}:{c['tradingsymbol']}", "ltp": last,
                "change_pct": round((last / close - 1) * 100, 2) if last and close else None,
                "oi": quote.get("oi"), "volume": quote.get("volume"), "days": days,
                "cutoff": mcx.in_delivery_window(c["expiry"], now, cfg["mcx_exit_days"]),
                "value_per_lot": round(value, 0) if value else None,
                "margin_per_lot": round(value * cfg["mcx_margin_pct"] / 100, 0) if value else None}

    @app.get("/api/mcx")
    def mcx_view():
        """MCX gold and silver: specs, futures with Kite quotes, option expiries, the session and the cut-off."""
        _mcx_contracts()
        view, cfg, now = derivatives.metals(), settings.all(), market.now_ist()
        names = [f"{c['exchange']}:{c['tradingsymbol']}" for m in view["metals"] for c in m["futures"]]
        quotes = {}
        if names and kite.connected and "get_quotes" in kite.tools:
            with contextlib.suppress(KiteError):
                quotes = kite.quotes(names)
        for metal in view["metals"]:
            metal["futures"] = [_mcx_future_row(c, quotes.get(f"{c['exchange']}:{c['tradingsymbol']}") or {}, cfg, now)
                                for c in metal["futures"]]
        view.update(session=mcx.session_status(now), exit_days=cfg["mcx_exit_days"], margin_pct=cfg["mcx_margin_pct"],
                    trade_window=[cfg["mcx_trade_start"], cfg["mcx_trade_end"]])
        return view

    @app.get("/api/mcx/chain")
    def mcx_chain(name: str, expiry: str = "", width: int = 10):
        """An MCX metal's option chain, around the future the options are written on."""
        from . import options as opt
        name = name.strip().upper()
        if name not in mcx.METALS:
            raise ValueError(f"name must be one of {', '.join(mcx.METALS)}")
        if not kite.connected or "get_quotes" not in kite.tools:
            raise ValueError("The MCX option chain is read live from Kite. Open Trade, press Connect and log in to Kite.")
        _mcx_contracts()
        options = [c for c in derivatives.metal_contracts(name) if c["type"] != "FUT"]
        if not options:
            raise ValueError(f"Kite lists no {name} options. MCX lists options on GOLD, GOLDM, SILVER, SILVERM and "
                             f"some smaller contracts only; refresh the contract list or pick another metal.")
        expiries = sorted({c["expiry"] for c in options})
        expiry = expiry or expiries[0]
        if expiry not in expiries:
            raise ValueError("That expiry is not listed.")
        future = next((c for c in derivatives.metal_futures(name) if c["expiry"] >= expiry), None)
        if future is None:
            raise ValueError(f"No {name} future expiring on or after {expiry} is loaded: the option's underlying is missing.")
        spot_name = f"{future['exchange']}:{future['tradingsymbol']}"
        spot = kite.ltp([spot_name]).get(spot_name)
        if not spot:
            raise ValueError(f"Kite gave no price for {spot_name}.")
        width = max(3, min(int(width), 30))
        near = sorted({c["strike"] for c in options if c["expiry"] == expiry}, key=lambda k: abs(k - spot))[: 2 * width + 1]
        wanted = [f"{c['exchange']}:{c['tradingsymbol']}" for c in options if c["expiry"] == expiry and c["strike"] in near]
        quotes = {}
        for begin in range(0, len(wanted), 500):
            quotes.update(kite.quotes(wanted[begin:begin + 500]))
        now = market.now_ist()
        chain = opt.build_chain(options, quotes, spot, expiry, now, width, None, forward=True,
                                close=mcx.close_time(datetime_on(expiry)))
        cfg = settings.all()
        chain.update(underlying=name, spot_instrument=spot_name, future=future, expiries=expiries, lot_size=1,
                     multiplier=mcx.METALS[name]["units_per_lot"], spec=mcx.METALS[name], session=mcx.session_status(now),
                     cutoff=mcx.in_delivery_window(expiry, now, cfg["mcx_exit_days"]), exit_days=cfg["mcx_exit_days"])
        return chain

    @app.get("/api/mcx/positions")
    def mcx_positions(mode: str = "paper"):
        cfg, now = settings.all(), market.now_ist()

        def row(exchange, symbol, quantity, average, last, product=None):
            contract = derivatives.contract(exchange, symbol)
            factor = mcx.multiplier(exchange, symbol)
            return {"instrument": f"{exchange}:{symbol}", "tradingsymbol": symbol, "exchange": exchange,
                    "quantity": quantity, "average": None if average is None else round(float(average), 2), "last": last,
                    "multiplier": factor, "product": product,
                    "pnl": round((last - float(average)) * quantity * factor, 2) if last and average is not None else None,
                    "contract": contract,
                    "cutoff": bool(contract and mcx.in_delivery_window(contract["expiry"], now, cfg["mcx_exit_days"]))}

        rows = []
        if mode == "paper":
            for instrument, held in desk.paper.snapshot()["positions"].items():
                exchange, symbol = instrument.split(":", 1)
                if exchange == mcx.EXCHANGE and held["quantity"] and mcx.name_of(symbol):
                    rows.append(row(exchange, symbol, int(held["quantity"]), held["average_price"], desk.last_price(instrument)[0]))
            return {"positions": rows}
        if mode != "live":
            raise ValueError("mode must be paper or live")
        for p in kite.positions() if kite.connected else []:
            symbol = str(p.get("tradingsymbol", "")).upper()
            if str(p.get("exchange")) == mcx.EXCHANGE and int(p.get("quantity") or 0) and mcx.name_of(symbol):
                r = row(mcx.EXCHANGE, symbol, int(p["quantity"]), p.get("average_price"), p.get("last_price"), p.get("product"))
                kite_multiplier = p.get("multiplier")
                if kite_multiplier and float(kite_multiplier) != r["multiplier"]:
                    r["warning"] = (f"Kite reports a multiplier of {kite_multiplier} for {symbol}; the desk uses "
                                    f"{r['multiplier']}. Trust Kite's P&L and report this.")
                r["pnl"] = p.get("pnl", r["pnl"])                   # Kite's own figure is the authority live
                rows.append(r)
        return {"positions": rows}

    @app.get("/api/options/positions")
    def option_positions(mode: str = "paper"):
        if mode == "paper":
            rows = []
            for instrument, held in desk.paper.snapshot()["positions"].items():
                exchange, symbol = instrument.split(":", 1)
                if exchange in ("NFO", "BFO") and held["quantity"]:
                    last = desk.last_price(instrument)[0]
                    rows.append({"instrument": instrument, "tradingsymbol": symbol, "exchange": exchange, "quantity": held["quantity"],
                                 "average": round(held["average_price"], 2), "last": last,
                                 "pnl": round((last - held["average_price"]) * held["quantity"], 2) if last else None,
                                 "contract": derivatives.contract(exchange, symbol)})
            return {"positions": rows}
        if mode != "live":
            raise ValueError("mode must be paper or live")
        rows = []
        for row in kite.positions() if kite.connected else []:
            if str(row.get("exchange")) in ("NFO", "BFO") and int(row.get("quantity") or 0):
                rows.append({"instrument": f"{row['exchange']}:{row['tradingsymbol']}", "tradingsymbol": row["tradingsymbol"],
                             "exchange": row["exchange"], "quantity": int(row["quantity"]), "average": row.get("average_price"),
                             "last": row.get("last_price"), "pnl": row.get("pnl"), "product": row.get("product"),
                             "contract": derivatives.contract(row["exchange"], row["tradingsymbol"])})
        return {"positions": rows}

    @app.post("/api/backtest/options")
    def backtest_options(payload: dict):
        from . import options as opt
        payload = body_of(payload)
        underlying = str(payload.get("underlying", "NIFTY")).upper()
        if underlying not in opt.SPOT:
            raise ValueError(f"underlying must be one of {', '.join(opt.SPOT)}")
        start, end = date_of(payload.get("start"), "Start date"), date_of(payload.get("end"), "End date")
        interval = str(payload.get("interval", "1d"))
        if interval not in data.INTERVALS:
            raise ValueError(f"interval must be one of {', '.join(data.INTERVALS)}")
        strategy = library.strategy(str(payload.get("strategy", "")))
        from .strategies import check_overnight
        check_overnight(strategy, payload.get("strategy_params"), trade_type_of(payload, interval) == "positional")
        bars, source = None, ""
        if kite.connected:
            with contextlib.suppress(KiteError, data.NoData):
                if interval == "1d":
                    whole = data.kite_bars(kite, opt.SPOT[underlying], "1d", market.now_ist(), raw=True)
                    bars = whole[(whole.index >= pd_ts(start)) & (whole.index <= pd_ts(end))]
                else:
                    instrument = opt.SPOT[underlying]
                    bars = _kite_range_raw(kite, instrument, interval, start, end)
                source = "Kite"
        if (bars is None or bars.empty) and underlying in opt.YAHOO_SPOT:
            bars, source = data.bars_for(opt.YAHOO_SPOT[underlying], interval, start, end, fetch=fetch), "Yahoo"
        if bars is None or bars.empty:
            raise ValueError("No candles for this index. Log in to Kite (it has every index).")
        vix = data.history("^INDIAVIX", fetch=fetch)["Close"]
        positions = strategy.signal(bars, strategy.resolve(payload.get("strategy_params")))
        cfg = settings.all()
        contracts = derivatives.contracts(underlying)
        lot = int(_number(payload, "lot_size", contracts[0]["lot_size"] if contracts else opt.LOT_DEFAULT.get(underlying, 50)))
        lots = int(_number(payload, "lots", 1))
        positional = trade_type_of(payload, interval) == "positional"
        result = scalein.run_all(lambda s, a: opt.run_options(
            underlying, bars, positions, vix, capital=_number(payload, "capital", cfg["paper_capital"]),
            lots=lots, lot_size=lot, side=str(payload.get("side", "calls")),
            moneyness=int(_number(payload, "moneyness", 0)), min_days=_number(payload, "min_days", 2),
            expiry_weekday=int(_number(payload, "expiry_weekday", 3 if underlying in BSE_INDICES else 1)),
            stop_pct=_number(payload, "stop_pct", 0), target_pct=_number(payload, "target_pct", 0),
            stop_rs=_number(payload, "stop_rs", 0), target_rs=_number(payload, "target_rs", 0),
            iv_scale=_number(payload, "iv_scale", 1.0), slippage_pct=_number(payload, "slippage_pct", 1.0),
            intraday=interval != "1d", square_off=cfg["square_off"], strategy_name=strategy.name, steps=s, adds=a,
            entry_window=(cfg["trade_start"], cfg["trade_end"]) if cfg["enforce_trade_window"] else None,
            positional=positional, rr=_number(payload, "rr", 0)),
            scaleout.from_payload(payload.get("steps"), "option", lots), scalein.from_payload(payload.get("adds"), "option", lots))
        skipped = result.get("skipped_entries") or 0
        result.update(interval=interval, data_note=f"Underlying candles from {source}. Option premiums are simulated with "
                      f"Black-Scholes and India VIX × {_number(payload, 'iv_scale', 1.0):g}: Kite keeps no candles for expired contracts."
                      + (f" {skipped} signals were not taken: the capital did not cover the premium." if skipped else "")
                      + ((f" Intraday: buys only between {cfg['trade_start']} and {cfg['trade_end']} (the trade window in "
                          f"Settings)" if cfg["enforce_trade_window"] else " Intraday")
                         + f", everything sold at {cfg['square_off']}, and no new trade on a day after a stoploss or "
                           f"target, as the algo does." if interval != "1d" and not positional else "")
                      + (f" Positional: buys before {cfg['square_off']} on intraday candles and holds overnight (NRML) "
                         f"until the signal turns, a stoploss or target, or expiry." if interval != "1d" and positional else ""),
                      benchmark_name=None, benchmark_note=None)
        return result

    @app.post("/api/backtest/prevday")
    def backtest_prevday(payload: dict):
        from . import options as opt, prevday

        payload = body_of(payload)
        start, end = date_of(payload.get("start"), "Start date"), date_of(payload.get("end"), "End date")
        rules = prevday.Rules.of(payload.get("rules") or {})
        # The day before the start is needed for the first day's levels.
        first = (pd_ts(start) - pd.Timedelta(days=7)).strftime("%Y-%m-%d")
        bars, source = None, ""
        if kite.connected:
            with contextlib.suppress(KiteError, data.NoData):
                bars, source = _kite_range_raw(kite, opt.SPOT["NIFTY"], "5m", first, end), "Kite"
        if bars is None or bars.empty:
            with contextlib.suppress(data.NoData):
                bars, source = data.bars_for("^NSEI", "5m", first, end, fetch=fetch), "Yahoo (last 60 days only)"
        if bars is None or bars.empty:
            raise ValueError("No 5-minute NIFTY candles for this period. Log in to Kite (it keeps them from 2015).")
        vix = data.history("^INDIAVIX", fetch=fetch)["Close"]
        cfg = settings.all()
        contracts = derivatives.contracts("NIFTY")
        lot = int(_number(payload, "lot_size", contracts[0]["lot_size"] if contracts else opt.LOT_DEFAULT["NIFTY"]))
        result = prevday.run(bars, vix, rules, lots=int(_number(payload, "lots", 1)), lot_size=lot,
                             capital=_number(payload, "capital", cfg["paper_capital"]),
                             slippage=_number(payload, "slippage", 0.5), iv_scale=_number(payload, "iv_scale", 0.93),
                             square_off=cfg["square_off"], first_day=start)
        ambiguous = result["prevday"]["ambiguous"]
        result.update(data_note=(
            f"NIFTY 5-minute candles from {source}. Option premiums are modelled with Black-Scholes on India VIX × "
            f"{_number(payload, 'iv_scale', 0.93):g} on a trading-day clock, at the strike your table names, plus "
            f"{_number(payload, 'slippage', 0.5):g} points of slippage each way and the full charges: Kite keeps no "
            f"candles for expired contracts. Real premiums differ, most on expiry day. Expiry is taken as Thursday "
            f"before September 2025 and Tuesday after (a holiday in Settings moves it a day earlier). One trade a day, "
            f"sold at {cfg['square_off']} at the latest. Stoploss and target are checked on 5-minute candles"
            + (f"; {ambiguous} candle{'s' if ambiguous != 1 else ''} reached both and counted as the stoploss." if ambiguous else ".")))
        return result

    @app.post("/api/backtest/emaretest")
    def backtest_emaretest(payload: dict):
        from . import emaretest as er, options as opt

        payload = body_of(payload)
        start, end = date_of(payload.get("start"), "Start date"), date_of(payload.get("end"), "End date")
        rules = er.Rules.of(payload.get("rules") or {})
        underlying = str(payload.get("underlying") or "NIFTY").upper()
        if underlying not in er.UNDERLYINGS:
            raise ValueError(f"{er.NAME} works on {' and '.join(er.UNDERLYINGS)}.")
        trade_on = str(payload.get("trade_on") or "options")
        # Ten days before the start warm up the EMA.
        first = (pd_ts(start) - pd.Timedelta(days=14)).strftime("%Y-%m-%d")
        bars, source = None, ""
        if kite.connected:
            with contextlib.suppress(KiteError, data.NoData):
                bars, source = _kite_range_raw(kite, er.UNDERLYINGS[underlying], rules.timeframe, first, end), "Kite"
        if (bars is None or bars.empty) and underlying in opt.YAHOO_SPOT:
            with contextlib.suppress(data.NoData):
                bars, source = data.bars_for(opt.YAHOO_SPOT[underlying], rules.timeframe, first, end, fetch=fetch), \
                    "Yahoo (last 60 days only)"
        if bars is None or bars.empty:
            raise ValueError(f"No {rules.timeframe} {underlying} candles for this period. Log in to Kite (it keeps "
                             f"them from 2015).")
        vix = data.history("^INDIAVIX", fetch=fetch)["Close"] if trade_on == "options" else None
        cfg = settings.all()
        contracts = derivatives.contracts(underlying)
        lot = int(_number(payload, "lot_size", contracts[0]["lot_size"] if contracts else opt.LOT_DEFAULT[underlying]))
        offset = int(_number(payload, "offset", 0))
        result = er.run(bars, rules, underlying=underlying, trade_on=trade_on, vix=vix, offset=offset,
                        lots=int(_number(payload, "lots", 1)), lot_size=lot,
                        capital=_number(payload, "capital", cfg["paper_capital"]),
                        slippage=_number(payload, "slippage", 0.5), iv_scale=_number(payload, "iv_scale", 0.93),
                        square_off=cfg["square_off"], first_day=start)
        x = result["emaretest"]
        where = ("ATM" if offset == 0 else f"{abs(offset)} strike{'s' if abs(offset) != 1 else ''} "
                 f"{'out of' if offset > 0 else 'in'} the money")
        result.update(data_note=(
            f"{underlying} {rules.timeframe} candles from {source}. Rules: {x['words']}. "
            + (f"Each trade is the index move × {lot} × lots, before any costs: it shows whether the rules have an "
               f"edge, not what an option would have made. "
               if trade_on == "index" else
               f"Options: the {where} CE (Buy) or PE (Sell) of the "
               f"{'monthly' if underlying in er.MONTHLY else 'weekly'} expiry, priced with Black-Scholes on India VIX × "
               f"{_number(payload, 'iv_scale', 0.93):g} on a trading-day clock, plus "
               f"{_number(payload, 'slippage', 0.5):g} points of slippage each way and the full charges: Kite keeps no "
               f"candles for expired contracts, so real premiums differ. ")
            + f"Sold at {cfg['square_off']} at the latest. Stoploss and target are checked on {rules.timeframe} candles"
            + (f"; {x['ambiguous']} trade{'s' if x['ambiguous'] != 1 else ''} touched the stoploss and the target (or the "
               f"stoploss in the entry candle) inside one candle and counted as the stoploss." if x["ambiguous"] else ".")))
        return result

    def futures_candles(underlying: str, interval: str, start: str, end: str, front: dict | None, load_from: str | None = None,
                        spot_only: bool = False):
        """(candles, where from, True for continuous futures): the index future's own candles where Kite keeps them, else
        the index's. ``spot_only``: the index's candles, from ``load_from``."""
        import pandas as pd

        from . import options as opt
        load_from = load_from or start
        stock = underlying not in opt.SPOT
        spot_name = opt.SPOT.get(underlying) or f"NSE:{underlying}"
        yahoo_name = opt.YAHOO_SPOT.get(underlying) or (f"{underlying}.NS" if stock else None)
        bars, source, continuous = None, "", False
        if kite.connected and front and not spot_only:
            instrument = f"{front['exchange']}:{front['tradingsymbol']}"
            with contextlib.suppress(KiteError, data.NoData):
                if interval == "1d":
                    bars = _kite_range_raw(kite, instrument, "1d", start, end, continuous=True)
                    source, continuous = "Kite continuous futures (day candles)", True
                else:
                    contract = _kite_range_raw(kite, instrument, interval, start, end)
                    if not contract.empty and contract.index[0] <= pd_ts(start) + pd.Timedelta(days=5):
                        bars, source = contract, f"Kite, the {front['tradingsymbol']} contract's own candles"
        if (bars is None or bars.empty) and kite.connected:
            with contextlib.suppress(KiteError, data.NoData):
                bars = _kite_range_raw(kite, spot_name, interval, load_from, end)
                source = "Kite index candles (the basis is ignored)" if spot_only else ("Kite index candles as a proxy (Kite keeps intraday candles only for the live contract; "
                          "the basis is ignored)" if interval != "1d" else "Kite index candles as a proxy (basis and rolls ignored)")
        if (bars is None or bars.empty) and yahoo_name:
            bars = data.bars_for(yahoo_name, interval, load_from, end, fetch=fetch)
            source = "Yahoo index candles as a proxy (basis and rolls ignored). Log in to Kite for real futures prices"
        if bars is None or bars.empty:
            raise ValueError("No candles for this index. Log in to Kite (it has every index and its futures).")
        return bars, source, continuous

    @app.post("/api/backtest/futures")
    def backtest_futures(payload: dict):
        import pandas as pd

        from . import futures as fut, options as opt
        from .strategies import check_levels, check_overnight
        payload = body_of(payload)
        underlying = " ".join(str(payload.get("underlying", "NIFTY")).split()).upper()
        stock = underlying not in opt.SPOT
        if stock and underlying not in derivatives.stock_names():
            raise ValueError(f"underlying must be one of {', '.join(opt.SPOT)}, or an F&O stock (refresh the F&O "
                             f"list from Kite to load the stocks)")
        start, end = date_of(payload.get("start"), "Start date"), date_of(payload.get("end"), "End date")
        interval = str(payload.get("interval", "1d"))
        if interval not in data.INTERVALS:
            raise ValueError(f"interval must be one of {', '.join(data.INTERVALS)}")
        strategy = library.strategy(str(payload.get("strategy", "")))
        check_overnight(strategy, payload.get("strategy_params"), trade_type_of(payload, interval) == "positional")
        own = strategy.levels is not None         # its own stoploss and target, worked out on the index's candles
        check_levels(strategy, interval, trade_type_of(payload, interval) == "positional", not stock,
                     any(payload.get(k) for k in ("stop_pct", "target_pct", "target_rs", "rr"))
                     or scaleout.from_payload(payload.get("steps"), "futures", 50).active
                     or scalein.from_payload(payload.get("adds"), "futures", 1).active)
        # Its averages settle on candles before the start date; no trade is taken there.
        load_from = (pd_ts(start) - pd.Timedelta(days=60)).strftime("%Y-%m-%d") if own else start
        exchange = exchange_of(underlying)
        if stock:
            front = None
            with contextlib.suppress(KiteError):
                front = next((c for c in derivatives.chain(underlying) if c["type"] == "FUT"), None)
        else:
            front = next((c for c in derivatives.futures() if c["underlying"] == underlying), None)
        bars, source, continuous = futures_candles(underlying, interval, start, end, front, load_from, spot_only=own)
        if stock:
            source = source.replace("index candles", "stock candles")
        levels = strategy.levels(bars, **strategy.resolve(payload.get("strategy_params"))) if own else None
        bars = bars[(bars.index >= pd_ts(start) - pd.Timedelta(days=0 if own else 1)) & (bars.index <= pd_ts(end))]
        signal = levels["side"] if own else strategy.signal(bars, strategy.resolve(payload.get("strategy_params")))
        cfg = settings.all()
        listed_lot = (front or {}).get("lot_size") or next(
            (r["lot_size"] for r in derivatives.margin_underlyings() if r["name"] == underlying and r["lot_size"]), None)
        lot = int(_number(payload, "lot_size", listed_lot or opt.LOT_DEFAULT.get(underlying, 50)))
        lots = int(_number(payload, "lots", 1))
        # Buy today, sell tomorrow says its own side (Buy or Sell today): the futures follow it either way.
        direction = "both" if strategy.overnight else str(payload.get("direction", "long"))
        result = scalein.run_all(lambda s, a: fut.run_futures(
            bars, signal, underlying=underlying, lot_size=lot, lots=lots, steps=s, adds=a,
            capital=_number(payload, "capital", cfg["paper_capital"]), direction=direction,
            margin_pct=_number(payload, "margin_pct", 12.0), stop_pct=_number(payload, "stop_pct", 0),
            target_pct=_number(payload, "target_pct", 0), slippage_pct=_number(payload, "slippage_pct", 0.02),
            stop_rs=_number(payload, "stop_rs", 0), target_rs=_number(payload, "target_rs", 0),
            intraday=interval != "1d", trade_start=cfg["trade_start"], trade_end=cfg["trade_end"], square_off=cfg["square_off"],
            positional=trade_type_of(payload, interval) == "positional", continuous=continuous, carry_pct=_number(payload, "carry_pct", 7.0), holidays=frozenset(market.HOLIDAYS),
            exchange=exchange, strategy_name=strategy.name, rr=_number(payload, "rr", 0), levels=levels),
            scaleout.from_payload(payload.get("steps"), "futures", lots),
            scalein.from_payload(payload.get("adds"), "futures", lots))
        m = result["metrics"]
        notes = [f"Prices: {source}."]
        if own:
            notes.append("Entered at the open of the candle after the signal and held overnight until the stoploss, the "
                         "target or the trailing stoploss. Stoploss and target are checked on these candles; when one "
                         "candle reaches both, the stoploss counts. The cost of moving to the next month's contract is not "
                         "included."
                         + (f" {m['gapped_entries']} signals were not taken: the next open was already past the stoploss "
                            f"or the target." if m["gapped_entries"] else ""))
        elif interval != "1d" and trade_type_of(payload, interval) == "positional":
            notes.append("Positional: held overnight until the signal turns, a stoploss or a target; rolls are not "
                         "modelled on intraday candles. F&O futures algos read day candles.")
        if continuous:
            notes.append(f"{m['rolls']} monthly rolls, each charged a round trip with the basis taken out at {_number(payload, 'carry_pct', 7.0):g}% a year.")
        if m["skipped_entries"]:
            notes.append(f"{m['skipped_entries']} entries were skipped: equity did not cover the margin.")
        notes.append(f"Margin assumed {_number(payload, 'margin_pct', 12.0):g}% of contract value (about ₹{m['margin_per_lot']:,.0f} a lot now). "
                     "Buy & hold is the index itself without leverage.")
        result.update(interval=interval, data_note=" ".join(notes), benchmark_name=None, benchmark_note=None)
        return result

    # Option strategy setups kept by name, shared by the backtest and the algo page (desk/setups.py)

    @app.get("/api/option-setups")
    def option_setups_list():
        return {"items": option_setups.all()}

    @app.post("/api/option-setups")
    def option_setups_save(payload: dict):
        return option_setups.save(body_of(payload))

    @app.delete("/api/option-setups/{item_id}")
    def option_setups_delete(item_id: str):
        if not option_setups.delete(item_id):
            raise HTTPException(404, "No saved setup with that id.")
        return {"deleted": item_id}

    @app.post("/api/backtest/structure")
    def backtest_structure(payload: dict):
        import pandas as pd

        from . import options as opt, optstrat
        payload = body_of(payload)
        underlying = str(payload.get("underlying", "NIFTY")).upper()
        if underlying not in opt.SPOT:
            raise ValueError(f"underlying must be one of {', '.join(opt.SPOT)}")
        start, end = date_of(payload.get("start"), "Start date"), date_of(payload.get("end"), "End date")
        mode = str(payload.get("mode", "positional"))
        minutes = mode in ("intraday", "overnight")            # enter today, exit tomorrow runs on intraday candles too
        interval = str(payload.get("interval", "5m" if minutes else "1d"))
        if minutes and interval not in ("1m", "2m", "3m", "4m", "5m", "15m", "30m"):
            raise ValueError("Intraday and enter-today-exit-tomorrow structures use 1, 2, 3, 4, 5, 15 or 30-minute "
                             "candles.")
        if not minutes:
            interval = "1d"
        bars, source = None, ""
        if kite.connected:
            with contextlib.suppress(KiteError, data.NoData):
                bars = _kite_range_raw(kite, opt.SPOT[underlying], interval, start, end)
                source = "Kite"
        if (bars is None or bars.empty) and underlying in opt.YAHOO_SPOT:
            bars, source = data.bars_for(opt.YAHOO_SPOT[underlying], interval, start, end, fetch=fetch), "Yahoo"
        if bars is None or bars.empty:
            raise ValueError("No candles for this index. Log in to Kite (it has every index, intraday for years).")
        bars = bars[(bars.index >= pd_ts(start) - pd.Timedelta(days=1)) & (bars.index <= pd_ts(end))]
        vix = data.history("^INDIAVIX", fetch=fetch)["Close"]
        signal = None
        if mode == "signal":
            strategy = library.strategy(str(payload.get("strategy", "")))
            signal = strategy.signal(bars, strategy.resolve(payload.get("strategy_params")))
        weekdays = payload.get("weekdays") or [0, 1, 2, 3, 4]
        if not isinstance(weekdays, list) or not all(isinstance(d, int) and 0 <= d <= 4 for d in weekdays):
            raise ValueError("weekdays must be a list of 0 (Mon) to 4 (Fri)")
        contracts = derivatives.contracts(underlying)
        lot = int(_number(payload, "lot_size", contracts[0]["lot_size"] if contracts else opt.LOT_DEFAULT.get(underlying, 50)))
        cfg = settings.all()
        times = [str(payload.get("entry_time", "09:20")), str(payload.get("exit_time", "15:15"))]
        for t in times:
            if not re.fullmatch(r"(0?9|1[0-5]):[0-5]\d", t):
                raise ValueError("Entry and exit times must be between 09:15 and 15:30, like 09:20")
        premiums = str(payload.get("premiums") or "real")
        if premiums not in ("real", "model"):
            raise ValueError("premiums must be real or model")
        stored_days = chain_history.covers(underlying, bars.index[0].date(), bars.index[-1].date()) if premiums == "real" else 0
        minute_days = (sim_history.covers(underlying, bars.index[0].date(), bars.index[-1].date())
                       if premiums == "real" and minutes else 0)
        lots = int(_number(payload, "lots", 1))
        result = scalein.run_all(lambda s, a: optstrat.run_structure(
            underlying, bars, vix, structure=str(payload.get("structure", "")), mode=mode, lot_size=lot,
            history=chain_history if stored_days else None, minutes=sim_history if minute_days else None,
            play=legplay.from_payload(payload.get("play"), mode), steps=s, adds=a,
            lots=lots, capital=_number(payload, "capital", cfg["paper_capital"]),
            k=int(_number(payload, "k", 2)), w=int(_number(payload, "w", 4)), expiry_kind=str(payload.get("expiry_kind", "weekly")),
            min_days=_number(payload, "min_days", 0 if minutes else 1), weekdays=tuple(weekdays),
            entry_time=times[0], exit_time=times[1], exit_days_before=int(_number(payload, "exit_days_before", 0)),
            exit_weekday=_exit_weekday(payload) if mode == "positional" else None,
            exit_expiry=payload.get("exit_expiry") if mode == "positional" else None,
            leg_sl_pct=_number(payload, "leg_sl_pct", 0), stop_pct=_number(payload, "stop_pct", 0),
            target_pct=_number(payload, "target_pct", 0), pct_of=str(payload.get("pct_of") or "premium"), signal=signal, margin_pct=_number(payload, "margin_pct", default_margin_pct(underlying)),
            iv_scale=_number(payload, "iv_scale", 1.0), skew=_number(payload, "skew", 0.0),
            slippage_pct=_number(payload, "slippage_pct", 1.0), slippage_pts=_number(payload, "slippage_pts", 0.0),
            holidays=frozenset(market.HOLIDAYS),
            leg_exits=risk.from_payload(payload.get("leg_exits"), "Each leg",
                                        legacy={"stop_loss": _number(payload, "leg_sl_pct", 0)}),
            leg_scope=str(payload.get("leg_scope") or "sold"), legs=payload.get("legs") or None,
            stop_rs=_number(payload, "stop_rs", 0), target_rs=_number(payload, "target_rs", 0),
            expiry_ahead=_number(payload, "expiry_ahead", 0), rr=_number(payload, "rr", 0),
            hedge_exit=str(payload.get("hedge_exit") or "all"), dte=payload.get("dte") or (),
            lock=risk.lock_from_payload(payload.get("lock")),
            entry_filter=entryfilter.from_payload(payload.get("entry_filter"))),
            scaleout.from_payload(payload.get("steps"), "structure", lots), scalein.from_payload(payload.get("adds"), "structure", lots))
        m = result["metrics"]
        notes = [f"Index candles from {source}.", _premium_note(result.get("pricing"), premiums, mode, underlying,
                                                              _number(payload, "iv_scale", 1.0))]
        notes += result.get("warnings") or []
        notes += result.get("notes") or []
        if m["skipped_entries"]:
            notes.append(f"{m['skipped_entries']} entries skipped: equity did not cover the margin.")
        if m.get("legs_stopped"):
            notes.append(f"{m['legs_stopped']} legs hit their own stoploss or target.")
        if m.get("reentries"):
            notes.append(f"{m['reentries']} re-entries after a stoploss.")
        if m.get("avg_margin"):
            notes.append(f"Average margin blocked ₹{m['avg_margin']:,.0f}; trade returns are on that margin.")
        result.update(interval=interval, data_note=" ".join(notes), benchmark_name=None, benchmark_note=None)
        return result

    def _premium_note(used: dict | None, premiums: str, mode: str, underlying: str, iv_scale: float) -> str:
        model = f"Black-Scholes on India VIX × {iv_scale:g}"
        if premiums == "model":
            return f"Every premium is modelled ({model}), as you chose."
        if not used:
            from .fno import exchange_of

            if exchange_of(underlying) == "BFO" and mode not in ("intraday", "overnight"):
                return (f"Every premium is modelled ({model}): real option prices are stored for NSE indices only, "
                        f"so {underlying} (BSE) is always modelled. The model uses one volatility for entry and exit, so "
                        "it misses how far option prices usually sit above the moves that follow; treat short-option "
                        "results as a comparison of settings, not a forecast.")
            if mode in ("intraday", "overnight"):
                return (f"Every premium is modelled ({model}): no live chain recorded and no 1-minute prices "
                        f"downloaded for these days for {underlying}. Download them under Real option prices.")
            return (f"Every premium is modelled ({model}): no NSE history imported for this period for {underlying}. "
                    "Import NSE history under Real option prices to use traded prices.")
        fills = sum(used[k] for k in ("traded", "settle", "recorded", "minute", "model"))
        parts = []
        if used["traded"]:
            parts.append(f"{used['traded']} from NSE traded prices")
        if used["settle"]:
            parts.append(f"{used['settle']} from NSE settlement prices (strike did not trade that day)")
        if used["recorded"]:
            parts.append(f"{used['recorded']} from recorded live prices")
        if used["minute"]:
            parts.append(f"{used['minute']} from downloaded 1-minute prices")
        if used["model"]:
            parts.append(f"{used['model']} modelled ({model}) where no real price was stored")
        text = f"Premiums of {fills} fills: " + "; ".join(parts) + "."
        if used["expiry"]:
            text += f" {used['expiry']} legs settled at expiry against the index close."
        if mode in ("intraday", "overnight") and used["recorded"] + used["minute"] == 0:
            text += (" The NSE bhavcopy has one price a day, so intraday entries need the live chain recorder or the "
                     "downloaded 1-minute prices.")
        return text

    from .options import SPOT as opt_spot

    @app.get("/api/options/history")
    def option_history_status():
        cfg = settings.all()
        return {**chain_history.status(), "recorder": {"underlyings": cfg["chain_recorder"],
                                                       "minutes": cfg["chain_recorder_minutes"],
                                                       "far_minutes": cfg["chain_recorder_far_minutes"],
                                                       "keep_days": cfg["chain_recorder_keep_days"],
                                                       "state": chain_recorder.state,
                                                       "last": chain_recorder.last},
                "choices": list(HISTORY_UNDERLYINGS), "defaults": list(HISTORY_DEFAULT), "proxy": bool(nse_proxy()),
                "spots": list(opt_spot)}

    @app.get("/api/options/history/minutes.csv")
    def option_history_minutes(underlying: str = "NIFTY", day: str = ""):
        """One day's saved minute option prices of one index, as CSV."""
        from . import options as opt, taxreport as tax
        underlying = underlying.upper()
        if underlying not in opt.SPOT:
            raise ValueError(f"underlying must be one of {', '.join(opt.SPOT)}")
        when = datetime.strptime(date_of(day or market.now_ist().strftime("%Y-%m-%d"), "Day"), "%Y-%m-%d").date()
        rows = chain_history.snapshot_rows(underlying, when)
        if not rows:
            raise ValueError(f"No option prices of {underlying} were saved on {when:%d %b %Y}.")
        fields = ["time", "expiry", "strike", "type", "price", "bid", "ask", "oi", "volume", "iv", "index"]
        name = f"tradesetu-option-prices-{underlying}-{when:%Y-%m-%d}.csv"
        return Response(tax.to_csv(rows, fields), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.post("/api/options/history/import")
    def option_history_import(payload: dict):
        payload = body_of(payload)
        start = datetime.strptime(date_of(payload.get("start"), "From"), "%Y-%m-%d").date()
        end = datetime.strptime(date_of(payload.get("end"), "To"), "%Y-%m-%d").date()
        today = market.now_ist().date()
        if start > end or end > today:
            raise ValueError("From must be before To, and To no later than today.")
        if start.year < 2010:
            raise ValueError("NSE's archive of these files starts around 2000, but weekly options began in 2016-2019; "
                             "start from 2010 or later.")
        underlyings = payload.get("underlyings") or list(HISTORY_DEFAULT)
        if not isinstance(underlyings, list) or not underlyings or not set(underlyings) <= set(HISTORY_UNDERLYINGS):
            raise ValueError(f"underlyings must be some of {', '.join(HISTORY_UNDERLYINGS)}")
        return chain_history.start_import(start, end, underlyings)

    @app.post("/api/options/history/stop")
    def option_history_stop():
        chain_history.stop()
        return chain_history.job

    def _index_spot(underlying: str) -> tuple[float, str]:
        """The index's latest price and where it came from: Kite's last price, else Yahoo's last close."""
        from . import options as opt
        if kite.connected:
            with contextlib.suppress(KiteError):
                spot = float(kite.ltp([opt.SPOT[underlying]]).get(opt.SPOT[underlying]) or 0)
                if spot > 0:
                    return spot, "index price from Kite"
        if underlying in opt.YAHOO_SPOT:
            with contextlib.suppress(data.NoData, KeyError, IndexError):
                return float(data.history(opt.YAHOO_SPOT[underlying], fetch=fetch)["Close"].iloc[-1]), "index price: last close from Yahoo"
        return 0.0, ""

    @app.get("/api/options/spot")
    def option_spot(underlying: str = "NIFTY"):
        """The index's price and at-the-money strike now, so the leg editor can show each strike's price today."""
        from . import options as opt
        underlying = underlying.upper()
        if underlying not in opt.SPOT:
            raise ValueError(f"underlying must be one of {', '.join(opt.SPOT)}")
        spot, source = _index_spot(underlying)
        step = opt.STRIKE_STEP.get(underlying, 50)
        return {"underlying": underlying, "spot": round(spot, 2) if spot else None, "step": step,
                "atm": round(spot / step) * step if spot else None, "source": source}

    @app.post("/api/options/payoff")
    def option_payoff(payload: dict):
        """One option structure worked out now: legs, payoff, breakevens, maximum profit and loss, Greeks, margin."""
        import pandas as pd

        from . import options as opt, optstrat
        payload = body_of(payload)
        underlying = str(payload.get("underlying", "NIFTY")).upper()
        if underlying not in opt.SPOT:
            raise ValueError(f"underlying must be one of {', '.join(opt.SPOT)}")
        structure = str(payload.get("structure", ""))
        own, ahead = optstrat.expiry_shift(payload.get("legs") or None, _number(payload, "expiry_ahead", 0))
        specs = optstrat.legs_for(structure, int(_number(payload, "k", 2)), int(_number(payload, "w", 4)), own)
        sources = []
        spot = _number(payload, "spot", 0)
        if spot <= 0:
            spot, said = _index_spot(underlying)
            if said:
                sources.append(said)
        if spot <= 0:
            raise ValueError(f"No price for {underlying}. Type the index level in Spot, or log in to Kite.")
        iv_pct = _number(payload, "iv_pct", 0)
        if iv_pct <= 0:
            try:
                iv_pct = float(data.history("^INDIAVIX", fetch=fetch)["Close"].iloc[-1]) * _number(payload, "iv_scale", 1.0)
            except (data.NoData, KeyError, IndexError):
                raise ValueError("No India VIX to use as the volatility. Type the volatility (IV %).") from None
            sources.append(f"volatility: India VIX × {_number(payload, 'iv_scale', 1.0):g}")
        expiry_kind = str(payload.get("expiry_kind", "weekly"))
        if expiry_kind not in ("weekly", "monthly"):
            raise ValueError("expiry_kind must be weekly or monthly")
        if expiry_kind == "weekly" and underlying not in ("NIFTY", "SENSEX"):
            raise ValueError(f"{underlying} has had only monthly options since November 2024. Choose monthly expiry.")
        days = payload.get("days")
        far_days = payload.get("far_days")
        moment = pd.Timestamp(market.now_ist().replace(tzinfo=None))
        holidays = frozenset(market.HOLIDAYS)
        near = optstrat.expiry_ahead_of(underlying, moment, expiry_kind, 0.0, ahead, holidays)
        if days in (None, ""):
            days = max((near - moment).total_seconds() / 86400, 0.0)
            sources.append(f"{'near ' if any(x['series'] == 'far' for x in specs) else ''}expiry {near:%a %d %b}")
        if far_days in (None, "") and any(x["series"] == "far" for x in specs):
            base = moment + pd.Timedelta(days=float(_number(payload, "days", days)))
            far = optstrat.expiry_after(underlying, max(base, near) + pd.Timedelta(minutes=1), expiry_kind, 0.0, holidays)
            far_days = (far - moment).total_seconds() / 86400
            sources.append(f"far expiry {far:%a %d %b}")
        # Legs that name their own expiry (next weekly, next monthly...): that expiry, counted from now.
        own_dates, series_days = {}, dict(payload.get("series_days") or {})
        for series in sorted({x["series"] for x in specs if x["type"] != "FUT"} - {"near", "far"}):
            optstrat.check_series(series, underlying, "Leg expiry")
            kind, n = optstrat.series_kind(series)
            own_dates[series] = optstrat.expiry_ahead_of(underlying, moment, kind, 0.0, n, holidays)
            if series_days.get(series) in (None, ""):
                series_days[series] = (own_dates[series] - moment).total_seconds() / 86400
                sources.append(f"{optstrat.SERIES[series].lower()} expiry {own_dates[series]:%a %d %b}")
        contracts = derivatives.contracts(underlying)
        if not contracts and kite.connected:
            with contextlib.suppress(KiteError):
                derivatives.refresh()
                contracts = derivatives.contracts(underlying)
        lot = int(_number(payload, "lot_size", contracts[0]["lot_size"] if contracts else opt.LOT_DEFAULT.get(underlying, 50)))
        premiums = payload.get("premiums") or None
        labels = payload.get("labels") if premiums else None
        args = {"k": int(_number(payload, "k", 2)), "w": int(_number(payload, "w", 4)), "lots": int(_number(payload, "lots", 1)),
                "lot_size": lot, "margin_pct": _number(payload, "margin_pct", default_margin_pct(underlying))}

        def work(iv_now, near_days, far_now, given, given_labels):
            return optstrat.analyse(
                underlying, structure, spot=spot, iv=iv_now / 100, days=float(_number({"days": near_days}, "days", 0)),
                far_days=None if far_now in (None, "") else float(_number({"far_days": far_now}, "far_days", 0)),
                premiums=given, labels=given_labels, legs=own, series_days=series_days, **args)

        result = work(iv_pct, days, far_days, premiums, labels)
        notes = []
        if premiums is None:
            typed = [name for name in ("spot", "days", "far_days") if payload.get(name) not in (None, "")]
            if typed:
                notes.append("Premiums are modelled because you typed " + " and ".join(
                    {"spot": "Spot", "days": "Days to expiry", "far_days": "Days to far expiry"}[n] for n in typed)
                    + ". Clear those boxes to fill premiums from Kite.")
            else:
                live = _kite_premiums(kite, derivatives, underlying, result["legs"], contracts, near,
                                      None if far_days in (None, "") else moment + pd.Timedelta(days=float(far_days)),
                                      own_dates)
                notes += live["notes"]
                if live["premiums"]:
                    days = live["days"] if live["days"] is not None else days
                    far_days = live["far_days"] if live["far_days"] is not None else far_days
                    series_days.update(live["series_days"])
                    result = work(iv_pct, days, far_days, live["premiums"], live["labels"])
                    implied = [g["iv_pct"] for g in result["legs"] if g.get("iv_implied")]
                    if implied and payload.get("iv_pct") in (None, ""):
                        iv_pct = sum(implied) / len(implied)
                        sources = [x for x in sources if not x.startswith("volatility:")]
                        sources.append("volatility: average implied volatility of the legs from Kite")
                        result = work(iv_pct, days, far_days, live["premiums"], live["labels"])
                    sources.append(live["source"])
        result["sources"] = sources
        result["notes"] = notes + result["notes"]
        return result

    @app.post("/api/screens/run")
    def run_screen(payload: dict):
        from . import screens as screens_module
        payload = body_of(payload)
        key = str(payload.get("screen", ""))
        if key not in screens_module.SCREENS:
            raise ValueError(f"screen must be one of {', '.join(screens_module.SCREENS)}")
        universe = str(payload.get("universe") or screens_module.SCREENS[key]["universe"])
        entry = indices.entry(universe)
        if entry is None:
            raise ValueError("no such index")
        if not entry[3]:
            raise ValueError(f"{entry[1]} has no published stock list to screen. Pick a Nifty index.")
        rows = indices.constituents(universe)
        if not rows:
            raise ValueError(f"The stock list of {entry[1]} has not loaded yet. Open Indices, wait a moment and try again.")
        missing = [r["symbol"] for r in rows if not fundamentals.get(r["symbol"])]
        if missing:
            fundamentals.queue(missing)
        out = screens_module.run(key, rows, fundamentals.get)
        out.update(universe=universe, universe_name=entry[1],
                   note=(f"Figures for {out['missing']} of {out['total']} stocks are still loading (about 2 a second); run it "
                         "again in a minute for the full list." if out["missing"] else None))
        return out

    @app.post("/api/backtest/portfolio")
    def backtest_portfolio(payload: dict):
        from . import portfolio as pf
        payload = body_of(payload)
        key = str(payload.get("portfolio", "") or "")
        weights = payload.get("weights") or (pf.PORTFOLIOS[key]["weights"] if key in pf.PORTFOLIOS else None)
        if not isinstance(weights, dict) or not weights:
            raise ValueError("Choose a portfolio or give weights")
        clean = {}
        for symbol, weight in weights.items():
            name = str(symbol).upper().strip()
            if name != pf.CASH:
                name = safe_ticker_component(name if name.endswith((".NS", ".BO")) else name + ".NS")
            if isinstance(weight, bool) or not isinstance(weight, (int, float)):
                raise ValueError("Weights must be numbers")
            if weight:
                clean[name] = float(weight)
        prices = {}
        for symbol in [s for s in clean if s != pf.CASH] + ["NIFTYBEES.NS"]:
            try:
                prices[symbol] = data.history(symbol, fetch=fetch)["Close"]
            except data.NoData as exc:
                if symbol in clean:
                    raise ValueError(f"No price history for {symbol}") from exc
        start = payload.get("start") and date_of(payload.get("start"), "Start date")
        end = payload.get("end") and date_of(payload.get("end"), "End date")
        result = pf.run_portfolio(prices, clean, capital=_number(payload, "capital", 1_000_000),
                                  rebalance=str(payload.get("rebalance", "Q")), cash_rate_pct=_number(payload, "cash_rate_pct", 6.5),
                                  cost_pct=_number(payload, "cost_pct", 0.1), start=start, end=end)
        result["strategy"]["name"] = pf.PORTFOLIOS[key]["name"] if key in pf.PORTFOLIOS and not payload.get("weights") else "Custom portfolio"
        result.update(interval="1d", symbol="Portfolio", benchmark_name=None, benchmark_note=None, buy_hold_name="Nifty 50 (NIFTYBEES)",
                      data_note=f"Daily ETF prices from Yahoo. Rebalanced {pf.FREQUENCIES[result['params']['rebalance']]}; "
                                f"cash earns {_number(payload, 'cash_rate_pct', 6.5):g}% a year. Buy & hold is NIFTYBEES alone."
                                + (f" Price errors corrected: {', '.join(result['splits'])}." if result.get("splits") else ""))
        return result

    # -- journal and tax export ---------------------------------------------------

    def _export_rows(kind: str, mode: str, fy: str):
        from . import taxreport as tax
        if mode not in ("paper", "live"):
            raise ValueError("mode must be paper or live")
        if kind == "journal":
            return [r for r in reversed(desk.journal_rows(100000)) if r.get("mode") == mode], tax.JOURNAL_FIELDS
        if kind == "fills":
            from .pnl import round_parts, settle
            return [{**f, **round_parts(f["parts"], f.get("charges") or 0)}
                    for f in settle([f for f in desk.ledger.fills() if f.get("mode") == mode])], tax.FILL_FIELDS
        if kind == "pnl":
            return desk.ledger.closed_trades(mode), tax.PNL_FIELDS
        if kind == "tax-lots":
            return [lot for lot in tax.tax_lots(desk.ledger.fills(), mode) if not fy or lot["fy"] == fy], tax.LOT_FIELDS
        raise HTTPException(404, "unknown export")

    def _export_name(kind: str, mode: str, fy: str, ext: str) -> str:
        return f"tradesetu-{kind}-{mode}{'-FY' + fy if fy else ''}.{ext}"

    @app.get("/api/export/{kind}.csv")
    def export_csv(kind: str, mode: str = "live", fy: str = ""):
        from . import taxreport as tax
        rows, fields = _export_rows(kind, mode, fy)
        return Response(tax.to_csv(rows, fields), media_type="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{_export_name(kind, mode, fy, "csv")}"'})

    @app.get("/api/export/{kind}.xlsx")
    def export_xlsx(kind: str, mode: str = "live", fy: str = ""):
        rows, _ = _export_rows(kind, mode, fy)
        from . import xlsxexport
        extra = {}
        if kind == "tax-lots":
            # Losses carry from year to year, so the statement always covers every year, whatever ``fy`` shows.
            from . import taxreport as tax
            every = tax.tax_lots(desk.ledger.fills(), mode)
            extra = {"years": [y for y in tax.summary(every) if not fy or y["fy"] == fy],
                     "statement": _tax_statement(every)}
        data = xlsxexport.workbook(kind, rows, mode, fy=fy, **extra)
        return Response(data, media_type=XLSX_TYPE,
                        headers={"Content-Disposition": f'attachment; filename="{_export_name(kind, mode, fy, "xlsx")}"'})

    # -- backtest workbook and file hand-off -------------------------------------------------------------

    @app.post("/api/backtest/export.xlsx")
    def backtest_export(payload: dict):
        """The result on the Backtest page as an Excel workbook, with charts. The page sends back the result it
        shows (and its "Can you trust this result?" lines), so the file matches the screen exactly."""
        from . import btexport
        payload = body_of(payload)
        result = payload.get("result")
        checks = payload.get("checks") if isinstance(payload.get("checks"), list) else []
        notes = payload.get("notes") if isinstance(payload.get("notes"), list) else []
        data_ = btexport.workbook(result, checks=checks, notes=notes, app_name=APP_NAME)
        return Response(data_, media_type=XLSX_TYPE,
                        headers={"Content-Disposition": f'attachment; filename="{btexport.filename(result, APP_NAME)}"'})

    # -- all data as one file, and back (Settings → Your data) -------------------------------------------------

    def everything_live() -> list[str]:
        names = [a["name"] for a in algos.list() if a["enabled"] and a["mode"] == "live"]
        for more in algos.extra_live:
            names += more()
        return names

    backups = app.state.backups = backup_module.Backups(live_names=everything_live)
    algos.extra_ticks.append(backups.tick)

    @app.get("/api/backup")
    def backup_status(sizes: bool = False):
        return {**backups.status(), "hosted": hosted, **({"stored": backup_module.inventory()} if sizes else {})}

    @app.post("/api/backup")
    def backup_start(payload: dict):
        password = str(body_of(payload).get("password") or "")
        if password and hosted and not auth.check_password(password):
            raise ValueError("That is not this desk's sign-in password.")
        backups.start(password)
        if password:
            desk.notifier.notify("Backup with keys", "A backup file holding your broker keys (locked with the desk "
                                 "password) is being made. If that was not you, change the desk password.", "warn")
        return backups.status()

    @app.post("/api/backup/cancel")
    def backup_cancel():
        backups.cancel()
        return backups.status()

    @app.delete("/api/backup")
    def backup_delete():
        backups.delete()
        return backups.status()

    @app.get("/dl/backup/{token}")
    def backup_file(token: str):
        """The finished file, by its own random link: a browser can carry on a broken download with it (byte
        ranges) after the sign-in ended or the desk restarted, and the phone app can hand it to the browser."""
        path = backups.path_of(token)
        if path is None:
            return HTMLResponse("<p>This download has expired. Make a new file in Settings, Your data.</p>", status_code=404)
        return FileResponse(path, media_type="application/zip", filename=path.name)

    @app.post("/api/restore/upload")
    def restore_upload(payload: dict):
        payload = body_of(payload)
        return backups.upload_begin(str(payload.get("name") or ""), payload.get("size"))

    @app.post("/api/restore/chunk")
    async def restore_chunk(request: Request, offset: int):
        if int(request.headers.get("content-length") or 0) > backup_module.UPLOAD_CHUNK_MAX:
            raise ValueError("That piece is too large.")
        raw = bytearray()
        async for block in request.stream():
            raw += block
            if len(raw) > backup_module.UPLOAD_CHUNK_MAX:
                raise ValueError("That piece is too large.")
        return await run_in_threadpool(backups.upload_chunk, offset, bytes(raw))

    @app.get("/api/restore")
    def restore_describe():
        return backups.describe()

    @app.delete("/api/restore")
    def restore_drop():
        backups.upload_drop()
        return backups.status()

    @app.post("/api/restore")
    def restore_run(payload: dict):
        payload = body_of(payload)
        if payload.get("confirm") is not True:
            raise ValueError("Confirm that everything on this desk is to be replaced.")
        backups.restore(str(payload.get("password") or ""))
        return backups.status()

    @app.post("/api/restore/start")
    def restore_start_desk(payload: dict):
        """End the hold: the user says the old desk is off."""
        if body_of(payload).get("old_desk_off") is not True:
            raise ValueError("Switch the old desk off first, then tick the box.")
        if held["on"]:
            backup_module.release_hold()
            held["on"] = False
            start = getattr(app.state, "start_trading", None)
            if start:
                start()
        return backups.status()

    handoffs: dict[str, tuple[float, str, str, bytes]] = {}

    @app.post("/api/download/handoff")
    async def download_handoff(request: Request):
        """A file the phone app has fetched, kept for a few minutes behind a one-off link. The app's WebView cannot
        save files, so the app opens that link in the phone's browser, which saves it to Downloads."""
        body = await request.body()
        if not body or len(body) > HANDOFF_MAX_BYTES:
            raise ValueError("Nothing to save, or the file is too large (25 MB at most).")
        name = re.sub(r"[^A-Za-z0-9._ -]+", "-", request.headers.get("x-file-name") or "download").strip(" .-")[:150]
        ctype = (request.headers.get("content-type") or "application/octet-stream").split(";")[0].strip()
        if not re.fullmatch(r"[A-Za-z0-9.+-]+/[A-Za-z0-9.+-]+", ctype):
            ctype = "application/octet-stream"
        now = datetime.now().timestamp()
        for key in [k for k, v in handoffs.items() if v[0] < now]:
            handoffs.pop(key, None)
        while len(handoffs) >= HANDOFF_MAX_FILES:
            handoffs.pop(next(iter(handoffs)))
        token = secrets.token_urlsafe(32)
        handoffs[token] = (now + HANDOFF_SECONDS, name or "download", ctype, body)
        return {"url": f"/dl/{token}", "expires_in": HANDOFF_SECONDS}

    @app.get("/dl/{token}")
    def download_handed(token: str):
        item = handoffs.get(token)
        if not item or item[0] < datetime.now().timestamp():
            handoffs.pop(token, None)
            return HTMLResponse("<p>This download link has expired. Press the download button in the app again.</p>",
                                status_code=404)
        _, name, ctype, body = item
        return Response(body, media_type=ctype, headers={"Content-Disposition": f'attachment; filename="{name}"'})

    def _tax_inputs_path():
        return desk.ledger.path.parent / "tax_inputs.json"

    def _tax_statement(lots: list[dict]) -> dict:
        from . import taxreport as tax
        inputs = tax.load_inputs(_tax_inputs_path())
        return tax.statement(lots, inputs["losses"], inputs["slab_rate_pct"] / 100)

    @app.get("/api/tax")
    def tax_summary(mode: str = "live"):
        from . import taxreport as tax
        if mode not in ("paper", "live"):
            raise ValueError("mode must be paper or live")
        lots = tax.tax_lots(desk.ledger.fills(), mode)
        return {"mode": mode, "years": tax.summary(lots), "lots": lots[-300:][::-1],
                "statement": _tax_statement(lots), "inputs": tax.load_inputs(_tax_inputs_path()),
                "lines": tax.STATEMENT, "notes": tax.STATEMENT_NOTES, "heads": tax.HEAD_NAMES,
                "rates": {"stcg": tax.STCG_RATE, "ltcg": tax.LTCG_RATE, "ltcg_exemption": tax.LTCG_EXEMPTION}}

    @app.put("/api/tax/inputs")
    def tax_inputs_set(payload: dict):
        """Losses from earlier years (from your income tax returns) and your slab rate, for the tax statement."""
        from . import taxreport as tax
        return tax.save_inputs(_tax_inputs_path(), body_of(payload))

    @app.get("/api/order/journal")
    def order_journal():
        return {"orders": desk.journal_rows()}

    # -- trade journal and your results ------------------------------------------

    def journal_trades(mode: str, priced: bool = True) -> list[dict]:
        # ``priced`` False: open positions without current prices (the other account's comparison reads closed
        # trades only, so it need not wait on a price for each of its open positions).
        report = desk.pnl(mode) if priced else desk.ledger.report(mode)
        closed, open_rows = desk.ledger.closed_trades(mode), report["open"]
        linked = notes.attach([{"key": r["key"], "mode": mode, "source": r["source"], "exchange": r["exchange"],
                                "symbol": r["symbol"], "opened_at": r["opened_at"]} for r in [*closed, *open_rows]])
        return peaks.attach(results.positions(closed, open_rows, linked))

    telegram_control.journal_trades = lambda mode: journal_trades(mode, priced=False)

    @app.get("/api/journal")
    def journal(mode: str = "paper", rows: int = 500):
        """The trade journal and your results. ``rows``: how many trades to send (0 for the results alone, which the
        P&L page shows; the journal page lists them)."""
        if mode not in ("paper", "live"):
            raise ValueError("mode must be paper or live")
        if mode == "live":
            desk.sync_live_fills(max_age=10)
        trades = journal_trades(mode)
        other = "live" if mode == "paper" else "paper"
        return {"mode": mode, "trades": trades[:max(0, min(rows, 500))], "pending": notes.pending(mode)[-50:],
                "results": results.report(trades, settings.get("daily_loss_limit") or 0),
                "other": {"mode": other, **results.summarize([t for t in journal_trades(other, priced=False) if t["status"] == "Closed"])},
                "setups": notes.setups(), "mistakes": list(MISTAKES)}

    @app.post("/api/journal/tradebook")
    def journal_tradebook(payload: dict):
        """Load older live trades from a broker tradebook file (``text``: the CSV). Trades already recorded are
        skipped, so the same file, or overlapping ones, can be loaded again."""
        from . import tradebook

        body = body_of(payload)
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Choose a tradebook CSV file.")
        try:
            fills, skipped = tradebook.read_file(text.encode("utf-8"))
        except tradebook.FileError as exc:
            raise ValueError(str(exc)) from None
        if not fills:
            raise ValueError("No trades found in the file." + (f" {skipped[0]}" if skipped else ""))
        out = tradebook.import_fills(desk.ledger, fills, "live")
        return {**out, "read": len(fills), "skipped": len(skipped), "skipped_rows": skipped[:20]}

    @app.post("/api/journal")
    def journal_add(payload: dict):
        return notes.add(body_of(payload))

    @app.put("/api/journal/{note_id}")
    def journal_update(note_id: str, payload: dict):
        try:
            return notes.update(note_id, body_of(payload))
        except KeyError:
            raise HTTPException(404, "no such note") from None

    @app.delete("/api/journal/{note_id}")
    def journal_delete(note_id: str):
        try:
            notes.delete(note_id)
        except KeyError:
            raise HTTPException(404, "no such note") from None
        return {"ok": True}

    @app.get("/api/quote")
    def quote(symbol: str):
        canonical = symbol_of(symbol)
        instrument = kite_instrument(canonical)
        if not instrument:
            raise ValueError(f"{canonical} is not an NSE/BSE equity")
        price, source = desk.last_price(f"{instrument[0]}:{instrument[1]}")
        return {"symbol": canonical, "exchange": instrument[0], "tradingsymbol": instrument[1],
                "last_price": price, "source": source}

    return app


_market_data_seen: dict = {}


def _market_data(kite: KiteMCP) -> dict:
    """Whether this Kite key serves candles (the paid Connect plan does; the free Personal API does not)."""
    import time as clock

    seen = _market_data_seen.get(id(kite))
    if seen and clock.time() - seen[0] < 300 and seen[1]["ok"]:
        return seen[1]
    try:
        now = market.now_ist().replace(tzinfo=None)
        from datetime import timedelta
        rows = kite.candles("NSE:RELIANCE", "1d", now - timedelta(days=10), now)
        status = kite.status()
        label = "Kite" if status.get("broker", "kite") == "kite" else status.get("broker_label")
        result = {"ok": bool(rows), "detail": f"{label} market data is working: charts, live prices and long intraday "
                                              "backtests use it." if rows else f"{label} returned no candles."}
    except KiteError as exc:
        if exc.needs_login:
            raise
        status = kite.status()
        label = "Kite" if status.get("broker", "kite") == "kite" else status.get("broker_label")
        plan = ("the paid Kite Connect plan on the API key this desk was installed with" if label == "Kite"
                else f"market data enabled on your {label} API plan")
        result = {"ok": False, "detail": f"{label} did not serve candles: {str(exc)[:200]}. Market data needs {plan}."}
    _market_data_seen[id(kite)] = (clock.time(), result)
    return result


NOTES_PDF = "trading-notes.pdf"


def _render_markdown(source: str) -> str:
    """Markdown to HTML with an id on every heading, the way the manual's links expect."""
    from markdown_it import MarkdownIt

    body = MarkdownIt("commonmark").enable("table").render(source)

    def anchor(match):
        text = html.unescape(re.sub(r"<[^>]+>", "", match.group(2)))       # "F&amp;O" slugs as "fo", as links expect
        slug = re.sub(r"[^a-z0-9 -]", "", text.lower()).strip().replace(" ", "-")
        return f'<h{match.group(1)} id="{slug}">{match.group(2)}</h{match.group(1)}>'

    return re.sub(r"<h([1-4])>(.*?)</h\1>", anchor, body)


def _doc_page(title: str, bar: str, body: str, static: str = "/static", theme: str = "") -> str:
    head = (f'<script src="{static}/theme.js"></script>' if not theme else "")
    return ('<!doctype html><html lang="en"' + (f' data-theme="{theme}"' if theme else "") + '><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{title}</title>{head}'
            f'<link rel="stylesheet" href="{static}/app.css"></head><body class="manual-page">'
            f'<div class="manual-bar">{bar}</div>'
            f'<main class="manual">{body}</main></body></html>')


def _manual_page() -> str:
    """The user manual as a page of the app."""
    source = (STATIC / "manual" / "USER_MANUAL.md").read_text(encoding="utf-8")
    body = _render_markdown(source).replace('src="img/', 'src="/static/manual/img/')
    return _doc_page("User manual · TradeSetu",
                     '<a href="/">← Back to the desk</a><span>TradeSetu user manual</span>', body)


def notes_page(for_print: bool = False) -> str:
    """The trading notes as a page of the app, or (``for_print``) as a standalone page for the PDF."""
    source = (STATIC / "notes" / "LEARNING_NOTES.md").read_text(encoding="utf-8")
    body = _render_markdown(source)
    static = STATIC.as_uri() if for_print else "/static"
    body = body.replace('src="img/', f'src="{static}/notes/img/').replace('src="manual/', f'src="{static}/manual/img/')
    if for_print:
        # Links into the app's manual cannot open from a PDF: keep the words, drop the link.
        body = re.sub(r'<a href="/manual[^"]*">(.*?)</a>', r"\1 (in the User manual)", body)
        return _doc_page("Trading Notes · TradeSetu", "<span>TradeSetu trading notes</span>", body, static,
                         theme="light")
    return _doc_page("Trading notes · TradeSetu",
                     '<a href="/">← Back to the desk</a><span>TradeSetu trading notes</span>'
                     '<a class="manual-pdf" href="/dl/trading-notes.pdf">Download PDF</a>', body)


# Free or low-cost OpenAI-compatible LLM services, as starting points for Settings.
# Free tiers have rate limits; one analysis makes dozens of calls.
LLM_PRESETS = [
    # Paid providers: models from the catalogue; pick another in the model boxes.
    {"name": "OpenAI (paid)", "provider": "openai", "backend_url": "", "deep": "gpt-6-sol", "quick": "gpt-6-luna",
     "key_from": "platform.openai.com/api-keys", "paid": True},
    {"name": "Anthropic Claude (paid)", "provider": "anthropic", "backend_url": "", "deep": "claude-opus-5-5",
     "quick": "claude-sonnet-5", "key_from": "console.anthropic.com/settings/keys", "paid": True},
    {"name": "Google Gemini (paid)", "provider": "google", "backend_url": "", "deep": "gemini-3.1-pro-preview",
     "quick": "gemini-3.8-flash", "key_from": "aistudio.google.com/apikey", "paid": True},
    {"name": "xAI Grok (paid)", "provider": "xai", "backend_url": "", "deep": "grok-4.6", "quick": "grok-4.6",
     "key_from": "console.x.ai", "paid": True},
    {"name": "DeepSeek (paid)", "provider": "deepseek", "backend_url": "", "deep": "deepseek-v4-pro", "quick": "deepseek-flash",
     "key_from": "platform.deepseek.com/api_keys", "paid": True},
    {"name": "Mistral (paid)", "provider": "mistral", "backend_url": "", "deep": "", "quick": "",
     "key_from": "console.mistral.ai/api-keys; enter the model names it lists", "paid": True},
    {"name": "OpenRouter (paid, any model)", "provider": "openrouter", "backend_url": "", "deep": "", "quick": "",
     "key_from": "openrouter.ai/keys; enter model ids such as anthropic/claude-opus-5-5", "paid": True},
    # Free tiers
    {"name": "Groq (free tier)", "provider": "groq", "backend_url": "", "deep": "llama-3.3-70b-versatile",
     "quick": "llama-3.1-8b-instant", "key_from": "console.groq.com/keys"},
    {"name": "Google Gemini (free tier)", "provider": "google", "backend_url": "", "deep": "gemini-3.8-flash",
     "quick": "gemini-3.5-flash-lite", "key_from": "aistudio.google.com/apikey"},
    {"name": "OpenRouter (free models)", "provider": "openrouter", "backend_url": "",
     "deep": "meta-llama/llama-3.3-70b-instruct:free", "quick": "meta-llama/llama-3.3-70b-instruct:free",
     "key_from": "openrouter.ai/keys"},
    {"name": "Any OpenAI-compatible service (FreeLLM, LM Studio, vLLM, a relay…)", "provider": "openai_compatible",
     "backend_url": "", "deep": "", "quick": "",
     "key_from": "the service's dashboard; set its base URL as the Endpoint and its model name in both model boxes"},
    {"name": "Ollama on this server (no key)", "provider": "ollama", "backend_url": "", "deep": "llama3.1",
     "quick": "llama3.1", "key_from": "none needed"},
]


def datetime_on(day: str):
    """Noon IST on a YYYY-MM-DD day."""
    from datetime import datetime as _dt
    return _dt.strptime(day, "%Y-%m-%d").replace(hour=12, tzinfo=market.IST)


def pd_ts(day: str):
    import pandas as pd
    return pd.Timestamp(day) + (pd.Timedelta(hours=23, minutes=59) if len(day) == 10 else pd.Timedelta(0))


_PERIOD_WORDS = {"7d": "the last 7 days", "60d": "the last 60 days", "730d": "the last 2 years"}


def pd_now_ist():
    import pandas as pd
    return pd.Timestamp(market.now_ist().replace(tzinfo=None))


def _sim_spot(kite, fetch, underlying: str, day):
    """One day's index minute candles for the option simulator: Kite (years back), else Yahoo (recent days only)."""
    import pandas as pd

    from . import options as opt
    frame, label = None, ""
    if kite.connected:
        with contextlib.suppress(KiteError, data.NoData):
            frame, label = _kite_range_raw(kite, opt.SPOT[underlying], "1m", str(day), str(day)), "Kite"
    if (frame is None or frame.empty) and underlying in opt.YAHOO_SPOT:
        for interval in ("1m", "5m"):
            with contextlib.suppress(data.NoData, KeyError, ValueError):
                frame, label = data.bars_for(opt.YAHOO_SPOT[underlying], interval, str(day), str(day), fetch=fetch), "Yahoo"
                if frame is not None and not frame.empty:
                    break
    if frame is None or frame.empty:
        return None, ""
    if frame.index.tz is not None:
        frame = frame.tz_convert("Asia/Kolkata").tz_localize(None)
    return frame[frame.index.normalize() == pd.Timestamp(day)], label


def _minute_range(kite, fetch, underlying: str, start, end):
    """Index minute candles over a range: Kite (years back), else what Yahoo still has (5-minute, recent weeks)."""
    from . import options as opt
    frame, label = None, ""
    if kite.connected:
        with contextlib.suppress(KiteError, data.NoData):
            frame, label = _kite_range_raw(kite, opt.SPOT[underlying], "1m", str(start), str(end)), "Kite"
    if (frame is None or frame.empty) and underlying in opt.YAHOO_SPOT:
        with contextlib.suppress(data.NoData, KeyError, ValueError):
            frame, label = data.bars_for(opt.YAHOO_SPOT[underlying], "5m", str(start), str(end), fetch=fetch), "Yahoo"
    if frame is None or frame.empty:
        return None, ""
    if frame.index.tz is not None:
        frame = frame.tz_convert("Asia/Kolkata").tz_localize(None)
    return frame, label


_SIM_VIX: dict = {}


def _sim_vix(fetch, day):
    """India VIX's close on the trading day before ``day``, as a fraction. The series is read at most every 10
    minutes (a failed read too, so a blocked feed does not slow every step of the clock)."""
    import pandas as pd
    hit = _SIM_VIX.get(id(fetch))
    if hit is None or time.time() - hit[0] > 600:
        try:
            closes = data.history("^INDIAVIX", fetch=fetch)["Close"]
        except (data.NoData, KeyError):
            closes = None
        hit = _SIM_VIX[id(fetch)] = (time.time(), closes)
    closes = hit[1]
    if closes is None:
        return None
    before = closes[closes.index < pd.Timestamp(day)]
    return float(before.iloc[-1]) / 100 if len(before) else None


def _kite_range_raw(kite, instrument: str, interval: str, start: str, end: str, continuous: bool = False):
    """Kite candles for an index or contract by its Kite name, over a date range."""
    return data.kite_range(kite, instrument, interval, start, end, raw=True, continuous=continuous)


def _llm_models() -> dict:
    """The model picker for every provider: the catalogue's quick and deep models."""
    from tradingagents.llm_clients.model_catalog import MODEL_OPTIONS

    out = {}
    for provider in PROVIDER_API_KEY_ENV:
        modes = MODEL_OPTIONS.get(provider)
        if not modes:
            continue
        out[provider] = {mode: [{"label": label, "id": model} for label, model in modes.get(mode, []) if model != "custom"]
                         for mode in ("quick", "deep")}
    return out


def _candle_patterns() -> list:
    from .candles import PATTERNS
    return [{"key": k, "name": v[0], "signal": v[1], "candles": v[2], "about": v[3]} for k, v in PATTERNS.items()]


def _structures() -> list:
    from .optstrat import STRUCTURES
    return [{"key": k, "name": v["name"], "about": v["about"], "markets": list(v["markets"]), "bias": v.get("bias"),
             "w": v.get("w", 4), "min_k": v.get("min_k", 0), "legs": [list(leg) for leg in v["legs"]],
             "uses_k": any("k" in leg[2] for leg in v["legs"]), "uses_w": any("w" in leg[2] for leg in v["legs"]),
             "calendar": any(len(leg) > 4 and leg[4] == "far" for leg in v["legs"])} for k, v in STRUCTURES.items()] + [
        {"key": "custom", "name": "Your own strategy (build the legs)", "custom": True, "markets": [], "bias": None, "w": 4,
         "min_k": 0, "legs": [], "uses_k": False, "uses_w": False, "calendar": False,
         "about": "Pick every leg yourself: Buy or Sell, Call, Put or Futures, the strike counted from the money, lots "
                  "and expiry."}]


def _screens() -> list:
    from .screens import SCREENS
    return [{"key": k, "name": v["name"], "about": v["about"], "legend": v["legend"], "universe": v["universe"]}
            for k, v in SCREENS.items()]


def _portfolios() -> list:
    from .portfolio import PORTFOLIOS
    return [{"key": k, "name": v["name"], "about": v["about"], "legend": v["legend"], "markets": list(v["markets"]),
             "weights": v["weights"]} for k, v in PORTFOLIOS.items()]


def _kite_premiums(kite: KiteMCP, derivatives, underlying: str, legs: list, contracts: list,
                   near, far, own: dict | None = None) -> dict:
    """Each leg's premium from Kite for the listed contract nearest the near (and far) expiry.

    Returns premiums (one per leg, ``None`` where Kite had no price), labels, the days to the listed expiries and
    plain notes. During the session the price is the last trade; after it, the last trade of the latest session,
    or the previous close when there was none."""
    import pandas as pd

    from . import options as opt
    out = {"premiums": None, "labels": None, "days": None, "far_days": None, "series_days": {}, "notes": [], "source": ""}
    if not kite.connected or "get_quotes" not in kite.tools:
        out["notes"].append("Premiums are modelled. Log in to Kite (Trade, Connect) to fill them with real prices.")
        return out
    moment = market.now_ist()
    try:
        today = moment.strftime("%Y-%m-%d")
        listed = sorted({c["expiry"] for c in contracts if c["expiry"] >= today})

        def nearest(target):
            if target is None or not listed:
                return None
            day = pd.Timestamp(target).normalize()
            best = min(listed, key=lambda d: abs(pd.Timestamp(d) - day))
            return best if abs(pd.Timestamp(best) - day) <= pd.Timedelta(days=3) else None

        dates = {"near": nearest(near), "far": nearest(far), **{k: nearest(v) for k, v in (own or {}).items()}}
        by_key = {(c["expiry"], float(c["strike"]), c["type"]): c for c in contracts}
        future = next((c for c in derivatives.futures() if c["underlying"] == underlying), None)
        names = []
        for g in legs:
            if g["type"] == "FUT":
                c = future
            else:
                expiry = dates.get(g["expiry"])
                c = by_key.get((expiry, float(g["strike"] or 0), g["type"])) if expiry else None
            names.append(f"{c['exchange']}:{c['tradingsymbol']}" if c else None)
        wanted = sorted({n for n in names if n})
        quotes = kite.quotes(wanted) if wanted else {}
    except KiteError as exc:
        out["notes"].append(f"Premiums are modelled. Kite did not answer ({exc}). Log in to Kite again to fill real prices.")
        return out
    session = market.session_status(moment)
    premiums, labels, missing, closes = [], [], 0, 0
    for name in names:
        quote = (quotes.get(name) or {}) if name else {}
        last = quote.get("last_price")
        previous = (quote.get("ohlc") or {}).get("close")
        if isinstance(last, (int, float)) and last > 0:
            premiums.append(round(float(last), 2))
            labels.append("Kite live" if session["open"] else "Kite last price")
        elif isinstance(previous, (int, float)) and previous > 0:
            premiums.append(round(float(previous), 2))
            labels.append("Kite previous close")
            closes += 1
        else:
            premiums.append(None)
            labels.append(None)
            missing += 1
    if all(p is None for p in premiums):
        out["notes"].append("Premiums are modelled. Kite had no price for these strikes"
                            + ("" if dates["near"] else " (no listed expiry near the one asked for)") + ".")
        return out
    out.update(premiums=premiums, labels=labels)
    for key, which in (("days", "near"), ("far_days", "far")):
        if dates[which]:
            out[key] = opt.years_to(dates[which], moment) * 365
    out["series_days"] = {k: opt.years_to(v, moment) * 365 for k, v in dates.items() if k not in ("near", "far") and v}
    if not session["open"]:
        out["notes"].append("Market closed: premiums are Kite's last traded prices, from the latest session.")
    if closes:
        out["notes"].append(f"{closes} leg{'s' if closes > 1 else ''} had no trade today; the previous close is used.")
    if missing:
        out["notes"].append(f"Kite had no price for {missing} leg{'s' if missing > 1 else ''}; "
                            f"{'they are' if missing > 1 else 'it is'} modelled.")
    out["source"] = "premiums from Kite for the " + " and ".join(
        pd.Timestamp(d).strftime("%a %d %b") for d in dict.fromkeys(v for v in dates.values() if v)) + " expiry"
    return out


def _scan_workers() -> int:
    """Worker processes for the AI scan: DESK_SCAN_WORKERS, else all cores but one (at most 4), so the app
    itself stays responsive while it runs."""
    raw = os.environ.get("DESK_SCAN_WORKERS", "")
    if raw.isdigit() and int(raw) > 0:
        return min(int(raw), 16)
    return max(1, min(4, (os.cpu_count() or 2) - 1))


FINER_DAYS_MAX = 60          # days of smaller candles a backtest loads to settle ambiguous candles


def _exit_weekday(payload: dict) -> int | None:
    """"Exit on" a weekday for positional option strategies: 0 (Monday) to 4 (Friday); blank or "expiry" for none."""
    raw = payload.get("exit_weekday")
    if raw in (None, "", "expiry"):
        return None
    try:
        day = int(raw)
    except (TypeError, ValueError):
        raise ValueError("Exit day must be Monday to Friday, or blank for the expiry rule") from None
    if not 0 <= day <= 4:
        raise ValueError("Exit day must be Monday to Friday, or blank for the expiry rule")
    return day


def _read_json(path: Path, default):
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        return found if isinstance(found, type(default)) else default
    except (OSError, ValueError):
        return default


def _number(payload: dict, key: str, default: float) -> float:
    value = payload.get(key, default)
    if value is None or value == "":
        return float(default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} must be a number")
    return float(value)


def _portfolio(desk: Desk, kite: KiteMCP) -> PortfolioContext | None:
    """The book the agents should reason about: Kite's when connected, else paper."""
    from tradingagents.dataflows.symbols import from_kite

    if kite.connected:
        try:
            positions = [Position(ticker=from_kite(row.get("exchange", "NSE"), row["tradingsymbol"]),
                                  quantity=float(row.get("quantity", 0)),
                                  average_price=row.get("average_price"))
                         for row in kite.holdings() if row.get("tradingsymbol") and row.get("quantity")]
            return PortfolioContext(cash=desk._live_cash(), currency="INR", positions=positions)
        except (KiteError, ValueError, TypeError):
            logger.warning("could not read the Kite book; falling back to the paper book")
    book = desk.paper.snapshot()
    positions = []
    for instrument, held in book["positions"].items():
        exchange, symbol = instrument.split(":", 1)
        positions.append(Position(ticker=from_kite(exchange, symbol), quantity=held["quantity"],
                                  average_price=held["average_price"]))
    return PortfolioContext(cash=book["cash"], currency="INR", positions=positions)


