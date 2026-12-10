"""The container health check must answer while slow requests hold the worker threads.

In market hours many requests wait on Kite, NSE or BSE at once. With Starlette's default 40 worker threads all
waiting, /healthz queued behind them, Docker marked the desk unhealthy and Dokploy's Traefik dropped it: the
browser showed "404 page not found".
"""

import asyncio
import threading
import time

import pytest

fastapi = pytest.importorskip("fastapi")
import httpx  # noqa: E402

import tradingagents.dataflows.config as config_module  # noqa: E402
from desk.server import WORKER_THREADS, create_app, worker_threads_busy  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("TRADESETU_HOME", str(tmp_path / "desk"))
    saved = config_module._config
    yield
    config_module._config = saved


def test_health_check_and_pages_answer_while_60_slow_requests_wait():
    app = create_app()
    release = threading.Event()

    @app.get("/zz-slow")
    def slow():                       # stands in for a Kite/NSE call that hangs in market hours
        release.wait(30)
        return {}

    async def scenario():
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
                hung = [asyncio.create_task(client.get("/zz-slow", timeout=40)) for _ in range(60)]
                try:
                    for _ in range(200):          # more than Starlette's default of 40 threads, all running
                        if worker_threads_busy()[0] >= 60:
                            break
                        await asyncio.sleep(0.02)
                    assert worker_threads_busy() == (60, WORKER_THREADS)

                    start = time.monotonic()
                    assert (await client.get("/healthz", timeout=5)).json() == {"ok": True}
                    assert time.monotonic() - start < 1
                    # an ordinary threaded route still gets a thread of its own
                    start = time.monotonic()
                    assert (await client.get("/sw.js", timeout=5)).status_code == 200
                    assert time.monotonic() - start < 1
                finally:
                    release.set()
                    await asyncio.gather(*hung, return_exceptions=True)

    asyncio.run(scenario())


def test_the_container_health_check_tolerates_a_busy_minute():
    from pathlib import Path

    dockerfile = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text(encoding="utf-8")
    line = next(row for row in dockerfile.splitlines() if row.startswith("HEALTHCHECK"))
    assert "--timeout=10s" in line and "--retries=5" in line
    probe = dockerfile[dockerfile.index("HEALTHCHECK"):].split("CMD", 1)[1].splitlines()[0]
    assert "timeout=9)" in probe          # the probe's own timeout must fit inside Docker's 10 s
