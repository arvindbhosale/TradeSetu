# TradeSetu, hosted. Built by Dokploy (or `docker build .`) from the repo root.
FROM python:3.12-slim AS deps
COPY pyproject.toml /pyproject.toml
RUN python -c "import tomllib; p = tomllib.load(open('/pyproject.toml', 'rb')); \
print(*p['build-system']['requires'], *p['project']['dependencies'], *p['project']['optional-dependencies']['desk'], sep='\n')" > /deps.txt

FROM python:3.12-slim AS builder

# Long timeout and extra retries: a VPS can get PyPI at well under 100 kB/s.
ENV PYTHONDONTWRITEBYTECODE=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_DEFAULT_TIMEOUT=120 PIP_RETRIES=10
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
WORKDIR /build
# Packages first, app code last: a normal code change reuses the package layer and downloads nothing.
# deps.txt holds only the package names, so other pyproject.toml edits keep that layer too.
COPY --from=deps /deps.txt /deps.txt
# The pip cache mount survives a failed or interrupted build, so a retry or a new package only fetches what is missing.
RUN --mount=type=cache,target=/root/.cache/pip pip install -r /deps.txt
COPY . .
RUN pip install --no-cache-dir --no-deps --no-build-isolation .

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TRADINGAGENTS_IN_DOCKER=1 \
    TRADINGAGENTS_NO_UPDATE_CHECK=1 \
    PATH="/opt/venv/bin:$PATH" \
    PORT=8000 \
    TRADESETU_HOME=/data/desk \
    TRADINGAGENTS_RESULTS_DIR=/data/results \
    TRADINGAGENTS_CACHE_DIR=/data/cache \
    TRADINGAGENTS_MEMORY_LOG_PATH=/data/memory/trading_memory.md

COPY --from=builder /opt/venv /opt/venv

# Everything the desk keeps (settings, keys, paper book, algos, order journal,
# price cache) lives in /data. Mount a volume there or it is lost on redeploy.
RUN useradd --create-home --uid 1000 desk && install -d -o desk -g desk /data
USER desk
WORKDIR /home/desk
VOLUME /data
EXPOSE 8000

# If this fails, Dokploy's Traefik stops sending traffic to the desk and the browser shows "404 page not found".
# /healthz answers on the event loop, so only a truly stuck desk fails it; still allow ~3 minutes of misses
# (a CPU spike from a long backtest) before the site is dropped.
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --retries=5 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','8000')+'/healthz', timeout=9)"

CMD ["tradesetu", "--serve"]
