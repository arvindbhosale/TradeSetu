<p align="center">
  <img src="assets/readme/tradesetu-logo.png" width="300" alt="TradeSetu logo">
</p>

<h1 align="center">TradeSetu</h1>

<p align="center">
  <b>An open-source trading desk built for Indian traders.</b><br>
  NSE · BSE · F&amp;O · MCX. Charts, option strategies, backtests, paper trading and algos<br>
  on Zerodha Kite and Kotak Neo, with experimental support for 8 more brokers.
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: MIT and Apache-2.0" src="https://img.shields.io/badge/license-MIT%20%2B%20Apache--2.0-blue"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&amp;logoColor=white">
  <img alt="Brokers: Zerodha Kite, Kotak Neo and 8 more" src="https://img.shields.io/badge/brokers-Kite%20%7C%20Kotak%20Neo%20%2B%208%20more-387ed1">
  <img alt="Made for Indian markets" src="https://img.shields.io/badge/markets-NSE%20%7C%20BSE%20%7C%20MCX-f59e0b">
</p>

> [!WARNING]
> **Not investment advice. The authors are not registered with SEBI** as investment advisers, research analysts or algo providers. TradeSetu is software, not a recommendation to buy or sell anything. Strategies you run on your own broker API keys are your responsibility. Read the [disclaimer](#disclaimer) before trading live.

<p align="center">
  <img src="assets/readme/tour.gif" width="100%" alt="A tour of TradeSetu: sector cards, charts, Pro Scalper, Option Simulator, option strategy page, backtest result, algos and profit/loss calendar">
</p>

<p align="center"><sub>Every screenshot and animation on this page uses made-up sample prices and trades.</sub></p>

<p align="center">
  <a href="#whats-new-december-2026">What's new</a> ·
  <a href="#features">Features</a> ·
  <a href="#supported-brokers">Brokers</a> ·
  <a href="#setup-guide">Setup</a> ·
  <a href="desk/static/manual/USER_MANUAL.md">User manual</a> ·
  <a href="#disclaimer">Disclaimer</a>
</p>

## Who this is for

TradeSetu is made for **traders and investors in India**. It speaks the Indian market's language: NSE and BSE symbols (`RELIANCE`, `NSE:INFY`, `BSE:500325`), Nifty and Sensex indices, weekly F&amp;O expiries, MCX gold and silver, IST market hours, exchange holidays, and Zerodha's charges, including STT, exchange fees, stamp duty and GST. Live trading goes through your own account at **Zerodha** or **Kotak Neo**, or, experimentally, at one of 8 other brokers (see [Supported brokers](#supported-brokers)).

If you trade outside India, this is not the tool for you. Symbols resolve to Indian listings by default.

## What's new (December 2026)

- **[Option strategy page](desk/static/manual/USER_MANUAL.md#the-setup-page)**: one page to set up a strategy for a backtest or an algo, and a new result page that shows where the profit went.
- **[Option Simulator](desk/static/manual/USER_MANUAL.md#option-simulator-practise-option-trades-on-past-days)**: open the option chain at a past minute, trade it, and move the clock forward.
- **[Strategy builder](desk/static/manual/USER_MANUAL.md#strategy-builder-timeframes-levels-price-action-stoploss-and-target)** with support and resistance, price action and several candle sizes in one strategy.
- **[Buy today, sell tomorrow](desk/static/manual/USER_MANUAL.md#buy-today-sell-tomorrow-btst--stbt)** (BTST) and the reverse (STBT), for stocks, futures and option strategies.
- **[Automation](desk/static/manual/USER_MANUAL.md#automation-python-scripts-api-keys-and-webhooks)**: orders from Python scripts, TradingView and ChartInk alerts, Amibroker or Excel.
- **[Index stocks flow](desk/static/manual/USER_MANUAL.md#market-tools)**: which stocks are moving the Nifty or Sensex, minute by minute.
- **Profit/loss calendar and trading habits**: which of your habits cost you money.
- **Kotak Neo, Shoonya, Sahi and Lemonn** as brokers, and stoploss and target triggers on every broker.
- **[Your data](desk/static/manual/USER_MANUAL.md#your-data-download-everything-move-to-another-server)**: download everything in one file and restore it on another server.

> [!NOTE]
> These are in the code on `main`: run from source or on a server to use them now. The desktop installer is still 0.8.2 (9 December 2026) and does not have them yet. Many new features have only been tested on practice data, so **try each one on Paper first**. The [user manual](desk/static/manual/USER_MANUAL.md#whats-new-25-december-2026) says which.

Older changes are in the [changelog](CHANGELOG.md).

## Features

### Options

**Option strategy page.** 34 ready strategies, or your own legs. Each leg has its own strike rule, expiry, times, stoploss, target and re-entry. Rules for the whole position: stoploss and target in ₹ or %, lock profit, India VIX range. The page repeats your strategy back in plain words. The same page makes a backtest or an algo.

<img src="assets/readme/option-strategy.gif" width="100%" alt="Animation: setting up an iron condor, running the backtest and reading the result">

**Option Simulator.** Practise on past days. Buy and sell from the chain at any minute, step the clock, and watch P&amp;L, payoff and Greeks change. Real 1-minute NIFTY and SENSEX prices can be downloaded; other prices are modelled and marked so. No order is ever sent.

<img src="assets/readme/option-simulator.gif" width="100%" alt="Animation: picking an iron condor in the Option Simulator and moving the clock forward">

**Pro Scalper.** Buy a call or put from the index chart with one press, with stoploss and target set. Orders that wait for an index level, Exit &amp; flip, and a daily loss limit that live trading cannot start without.

<img src="assets/readme/pro-scalper.gif" width="100%" alt="Animation: buying a call in Pro Scalper on paper, watching the price, then closing it">

<table>
<tr>
<td width="50%" valign="top"><img src="assets/readme/strategy-result.png" width="100%" alt="Option strategy backtest result showing costs"><br><b>Results after costs</b><br>Profit after slippage, taxes and brokerage, and how much each one took. Filter by weekday, days to expiry or India VIX without running again. Compare up to 4 results, download in Excel, or create an algo from it.</td>
<td width="50%" valign="top"><img src="assets/readme/ready-made-strategies.png" width="100%" alt="Ready-made strategies in the Option Simulator"><br><b>Strikes chosen for your risk : reward</b><br>28 ready-made strategies as payoff pictures. Type the ratio you want and the simulator picks the strikes that come closest.</td>
</tr>
<tr>
<td width="50%" valign="top"><img src="assets/readme/manual-backtest.png" width="100%" alt="Results of a manual backtest"><br><b>Manual backtests</b><br>Replay trades one by one, add each to a named backtest, and see win rate, drawdown and losing runs over the whole period.</td>
<td width="50%" valign="top"><img src="assets/readme/option-chain.png" width="100%" alt="Option chain"><br><b>Option chain and margin</b><br>Live chain with OI, IV, delta and max pain. Paper or live trades from the chain, a margin calculator, and <b>Explain this</b> in English or Hindi.</td>
</tr>
</table>

### Charts and market tools

**Live charts.** NSE, BSE, futures and crypto, with indicators, drawings and up to 6 charts in one window. Trade from the chart with draggable stoploss and target lines, or size the trade by risk. Market structure, and candle patterns with what followed them.

<img src="assets/readme/charts.png" width="100%" alt="Live chart with market structure">

**Replay.** Hide the future, play any past day candle by candle, and practise trades on it.

<p align="center"><img src="assets/readme/chart-replay.gif" width="80%" alt="Animation: replaying past candles one by one on a chart"></p>

<table>
<tr>
<td width="50%" valign="top"><img src="assets/readme/oi-map.png" width="100%" alt="Option open interest map"><br><b>Option OI map</b><br>Open interest of every strike through the day, with the strikes that hold the most calls and puts.</td>
<td width="50%" valign="top"><img src="assets/readme/order-flow.png" width="100%" alt="Order flow footprint chart"><br><b>Order flow (estimate)</b><br>Buying and selling at each price inside each futures candle, worked out from your broker's live stream. It is an estimate: brokers do not send every trade.</td>
</tr>
<tr>
<td width="50%" valign="top"><img src="assets/readme/index-stocks-flow.png" width="100%" alt="Index stocks flow"><br><b>Index stocks flow</b><br>The points each Nifty 50 or Sensex stock adds or takes away, and whether it is being bought or sold (estimate). Recorded every minute, with Excel download.</td>
<td width="50%" valign="top"><img src="assets/readme/markets.png" width="100%" alt="Sector cards"><br><b>Markets at a glance</b><br>47 sector cards with trend and breadth, Market Pulse, Nifty and BSE indices, and stock details with financial statements. More tools: bulk and block deals, results drift, sector compass, stock radar, and order wins on Telegram.</td>
</tr>
</table>

### Strategies, backtests and algos

<table>
<tr>
<td width="50%" valign="top"><img src="assets/readme/strategy-builder.png" width="100%" alt="Strategy builder"><br><b>Strategy builder</b><br>Build Buy and Sell rules without code: indicators, support and resistance, previous-day levels, opening range, bounces and breakouts, on several candle sizes. 37 built-in strategies to start from.</td>
<td width="50%" valign="top"><img src="assets/readme/backtest.png" width="100%" alt="Backtest result with trust checks"><br><b>Can you trust this result?</b><br>Every backtest includes charges and slippage, then checks itself: enough trades, better than random entries, 1,000 random orders of the same trades, and both halves of the period. Also: a walk-forward optimiser, pair trading and an index-wide strategy scan.</td>
</tr>
<tr>
<td width="50%" valign="top"><img src="assets/readme/algos.png" width="100%" alt="Running option algos"><br><b>Algos</b><br>Run a strategy by itself on stocks, option strategies, index and stock futures or MCX metals, on paper or live. Book profit in steps, trailing stoploss, exit on a chosen expiry, breakeven alerts, and a supervisor that can only cut risk. Every algo order passes the same limits and kill switch as a manual order.</td>
<td width="50%" valign="top"><img src="assets/readme/automation.png" width="100%" alt="Automation page"><br><b>Automation</b><br>Orders from your Python scripts, TradingView and ChartInk alerts, Amibroker or Excel. They pass the same checks, and live ones wait for your approval unless you change that.</td>
</tr>
</table>

### Your trades

**Journal, habits and tax.** Profit/loss calendar, trade journal, and the habits that cost you, such as bigger size after losses. Trades made in your broker's app are added too. Excel downloads with charges part by part, and a tax statement with losses carried forward.

<img src="assets/readme/journal.png" width="100%" alt="Profit and loss calendar">

**Also in the app**

- **Telegram control**: see positions and P&amp;L, close one or all, buy an index option and move the stoploss to cost. Only your own chat is answered, every order asks first, and you can add a PIN.
- **Breakout scanner**: finds breakouts and places GTT orders that never repeat.
- **Gold and silver (MCX)** futures, options and algos.
- **Crypto on Delta Exchange India**: futures and options, charts, backtests and algos, paper or live. Switch crypto and currencies off in Settings if you don't use them.
- **AI research (optional)**: a team of AI agents writes a report and a rating on one stock. Works with OpenAI, Anthropic, Google, DeepSeek, OpenRouter, Ollama and others.
- **Secure by default**: two-factor codes or passkeys when hosted. Live orders stay off until you switch them on. You then type a confirmation for each order from the ticket, for each live algo, and to arm Pro Scalper for the day.

### On your phone

Install it as an app from the browser, or use the Android app with your own server.

<p align="center">
  <img src="assets/readme/phone-scalper.png" width="220" alt="Phone: Pro Scalper">
  &nbsp;&nbsp;
  <img src="assets/readme/phone-strategy.png" width="220" alt="Phone: option strategy legs">
  &nbsp;&nbsp;
  <img src="assets/readme/phone-journal.png" width="220" alt="Phone: profit and loss calendar">
</p>

The [user manual](desk/static/manual/USER_MANUAL.md) explains every screen with screenshots. It is also in the app under **Help**.

## Supported brokers

Choose the broker in **Settings → Broker**. Paper trading, charts from Yahoo and backtests work with no broker at all.

| Broker | Status | How the desk signs in | Live prices | What the broker needs |
|---|---|---|---|---|
| **Zerodha Kite** | ✅ Supported | Kite login page once a day with your own API key, or a Kite MCP server | Stream | Kite Connect app (paid) |
| **Kotak Neo** | ✅ Supported | By itself, with consumer key, TOTP and MPIN | Stream | Neo Trade API (free) |
| **Upstox** | 🧪 Experimental | Upstox login page | Stream | Upstox API app (free) |
| **Sahi** | 🧪 Experimental | By itself, with a TOTP API key | Stream | Sahi trading API. No MCX |
| **Lemonn** | 🧪 Experimental | Lemonn login page once a day | Every second | Lemonn API Trading app. No MCX |
| **Dhan** | 🧪 Experimental | Dhan login page once a day, or a pasted token | Every few seconds | DhanHQ API (free); Data API (paid) for prices and candles |
| **Angel One** | 🧪 Experimental | By itself, with client code, PIN and TOTP | Every few seconds | SmartAPI app (free) |
| **Fyers** | 🧪 Experimental | Fyers login page | Every few seconds | Fyers API v3 app (free) |
| **Groww** | 🧪 Experimental | Access token, or API key with its secret or TOTP | Every few seconds | Groww Trade API; paid plan for live data |
| **Shoonya (Finvasia)** | 🧪 Experimental | Shoonya login page | Every few seconds | Shoonya API (free) |

**Supported** means every desk feature is built to work with it. **Experimental** means the connection is written against the broker's published API or official SDK and covered by offline tests, but has gaps or **has not yet been run against a live account**. With any broker, start in Paper mode, connect it, check that holdings, positions and prices match your broker's app, and only then try a small live order. Reports of what works and what does not are welcome as issues.

What works the same on every broker: holdings, positions, funds, today's orders and fills, live quotes, historical candles (sizes a broker lacks are built from smaller ones), the F&amp;O contract list, and regular and after-market LIMIT, MARKET and stoploss orders. The desk keeps Kite's names for every instrument (`NSE:RELIANCE`, `NFO:NIFTY25NOV24000CE`, `NFO:NIFTY25N1824000PE`, `NSE:NIFTY 50`). Each broker's instrument file is read into its fields (underlying, expiry, strike, option type) and the Kite name is built from those, so saved algos and watchlists move between brokers unchanged.

Differences to know:

- **GTT orders** (stoploss and target triggers) rest at Zerodha only on Kite. With every other broker TradeSetu keeps them itself, so they work **only while the desk is running**. On Kotak Neo, Sahi and Lemonn the stoploss also rests at the broker as a day order.
- **Margin** for a group of F&amp;O legs comes from the broker on Kite and Sahi. Elsewhere it is the desk's own SPAN and exposure estimate.
- **Charges** in P&amp;L and backtests follow Zerodha's schedule; your broker's brokerage may differ.
- **SEBI's static IP rule** applies to every broker: register the IP the desk runs from on your broker's API app before placing live orders.

## Setup guide

**Easiest: the desktop app.** Download the installer for Windows, Linux or an Intel Mac from [Releases](https://github.com/arvindbhosale/TradeSetu/releases) (tags `desktop-v…`). No Python needed, and it tells you when a new version is out. On a Mac with an Apple chip, run from source as below. There is also an Android app, which needs a desk running on your own server. See [desktop/README.md](desktop/README.md).

To run from source you need **Python 3.11 or later** and **Git**. For live orders you also need an account and API app with one of the [supported brokers](#supported-brokers), for example a **Zerodha account** with a [Kite Connect](https://developers.kite.trade) app (paid). Paper trading, charts and backtests work without a broker.

### Option A: on your own computer

```bash
git clone https://github.com/arvindbhosale/TradeSetu.git
cd TradeSetu

python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate

pip install -e ".[desk,window]"
cp .env.example .env               # optional: only for the keys you want to keep there

tradesetu
```

The desk opens in a window, with no sign-in, and is reachable only from your computer. `tradesetu --browser` opens it in your web browser instead.

Then, in the app:

1. **Settings → Broker**: choose your broker and enter its API keys, then press **Connect** on the Trade tab. For Kite, enter your own Kite Connect API key and secret and log in once a day; no other server is needed (see [the manual](desk/static/manual/USER_MANUAL.md#zerodha-kite-connect-your-own-api-key)). Live orders work only from the static IP registered with your broker.
2. **Settings → AI model** (optional): choose a provider and paste its API key. You only need this for the Analyze tab.
3. Start on **Paper**. Switch to **Live** only after you have read the [going-live checklist](desk/static/manual/USER_MANUAL.md#12-going-live-checklist).

### Option B: on a server (VPS with Docker or Dokploy)

This runs the desk behind a sign-in at your own domain, with Zerodha's `kite-mcp-server` running privately beside it.

```bash
git clone https://github.com/arvindbhosale/TradeSetu.git
cd TradeSetu
cp .env.example .env    # set DESK_DOMAIN, DESK_ADMIN_PASSWORD, KITE_API_KEY, KITE_API_SECRET
docker compose up -d --build
```

Then, in your Kite Connect app:

- Set the **Redirect URL** to `https://<your-domain>/kite/callback`.
- Register your server's **static IP** (SEBI requires it for API orders).

The full guide, including Dokploy, HTTPS, backups and troubleshooting, is in [DEPLOY.md](DEPLOY.md).

### Configuration

Every setting is listed with comments in [`.env.example`](.env.example). Keys you paste in the app are stored in your data folder (`~/.tradingagents/desk`, or `TRADESETU_HOME`) with file mode 600, never in the repository.

### For developers

```bash
pip install -e ".[dev,desk]"
pytest -q            # about 3,000 tests, all offline
ruff check .
python -m desk.dev.fake_kite_mcp   # a stand-in Kite server for trying orders without an account
```

## Disclaimer

**Please read this before you use TradeSetu with real money.**

- **Not investment advice.** TradeSetu is open-source software for research and education. Nothing in this repository, the app, its backtests, signals, AI reports or built-in strategies is a recommendation to buy, sell or hold any security, derivative or commodity.
- **Not SEBI registered.** The authors and contributors are **not registered with the Securities and Exchange Board of India (SEBI)** as investment advisers, research analysts, stock brokers or algo providers, and are not empanelled with any exchange.
- **Your algos, your responsibility.** SEBI's framework for retail participation in algorithmic trading (circular of 4 February 2025, applied by brokers through 2025 and 2026) makes the broker responsible for API orders and requires every API order to carry the client's own API key and come from a registered static IP. When you run TradeSetu, the strategies run on **your own broker account and API keys**, and they are configured, switched on and supervised **by you**. You are solely responsible for:
  - every order placed through your keys, and for following SEBI, exchange and broker rules;
  - registering a static IP with your broker, and getting any algo registration or approval your broker or exchange requires (for example, if your order rate goes above the exchange's threshold);
  - not offering your strategies to other people, for a fee or for free, without the registrations the law requires.
- **Backtests are not real results.** Past performance, simulated or real, does not predict future returns. Backtests leave out liquidity, circuit limits, partial fills, taxes and other real-world effects.
- **Trading involves risk.** Futures, options and commodities can lose more than you put in. SEBI's studies found that most individual F&amp;O traders lose money. Only trade money you can afford to lose.
- **No warranty.** The software is provided "as is", without warranty of any kind (see [LICENSE](LICENSE)). The authors are not liable for any loss, missed trade, wrong order or downtime, including those caused by bugs, data errors, broker or exchange outages, or changes in rules.

## Security

Please report vulnerabilities privately, as described in [SECURITY.md](SECURITY.md). Never post API keys, access tokens or your `.env` file in an issue.

## Contributing

Issues and pull requests are welcome. Please:

1. Open an issue first for anything larger than a small fix.
2. Add tests, and make sure `pytest -q` and `ruff check .` pass.
3. Never include real API keys, account details or client IDs, even in tests.

The maintainer reviews and merges every pull request.

## License

TradeSetu's own code (the `desk/` app and other new files) is under the [MIT License](LICENSE). The AI research package in `tradingagents/` and `cli/` is a modified version of [TradingAgents](https://github.com/TauricResearch/TradingAgents) and stays under the [Apache License 2.0](LICENSE-APACHE). See [LICENSE](LICENSE) and [NOTICE](NOTICE) for exactly which files fall under each license.
