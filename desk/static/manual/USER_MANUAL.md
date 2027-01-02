# TradeSetu User Manual

A trading desk for NSE and BSE: charts, strategy building, backtesting, paper trading, algo trading and live orders on Zerodha.

The screenshots use sample data, not real prices.

## Contents

- [What's new (31 December 2026)](#whats-new-31-december-2026)
- [What's new (30 December 2026)](#whats-new-30-december-2026)
- [What's new (22 December 2026)](#whats-new-22-december-2026)
- [What's new (17 December 2026)](#whats-new-17-december-2026)
- [What's new (11 to 14 December 2026)](#whats-new-11-to-14-december-2026)
- [What's new (20 November to 10 December 2026)](#whats-new-20-november-to-10-december-2026)
1. [Read this first](#1-read-this-first)
2. [Sign in and find your way around](#2-sign-in-and-find-your-way-around)
   - [Index strip](#index-strip)
   - [Install it as an app](#install-it-as-an-app)
   - [Desktop and phone app updates](#desktop-and-phone-app-updates)
   - [Markets: sector cards](#markets-sector-cards)
   - [How Uptrend and Downtrend are decided (and changing it)](#how-uptrend-and-downtrend-are-decided)
   - [Stock details: fundamentals and technicals](#stock-details-fundamentals-and-technicals)
   - [Market Pulse](#market-pulse)
   - [Indices](#indices)
   - [Market tools](#market-tools): Whale Deals, Results Drift, Sector Compass, Stock Radar, Order Wins, Market Structure, Option OI map, Order flow, Index stocks flow, Crypto liquidation map
   - [F&O expiries](#fo-expiries)
   - [Option chain: track, paper and live trade](#option-chain-track-paper-and-live-trade)
   - [Index futures: prices and charts](#index-futures-prices-and-charts)
   - [Gold & silver (MCX)](#gold--silver-mcx)
   - [P&L and alerts](#pl-and-alerts)
   - [Price alerts](#price-alerts)
   - [Learn from your trades](#learn-from-your-trades)
   - [Export and tax report](#export-and-tax-report)
3. [Settings](#3-settings)
   - [Risk per trade](#risk-per-trade)
   - [Daily loss limit](#daily-loss-limit)
   - [Alerts to your phone (Telegram)](#alerts-to-your-phone-telegram)
   - [Control from Telegram](#control-from-telegram)
   - [Zerodha Kite Connect (your own API key)](#zerodha-kite-connect-your-own-api-key)
4. [Charts](#4-charts)
   - [Live chart](#live-chart)
   - [Watchlist, drawings, imported files and crypto and currency paper trading](#watchlist-drawings-imported-files-and-crypto-and-currency-paper-trading)
   - [Trade from the chart: Buy, Sell, Short sell, Stoploss and Target](#trade-from-the-chart-buy-sell-short-sell-stoploss-and-target)
   - [Risk reward: stoploss and target worked out for you](#risk-reward-stoploss-and-target-worked-out-for-you)
   - [Replay: practise on past candles](#replay-practise-on-past-candles)
   - [Candle patterns](#candle-patterns-what-followed-them-and-a-range-of-likely-prices)
   - [Market structure](#market-structure-break-of-structure-and-change-of-character)
5. [Strategies: combine indicators](#5-strategies-combine-indicators)
   - [Strategy builder: timeframes, levels, price action, stoploss and target](#strategy-builder-timeframes-levels-price-action-stoploss-and-target)
   - [Mother candle breakout](#mother-candle-breakout)
   - [Strategies of market legends](#strategies-of-market-legends)
6. [Backtest](#6-backtest)
   - [Exit rules: stoploss, target, trailing, re-entry](#exit-rules-stoploss-target-trailing-re-entry)
   - [Book profit in steps](#book-profit-in-steps)
   - [Add to winners](#add-to-winners)
   - [Average down](#average-down)
   - [Risk:reward](#riskreward)
   - [Create an algo from the result](#create-an-algo-from-the-result)
   - [Reading the result](#reading-the-result) (and Download in Excel)
   - [Positional (swing) backtests](#positional-swing-backtests)
   - [Buy today, sell tomorrow (BTST / STBT)](#buy-today-sell-tomorrow-btst--stbt)
   - [AI scan](#ai-scan-find-a-winning-strategy-across-an-index)
   - [Strategy optimizer: test 1,000 variations](#strategy-optimizer-test-1000-variations)
   - [Optimise a strategy (walk-forward)](#optimise-a-strategy-walk-forward)
   - [Pair trading: two stocks that move together](#pair-trading-two-stocks-that-move-together)
   - [Test a stock-picking signal across an index](#test-a-stock-picking-signal-across-an-index)
   - [Options buying backtest](#options-buying-backtest-simulated)
   - [Previous Day Breakout](#previous-day-breakout-nifty-option-buying)
   - [EMA Retest](#ema-retest-nifty-or-banknifty-option-buying)
   - [Index futures backtest](#index-futures-backtest)
   - [EMA swing with trailing stoploss](#ema-swing-with-trailing-stoploss-index-futures)
   - [Option strategies: straddles, condors, spreads, hedges](#option-strategies-straddles-condors-spreads-hedges)
   - [Portfolios: Ray Dalio's All Weather](#portfolios-ray-dalios-all-weather)
7. [Scanner: breakouts with GTT orders](#7-scanner-breakouts-with-gtt-orders)
   - [Legend screens: Buffett, Graham, Lynch, Greenblatt, Kedia](#legend-screens-buffett-graham-lynch-greenblatt-kedia)
8. [Algos: automatic trading](#8-algos-automatic-trading)
   - [Rules every algo follows](#rules-every-algo-follows)
   - [Close algo positions yourself](#close-algo-positions-yourself)
   - [Supervisor](#supervisor)
   - [Options & Futures algos](#options--futures-algos)
   - [Overnight option buying (paper and live)](#overnight-option-buying-paper-and-live) ([backtest](#backtest-your-overnight-setup))
   - [Crypto algos on Delta Exchange India](#crypto-algos-on-delta-exchange-india)
9. [Trade: orders, GTT, Kite](#9-trade-orders-gtt-kite)
   - [Pro Scalper: quick option trades from the index chart](#pro-scalper-quick-option-trades-from-the-index-chart)
10. [Analyze: the AI agents](#10-analyze-the-ai-agents)
11. [Your daily routine](#11-your-daily-routine)
12. [Going live: checklist](#12-going-live-checklist)
13. [When something goes wrong](#13-when-something-goes-wrong)
14. [Words used in this manual](#14-words-used-in-this-manual)

---

## What's new (2 January 2027)

- **Strategy optimizer**: takes one strategy, tests up to 3,000 variations of it (other numbers, candle sizes, stoploss, risk:reward, and extra filters), and shows the few that still made money on months they had never seen. Backtest → **What to test** → **Strategy optimizer**. See [Strategy optimizer](#strategy-optimizer-test-1000-variations).

## What's new (1 January 2027)

- **New Settings page**: nine short sections in a list on the left (on a phone, one list, then one section at a time). Each section shows how it stands now. A change is saved at once; only **Broker** and **AI service** have a **Save** button. See [Settings](#3-settings).
- **Switch off what you do not use** (Settings → **Features**): every feature has its own switch, and one-tap picks for **Options only** and **Shares only**. Off hides its pages and stops its work in the background. See [Features](#features-switch-off-what-you-do-not-use).

## What's new (31 December 2026)

- **EMA swing with trailing stoploss**: a built-in strategy for index futures on 15-minute candles, with its own stoploss, target and trailing stoploss, held overnight. In Backtest and, in paper mode, as an algo. See [EMA swing with trailing stoploss](#ema-swing-with-trailing-stoploss-index-futures).
- **Option Simulator: Profit table.** Your position's profit or loss at each index level on every day up to expiry, in one table, after charges, in ₹ or as a % of margin or credit. See [Option Simulator](#option-simulator-practise-option-trades-on-past-days).
- **Option Simulator: drag the strikes.** Every strike sits under the payoff chart: drag it, or use the ← → keys, and the payoff is worked out again. **Move all together** shifts the whole position. The shaded curve shows the expected move.

## What's new (30 December 2026)

- **Calmar ratio** (yearly return ÷ worst fall) next to Sharpe on backtest results, in their Excel download, the optimiser, pair trading and crypto backtests, with a warning when the test is short or has few trades. See [Reading the result](#reading-the-result).
- **Sharpe and Calmar of every running algo** beside its backtest's, after 60 trading days. See [Sharpe and Calmar of an algo](#sharpe-and-calmar-of-an-algo).

## What's new (28 December 2026)

- **Adjust a running option algo** *(tested on practice data only)*: close the legs that go against you, add new ones, and the same algo carries on with new breakevens. The stoploss and target stay on the whole trade. See [Adjust a running option algo](#adjust-a-running-option-algo).
- **Legs closed in your broker's app** are now noticed: a live F&O algo says when the broker no longer holds one of its legs, and **Match with broker** updates it.

## What's new (25 December 2026)

- **New option strategy page**, the same for **Backtest → Option strategy** and **Algos → Options & Futures**: every rule has its own switch, each leg is a card with its own settings, and **Your strategy in words** says what you have set. **Save** keeps a setup; both pages open it. See [The setup page](#the-setup-page).
- **New result page** for option strategy backtests: profit after all costs and where the rest went, filters (weekday, days to expiry, India VIX, period) that work without running again, a year and month table, a daily calendar, and **When it works**. **Compare** puts up to 4 results side by side. See [The result page](#the-result-page-of-an-option-strategy).
- **New rules, in backtests and algos** *(tested on practice data only)*: the ATM strike from the future, one leg closing every leg, the other legs' stoploss moving to their entry price, re-entry for each leg after a stoploss or target, waiting for a range breakout or a price move, a strike by premium at least or at most, and entering the whole position again. See [How the legs work together](#how-the-legs-work-together).
- **Option strategy backtests use the Option Simulator's downloaded 1-minute option prices** (intraday and BTST/STBT; the nearest weekly expiry, 10 strikes each side of ATM). The result says how many fills used them.

## What's new (22 December 2026)

- **Manual backtests** (Option Simulator): replay a strategy trade by trade, press **Add trade** after each one, and see the results over the whole period, with an Excel download. See [Option Simulator](#option-simulator-practise-option-trades-on-past-days).
- **Download all data** (Settings → **Your data**): everything stored on the server as one zip file on your computer, and a restore for moving to another server. See [Your data](#your-data-download-everything-move-to-another-server).
- **Estimated margin corrected.** The estimate for hedged positions left out the exposure margin, so it was far too low (a Nifty butterfly showed ₹2,425 where Zerodha asks about ₹62,000). It now follows the exchanges' SPAN + exposure rules in the Option Simulator, Payoff now, option backtests and F&O algos. Returns on margin of hedged strategies are therefore lower than before, and a stoploss or target set as **% of capital deployed** is now more rupees where the desk's estimate is used: check yours. See [Margin (estimate)](#option-strategies-straddles-condors-spreads-hedges).
- **Exit on an expiry day you choose** (positional option strategies, algo and backtest): this week's, the second or third weekly, this month's or next month's expiry, or a number of trading days before it. Example: sell second weekly options on Wednesday and leave on this week's expiry, Tuesday. **Preview entry now** and the open position show the exact exit date. *(tested on practice data only)* See [Exit day of a positional strategy](#exit-day-of-a-positional-strategy).
- **Exchange holidays are read from NSE by themselves**, once a week, and used in every count of trading days, next to the list in Settings. Past holidays in an option backtest are found from the days with no candles.

## What's new (17 December 2026)

- **Option Simulator** (left menu): open an index option chain at any past day and minute, buy and sell from it, then move the clock (1 minute to a day at a time, or Auto run) and watch the prices, P&L and payoff change. Legs in several expiries, close some lots, payoff at expiry and on a target date, change IV and index level, ±1σ/2σ, Greeks, P&L over time, saved simulations. Real 1-minute NIFTY and SENSEX prices can be downloaded once; everything else is priced from the index (marked model). No order is ever sent. See [Option Simulator](#option-simulator-practise-option-trades-on-past-days).

## What's new (15 December 2026)

- **Buy today, sell tomorrow (BTST) and sell today, buy tomorrow (STBT)** with your own entry and exit times: stocks (delivery), index and stock futures, and any option strategy (iron condor, butterfly, straddle, your own legs) on an index or an F&O stock. Backtest, paper and live. *(tested on practice data only)* See [Buy today, sell tomorrow](#buy-today-sell-tomorrow-btst--stbt).
- **Days to expiry at entry** for option strategy backtests and F&O algos: tick 1 2 3 4 to skip expiry day whichever weekday the expiry falls on (SENSEX weeklies moved from Friday to Tuesday to Thursday; ticking weekdays alone gets old years wrong). The Excel **Settings** sheet now lists the entry and exit times, weekdays and days to expiry the option backtest ran with. SENSEX and other BSE option backtests always use modelled prices: real prices are stored for NSE only. *(tested on practice data only)* See [Run (backtest)](#run-backtest).

## What's new (11 to 14 December 2026)

- **Strategy builder for any strategy**: templates, bigger candle sizes, candles ago and maths, support/resistance zones, swing and previous-day levels, opening range, price action rules (bounce, break, retest), groups, Sell short, and an entry at a level with stoploss, target and daily limits. The backtest adds random-entry, two-halves and settings checks. See [Strategy builder](#strategy-builder-timeframes-levels-price-action-stoploss-and-target).
- **My strategy in Pro Scalper**: trade your own built strategy on index options, paper or live. *(tested on practice data only)* See [Pro Scalper](#pro-scalper-quick-option-trades-from-the-index-chart).

## What's new (20 November to 10 December 2026)

A short list, in plain words, of what changed in the last few weeks. Each line links to the full explanation further down. Everything here works on the website, the desktop app and the phone app.

**Try every new tool on Paper first.** The tools marked *(tested on practice data only)* were checked with made-up prices when they were added, not yet with a real Kite account. Watch the first live trades closely.

**Safety and signing in**

- **Risk disclaimer.** The first time you open the app it shows seven points about trading risk. Tick *I have read and understood this* and press **I agree, continue**. It asks again only if the text changes. See [Read this first](#1-read-this-first).
- **Keep me signed in on this device for 30 days**, on your own phone or computer only. See [Sign in](#2-sign-in-and-find-your-way-around).
- **One Kite login a day.** With your own Kite Connect key saved, a restart or a second browser no longer asks you to log in again. See [Kite Connect](#zerodha-kite-connect-your-own-api-key).
- **Kite login reminder on Telegram** at 08:30 on trading days, only if you have not logged in yet. See [Alerts to your phone](#alerts-to-your-phone-telegram).

**New trading screens**

- **Pro Scalper** (its own page in the menu): buy a call (CE) or put (PE) from the index chart with one press, with a stoploss and target, an order that waits for an index level, **Exit & flip**, its own daily loss limit, keyboard keys and Kite's live prices. *(tested on practice data only)* See [Pro Scalper](#pro-scalper-quick-option-trades-from-the-index-chart).
- **Previous Day Breakout** and **EMA Retest**: two NIFTY option buying set-ups, in Pro Scalper and in Backtest. See [Previous Day Breakout](#previous-day-breakout-nifty-option-buying) and [EMA Retest](#ema-retest-nifty-or-banknifty-option-buying).
- **Control from Telegram**: see positions and P&L, close one trade or all of them, buy any NIFTY, SENSEX or BANKNIFTY option, move the stoploss to cost, get a day summary, protect it with a PIN. *(tested on practice data only)* See [Control from Telegram](#control-from-telegram).
- **Index strip** with NIFTY, SENSEX, BANK NIFTY, VIX and more along the top of every page. See [Index strip](#index-strip).

**Trading from the chart**

- **Risk reward box**: the stoploss from the last swing, ATR or a %, the target from a ratio (1:2), and the quantity from the rupees you are ready to lose. *(tested on practice data only)* See [Risk reward](#risk-reward-stoploss-and-target-worked-out-for-you).
- **Wait for a price** before buying, **two targets** (book part at Target 1), **trailing stoploss**.
- **Index charts trade the future**: on the NIFTY chart the ticket buys or short sells the NIFTY future.
- **Short sell shares** intraday from the chart, with the stoploss above and the target below. See [Trade from the chart](#trade-from-the-chart-buy-sell-short-sell-stoploss-and-target).
- **Position tool**: its editor now sits under the chart and the box keeps its place when you change the candle size.

**Algos**

- **Overnight option buying** (paper, and since 14 December live with real money): buys an index option on your own rule (index, strike, rise or fall, stoploss, target, selling day) and sells it on a later morning. *(tested on practice data only)* See [Overnight option buying](#overnight-option-buying-paper-and-live).
- **Crypto algos on Delta Exchange India**, with Delta charts, a Delta backtest, a **Crypto options** page and a **Crypto P&L** page. See [Crypto algos](#crypto-algos-on-delta-exchange-india).
- **Create an algo from every backtest**, including intraday index option buying on minute candles, and algos that trade **one chosen expiry** only. See [Create an algo from the result](#create-an-algo-from-the-result).
- **Leg builder** on the Options & Futures algo form: Buy or Sell, Call or Put, strike and lots for each leg. See [Options & Futures algos](#options--futures-algos).
- **Book profit in steps**, **Add to winners**, **Average down** and a **Risk:reward target**, in every backtest and algo. See [Book profit in steps](#book-profit-in-steps), [Add to winners](#add-to-winners), [Average down](#average-down), [Risk:reward](#riskreward).
- **Price checks before an F&O algo enters**: no entry on a stale or very wide price, and paper fills at the real buyers' and sellers' prices. *(tested on practice data only)* See [Options & Futures algos](#options--futures-algos).
- **Close algo trades yourself**: Exit, Exit selected, Close all paper, Close all live. See [Close algo positions yourself](#close-algo-positions-yourself).
- **Algos buy only on a fresh signal**, never into a signal that started earlier. **Buy late** under Advanced allows a few candles of delay. See [Rules every algo follows](#rules-every-algo-follows).
- **Intraday or Positional** trade type for stock backtests and algos. See [Positional (swing) backtests](#positional-swing-backtests).

**Charts and market tools**

- **Replay**: practise on past candles, one at a time, with practice trades and a score. See [Replay](#replay-practise-on-past-candles).
- **Candle patterns** with what actually followed them on that stock, and a range of likely prices. See [Candle patterns](#candle-patterns-what-followed-them-and-a-range-of-likely-prices).
- **Market structure**: break of structure and change of character on the chart, a scanner and Telegram alerts. See [Market structure](#market-structure-break-of-structure-and-change-of-character).
- **Mother candle breakout** strategy, with a bigger-trend filter. See [Mother candle breakout](#mother-candle-breakout).
- **Market tools**: **Order Wins** (orders companies won, on Telegram at 19:00 and 08:30), **Option OI map**, **Order flow (estimate)** and **Crypto liquidation map (estimate)**. See [Market tools](#market-tools).
- **Paper trading of crypto short sales, currencies and gold (USD)**, practice money only. See [Watchlist, drawings, imported files and paper trading](#watchlist-drawings-imported-files-and-crypto-and-currency-paper-trading).

**Backtests**

- **Which expiry** (this week, next week…) and **your own legs and strikes** in option backtests. See [Option strategies](#option-strategies-straddles-condors-spreads-hedges).
- **Download in Excel** for every backtest result, with charts. See [Reading the result](#reading-the-result).
- **Backtests now use the same exits as the algos**: a maximum loss and target profit in rupees for futures and option buying.

**P&L and tax**

- **P&L is two pages now**: **P&L** (totals, money, open and closed trades, your results) and **Journal & alerts** (journal, downloads, tax, alerts). Both load much faster with many trades. See [P&L and alerts](#pl-and-alerts).
- **Charges part by part** (brokerage, STT, exchange fees, stamp duty, GST, DP charge) in every download, and a **tax statement** with losses carried forward. See [Export and tax report](#export-and-tax-report).
- **Journal times**: each trade shows when it opened and closed, and the highest and lowest open profit of each day.

**Fixes you may notice**

- The desktop app restarts its own background service if it stops ("local service is not answering").
- The hosted site no longer shows "404 page not found" in busy market hours.
- A Pro Scalper exit keeps trying until it is filled, and is no longer refused when an F&O algo holds the same strike.
- Live intraday algos on 1-hour candles use Kite's candles again (they had fallen back to Yahoo).
- Intraday backtests and algos no longer buy on yesterday's signal.

---

## 1. Read this first

- **Paper first.** Everything works in Paper mode with pretend money. Use it until a strategy has behaved as you expect for several weeks.
- **A backtest is not a promise.** It shows how rules would have done on past prices, with costs, under ideal fills. Real trading does worse.
- **Nothing here is investment advice.** You are responsible for every order the desk sends for you.
- **Live trading is off until you switch it on**, and each live action asks you to type a confirmation (Pro Scalper asks once a day, when you arm it).
- **Risk disclaimer.** The first time TradeSetu opens (desktop app, phone app or website, after signing in) it shows a risk disclaimer of seven points: nothing in it is advice, its makers are not registered with SEBI, every trade is your own decision, futures and options can lose more than you put in, backtests and paper trades are not real results, software can fail, and it comes with no warranty. Tick *I have read and understood this*, then press **I agree, continue**; **Exit** signs you out. It is asked once for the desk, and again only when the text changes. The Windows installer shows the same text.

What the desk cannot do:

| Limit | Why |
|---|---|
| Run for days without you | Zerodha signs every Kite session out each morning. You sign in again once a day. |
| React in milliseconds | Most screens check prices and candles about every 20 seconds. With your own Kite Connect key and today's login, Kite's live price stream reaches Pro Scalper, waiting chart orders and live charts within about a second. That is fast for a person, not for high-speed trading. |
| Give exchange-grade live data for free | Charts and live prices come from Kite, which needs the paid Kite Connect plan (₹500 a month) for market data; the free Personal API has none. Without Kite, backtests use Yahoo's delayed data; the scanner and sector history always do. |
| Hold a short in shares overnight | Shares can be sold short **intraday only**, from the chart ticket. Indian exchanges allow no delivery short. Stock algos only buy. |
| Write options or short futures from the order ticket | The Trade ticket and the option chain only buy, and sell what you hold. Selling first (writing an option, shorting a future) is done only by an armed **F&O algo**, by **Pro Scalper** (intraday) or by a future short from an index chart (with a stoploss). |
| Give fundamentals from Kite | Kite's API has no fundamentals (P/E, market cap, ROE…). Those come from Yahoo Finance, refreshed every 3 days, and the financial statements from the companies' own filings on NSE. Prices, quotes and charts come from Kite. |

---

## 2. Sign in and find your way around

Open your desk's address and sign in with the user name and password set when it was installed.

![Sign-in page](img/01-sign-in.png)

Five wrong passwords lock that device out for 15 minutes.

**Keep me signed in on this device for 30 days**: tick it on your own phone or computer and the desk stays signed in there for 30 days, without the password or code. It works only in that browser; a copy of it used anywhere else is refused and that device is signed out. Tick it only on your own devices, never a shared one. See or remove them in Settings → **Signed-in devices**; **Sign out** on a device also removes it, and changing the desk password removes all of them.

If two-factor sign-in is on (see Settings), the page then asks for the 6-digit code from your authenticator app:

![Sign-in asking for the code](img/23-sign-in-code.png)

The menu on the left opens every section of the desk: Markets, Indices, Market tools, AI Analyze, Charts, Pro Scalper, Strategies, Backtest, Scanner, Algos, Trade, P&L, Journal & alerts, Crypto options, Crypto P&L, Gold & silver, F&O expiries and Settings. At its foot are **User manual** (this document), the **Dark / Light theme** switch (remembered on this device) and **Sign out**.

The bar at the top is always visible:

![Top bar](img/03-header.png)

| Item | Meaning |
|---|---|
| **Market open / closed** | NSE cash market hours, 09:15 to 15:30 IST, Monday to Friday. Exchange holidays come from NSE's list and from Settings. |
| **Buying open until 15:00** | Your trade window. New buys are accepted only inside it (see Settings). |
| **Kite: …** | *not connected*, *read-only* (prices and portfolio only) or *trading* (can place orders). |
| **Paper / Live** | Which account orders go to. Live turns red. |

### Index strip

A thin strip above everything, on every page, scrolls the main index values: NIFTY 50, SENSEX, BANK NIFTY, FIN NIFTY, NIFTY NEXT 50, MIDCAP 100, SMALLCAP 100 and INDIA VIX, each with its change since the previous close (green up, red down). Hover over it to stop it; press an index to open its live chart.

The badge on its left says where the values come from:

| Badge | Meaning |
|---|---|
| **Live** | From your broker, refreshed every 15 seconds while the market is open. |
| **Delayed · 11:42** | Your broker has not answered for over two minutes; the values are from that time. |
| **Market closed** | The last values of the day, checked every 5 minutes. |
| **Offline · connect your broker** | No broker is connected. The values (grey) are the last daily closes; INDIA VIX shows a dash. |

Choose which indices it shows, or switch it off, in **Settings → Display**. Newly ticked indices go at the end. All the strip's values come in one quote call, made by the desk however many pages are open.

### Install it as an app

TradeSetu can be installed on a phone, tablet or computer. It then opens from the home screen or desktop in its own window, without the browser's address bar.

| Device | How |
|---|---|
| **Android (Chrome)** | Open the desk, then **Settings → Display → Install as an app**, or the browser menu → *Install app*. |
| **iPhone / iPad (Safari)** | Share button → **Add to Home Screen**. |
| **Windows, Mac, Linux (Chrome or Edge)** | **Install app** at the foot of the left menu, or the install icon in the address bar. |

On a phone the menu moves to a bar along the bottom; swipe it sideways to reach every section. The theme switch and manual are in **Settings → Display**, sign-out in **Settings → Sign-in and devices**.

![The desk on a phone](img/18-phone.png)

The app always needs a connection. Prices, your account and orders are read live every time and never from a saved copy, so offline it shows a short notice instead of old numbers. Algos and orders run on the server and carry on whether or not the app is open.

### Desktop and phone app updates

**Desktop app (Windows, Mac, Linux).** About 10 seconds after it starts, and when you choose **Desk menu → Check for updates…**, the app looks for a newer version. If there is one, a box shows what is new and offers:

- **Update now**: downloads it, checks it is genuine, closes the desk, installs and opens it again.
- **When I close the app**: downloads it now and installs it when you close TradeSetu. It never restarts while you use it.
- **Later**: asks again next time.

During market hours (weekdays 09:00 to 15:40) the box warns you that a restart pauses your algos for about 30 seconds. Under **Connection settings → Updates** you can turn the check at start off, choose *Install when I close the app*, check now, or skip one version. Your settings, keys, paper account and algos are kept outside the app's folder, so an update never touches them. The Windows Setup, MSI, Intel Mac and AppImage versions update themselves; a Linux `.deb` install is told to download the new one. There is no new desktop app for Macs with an Apple chip after 0.8.2.

**Phone app (Android).** An app installed from outside the Play Store cannot replace itself. When a new version is out the app shows **Download**; your browser downloads it and Android asks to install it. The desk inside the phone app comes from your server, so it is already up to date after each server update; only the app itself changes with a new version.

### Markets: sector cards

The first screen. Each card is one sector of the market.

![Sector cards with daily candles](img/24-market-candles.png)

**On each card**

| Part | Meaning |
|---|---|
| **Name and trend badge** | ▲ Uptrend, ▼ Downtrend or ◆ Sideways. |
| **Big percentage** | The sector's move today. |
| **Index** | The sector's index value. It starts at 100 one year ago. |
| **Candles** | The last 45 daily candles of the sector index (green: closed above its open; red: below). |
| **1 week / 1 month / 3 months** | Moves over those periods. |
| **Bottom line** | How many of the sector's stocks have prices, and what share of them trade above their own 50-day average. |

**How the index is made.** Every stock in a sector has a weight (equal at first). Each day the index moves by the weighted average of its stocks' moves. A stock listed during the year joins from its first day.

**How the trend is decided:** by the trend rule, which you set. See the next section.

**The four tiles at the top** count sectors in uptrend, sectors up today, and name today's strongest and weakest.

**Filter and sort.** Show only Uptrend, Downtrend or Sideways sectors; sort by today, 1 week, 1 month, 3 months, 1 year or name.

**Auto-update.** The board reloads every 30 seconds. During market hours the desk fetches fresh prices about every 3 minutes: from Kite when it is connected (live), otherwise delayed prices. The line under the title says which and when.

#### Open a sector

Click a card.

![Sector detail](img/00-sector-detail.png)

- The chart shows the sector index as daily candles for the year, starting at 100. Each day's open, high, low and close are the weighted average of its stocks' own open, high, low and close (each measured from the previous close), so the candle shows the sector's real range that day.
- The table lists every stock: price, moves, 52-week range, **Mkt cap**, **P/E**, **ROE %**, its own trend, and **Contribution**: how many points it adds to or takes from the sector's move today. The biggest contributors are at the top.
- Click a stock's name to open its details (next sections).

#### Change the weights

1. Type a number in a stock's **Weight** box. Any numbers work; they are scaled to 100% (shown under **Share**).
2. Press **Save weights**. The index and chart are rebuilt with the new weights.
3. **Equal weights** sets them all back to the same.

A weight of 0 keeps the stock listed but out of the index.

#### Add, remove, rename, create

- **Add stocks**: type NSE symbols separated by spaces and press **Add**.
- **Remove** on a row takes that stock out.
- **Rename** and **Delete sector** are below the table.
- **+ New sector** on the board creates your own (for example "Drones"). The board holds up to 50.

The first load after installing or restarting downloads a year of prices for about 560 stocks and takes several minutes; cards fill in as it goes.

The sectors are a starting set of liquid NSE stocks grouped by me, not the exchange's official classification, and they do not cover every listed company. Edit them to match your view.

### How Uptrend and Downtrend are decided

One rule decides the trend badge everywhere: sector cards, index cards, each stock in a table and the stock details. It works on daily candles. **You choose it**: press **How a trend is decided** above the cards on Markets or Indices.

![Trend rule editor](img/25-trend-rule.png)

| Method | Uptrend when | Downtrend when | Settings |
|---|---|---|---|
| **Two moving averages** (default) | last close above the slow average **and** fast average above slow | both below | fast (20), slow (50) days |
| **Price against one moving average** | close more than *band %* above the average | more than *band %* below | period (50), band (1%) |
| **Supertrend direction** | Supertrend is up | Supertrend is down (never Sideways) | period (10), multiplier (3) |
| **Return over a period** | up more than *threshold %* over the look-back | down more than *threshold %* | look-back (20 days), threshold (3%) |

Anything that is neither is **Sideways**. Too little history shows **Not enough data**. Press **Apply** and every board recalculates at once; the rule is saved with your settings. Changing the rule changes only the badges and the Uptrend/Downtrend filter, not prices or the index.

### Stock details: fundamentals and technicals

Click any stock name (sector table, index table) to open its details.

![Stock details](img/26-stock-details.png)

- **Quote** (from Kite when logged in, otherwise delayed): last price, change, open, high, low, previous close, volume, average price, circuit limits, buy/sell quantity.
- **Technicals**, worked out on daily candles: trend (your rule), 20/50/200-day averages and the price's distance from them, RSI 14, MACD, ADX with +DI/−DI, ATR %, Supertrend, 52-week high and low, and returns over 1 week, 1 month, 3 months, 6 months and 1 year.
- **Fundamentals** (Yahoo Finance; Kite has none): market cap, P/E, forward P/E, P/B, EPS, book value, ROE, ROA, debt to equity, margins, revenue and earnings growth, dividend yield, beta, promoter/institution holdings, sector and industry. They update in the background; a stock seen for the first time can show "loading" for a minute.
- **Financial statements** (the company's own results filings on NSE): tabs for **Quarterly results** (last 12 quarters), **Profit & loss** (years to March, plus the last four quarters added up), **Balance sheet** (every March, and September when it is newer), **Cash flow** (years, and the latest six months), **Ratios** and **Peers**. Above them: market cap, P/E on the last four quarters' profit, price to book, return on equity, return on capital employed (banks: return on assets and NPAs), debt to equity, and the latest quarter's sales and profit against the same quarter a year before. Money is in ₹ crore.
  - **Consolidated (group)** or **Standalone (company only)**: consolidated is shown when the company files it.
  - Where it comes from: every listed company files each quarter's results with NSE in a machine-readable form (XBRL). The desk reads those files: the quarter's profit and loss every quarter, the balance sheet and cash flow every six months (September and March), the full year in the March filing. A company opened for the first time takes about half a minute (one file a second); after that it is on your computer and only new filings are read. **Refresh** reads NSE's list of filings again.
  - Ratios are worked out from the filings: return on equity on the average of the opening and closing shareholders' equity, return on capital employed as profit before interest and tax on equity plus borrowings, debtor and inventory days on sales. Banks get bank ratios (return on assets, cost to income, advances to deposits, gross and net NPA).
  - **Peers**: companies in the same industry in NSE's index lists, biggest first, with Yahoo Finance's trailing figures so every company is measured the same way.
  - Limits: only NSE-listed companies; history goes back as far as NSE has the filings in this form (the desk reads from 2015 at most, ten years); insurance companies file another format and show few lines. NSE answers from your own internet connection; it blocks many cloud servers, so on a hosted desk the statements may not load and the reason is shown.
- **Chart** opens the stock in Charts (Kite candles, any interval); **Trade** opens the order form with the symbol filled in.

### Indices

A board of NSE's indices, laid out like the sector cards: broad market (Nifty 50, Next 50, 100, 200, 500, Midcap, Smallcap…), sectoral (Bank, IT, Auto, Pharma, FMCG, Metal, Realty, PSU Bank…) and thematic (CPSE, Energy, Infra, Consumption, MNC…), 52 in all. The **BSE** group holds every index Kite lists on BSE (Sensex, Sensex 50, Bankex, BSE 100, 200, 500, Midcap, Smallcap, the sectoral indices…), read from Kite's instrument list once a day after you log in. Before that only Sensex, Sensex 50 and Bankex are shown.

![Indices board](img/27-nifty-indices.png)

- **Levels** are Kite's official index values when Kite is logged in (live during market hours). Before you log in, they come from Yahoo where it has the index, or are rebuilt from the index's stocks (equal weight) for indices of up to 100 stocks. Each card names its source. The board switches to Kite within seconds of your login.
- Each card shows the level, today's move, 1 week / 1 month / 3 months / 1 year, the trend (your rule) and 45 daily candles.
- **Constituent lists** come from NSE's published files and are re-read once a day, so additions and removals appear on their own.
- BSE publishes no constituent file. The desk reads BSE's daily market-movers data, which names every index each traded stock belongs to, and builds each BSE index's stock list from it once a day. A stock that closed exactly unchanged is missing from that day's data, so a member is kept until it has been absent for 10 days.

Click a card to open the index:

![Index detail with constituents](img/28-index-detail.png)

- A Kite candle chart of the index: **5m, 15m, 1h** or **1D** (intraday needs Kite logged in).
- **Constituents**: every stock in the index with company, industry, price, today's move, day range, volume, market cap, P/E, ROE, **weight** and **contribution** (points it adds to or takes from the index today). Click a stock for its details.
- **Weights are approximate.** NSE weights by free-float market cap and does not publish the daily weights; the desk uses full market cap once it has every stock's, and equal weights until then (the line above the table says which). Contributions are therefore close, not exact.

### Market Pulse

At the top of **Markets**: one reading from **0 (extreme fear) to 100 (extreme greed)** on a speedometer, with what it read a week and a month ago. It is the plain average of six readings, each 0 to 100:

| Reading | 0 means | 100 means |
|---|---|---|
| Nifty against its 200-day average | 10% or more below | 10% or more above |
| Nifty's one-month return | the weakest month of the past year | the strongest |
| India VIX | the highest VIX of the past year | the lowest |
| Stocks above their 50-day average | none | all |
| Near 52-week highs against near lows (within 2%) | all near lows | all near highs |
| Stocks up today | none | all |

Bands: below 20 extreme fear, 20 to 40 fear, 40 to 60 neutral, 60 to 80 greed, above 80 extreme greed. The stock readings use every stock the desk prices (your sectors and the main Nifty indices' stocks). A reading of extreme fear is not a buy signal on its own; it says the crowd is scared.

The **heat map** below it colours each Nifty sector index (or each Nifty 50 stock, bigger tiles for bigger companies) by its move today, this week or this month. Click a stock tile for its details.

### Market tools

A tab of its own with eight tools.

- **Whale Deals**: NSE's **bulk deals** (one client trading more than 0.5% of a company's shares in a day) and **block deals** (trades of ₹10 crore or more in the block window), with the client's name, side, shares, price and value. NSE publishes them after the close; the desk reads the file every two hours and keeps 30 days. Filter by days, minimum value or name. Below: **volume spikes**, stocks trading at least 3 times their 20-day average volume today.
- **Results Drift** (post-earnings drift): stocks that announced results in the last 60 days (BSE's results calendar, or NSE's event calendar when BSE refuses), the price **reaction** (close before the board meeting to the close of the next session), the volume on those days, and the move **since**. **Drifting up**: reacted up by at least your threshold (4% by default), still above the low of the reaction days, and higher since. **Holding up**: above that low but not higher since. The same downwards. Only stocks the desk prices are listed (the Nifty 500 and your sectors).
  - **Sales vs year ago** and **Profit vs year ago**: the quarter just announced against the same quarter last year, from the company's NSE filing. They fill in over a few minutes after the results come out (stocks with a signal first).
  - **Results**: **Strong** when profit grew 15% or more with sales not falling, or a loss turned to a profit; **Weak** when profit fell 10% or more, or sales and profit both fell, or a profit turned to a loss; **Mixed** otherwise.
  - **Results back the move**: Yes when a stock going up had Strong results or one going down had Weak results; No when they point opposite ways. Show **Results back the move** to list only those. Studies of post-earnings drift find it stronger when the results themselves surprise, so a move the numbers back is the better candidate.
- **Sector Compass**: each Nifty sector index against the Nifty 50 in two plain numbers: its return minus the Nifty's over the last **3 months** (ahead or behind) and over the last **4 weeks** (gaining or slipping). They put it in one of four groups: **Leading** (ahead and gaining), **Losing pace** (ahead but slipping), **Lagging** (behind and slipping) and **Catching up** (behind but gaining). Sectors tend to move round in that order: Catching up, Leading, Losing pace, Lagging. Each sector shows both returns next to the Nifty's and the group it was in 5 weeks ago. **Daily** uses 1 month and 1 week. **Show as a chart** draws the same groups on one chart, with each sector's path if you tick it. It describes the recent past, not the future.
- **Stock Radar**: every stock the desk tracks in one sortable table: returns, distance from the 52-week high, strength against the Nifty over 3 months, above the 50 and 200-day averages, volume against average, trend, P/E, ROE and signals (deals, Results Drift, volume spike). The **score** (0 to 100) weights strength against the Nifty 30%, nearness to the 52-week high 20%, the two averages 20%, one-month return 15% and volume 15%; strength, return and volume are ranked within the list, so it compares stocks with each other.
- **Order Wins**: work orders and contracts companies tell NSE ("Bagging/Receiving of orders/contracts") and BSE ("Award of Order / Receipt of Order") they have won. Tax, court and penalty orders and cancellations, which companies file under the same heading, are left out (**Show → Everything filed** lists them too). Each order shows:
  - **When**: *After the close*, *Before the open* or *On a market holiday* (the next open is the first chance to trade on it, shown after the arrow) or *During market hours* (usually in the price within minutes).
  - **Order ₹ Cr** and **Customer**: read from the filing's text (NSE's summary, BSE's headline), then from its PDF, then, if the text is still unclear and an AI service is set in Settings, by the AI (a few filings per check). **Read from** says which.
  - **% of market value** (from NSE's quote), **% of yearly sales** (when the desk has the company's revenue) and **Size**: by yearly sales when known (Very big 25%+, Big 10%+, Medium 3%+), else by market value (Very big 5%+, Big 2%+, Medium 0.5%+).
  - **Telegram**: an evening report (19:00 IST by default, every day, holidays too) and a morning one (08:30 on trading days, with what was filed overnight), biggest first; each order is sent once. Set the times, the smallest order to send (% of market value, 0 for all) and the AI reading below the table. **Check now** reads the filings at once; the desk also checks every half hour from 08:00 to 23:30. **Send to Telegram now** sends what has not been sent yet.
  - **On a server** the desk reads NSE and BSE through your exchange proxy (below), so that computer must be on at report time. When it is off, Telegram says so once and the desk tries again every 15 minutes until 23:30 (09:10 for the morning report).
  - **How stocks reacted** (3,117 filings, Sep 2024 to Nov 2026, against the Nifty Smallcap 250): filed after the close, the stock opened +1.7% higher on average (84% of the time up), then lost −0.4% by the close and −1.2% over the next four sessions. Orders of 5% or more of market value opened +3.4% higher and then fell −0.9% by the close. The news is in the opening price: buying at the open has lost money on average. Use the report to know what will move and why, not as a buy signal.

- **Market Structure**: your list of stocks and indices (up to 50) on 15-minute, 1-hour, daily and weekly candles, side by side: the trend of each, the last break, and the prices the next break needs. See [Market structure](#market-structure-break-of-structure-and-change-of-character) under Charts for the rules.
  - **Keep reading the list as candles close**: 15 minutes and 1 hour a minute and a half after each candle closes, daily at 15:45 (the exchange's closing price comes out after 15:30), weekly on Friday at 15:45. **Read now** reads every timeframe at once.
  - **Send each new break to Telegram**: one message per reading, each break once, only for a break on one of the two newest candles (a desk that was off does not send old news), with the symbol's other timeframes beside it ("Daily: uptrend, 1h: change of character down"). Pick which timeframes and which kind (break of structure, change of character). Uses the bot and chat in Settings → Alerts, even with "Send alerts" off.
  - **What followed a daily change of character**: every daily break on your list or an NSE index's stocks over up to 11 years. Each case is bought (or sold) at the **next day's open**, after the break was known at the close, and measured to the close N days after. It shows how often the price went the break's way against any day, the average, the worst and best, how often it closed back through the broken level, and the same split by the weekly trend at the time. Breaks across many stocks bunch on the same days, so the verdict counts distinct days, not cases. Costs are not taken off, and an index's list is today's, which flatters results a little.

- **Option OI map**: open interest (contracts still open) of each strike of one expiry, through the day, for NIFTY, BANKNIFTY, FINNIFTY, SENSEX and any F&O stock. Strikes run up the side, time across (each column 5, 15 or 30 minutes, or 1 day for the last 10 days). A box is red where more calls are open and green where more puts are; darker means more. The white line is the price.
  - **Resistance** is the strike with the most calls open (call sellers tend to defend it), **support** the one with the most puts. The dashed lines follow them through the day: when the support line steps up, puts are being built higher and support is moving up. The tiles show both, how much was added since the first column, where they started the day and **puts for every call** (all puts open ÷ all calls open on the map).
  - **Colour by → Change since the first column** shows what was added (red calls, green puts) and what was reduced (blue-grey). **Now** on the right is each strike's open interest at the last column, with a thin line for the change.
  - Hover or tap a box for its calls, puts, the change since the column before and since the first column, and the price then.
  - **Advanced**: strikes each side of the price (10 by default), days for the 1-day view, a past day, shares or lots, the colour scale, each box as the bigger side or split in two, and updating every minute while the market is open.
  - **Data**: Kite's candles with open interest (needs Kite's historical data add-on), one request per contract: the first map of 10 strikes each side takes about 15 seconds, then only new candles are read. The newest column is Kite's live quote. Without the add-on the map uses the option chain recorder's snapshots (Settings), from the day it was switched on.
  - This is not a liquidation map. Indian brokers do not publish liquidation levels or anyone's leverage, so those cannot be seen for Indian stocks and indices.
- **Order flow (estimate)**: footprint candles for NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY and SENSEX futures and any stock future. Each candle (1, 3, 5 or 15 minutes) lists every price inside it with **Sell × Buy** at that price, in lots (or quantity). A green box means buyers were stronger there, red sellers; darker means a bigger difference. The amber box is the most traded price in the candle. Under each candle: volume, Buy − Sell, and the running Buy − Sell since the morning. On the right, the whole day's Buy and Sell at each price.
  - **Strong buying** (green edge, bold green number): Buy at a price is at least 3 times the Sell one row lower, the diagonal comparison order flow tools use. **Strong selling** (red edge): Sell at least 3 times the Buy one row higher. Tiny rows never count.
  - **Buyers / sellers zones**: 3 strong rows next to each other in one candle make a zone (green for buyers, red for sellers). It runs to the right until a later candle trades through it, then fades. The tiles show the nearest buyers zone below the price and sellers zone above it.
  - **Imbalance** shows the same candles as bars (Buy − Sell at each price) instead of numbers, easier to read zoomed out.
  - **It is an estimate.** Kite sends about one update a second per instrument (last price, the day's volume, the best 5 bids and offers), not each trade, and does not say which side started a trade. Each update, the desk puts the new volume at the last price and counts it as Buy when it traded at or above the offer seen just before, Sell at or below the bid (in between, the nearer side; with no bid and offer, the price move). When a second holds trades at several prices, all of it lands on the last price, so 1-minute candles on fast moves are less exact than 5-minute ones.
  - **No history**: the desk records while it runs with Kite's live stream (Kite Connect: your API key and secret in Settings → Broker, and today's login), from 09:15 to 15:30. NIFTY and BANKNIFTY are recorded every market day; opening another future adds it (up to 6; "Stop recording" under Advanced removes one). Each day is kept for 10 days (Advanced → Day).
  - **Continuous future**: the near month until 3 days before its expiry, then the next month (change the days under Advanced). Each day stays on the contract it started with, so the chart never mixes two months.
  - **Advanced**: price step for each row (automatic picks about 6 rows for a typical candle), how many times stronger counts as strong, strong rows needed for a zone, ignore rows smaller than (automatic: half the typical row), zone ends when price trades or closes through it, Buy / Sell by bid and offer or by price move only, lots or quantity, the day, and updating every few seconds.
  - SENSEX futures trade thinly, so their footprints are sparse; BANKNIFTY or NIFTY are better for this.
- **Index stocks flow**: every Nifty 50 (or Sensex) stock with its weight, price change, the **points it adds to or takes from the index**, and whether it is being **bought or sold** (estimate), next to the index and its future.
  - **Points** are exact: index previous close × the stock's weight × its change since its previous close. The points of all the stocks add up to the index move; the **gap** tile shows what they miss (a sign of out-of-date weights).
  - **Bought / Sold** are estimates from the broker's stream (about one update a second): new volume at or above the offer counts as bought, at or below the bid as sold, else by the price move. **Lean %** = (bought − sold) ÷ (bought + sold). **Stocks lean** adds each stock's lean times its weight, so HDFC Bank's selling counts more than a small stock's.
  - **Flow vs price**: *Selling absorbed* means a stock was sold hard in the window (Last 5/15/30/60 min) but its price did not fall; a big buyer may be taking the other side. *Buying absorbed* is the reverse. The line under the chart says whether the future's buying and the stocks' buying **agree** in the window. The stocks are what move the index; untested as a signal until a few weeks are recorded.
  - **Pending buy − sell %** is the quantity waiting in the order book. Orders there can be cancelled at any time, so do not trust it alone.
  - **Recording starts by itself** every trading day from 09:15 to 15:30 while the desk runs with a broker's live stream (Kite Connect or another broker with a stream, such as Kotak Neo). It records each stock and the future every minute, and the index, the future and the stocks' totals every second, so a move can be replayed. About 3 MB a day. **Advanced** switches recording off, picks Nifty 50 / Sensex and how many days to keep (0 = every day).
  - **Download in Excel**: the day shown, or up to 10 days (Download several days). Sheets: Minutes, Stocks by minute, Day summary, Future by minute, Weights, and Seconds when the file has 3 days or fewer.
  - **Weights** come from NSE's free-float market cap every morning, and are moved with each stock's price to the previous close. Sensex uses NSE's figures for BSE's 30 members and NSE prices, so its points can differ a little from BSE's. When the index changes its stocks, or NSE cannot be reached, type your own list under **Advanced → Stocks and weights** (one stock a line, e.g. `HDFCBANK 11.3`) and press **Save my list**; **Use NSE's weights** goes back.
- **Crypto liquidation map (estimate)**: a guess at where leveraged crypto futures positions would be forced to close, for BTCUSDT, ETHUSDT, SOLUSDT or any USDT coin, over 12 hours, 2 days or 1 week. No exchange publishes this, so it is worked out from the futures exchange's open interest and candles (Binance first, Bybit when Binance does not answer): when open interest rises, new positions are placed at the candle's average price (a little more longs on a rising candle), spread over 10x, 25x, 50x and 100x leverage; a long is forced out about 1/leverage below its price, a short about 1/leverage above. When open interest falls, every guessed position shrinks. Once the price trades through a band it disappears. The tiles show the biggest band above the price (guessed shorts that would be forced to buy) and below it (guessed longs that would be forced to sell). Treat it as a rough picture for learning and paper trading only.

NSE's and BSE's files are read from the server the desk runs on. If either site refuses it, the tool says so and keeps the last data it read.

**Exchange data on a server.** NSE and BSE refuse many cloud and data-centre addresses (the tool shows "403 Forbidden"). On your own computer this does not happen. For a desk hosted on a server, set the environment variable `DESK_EXCHANGE_PROXY` to a proxy on an Indian home or office connection, for example `http://user:password@203.0.113.10:3128`. Only NSE and BSE requests go through it; your broker does not. After a failed read the results calendar is tried again every 30 minutes.

### F&O expiries

A reference list of everything that trades in futures and options: the indices and about 200 stocks, each with its **lot size** and **expiry dates**.

![F&O expiries on a phone](img/19-fno-phone.png)

- The highlighted date is the next expiry, with the days left. **W** marks a weekly expiry, **M** a monthly one.
- Type in **Find a stock** to filter the stock list.
- The list comes from Kite's instrument file, which the exchange updates every morning. When a contract expires it drops off and the next one moves up by itself; the desk rebuilds the list each day. **Refresh from Kite** does it at once.
- Connect Kite once (Trade section) for the list to load. A Kite login is not needed for it.

Index **options** are bought, and sold when you hold them, from the option chain above this list and from [Pro Scalper](#pro-scalper-quick-option-trades-from-the-index-chart). Index **futures** are traded from an index chart ([Trade from the chart](#risk-reward-stoploss-and-target-worked-out-for-you)), Pro Scalper and F&O algos.

### Option chain: track, paper and live trade

At the top of **F&O expiries**. Pick the index (NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, NIFTYNXT50, SENSEX, BANKEX, SENSEX50), the expiry and how many strikes either side of the money, then **Load chain**. Needs Kite logged in. With **Live** ticked it refreshes from Kite every 5 seconds in market hours.

![Option chain, contract chart, order and positions](img/29-option-chain.png)

| Item | Meaning |
|---|---|
| **Tiles** | Spot, days to expiry, **PCR** (put OI ÷ call OI), **max pain** (the strike where option buyers as a whole collect least at expiry), **ATM straddle** price and the move it implies, ATM implied volatility, lot size. |
| **Calls (left) / Puts (right)** | OI, OI change, volume, IV %, delta, change and last price for each strike. In-the-money cells are shaded; the at-the-money row is outlined. |
| **IV and delta** | Worked out by the desk from each option's last price (Black-Scholes), not supplied by Kite. |
| **OI change** | Since the desk first read the chain today, not since yesterday's close. |

**Trade a contract.** Click a price (LTP). Its Kite candle chart opens with an order form below:

1. Choose **Side**, **Lots** (the quantity is lots × lot size), **Limit price** and **Product** (NRML to carry over, MIS for intraday).
2. **Review order** shows the premium, last price and estimated charges (₹20 brokerage, STT 0.15% on sell premium, exchange fees, stamp duty, GST).
3. Type the confirmation and place it. Paper or Live follows the switch at the top; live needs live trading on in Settings.

Rules the desk enforces: LIMIT orders only (no market orders on options), whole lots, at most the exchange freeze quantity per order, no orders on expired contracts, and **no writing**: you can sell only what you hold.

**Option positions** lists what you hold on the selected account with average, last price and P&L; **Exit** fills a sell order for the whole position. Paper options still held after expiry are settled at their intrinsic value against the index close on the expiry day (worthless if out of the money). Live positions are settled by the exchange as usual.

### Index futures: prices and charts

On **F&O expiries**, under the option chain. Every index future that is trading (NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, NIFTYNXT50, SENSEX, BANKEX; current, next and far month) with Kite's live price.

![Index futures](img/36-index-futures.png)

| Column | Meaning |
|---|---|
| **LTP / Today** | Last price and change from yesterday's close. |
| **Index** | The index level now. |
| **Basis** | Future − index. Positive is normal (the cost of carrying the position to expiry); a negative basis is a sign of heavy short selling. |
| **Basis % p.a.** | The basis as a yearly rate. Near expiry it swings a lot because few days are left. |
| **OI / Volume** | Open interest and today's volume. |

With **Live** ticked it refreshes every 10 seconds in market hours. **Click a contract** for its Kite candle chart:

![A futures contract chart](img/37-futures-chart.png)

- **1m, 5m, 15m, 1h**: the contract's own candles. A contract lives about three months, so intraday history stops at its listing.
- **1D**: Kite's **continuous** series, the front-month contract day by day, stitched across expiries for several years. It jumps a little at each monthly roll (the gap between the expiring and the next contract).

To trade a future, open the index's live chart and use **Trade from the chart** (it trades the near-month future), or use Pro Scalper or an F&O algo. This table itself places no orders.

### Gold & silver (MCX)

The **Gold & silver** tab trades MCX gold and silver futures and options through the same Kite account, paper or live. It is the legal way for a resident Indian to trade gold the way XAU/USD traders do: the MCX price is the international price times the rupee rate, plus import duty, and settles in rupees. (Offshore XAU/USD, GBP/USD and other forex CFDs are not legal for residents under FEMA, and the desk does not connect to them.)

**Before you start:** activate the **commodity segment** in Zerodha Console, then log in to Kite and press **Reload contracts from Kite**.

**The contracts.** All are compulsorily delivered (see *Physical delivery* below).

| Contract | One lot | Quoted | ₹1 on the price is | Options |
|---|---|---|---|---|
| GOLD | 1 kg | ₹ per 10 g | ₹100 a lot | yes |
| GOLDM (mini) | 100 g | ₹ per 10 g | ₹10 a lot | yes |
| GOLDTEN | 10 g | ₹ per 10 g | ₹1 a lot | where MCX lists them |
| GOLDGUINEA | 8 g | ₹ per 8 g | ₹1 a lot | no |
| GOLDPETAL | 1 g | ₹ per 1 g | ₹1 a lot | no |
| SILVER | 30 kg | ₹ per kg | ₹30 a lot | yes |
| SILVERM (mini) | 5 kg | ₹ per kg | ₹5 a lot | yes |
| SILVERMIC (micro) | 1 kg | ₹ per kg | ₹1 a lot | where MCX lists them |

**Quantity is in lots.** Kite takes MCX quantities as a number of lots, not grams. "2" on a GOLDM order is 200 g. The order review shows the contract value in rupees (price × lots × the multiplier above), the margin estimate and the charges. A futures order is held to your **Max order value** by its margin (the **MCX futures margin %** in Settings, 15% by default; Zerodha's real figure includes any extra margin MCX levies and decides at order time). One GOLDM lot at ₹1,30,000 per 10 g is worth ₹13 lakh and needs about ₹2 lakh; one GOLD lot needs about ₹20 lakh. Start with GOLDM, GOLDPETAL or SILVERMIC.

**The futures table** shows each contract's lot, expiry, last price, ₹ value per lot, the margin estimate, OI and volume. It refreshes every 10 seconds in the MCX session with **Live** ticked. **Click a contract** for its chart and an order ticket: side, lots, limit price (on the contract's tick, ₹1 for futures), NRML or MIS. Type the phrase to confirm, as for any order.

**The option chain** is centred on the future the options are written on (an MCX option turns into that future if it is in the money at expiry). IV and delta are worked out with Black-76, the futures-option model. Click a price to trade it.

**Rules the desk applies to every MCX order**

- LIMIT orders only, sent only in the MCX session (no AMO), and new positions only inside your **MCX trade window** (Settings, 09:00 to 23:00 by default).
- Manual orders buy, and sell what you hold. A short future or a written option is opened only by an armed F&O algo.
- The kill switch, max order value, orders per day and daily loss limit apply as for NSE orders.
- Only the eight contracts above are accepted on MCX. Crude oil, base metals and agri are refused.

**Session.** MCX trades 09:00 to 23:30 IST while the US is on summer time (mid-March to early November) and 09:00 to 23:55 while it is on winter time. The desk follows the US clock change by itself. MCX keeps its own holidays: list them in **Settings → MCX holidays**, one per line. `2026-12-25` closes the day; `2026-11-24 evening` means only the evening session (from 17:00) trades, as on many NSE holidays.

**Physical delivery: the cut-off.** Every contract above settles by delivering gold or silver. Zerodha does not take retail positions into delivery: it publishes a square-off date for each expiry (Market Intel → "MCX precious metals expiry", usually 3 to 7 days before expiry) and its risk desk closes what is left. The desk works the same way with a **delivery cut-off** (Settings, 8 calendar days by default):

- No new position in a contract within the cut-off. Closing orders are still accepted, with a warning.
- F&O algos close every MCX leg as soon as it is inside the cut-off. A futures algo then rolls to the next contract; an option algo enters again only on an expiry outside the cut-off.
- Paper positions are closed at the cut-off at the last price, the way Zerodha would close a real one. A live position you hold by hand is **not** closed by the desk: close it yourself, or Zerodha will, at its own price.
- Check Zerodha's bulletin for each expiry. If its date is earlier than the cut-off allows for, raise the cut-off.

**Charges** (Zerodha, non-agri commodities): futures brokerage 0.03% or ₹20 an order, CTT 0.01% on the sell side, MCX 0.0021%, stamp 0.002% on buys; options brokerage ₹20, CTT 0.05% of premium on the sell side, MCX 0.0418% of premium, stamp 0.003% on buys; SEBI ₹10 a crore; GST 18% on brokerage, exchange and SEBI charges. Gains are non-speculative business income, like F&O, in the tax report.

**MCX algos.** In **Algos → Options & Futures**, pick a metal under *Index or MCX metal*. Everything in [Options & Futures algos](#options--futures-algos) applies, with these differences: entry and exit times run from 09:00 to 23:25; expiries are monthly; the algo runs only in the MCX session; live margin is checked against Kite's **commodity** funds; a signal algo reads the metal's continuous futures day candles from Kite (there is no other rupee price history); and the delivery cut-off above closes positions before any expiry-day rule would.

### P&L and alerts

How the desk's own trading has done, on the account selected at the top (Paper or Live). It is two pages: **P&L** (the totals, account funds, what you still hold, closed trades and your results) and **Journal & alerts** (the trade journal, profit/loss by algo, the chart, downloads, statistics, the tax statement and alerts). Each page loads only what it shows, so it stays quick with many trades.

![P&L and alerts](img/20-pnl.png)

A sentence at the top says it in words, for example *Booked profit of ₹2,400 on 6 closed trades; 1 position still held, up ₹310 at current prices.*

| Tile | Meaning |
|---|---|
| **Total profit/loss** | Booked plus still holding. |
| **Booked (closed trades)** | Profit or loss on trades bought and sold, after charges. |
| **Still holding** | What the positions not yet closed would make or lose at the current price. |
| **Today** | Profit or loss today: what was closed today, plus the open result of positions opened today. This is the number the daily loss limit watches. |

**Account funds** sits under the tiles, so you do not need the Trade tab to see your money:

- **Paper:** Starting capital, Cash available (free to buy with), Invested (what you hold, at buy price), Account value (cash plus what you hold at the current price) and Change since start.
- **Live:** read from your broker for Equity and F&O and for Commodity (MCX): Available to trade (after margin in use), Used margin, Cash (with the opening balance and money added today, where the broker reports them) and Collateral from pledged holdings when there is any. Your broker must be connected and logged in.

Below: **Still holding** (each open position with its entry and current price), **Closed trades** (buy price, sell price, profit/loss; the newest 100 first, **Show all** for the rest) and **Your results**.

On **Journal & alerts**: the **Trade journal**, **Profit/Loss by algo** (each algo, the scanner, and your manual orders, so you can see which one earns its keep), the running total day by day, the downloads, price alerts and alerts.

**Advanced** (closed until you open it): win rate, best and worst day, the largest fall from a peak (max drawdown), charges paid, the daily loss limit and what is counted. **Tax statement (estimate)**, also closed until you open it, is described under Downloads below.

It counts fills the desk made: every paper fill, and live fills read from Kite's trade book for orders this desk placed. Trades you place in Kite directly, and the order a triggered live GTT sends, are not seen. For the live account Kite's console is the final word.

Every tile with a **?** explains itself: press it for what the number means, worked out with the number on screen, and a link to this manual.

### Price alerts

**Journal & alerts → Price alerts.** A message when a share, a future or a coin reaches your price.

![Price alerts](img/21-price-alerts.png)

1. Choose **Market**: *Indian shares, F&O and MCX* or *Crypto*.
2. Type the **Symbol**: `RELIANCE`, `BSE:TCS`, `NFO:NIFTY25DECFUT`, `MCX:GOLDM25DECFUT`, or a coin such as `BTCUSDT`.
3. Choose **rises to** or **falls to**, enter the **Price** and an optional **Note** (it comes with the message), then **Add alert**.

How it behaves:

- Each alert fires **once**, then shows *Fired* with the time and price. **Delete** removes one; **Remove fired alerts** clears the old ones.
- An alert on the wrong side is refused. If the price is already 2,600, "rises to 2,500" would fire at once, so the desk says so instead.
- **Indian prices come from your broker only**, and only while that market is open (NSE/BSE 09:15–15:30, MCX in its own hours). The broker must be connected and logged in. A delayed free price is never used, because it would fire late or on yesterday's close.
- **Crypto** is checked all day, every day, from the exchange's public prices.
- Prices are checked every 15 seconds while TradeSetu is running. On the desktop app that means the app must be open; on a server it runs all the time.
- The message goes to the **Alerts** list below and, when set up, to **Telegram** (Settings → Alerts and Telegram).

### Learn from your trades

Two panels turn your own trades into lessons: the **Trade journal** on the **Journal & alerts** page and **Your results** on the **P&L** page. Both use the account selected at the top.

**Trade journal.** One row per trade: a position from the buy until it is sold again (a trade sold in parts counts once). Each row shows when the trade was **Opened** and **Closed** (date and time, IST; *still open* while you hold it) and whether it is Holding, Part closed or Closed.

**Highest open P&L.** While a position is open, the desk checks its open profit about once a minute and keeps each day's highest and lowest value and the time it was reached. The column shows the best of all days; press it for the day-by-day list. An algo's **Details** shows the same for the whole algo (all F&O legs added up). It is not the booked result: a trade that reached +₹4,000 and was closed at +₹500 tells you the exit gave most of it back. It is recorded only while the desk is running; a high reached while it was off is missed. Figures are before the charges of closing.

Press **Write note** to record:

- **Plan**: the setup (your own name for the pattern, for example *Breakout*), why you took the trade, and the stoploss and target you planned.
- **Review**, once it closes: whether you followed the plan, the mistakes made (chased the entry, moved the stoploss, exited early, too big, against the trend, revenge trade and others), and the lesson.

A buy from the order ticket with a setup, a reason or a stoploss filled in saves its plan by itself. It is tied to the trade when the order fills; until then it waits under **Plans waiting for a fill**. With a stoploss in the plan, the journal shows each trade's result in **R**: the profit or loss divided by the risk planned (entry to stoploss). +2R made twice what was risked; −1R lost exactly the planned risk; worse than −1R means the stoploss was not kept or the price gapped through it.

**Your results.** What the closed trades say, after charges:

| Tile | Meaning |
|---|---|
| **Expectancy** | The average result of one trade. Positive means the way you trade makes money over many trades. |
| **Win rate**, **Average win**, **Average loss** | Read together: a 40% win rate pays when wins are well over twice the losses. |
| **Profit factor** | Money won ÷ money lost. |
| **Expectancy in R** | The average result in multiples of the planned risk, for trades with a stoploss in the journal. |
| **Worst losing streak**, **Largest fall** | What you had to sit through. |

The sentence above the tiles gives the likely range (95%) of the average result. When that range includes zero, the trades so far cannot tell an edge from luck. Under 30 trades the desk says so: a few lucky or unlucky trades decide the averages.

**Group by** splits the same figures by setup, who placed the trade (you, an algo, the scanner), the hour and day it was bought, how long it was held, long or short, whether you followed the plan, and mistake. Look for the setup that pays and the mistake that costs most, then trade more of the first and stop the second. A group with fewer than 30 trades is marked: it is a hint, not proof. The line under the table compares the other account (paper against live).

### Export and tax report

The **Download** panel on the **Journal & alerts** page. All on the account selected at the top; the tax statement is in its own **Tax statement (estimate)** panel.

![Tax summary and downloads](img/32-tax-export.png)

| Download | Contents |
|---|---|
| **Profit/Loss (closed trades)** | Every closed trade: when, source, symbol, quantity, the buy and sell prices you got, the charges part by part (brokerage, STT, exchange and SEBI fees, stamp duty, GST, DP charge) and in total, profit/loss after charges and return. |
| **Order journal** | Every order the desk sent or refused: time, source, symbol, side, quantity, price, status (Filled, Placed, Set for a stoploss/target order, or Failed), reason. |
| **Fills** | Every fill with price, product and its charges part by part and in total. |
| **Tax lots** | Each closed position matched first-in first-out, Long or Short (an option sold first and bought back later is a Short lot), with buy and sell dates, days held, cost, proceeds, charges part by part, gain, taxable gain and category. Shares bought and sold on the same day count as intraday (speculative) and pay intraday charges, even under Delivery (CNC). The total matches the Profit/Loss download. |

Each button downloads an Excel file (.xlsx) that opens in Excel, Google Sheets or LibreOffice. Profit is shaded green and loss red, Buy and Long are green, Sell and Short red, failed orders are a red row, and each tax head has its own shade. The header row stays in view with a filter on every column, and the **Total (rows shown)** line at the bottom adds up only the rows the filter leaves, so filtering one algo or one month gives that algo's or month's total. Profit/Loss also has a **By source** sheet (trades, wins, losses and net for each algo and for manual trades); Tax lots has a **By financial year** sheet (gains and charges before set-off), a **Tax statement** sheet and a **Losses carried forward** sheet, always for every year since losses carry over, even when you pick one year. Tick **Plain CSV instead** for a plain CSV file.

**Charges, part by part.** STT (CTT on MCX) and stamp duty carry no GST; GST is 18% of brokerage plus exchange and SEBI fees. The DP charge on a delivery sale already has its GST in it. The parts follow the desk's charge schedule and add up to the charges recorded on each fill.

**Tax statement (estimate)**, by financial year (April–March):

| Tax head | What counts | Losses: set off against | Carried forward |
|---|---|---|---|
| **Intraday shares (speculative)** | Bought and sold the same day (MIS, or CNC squared off the same day) | Intraday profit only | 4 years, against intraday profit |
| **F&O (business)** | Options and futures, MCX gold and silver | This year: intraday profit, then short- and long-term gains (and other income except salary, which the desk does not see) | 8 years, against F&O or intraday profit |
| **Short-term capital gains** | Delivery shares held 12 months or less; 20% | Short- or long-term gains | 8 years |
| **Long-term capital gains** | Held more than 12 months; 12.5% above ₹1.25 lakh a year | Long-term gains only | 8 years |

This year's losses are set off first, then losses from earlier years, oldest first. Capital losses never reduce business income. STT is added back on short- and long-term gains (it is not a deductible cost there) but stays a cost for intraday and F&O. The statement shows the gains, each set-off, the taxable income, the tax (business income at the slab rate you enter, plus 4% cess), the losses carried to next year, losses that lapsed, and intraday plus F&O turnover (the sum of absolute profit and loss per trade) against the ₹10 crore tax audit limit.

**Losses from earlier years**: enter losses from your past income tax returns that are still to be set off, for trades the desk did not record: the year each loss was made, its type and the amount left. Losses are carried forward only if that year's return was filed on time. Also set your income tax slab rate there.

The statement ignores surcharge, the basic exemption, rebates, grandfathering (shares bought before Feb 2018) and your other income. On the paper account it is practice figures. Use it for planning; your tax filing should use your broker's tax P&L and a CA.

**Alerts** at the bottom lists what the desk did or could not do: orders filled or refused, an algo blocked or closed by a stop or target, the daily loss limit, Kite signing you out, security changes. Set up Telegram in Settings to get the same on your phone.

---

## 3. Settings

![Settings](img/04-settings.png)

Choose a section on the left. On a phone, press a section in the list, and **‹ All settings** to go back. A change is saved as soon as you make it ("Saved" shows at the top right). **Broker**, **AI service** and **Control from Telegram** have their own **Save** button, because their boxes belong together.

| Section | What is in it |
|---|---|
| **Features** | Switch off what you do not use |
| **Broker** | Your broker, its keys, Delta Exchange India |
| **Trading rules** | Live orders, kill switch, order limits, risk on each trade, trade hours, MCX rules |
| **Alerts and Telegram** | Telegram link, alerts, login reminder, Control from Telegram |
| **AI service** | The AI company, its key and models |
| **Display** | Theme, install, index strip, chart prices |
| **Sign-in and devices** | Two-step sign-in, passkeys, devices, Sign out |
| **Your data** | Download everything, restore, broker calls |
| **Holidays** | NSE and MCX closed days |

### Features: switch off what you do not use

Every feature is On until you switch it off. **Off** hides its pages and choices, and its background work stops: no checks, no recording, no price stream of its own. Nothing is deleted, and On brings everything back.

- **What do you trade?** **Options only** and **Shares only** set all the switches in one tap; change any of them afterwards. **Everything** switches all of them on.
- **Always on, no switch**: Trade, P&L, reading your live fills, stoplosses (chart orders and paper GTTs too), the daily loss limit and the kill switch.
- **A feature in use is not cut off.** If it holds a position or has an order out, the desk lists what it holds and asks. **Turn off after these close** takes no new trades from that moment, keeps watching the stoploss and target of what is open, and switches the feature off when it is closed. Paper and live alike.
- **Running algos with no position are stopped, waiting price triggers and orders cancelled** when you switch their feature off. Switching it on later does not start them again: you start them yourself.
- **What Off costs.** *Save option prices*, *Order flow* and *Index stocks flow* record while the market is open; the time they are Off cannot be filled in later. *Price alerts* you set are kept but not checked. Telegram **presets** need *Pro Scalper*. With *Crypto* off, positions you opened by hand at Delta stay at Delta with their stoploss there; the desk does not show them.
- It saves little processor time (everything together uses well under 1% of one core when idle). What you gain is a shorter menu, fewer requests to your broker and less disk use.

### AI service

Needed only for the **AI Analyze** section and AI backtests. Charts, strategies, backtests, the scanner and algos do not use it.

**Paid services** (you buy an API key from the company): *OpenAI*, *Anthropic Claude*, *Google Gemini*, *xAI Grok*, *DeepSeek*, *Mistral*, *OpenRouter (paid models)*. Choose one in **Quick setup**; the provider, endpoint and both model boxes fill in with that company's current models, and the model boxes suggest the others it offers. Paste your key and save. **Deep model** does the heavy reasoning (research debate, final decision); **Quick model** handles the many short steps, so a cheaper model there saves money.

![Paid AI services in Quick setup](img/33-paid-models.png)

To use a free service:

1. In **Quick setup** choose one: *Groq (free tier)*, *Google Gemini (free tier)*, *OpenRouter (free models)*, or *Any OpenAI-compatible service*.
2. The provider and model names fill in. The hint tells you where to get the key.
3. Paste the key in **API key** and save.

For any other service with an OpenAI-compatible API (FreeLLM and similar): choose *Any OpenAI-compatible service*, put its base address in **Service address (endpoint URL)**, under *Analysts, rounds and address* (it usually ends in `/v1`), put its model name in both model boxes, and paste its key.

After saving, press **Test AI connection**. The desk sends one small request to each model and shows the answer or the exact reason it failed (wrong address, rejected key, unknown model name, rate limit). Fix what it reports before running an analysis.

An address like `localhost` or `127.0.0.1` in **Endpoint URL** means the desk's own server, not your computer. A service running on your PC is not reachable from a hosted desk.

Free tiers limit how many requests you may make. One analysis makes dozens of requests, so on the smallest plans it can be slow or fail part-way.

### Risk limits

| Setting | What it does |
|---|---|
| **Biggest order** | No single buy may be worth more than this. |
| **Orders a day** | No more buys than this in a day. |
| **Buy size** (under *Buy size, capital and order type*) | How much a suggested or scanner order uses. |
| **Most in one share** | Ceiling on one holding. |
| **Limit price distance** | How far from the last price a limit order is placed so it fills (0.3% by default). |
| **Paper capital** | Starting money of the paper account. |

The size and count limits apply to buys only. A sell is never blocked by them, so you can always exit.

### Risk per trade

| Setting | What it does |
|---|---|
| **Capital these are a share of** | The capital the risk % is a share of. 0 uses the paper capital. Set it to your real trading capital before trading live. |
| **Risk a trade** | What **Work out quantity** on the order ticket risks: 1% by default, at most 10%. |
| **Refuse an order risking more than** | A manual order whose stoploss would lose more than this share of capital is refused (2% by default; 0 turns the check off). |
| **Refuse a share buy without a stoploss** | Off by default. On, a buy of shares from the ticket needs a stoploss price. |

The loss counted is the fall from the entry to the stoploss times the quantity, plus the charges of buying and selling. A price that gaps through the stoploss (news overnight, a circuit) fills worse, so the real loss can be larger. Algos follow their own exit rules and are not checked against this limit.

### Daily loss limit

**Stop for the day at a loss of**, in Settings → Trading rules. When today's loss on an account reaches it:

1. The kill switch turns on by itself: no new buys, by you or any algo.
2. Intraday algos on that account sell what they hold (stock MIS and F&O MIS).
3. You get an alert.

Delivery holdings and positional F&O positions (NRML) are left alone, and so is the other account: a paper loss never closes a live position. You can still sell anything yourself. The limit is counted for paper and live separately, from the **Today** figure on the P&L screen. It trips once a day: you turn the kill switch off yourself when you are ready. 0 switches the limit off.

Pro Scalper has its own **Daily loss limit (₹)** as well, in Pro Scalper → Settings (see [Pro Scalper](#pro-scalper-quick-option-trades-from-the-index-chart)). Crypto algos on Delta have one each. Set all that you use.

### Trade window

| Setting | Default | Meaning |
|---|---|---|
| **Start buying** | 09:30 | No new buy before this. |
| **Stop buying** | 15:00 | No new buy from this time. |
| **Close intraday positions** | 15:00 | Intraday algos sell whatever they hold at this time. |
| **Buy only inside these hours** | on | Switch off to allow orders at any time, including after-market orders. |

Selling is allowed whenever the market is open.

### Safety switches

- **Block every new order** (the kill switch): blocks every new buy and buy GTT, paper and live, manual and automatic. Selling stays allowed, so you and your algos can always exit. Use it when something looks wrong.
- **Allow live orders**: off by default. No live order reaches your broker until this is on.
- **Use delayed Yahoo prices if the broker has none** (Settings → Display): off by default. With it off, charts come from Kite only.

### Alerts to your phone (Telegram)

![Alerts and Telegram in Settings](img/22-alerts-holidays.png)

1. In Telegram, open a chat with **@BotFather**, send `/newbot`, follow the two questions, and copy the token it gives you.
2. Open your new bot's chat and press **Start** (a bot cannot message you until you do).
3. Open a chat with **@userinfobot**; it replies with your numeric id. That is your chat id.
4. In Settings paste the **Bot token** and **Chat id**, and switch on **Send alerts to Telegram**.
5. Press **Send a test alert**. A message should arrive within seconds; if not, the reason is shown.

The same alerts always appear on the Journal & alerts page, with or without Telegram.

Instead of steps 3 and the chat id: paste the bot token, press **Link my Telegram**, and press **Start** in the bot chat that opens. The chat id fills in by itself and the bot confirms.

**Morning Kite login reminder.** Kite logins end at 6 AM each day. At 08:30 IST (change the time under the box) on NSE trading days, if the desk is not logged in to Kite yet, the bot sends "Log in to Kite for today" with a link. The link opens the Kite login for your desk (sign in to the desk first if it asks). No message on weekends, on holidays in your list below or on NSE's own holiday list, or when you have already logged in. It uses the same bot and chat, even with **Send alerts** off. The desk must be running at that time: a server always is; the desktop app must be open. Every person who runs their own desk links their own Telegram and gets their own reminder.

### Control from Telegram

![Control from Telegram in Settings](img/tg-control-settings.png)

The same bot can close positions, show P&L and place your saved orders. Turn it on under **Settings → Alerts and Telegram**, under **Control from Telegram**, pick the **Account** (Paper or Live) the bot works on, and Save. Then press **Send the menu to my Telegram**: four buttons appear under the chat box.

- **📋 Positions**: each open position with its quantity, average, last price and P&L, and a **Close** button. A position with a stoploss the desk manages (a Pro Scalper trade or a chart order) also gets **Stoploss to cost**.
- **📊 P&L**: the running P&L of each open position and the total, taken when you ask. On Live it also shows your broker's own day M2M (closed positions included).
- **🟢 Buy**: any NIFTY, SENSEX or BANKNIFTY call or put. Tap the index, CE or PE, the expiry and the strike (nine strikes around ATM with their ask price, or type any strike such as 24650), then the lots, **Buy now** or a premium price to wait for (type `180` to buy when the premium reaches ₹180; `above 180` or `below 150` to say which way), the stoploss (premium points below your buy price, or rupees on the trade like ₹1500), the target (or No target) and when to move the stoploss to cost (+10, +20, +30 points or Off). The last message shows the exact contract, the ask, the cost and every level; only **Yes, buy** sends it. In one line: `/buy nifty 24500 ce 2 sl 20 tgt 60 cost 20` (nearest expiry; add `exp next` for the next one); whatever you leave out is asked. Add `above 180` (or `at 180`, `below 150`) to wait for that premium; without it a full line buys now. A waiting buy fires once, when the option's last price gets there, at no more than 5% above that price; the stoploss and target count from the price it fills at. It shows in **📋 Positions** with a Cancel button and is cancelled at the square-off time if the price is not reached. Pro Scalper places it, so arm Pro Scalper for that account first; its limits (lots a trade, open lots, daily loss limit) apply.
- **Stoploss to cost by itself**: when the premium has gone up the points you chose, Pro Scalper moves the stoploss to your buy price plus the charges of both sides, once, and tells you. It runs on the desk, so it works with your phone off, while the desk runs.
- **Change stoploss / Change target**: under each Pro Scalper trade in 📋 Positions. Type the new premium price (for example 112.5), or `none` to remove the target. A level the price has already passed is refused.
- **🛒 Presets**: the order presets you saved (index option buys with a stoploss, and a target if you like). Tapping one shows the exact contract, the ask and the cost first. Pro Scalper places the order and watches the stoploss and target, so arm Pro Scalper for that account first. It never pays more than 5% above the ask you were shown.
- **🛑 Close all**: closes every open position of the account and turns the kill switch on (both accounts), so no algo opens anything new. Turn the kill switch off in Settings when you want to trade again.
- `/alerts 5000 3000`: a message when today's P&L reaches +₹5,000 or −₹3,000 (0 switches one off), once a day each, with a Close all button. `/summary` sends today's summary now; `/status` shows your broker login, the account, live trading and the kill switch; `/lock` locks orders until the PIN is sent again.

**Every order asks first.** Each button only asks: "close NIFTY…, SELL 75 at about ₹…, sure?". Only **Yes** sends, within 60 seconds and only once. A second tap, or Telegram delivering the tap twice, sends nothing. A message the desk reads late (it was off or offline) is not acted on: the bot tells you to send it again.

**Only your chat.** The bot answers only the private chat linked above. Anyone else who writes to it is ignored, and you get an alert that someone tried.

**PIN.** With a PIN set, orders from Telegram wait until you send the PIN in the chat (digits only). It unlocks orders for the minutes you choose, and the message with the PIN is deleted at once. **🟢 Buy** asks for the PIN first, before any step, so the order you build is never thrown away. If the unlock runs out while you are still picking (or you send a wrong PIN), the order is kept for 3 minutes: send the PIN and the same order comes back with the price now, for a fresh **Yes**. Five wrong PINs lock orders for 30 minutes and drop the kept order. Set one for the Live account.

**Who closes what.** If an algo holds the position, the algo closes it and **stops**, so it cannot buy again at once. An F&O algo closes **all** its legs, not only the one you tapped; the confirmation says so. A Pro Scalper trade exits through Pro Scalper. A chart order's stoploss and target are removed before the position is sold, so they cannot fire on a closed position. Whatever no one in the desk holds is closed by a limit order that crosses the spread (about 1% past the best price). On Live the bot looks again every few seconds and moves the price up to 3 times; if it is still open after that, it says so. Holdings (shares bought on earlier days) are never touched.

**Stoploss to cost** moves the stoploss to your buy price plus the charges of both sides, so a hit closes the trade about flat. It is refused when the price is not yet past that level (it would close at once).

**Day summary.** On trading days at 15:45 IST (change it in Settings) the bot sends what was booked today, the number of trades won and lost, the charges, what is still open, and the best and worst trade, for each account that traded. Booked figures are after charges, for orders this desk placed; on Live, your broker's own day M2M is added for the whole account.

**When it cannot act** it always says why: your broker login has expired (with the login link), your broker refused the order, there is no price, or the order is still open at your broker. Each command takes a few seconds, so use it for exits, not in place of stoplosses. The desk must be running: a server always is; the desktop app must be open. Only one copy of the desk can read a bot: if the desktop app and the server both have Telegram control on, the status line in Settings says so.

### Exchange holidays

List the days NSE is closed, one per line as `YYYY-MM-DD`. On those days the top bar shows **Holiday**, orders are refused and algos do not run.

- **Add the fixed-date holidays** fills in the five that never move (26 Jan, 1 May, 15 Aug, 2 Oct, 25 Dec) for this year and next.
- The festival holidays change every year. The desk reads NSE's own list once a week and uses it together with this one. If NSE refuses the desk (common on a cloud server), Settings → Alerts and Telegram says the list could not be loaded: then paste the *trading holidays* from nseindia.com → Resources → Holidays once a year.
- The note under the box warns when the current year looks incomplete (NSE usually has about 15).

A holiday missing from both lists is treated as a normal day: the desk will try, and the broker will reject the orders.

**MCX holidays** are a separate list under it, because MCX often trades its evening session on NSE holidays. See [Gold & silver (MCX)](#gold--silver-mcx).

### Two-factor sign-in

Adds a second step to signing in: a code from an authenticator app on your phone. Strongly recommended, because this desk can place real orders.

![Setting up two-factor sign-in](img/21-two-factor.png)

1. Install an authenticator app (Google Authenticator, Microsoft Authenticator, Authy, 1Password).
2. In Settings → **Sign-in and devices**, type your desk password and press **Set up two-factor**.
3. Scan the QR code with the app (or type the key shown under it).
4. Enter the 6-digit code the app shows and press **Turn on**.
5. **Save the eight recovery codes** shown next, somewhere other than your phone. They are shown once. Each works one time in place of a code.

From then on, sign-in asks for the password and a code. Five wrong attempts lock that device out for 15 minutes, codes included.

To turn it off: password plus a current code (or a recovery code). If you lose both the phone and the recovery codes, whoever runs the server can set `DESK_2FA_RESET=1` in the server environment, redeploy once, then remove it.

### Passkeys

Sign in with your phone's or laptop's fingerprint, face or screen-lock PIN: no password, no code.

![Passkeys in Settings](img/34-passkeys.png)

**Add one** (on each device you use):

1. Open the desk on that device, signed in as usual.
2. Settings → **Sign-in and devices** → Passkeys: give it a name ("My phone"), type your desk password, press **Add a passkey on this device**.
3. The phone or browser asks for your fingerprint, face or PIN. Done.

**Sign in:** on the sign-in page press **Sign in with a passkey** and confirm with your fingerprint, face or PIN.

![Passkey sign-in](img/35-passkey-sign-in.png)

- A passkey counts as both factors (the device you hold plus your fingerprint, face or PIN), so it skips the authenticator code even when two-factor is on.
- It works only on the desk's own address and only over HTTPS. A fake site cannot use it, and a passkey made on one address does not work on another. If your desk is reached through more than one address, set `DESK_PUBLIC_URL` (for example `https://desk.example.com`) in the server environment so every passkey is made for that one.
- The desk stores only the public half of the key. Adding one needs your password, so a stolen browser session cannot plant one.
- **Remove** next to a passkey stops it working at once (do this if a device is lost). Password sign-in always remains.
- Passkeys sync with your Google or Apple account, so one made on a phone usually works on your other devices signed in to the same account.

### Broker

Choose the broker the desk trades through. **Zerodha Kite** is the tested broker. **Upstox, Dhan, Angel One, Fyers and Groww** are experimental: they are built on each broker's published API but have not yet been run against a live account. Use them in Paper mode first, compare holdings, positions and prices with your broker's own app, and check every live order there.

Pick the broker, fill in its fields and press **Save**. Secret fields show only their last four characters once saved; leave them empty to keep the saved value. Then on the **Trade** tab press **Connect**, then **Log in to …**.

| Broker | What to enter | Signing in |
|---|---|---|
| Zerodha Kite | Your Kite Connect API key and secret (see **Zerodha Kite Connect** below), or nothing to keep using the MCP server | One login a day on Zerodha's page; it lasts until 6 AM the next morning |
| Upstox | API key and secret from your Upstox developer app, and the Algo name set on that app (optional) | **Log in to Upstox** gives a link to Upstox's login page; after signing in you come back to the desk. Register the redirect URL shown under the broker list on the Upstox app. One login lasts until 3:30 AM and survives a restart. |
| Dhan | Client id and the access token from web.dhan.co → My Profile → DhanHQ Trading APIs | **Log in to Dhan** checks the token. Paste a new token when it expires. |
| Angel One | SmartAPI key, client code, account PIN and TOTP secret (the text under the QR code at smartapi.angelone.in/enable-totp) | **Log in to Angel One** signs in at once with a fresh one-time code. |
| Fyers | App ID and secret key from myapi.fyers.in | Like Upstox: a link to Fyers' login page, then back to the desk. |
| Groww | An access token from groww.in/trade-api, or an API key with its secret (approve the key on Groww each day) or TOTP secret | **Log in to Groww** signs in with what you gave. |

Every broker's session ends overnight; log in again each trading day. Instruments keep Kite's names whichever broker you use (`NFO:NIFTY25NOV24000CE`), so algos and watchlists carry over when you change broker. GTT orders are Kite only, and charges are estimated with Zerodha's schedule.

### Upstox

1. Open account.upstox.com/developer/apps and create an app (free). Copy its **API key** and **API secret** into Settings → Broker → Upstox.
2. Set the app's **Redirect URL** to the address shown under the broker list: `http://127.0.0.1:47800/broker/callback` on the desktop app, your desk's address followed by `/broker/callback` on a server.
3. For live orders, register the **static IP** of the machine running the desk on the same app page (SEBI rule since 1 April 2026; reading prices and your account works from any IP). If you set an **Algo name** there, enter the same name in Settings: the desk sends it with every order.
4. On **Trade**, press **Connect**, then **Log in to Upstox**. The login lasts until 3:30 AM and is kept if you restart TradeSetu. If the page after Upstox's login does not load, copy its address into **Finish login**.

With Upstox chosen, live prices (index strip, live chart, Pro Scalper) stream from Upstox's market data feed, and Pro Scalper can move its stoploss and entry orders at Upstox. The 08:30 Telegram login reminder links to the Upstox login. GTT orders and Zerodha's margin calculator stay Kite only.

### Zerodha Kite Connect (your own API key)

The simplest way to use Kite, and the one to use on the desktop app. TradeSetu talks to Kite directly with your own Kite Connect app: no Node.js and no separate Kite server. Orders, GTTs and Zerodha's margin calculator work.

1. Open developers.kite.trade, sign in and create an app (or open yours).
2. Set the app's **Redirect URL** to the address shown in the panel. On the desktop app it is `http://127.0.0.1:47800/broker/callback`; on a server it is your desk's address followed by `/broker/callback`.
3. Copy the app's **API key** and **API secret** into the panel and press **Save**. The secret then shows only its last four characters, and stays in the settings file on this computer.
4. On **Trade** press **Connect**, then **Log in to Kite**.

**One login a day.** Kite's login lasts until 6 AM the next morning. TradeSetu saves it the moment you log in (`kite-session.json` in its folder, readable only by you), so closing and reopening the app, or restarting the server, does not ask again. Orders, algos, charts, F&O and the margin calculator all use that one login. You are asked again only after 6 AM, after **Log out of Kite**, or if Zerodha ends the session (for example after you change your password or log out of all apps).

If the page Kite sends you to after login does not load (the app was on another port, say), copy that page's address from the browser and paste it under **Finish Kite login** on the Trade tab.

TradeSetu does not log in for you with a stored password and TOTP: Kite Connect's terms require you to log in yourself.

**Your IP address.** Reading your account, prices and charts works from any connection. Placing, changing or cancelling orders and GTTs through the API works only from the static IP registered under **IP Whitelist** on your Kite Connect app (SEBI rule, since 1 April 2026). Most home connections change their IP, so a desktop at home can read but not send live orders until you get a static IP from your internet provider and register it. Paper trading needs no IP.

### Your data: download everything, move to another server

**Settings → Your data → Download all data** packs everything the desk has stored into one zip file and saves it on your computer: option prices, Option Simulator prices, stock and index candles, index stocks flow, trades, paper account, algos, strategies, journals, settings and AI reports. The desk keeps working while the file is made, but do it after market hours when you can.

- **Large files.** If the download breaks, press **Resume** in the browser's downloads list. The file stays on the server for 24 hours, or until you press **Remove from the server**. Making it needs free disk space; the desk refuses, and says how much is missing, rather than fill the disk.
- **Opening it.** It is an ordinary zip. The `.db` files open in any SQLite program (for example DB Browser for SQLite), the rest in a text editor or Excel. `README.txt` inside says what is what.
- **Your keys are not in it** unless you tick **Also include my broker and AI keys** and type your desk password. They are then locked with that password; the rest of the file is not locked, so keep it private: it holds your trades. The day's broker login, two-factor, passkeys and remembered browsers are never included.

**Moving to another server:**

1. After market hours, download the file from the old desk (with keys, to save typing them again).
2. Deploy the desk on the new server and sign in. Settings kept in the hosting panel (domain, password, exchange proxy) are not in the file: set them there again.
3. New desk → **Settings → Your data → Restore from a backup file** → choose the zip. If the connection drops it carries on; if you closed the page, choose the same file again. Tick **Replace everything on this desk** and press **Restore**. The desk restarts by itself.
4. The restored desk is **on hold**: you can look at everything, but nothing trades and no broker connects. **Stop the old desk first**, because two desks running the same live algos would send every order twice. Then tick **The old desk is switched off** and press **Start this desk**.
5. Register the new server's IP address with your broker (and the redirect URL if the domain changed), log in to the broker, and set up two-factor and passkeys again.

Anything recorded on the old desk after the download is not on the new one.

### Broker connection (MCP)

Kite only, and used only when no Kite Connect key and secret are saved above. Leave it unless you move the Kite server.

---

## 4. Charts

The Charts section opens on the **Live chart**. **Classic chart** is one tap away: NSE/BSE only, with the 2, 3, 4 and 30-minute candles and the optional delayed Yahoo fallback. Both have the same indicators and drawing tools.

### Live chart

![Live Bitcoin chart with EMA, Bollinger Bands and RSI](img/07-live-chart.png)

1. Pick **Crypto**, **NSE / BSE** or **Imported**.
2. Type or pick a symbol (`BTCUSDT`, `ETHUSDT`; `RELIANCE`, `NIFTY`) and press **Show**.
3. Pick the candle size: **1m**, **5m**, **15m**, **1h**, **4h**, **1D** or **1W**, and **Candles**, **Heikin Ashi**, **Line** or **Area**.
4. Press **Indicators** and pick from 85, grouped as moving averages, bands and levels, trend, momentum, volatility and volume, or type in the search box (`rsi`, `vwap`, `pivot`, `money flow`). Add as many as you like (up to 30), and the same one more than once (EMA 20 and EMA 50). Tick **Volume bars** to show or hide volume.
5. To change one, press its name in the line above the chart, in its own pane, or **Settings** in the Indicators window. You can change every setting (period, price used, multiplier, pivot kind and so on), each line's colour and the line thickness. **Reset to defaults** puts it back. **◉** hides it without losing its settings, **×** removes it.

![Chart with several indicators and a long position showing stoploss, target and profit or loss](img/44-chart-indicators-position.png)

The indicators include: simple, exponential, weighted, double and triple exponential, Hull, volume-weighted, smoothed, Arnaud Legoux, Kaufman adaptive, zero-lag, triangular and least-squares moving averages, McGinley dynamic, T3, moving average cross, Guppy, Alligator; Bollinger Bands, Keltner, Donchian, envelope, VWAP, pivot points (traditional, Fibonacci, Woodie, Camarilla; daily, weekly or monthly), linear regression channel; Ichimoku, Supertrend, Parabolic SAR, Chandelier exit, volatility stop, ZigZag, fractals, ADX/DMI, Aroon, Vortex, Choppiness, Mass index, Schaff trend cycle; RSI, Stochastic, Stochastic RSI, MACD, CCI, Williams %R, momentum, rate of change, Awesome and Accelerator oscillators, Ultimate oscillator, TRIX, TSI, PPO, DPO, Chande momentum, Connors RSI, Fisher transform, Coppock, KST, Relative vigor, SMI, Bull and bear power, Balance of power, Rank correlation; ATR, standard deviation, historical volatility, Bollinger %B and BandWidth, Ulcer index, Chaikin volatility, Relative volatility index; volume with average, OBV, accumulation/distribution, Chaikin money flow and oscillator, MFI, ease of movement, force index, Klinger, price volume trend, volume oscillator, negative and positive volume index, net volume. They are worked out by the desk from their published formulas; the ones the desk's strategies also use (RSI, MACD, Supertrend, ADX, pivots and others) give the same numbers as the strategies. ZigZag, fractals and the regression channel redraw their newest part as candles come in; the window says so.

Indicators move with every live price, not only when a candle closes. The pill at the top right says where prices come from:

- **Live · Binance stream** or **Live · Coinbase stream**: prices stream straight from the exchange.
- **Updating every 5 s through the desk**: the exchange's stream could not connect from your network, so the desk fetches fresh candles instead.
- **Live · Kite** (or your broker's name): NSE/BSE last price from your broker every 3 seconds, with fresh candles each minute.
- **Market closed** or **Live prices stopped**: the reason is shown; the chart keeps the last prices it had.

Where prices come from:

- **Crypto**: Binance's public market data. If Binance does not answer (it has been blocked in India before), the desk uses Coinbase Exchange and says so above the chart. Coinbase quotes US dollars, so a USDT pair shows the coin's USD price (usually within 1%). BNB and TRX are not on Coinbase. No API key is needed.
- **NSE / BSE**: only your broker (log in on the Trade section). There is no free, legal live feed for Indian stocks, so without a broker the chart says so instead of showing other data. Yahoo is never used here. 4-hour candles are 09:15–13:15 and 13:15–15:30; weekly candles start on Monday.

If prices cannot be loaded you see **Chart not shown** with the reason and **Try again**, never an empty chart or a zero. Your symbol, candle size, indicators and their settings are saved by the desk, so the desktop app, your phone and a browser open the same chart.

### Watchlist, drawings, imported files and crypto and currency paper trading

![Chart with a trend line, Fibonacci levels, a horizontal line, the watchlist and paper trading](img/08-chart-tools.png)

**Watchlist.** Open a chart and press **+ Add this chart**. Each row shows the last price and the change today; tap it to open that chart, **×** to remove it. Crypto prices come from the exchange, NSE/BSE from your broker (logged in), imported files show their last close. A price that cannot be loaded shows **No price**, never a zero. The list (up to 50) is saved by the desk, so it is the same on every device that opens it.

**Drawings.** Pick a tool and tap the chart; the line under the tools says what to tap next. Dragging the chart does not place a point.

- **Lines:** Trend line (two points), Ray (runs on past the second point), Extended line (runs past both), Horizontal line, Horizontal ray (to the right of where you tap), Vertical line.
- **Shapes:** Rectangle (two corners), Parallel channel (two points, then a third for the parallel line), Fibonacci (a high and a low; 0, 23.6, 38.2, 50, 61.8, 78.6 and 100%), Measure (price change, % and candles between two points).
- **Positions:** **Long position** or **Short position**: tap the entry price. A green box runs to the target and a red box to the stoploss (1% risk, 2% target to start). Labels show each price, the % move, the profit or loss in money for your quantity, and risk : reward.

Tap a drawing to pick it: drag a round handle to move that point, or drag the drawing itself to move it all. A bar over the chart lets you change its colour or **Delete** it (or press Delete on a keyboard). For a position it also has **Entry**, **Stoploss**, **Target** and **Quantity** boxes, and shows risk, reward, risk : reward and the profit or loss at the last price. **Undo** removes the last drawing and **Clear all** removes them all. Drawings are saved for each symbol, and NSE/BSE drawings show on both the live and the classic chart. A position drawing is a plan on the chart; it places no order.

**Import a CSV.** Pick **Imported**, choose a file, give it a name and press **Import CSV**. Columns: Date (or Date and Time), Open, High, Low, Close, and Volume if you have it; dates may be `2026-07-24`, `24-07-2026` or `24/07/2026 09:15`, read as India time. Bad rows are skipped and listed; a file with more than 1 in 10 bad rows is refused. The candle size is read from the file, so a daily file cannot be shown as 1h (those buttons are greyed out); weekly is built from it. Imported prices are never live. Use this for NSE/BSE until a broker is connected: when the broker is not logged in, the chart offers **Import a CSV instead**.

**Crypto and currency paper trading.** Under the chart, with practice money only. No real order is ever sent from here, and there is no live trading of crypto or currencies in the desk. Crypto has its own paper account in USDT (default 10,000 USDT); **Currencies** has its own in rupees (default ₹10,00,000).

1. Open the coin's or currency pair's chart. In **Trade from the chart** pick **Buy**, **Sell** or **Short sell**, **Market** or **Limit**, enter the quantity (and the limit price), press **Review** and then **Place paper order**. A buy or a short sale can carry a stoploss and a target (see below).
2. **Buy** buys, or buys back a short first. **Sell** sells what you hold. **Short sell** sells first, to buy back later with **Buy**: it gains when the price falls. A paper short can stay open for days. To short what you hold, sell it first.
3. A market order fills at the last price. A limit order waits under **Waiting orders** and fills when the price reaches it; the desk checks every 5 seconds, even with the page closed. A waiting order holds the cash it needs.
4. **Positions** shows each position as **Bought** or **Short**, with quantity, average price, last price and profit/loss; **History** every fill (bought, sold, sold short, bought back) with its fee. Your average price and waiting limit orders are drawn on the chart. Take as many trades, on as many coins and pairs, as you like.
5. The tiles show account value, profit/loss since the start, free cash, margin held (currencies) and fees paid. If a price cannot be loaded, account value shows **–** instead of a wrong number.

How the money works:

- **Crypto:** a buy costs its full value. A short sale sets aside as much as it is worth (no borrowing beyond that). If the price doubles, the short is bought back automatically (a margin call), so the account cannot lose more than it has. Each fill pays a 0.1% fee; the smallest order is 1 USDT. Every coin Binance quotes in USDT is in the search, busiest first.
- **Currencies:** USDINR, EURINR, GBPINR, JPYINR and other rupee pairs, the main pairs (EURUSD, GBPUSD, USDJPY, AUDUSD, USDCAD, USDCHF, NZDUSD) and crosses (EURGBP, EURJPY, GBPJPY and more). The quantity is in the pair's first currency (10,000 of USDINR is 10,000 US dollars). A position holds 5% of its value as margin, so it can be up to 20 times the margin; if a position's loss reaches its margin it is closed (a margin call). Profit in another currency (US dollars on EURUSD) is turned into rupees at the live rate. Each fill pays 0.02%; the smallest order is ₹1,000. Prices come from Yahoo Finance and are usually a little behind the market. Currencies trade from Monday 03:30 to Saturday 03:30 India time; at the weekend market orders are refused and limit orders wait.
- **Gold (USD), for learning only:** two gold charts under **Currencies & gold**, because free data has no true spot gold price. **XAUUSD** is COMEX gold futures (Yahoo GC=F): long history, but about 10 minutes late, with a one-hour pause every day (03:30 to 04:30 India time, an hour earlier in the US summer) and closed at the weekend. Futures sit a little above spot gold, and the chart can jump on the day Yahoo moves to the next contract (about every two months); that jump is not a real move. **PAXGUSD** is the PAX Gold token on Binance (one token is one troy ounce of London gold): live all day, every day, and close to spot, but a token, not the metal. The futures chart says how far apart the two are now. The two are never joined into one chart. Quantity is in troy ounces; profit is in US dollars, turned into rupees. Practice money only: the desk cannot place a real gold order from these charts (MCX gold under **Gold & silver** is separate).

**Advanced: fees, reset** has **Reset paper account**: set a starting balance and press twice. It deletes all orders, positions and history of that market's paper account only.

### Trade from the chart: Buy, Sell, Short sell, Stoploss and Target

Under the live chart, **Trade from the chart** places orders for the share or coin on screen. NSE/BSE shares follow the **Paper / Live** switch at the top of the desk; crypto and currencies are always paper.

1. Pick **Buy**, **Sell** or **Short sell** (intraday only for shares), **Market** or **Limit**, and for shares **Intraday** (MIS) or **Positional** (delivery, CNC). Enter the quantity.
2. For a buy or a short sale, press **Add stoploss and target on chart**. A red **Stoploss** line (1% under the price) and a green **Target** line (2% over) appear, each labelled with what you would lose or make. Drag them up or down to where you want them, or type the prices. With a limit order, the blue **Limit price** line drags too.
3. Press **Review buy**. The review shows the order, the price, order value, margin needed (Zerodha's figure when your Kite server has the margin calculator, otherwise an estimate), charges, the loss at the stoploss as a share of your capital, the gain at the target, and how the stoploss and target will be placed. Anything that blocks the order is listed: the kill switch, your trade window, the limit per order, the orders-a-day limit, the risk limit per trade, a stoploss above the price.
4. Press **Place paper order**. A live order asks you to type the order (for example `BUY 10 RELIANCE`) and press **Place LIVE order**.

How the stoploss and target are placed once the buy fills:

| Order | Stoploss and target |
|---|---|
| Paper (shares) | A paper GTT on the paper book, checked about once a minute in market hours. |
| Live delivery (CNC) | One GTT at Zerodha. Both together are an OCO GTT: when one triggers, the other is cancelled. It works with the desk closed. |
| Live intraday (MIS) | Zerodha has no GTT for intraday, and two sell orders could both fill. So the desk keeps one sell order at Zerodha: a stoploss order. When the price reaches the target, the desk changes that same order into a limit sell at the target. The stoploss works with the desk closed; the target needs the desk running. Zerodha squares off what is left near 15:20. |
| Crypto paper | Checked every 5 seconds on the server. The stoploss sells at the last price, the target at the target. |

A live limit buy that has not filled has no stoploss yet: the desk places it when Kite reports the fill (checked every 20 seconds while the desk runs).

**Move a stoploss or target.** Drag the placed order's solid line (labelled *(paper)* or *(live)*). The desk shows the old and new price and the loss or gain at the new one, checks that the price still lies between the stoploss and the target and that a lower stoploss stays inside your risk limit per trade, and asks you to confirm. **Cancel** puts the line back. A live GTT is changed in place; if your Kite server cannot change GTTs, the desk deletes the old one and places a new one and tells you before you confirm.

**Remove.** Each order is listed under **Your stoploss and target orders** with its state. **Remove** takes off the stoploss and target and keeps your shares or coins; for a live buy that has not filled, it cancels the buy too. If Zerodha refuses the stoploss and target, the order shows **NOT protected** in red and you get an alert: move a line to place them again, or sell.

**Sell** from the chart sells what you hold. It never sells more than you hold.

**Short sell** (NSE/BSE shares, paper and live) sells first and buys back later the same day, so it gains when the price falls. It is intraday only: Indian exchanges allow no positional (delivery) short of shares, so **Positional** is greyed out for it; a short held for days needs a futures contract.

- Its **Stoploss** line starts 1% **above** the price and its **Target** 2% **below**. The review says *Short sell*, and a live order asks you to type `SHORT SELL 10 RELIANCE`.
- A short sale is a new position: the kill switch, the trade window, the limit per order, the orders-a-day limit and the risk limit per trade all apply. Buying it back is never blocked by them.
- You cannot short a share you hold (sell it first), and a live intraday **Sell** of more than you hold is refused: choose **Short sell** for that.
- **Buy back**: while you are short a share intraday, an intraday **Buy** from the chart buys it back (the review says *Buy back*), never more than you sold.
- Live: once the sale fills, the desk keeps one stoploss buy order at Zerodha and changes it into a limit buy at the target when the price falls there, as for an intraday buy. Zerodha buys back what is left near 15:20. While that order works, a Sell or Buy back of the same share from the chart is refused: **Remove** the stoploss and target first, or the leftover order would open a new position.
- Paper: the desk watches the stoploss and target and buys back at the last price (every 20 seconds while it runs), and buys back every paper short at the **square-off** time in Settings. A paper short needs about 20% of its value in paper cash, as Zerodha's intraday margin does.

Paper and live P&L count a short sale like any trade: it shows as *Short* in closed trades.

### Risk reward: stoploss and target worked out for you

The **Risk reward** box in **Trade from the chart** sets the stoploss, works out the target from a ratio and the quantity from the rupees you will risk. Your choices are kept on this device.

1. **Stoploss from**: **Chart line** (where you drag the red line), **Last swing** (the lowest low of the last 10 candles for a buy, highest high for a short), **ATR** (1.5 × the 14-candle average true range from the entry) or **% from entry** (1%). The candle counts, ATR length and multiple and the % are under **Advanced**.
2. **Reward : risk** (default 2). With **Target from ratio** ticked, the target is the entry plus 2 × the distance to the stoploss (minus for a short). Drag the stoploss and the target follows; drag the target and the ratio changes instead.
3. **Risk per trade ₹** (optional): the quantity becomes the most shares (or whole lots) whose loss at the stoploss, with charges, stays within it. Leave it empty to type the quantity yourself.

The review shows the **Reward : risk** as planned and **after charges** (brokerage, STT, exchange and stamp charges on both sides), since charges eat into a tight target.

**Book part at Target 1.** Tick it to sell a part (default 50%) at **Target 1** (default 1 × the risk) and the rest at the final target. Each part gets its own stoploss and target order (two GTTs for delivery). With **Then move stoploss to entry**, once Target 1 fills the stoploss of the rest moves to your entry price. Both parts need at least one share or lot each.

**Trailing stoploss.** Tick it and set a distance in **%** or **points**. As the price moves your way the stoploss follows at that distance from the best price since the fill; it never moves back. The desk moves it, so it needs the desk running; a live order is moved at most every 30 seconds.

**When price reaches** (order type, NSE/BSE): the entry waits until the price reaches your trigger line, then buys (or sells) with a limit just past it. The stoploss and target are placed after the entry fills.

| Entry | How it waits |
|---|---|
| Live delivery (CNC) or futures | A single GTT at Zerodha. It works with the desk closed and lasts a year (a future: until its expiry). When it fills, the desk places the stoploss and target GTT. |
| Live intraday (MIS), paper, live short of a share | The desk watches the price and places the order when it gets there (needs the desk running; with Kite's live stream on it reacts within a second, otherwise within 20 seconds). An intraday wait is cancelled at the square-off time. |

Drag the dashed trigger line to move a waiting entry; **Remove** cancels it.

**Index charts trade the future.** An index cannot be bought, so on the NIFTY 50, BANK NIFTY, FIN NIFTY, MIDCAP SELECT, NIFTY NEXT 50, SENSEX or BANKEX chart the ticket trades the near-month future (the next month's within 3 days of expiry), NRML, in lots. The review says which contract and the gap (*basis*) between the future and the index. You draw the levels on the index chart; the desk moves them by the basis onto the future, and the lines on the chart show where they trigger in index terms. You can buy or short a future; a short needs a stoploss. Its stoploss and target are a GTT at Zerodha (for a short, a buy GTT). For options on an index use **Pro Scalper**.

Rules Zerodha sets for GTTs, which the review checks:

- A trigger must be at least 0.25% from the last price (9 paise for a share under ₹50).
- GTTs are for delivery (CNC) and futures (NRML) only; at most 500 can be active.
- A GTT triggers only in market hours. If the price opens past your stoploss, it fills at the open, which can be well past the stoploss: the loss shown is not a guarantee.
- A stoploss GTT places a limit order. **Stoploss order gap** (Advanced, default 0.5%, up to 5%) is how far past the trigger that limit sits: too small and a fast fall can skip it, leaving you unprotected.

With a broker other than Zerodha, TradeSetu has no GTTs yet, so live delivery stoploss and target orders, waiting entries held at the broker, and stoploss and target orders on futures are refused in the review; intraday (desk-watched) and paper work.

Crypto and currencies keep the risk reward box (stoploss, ratio, quantity from risk) and are paper only.

### Replay: practise on past candles

**Replay** (on the live chart's bar) cuts the chart at a past moment, hides every candle after it, and shows them one at a time. Indicators are worked out on the shown candles only, so they look exactly as they did at that moment: nothing from the future leaks into them. A replay is practice only: it never places an order, and its trades are kept apart from your paper book, live account, journal and algo results.

1. Open the stock (or coin, or imported file) and candle size. Press **Replay**.
2. Start it one of three ways:
   - **Start date** (and for intraday candles an optional **Start time**), then **Start replay**. A date alone starts at 9:15 AM for NSE/BSE.
   - **Pick a candle on the chart**, then tap a candle: the replay starts right after it.
   - **Blind replay**: a random stock from your watchlist (or from 20 large NSE shares when the watchlist has none for this market) and a random date. The name, the price ticker's symbol and the dates stay hidden (the time axis reads *Day 1*, *Day 2*) until you end the replay, so a famous day cannot be traded from memory.
3. Use the controls over the chart: **▶ Play / ❚❚ Pause**, **Next ▶** (one candle), **Next day ⏭** (to the next day's first candle), **◀ Back**, and **Speed** (½ to 10 candles a second). Keys: Space plays or pauses, the Right arrow shows the next candle, the Left arrow goes back.
4. Change the candle size during a replay and it reloads at the same moment, keeping your practice trade. A bigger candle that was still forming at that moment is hidden until the next step, then shows in full.

**Practice trades.** Under the chart: **Buy** or (NSE/BSE) **Short sell**, **At next open** or **Limit**, **Intraday** or **Delivery**, the quantity, and a stoploss and target (**Add stoploss and target on chart** puts them 1% and 2% away; drag the lines or type the prices). Press **Place practice buy**. One trade at a time. On an open trade you can move the stoploss or target, or press **Exit at next open**. A Long or Short position drawing has **Practise buy with this plan**.

How practice trades fill, the same way every time so the score means something:

| Situation | Fill |
|---|---|
| Order at next open | The next candle's open, never a price already on the chart. |
| Limit order | When a candle trades through the price: at the open if it opens past it, else at the limit. |
| Stoploss or target | At its price when a candle reaches it; at the open when a candle opens past it (a gap through a stoploss loses more than planned). |
| A candle touches both | Counted as the stoploss: a candle does not say which came first. |
| Intraday (NSE/BSE) | Squared off at 3:20 PM, or at the day's last close when the candle size has no 3:20 PM candle. No intraday order after 3:20 PM. |
| End replay with a trade open | Closed at the last shown close. |

Charges are the paper desk's (brokerage, STT and the rest for shares; 0.1% a side for crypto; none on an index, which cannot be traded). **◀ Back** goes back only to your last order or fill, so a result cannot be redone after seeing what came next.

**Results.** Each closed practice trade is saved with its charges. The panel shows trades, win rate, P&L after charges and the worst drawdown. **End replay** closes the session (and reveals a blind replay's stock and dates). The Replay setup lists your last practice sessions and your score over all of them; **Delete** removes one.

**Then trade it for real.** **Back to live chart** (or, after a blind replay, **Open … live chart**) opens the live chart of that stock with the same indicators. Tick **Keep my replay drawings on the live chart** to carry your lines across. Orders from there go through the normal ticket above, paper or live.

**Limits.** NSE/BSE replays use your broker's history (connect and log in on the Trade tab). With Kite: intraday candles from February 2015, day candles from 2008; Kite keeps no candles for expired option contracts, so past options cannot be replayed. Crypto replays use Binance's history from 2018. Each load brings about 1,500 candles; more load when the replay reaches the end. The candles are in your browser while you replay, so blind mode is honest practice, not a test that cannot be cheated.

### Candle patterns: what followed them, and a range of likely prices

**Patterns** (on the chart's bar) marks candle patterns on the chart and shows what actually followed each one **on this chart's own candles**. It does not say "Morning Star means up": a textbook reading is often wrong for a given stock, so the panel measures it instead.

**On the chart.** A green arrow under a candle marks a pattern the textbook reads as up (Hammer, Bullish Engulfing, Morning Star…), a red arrow over it one read as down (Shooting Star, Evening Star…), a grey dot a Doji. A pattern is marked only when its last candle has **closed**, so a mark never appears and then vanishes; on a live chart during market hours the newest candle waits until it closes. Tap a marked candle to see its patterns' odds. Untick **On chart** in the table to hide one (Doji is hidden at first, it is common).

**The table.** For each of 19 patterns: how many times it closed on these candles, how often the price was **higher** 1, 5 or 10 candles later (**Look ahead**), the average move, the worst and the best. The first line is the **normal candle**: how often the price was higher after any candle. A pattern is worth something only if it beats that: on a stock that rose on 54% of days, a pattern that was "up 56% of the time" tells you nothing.

**What the past shows** puts it in words:

| Words | Meaning |
|---|---|
| Too few cases | Fewer than 30 cases (change it under Advanced). Grey row: do not read anything into it. |
| No clear edge | Within 2 standard errors of the normal candle. Most patterns on most stocks land here. |
| A little more up (down), could be luck | 2 to 3 standard errors away. 19 patterns at 3 look-aheads are tested at once, so a few land here by chance alone. |
| Up (Down) more often than normal | 3 or more standard errors away. Rare on pure chance; still check it across other stocks and in a backtest. |

**Filters** count a pattern only where it is supposed to matter: **Trend before it** (Uptrend or Downtrend by the 20- and 50-candle averages, on the candle before), **Where** (near a recent low or high: within 1 × ATR of the lowest low or highest high of the 20 candles before), **Only on above-average volume**. The normal candle is filtered the same way, so the comparison stays fair.

**Count across all Nifty 50 stocks** (NSE day candles) adds up every stock's cases, for patterns too rare on one stock (Morning Star shows up only a few times a year). It loads about six years of day candles per stock once, then reuses them. The stock list is today's Nifty 50, so stocks that dropped out are missing, which flatters patterns a little.

**Range of likely prices.** A shaded band to the right of the last closed candle: half of this stock's past moves of that length ended in the darker band, 8 in 10 in the lighter one, scaled to how much the price is moving now. The dashed line is the middle. The panel says how often the 8-in-10 range held the price on the newest third of the candles, measured with the older two-thirds only (near 80% means the range is honest). It is a range from past moves, **not a prediction**: there is no forecast line, because a single line would claim more than the data can.

**In a replay** the patterns, odds and range use only the candles shown, so they never see past the cut. Step forward and see where the price went.

**In strategies.** "Candle pattern *is one of* …" is a rule in Strategies, so you can backtest a pattern with charges before trusting it.

### Market structure: break of structure and change of character

**Structure** (on the chart's bar) draws each break as a line from the swing it broke to the candle that closed through it: **Break ↑/↓** is a break of structure (the trend went on), **Turn ↑/↓** a change of character (the trend flipped). Two dotted price lines show the prices the next break up and down need. The panel under the chart says where the chart stands ("Downtrend since 23 Nov: break of structure down through ₹2,102.85. Next: a close above ₹2,286.64 is a change of character up …"), and for NSE/BSE, **All timeframes** reads the same symbol on 15 minutes, 1 hour, daily and weekly candles (Kite first, Yahoo when Kite cannot serve them; each row says which).

The rules:

- **Swing high**: a candle whose high is above the highs of the 3 candles before it and not below the 3 after it (a swing low the same, upside down). It is known only when those 3 later candles have closed, so nothing is drawn before then.
- **Too small to count**: a swing counts only if the move to it from the last swing the other way is at least 1 × ATR(14). This skips the small wiggles of a sideways range. Two swing highs in a row keep the higher one.
- **Uptrend**: a close above the top of the latest up leg is a **break of structure up**; a close below the last swing low is a **change of character down**. **Downtrend** the same, upside down. Before the first break there is no trend. A close above a lower high inside an uptrend is not a break: only a new high past the leg's top is.
- Breaks count on the candle's **close**, not its wick, and only closed candles are read (a forming candle in market hours is left out).

**Advanced** changes the candles each side of a swing, the smallest swing (× ATR, 0 counts every swing), the ATR candles, and whether a break counts on the close or on the high/low. **Show swing highs and lows** labels each swing Higher high, Lower high, Higher low or Lower low. The same rules run the scanner, the Telegram alerts and the study on Market tools → Market Structure.

### Classic chart

NSE/BSE candles through the desk, with the same indicators and drawing tools as the live chart.

Charts are drawn from Kite's own candle data, so **connect and log in to Kite first** (Trade section). This needs a Kite Connect key on the paid plan; the free Personal API carries no market data. If Kite is signed out or cannot serve a chart, the desk says so instead of quietly showing other data, unless you switched on the delayed Yahoo fallback in Settings.

1. Type a symbol: `RELIANCE`, `TCS`, `NIFTY`, `BANKNIFTY`, and press **Show**.
2. Choose the candle size: **1m**, **2m**, **3m**, **4m**, **5m**, **15m**, **30m**, **1h** or **1D**.
3. Press **Indicators** to add what you want drawn (the old fixed list, Supertrend, Parabolic SAR, Donchian, pivots, ADX, Stochastic and the rest, are all there, now with settings). Its indicators are kept apart from the live chart's.

Scroll to zoom, drag to move. Hover to read a candle's open, high, low and close.

### Live charts

![Five-minute live chart with VWAP and pivot points](img/06-chart-5min-live.png)

The classic chart refreshes every 15 seconds while the market is open. The pill at the top right tells you where the candles come from:

- **Live · Kite**: live candles from Kite.
- **Live · Yahoo (delayed)**: only if you switched the fallback on in Settings and Kite could not serve the chart.
- **Market closed**: the last session is shown.

How far back each candle size goes on a chart:

| Candle | History |
|---|---|
| 1 minute | 14 days |
| 2 minutes | 14 days |
| 3 minutes | 30 days |
| 4 minutes | 20 days |
| 5 minutes | 60 days |
| 15 minutes | 120 days |
| 30 minutes | 180 days |
| 1 hour | 1 year |
| 1 day | about 5 years |

Kite has no 2 or 4-minute candles, so the desk builds them from Kite's 1-minute candles (3 and 30 minutes are Kite's own). Every size lines up with the session open, as Kite's do: a 4-minute chart reads 09:15, 09:19, 09:23 … and its last candle of the day, 15:27, holds the 3 minutes left before 15:30. On MCX the candles start at 09:00. Live charts, backtests and algos use the same candles.

Kite's daily candles are not always adjusted for splits and bonuses, so an old split can show as a sudden drop on a chart. Backtests fold those gaps back (see Intraday backtests).

**Pivots** are traditional (floor) pivots: P = (H + L + C) / 3, R1 = 2P − L, S1 = 2P − H, R2 = P + (H − L), S2 = P − (H − L), R3 = H + 2(P − L), S3 = L − 2(H − P), from the previous day's, week's or month's high, low and close. Tick **daily**, **weekly** and **monthly** separately; each draws P solid and R1-R3, S1-S3 dashed. Kite does not publish pivot levels (neither does the exchange), so the desk computes them from the candles. The table under the chart lists today's levels (on a 1D chart, the daily row is for the next session). A level appears only when the whole previous period is in the chart's data: weekly pivots on a 1-minute chart need the last full week, monthly pivots need a 15-minute or longer chart.

The dark theme applies to charts too:

![Chart in the dark theme](img/07-chart-dark.png)

---

## 5. Strategies: combine indicators

Build your own strategy from several indicators, with no code.

![Strategy builder](img/08-strategy-builder.png)

A strategy has two rule lists:

- **Buy when**: the entry rules.
- **Sell when**: the exit rules.

Each rule compares an indicator with a number or with another indicator.

### Build one

1. Open **Strategies**. Give the strategy a name.
2. In **Buy when**, choose whether **ALL** rules must be true (AND) or **ANY** one (OR).
3. For each rule pick: the indicator on the left, its settings (for example the period), the comparison, and the right side (a number or another indicator).
4. **+ Add rule** adds another line. **Remove** deletes one.
5. Do the same under **Sell when**.
6. Press **Save strategy**.

The example in the picture:

> **Buy when ALL:** RSI(14) is below 40 **and** Close is above SMA(100)
> **Sell when ANY:** RSI(14) is above 62 **or** Close crosses below the Supertrend line

Comparisons: *is above*, *is below*, *is at or above*, *is at or below*, *crosses above*, *crosses below*. A "crosses" rule is true only on the candle where the crossing happens.

Indicators you can use: Close, Open, High, Low, Previous close, SMA, EMA, VWAP, Bollinger upper/middle/lower, Supertrend line, Parabolic SAR, highest high and lowest low of the last N candles, traditional pivots P, R1-R3 and S1-S3 (daily, weekly or monthly), RSI, MACD line/signal/histogram, ADX, +DI, −DI, Stochastic %K/%D, CCI, Awesome Oscillator, ATR, Volume, Average volume.

**Time, day and pattern rules.** Three more choices on the left side:

- **Time of day** *is after*, *is before*, *is at or after* or *is at or before* a time such as 09:20. Intraday candles only. Example: "Buy when Close crosses above VWAP **and** Time of day is after 09:30".
- **Day of week** *is one of* the days you tick. Example: "Buy when … **and** Day of week is one of Mon, Tue".
- **Candle pattern** *is one of* the patterns you tick (Hammer, Bullish Engulfing, Morning Star and the rest). True on the candle the pattern closes on. Example: "Buy when Candle pattern is one of Hammer, Morning Star **and** Close is below SMA(50)". See what followed each pattern on the chart's **Patterns** panel first.

Good to know:

- If the buy rules and sell rules are both true on the same candle, the sell wins.
- The strategy holds one position at a time: buy, then sell, then it can buy again.
- A strategy that uses VWAP works on intraday candles only.

### Strategy builder: timeframes, levels, price action, stoploss and target

The builder can also make price-action, support/resistance, multi-timeframe and scalping strategies, with no code. Every part below runs the same way in Backtest and in algos, so a result you see in Backtest is what the algo would have done on the same candles.

**Start from a template.** **Start from** at the top loads a ready strategy you can change and save under your own name:

| Template | What it does |
|---|---|
| Breakout and retest | Buy when the price comes back to a 20-candle high it broke within 10 candles and closes above it. Stoploss at the last swing low, target 2 × the risk. |
| Support bounce with the 1-hour trend | Buy when a candle dips into the nearest support zone and closes above it while the price is above the 50 EMA on 1-hour candles. |
| Opening range breakout | Intraday. Buy above the first 15 minutes' high, Sell short below its low, before 14:30, one trade a day. |
| Inside bar breakout | Order above the mother candle's high (Sell short below its low) for 3 candles. Stoploss 1 ATR, target 2 × the risk. |
| Previous day high / low break | Buy on a close above yesterday's high, Sell short below yesterday's low. Stoploss to cost after 1 × the risk. |
| EMA pullback in an uptrend | Buy when a candle dips to the 20 EMA and closes above it while the 20 EMA is above the 50 EMA on 1-hour candles. |

Templates are starting points, not proven strategies. Backtest each one on your own stock or index first.

**More (on each side of a rule).** Press **More** next to an indicator to:

- read it on a **bigger candle size** (5, 15, 30 minutes, 1 hour, 1 day, 1 week). Only the last *finished* bigger candle counts, so a 1-hour EMA at 10:40 is the one from the 9:15-10:15 candle. The backtest never peeks at a candle that has not closed yet.
- read it some **candles ago** (1 = the candle before).
- add simple maths: **×** a number, **+** a number, **+ ATR ×** a number. Example: "Close is above Previous day high + ATR × 0.25".

**Price levels.** Pick these on either side of a rule (they are under *Levels* in the list):

- **Swing high / Swing low (last)**: the last turning point with N lower highs (higher lows) on each side. It is known only N candles after it forms, as on a live chart.
- **Resistance zone (nearest above)** and **Support zone (nearest below)**: price areas where at least 2 swings (you choose) ended within a band of ATR. Nearest to the last close.
- **Previous day / week / month high, low** and **Previous day close**.
- **Today's high / low so far** and **Opening range high / low** (first 15 minutes, or what you set). Intraday candles.
- **Round number above / below** (for example every 100 points).
- **Structure trend**: +1 when the swings make higher highs and higher lows, −1 when lower ones (see [Market structure](#market-structure-break-of-structure-and-change-of-character)).

**Price action rules.** Choose **Price (this candle)** on the left, then one of: *touches*, *bounces up from* (low reaches the level, close above it), *turns down from*, *closes above (breaks)*, *closes below (breaks)*, *retests from above after breaking up through* and *retests from below after breaking down through* (the break must be within the last N candles). Put a level on the right.

**When.** At the end of each rule: **on this candle**, **on any of the last N candles** (for example "RSI crossed above 30 in the last 5 candles") or **on each of the last N candles** ("Close above the 20 EMA for 3 candles in a row").

**Groups.** **+ Add group** puts an ANY or ALL list inside the main list. Example: Buy when ALL of (Close above 50 EMA) and ANY of (bounce from support zone, bounce from 20 EMA). Up to 12 rules in all.

**Sell short.** Tick **Also Sell short** to add *Sell short when* and *Buy back when* lists. Shorts are used in intraday stock backtests, futures, index options (the put is bought) and crypto. Delivery (CNC) stock trades and stock algos stay Buy only.

**Entry, stoploss and target** (optional, under the rules):

- **Entry**: at the next candle's open (the default), or an **order at a level**: a Buy order *above* a level (breakout) or *at or under* it (pullback), kept out for N candles. Example: Buy above the signal candle's high.
- **Stoploss**: % or points from the entry, × ATR, or at a price level (for example the last swing low).
- **Target**: % or points, × the risk (R), or at a price level (for example the resistance zone).
- **Stoploss to cost after** × the risk, **Trades a day at most**, **Stop for the day after this many losses**.

With a stoploss or target set, the Sell rules become optional. One trade at a time. When a single candle reaches both the stoploss and the target, the backtest counts the stoploss (the worse case); it does not look at smaller candles for these strategies.

**Where each kind runs**

| | Backtest | Stock algos | Futures, options, F&O, crypto | Pro Scalper |
|---|---|---|---|---|
| Rules only (no entry/stoploss/target part) | Yes, Buy and Sell short | Yes, Buy only | Yes, Buy and Sell short | Yes |
| With entry, stoploss or target set | Stock and index backtest | Yes, Buy only | Not listed | Yes |

**Checks on the result.** A backtest of your strategy also shows, under *Checks*:

- **Random entries**: the same number of trades, held as long, at random times, 500 times. If your result is not better than most random runs, the rules add little.
- **Both halves**: the first and second half of the period on their own. A strategy that made all its money in one half may not last.
- **Settings tried**: how many rules and numbers you set. Many settings and few trades usually means the result fits the past and not the future.

Good to know:

- Price action and levels are judged on finished candles only, the same in Backtest, paper and live.
- A bigger candle size needs enough history: the backtest loads extra days before your start date by itself.
- Test on Paper before live money. A rule set that looked good on one stock for one year is often luck.

### Your saved strategies

![Saved strategies](img/09-my-strategies.png)

**Backtest** opens it in the Backtest section. **Edit** loads it back into the builder. **Copy** makes a copy you can change. **Delete** removes it (not allowed while an algo uses it).

Saved strategies appear under **My strategies** in the Backtest and Algos strategy lists.

### Built-in strategies

| Strategy | Buys when | Sells when |
|---|---|---|
| SMA crossover | Fast average above slow | Fast below slow |
| EMA crossover | Fast EMA above slow | Fast below slow |
| Supertrend | Price above the Supertrend band | Price falls below it |
| RSI mean reversion | RSI is oversold | RSI recovers |
| MACD | MACD line above signal | Below signal |
| Donchian breakout | New N-day high | New M-day low |
| Bollinger reversion | Close below lower band | Close back at the middle |
| Price-volume breakout | Close above the 20-candle high on 3× average volume | New 10-candle low |
| Heikin-Ashi trend | N green Heikin-Ashi candles in a row | First red candle |
| Parabolic SAR | Price above the SAR | Price below it |
| Awesome Oscillator | Oscillator above zero | Below zero |
| Dual Thrust | Close above open + share of recent range | Close below open − share of range |
| Bollinger + RSI | Below lower band and RSI oversold | RSI overbought |
| ADX trend | ADX strong and +DI above −DI | −DI above +DI |
| VWAP trend (intraday) | Price above VWAP and fast EMA above slow | Either fails |
| Opening range breakout (intraday) | Close above the high of the first 15 minutes | Close below its low |
| ML: return forecast (Qlib-style) | A model forecasts a rise above the threshold over the next days | The forecast drops below it |
| EMA swing with trailing stoploss (index futures only) | EMAs lined up, close above EMA 200, RSI above 60; sells short on the opposite | Its own stoploss, target or trailing stoploss. See [its page](#ema-swing-with-trailing-stoploss-index-futures) |
| Buy and hold | First candle | Never (the baseline to beat) |

Heikin-Ashi, Parabolic SAR, Awesome Oscillator and Dual Thrust follow the strategies in the `je-suis-tm/quant-trading` project; Bollinger + RSI and ADX trend follow `freqtrade/freqtrade-strategies`; the price-volume breakout follows Zerodha's algo video. All are written from the indicators' standard definitions.

### Machine learning: return forecast

**ML: return forecast (Qlib-style)** learns from the stock's own past which price and volume patterns came before a rise, and buys while its forecast for the next few days is above your threshold.

- **What it looks at**: returns over 1 to 60 days, the price against its 5 to 60-day averages, volatility, where the close sits in its 10 to 60-day range, volume against its average, and the shape of each day's candle. These follow the Alpha158 features of Microsoft's Qlib project (MIT licence). The model is a ridge regression, Qlib's linear baseline.
- **No peeking**: it trains walk-forward. On each day it learns only from days whose outcome was already known, retrains every 21 bars on the last **Training bars**, and never uses a later price.
- **Settings**: *Forecast days ahead* (5), *Buy when forecast rise above %* (0.5), *Training bars* (250, about a year).
- **It starts flat**: it buys nothing until it has the training bars, so the first year of a backtest shows no trades. Give it a longer period.
- **What to expect**: on a test series with a pattern planted in it, it finds the pattern; on a random walk it finds nothing, as it should. Real stocks are close to random from day to day, and a simple forecast has little edge once charges are paid. Run it through the **AI scan**, which judges it on prices its settings never saw and against buy and hold, before you trust it with an algo.

### Mother candle breakout

A large candle (the *mother*) followed by one or more candles that stay inside its high and low. The market is pausing; the strategy trades the side it breaks out of.

- **Settings**: *Mother candle at least × the average candle* (1: as large as an average candle of the last 14), *Breakout must come within* (5 candles after the mother), *Target* (1.5 × the mother's size beyond the break; 0 = none), *Stoploss at the mother's middle when it is over × the average candle* (2; 0 = always the other end), *Trade* (buy and sell, buy only, sell only), *Only with the bigger trend*: buys only in an uptrend and sells only in a downtrend of the [market structure](#market-structure-break-of-structure-and-change-of-character) one size up (weekly on day candles, daily on intraday candles), read from finished weeks or days only: a day candle trades with the trend after last Friday's close, a 5-minute candle with the trend after yesterday's close. Before the first break sets a trend there is no trade. Day candles come from the broker first, Yahoo otherwise; the backtest loads about 400 days of them before the start, and the result says where they came from. Under **Advanced strategy settings**: *Enter* as price crosses the level (default) or on a candle close past it, *Inside candles needed*, *Average candle over*.
- **How it fills**: at the mother's high or low as price crosses it, or at the open when the candle opens beyond it. A candle that opens past the target is skipped. The stoploss and target are prices fixed at the entry; the Exit rules boxes are not used.
- **One candle, two prices**: a candle shows its high and low, not which came first. When a candle reaches the stoploss and the target (or the entry level and the stoploss), the backtest loads smaller candles for that day (your broker first, Yahoo for recent days) and follows the prices in order. Where it cannot, it takes the stoploss first, the worse case, and says how many candles that was.
- **Selling short** needs an intraday trade. On a positional (delivery) trade sell breakouts are counted and skipped.
- **Weak spots**: a very large mother means a wide stoploss (the middle stoploss and the size setting limit it); in sideways markets many breakouts reverse into the stoploss. The bigger-trend filter and entering on a close cut some of them, at the cost of fewer trades and later entries. Judge it by **Result in R** (1R = the planned loss to the stoploss).
- **As an algo**: a stock algo reads the same setups from finished candles (your broker first, Yahoo when it cannot serve them, day candles too), watches the live price during market hours and buys when it crosses the mother's high, with the same stoploss and target prices (also as a GTT when positional). It buys only, trades each mother candle once, and takes no new entry in the candle a trade closed in, as the backtest.

### Strategies of market legends

Strategies built from the published rules of well-known traders, plus scalping and swing set-ups. In every strategy picker they are grouped (**Market legends, Trend following, Breakout, Swing trading, Mean reversion, Scalping & intraday, Baseline**). Choosing one shows its rules, the book they come from, and where it works:

![A legend strategy with its market badges](img/38-legend-strategies.png)

**Markets** badges: ✓ Bull, ✓ Sideways, ✓ Bear mark the market types it was designed for. All strategies here buy and sell (long only). "Bear" means it either stays in cash during falls, or makes money when its signal is traded **short in the index futures backtest**.

| Strategy | Rules | Bull | Sideways | Bear |
|---|---|---|---|---|
| **Mark Minervini**: Trend Template breakout | All 8 Trend Template conditions, then a close above the 20-day pivot; out below the 50-day. Cut losses at 7-8% (set the stoploss). | ✓ | | cash |
| **Turtle Traders** (Dennis & Eckhardt) | Buy a 20-day high, sell a 10-day low, stop 2 × ATR below entry | ✓ | | ✓ (short) |
| **Nicolas Darvas**: box | A tight box near the 52-week high broken on volume; out through the box floor | ✓ | | cash |
| **Jesse Livermore**: pivotal point | New 50-day high above the 200-day on volume; out on a 10-day low | ✓ | | ✓ (short) |
| **Stan Weinstein**: Stage 2 | Breakout above a rising 30-week (150-day) average on volume; out below it | ✓ | | ✓ Stage 4 short |
| **William O'Neil**: CAN SLIM breakout | 7-week base breakout within 5% of the 52-week high, volume 1.5×; out below the 50-day; 7-8% stop | ✓ | | cash |
| **Larry Connors**: RSI(2) | Above the 200-day, RSI(2) under 10; out above the 5-day average | ✓ | ✓ | cash |
| **Linda Raschke**: Holy Grail | ADX > 30 and rising, pullback to the 20 EMA, buy above that bar's high | ✓ | | ✓ (short) |
| **Larry Williams**: volatility breakout | Close > open + 0.6 × yesterday's range; hold 3 days | ✓ | ✓ | |
| **Paul Tudor Jones**: 200-day rule | Long above the 200-day average, cash below | ✓ | | cash |
| **John Bollinger**: Squeeze | Band width near a 6-month low, then a close above the upper band | ✓ | ✓ | |
| **Toby Crabel**: NR7 | Narrowest range of 7 days, then a close above its high | ✓ | ✓ | |
| **Warren Buffett**: greedy when others are fearful | Buy 20% below the 52-week high with RSI under 35; sell back near the high | | | ✓ buys falls |
| Scalp: RSI(2) above VWAP (1-5 min) | RSI(2) under 10 while above VWAP; out above 70 or below VWAP | ✓ | ✓ | |
| Scalp: VWAP bounce (1-5 min) | A dip to VWAP that closes back above it, EMA rising | ✓ | | |
| Swing: pullback to the 50-day | In an uptrend, a dip to the 50-day with RSI cooled; out at a new 20-day high | ✓ | | |
| Swing: inside-bar breakout | An inside day, then a close above the mother bar's high | ✓ | ✓ | |

Where a strategy departs from its author it says so in its description. For example, Williams enters intraday on a stop, but on daily candles the desk enters at the next open. O'Neil's earnings and market checks (the C, A and M of CAN SLIM) are left to you.

**Buffett, Graham, Peter Lynch, Joel Greenblatt and Vijay Kedia** chose businesses, not chart patterns. Their rules are on the Scanner tab as screens (below). **Ray Dalio's All Weather** is an asset mix and is on Backtest → ETF portfolios. **F&O strategies** (straddles, strangles, guts, condors, butterflies, spreads, ratio spreads, calendars, diagonals, protective put, covered call, collar) are on Backtest → Option strategy, with a payoff calculator.

None of these guarantees anything. A legend's rules worked in their markets and years; test them on Indian stocks and on recent years before trusting them.

---

## 6. Backtest

Test a strategy on past prices before risking money.

![Daily backtest of a custom strategy](img/10-backtest-daily.png)

Everything is on one screen. At the top, **What to test** picks the kind of backtest, and **From**, **To** and **Capital** are shared by all of them:

| What to test | Section below |
|---|---|
| **Stocks: buy and sell shares** | This one |
| **Option strategy** (straddle, strangle, iron condor…) | [Option strategies](#option-strategies-straddles-condors-spreads-hedges) |
| **Buy index options: calls or puts** | [Options buying backtest](#options-buying-backtest-simulated) |
| **Index futures** | [Index futures backtest](#index-futures-backtest) |
| More tools: **Strategy optimizer** | [Strategy optimizer](#strategy-optimizer-test-1000-variations) |
| More tools: **Find the best settings**, **ETF portfolios**, **AI agents' ratings** | [Optimise](#optimise-a-strategy-walk-forward), [Portfolios](#portfolios-ray-dalios-all-weather), [AI agents](#ai-agents-backtest) |

1. Choose **Stocks**, then enter the **Stock**, the **Candle** size and the **Trade type**: **Intraday** (buy and sell the same day) or **Positional** (hold for days). Day candles are always positional.
2. **Use of capital per trade %**: how much of the capital each buy uses.
3. **Entry when and exit when.** Pick a **Strategy** (built-in or one you saved), or **My own rules** to type the rules right here: *Buy when* (entry) and *Sell when* (exit), exactly as on the Strategies tab, time and day rules included. **Save these rules as a strategy** keeps them for later.
4. For an intraday trade, **Start buying at**, **Stop buying at** and **Sell everything at** set the trading hours for this test (empty = your Settings trade window). A positional trade has no such times.
5. **Exit rules** (0 means off), below. A buy is made only on a new buy signal, as an algo does (see *Rules every algo follows*); **Advanced → Buy late** allows it a few candles later. For a positional trade, **Advanced → Sell after holding this many trading days** sells it at the open of that trading day after the buy (1 = the next session; 0 = no limit).
6. Press **Run backtest**.

### Exit rules: stoploss, target, trailing, re-entry

The same box is used by stock backtests, stock algos, and each leg of an option strategy.

| Box | What it does |
|---|---|
| **Measure in** | **% of the price** or **points** (rupees a share). For an option leg: % of the premium or points of premium. |
| **Stoploss** | Sell when the price falls this far below the buy price. |
| **Target** | Sell when the price rises this far above the buy price. |
| **Trailing stoploss** | Two boxes: *each time the price moves this much in your favour*, *move the stoploss this much*. Example: buy at 100, stoploss 10 points (90). With 10 and 5, the stoploss moves to 95 when the price reaches 110 and to 100 at 120. It never moves back. |
| **Move stoploss to the entry price once the profit is** | Once the trade is this far in profit, the stoploss jumps to the buy price, so the trade cannot turn into a loss (apart from gaps and charges). |
| **Re-enter after a stoploss** | Up to 5 times. **When the price comes back to the entry price**: buy again at the old buy price once the price returns there. **Straight away, on the next candle**: buy again at the next candle's open. |

Re-entry happens only after a plain stoploss. A target, a trailing stoploss, a stoploss moved to cost or a sell signal ends the trade normally, and the next buy waits for a fresh signal.

If both the stoploss and the target are inside one candle, the stoploss is assumed to have come first.

### Book profit in steps

Every backtest (stocks, index futures, options buying, option strategies) and every algo (stock and F&O) has a **Book profit in steps** box. Use it to sell part of a position as the profit grows instead of all of it at the target.

| Box | What it does |
|---|---|
| **When the profit reaches** | The profit level for each step, in % or points (stocks, futures, options buying) or ₹ profit for each lot or % of the premium (option strategies). Each step must be higher than the one before. Up to 6 steps. |
| **Close** | Stocks: **% of the shares** bought. Futures and options: a whole number of **lots**. The steps together cannot close more than you bought. |
| **After a step, the stoploss of what is left** | **Moves to the entry price (cost)** (the default), **Moves to cost after step 1, then to the step before**, or **Stays where it is**. |

An option strategy closes matched lots: one lot of every leg (times its ratio) per lot closed, so a sold leg is never left without its hedge. Sold legs are bought back first, then their hedges are sold. If the last step is reached, everything left is closed. A target set in the exit rules still sells what is left.

Stock algos sell the step at the live price; a positional algo then places its stoploss/target GTT again for the shares left. A step that is not filled is tried again. Algos on day candles watch their steps while the desk runs in market hours.

The backtest result shows **With steps** and **Without steps** side by side. Booking in steps usually lowers the average winning trade, because part of each winner is sold early; it helps when prices often reach the first level and then turn back. Check the comparison before using it live. Each partial close is listed in the trades table and, with its time, in the trade journal (**Each close (IST)**).

### Add to winners

Every backtest (stocks, index futures, options buying, option strategies) and every algo (stock and F&O) has an **Add to winners** box. Use it to buy more of a trade that is going your way, at set profit levels, up to a set size.

**Read this first.** Adding to a winner raises your average buy price. A sharp reversal can wipe out the gains, and the bigger position then loses faster. Adding pays in strong trends; in choppy markets it tends to buy near the top and get stopped out. Check the backtest comparison before using it live.

| Box | What it does |
|---|---|
| **When the profit reaches** | The profit level for each add, measured from the **first** entry: % or points (stocks, futures, options buying), or ₹ profit for each lot or % of the premium (option strategies). Each level must be higher than the one before. Up to 5 adds. |
| **Add** | Stocks: **% of the first buy's shares** (at most 300% in all). Futures and options: a whole number of **lots** (at most 50 lots with the first ones). The adds together are the most the position can grow. |
| **Add to** (option strategies) | **Every leg**: one more lot of the whole strategy, bought legs first, then the sold legs once the hedges have filled. **Only a bought leg that is gaining**: when a bought leg's own premium has risen by the level, more lots of that leg alone. A sold leg is never added on its own. |
| **Advanced: after an add, the stoploss of the whole position** | **Moves up so the whole position can lose no more than your first stoploss planned** (the default). Example: 100 shares at ₹100 with a stoploss at ₹95 risk ₹500. After 50 more at ₹110 (average ₹103.33) the stoploss of all 150 moves to ₹100: hit there, they lose the same ₹500. Without a stoploss this is the average buy price. **Moves to the average buy price (breakeven)**. Both are before charges, and a gap past the stoploss can still lose more. |

Rules every add follows:

- **Money first.** Each add is checked against the money available: the cash Kite reports (or the paper cash) for shares, Zerodha's basket margin for F&O when the Kite server has it (else the desk's estimate). An add that cannot be paid for is skipped and logged, never forced. Every add is an order like any other: the kill switch, the trade window, the order value and orders-a-day limits all apply.
- **Stocks: the budget covers the adds.** With adds, a stock algo's first buy (and a stock backtest's) uses only the part of the budget that leaves room for every add at its level's price. So the first buy is smaller than without adds.
- **F&O: the maximum loss stays in rupees.** After an add, an F&O algo closes every leg when the P&L falls to minus the **Maximum loss (₹)** (or to ₹0 with **average buy price**, or for a paper algo without a maximum loss). The rupee loss does not grow with the position; it is reached sooner because the position is bigger.
- **No adds after a profit step.** Once **Book profit in steps** has booked part of the position, the trade is being scaled out, so no more adds. In a backtest, adds and steps reached in one candle are taken in price order.
- **Positional stock algos** cancel the stoploss/target GTT before the add and place it again for all the shares, at the moved stoploss.
- An F&O add that does not fill (three tries, or not done by the exit time) is given up; any bought lots that filled stay and close with the position, so a sold leg is never left uncovered.

The backtest result shows **With adds** and **Without adds** side by side, and the trades table lists each add (**Added**) with the **Average entry**. In the trade journal, a trade with adds shows **Each buy (IST)**; the algo's log and an F&O algo's closed trades list every add with its time.

### Average down

The same box, set to **Add more: When the trade is in loss (average down)**, adds as the trade moves **against** you: a bought stock, future or option as its price falls, a sold future as its price rises, an option strategy (option selling too) as its loss for each lot grows. It is in every backtest and every algo.

**Read this first.** Averaging down rescues trades that bounce and doubles the loss on the ones that keep going. On bought options time decay works against every add; on sold options the loss and the margin grow with the move. Check the backtest comparison (**Average down, against keeping the first size**) before using it live.

| Box | What it does |
|---|---|
| **When the loss reaches** | How far the trade has moved against you from the **first** entry: % or points (stocks, futures, options buying), or ₹ loss for each lot or % of the premium (option strategies). Each level deeper than the one before. Up to 5 adds. |
| **Add** | As for adds to winners: % of the first buy's shares, or whole lots. |

Guard rails, always on:

- **A stoploss is required** (a % stoploss, or a maximum loss in ₹). Without one, the desk refuses it.
- **The rupee loss never grows.** After every add the stoploss of the whole position moves **closer**, so the bigger position can lose no more than your first stoploss planned. Example: 100 shares at ₹100, stoploss ₹95 (₹500 at risk). Average down 100 more at ₹98.50: 200 shares at an average of ₹99.25 now stop at ₹96.75, which still loses ₹500. F&O algos close every leg at minus the **Maximum loss (₹)** as before. Before charges; a gap past the stoploss can still lose more.
- **Never at or past the stoploss.** A level the stoploss reaches first never adds, and a candle that opens through the stoploss closes the trade without adding.
- **Option strategies add whole hedged lots only**, bought legs first, never one leg on its own, and only strategies whose sold options are all covered by bought ones. A short straddle or strangle cannot average down.
- Money, the kill switch, the trade window and "no adds after a profit step" apply as for adds to winners.

### Risk:reward

Index futures, buy index options, option strategy backtests and every F&O algo have **Or risk:reward, 1 :** next to the target. Type a ratio (2 means 1:2) and the target is worked out from your stoploss: **the % stoploss when you set one** (target = ratio × that %, of the same premium or price), **otherwise the maximum loss in ₹** (target = ratio × that many rupees). While a ratio is set the target boxes are off; set a target or a ratio, not both. 0 is off, and everything works as before.

Option selling makes at most the premium it keeps. **Preview entry now** on an F&O algo, and the algo's log at entry, warn when a ratio's target is more than the strategy can make at today's prices, with the best ratio it can reach. Example: an iron fly that collects ₹8,125 with a ₹5,000 maximum loss can reach 1:1.62 at most, so 1:3 would never fill.

### Create an algo from the result

Under every stock, option strategy, buy-index-options, index futures, **Find the best settings** and **AI scan** result there is a **Create algo** panel. Give it a name, a **Budget** (stocks) or **Maximum loss a day** (options and futures), choose **Paper** or **Live**, and press **Create algo**. It copies the stock, candle, rules and exit rules you just tested. With **My own rules**, the rules are saved as a strategy under the algo's name. The algo is created stopped; start it on the Algos tab.

The algo also gets the trade type (intraday or positional) and the holding limit. Two differences from the backtest: an intraday algo uses the trade window in **Settings**, not the times typed for the test (a positional algo on minute or hourly candles buys any time in market hours, or inside the Settings window when Settings enforces it), and the algo's **Maximum loss** is the one you type in the panel (filled from the backtest's maximum loss or Stoploss in ₹ when you set one). Every other exit carries over: each leg's rules, the whole position's ₹ and % stoploss and target, the profit steps and the adds.

**Buying index options intraday.** Run **Buy index options** on minute or hourly candles (5 minutes, 15 minutes...) with any strategy, including your own from the Strategies page, then press **Create algo**. The algo is intraday, as the test: it reads the strategy each time a candle closes, buys only inside the trade window in **Settings** (when Settings enforces it; the backtest does the same), sells everything at the square-off time in Settings (MIS, nothing held overnight), and after a stoploss or target makes no new trade that day. You can also make one by hand: **Algos → Options & Futures**, Option strategy **Your own strategy (build the legs)** with one bought call or put, **Which way your legs lean** Bullish or Bearish, **When to trade → When a strategy says buy**, then a **Candle size** under 1 day.

**What a backtest cannot test.** Some algo controls exist only with real orders, so no backtest pretends to have them: the kill switch and the daily loss limit in Settings, **Exit** and **Close all**, the Supervisor, the Kite login each morning, the limit price buffer and the re-pricing of unfilled orders, freeze-quantity slicing, Zerodha's own margin figure (the backtest uses its estimate), the naked-shorts switch, and **Which expiry → Only this expiry** (one future date has no history; the backtest counts expiries ahead instead). A day-candle algo also enters at its entry time or when the trade window opens, not at 09:15.

- **Find the best settings**: the algo uses the setting the latest walk-forward window chose (the best on the whole period if no window chose one), with the same stock, candle and stoploss.
- **AI scan**: pick one stock of the index; the algo runs the winning strategy, its settings and its stoploss and target on day candles. The scan judged the winner across the whole index, so one stock alone can do worse.
- **Buy index options**: the algo buys the same call or put (same strikes in or out of the money, lots, stoploss and target on the premium) when the strategy on the index's day candles says so, read at 09:20. **Calls and puts** makes two algos, one for each. It needs a backtest on 1-day candles.
- Pair trading, stock-picking signals, ETF portfolios and AI agents' ratings have no algo to run them, so they show no panel.

**Expiry** (option strategies and bought options): **Each time, the next expiry** keeps trading, moving to the next expiry after each one ends; **the second / third / fourth expiry** does the same further out. Expiries are counted as listed, as the backtest counts them: on Wednesday 9 Dec the second weekly is 22 Dec, even when 15 Dec is too close for the exit rule. On a day when the chosen expiry is already inside **Exit days before expiry** (counted in trading days, holidays left out), the algo opens nothing that day and says so in its activity. **Only 1 Dec 2026** (any listed date) trades just that expiry and the algo turns itself off once that expiry is over: after its exit on expiry day, or earlier when its exit days before expiry or minimum days to expiry rule that expiry out. An algo still holding legs closes them by its own exit rules first. A finished algo shows **Finished** on the Algos tab; edit it to pick a later expiry before starting it again. Dates come from the contract list: log in to Kite and refresh it on the F&O tab if the list is empty. The F&O algo form on the Algos tab has the same **Which expiry** choice.

Every algo made here is created stopped, and the mode is **Paper** unless you choose Live.

### The result page of an option strategy

![Result of an option strategy backtest, on made-up sample prices](img/45-option-strategy-result.png)

- **Profit after all costs** is what is left. The bars next to it show how much of the profit before costs went to slippage, taxes and charges, and brokerage. Untick a cost to see the result without it; a yellow line then says how much is left out.
- **Weekday, Days to expiry, India VIX, Period** filter the finished trades and every figure and chart down to **Trades**. Nothing is run again. Filters are the easiest way to fool yourself: if only one weekday out of five made money, that is what chance looks like too. Test the filter on another period before trusting it.
- **Profit over time**, **Year and month**, **Daily profit and loss**, **How trades are spread** and **Fall from the highest profit** show the same trades five ways. Hold the pointer over a chart for the exact figures.
- **When it works**: the average trade by weekday, by the rule that closed it, by India VIX and by trading days to expiry, with the number of trades in brackets.
- **Trades**: press **Legs** on a trade for each leg's strike, entry and exit price.
- **Compare**: tick up to 4 results of this visit. A saved setup can be run there over the period on the setup page.
- **Change setup** goes back to the setup as you left it; **Create algo** makes an algo from this backtest; **Download in Excel** has every trade with its costs and legs.

**Can you trust this result?**, the Monte Carlo and the comparison with buy and hold are always about the whole backtest after all costs, whatever is filtered above them.

### Reading the result

| Tile | Meaning |
|---|---|
| **Total return** | Gain or loss over the whole period, after all charges. Buy & hold is shown for comparison. |
| **CAGR** | The return per year. |
| **Max drawdown** | The worst fall from a peak. Could you sit through it? |
| **Sharpe / Sortino** | Return for the risk taken. Above 1 is good; below 0 means a fixed deposit did better. |
| **Calmar** | CAGR ÷ max drawdown. 2 means a year's return was twice the worst fall. It counts only the worst fall in the period you tested, so the tile says **A guide only** under 30 trades or under a year. |
| **Win rate** | Share of trades that made money. |
| **Profit factor** | Money won ÷ money lost. Above 1.5 is healthy. |
| **Charges paid** | Brokerage, STT, stamp duty, exchange fees, GST and DP charges. |

The chart compares your strategy (blue) with simply holding the stock (orange) and the Nifty 50 (green). If blue is not clearly better than orange, the strategy added work, not money.

**Can you trust this result?** Under the tiles the desk checks these things:

- **Enough trades.** Fewer than 30 closed trades and the result can be luck.
- **Better than a safe rate.** What the capital would have grown to at the risk-free rate in Settings (6.5% a year by default). A strategy that ends below it took risk for nothing.
- **The same trades in random orders.** The closed trades are drawn again at random, with repeats, 1,000 times. It shows the fall from a peak you should be ready for (typical, and 1 run in 20), the range of final values and how often the same trades lost money. A strategy whose result depends on the lucky order of a few trades shows a wide range.
- **Monte Carlo with losing runs kept.** The trades are also drawn in runs of consecutive trades (about the cube root of the trade count, at least 3 at a time), so a bad week stays together. Option selling and option buying lose in clusters; when this fall is much deeper than the random-order one, the line says so and that is the fall to plan for.
- **Longest run of losing trades** in the test, in a typical run and in 1 run in 20, and the **chance of falling a quarter or half** from a peak (and of losing all the money). Size your lots so you can sit through them.
- A **range chart** under the lines: the middle half and 9 in 10 of the 1,000 runs as shaded bands, the typical run dashed, and this test's own path in orange.

These show up on every backtest with these tiles: stocks, buying index options, option strategies (selling and hedged), index futures, BTST/STBT and the rest. The crypto (Delta) backtest has the same Monte Carlo under its curve. Monte Carlo reuses the trades the test had, so it never makes a loss bigger than the worst trade in the test: a strategy that never met a crash still looks safe here.

The **Trades** table lists every trade with its entry, exit, profit and the reason it closed: *signal*, *stoploss*, *trailing stoploss*, *stoploss at cost*, *target*, *square-off* (intraday) or *held N days* (the holding limit). The **Re-entries** tile counts the buys made again after a stoploss.

**Download in Excel** (above the tiles) saves the result on screen as one Excel file, for every backtest that shows these tiles: stocks, buying index options, option strategies, index futures and ETF portfolios. It opens in Excel, Google Sheets or LibreOffice and has:

- **Summary**: every tile, the comparison with buy and hold and the benchmark, best and worst month, the steps or adds comparison when you used them, and the **Can you trust this result?** lines exactly as the page words them.
- **Charts**: portfolio value against buy and hold and the benchmark, the fall from the high (drawdown), profit/loss each month, return each year and profit/loss of each trade. They are real Excel charts, drawn from the sheets below.
- **Trades**: every trade, oldest first, with its entry and exit (with the time on intraday candles, the start of the candle), a running total, the exit reason, and the parts booked in steps or added. Profit is green, loss red; the filter and **Total (rows shown)** work as in the P&L exports.
- **Monthly** and **Yearly**: profit/loss and return each month, and a year-by-month grid of returns shaded red to green.
- **Equity curve**: each day's value, buy and hold, the benchmark, the fall from the high and the day's change.
- **Settings**: every input this backtest used (inputs that do not apply to it are left out), the price source and notes, so two files can be compared later.

On the phone app the file opens in your phone's browser, which saves it to Downloads; the link it uses works for five minutes. In the desktop app it goes to your Downloads folder.

### Intraday backtests

![Intraday backtest of an opening range breakout](img/11-backtest-intraday.png)

Choose a 1, 2, 3, 4, 5, 15, 30-minute or 1-hour candle. With **Trade type: Intraday** (the default on these candles) the backtest trades the way an intraday algo does:

- Buys only between **Start buying at** and **Stop buying at** (your Settings trade window, 09:30 to 15:00 by default, when left empty).
- Sells everything at the **Sell everything at** time. Nothing is held overnight, and neither is a buy signal: with your own **Buy when / Sell when** rules, a signal from an earlier day is bought only when today's candles meet the Buy rules again.
- Uses intraday (MIS) charges.

### Positional (swing) backtests

With **Trade type: Positional** the same minute or hourly candles decide the entries and exits, but the trade is held across days:

- No trading hours: it can buy on any candle, and nothing is sold at a set time.
- It is held until the strategy's exit, the stoploss, the target or the holding limit closes it.
- **Gaps.** A stoploss or target the price jumps past overnight sells at the next day's open price, not at its level: a stoploss at 95 when the stock opens at 90 sells at 90. This is the real cost of holding overnight, and the result includes it.
- Delivery (CNC) charges: STT on both sides, stamp duty and the DP charge on the sell. A trade bought and sold the same day is charged at intraday rates, as the exchange treats it.
- **Advanced → Sell after holding this many trading days** sells at the open of that trading day after the buy.

Day candles are always positional: the trade-type choice is fixed and there are no trading hours. Results saved or algos made before this choice keep working as before: intraday candles meant intraday, day candles positional.

**With Kite logged in**, every stock backtest, daily or intraday, uses Kite's candles. Kite keeps intraday candles of every size from early 2015, and the desk sets no limit of its own: it asks for them in pieces Kite accepts (60 days of 1-minute candles a request, 100 days of 3 and 5-minute, 200 of 15 and 30-minute, 400 of hourly), about three requests a second. A range that starts before 2015 is tested from where Kite's history starts, and the page says so. Years of 1-minute candles take a minute or two to download; a second run on the same dates (other stoploss or target) reuses them for 30 minutes.

Kite's prices are not always adjusted for splits and bonuses. When a day opens at a usual split or bonus ratio below the previous close (half for a 1:1 bonus, a tenth for a ten-for-one split), the desk checks the free feed's adjusted prices for that day: no fall there means a corporate action, and earlier prices are divided by the ratio so the gap does not fire a stoploss. The page lists each one it adjusted.

**Without Kite**, the free feed (Yahoo) keeps only 7 days of 1, 3 and 4-minute candles, 60 days of 2, 5, 15 and 30-minute, and 2 years of hourly.

**Prices from** (a tile above the results) names the source and the dates the candles cover. When they cover less than the dates you chose, or Kite could not serve them, **Can you trust this result?** says so first: the figures are for the shorter period only.

**Stoploss and target that never fired.** If you set a stoploss or target and no trade reached it, the trust box says so, with the deepest fall and highest rise any trade had from its entry. The trade list shows both for each trade (**Lowest / highest**, in % of the entry price). An intraday trade that never moved 3% cannot hit a 15% stoploss, so the results are the same as with none. Re-entry happens only after a stoploss, so it changes nothing either until the stoploss fires. Re-entries are marked "(re-entry)" in the trade list.

### Buy today, sell tomorrow (BTST / STBT)

Enter at a time you choose and exit at a time you choose on the **next trading day** (weekends and exchange holidays are skipped).

| What | Where | Buy today, sell tomorrow | Sell today, buy tomorrow |
|---|---|---|---|
| Stock (delivery, CNC) | Backtest → Stocks, Algos → Stocks: strategy **Buy today, sell tomorrow (BTST / STBT)** | Yes | No: a stock sold in the cash market cannot be held short overnight. Use its future. |
| Index or stock future | Backtest → Futures (same strategy, **Trade** chooses the side); Algos → Options & Futures → Futures, **When to trade: Enter today, exit tomorrow** | Buy today, sell tomorrow | Sell today, buy tomorrow |
| Option strategy (iron condor, iron butterfly, straddle, strangle, spreads, your own legs) | Backtest → Option strategy and Algos → Options & Futures, **When to trade: Enter today, exit tomorrow** | The strategy's own legs: a long straddle buys, a short straddle or iron condor sells | |

- **Enter at / Exit next day at**: the stock strategy offers every 5 minutes from 09:15 to 15:25; the F&O algo takes any time, with entries until 15:25. Candles must be intraday (5 minutes is usual) and the trade type Positional.
- **Enter: Every day, Only on an up day, Only on a down day** (stocks and futures backtests): compares the price at the entry time with the previous day's close; **Advanced → Day's move at least (%)** sets how big the move must be. The F&O algo has no such filter yet.
- An exit time later than the entry time (buy 10:00, sell 14:00 next day) trades every other day: no new entry while the last one is still open.
- The F&O algo never uses a contract that expires on the entry day: on expiry day it takes the next expiry (the next month's future).
- A stoploss or target the next morning closes that trade only; that day's new entry still happens.
- If the desk was off at the exit time, it closes the trade as soon as it runs again.
- **Settings → Trading rules → Trade hours** (default 09:30-15:00) applies when it is enforced: a 15:15 entry is then held back. The algo shows a note when you create it. Widen the window, turn it off, or choose an entry time inside it.
- Option strategies in the backtest use modelled premiums (India VIX), and real ones only where the live chain recorder saved them. A stock's options and futures need the F&O list refreshed from Kite (F&O tab).

### AI scan: find a winning strategy across an index

**Backtest → What to test → AI scan.** Pick an index (Nifty 50, Nifty 100…), the dates, the capital and how wide to search, then **Run AI scan**. The desk backtests every built-in day-candle strategy on every stock of the index, over a small range of each strategy's settings, with delivery charges (brokerage, STT, stamp duty, exchange and SEBI fees, GST, DP charges) and slippage. The manual backtest is unchanged.

How it avoids picking a lucky winner:

- **Two parts of the period.** Settings are chosen on the earlier part (in-sample, 70% by default). Strategies are ranked only on the later part, which the choice never saw ("unseen").
- **One strategy across all stocks.** Each strategy runs as one portfolio: the same settings on every stock, the capital split equally. A strategy that works on many stocks is worth more than a separate best fit for each stock (the **Each stock** table shows why).
- **Luck test.** The winner's Sharpe ratio is corrected for how many strategies were compared (deflated Sharpe ratio). It must reach 95%.
- **Neighbouring settings.** If most settings next to the chosen ones lost money on unseen data, the result is marked **Fragile**.
- **Enough trades.** Fewer than 30 unseen trades across all stocks is **Too few trades**.
- **Stoploss and target** levels (5% and 10% stoploss, 20% target) are tried on the three best strategies, chosen in-sample as well.

Verdicts: **Beats buy and hold**, **Works** (passed, but holding the same stocks did better), **Could be luck**, **Fragile**, **Below a fixed deposit**, **Too few trades**, **Loses money**. If nothing passes, the page says so: then buying and holding was better, and the ranking is research, not a strategy to trade.

**Download Excel** gives a colour-coded workbook: the ranking (Summary), the method and caveats (Read me), each stock, the stoploss and target trials, every backtest run, and stocks left out. The explanation is written from the numbers by fixed rules; no AI model invents figures.

Notes: day candles only (intraday across 50+ stocks would hit the broker's history limits, three requests a second on Kite). Prices come from your broker when it is signed in, else Yahoo, and are saved, so a second scan of the same dates loads faster. A Nifty 50 scan at the Standard search is about 12,000 backtests and takes a few minutes; it runs in the background and **Stop** keeps what was tested so far. Today's index members are the stocks that did well enough to be in it, so every past result is flattered (survivorship). Set `DESK_SCAN_WORKERS` to change how many processor cores it uses (default: all but one, at most 4).

### Strategy optimizer: test 1,000 variations

Backtest → **What to test** → **Strategy optimizer**. It takes one strategy, changes it in many ways, and tells you which changes, if any, held up. It works on stocks and index futures. Options are not covered yet.

![Strategy optimizer: the best variations failed on the locked months (made-up prices)](img/46-strategy-optimizer.png)

1. **Strategy to improve.** Choose a built-in or saved strategy, or the example **9 EMA crosses VWAP**. Choose the stock or index, candle size, dates, and the stoploss and target you use now. Your strategy as it is gets tested too, so you can compare.
2. **Settings to change.** Tick what may change; **Edit the ranges** sets From, To and Step. For the example: EMA length, candle size, stoploss, **Risk:reward** (1:2 on a 0.5% stoploss sells at +1%), a fixed target, no target, and the last time for a new trade.
3. **Filters to try adding.** One more condition before a trade is taken, such as *Above 200 EMA* or *Volume above average*. Each is tried with and without, at most 2 at a time. The strategy's own rules always stay.
4. Choose **300**, **1,000** or **3,000** variations and press **Start testing**. You can leave the page. **Stop and show results so far** ends it early.

**How a winner is chosen.** With a thousand tries, some variation always looks good by luck. So the dates are split:

- **Choosing part** (the first 70%): all variations are compared here. One needs at least 30 trades, a profit after charges, and similar settings that also made money.
- **Locked part** (the last 30%): only the best 5 are tested here, once. **Passed** means it made money there too, without a much deeper fall. Judge a variation by this column.
- **Other stocks** shows on how many others the same variation made money.
- **Chance that the best pick is luck**: above 50%, do not trust the winner, even if it passed.

**Nothing held up** is a common and useful answer. The page says why, and what to try. More variations do not mean a better winner: 3,000 tries find more lucky ones than 300.

Good to know:

- **Each run on the same stock and dates makes a pass worth less**, because you have seen those months. The page counts the runs and warns from the second one.
- **Create paper algo** is on each variation that passed. The algo is made on paper and stopped; you start it. Index futures algos read day candles, so a futures variation on smaller candles is saved as a strategy instead.
- **Enough history matters.** Without a broker login, small candles go back only about 60 days, which is too short. It needs 90 trading days, and a year or more to mean much.
- **VWAP and volume need candles with volume.** An index has none, so those strategies run on index futures only for the life of the current contract.
- It does not run while the market is open and an algo is live, so it cannot slow an order down.
- **Download in Excel** has every variation tested. The last 20 runs are kept.
- Do not need it? Switch it off in Settings → **Features**.

### Optimise a strategy (walk-forward)

**Backtest → What to test → Find the best settings.** Finds settings for a strategy without fooling yourself.

![Walk-forward optimiser](img/30-optimiser.png)

1. Enter symbol, dates, candle and strategy. For each setting give a **from / to / step** range (for example fast average 5 to 30 step 5). The count under the form shows how many combinations; the limit is 400.
2. **Choose by**: Sharpe, CAGR, total return, Calmar (CAGR ÷ drawdown) or profit factor.
3. **Windows** (folds), **In-sample share %** and **Minimum trades** (settings that trade less are ignored).
4. **Run optimiser.** It runs in the background; long ranges take a minute or two.

How to read it:

- **Walk-forward** is the honest result. The period is cut into windows; in each the best setting is chosen on the first part (in-sample) and then traded on the next part, which it has not seen. Only those unseen parts are stitched into the walk-forward line and tiles.
- **Efficiency** = unseen CAGR ÷ in-sample CAGR. Under about 50%, the "best" settings were fitted to noise.
- **Settings stable?** Whether the windows kept choosing similar settings. If every window picks something different, no setting is really better.
- **In-sample grid**: every combination on all the data, best first. It flatters; do not trade its top row just because it is top.
- **Is the best setting luck?** A score from 0% to 100%. The period is cut into 10 pieces; many times over, the best setting is picked on half of them and checked on the other half. The score is how often that pick then landed in the bottom half. Under 20% is good. Over 50% means the winner is mostly luck: do not trust it, whatever its return.
- **Every setting at a glance**: a coloured map of every combination of two settings (green better, red worse; the best has a dark border). A winner in a broad green area is believable. A lone green square among red ones is usually luck. A dash means the setting was impossible (for example a fast average longer than the slow one) or traded too little.

![Is the best setting luck?](img/31-optimiser-luck.png)

### Pair trading: two stocks that move together

**Backtest → What to test → Pair trading.** Some stocks usually move together, like two large private banks. When the gap between them becomes unusually wide, the test buys the cheaper one and sells the dearer one, equal money in each, and closes when the gap is back to normal.

![Pair trading](img/32-pair-trading.png)

1. Pick an **Example pair** or type **Stock A** and **Stock B**, the dates and the capital.
2. **Run pair test.**

Advanced settings, in plain words:

| Setting | Meaning |
|---|---|
| **Look back (days)** | How many past days decide what "normal" is. 60 by default. |
| **Open when the gap is** | How unusual the gap must be to trade, in multiples of its usual size (a z-score). 2 means about the widest 5% of days. |
| **Close when it is back to** | The gap at which the trade is closed. 0.5 by default. |
| **Stoploss gap** | Close if the gap keeps widening to this size. 0 turns it off. |
| **Close after (days)** | Close a trade that has not worked after this many days. 0 turns it off. |
| **Costs per trade, each stock** | Brokerage, taxes and slippage, charged on both stocks at entry and at exit. |

How to read it:

- **Move together** is the correlation of the two stocks' daily moves (1 = always together). Pairs work best above about 0.7.
- **Gap closes in** is how long the gap usually takes to halve. If it "does not", it is not a pair.
- **Right now** says whether the rule would trade today, and which way.
- **The gap** chart shows the z-score with the opening levels as dotted lines.

Decisions use each day's closing prices and are traded at the next day's open, so the test never uses a price it could not have had.

**In India:** a share you sell must be bought back the same day. To hold a pair overnight you need the stock futures of both, so choose two F&O stocks and size by lots. This test uses share prices and ignores lot sizes and the cost of rolling futures each month.

### Test a stock-picking signal across an index

**Backtest → What to test → Test a stock-picking signal.** Does "buy the stocks with the best 6-month return" really work on Nifty 500? This test answers that kind of question.

![Signal test](img/33-signal-test.png)

1. Choose the **Index** (Nifty 500 by default), the **Signal**, the dates and how long to **Hold** (1 week to 3 months).
2. **Run signal test.** Nifty 500 loads 500 price histories the first time (a few minutes through your broker, which limits history requests); they are saved, so the next test is quick. **Stop** tests on what has loaded so far.

Signals: 12-month momentum (leaving out the last month), 6- and 3-month momentum, last week's losers, near the 52-week high, low volatility, above the 200-day average, and low RSI.

How it works: every holding period, all stocks are ranked by the signal using only prices up to that day, and we look at what each did over the next period.

| Result | Meaning |
|---|---|
| **Verdict** | *Works*, *Weak*, *Does not work* or *Works in reverse* (the stocks ranked first did worse). |
| **Rank match** | How well the ranking matched what happened next: −1 exactly backwards, 0 no link, +1 perfect. A steady 0.03 or more is already useful. |
| **Right more often than not?** | Share of dates on which the ranking pointed the right way. |
| **Steadiness** | Above 2, the result is unlikely to be chance. |
| **Groups** | The stocks split into 5 groups by signal, with each group's next return per year. A working signal climbs from the lowest group to the highest. |
| **Top group against all stocks** | ₹1 in the top group, rebalanced each period with costs, against ₹1 spread over every stock. |
| **Ranked first today** | The stocks the signal picks on the latest date. |

**Caution:** the stock list is today's index. Stocks that dropped out of the index in the past (often after falling) are missing, which makes every signal look a little better than it was. See *What a backtest leaves out*.

### Options buying backtest (simulated)

**Backtest → What to test → Buy index options.** Buys index options on a strategy's signals: calls when it says buy, puts when it says sell, or both.

![Options backtest](img/31-options-backtest.png)

Settings: index, dates, candle, signal strategy, **Buy** (calls / puts / both), **Strike** (ITM 1, ATM, OTM 1 or 2), lots, minimum days to expiry (rolls to the next expiry if closer), expiry weekday, stoploss and target as % of premium, **Maximum loss (₹)** and **Target profit (₹)** for the position (with the charges paid so far, as an F&O algo counts them), **Volatility × VIX**, slippage and capital.

The stoploss, target, maximum loss and target profit are checked on the premium inside each candle (from the index's open, low and high), as the algo watches the live price: they fill at their level, or at the open when the candle opens past it (a gap, or a night's time decay). When one candle reaches both, the stoploss is taken. Profit steps and adds are checked at the candle's close.

**It is simulated, not replayed.** Kite keeps no candles for expired option contracts, so each premium is priced with Black-Scholes from the index level and India VIX (× your multiplier), with time decay to expiry. Real premiums differ: skew (OTM puts are dearer), sudden IV crush after events, wide spreads in far strikes. Positions left at expiry settle at intrinsic value. Entries the capital cannot afford are skipped and counted in the note. Use it to compare ideas, not to forecast profit. For real premiums, paper trade from the option chain.

### Previous Day Breakout (NIFTY, option buying)

**Backtest → What to test → Previous Day Breakout**, and the same rules live in **Pro Scalper → Strategy → Previous Day Breakout**.

On the 5-minute NIFTY chart it takes yesterday's high and low from the candle bodies. One trade a day:

- **Breakout**: two candles close above yesterday's high (buy a CE) or below its low (buy a PE), the second a good candle. One very big candle (body of 50 points or more) is enough.
- **Gap fill**: the day opens outside yesterday's levels and, before 11:00, a good candle closes beyond the first candle's body towards yesterday's close, with at least 30 points still to go.
- **Trap** (off by default): the index breaks a level and a good candle closes back inside within 3 candles; buy the other way. On its own it lost money over 2017 to 2026.

A good candle to buy a CE is green with almost no top wick; for a PE, red with almost no bottom wick. Stoploss past the last three candles' swing plus 15% (15 to 50 NIFTY points), target 2× the stoploss, both on the index. No new setups after 14:30.

**Strike by days left to the weekly expiry**: expiry day 150 ITM, 1 day before 100 ITM, 2 days before ATM (ITM side), 3 days before ATM (OTM side), 4 or more days before 100 OTM. Change any row on the backtest form or under **Advanced…** in Pro Scalper.

**In Pro Scalper** the levels, the setup's stoploss and target are drawn on the chart, and a **Setup ready** card names the contract, its premium and the lots. **When a setup appears**: *Only show*, *Ask me* (you press Buy or Skip), or *Place by itself* (paper only, and only while paper is armed). Buy is refused if the index is already past the stoploss or target.

The backtest is simulated the same way as the options buying backtest (Black-Scholes on India VIX, slippage and full charges). It also shows results by year, by strike row and by setup. Positive NIFTY points with a negative P&L mean time decay and costs ate the move.

### EMA Retest (NIFTY or BANKNIFTY, option buying)

**Backtest → What to test → EMA Retest**, and the same rules live in **Pro Scalper → Strategy → EMA Retest**.

On 5-minute candles with the 20 EMA (both can be changed under Advanced):

- **Buy (a CE)**: a candle opens below the EMA and closes above it. Within the next 2 candles one is red but still closes above the EMA. Buy when a later candle breaks that red candle's high.
- **Sell (a PE)** is the mirror image: a candle opens above the EMA and closes below it, a green candle within 2 candles still closes below, and you buy the PE when its low breaks.
- A close beyond the EMA before the entry cancels the setup. No new setup or entry from 13:30; one trade a day (Advanced: up to 10, one at a time).
- **Stoploss**: a 5-minute *close* beyond the EMA. The trade is sold at that close, so a fast fall inside a candle could cost more than planned: an **emergency stoploss** sits 2× the planned risk away. Advanced offers a fixed stoploss at the EMA's price at entry, or at the red (green) candle's low (high).
- **Target**: 3× the planned risk, measured from the entry to the EMA as it was at entry.

Where the videos were unclear: the risk is measured to the EMA at entry, a waiting entry stays valid until 13:30 or until a close beyond the EMA, and a candle that only touches the EMA without closing beyond it changes nothing.

**In Pro Scalper** the EMA, the entry level and the setup's stoploss and target are drawn on the chart (switch the chart to the strategy's candle size). The card says what it is waiting for. Once the index breaks the entry level an **Entry reached** card names the contract (ATM, or 1 to 2 strikes in or out of the money), its premium and the lots. **When the entry is reached**: *Only show*, *Ask me* (you press Buy or Skip; a Telegram alert is sent too), or *Place by itself* (paper only, and only while paper is armed). The close beyond the EMA is checked every 20 seconds on finished candles, for paper and live trades; Pro Scalper holds the emergency stoploss and the target on the index.

The backtest trades the index itself (points before costs: does the rule have an edge?) or the options (Black-Scholes on India VIX, slippage and full charges; NIFTY's weekly expiry, BANKNIFTY's monthly). It shows results by year, by Buy or Sell and by how the trades ended.

### Index futures backtest

**Backtest → What to test → Index futures.** Trades index futures in lots on any strategy's signals.

![Index futures backtest](img/39-futures-backtest.png)

- **Direction**: *Buy only*; *Sell only* (sell while the strategy is out, buy back when it says buy); *Buy and sell* (always in: bought on the signal, sold otherwise). Nothing is shorted before the strategy's first signal.
- **Lots**, **Margin %** (SPAN + exposure for index futures is about 11-14% of the contract value; an entry the equity cannot margin is skipped and counted), **Stoploss / Target %** of the futures price (checked against each candle's high and low; if both are inside one candle the stop is assumed first), **Maximum loss (₹)** and **Target profit (₹)** for the whole position (with the charges paid so far, roll costs included, as an F&O algo counts them; checked the same way, and the stoploss reached first wins), **Slippage %**, **Cost of carry % a year**.
- **Prices.** With Kite logged in, day candles are Kite's continuous futures. At every monthly expiry the series jumps to the next contract. That jump is not profit, so the desk takes out an estimate of the basis (cost of carry × days to the next expiry) and charges a round trip as if you rolled. Intraday runs use the live contract's own candles when they reach back far enough, otherwise the index as a proxy. Without Kite the index from Yahoo stands in, and the note says so.
- **Charges**: Zerodha futures schedule (0.03% or ₹20 brokerage, 0.05% STT on sells from 1 April 2026 (0.02% before), exchange fees, stamp duty, GST).
- Returns are on your capital. Futures are leveraged: one NIFTY lot controls about ₹16 lakh, so a 1% move is about ₹16,000. Buy & hold is the index without leverage.
- Monthly expiry is the last Thursday until August 2025 and the last Tuesday from September 2025 (NSE), moved earlier for holidays you have listed.

### EMA swing with trailing stoploss (index futures)

**Backtest → What to test → Index futures → Strategy that decides → EMA swing with trailing stoploss.** It picks 15-minute candles, positional, buy and sell for you. The strategy is offered only for index futures.

- **Buy** at the open after the first candle where all of this is true: EMA 8 above EMA 9, 9 above 20, 20 above 21, the close above EMA 200, and RSI above 60. **Sell short** on the exact opposite, with RSI below 40.
- **Stoploss**: the Bollinger band of the signal candle (EMA 21, one standard deviation). It is fixed at entry and closes the trade when the price touches it.
- **Target**: 6 times the distance to the stoploss.
- **Trailing stoploss**: when a candle closes with EMA 8 on the other side of EMA 20, the trade closes at the next open. It is not checked inside a candle.
- One trade at a time. A new trade needs a new signal candle. If the next open is already past the stoploss or the target, the signal is skipped and counted.
- **Settings**: target, the two RSI levels, trailing stoploss on or off. The EMA and band lengths are under **Advanced strategy settings**. The strategy has its own exits, so the stoploss %, target %, profit steps and adds of the form are hidden.

**What the backtest uses.** The index's own candles, not the future's: the signals and levels are index prices. The cost of moving to the next month's contract is not included. From 3 August to 4 December 2026 NSE stopped normal trading at 15:15, so the 15:15 candle of those days is left out.

**What to expect.** On NIFTY from April 2017 to December 2026, one lot, after today's charges, about 6 in 10 trades lost and a few long trends made the profit. The result depends on the price you get: ₹10.3 lakh with 0.004% slippage a trade side, ₹5.7 lakh with 0.02%. In 2026 alone it made about ₹26,000 with 0.004% and lost about ₹45,000 with 0.02%. Test it with a slippage you believe before you rely on it.

**As an algo**: **Create algo** under the result, or **Algos → Options & Futures → Trade: Futures → On a signal**.

- Paper mode only for now.
- It reads the index's candles each time one closes, and watches the stoploss and target on the live index price. The card shows both levels.
- It holds overnight. At the exit time on expiry day it moves to the next month's contract and keeps the same stoploss and target.
- **Maximum loss** works as well and starts at 0 (none), so the algo follows the strategy alone, as the backtest does.
- **Settings → Trading rules → Trade hours** (09:30-15:00 unless changed) also holds its entries. A signal outside the window is missed, not delayed. To follow the backtest, widen the window to 09:15-15:30.

### Option strategies: straddles, condors, spreads, hedges

**Backtest → What to test → Option strategy.** 34 multi-leg index option strategies. For each one you can do two things:

- **Payoff now**: work the strategy out on today's market (strikes, premiums, profit and loss at expiry, breakevens, chance of profit, Greeks, margin) before you trade it.
- **Run**: backtest it on the index's real candles, with real option prices where the desk has them ([Real option prices](#real-option-prices-nse-history)) and modelled ones elsewhere.

![Option strategies backtest](img/40-option-strategies.png)

#### The setup page

The same page sets up a backtest and an F&O algo, with the same settings. From the top:

- **Open saved setup**, **Export setup** and, on the algo page, **Backtest this setup**. **Save** (bottom bar) keeps the page under its name; **Save as new** keeps a copy. A setup saved on one page opens on the other. An export is a file you can open on another desk.
- **Market**: index options, F&O stocks, gold and silver, crypto. Backtests cover index options only, because there are no past option prices for the others here.
- **Rules have a switch.** Off means the rule is not used. Switched on, it starts with an example value: change it.
- **Your strategy in words** rewrites itself with every change. Read it before you run or create anything.
- The bar at the bottom has **Payoff now**, **Save**, **Compare**, **Create algo** and **Run backtest** (on the algo page: **Preview entry now**, **Save setup** and **Create F&O algo**).

#### Step by step

1. **Start from**: pick a strategy. The list is grouped as *Neutral: sell premium*, *Big move either way: buy premium*, *Bullish*, *Bearish* and *Your own* (build every leg yourself, see [Your own legs](#your-own-legs-and-strikes)). The line under it says what it does and shows the **Markets** badges.
2. **Index**: NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, NIFTYNXT50, SENSEX, BANKEX or SENSEX50.
3. **Expiry**: *Weekly* only for NIFTY (Tuesday) and SENSEX (Thursday). Every other index has had only monthly options since November 2024. Choose *Monthly* for them. **Which expiry**: *This week* (or *This month*) trades the nearest expiry, *Next week* the one after it, up to 3 ahead. The backtest picks it afresh on every entry, and Payoff now uses that expiry's premiums from Kite.
4. **Strikes**. Every strike is counted in strikes from the at-the-money (ATM) strike, the strike nearest the index:
   - **Strikes away from ATM (sold legs) (k)**: how far the sold legs of a strangle, condor, guts, jade lizard, diagonal or collar sit from ATM.
   - **Hedge strikes further out (bought legs) (w)**: how far the hedge legs sit beyond them, or the gap between the legs of a spread, butterfly or ratio spread.
   - One strike is 50 points on NIFTY and FINNIFTY, 25 on MIDCPNIFTY, and 100 on BANKNIFTY, NIFTYNXT50, SENSEX and BANKEX. SENSEX50 uses the gap between the strikes in Kite's contract list. So on NIFTY, k = 2 and w = 4 put the sold legs 100 points out and the wings 200 points beyond them.
   - A box the strategy does not use is hidden.
5. **Lots**: the quantity is lots × the exchange lot size (from Kite's contract list, or NIFTY 65, BANKNIFTY 30, FINNIFTY 60, MIDCPNIFTY 120, NIFTYNXT50 25, SENSEX 20, BANKEX 30; SENSEX50 only from Kite's list). A "2×" leg trades twice the lots.
6. **Legs**: the strategy's legs, each with its strike. Change any of them (below).
7. Press **Payoff now** to see it on today's market, or **Run backtest** to backtest it. Margin %, Volatility × VIX, put skew and slippage are under **Advanced settings**; your own Spot, IV and days to expiry for Payoff now are under **Advanced: Payoff now on your own market levels**.

#### Your own legs and strikes

**Legs** shows a card for every leg of the chosen strategy: **Buy or Sell**, **Call, Put or Futures**, **Lots**, **Expiry**, **Choose strike by** and **Strike**; **Copy** adds another like it. **Expiry** is *Chosen expiry* (from **Which expiry** above), *The expiry after* it, for calendars and diagonals, or an expiry by itself ([Each leg's expiry](#each-legs-expiry)). When every option leg is on *The expiry after*, the whole position is on that one expiry and is held to it, the same as picking the next one in **Which expiry**. Change any strike, add a leg with **Add leg**, or remove one. The name then reads, for example, *Iron condor (your strikes)*, and **Reset to the strategy's legs** puts the preset back. Pick **Your own strategy (build the legs)** to start from nothing (up to 8 legs).

A strike is counted from the at-the-money strike **when the trade opens**: ATM+2 is two strikes above, ATM−3 three below. The price in brackets is that strike today (from Kite, else the last close). A backtest opens a fresh position on every entry over months or years while the index moves thousands of points, so a fixed price such as 24,000 CE would be deep in or far out of the money on most entries and the result would mean nothing. ATM+2 is the same trade every time. On **Payoff now** the strikes are today's, so ATM+2 is the exact contract you would trade now.

Signal mode needs a bullish or bearish preset: your own legs started from a spread, protective put or covered call can run on a signal, a strategy built from nothing runs intraday or positional. **Run this as an algo** after the backtest carries your legs into the algo.

#### Each leg's own times and stoploss

Press **Leg settings** on a leg to give that leg its own:

- **Entry time** and **Exit time**: for intraday only. The leg is bought or sold at its own entry time, at the strike that is ATM+n **at that time**, and closed at its own exit time while the other legs stay. Example: sell the ATM call at 10:00 and buy it back at 13:00, while the put runs 09:20 to 15:15. A leg's own times replace the strategy's for that leg, earlier or later, inside market hours (09:15-15:29). The position opens at the first leg's entry time and ends at the last leg's exit time; the strategy's **Entry time** and **Exit time** apply only to legs left blank, so when every leg has its own times they are not used. A bought leg that enters after, or leaves before, a sale of its type is allowed, with a warning in the backtest result and in **Preview entry now**: for that time the sale is uncovered and needs far more margin. Live, such an algo starts only with **Allow naked F&O shorts** on in Settings. Live entries also follow **Settings → Trading rules → Trade hours** (09:30-15:00 unless you change it): a leg due at 09:21 waits until the window opens. **Preview entry now** warns about such a time; widen the window or turn it off if you want the 09:21 entry.
- **Stoploss**, **Target** and **Trailing stoploss** (each move of X moves the stoploss Y), in **₹ on the option price** or **% of the entry price**. Example: sold at ₹120 with a ₹30 stoploss, the leg is bought back at ₹150; with a trail of ₹10 by ₹5, at ₹100 (₹20 lower) the stoploss is ₹140. These work in every mode.
- **Re-enter after stoploss** and **Re-enter after target**: up to 5 times, when the premium comes back to the entry premium, straight away at a new strike, or straight away at the same strike, after the minutes you set.
- **Enter on a range breakout** (intraday): the leg watches the high and low of its own option price, or of the index, from its entry time until the time you set, and enters when the price then goes above the high or below the low.
- **Enter only after a price move** (intraday): the leg enters once its premium has risen or fallen by a % or ₹ from what it was at the entry time. A leg waits for a breakout or a move, not both.
- **Choose strike by premium** (on the leg's card): **Premium nearest to**, **at least** or **at most** ₹. *At least ₹50* takes the strike furthest from the money that still costs ₹50 or more; *at most ₹50* the closest to the money that costs ₹50 or less. For **nearest**, the leg takes the strike whose price is closest to the ₹ you type, searching from the at-the-money strike outwards (calls above it, puts below it, up to 40 strikes), in place of the strike chosen in the row. Example: *Sell 1 Put priced nearest ₹50, Buy 2 Puts priced nearest ₹25* on the expiry after. On a tie the strike further out is taken. The algo reads live prices; the backtest prices each strike the way it prices the legs (real prices where it has them, else the model). Works in every mode.
- **Enter only if its price is at least ₹ … and at most ₹ …**: the entry waits while this leg's price is outside the range, and is tried again until the entry window ends (the algo checks the ask for a buy, the bid for a sale). A leg with its own later entry time waits for its range until its own exit time. Fill one box or both. The backtest's notes say on how many days a leg's price held an entry back.

A setting that is off follows the strategy's times and the **Rules shared by legs**. A leg with its own stoploss uses only its own rules, whatever **Apply to** says; only **Move stoploss to entry price** stays a shared rule. When a bought leg's own rule is hit while it covers a sold leg, **When a bought leg's own rule is hit** decides what happens, as for the shared rules. The leg's settings show in the strategy's name line, for example *Sell ATM CE [10:00-13:00; stoploss ₹30]*, and carry over to an algo made from the backtest.

#### How the legs work together

- **ATM strike taken from**: the index, or its future. The future usually sits above the index, so the strikes move up with it.
- **When one leg closes**: a leg's own or shared stoploss or target closes **Only that leg** or **Every leg**. With *Only that leg*, **Move the other legs' stoploss to their entry price** protects what is left: on all other legs, or only on those that already have a stoploss. A bought leg that still covers a sold leg keeps its own rules.
- **Enter only after the combined premium moves** (intraday): the whole strategy waits until the premium of its legs together has risen or fallen by a % or ₹ from the entry time.
- **Enter the whole position again** (intraday): after the whole position's own stoploss or target, up to 5 times, at new strikes, the same strikes, or as the opposite position (every buy a sell and every sell a buy), after the minutes you set. A profit lock, or one leg closing every leg, does not start it. The opposite of a hedged position is itself hedged; the opposite of a bought straddle is a sold one with unlimited risk.
- **No re-entry after** (intraday): no leg and no position is entered again from this time.

Every entry, first or again, pays slippage, taxes and brokerage. In a backtest the re-entries are counted in the result under **Entered again**.

#### Each leg's expiry

The **Expiry** box of a leg is **Chosen expiry** (the strategy's own expiry choice), **The expiry after** (the one listed after it), or an expiry by itself: **Nearest weekly**, **Next weekly**, **Third weekly**, **Fourth weekly**, **Nearest monthly**, **Next monthly**, **Third monthly**. These roll on by themselves, so the algo never needs a new date: on 17 Dec, next monthly is January's monthly expiry; once January's is the nearest monthly, it is February's. A calendar such as *sell next weekly, buy next monthly* is one strategy. The position is closed by its earliest leg's expiry (on that expiry day at the exit time, or **Exit days before expiry** earlier); the later legs are sold then too. Weekly choices are for NIFTY and SENSEX only.

#### India VIX and premium conditions

- **India VIX is from … to …**: enter only while India VIX is inside the range (for example 11 to 19). The algo keeps checking until its last entry time and enters once VIX is inside.
- **Close every leg when India VIX goes below … or above …**: for example below 10 or above 20. Every leg is closed, nothing opens again that day, and the next entry waits until VIX is back inside the entry range. Keep these levels outside the entry range so a VIX sitting at 19-20 does not open and close the trade again and again.
- **ATM Call + Put premium of [expiry] is from ₹ … to ₹ …**: enter only while the at-the-money call plus put of that expiry (next monthly by default) costs that much. The premium is **per unit**, as the option chain shows it (₹950 means the ATM call and put add up to 950), not per lot.

Every filled condition must hold to enter. In the backtest India VIX is the day's close: an entry reads the previous session's close and the close-all levels are checked on the day's close, so it reacts later than the live algo, which reads VIX as it trades. The backtest's notes say how many days each rule held an entry back.

#### Lock profit

Under **Exit rules for the whole position**, **Lock profit** keeps part of a good day: reach ₹2,000 profit, lock ₹750, and the whole position closes if its profit falls back to ₹750. Add **Then for every ₹ more … lock ₹ more** to raise it as the profit grows: every ₹500 more, lock ₹250 more, so at a best of ₹3,000 it closes at ₹1,250. The profit is after charges, the same in the backtest (checked at each candle's close, so a fast fall inside a candle can close below the lock) and in the algo (checked on every price update). Once it closes, legs waiting for a later entry time are not opened that day.

**Counts: Each leg time slot on its own** is for strategies with sessions, such as a hedge bought for the whole day, a straddle sold 09:22-10:30 and another sold from 13:35. Legs with the same own times (Leg settings) form a slot. Each slot counts its own profit after charges, from ₹0, with its own lock, and only its legs close when it falls to the lock: the morning straddle's lock does not stop the afternoon one. The hedges are left out of the lock: bought legs with no own times, and a slot made only of bought legs (for example hedges bought 09:21-15:10 to be out before the close). They stay open until their own exit time, or the strategy's. A hedge given its own times that leaves before a sell of its type is warned about, as above.

#### Payoff now

![Payoff of an iron condor](img/43-option-payoff.png)

Leave **Spot**, **IV %** and **Days to expiry** empty to use the latest index price (Kite, or the last close), India VIX × the *Volatility × VIX* factor, and the expiry chosen in **Which expiry**. Type them in to test "what if": the index 2% higher, IV at 20%, two days left. Calendars and diagonals also show **Days to far expiry**.

The model prices every leg with Black-Scholes at one volatility. For figures on real prices, open **Option chain**, copy each leg's LTP into the **Premium** boxes in the Legs table and press **Recalculate with these premiums**. Spot, IV and days stay as they were.

| Figure | Meaning |
|---|---|
| **Net credit / Net debit** | Premium received (credit) or paid (debit) for the whole position, and per unit. |
| **Max profit / Max loss** | The best and worst result at the near expiry, in rupees. **Unlimited** means it keeps growing as the index moves further. A fall stops at zero, so a loss on the downside is always a number, though it can be very large. |
| **Percentages** | P&L, Max profit, Max loss and the IV-test worst case are shown as a % of the **Est. margin** (for a position that only buys, that is the premium paid). Not of the net credit or debit, which for a hedged position can be a few rupees and give figures like 4,000%. |
| **Max profit … if NIFTY falls to 0** | With more options bought than sold (a ratio or back spread), the profit keeps growing as the index falls, until it reaches zero. The figure is real but not a level the index will reach, so it is marked **if … falls to 0** (or **only if … rises far**). |
| **Risk : reward** | The best result the index can plausibly reach by the near expiry (3 standard deviations either side of spot at the ATM IV, at least ±3%) against the max loss. When Max profit needs an extreme move, the panel shows the range and the best result within it. |
| **Does max loss stay the same?** | **Yes**, when every leg expires on the same date (spreads, condors, straddles): at that expiry each leg is worth only its intrinsic value, so IV cannot change it; only adding, exiting or resizing legs does. **No**, when some legs expire later (calendars, diagonals, a weekly short against monthly longs): on the first expiry those later legs still hold time value, priced at **today's** IV, so the max loss moves with IV, spot and time, every time you look. The panel under the figures then says **Max loss moves with IV** and shows it with IV down (a crush) and up (a spike) by the points you pick (±2 to ±10), the worst of these, and the floor if the later legs lose all their time value. Plan on the worst figure, not the headline one: IV commonly drops 3-5 points after results, the Budget or an election. |
| **On the chart** | The index level of each figure is written on the chart: **Max profit** and **Max loss** with the index range where they happen (for example *23,900 to 24,100*, or *23,700 or lower*), each **Breakeven** (no profit, no loss) with its distance from spot, and **Spot** under the axis. A thick band on the line marks the range. **Unlimited** sides are labelled at the chart's edge instead of a number. |
| **Expected move** | The index range one standard deviation either side of spot by the near expiry, at the IV in the title: about a 68% chance the index finishes inside. Shaded purple on the chart. Breakevens inside the band are likely to be tested; a seller wants them outside it. |
| **Breakevens** | Index levels where the expiry P&L is zero, and how far they are from spot. |
| **Chance of profit** | The chance the index ends in a profit zone at the near expiry, at this IV (lognormal). It ignores skew and fat tails. A high chance of profit usually comes with a large maximum loss. |
| **Margin (estimate)** | Worked out the way the exchanges do. **SPAN**: the position's worst loss if the index moves up to 9.3% (stocks 14.2%) either way with volatility up or down, so a hedge cuts it. **Exposure**: 2% of the contract value of every sold index option (3% when over 10% out of the money, 2% more on its expiry day) and 3.5% for stocks; a hedge does **not** cut it. Plus the net premium paid. Example: a Nifty butterfly selling 2 lots at 25,280 blocks about ₹65,700 of exposure even though its loss is limited to a few thousand rupees. **Margin %** matters only when it is above the exchange's minimum. The broker's own figure decides. |
| **Delta** | Rupees gained (+) or lost (−) for a 1-point rise in the index. |
| **Theta** | Rupees earned (+) or lost (−) per calendar day if nothing else changes. |
| **Vega** | Rupees gained or lost for a 1-point rise in IV (14% to 15%). |
| **Gamma** | How much delta changes for a 1-point move. A large negative gamma means losses grow faster as the index moves. |

**The chart.** The blue line is the P&L at the near expiry, shaded green where it is a profit and red where it is a loss. The dashed orange line is the P&L **today** if the index jumped to that level now. The yellow line is spot, and the circles are the breakevens. Hover to read any level.

#### Run (backtest)

| Run | How it trades |
|---|---|
| **Intraday** | On the ticked weekdays, open at the **entry time** on 1, 2, 3, 4, 5, 15 or 30-minute candles and close at the **exit time** (or at expiry on expiry day). |
| **Positional** | Day candles: open on the ticked weekdays at the open, close **N trading days before expiry** (holidays in Settings left out, as the algo counts them) or settle at expiry (intrinsic value). **Exit on** another expiry (this week's, second weekly, this month's…) or a weekday closes at that day's close instead: see [Exit day of a positional strategy](#exit-day-of-a-positional-strategy). An entry that would have to leave the same day is not made. |
**Days to expiry at entry** (intraday, enter today exit tomorrow, positional): trading days left to the nearest expiry, holidays left out; **0** is expiry day and **7+** is 7 or more. All ticked means any day. It works together with the weekdays: both must allow the day. Example: a SENSEX "DTE 1-4" strategy ticks 1, 2, 3 and 4, so it never opens on expiry day, whether that was Friday (until 2024), Tuesday (January to August 2025) or Thursday (from September 2025). The F&O algo form has the same boxes, counted to the nearest listed expiry; when the contract list cannot be read, the algo does not open that day.

**Model prices.** Without stored real prices, every premium comes from Black-Scholes on India VIX, with the same volatility at entry and exit. Real option prices usually sit above the moves that follow, and that gap is what option selling earns, so the model shows short-option strategies (especially overnight) worse than real prices would. Use a model run to compare settings, not to forecast. SENSEX and BANKEX are always modelled: the stored real prices are NSE's.

| **On a strategy's signal** | For directional strategies only (spreads, back spreads, diagonals, protective put, covered call, collar, synthetics). Bullish ones open while the chosen strategy is long and bearish ones while it is out. Rolled at expiry. |

**Rules shared by legs** uses the [exit rules](#exit-rules-stoploss-target-trailing-re-entry) on each leg's premium. **Apply to** chooses *Sold legs*, *Bought legs* or *Every leg*.

- On a **sold leg** it works the other way round: the stoploss sits above the premium you sold at (a rising premium is your loss), and a falling premium is your profit. Example: sell at ₹100 with a 30% stoploss; the leg is bought back if its premium reaches ₹130. The other legs stay on (the common "straddle with stoploss").
- **Re-enter** sells that leg again, up to 5 times: when its premium comes back to the price it was first sold at, or straight away at the strike the entry rule picks then.
- A **bought leg** that covers a sold leg is never closed alone. If its exit rule fires while a sold leg is still open, the whole position is closed, so you are never left with an uncovered sold option.

**Exit rules for the whole position**: **Stoploss (₹)** and **Target (₹)** close every leg when the whole position's profit or loss (legs already closed plus open legs at the candle's close, before charges) reaches that many rupees; **Stoploss** and **Target, %** do the same as a % of the premium received (or paid), or, with **Stoploss and target % of** set to **Capital deployed**, as a % of the margin the entry blocks (worked out at the entry prices, plus any adds' margin; a target can then be above 100%). 0 is off; whichever is reached first closes the position. They are checked inside each candle, as the algo watches the live price: the open legs are priced along the index's move from the candle's open to its low and high, and the position closes at the prices where the profit or loss first reaches the level (at the open's prices when it opened past it). A target waits for the candle's close while a profit step is still to be taken. After a stoploss or target, a strategy-driven (signal) position opens again on the next candle at the earliest, as the algo waits for the next day. Run this as an algo carries all four over. **Put skew** raises the volatility of lower strikes (puts below the money are dearer in real markets; 0 = none). A calendar or diagonal sells its later-expiry leg back at the model price when the near expiry settles.

**Modelled premiums are a simulation.** Kite keeps no candles for expired options, so without stored history every premium is computed (Black-Scholes) from the index's real candles and India VIX. Real option sellers face things the model does not: volatility spikes and crush around events, skew, wide spreads in far strikes, and expiry-day gamma. Selling options wins often and loses big. The worst day matters more than the win rate, so look at **Max drawdown** first.

#### Real option prices (NSE history)

The backtest can use the prices options really traded at instead of modelled ones. Open **Real option prices (NSE history)** above the form.

**NSE history (day candles).** NSE publishes one price file a trading day (the F&O "bhavcopy") with every contract's open, high, low, close, settlement price, open interest and contracts traded. **Download from NSE** fetches them for the dates and indices you tick (NIFTY, BANKNIFTY, FINNIFTY by default; MIDCPNIFTY and NIFTYNXT50 too). It keeps index options within 15% of the index and up to 100 days to expiry, which is about 70 MB a year for the three default indices.

- About one file a second: 5 years is about 1,250 files and 40 minutes. You can keep using the desk meanwhile.
- Days already stored are skipped, so **Stop** and download again later to continue. Days that failed are tried again.
- A missing file on a past weekday is an exchange holiday. NSE refusing ("403") is an error, never stored as prices; after 5 refusals in a row the download stops and says so.
- NSE changed the file format on 8 July 2024; both formats are read.

With history stored, a **positional** or **signal** backtest opens each leg at the option's real **open** price that day, values it at its real **close**, checks stoplosses and targets against the option's own **low and high**, and uses the **expiries NSE actually listed** (holiday-shifted ones included). A strike that did not trade that day uses NSE's settlement price; a strike or day not stored is modelled. The note under the result counts how many fills came from each.

**Live chain (intraday).** NSE's file has one price a day, so an intraday entry at 09:20 cannot come from it. Instead the desk saves the live option prices from your broker (any broker, Kotak Neo included) every minute while the market is open and the broker is connected: every listed expiry of each index ticked under **Save option prices while your broker is connected** (NIFTY, BANKNIFTY and SENSEX by default, up to 4), 20 strikes either side of the money, with bid, ask, open interest, volume and IV. The near two expiries and the month's expiry are saved every minute; later ones (next months, quarterly and yearly) take turns, each within 5 minutes (**Later expiries every**, 1 to 10), so your broker is not flooded with price requests while algos trade. If the broker refuses, the later ones pause 5 minutes and the near ones carry on. Saving starts by itself each trading day; there is nothing to press. Far expiries often do not trade for days: when the last price is outside the bid and ask, or nothing traded that day, backtests use the middle of a close bid and ask, else the modelled price. The CSV keeps the raw numbers. Intraday backtests use these prices, at most 10 minutes old, from the day saving began; the move within a candle is the model's, scaled to the saved price. Three indices take about 22 MB a day (about 5.5 GB a year; about 50 MB a day with later expiries every minute); set **Keep for (days)** to drop older days after the close, or 0 to keep everything. **Download CSV** gives one index's saved prices for a day. Untick every index to stop saving. The desk (desktop app or server) must be running: nothing is saved while it is closed.

**Premiums** in Advanced settings chooses *Real prices where stored* (default) or *Modelled only*, for comparing the two.

Things to know:

- NIFTY had only monthly options before February 2019, FINNIFTY options began in January 2021, and BANKNIFTY and FINNIFTY have had only monthly expiries since November 2024. With history stored, *Weekly* in those periods takes the nearest expiry NSE listed.
- A bhavcopy close is the last trade's price, not where you could have sold at 15:30. Keep slippage on, more so for far strikes.
- Everything is in one file, `option_history.db`, in the desk's data folder. To use history downloaded on your computer on a server, copy that file into the server's data folder (the desk's volume) while the desk is stopped.

**Downloading on a server.** NSE refuses many cloud and data-centre addresses. Set `DESK_EXCHANGE_PROXY` (see *Exchange data on a server* under [Market tools](#market-tools) and DEPLOY.md) and the download goes through it. From a terminal on your own computer (or inside the server's container) you can also run:

```
python -m desk.chainhistory import --from 2016-01-01 --underlyings NIFTY,BANKNIFTY,FINNIFTY
python -m desk.chainhistory status
```


#### Option Simulator: practise option trades on past days

Left menu → **Option Simulator**. It shows the option chain of an index (NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, SENSEX, BANKEX) at a past minute, and lets you trade it as if it were that minute. Nothing is sent to your broker.

1. Pick the index, the day and the time (hour and minute). Weekends and holidays go back to the last close.
2. Move the clock with **« Day**, **Start** (09:15), **−2h … −1m**, **1m+ … 2h+**, **Close** (15:29) and **Day »**. **Auto run** steps on by itself (1, 5 or 15 minutes a step) until the close.
3. In the chain, pick an expiry at the top (NW = nearest weekly, CM = this month, NM = next month, with days to expiry), choose ATM from Spot, Futures or Synthetic futures, and press **B** (buy) or **S** (sell) next to a call or put. Each press adds a lot at that minute's price. **+ Futures** adds a futures leg.
4. **Positions**: tick a leg off to leave it out, swap Buy/Sell, change lots, expiry or entry price. **Lots exit** closes some lots at the price now and keeps that profit or loss as booked. A leg added at a later time shows in grey when you move the clock back before it.
5. **Payoff**: the solid line is profit and loss at the nearest expiry, the dashed line on the **Target on** date and time. **−** / **+** zoom, drag moves along, Ctrl + scroll (or tick *Scroll zoom*) zooms at the pointer, double-click or *Reset zoom* shows it all, *Snapshot* saves the chart as a picture. **P&L over time** shows the P&L and the index (dotted, right scale) every 1–15 minutes; **Rolling straddle** the at-the-money call + put through the day. **Backtest** and **Create algo** under the positions open Backtest → Option strategy or a new F&O algo with these legs (strikes counted from ATM). **Change IV** adds or takes volatility points, **Change spot** shows the P&L at another index level. The dotted lines are 1 and 2 standard deviations of the expected move. Above the chart: estimated margin, P&L, maximum profit and loss, risk : reward, chance of profit, net credit or debit, breakevens.
   - **Drag a strike** under the chart to move that position: buys are above the line, sells below. The payoff follows, and letting go keeps the strike, priced at the minute it was entered. Escape puts it back. With the keyboard, select a strike and press ← or →. **Move all together** moves every strike by the same points. A position with closed lots stays where it is.
   - **Expected move** shades where the index is likely to be by expiry (about 2 chances in 3 inside the ± shown), from the options' own volatility. **₹ / % of margin / % of credit** changes what profit is shown in.
   - The chart opens on the index levels that matter; *Reset zoom* shows the whole range.
6. **Profit table** shows the profit or loss at each index level (down) on each day up to the first expiry (across), with the opening and 12:30 on the last days. Press a cell to read it. The blue lines are the expected move on each day. **After charges** takes off brokerage, taxes and exchange fees of getting in and out at today's rates. Every cell keeps volatility where it is now, which real markets do not do: press **Change IV** to see the same table with higher or lower volatility before you trust it. Spread and slippage are not counted.
7. **P&L over time** draws the position's P&L from the first entry to now. **OI by strike** shows call and put open interest (needs the 1-minute history). **Greeks** (also in plain words and rupees) and **Target P&L** are below the positions.
8. **Save** keeps the positions, time and notes; **Saved** opens them again.

**Ready-made strategies (strikes chosen for your risk : reward).** Open the **Ready-made strategies** tab, pick Neutral, Bullish or Bearish, the expiry, and type your **Risk : reward** (1 : 1 means the most you can make equals the most you can lose). Press a strategy, for example **Short Iron Condor**: the app chooses the call and put strikes at that minute's prices that come closest to your ratio, and opens the position. **Strikes that fit** lists other sets with about the same ratio. Change the ratio and press **Choose strikes** to pick again; **Undo** brings back the positions it replaced. Leave the ratio empty for the usual strikes.

- **Fixed risk** strategies (iron condor, iron butterfly, spreads, butterflies) use the real maximum loss and profit.
- **Open risk** strategies (short straddle, short strangle, ratio spreads, Batman, jade lizards, sell call or put) have no fixed loss, so there is no true ratio. Choose how to count the loss: if the index moves 1 to 3 times the **expected move** by expiry, or **my stoploss ₹**. The real loss can be larger: a stoploss can be jumped over by a gap. Buying strategies with no profit limit (long straddle, long strangle, buy call or put) count the profit at the same move.
- Not every ratio exists. A straddle always uses the at-the-money strike, so its ratio is whatever the prices give; the page says so and shows the closest it found.
- A higher reward for the same risk always means a lower **chance of profit**. No ratio makes a strategy profitable by itself.
- The ratio is at expiry, for one lot of each leg (two for ratio legs), before brokerage and taxes. Narrow positions lose a larger share to charges.

**Manual backtests: results of the trades you replay.** Use this to test a strategy by hand, trade by trade.

1. Open a position at a past minute, then move the clock to when you would have exited. You can also exit lots at different times.
2. In the **Manual backtest** box under the positions, choose **New backtest…**, type a name, and press **Add trade**. Lots still open are closed at the price at the clock's minute, and the positions clear for the next trade.
3. Repeat for each day or week. **Manual backtests** at the top of the page shows the results over the whole period: total and average profit, best and worst trade, how many won and lost and their averages, maximum drawdown, longest winning and losing runs, profit factor, the P&L curve and each month.
4. Press a trade to see its positions, rename it or write notes. **Open in Simulator** brings it back so you can change it and press **Save changes**. Trades can be moved or copied to another backtest, or removed. **Download Excel** saves the results, trades, positions and months.

How the numbers are worked out:

- **Count charges** takes off brokerage, STT, exchange fees, stamp duty and GST at today's rates, so a small win can become a loss. Untick it to see the result before charges.
- **Return** and drawdown % are of the largest estimated margin needed at one time. Trades held together add up.
- **Maximum drawdown** is the largest fall in the total as trades closed. It does not include a loss a trade was sitting on before it recovered.
- Read the warnings under the results: too few trades, model prices, or one trade making most of the profit. Knowing what happened next also makes manual results look better than live trading, so fix your entry and exit rules before you start, and add the losing trades too.

**Where the prices come from** (each price says which):

- **real**: the 1-minute history. Press **History data**, tick NIFTY and SENSEX years and **Download**. This is a free set shared on GitHub (nearest weekly expiry, at the money ± 10 strikes, with IV and OI; NIFTY from November 2021, SENSEX from January 2024, about 150 MB a year to download and 50 MB on disk). It has a few missing minutes.
- **Kite**: contracts Kite still lists, when you are logged in.
- **model**: everything else (other strikes, monthly and far expiries, other indices, days without history). Worked out from the index level at that minute and a volatility chosen in this order: the real prices of the same expiry at that minute; that expiry's own closing prices the day before (NSE bhavcopy, when stored), moved by India VIX's change since; else India VIX's previous close on a term structure (about VIX a week out, 0.87 × VIX a month or more out, the nearest real expiry's volatility for the days before a week), with puts below the index dearer and calls above cheaper. A weekly expiry's own volatility is never copied onto a month-out option. Model prices have no volatility crush after events and no spread, and a week around an event (Budget, results) can trade several volatility points above them, so treat them as a guide, not as what you would have paid.
- **Holidays matter for expiry dates.** Add the exchange holidays in Settings (for example 2026-03-31, Mahavir Jayanti): without them a monthly expiry that falls on a holiday shows one day late (31 Mar instead of 30 Mar).

Lot size and margin use today's rules; change **Lot size** for older days (index lot sizes have changed several times).


#### Every strategy: legs, payoff and when to use it

In the tables, **K** is the ATM strike, **W** is the wing width in points (w × strike step), **C** is the net credit per unit and **D** is the net debit per unit. Breakevens are at the near expiry. Multiply per-unit figures by the quantity for rupees. **Payoff now** works all of this out for you.

**Neutral: sell premium.** These earn when the index stays in a range and IV falls. Theta is positive and vega negative.

| Strategy | Legs (k, w in strikes) | Max profit | Max loss | Breakevens | Use it when |
|---|---|---|---|---|---|
| **Short straddle** | Sell ATM CE + sell ATM PE | C | Unlimited | K − C, K + C | You expect the index to pin near the strike, for example on a quiet expiry week. Most decay, least room. |
| **Short straddle with wings** | Short straddle + buy CE at +w and PE at −w (default w = 9) | C | W − C | K − C, K + C | The same view with the tail capped and far less margin. |
| **Short strangle** | Sell CE at +k, sell PE at −k | C | Unlimited | PE strike − C, CE strike + C | A range-bound market with room to move. Smaller credit, wider range. |
| **Short guts** | Sell **in-the-money** CE at −k + ITM PE at +k (k ≥ 1) | C − gap between the strikes | Unlimited | PE strike − C, CE strike + C (the PE strike is the higher one) | The same as a strangle, with a larger credit. Early exercise does not apply (index options are European), but ITM legs are less liquid. |
| **Iron condor** | Short strangle + buy CE at +k+w, PE at −k−w | C | W − C | PE strike − C, CE strike + C | Range-bound, defined risk, low margin. The standard weekly-income trade. |
| **Iron butterfly** | Short straddle + buy CE at +w, PE at −w | C | W − C | K − C, K + C | A pin at the strike with defined risk. Larger credit than a condor, narrower zone. |
| **Jade lizard** | Sell PE at −k, sell CE at +k, buy CE at +k+w | C | Downside: put strike − C (large); upside: W − C (none if C ≥ W) | Put strike − C (and a second one above if C < W) | Neutral to mildly bullish. Choose k and w so the credit is at least the call-spread width, which removes the upside risk. |
| **Long call butterfly** | Buy CE at −w, sell 2 × CE at K, buy CE at +w | W − D | D | K − W + D, K + W − D | You expect the index at K on expiry. Small debit, about 1:3 to 1:5 payoff. |
| **Long put butterfly** | Buy PE at +w, sell 2 × PE at K, buy PE at −w | W − D | D | K − W + D, K + W − D | The same as the call butterfly, built with puts. |
| **Long call calendar** | Sell near ATM CE, buy next-expiry CE at K | At K on the near expiry (the far call's time value − D) | About D | Two, around K (shown by Payoff now) | Quiet near-term, with IV likely to rise. A fall in IV hurts. |
| **Long put calendar** | Sell near ATM PE, buy next-expiry PE at K | Same as the call calendar | About D | Two, around K | Same as the call calendar. |
| **Call ratio spread (1×2)** | Buy ATM CE, sell 2 × CE at +w | W + C (or W − D) at the short strike | **Unlimited above** | K + 2W + C; also K + D below if it costs a debit | Neutral to mildly bullish, expecting a drift up to the short strike but no rally. |
| **Put ratio spread (1×2)** | Buy ATM PE, sell 2 × PE at −w | W + C at the short strike | Large below (to zero) | K − 2W − C; also K − D above if it costs a debit | Neutral to mildly bearish, no crash expected. |

**Big move either way: buy premium.** These earn when the index moves far or IV rises. Theta is negative and vega positive.

| Strategy | Legs | Max profit | Max loss | Breakevens | Use it when |
|---|---|---|---|---|---|
| **Long straddle** | Buy ATM CE + ATM PE | Unlimited | D | K − D, K + D | Before results, the Budget, RBI policy or elections, when you expect a big move but not its direction. Buy before IV rises, not after. |
| **Long strangle** | Buy CE at +k, PE at −k | Unlimited | D | PE strike − D, CE strike + D | Cheaper than a straddle; needs a bigger move. |
| **Long guts** | Buy ITM CE at −k + ITM PE at +k (k ≥ 1) | Unlimited | D − gap between the strikes | PE strike − D, CE strike + D (the PE strike is the higher one) | Like a strangle, with in-the-money legs that hold their value better. |
| **Strap (2 calls + 1 put)** | Buy 2 × ATM CE + 1 × ATM PE | Unlimited | D | K − D, K + D/2 | A big move expected, more likely up. |
| **Strip (1 call + 2 puts)** | Buy 1 × ATM CE + 2 × ATM PE | Unlimited (large down) | D | K − D/2, K + D | A big move expected, more likely down. |
| **Reverse iron condor** | Buy CE at +k, PE at −k; sell CE at +k+w, PE at −k−w | W − D | D | Bought PE strike − D, bought CE strike + D | A breakout from a range, with capped cost and capped profit. |
| **Reverse iron butterfly** | Buy ATM CE + PE; sell CE at +w, PE at −w | W − D | D | K − D, K + D | A cheaper long straddle with profit capped at the wings. |
| **Short call butterfly** | Sell CE at −w, buy 2 × CE at K, sell CE at +w | C | W − C | K − W + C, K + W − C | A move past either outer strike. Small credit, loses most at K. |

**Bullish.**

| Strategy | Legs | Max profit | Max loss | Breakeven | Use it when |
|---|---|---|---|---|---|
| **Bull call spread** | Buy ATM CE, sell CE at +w | W − D | D | K + D | A moderate rise. Cheaper than a call alone. |
| **Bull put spread (credit)** | Sell ATM PE, buy PE at −w | C | W − C | K − C | You expect the index to hold up. Time decay works for you. |
| **Call ratio back spread (1×2)** | Sell ATM CE, buy 2 × CE at +w | Unlimited | W − C (or W + D) at the upper strike | K + W + (W − C) above; K + C below if a credit | A strong rally expected. A small credit or loss on a fall; the worst result is a slow rise to the upper strike. |
| **Call diagonal** | Buy next-expiry ATM CE, sell near CE at +k | Near the short strike on the near expiry | About D | Two (shown by Payoff now) | A slow rise. Sell a new near call each expiry against the long one. |
| **Protective put** | Long futures + buy PE at −k | Unlimited | (Futures − put strike) + put premium | Futures price + put premium | Long the index but insured against a crash. |
| **Covered call** | Long futures + sell CE at +k | Call strike − futures + C | Large (futures to zero) − C | Futures − C | Long the index, flat to slowly rising market: the call adds income. |
| **Collar** | Long futures + buy PE at −k + sell CE at +k | Call strike − futures + net credit | Futures − put strike − net credit | Futures − net credit | Long the index with low-cost insurance; the call pays for the put. |
| **Synthetic long futures** | Buy ATM CE, sell ATM PE | Unlimited | Large (to zero) | K + D (or K − C) | Futures-like exposure from options. Margin is like futures. |

**Bearish.**

| Strategy | Legs | Max profit | Max loss | Breakeven | Use it when |
|---|---|---|---|---|---|
| **Bear put spread** | Buy ATM PE, sell PE at −w | W − D | D | K − D | A moderate fall. |
| **Bear call spread (credit)** | Sell ATM CE, buy CE at +w | C | W − C | K + C | You expect the index to stay down or flat. |
| **Put ratio back spread (1×2)** | Sell ATM PE, buy 2 × PE at −w | Large on a crash | W − C (or W + D) at the lower strike | K − W − (W − C) below; K − C above if a credit | A sharp fall expected. The worst result is a slow fall to the lower strike. |
| **Put diagonal** | Buy next-expiry ATM PE, sell near PE at −k | Near the short strike on the near expiry | About D | Two (shown by Payoff now) | A slow fall. Roll the near put each expiry. |
| **Synthetic short futures** | Sell ATM CE, buy ATM PE | Large (to zero) | Unlimited | K + C (or K − D) | Futures-like short exposure. |

#### Rules for Indian index options

- **Lot sizes change.** NSE revises them twice a year. The desk reads them from Kite's contract list when you are logged in; check the Qty column before you place an order.
- **Expiry day.** Only NIFTY (Tuesday) and SENSEX (Thursday) have weekly expiries. Under SEBI's F&O rules (in force since late 2024 and early 2025), short options carry an extra 2% exposure margin on expiry day, and positions spread across expiries lose their margin benefit that day. Expect a calendar or diagonal to need more margin on the near expiry.
- **Settlement.** Index options are European and cash-settled at the closing price. An in-the-money option left to expire pays STT on its intrinsic value, so close in-the-money legs before 15:30 unless you have checked that cost.
- **Hedge first.** When you enter a spread, condor or butterfly, place the **buy** legs first and then the sells. The margin benefit applies only once the hedge is in, and a sell-first order can be rejected or blocked at the full naked margin.
- **Never leave a naked short unattended.** Short straddles, strangles, guts, ratio spreads and synthetics have unlimited or very large risk. Use the leg stoploss, the whole-position stop, or wings.
- **Liquidity.** Far strikes and non-NIFTY monthly series often have wide bid–ask spreads. Raise **Slippage %** in the backtest for them, and use limit orders.

### Portfolios: Ray Dalio's All Weather

**Backtest → What to test → ETF portfolios.** Fixed-weight mixes of Indian ETFs, put back to their weights on a schedule.

![All Weather portfolio backtest](img/41-all-weather.png)

| Portfolio | Weights | Data from |
|---|---|---|
| **Ray Dalio: All Weather** | 30% NIFTYBEES, 40% LTGILTBEES (long gilt), 15% GILT5YBEES, 7.5% GOLDBEES, 7.5% SILVERBEES | 2022 |
| **Ray Dalio: All Weather, longer history** | 30% NIFTYBEES, 55% LTGILTBEES, 15% GOLDBEES | 2018 |
| **Harry Browne: Permanent Portfolio** | 25% each NIFTYBEES, LTGILTBEES, GOLDBEES, cash | 2018 |
| 60/40 Nifty and gold | 60% NIFTYBEES, 40% GOLDBEES | 2009 |

Change any weight, add any NSE ETF or stock, or type `CASH`; weights must add up to 100%. **Rebalance** monthly, quarterly, yearly or never. Cash earns the rate you set, because the liquid ETF pays its return as dividends that its price does not show. The comparison line is the Nifty (NIFTYBEES) alone.

The point of All Weather is a smaller worst fall, not a higher return. Compare the **Max drawdown** and **Sharpe** columns, not only the return.

Yahoo printed NIFTYBEES and GOLDBEES at 1/10 and 1/100 of their price on 19-20 December 2019. The desk detects such one- or two-day errors (a whole-number drop that comes back) and corrects them everywhere, and the note lists what it corrected.

### What a backtest leaves out

It assumes every order fills at the next candle's open, with a small slippage. It ignores days a stock is locked at its circuit limit, how thin trading can be in small stocks, tax on your gains, and stocks that were delisted. Real results will be lower.

**Survivorship.** The Nifty and sector lists are today's members. Companies that fell out of an index, or were delisted, are missing from tests and screens run on them, and those were mostly the losers. A test across today's index members therefore looks better than trading through those years would have been. Test single stocks over periods you can check, and treat results across a list with extra caution.

### AI agents backtest

The **AI agents** button tests the AI's ratings over past dates. It is slow, uses your LLM credits, and the model may already know what happened after a past date. Use it as a rough check only.

---

## 7. Scanner: breakouts with GTT orders

The scanner looks through a list of stocks for a specific setup and can place the orders for it.

### Legend screens: Buffett, Graham, Lynch, Greenblatt, Kedia

At the top of **Scanner**. Each famous investor's published numbers, run on an index's stocks with today's fundamentals.

![Legend screens](img/42-legend-screens.png)

| Screen | Rules | Default stocks |
|---|---|---|
| **Warren Buffett**: quality at a sensible price | ROE ≥ 15%, debt/equity ≤ 0.5, net margin ≥ 10%, P/E ≤ 35, ₹10,000 Cr+; ranked by ROE | Nifty 200 |
| **Benjamin Graham**: defensive value | P/E ≤ 15, P/B ≤ 1.5, P/E × P/B ≤ 22.5, debt ≤ equity, pays a dividend; cheapest first | Nifty 500 |
| **Peter Lynch**: growth at a reasonable price | PEG ≤ 1, profit growth 15-50%, debt/equity ≤ 0.8; lowest PEG first | Nifty 500 |
| **Joel Greenblatt**: Magic Formula | Rank by earnings yield + rank by return on capital (ROA stands in); banks, finance and utilities out; ₹5,000 Cr+ | Nifty 500 |
| **Vijay Kedia**: SMILE | ₹500-20,000 Cr, sales +15%, profit +20%, ROE ≥ 15%, debt ≤ equity, promoters ≥ 50% | Nifty Smallcap 250 |

- Choose the screen and the stocks (Nifty 50 up to Total Market), press **Run screen**. Click a stock for its full details.
- Figures come from Yahoo (Kite has none) and load in the background at about 2 stocks a second. A first run on Nifty 500 says how many are still loading; run it again a few minutes later.
- These are **screens, not backtests**. Only today's figures are available, and testing them on old prices would use knowledge of the future. Each screen leaves out what numbers cannot judge (moat, management, the size of the opportunity) and says so. Use the list to start research, not as a buy list.

![Scanner](img/12-scanner.png)

### The setup

1. **Breakout candle** (daily): volume at least **3×** the 20-day average, and a close above the highest high of the previous 20 days.
2. **Still holding**: every close since stays within **1%** of that candle's high.
3. **Entry**: a buy GTT at the **low of the breakout candle**, waiting for a pullback.
4. **Protection**: once that buy triggers, a stoploss GTT **5%** below (and a target, if you set one).

All six numbers can be changed at the top.

### Use it

1. Open **Scanner**. Adjust the numbers if you wish.
2. Open **Stocks to scan** to edit the list (large caps from the Nifty 100 by default; any NSE symbols, separated by spaces).
3. Press **Save and scan**. The first scan downloads each stock's history and takes a few minutes; later scans are quick.
4. **Signals** lists the stocks that match, newest breakout first, with the buy trigger and stoploss prices.
5. Press **Place buy GTTs**. In Paper mode they are placed at once. In Live mode you must type `PLACE LIVE GTT`.
6. Tick **Run live** so the desk follows the orders: when a buy triggers it places the stoploss.

On most days few or no stocks match. That is normal.

### It never repeats an order

The scanner remembers each setup by stock and breakout date. Scan again tomorrow and the same breakout shows *buy GTT waiting*, and **Place buy GTTs** skips it. This is what stops an automatic system from buying the same thing every day.

### Following the orders

| Status | Meaning |
|---|---|
| **buy GTT waiting** | The price has not come down to the trigger yet. |
| **bought, stoploss placed** | The buy triggered and the exit GTT is in place. |
| **bought, NO stoploss** | The exit GTT was refused or cancelled. Act on this yourself. |
| **closed** | The stoploss or target triggered. |
| **cancelled** | You cancelled it. Shares already bought stay with you. |

**Cancel** removes a setup's open GTTs. **Remove** clears a finished line.

The quantity of each order comes from Settings: *Buy size %* of your capital, capped by *Max order value*.

---

## 8. Algos: automatic trading

An algo runs one strategy on one stock by itself.

![New algo form](img/16-algo-form.png)

### Three kinds

Choose the **Candle** and the **Trade type**. Day candles are always positional.

| | Positional, day candles | Positional, minute or hourly candles | Intraday |
|---|---|---|---|
| **Candle** | 1 day | 1 minute to 1 hour | 1 minute to 1 hour |
| **Product** | Delivery (CNC) | Delivery (CNC) | Intraday (MIS) |
| **Reads the market** | Once, after the close (15:50) | After every finished candle, in market hours | After every finished candle |
| **Sends its order** | When your trade window opens next morning | At once, in market hours (inside the Settings trade window only when Settings enforces it) | At once, inside the trade window |
| **Target and stoploss** | Placed as a GTT after the buy fills | Watched on the live price every 20 seconds **and** placed as a GTT | Watched on the live price every 20 seconds |
| **End of day** | Keeps the position | Keeps the position | Sells everything at the square-off time |
| **Daily loss limit hit** | Keeps the position | Keeps the position | Sells |

**Why intraday uses MIS and positional uses CNC.** Brokers square off every MIS position themselves around 15:20, so a swing trade must be delivery (CNC). A positional buy needs the full price in cash (no intraday leverage).

**Positional overnight.** The GTT sits at your broker, so the stoploss and target still work overnight, when the app is off or restarting, and in the morning before you log in to your broker. The algo keeps its position, entry day and GTT in its saved file, so a restart carries on where it was. A trailing stoploss moves the GTT up once a candle (day candles: once a day). A stoploss the price gaps past at the open is filled by the GTT near the open price, which can be well below the stoploss. **Advanced → Sell after holding this many trading days** sells once that many trading days have passed since the buy (day candles: the sell is queued for that day's open).

### Create one

1. Open **Algos**.
2. Enter a **Name** and the **Symbol**.
3. Choose the **Strategy** (built-in or one of yours), the **Candle** size and the **Trade type** (Intraday or Positional).
4. Set the **Budget** in rupees and the **Exit rules** ([the same box as the backtest](#exit-rules-stoploss-target-trailing-re-entry): stoploss and target in % or points, trailing stoploss, stoploss to the entry price, re-entry).

The quickest way: backtest first, then press **Create algo** under the result.

How exit rules work in an algo: an algo on minute or hourly candles checks them against the live price every 20 seconds, and a re-entry buys again when the live price comes back to the entry price (or at once); a positional one also places them as a GTT. A **daily** algo places its stoploss and target as a GTT, moves the stoploss up once a day after the close, and re-enters when a day's high reaches the entry price again. The stoploss never moves down.
5. Choose **Paper** or **Live**.
6. Press **Create algo**. It is created stopped.

### Run it

![Running algos](img/17-algos.png)

| Button | What it does |
|---|---|
| **Details** (or click the name) | Each stock or leg the algo traded: buy price, sell price, realised P&L (booked, after charges), unrealised P&L (at the current price), whether it is **Active** or **Closed**, the orders still out, and every fill. |
| **Edit** | Changes the algo in the form above (**Save changes**). Shown unless the algo is running live: stop a live algo to edit it. The name cannot change, because its profit/loss history is filed under it. While the algo holds a position, only the budget, the exit rules and the holding limit can change (for an F&O algo: maximum loss, target, each leg's exit rules, the limit buffer and the price checks); a live daily algo whose target and stoploss sit at the broker as a GTT can change only its budget. Changing Paper/Live stops the algo, so it goes live only through Start and the typed phrase. |
| **Start** | Starts it. A live algo asks you to type `ARM LIVE <NAME>`. |
| **Stop** | Stops it. It does not sell what it holds. |
| **Run now** | Checks the market immediately instead of waiting. |
| **Clear position** | Marks a stopped algo as holding nothing, after you dealt with the shares yourself. Sends no order. |
| **Delete** | Removes a stopped algo that holds nothing. |

Options & Futures algos have the same buttons, plus **Exit** (close every leg now, then stop). Their arming phrase is `ARM LIVE FNO <NAME>`.

Open **Activity** to see everything the algo did and why.

### Statuses you will see

| Status | Meaning |
|---|---|
| **Running: flat / holding N** | Working normally. |
| **Running: BUY queued for 09:30** | A daily signal came after the close; the order goes when the window opens. |
| **Running: waiting for a fresh entry** | The strategy was already in a trend when you started. The algo waits for a new signal instead of jumping in late. |
| **Running: waiting for the signal to reset** | It was stopped out or hit its target. It will not buy again until the strategy gives a new signal. |
| **Running: waiting to re-enter** | It hit a plain stoploss and has re-entries left. It buys again as the exit rules say. |
| **Running: order sent** | A live order is with Zerodha, not yet filled. |
| **Running: done for the day** | Past the square-off time (intraday). |
| **Running: waiting for today's buy signal** | Intraday, your own rules: the buy signal is from an earlier day. It buys when today's candles meet the Buy rules again. |
| **Running: market closed, holding N** | A positional algo waiting overnight; its GTT guards the position. |
| **Blocked: Kite not connected / needs a login** | Sign in to Kite on the Trade tab. |
| **Blocked: candles are delayed** | The newest candle is too old to trust. The algo refuses to trade on it. |
| **Blocked: order refused** | A risk limit or the broker refused the order. Activity shows the reason. |
| **Blocked: kill switch is on** | No new buys. An algo holding a position still exits on its signal, stop or target. Turn the switch off in Settings to resume. |

### Rules every algo follows

- **Buys only on a new buy signal.** An algo buys on the candle where the buy signal starts, such as an EMA crossover on the newest finished candle, never into a signal that started candles or days earlier. A new, restarted or edited algo that finds the strategy already saying buy writes when that signal started and waits for the next one. A signal missed while the desk was off, Kite was signed out or the kill switch was on is not bought later. On an intraday trade, candles that finish before the trade window opens do not count. The backtest follows the same rule, so its trades match what the algo would have done.
- **Advanced → Buy late** allows a buy up to that many candles after the signal candle (0 = only on the signal), but not when the price is already more than the given % above that candle's close. A re-entry after a stoploss is not limited by this.
- Your risk limits, trade window and kill switch apply to every algo order.
- A live order counts as a position only after Zerodha reports it filled.
- An intraday limit order still unfilled after 3 minutes is cancelled.
- Deleting or stopping an algo never sells its shares.

### Overall P&L chart of an algo

Every stock and F&O algo that holds a position shows this chart on its card, with the P&L now, the highest and the lowest since entry. It runs from the entry to the close, over as many days as the trade lasts. Example: opened Monday, +₹1,000 at Tuesday's close, −₹500 at Wednesday's: the line shows both and everything between.

- **What it counts**: the whole trade. Open legs at their price at that minute, plus what is already booked (closed legs, profit steps), less the charges paid so far. When the trade closes, the last point is its booked result.
- **Details** shows the same chart larger, with the index or stock price beside it (dotted, right scale). Move over it for the time and P&L of a point. A trade over several days also has a table with each day's P&L at the end of the day, its change, highest and lowest. **Trade** switches to earlier trades of that algo; a closed trade is kept for 400 days.
- One point is recorded a minute while the market is open, also for a stopped algo that still holds its position. Nights and holidays are left out of the chart.
- Nothing is recorded while the desk is off or the broker gives no prices: the line then has a break. A position opened before this chart was added starts from the first minute recorded.
- Crypto algos and Overnight option buying do not have this chart.

### Sharpe and Calmar of an algo

Every stock, Options & Futures and crypto algo, paper and live, shows **Sharpe · Calmar** on its card. **Details** (for crypto algos the line **Sharpe and Calmar**) puts them beside the backtest the algo was made from, with the yearly return, the worst fall and the number of trades.

- **They appear after 60 finished trading days.** Until then you see how many days are counted. The worst fall is shown from the start: if it is already deeper than any in the backtest, look at why before the algo trades on.
- **60 days are still few.** The page gives the range the strategy's real Sharpe probably lies in. It says the algo is doing worse than its backtest only when the backtest's Sharpe is outside that range.
- **The backtest's figures** come along when you press **Create algo** on a backtest result. Algos made before this update, by hand, from the optimiser or from AI Scan have none, and neither do bought calls and puts made together. After you change an algo's rules, the page says the backtest is of other settings.
- **How they are worked out:** the result of each finished day after charges, open positions included, on the backtest's capital for the algo's present lots or budget. Without a backtest it is the budget, or for Options & Futures the largest margin of its trades. Paper and live days are kept apart, and days the algo was stopped are not counted (from this update on).
- **Trades from before 28 December 2026** that were held overnight have no daily prices, so the count starts after them.

No algo is started or stopped by these figures. They react slowly; your maximum loss and daily loss limit do that job.

### Close algo positions yourself

- **Exit** on an algo (in the list or in its Details) closes what it holds now and stops it. It also works on a stopped algo that still holds shares: it only sells, it does not start trading again.
- **Exit selected**: tick the algos (stocks and F&O together) and press it. **Close all paper** / **Close all live** closes every algo position of that account. Live exits ask you to type EXIT.
- The target and stoploss GTT is cancelled before the sell, so it cannot fire later on shares already sold. F&O: the sold legs are bought back first, then the bought legs (hedges) are sold, so you are never left with a naked short.
- Exits are limit orders through your risk limits, and work with the kill switch on. Outside market hours an exit waits for the open. A live exit is done only when your broker reports the fill.
- Exit closes the whole strategy. To close or replace single legs of an option algo, use [Adjust](#adjust-a-running-option-algo).

### Adjust a running option algo

When an option trade goes against you, press **Adjust** on the algo (in the list or in its Details). Tick the legs to close, press **+ Add leg** for new ones, and check **After the adjustment** before you confirm. A live algo asks you to type ADJUST.

**What the preview shows:** the P&L booked on closed legs, how much more the trade can lose before its stoploss, the breakevens and the margin before and after, the most it can make and lose at expiry, and the orders in the order they go out.

**What carries on**

- **Maximum loss, target and % stoploss stay on the whole trade.** With a ₹10,000 maximum loss and ₹6,000 already lost, the new legs have ₹4,000 left. A % stoploss stays on the first entry's premium or capital. You cannot adjust into a position that is already past its stoploss.
- **Breakevens** are worked out again with the booked result in them, and the alerts follow the new ones.
- **Leg rules** apply to new legs from their own fill price, or give a leg its **Own stoploss %**. A new leg does not re-enter after its stoploss. The exit time, exit day and **Lock profit** go on as before. Every leg closes by the earliest expiry held.
- **Profit steps and automatic adds stop** for the rest of the trade, but a stoploss already moved by a profit step stays. A leg waiting to re-enter after its stoploss no longer does.
- **The next entry** uses the algo's own legs again.

**The order of work:** buy the new bought legs, buy back the sold legs you close, sell the new legs, then sell bought legs no longer needed. In live each step waits for the fill of the one before, and the whole trade's stoploss is checked between steps. If a step is refused or does not fill, the adjustment stops there, you get an alert, and the algo watches the legs it holds. Check them: a hedge you meant to sell may still be open.

**Limits**

- Never more lots sold than at the entry, and new legs at most twice in one trade. Closing legs is always allowed, also with the kill switch on.
- In live, no sold leg without a bought one to cover it, unless **Allow naked F&O shorts** is on in Settings.
- The algo must be running, with no order still waiting to fill. New legs follow your trade window and daily loss limit.

**Does it pay?** Adjusting books a loss and sells again, often while the market is trending, so a second move the same way loses again. **Details → Closed trades** shows **Without adjusting**: what the legs you started with would have made under the same whole-trade stoploss and target. Leg stoplosses are not counted in it. Compare the two over many trades.

**If you closed a leg in your broker's app**, the algo notices within about two minutes and alerts you. Press **Match with broker**: the leg is booked as closed at the broker's trade price (the last price when the broker lists no trade), and no order is sent. Legs you *open* in the broker's app are not picked up; add them with **Adjust**.

### Live intraday algos need live candles

Yahoo's intraday candles arrive late. A live intraday algo uses Kite's candles when your Kite Connect key includes historical data; otherwise it reports *Blocked: candles are delayed* rather than trading on old prices. Paper intraday algos have the same safeguard.

### Supervisor

**Algos → Supervisor** watches your running algos and steps in only to cut risk. Your algos still place every order. The supervisor can do four things and nothing else:

| Action | What happens |
|---|---|
| **Hold** | The algo takes no new buy or entry for the rest of the day. Its stoploss, target and square-off keep working. **Allow buys** (stocks) or **Allow entries** (F&O) on the algo lifts it. |
| **Close** | The algo sells what it holds (F&O: closes every leg) and stops. Works with the kill switch on. |
| **Kill switch** | Turns the desk's kill switch on: no new order anywhere, exits still work. You switch it off yourself. |
| **Suggestion** | A note and an alert. Nothing is done. |

It never opens a trade, starts an algo, changes its size or settings, goes live, or switches the kill switch off.

**Modes.** *Off*. *Watch*: every action becomes an alert and a suggestion. *Protect*: actions are carried out, on paper algos; on live algos only when you tick **act on live algos too**.

**Fixed rules** (every minute, no AI):

- A stock algo's position this far below its buy price is closed (default 10%; 0 switches it off). A backstop for algos run without a stoploss.
- When today's loss on an account passes 80% of the daily loss limit, every algo on that account is held for the day.
- An F&O algo past 80% of its maximum loss is flagged (it closes itself at the maximum).
- Live algos running with no daily loss limit are flagged.

**AI review** (optional). In market hours, every few minutes (15 by default), the algos' state goes to the AI service in Settings → AI service, which answers with actions from the list above. Its answer is checked: only those four actions, only algos that are running, a reason for each; anything else is refused and logged. The AI acts at most **Most AI actions a day** times (3 by default); after that its answers become suggestions. Treat it as a second opinion: a language model can be wrong, and its trading judgement cannot be backtested honestly, so run it on paper first. Each review is one request to your AI service.

Every step, carried out or not, is listed under **What it did** with the reason. **Check now** runs the fixed rules at once; **Ask the AI now** runs one AI review.

![Supervisor](img/supervisor.png)

The stock algo list also has **Exit**: sell what the algo holds now and stop it.

### Options & Futures algos

**Algos → Options & Futures** runs an option strategy (any option strategy from the Backtest screen) or an index future by itself, in **Paper** or **Live**. Both modes take the same path: every leg is a limit order through your risk limits, kill switch and trade window. Paper fills in the paper book at Kite's last price; Live waits for Zerodha to fill each order.

**What it trades**

| Trade | Runs | Opens | Closes |
|---|---|---|---|
| **Option strategy, intraday** | On the weekdays you tick | At the **Entry time** | At the **Exit time** the same day (MIS) |
| **Option strategy, positional** | On the weekdays you tick | At the **Entry time** (any time to 15:29; it may be later than the exit time, since the exit is on a later day) | On the **Exit on** day at the exit time: the legs' own expiry, another expiry, or a weekday (see [Exit day of a positional strategy](#exit-day-of-a-positional-strategy)), NRML; earlier on a stoploss or target. Example: enter Tuesday 15:16, Exit on Friday, Exit time 15:15. Settings → Trade window (09:30-15:00 unless changed) also holds entries: a 15:16 entry needs it widened or off |
| **Option strategy, on a signal** | Directional structures only | When a strategy on the index's candles turns on (bearish structures: turns off) | When the signal changes, or at expiry (then it re-enters in the next expiry). On minute candles, **Trade type** decides: *Intraday* sells at the exit time (MIS); *Positional* holds overnight (NRML) |
| **Index futures** | Long, short, or long and short | On the signal from the index's day candles, read at the entry time | When the signal changes; rolls to the next month at the exit time on expiry day |
| **Index futures, EMA swing** (paper only) | Long, short, or long and short | At a 15-minute candle close, on the strategy's signal | On the strategy's own stoploss, target or trailing stoploss; rolls to the next month at the exit time on expiry day |

#### Exit day of a positional strategy

**Exit on** and the days box beside it decide the day; **Exit time** decides the time.

| Exit on | Leaves on | Trading days before |
|---|---|---|
| **The legs' own expiry day** | The expiry of the earliest leg | Counts back from that expiry |
| **This week's / second / third weekly expiry day** (NIFTY, SENSEX) | The first / second / third weekly expiry after the entry day | Counts back from the expiry chosen |
| **This month's / next month's expiry day** | The first / second monthly expiry after the entry day | Counts back from the expiry chosen |
| **A weekday** | The first such weekday after the entry; on a holiday the trading day before | The latest exit: that many days before the legs' expiry |

- Example: enter Wednesday 23 Dec with second weekly legs (5 Jan), **Exit on** This week's expiry day, 0 days: out on Tuesday 29 Dec. With 1 day: out on Monday 28 Dec.
- Expiry dates are the ones in the contract list, which the exchange has already moved for holidays. Days before are trading days: weekends and exchange holidays are left out.
- The legs' own expiry day is always the last exit, whatever is chosen.
- On an expiry day, "this week's expiry" is next week's, because a positional trade is held at least one night, but "second weekly" legs still count today's expiry as the first. Both are then the same date and the trade runs to its own expiry. To leave a week early every time, set **Enter only if expiry is at least** 1 day, or do not tick that weekday. Preview entry now warns about it.
- An entry whose exit day would be today is not made.
- The exit day can be changed while legs are open (stop a live algo first); a date already gone by is refused.


Strikes are counted from the at-the-money strike when the algo enters: **k** for the sold legs, **w** for the wings, exactly as in the backtest. The leg cards work as in the backtest ([Your own legs](#your-own-legs-and-strikes)): set each leg to **Buy** or **Sell**, Call, Put or Futures, its strike and lots, add one with **Add leg** or remove one. Pick **Your own strategy (build the legs)** to make the whole position yourself; set **Which way your legs lean** to *Bullish* or *Bearish* to let it run on a signal. Editing an algo shows its saved legs; while it holds them they cannot change. Press **Preview entry now** to see the contracts, premiums, the order they would be sent in, and the margin (Zerodha's, or the desk's estimate) against your funds.

**How it enters and exits**

- **Hedge first.** Bought legs go first. Sold legs are sent only once every bought leg has filled, so the margin benefit is in place. On the way out, sold legs are bought back first and the hedges sold last.
- A live leg not filled within 2 minutes is cancelled and sent again at a fresh price. After 3 unfilled tries, or if Zerodha refuses a leg, the entry is given up and the legs already filled are closed.
- Exits never give up: a refused or unfilled closing order is tried again every tick, and the algo shows *Blocked: closing order refused* until it goes through.
- Orders larger than the exchange's freeze quantity are split, at most 10 slices.

**Risk**

| Setting | What it does |
|---|---|
| **Maximum loss (₹)** | Required for live. When the position's P&L, with charges, reaches minus this amount, every leg is closed and the algo takes no new entry that day. |
| **Target (₹)** | Closes everything at this profit. Or set **risk:reward** to work it out from the stoploss: see [Risk:reward](#riskreward). |
| **Stoploss / Target, %** | The backtests' whole-position % exits. An option strategy's are a % of the premium received or paid at entry (its profit and loss before charges, legs closed plus open, as the backtest counts it); a future's are a % move of its price from the entry. With **Stoploss and target % of** set to **Capital deployed (margin blocked)**, an option strategy's are a % of the capital the entry deployed instead: the margin (Zerodha's figure, or the desk's estimate) with each bought leg's premium at its actual fill price, fixed once every leg has filled, so slippage is counted and later price moves do not change it. The log then says the rupee stoploss and target it comes to, and Preview entry shows them at today's margin. An add raises the capital by its margin. 0 is off. After an add, the whole position closes at the larger of the maximum loss and the loss the % stoploss planned. |
| **Rules shared by legs** | Stoploss, target, trailing stoploss, stoploss to the entry price and re-entry on each leg's premium, for *Sold legs*, *Bought legs* or *Every leg*. Every rule has its own switch; all are off at first, and then only the whole position's rules close the trade. A leg with its own stoploss, target or trailing stoploss uses its own instead. The other settings of the page are the backtest's, see [The setup page](#the-setup-page). |
| **When a bought leg's own rule is hit while it covers a sold leg** | Shown for *Bought legs* and *Every leg*. **Close every leg** (the default, as before). **Close that leg and the sold legs of its type**: a call wing closes with the sold calls (bought back first), the put side stays open. **Keep it open while it covers a sold leg**: its rule waits until the sold leg it covers has closed; the maximum loss and the whole position's rules still close everything. The option strategy backtest has the same choice. |

Which exit comes first? Every rule is checked on every price, and whichever level is reached first acts. The **Maximum loss** always uses the whole position: all legs' P&L together (closed and open), with charges, never one leg on its own. A leg's own stoploss is about that leg alone, so it can fire while the trade as a whole is in profit. **Preview entry now** warns when a leg's stoploss would lose less than your maximum loss (so it comes first), and says what a bought leg's own rule will do.
| **Exit** button | The algo's own kill switch: closes every leg now and stops. Works with the global kill switch on. |
| **Kill switch** (Settings) | Blocks new entries; exits still go through. |
| **Daily loss limit** (Settings) | Now counts sold options and short futures too. When it trips, F&O algos close their positions. |
| **Allow naked F&O shorts** (Settings) | Off by default. Without it, a structure that sells an option no bought option covers (short straddle, strangle, guts, ratio spreads, jade lizard, synthetics) runs only in paper. |

**Margin.** Before each entry the algo asks Zerodha's margin calculator for its legs (SPAN plus exposure and the premium of bought options, with the hedge benefit) and compares it with the funds Kite reports, or, in paper, the paper cash not used by other paper F&O algos. An entry that does not fit is skipped for the day. **Start** shows the margin needed and the funds first, and warns when they fall short. Zerodha's figure needs a Kite login (in paper too) and the desk's own kite-mcp-server (`deploy/kite-mcp`), which adds the margin calculator; with any other Kite server the desk uses its estimate (the same as the backtest's: SPAN, exposure and net premium, with SEBI's extra 2% on a sold index leg on its expiry day) and says so. Zerodha's own check at order time decides.

**Price checks before entry.** Just before entering, the algo takes one snapshot of every leg's buyers (bid), sellers (ask) and last price from Kite, and holds the entry if:

- a leg has no buyers or no sellers, or its quote has not updated for a minute;
- the gap between buyers and sellers is more than **5% of the price** (a gap of 4 ticks or less always passes, so cheap far options are not blocked);
- options are out of strike order: a further-out option must be cheaper than the one next to it, and by no more than the strike gap (on 2 Dec 2026 a sold 25450 PE showed an old last price of ₹139.75 while the 25500 PE was ₹238.90, ₹99 apart for strikes 50 apart);
- buying at the sellers' price and selling at the buyers' price starts the trade down by more than **25% of the maximum loss**.

A held entry is checked again every 20 seconds and goes ahead once prices are fine; if they stay bad for 5 minutes, the entry is skipped for the day and the Activity says why. Both limits are under **Advanced settings** (0 turns the second one off). **Preview entry now** shows the buyers' and sellers' prices and any check that would hold the entry. A Kite server that gives no quotes gets only the strike-order check, on last prices.

**Fill prices.** Paper buys fill at the sellers' price (ask) and paper sells at the buyers' price (bid), as a real order would, not at the last price. Live orders are limit orders at the ask (buy) or bid (sell) plus the **Limit price buffer %**. Bought legs go first and sold legs only after every bought leg has filled. An entry leg not filled by the next check (about 20 seconds) is cancelled and sent once more at the new price; if that does not fill either, the entry is given up and the legs already bought are sold. Open legs are valued at the last price, or at the middle of bid and ask when the last trade is outside them, so an old trade cannot trip the maximum loss or target.

**Margin calculator** (F&O tab). Add legs (an index, F&O stock or MCX metal, the expiry, Call, Put or Future, the strike, Buy or Sell, lots) and press **Work out margin** for Zerodha's margin: the total with the hedge benefit, what the legs would need as separate orders, and the benefit, against your funds (Kite's in live, paper cash in paper). **Breakdown by leg** shows SPAN, exposure and premium for each. The product (carry forward or intraday) is under **Advanced**. Your open positions are not counted. It needs a Kite login and the desk's kite-mcp-server.

**Before you go live**

- Option prices come only from Kite, so a **paper** F&O algo needs Kite connected too.
- **Static IP.** Since 1 April 2026, Zerodha accepts API orders only from a static IP registered on your Kite Connect app (developers.kite.trade → your app → **IP Whitelist**, up to two IPs, one change a week). Orders go out from the machine running kite-mcp-server, so register that machine's public IP, or run kite-mcp-server on a server with a static IP and point the desk's MCP settings at it. An order from another IP is refused, and the algo's Activity says so.
- **Rate.** Kite allows at most 10 API orders a second. The desk keeps live orders under 8 a second.
- **Daily login.** Kite signs you out every morning. Live F&O algos are included in the *Log in to Kite* alert.
- Futures orders are held to your **Max order value** by about 12% of the contract value (their margin). One NIFTY lot needs about ₹2 lakh, so raise the limit before trading futures.
- Every opening leg counts towards **Max orders per day**: a four-leg condor uses four.
- Close in-the-money legs before 15:30 on expiry day: every leg is closed at the exit time on its expiry day for this reason.

#### Breakeven alerts

On for every option strategy algo, paper and live; untick **Breakeven alerts on Telegram** in the algo's form to stop them. The messages need **Send alerts to Telegram** on in Settings, and are always kept in the alert log and the algo's Activity.

1. **Breakevens set**: sent once every leg has filled. The breakevens come from the prices your orders really got, with charges paid so far.
2. **Near a breakeven**: the index is within the distance you set. Left empty it is 25 points on NIFTY, 0.1% of the level on other indices (about 85 on SENSEX at 85,000) and 0.25% on stocks and metals.
3. **Reached a breakeven**: the index is on it or past it. A gap that jumps straight over the near distance still sends this one.

- **They are breakevens at expiry.** Reaching one early does not mean the position is at zero now: the options still hold time value, and volatility moves their prices. Each near and reached alert also gives the P&L now.
- **Legs on different expiries** (calendars, diagonals): the breakevens are estimates at the earliest expiry. They move with volatility, so they are worked out again on every check and marked "about".
- When a leg closes, is added or enters at its own time, the breakevens are worked out again. A message says so if they moved by more than the near distance.
- An index hovering at a level does not repeat the alerts. The pair is ready again once the index has moved twice the near distance away, and the same alert is not repeated within 15 minutes.
- Prices are checked about every 20 seconds while the algo is running, so a spike that comes back between two checks can be missed. A stopped algo is not watched.
- The alerts only inform. They never close anything: use a maximum loss or stoploss for that.

### Overnight option buying (paper and live)

**Algos → Overnight buying.** Buys an index option on your own rule and sells it on a later morning. It trades on the **paper** account, or with **real money** at Kite once you switch it to Live (see [Overnight buying with real money](#overnight-buying-with-real-money)). Paper trade it first.

The line above **Save** says your setup in words as you change it. What you can set:

| Part | Choices | Original setup |
|---|---|---|
| Index | NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, SENSEX | NIFTY |
| Calls or puts | Both, calls only, puts only | Both |
| Expiry | Nearest, the one after it, monthly, next monthly. Never an option that expires the same day | Nearest |
| Choose the option at | 09:15 to 15:20 | 09:20 |
| Choose by | **Option price**: closest to your price, inside your lowest and highest. **Strike**: at the money, up to 25 strikes out of or 10 in the money | Price ₹62.5, ₹50 to ₹75 |
| Buy when the price | Rises by % or ₹, falls by % or ₹, or straight away | Rises 50% (₹60 → ₹90) |
| Last buy at | Up to 15:29 | 15:29 |
| Stoploss | % or ₹ below the buy price (never more than 95% below it) | 50% |
| Target | None, or % or ₹ above the buy price | None |
| Otherwise sell | 1 to 5 trading days after buying, 09:15 to 15:15 | Next trading day, 09:25 |
| Buy on | Any weekdays | All |
| Days to skip | Close to expiry; after a jump in India VIX; India VIX outside your range | 1 day left; VIX rose over 5% |
| Limits | Only one buy a day; no new buys after a stoploss that day | Both off |

How it runs:

- Each side is bought at most once a day. The stoploss and the target are watched the same day and until the option is sold.
- **An open trade keeps the stoploss, target and selling time it was bought with.** A change of the setup is for new buys. The **Open trades** table shows when each one is sold.
- Once the day's options are chosen, their buy prices stay for that day. If you change the setup after that, the page says the new options start on the next trading day. Moving **Choose the option at** to a time still ahead, before anything was bought, chooses them again today.
- The target counts when buyers pay it, not on one stray trade.
- A buy whose option expires before the selling day is skipped.
- **Back to the original setup** fills in the original rules; press **Save** to use them.
- **Backtest this setup** runs what is in the form over past days (see below).
- To hold **stock** options or option **strategies** overnight, or buy and sell futures, use the overnight schedule of F&O algos.

- Paper buys fill at the sellers' price (ask) and sells at the buyers' price (bid). Each trade keeps the trigger price, the price seen when it was reached and the fill, so a month of paper trading shows the real slippage.
- The position is carried overnight (NRML). The kill switch and the journal apply. Your **trade window** in Settings (09:30 to 15:00 by default) still limits its buys; the page warns when it does. Widen the window if you want buys until 15:29.
- The desk must be running from the time the options are chosen until they are sold: a server always is; the desktop app must be open.
- **What the research found, for the original setup only.** No other setup was tested, and the page says so when yours differs. On modelled option prices from February 2019 to December 2026 it made money every year, but the ten best trades made 44% of the profit, and a check on real 2026 option prices found a smaller profit than the model. The page's own backtest on real 1-minute NIFTY prices (2 January 2024 to 15 August 2026, 1 lot) made ₹74,383 on 214 trades. Five of those were sold at an estimated price; the other 209 made ₹49,170. It lost ₹36,792 in 2026, and without its five best trades it lost ₹55,138 in all. Paper trade it for a month and compare before trusting it.
- **Price checks (paper and live).** When the buy price is reached, the buy waits while the sellers' price is more than **10%** above the buy price (a jump straight through it is not chased; it buys if the price comes back under that), or while the gap between buyers and sellers is wider than **5%** of the price. The **Today** table says why a buy is waiting. Both are under **Advanced**.

#### Backtest your overnight setup

Press **Backtest this setup** beside Save. It runs the setup in the form, saved or not, minute by minute with the same rules that trade it on paper and live.

- **Real option prices.** For NIFTY (from 2021) and SENSEX (from 2024), download them once under **Option Simulator → History data**. They hold the nearest weekly expiry and about 10 strikes on each side of the index. Days this app recorded itself are used too, for any index.
- **Days to test.** *Only with stored option prices* buys on real prices alone. *All days* also estimates missing prices from the index and India VIX; it needs a Kite login for past index candles. An estimate can be well off for cheap options.
- A trade sold after its option left the stored strikes is sold at an estimate. The **Prices** table keeps those trades apart.
- With stored prices only, buys on expiry day are mostly not tested: they use next week's expiry, which the download does not hold.
- **Slippage** is taken off every buy and sell, because past prices have no buyers' and sellers' prices. The largest buyer-seller gap rule is not tested for the same reason.
- Each minute has one price, so a stoploss or buy price touched only inside a minute is missed. Charges and lot size are today's.
- Look at **Without the 5 best** and at each **Year** before trusting the total: buying cheap options often makes all its money in a few trades. Trying many setups until one looks good finds luck, not an edge.

#### Overnight buying with real money

Set **Mode** to **Live · real money**, enter a **Daily loss limit** in rupees, type **TRADE OVERNIGHT LIVE** in the box that appears and press **Save**. It is refused, with the reason on the page, unless:

- **Live trading** is switched on in **Settings**,
- you set a daily loss limit above ₹0,
- you are logged in to Kite with **Kite Connect** (your own app, from your registered static IP address). It must be able to read quotes, change and cancel orders and place GTTs.

From then on every new buy is a real order. Trades already open keep the mode they were bought in. Switching back to Paper needs no phrase.

What it does with real money:

1. **Buy.** A LIMIT order at the sellers' price plus 2 ticks (₹0.10), never above 10% over the buy price. It needs real buyers and sellers in the order book: no last-traded-price guesses. If it has not filled in 15 seconds it is moved once to the new sellers' price, then cancelled. A part fill is kept as the trade. A cancelled buy is not tried again that day for that side.
2. **Stoploss at Kite.** As soon as the buy fills, a **GTT stoploss** is placed at Kite: it triggers at the stoploss and sends a sell 5% below it (so a fast fall still fills). The GTT stays at Kite overnight, so the trade is protected when this app is closed, the computer is off or you are not logged in. While the GTT is active the app does not sell on the stoploss itself. When the GTT fires, the app follows its sell order to the fill and records the real price. If the GTT cannot be placed you get an alert and the app watches the stoploss only while it runs: place a stoploss at Kite yourself before closing the app.
3. **Sell** at your selling time (9:25 next day in the original setup), at your target, and when you press **Exit**. Kite holds only the stoploss: **the target works only while the app runs**. The app first deletes the GTT (so there is never a second sell), then sends a LIMIT sell at the buyers' price minus 2 ticks. Not filled in 10 seconds: moved 2 ticks lower, again and again, with an alert after 5 moves. If the GTT cannot be deleted, no sell is sent and it tries again.
4. **Daily loss limit.** Live trades closed today plus open live trades valued at the buyers' price. When that loss reaches your limit, no new live buy is made that day; open trades keep their GTT stoploss and their selling time.

Things to know before using real money:

- One NIFTY lot (65) of a ₹90 option is about ₹5,850, plus charges. Your **Biggest order** and **Orders a day** in Settings → Trading rules apply. The kill switch stops new buys, not the sells.
- Kite must be logged in when the options are chosen, through the day (to buy) and at the selling time. The GTT protects the stoploss without a login; the sell does not happen without one, and is made as soon as you log in.
- A price that opens below the stoploss is sold by the GTT near the opening price, which can be far below the stoploss. A GTT sell that does not fill at its limit stays open at Kite: check Kite's order book when you get a "GTT stoploss fired" alert.
- Alerts and Telegram say **(LIVE)** for every real buy and sell. **Results** shows paper and live trades separately; the **Mode** column marks each trade.
- Tested only against a simulated Kite, not yet with real orders: start with 1 lot.

### Crypto algos on Delta Exchange India

Algos → **Crypto (Delta)** runs one strategy on one Delta Exchange India perpetual future: BTCUSD, ETHUSD, gold as **XAUTUSD** or **PAXGUSD** (1 contract = 0.001 troy ounce), or any other perpetual Delta lists. It runs around the clock, weekends too.

1. **Settings → Broker → Delta Exchange India.** Paste the API key and secret from india.delta.exchange → Account → API Keys. Give the key **Trading** permission and whitelist the IP address of the computer or server the desk runs on; Delta refuses the key from any other address and the error names the address it saw. Keys from Delta Global do not work. Keys from Delta's demo account work only with **Testnet** ticked. Enter **Delta's rupee rate** (rupees per US dollar, from Delta's deposit or wallet screen). Paper algos need no key.
2. **Algos → Crypto (Delta) → New crypto algo.** Pick the contract, strategy and candle. **Trade**: Buy only, Sell (short) only, or Buy and Sell (short), which is long on a buy signal and short on a sell signal. **Budget** is the margin in rupees; with **Leverage** it decides the number of contracts, shown under the box. A budget below one contract's margin is reported, never rounded up.
3. **Exit rules.** Stoploss and Target are % of the entry price: at 5x leverage a 1% move is 5% of the margin. The form shows both in rupees. A stoploss that would come after liquidation is refused. The **Daily loss limit** (₹) closes the position and stops new trades until midnight.
4. Start on **Paper**. Paper fills at Delta's mark price and pays Delta's taker fee plus 18% GST. Funding is not simulated.

How it trades: the algo reads each finished candle from Delta and opens a trade only on a **new** signal. A signal that has already stood for a while is not bought, and neither is one missed while the desk was off. An exit or opposite signal closes the position whenever it is seen. Live, the Stoploss and Target are placed on Delta as the position's bracket, so Delta closes the position even with the desk off. If Delta refuses the bracket, the desk watches the mark price and closes the position itself. A close done on Delta is booked on the next check.

Live safety: Settings → Trading rules → Allow live orders must be on, and you type the arming phrase. Delta keeps one position per contract, so only one live algo may trade a contract. Do not trade that contract by hand: the algo compares its position with Delta's on every check and stops if they differ. Run live algos on one desk only (the server or this computer). P&L is shown in rupees at the rate in Settings. Crypto gains are taxed at 30% with 1% TDS, and losses cannot be set off. Ask your CA how futures are treated.

**Delta elsewhere in the app.**
- **Charts → Delta India.** Delta perpetuals (BTCUSD, ETHUSD, XAUTUSD, PAXGUSD and the rest), priced in US dollars. The forming candle streams live from Delta's WebSocket (1m to 1D; the weekly chart refreshes every 15 seconds). Charts always show the real market, even with Testnet ticked. Replay is not available for Delta yet.
- **Backtest → Crypto futures on Delta Exchange.** Tests a strategy on Delta's own candles with the same rules as a crypto algo: new signals only, Stoploss and Target on later candles' high and low (the Stoploss counts if both are inside one candle), Delta's fee plus GST, P&L in rupees. Funding is not included. **Create crypto algo from this** fills the algo form with the same settings, in Paper mode.
- **Trade from the Delta chart, paper.** In paper mode the chart's trade ticket buys, sells and short sells Delta perpetuals with practice rupees (₹1 lakh to start, 10 times leverage, Delta's fee plus GST, market and limit orders, Stoploss and Target you can drag). The quantity is in coins and must be whole contracts (BTCUSD: 0.001 BTC a contract). The paper book shows under the chart. Funding is not charged.
- **Trade from the Delta chart, live.** In live mode (and with live trading on in Settings) the same ticket sends real market orders to your Delta account. Sell opens a short or reduces a long. Review shows contracts, value in rupees and fee; type the phrase shown (for example `BUY 3 BTCUSD`) to send. Delta holds the Stoploss and Target on the whole position (on the mark price). **Close** in the list closes the whole position and cancels its Stoploss and Target. A contract that a live crypto algo trades is refused here, because Delta keeps one position per contract.
- **Option algos.** In Algos → Crypto (Delta), set **Instrument** to *Options*: the strategy still reads BTCUSD or ETHUSD candles, but a Buy signal buys a call and a Sell signal buys a put (at ATM, or a strike in or out of the money), on the nearest expiry at least the hours you set away. The budget is the premium spent per trade, so it is the most a trade can lose; Stoploss and Target are % of the premium. Live buys at the best ask and sells at the best bid with orders that fill at once or cancel, and Delta holds the Stoploss and Target. A held option is sold an hour before expiry. These algos only buy options; they never sell (write) them. There is no backtest for option algos yet: the desk has no past option prices to test on.
- **Crypto options** (its own page in the menu). Delta's BTC and ETH options: pick the coin and expiry to see the chain (bid, ask, IV, delta and open interest for each strike; options expire at 17:30 IST). **Quick trade** buys or sells the ATM call or put (or 1 to 2 strikes away) for the contracts you enter, with a Stoploss and Target as a % of the premium. Press an Ask in the chain to add a Buy, or a Bid to add a Sell, to the **strategy**: it shows the payoff at expiry, max profit, max loss and breakevens in rupees, and **Place these orders** sends them one by one. In Paper mode everything goes to a practice options book (₹1 lakh; a written option holds its premium plus 10% of the spot value as margin, an estimate). In Live mode each order goes to Delta at the best ask or bid, fills what it can at once and cancels the rest; type the phrase shown to send it. Delta's option fee is a share of the notional, capped at a share of the premium, plus GST. Selling an option can lose far more than the premium.
- **Crypto P&L** (its own page in the menu). Booked P&L of the crypto algos, paper and live, today and in total, and the P&L of the chart and options paper books. With a Delta key it also shows your Delta wallet, open positions with open P&L, margin and liquidation price, and the latest fills with fees.

---

### Automation: Python scripts, API keys and webhooks

The **Automation** page lets things outside TradeSetu place orders: your own Python strategies, TradingView and ChartInk alerts, Amibroker or Excel. Every such order goes through the same checks as yours: kill switch, the Live trading switch, trade window, order value, orders a day and the daily loss limit. Nothing comes in until you tick **Allow orders from outside**.

- **Approval.** By default a LIVE order from outside waits until you press **Approve**, in the app or on the Telegram message (when Telegram control is on). Paper orders go at once. Not approved within the time you set (5 minutes by default), it lapses and nothing is sent. You can make every order wait, or none.
- **Orders a minute.** One source (one key, one webhook, one script) may send at most this many orders a minute, so a script stuck in a loop is stopped after a few orders.
- **Python scripts.** Press **New script** (it starts with an example) or **Upload .py file**. In the script, `from desk.sdk import TradeSetu`, then `desk = TradeSetu()`, `desk.quote("NSE:TCS")`, `desk.candles("NSE:TCS", "5m")`, `desk.buy("NSE:TCS", 1, product="MIS")`, `desk.sell(...)`, `desk.positions()`. Orders are paper unless you write `mode="live"` and tick **May place LIVE orders** for that script. Start and stop it by hand, or set a schedule (IST, chosen weekdays, trading days only). `print()` goes to its **Log**. Secrets you add reach the script as environment variables and are kept encrypted.
  - A script gets no broker keys, but it is still code running on your computer: run only code you have read.
  - The desktop app runs scripts on its own bundled Python: they can import pandas, numpy and httpx, not packages from pip.
  - On a hosted server scripts are off unless whoever runs the server sets `DESK_ALLOW_SCRIPTS=1`. The phone app shows and controls scripts that run on the server or desktop it is connected to.
- **API keys.** For programs on your side. A key is shown once; copy it then. Send it in the `X-API-Key` header to `/api/v1/` (ping, quote, candles, positions, funds, orders, order). A key is paper only unless you tick **May place LIVE orders**.
- **Webhooks.** Each webhook has a secret URL: paste it into the TradingView alert's Webhook URL, or ChartInk's. The webhook fixes the account (paper or live), product and quantity (or an amount in rupees per order). TradingView message: `{"action": "{{strategy.order.action}}", "symbol": "{{ticker}}", "exchange": "NSE"}`. ChartInk sends its stocks; each gets the action you chose (Buy, Sell, Short, Cover). The same alert again within 30 seconds is ignored. Webhooks need TradeSetu reachable from the internet, so they work with the hosted desk, not the desktop app alone.

## 9. Trade: orders, GTT, Kite

![Trade section](img/15-trade.png)

### Connect Zerodha (once a day)

1. Open **Trade**. Press **Connect** if the Kite pill says *not connected*.
2. Press **Log in to Kite**, open the link, sign in at Zerodha.
3. Come back and press **Refresh**. Your funds, holdings, positions and today's orders appear.

A green line at the top of the panel, "Kite market data is working", confirms your API key is on the paid Kite Connect plan. A yellow line means Kite refused to serve candles: charts will not load and the desk falls back to delayed data elsewhere. The plan belongs to the API key the desk was installed with (`KITE_API_KEY` in the server settings), so make sure that key is the paid one.

Zerodha ends the session at 6 AM every morning, so log in once each trading day. With your own Kite Connect key saved (Settings → Broker), that one login carries over app and server restarts; the Trade tab says until when you are logged in.

### Place an order

![Order review](img/13-order-review.png)

1. Choose **Paper** or **Live** in the top bar.
2. Fill the ticket: symbol, **BUY** or **SELL**, quantity.
3. **Product**: *CNC* to hold the shares, *MIS* to buy and sell the same day.
4. **Type**: *LIMIT* (you set the price; recommended) or *MARKET*. *SL* and *SL-M* are stop orders for live trading.
5. **Get price** shows the last price.
6. Press **Review order**. The desk shows its checks, the order value and the charges.
7. Type the phrase shown, for example `BUY 10 INFY`, and press **Place**.

The confirmation works once and expires after two minutes.

### Size by risk

Decide the loss you accept before the quantity. On the ticket, fill **Stoploss ₹** (where the trade is wrong), optionally **Target ₹**, and **Risk % of capital** (from Settings), then press **Work out quantity**. The desk:

- sets the quantity so that hitting the stoploss loses that share of your capital, charges included, rounded down;
- caps it at your capital and your maximum order value, and says when it did;
- fills **Then stoploss %** and **Then target %** to match, for the GTT after a delivery buy;
- with a target, shows the gain against the risk and the win rate the trade needs to pay over time. A target twice as far as the stoploss pays if more than about a third of such trades reach it.

Example: capital ₹10,00,000, risk 1% (₹10,000), entry ₹1,000, stoploss ₹950. Each share risks ₹50, so 200 shares would risk ₹10,000; the charges take a few shares off, and the desk suggests about 195.

**Review order** shows the loss if the stoploss hits. Fill **Setup** and **Why this trade** too, and the plan goes to your trade journal when the order is placed.

Paper orders fill immediately at the last price. A real order may fill partly, later, or not at all; "sent" is not "filled". Check **Today's orders**.

### Target and stoploss on a buy

Fill **Then target %** and **Then stoploss %** on a delivery (CNC) buy. After the buy is placed, the desk prepares the matching GTT and shows it for your confirmation:

![GTT review](img/14-gtt-review.png)

### GTT orders

A GTT (Good Till Triggered) waits, for up to a year, until the price reaches your trigger. Then Zerodha sends a limit order.

| Type | Use it to |
|---|---|
| **Single trigger, BUY** | Buy if the price falls to (or rises to) a level. |
| **Single trigger, SELL** | A stoploss or a target on shares you hold. |
| **Target + stoploss (OCO)** | Both at once. When one triggers, the other is cancelled. |

To place one: fill the **GTT order** form, press **Review GTT**, type the phrase (for example `GTT SELL 10 INFY`), and place it. The list below shows every GTT with its status; **Cancel** removes an active one.

Know this about GTTs:

- A triggered GTT sends a **limit** order. In a sharp fall the price can jump past it and the order stays unfilled.
- GTTs are for delivery (CNC) and futures (NRML), not for intraday (MIS). A sell GTT on shares needs the shares in your demat when it triggers.
- Zerodha rejects a GTT whose trigger is within 0.25% of the current price.
- A GTT can trigger at any time the market is open, including before your trade window.
- Paper GTTs are checked about every 20 seconds during market hours and fill in full.

### Paper account and journal

**Paper account** shows the pretend cash and holdings; **Reset** starts it again. **Order journal** lists every order and GTT the desk has sent, with who sent it (*manual*, *algo:…*, *scanner*) and the result.

### Pro Scalper: quick option trades from the index chart

**Pro Scalper** (its own page in the menu) is for fast intraday trades. You watch the index chart and buy its call (CE) or put (PE) with one press, with a stoploss and target already set. It also trades the index future, and a stock's options, future or shares. Everything here is **intraday (MIS)**: whatever is still open at the square-off time in Settings is closed.

**Before you start**

1. Log in to Kite (Trade tab). Prices come from Kite's live stream (your own Kite Connect key in Settings and today's login); the pill at the top says *Kite live stream* when it works, and *No live stream · every few seconds* when the screen has to ask for prices instead.
2. Press **Settings** on the Pro Scalper page and set your **Daily loss limit (₹)**. Live trading cannot be armed without it.
3. **Arm** the screen for the account you use (Paper or Live at the top). Arming lasts until the next day. Paper arms with one press. Live needs **Allow live orders with real money** on in Settings, the live stream working, and you type `ARM PRO SCALPER`. **Disarm** turns quick orders and keys off.

**Place a trade**

1. Pick the index (NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, SENSEX) or a stock at the top. The chart shows 1, 5 or 15-minute candles of the **Spot** (index) or the **Future**.
2. Pick the **Expiry**. The **CALL (CE)** and **PUT (PE)** boxes each keep their own strike and lots. **Follow ATM** keeps the strike the same distance from the at-the-money strike as the index moves; **Fixed strike** keeps the strike you chose. **−** and **+** change the strike and the lots. You can also press a price in the **Option chain** to pick that strike.
3. Type the **Stoploss** and **Target** (choose how they count under *Stoploss & target in*, below).
4. Press **Buy CE** or **Buy PE**. With **Ask before each order** on (the default) a short check shows the contract, price and levels first. The line under the boxes shows what you will pay and where the stoploss and target land.

**Sell CE** and **Sell PE** sell an option first (option writing). A sold option can lose far more than the premium you receive; use them only if you know this trade. They have no keyboard key unless you switch it on in Settings.

**Stoploss & target in** picks how your two boxes count. Only one way is used per trade, so with a premium choice the index levels do nothing.

- **Index points**: levels on NIFTY (or the underlying), drawn on the chart. Stoploss 20 on a CE buy at NIFTY 24,500 exits at 24,480.
- **Premium points**: points from your buy price on the option itself. Buy at 100 with stoploss 20 and target 50: exits at 80 or 150.
- **Premium price**: type the premium itself. Stoploss 80, target 150. The order is refused if the stoploss is not below the ask (or the target not above it), so it can't close the moment it opens. The CE and PE buttons share the boxes, so prices typed for a CE are refused on a cheaper PE. Entry triggers can't use it (the contract is only known when the trigger fires): use premium points there.
- **₹**: rupees of loss or profit on the whole trade.

With either premium choice the ticket shows where the stoploss and target land at the current ask. On an open trade, **Edit SL/Target** sets both as premium prices; this also switches a trade that had index levels to the premium. On live trades the exchange safety stoploss is kept beyond your premium stoploss, so it never exits first.

**How orders fill.** Buys go at the best sellers' price (ask) and sells at the best buyers' price (bid). Paper fills at those prices too, with full charges, not at the last traded price. A live order that does not fill at once is moved to the new best price a few times and then cancelled. An exit keeps trying every 2 seconds until it fills, and you get an alert if it is refused. A large order is split into parts the exchange accepts (freeze quantity).

**Safety stoploss at the exchange.** Each live trade also gets a stoploss order placed at the exchange (30% of the premium away for options, 1.5% for futures and shares, under **Advanced**). It protects the trade even when the desk is closed or loses its connection. Your own stoploss always sits closer, so it acts first. When the desk exits, it changes that same order into the exit, so there is never a second sell.

**Open trades.** Each trade shows the contract, side, lots, average price, current price, stoploss, target and **P&L after charges**.

- **Edit SL/Target** changes the stoploss and target as premium prices.
- **Exit** closes one trade; **Exit all** closes every trade.
- **Cancel waiting orders** removes orders that have not filled and waiting levels.
- **Exit & flip** closes the last trade and at once opens the same size the other way: a CE becomes a PE and a PE a CE (bought stays bought, sold stays sold); a future or share you bought is sold. Your limits are checked first: if the new trade would be refused, nothing is done and the trade stays open.

**Buy or sell when the index reaches a level.** Choose **What** (Buy CE, Buy PE, Sell CE, Sell PE, Buy future, Sell future), the level (type it, or **Pick on chart** and click the chart), the **Strike** (*ATM then*, the at-the-money strike when the level is reached, or *the strike picked now*), **Lots**, **Most I'll pay** (an ask above it is not bought) and **Confirm on** (*first touch*, or a *1-minute close* past the level). Press **Add**. The desk watches every price and places the order once. Waiting levels end at the square-off time. For these orders set the stoploss and target in index points or premium points: the contract is known only when the level is reached.

**Likely premium at a price.** Move the cursor over the chart: a small box shows what your CE and PE would likely cost if the index (or the future, when the chart shows it) were at that price: for example *If NIFTY 50 is 25,900 (+80): 25,900 CE ≈ ₹112 (₹104–121)*. The strike is the one each box would trade there (with **Follow ATM**, the ATM strike at that price plus your offset). While more than an hour of trading is left it also shows the price *in 1 hr*, because waiting for a level costs time value, most of all near expiry. A level typed under **Buy or sell when the index reaches a level** gets the same estimate below the form. It is an **estimate, not a quote**: it reads each strike's implied volatility from the option chain's current prices and counts time to expiry in trading sessions, not calendar days. The range in brackets is there because volatility moves with the price (on a sharp rally call premiums often stay cheaper than the estimate, on a sharp fall put premiums dearer). Use it to choose a strike and a sensible **Most I'll pay**, not as the order price; the order itself still goes at the real ask when the level is reached.

**Limits (Pro Scalper → Settings)**

| Setting | Default | What it does |
|---|---|---|
| **Daily loss limit (₹)** | not set | No new trade after today's loss reaches it. Live needs one. |
| **Close open trades when the daily loss limit is reached** | on | Also closes what is open at that moment. |
| **Most lots in one order** | 2 | |
| **Most open lots at once** | 4 | |
| **Most trades a day** | 0 (no limit) | Settings → Trading rules → Orders a day still counts; a split order counts each part. |
| **Pause after this many losses in a row** | 3, for 10 minutes | A short break after a run of losing trades. 0 never pauses. |
| **Ask before each order** | on | |

The kill switch, trade window, maximum order value and orders a day in Settings apply to Pro Scalper too. **Advanced** holds the exchange safety stoploss, how live orders are priced and moved, a spread check that refuses an entry when buyers and sellers are too far apart, the freeze quantity for contracts the desk does not know, and whether index levels fire on the first touch or a 1-minute close.

**Keyboard keys** (on once armed, desktop only):

| Key | Does |
|---|---|
| Shift + ↑ / Shift + ↓ | Buy CE / Buy PE |
| Alt + Shift + ↑ / ↓ | Sell CE / Sell PE (only if switched on in Settings) |
| [ and ] | CE strike down / up |
| ; and ' | PE strike down / up |
| + and − | More / fewer lots |
| R | Exit & flip the last trade |
| X, then X again | Exit all |
| Esc | Cancel waiting orders |

**Strategies.** **Strategy** at the top can show a set-up on the chart: **Previous Day Breakout** (NIFTY) or **EMA Retest** (NIFTY or BANKNIFTY). See [Previous Day Breakout](#previous-day-breakout-nifty-option-buying) and [EMA Retest](#ema-retest-nifty-or-banknifty-option-buying).

**My strategy.** **Strategy → My strategy** runs a strategy you built in [Strategies](#strategy-builder-timeframes-levels-price-action-stoploss-and-target) on NIFTY, BANKNIFTY or SENSEX candles (1, 3, 5 or 15 minutes). A Buy signal buys the call (CE), a Sell-short signal buys the put (PE), at the strike you choose (ATM, or up to 5 steps away), with your lots.

- It reads finished index candles and uses the same steps as Backtest: the same signal, the same order level, one trade at a time.
- The stoploss and target come from the strategy's *Entry, stoploss and target* part and are held on the index. The strategy's Sell rules close the trade too.
- **When the entry is due**: **Only show** (a mark on the chart), **Ask me** (press **Take it** or **Skip**), or **Place by itself**. Place by itself works on paper. For live money it needs Pro Scalper armed for live and **Place live trades by itself** switched on (it asks you to confirm); **Switch off** stops it.
- **Advanced**: first entry time (09:20), last entry time (15:00) and square-off time (15:15).
- Pro Scalper's own limits (armed for the day, daily loss limit, most lots) apply to every trade.

**From Telegram.** Option buys and presets sent from Telegram are placed by Pro Scalper, so arm it for that account first. See [Control from Telegram](#control-from-telegram).

**Closed today** lists each closed trade with its result after charges.

---

## 10. Analyze: the AI agents

![Analyze](img/02-analyze.png)

A team of AI agents (technical, sentiment, news and fundamentals analysts, bull and bear researchers, a trader, a risk team and a portfolio manager) studies one stock and gives a rating: Buy, Overweight, Hold, Underweight or Sell.

1. Set up an AI model in Settings.
2. Open **Analyze**, enter a symbol and a date, press **Run analysis**.
3. Watch the activity log. A run takes several minutes.
4. Read the decision and the reports. A suggested order is shown; **Open in order ticket** copies it to the Trade section, where you still review and confirm it.

The rating is a language model's opinion. It can be wrong, and two runs can disagree. Use it as one input, never as an instruction.

---

## 11. Your daily routine

**Before 09:15**

1. Sign in to the desk.
2. **Trade → Log in to Kite → Refresh**. The Kite pill should say *trading*.
3. Glance at **Algos**: none should say *Blocked*.
4. Using Pro Scalper? Open it and **Arm** it for the day (paper or live).

**During the day**

- Daily algos send their queued orders at 09:30. Intraday algos trade from 09:30 to 15:00 and sell at 15:00.
- The scanner follows its GTTs if **Run live** is ticked.
- Check the **Order journal** and Kite's own order book once or twice.
- Pro Scalper stops new trades at its daily loss limit; respect the pause after a losing run.

**After 15:30**

- From 15:50 daily algos read the day's candle and queue tomorrow's orders.
- Run the **Scanner** for new breakouts and place the GTTs.

**If you will be away:** stop your live algos. They cannot trade without the morning Kite login anyway, and you will not be there to notice a problem.

---

## 12. Going live: checklist

1. Backtested the strategy on at least three stocks and two different periods.
2. Ran it as a **paper** algo for a few weeks and read its Activity log.
3. In the Kite Connect developer console, registered your server's fixed IP address (required by SEBI for orders sent through an API).
4. Kite pill shows **trading**, not *read-only*.
5. Set small **risk limits** in Settings: a low max order value and few orders a day.
6. Ticked **Allow live orders with real money**.
7. Started with one algo and a small budget.
8. Know where the **Kill switch** is.
9. Set a **Daily loss limit** in Settings, and in Pro Scalper → Settings if you use it.
10. Tried each new tool on **Paper** first, above all those still marked *(tested on practice data only)* in [What's new](#whats-new-20-november-to-10-december-2026).

---

## 13. When something goes wrong

| What you see | What to do |
|---|---|
| "New buys are taken only between 09:30 and 15:00" | You are outside your trade window. Wait, or change it in Settings. |
| "The market is closed" | NSE trades 09:15 to 15:30 on weekdays. Check the top bar: **Holiday** means the day is in your holiday list. |
| The kill switch turned itself on | The daily loss limit was reached. See the alert on the P&L screen. Turn the switch off in Settings when you are ready. |
| Telegram test says "chat not found" | Open your bot in Telegram and press Start, then test again. Check the chat id is your own numeric id. |
| The authenticator code is refused | Check your phone's clock is set automatically. Each code works once; wait for the next one. |
| "Kite needs a login" | Trade → Log in to Kite → Refresh. |
| "Charts use Kite's data …" | Connect and log in to Kite. If it still fails, your Kite Connect key may be on the free Personal plan, which has no candles; upgrade it, or switch on the Yahoo fallback in Settings. |
| AI Analyze fails with "Could not reach the AI service" | The Endpoint URL in Settings is wrong or not reachable from the server. Press **Test AI connection** and follow what it reports. |
| Sector cards say "Loading prices…" | The first load takes several minutes. A stock that stays unpriced has no data in the feed; remove it from the sector. |
| "The connected Kite server is read-only" | The desk is connected to Zerodha's hosted server, which cannot place orders. See DEPLOY.md for the self-hosted Kite server. |
| "Order value … is above your limit" | Lower the quantity or raise *Max order value*. |
| "A buy limit … would not fill now" (paper) | The paper account keeps no waiting orders. Use a price at or above the last price, or a GTT. |
| "no price history" / "no candles" | Check the symbol. Use the NSE symbol. Intraday data covers a limited period. |
| Algo says "Blocked: candles are delayed" | Normal with Yahoo data in a live market. Use daily algos, or add Kite's historical data. |
| Algo says "waiting for a fresh entry" for days | The strategy has been in the same trend since you started it. It will act on the next new signal. |
| A scanner line says "bought, NO stoploss" | Place a stoploss yourself in the GTT form or in Kite. |
| "The desk's local service is not answering" (desktop app) | The desk's background service on your computer stopped. The app restarts it by itself within a few seconds and the page carries on; anything you were sending at that moment is not sent again, so check it went through. If the message stays, close and reopen the app, then send **Desk > Show backend log** (and `backend-previous.log` next to it, the run before) to find out why it stopped. |
| "The desk is not answering. Check your internet connection" (phone app, or desktop app on your server) | Your phone or computer cannot reach your server. Wait for a better connection, then reload. |
| An order shows as sent but you see no shares | It may not have filled. Check Today's orders and Kite. |
| Pro Scalper: "Set your daily loss limit … before arming live" | Pro Scalper → **Settings** → **Daily loss limit (₹)**, Save, then arm again. |
| Pro Scalper: "Live trading needs Kite's live price stream" | Save your own Kite Connect key and secret in Settings and log in to Kite today. Paper works without the stream. |
| "Opening a short position (writing an option or selling a future) is done only by an armed F&O algo" | The Trade ticket and option chain never sell what you do not hold. Use an F&O algo, or Pro Scalper for an intraday sale. |
| Overnight option buying bought nothing | Check the warning on its page: the Settings trade window (09:30 to 15:00 by default) refuses buys outside it, and the weekday, VIX and close-to-expiry skips may have applied. |
| The risk disclaimer shows again | Its text has changed since you last accepted it. Read it and accept again. |
| Anything looks wrong and you are unsure | Turn on the **Kill switch**, then check your positions in Kite itself. |

---

## 14. Words used in this manual

| Word | Meaning |
|---|---|
| **AMO** | After-market order: placed when the market is closed, sent at the next open. |
| **Ask / Bid** | Ask: the lowest price a seller wants now (you buy here). Bid: the highest price a buyer offers now (you sell here). |
| **ATM, ITM, OTM** | At the money (strike nearest the index), in the money (a call below it, a put above it), out of the money (the other side). |
| **CE / PE** | Call option (gains when the price rises) / put option (gains when it falls). |
| **Candle** | One bar of the chart: the open, high, low and close of a period (1 minute to 1 day). |
| **CNC** | Delivery: you buy shares and keep them in your demat. |
| **GTT** | Good Till Triggered: an order that waits for a price. |
| **Kill switch** | One switch in Settings that stops every new order; exits still work. |
| **Limit order** | An order with a price you will not go beyond. |
| **Lot** | The fixed number of shares or units in one F&O contract (NIFTY: 65). |
| **LTP** | Last traded price. |
| **MIS** | Intraday: bought and sold the same day. |
| **NRML** | Carry-forward F&O: kept overnight until you close it or it expires. |
| **OI** | Open interest: contracts still open in an option or future. |
| **OCO** | One cancels the other: a target and a stoploss placed together. |
| **Paper trading** | Trading with pretend money to test without risk. |
| **Premium** | The price of an option. |
| **R** | Your planned risk on a trade (entry to stoploss). +2R made twice what you risked. |
| **Slippage** | The difference between the price you expected and the price you got. |
| **Spread** | The gap between the ask and the bid. A wide spread costs you on every trade. |
| **Square-off** | Closing an intraday position before the day ends. |
| **Stoploss** | A price at which you sell to limit a loss. |
| **Target** | A price at which you sell to take a profit. |
| **Trade window** | The hours in which the desk accepts new buys. |
