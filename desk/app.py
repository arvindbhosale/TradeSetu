"""Start the desk: the local server, and a native window onto it."""

from __future__ import annotations

import argparse
import atexit
import contextlib
import logging
import os
import socket
import threading
import time
import webbrowser

import uvicorn

from . import APP_NAME
from .backup import apply_pending, hold
from .server import create_app

# The usual local port: a fixed one keeps the Kite Connect redirect URL the same at every start.
LOCAL_PORT = 47800


def _free_port() -> int:
    for port in (LOCAL_PORT, 0):
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                continue
            return sock.getsockname()[1]
    raise OSError("no free local port")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="tradesetu", description=f"{APP_NAME}: NSE/BSE trading desk")
    parser.add_argument("--port", type=int, default=0, help="local port (default: a free one)")
    parser.add_argument("--browser", action="store_true", help="open in the web browser, not a window")
    parser.add_argument("--no-window", action="store_true", help="serve only; print the address")
    parser.add_argument("--serve", action="store_true",
                        help="hosted mode for a server: sign-in required, listens on all interfaces")
    parser.add_argument("--host", default=None, help="address to listen on in hosted mode (default 0.0.0.0)")
    parser.add_argument("--desktop", action="store_true",
                        help="backend for the desktop app: serve only, quit when the app closes our stdin")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.serve:
        serve_hosted(args.host or "0.0.0.0", args.port or int(os.environ.get("PORT", "8000")))
        return

    apply_pending()
    port = args.port or _free_port()
    if args.desktop:
        _desktop_diagnostics()
    # The desktop app hands every backend it starts the same page token, so a page that is already open keeps
    # working after the app restarts a backend that stopped.
    app = create_app(token=os.environ.get("DESK_PAGE_TOKEN") or None) if args.desktop else create_app()
    _resume_kite(app, f"http://127.0.0.1:{port}/broker/callback")
    app.state.self_url = f"http://127.0.0.1:{port}"
    atexit.register(app.state.script_host.stop_all)
    _start_engines(app)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    url = f"http://127.0.0.1:{port}/"

    if args.desktop:
        _quit_when_stdin_closes(server)
    if args.no_window or args.desktop:
        print(f"{APP_NAME} is serving at {url}", flush=True)
        server.run()
        app.state.kite.disconnect()
        if args.desktop:
            logging.getLogger("desk.desktop").info("Backend stopped.")
        return

    thread = threading.Thread(target=server.run, name="desk-server", daemon=True)
    thread.start()
    while not server.started and thread.is_alive():
        time.sleep(0.05)

    window = None
    if not args.browser:
        try:
            import webview

            window = webview.create_window(APP_NAME, url, width=1360, height=880, min_size=(1000, 680))
            webview.start()      # blocks until the window closes
        except Exception as exc:  # noqa: BLE001 - no GUI toolkit: the browser still works
            logging.getLogger(__name__).warning("No native window (%s); opening the browser instead.", exc)
            window = None
    if window is None:
        webbrowser.open(url)
        print(f"{APP_NAME} is open at {url}  (Ctrl+C to quit)")
        try:
            while thread.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass
    app.state.kite.disconnect()
    server.should_exit = True
    thread.join(timeout=5)


def _resume_kite(app, redirect_uri: str) -> bool:
    """Reconnect Kite at start with your saved Kite Connect keys, so today's login carries over a restart."""
    from .brokers import resume as resume_rest
    from .kiteconnect import resume

    if hold():
        return False
    try:
        return resume(app.state.kite, app.state.settings, redirect_uri) or resume_rest(
            app.state.kite, app.state.settings, redirect_uri)
    except Exception as exc:  # noqa: BLE001 - the Trade tab shows a Connect button
        logging.getLogger(__name__).warning("Broker not reconnected at start: %s", exc)
        return False


def _desktop_diagnostics() -> None:
    """Leave a trace in the backend log of why the backend stopped, whatever stopped it.

    The desktop app writes our output to its backend log. A crash inside native code (a C library) gets no Python
    traceback without faulthandler, and an error in a background thread would otherwise only end that thread.
    """
    import faulthandler
    import sys

    log = logging.getLogger("desk.desktop")
    with contextlib.suppress(Exception):
        faulthandler.enable(file=sys.stderr, all_threads=True)

    def thread_failed(args) -> None:
        if args.exc_type is SystemExit:
            return
        log.error("Background task %s failed", getattr(args.thread, "name", "?"),
                  exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    threading.excepthook = thread_failed
    log.info("Backend started (process %s).", os.getpid())


def _quit_when_stdin_closes(server: uvicorn.Server) -> None:
    """The desktop app holds our stdin open; when it exits or crashes the pipe closes and we stop."""
    import sys

    stream = sys.stdin
    if stream is None:
        return

    def watch():
        try:
            while stream.buffer.read(4096):
                pass
            why = "the desktop app closed"
        except (OSError, ValueError) as exc:
            why = f"reading from the desktop app failed ({exc})"
        logging.getLogger(__name__).warning("Stopping: %s.", why)
        server.should_exit = True

    threading.Thread(target=watch, name="desk-parent-watch", daemon=True).start()


def _start_engines(app) -> None:
    """Start the clocks. After a restore only market data runs: whatever can trade, watch a position or read the
    Telegram bot waits until the user starts this desk, because the old one may still be doing it."""
    def start_trading():
        app.state.algos.start()                  # the clock: also carries the checks that are never switched off
        app.state.features.begin("trading")      # the rest, except what is Off in Settings → Features

    app.state.start_trading = start_trading
    if hold():
        logging.getLogger(__name__).warning("Restored from a backup: on hold until started in Settings → Your data.")
    else:
        start_trading()
    app.state.features.begin("data")
    _start_indices(app)


def _start_indices(app) -> None:
    """Keep the index board fresh: constituent lists daily, levels and live quotes through the day."""
    indices = app.state.indices
    app.state.financials.start()

    def loop():
        while True:
            try:
                board, more = app.state.features.runs("board"), app.state.features.runs("tools")
                if not board and not more:
                    indices.refresh_lists()       # once a day: index members, which scans and backtests choose from
                    time.sleep(60)
                    continue
                indices.tick()
                wanted = {r["symbol"] for i in ("nifty50", "niftynext50", "niftybank", "niftyit", "niftyfinance", "niftyauto",
                                                "niftypharma", "niftyfmcg", "niftymetal", "niftyrealty", "niftyenergy")
                          for r in indices.constituents(i)}
                tools = app.state.tools
                if more:
                    with contextlib.suppress(Exception):
                        tools.tick()
                broad = {r["symbol"] for r in indices.constituents("nifty500")} | wanted | set(app.state.sectors.symbols())
                if more:
                    wanted |= set(tools.result_symbols(broad))        # stocks that reported, for Results Drift
                    with contextlib.suppress(Exception):
                        app.state.financials.want_results(tools.drift_wants())   # their quarter's sales and profit
                app.state.sectors.extra = sorted(wanted)
            except Exception:  # noqa: BLE001 - try again next round
                logging.getLogger(__name__).exception("index refresh failed")
            time.sleep(60)

    threading.Thread(target=loop, name="desk-indices", daemon=True).start()


def serve_hosted(host: str, port: int) -> None:
    """Run the desk for a server deployment (Docker, Dokploy): sign-in required."""
    from .auth import Auth, AuthNotConfigured
    from .settings import DEFAULT_MCP_CONFIG, Settings

    apply_pending()                 # a restore waiting to be put in place, before anything reads the old files
    try:
        auth = Auth.from_env()
    except AuthNotConfigured as exc:
        raise SystemExit(f"Refusing to start: {exc}") from None
    from .auth import TwoFactor
    from .settings import home

    auth.two_factor = TwoFactor(home() / "two_factor.json")

    settings = Settings()
    kite_url = (os.environ.get("DESK_KITE_MCP_URL") or "").strip()
    if kite_url and settings.get("mcp") == DEFAULT_MCP_CONFIG:
        # A server has no browser for mcp-remote's sign-in; use the Kite server
        # deployed beside the desk unless the user has set something else.
        settings.update({"mcp": {"mcpServers": {"kite": {"url": kite_url}}}, "mcp_server": "kite"})
    hosts = [h for h in (os.environ.get("DESK_ALLOWED_HOSTS") or "").split(",") if h.strip()]
    app = create_app(settings=settings, auth=auth, allowed_hosts=hosts,
                     kite_proxy=kite_url.rsplit("/", 1)[0] if kite_url else None)
    app.state.self_url = f"http://127.0.0.1:{port}"     # Python scripts call back here, inside the container
    atexit.register(app.state.script_host.stop_all)
    _start_engines(app)
    public_url = (os.environ.get("DESK_PUBLIC_URL") or "").strip().rstrip("/")
    if _resume_kite(app, f"{public_url}/broker/callback" if public_url else ""):
        kite_url = ""            # today's Kite Connect login is back; no MCP server to wait for
    if kite_url and not hold() and settings.get("broker") == "kite" and not getattr(app.state.kite, "is_direct", False):
        # Reconnect to the Kite server after a redeploy without waiting for a click.
        # Signing in to Kite itself is still the user's step, every morning.
        def connect_kite():
            time.sleep(5)
            try:
                app.state.kite.connect({"url": kite_url}, timeout=60)
            except Exception as exc:  # noqa: BLE001 - the Trade tab shows the reason and a Connect button
                logging.getLogger(__name__).warning("Kite server not reachable at start: %s", exc)

        threading.Thread(target=connect_kite, name="kite-connect", daemon=True).start()
    logging.getLogger(__name__).info("%s hosted on %s:%s, user %r", APP_NAME, host, port, auth.username)
    # Behind the panel's reverse proxy: trust its X-Forwarded-* for scheme and client address.
    uvicorn.run(app, host=host, port=port, log_level="info", proxy_headers=True, forwarded_allow_ips="*")


if __name__ == "__main__":
    main()
