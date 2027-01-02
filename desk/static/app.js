"use strict";
(() => {
  const TOKEN = document.querySelector('meta[name="desk-token"]').content;
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
  const inr = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
  const inr2 = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const rupees = (v, dp = 0) => (v == null ? "–" : "₹" + (dp ? inr2 : inr).format(v));
  const pct = (v, sign = true) => (v == null ? "–" : (sign && v > 0 ? "+" : "") + v.toFixed(2) + "%");
  const state = { app: null, mode: "paper", pending: null };

  // -- helpers ---------------------------------------------------------------

  function h(tag, attrs = {}, ...children) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === "class") el.className = v;
      else if (k === "text") el.textContent = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? "" : v);
    }
    for (const child of children.flat()) {
      if (child == null || child === false) continue;
      el.append(child.nodeType ? child : document.createTextNode(String(child)));
    }
    return el;
  }

  // No answer at all (not even an error) means the desk could not be reached. On this computer that is the local
  // service, which the desktop app restarts by itself within seconds if it stops; anywhere else it is the network.
  const LOCAL_DESK = ["127.0.0.1", "localhost", "[::1]"].includes(location.hostname);
  const NO_ANSWER_WAIT_MS = 60000;
  function noAnswer(sending) {
    if (!LOCAL_DESK) return new Error("The desk is not answering. Check your internet connection and try again.");
    return new Error(sending
      ? "Lost contact with the desk's local service while sending this. It restarts by itself: wait a few seconds, check whether it went through, then try again."
      : "The desk's local service is not answering. If this stays, close and reopen the app; Desk > Show backend log says why.");
  }

  // GET (reading) is safe to repeat, so it waits for the service to come back. Anything that changes something
  // (an order, a save) is never sent twice: it fails at once and says so.
  async function deskFetch(url, options) {
    const reading = !options.method || options.method === "GET";
    const until = Date.now() + (reading ? NO_ANSWER_WAIT_MS : 0);
    for (;;) {
      try { return await fetch(url, options); }
      catch (err) {
        if (Date.now() >= until) throw noAnswer(!reading);
        await new Promise((done) => setTimeout(done, 2000));
      }
    }
  }

  window.deskFetch = deskFetch;       // the Tools modules (open interest, order flow, Pro Scalper) use it too
  window.deskSaveBlob = (blob, name) => saveResponse(new Response(blob), name);   // a file made in the page (Option Simulator)

  async function api(path, { method = "GET", body } = {}) {
    const response = await deskFetch("/api" + path, {
      method,
      headers: { "X-Desk-Token": TOKEN, ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
    let payload = null;
    try { payload = await response.json(); } catch (err) { /* empty body */ }
    if (!response.ok) {
      const detail = payload && (payload.error || payload.detail);
      const error = new Error(typeof detail === "string" ? detail : `Request failed (${response.status})`);
      error.payload = payload || {};
      if (response.status === 401 && error.payload.signed_out) { window.location.replace("/login"); }
      throw error;
    }
    return payload;
  }

  // A file from the API. A plain link cannot send the request token the API needs, so the file is fetched with
  // it and handed to the browser from memory.
  async function download(path, fallbackName) {
    const response = await deskFetch("/api" + path, { headers: { "X-Desk-Token": TOKEN } });
    if (!response.ok) {
      let payload = {};
      try { payload = await response.json(); } catch (err) { /* not JSON */ }
      if (response.status === 401 && payload.signed_out) window.location.replace("/login");
      throw new Error(payload.error || `Download failed (${response.status})`);
    }
    await saveResponse(response, fallbackName);
  }

  // Save a fetched file under the name the server gave it. In a browser and the desktop app a link to the file in
  // memory does it. The phone app's WebView cannot save files: there the file goes back to the desk behind a
  // one-off link for a few minutes, and the app opens that link in the phone's browser, which saves it to Downloads.
  async function saveResponse(response, fallbackName) {
    const match = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") || "");
    const name = match ? match[1] : fallbackName;
    const blob = await response.blob();
    if (window.__deskNativeApp === "mobile") {
      let handed;
      try {
        handed = await fetch("/api/download/handoff", { method: "POST", body: blob, headers: {
          "X-Desk-Token": TOKEN, "Content-Type": blob.type || "application/octet-stream", "X-File-Name": name.replace(/[^\x20-\x7e]/g, "-") } });
      } catch (err) { throw new Error("The desk is not answering. Check your connection and try again."); }
      const payload = await handed.json().catch(() => ({}));
      if (!handed.ok || !payload.url) throw new Error(payload.error || `Saving the file failed (${handed.status})`);
      window.location.href = payload.url;
      return;
    }
    const url = URL.createObjectURL(blob);
    const link = h("a", { href: url, download: name, hidden: true });
    document.body.append(link); link.click(); link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  }

  function showError(id, err) {
    const box = $(id);
    box.textContent = err ? (err.message || String(err)) : "";
    box.hidden = !err;
  }

  function busy(button, on, label) {
    if (on) { button.dataset.label = button.textContent; button.textContent = label; button.disabled = true; }
    else { button.textContent = button.dataset.label || button.textContent; button.disabled = false; }
  }

  function table(columns, rows, empty) {
    if (!rows.length) return h("p", { class: "hint", text: empty });
    return h("table", {},
      h("thead", {}, h("tr", {}, columns.map((c) => h("th", { class: c.num ? "num" : null, text: c.label })))),
      h("tbody", {}, rows.map((row) => h("tr", {}, columns.map((c) => {
        const value = c.get(row);
        const cell = h("td", { class: [c.num ? "num" : "", c.tone ? c.tone(row) : ""].join(" ").trim() || null });
        if (value instanceof Node) cell.append(value); else cell.textContent = value == null ? "–" : value;
        return cell;
      })))));
  }

  const tone = (v) => (v > 0 ? "pos" : v < 0 ? "neg" : "");
  // Where a fill came from, in words: "algo:Name" is a stock algo, "fno:Name" an F&O algo.
  const sourceLabel = (source) => (source === "outside" ? "Outside TradeSetu" : source.startsWith("algo:") ? "Algo: " + source.slice(5) : source.startsWith("fno:") ? "F&O algo: " + source.slice(4)
    : source.startsWith("overnight:") ? "Overnight Option Buying"
    : source === "manual" ? "Manual" : source.charAt(0).toUpperCase() + source.slice(1));

  // A small, safe Markdown renderer: text is only ever set as text nodes.
  function markdown(source) {
    const root = h("div", { class: "md" });
    const inline = (text, parent) => {
      text.split(/(\*\*[^*]+\*\*|`[^`]+`)/g).forEach((part) => {
        if (part.startsWith("**") && part.endsWith("**") && part.length > 4) parent.append(h("strong", { text: part.slice(2, -2) }));
        else if (part.startsWith("`") && part.endsWith("`") && part.length > 2) parent.append(h("code", { text: part.slice(1, -1) }));
        else if (part) parent.append(part);
      });
      return parent;
    };
    const lines = String(source || "").replace(/\r/g, "").split("\n");
    let list = null, tableRows = null;
    const flushTable = () => {
      if (!tableRows) return;
      const rows = tableRows.filter((r) => !r.every((c) => /^:?-{2,}:?$/.test(c)));
      if (rows.length) {
        root.append(h("div", { class: "scroll" }, h("table", {},
          h("thead", {}, h("tr", {}, rows[0].map((c) => inline(c, h("th"))))),
          h("tbody", {}, rows.slice(1).map((r) => h("tr", {}, r.map((c) => inline(c, h("td")))))))));
      }
      tableRows = null;
    };
    for (const raw of lines) {
      const line = raw.trimEnd();
      if (/^\s*\|.*\|\s*$/.test(line)) {
        list = null;
        (tableRows = tableRows || []).push(line.trim().slice(1, -1).split("|").map((c) => c.trim()));
        continue;
      }
      flushTable();
      const heading = line.match(/^#{1,6}\s+(.*)$/);
      const bullet = line.match(/^\s*(?:[-*+]|\d+[.)])\s+(.*)$/);
      if (heading) { list = null; root.append(inline(heading[1], h("h4"))); }
      else if (bullet) { if (!list) { list = h("ul"); root.append(list); } list.append(inline(bullet[1], h("li"))); }
      else if (!line.trim()) { list = null; }
      else { list = null; root.append(inline(line, h("p"))); }
    }
    flushTable();
    return root;
  }

  // -- shell -----------------------------------------------------------------

  function selectTab(name) {
    if (tabOff(name)) { openSettings("features"); return; }      // a link to a page whose feature is Off
    $$(".tabs button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === name)));
    $$("section.tab").forEach((s) => { s.hidden = s.id !== "tab-" + name; });
    const active = $(`.tabs button[data-tab="${name}"] span`);
    if (active) $("#page-title").textContent = active.textContent;
    if (name === "markets") { refreshSectors(); refreshPulse(); }
    if (name === "tools") showTool(toolState.tool);
    if (name === "mcx") { loadMcx(true); refreshMcxPositions(); }
    if (name === "fno") { refreshFno(); if (!oc.underlyings.length) loadUnderlyings(); loadMarginUnderlyings(); refreshOptionPositions(); loadFutures(true); }
    if (name === "pnl") refreshPnl();
    if (name === "pnlmore") refreshPnlMore();
    if (name === "cryptopnl") refreshCryptoPnl();
    if (name === "cryptoopt") refreshCryptoOptions();
    if (name === "indices") refreshIndices();
    try { history.replaceState(null, "", "#" + name); } catch (err) { /* not allowed in this frame */ }
    if (name === "trade") refreshTrade();
    if (name === "algos") { refreshAlgos(); refreshFnoAlgos(); }
    if (name === "strategies") refreshStrategyList();
    if (name === "scanner") refreshScanner();
    if (name === "settings") showSettings();
    showChartDesk(name === "charts");
    showScalper(name === "scalper");
    showAutomation(name === "automation");
    showSimulator(name === "simulator");
  }

  // Option simulator (a past minute's chain, positions, payoff) lives in static/simulator.js, loaded on first use.
  const simulatorTab = { mod: null };
  function showSimulator(on) {
    if (!on) { if (simulatorTab.mod) simulatorTab.mod.hide(); return; }
    import("/static/simulator.js").then((mod) => { simulatorTab.mod = mod; return mod.mount($("#simulator-root")); })
      .catch((err) => { $("#simulator-root").replaceChildren(h("div", { class: "error", text: "Option simulator did not load: " + err.message })); });
  }

  // Automation (API keys, webhooks, approvals, Python scripts) lives in static/automation.js, loaded on first use.
  const automationTab = { mod: null };
  function showAutomation(on) {
    if (!on) { if (automationTab.mod) automationTab.mod.hide(); return; }
    import("/static/automation.js").then((mod) => { automationTab.mod = mod; return mod.mount($("#automation-root")); })
      .catch((err) => { $("#automation-root").replaceChildren(h("div", { class: "error", text: "Automation did not load: " + err.message })); });
  }

  // Pro Scalper lives in its own file (static/scalper.js), loaded the first time its tab opens. Leaving the tab
  // stops its screen updates; the desk keeps watching stoplosses, targets and index levels.
  const scalperTab = { mod: null };
  function showScalper(on) {
    if (!on) { if (scalperTab.mod) scalperTab.mod.hide(); return; }
    import("/static/scalper.js").then((mod) => { scalperTab.mod = mod; return mod.mount($("#scalper-root"), state.mode); })
      .catch((err) => { $("#scalper-root").replaceChildren(h("div", { class: "error", text: "Pro Scalper did not load: " + err.message })); });
  }

  // The charts live in their own files, loaded the first time the Charts tab opens. The live and the
  // classic chart are two views of the same chart code; the classic one reads the desk's /api/chart.
  // "Several charts" is the chart window's layout (chartdesk/grid.js) inside the tab; "Pop out" opens the chart
  // window (/charts) on its own. The phone app has one window, so it has no pop out.
  const chartDesk = { view: "live", mods: {}, module: null };
  const chartHost = (view) => $(view === "live" ? "#chartdesk" : view === "grid" ? "#chart-grid" : "#chart-classic");
  const oneWindow = window.__deskNativeApp === "mobile";
  function openChartWindow(at) {
    const q = at && at.symbol ? "?" + new URLSearchParams({ venue: at.venue, symbol: at.symbol, tf: at.tf || "" }) : "";
    const w = window.open("/charts" + q, "_blank", "popup=yes,width=1280,height=820");
    if (w) { try { w.focus(); } catch (err) { /* another window */ } }
  }
  function chartModule() {
    if (!chartDesk.module) {
      const link = document.createElement("link");
      link.rel = "stylesheet"; link.href = "/static/chartdesk/chartdesk.css"; document.head.append(link);
      chartDesk.module = import("/static/chartdesk/chartdesk.js");
      chartDesk.module.catch(() => { chartDesk.module = null; link.parentNode && link.parentNode.removeChild(link); });
    }
    return chartDesk.module;
  }
  async function chartView(view) {
    if (!chartDesk.mods[view]) {
      const m = await chartModule();
      m.setMarkets(marketsOn());
      if (!chartDesk.mods[view] && view === "grid") {
        const g = await import("/static/chartdesk/grid.js");
        if (!chartDesk.mods[view]) chartDesk.mods[view] = g.mountGrid(chartHost(view), { api, mode: () => state.mode, openWindow: oneWindow ? null : () => openChartWindow(null) });
      }
      if (!chartDesk.mods[view]) chartDesk.mods[view] = m.mount(chartHost(view), { api, preset: view, intervals: state.app.intervals, mode: () => state.mode,
        popOut: view === "live" && !oneWindow ? openChartWindow : null });
    }
    return chartDesk.mods[view];
  }
  function showChartDesk(onTab) {
    Object.entries(chartDesk.mods).forEach(([v, mod]) => { if (!onTab || v !== chartDesk.view) mod.hide(); });
    if (!onTab) return;
    const view = chartDesk.view;
    chartView(view).then((mod) => { if (!$("#tab-charts").hidden && chartDesk.view === view) mod.show(); })
      .catch((err) => { chartHost(view).replaceChildren(h("div", { class: "error", role: "alert", text: "The chart could not load: " + err.message + ". Reload the page." })); });
  }
  function setChartView(view) {
    chartDesk.view = view;
    $$("#chart-view button").forEach((x) => x.setAttribute("aria-pressed", String(x.dataset.view === view)));
    $("#chartdesk").hidden = view !== "live";
    $("#chart-classic").hidden = view !== "classic";
    $("#chart-grid").hidden = view !== "grid";
  }
  $$("#chart-view button").forEach((b) => b.addEventListener("click", () => { setChartView(b.dataset.view); showChartDesk(true); }));
  $$(".tabs button").forEach((b) => b.addEventListener("click", () => selectTab(b.dataset.tab)));

  function setMode(mode) {
    state.mode = mode;
    $$("#mode button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.mode === mode)));
    const pill = $("#ticket-mode");
    pill.textContent = mode === "live" ? "LIVE · real money" : "Paper";
    pill.className = "pill " + (mode === "live" ? "bad" : "");
    clearReview();
    renderBanner();
    Object.values(chartDesk.mods).forEach((mod) => { if (mod.modeChanged) mod.modeChanged(); });
    if (scalperTab.mod) scalperTab.mod.modeChanged(mode);
    if (!$("#tab-cryptoopt").hidden) refreshCryptoOptions();
  }
  $$("#mode button").forEach((b) => b.addEventListener("click", () => setMode(b.dataset.mode)));

  function renderBanner() {
    const banner = $("#banner");
    const s = state.app.settings;
    const parts = [];
    if (state.app.hold) parts.push("Restored desk, on hold: nothing trades yet. Settings → Your data → Start this desk.");
    if (s.kill_switch) parts.push("Kill switch is on: no orders can be placed.");
    if (state.mode === "live") {
      if (!s.live_enabled) parts.push("Live mode selected, but live orders are switched off in Settings.");
      else if (!state.app.kite.connected) parts.push(`Live mode: connect ${bl()} on the Trade tab.`);
      else if (!state.app.kite.can_trade) parts.push(`Live mode: the connected ${bl()} is read-only and cannot place orders.`);
      else parts.push("LIVE mode: orders go to the exchange with real money.");
    }
    banner.textContent = parts.join(" ");
    banner.hidden = !parts.length;
  }

  // The broker's short name for the header ("Neo: trading"), from the broker chosen in Settings → Broker.
  const BROKER_SHORT = { kite: "Kite", kotak: "Neo", upstox: "Upstox", dhan: "Dhan", angelone: "Angel", fyers: "Fyers",
    groww: "Groww", shoonya: "Shoonya", sahi: "Sahi", lemonn: "Lemonn" };
  // The connected broker's full name for messages ("Kite", "Kotak Neo").
  const bl = () => { const k = state.app.kite || {}; return k.broker && k.broker !== "kite" ? (k.broker_label || "the broker") : "Kite"; };
  function brokerShortName(kite) {
    const key = (kite && kite.broker) || "kite";
    return BROKER_SHORT[key] || (kite && kite.broker_label) || "Kite";
  }

  function renderPills() {
    const session = state.app.session, kite = state.app.kite;
    const sp = $("#pill-session");
    sp.textContent = session.open ? "Market open" : session.holiday ? "Holiday" : "Market closed";
    sp.className = "pill " + (session.open ? "good" : "");
    sp.title = `${session.time_ist} IST. ${session.note}`;
    const kp = $("#pill-kite"), name = brokerShortName(kite);
    const rest = kite.broker && kite.broker !== "kite", signedOut = rest && kite.connected && !kite.signed_in;
    kp.textContent = !kite.connected ? `${name}: not connected` : signedOut ? `${name}: sign in needed`
      : kite.can_trade ? `${name}: trading` : `${name}: read-only`;
    kp.className = "pill " + (!kite.connected ? "" : signedOut ? "warn" : kite.can_trade ? "good" : "warn");
    kp.title = rest ? `${kite.broker_label || name}${kite.session_until ? ", signed in until " + kite.session_until : ""}` : "Zerodha Kite";
    const w = state.app.window, wp = $("#pill-window"), enforced = state.app.settings.enforce_trade_window;
    wp.hidden = !enforced;
    wp.textContent = w.entries ? `Buying open until ${w.trade_end}` : `Buying ${w.trade_start}–${w.trade_end}`;
    wp.className = "pill " + (w.entries ? "good" : "");
    wp.title = `Your trade window: new buys ${w.trade_start} to ${w.trade_end} IST, intraday square-off at ${w.square_off_at}. Change it in Settings.`;
  }

  async function loadState() {
    state.app = await api("/state");
    renderPills();
    renderBanner();
    const key = JSON.stringify(state.app.features);
    if (state.ready && key !== featuresKey) applyFeatures();      // changed on another device, or closed down by itself
    return state.app;
  }

  // -- jobs --------------------------------------------------------------------

  function watchJob(jobId, ui, onDone) {
    const tick = async () => {
      let job;
      try { job = await api("/jobs/" + jobId); }
      catch (err) { ui.status.textContent = "lost"; ui.status.className = "pill bad"; ui.log.textContent += "\n" + err.message; return; }
      ui.title.textContent = job.title;
      const calls = job.counters.llm_calls ? ` · ${job.counters.llm_calls} LLM calls` : "";
      ui.status.textContent = `${job.status} · ${Math.round(job.elapsed)}s${calls}`;
      ui.status.className = "pill " + (job.status === "done" ? "good" : job.status === "error" ? "bad" : "warn");
      const atEnd = ui.log.scrollTop + ui.log.clientHeight >= ui.log.scrollHeight - 8;
      ui.log.textContent = job.events.map((e) => `${String(e.t).padStart(6)}s  ${e.message}`).join("\n")
        + (job.error ? `\n\nFailed: ${job.error}` : "");
      if (atEnd) ui.log.scrollTop = ui.log.scrollHeight;
      if (job.status === "done" || job.status === "error") onDone(job);
      else setTimeout(tick, 1500);
    };
    tick();
  }

  // -- analyze -----------------------------------------------------------------

  $("#form-analyze").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.target, button = $("button[type=submit]", form);
    showError("#analyze-error", null);
    $("#analyze-result").hidden = true;
    busy(button, true, "Starting…");
    try {
      const { job } = await api("/analyze", { method: "POST", body: {
        symbol: form.symbol.value, date: form.date.value, use_portfolio: form.use_portfolio.checked } });
      $("#analyze-job").hidden = false;
      $("#analyze-log").textContent = "";
      watchJob(job.id, { title: $("#analyze-title"), status: $("#analyze-status"), log: $("#analyze-log") }, (done) => {
        busy(button, false);
        if (done.status === "done") renderAnalysis(done.result);
      });
    } catch (err) { showError("#analyze-error", err); busy(button, false); }
  });

  async function renderAnalysis(result) {
    $("#analyze-result").hidden = false;
    const rating = $("#analyze-rating");
    rating.textContent = `${result.rating} · ${result.symbol}`;
    rating.className = "rating " + (/buy|overweight/i.test(result.rating) ? "buy" : /sell|underweight/i.test(result.rating) ? "sell" : "");
    const reports = $("#analyze-reports");
    reports.replaceChildren(...result.reports.slice().reverse().map((r, i) =>
      h("details", { open: i === 0 }, h("summary", { text: r.title }), markdown(r.text))));
    const plan = $("#analyze-plan");
    plan.replaceChildren(h("p", { class: "hint", text: "Working out a suggested order…" }));
    try {
      const suggestion = await api("/order/plan", { method: "POST", body: { symbol: result.symbol, rating: result.rating, mode: state.mode } });
      plan.replaceChildren(h("p", {}, h("strong", { text: "Suggested order: " }),
        suggestion.order ? `${suggestion.order.side} ${suggestion.order.quantity} ${suggestion.order.tradingsymbol} at ₹${inr2.format(suggestion.order.price)} (${state.mode}). ` : "none. ",
        suggestion.reason));
      if (suggestion.order) {
        plan.append(h("button", { class: "primary", text: "Open in order ticket", onclick: () => { fillTicket(suggestion.order); selectTab("trade"); } }));
        plan.append(h("p", { class: "hint", text: "Nothing is sent until you review and confirm it on the Trade tab. This is the model's opinion, not investment advice." }));
      }
    } catch (err) { plan.replaceChildren(h("p", { class: "hint", text: "No order suggestion: " + err.message })); }
  }

  // -- strategy backtest ---------------------------------------------------------

  // The strategy choices, grouped, for a <select>.
  function strategyBlurb(strategy) {
    const mark = (m) => h("span", { class: "regime " + (strategy.markets.includes(m) ? "yes" : "no"), text: `${strategy.markets.includes(m) ? "✓" : "✗"} ${m[0].toUpperCase() + m.slice(1)}` });
    return h("span", {}, strategy.description + (strategy.source && !strategy.custom ? ` (after ${strategy.source})` : ""),
      strategy.custom ? "" : h("span", { class: "regimes" }, h("b", { text: "Markets: " }), mark("bull"), mark("sideways"), mark("bear"),
        strategy.note ? h("span", { class: "hint", text: " " + strategy.note }) : ""));
  }
  // ``withOwn``: also list strategies that trade at their own price levels (mother candle): only the stock backtest
  // and stock algos run them. "futures": list the ones made for index futures (EMA swing) instead.
  // Every list filled here is remembered with its own filter, so reloadStrategies() can refill it.
  const strategyLists = new Map();
  function strategyOptions(select, keep = () => true, withOwn = false) {
    strategyLists.set(select, [keep, withOwn]);
    const current = select.value, kept = (s) => keep(s) && (s.futures_only ? withOwn === "futures" : withOwn === true || !s.own_levels);
    select.replaceChildren(...strategyGroups(kept));
    if (state.app.strategies.some((s) => s.key === current && kept(s))) select.value = current;
  }
  /** The strategies ``keep`` passes, as a pick list's groups: the user's own first, then by style. */
  function strategyGroups(keep) {
    const list = state.app.strategies.filter(keep);
    const group = (label, items) => (items.length ? h("optgroup", { label }, items.map((s) => h("option", { value: s.key, text: s.name }))) : null);
    const styles = [["Legend", "Market legends"], ["Trend", "Trend following"], ["Breakout", "Breakout"], ["Swing", "Swing trading"],
      ["Mean reversion", "Mean reversion (sideways markets)"], ["Scalping", "Scalping & intraday (1-15 min candles)"], ["Overnight", "Buy today, sell tomorrow"], ["Machine learning", "Machine learning"], ["Baseline", "Baseline"], ["Other", "Other"]];
    return [group("My strategies", list.filter((s) => s.custom)),
      ...styles.map(([key, label]) => group(label, list.filter((s) => !s.custom && (s.style || "Other") === key)))].filter(Boolean);
  }
  // A strategy's settings as form fields: a number, or a pick list where the setting has choices; the technical ones
  // under Advanced. ``only`` limits a setting's choices ({ direction: [1] }).
  function paramFields(strategy, only = {}) {
    const field = (p) => {
      if (p.choices && p.choices.length) {
        const allowed = p.choices.filter(([v]) => !only[p.name] || only[p.name].includes(v));
        const pick = allowed.some(([v]) => v === p.default) ? p.default : allowed[0][0];
        return h("label", {}, p.label, h("select", { name: "p_" + p.name },
          allowed.map(([v, text]) => h("option", { value: v, text, selected: v === pick }))));
      }
      return h("label", {}, p.label, h("input", { name: "p_" + p.name, type: "number", min: p.minimum, max: p.maximum,
        step: p.integer ? 1 : 0.1, value: p.default, required: true }));
    };
    const basic = strategy.params.filter((p) => !p.advanced).map(field), extra = strategy.params.filter((p) => p.advanced).map(field);
    return extra.length ? [...basic, h("details", { class: "advanced params-advanced" }, h("summary", { text: "Advanced strategy settings" }), h("div", { class: "row" }, ...extra))] : basic;
  }
  const readParams = (box) => { const out = {}; $$("[name^='p_']", $(box)).forEach((el) => { out[el.name.slice(2)] = Number(el.value); }); return out; };
  // A strategy with its own stoploss and target (mother candle): the exit rule boxes do not apply, so they are hidden.
  function ownLevels(strategy, boxes, hint) {
    const own = Boolean(strategy && strategy.own_levels);
    boxes.forEach((id) => { const el = $(id); if (el) el.hidden = own; });
    const note = $(hint);
    if (note) { note.hidden = !own; note.textContent = own ? "This strategy sets its own stoploss and target from the mother candle (above), so the exit rules below are not used." : ""; }
    return own;
  }

  function intervalOptions(select) {
    select.replaceChildren(...Object.entries(state.app.intervals).reverse().map(([key, label]) => h("option", { value: key, text: label })));
    select.value = "1d";
  }

  const OWN_RULES = "__rules__";        // the stock backtest's "My own rules" choice: rules typed on the screen

  function btStrategyOptions() {
    const select = $("#form-bt").strategy, current = select.value;
    strategyOptions(select, () => true, true);
    select.prepend(h("optgroup", { label: "Build your own" }, h("option", { value: OWN_RULES, text: "My own rules: entry when / exit when (below)" })));
    if (current === OWN_RULES) select.value = OWN_RULES;
  }

  function renderStrategyParams() {
    const key = $("#form-bt").strategy.value;
    $("#bt-rules").hidden = key !== OWN_RULES;
    if (key === OWN_RULES) {
      $("#bt-desc").textContent = "Buys when the entry rules pass and sells when the exit rules pass. Use Time of day and Day of week for time conditions (intraday candles).";
      $("#bt-params").replaceChildren();
      ownLevels(null, BT_EXIT_BOXES, "#bt-own-levels");
      return;
    }
    const strategy = state.app.strategies.find((s) => s.key === key);
    $("#bt-desc").replaceChildren(strategyBlurb(strategy));
    $("#bt-params").replaceChildren(...paramFields(strategy, strategy.overnight ? { side: [1] } : {}));
    ownLevels(strategy, BT_EXIT_BOXES, "#bt-own-levels");
  }
  const BT_EXIT_BOXES = ["#bt-exits-title", "#bt-exits", "#bt-steps", "#bt-adds"];
  const ALGO_EXIT_BOXES = ["#algo-exits-title", "#algo-exits", "#algo-steps", "#algo-adds"];

  // -- one Backtest screen: what to test, then one set of dates and capital ----------------

  const BT_PANES = { strategy: "#bt-strategy", aiscan: "#bt-aiscan", structures: "#bt-structures", options: "#bt-options", prevday: "#bt-prevday", emaretest: "#bt-emaretest", futures: "#bt-futures", delta: "#bt-delta",
    optimizer: "#bt-optimizer", optimise: "#bt-optimise", portfolio: "#bt-portfolio", agents: "#bt-agents", pairs: "#bt-pairs", signal: "#bt-signal" };
  const BT_SHARED = ["#form-bt", "#form-sbt", "#form-obt", "#form-pdbt", "#form-erbt", "#form-fbt"];     // these take From, To and Capital from the top

  function syncSharedDates() {
    const from = $("#bt-from").value, to = $("#bt-to").value, capital = $("#bt-capital").value;
    BT_SHARED.forEach((id) => { const f = $(id); f.start.value = from; f.end.value = to; if (capital) f.capital.value = capital; });
    if (sbtPage) sbtPage.refresh(true);
  }

  function showBacktestPane(kind) {
    Object.entries(BT_PANES).forEach(([key, id]) => { $(id).hidden = key !== kind; });
    $$(".bt-shared").forEach((el) => { el.hidden = !BT_SHARED.includes({ strategy: "#form-bt", options: "#form-obt", prevday: "#form-pdbt", emaretest: "#form-erbt", futures: "#form-fbt" }[kind]); });
    const result = $("#bt-result");
    if ($(BT_PANES[kind]).contains(result) === false) result.hidden = true;
    if (kind === "structures" && result.hidden) $("#sbt-setup").hidden = false;      // its result went to another backtest
    if (kind === "optimizer") optimizer.show();
  }

  $("#bt-what").addEventListener("change", (event) => showBacktestPane(event.target.value));
  ["#bt-from", "#bt-to", "#bt-capital"].forEach((id) => $(id).addEventListener("input", syncSharedDates));

  // -- exit rules: stoploss and target in % or points, trailing in steps, stoploss to cost, re-entry -------

  // Which expiry an option leg is on. Chosen expiry / the expiry after follow the strategy's own expiry choice; the
  // others name one by itself and roll on by themselves (next monthly is always the month after the nearest monthly).
  const SERIES_CHOICES = [["near", "Chosen expiry"], ["far", "The expiry after"], ["w1", "Nearest weekly"], ["w2", "Next weekly"],
    ["w3", "Third weekly"], ["w4", "Fourth weekly"], ["m1", "Nearest monthly"], ["m2", "Next monthly"], ["m3", "Third monthly"]];
  const seriesWord = (v) => (SERIES_CHOICES.find(([k]) => k === v) || [v, v])[1];

  const CONDITION_FIELDS = ["cond_vix_min", "cond_vix_max", "cond_vix_exit_below", "cond_vix_exit_above", "cond_premium_series", "cond_premium_min", "cond_premium_max", "be_alert", "be_near"];

  // The option strategy setup page and its result page (static/strategy.js, static/strategy-result.js).
  const strategyUi = window.deskStrategy({ $, $$, h, inr, inr2, api, busy, showError, SERIES_CHOICES, seriesWord, strikeWords });
  const strategyResult = window.deskStrategyResult({ $, $$, h, inr, inr2, rupees, pct, table, tone, stepsText, addsText, drawChart });
  const strategyName = (key) => ((state.app.strategies.find((x) => x.key === key) || {}).name || key);
  // The strategy optimizer's pages (static/optimizer.js).
  const optimizer = window.deskOptimizer({ $, $$, h, api, state, inr, rupees, busy, download, strategyGroups, reloadStrategies: () => reloadStrategies(), refreshAlgos: () => refreshAlgos(), refreshFnoAlgos: () => refreshFnoAlgos(),
    algoName: (text) => algoName(text), openAlgos: (kind) => { selectTab("algos"); $(`#algo-kind button[data-kind=${kind}]`).click(); } });
  const algoPnl = window.deskAlgoPnl({ h, inr, inr2, tone, table });       // static/algo-pnl.js
  let sbtPage = null, fnoPage = null;                   // the two setup pages, made in startStructures and startFnoAlgos

  function exitRulesBox() {
    const field = (key, label, extra = {}) => h("label", {}, label, h("input", { "data-x": key, type: "number", min: 0, step: "any", value: 0, ...extra }));
    const unit = h("select", { "data-x": "unit" }, h("option", { value: "pct", text: "% of the price" }), h("option", { value: "points", text: "points (₹ a share)" }));
    const reentry = h("select", { "data-x": "reentry" }, [0, 1, 2, 3, 4, 5].map((n) => h("option", { value: n, text: n ? `Up to ${n} time${n > 1 ? "s" : ""}` : "No" })));
    const mode = h("select", { "data-x": "reentry_mode" }, h("option", { value: "back_to_entry", text: "When the price comes back to the entry price" }),
      h("option", { value: "at_once", text: "Straight away, on the next candle" }));
    const modeLabel = h("label", {}, "Re-enter", mode);
    const box = h("div", { class: "exits" },
      h("div", { class: "row" }, h("label", {}, "Measure in", unit), field("stop_loss", "Stoploss"), field("target", "Target")),
      h("div", { class: "row" }, field("trail_every", "Trailing stoploss: each time the price moves this much in your favour"),
        field("trail_by", "move the stoploss this much"), field("cost_after", "Move stoploss to the entry price once the profit is")),
      h("div", { class: "row" }, h("label", {}, "Re-enter after a stoploss", reentry), modeLabel),
      h("p", { class: "hint", text: "0 means off. Example: buy at 100 with a stoploss of 10 points (90). A trailing stoploss of 10 and 5 moves it to 95 when the price reaches 110, and to 100 at 120. It never moves back."
        + " Re-entry happens only after a plain stoploss, not after a trailing stoploss or one moved to cost." }));
    const sync = () => { modeLabel.hidden = reentry.value === "0"; };
    reentry.addEventListener("change", sync); sync();
    box.read = () => {
      const out = {};
      $$("[data-x]", box).forEach((el) => { out[el.dataset.x] = el.tagName === "SELECT" && el.dataset.x !== "reentry" ? el.value : Number(el.value || 0); });
      return out;
    };
    box.load = (x) => { if (!x) return; $$("[data-x]", box).forEach((el) => { if (x[el.dataset.x] != null) el.value = x[el.dataset.x]; }); sync(); };
    return box;
  }

  // -- book profit in steps: close part of the position at each profit level, the rest later ----------------------
  // kind: stock (a % of the shares), futures, option (bought options) or structure (an option strategy). For an
  // option strategy a lot is one lot of every leg, so a step closes sold legs and their hedges together.

  const STEP_UNITS = {
    stock: [["pct", "% of the buy price"], ["points", "₹ a share"]],
    futures: [["pct", "% of the futures price"], ["points", "index points"]],
    option: [["pct", "% of the premium paid"], ["points", "premium points"]],
    structure: [["rs", "₹ profit for each lot"], ["pct", "% of the premium received or paid"]],
  };
  const MAX_STEPS = 6;

  function stepsBox(kind, lotsOf = () => null) {
    const unit = h("select", { "data-s": "unit" });
    const after = h("select", { "data-s": "stop_after" },
      h("option", { value: "cost", text: "Moves to the entry price (cost), so the rest cannot turn into a loss" }),
      h("option", { value: "previous", text: "Moves to cost after step 1, then to the step before" }),
      h("option", { value: "none", text: "Stays where it is" }));
    const rows = h("div", { class: "steps-rows" });
    const sum = h("span", { class: "hint" });
    const add = h("button", { type: "button", text: "Add a step" });
    const about = h("p", { class: "hint" });
    const box = h("details", { class: "advanced steps-box", "data-steps": "" }, h("summary", { text: "Book profit in steps" }), about,
      rows, h("div", { class: "row" }, add, sum),
      h("div", { class: "row" }, h("label", {}, "Measure profit in", unit), h("label", {}, "After a step, the stoploss of what is left", after)),
      h("p", { class: "hint", text: "Our view: booking part early makes your average winner smaller. Moving the stoploss of what is left to cost after the first step stops a winner from turning into a loser. The backtest also runs with one exit and shows which did better, so you can see if the steps help." }));
    const sizeWord = () => (box.kind === "stock" ? "% of the shares" : "Lots");
    const line = (at = "", size = "") => {
      const row = h("div", { class: "row step-row" },
        h("label", {}, "When the profit reaches", h("input", { "data-s": "at", type: "number", min: 0, step: "any", value: at })),
        h("label", { "data-s-size": "" }, `close (${sizeWord()})`, h("input", { "data-s": "size", type: "number", min: 0, step: box.kind === "stock" ? "any" : 1, value: size })),
        h("button", { type: "button", text: "Remove", onclick: () => { row.remove(); sync(); } }));
      row.addEventListener("input", sync);
      rows.append(row);
      return row;
    };
    const sync = () => {
      $$(".step-row", rows).forEach((row, n) => { $("[data-s-size]", row).firstChild.textContent = `Step ${n + 1}: close (${sizeWord()})`; });
      add.disabled = $$(".step-row", rows).length >= MAX_STEPS;
      const sizes = $$("[data-s=size]", rows).map((el) => Number(el.value || 0)).filter((v) => v > 0);
      const total = sizes.reduce((a, b) => a + b, 0), lots = Number(lotsOf() || 0);
      if (!sizes.length) sum.textContent = "No steps: one exit, as before.";
      else if (box.kind === "stock") sum.textContent = total > 100 ? `The steps sell ${total}% of the shares: more than you bought.` : `The steps sell ${total}% of the shares (rounded down to whole shares); ${total >= 100 ? "the last step sells what is left." : `${100 - total}% stays for your exit rules.`}`;
      else if (sizes.some((v) => v !== Math.round(v))) sum.textContent = "Close whole lots only: futures and options trade in lots.";
      else if (lots && total > lots) sum.textContent = `The steps close ${total} lots but you trade ${lots}. Close fewer, or trade more lots.`;
      else sum.textContent = lots ? `The steps close ${total} of ${lots} lots; ${total >= lots ? "the last step closes what is left." : `${lots - total} stay for your exit rules.`}` : `The steps close ${total} lots.`;
    };
    box.setKind = (k) => {
      box.kind = k;
      const keep = unit.value;
      unit.replaceChildren(...STEP_UNITS[k].map(([v, t]) => h("option", { value: v, text: t })));
      if (STEP_UNITS[k].some(([v]) => v === keep)) unit.value = keep;
      about.textContent = {
        stock: "Sell part of the shares at each profit level and hold the rest for your exit rules. Example: 50% at +3%, the rest at the target. Sizes are a % of the shares bought, rounded down to whole shares.",
        futures: "Close some lots at each profit level and hold the rest. Example: with 4 lots, 1 lot at +100 points, 1 at +200, the rest at the target or the exit.",
        option: "Sell some lots of the option at each profit level and hold the rest. Checked on each candle's closing premium in the backtest.",
        structure: "Close some lots at each profit level and hold the rest. One lot here is one lot of every leg, bought and sold together (2 lots of a leg marked ×2), so a sold leg is never left without its hedge: the sold lots are bought back first, then their hedges are sold.",
      }[k];
      sync();
    };
    add.addEventListener("click", () => { line(); sync(); });
    box.read = () => ({ unit: unit.value, stop_after: after.value,
      steps: $$(".step-row", rows).map((row) => ({ at: Number($("[data-s=at]", row).value || 0), size: Number($("[data-s=size]", row).value || 0) }))
        .filter((s) => s.at || s.size) });
    box.load = (x) => {
      rows.replaceChildren();
      if (x && x.unit && STEP_UNITS[box.kind].some(([v]) => v === x.unit)) unit.value = x.unit;
      after.value = (x && x.stop_after) || "cost";
      ((x && x.steps) || []).forEach((s) => line(s.at, s.size));
      if (!rows.children.length) { line(); line(); }
      box.open = Boolean(x && x.steps && x.steps.length);
      sync();
    };
    box.refresh = sync;
    box.setKind(kind);
    box.load(null);
    return box;
  }

  // Option-buying steps on an option-leg algo: % of the premium stays %, premium points become ₹ a lot.
  function optionSteps(steps, lotSize) {
    if (!steps || steps.unit !== "points") return steps;
    return { ...steps, unit: "rs", steps: steps.steps.map((s) => ({ ...s, at: Math.round(s.at * (lotSize || 1) * 100) / 100 })) };
  }

  function mountSteps(id, kind, form) {
    const box = Object.assign(stepsBox(kind, () => (form.lots ? form.lots.value : null)), { id });
    $("#" + id).replaceWith(box);
    if (form.lots) form.lots.addEventListener("input", box.refresh);
    return box;
  }

  // -- add to winners: buy more of a position that is going your way, up to a set size -----------------------------
  // kind as for the steps. An option strategy adds whole lots of every leg, or lots of one bought leg on its own:
  // a sold leg is never added without its hedge.

  const ADD_UNITS = {
    stock: [["pct", "% above the first buy price"], ["points", "₹ a share above the first buy"]],
    futures: [["pct", "% move from the first entry"], ["points", "index points from the first entry"]],
    option: [["pct", "% above the first premium paid"], ["points", "premium points above the first buy"]],
    structure: [["rs", "₹ profit for each lot"], ["pct", "% of the premium received or paid"]],
  };
  const MAX_ADDS = 5;

  function addsBox(kind, lotsOf = () => null) {
    const unit = h("select", { "data-a": "unit" });
    const after = h("select", { "data-a": "stop_after" },
      h("option", { value: "risk", text: "Moves up so the whole position can lose no more than your first stoploss planned" }),
      h("option", { value: "cost", text: "Moves to the average buy price (breakeven)" }));
    const scope = h("select", { "data-a": "scope" },
      h("option", { value: "position", text: "Every leg: one more lot of the whole strategy, hedges bought first" }),
      h("option", { value: "leg", text: "Only a bought leg that is gaining, on its own (never a sold leg)" }));
    const scopeLabel = h("label", {}, "Add to", scope);
    const direction = h("select", { "data-a": "direction" },
      h("option", { value: "up", text: "When the trade is in profit (add to winners)" }),
      h("option", { value: "down", text: "When the trade is in loss (average down)" }));
    const rows = h("div", { class: "steps-rows" });
    const sum = h("span", { class: "hint" });
    const more = h("button", { type: "button", text: "Add a level" });
    const about = h("p", { class: "hint" });
    const title = h("summary", { text: "Add to winners or average down" });
    const warn = h("p", { class: "warnbox" });
    const view = h("p", { class: "hint" });
    const afterRow = h("div", { class: "row" }, h("label", {}, "After an add, the stoploss of the whole position", after));
    const measure = h("label", {}, "Measure from the first entry in", unit);
    const box = h("details", { class: "advanced steps-box adds-box", "data-adds": "" }, title,
      h("div", { class: "row" }, h("label", {}, "Add more", direction)), about, warn,
      rows, h("div", { class: "row" }, more, sum),
      h("div", { class: "row" }, measure, scopeLabel),
      h("details", { class: "advanced" }, h("summary", { text: "Advanced" }), afterRow,
        h("p", { class: "hint", text: "Each add is checked against the money (margin) available first and skipped when it is short. No add is made after a profit step has been booked, with the kill switch on, or outside the trade window. Gaps can still lose more than planned." })),
      view);
    const down = () => direction.value === "down";
    const sizeWord = () => (box.kind === "stock" ? "% of the first buy" : "lots");
    const levelWord = () => (down() ? "When the loss reaches" : "When the profit reaches");
    const line = (at = "", size = "") => {
      const row = h("div", { class: "row step-row add-row" },
        h("label", { "data-a-at": "" }, levelWord(), h("input", { "data-a": "at", type: "number", min: 0, step: "any", value: at })),
        h("label", { "data-a-size": "" }, `add (${sizeWord()})`, h("input", { "data-a": "size", type: "number", min: 0, step: box.kind === "stock" ? "any" : 1, value: size })),
        h("button", { type: "button", text: "Remove", onclick: () => { row.remove(); sync(); } }));
      row.addEventListener("input", sync);
      rows.append(row);
      return row;
    };
    const sync = () => {
      $$(".add-row", rows).forEach((row, n) => {
        $("[data-a-size]", row).firstChild.textContent = `Add ${n + 1}: ${box.kind === "structure" ? "add" : down() && box.kind === "futures" ? "add" : "buy"} (${sizeWord()})`;
        $("[data-a-at]", row).firstChild.textContent = levelWord();
      });
      more.disabled = $$(".add-row", rows).length >= MAX_ADDS;
      $$("option", unit).forEach((o) => {
        const named = ADD_UNITS[box.kind].find(([v]) => v === o.value);
        if (!named) return;
        o.textContent = down() ? named[1].replace("₹ profit", "₹ loss").replace(" above the first", " below the first") : named[1];
      });
      scopeLabel.hidden = box.kind !== "structure" || down();
      afterRow.hidden = down();
      title.textContent = down() ? "Average down" : "Add to winners";
      warn.textContent = down()
        ? "Averaging down adds to a losing trade. It needs a stoploss, and after every add the stoploss moves closer so the bigger position can lose no more than your first stoploss planned. Option strategies add whole hedged lots only; a sold option with no cover cannot average down."
        : "Adding to a winner raises your average buy price. A sharp reversal can wipe out the gains, and the bigger position then loses faster. The stoploss below is moved after every add to limit that.";
      view.textContent = down()
        ? "Our view: averaging down rescues trades that bounce, and doubles the loss on the ones that keep falling. On bought options time decay works against every add. The backtest also runs without it and shows which did better."
        : "Our view: adding to winners pays only in strong trends; in choppy markets it buys near the top and gets stopped out. The backtest also runs without the adds and shows which did better.";
      about.textContent = (down() ? {
        stock: "Buy more shares as the price falls from your first buy. Example: 50% more at 2% down, 50% more at 4% down. Each level must sit above your stoploss, or the stoploss closes the trade first.",
        futures: "Add lots as the price moves against you: a bought future as it falls, a sold one as it rises. Example: start with 1 lot, add 1 at 50 points against you.",
        option: "Buy more lots of the same option as its premium falls. Checked inside each candle in the backtest, before the stoploss.",
        structure: "Add lots of every leg as the strategy's loss grows (bought legs first, so a sold leg is never added without its hedge). Example: an iron fly, 1 more lot when the loss is ₹2,000 a lot.",
      } : {
        stock: "Buy more shares as the price rises from your first buy. Example: 50% more at +3%, 50% more at +6%. Sizes are a % of the first buy's shares, rounded down to whole shares.",
        futures: "Add lots as the trade moves your way. Example: start with 1 lot, add 1 at +100 points and 1 more at +200.",
        option: "Buy more lots of the same option as its premium rises. Checked on each candle's closing premium in the backtest.",
        structure: "Add lots as the strategy profits. Every leg: one lot here is one lot of every leg, the bought legs first, so a sold leg is never added without its hedge. A bought leg on its own: when that leg's premium has risen by the level, more lots of it alone.",
      })[box.kind];
      const sizes = $$("[data-a=size]", rows).map((el) => Number(el.value || 0)).filter((v) => v > 0);
      const total = sizes.reduce((a, b) => a + b, 0), lots = Number(lotsOf() || 0);
      if (!sizes.length) sum.textContent = "No adds: the position keeps its first size.";
      else if (box.kind === "stock") sum.textContent = total > 300 ? `The adds buy ${total}% of the first buy: at most 300%.` : `At most ${100 + total}% of the first buy's shares in all, in the same money: the first buy is made smaller to leave room for the adds.`;
      else if (sizes.some((v) => v !== Math.round(v))) sum.textContent = "Add whole lots only: futures and options trade in lots.";
      else if (lots && lots + total > 50) sum.textContent = `${lots} lots plus ${total} added is more than 50 lots.`;
      else sum.textContent = lots ? `At most ${lots + total} lots in all (${lots} first, ${total} added)${box.kind === "structure" && scope.value === "leg" ? ", per bought leg" : ""}.` : `The adds buy ${total} lots.`;
    };
    box.setKind = (k) => {
      box.kind = k;
      const keep = unit.value;
      unit.replaceChildren(...ADD_UNITS[k].map(([v, t]) => h("option", { value: v, text: t })));
      if (ADD_UNITS[k].some(([v]) => v === keep)) unit.value = keep;
      sync();
    };
    more.addEventListener("click", () => { line(); sync(); });
    scope.addEventListener("change", sync);
    direction.addEventListener("change", sync);
    box.read = () => ({ unit: unit.value, direction: direction.value, stop_after: down() ? "risk" : after.value,
      scope: box.kind === "structure" && !down() ? scope.value : "position",
      adds: $$(".add-row", rows).map((row) => ({ at: Number($("[data-a=at]", row).value || 0), size: Number($("[data-a=size]", row).value || 0) }))
        .filter((a) => a.at || a.size) });
    box.load = (x) => {
      rows.replaceChildren();
      if (x && x.unit && ADD_UNITS[box.kind].some(([v]) => v === x.unit)) unit.value = x.unit;
      after.value = (x && x.stop_after) || "risk";
      scope.value = (x && x.scope) || "position";
      direction.value = (x && x.direction) || "up";
      ((x && x.adds) || []).forEach((a) => line(a.at, a.size));
      if (!rows.children.length) line();
      box.open = Boolean(x && x.adds && x.adds.length);
      sync();
    };
    box.refresh = sync;
    box.setKind(kind);
    box.load(null);
    return box;
  }

  // Option-buying adds on an option-leg algo: % of the premium stays %, premium points become ₹ a lot.
  function optionAdds(adds, lotSize) {
    if (!adds || adds.unit !== "points") return adds;
    return { ...adds, unit: "rs", adds: adds.adds.map((a) => ({ ...a, at: Math.round(a.at * (lotSize || 1) * 100) / 100 })) };
  }

  // Risk:reward: the target is the stoploss times the ratio (the % stoploss when one is set, else the ₹ one), as the
  // server works it out. While a ratio is set the target boxes are off and sent as 0.
  function wireRR(form, stops, targets, words) {
    const input = form.elements.rr, hint = $("[data-rr-hint]", form);
    if (!input) return;
    const sync = () => {
      const rr = Number(input.value || 0);
      targets.forEach((name) => { form.elements[name].disabled = rr > 0; });
      if (!(rr > 0)) { hint.textContent = ""; return; }
      const pct = Number(form.elements[stops[0]].value || 0), rs = Number(form.elements[stops[1]].value || 0);
      const capital = form.elements.pct_of && form.elements.pct_of.value === "capital" && !form.elements.pct_of.closest("[hidden]");
      const selling = words.selling ? ` ${words.selling}` : "";
      hint.textContent = pct > 0 ? `Target at 1:${rr} = ${+(rr * pct).toFixed(2)}% of ${capital ? "the capital deployed" : words.of} (your ${pct}% stoploss × ${rr}). The target boxes are off while a risk:reward is set.${selling}`
        : rs > 0 ? `Target at 1:${rr} = ${rupees(rr * rs)} (your ${rupees(rs)} ${words.rs} × ${rr}). The target boxes are off while a risk:reward is set.${selling}`
          : `Risk:reward needs a stoploss: set a % stoploss or a ${words.rs}.`;
    };
    [input, ...stops.map((name) => form.elements[name])].forEach((el) => el.addEventListener("input", sync));
    if (form.elements.pct_of) form.elements.pct_of.addEventListener("change", sync);
    form.rrSync = sync;
    sync();
  }

  // An option strategy's % stoploss and target: of the premium, or of the capital deployed (the margin blocked,
  // fixed once every leg has filled). Of capital a stoploss tops at 100% and a target can pass 100%.
  function syncPctOf(form, futures = false) {
    const capital = !futures && form.elements.pct_of && form.elements.pct_of.value === "capital";
    $$("[data-pct-of]", form).forEach((el) => { el.textContent = futures ? "% of price" : capital ? "% of capital" : "% of premium"; });
    form.stop_pct.max = futures ? 50 : capital ? 100 : 1000;
    form.target_pct.max = capital ? 1000 : 100;
    const step = futures ? 0.1 : capital ? 0.5 : 5;
    form.stop_pct.step = step; form.target_pct.step = step;
  }

  function rrFields(form, targets) {
    const rr = Number((form.elements.rr && form.elements.rr.value) || 0);
    return rr > 0 ? { rr, ...Object.fromEntries(targets.map((name) => [name, 0])) } : { rr: 0 };
  }

  // What a bought leg's rule does while it covers a sold leg: asked only when the shared rules reach bought legs.
  function wireHedge(form) {
    const hedge = $("[data-hedge]", form), sync = () => { hedge.hidden = form.elements.leg_scope.value === "sold"; };
    form.elements.leg_scope.addEventListener("change", sync);
    form.hedgeSync = sync;
    sync();
  }

  // Days to expiry ticked on a form: [] when every box is ticked (any day), else the ticked numbers (7 = 7 or more).
  function dteOf(form, name) {
    const boxes = $$("input[name=" + name + "]", form), on = boxes.filter((c) => c.checked).map((c) => Number(c.value));
    return on.length === boxes.length ? [] : on;
  }

  // Mounted right after the steps box ``after``.
  function mountAdds(id, kind, form, after) {
    const box = Object.assign(addsBox(kind, () => (form.lots ? form.lots.value : null)), { id });
    $("#" + after).after(box);
    if (form.lots) form.lots.addEventListener("input", box.refresh);
    return box;
  }

  function addsText(parts) {
    return parts.map((p) => `${p.date || p.time} ${p.lots != null ? `${p.lots} lot${p.lots === 1 ? "" : "s"}` : `${inr.format(p.quantity)} shares`}`
      + (p.leg ? ` of ${p.leg}` : "") + (p.price != null && (p.quantity || p.lots) ? ` @ ${inr2.format(p.price)}` : "")
      + (/skipped/.test(p.why || "") ? ` (${p.why.replace(/^add \d+ /, "")})` : "")).join("; ");
  }

  function stepsText(parts) {
    return parts.map((p) => `${p.date || p.time} ${p.lots ? `${p.lots} lot${p.lots === 1 ? "" : "s"}` : `${inr.format(p.quantity)} shares`}`
      + (p.price != null ? ` @ ${inr2.format(p.price)}` : "") + (p.pnl != null ? ` (${rupees(p.pnl)})` : "")).join("; ");
  }

  // -- the stock backtest ------------------------------------------------------------------

  // Intraday or positional. Day candles are always positional; the choice made on minute or hourly candles comes back
  // when the candle changes back from a day.
  function syncTradeType(form) {
    const select = form.trade_type, daily = form.interval.value === "1d";
    // Buy today, sell tomorrow holds to the next day by design: always a positional (delivery) trade.
    const strategy = form.strategy && (state.app.strategies || []).find((x) => x.key === form.strategy.value);
    const own = Boolean(strategy && strategy.futures_only), night = own || Boolean(strategy && strategy.overnight);
    if (!select.dataset.chosen) select.dataset.chosen = select.value;
    $("option[value=intraday]", select).disabled = daily || night;
    select.value = daily || night ? "positional" : select.dataset.chosen;
    select.title = own ? "This strategy holds overnight: always positional." : night ? "Buy today, sell tomorrow holds overnight: always positional. Choose a minute candle (5 minutes is usual)."
      : daily ? "Day candles hold overnight: choose a minute or hourly candle for intraday." : "";
    $$(".tt-positional", form).forEach((el) => { el.hidden = select.value !== "positional"; });
    return select.value;
  }
  function watchTradeType(form) {
    form.trade_type.addEventListener("change", () => { form.trade_type.dataset.chosen = form.trade_type.value; syncTradeType(form); });
    form.interval.addEventListener("change", () => syncTradeType(form));
    if (form.strategy) form.strategy.addEventListener("change", () => syncTradeType(form));
    syncTradeType(form);
  }
  const holdDays = (form) => (form.trade_type.value === "positional" ? Math.max(0, Math.round(Number(form.max_hold_days.value || 0))) : 0);
  const lateBuy = (form) => ({ late_candles: Math.max(0, Math.round(Number(form.late_candles.value || 0))), late_max_pct: Number(form.late_max_pct.value || 1) });

  function syncStockForm() {
    const form = $("#form-bt"), intraday = syncTradeType(form) === "intraday";
    $$(".bt-intraday", form).forEach((el) => { el.hidden = !intraday; });
  }

  function stockBody(form) {
    const params = readParams("#bt-params");
    const own = form.strategy.value === OWN_RULES;
    const levels = !own && (state.app.strategies.find((s) => s.key === form.strategy.value) || {}).own_levels;
    const body = { symbol: form.symbol.value, start: form.start.value, end: form.end.value, interval: form.interval.value,
      capital: Number(form.capital.value), allocation_pct: Number(form.allocation_pct.value),
      exits: levels ? null : $("#bt-exits").read(), steps: levels ? null : $("#bt-steps").read(), adds: levels ? null : $("#bt-adds").read() };
    if (own) body.rules = $("#bt-rules").read(); else { body.strategy = form.strategy.value; body.strategy_params = params; }
    body.trade_type = form.trade_type.value; body.max_hold_days = holdDays(form); Object.assign(body, lateBuy(form));
    if (body.trade_type === "intraday") Object.assign(body, { trade_start: form.trade_start.value, trade_end: form.trade_end.value, square_off: form.square_off.value });
    return body;
  }

  $("#form-bt").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.target, button = $("button[type=submit]", form);
    showError("#bt-error", null);
    syncSharedDates();
    busy(button, true, "Running…");
    try {
      const body = stockBody(form);
      const result = await api("/backtest/strategy", { method: "POST", body });
      $("#bt-strategy").append($("#bt-result"));
      renderBacktest(result);
      offerDeploy("stock", body, result);
    } catch (err) { showError("#bt-error", err); $("#bt-result").hidden = true; }
    busy(button, false);
  });

  // -- from a backtest to an algo, with the same settings ----------------------------------
  // Every backtest that has an engine to run it live: a stock strategy, the optimiser's and the AI scan's chosen
  // settings (stock algos), an option strategy, bought index options and index futures (F&O algos). New algos are
  // created stopped; the mode defaults to paper.

  const deploy = { kind: null, body: null, result: null };
  const WEEKLY_INDICES = ["NIFTY", "SENSEX"];
  const ORDINALS = ["next", "second", "third", "fourth"];
  const dayText = (d) => new Date(d + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
  const algoName = (text, room = 40) => text.replace(/[^\w &.-]/g, " ").replace(/\s+/g, " ").trim().slice(0, room).trim();
  const optionsExpiryKind = (u) => (WEEKLY_INDICES.includes(u) ? "weekly" : "monthly");

  // The expiry pickers. Value "" rolls to the next expiry each time; "ahead:N" to the N-th one after it; a date
  // trades only that expiry, and the algo turns itself off once that expiry is over.
  async function fillExpiryPick(select, underlying, kind, { ahead = 0, want = "", minDays = 0 } = {}) {
    const rolling = [0, 1, 2, 3].map((n) => h("option", { value: n ? `ahead:${n}` : "", text: `Each time, the ${ORDINALS[n]} ${kind} expiry (keeps running)` }));
    select.replaceChildren(...rolling);
    select.value = ahead ? `ahead:${ahead}` : "";
    select.title = "";
    const token = (select.loadToken = (select.loadToken || 0) + 1);
    let dates = [];
    try { dates = (await api(`/fno-algos/expiries?underlying=${encodeURIComponent(underlying)}&expiry_kind=${kind}&min_days=${Number(minDays) || 0}`)).expiries; } catch { dates = []; }
    if (token !== select.loadToken) return;                    // a newer fill started meanwhile
    if (dates.length) {
      select.append(h("optgroup", { label: "Only one expiry, then the algo turns off" },
        dates.map((d) => h("option", { value: d, text: `Only ${dayText(d)}` }))));
    } else select.title = `To pick one exact expiry, log in to ${bl()} and refresh the contract list on the F&O tab.`;
    if (want && [...select.options].some((o) => o.value === want)) select.value = want;
  }
  function readExpiryPick(select) {
    const v = select.value || "";
    if (v.startsWith("ahead:")) return { expiry: null, expiry_ahead: Number(v.slice(6)) };
    return { expiry: v || null, expiry_ahead: 0 };
  }

  // Where the panel shows: under the stock / F&O result, or under the optimiser's or the AI scan's.
  function placeDeploy(host) { const panel = $("#bt-deploy"); if (panel.parentElement !== host) host.prepend(panel); return panel; }

  function deployBlocked(text) {
    const panel = $("#bt-deploy");
    panel.hidden = false; $("#bt-deploy-go").disabled = true;
    ["#bt-deploy-symbol-label", "#bt-deploy-expiry-label"].forEach((id) => { $(id).hidden = true; });
    $("#bt-deploy-what").textContent = text;
  }

  // The optimiser's pick: the setting its latest walk-forward window chose (what it would trade now), else the best
  // on the whole period.
  function optimiserPick(r) {
    const chosen = (r.windows || []).filter((w) => w.params).pop();
    if (chosen) return { params: chosen.params, from: `the setting the latest walk-forward window chose (${chosen.train[0]} to ${chosen.train[1]})` };
    if (r.grid && r.grid[0] && r.grid[0].params) return { params: r.grid[0].params, from: "the best setting on the whole period" };
    return null;
  }

  function offerDeploy(kind, body, result) {
    Object.assign(deploy, { kind, body, result });
    const host = { optimise: "#opt-result", aiscan: "#scan-result" }[kind] || "#bt-result";
    const panel = placeDeploy($(host)), name = $("#bt-deploy-name");
    $("#bt-deploy-msg").textContent = ""; showError("#bt-deploy-error", null);
    const daily = !body.interval || body.interval === "1d";
    const nightRun = kind === "futures" && body.strategy === "overnight";      // buy today, sell tomorrow on a future
    const ownRun = kind === "futures" && futuresOnly(body.strategy);          // its own stoploss and target
    if (kind === "futures" && !daily && !nightRun && !ownRun) {
      deployBlocked(`Futures algos read day candles. Run this backtest on 1-day candles to make an algo from it.`); return;
    }
    if (kind === "optimise" && !optimiserPick(result)) { deployBlocked("No setting was chosen, so there is nothing to make an algo from."); return; }
    if (kind === "aiscan" && !result.winner) { deployBlocked("No strategy passed the checks on unseen data, so there is nothing to make an algo from."); return; }
    $("#bt-deploy-go").disabled = false;
    panel.hidden = !["stock", "structure", "futures", "options", "optimise", "aiscan"].includes(kind);
    if (panel.hidden) return;
    const stockKind = ["stock", "optimise", "aiscan"].includes(kind), fnoOptions = kind === "structure" || kind === "options";
    const strategyName = (key) => ((state.app.strategies.find((x) => x.key === key) || {}).name || key);
    const label = kind === "stock" ? `${result.symbol.replace(/\.(NS|BO)$/, "")} ${result.strategy.name}`
      : kind === "optimise" ? `${body.symbol.replace(/\.(NS|BO)$/, "")} ${strategyName(body.strategy)}`
      : kind === "aiscan" ? `${result.winner.name}`
      : kind === "options" ? `${body.underlying} ${{ calls: "calls", puts: "puts", both: "options" }[body.side]} ${strategyName(body.strategy)}`
      : result.strategy.name.split(" · ")[0] + " " + (body.underlying || "");
    name.value = algoName(label, kind === "options" && body.side === "both" ? 34 : 40);
    $("#bt-deploy-budget-label").hidden = !stockKind; $("#bt-deploy-loss-label").hidden = stockKind;
    $("#bt-deploy-symbol-label").hidden = kind !== "aiscan";
    $("#bt-deploy-expiry-label").hidden = !fnoOptions;
    if (stockKind) {
      const capital = Number(body.capital || $("#bt-capital").value || 100000);
      $("#bt-deploy-budget").value = Math.round(Math.min(kind === "stock" ? capital * Number(body.allocation_pct) / 100 : capital, 100000));
    }
    // The backtest's maximum loss in ₹ becomes the algo's (a live F&O algo needs one).
    if (["structure", "futures", "options"].includes(kind) && Number(body.stop_rs) > 0) $("#bt-deploy-loss").value = body.stop_rs;
    if (kind === "aiscan") {
      const rows = (result.per_stock || []).slice().sort((a, b) => (b.winner_oos_return_pct ?? -1e9) - (a.winner_oos_return_pct ?? -1e9));
      $("#bt-deploy-symbol").replaceChildren(...rows.map((x) => h("option", { value: x.symbol,
        text: `${x.symbol}${x.winner_oos_return_pct == null ? "" : ` · unseen ${pct(x.winner_oos_return_pct)}`}` })));
      const sync = () => { name.value = algoName(`${$("#bt-deploy-symbol").value} ${result.winner.name}`); };
      $("#bt-deploy-symbol").onchange = sync; sync();
    }
    if (fnoOptions) {
      const u = body.underlying, ek = kind === "options" ? optionsExpiryKind(u) : (body.expiry_kind || "weekly"), pick = $("#bt-deploy-expiry");
      fillExpiryPick(pick, u, ek, { ahead: Number(body.expiry_ahead || 0), minDays: body.min_days });
    }
    const positional = body.trade_type === "positional" || daily;
    const tail = " It is created stopped, in the mode you choose here (paper unless you pick live): start it from the Algos tab.";
    const expiryNote = " Expiry: “Each time” keeps trading the next expiry after each one ends; “Only” trades that one expiry and turns the algo off once it is over (after its exit on expiry day, or earlier if its exit days or minimum days rule it out).";
    const stockNote = (b) => (b.trade_type === "positional" || !b.interval || b.interval === "1d"
      ? "It is positional: delivery (CNC), held overnight, with any target and stoploss also placed at your broker as a GTT."
        + (!b.interval || b.interval === "1d" ? " It buys when the trade window in Settings opens." : " It buys during market hours (inside the trade window in Settings only if Settings enforces it).")
      : "It trades inside the trade window in Settings (" + `${state.app.settings.trade_start}–${state.app.settings.trade_end}, sell everything at ${state.app.settings.square_off}).`);
    const notes = {
      stock: (positional
        ? "The algo uses this strategy, candle size, these exit rules" + (body.max_hold_days ? " and the holding limit" : "") + ". " + stockNote(body)
        : "The algo uses this strategy, candle size and these exit rules. It trades inside the trade window in Settings"
        + ((body.trade_start !== state.app.settings.trade_start || body.trade_end !== state.app.settings.trade_end || body.square_off !== state.app.settings.square_off)
          ? ` (${state.app.settings.trade_start}–${state.app.settings.trade_end}, sell everything at ${state.app.settings.square_off}), not the times above: change them in Settings to match.` : ".")),
      optimise: kind === "optimise" ? `The algo trades ${body.symbol} with ${strategyName(body.strategy)} at ${Object.entries(optimiserPick(result).params).map(([k, v]) => `${k} ${v}`).join(", ")}: ${optimiserPick(result).from}, on the same candle size`
        + (Number(body.stop_loss_pct) ? ` and a ${body.stop_loss_pct}% stoploss` : "") + ". " + stockNote(body) : "",
      aiscan: kind === "aiscan" ? `The algo trades the stock you pick with the winner, ${result.winner.name} (${result.winner.settings}; ${result.winner.exits_text.toLowerCase()}), on day candles. ` + stockNote({ interval: "1d" })
        + " The scan judged it across the whole index: one stock alone can do worse." : "",
      structure: "The algo uses this option strategy, these times and days, strikes, lots, each leg's exit rules and the whole position's stoploss and target (₹ and %). The whole position closes at the maximum loss you set here (filled from the backtest's Stoploss in ₹ when you set one)." + expiryNote,
      options: kind === "options" ? `The algo buys ${body.side === "both" ? "calls while the strategy says buy and puts once it says sell: that is two algos, one for calls and one for puts" : body.side}`
        + ` on ${body.underlying}, ${Number(body.moneyness) ? `${Math.abs(body.moneyness)} strike(s) ${body.moneyness > 0 ? "in" : "out of"} the money` : "at the money"}, ${body.lots} lot(s), when ${strategyName(body.strategy)} on the index's ${daily ? "day candles says so (read at 09:20)" : `${state.app.intervals[body.interval].toLowerCase()} candles says so (read as each candle closes)`}, with this stoploss and target on the premium, and the backtest's target in ₹. `
        + (daily ? "The algo sells at the exit time on expiry day at the latest."
          : `It is intraday, as this backtest: it buys from 09:15, sells everything at ${state.app.settings.square_off} (the square-off time in Settings) the same day, and after a stoploss or target buys again only the next day.`)
        + ` It closes everything at the maximum loss you set here (filled from the backtest's maximum loss in ₹ when you set one).` + expiryNote : "",
      futures: ownRun ? "The algo holds the near-month future on this strategy's own stoploss, target and trailing stoploss, on the same candles, overnight. It runs in paper mode only for now. It also closes at the maximum loss you set here (0 for none), which the backtest has only when you set one."
        : "The algo holds the near-month future while this strategy says so, on day candles, with this stoploss and target in % of the price and the backtest's target in ₹. It closes everything at the maximum loss you set here (filled from the backtest's maximum loss in ₹ when you set one).",
    };
    if (kind === "stock" && result.mother) {
      const set = state.app.settings, closeEntry = Number((body.strategy_params || {}).entry) === 1;
      notes.stock = "The algo uses these mother candle settings and this candle size. It reads the setups from finished candles (your broker first, Yahoo when it cannot serve them), "
        + (closeEntry ? "and buys at the live price right after a candle closes above the mother candle's high," : "watches the live price and buys when it crosses the mother candle's high,")
        + " with the same stoploss and target prices, and trades each mother candle once."
        + (positional ? " It is positional: delivery (CNC), held overnight, with the stoploss and target also placed at your broker as a GTT. It buys during market hours (inside the trade window in Settings only if Settings enforces it)."
          : ` It is intraday: it buys inside the trade window in Settings (${set.trade_start}–${set.trade_end}) and sells everything at ${set.square_off}.`)
        + (Number((body.strategy_params || {}).direction) !== 1 ? " A stock algo buys only: the backtest's sell trades are not part of it. Run the backtest with Trade set to Buy breakouts only to see what the algo would have done." : "");
    }
    $("#bt-deploy-what").textContent = notes[kind] + tail;
  }

  async function createDeployedAlgo() {
    const button = $("#bt-deploy-go"), name = $("#bt-deploy-name").value, mode = $("#bt-deploy-mode").value;
    const { kind, body, result } = deploy;
    const made = [];
    showError("#bt-deploy-error", null); busy(button, true, "Creating…");
    try {
      const stockAlgo = async (fields) => { await api("/algos", { method: "POST", body: { name, budget: Number($("#bt-deploy-budget").value), mode, ...fields } }); made.push(name); await refreshAlgos(); };
      const maxLoss = Number($("#bt-deploy-loss").value || 0);
      if (kind === "stock") {
        let strategy = body.strategy, params = body.strategy_params || {};
        if (body.rules) {                // rules typed on the screen: saved as a strategy so the algo can run them
          const saved = await api("/strategies", { method: "POST", body: { name, ...body.rules } }).catch((err) => {
            throw /already exists/.test(err.message) ? new Error("Your rules are saved as a strategy under the algo's name, and a strategy with that name already exists. Change the algo name.") : err;
          });
          strategy = saved.key; params = {};
          await reloadStrategies();
        }
        const levels = (state.app.strategies.find((s) => s.key === strategy) || {}).own_levels;
        if (levels) params = { ...params, direction: 1 };          // a stock algo buys only
        await stockAlgo({ symbol: body.symbol, strategy, strategy_params: params, interval: body.interval,
          trade_type: body.trade_type, max_hold_days: body.max_hold_days || 0, late_candles: body.late_candles || 0,
          late_max_pct: body.late_max_pct || 1, backtest: backtestOf(result, result.params.capital * result.params.allocation_pct / 100), exits: levels ? null : body.exits,
          steps: levels ? null : body.steps, adds: levels ? null : body.adds });
      } else if (kind === "optimise") {
        await stockAlgo({ symbol: body.symbol, strategy: body.strategy, strategy_params: optimiserPick(result).params, interval: body.interval,
          trade_type: body.trade_type, max_hold_days: 0, exits: { unit: "pct", stop_loss: Number(body.stop_loss_pct || 0) } });
      } else if (kind === "aiscan") {
        const w = result.winner;
        await stockAlgo({ symbol: $("#bt-deploy-symbol").value + ".NS", strategy: w.strategy, strategy_params: w.params, interval: "1d",
          trade_type: "positional", max_hold_days: 0, exits: { unit: "pct", stop_loss: Number(w.exits[0] || 0), target: Number(w.exits[1] || 0) } });
      } else if (kind === "structure") {
        await api("/fno-algos", { method: "POST", body: { name, kind: "structure", structure: body.structure, underlying: body.underlying,
          expiry_kind: body.expiry_kind, ...readExpiryPick($("#bt-deploy-expiry")), schedule: body.mode, entry_time: body.entry_time, exit_time: body.exit_time,
          exit_days_before: body.exit_days_before, exit_weekday: body.exit_weekday ?? null, exit_expiry: body.exit_expiry ?? null, min_days: body.min_days, strategy: body.strategy, weekdays: body.weekdays, dte: body.dte || [], k: body.k, w: body.w,
          legs: body.legs, lots: body.lots, leg_exits: body.leg_exits, leg_scope: body.leg_scope, hedge_exit: body.hedge_exit || "all", play: body.play || null, max_loss: maxLoss, target: Number(body.target_rs || 0),
          stop_pct: Number(body.stop_pct || 0), target_pct: Number(body.target_pct || 0), pct_of: body.pct_of || "premium", rr: Number(body.rr || 0), margin_pct: body.margin_pct, mode, steps: body.steps, adds: body.adds, lock: body.lock || null, entry_filter: body.entry_filter || null, backtest: backtestOf(result, body.lots) } });
        made.push(name); await refreshFnoAlgos();
      } else if (kind === "options") {
        // Bought calls lean bullish (on while the strategy is long); bought puts bearish (on once it has turned flat),
        // as the backtest buys them. Positive moneyness is in the money: a lower call strike, a higher put strike.
        const sides = body.side === "both" ? ["calls", "puts"] : [body.side], m = Math.round(Number(body.moneyness || 0));
        const intraday = Boolean(body.interval) && body.interval !== "1d";
        for (const side of sides) {
          const call = side === "calls", each = sides.length > 1 ? `${name} ${side}` : name;
          await api("/fno-algos", { method: "POST", body: { name: each, kind: "structure", structure: "custom", bias: call ? "bull" : "bear",
            legs: [{ side: "BUY", type: call ? "CE" : "PE", strikes: call ? -m : m, lots: 1, expiry: "near" }],
            backtest: sides.length > 1 ? null : backtestOf(result, body.lots),      // calls and puts together say little about either
            underlying: body.underlying, expiry_kind: optionsExpiryKind(body.underlying), ...readExpiryPick($("#bt-deploy-expiry")),
            schedule: "signal", strategy: body.strategy, strategy_params: body.strategy_params, interval: body.interval || "1d",
            ...(intraday ? { trade_type: body.trade_type || "intraday" } : {}),
            // Intraday candles, as the backtest: entries from the open until the square-off time in Settings, where an
            // intraday trade sells everything (a positional one holds overnight).
            entry_time: intraday ? "09:15" : "09:20", exit_time: intraday ? state.app.settings.square_off : "15:15",
            min_days: body.min_days, lots: body.lots, leg_scope: "bought",
            // A risk:reward becomes the target it worked out: the leg's % one, or the ₹ one (as the backtest had it).
            leg_exits: { unit: "pct", stop_loss: Number(body.stop_pct || 0), target: body.rr > 0 ? (body.stop_pct > 0 ? body.rr * body.stop_pct : 0) : Number(body.target_pct || 0) }, max_loss: maxLoss,
            target: body.rr > 0 ? (body.stop_pct > 0 ? 0 : body.rr * Number(body.stop_rs || 0)) : Number(body.target_rs || 0), mode,
            steps: optionSteps(body.steps, result.lot_size), adds: optionAdds(body.adds, result.lot_size) } });
          made.push(each);
        }
        await refreshFnoAlgos();
      } else if (kind === "futures") {
        const p = body.strategy_params || {}, clock = (n) => `${String(Math.floor(n / 100)).padStart(2, "0")}:${String(n % 100).padStart(2, "0")}`;
        const night = body.strategy === "overnight"
          ? { schedule: "overnight", direction: Number(p.side) === -1 ? "short" : "long", entry_time: clock(Number(p.enter_at || 1515)), exit_time: clock(Number(p.exit_at || 930)), strategy: null, strategy_params: null }
          : { schedule: "signal", direction: body.direction, strategy: body.strategy, strategy_params: body.strategy_params,
            ...(futuresOnly(body.strategy) ? { interval: body.interval, trade_type: "positional" } : {}) };
        if (night.schedule === "overnight" && Number(p.when || 0)) throw new Error("The F&O algo's enter today, exit tomorrow has no up-day / down-day filter yet. Set Enter to Every day in the backtest to make an algo from it.");
        await api("/fno-algos", { method: "POST", body: { name, kind: "futures", underlying: body.underlying,
          expiry_kind: "monthly", ...night, lots: body.lots,
          max_loss: maxLoss, target: Number(body.target_rs || 0), stop_pct: Number(body.stop_pct || 0), target_pct: Number(body.target_pct || 0),
          rr: Number(body.rr || 0), margin_pct: body.margin_pct, mode, steps: body.steps, adds: body.adds, backtest: backtestOf(result, body.lots) } });
        made.push(name); await refreshFnoAlgos();
      }
      const tab = ["stock", "optimise", "aiscan"].includes(kind) ? "stocks" : "fno";
      $("#bt-deploy-msg").replaceChildren(`Created ${made.map((x) => `“${x}”`).join(" and ")} (${mode === "live" ? "live" : "paper"}), stopped. `,
        h("button", { type: "button", text: "Open Algos", onclick: () => { selectTab("algos"); $(`#algo-kind button[data-kind=${tab}]`).click(); } }));
    } catch (err) {
      showError("#bt-deploy-error", made.length ? new Error(`Created “${made.join("”, “")}”, then: ${err.message}`) : err);
      if (made.length) await refreshFnoAlgos();
    }
    busy(button, false);
  }
  $("#bt-deploy-go").addEventListener("click", createDeployedAlgo);

  // Calmar with its warning: a short test, or one with few trades, may not have met its worst fall yet.
  function calmarTile(m, checks) {
    const thin = checks && [checks.few_trades ? `under ${checks.min_trades || 30} trades` : "", checks.short_period ? "under a year" : ""].filter(Boolean).join(", ");
    return h("div", { class: "tile" }, h("div", { class: "k", text: "Calmar" }), h("div", { class: "v", text: m.calmar == null ? "–" : m.calmar.toFixed(2) }),
      h("div", { class: "s" + (thin && m.calmar != null ? " warn" : ""), text: m.calmar == null ? "worst fall too small to divide by" : thin ? `A guide only: ${thin}` : "CAGR ÷ max drawdown" }));
  }

  // What an algo keeps of the backtest it is made from. ``size``: the lots or the rupees that backtest traded with.
  function backtestOf(r, size) {
    const m = r.metrics, c = m.checks || {};
    return { sharpe: m.sharpe, calmar: m.calmar, cagr_pct: m.cagr_pct, max_drawdown_pct: m.max_drawdown_pct, trades: m.trades,
      capital: r.params.capital, size, start: r.period.start, end: r.period.end, short: Boolean(c.few_trades || c.short_period) };
  }

  function renderBacktest(r) {
    lastBacktest = r;
    showError("#bt-export-error", null);
    ["#bt-tiles", "#bt-trades-panel", "#bt-export-row"].forEach((id) => { $(id).hidden = Boolean(r.structure); });
    if (!r.structure) $("#bt-structure-result").hidden = true;
    $("#bt-result").hidden = false;
    placeDeploy($("#bt-result")).hidden = true;
    const m = r.metrics;
    const tile = (k, v, s) => h("div", { class: "tile" }, h("div", { class: "k", text: k }), h("div", { class: "v", text: v }), s ? h("div", { class: "s", text: s }) : null);
    $("#bt-tiles").replaceChildren(...[
      tile("Total return", pct(m.total_return_pct), `Buy & hold ${pct(r.buy_hold.total_return_pct)}`),
      tile("CAGR", pct(m.cagr_pct), r.benchmark ? `${r.benchmark_name} ${pct(r.benchmark.cagr_pct)}` : null),
      tile("Max drawdown", pct(m.max_drawdown_pct, false), `on ${m.max_drawdown_date}`),
      tile("Sharpe", m.sharpe == null ? "–" : m.sharpe.toFixed(2), `Sortino ${m.sortino == null ? "–" : m.sortino.toFixed(2)}`),
      calmarTile(m, m.checks),
      tile("Win rate", m.win_rate_pct == null ? "–" : m.win_rate_pct + "%", `${m.trades} closed trade${m.trades === 1 ? "" : "s"}`),
      tile("Profit factor", m.profit_factor == null ? "–" : m.profit_factor.toFixed(2), `In market ${m.exposure_pct}% of days`),
      tile("Final value", rupees(m.final_value), `from ${rupees(r.params.capital)}`),
      tile("Charges paid", rupees(m.total_charges), "STT, stamp, GST, DP"),
      m.reentries ? tile("Re-entries", String(m.reentries), "after a stoploss") : null,
      r.data_source ? tile("Prices from", r.data_source.name, `${r.data_source.first} to ${r.data_source.last}`) : null].filter(Boolean));
    renderChecks(r);
    renderMother(r);
    renderPrevday(r);
    renderEmaRetest(r);
    renderStepsCompare(r);
    renderAddsCompare(r);
    $("#bt-chart-title").textContent = `Portfolio value · ${r.symbol} · ${r.strategy.name} · ${state.app.intervals[r.interval]} candles · ${r.structure ? "" : r.trade_type === "intraday" ? "Intraday · " : "Positional · "}${r.period.start} to ${r.period.end}`;
    $("#bt-note").textContent = r.data_note || ""; $("#bt-note").hidden = !r.data_note;
    const series = [{ name: r.strategy.name, color: "var(--s1)", points: r.equity },
      { name: r.buy_hold_name || "Buy & hold " + r.symbol, color: "var(--s2)", points: r.buy_hold_equity }];
    if (r.benchmark_equity) series.push({ name: r.benchmark_name, color: "var(--s3)", points: r.benchmark_equity });
    drawChart($("#bt-chart"), $("#bt-legend"), series);
    const stat = (label, get, fmt) => ({ label, get, fmt });
    const rows = [stat("Total return", (x) => x.total_return_pct, pct), stat("CAGR", (x) => x.cagr_pct, pct),
      stat("Volatility", (x) => x.volatility_pct, (v) => pct(v, false)), stat("Sharpe", (x) => x.sharpe, (v) => (v == null ? "–" : v.toFixed(2))),
      stat("Calmar", (x) => x.calmar, (v) => (v == null ? "–" : v.toFixed(2))),
      stat("Max drawdown", (x) => x.max_drawdown_pct, (v) => pct(v, false)), stat("Final value", (x) => x.final_value, (v) => rupees(v))];
    const cols = [{ name: r.strategy.name, data: m }, { name: "Buy & hold", data: r.buy_hold }];
    if (r.benchmark) cols.push({ name: r.benchmark_name, data: r.benchmark });
    $("#bt-compare").replaceChildren(h("table", {},
      h("thead", {}, h("tr", {}, h("th", { text: "" }), cols.map((c) => h("th", { class: "num", text: c.name })))),
      h("tbody", {}, rows.map((row) => h("tr", {}, h("td", { text: row.label }), cols.map((c) => h("td", { class: "num", text: row.fmt(row.get(c.data)) })))))),
      r.benchmark_note ? h("p", { class: "hint", text: r.benchmark_note }) : null);
    if (r.portfolio) {
      $("#bt-trades").replaceChildren(table([{ label: "ETF", get: (a) => a.symbol }, { label: "Weight", num: true, get: (a) => a.weight + "%" }], r.assets, ""),
        h("p", { class: "hint", text: `${m.trades} rebalances.` }));
      return;
    }
    $("#bt-trades").replaceChildren(table([
      ...(r.simulated ? [{ label: "Contract", get: (t) => t.contract }] : []),
      ...(r.structure ? [{ label: "Legs stopped out", num: true, get: (t) => t.legs_stopped }, { label: "Re-entries", num: true, get: (t) => t.reentries || 0 },
        { label: "Margin", num: true, get: (t) => rupees(t.margin) }] : []),
      ...(r.futures ? [{ label: "Side", get: (t) => t.side }, { label: "Rolls", num: true, get: (t) => t.rolls }] : []),
      ...(r.prevday ? [{ label: "Setup", get: (t) => `${t.setup} · ${t.option}` }, { label: "Strike rule", get: (t) => t.strike_rule },
        { label: "NIFTY in", num: true, get: (t) => inr2.format(t.spot_entry) }, { label: "Stoploss", num: true, get: (t) => inr2.format(t.stop) },
        { label: "Target", num: true, get: (t) => inr2.format(t.target) }, { label: "NIFTY out", num: true, get: (t) => inr2.format(t.spot_exit) },
        { label: "Result in R", num: true, get: (t) => (t.r_multiple == null ? "–" : (t.r_multiple > 0 ? "+" : "") + t.r_multiple.toFixed(2) + "R"), tone: (t) => tone(t.pnl) }] : []),
      ...(r.emaretest ? [{ label: "Setup", get: (t) => `${t.setup} · ${t.option}`, tone: (t) => (t.setup === "Sell" ? -1 : 1) },
        { label: "Cross · pullback", get: (t) => `${t.cross_at} · ${t.pullback_at}` },
        { label: "Index in", num: true, get: (t) => inr2.format(t.spot_entry) }, { label: "Stoploss", num: true, get: (t) => inr2.format(t.stop) },
        { label: "Target", num: true, get: (t) => inr2.format(t.target) }, { label: "Index out", num: true, get: (t) => inr2.format(t.spot_exit) },
        { label: "Result in R", num: true, get: (t) => (t.r_multiple == null ? "–" : (t.r_multiple > 0 ? "+" : "") + t.r_multiple.toFixed(2) + "R"), tone: (t) => tone(t.pnl) }] : []),
      ...(r.mother ? [{ label: "Buy / Sell", get: (t) => (t.side === "SHORT" ? "Sell" : "Buy"), tone: (t) => (t.side === "SHORT" ? -1 : 1) },
        { label: "Mother candle", get: (t) => `${t.mother} (₹${inr2.format(t.mother_low)}–₹${inr2.format(t.mother_high)})` }] : []),
      ...(r.plan ? [{ label: "Buy / Sell short", get: (t) => (t.side === "SHORT" ? "Sell short" : "Buy"), tone: (t) => (t.side === "SHORT" ? -1 : 1) },
        { label: "Signal", get: (t) => t.signal }] : []),
      { label: "Entry", get: (t) => t.entry_date + (t.reentry ? " (re-entry)" : "") }, { label: "Exit", get: (t) => t.exit_date || "open" },
      { label: "Qty", num: true, get: (t) => inr.format(t.quantity) },
      { label: r.structure ? "Net credit (+) / debit (−) per unit" : "Entry ₹", num: true, get: (t) => inr2.format(t.entry_price) },
      { label: r.structure ? "Index at exit" : "Exit ₹", num: true, get: (t) => inr2.format(t.exit_price) },
      { label: "Net P&L", num: true, get: (t) => rupees(t.pnl), tone: (t) => tone(t.pnl) },
      { label: "Return", num: true, get: (t) => pct(t.return_pct), tone: (t) => tone(t.pnl) },
      ...(r.trades.some((t) => t.worst_pct != null) ? [{ label: "Lowest / highest", num: true, get: (t) => `${pct(t.worst_pct, false)} / ${pct(t.best_pct)}` }] : []),
      ...(r.plan ? [{ label: "Stoploss ₹", num: true, get: (t) => (t.stop == null ? "none" : inr2.format(t.stop)) },
        { label: "Target ₹", num: true, get: (t) => (t.target == null ? "none" : inr2.format(t.target)) },
        { label: "Result in R", num: true, get: (t) => (t.r_multiple == null ? "–" : (t.r_multiple > 0 ? "+" : "") + t.r_multiple.toFixed(2) + "R"), tone: (t) => tone(t.pnl) },
        { label: "Filled", get: (t) => t.how }] : []),
      ...(r.mother ? [{ label: "Stoploss ₹", num: true, get: (t) => inr2.format(t.stop) },
        { label: "Target ₹", num: true, get: (t) => (t.target == null ? "none" : inr2.format(t.target)) },
        { label: "Result in R", num: true, get: (t) => (t.r_multiple == null ? "–" : (t.r_multiple > 0 ? "+" : "") + t.r_multiple.toFixed(2) + "R"), tone: (t) => tone(t.pnl) },
        { label: "Bought / sold", get: (t) => t.how }] : []),
      { label: "Days", num: true, get: (t) => t.days }, { label: "Exit reason", get: (t) => t.exit },
      ...(r.trades.some((t) => t.partials) ? [{ label: "Booked in steps", get: (t) => (t.partials ? stepsText(t.partials) : "") }] : []),
      ...(r.trades.some((t) => t.adds) ? [{ label: "Added", get: (t) => (t.adds ? addsText(t.adds) : "") },
        { label: "Average entry ₹", num: true, get: (t) => (t.average_price == null ? "–" : inr2.format(t.average_price)) }] : []),
    ], r.trades.slice().reverse(), "The strategy made no trades in this period."));
  }

  // The result on screen as an Excel workbook: every tile, trade, month and chart, plus the trust checks as worded here.
  let lastBacktest = null;
  async function exportBacktest() {
    const button = $("#bt-export");
    showError("#bt-export-error", null);
    if (!lastBacktest) return;
    const checks = $$("#bt-checks li").map((li) => ({ tone: li.classList.contains("warn") ? "warn" : li.classList.contains("ok") ? "ok" : "", text: li.textContent }));
    const howTo = $("#bt-result > .panel.note");
    const notes = howTo && !lastBacktest.portfolio ? [howTo.textContent.trim()] : [];
    busy(button, true, "Making the file…");
    try {
      let response;
      try {
        response = await fetch("/api/backtest/export.xlsx", { method: "POST", headers: { "X-Desk-Token": TOKEN, "Content-Type": "application/json" },
          body: JSON.stringify({ result: lastBacktest, checks, notes }) });
      } catch (err) { throw new Error("The desk is not answering. Check your connection and try again."); }
      if (!response.ok) {
        const payload = await response.json().catch(() => ({}));
        if (response.status === 401 && payload.signed_out) window.location.replace("/login");
        throw new Error(payload.error || `Export failed (${response.status})`);
      }
      await saveResponse(response, "backtest.xlsx");
    } catch (err) { showError("#bt-export-error", err); }
    busy(button, false);
  }
  $("#bt-export").addEventListener("click", exportBacktest);

  // Mother candle breakout: how many setups formed, which were traded, and why the rest were not.
  function renderMother(r) {
    if (r.plan && !r.mother) { renderPlan(r); return; }
    const panel = $("#bt-mother"), x = r.mother;
    panel.hidden = !x;
    if (!x) { panel.replaceChildren(); return; }
    const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
    const skipped = Object.entries(x.skipped || {}).map(([why, n]) => `${n} ${why}`);
    const lines = [
      `${plural(x.setups, "mother candle", "mother candles")} with an inside candle; ${x.armed} armed in the test period; ${plural(x.entries, "trade", "trades")} (${x.long_trades} buy, ${x.short_trades} sell closed).`,
      x.average_r == null ? null : `Average closed trade: ${x.average_r > 0 ? "+" : ""}${x.average_r.toFixed(2)}R, where 1R is the planned loss from the entry to the stoploss (charges included in the result).`,
      x.against_trend ? `${plural(x.against_trend, "breakout", "breakouts")} against the bigger trend not taken.` : null,
      skipped.length ? `Not taken: ${skipped.join(", ")}.` : null,
      ...(x.notes || []),
      x.finer && x.finer.days_loaded ? `Smaller candles (${x.finer.label}, from ${x.finer.source}) were loaded for ${plural(x.finer.days_loaded, "day", "days")}.` : null,
    ].filter(Boolean);
    panel.replaceChildren(h("h3", { text: "Mother candle breakouts" }), h("p", { class: "hint", text: x.rules + "." }),
      h("ul", {}, lines.map((t) => h("li", { text: t }))));
  }

  // A builder strategy with an entry/exit plan: signals, orders, skips and the stoploss-first assumption.
  function renderPlan(r) {
    const panel = $("#bt-mother"), x = r.plan;
    panel.hidden = !x;
    if (!x) { panel.replaceChildren(); return; }
    const skipped = Object.entries(x.skipped || {}).map(([why, n]) => `${n} ${why}`);
    const lines = [
      `${x.signals} signal${x.signals === 1 ? "" : "s"}; ${x.orders ? `${x.orders} order${x.orders === 1 ? "" : "s"} at a level; ` : ""}${x.long_trades} buy and ${x.short_trades} sell-short trades closed.`,
      x.average_r == null ? null : `Average closed trade: ${x.average_r > 0 ? "+" : ""}${x.average_r.toFixed(2)}R, where 1R is the planned loss from the entry to the stoploss (charges included).`,
      skipped.length ? `Not taken: ${skipped.join(", ")}.` : null, ...(x.notes || [])].filter(Boolean);
    panel.replaceChildren(h("h3", { text: "Entry and exit plan" }), h("p", { class: "hint", text: x.rules }), h("ul", {}, lines.map((t) => h("li", { text: t }))));
  }

  // Previous Day Breakout: the result by year, by setup and by strike row.
  function renderPrevday(r) {
    const panel = $("#bt-prevday-sum"), x = r.prevday;
    panel.hidden = !x;
    if (!x) { panel.replaceChildren(); return; }
    const cols = (first) => [{ label: first, get: (g) => g.name }, { label: "Trades", num: true, get: (g) => g.trades },
      { label: "Winners", num: true, get: (g) => (g.trades ? Math.round(g.wins / g.trades * 100) + "%" : "–") },
      { label: "Net P&L", num: true, get: (g) => rupees(g.pnl), tone: (g) => tone(g.pnl) },
      { label: "NIFTY points", num: true, get: (g) => (g.points > 0 ? "+" : "") + inr.format(Math.round(g.points)) }];
    panel.replaceChildren(h("h3", { text: "Previous Day Breakout" }),
      h("p", { class: "hint", text: "Net P&L is after slippage and charges, on modelled option prices. NIFTY points are what the index moved for each trade, before any option pricing: positive points with a negative P&L mean the option's time decay and costs ate the move." }),
      h("div", { class: "grid2" },
        h("div", {}, h("h4", { text: "By year" }), table(cols("Year"), x.by_year, "No trades.")),
        h("div", {}, h("h4", { text: "By strike row (days left to expiry)" }), table(cols("Row"), x.by_row, "No trades."),
          h("h4", { text: "By setup" }), table(cols("Setup"), x.by_setup, "No trades."))));
  }

  // EMA Retest: the result by year, by side and by how the trades ended.
  function renderEmaRetest(r) {
    const panel = $("#bt-emaretest-sum"), x = r.emaretest;
    panel.hidden = !x;
    if (!x) { panel.replaceChildren(); return; }
    const cols = (first) => [{ label: first, get: (g) => g.name }, { label: "Trades", num: true, get: (g) => g.trades },
      { label: "Winners", num: true, get: (g) => (g.trades ? Math.round(g.wins / g.trades * 100) + "%" : "–") },
      { label: "Net P&L", num: true, get: (g) => rupees(g.pnl), tone: (g) => tone(g.pnl) },
      { label: "Index points", num: true, get: (g) => (g.points > 0 ? "+" : "") + inr.format(Math.round(g.points)) },
      { label: "Average R", num: true, get: (g) => (g.avg_r == null ? "–" : (g.avg_r > 0 ? "+" : "") + g.avg_r.toFixed(2)) }];
    const avg = x.avg_r == null ? "no trades" : `${x.avg_r > 0 ? "+" : ""}${x.avg_r.toFixed(2)}R a trade on average`;
    panel.replaceChildren(h("h3", { text: "EMA Retest" }),
      h("p", { class: "hint", text: `${avg}; ${x.cancelled} setup${x.cancelled === 1 ? "" : "s"} cancelled by a close beyond the EMA before the entry. ` +
        (x.trade_on === "index" ? "Net P&L is the index move × quantity, before costs." : "Net P&L is after slippage and charges, on modelled option prices. Index points are what the index moved for each trade: positive points with a negative P&L mean time decay and costs ate the move.") }),
      h("div", { class: "grid2" },
        h("div", {}, h("h4", { text: "By year" }), table(cols("Year"), x.by_year, "No trades.")),
        h("div", {}, h("h4", { text: "Buy or Sell" }), table(cols("Side"), x.by_side, "No trades."),
          h("h4", { text: "How the trades ended" }), table(cols("Exit"), x.by_exit, "No trades."))));
  }

  // With profit steps the same backtest is also run with one exit: did the steps help?
  function renderStepsCompare(r) {
    const panel = $("#bt-steps-compare"), c = r.steps_compare;
    panel.hidden = !c;
    if (!c) { panel.replaceChildren(); return; }
    const a = c.with_steps, b = c.single_exit;
    const rows = [["Total return", (x) => pct(x.total_return_pct)], ["Final value", (x) => rupees(x.final_value)],
      ["Max drawdown", (x) => pct(x.max_drawdown_pct, false)], ["Win rate", (x) => (x.win_rate_pct == null ? "–" : x.win_rate_pct + "%")],
      ["Average win", (x) => (x.avg_win == null ? "–" : rupees(x.avg_win))], ["Average loss", (x) => (x.avg_loss == null ? "–" : rupees(x.avg_loss))],
      ["Profit factor", (x) => (x.profit_factor == null ? "–" : x.profit_factor.toFixed(2))], ["Closed trades", (x) => String(x.trades)]];
    const verdict = c.better === "steps" ? `Booking in steps ended ${rupees(c.difference)} ahead of one exit.`
      : c.better === "single" ? `One exit ended ${rupees(-c.difference)} ahead: in this period the steps cost money. Try other levels, move the stoploss to cost, or leave them off.`
        : "Booking in steps ended level with one exit.";
    panel.replaceChildren(h("h3", { text: "Book profit in steps, against one exit" }),
      h("p", { class: c.better === "single" ? "warnbox" : "hint", text: `${verdict} ${c.steps_booked} part${c.steps_booked === 1 ? "" : "s"} booked in steps.` }),
      h("div", { class: "scroll" }, h("table", {},
        h("thead", {}, h("tr", {}, h("th", { text: "" }), h("th", { class: "num", text: "With steps" }), h("th", { class: "num", text: "One exit" }))),
        h("tbody", {}, rows.map(([label, get]) => h("tr", {}, h("td", { text: label }), h("td", { class: "num", text: get(a) }), h("td", { class: "num", text: get(b) })))))),
      h("p", { class: "hint", text: "Same strategy, dates and exit rules; only the steps differ. Booking part early usually raises the win rate and lowers the average win: judge it by the final value and the drawdown." }));
  }

  // With adds the same backtest is also run without them: did adding to winners help?
  function renderAddsCompare(r) {
    const panel = $("#bt-adds-compare"), c = r.adds_compare;
    panel.hidden = !c;
    if (!c) { panel.replaceChildren(); return; }
    const a = c.with_adds, b = c.without_adds;
    const rows = [["Total return", (x) => pct(x.total_return_pct)], ["Final value", (x) => rupees(x.final_value)],
      ["Max drawdown", (x) => pct(x.max_drawdown_pct, false)], ["Win rate", (x) => (x.win_rate_pct == null ? "–" : x.win_rate_pct + "%")],
      ["Average win", (x) => (x.avg_win == null ? "–" : rupees(x.avg_win))], ["Average loss", (x) => (x.avg_loss == null ? "–" : rupees(x.avg_loss))],
      ["Profit factor", (x) => (x.profit_factor == null ? "–" : x.profit_factor.toFixed(2))], ["Closed trades", (x) => String(x.trades)]];
    const name = c.direction === "down" ? "Averaging down" : "Adding to winners";
    const verdict = c.better === "adds" ? `${name} ended ${rupees(c.difference)} ahead of keeping the first size.`
      : c.better === "without" ? `Keeping the first size ended ${rupees(-c.difference)} ahead: in this period the adds cost money. Try ${c.direction === "down" ? "deeper" : "higher"} levels, smaller adds, or leave them off.`
        : `${name} ended level with keeping the first size.`;
    panel.replaceChildren(h("h3", { text: `${c.direction === "down" ? "Average down" : "Add to winners"}, against keeping the first size` }),
      h("p", { class: c.better === "without" ? "warnbox" : "hint", text: `${verdict} ${c.adds_made} add${c.adds_made === 1 ? "" : "s"} made` + (c.adds_skipped ? `, ${c.adds_skipped} skipped for want of money.` : ".") }),
      h("div", { class: "scroll" }, h("table", {},
        h("thead", {}, h("tr", {}, h("th", { text: "" }), h("th", { class: "num", text: "With adds" }), h("th", { class: "num", text: "Without adds" }))),
        h("tbody", {}, rows.map(([label, get]) => h("tr", {}, h("td", { text: label }), h("td", { class: "num", text: get(a) }), h("td", { class: "num", text: get(b) })))))),
      h("p", { class: "hint", text: (c.direction === "down" ? "Same strategy, dates and exit rules; only the adds differ. Averaging down lowers the average entry but makes the position bigger while it is losing: judge it by the final value, the drawdown and the average loss, not the trades it rescued."
        : "Same strategy, dates and exit rules; only the adds differ. Adds raise the average entry, so a winner that reverses can end as a loss: judge them by the final value and the drawdown, not the best trade.")
        + (r.futures || r.structure || r.simulated ? "" : " With adds the first buy of shares is smaller (the same money pays for the adds), so part of the difference comes from that.") }));
  }

  function drawChart(host, legend, series) {
    const NS = "http://www.w3.org/2000/svg";
    const W = 1000, H = 340, pad = { l: 70, r: 16, t: 10, b: 26 };
    const svg = (tag, attrs) => { const el = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v); return el; };
    const dates = series[0].points.map((p) => p[0]);
    const byDate = series.map((s) => new Map(s.points));
    const all = series.flatMap((s) => s.points.map((p) => p[1]));
    let lo = Math.min(...all), hi = Math.max(...all);
    const span = hi - lo || hi * 0.1 || 1;
    lo -= span * 0.05; hi += span * 0.05;
    const x = (i) => pad.l + (dates.length === 1 ? 0 : (i / (dates.length - 1)) * (W - pad.l - pad.r));
    const y = (v) => pad.t + (1 - (v - lo) / (hi - lo)) * (H - pad.t - pad.b);
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Portfolio value over time: " + series.map((s) => s.name).join(", ") });
    const compact = (v) => (v >= 1e7 ? (v / 1e7).toFixed(2) + " Cr" : v >= 1e5 ? (v / 1e5).toFixed(2) + " L" : inr.format(v));
    for (let i = 0; i <= 4; i++) {
      const value = lo + ((hi - lo) * i) / 4, yy = y(value);
      root.append(svg("line", { class: "grid", x1: pad.l, x2: W - pad.r, y1: yy, y2: yy }));
      const label = svg("text", { x: pad.l - 8, y: yy + 4, "text-anchor": "end" }); label.textContent = "₹" + compact(value); root.append(label);
    }
    const ticks = Math.min(6, dates.length);
    for (let i = 0; i < ticks; i++) {
      const index = Math.round((i / Math.max(ticks - 1, 1)) * (dates.length - 1));
      const label = svg("text", { x: x(index), y: H - 6, "text-anchor": i === 0 ? "start" : i === ticks - 1 ? "end" : "middle" });
      label.textContent = dates[index].slice(0, 7); root.append(label);
    }
    series.forEach((s, si) => {
      let d = "", pen = false;
      dates.forEach((date, i) => {
        const v = byDate[si].get(date);
        if (v == null) { pen = false; return; }
        d += `${pen ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`; pen = true;
      });
      root.append(svg("path", { d, fill: "none", stroke: s.color, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }));
    });
    const cross = svg("line", { class: "cross", y1: pad.t, y2: H - pad.b, visibility: "hidden" });
    const dots = series.map((s) => svg("circle", { r: 4, fill: s.color, stroke: "var(--surface)", "stroke-width": 2, visibility: "hidden" }));
    root.append(cross, ...dots);
    const tip = $("#tooltip");
    const hide = () => { cross.setAttribute("visibility", "hidden"); dots.forEach((dot) => dot.setAttribute("visibility", "hidden")); tip.hidden = true; };
    root.addEventListener("pointermove", (event) => {
      const box = root.getBoundingClientRect();
      const px = ((event.clientX - box.left) / box.width) * W;
      const i = Math.max(0, Math.min(dates.length - 1, Math.round(((px - pad.l) / (W - pad.l - pad.r)) * (dates.length - 1))));
      cross.setAttribute("x1", x(i)); cross.setAttribute("x2", x(i)); cross.setAttribute("visibility", "visible");
      const rows = [h("div", {}, h("strong", { text: dates[i] }))];
      series.forEach((s, si) => {
        const v = byDate[si].get(dates[i]);
        if (v == null) { dots[si].setAttribute("visibility", "hidden"); return; }
        dots[si].setAttribute("cx", x(i)); dots[si].setAttribute("cy", y(v)); dots[si].setAttribute("visibility", "visible");
        rows.push(h("div", {}, h("i", { style: `background:${s.color}` }), `${s.name}: ${rupees(v)}`));
      });
      tip.replaceChildren(...rows); tip.hidden = false;
      const tw = tip.offsetWidth, left = event.clientX + 14 + tw > window.innerWidth ? event.clientX - tw - 14 : event.clientX + 14;
      tip.style.left = left + "px"; tip.style.top = Math.max(8, event.clientY - 20) + "px";
    });
    root.addEventListener("pointerleave", hide);
    host.replaceChildren(root);
    legend.replaceChildren(...series.map((s) => h("span", {}, h("i", { style: `background:${s.color}` }), s.name)));
  }

  // -- agent backtest ------------------------------------------------------------

  $("#form-bta").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.target, button = $("button[type=submit]", form);
    showError("#bta-error", null);
    busy(button, true, "Starting…");
    try {
      const { job } = await api("/backtest/agents", { method: "POST", body: {
        symbols: form.symbols.value, start: form.start.value, end: form.end.value, every_n_days: Number(form.every_n_days.value) } });
      $("#bta-job").hidden = false; $("#bta-result").replaceChildren(); $("#bta-log").textContent = "";
      watchJob(job.id, { title: $("#bta-title"), status: $("#bta-status"), log: $("#bta-log") }, (done) => {
        busy(button, false);
        if (done.status !== "done") return;
        const r = done.result;
        $("#bta-result").replaceChildren(
          h("p", {}, `${r.cells_run} run, ${r.skipped} skipped, ${r.failures.length} failed · ${r.resolved} scored, ${r.pending} pending`),
          table([{ label: "Rating", get: (x) => x.rating }, { label: "Count", num: true, get: (x) => x.count },
            { label: "Called direction", num: true, get: (x) => (x.hit_rate_pct == null ? "n/a" : x.hit_rate_pct + "%") },
            { label: "Mean alpha vs benchmark", num: true, get: (x) => pct(x.mean_alpha_pct), tone: (x) => tone(x.mean_alpha_pct) }],
          r.by_rating, "No decision has settled yet: outcomes need 5 trading days after each date."),
          r.failures.length ? h("div", { class: "warnbox", text: "Failed: " + r.failures.map((f) => `${f[0]} ${f[1]}: ${f[2]}`).join("; ") }) : null,
          h("p", { class: "hint", text: "Memory log: " + r.log_path }));
      });
    } catch (err) { showError("#bta-error", err); busy(button, false); }
  });

  // -- trade -------------------------------------------------------------------

  async function refreshTrade() {
    renderKiteInfo();
    refreshPaper(); refreshJournal(); refreshGtts();
    if (state.app.kite.connected) refreshKiteAccount();
  }

  function renderKiteInfo() {
    const kite = state.app.kite;
    $("#kite-connect").textContent = kite.connected ? "Disconnect" : "Connect";
    const info = $("#kite-info"), label = kite.broker_label || "Kite", rest = kite.broker && kite.broker !== "kite";
    const own = kite.direct || (rest && kite.login_kind === "oauth");   // the desk holds the day's login itself
    $("#kite-login").hidden = !kite.connected || (own && kite.signed_in); $("#kite-refresh").hidden = !kite.connected;
    $("#kite-logout").hidden = !(kite.connected && own && kite.signed_in);
    $("#kite-finish").hidden = !(kite.connected && own && !kite.signed_in);
    $("#broker-title").textContent = rest ? label + (kite.broker_status === "experimental" ? " (experimental)" : "") : "Kite (Zerodha)";
    $("#kite-login").textContent = "Log in to " + (rest ? label : "Kite");
    if (!kite.connected) { info.textContent = kite.error || (rest ? `Not connected. Connect to read your ${label} account with the keys in Settings → Broker.` : "Not connected. Connect to read your Zerodha account through the MCP server in Settings."); $("#kite-account").replaceChildren(); return; }
    if (kite.direct) {
      info.textContent = "Connected to Kite directly with your Kite Connect app. " + (kite.signed_in
        ? `Logged in${kite.user_name ? " as " + kite.user_name : ""} until ${kite.session_until}. No new login is needed until then, even if you restart TradeSetu.`
        : "Press “Log in to Kite”: one login lasts until 6 AM tomorrow.")
        + (kite.redirect_uri ? ` Redirect URL on your Kite app: ${kite.redirect_uri}` : "");
      return;
    }
    if (rest) { info.textContent = `Connected to ${label}'s API. ` + (kite.signed_in ? `Signed in${kite.session_until ? " until " + kite.session_until + ". No new login is needed until then, even if you restart TradeSetu" : " for today"}.` : "Press “Log in to " + label + "” to sign in." + (kite.broker === "upstox" ? " One login lasts until 3:30 AM." : "")) + " Experimental: check every live order in your broker's app."; return; }
    info.textContent = `Connected over ${kite.transport} to ${kite.endpoint}. ` + (kite.can_trade
      ? "This server can place orders."
      : "This server is read-only (no place_order tool): portfolio and prices only.")
      + (kite.fallback_from ? ` (${kite.fallback_from} is not installed, so the desk connected to the URL directly.)` : "");
  }

  $("#kite-connect").addEventListener("click", async (event) => {
    const button = event.target; showError("#kite-error", null);
    const connecting = !state.app.kite.connected;
    busy(button, true, connecting ? "Connecting…" : "Disconnecting…");
    if (connecting) $("#kite-info").textContent = "Connecting. If a Zerodha sign-in page opens in your browser, complete it there; this waits up to 4 minutes.";
    try { await api(connecting ? "/kite/connect" : "/kite/disconnect", { method: "POST" }); }
    catch (err) { showError("#kite-error", err); }
    busy(button, false);
    await loadState(); renderKiteInfo();
    if (state.app.kite.connected) refreshKiteAccount();
  });

  $("#kite-login").addEventListener("click", async () => {
    showError("#kite-error", null);
    try {
      const login = await api("/kite/login", { method: "POST" });
      const box = $("#kite-account");
      box.replaceChildren(h("div", { class: "warnbox" },
        login.url ? h("p", {}, `Open this link, sign in to ${state.app.kite.broker_label || "Kite"}, then press Refresh: `, h("a", { href: login.url, target: "_blank", rel: "noopener noreferrer", style: "overflow-wrap:anywhere", text: login.url })) : h("p", { text: login.message })));
      await loadState(); renderKiteInfo();
      if (login.url && (state.app.kite.direct || state.app.kite.login_kind === "oauth")) waitForKiteLogin();
    } catch (err) { showError("#kite-error", err); }
  });
  // Direct Kite Connect: Kite sends the browser back to this desk; notice the login and show the account.
  let kiteWait = null;
  function waitForKiteLogin() {
    clearInterval(kiteWait);
    const until = Date.now() + 5 * 60 * 1000;
    kiteWait = setInterval(async () => {
      if (Date.now() > until) { clearInterval(kiteWait); return; }
      try { await loadState(); } catch { return; }
      if (state.app.kite.signed_in) { clearInterval(kiteWait); renderKiteInfo(); refreshKiteAccount(); }
    }, 3000);
  }
  $("#kite-refresh").addEventListener("click", () => refreshKiteAccount());
  $("#kite-logout").addEventListener("click", async () => {
    showError("#kite-error", null);
    try { await api("/kite/logout", { method: "POST" }); } catch (err) { showError("#kite-error", err); }
    await loadState(); renderKiteInfo(); $("#kite-account").replaceChildren();
  });
  $("#kite-finish").addEventListener("submit", async (event) => {
    event.preventDefault(); showError("#kite-error", null);
    const form = event.target;
    try {
      await api("/kite/session", { method: "POST", body: { url: form.url.value } });
      form.url.value = "";
      await loadState(); renderKiteInfo(); refreshKiteAccount();
    } catch (err) { showError("#kite-error", err); }
  });

  async function refreshKiteAccount() {
    showError("#kite-error", null);
    const box = $("#kite-account");
    let account;
    try { account = await api("/kite/account"); }
    catch (err) {
      if (err.payload && err.payload.needs_login) { const k = state.app.kite, label = k.broker && k.broker !== "kite" ? (k.broker_label || "Kite") : "Kite"; box.replaceChildren(h("div", { class: "warnbox", text: `${label} needs a login. Press “Log in to ${label}”. ${k.broker === "kotak" ? "Kotak Neo signs in again by itself with your TOTP when the session ends." : (k.broker === "lemonn" ? "One Lemonn login lasts the trading day." : `One login lasts until ${k.broker === "upstox" ? "3:30 AM" : "6 AM"} the next morning.`)}` })); await loadState(); renderKiteInfo(); }
      else showError("#kite-error", err);
      return;
    }
    const profile = account.profile || {}, equity = (account.margins && (account.margins.equity || account.margins)) || {};
    const available = equity.available || {};
    const md = account.market_data;
    box.replaceChildren(
      md ? h("div", { class: md.ok ? "okbox" : "warnbox", text: md.detail }) : null,
      h("dl", { class: "kv" }, h("dt", { text: "Account" }), h("dd", { text: `${profile.user_name || "–"} (${profile.user_id || "–"})` }),
        h("dt", { text: "Available funds" }), h("dd", { text: rupees(available.live_balance ?? available.cash ?? equity.net, 2) })),
      h("h3", { text: "Holdings" }),
      table([{ label: "Symbol", get: (r) => r.tradingsymbol }, { label: "Qty", num: true, get: (r) => r.quantity },
        { label: "Avg ₹", num: true, get: (r) => inr2.format(r.average_price || 0) }, { label: "LTP ₹", num: true, get: (r) => inr2.format(r.last_price || 0) },
        { label: "P&L", num: true, get: (r) => rupees(r.pnl, 2), tone: (r) => tone(r.pnl) }], account.holdings || [], "No holdings."),
      h("h3", { text: "Positions" }),
      table([{ label: "Symbol", get: (r) => r.tradingsymbol }, { label: "Product", get: (r) => r.product }, { label: "Qty", num: true, get: (r) => r.quantity },
        { label: "P&L", num: true, get: (r) => rupees(r.pnl, 2), tone: (r) => tone(r.pnl) }], account.positions || [], "No open positions."),
      h("h3", { text: "Today's orders" }),
      table([{ label: "Order", get: (r) => r.order_id }, { label: "Symbol", get: (r) => r.tradingsymbol }, { label: "Side", get: (r) => r.transaction_type },
        { label: "Qty", num: true, get: (r) => r.quantity }, { label: "Price", num: true, get: (r) => inr2.format(r.price || r.average_price || 0) },
        { label: "Status", get: (r) => r.status }], account.orders || [], "No orders today."));
  }

  async function refreshPaper() {
    const book = await api("/paper");
    const rows = Object.entries(book.positions).map(([k, v]) => ({ instrument: k, ...v }));
    $("#paper-account").replaceChildren(
      h("dl", { class: "kv" }, h("dt", { text: "Cash" }), h("dd", { text: rupees(book.cash, 2) }), h("dt", { text: "Starting capital" }), h("dd", { text: rupees(book.capital) })),
      table([{ label: "Instrument", get: (r) => r.instrument }, { label: "Qty", num: true, get: (r) => r.quantity },
        { label: "Avg ₹", num: true, get: (r) => inr2.format(r.average_price) }], rows, "No paper positions."));
  }
  $("#paper-reset").addEventListener("click", async () => {
    if (!window.confirm("Reset the paper account to its starting capital? Paper positions and orders are cleared.")) return;
    await api("/paper/reset", { method: "POST" }); refreshPaper();
  });

  async function refreshJournal() {
    const { orders } = await api("/order/journal");
    $("#order-journal").replaceChildren(table([
      { label: "Time (IST)", get: (r) => r.time_ist }, { label: "Mode", get: (r) => r.mode }, { label: "By", get: (r) => r.source || "manual" },
      { label: "Side", get: (r) => (r.gtt ? "GTT " : "") + r.side },
      { label: "Qty", num: true, get: (r) => r.quantity }, { label: "Symbol", get: (r) => r.tradingsymbol },
      { label: "Price", num: true, get: (r) => inr2.format(r.fill_price || r.price || 0) },
      { label: "Result", get: (r) => (r.ok ? r.order_id || "sent" : "REJECTED: " + r.error), tone: (r) => (r.ok ? "" : "neg") },
    ], orders, "No orders yet."));
  }

  function fillTicket(order) {
    const form = $("#form-order");
    form.symbol.value = order.tradingsymbol + (order.exchange === "BSE" ? ".BO" : "");
    form.side.value = order.side; form.quantity.value = order.quantity; form.product.value = order.product;
    form.order_type.value = order.order_type; form.price.value = order.price || ""; form.trigger_price.value = order.trigger_price || "";
    form.variety.value = order.variety;
    clearReview();
  }

  function clearReview() { state.pending = null; const box = $("#order-review"); if (box) { box.hidden = true; box.replaceChildren(); } }
  $("#form-order").addEventListener("input", clearReview);

  $("#order-quote").addEventListener("click", async () => {
    const out = $("#order-quote-out"), form = $("#form-order");
    showError("#order-error", null); out.textContent = "…";
    try {
      const q = await api("/quote?symbol=" + encodeURIComponent(form.symbol.value));
      out.textContent = q.last_price ? `${q.exchange}:${q.tradingsymbol} ₹${inr2.format(q.last_price)} · ${q.source}` : "No price available.";
    } catch (err) { out.textContent = ""; showError("#order-error", err); }
  });

  $("#form-order").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.target, button = $("button[type=submit]", form);
    showError("#order-error", null); clearReview();
    busy(button, true, "Checking…");
    try {
      const resolved = await api("/symbol?q=" + encodeURIComponent(form.symbol.value));
      if (!resolved.kite) throw new Error(`${resolved.symbol} is not an NSE/BSE equity that can be ordered.`);
      const review = await api("/order/preview", { method: "POST", body: { mode: state.mode, order: {
        exchange: resolved.kite.exchange, tradingsymbol: resolved.kite.tradingsymbol, side: form.side.value,
        quantity: Number(form.quantity.value), product: form.product.value, order_type: form.order_type.value,
        price: Number(form.price.value || 0), trigger_price: Number(form.trigger_price.value || 0), variety: form.variety.value },
        stop: form.side.value === "BUY" ? ticketStop(form, Number(form.price.value || 0)) : null } });
      renderReview(review);
    } catch (err) {
      const reasons = err.payload && err.payload.errors;
      showError("#order-error", reasons ? new Error(reasons.join("\n")) : err);
    }
    busy(button, false);
  });

  function renderReview(review) {
    const box = $("#order-review"); box.hidden = false;
    const o = review.order, live = review.mode === "live";
    const parts = [h("h3", { text: `${live ? "LIVE" : "Paper"} order: ${o.side} ${o.quantity} ${o.exchange}:${o.tradingsymbol}` }),
      h("dl", { class: "kv" },
        h("dt", { text: "Type" }), h("dd", { text: `${o.order_type} · ${o.product} · ${o.variety}` }),
        h("dt", { text: "Price" }), h("dd", { text: o.price ? rupees(o.price, 2) : "market" }),
        h("dt", { text: "Last price" }), h("dd", { text: review.last_price ? `${rupees(review.last_price, 2)} (${review.last_price_source})` : review.last_price_source }),
        h("dt", { text: "Order value" }), h("dd", { text: rupees(review.value, 2) }),
        h("dt", { text: "Est. charges" }), h("dd", { text: review.charges ? `${rupees(review.charges.total, 2)} (STT ${rupees(review.charges.stt, 2)}, stamp ${rupees(review.charges.stamp_duty, 2)}, GST ${rupees(review.charges.gst, 2)}, DP ${rupees(review.charges.dp, 2)})` : "–" }),
        review.risk ? h("dt", { text: "If the stoploss hits" }) : null,
        review.risk ? h("dd", { text: `${rupees(review.risk.stop, 2)}: lose about ${rupees(review.risk.loss)}, ${review.risk.of_capital_pct}% of ${rupees(review.risk.capital)}${review.risk.limit_pct ? ` (limit ${review.risk.limit_pct}%)` : ""}` }) : null)];
    review.warnings.forEach((w) => parts.push(h("div", { class: "warnbox", text: w })));
    if (!review.ok) {
      parts.push(h("div", { class: "error", text: "This order cannot be placed:\n• " + review.errors.join("\n• ") }));
      box.replaceChildren(h("div", { class: "confirm" + (live ? " live" : "") }, parts)); return;
    }
    state.pending = review.token;
    const input = h("input", { type: "text", autocomplete: "off", placeholder: review.phrase, "aria-label": "Confirmation phrase" });
    const send = h("button", { class: live ? "danger" : "primary", text: live ? "Place LIVE order" : "Place paper order", disabled: true });
    const result = h("div", {});
    input.addEventListener("input", () => { send.disabled = input.value.trim().toUpperCase().replace(/\s+/g, " ") !== review.phrase; });
    send.addEventListener("click", async () => {
      if (!state.pending) return;
      const token = state.pending; state.pending = null; send.disabled = true; input.disabled = true;
      try {
        const placed = await api("/order/place", { method: "POST", body: { token, phrase: input.value } });
        result.replaceChildren(h("div", { class: "warnbox", text: live
          ? `Sent to ${bl()}. Order id ${placed.order_id || "(not returned)"}. Check its status under Today's orders: sent is not the same as filled.`
          : `Paper order ${placed.order_id} filled at ${rupees(placed.fill_price, 2)}.` }));
        const entry = placed.fill_price || o.price || review.last_price;
        try { if (await savePlan(o, review.mode, entry)) result.append(h("p", { class: "hint", text: "Plan saved to your trade journal (P&L tab)." })); }
        catch (err) { result.append(h("div", { class: "error", text: "The order went through, but its plan was not saved to the journal: " + err.message })); }
        protectAfter(o, entry);
      } catch (err) { result.replaceChildren(h("div", { class: "error", text: "Not placed: " + err.message })); }
      refreshJournal(); refreshPaper(); if (live && state.app.kite.connected) refreshKiteAccount();
    });
    parts.push(h("p", {}, "Type ", h("code", { text: review.phrase }), ` to confirm. Valid for ${review.expires_in} seconds.`), h("div", { class: "row" }, input, send), result);
    box.replaceChildren(h("div", { class: "confirm" + (live ? " live" : "") }, parts));
  }

  // -- settings ----------------------------------------------------------------

  const TIMES = ["trade_start", "trade_end", "square_off", "mcx_trade_start", "mcx_trade_end"];
  const NUMERIC = ["risk_capital", "risk_per_trade_pct", "max_risk_pct", "mcx_exit_days", "mcx_margin_pct", "daily_loss_limit", "max_debate_rounds", "max_risk_discuss_rounds", "max_order_value", "max_orders_per_day", "position_pct", "max_position_pct", "limit_buffer_pct", "paper_capital"];
  const TEXT = ["deep_think_llm", "quick_think_llm", "backend_url", "default_exchange", "product", "mcp_server"];

  function fillSettings() {
    const form = $("#form-settings"), s = state.app.settings;
    form.llm_provider.replaceChildren(...Object.keys(state.app.providers).map((p) => h("option", { value: p, text: p })));
    form.llm_provider.value = s.llm_provider;
    [...NUMERIC, ...TEXT].forEach((k) => { form[k].value = s[k]; });
    $$("input[name=analyst]", form).forEach((box) => { box.checked = s.analysts.includes(box.value); });
    form.kill_switch.checked = s.kill_switch; form.live_enabled.checked = s.live_enabled; form.fno_naked_live.checked = s.fno_naked_live; form.require_stoploss.checked = s.require_stoploss;
    form.enforce_trade_window.checked = s.enforce_trade_window; form.journal_outside_trades.checked = s.journal_outside_trades;
    form.ticker_show.checked = s.ticker_show; fillTickerPicker();
    form.chart_yahoo.checked = s.chart_source === "kite_then_yahoo";
    form.alerts_enabled.checked = s.alerts_enabled; form.telegram_chat_id.value = s.telegram_chat_id; form.telegram_token.value = "";
    form.kite_reminder.checked = s.kite_reminder; form.kite_reminder_time.value = s.kite_reminder_time; loadReminderStatus(); loadTgControl();
    $("#tg-saved").textContent = s.api_keys.TELEGRAM_BOT_TOKEN ? `(saved ${s.api_keys.TELEGRAM_BOT_TOKEN})` : "(not set)";
    form.holidays.value = s.holidays.join("\n");
    form.mcx_holidays.value = s.mcx_holidays.join("\n");
    holidaysNote();
    TIMES.forEach((k) => { form[k].value = s[k]; });
    if (form.llm_preset.options.length === 1) {
      const groups = [["Paid AI services", (x) => x.paid], ["Free and self-hosted", (x) => !x.paid]];
      form.llm_preset.append(...groups.map(([label, keep]) => h("optgroup", { label }, state.app.llm_presets
        .map((preset, i) => [preset, i]).filter(([preset]) => keep(preset)).map(([preset, i]) => h("option", { value: i, text: preset.name })))));
      form.llm_preset.addEventListener("change", () => {
        const preset = state.app.llm_presets[form.llm_preset.value];
        if (!preset) return;
        form.llm_provider.value = preset.provider; form.backend_url.value = preset.backend_url;
        form.deep_think_llm.value = preset.deep; form.quick_think_llm.value = preset.quick; updateKeyHint();
        $("#preset-hint").textContent = `Get the key from ${preset.key_from}. Paste it below, check the model names, then Save and press Test AI connection.` +
          (preset.paid ? " Paid plans bill per use: one analysis makes dozens of calls." : " Free tiers are rate-limited; one analysis makes dozens of calls, so expect waits or failures on the smallest plans.");
      });
    }
    form.mcp.value = JSON.stringify(s.mcp, null, 2);
    form.kc_api_key.value = s.kite_connect.api_key || ""; form.kc_api_secret.value = "";
    $("#kc-secret-saved").textContent = s.kite_connect.api_secret ? `(saved ${s.kite_connect.api_secret})` : "(not set)";
    $("#kc-redirect").textContent = location.origin + "/broker/callback";
    const dx = s.delta_exchange || {};
    form.dx_api_key.value = dx.api_key || ""; form.dx_api_secret.value = ""; form.dx_testnet.checked = Boolean(dx.testnet);
    form.dx_inr_rate.value = dx.inr_rate || 85;
    $("#dx-secret-saved").textContent = dx.api_secret ? `(saved ${dx.api_secret})` : "(not set)";
    form.broker.replaceChildren(...state.app.brokers.map((b) => h("option", { value: b.name, text: b.label + (b.status === "experimental" ? " (experimental)" : "") })));
    form.broker.value = s.broker;
    renderBrokerFields();
    form.api_key.value = "";
    updateKeyHint();
  }
  function holidaysNote() {
    const year = state.app.today.slice(0, 4), count = state.app.settings.holidays.filter((d) => d.startsWith(year)).length;
    $("#holidays-note").textContent = count < 10 ? `${count} holidays listed for ${year}. NSE usually has about 15: the list looks incomplete.` : `${count} holidays listed for ${year}.`;
  }
  function updateKeyHint() {
    const form = $("#form-settings"), env = state.app.providers[form.llm_provider.value];
    const models = (state.app.llm_models || {})[form.llm_provider.value];
    $("#models-deep").replaceChildren(...((models && models.deep) || []).map((m) => h("option", { value: m.id, label: m.label })));
    $("#models-quick").replaceChildren(...((models && models.quick) || []).map((m) => h("option", { value: m.id, label: m.label })));
    $("#model-hint").textContent = models ? `Suggested models for ${form.llm_provider.value} appear when you click a model box; you can also type any model id the provider offers.` : "Type the model id your service expects.";
    const saved = env && state.app.settings.api_keys[env];
    $("#key-env").textContent = env ? `(${env}${saved ? ", saved " + saved : ", not set"})` : "(this provider needs no key)";
    form.api_key.disabled = !env;
  }
  $("#form-settings").llm_provider.addEventListener("change", updateKeyHint);

  function renderBrokerFields() {
    const form = $("#form-settings"), broker = state.app.brokers.find((b) => b.name === form.broker.value);
    const saved = (state.app.settings.broker_keys || {})[form.broker.value] || {};
    $("#mcp-panel").hidden = $("#kc-panel").hidden = form.broker.value !== "kite";
    $("#broker-notes").textContent = broker ? broker.notes + (broker.oauth ? ` Register this redirect URL on the app: ${location.origin}/broker/callback` : "") : "";
    $("#broker-fields").replaceChildren(...(broker ? broker.fields : []).map((f) => h("label", {},
      f.label + (f.required ? "" : " (optional)") + (f.secret && saved[f.key] ? ` (saved ${saved[f.key]})` : ""),
      h("input", { name: "bk_" + f.key, type: f.secret ? "password" : "text", autocomplete: "off", value: f.secret ? "" : (saved[f.key] || "") }),
      f.hint ? h("span", { class: "hint", text: f.hint }) : null)));
  }
  $("#form-settings").broker.addEventListener("change", renderBrokerFields);

  // Every field but the keys is saved when it changes; the broker and the AI service have a Save button, because their
  // fields belong together. Only what was changed is sent, so a page left open never puts an old value back.
  const ASK_FIRST = {
    live_enabled: "Allow live orders? Orders you confirm in Live mode will be sent to the exchange with real money.",
    fno_naked_live: "Allow live F&O algos to sell options with no bought option to cover them? A gap move can lose far more than the algo's maximum loss.",
  };
  const SAVED_TOGETHER = new Set(["llm_preset", "llm_provider", "api_key", "deep_think_llm", "quick_think_llm", "backend_url", "analyst",
    "max_debate_rounds", "max_risk_discuss_rounds", "broker", "mcp", "mcp_server", "kc_api_key", "kc_api_secret", "dx_api_key", "dx_api_secret", "dx_inr_rate", "dx_testnet"]);
  let savedTimer = null;
  function settingsSaved(text = "Saved") {
    clearTimeout(savedTimer); $("#settings-msg").textContent = text;
    savedTimer = setTimeout(() => { $("#settings-msg").textContent = ""; }, 4000);
  }
  function settingsError(err) {
    showError("#settings-error", err);
    if (err) $("#settings-error").scrollIntoView({ block: "nearest" });
  }
  async function saveSettings(changes) {
    settingsError(null);
    await api("/settings", { method: "PUT", body: changes });
    await loadState();
    if (settingsTab.mod) settingsTab.mod.statuses();
    settingsSaved();
  }
  $("#form-settings").addEventListener("change", async (event) => {
    const box = event.target, form = event.currentTarget, name = box.name;
    if (box.closest("#tk-pick")) {
      const strip = chosenTickerIndices();
      if (strip) try { await saveSettings({ ticker_indices: strip }); tkLoad(); } catch (err) { settingsError(err); }
      return;
    }
    if (!name || name.startsWith("bk_") || SAVED_TOGETHER.has(name) || box.closest("#tgc-panel")) return;
    if (!box.checkValidity() || (box.type === "number" && box.value === "")) { settingsError(new Error(`${box.closest("label").querySelector("span").firstChild.textContent.trim()}: ${(box.validationMessage || "Enter a number").replace(/\.$/, "")}. Not saved.`)); return; }
    const now = state.app.settings;
    if (box.type === "checkbox" && box.checked && ASK_FIRST[name] && !window.confirm(ASK_FIRST[name])) { box.checked = false; return; }
    const value = box.type === "checkbox" ? box.checked : box.type === "number" ? Number(box.value) : box.value;
    const changes = name === "chart_yahoo" ? { chart_source: value ? "kite_then_yahoo" : "kite" }
      : name === "telegram_token" ? { api_keys: { TELEGRAM_BOT_TOKEN: value.trim() } } : { [name]: value };
    if (name === "telegram_token" && !value.trim()) return;
    try {
      await saveSettings(changes);
      if (name === "ticker_show") tkLoad();
      if (name === "telegram_token") { box.value = ""; $("#tg-saved").textContent = `(saved ${state.app.settings.api_keys.TELEGRAM_BOT_TOKEN || ""})`; loadTgControl(); }
      if (name === "telegram_chat_id") loadTgControl();
      if (name.startsWith("kite_reminder")) loadReminderStatus();
      if (name === "holidays" || name === "mcx_holidays") { box.value = state.app.settings[name].join("\n"); holidaysNote(); }
    } catch (err) {
      settingsError(err);
      if (box.type === "checkbox") box.checked = name === "chart_yahoo" ? now.chart_source === "kite_then_yahoo" : Boolean(now[name]);   // never show a switch that was not saved
    }
  });

  function brokerChanges(form) {
    const changes = { broker: form.broker.value, mcp_server: form.mcp_server.value };
    try { changes.mcp = JSON.parse(form.mcp.value); } catch (err) { throw new Error("The Kite server configuration is not valid JSON: " + err.message); }
    changes.kite_connect = { api_key: form.kc_api_key.value.trim() };
    if (form.kc_api_secret.value.trim()) changes.kite_connect.api_secret = form.kc_api_secret.value.trim();
    else if (!changes.kite_connect.api_key) changes.kite_connect.api_secret = "";
    changes.delta_exchange = { api_key: form.dx_api_key.value.trim(), testnet: form.dx_testnet.checked, inr_rate: Number(form.dx_inr_rate.value || 85) };
    if (form.dx_api_secret.value.trim()) changes.delta_exchange.api_secret = form.dx_api_secret.value.trim();
    else if (!changes.delta_exchange.api_key) changes.delta_exchange.api_secret = "";
    const brokerInfo = state.app.brokers.find((b) => b.name === form.broker.value);
    if (brokerInfo && brokerInfo.fields.length) {
      const keys = {};
      brokerInfo.fields.forEach((f) => { const v = form["bk_" + f.key].value; if (!f.secret || v) keys[f.key] = v; });
      changes.broker_keys = { [form.broker.value]: keys };
    }
    return changes;
  }
  function aiChanges(form) {
    const changes = { llm_provider: form.llm_provider.value, analysts: $$("input[name=analyst]:checked", form).map((b) => b.value) };
    ["deep_think_llm", "quick_think_llm", "backend_url"].forEach((k) => { changes[k] = form[k].value; });
    ["max_debate_rounds", "max_risk_discuss_rounds"].forEach((k) => { changes[k] = Number(form[k].value); });
    const env = state.app.providers[form.llm_provider.value];
    if (env && form.api_key.value) changes.api_keys = { [env]: form.api_key.value };
    return changes;
  }
  $("#form-settings").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.target, open = $(".set-sec:not([hidden])", form), button = open && $("button[type=submit]", open);
    if (!button) return;                       // Enter in a section without a Save button: its change is already saved
    const section = open.dataset.sec;
    busy(button, true, "Saving…");
    try {
      await saveSettings(section === "broker" ? brokerChanges(form) : aiChanges(form));
      fillSettings();
      if (section === "aiset" && state.app.llm_problem) settingsSaved("Saved. " + state.app.llm_problem);
    } catch (err) { settingsError(err); }
    busy(button, false);
  });

  // The section list and the feature switches live in static/settings.js, loaded when Settings is first opened.
  const settingsTab = { mod: null, wanted: null };
  function showSettings() {
    const section = settingsTab.wanted; settingsTab.wanted = null;
    if (state.ready) fillSettings();
    return import("/static/settings.js").then(async (mod) => {
      settingsTab.mod = mod;
      const done = mod.mount({ api, h, $, $$, state, selectTab, saved: settingsSaved, refresh: async () => { await loadState(); applyFeatures(); } });
      if (section) mod.open(section);
      await done;
    }).catch((err) => settingsError(new Error("Settings did not load: " + err.message)));
  }
  function openSettings(section) { settingsTab.wanted = section; selectTab("settings"); }


  // -- theme and session ---------------------------------------------------------

  function currentTheme() {
    return document.documentElement.dataset.theme
      || (window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
  }
  function renderTheme() {
    const dark = currentTheme() === "dark", button = $("#theme-toggle");
    button.textContent = dark ? "☀  Light theme" : "☾  Dark theme";
    button.setAttribute("aria-label", dark ? "Switch to light theme" : "Switch to dark theme");
  }
  $("#theme-toggle").addEventListener("click", () => {
    const next = currentTheme() === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem("desk-theme", next); } catch (err) { /* storage blocked: lasts this visit */ }
    renderTheme();
  });
  $("#logout").addEventListener("click", async () => {
    try { await api("/logout", { method: "POST" }); } catch (err) { /* already signed out */ }
    window.location.replace("/login");
  });

  // -- charts ----------------------------------------------------------------------

  // -- features switched off (Settings → Features; the server side is desk/features.py) --------------------------

  let featuresKey = "";
  const featureOff = (id) => state.app.features.off.includes(id);
  const TAB_FEATURES = { markets: ["board"], indices: ["board"], tools: ["tools", "wins", "struct", "oimap", "oflow", "iflow", "crypto"], analyze: ["ai"],
    charts: ["charts"], scalper: ["scalper"], strategies: ["bt"], simulator: ["sim"], backtest: ["bt"], scanner: ["scanner"],
    algos: ["foalgo", "stalgo", "overnight", "crypto"], automation: ["auto"], cryptoopt: ["crypto"], cryptopnl: ["crypto"], mcx: ["mcx"], fno: ["expiries"] };
  const KIND_FEATURES = { stocks: ["stalgo"], fno: ["foalgo"], crypto: ["crypto"], overnight: ["overnight"], supervisor: ["sup"] };
  const TOOL_FEATURES = { deals: ["tools"], drift: ["tools"], compass: ["tools"], radar: ["tools"], orders: ["wins"], structure: ["struct"], oimap: ["oimap"],
    orderflow: ["oflow"], indexflow: ["iflow"], liqmap: ["crypto"] };
  const tabOff = (name) => Boolean(state.ready && TAB_FEATURES[name] && TAB_FEATURES[name].every(featureOff));
  const firstPage = () => { const b = $$(".tabs button").find((x) => !x.hidden); return b ? b.dataset.tab : "trade"; };

  /** Hide every page and choice of a feature that is Off. What was open on one moves to the first that is left. */
  function applyFeatures() {
    featuresKey = JSON.stringify(state.app.features);
    Object.keys(TAB_FEATURES).forEach((t) => { const b = $(`.tabs button[data-tab="${t}"]`); if (b) b.hidden = tabOff(t); });
    const choices = (box, key, map) => {
      const all = $$(`${box} button`);
      all.forEach((b) => { b.hidden = Boolean(map[b.dataset[key]]) && map[b.dataset[key]].every(featureOff); });
      return [all.find((b) => b.getAttribute("aria-pressed") === "true"), all.find((b) => !b.hidden)];
    };
    const [kind, firstKind] = choices("#algo-kind", "kind", KIND_FEATURES);
    if (kind && kind.hidden && firstKind) firstKind.click();
    const [tool, firstTool] = choices("#tool-pick", "tool", TOOL_FEATURES);
    if (tool && tool.hidden && firstTool) {
      if ($("#tab-tools").hidden) { toolState.tool = firstTool.dataset.tool; } else firstTool.click();
    }
    $("#form-palert").closest(".panel").hidden = featureOff("alerts");
    $("#tgc-panel").hidden = featureOff("tg");
    $("#mcx-rules").hidden = featureOff("mcx");
    const what = $("#bt-what"), tuner = $('option[value="optimizer"]', what);
    tuner.hidden = tuner.disabled = featureOff("optimizer");
    if (tuner.disabled && what.value === "optimizer") { what.value = "strategy"; what.dispatchEvent(new Event("change")); }
    applyMarkets();
    const open = $$("section.tab").find((x) => !x.hidden);
    if (open && tabOff(open.id.slice(4))) selectTab(firstPage());
  }

  // -- markets the user trades: what Crypto and Currencies hide inside other pages --------------------------

  const marketsOn = () => ({ crypto: state.app.settings.crypto_enabled !== false, currency: state.app.settings.currency_enabled !== false });
  /** Hides every crypto page, choice and setting when crypto is off (currencies live only in the chart window,
   * which reads the same switches). Anything left on a hidden choice moves to the first visible one. */
  function applyMarkets() {
    const { crypto } = marketsOn();
    const what = $("#bt-what"), btDelta = $('option[value="delta"]', what);
    btDelta.hidden = btDelta.disabled = !crypto;
    if (!crypto && what.value === "delta") { what.value = "strategy"; what.dispatchEvent(new Event("change")); }
    const market = $("#form-palert").market, coin = $('option[value="crypto"]', market);
    coin.hidden = coin.disabled = !crypto;
    if (!crypto && market.value === "crypto") { market.value = "india"; market.dispatchEvent(new Event("change")); }
    $("#delta-panel").hidden = !crypto;
    if (chartDesk.module) chartDesk.module.then((m) => m.setMarkets(marketsOn())).catch(() => {});
  }
  // -- broker calls today (Settings) --------------------------------------------------------------
  // Counts only: shows whether the desk comes near the broker's rate limits. Refreshed every 10 s while open.

  const CALL_KINDS = { orders: "Orders", quotes: "Prices", candles: "Candles", account: "Account", other: "Other" };
  let callsTimer = null;
  async function loadCalls() {
    showError("#calls-error", null);
    try {
      const d = await api("/broker/calls");
      const brokers = new Set(d.rows.map((r) => r.broker));
      const name = (r) => (brokers.size > 1 ? `${r.broker} · ` : "") + (CALL_KINDS[r.kind] || r.kind);
      const at = (n, when) => (n ? `${n}${when ? ` at ${when}` : ""}` : "0");
      $("#calls-kinds tbody").replaceChildren(...(d.rows.length ? d.rows.map((r) => h("tr", { class: r.limited ? "neg" : null },
        h("td", { text: name(r), title: r.label }), h("td", { class: "num", text: r.today }),
        h("td", { class: "num", text: r.last_minute }), h("td", { class: "num", text: at(r.peak_minute, r.peak_minute_at) }),
        h("td", { class: "num", text: at(r.peak_second, r.peak_second_at) }), h("td", { class: "num", text: r.limited }),
        h("td", { class: "num", text: r.failed }), h("td", { class: "num", text: `${r.avg_ms} ms` })))
        : [h("tr", {}, h("td", { colspan: 8, text: "No calls to the broker yet today." }))]));
      $("#calls-features tbody").replaceChildren(...d.features.map((f) => h("tr", {},
        h("td", { text: (brokers.size > 1 ? `${f.broker} · ` : "") + f.feature }), h("td", { class: "num", text: f.calls }),
        h("td", { text: Object.entries(f.kinds).map(([k, n]) => `${CALL_KINDS[k] || k} ${n}`).join(", ") }))));
      $("#calls-refusals").replaceChildren(...(d.refusals.length ? [h("h3", { text: "Last \"too many requests\" answers" }),
        h("ul", {}, d.refusals.map((x) => h("li", { text: `${x.at} · ${x.feature} · ${CALL_KINDS[x.kind] || x.kind}${x.message ? ` · ${x.message}` : ""}` })))] : []));
      $("#calls-note").textContent = `${d.day}, counted since ${d.since || "the desk started"}. Numbers carry on after a restart (up to the last saved minute).`;
    } catch (err) { showError("#calls-error", err); }
  }
  $("#calls-details").addEventListener("toggle", (e) => {
    clearInterval(callsTimer); callsTimer = null;
    if (e.target.open) { loadCalls(); callsTimer = setInterval(() => { if (!document.hidden && !$("#tab-settings").hidden) loadCalls(); }, 10000); }
  });
  $("#calls-refresh").addEventListener("click", loadCalls);

  function cssVar(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }

  function startCharts() { /* the chart code loads with its page */ }

  function chartOptions(height) {
    return { height, autoSize: true,
      layout: { background: { color: cssVar("--surface") }, textColor: cssVar("--text2"), fontSize: 12 },
      grid: { vertLines: { color: cssVar("--line") }, horzLines: { color: cssVar("--line") } },
      rightPriceScale: { borderColor: cssVar("--line"), minimumWidth: 84 },
      timeScale: { borderColor: cssVar("--line"), timeVisible: false, secondsVisible: false, rightOffset: 4 },
      crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
      localization: { priceFormatter: (p) => inr2.format(p) } };
  }

  // -- algos -------------------------------------------------------------------------

  function startAlgos() {
    const form = $("#form-algo");
    const choices = () => state.app.strategies.filter((s) => s.key !== "buy_hold");
    strategyOptions(form.strategy, (s) => s.key !== "buy_hold", true); intervalOptions(form.interval);
    const params = () => {
      const strategy = choices().find((s) => s.key === form.strategy.value);
      // A stock algo buys only: a breakout strategy's sell side is not offered.
      $("#algo-params").replaceChildren(...paramFields(strategy, strategy.own_levels ? { direction: [1] } : strategy.overnight ? { side: [1] } : {}));
      ownLevels(strategy, ALGO_EXIT_BOXES, "#algo-own-levels");
    };
    form.strategy.addEventListener("change", params); params();
    watchTradeType(form);
    $("#algo-exits").replaceWith(Object.assign(exitRulesBox(), { id: "algo-exits" }));
    mountSteps("algo-steps", "stock", form);
    mountAdds("algo-adds", "stock", form, "algo-steps");
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const editing = algoEdit.stock;
      const button = $("button[type=submit]", form); showError("#algo-error", null); busy(button, true, editing ? "Saving…" : "Creating…");
      const strategyParams = readParams("#algo-params");
      const levels = (choices().find((s) => s.key === form.strategy.value) || {}).own_levels;
      const body = { name: form.name.value, symbol: form.symbol.value, strategy: form.strategy.value,
        strategy_params: strategyParams, budget: Number(form.budget.value), mode: form.mode.value, interval: form.interval.value,
        trade_type: form.trade_type.value, max_hold_days: holdDays(form), ...lateBuy(form), exits: levels ? null : $("#algo-exits").read(),
        steps: levels ? null : $("#algo-steps").read(), adds: levels ? null : $("#algo-adds").read() };
      let saved = false;
      try {
        if (editing) await api(`/algos/${editing.id}`, { method: "PUT", body });
        else await api("/algos", { method: "POST", body });
        saved = true;
      } catch (err) { showError("#algo-error", err); }
      busy(button, false);
      if (saved) { endAlgoEdit("stock"); form.name.value = ""; form.symbol.value = ""; await refreshAlgos(); }
    });
    $("#algo-edit-cancel").addEventListener("click", () => endAlgoEdit("stock"));
    $("#algo-refresh").addEventListener("click", refreshAlgos);
  }

  // -- editing an algo that is not trading live ---------------------------------------------------------------------
  // The create form doubles as the edit form. The name is fixed (the P&L ledger files every fill under it). While an
  // algo holds a position, the fields tied to that position are locked; the server enforces the same rules.

  const algoEdit = { stock: null, fno: null };
  const EDIT = {
    stock: { form: "#form-algo", banner: "#algo-editing", title: "#algo-form-title", newTitle: "New algo", create: "Create algo", error: "#algo-error",
      params: "#algo-params", exits: "#algo-exits" },
    fno: { form: "#form-fno", banner: "#fno-editing", title: "#fno-form-title", newTitle: "New F&O algo", create: "Create F&O algo", error: "#fno-algo-error",
      params: "#fno-params", exits: "#fno-exits" },
  };
  const stockHolding = (a) => Boolean(a.position || a.pending || a.queued || a.protect);
  const canEdit = (a) => !(a.enabled && a.mode === "live");

  function beginAlgoEdit(kind, a, note, unlocked) {
    const cfg = EDIT[kind], form = $(cfg.form);
    algoEdit[kind] = a;
    $(cfg.title).textContent = `Edit algo: ${a.name}`;
    $("button[type=submit]", form).textContent = "Save changes";
    $("[data-create-hint]", form).textContent = "The name cannot change: the profit/loss history is filed under it.";
    form.name.value = a.name; form.name.readOnly = true;
    $$("input, select", form).forEach((el) => {
      const key = el.dataset.key ? el.dataset.key : el.closest("[data-adds]") ? "adds" : el.closest("[data-steps]") ? "steps" : el.closest("[data-x]") ? "exits" : el.closest(cfg.params) ? "params" : el.name === "fwd" ? "weekdays" : el.name;
      el.disabled = Boolean(unlocked) && !unlocked.includes(key) && el.name !== "name";
    });
    $(`${cfg.banner} span`).textContent = note;
    $(cfg.banner).hidden = false;
    showError(cfg.error, null);
    if (kind === "stock") { $$("#algo-kind button")[0].click(); } else { $$("#algo-kind button")[1].click(); }
    form.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  function endAlgoEdit(kind) {
    const cfg = EDIT[kind], form = $(cfg.form);
    if (!algoEdit[kind]) return;
    algoEdit[kind] = null;
    $(cfg.title).textContent = cfg.newTitle;
    $("button[type=submit]", form).textContent = cfg.create;
    $("[data-create-hint]", form).textContent = "Created stopped. Start it from the list below.";
    form.name.readOnly = false; form.name.value = "";
    $$("input, select", form).forEach((el) => { el.disabled = false; });
    $(cfg.banner).hidden = true;
    $(kind === "stock" ? "#algo-steps" : "#fno-steps").load(null);
    $(kind === "stock" ? "#algo-adds" : "#fno-adds").load(null);
    if (kind === "fno" && fnoLegs) fnoLegs.lock(false);
    if (form.rrSync) form.rrSync();
    if (kind === "fno" && fnoPage) fnoPage.refresh(true);
  }

  function editStockAlgo(a) {
    if (!canEdit(a)) { showError("#algo-error", new Error(`“${a.name}” is trading live. Stop it before editing.`)); return; }
    const form = $("#form-algo");
    form.symbol.value = a.symbol.replace(/\.NS$/, "");
    form.strategy.value = a.strategy; form.strategy.dispatchEvent(new Event("change"));
    Object.entries(a.params || {}).forEach(([k, v]) => { const input = form.elements["p_" + k]; if (input) input.value = v; });
    form.interval.value = a.interval; form.budget.value = a.budget; form.mode.value = a.mode;
    form.trade_type.dataset.chosen = a.trade_type || (a.product === "MIS" ? "intraday" : "positional");
    form.max_hold_days.value = a.max_hold_days || 0; syncTradeType(form);
    form.late_candles.value = a.late_candles || 0; form.late_max_pct.value = a.late_max_pct || 1;
    $("#algo-exits").load(a.exits || { unit: "pct", stop_loss: a.stop_loss_pct || 0, target: a.target_pct || 0 });
    $("#algo-steps").load(a.steps);
    $("#algo-adds").load(a.adds);
    const holding = stockHolding(a), gttAtBroker = a.protect && a.mode === "live";
    const note = !holding ? `Editing “${a.name}”. ${a.enabled ? "It keeps running with the new settings; a new stock, strategy or candle waits for a fresh signal." : "It stays stopped."}`
      + " Changing Paper/Live stops it."
      : gttAtBroker ? `“${a.name}” holds ${a.position} shares with its target and stoploss at your broker (GTT ${a.protect}). Only the budget can change now.`
        : `“${a.name}” holds a position, so only the budget, the exit rules, the profit steps, the adds and the holding limit can change. Close or clear the position to change the rest.`;
    beginAlgoEdit("stock", a, note, holding ? (gttAtBroker ? ["budget", "max_hold_days"] : ["budget", "exits", "steps", "adds", "max_hold_days"]) : null);
  }

  function editFnoAlgo(a) {
    if (!canEdit(a)) { showError("#fno-algo-error", new Error(`“${a.name}” is trading live. Stop it before editing.`)); return; }
    const form = $("#form-fno");
    fillFno(a);
    const note = a.book ? `“${a.name}” has open legs, so only the whole position's stoploss and target, each leg's exit rules, how the legs work together, the profit steps, the adds, the exit day and the limit buffer can change. Exit, or clear the legs, to change the rest.`
      : `Editing “${a.name}”. ${a.enabled ? "It keeps running with the new settings." : "It stays stopped."} Changing Paper/Live stops it.`;
    beginAlgoEdit("fno", a, note, a.book ? ["max_loss", "target", "stop_pct", "target_pct", "pct_of", "rr", "hedge_exit", "limit_buffer_pct", "max_spread_pct", "spread_cost_pct", "leg_scope", "exits", "play", "steps", "adds", "lock_at", "lock_keep", "lock_every", "lock_by", "lock_per", ...CONDITION_FIELDS] : null);
    if (form.rrSync) form.rrSync();                    // the target boxes stay off while a risk:reward is set
    fnoLegs.lock(Boolean(a.book));                     // open legs cannot change; Add leg and Remove are off too
    fnoPage.refresh(true);
  }

  // An algo's settings (as saved, or a setup in the same shape) into the F&O algo form.
  function fillFno(a) {
    const form = $("#form-fno"), fire = (el) => el.dispatchEvent(new Event("change"));
    form.kind.value = a.kind; fire(form.kind);
    if (a.structure) { form.structure.value = a.structure; fire(form.structure); }
    if (a.kind === "structure") {
      ["k", "w"].forEach((key) => { if (a[key] != null) form.elements[key].value = a[key]; });
      form.bias.value = a.structure === "custom" ? (a.bias || "") : "";
      fnoLegs.load(a.legs);                            // a strategy's own legs are worked out from k and w
    }
    if (a.direction) form.direction.value = a.direction;
    if (![...form.underlying.options].some((o) => o.value === a.underlying)) $("#fno-stock-group").append(h("option", { value: a.underlying, text: a.underlying }));
    form.underlying.value = a.underlying; fire(form.underlying);
    form.expiry_kind.value = a.expiry_kind;
    form.expiry_pick.dataset.want = a.expiry || (a.expiry_ahead ? `ahead:${a.expiry_ahead}` : "");
    form.expiry_pick.reload();
    if (a.kind === "futures") { form.schedule.value = a.schedule || "signal"; fire(form.schedule); }
    if (a.kind === "structure") {
      form.schedule.value = a.schedule; form.interval.value = a.interval || "1d";
      form.trade_type.dataset.chosen = a.trade_type || ((a.interval || "1d") === "1d" ? "positional" : "intraday");
      fire(form.interval); fire(form.schedule);
    }
    if (a.strategy) { form.strategy.value = a.strategy; fire(form.strategy); }
    if (a.own_levels) { form.interval.value = a.interval; form.direction.value = a.direction; }
    Object.entries(a.params || {}).forEach(([k, v]) => { const input = form.elements["p_" + k]; if (input) input.value = v; });
    ["entry_time", "exit_time", "exit_days_before", "min_days", "k", "w", "lots", "max_loss", "target", "stop_pct", "target_pct", "mode", "limit_buffer_pct", "margin_pct", "max_spread_pct", "spread_cost_pct", "leg_scope"]
      .forEach((key) => { if (a[key] != null && form.elements[key]) form.elements[key].value = a[key]; });
    form.elements.rr.value = a.rr || 0;
    form.elements.hedge_exit.value = a.hedge_exit || "all";
    form.exit_on.value = a.exit_expiry || (a.exit_weekday == null ? "" : String(a.exit_weekday));
    syncExitOn(form);
    $$("input[name=fwd]", form).forEach((c) => { c.checked = (a.weekdays || []).includes(Number(c.value)); });
    $$("input[name=fdte]", form).forEach((c) => { c.checked = !(a.dte || []).length || a.dte.includes(Number(c.value)); });
    fnoPage.exits.load(a.leg_exits || { unit: "pct", stop_loss: a.leg_sl_pct || 0 });
    form.hedgeSync();
    fnoPage.play.load(a.play);
    $("#fno-steps").load(a.steps);
    $("#fno-adds").load(a.adds);
    form.elements.pct_of.value = a.pct_of || "premium";
    syncPctOf(form, a.kind === "futures");
    ["stop_pct", "target_pct"].forEach((key) => { form.elements[key].value = a[key] || 0; });
    loadLock(form, a.lock);
    fnoPage.conds.load(a.entry_filter);
    form.elements.be_alert.checked = a.be_alert !== false; form.elements.be_near.value = a.be_near || "";
    if (a.base_times) { form.entry_time.value = a.base_times[0]; form.exit_time.value = a.base_times[1]; }   // the strategy's own, not the legs' window
  }

  // A saved setup, or a backtest's, into the algo form: a new algo, stopped, on paper until you pick live.
  function setupToAlgo(s, name) {
    const own = s.algo || {};
    endAlgoEdit("fno");
    fillFno({ kind: "structure", ...s, ...own, params: own.strategy_params, legs: s.own_legs ? s.legs : null, mode: "paper" });
    const form = $("#form-fno");
    if (name) form.name.value = name.slice(0, 40);
    fnoPage.refresh(true);
  }

  // -- one algo in detail: every leg's buy and sell price, booked and open P&L, pending orders ---------------------

  const detailView = { kind: null, id: null, data: null, timer: null, trade: "" };

  async function openAlgoDetail(kind, id) {
    Object.assign(detailView, { kind, id, data: null, trade: "" });
    const dialog = $("#algo-dialog");
    $("#ad-body").replaceChildren(h("p", { class: "hint", text: "Loading…" }));
    if (!dialog.open) dialog.showModal();
    await loadAlgoDetail();
    clearInterval(detailView.timer);
    detailView.timer = setInterval(() => { if (dialog.open && !document.hidden) loadAlgoDetail(); }, 15000);
  }

  async function loadAlgoDetail() {
    const { kind, id } = detailView;
    let d, line;
    try {
      [d, line] = await Promise.all([api(`/${kind === "fno" ? "fno-algos" : "algos"}/${id}/detail`),
        api(`/algo-pnl/${kind}/${id}?trade=${encodeURIComponent(detailView.trade)}`).catch(() => null)]);
    }
    catch (err) { $("#ad-body").replaceChildren(h("p", { class: "error", text: err.message })); return; }
    if (detailView.kind !== kind || detailView.id !== id) return;      // another algo was opened meanwhile
    detailView.data = d;
    const a = d.algo, t = d.totals;
    const money = (v) => (v == null ? "–" : (v > 0 ? "+" : v < 0 ? "−" : "") + "₹" + inr2.format(Math.abs(v)));
    const price = (v) => (v == null ? "–" : inr2.format(v));
    const blocked = /^Blocked/.test(a.status);
    $("#ad-title").replaceChildren(a.name, " ", h("span", { class: "pill " + (a.mode === "live" ? "bad" : ""), text: a.mode === "live" ? "LIVE" : "Paper" }), " ",
      h("span", { class: "pill " + (blocked ? "warn" : a.enabled ? "good" : ""), text: a.status }));
    $("#ad-edit").hidden = !d.can_edit;
    $("#ad-adjust").hidden = kind !== "fno" || !canAdjust(a);
    $("#ad-exit").hidden = a.exit_requested || !(kind === "fno" ? a.book : a.position || a.pending);
    const what = kind === "fno"
      ? `${a.kind === "futures" ? `${a.underlying} futures` : a.structure_name} on ${a.underlying} (${a.expiry_kind}) · ${a.lots} lot(s)`
      : `${a.strategy_name} on ${a.symbol} · ${state.app.intervals[a.interval]} candles · budget ${rupees(a.budget)}`;
    const tile = (k, v, sub, cls) => h("div", { class: "tile" }, h("div", { class: "k", text: k }), h("div", { class: "v " + (cls || ""), text: v }), sub ? h("div", { class: "s", text: sub }) : null);
    const legs = d.legs, otherMode = (g) => (g.mode !== a.mode ? ` (${g.mode})` : "");
    const noun = kind === "fno" ? "leg" : "stock";
    // "Active" from the ledger means a position is still held, not that an order is working: say "Open".
    const status = (g) => h("span", { class: "pill " + (g.status === "Active" ? "good" : ""), text: g.status === "Active" ? "Open" : g.status });
    $("#ad-body").replaceChildren(...[
      h("p", { class: "hint", text: what + (d.can_edit ? "" : " · Stop it to edit.") }),
      kind === "fno" ? gapNote(a) : null,
      h("div", { class: "tiles" },
        tile("Realised P&L (booked)", money(t.realized), `${t.closed} closed, after charges`, tone(t.realized)),
        tile("Unrealised P&L (open)", money(t.unrealized), t.unrealized == null ? "no live price for a held leg" : `${t.held} still held, at current price`, tone(t.unrealized)),
        tile("Total", money(t.total), "realised + unrealised", tone(t.total)),
        tile("Open positions", t.held ? `${t.held} ${noun}${t.held === 1 ? "" : "s"}` : "None",
          d.orders.length ? `Pending orders: ${d.orders.length}, waiting at the broker or for the trade window` : "Pending orders: none")),
      algoPnl.ratios(a.ratios),
      line ? algoPnl.detail(line, { priceName: kind === "fno" ? a.underlying : a.symbol, open: Boolean(kind === "fno" ? a.book : a.position),
        pick: (key) => { detailView.trade = key; loadAlgoDetail(); } }) : null,
      h("h3", { text: kind === "fno" ? "Each leg" : "Each stock" }),
      h("div", { class: "scroll" }, table([
        { label: "Stock / contract", get: (g) => g.symbol + otherMode(g) }, { label: "Status", get: status },
        { label: "Opened (IST)", get: (g) => g.opened_at || "–" }, { label: "Closed (IST)", get: (g) => g.closed_at || (g.status === "Active" ? "still open" : "–") },
        { label: "Bought", num: true, get: (g) => g.bought || "–" }, { label: "Buy price ₹", num: true, get: (g) => price(g.buy_price) },
        { label: "Sold", num: true, get: (g) => g.sold || "–" }, { label: "Sell price ₹", num: true, get: (g) => price(g.sell_price) },
        { label: "Open qty", num: true, get: (g) => (g.open_quantity ? `${Math.abs(g.open_quantity)} ${g.open_quantity < 0 ? "sold" : "bought"}` : "–") },
        { label: "Current price ₹", num: true, get: (g) => (g.status === "Active" ? price(g.last) : "–") },
        { label: "Realised P&L", num: true, get: (g) => money(g.realized), tone: (g) => tone(g.realized) },
        { label: "Unrealised P&L", num: true, get: (g) => (g.status === "Active" ? money(g.unrealized) : "–"), tone: (g) => tone(g.unrealized) }],
        legs, "Nothing bought or sold yet.")),
      h("h3", { text: "Highest and lowest open P&L each day" }),
      h("p", { class: "hint", text: (kind === "fno" ? "All open legs added up. " : "") + "Sampled about once a minute while the desk runs, before the charges of closing. Not the booked result: it shows how far the open trade went each day." }),
      h("div", { class: "scroll" }, table([
        { label: "Date", get: (r) => r.day },
        { label: "Highest open P&L", num: true, get: (r) => money(r.high), tone: (r) => tone(r.high) }, { label: "at (IST)", get: (r) => r.high_at },
        { label: "Lowest open P&L", num: true, get: (r) => money(r.low), tone: (r) => tone(r.low) }, { label: "at (IST)", get: (r) => r.low_at }],
        d.daily || [], "Nothing recorded yet: it is recorded while a position is open and the desk is running.")),
      kind === "fno" && (a.history || []).length ? h("h3", { text: "Closed trades" }) : null,
      kind === "fno" && (a.history || []).length ? h("div", { class: "scroll" }, table([
        { label: "Opened (IST)", get: (r) => r.opened }, { label: "Closed (IST)", get: (r) => r.closed },
        { label: "Why closed", get: (r) => r.reason }, { label: "P&L after charges", num: true, get: (r) => money(r.pnl), tone: (r) => tone(r.pnl) },
        { label: "Booked in steps", get: (r) => ((r.partials || []).length ? r.partials.map((p) => `${p.time}: ${p.lots} lot${p.lots === 1 ? "" : "s"} (${p.why})`).join("; ") : "–") },
        { label: "Added", get: (r) => ((r.adds || []).length ? r.adds.map((p) => `${p.time}: ${p.lots} lot${p.lots === 1 ? "" : "s"}${p.leg ? ` of ${p.leg}` : ""}`).join("; ") : "–") },
        { label: "Adjusted", get: (r) => ((r.adjustments || []).length ? r.adjustments.map((p) => `${p.time}: ${[p.closed.length ? `closed ${p.closed.join(", ")}` : "", p.added.length ? `added ${p.added.join(", ")}` : ""].filter(Boolean).join("; ")}`).join(" | ") : "–") },
        { label: "Without adjusting", num: true, get: (r) => (r.unadjusted == null ? "–" : money(r.unadjusted) + (r.unadjusted_why ? ` (${r.unadjusted_why})` : "")), tone: (r) => tone(r.unadjusted) },
        { label: "Legs", get: (r) => (r.legs || []).join(", ") }], a.history.slice().reverse(), "")) : null,
      d.orders.length ? h("h3", { text: "Pending orders" }) : null,
      d.orders.length ? h("div", { class: "scroll" }, table([
        { label: "Stock / contract", get: (o) => o.symbol }, { label: "Buy / Sell", get: (o) => (o.side === "BUY" ? "Buy" : "Sell"), tone: (o) => (o.side === "BUY" ? "pos" : "neg") },
        { label: "Qty", num: true, get: (o) => o.quantity ?? "–" }, { label: "Price ₹", num: true, get: (o) => price(o.price) },
        { label: "Status", get: (o) => o.status }, { label: "Order", get: (o) => o.order_id || "–" }, { label: "Sent (IST)", get: (o) => o.time_ist || "–" }], d.orders, "")) : null,
      h("details", {}, h("summary", { text: "Every buy and sell (fills)" }),
        h("div", { class: "scroll" }, table([
          { label: "Time (IST)", get: (f) => f.time_ist }, { label: "Stock / contract", get: (f) => f.symbol },
          { label: "Buy / Sell", get: (f) => (f.side === "BUY" ? "Buy" : "Sell"), tone: (f) => (f.side === "BUY" ? "pos" : "neg") },
          { label: "Qty", num: true, get: (f) => f.quantity }, { label: "Price ₹", num: true, get: (f) => price(f.price) },
          { label: "Charges ₹", num: true, get: (f) => price(f.charges) }],
          legs.flatMap((g) => g.fills.map((f) => ({ ...f, symbol: g.symbol + otherMode(g) }))).sort((x, y) => y.time_ist.localeCompare(x.time_ist)),
          "No fills yet."))),
      h("details", {}, h("summary", { text: "Activity" }),
        h("pre", { class: "log", text: a.log.slice().reverse().map((e) => `${e.time_ist}  ${e.message}`).join("\n") })),
      h("p", { class: "hint", text: "Realised P&L is after charges. Unrealised P&L is at the current price, before the charges of closing. "
        + (a.mode === "live" ? "Live fills are read from your broker's trade book for orders this desk placed; your broker's console is the final word." : "") })]
      .filter(Boolean));
  }

  $("#ad-close").addEventListener("click", () => $("#algo-dialog").close());
  $("#ad-refresh").addEventListener("click", loadAlgoDetail);
  $("#ad-exit").addEventListener("click", async (e) => {
    const d = detailView.data; if (!d) return;
    if (detailView.kind === "fno") await fnoAction(d.algo, "exit", e.currentTarget); else await algoAction(d.algo, "exit", e.currentTarget);
    busy(e.currentTarget, false);
    loadAlgoDetail();
  });
  $("#algo-dialog").addEventListener("close", () => { clearInterval(detailView.timer); detailView.timer = null; });
  $("#ad-edit").addEventListener("click", () => {
    const d = detailView.data; if (!d) return;
    $("#algo-dialog").close();
    if (detailView.kind === "fno") editFnoAlgo(d.algo); else editStockAlgo(d.algo);
  });

  async function algoAction(algo, action, button) {
    showError("#algo-error", null);
    let body;
    if (action === "start" && algo.mode === "live") {
      const { phrase } = await api(`/algos/${algo.id}/phrase`);
      const typed = window.prompt(`This algo will place LIVE orders with real money, by itself, up to ₹${inr.format(algo.budget)}.\n\nType  ${phrase}  to start it.`);
      if (typed == null) return;
      body = { phrase: typed };
    }
    if (action === "delete" && !window.confirm(`Delete the algo “${algo.name}”?`)) return;
    if (action === "exit" && !window.confirm(`Sell the ${algo.position} shares “${algo.name}” holds now and stop it?`
      + (algo.protect ? " Its target/stoploss GTT is cancelled first." : "") + (algo.mode === "live" ? " This is a LIVE order." : "")
      + (algo.enabled ? "" : " The algo is stopped: it only sells, it does not start trading again."))) return;
    if (action === "clear" && !window.confirm(`Mark “${algo.name}” as holding nothing? No order is sent; do this only after you have dealt with its ${algo.position} shares yourself.`)) return;
    busy(button, true, "…");
    try {
      if (action === "delete") await api(`/algos/${algo.id}`, { method: "DELETE" });
      else await api(`/algos/${algo.id}/${action}`, { method: "POST", body: body || {} });
    } catch (err) { showError("#algo-error", err); }
    await refreshAlgos();
  }

  // -- Exit several algos at once: the ticked ones, or every open position of one account ----------
  const exitPick = { stock: new Set(), fno: new Set(), holding: { stock: [], fno: [] } };
  function pickBox(kind, a, holds) {
    if (!holds || a.exit_requested) { exitPick[kind].delete(a.id); return null; }
    const box = h("input", { type: "checkbox", "aria-label": `Select ${a.name} to exit` });
    box.checked = exitPick[kind].has(a.id);
    box.addEventListener("change", () => { if (box.checked) exitPick[kind].add(a.id); else exitPick[kind].delete(a.id); paintExitBars(); });
    return h("label", { class: "pick", title: "Select to exit" }, box);
  }
  function paintExitBars() {
    const n = exitPick.stock.size + exitPick.fno.size;
    $$("[data-exit-bar]").forEach((bar) => {
      const sel = bar.querySelector('[data-exit="selected"]');
      sel.disabled = !n; sel.textContent = n ? `Exit selected (${n})` : "Exit selected";
    });
  }
  async function exitMany(how, button) {
    const errorBox = button.closest("#algo-fno") ? "#fno-algo-error" : "#algo-error";
    showError(errorBox, null);
    const all = [...exitPick.holding.stock, ...exitPick.holding.fno];
    const chosen = how === "selected"
      ? all.filter((a) => exitPick[a.kind].has(a.id))
      : all.filter((a) => a.mode === how);
    if (!chosen.length) { showError(errorBox, new Error(how === "selected" ? "Tick at least one algo." : `No ${how} algo holds anything.`)); return; }
    const live = chosen.some((a) => a.mode === "live");
    const names = chosen.map((a) => `• ${a.name} (${a.mode === "live" ? "LIVE" : "paper"}${a.kind === "fno" ? ", every leg" : ""})`).join("\n");
    if (!window.confirm(`Close these ${chosen.length} algo position(s) now and stop the algos?\n\n${names}\n\n`
      + "Target and stoploss orders (GTT) are cancelled first. F&O: sold legs are bought back before bought legs are sold. "
      + "Outside market hours the exit waits for the open." + (live ? "\n\nThis sends LIVE orders with real money." : ""))) return;
    if (live && window.prompt("Type  EXIT  to send the live exit orders.") !== "EXIT") return;
    busy(button, true, "…");
    try {
      const body = how === "selected"
        ? { stock: chosen.filter((a) => a.kind === "stock").map((a) => a.id), fno: chosen.filter((a) => a.kind === "fno").map((a) => a.id) }
        : { mode: how };
      const { results } = await api("/algo-exits", { method: "POST", body });
      const failed = results.filter((r) => !r.ok);
      if (failed.length) showError(errorBox, new Error(`Could not exit: ${failed.map((r) => r.error).join("; ")}`));
      exitPick.stock.clear(); exitPick.fno.clear();
    } catch (err) { showError(errorBox, err); }
    busy(button, false);
    await Promise.all([refreshAlgos(), refreshFnoAlgos()]);
  }
  $$("[data-exit-bar] [data-exit]").forEach((b) => b.addEventListener("click", (e) => exitMany(b.dataset.exit, e.currentTarget)));

  async function refreshAlgos() {
    let list;
    try { list = (await api("/algos")).algos; } catch (err) { showError("#algo-error", err); return; }
    const host = $("#algo-list");
    exitPick.holding.stock = list.filter((a) => (a.position || a.pending) && !a.exit_requested).map((a) => ({ kind: "stock", id: a.id, name: a.name, mode: a.mode }));
    paintExitBars();
    if (!list.length) { host.replaceChildren(h("p", { class: "hint", text: "No algos yet. Create one above." })); return; }
    host.replaceChildren(...list.map((a) => {
      const act = (label, action, cls) => h("button", { class: cls || null, type: "button", text: label, onclick: (e) => algoAction(a, action, e.target) });
      const blocked = /^Blocked/.test(a.status);
      const signal = a.last_signal ? `${a.last_signal.target ? "buy" : "sell / stay out"} on ${a.last_signal.bar} (close ${rupees(a.last_signal.close, 2)})` : "not checked yet";
      return h("div", { class: "algo" },
        h("div", { class: "head" },
          h("span", {}, pickBox("stock", a, a.position || a.pending), h("button", { type: "button", class: "name", text: a.name, title: "Buy and sell prices, P&L and orders", onclick: () => openAlgoDetail("stock", a.id) }), " ",
            h("span", { class: "pill " + (a.mode === "live" ? "bad" : ""), text: a.mode === "live" ? "LIVE" : "Paper" }), " ",
            h("span", { class: "pill " + (blocked ? "warn" : a.enabled ? "good" : ""), text: a.status }), " ",
            a.hold_until ? h("span", { class: "pill warn", text: `Buys held to ${a.hold_until}` }) : null),
          h("span", { class: "actions" },
            h("button", { type: "button", text: "Details", onclick: () => openAlgoDetail("stock", a.id) }),
            (a.position || a.pending) && !a.exit_requested ? act("Exit", "exit", "danger") : null,
            a.hold_until ? act("Allow buys", "release") : null,
            canEdit(a) ? h("button", { type: "button", text: "Edit", onclick: () => editStockAlgo(a) }) : null,
            a.enabled ? act("Stop", "stop") : act("Start", "start", a.mode === "live" ? "danger" : "primary"),
            act("Run now", "run"), !a.enabled && a.position ? act("Clear position", "clear") : null, !a.enabled ? act("Delete", "delete") : null)),
        h("dl", { class: "kv" },
          h("dt", { text: "Strategy" }), h("dd", { text: `${a.strategy_name} on ${a.symbol}` + (Object.keys(a.params).length ? ` · ${Object.entries(a.params).map(([k, v]) => `${k} ${v}`).join(", ")}` : "") }),
          h("dt", { text: "Trades" }), h("dd", { text: `${state.app.intervals[a.interval]} candles · ${a.product === "MIS" ? "Intraday (MIS)" : "Positional, delivery (CNC)"}`
            + (a.product !== "MIS" && a.max_hold_days ? ` · sold after ${a.max_hold_days} day${a.max_hold_days > 1 ? "s" : ""} held` : "") }),
          h("dt", { text: "Exit rules" }), h("dd", { text: a.exits_text }),
          h("dt", { text: "Budget" }), h("dd", { text: rupees(a.budget) }),
          h("dt", { text: "Sharpe · Calmar" }), h("dd", {}, algoPnl.ratioLine(a.ratios)),
          a.queued ? h("dt", { text: "Queued" }) : null, a.queued ? h("dd", { text: `${a.queued.side} (${a.queued.reason}), waiting for the trade window` }) : null,
          a.protect ? h("dt", { text: "Protected by" }) : null, a.protect ? h("dd", { text: `GTT ${a.protect}` }) : null,
          h("dt", { text: "Position" }), h("dd", { text: a.position ? `${a.position} shares at ${rupees(a.average_price, 2)}${a.entry_at ? ` · opened ${a.entry_at} IST` : ""}` : "flat" }),
          h("dt", { text: "Last signal" }), h("dd", { text: signal }),
          a.pending ? h("dt", { text: "Pending order" }) : null,
          a.pending ? h("dd", { text: `${a.pending.side} ${a.pending.quantity} at ${rupees(a.pending.price, 2)}, order ${a.pending.order_id}, sent ${a.pending.placed}` }) : null),
        algoPnl.card(a.pnl_line),
        h("details", {}, h("summary", { text: "Activity" }),
          h("pre", { class: "log", text: a.log.slice().reverse().map((e) => `${e.time_ist}  ${e.message}`).join("\n") })));
    }));
  }




  // -- crypto algos on Delta Exchange India -------------------------------------------

  const dalgo = { editing: null, rate: 85, contract: null };
  const usd = (v, dp = 2) => (v == null ? "–" : "$" + Number(v).toLocaleString("en-US", { maximumFractionDigits: dp }));
  const DIRECTION_WORDS = { long: "Buy only", short: "Sell (short) only", both: "Buy and Sell (short)" };

  function startDeltaAlgos() {
    const form = $("#form-dalgo");
    strategyOptions(form.strategy, (s) => s.key !== "buy_hold");
    const params = () => {
      const strategy = state.app.strategies.find((s) => s.key === form.strategy.value);
      $("#dalgo-params").replaceChildren(...(strategy ? paramFields(strategy) : []));
    };
    form.strategy.addEventListener("change", params); params();
    let timer = null;
    const contract = () => { clearTimeout(timer); timer = setTimeout(loadDeltaContract, 400); };
    form.symbol.addEventListener("input", contract);
    ["budget", "leverage", "stop_loss_pct", "target_pct"].forEach((n) => form[n].addEventListener("input", paintDeltaSize));
    form.instrument.addEventListener("change", paintDeltaInstrument);
    $("#dalgo-edit-cancel").addEventListener("click", () => resetDeltaForm());
    $("#dalgo-refresh").addEventListener("click", refreshDeltaAlgos);
    $("#dalgo-check").addEventListener("click", async (e) => {
      busy(e.target, true, "Checking…");
      try {
        const out = await api("/delta/check", { method: "POST" });
        $("#dalgo-account").textContent = out.ok ? `Delta wallet ${rupees(out.balance_inr)} (${usd(out.wallet.balance)}), free ${rupees(out.available_inr)}` : "";
        showError("#dalgo-list-error", out.ok ? null : new Error(out.error));
      } catch (err) { showError("#dalgo-list-error", err); } finally { busy(e.target, false); }
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = $("button[type=submit]", form); showError("#dalgo-error", null);
      const body = { name: form.name.value, symbol: form.symbol.value.trim().toUpperCase(), strategy: form.strategy.value,
        strategy_params: readParams("#dalgo-params"), interval: form.interval.value, direction: form.direction.value,
        mode: form.mode.value, budget: Number(form.budget.value), leverage: Number(form.leverage.value),
        instrument: form.instrument.value, option_offset: Number(form.option_offset.value), option_min_hours: Number(form.option_min_hours.value),
        stop_loss_pct: Number(form.stop_loss_pct.value || 0), target_pct: Number(form.target_pct.value || 0),
        day_loss_limit: Number(form.day_loss_limit.value || 0) };
      busy(button, true, dalgo.editing ? "Saving…" : "Creating…");
      try {
        if (dalgo.editing) await api(`/delta-algos/${dalgo.editing}`, { method: "PUT", body });
        else {
          // The backtest goes with the algo only while the form still says what was tested.
          const bt = dalgo.backtest, same = bt && body.instrument === "future" && JSON.stringify(body.strategy_params) === bt.params
            && ["symbol", "strategy", "interval", "direction", "leverage", "stop_loss_pct", "target_pct", "day_loss_limit"].every((k) => body[k] === bt.body[k]);
          await api("/delta-algos", { method: "POST", body: { ...body, backtest: same ? bt.sent : null } });
        }
        resetDeltaForm(); refreshDeltaAlgos();
      } catch (err) { showError("#dalgo-error", err); } finally { busy(button, false); }
    });
    loadDeltaContract();
    api("/delta/contracts").then((out) => {
      $("#dalgo-contracts").replaceChildren(...out.contracts.map((c) => h("option", { value: c.symbol, label: c.description })));
    }).catch(() => {});
  }

  function resetDeltaForm() {
    const form = $("#form-dalgo");
    dalgo.editing = null; dalgo.backtest = null; form.reset(); $("#dalgo-editing").hidden = true;
    $("#dalgo-form-title").textContent = "New crypto algo (Delta Exchange India)";
    $("button[type=submit]", form).textContent = "Create algo";
    form.strategy.dispatchEvent(new Event("change")); loadDeltaContract();
  }

  async function loadDeltaContract() {
    const symbol = $("#form-dalgo").symbol.value.trim().toUpperCase();
    if (!symbol) return;
    try { dalgo.contract = await api(`/delta/contract?symbol=${encodeURIComponent(symbol)}`); dalgo.rate = dalgo.contract.inr_rate; }
    catch (err) { dalgo.contract = null; $("#dalgo-size").textContent = err.message; return; }
    paintDeltaSize();
  }

  function paintDeltaInstrument() {
    const form = $("#form-dalgo"), option = form.instrument.value === "option";
    document.querySelectorAll(".dalgo-opt").forEach((el) => { el.hidden = !option; });
    form.leverage.disabled = option;
    form.stop_loss_pct.max = option ? "90" : "50"; form.target_pct.max = option ? "1000" : "500";
    paintDeltaSize();
  }

  function paintDeltaSize() {
    const form = $("#form-dalgo"), c = dalgo.contract;
    if (form.instrument.value === "option") {
      $("#dalgo-size").textContent = `Each trade spends up to ${rupees(Number(form.budget.value || 0))} on option premium (contracts of ${c && c.underlying === "ETH" ? "0.01 ETH" : "0.001 BTC"} are bought at the ask; the count depends on the premium then).`;
      const stop = Number(form.stop_loss_pct.value || 0), target = Number(form.target_pct.value || 0), budget = Number(form.budget.value || 0);
      $("#dalgo-risk").textContent = (stop ? `Stoploss ${stop}% of the premium is about ${rupees(budget * stop / 100)} plus fees. ` : "No stoploss: the whole premium can be lost. ") + (target ? `Target ${target}% is about ${rupees(budget * target / 100)}.` : "");
      return;
    }
    if (!c) return;
    const lev = Math.max(1, Number(form.leverage.value || 1)), budget = Number(form.budget.value || 0);
    const n = Math.floor((budget / c.inr_rate) * lev / c.one_contract_usd + 1e-9);
    const one = c.one_contract_inr / lev;
    $("#dalgo-size").textContent = `${c.symbol} at ${usd(c.price, 4)}: one contract is ${c.contract_value} ${c.underlying || "coin"} = ${usd(c.one_contract_usd)} (${rupees(c.one_contract_inr)}), margin ${rupees(one)} at ${lev}x. ` +
      (n >= 1 ? `This budget opens ${n} contract${n === 1 ? "" : "s"} (${rupees(n * c.one_contract_inr)} of ${c.underlying || "coin"}).` : `This budget is below one contract: raise it to at least ${rupees(Math.ceil(one))}.`) +
      (lev > c.max_leverage ? ` Delta allows at most ${c.max_leverage}x here.` : "");
    const stop = Number(form.stop_loss_pct.value || 0), target = Number(form.target_pct.value || 0);
    $("#dalgo-risk").textContent = (stop ? `Stoploss ${stop}% of the price is about ${rupees(budget * stop * lev / 100)} (${(stop * lev).toFixed(1)}% of the margin) plus fees. ` : "No stoploss: Delta liquidates the position if the margin runs out. ") +
      (target ? `Target ${target}% is about ${rupees(budget * target * lev / 100)}.` : "");
  }

  async function refreshDeltaAlgos() {
    let data;
    try { data = await api("/delta-algos"); } catch (err) { showError("#dalgo-list-error", err); return; }
    showError("#dalgo-list-error", null);
    dalgo.rate = data.inr_rate;
    const notes = [];
    if (!data.has_keys) notes.push(h("p", { class: "hint warn", text: "No Delta API key saved: paper algos work (they read Delta's public prices), live ones need the key in Settings → Broker." }));
    if (data.testnet) notes.push(h("p", { class: "hint warn", text: "Testnet is on in Settings: live algos trade Delta's demo account (play money)." }));
    const host = $("#dalgo-list");
    if (!data.algos.length) { host.replaceChildren(...notes, h("p", { class: "hint", text: "No crypto algos yet. Create one above." })); return; }
    host.replaceChildren(...notes, ...data.algos.map((a) => {
      const act = (label, action, cls) => h("button", { class: cls || null, type: "button", text: label, onclick: (e) => deltaAction(a, action, e.target) });
      const blocked = /^Blocked/.test(a.status);
      const pos = a.position ? `${a.held ? `Holding ${Math.abs(a.position)} ${a.held}` : `${a.position > 0 ? "Long" : "Short"} ${Math.abs(a.position)} contract(s)`} at ${usd(a.entry_price, 4)} since ${a.entry_at} IST` +
        (a.stop ? ` · Stoploss ${usd(a.stop, 4)}` : "") + (a.target ? ` · Target ${usd(a.target, 4)}` : "") + (a.mode === "live" && a.position ? (a.bracket ? " · on Delta" : " · watched by the app") : "") : "flat";
      return h("div", { class: "algo" },
        h("div", { class: "head" },
          h("span", {}, h("strong", { text: a.name }), " ",
            h("span", { class: "pill " + (a.mode === "live" ? "bad" : ""), text: a.mode === "live" ? "LIVE" : "Paper" }), " ",
            h("span", { class: "pill " + (blocked ? "warn" : a.enabled ? "good" : ""), text: a.status })),
          h("span", { class: "actions" },
            !(a.enabled && a.mode === "live") && !a.exit_requested ? h("button", { type: "button", text: "Edit", onclick: () => editDeltaAlgo(a) }) : null,
            a.enabled ? act("Stop", "stop") : act("Start", "start", a.mode === "live" ? "danger" : "primary"),
            a.enabled ? act("Run now", "run") : null, a.position ? act("Exit", "exit", "danger") : null,
            !a.enabled && a.position && a.mode === "paper" ? act("Clear position", "clear") : null,
            !a.position ? act("Delete", "delete") : null)),
        h("dl", { class: "kv" },
          h("dt", { text: "Trades" }), h("dd", { text: a.instrument === "option" ? `${a.strategy_name} on ${a.symbol}, ${a.interval} candles · buys ${a.direction === "long" ? "calls" : a.direction === "short" ? "puts" : "calls and puts"} (${a.option_offset ? `${Math.abs(a.option_offset)} ${a.option_offset > 0 ? "out of" : "in"} the money` : "ATM"}, expiry ${a.option_min_hours}h+ away) · ${rupees(a.budget)} a trade` : `${a.strategy_name} on ${a.symbol}, ${a.interval} candles · ${DIRECTION_WORDS[a.direction]} · ${rupees(a.budget)} margin at ${a.leverage}x` }),
          h("dt", { text: "Exit rules" }), h("dd", { text: [a.stop_loss_pct ? `Stoploss ${a.stop_loss_pct}%` : "no Stoploss", a.target_pct ? `Target ${a.target_pct}%` : "no Target", a.day_loss_limit ? `daily loss limit ${rupees(a.day_loss_limit)}` : null].filter(Boolean).join(" · ") }),
          h("dt", { text: "Position" }), h("dd", { text: pos }),
          h("dt", { text: "P&L" }), h("dd", { text: `${rupees(a.realised_inr)} booked (${a.trades.length} trade(s)), today ${rupees(a.day_inr)}, after fees, at ₹${data.inr_rate} a dollar` }),
          h("dt", { text: "Sharpe · Calmar" }), h("dd", {}, algoPnl.ratioLine(a.ratios))),
        h("details", {}, h("summary", { text: "Sharpe and Calmar" }), algoPnl.ratios(a.ratios)),
        a.trades.length ? h("details", {}, h("summary", { text: "Trades" }), table(
          [{ label: "Side", get: (t) => t.side }, { label: "Contracts", get: (t) => t.contracts, num: true },
            { label: "Entry", get: (t) => usd(t.entry, 4), num: true }, { label: "Exit", get: (t) => usd(t.exit, 4), num: true },
            { label: "Opened (IST)", get: (t) => t.opened }, { label: "Closed (IST)", get: (t) => t.closed },
            { label: "P&L", get: (t) => rupees(t.pnl_inr), num: true, tone: (t) => tone(t.pnl_inr) }, { label: "Why", get: (t) => t.reason }],
          a.trades.slice().reverse(), "")) : null,
        h("details", {}, h("summary", { text: "Activity" }), h("ul", { class: "log" }, a.log.slice().reverse().map((l) => h("li", { text: `${l.time_ist}  ${l.message}` })))));
    }));
  }

  function editDeltaAlgo(a) {
    const form = $("#form-dalgo");
    dalgo.editing = a.id;
    for (const k of ["name", "symbol", "interval", "direction", "mode", "budget", "leverage", "stop_loss_pct", "target_pct", "day_loss_limit"]) form[k].value = a[k];
    form.instrument.value = a.instrument || "future"; form.option_offset.value = String(a.option_offset || 0); form.option_min_hours.value = String(a.option_min_hours || 12);
    paintDeltaInstrument();
    form.strategy.value = a.strategy; form.strategy.dispatchEvent(new Event("change"));
    Object.entries(a.params || {}).forEach(([k, v]) => { const el = form.querySelector(`[name="p_${k}"]`); if (el) el.value = v; });
    $("#dalgo-editing").hidden = false; $("#dalgo-editing span").textContent = `Editing “${a.name}”`;
    $("#dalgo-form-title").textContent = "Edit crypto algo"; $("button[type=submit]", form).textContent = "Save changes";
    loadDeltaContract(); form.scrollIntoView({ behavior: "smooth" });
  }

  async function deltaAction(a, action, button) {
    let body;
    if (action === "start" && a.mode === "live") {
      const phrase = `ARM LIVE ${a.name.toUpperCase().split(/\s+/).join(" ")}`;
      const typed = window.prompt(`This algo will place LIVE orders on Delta Exchange with real money, by itself: ${a.instrument === "option" ? `${a.symbol.replace("USD", "")} options, up to ${rupees(a.budget)} of premium a trade` : `${a.symbol}, ${rupees(a.budget)} margin at ${a.leverage}x leverage`}.\n\nType  ${phrase}  to start it.`);
      if (typed == null) return;
      body = { phrase: typed };
    }
    if (action === "exit" && a.mode === "live" && window.prompt("Type  EXIT  to close the live position on Delta now.") !== "EXIT") return;
    if (action === "delete" && !window.confirm(`Delete “${a.name}”?`)) return;
    busy(button, true, "…");
    try {
      if (action === "delete") await api(`/delta-algos/${a.id}`, { method: "DELETE" });
      else await api(`/delta-algos/${a.id}/${action}`, { method: "POST", body: body || {} });
      showError("#dalgo-list-error", null);
    } catch (err) { showError("#dalgo-list-error", err); } finally { busy(button, false); refreshDeltaAlgos(); }
  }


  // -- Delta backtest and the crypto P&L page -------------------------------------------

  function startDeltaBacktest() {
    const form = $("#form-dbt");
    strategyOptions(form.strategy, (s) => s.key !== "buy_hold");
    const params = () => {
      const strategy = state.app.strategies.find((s) => s.key === form.strategy.value);
      $("#dbt-params").replaceChildren(...(strategy ? paramFields(strategy) : []));
    };
    form.strategy.addEventListener("change", params); params();
    const today = new Date(), ago = new Date(Date.now() - 90 * 86400000);
    form.to.value = today.toISOString().slice(0, 10); form.from.value = ago.toISOString().slice(0, 10);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = $("button[type=submit]", form); showError("#dbt-error", null);
      const body = { symbol: form.symbol.value.trim().toUpperCase(), strategy: form.strategy.value, strategy_params: readParams("#dbt-params"),
        interval: form.interval.value, direction: form.direction.value, budget: Number(form.budget.value), leverage: Number(form.leverage.value),
        stop_loss_pct: Number(form.stop_loss_pct.value || 0), target_pct: Number(form.target_pct.value || 0),
        day_loss_limit: Number(form.day_loss_limit.value || 0), from: form.from.value, to: form.to.value };
      busy(button, true, "Testing…");
      try { renderDeltaBacktest(await api("/delta/backtest", { method: "POST", body }), body); }
      catch (err) { showError("#dbt-error", err); $("#dbt-result").replaceChildren(); }
      finally { busy(button, false); }
    });
  }

  function equitySvg(points) {
    if (points.length < 2) return null;
    const vals = points.map((p) => p.value), lo = Math.min(0, ...vals), hi = Math.max(0, ...vals), span = hi - lo || 1;
    const W = 600, H = 140, x = (i) => (i / (points.length - 1)) * W, y = (v) => H - ((v - lo) / span) * H;
    const ns = "http://www.w3.org/2000/svg", svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.setAttribute("preserveAspectRatio", "none"); svg.setAttribute("class", "equity-svg"); svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", "Equity curve in rupees");
    const zero = document.createElementNS(ns, "line");
    Object.entries({ x1: 0, x2: W, y1: y(0), y2: y(0), stroke: "currentColor", "stroke-opacity": 0.25 }).forEach(([k, v]) => zero.setAttribute(k, v));
    const path = document.createElementNS(ns, "polyline");
    path.setAttribute("points", points.map((p, i) => `${x(i).toFixed(1)},${y(p.value).toFixed(1)}`).join(" "));
    path.setAttribute("fill", "none"); path.setAttribute("stroke", vals[vals.length - 1] >= 0 ? "var(--good, #16a34a)" : "var(--bad, #dc2626)"); path.setAttribute("stroke-width", "2"); path.setAttribute("vector-effect", "non-scaling-stroke");
    svg.append(zero, path);
    return svg;
  }

  function renderDeltaBacktest(out, body) {
    const tile = (label, value, cls) => h("div", { class: "tile" }, h("div", { class: "k", text: label }), h("div", { class: "v " + (cls || ""), text: value }));
    $("#dbt-result").replaceChildren(...[
      h("p", { class: "hint", text: `${out.config.strategy_name} on ${out.config.symbol}, ${out.config.interval} candles, ${out.candles.toLocaleString()} candles from ${out.first} to ${out.last} IST (Delta Exchange India). ₹${out.rate} a dollar.` }),
      h("div", { class: "tiles" }, tile("Net P&L", rupees(out.total_inr), tone(out.total_inr)), tile("Return on margin", pct(out.return_pct)),
        tile("Trades", String(out.count)), tile("Win rate", `${out.win_rate}%`), tile("Worst drawdown", rupees(out.max_drawdown_inr), "neg"),
        tile("Sharpe", out.sharpe == null ? "–" : out.sharpe.toFixed(2)), calmarTile(out, out),
        tile("Best / worst trade", `${rupees(out.best_inr)} / ${rupees(out.worst_inr)}`)),
      out.skipped_small ? h("p", { class: "hint warn", text: `${out.skipped_small} signal(s) skipped: the budget was below one contract's margin.` }) : null,
      equitySvg(out.equity),
      out.monte_carlo ? h("div", { class: "panel" }, h("h3", { text: "Monte Carlo: the same trades in other orders" }),
        h("ul", { class: "checklist" }, mcItems(out.monte_carlo, false)), mcFan(out.monte_carlo), h("p", { class: "hint", text: MC_HINT })) : null,
      h("div", { class: "row" }, h("button", { type: "button", class: "primary", text: "Create crypto algo from this", onclick: () => {
        selectTab("algos"); $("#algo-kind button[data-kind=crypto]").click();
        const form = $("#form-dalgo");
        for (const k of ["symbol", "interval", "direction", "budget", "leverage", "stop_loss_pct", "target_pct", "day_loss_limit"]) form[k].value = body[k];
        form.strategy.value = body.strategy; form.strategy.dispatchEvent(new Event("change"));
        Object.entries(body.strategy_params || {}).forEach(([k, v]) => { const el = form.querySelector(`[name="p_${k}"]`); if (el) el.value = v; });
        form.name.value = `${body.symbol} ${out.config.strategy_name}`.slice(0, 40).replace(/[^A-Za-z0-9 \-_&.]/g, " ");
        dalgo.backtest = { body, params: JSON.stringify(readParams("#dalgo-params")), sent: { sharpe: out.sharpe, calmar: out.calmar, cagr_pct: out.cagr_pct, max_drawdown_pct: out.max_drawdown_pct,
          trades: out.count, capital: body.budget, size: body.budget, start: body.from, end: body.to, short: out.few_trades || out.short_period } };
        form.mode.value = "paper"; loadDeltaContract(); form.scrollIntoView({ behavior: "smooth" });
      } })),
      out.trades.length ? h("details", {}, h("summary", { text: `Trades (${out.count}${out.count > out.trades.length ? `, newest ${out.trades.length} shown` : ""})` }), h("div", { class: "scroll" }, table(
        [{ label: "Side", get: (t) => t.side }, { label: "Contracts", get: (t) => t.contracts, num: true },
          { label: "Entry", get: (t) => usd(t.entry, 4), num: true }, { label: "Exit", get: (t) => usd(t.exit, 4), num: true },
          { label: "Opened (IST)", get: (t) => t.opened }, { label: "Closed (IST)", get: (t) => t.closed },
          { label: "P&L", get: (t) => rupees(t.pnl_inr), num: true, tone: (t) => tone(t.pnl_inr) }, { label: "Why", get: (t) => t.reason }],
        out.trades.slice().reverse(), ""))) : h("p", { class: "hint", text: "No trades in this period." })].filter(Boolean));
  }

  // -- Crypto options on Delta: chain, payoff, quick trades and positions (paper or live by the desk's mode) --------
  const copt = { chain: null, legs: [], busy: false };
  const coptLive = () => state.mode === "live";
  const coptMsg = (text, bad) => { const el = $("#copt-msg"); el.textContent = text; el.className = bad ? "error" : "hint"; };
  const optName = (s) => { const m = /^([CP])-([A-Z]+)-(\d+(?:\.\d+)?)-(\d\d)(\d\d)(\d\d)$/.exec(s || ""); return m ? `${m[2]} ${Number(m[3]).toLocaleString("en-US")} ${m[1] === "C" ? "Call" : "Put"} ${m[4]}/${m[5]}` : s; };

  async function refreshCryptoOptions(keepExpiry = true) {
    const pill = $("#copt-mode");
    pill.textContent = coptLive() ? "LIVE · real money on Delta" : "Paper · practice money";
    pill.className = "pill " + (coptLive() ? "bad" : "");
    const query = new URLSearchParams({ underlying: $("#copt-under").value });
    if (keepExpiry && $("#copt-expiry").value) query.set("expiry", $("#copt-expiry").value);
    try { copt.chain = await api("/delta/options/chain?" + query); }
    catch (err) { showError("#copt-error", err); return; }
    showError("#copt-error", null);
    const c = copt.chain;
    $("#copt-expiry").replaceChildren(...c.expiries.map((e) => h("option", { value: e, text: new Date(e + "T12:00:00Z").toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" }), selected: e === c.expiry || null })));
    $("#copt-info").textContent = `Spot ${usd(c.spot, 2)} · ATM ${c.atm != null ? c.atm.toLocaleString("en-US") : "–"} · expires 17:30 IST, in ${c.hours_left < 48 ? c.hours_left.toFixed(1) + " hours" : (c.hours_left / 24).toFixed(1) + " days"} · ₹${c.rate} a dollar`;
    renderOptionChain();
    renderOptionLegs();
    refreshCoptPositions();
  }

  function renderOptionChain() {
    const c = copt.chain;
    const near = c.rows.filter((r) => c.atm == null || Math.abs(r.strike - c.atm) <= c.spot * 0.15);
    const price = (side, which, kind, strike) => {
      const v = side && side[which];
      if (!v) return "–";
      return h("button", { type: "button", class: "linkish copt-price " + (which === "ask" ? "pos" : "neg"), text: v.toLocaleString("en-US", { maximumFractionDigits: 2 }),
        title: `${which === "ask" ? "Buy" : "Sell"} ${optName(side.symbol)} at ${v}`, onclick: () => addOptionLeg(which === "ask" ? "buy" : "sell", kind, strike, side) });
    };
    const g = (v, dp = 2) => (v == null ? "–" : v.toFixed(dp));
    const cols = [
      { label: "Call OI", get: (r) => (r.call ? r.call.oi : null), num: true }, { label: "IV", get: (r) => (r.call ? g(r.call.iv, 1) : null), num: true },
      { label: "Delta", get: (r) => (r.call ? g(r.call.delta) : null), num: true }, { label: "Bid", get: (r) => price(r.call, "bid", "C", r.strike), num: true },
      { label: "Ask", get: (r) => price(r.call, "ask", "C", r.strike), num: true },
      { label: "Strike", get: (r) => h("strong", { text: r.strike.toLocaleString("en-US") + (r.strike === c.atm ? " ATM" : "") }), num: true },
      { label: "Bid", get: (r) => price(r.put, "bid", "P", r.strike), num: true }, { label: "Ask", get: (r) => price(r.put, "ask", "P", r.strike), num: true },
      { label: "Delta", get: (r) => (r.put ? g(r.put.delta) : null), num: true }, { label: "IV", get: (r) => (r.put ? g(r.put.iv, 1) : null), num: true },
      { label: "Put OI", get: (r) => (r.put ? r.put.oi : null), num: true }];
    $("#copt-chain").replaceChildren(table(cols, near, "No strikes for this expiry."));
  }

  function addOptionLeg(side, kind, strike, quote) {
    const premium = side === "buy" ? quote.ask : quote.bid;
    copt.legs.push({ symbol: quote.symbol, side, kind, strike, premium, contracts: Math.max(1, Math.round(Number($("#copt-qty").value) || 1)) });
    renderOptionLegs();
  }

  async function renderOptionLegs() {
    const c = copt.chain, cv = (c && c.contract_value) || 0.001;
    $("#copt-legs").replaceChildren(table([
      { label: "Option", get: (l) => optName(l.symbol) }, { label: "Side", get: (l) => (l.side === "buy" ? "Buy" : "Sell"), tone: (l) => (l.side === "buy" ? "pos" : "neg") },
      { label: "Contracts", get: (l, i) => { const inp = h("input", { type: "number", min: "1", step: "1", value: String(l.contracts), style: "width:6em" }); inp.addEventListener("change", () => { l.contracts = Math.max(1, Math.round(Number(inp.value) || 1)); renderOptionLegs(); }); return inp; } },
      { label: "Premium ($)", get: (l) => l.premium, num: true },
      { label: "", get: (l) => h("button", { type: "button", class: "linkish", text: "Remove", onclick: () => { copt.legs.splice(copt.legs.indexOf(l), 1); renderOptionLegs(); } }) }],
    copt.legs, "Press a Bid or Ask in the chain to add an option."));
    $("#copt-place").disabled = !copt.legs.length;
    if (!copt.legs.length || !c) { $("#copt-pay").replaceChildren(); $("#copt-pay-tiles").replaceChildren(); return; }
    let out;
    try { out = await api("/delta/options/payoff", { method: "POST", body: { spot: c.spot, legs: copt.legs.map((l) => ({ ...l, coins: l.contracts * cv })) } }); }
    catch (err) { $("#copt-pay").replaceChildren(h("p", { class: "error", text: err.message })); return; }
    const inr = (v) => (v == null ? "Unlimited" : rupees(v * out.rate));
    const tile = (label, value, cls) => h("div", { class: "tile" }, h("div", { class: "k", text: label }), h("div", { class: "v " + (cls || ""), text: value }));
    $("#copt-pay-tiles").replaceChildren(
      tile(out.net_premium >= 0 ? "Premium received" : "Premium paid", rupees(Math.abs(out.net_premium) * out.rate)),
      tile("Max profit", inr(out.max_profit), "pos"), tile("Max loss", inr(out.max_loss), "neg"),
      tile("Breakeven", out.breakevens.length ? out.breakevens.map((b) => usd(b, 0)).join(" / ") : "–"));
    $("#copt-pay").replaceChildren(payoffSvg(out.curve, c.spot, out.rate));
  }

  function payoffSvg(curve, spot, rate) {
    const W = 600, H = 180, ns = "http://www.w3.org/2000/svg";
    const xs = curve.map((p) => p.price), ys = curve.map((p) => p.pnl);
    const x0 = Math.min(...xs), x1 = Math.max(...xs), lo = Math.min(0, ...ys), hi = Math.max(0, ...ys), span = hi - lo || 1;
    const x = (v) => ((v - x0) / (x1 - x0 || 1)) * W, y = (v) => H - ((v - lo) / span) * H;
    const svg = document.createElementNS(ns, "svg");
    const attrs = (el, a) => { Object.entries(a).forEach(([k, v]) => el.setAttribute(k, String(v))); return el; };
    attrs(svg, { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", class: "equity-svg", role: "img", "aria-label": "Profit and loss at expiry" });
    svg.append(attrs(document.createElementNS(ns, "line"), { x1: 0, x2: W, y1: y(0), y2: y(0), stroke: "currentColor", "stroke-opacity": 0.3 }));
    svg.append(attrs(document.createElementNS(ns, "line"), { x1: x(spot), x2: x(spot), y1: 0, y2: H, stroke: "currentColor", "stroke-dasharray": "4 4", "stroke-opacity": 0.5, "vector-effect": "non-scaling-stroke" }));
    svg.append(attrs(document.createElementNS(ns, "polyline"), { points: curve.map((p) => `${x(p.price).toFixed(1)},${y(p.pnl).toFixed(1)}`).join(" "),
      fill: "none", stroke: "var(--accent, #3b5bdb)", "stroke-width": 2, "vector-effect": "non-scaling-stroke" }));
    const cap = h("p", { class: "hint", text: `At expiry, from ${usd(x0, 0)} to ${usd(x1, 0)} (dashed line: spot now). Best ${rupees(hi * rate)}, worst ${rupees(lo * rate)} in this range, before fees.` });
    return h("div", {}, svg, cap);
  }

  /** Send one option order: paper straight away, live after Delta's price and the typed phrase. */
  async function sendOption(leg, stop, target) {
    const body = { symbol: leg.symbol, side: leg.side, contracts: leg.contracts, stop, target };
    if (!coptLive()) {
      const r = await api("/dopaper/order", { method: "POST", body: { ...body, side: leg.side === "buy" ? "BUY" : "SHORT", type: "MARKET" } });
      return `Paper: ${leg.side === "buy" ? "bought" : "sold"} ${leg.contracts} ${optName(leg.symbol)} at ${usd(r.trade.price)}${r.bracket ? ", stoploss/target set" : ""}.`;
    }
    const p = await api("/delta/options/order/preview", { method: "POST", body });
    const typed = window.prompt(`REAL order on Delta: ${p.side === "buy" ? "Buy" : "Sell"} ${p.contracts} ${optName(p.symbol)} at ${usd(p.price)} (premium ${rupees(p.premium_inr)}, fee about ${rupees(p.fee_inr, 2)})`
      + `${p.stop ? `, stoploss ${usd(p.stop)}` : ""}${p.target ? `, target ${usd(p.target)}` : ""}.${p.side === "sell" ? "\n\nSelling an option can lose far more than the premium; Delta holds margin for it." : ""}\n\nType  ${p.phrase}  to send.`);
    if (typed == null) return "Cancelled.";
    const r = await api("/delta/options/order", { method: "POST", body: { ...body, confirm: typed } });
    return `Delta: ${r.filled} of ${r.contracts} ${optName(r.symbol)} ${r.side === "buy" ? "bought" : "sold"} at up to ${usd(r.price)}.${r.warning ? " " + r.warning : ""}`;
  }

  async function quickOption(side, kind) {
    const c = copt.chain;
    if (!c || c.atm == null) { coptMsg("Load the chain first.", true); return; }
    const i = c.rows.findIndex((r) => r.strike === c.atm) + Number($("#copt-offset").value) * (kind === "C" ? 1 : -1);
    const row = c.rows[i], quote = row && (kind === "C" ? row.call : row.put);
    if (!quote) { coptMsg("No such strike in this expiry.", true); return; }
    const premium = side === "buy" ? quote.ask : quote.bid;
    if (!premium) { coptMsg(`Nobody is quoting a ${side === "buy" ? "sale" : "bid"} for ${optName(quote.symbol)} now.`, true); return; }
    const sl = Number($("#copt-sl").value) || 0, tp = Number($("#copt-tp").value) || 0, s = side === "buy" ? 1 : -1;
    const round = (v) => Math.round(v * 10) / 10;
    const stop = sl ? round(premium * (1 - s * sl / 100)) : null, target = tp ? round(premium * (1 + s * tp / 100)) : null;
    const leg = { symbol: quote.symbol, side, kind, strike: row.strike, premium, contracts: Math.max(1, Math.round(Number($("#copt-qty").value) || 1)) };
    try { coptMsg(await sendOption(leg, stop && stop > 0 ? stop : null, target && target > 0 ? target : null), false); }
    catch (err) { coptMsg("Not done: " + err.message, true); }
    refreshCoptPositions();
  }

  async function placeOptionLegs() {
    if (!copt.legs.length) return;
    const done = [];
    for (const leg of copt.legs) {
      try { done.push(await sendOption(leg, null, null)); }
      catch (err) { done.push(`${optName(leg.symbol)}: not done (${err.message}). Stopped here; later options were not sent.`); break; }
    }
    coptMsg(done.join(" "), done.some((d) => d.includes("not done")));
    refreshCoptPositions();
  }

  async function refreshCoptPositions() {
    const host = $("#copt-positions");
    if (!coptLive()) {
      let book;
      try { book = await api("/dopaper"); } catch (err) { host.replaceChildren(h("p", { class: "error", text: err.message })); return; }
      const close = (p) => h("button", { type: "button", text: "Close", onclick: async () => {
        try { await api("/dopaper/order", { method: "POST", body: { symbol: p.symbol, side: p.side === "long" ? "SELL" : "BUY", type: "MARKET", quantity: p.quantity } }); coptMsg(`Paper: closed ${optName(p.symbol)}.`, false); }
        catch (err) { coptMsg("Not done: " + err.message, true); }
        refreshCoptPositions();
      } });
      host.replaceChildren(
        h("p", { class: "hint", text: `Paper book: value ${rupees(book.equity)}, P&L ${rupees(book.pnl)}, fees ${rupees(book.fees)}, free ${rupees(book.free_cash)}. This practice book is for options only (₹1 lakh to start).` }),
        table([{ label: "Option", get: (p) => optName(p.symbol) }, { label: "Side", get: (p) => (p.side === "long" ? "Bought" : "Sold"), tone: (p) => (p.side === "long" ? "pos" : "neg") },
          { label: "Size (coins)", get: (p) => p.quantity, num: true }, { label: "Average", get: (p) => usd(p.avg), num: true }, { label: "Mark", get: (p) => usd(p.last), num: true },
          { label: "Open P&L", get: (p) => rupees(p.unrealized), num: true, tone: (p) => tone(p.unrealized) }, { label: "Margin", get: (p) => rupees(p.margin), num: true }, { label: "", get: close }],
        book.positions, "No paper option positions."));
      return;
    }
    let out;
    try { out = await api("/delta/positions"); } catch (err) { host.replaceChildren(h("p", { class: "error", text: err.message })); return; }
    const mine = (out.positions || []).filter((p) => /^[CP]-/.test(p.symbol));
    const close = (p) => h("button", { type: "button", class: "danger", text: "Close", onclick: async () => {
      if (window.prompt(`Close your LIVE ${optName(p.symbol)} position (${p.size} contracts) on Delta at the best price now?\n\nType  CLOSE  to send.`) !== "CLOSE") return;
      try { const r = await api("/delta/options/close", { method: "POST", body: { symbol: p.symbol } }); coptMsg(`Delta: closed ${r.closed} contracts${r.left ? `, ${r.left} did not fill and are still open` : ""}.`, !!r.left); }
      catch (err) { coptMsg("Not done: " + err.message, true); }
      refreshCoptPositions();
    } });
    host.replaceChildren(...[out.error ? h("p", { class: "error", text: out.error }) : null, !out.keys ? h("p", { class: "hint", text: "No Delta API key saved (Settings → Broker)." }) : null,
      table([{ label: "Option", get: (p) => optName(p.symbol) }, { label: "Contracts", get: (p) => p.size, num: true, tone: (p) => tone(p.size) },
        { label: "Entry", get: (p) => usd(p.entry_price), num: true }, { label: "Mark", get: (p) => usd(p.mark), num: true },
        { label: "Open P&L", get: (p) => rupees(p.open_inr), num: true, tone: (p) => tone(p.open_inr) }, { label: "Margin", get: (p) => rupees(p.margin_inr), num: true }, { label: "", get: close }],
      mine, "No live option positions on Delta.")].filter(Boolean));
  }

  function startCryptoOptions() {
    $("#copt-refresh").addEventListener("click", () => refreshCryptoOptions());
    $("#copt-under").addEventListener("change", () => { copt.legs = []; refreshCryptoOptions(false); });
    $("#copt-expiry").addEventListener("change", () => { copt.legs = []; refreshCryptoOptions(); });
    $("#copt-clear").addEventListener("click", () => { copt.legs = []; renderOptionLegs(); });
    $("#copt-place").addEventListener("click", () => placeOptionLegs());
    document.querySelectorAll("[data-quick]").forEach((b) => b.addEventListener("click", () => { const [side, kind] = b.dataset.quick.split(" "); quickOption(side, kind); }));
  }

  async function refreshCryptoPnl() {
    let out;
    try { out = await api("/delta/pnl"); } catch (err) { showError("#cpnl-error", err); return; }
    showError("#cpnl-error", null);
    $("#cpnl-rate").textContent = `₹${out.rate} a dollar`;
    const tile = (label, value, cls) => h("div", { class: "tile" }, h("div", { class: "k", text: label }), h("div", { class: "v " + (cls || ""), text: value }));
    const by = Object.fromEntries(out.totals.map((t) => [t.mode, t]));
    const acc = out.account;
    $("#cpnl-tiles").replaceChildren(...[
      tile("Live algos booked", rupees(by.live.booked_inr), tone(by.live.booked_inr)), tile("Live today", rupees(by.live.today_inr), tone(by.live.today_inr)),
      tile("Paper algos booked", rupees(by.paper.booked_inr), tone(by.paper.booked_inr)), tile("Paper today", rupees(by.paper.today_inr), tone(by.paper.today_inr)),
      out.chart_paper && out.chart_paper.pnl != null ? tile(`Chart paper P&L (${out.chart_paper.positions} open)`, rupees(out.chart_paper.pnl), tone(out.chart_paper.pnl)) : null,
      out.options_paper && out.options_paper.pnl != null ? tile(`Options paper P&L (${out.options_paper.positions} open)`, rupees(out.options_paper.pnl), tone(out.options_paper.pnl)) : null,
      acc && !acc.error ? tile("Delta wallet", rupees(acc.balance_inr)) : null, acc && !acc.error ? tile("Free margin", rupees(acc.available_inr)) : null].filter(Boolean));
    const host = $("#cpnl-account");
    if (!acc) host.replaceChildren(h("p", { class: "hint", text: "No Delta API key saved. Add it in Settings → Broker to see the account here." }));
    else if (acc.error) host.replaceChildren(h("p", { class: "error", text: acc.error }));
    else host.replaceChildren(...[
      acc.testnet ? h("p", { class: "hint warn", text: "Testnet account (play money)." }) : null,
      h("h3", { text: "Open positions" }),
      table([{ label: "Contract", get: (p) => p.symbol }, { label: "Contracts", get: (p) => p.size, num: true, tone: (p) => tone(p.size) },
        { label: "Entry", get: (p) => usd(p.entry_price, 4), num: true }, { label: "Mark", get: (p) => usd(p.mark, 4), num: true },
        { label: "Open P&L", get: (p) => rupees(p.open_inr), num: true, tone: (p) => tone(p.open_inr) }, { label: "Margin", get: (p) => rupees(p.margin_inr), num: true },
        { label: "Liquidation", get: (p) => usd(p.liquidation_price, 4), num: true }], acc.positions, "No open positions on Delta."),
      h("h3", { text: "Latest fills" }),
      table([{ label: "Time (IST)", get: (f) => new Date(f.time_us / 1000).toLocaleString("en-IN", { timeZone: "Asia/Kolkata" }) },
        { label: "Contract", get: (f) => f.symbol }, { label: "Side", get: (f) => (f.side === "buy" ? "Buy" : "Sell"), tone: (f) => (f.side === "buy" ? "pos" : "neg") },
        { label: "Contracts", get: (f) => f.size, num: true }, { label: "Price", get: (f) => usd(f.price, 4), num: true },
        { label: "Fee", get: (f) => rupees(f.commission_inr, 2), num: true }], acc.fills, "No fills yet.")].filter(Boolean));
    $("#cpnl-algos").replaceChildren(table(
      [{ label: "Algo", get: (a) => a.name }, { label: "Mode", get: (a) => (a.mode === "live" ? "LIVE" : "Paper") }, { label: "Contract", get: (a) => a.symbol },
        { label: "Position", get: (a) => (a.position ? `${a.position > 0 ? "Long" : "Short"} ${Math.abs(a.position)}` : "flat") },
        { label: "Trades", get: (a) => a.trades.length, num: true }, { label: "Today", get: (a) => rupees(a.day_inr), num: true, tone: (a) => tone(a.day_inr) },
        { label: "Booked", get: (a) => rupees(a.realised_inr), num: true, tone: (a) => tone(a.realised_inr) }, { label: "Status", get: (a) => a.status }],
      out.algos, "No crypto algos yet (Algos → Crypto (Delta))."));
  }
  $("#cpnl-refresh").addEventListener("click", refreshCryptoPnl);

  // -- F&O algos: option strategies and index futures ---------------------------------

  $$("#algo-kind button").forEach((b) => b.addEventListener("click", () => {
    $$("#algo-kind button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
    $("#algo-stocks").hidden = b.dataset.kind !== "stocks";
    $("#algo-fno").hidden = b.dataset.kind !== "fno";
    $("#algo-supervisor").hidden = b.dataset.kind !== "supervisor";
    $("#algo-crypto").hidden = b.dataset.kind !== "crypto";
    $("#algo-overnight").hidden = b.dataset.kind !== "overnight";
    if (b.dataset.kind === "crypto") refreshDeltaAlgos();
    if (b.dataset.kind === "overnight") refreshOvernight();
    if (b.dataset.kind === "fno") refreshFnoAlgos();
    if (b.dataset.kind === "supervisor") refreshSupervisor();
  }));

  // -- Overnight Option Buying (paper or live): desk/overnightbuy.py --------------------------------------------------
  const OB_STATES = { waiting: "Waiting for the buy price", bought: "Bought", out_of_range: "Not traded: price out of range",
    skipped: "Skipped", refused: "Refused", no_price: "No price", buying: "Buying (LIVE order at the broker)",
    not_filled: "Not filled" };
  function overnightLiveUi(d) {
    const form = $("#form-overnight"), live = form.mode.value === "live";
    $("#ob-live-confirm").hidden = !(live && d && d.mode !== "live");
    const typed = Number(form.daily_loss_limit.value || 0) > 0;
    const problems = ((d && d.live && d.live.problems) || []).filter((t) => !(typed && t.startsWith("Set a daily loss limit")));
    $("#ob-live-problems").textContent = live && problems.length ? `Live is not possible yet: ${problems.join(" ")}` : "";
    $("#ob-live-problems").hidden = !(live && problems.length);
  }
  let obLast = null;
  const OB_RULE_NUMBERS = ["target_price", "low", "high", "rise_pct", "rise_points", "fall_pct", "fall_points", "stop_pct",
    "stop_points", "target_pct", "target_points", "expiry_days", "vix_rise_pct", "vix_low", "vix_high", "strike_steps", "hold_days"];
  const OB_RULE_WORDS = ["mark_at", "exit_at", "last_entry", "pick_by", "expiry", "entry_by", "stop_by", "target_by"];
  const OB_CHECKS = ["skip_vix_rise", "skip_before_expiry", "one_stop_a_day", "one_buy_a_day"];
  const obStrike = (n) => (n === 0 ? "At the money (ATM)" : `${Math.abs(n)} ${n > 0 ? "out of" : "in"} the money`);
  $("#form-overnight").strike_steps.replaceChildren(...Array.from({ length: 36 }, (_, i) => i - 10).map((n) => h("option", { value: String(n), text: obStrike(n) })));
  $("#form-overnight").strike_steps.value = "0";
  function overnightSetup() {
    const form = $("#form-overnight"), rules = {};
    OB_RULE_NUMBERS.forEach((k) => { rules[k] = Number(form[k].value); });
    OB_RULE_WORDS.forEach((k) => { rules[k] = form[k].value; });
    const out = { underlying: form.underlying.value, sides: form.sides.value, rules,
      weekdays: $$("#ob-days input:checked").map((x) => Number(x.value)) };
    OB_CHECKS.forEach((k) => { out[k] = form[k].checked; });
    return out;
  }
  function fillOvernight(s) {
    const form = $("#form-overnight");
    form.underlying.value = s.underlying; form.sides.value = s.sides;
    OB_CHECKS.forEach((k) => { form[k].checked = s[k]; });
    [...OB_RULE_NUMBERS, ...OB_RULE_WORDS].forEach((k) => { form[k].value = s.rules[k]; });
    $$("#ob-days input").forEach((x) => { x.checked = s.weekdays.includes(Number(x.value)); });
    overnightWords();
  }
  function overnightWords() {
    const form = $("#form-overnight"), s = overnightSetup(), r = s.rules;
    const show = { price: r.pick_by === "price", strike: r.pick_by === "strike", rise_pct: r.entry_by === "rise_pct",
      rise_points: r.entry_by === "rise_points", fall_pct: r.entry_by === "fall_pct", fall_points: r.entry_by === "fall_points",
      "stop-pct": r.stop_by === "pct", "stop-points": r.stop_by === "points", "target-pct": r.target_by === "pct",
      "target-points": r.target_by === "points", "expiry-days": s.skip_before_expiry, "vix-rise": s.skip_vix_rise };
    // A hidden box is not sent through the browser's own checks, so it cannot block Save unseen.
    form.querySelectorAll("[data-ob]").forEach((x) => { x.hidden = !show[x.dataset.ob]; x.querySelector("input, select").disabled = x.hidden; });
    const what = s.sides === "both" ? "a call and a put" : s.sides === "CE" ? "a call" : "a put";
    const expiry = { nearest: "nearest expiry", next: "expiry after the nearest", monthly: "monthly expiry", next_monthly: "next monthly expiry" }[r.expiry];
    const pick = r.pick_by === "price" ? `priced closest to ₹${r.target_price} (between ₹${r.low} and ₹${r.high})` : r.strike_steps === 0 ? "at the money" : `${Math.abs(r.strike_steps)} strike${Math.abs(r.strike_steps) === 1 ? "" : "s"} ${r.strike_steps > 0 ? "out of" : "in"} the money`;
    const buy = { rise_pct: `buy when it rises ${r.rise_pct}%`, rise_points: `buy when it rises ₹${r.rise_points}`,
      fall_pct: `buy when it falls ${r.fall_pct}%`, fall_points: `buy when it falls ₹${r.fall_points}`, at_once: "buy straight away" }[r.entry_by];
    const stop = r.stop_by === "pct" ? `${r.stop_pct}%` : `₹${r.stop_points}`;
    const target = r.target_by === "none" ? "no target" : `target ${r.target_by === "pct" ? `${r.target_pct}%` : `₹${r.target_points}`} above it`;
    const day = r.hold_days === 1 ? "the next trading day" : `${r.hold_days} trading days later`;
    $("#ob-words").textContent = `Your setup: at ${r.mark_at} choose ${what} on ${s.underlying} (${expiry}), ${pick}; ${buy}, until ${r.last_entry}. Stoploss ${stop} below the buy price, ${target}. Otherwise sell at ${r.exit_at}, ${day}.`;
    const base = obLast && obLast.defaults;
    $("#ob-untested").hidden = !base || (["underlying", "sides", "weekdays", ...OB_CHECKS].every((k) => String(s[k]) === String(base[k]))
      && Object.keys(base.rules).every((k) => String(r[k]) === String(base.rules[k])));
  }
  async function refreshOvernight(fill = true) {
    let d;
    try { d = await api("/overnight-buy"); } catch (err) { showError("#ob-error", err); return; }
    showError("#ob-error", d.day_error ? new Error(`Marking failed at ${d.day_error}. Retrying.`) : null);
    $("#ob-window").textContent = d.window_warning || ""; $("#ob-window").hidden = !d.window_warning;
    const rs = (v) => `${v < 0 ? "−" : ""}₹${inr.format(Math.abs(v))}`;
    const form = $("#form-overnight"), s = d.settings, r = s.rules;
    obLast = d;
    const pill = $("#ob-mode-pill");
    pill.textContent = d.mode === "live" ? "LIVE · real money" : "Paper";
    pill.classList.toggle("bad", d.mode === "live");
    if (d.live && d.live.error) showError("#ob-error", new Error(`Live orders: ${d.live.error}. Retrying.`));
    if (fill) {
      form.mode.value = d.mode; form.phrase.value = ""; form.daily_loss_limit.value = s.daily_loss_limit;
      ["max_above_trigger_pct", "max_spread_pct", "buffer_ticks"].forEach((k) => { form[k].value = s[k]; });
      form.enabled.checked = s.enabled; form.lots.value = s.lots;
      form.underlying.replaceChildren(...d.underlyings.map((n) => h("option", { value: n, text: n })));
      fillOvernight(s);
      overnightHistory();
    }
    $("#ob-changed").textContent = d.setup_changed || ""; $("#ob-changed").hidden = !d.setup_changed;
    const day = d.day || {};
    if (day.date !== d.today) {
      $("#ob-today").replaceChildren(h("p", { class: "hint", text: s.enabled ? `Nothing marked yet today. The options are marked at ${r.mark_at} on a trading day.` : "Switched off." }));
    } else {
      const lines = [day.skip, day.vix, ...(day.notes || []), day.expiry ? `Expiry ${day.expiry} (${day.days_to_expiry} trading days away), marked at ${day.marked_at}.` : null].filter(Boolean);
      const sides = Object.entries(day.sides || {}).map(([kind, x]) => ({ kind, ...x }));
      $("#ob-today").replaceChildren(...lines.map((t) => h("p", { class: "hint", text: t })), table([
        { label: "Side", get: (x) => (x.kind === "CE" ? "Call" : "Put") },
        { label: "Option", get: (x) => x.tradingsymbol },
        { label: `Price at ${day.marked_at || r.mark_at}`, num: true, get: (x) => (x.price_at_mark != null ? inr2.format(x.price_at_mark) : null) },
        { label: "Buy at", num: true, get: (x) => (x.trigger != null ? inr2.format(x.trigger) : null) },
        { label: "State", get: (x) => x.note || OB_STATES[x.state] || x.state }], sides, "No options marked."));
    }
    overnightLiveUi(d);
    $("#ob-open").replaceChildren(table([
      { label: "Mode", get: (p) => (p.mode === "live" ? "LIVE" : "Paper") },
      { label: "Option", get: (p) => p.tradingsymbol },
      { label: "Bought", get: (p) => p.bought_at },
      { label: "Buy price", num: true, get: (p) => inr2.format(p.fill) },
      { label: "Stoploss", num: true, get: (p) => inr2.format(p.stop) },
      { label: "Target", num: true, get: (p) => (p.target ? inr2.format(p.target) : null) },
      { label: "Sells", get: (p) => `${p.sell_on} ${p.exit_at}` },
      { label: "At broker", get: (p) => (p.mode !== "live" ? "" : p.selling ? "Selling…" : p.gtt ? `GTT ${p.gtt}` : (p.gtt_note || "No GTT: the desk watches the stoploss")) },
      { label: "Now", num: true, get: (p) => (p.ltp != null ? inr2.format(p.ltp) : null) },
      { label: "P&L ₹", num: true, get: (p) => (p.pnl != null ? inr.format(p.pnl) : null), tone: (p) => tone(p.pnl) },
      { label: "", get: (p) => (p.selling ? null : h("button", { type: "button", class: "small", text: "Exit", onclick: async (e) => {
        if (p.mode === "live" && !confirm(`Sell ${p.quantity} ${p.tradingsymbol} now at ${bl()} (real money)?`)) return;
        busy(e.target, true, "Selling…");
        try { await api("/overnight-buy/exit", { method: "POST", body: { id: p.id } }); await refreshOvernight(false); }
        catch (err) { showError("#ob-error", err); busy(e.target, false); } } })) }], d.positions, "No open trades."));
    const m = d.summary;
    $("#ob-summary").textContent = m.trades ? `${m.trades} paper trades · net ${rs(m.net)} after charges · ${m.win_rate}% won · calls ${rs(m.calls_net)}, puts ${rs(m.puts_net)} · bought on average ₹${inr2.format(m.avg_slippage)} above the buy price set` : "No paper trades yet.";
    const lm = d.live_summary || {};
    const today = d.live && d.live.day_pnl != null ? ` · today ${rs(d.live.day_pnl)} (limit ${rs(-s.daily_loss_limit)})` : "";
    $("#ob-live-summary").textContent = lm.trades ? `${lm.trades} LIVE trades · net ${rs(lm.net)} after charges · ${lm.win_rate}% won · bought on average ₹${inr2.format(lm.avg_slippage)} above the buy price set${today}` : (today ? `No live trades closed yet${today}` : "");
    $("#ob-live-summary").hidden = !$("#ob-live-summary").textContent;
    $("#ob-closed").replaceChildren(table([
      { label: "Mode", get: (c) => (c.mode === "live" ? "LIVE" : "Paper") },
      { label: "Bought", get: (c) => c.bought_at },
      { label: "Option", get: (c) => c.tradingsymbol },
      { label: "Buy price set", num: true, get: (c) => inr2.format(c.trigger) },
      { label: "Bought at", num: true, get: (c) => inr2.format(c.fill) },
      { label: "Sold", get: (c) => c.sold_at },
      { label: "Sold at", num: true, get: (c) => inr2.format(c.exit_price) },
      { label: "Why", get: (c) => c.reason },
      { label: "Charges ₹", num: true, get: (c) => inr.format(c.charges) },
      { label: "Net ₹", num: true, get: (c) => inr.format(c.net), tone: (c) => tone(c.net) }], d.closed, "Closed trades show here."));
  }
  $("#form-overnight").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.target, button = form.querySelector("button[type=submit]");
    busy(button, true, "Saving…");
    try {
      await api("/overnight-buy", { method: "PUT", body: { ...overnightSetup(), enabled: form.enabled.checked,
        lots: Number(form.lots.value), mode: form.mode.value, phrase: form.phrase.value,
        daily_loss_limit: Number(form.daily_loss_limit.value || 0),
        max_above_trigger_pct: Number(form.max_above_trigger_pct.value), max_spread_pct: Number(form.max_spread_pct.value),
        buffer_ticks: Number(form.buffer_ticks.value) } });
      await refreshOvernight();
    } catch (err) { showError("#ob-error", err); }
    busy(button, false);
  });
  // The backtest of the setup in the form: desk/overnightbacktest.py
  let obJob = null, obDates = null;
  function overnightHistory() {
    const form = $("#form-ob-bt"), name = $("#form-overnight").underlying.value, held = obLast && obLast.history && obLast.history[name];
    if (!name || !obLast || obDates === name) return;
    obDates = name;
    const back = new Date(`${obLast.today}T12:00:00Z`);
    form.end.max = obLast.today;
    form.stored_only.value = held ? "yes" : "no";
    form.end.value = held ? held.last : obLast.today;
    if (held && new Date(`${held.last}T12:00:00Z`) < back) back.setTime(new Date(`${held.last}T12:00:00Z`).getTime());
    back.setUTCFullYear(back.getUTCFullYear() - 1);
    const year = back.toISOString().slice(0, 10);
    form.start.value = held && held.first > year ? held.first : year;
    $("#ob-bt-stored").textContent = held ? `Stored ${name} option prices: ${held.days} days, ${held.first} to ${held.last}.`
      : name === "NIFTY" || name === "SENSEX" ? `No ${name} option prices are stored. Download real ones first (Option Simulator → History data); without them every price is an estimate.`
      : `No past ${name} option prices can be downloaded, so every price is an estimate, except on days this app recorded itself.`;
  }
  function renderOvernightBacktest(r, jobId) {
    const rs = (v) => (v == null ? "–" : `${v < 0 ? "−" : ""}₹${inr.format(Math.abs(v))}`);
    const tile = (label, value, cls) => h("div", { class: "tile" }, h("div", { class: "k", text: label }), h("div", { class: "v " + (cls || ""), text: value }));
    const s = r.summary, c = r.counts;
    const split = (title, rows) => h("div", { class: "scroll" }, table([
      { label: title, get: (g) => g.name }, { label: "Trades", num: true, get: (g) => g.trades },
      { label: "Won", num: true, get: (g) => (g.win_rate == null ? null : `${g.win_rate}%`) },
      { label: "Average ₹", num: true, get: (g) => (g.average == null ? null : inr.format(g.average)), tone: (g) => tone(g.average) },
      { label: "Net ₹", num: true, get: (g) => inr.format(g.net), tone: (g) => tone(g.net) }], rows, ""));
    const days = [[c.days, "days tested"], [c.no_stored_prices, "days without stored prices"], [c.no_index_prices, "days without index prices"],
      [c.not_marked, "days the options could not be chosen"], [c.skipped_weekday, "skipped by weekday"], [c.skipped_expiry, "skipped close to expiry"],
      [c.skipped_vix, "skipped by India VIX"], [c.out_of_range, "calls or puts out of your price range"], [c.never_reached, "never reached the buy price"],
      [c.jumped_past, "jumped past the buy price"], [r.still_open, "still open at the end"]].filter(([n]) => n).map(([n, t]) => `${n} ${t}`).join(" · ");
    const csv = h("button", { type: "button", text: "Download trades (CSV)", onclick: async (e) => {
      busy(e.target, true, "Preparing…");
      try { await download(`/overnight-buy/backtest/${jobId}.csv`, "overnight-buying-backtest.csv"); showError("#ob-bt-error", null); }
      catch (err) { showError("#ob-bt-error", err); }
      busy(e.target, false);
    } });
    $("#ob-bt-result").replaceChildren(...[
      h("p", { class: "hint", text: `${r.settings.underlying}, ${r.start} to ${r.end}, ${r.settings.lots} ${r.settings.lots === 1 ? "lot" : "lots"} of ${r.lot_size}. After charges at today's rates and ${r.slippage_pct}% slippage on each buy and sell.${r.stopped ? " Stopped early." : ""}` }),
      s.trades ? h("div", { class: "tiles" }, tile("Net P&L", rs(s.net), tone(s.net)), tile("Trades", String(s.trades)), tile("Won", `${s.win_rate}%`),
        tile("Average trade", rs(s.average), tone(s.average)), tile("Average win", rs(s.average_win)), tile("Average loss", rs(s.average_loss)),
        tile("Worst fall", rs(-s.drawdown), s.drawdown ? "neg" : ""), tile("Longest losing run", String(s.losing_streak)),
        tile("Without the 5 best", rs(s.without_best_5), tone(s.without_best_5)), tile("Most money in one trade", rs(r.most_used))) : h("p", { class: "hint", text: "No trades." }),
      r.notes.length ? h("div", { class: "warnbox" }, r.notes.map((t) => h("div", { text: t }))) : null,
      equitySvg(r.equity),
      h("p", { class: "hint", text: days }),
      s.trades ? split("Prices", [{ name: "All stored", ...r.stored }, { name: "Some estimated", ...r.estimated }].filter((g) => g.trades)) : null,
      s.trades ? split("Year", r.by_year) : null, s.trades ? split("Side", r.by_side) : null, s.trades ? split("Sold by", r.by_exit) : null,
      s.trades ? split("Bought on", r.by_weekday) : null,
      s.trades ? h("details", { class: "advanced" }, h("summary", { text: `All ${s.trades} trades` }), h("div", { class: "scroll" }, table([
        { label: "Bought", get: (t) => t.bought_at.slice(0, 16) }, { label: "Option", get: (t) => t.tradingsymbol },
        { label: "Price when chosen", num: true, get: (t) => inr2.format(t.price_at_mark) }, { label: "Bought at", num: true, get: (t) => inr2.format(t.fill) },
        { label: "Sold", get: (t) => t.sold_at.slice(0, 16) }, { label: "Sold at", num: true, get: (t) => inr2.format(t.exit_price) },
        { label: "Why", get: (t) => t.why }, { label: "Prices", get: (t) => (t.stored ? "Stored" : "Estimated") },
        { label: "Net ₹", num: true, get: (t) => inr.format(t.net), tone: (t) => tone(t.net) }], r.trades, "")), csv) : null].filter(Boolean));
  }
  async function runOvernightBacktest() {
    const form = $("#form-ob-bt"), setup = $("#form-overnight"), button = form.querySelector("button[type=submit]"), bar = $("#ob-bt-progress");
    if (obJob || !setup.reportValidity() || !form.reportValidity()) return;
    showError("#ob-bt-error", null); $("#ob-bt-result").replaceChildren();
    busy(button, true, "Running…"); $("#ob-backtest").disabled = true; $("#ob-bt-stop").disabled = false;
    try {
      const { job } = await api("/overnight-buy/backtest", { method: "POST", body: { start: form.start.value, end: form.end.value,
        slippage_pct: Number(form.slippage_pct.value), stored_only: form.stored_only.value === "yes",
        setup: { ...overnightSetup(), lots: Number(setup.lots.value), max_above_trigger_pct: Number(setup.max_above_trigger_pct.value) } } });
      obJob = job.id; bar.removeAttribute("value"); bar.hidden = false; $("#ob-bt-stop").hidden = false;
      for (let fails = 0; ;) {
        await new Promise((done) => setTimeout(done, 1000));
        let now;
        try { now = await api(`/jobs/${job.id}`); fails = 0; } catch (err) { if (++fails > 5) throw err; continue; }
        if (now.progress) { bar.max = now.progress.total || 1; bar.value = now.progress.done; }
        if (now.status === "error") throw new Error((now.error || "The backtest failed.").replace(/^ValueError: /, ""));
        if (now.status === "done") { renderOvernightBacktest(now.result, job.id); break; }
      }
    } catch (err) { showError("#ob-bt-error", err); }
    obJob = null; bar.hidden = true; $("#ob-bt-stop").hidden = true; $("#ob-backtest").disabled = false; busy(button, false);
  }
  $("#form-ob-bt").addEventListener("submit", (event) => { event.preventDefault(); runOvernightBacktest(); });
  $("#ob-backtest").addEventListener("click", () => { $("#ob-bt-panel").scrollIntoView({ behavior: "smooth" }); runOvernightBacktest(); });
  $("#ob-bt-stop").addEventListener("click", async (event) => { if (obJob) { event.target.disabled = true; try { await api(`/jobs/${obJob}/stop`, { method: "POST" }); } catch (err) { /* it finishes anyway */ } } });
  $("#form-overnight").underlying.addEventListener("change", overnightHistory);
  $("#form-overnight").addEventListener("input", overnightWords);
  $("#form-overnight").addEventListener("change", overnightWords);
  $("#ob-reset").addEventListener("click", () => { if (obLast) { fillOvernight(obLast.defaults); overnightHistory(); } });
  $("#form-overnight").mode.addEventListener("change", () => overnightLiveUi(obLast));
  $("#form-overnight").daily_loss_limit.addEventListener("input", () => overnightLiveUi(obLast));
  setInterval(() => { if (!$("#algo-overnight").hidden && !$("#tab-algos").hidden && !document.hidden) refreshOvernight(false); }, 10000);

  let fnoLegs = null;                                  // the F&O algo form's leg editor, made in startFnoAlgos
  // Lock profit on the whole position, as sent: null when its first box is 0.
  function lockOf(form) {
    const n = (name) => Number(form[name].value || 0);
    return n("lock_at") ? { at: n("lock_at"), keep: n("lock_keep"), every: n("lock_every"), by: n("lock_by"), per: form.lock_per.value } : null;
  }
  // "about 24,183 and 24,620 at expiry" for an open option algo with breakeven alerts on.
  function breakevenWords(a) {
    const be = a.be_alert && a.book && a.book.breakevens;
    if (!be || !be.points.length) return "";
    return `${be.estimate ? "about " : ""}${be.points.map((p) => p.level.toLocaleString("en-IN", { maximumFractionDigits: 2 })).join(" and ")} at expiry`;
  }
  function loadLock(form, lock) {
    const x = lock || {};
    [["lock_at", "at"], ["lock_keep", "keep"], ["lock_every", "every"], ["lock_by", "by"]].forEach(([name, key]) => { form[name].value = x[key] || 0; });
    form.lock_per.value = x.per || "position";
  }

  // "Exit on": the legs' own expiry (blank), another expiry (w1, w2, m1…) or a weekday (0-4). The days before count
  // from the expiry chosen; with a weekday they stay the latest exit, before the legs' own expiry.
  function exitOnOf(form, positional) {
    const v = positional ? form.exit_on.value : "";
    return { exit_weekday: /^[0-4]$/.test(v) ? Number(v) : null, exit_expiry: /^[wm]/.test(v) ? v : null };
  }

  function syncExitOn(form) {
    const weekly = ["NIFTY", "SENSEX"].includes(form.underlying.value), pick = form.exit_on;
    [...pick.options].forEach((o) => { if (o.value.startsWith("w")) o.disabled = !weekly; });
    if (pick.selectedOptions[0] && pick.selectedOptions[0].disabled) pick.value = "m1";
    $(".exit-days-label", form).textContent = /^[wm]/.test(pick.value) ? "Trading days before that expiry (0: on the day)"
      : pick.value ? "Or, if sooner, trading days before the legs' expiry" : "Trading days before the legs' expiry (0: on the day)";
  }

  function fnoBody(form) {
    const num = (name) => Number(form[name].value || 0);
    const params = {};
    $$("#fno-params [name^='p_']").forEach((input) => { params[input.name.slice(2)] = Number(input.value); });
    const own = form.kind.value === "futures" && form.schedule.value === "signal" && futuresOnly(form.strategy.value);
    return { ...fnoBodyFields(form, num, params), ...(own ? { interval: form.interval.value, trade_type: "positional", ...NO_EXTRAS, target: 0, lock: null } : {}) };
  }

  // A strategy with its own overnight stoploss and target (EMA swing): index futures only, no other exit rules.
  const futuresOnly = (key) => Boolean((state.app.strategies.find((s) => s.key === key) || {}).futures_only);
  const NO_EXTRAS = { stop_pct: 0, target_pct: 0, rr: 0, steps: null, adds: null };

  function fnoBodyFields(form, num, params) {
    return { name: form.name.value, kind: form.kind.value, structure: form.structure.value, direction: form.direction.value,
      underlying: form.underlying.value, expiry_kind: form.kind.value === "futures" ? "monthly" : form.expiry_kind.value,
      schedule: form.kind.value === "futures" ? (form.schedule.value === "overnight" ? "overnight" : "signal") : form.schedule.value,
      interval: form.kind.value === "structure" && form.schedule.value === "signal" ? form.interval.value : "1d",
      ...(form.kind.value === "structure" && form.schedule.value === "signal" ? { trade_type: form.trade_type.value } : {}), entry_time: form.entry_time.value, exit_time: form.exit_time.value,
      exit_days_before: num("exit_days_before"), min_days: num("min_days"), strategy: form.strategy.value, strategy_params: params,
      ...exitOnOf(form, form.kind.value === "structure" && form.schedule.value === "positional"),
      weekdays: $$("input[name=fwd]", form).filter((c) => c.checked).map((c) => Number(c.value)),
      dte: form.kind.value === "structure" ? dteOf(form, "fdte") : [],
      lock: lockOf(form), k: num("k"), w: num("w"), lots: num("lots"), leg_exits: fnoPage.exits.read(), leg_scope: form.leg_scope.value, hedge_exit: form.hedge_exit.value, max_loss: num("max_loss"), target: num("target"),
      stop_pct: num("stop_pct"), target_pct: num("target_pct"), pct_of: form.kind.value === "structure" ? form.pct_of.value : "premium", ...rrFields(form, ["target", "target_pct"]), limit_buffer_pct: num("limit_buffer_pct"), margin_pct: num("margin_pct"), max_spread_pct: num("max_spread_pct"), spread_cost_pct: num("spread_cost_pct"), mode: form.mode.value, steps: $("#fno-steps").read(), adds: $("#fno-adds").read(),
      ...(form.kind.value === "structure" && fnoLegs ? { legs: fnoLegs.own() || null } : {}),
      ...(form.kind.value === "structure" ? { play: fnoPage.play.read(), entry_filter: fnoPage.conds.read(), be_alert: form.elements.be_alert.checked, be_near: num("be_near") || 0 } : {}),
      ...(form.kind.value === "structure" && form.structure.value === "custom" ? { bias: form.bias.value || null } : {}),
      ...(form.kind.value === "futures" ? { expiry: null, expiry_ahead: 0 } : readExpiryPick(form.expiry_pick)) };
  }

  function startFnoAlgos() {
    const form = $("#form-fno"), list = state.app.structures;
    const exits = strategyUi.sharedRules(), conds = strategyUi.conditions(), play = strategyUi.playRules();
    wireHedge(form);
    wireRR(form, ["stop_pct", "max_loss"], ["target", "target_pct"], { of: "the premium (a future: of its price)", rs: "maximum loss", selling: "Option selling makes at most the premium it keeps: Preview entry now tells you when a target is out of reach." });
    const steps = mountSteps("fno-steps", "structure", form), adds = mountAdds("fno-adds", "structure", form, "fno-steps");
    structureOptions(form.structure, list);
    form.structure.value = "iron_condor";
    strategyOptions(form.strategy, (x) => x.key !== "buy_hold" && !x.overnight, "futures"); form.strategy.value = "supertrend";
    intervalOptions(form.interval); watchTradeType(form);
    const legParts = { body: $("#fno-legs"), add: $("#fno-leg-add"), reset: $("#fno-leg-reset"), expand: $("#fno-leg-open"), spot: $("#fno-legs-spot") };
    fnoLegs = strategyUi.legCards({ form, list, ...legParts, changed: () => sync() });
    fnoPage = { exits, conds, play, refresh: () => {} };
    const params = () => {
      const strategy = state.app.strategies.find((x) => x.key === form.strategy.value);
      $("#fno-params").replaceChildren(...(strategy && !$("#fno-params").hidden ? paramFields(strategy) : []));
    };
    const sync = () => {
      const futures = form.kind.value === "futures", x = list.find((y) => y.key === form.structure.value);
      const edited = fnoLegs.edited(), bias = x.custom ? form.bias.value : x.bias;
      const picked = form.underlying.selectedOptions[0];
      const stock = Boolean(picked && picked.parentElement.id === "fno-stock-group");
      const metal = Boolean(picked && (picked.parentElement.label || "").startsWith("MCX"));
      // Futures: a strategy's signals (index, MCX) or enter today, exit tomorrow (index, stock). Stocks: no signals.
      if (futures && !["signal", "overnight"].includes(form.schedule.value)) form.schedule.value = stock ? "overnight" : "signal";
      if (futures && stock) form.schedule.value = "overnight";
      if (!futures && form.schedule.value === "signal" && (!bias || stock)) form.schedule.value = "positional";
      if (form.schedule.value === "overnight" && metal) form.schedule.value = futures ? "signal" : "positional";
      [...form.schedule.options].forEach((o) => {
        o.disabled = (o.value === "signal" && (stock || (!futures && !bias))) || (futures && ["intraday", "positional"].includes(o.value))
          || (o.value === "overnight" && metal);
      });
      const schedule = form.schedule.value, night = schedule === "overnight";
      // A strategy made for index futures (EMA swing) is offered only there, and sets its own stoploss and target.
      [...form.strategy.options].forEach((o) => { o.disabled = futuresOnly(o.value) && (!futures || stock || metal); });
      if (form.strategy.selectedOptions[0] && form.strategy.selectedOptions[0].disabled) form.strategy.value = "supertrend";
      const own = futures && schedule === "signal" && futuresOnly(form.strategy.value);
      if (own && form.dataset.own !== "1") {
        if (form.interval.value === "1d") form.interval.value = "15m";
        form.direction.value = "both"; form.mode.value = "paper"; form.max_loss.value = 0;      // the strategy's own stoploss decides
      } else if (!own && form.dataset.own === "1") { form.interval.value = "1d"; if (!Number(form.max_loss.value)) form.max_loss.value = 5000; }
      form.dataset.own = own ? "1" : "";
      ["stop_pct", "target_pct", "target", "rr", "lock_at", "lock_keep", "lock_every", "lock_by", "lock_per", "entry_time"].forEach((name) => { const el = form.elements[name]; (el.closest(".sb-rule") || el.closest("label")).hidden = own; });
      const guard = $("#fno-steps").closest(".sb-card"); if (guard) guard.hidden = own;      // the first call runs before the page is laid out
      [...form.mode.options].find((o) => o.value === "live").disabled = own;
      $("#fno-exit-label").textContent = night ? "Exit next trading day at" : schedule === "positional" ? "Exit time (on the exit day)" : "Exit time";
      [...form.direction.options].forEach((o) => {
        o.textContent = { long: night ? "Buy today, sell tomorrow" : "Buy only", short: night ? "Sell today, buy tomorrow" : "Sell only", both: "Buy and sell" }[o.value];
        o.disabled = night && o.value === "both";
      });
      if (night && form.direction.value === "both") form.direction.value = "long";
      $("#fno-overnight-note").hidden = !night;
      $("#fno-overnight-note").textContent = night
        ? "Enters once a day at the entry time (until 15:25) on the days ticked below and closes everything at the exit time on the next trading day, holidays skipped (NRML). It never uses a contract that expires on the entry day. A stoploss or target the next morning does not stop that day's new entry. If Settings → Trading rules is enforced, the entry time must be inside it."
        : "";
      $$(".fno-structure", form).forEach((el) => { el.hidden = futures; });
      if ($("#fno-steps").kind !== (futures ? "futures" : "structure")) $("#fno-steps").setKind(futures ? "futures" : "structure");
      if ($("#fno-adds").kind !== (futures ? "futures" : "structure")) $("#fno-adds").setKind(futures ? "futures" : "structure");
      $$(".fno-futures", form).forEach((el) => { el.hidden = !futures; });
      syncPctOf(form, futures);
      $$(".fno-signal", form).forEach((el) => { el.hidden = schedule !== "signal"; });
      $$(".fno-candles", form).forEach((el) => { el.hidden = (futures && !own) || schedule !== "signal"; });
      if (own) syncTradeType(form);
      const minutes = !futures && schedule === "signal" && form.interval.value !== "1d";
      const intraday = minutes && form.trade_type.value === "intraday";
      $("#fno-candle-note").hidden = (futures && !own) || schedule !== "signal";
      $("#fno-candle-note").textContent = own
        ? "It checks the strategy each time a candle closes, on the index's own candles (made for 15 minutes), and holds overnight. Stoploss and target are index levels fixed by the signal candle and watched on the live index price; the trailing stoploss is checked when a candle closes. Paper mode only for now. The maximum loss below works as well; set 0 to follow the strategy alone, as the backtest does."
        : intraday
        ? `Intraday: it checks the strategy each time a candle closes (${state.app.intervals[form.interval.value].toLowerCase()} candles), buys between the entry time and the exit time, and sells everything at the exit time the same day (MIS). After a stoploss or target it waits for the next day.`
        : minutes
          ? `Positional: it checks the strategy each time a candle closes (${state.app.intervals[form.interval.value].toLowerCase()} candles), buys between the entry time and the exit time, and holds overnight (NRML) until the strategy says sell, the stoploss or the target. On expiry day it moves to the next expiry at the exit time. After a stoploss or target it waits for the next day.`
          : "Day candles: it checks the strategy once a day, at the entry time, and holds overnight (NRML) while the strategy says so.";
      $$(".fno-positional", form).forEach((el) => { el.hidden = schedule !== "positional"; });
      $$(".fno-days", form).forEach((el) => { el.hidden = schedule === "signal"; });
      $$(".fno-dte", form).forEach((el) => { el.hidden = futures || schedule === "signal"; });
      $("#fno-params").hidden = schedule !== "signal";
      $$(".fno-k", form).forEach((el) => { el.hidden = futures || !x.uses_k || edited || x.custom; });
      $$(".fno-w", form).forEach((el) => { el.hidden = futures || !x.uses_w || edited || x.custom; });
      $$(".fno-own", form).forEach((el) => { el.hidden = futures || !x.custom; });
      $("#fno-leg-reset").hidden = x.custom || !edited;
      form.k.min = x.min_k || 0; if (Number(form.k.value) < (x.min_k || 0)) form.k.value = x.min_k;
      $("#fno-desc").replaceChildren(futures && night
        ? h("span", { text: `Holds the near-month ${form.underlying.value} future overnight: ${form.direction.value === "short" ? "sells it today and buys it back" : "buys it today and sells it"} the next trading day.` })
        : own
        ? strategyBlurb(state.app.strategies.find((s) => s.key === form.strategy.value))
        : futures
        ? h("span", { text: "Holds the near-month future while the strategy (on the index's day candles, checked at the entry time) says buy, sell, or either; moves to the next month's contract at the exit time on expiry day." })
        : h("span", {}, x.about, edited && !x.custom ? ` Your strikes: ${legsWords(fnoLegs.read())}.` : "", " ", x.custom ? "" : marketBadges(x.markets)));
      params();
    };
    form.kind.addEventListener("change", sync); form.schedule.addEventListener("change", sync); form.strategy.addEventListener("change", sync);
    form.pct_of.addEventListener("change", sync);
    form.exit_on.addEventListener("change", () => syncExitOn(form)); form.underlying.addEventListener("change", () => syncExitOn(form)); syncExitOn(form);
    form.interval.addEventListener("change", sync); form.trade_type.addEventListener("change", sync);
    form.bias.addEventListener("change", sync);
    form.structure.addEventListener("change", fnoLegs.structureChanged);
    const syncUnderlying = () => {
      const option = form.underlying.selectedOptions[0];
      const metal = Boolean(option && option.parentElement.label && option.parentElement.label.startsWith("MCX"));
      sync();
      if (!["NIFTY", "SENSEX"].includes(form.underlying.value)) form.expiry_kind.value = "monthly";
      [...form.expiry_kind.options].find((o) => o.value === "weekly").disabled = !["NIFTY", "SENSEX"].includes(form.underlying.value);
      form.entry_time.title = form.exit_time.title = metal ? "MCX: between 09:00 and 23:25 IST" : "NSE/BSE: between 09:15 and 15:29 IST";
      if (metal && form.exit_time.value === "15:10") form.exit_time.value = "23:00";
      if (!metal && form.exit_time.value > "15:29") form.exit_time.value = "15:10";
    };
    const syncExpiry = () => {
      const pick = form.expiry_pick, u = form.underlying.value, k = form.expiry_kind.value;
      const want = pick.dataset.want || pick.value;
      pick.dataset.want = "";
      fillExpiryPick(pick, u, k, { ahead: want.startsWith("ahead:") ? Number(want.slice(6)) : 0, want, minDays: form.min_days.value });
    };
    form.expiry_pick.reload = syncExpiry;
    form.underlying.addEventListener("change", syncUnderlying); syncUnderlying();
    form.direction.addEventListener("change", sync);
    api("/fno").then((r) => {
      const group = $("#fno-stock-group"), chosen = form.underlying.value;
      const have = new Set([...group.children].map((o) => o.value));
      (r.stocks || []).forEach((x) => { if (!have.has(x.name)) group.append(h("option", { value: x.name, text: `${x.name} · lot ${x.lot_size}` })); });
      if (r.stocks && r.stocks.length) group.label = "F&O stocks (monthly)";
      form.underlying.value = chosen;
    }).catch(() => {});
    form.underlying.addEventListener("change", fnoLegs.loadSpot);
    form.underlying.addEventListener("change", syncExpiry); form.expiry_kind.addEventListener("change", syncExpiry);
    form.min_days.addEventListener("change", syncExpiry); syncExpiry();
    fnoLegs.reset(); fnoLegs.loadSpot();
    const preview = $("#fno-preview"), create = $("button[type=submit]", form), createHint = $("[data-create-hint]", form);
    Object.assign(fnoPage, strategyUi.setupPage(form, { algo: true, legs: { ...legParts, api: fnoLegs }, play, exits, conds, steps, adds, readBody: () => fnoBody(form), strategyName, actions: {
      error: "#fno-algo-error", crypto: () => $("#algo-kind button[data-kind=crypto]").click(), cryptoOn: () => !$("#algo-kind button[data-kind=crypto]").hidden,
      fill: setupToAlgo, backtest: (s) => { openBacktestSetup(s, form.name.value.trim()); },
      foot: (setup, keep) => [preview, createHint, h("span", { class: "sb-gap" }), h("button", { type: "button", text: "Save setup", onclick: keep.save }), create] } }));
    sync(); fnoPage.refresh(true);
    $("#fno-preview").addEventListener("click", async (event) => {
      const button = event.target, box = $("#fno-preview-result");
      showError("#fno-algo-error", null); busy(button, true, "Working…");
      try {
        const r = await api("/fno-algos/preview", { method: "POST", body: { ...fnoBody(form), name: form.name.value || "Preview" } });
        box.replaceChildren(h("h3", { text: `If it entered now: ${form.underlying.value} ${rupees(r.spot, 2)}, ATM ${r.atm}` }),
          h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, ["#", "Side", "Contract", "Expiry", "Lots", "Qty", "Last", "Buyers", "Sellers"].map((t) => h("th", { text: t })))),
            h("tbody", {}, r.legs.map((g) => h("tr", {}, h("td", { text: g.order }), h("td", { class: g.side === "BUY" ? "up" : "down", text: g.side }),
              h("td", { text: g.tradingsymbol }), h("td", { text: g.expiry }), h("td", { class: "num", text: g.lots }), h("td", { class: "num", text: g.quantity }),
              h("td", { class: "num", text: rupees(g.ltp, 2) }), h("td", { class: "num", text: g.bid ? rupees(g.bid, 2) : "–" }),
              h("td", { class: "num", text: g.ask ? rupees(g.ask, 2) : "–" })))))),
          h("p", {}, `Premium ${r.net_premium >= 0 ? "received" : "paid"}: ${rupees(Math.abs(r.net_premium))}. `,
            r.margin_source === "kite" ? `Margin needed (Zerodha): ${rupees(r.margin)}${r.hedge_benefit ? `, after a hedge benefit of ${rupees(r.hedge_benefit)}` : ""}`
              : `Margin about ${rupees(r.margin)} (desk's estimate${r.expiry_day_margin ? ", with the 2% expiry-day extra" : ""})`,
            ` against ${rupees(r.funds)} available.`),
          ...(r.exit_plan ? [h("p", {}, h("strong", { text: `Exits ${r.exit_plan.text}` }), ", unless a stoploss, target or other exit rule comes first.")] : []),
          ...(r.margin > r.funds ? [h("div", { class: "warnbox", text: "Not enough funds: the entry would be skipped." })] : []),
          ...(r.margin_note ? [h("p", { class: "hint warn", text: r.margin_note })] : []),
          ...(r.naked ? [h("p", { class: "error", text: "Naked short: a sold option has no bought option covering it. The loss is unlimited or very large." })] : []),
          ...(r.warnings || []).map((n) => h("p", { class: "warnbox", text: n })),
          ...r.notes.map((n) => h("p", { class: "hint", text: n })));
        box.hidden = false; box.scrollIntoView({ behavior: "smooth", block: "nearest" });
      } catch (err) { showError("#fno-algo-error", err); box.hidden = true; }
      busy(button, false);
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const editing = algoEdit.fno;
      const button = $("button[type=submit]", form); showError("#fno-algo-error", null); busy(button, true, editing ? "Saving…" : "Creating…");
      let saved = false;
      try {
        if (editing) await api(`/fno-algos/${editing.id}`, { method: "PUT", body: fnoBody(form) });
        else await api("/fno-algos", { method: "POST", body: fnoBody(form) });
        saved = true;
      } catch (err) { showError("#fno-algo-error", err); }
      busy(button, false);
      if (saved) { endAlgoEdit("fno"); await refreshFnoAlgos(); }
    });
    $("#fno-edit-cancel").addEventListener("click", () => endAlgoEdit("fno"));
    $("#fno-algo-refresh").addEventListener("click", refreshFnoAlgos);
  }

  async function fnoAction(algo, action, button) {
    showError("#fno-algo-error", null);
    let body = {};
    let marginLine = "";
    if (action === "start") {
      busy(button, true, "Checking margin…");
      let m = null;
      try { m = await api(`/fno-algos/${algo.id}/margin`); } catch (err) { m = { error: err.message }; }
      busy(button, false);
      if (m.error) marginLine = `Margin could not be worked out now: ${m.error}`;
      else {
        const what = m.margin_source === "kite" ? `Margin needed (${bl() === "Kite" ? "Zerodha" : bl()}'s figure): ${rupees(m.margin)}` : `Margin needed: about ${rupees(m.margin)} (desk's estimate)`;
        marginLine = `${what}. ${m.mode === "live" ? `Available in ${bl()}` : "Paper cash free"}: ${rupees(m.funds)}.`
          + (m.short ? `\n\nWARNING: not enough funds. Short by ${rupees(m.margin - m.funds)}; entries will be skipped until funds are added.` : "")
          + (m.margin_note ? `\n${m.margin_note}` : "");
      }
    }
    if (action === "start" && algo.mode !== "live" && !window.confirm(`Start “${algo.name}” (paper)?\n\n${marginLine}`)) return;
    if (action === "start" && algo.mode === "live") {
      const { phrase } = await api(`/fno-algos/${algo.id}/phrase`);
      const typed = window.prompt(`This algo will place LIVE F&O orders with real money, by itself: ${algo.structure_name}, ${algo.lots} lot(s) on ${algo.underlying}, closed at a loss of ${rupees(algo.max_loss)}.\n\n${marginLine}\n\nType  ${phrase}  to start it.`);
      if (typed == null) return;
      body = { phrase: typed };
    }
    if (action === "exit" && !window.confirm(`Close every leg of “${algo.name}” now and stop it? Sold legs are bought back first, then bought legs are sold.${algo.mode === "live" ? " This sends LIVE orders." : ""}`)) return;
    if (action === "stop" && algo.book) {
      if (!window.confirm(`“${algo.name}” holds open legs. Stopping leaves them open and unwatched: no stop, no exit. Use Exit to close them instead.\n\nStop anyway?`)) return;
      body = { force: true };
    }
    if (action === "delete" && !window.confirm(`Delete the F&O algo “${algo.name}”?`)) return;
    if (action === "clear" && !window.confirm(`Mark “${algo.name}” as holding nothing? No order is sent; do this only after closing its legs yourself.`)) return;
    busy(button, true, "…");
    try {
      if (action === "delete") await api(`/fno-algos/${algo.id}`, { method: "DELETE" });
      else await api(`/fno-algos/${algo.id}/${action}`, { method: "POST", body });
    } catch (err) { showError("#fno-algo-error", err); }
    await refreshFnoAlgos();
  }

  const fnoRupees = (v) => (v == null ? "–" : (v < 0 ? "−" : "") + "₹" + inr.format(Math.abs(Math.round(v))));

  async function refreshFnoAlgos() {
    let data;
    try { data = await api("/fno-algos"); } catch (err) { showError("#fno-algo-error", err); return; }
    const host = $("#fno-list");
    const notes = [];
    if (!data.kite_connected) notes.push(h("p", { class: "hint warn", text: `${bl()} is not connected: F&O algos, paper and live, need the broker for option prices. Log in on the Trade tab.` }));
    exitPick.holding.fno = data.algos.filter((a) => a.book && !a.exit_requested).map((a) => ({ kind: "fno", id: a.id, name: a.name, mode: a.mode }));
    paintExitBars();
    if (!data.algos.length) { host.replaceChildren(...notes, h("p", { class: "hint", text: "No F&O algos yet. Create one above." })); return; }
    host.replaceChildren(...notes, ...data.algos.map((a) => {
      const act = (label, action, cls) => h("button", { class: cls || null, type: "button", text: label, onclick: (e) => fnoAction(a, action, e.target) });
      const blocked = /^Blocked/.test(a.status), book = a.book;
      const how = { overnight: `${a.kind === "futures" && a.direction === "short" ? "sell" : "enter"} today at ${a.entry_time}, exit next trading day at ${a.exit_time}`, intraday: `intraday ${a.entry_time}–${a.exit_time}`, positional: `positional from ${a.entry_time}, out ${a.exit_text}`, signal: a.own_levels ? `on ${a.strategy_name} (${(state.app.intervals[a.interval] || a.interval).toLowerCase()} candles), held overnight` : `on ${a.strategy_name} (day candles), read at ${a.entry_time}` }[a.schedule];
      const risk = [a.max_loss ? `maximum loss ${rupees(a.max_loss)}` : "no maximum loss", a.target ? `target ${rupees(a.target)}` : null,
        a.leg_exits_text ? `each ${a.leg_scope === "all" ? "" : a.leg_scope + " "}leg: ${a.leg_exits_text}` : null,
        a.own_levels ? (a.book && a.book.levels ? `stoploss at index ${inr2.format(a.book.levels.stop)}, target at index ${inr2.format(a.book.levels.target)}` : "the strategy's own stoploss, target and trailing stoploss") : null,
        a.play_text || null, a.entry_filter_text || null].filter(Boolean).join(" · ");
      return h("div", { class: "algo" },
        h("div", { class: "head" },
          h("span", {}, pickBox("fno", a, a.book), h("button", { type: "button", class: "name", text: a.name, title: "Each leg's buy and sell prices, P&L and orders", onclick: () => openAlgoDetail("fno", a.id) }), " ",
            h("span", { class: "pill " + (a.mode === "live" ? "bad" : ""), text: a.mode === "live" ? "LIVE" : "Paper" }), " ",
            a.naked ? h("span", { class: "pill warn", text: "naked short" }) : null, " ",
            h("span", { class: "pill " + (blocked ? "warn" : a.enabled ? "good" : ""), text: a.status }), " ",
            a.hold_until ? h("span", { class: "pill warn", text: `Entries held to ${a.hold_until}` }) : null),
          h("span", { class: "actions" },
            h("button", { type: "button", text: "Details", onclick: () => openAlgoDetail("fno", a.id) }),
            a.hold_until ? act("Allow entries", "release") : null,
            canEdit(a) && !a.exit_requested ? h("button", { type: "button", text: "Edit", onclick: () => editFnoAlgo(a) }) : null,
            a.enabled ? act("Stop", "stop") : act("Start", "start", a.mode === "live" ? "danger" : "primary"),
            canAdjust(a) ? h("button", { type: "button", text: "Adjust", title: "Close some legs and add new ones; the algo carries on", onclick: () => openAdjust(a) }) : null,
            a.enabled ? act("Run now", "run") : null, book && !a.exit_requested ? act("Exit", "exit", "danger") : null,
            !a.enabled && book ? act("Clear legs", "clear") : null, !a.enabled && !book ? act("Delete", "delete") : null)),
        h("dl", { class: "kv" },
          h("dt", { text: "Trades" }), h("dd", { text: `${a.kind === "futures" ? `${a.underlying} near-month futures, ${{ long: "buy only", short: "sell only", both: "buy and sell" }[a.direction] || a.direction}` : `${a.structure_name}${a.legs_text ? ` (${a.legs_text})` : ""} · ${a.underlying} ${a.expiry_text || a.expiry_kind}`} · ${a.lots} lot(s) · ${how}` }),
          h("dt", { text: "Exit rules" }), h("dd", { text: risk }),
          h("dt", { text: "Position" }), h("dd", { text: book ? `${book.phase}${book.pnl != null ? ` · P&L ${fnoRupees(book.pnl)}` : ""} · margin about ${rupees(book.margin)} · opened ${book.opened} IST${book.exit_plan ? ` · exits ${book.exit_plan.text}` : ""}` : "flat" }),
          h("dt", { text: "Realised" }), h("dd", { text: `${fnoRupees(a.realized)} over ${a.trades} trade(s), after charges` }),
          h("dt", { text: "Sharpe · Calmar" }), h("dd", {}, algoPnl.ratioLine(a.ratios))),
        algoPnl.card(a.pnl_line),
        book ? h("div", { class: "scroll" }, h("table", {},
          h("thead", {}, h("tr", {}, ["Leg", "Expiry", "Qty", "Held", "Avg", "Pending"].map((t) => h("th", { text: t })))),
          h("tbody", {}, book.legs.map((g) => h("tr", {}, h("td", { class: g.action > 0 ? "up" : "down", text: `${g.action > 0 ? "BUY" : "SELL"} ${g.tradingsymbol}` }),
            h("td", { text: g.expiry }), h("td", { class: "num", text: g.quantity }), h("td", { class: "num", text: g.open_qty + (g.stopped ? " (stoploss hit)" : "") + (g.by_hand ? " (closed by you)" : "") + (g.added ? " (added)" : "") + (g.reentry ? " (re-entry)" : "") }),
            h("td", { class: "num", text: g.avg ? rupees(g.avg, 2) : "–" }),
            h("td", { text: g.pending.map((p) => `${p.side} ${p.quantity} @ ${p.price} (#${p.order_id})`).join(", ") || "–" })))))) : null,
        gapNote(a),
        breakevenWords(a) ? h("p", { class: "hint", text: `Breakevens: ${breakevenWords(a)}` }) : null,
        h("details", {}, h("summary", { text: "Activity" }),
          h("pre", { class: "log", text: a.log.slice().reverse().map((e) => `${e.time_ist}  ${e.message}`).join("\n") })));
    }));
  }

  // -- adjust a running option algo: close some legs, add others, inside the same trade -----------------------------

  const adjusting = { algo: null, view: null, chains: {}, close: new Map(), add: [], plan: null, seq: 0, timer: null, sending: false };

  const canAdjust = (a) => a.kind === "structure" && a.enabled && a.book && a.book.phase === "open" && !a.book.adjusting && !a.exit_requested;

  async function openAdjust(algo) {
    Object.assign(adjusting, { algo, view: null, chains: {}, close: new Map(), add: [], plan: null, sending: false });
    adjusting.seq += 1;
    $("#aj-title").replaceChildren(`Adjust ${algo.name} `, h("span", { class: "pill " + (algo.mode === "live" ? "bad" : ""), text: algo.mode === "live" ? "LIVE" : "Paper" }));
    $("#aj-body").replaceChildren(h("p", { class: "hint", text: "Loading prices…" }));
    if (!$("#adjust-dialog").open) $("#adjust-dialog").showModal();
    try { adjusting.view = await api(`/fno-algos/${algo.id}/adjust`); }
    catch (err) { $("#aj-body").replaceChildren(h("p", { class: "error", text: err.message })); return; }
    adjusting.chains[adjusting.view.expiry] = adjusting.view.chain;
    paintAdjust();
  }

  function adjustBody() {
    return { close: [...adjusting.close].map(([leg, lots]) => ({ leg, lots, symbol: adjusting.view.legs.find((g) => g.leg === leg).symbol })),
      add: adjusting.add.map((g) => ({ ...g, lots: Number(g.lots), strike: Number(g.strike), stop_loss: Number(g.stop_loss) || 0 })) };
  }

  function lotsPicker(value, most, onpick, label) {
    const box = h("input", { type: "number", min: 1, max: most || null, step: 1, value, inputmode: "numeric", "aria-label": label });
    box.addEventListener("input", () => onpick(Number(box.value)));
    return box;
  }

  function paintAdjust() {
    const v = adjusting.view, side = (s) => (s === "BUY" ? "Bought" : "Sold");
    const legRow = (g) => {
      const tick = h("input", { type: "checkbox", "aria-label": `Close ${g.symbol}` });
      tick.checked = adjusting.close.has(g.leg);
      const lots = lotsPicker(adjusting.close.get(g.leg) || g.lots, g.lots, (n) => { if (adjusting.close.has(g.leg)) { adjusting.close.set(g.leg, n); planAdjust(); } }, `Lots of ${g.symbol} to close`);
      lots.disabled = !tick.checked || g.lots === 1;
      tick.addEventListener("change", () => {
        if (tick.checked) adjusting.close.set(g.leg, Number(lots.value) || g.lots); else adjusting.close.delete(g.leg);
        lots.disabled = !tick.checked || g.lots === 1;
        planAdjust();
      });
      return h("tr", {}, h("td", {}, tick),
        h("td", {}, h("span", { class: g.side === "BUY" ? "pos" : "neg", text: side(g.side) }), ` ${g.strike == null ? "" : g.strike.toLocaleString("en-IN") + " "}${g.type}`),
        h("td", { text: g.expiry }), h("td", { class: "num" }, lots, ` of ${g.lots}`), h("td", { class: "num", text: rupees(g.avg, 2) }),
        h("td", { class: "num", text: g.last == null ? "–" : rupees(g.last, 2) }), h("td", { class: "num " + tone(g.pnl), text: fnoRupees(g.pnl) }));
    };
    $("#aj-body").replaceChildren(...[
      h("p", { class: "hint", text: `${v.underlying} ${v.spot == null ? "–" : v.spot.toLocaleString("en-IN")}. The algo keeps running with the new legs. The stoploss and target stay on the whole trade, so a loss booked here counts in them.` }),
      h("h3", { text: "Legs held now" }),
      h("div", { class: "scroll" }, h("table", {}, h("thead", {}, h("tr", {}, ["Close", "Leg", "Expiry", "Lots to close", "Entry ₹", "Price now ₹", "P&L"].map((t, i) => h("th", { class: i > 2 ? "num" : null, text: t })))),
        h("tbody", {}, v.legs.map(legRow)))),
      h("h3", { text: "New legs" }),
      v.no_new_legs ? h("p", { class: "hint warn", text: v.no_new_legs }) : null,
      h("div", { id: "aj-new" }),
      v.no_new_legs ? null : h("button", { type: "button", id: "aj-add", text: "+ Add leg", onclick: () => { addAdjustLeg(); } }),
      h("div", { id: "aj-plan" }),
      h("p", { class: "error", id: "aj-error", hidden: true }),
      h("div", { class: "aj-foot" }, h("button", { type: "button", id: "aj-send", class: adjusting.algo.mode === "live" ? "danger" : "primary", text: adjusting.algo.mode === "live" ? "Send live orders" : "Adjust now", disabled: true, onclick: sendAdjust }),
        h("span", { class: "hint", text: `New legs added ${v.used} of ${v.most} times in this trade.` }))].filter(Boolean));
    paintNewLegs();
    planAdjust();
  }

  function addAdjustLeg() {
    const v = adjusting.view;
    // The leg being closed is the likely pattern: same side and type, two strikes further from the price.
    const from = v.legs.find((g) => adjusting.close.has(g.leg) && g.type !== "FUT" && !adjusting.add.some((x) => x.side === g.side && x.type === g.type))
      || v.legs.find((g) => g.side === "SELL" && g.type !== "FUT") || { side: "SELL", type: "CE", strike: v.spot, expiry: v.expiry };
    const strikes = v.chain.map((r) => r.strike), out = from.type === "CE" ? 2 : -2;
    const at = strikes.reduce((best, k, i) => (Math.abs(k - from.strike) < Math.abs(strikes[best] - from.strike) ? i : best), 0);
    adjusting.add.push({ side: from.side, type: from.type, expiry: v.expiry, strike: strikes[Math.min(Math.max(at + out, 0), strikes.length - 1)],
      lots: adjusting.close.get(from.leg) || from.lots || 1, stop_loss: "" });
    paintNewLegs();
    planAdjust();
  }

  function paintNewLegs() {
    const v = adjusting.view, host = $("#aj-new");
    if (!host) return;
    const pick = (label, options, value, onpick) => {
      const el = h("select", {}, options.map(([k, text]) => h("option", { value: k, text })));
      el.value = String(value);
      el.addEventListener("change", () => onpick(el.value));
      return h("label", {}, label, el);
    };
    host.replaceChildren(...adjusting.add.map((g, i) => {
      const chain = adjusting.chains[g.expiry] || [];
      const set = (key, again) => (value) => { g[key] = value; if (again) paintNewLegs(); planAdjust(); };
      const stop = h("input", { type: "number", min: 0, max: 1000, step: 1, placeholder: "as the algo", value: g.stop_loss, inputmode: "numeric" });
      stop.addEventListener("input", () => { g.stop_loss = stop.value; planAdjust(); });
      return h("div", { class: "aj-leg" },
        pick("Buy or sell", [["SELL", "Sell"], ["BUY", "Buy"]], g.side, set("side")),
        pick("Type", [["CE", "Call (CE)"], ["PE", "Put (PE)"]], g.type, set("type", true)),
        pick("Expiry", v.expiries.map((d) => [d, d]), g.expiry, async (d) => {
          if (!adjusting.chains[d]) {
            try { adjusting.chains[d] = (await api(`/fno-algos/${adjusting.algo.id}/adjust?expiry=${d}`)).chain; }
            catch (err) { showError("#aj-error", err); paintNewLegs(); return; }
          }
          g.expiry = d;
          if (!adjusting.chains[d].some((r) => r.strike === Number(g.strike)) && adjusting.chains[d].length) {
            g.strike = adjusting.chains[d].reduce((a, r) => (Math.abs(r.strike - g.strike) < Math.abs(a - g.strike) ? r.strike : a), adjusting.chains[d][0].strike);
          }
          paintNewLegs(); planAdjust();
        }),
        pick("Strike and price", chain.map((r) => [r.strike, `${r.strike.toLocaleString("en-IN")} · ${r[g.type] == null ? "no price" : rupees(r[g.type], 2)}`]), g.strike, set("strike")),
        h("label", {}, "Lots", lotsPicker(g.lots, null, set("lots"), "Lots")),
        h("label", {}, "Own stoploss %", stop),
        h("button", { type: "button", text: "Remove", onclick: () => { adjusting.add.splice(i, 1); paintNewLegs(); planAdjust(); } }));
    }));
    if ($("#aj-add")) $("#aj-add").disabled = adjusting.add.length >= 4;
  }

  function planAdjust() {
    clearTimeout(adjusting.timer);
    adjusting.seq += 1;
    adjusting.plan = null;
    if ($("#aj-send")) $("#aj-send").disabled = true;
    showError("#aj-error", null);
    const host = $("#aj-plan");
    if (!host) return;
    if (!adjusting.close.size && !adjusting.add.length) { host.replaceChildren(h("p", { class: "hint", text: "Tick the legs to close and add new ones to see the position after it." })); return; }
    const seq = adjusting.seq;
    adjusting.timer = setTimeout(async () => {
      let p;
      try { p = await api(`/fno-algos/${adjusting.algo.id}/adjust/preview`, { method: "POST", body: adjustBody() }); }
      catch (err) { if (seq === adjusting.seq) { host.replaceChildren(); showError("#aj-error", err); } return; }
      if (seq !== adjusting.seq) return;                       // changed while the prices were read
      adjusting.plan = p;
      paintPlan(host, p);
      if (!adjusting.sending) $("#aj-send").disabled = false;
    }, 350);
  }

  function paintPlan(host, p) {
    const levels = (list, about) => (list == null ? "not worked out" : list.length ? (about ? "about " : "") + list.map((x) => x.toLocaleString("en-IN", { maximumFractionDigits: 0 })).join(" and ") : "none");
    const tile = (k, v, sub, cls) => h("div", { class: "tile" }, h("div", { class: "k", text: k }), h("div", { class: "v " + (cls || ""), text: v }), sub ? h("div", { class: "s", text: sub }) : null);
    const limit = (v, none) => (v == null ? none : fnoRupees(v));
    host.replaceChildren(h("h3", { text: "After the adjustment" }),
      h("div", { class: "tiles" },
        tile("Booked so far", fnoRupees(p.booked), `trade P&L ${fnoRupees(p.pnl)}, now ${fnoRupees(p.pnl_now)}`, tone(p.booked)),
        tile("Can still lose", p.room == null ? "No stoploss" : fnoRupees(p.room), p.level == null ? "set a maximum loss" : `closes at ${fnoRupees(p.level)} for the whole trade`),
        tile("Breakevens at expiry", levels(p.breakevens, p.estimate), `now ${levels(p.breakevens_now)}`),
        tile("Margin", rupees(p.margin), `now ${rupees(p.margin_now)} · ${p.margin_source}`),
        p.one_expiry ? tile("Most profit at expiry", limit(p.best, "No limit"), "with what is booked") : null,
        p.one_expiry ? tile("Most loss at expiry", limit(p.worst, "No limit"), "if no stoploss closed it first") : null),
      ...p.warnings.map((w) => h("p", { class: "hint warn", text: w })),
      h("h3", { text: "Orders, in this order" }),
      h("ol", { class: "aj-orders" }, p.orders.map((o) => h("li", {}, h("span", { class: o.side === "BUY" ? "pos" : "neg", text: o.side === "BUY" ? "Buy" : "Sell" }),
        ` ${o.quantity} ${o.symbol} at about ${rupees(o.price, 2)} (${o.opens ? "new leg" : "close"})`))));
  }

  async function sendAdjust() {
    const algo = adjusting.algo, body = adjustBody(), p = adjusting.plan;
    if (!p || adjusting.sending) return;
    if (algo.mode === "live") {
      const typed = window.prompt(`This sends ${p.orders.length} LIVE order step(s) for “${algo.name}”, one after another as each fills.\n\nType  ADJUST  to send.`);
      if (typed == null) return;
      body.phrase = typed;
    }
    const button = $("#aj-send");
    adjusting.sending = true;
    busy(button, true, "Sending…");
    try {
      await api(`/fno-algos/${algo.id}/adjust`, { method: "POST", body });
      $("#adjust-dialog").close();
    } catch (err) { showError("#aj-error", err); }
    adjusting.sending = false;
    busy(button, false);
    refreshFnoAlgos();
    if ($("#algo-dialog").open) loadAlgoDetail();
  }

  async function matchBroker(algo) {
    const legs = algo.book.gap.map((g) => `• ${g.symbol}: algo ${g.algo}, broker ${g.broker}`).join("\n");
    if (!window.confirm(`Update “${algo.name}” to what the broker holds?\n\n${legs}\n\nThe missing quantity is booked as closed at the broker's trade price. No order is sent.`)) return;
    showError("#fno-algo-error", null);
    try { await api(`/fno-algos/${algo.id}/match-broker`, { method: "POST", body: {} }); } catch (err) { showError("#fno-algo-error", err); window.alert(err.message); }
    refreshFnoAlgos();
    if ($("#algo-dialog").open) loadAlgoDetail();
  }

  function gapNote(a) {
    if (!a.book || !(a.book.gap || []).length) return null;
    return h("div", { class: "hint warn aj-gap" }, h("span", { text: `The broker does not hold ${a.book.gap.map((g) => g.symbol).join(", ")} as this algo does. Its P&L, stoploss and breakevens count legs that are not there. ` }),
      h("button", { type: "button", text: "Match with broker", onclick: () => matchBroker(a) }));
  }

  $("#aj-close").addEventListener("click", () => $("#adjust-dialog").close());
  $("#adjust-dialog").addEventListener("close", () => { clearTimeout(adjusting.timer); adjusting.seq += 1; });
  $("#ad-adjust").addEventListener("click", () => { if (detailView.data) openAdjust(detailView.data.algo); });

  // -- supervisor: holds algos, closes positions, kill switch; never opens a trade ------

  async function refreshSupervisor(fill = true) {
    let d;
    try { d = await api("/supervisor"); } catch (err) { showError("#sup-error", err); return; }
    showError("#sup-error", null);
    const form = $("#form-supervisor"), s = d.settings;
    if (fill) {
      form.supervisor_mode.value = s.mode; form.supervisor_loss_pct.value = s.loss_pct; form.supervisor_ai.checked = s.ai;
      form.supervisor_minutes.value = s.minutes; form.supervisor_max_actions.value = s.max_actions; form.supervisor_live.checked = s.live;
    }
    $("#sup-state").textContent = [d.reviewing ? "AI review running…" : null,
      s.ai && d.llm_problem ? `AI not ready: ${d.llm_problem}` : null,
      s.ai && d.next_review_ist ? `next AI review about ${d.next_review_ist}` : null,
      `AI actions today: ${d.actions_today} of ${s.max_actions}`].filter(Boolean).join(" · ");
    const last = d.reviews[0];
    $("#sup-reviews").replaceChildren(last ? h("p", { class: last.error ? "hint warn" : "hint",
      text: `Last AI review ${last.time_ist}${last.seconds != null ? ` (${last.seconds}s)` : ""}: ${last.error ? "failed: " + last.error : last.summary || "nothing to report"}` }) : h("p", { class: "hint", text: "No AI review yet." }));
    if (!d.log.length) { $("#sup-log").replaceChildren(h("p", { class: "hint", text: "Nothing yet. With the supervisor on, every step it takes or suggests shows here." })); return; }
    const by = { rule: "Rule", ai: "AI" };
    const what = { hold: "Hold new entries", exit: "Close position", kill_switch: "Kill switch on", suggest: "Suggestion" };
    $("#sup-log").replaceChildren(h("div", { class: "scroll" }, h("table", {},
      h("thead", {}, h("tr", {}, ["Time", "By", "Action", "Algo", "Why", "Result"].map((t) => h("th", { text: t })))),
      h("tbody", {}, d.log.slice(0, 100).map((e) => h("tr", {},
        h("td", { text: e.time_ist }), h("td", { text: by[e.source] || e.source }), h("td", { text: what[e.action] || e.action }),
        h("td", { text: e.algo || "–" }), h("td", { text: e.reason || "–" }),
        h("td", { class: e.applied ? "up" : "", text: e.note || (e.applied ? "Done." : "–") })))))));
  }

  $("#form-supervisor").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.target, button = form.querySelector("button[type=submit]");
    if (form.supervisor_live.checked && !state.supervisorLiveOk) {
      if (!window.confirm("Let the supervisor close positions and hold algos that trade with real money?")) { form.supervisor_live.checked = false; return; }
      state.supervisorLiveOk = true;
    }
    busy(button, true, "Saving…");
    try {
      await api("/settings", { method: "PUT", body: { supervisor_mode: form.supervisor_mode.value, supervisor_ai: form.supervisor_ai.checked,
        supervisor_loss_pct: Number(form.supervisor_loss_pct.value || 0), supervisor_minutes: Number(form.supervisor_minutes.value || 15),
        supervisor_max_actions: Number(form.supervisor_max_actions.value || 0), supervisor_live: form.supervisor_live.checked } });
      await refreshSupervisor();
    } catch (err) { showError("#sup-error", err); }
    busy(button, false);
  });
  $("#sup-check").addEventListener("click", async (e) => {
    busy(e.target, true, "…");
    try { await api("/supervisor/check", { method: "POST", body: {} }); } catch (err) { showError("#sup-error", err); }
    busy(e.target, false); await refreshSupervisor(false); refreshAlgos();
  });
  $("#sup-review").addEventListener("click", async (e) => {
    busy(e.target, true, "Asking…");
    try {
      const r = await api("/supervisor/review", { method: "POST", body: {} });
      if (r.message) $("#sup-state").textContent = r.message;
      for (let i = 0; i < 40; i += 1) {                       // the answer usually takes a few seconds
        await new Promise((ok) => setTimeout(ok, 3000));
        const d = await api("/supervisor");
        if (!d.reviewing) break;
      }
    } catch (err) { showError("#sup-error", err); }
    busy(e.target, false); await refreshSupervisor(false);
  });
  $("#sup-refresh").addEventListener("click", () => refreshSupervisor(false));

  // -- markets: sector cards -----------------------------------------------------------

  const board = { cards: [], filter: "all", sort: "change_1d", open: null, chart: null, detail: null };
  const TREND = { Uptrend: ["up", "▲"], Downtrend: ["down", "▼"], Sideways: ["", "◆"] };

  function trendBadge(trend) {
    const [cls, mark] = TREND[trend] || ["", "…"];
    return h("span", { class: "trend " + cls }, mark + " " + trend);
  }

  const signed = (v) => h("b", { class: tone(v), text: v == null ? "–" : pct(v) });

  function renderBoard() {
    const loaded = board.cards.filter((c) => c.candles && c.candles.length > 1);
    const up = loaded.filter((c) => c.trend === "Uptrend").length, down = loaded.filter((c) => c.trend === "Downtrend").length;
    const best = loaded.slice().sort((a, b) => b.change_1d - a.change_1d);
    const tile = (k, v, sub, cls) => h("div", { class: "tile" }, h("div", { class: "k", text: k }), h("div", { class: "v " + (cls || ""), text: v }), h("div", { class: "s", text: sub }));
    $("#sector-summary").replaceChildren(...(loaded.length ? [
      tile("Sectors in uptrend", `${up} of ${loaded.length}`, `${down} in downtrend`),
      tile("Advancing today", String(loaded.filter((c) => c.change_1d > 0).length), `${loaded.filter((c) => c.change_1d < 0).length} declining`),
      tile("Strongest today", pct(best[0].change_1d), best[0].name, tone(best[0].change_1d)),
      tile("Weakest today", pct(best[best.length - 1].change_1d), best[best.length - 1].name, tone(best[best.length - 1].change_1d)),
    ] : []));
    let list = board.cards.filter((c) => board.filter === "all" || c.trend === board.filter);
    list = list.slice().sort((a, b) => (board.sort === "name" ? a.name.localeCompare(b.name) : (b[board.sort] ?? -1e9) - (a[board.sort] ?? -1e9)));
    $("#sector-cards").replaceChildren(...(list.length ? list.map((c) => {
      const ready = c.candles && c.candles.length > 1;
      return h("button", { type: "button", class: "card", onclick: () => openSector(c.id), "aria-label": `${c.name}: ${c.trend}` },
        h("div", { class: "name" }, h("span", { text: c.name }), trendBadge(c.trend)),
        ready ? h("div", { class: "move" }, signed(c.change_1d), h("span", { text: "today · index " + c.value.toFixed(1) })) : h("div", { class: "meta", text: "Loading prices…" }),
        miniCandles(c.candles),
        ready ? h("div", { class: "foot" }, h("span", {}, "1 week", signed(c.change_1w)), h("span", {}, "1 month", signed(c.change_1m)), h("span", {}, "3 months", signed(c.change_3m))) : null,
        h("div", { class: "meta", text: `${c.priced} of ${c.stocks} stocks priced` + (c.breadth != null ? ` · ${c.breadth}% above their 50-day average` : "") }));
    }) : [h("p", { class: "hint", text: "No sector matches this filter." })]));
  }

  async function refreshSectors() {
    let data;
    try { data = await api("/sectors"); } catch (err) { showError("#sector-error", err); return; }
    showError("#sector-error", null);
    board.cards = data.sectors; board.trendText = data.trend_text;
    const progress = $("#sector-progress");
    progress.hidden = !data.progress.running;
    progress.textContent = `Loading price history: ${data.progress.done} of ${data.progress.total} stocks. Cards fill in as it goes; the first load takes several minutes.`;
    $("#sector-updated").textContent = `${data.sectors.length} sectors · ${data.updated_ist ? `prices as of ${data.updated_ist} IST (${data.live_source})` : "last closing prices"} · ${data.session_open ? "refreshing automatically" : "market closed"}`;
    if (board.open) { if (!board.editing) loadSector(board.open, false); } else renderBoard();
  }

  function openSector(id) {
    board.open = id; board.editing = false;
    $("#sector-board").hidden = true; $("#sector-detail").hidden = false;
    window.scrollTo({ top: 0 });
    loadSector(id, true);
  }

  function closeSector() {
    board.open = null; board.detail = null;
    if (board.chart) { board.chart.remove(); board.chart = null; }
    $("#sector-detail").hidden = true; $("#sector-board").hidden = false;
    refreshSectors();
  }

  async function loadSector(id, redraw) {
    let d;
    try { d = await api("/sectors/" + encodeURIComponent(id)); } catch (err) { showError("#sector-detail-error", err); return; }
    board.detail = d;
    $("#sector-title").textContent = d.name;
    $("#sector-trend").replaceWith(Object.assign(trendBadge(d.trend), { id: "sector-trend" }));
    $("#sector-detail-updated").textContent = d.updated_ist ? `Prices as of ${d.updated_ist} IST (${d.live_source})` : "Last closing prices";
    const tile = (k, v) => h("div", { class: "tile" }, h("div", { class: "k", text: k }), h("div", { class: "v " + tone(v), text: v == null ? "–" : pct(v) }));
    $("#sector-tiles").replaceChildren(tile("Today", d.change_1d), tile("1 week", d.change_1w), tile("1 month", d.change_1m), tile("3 months", d.change_3m), tile("1 year", d.change_1y));
    if (redraw || !board.chart) {
      if (board.chart) board.chart.remove();
      board.chart = LightweightCharts.createChart($("#sector-chart"), { ...chartOptions(360), timeScale: { borderColor: cssVar("--line"), timeVisible: false } });
      board.series = candleSeries(board.chart);
      board.series.createPriceLine({ price: 100, color: cssVar("--muted"), lineWidth: 1, lineStyle: LightweightCharts.LineStyle.Dotted, title: "start" });
      board.series.setData(d.candles); board.chart.timeScale().fitContent();
    } else board.series.setData(d.candles);
    renderSectorStocks(d);
  }

  function renderSectorStocks(d) {
    const cell = (v, cls) => h("td", { class: "num " + (cls || ""), text: v });
    const move = (v) => cell(v == null ? "–" : pct(v), tone(v));
    $("#sector-stocks").replaceChildren(h("table", {},
      h("thead", {}, h("tr", {}, ["Stock", "Price ₹", "Today", "1 month", "3 months", "1 year", "52-week range ₹", "Mkt cap", "P/E", "ROE %", "Trend", "Contribution", "Weight", "Share", ""]
        .map((t, i) => h("th", { class: i > 0 && i < 14 && i !== 10 ? "num" : null, text: t, title: t === "Contribution" ? "Points this stock adds to the sector's move today" : null })))),
      h("tbody", {}, d.stocks.map((r) => {
        const name = r.symbol.replace(/\.(NS|BO)$/, "");
        const weight = h("input", { type: "number", min: 0, max: 1000, step: "any", value: r.weight, "data-symbol": r.symbol, "aria-label": `Weight of ${name}` });
        weight.addEventListener("input", () => { board.editing = true; });
        return h("tr", {},
          h("td", {}, h("button", { type: "button", class: "linkish", text: name, title: "Details, chart and fundamentals", onclick: () => openStock(r.symbol) })),
          ...(r.priced ? [cell(inr2.format(r.price)), move(r.change_1d), move(r.change_1m), move(r.change_3m), move(r.change_1y),
            cell(`${inr2.format(r.low_52w)} – ${inr2.format(r.high_52w)}`), cell(crore(r.market_cap)), cell(num(r.pe, 1)), cell(num(r.roe, 1)), h("td", {}, trendBadge(r.trend)),
            cell(r.contribution_1d == null ? "–" : (r.contribution_1d > 0 ? "+" : "") + r.contribution_1d.toFixed(2) + " pts", tone(r.contribution_1d))]
            : [h("td", { colspan: 11, class: "hint", text: r.note || "Price history is still loading." })]),
          h("td", { class: "num" }, weight), cell(r.priced ? r.weight_pct.toFixed(1) + "%" : "–"),
          h("td", {}, h("button", { type: "button", text: "Remove", onclick: () => saveSector((stocks) => { delete stocks[r.symbol]; }) })));
      }))));
  }

  function currentWeights() {
    const stocks = {};
    $$("#sector-stocks input[data-symbol]").forEach((input) => { stocks[input.dataset.symbol] = Number(input.value || 0); });
    return stocks;
  }

  async function saveSector(change, name) {
    showError("#sector-detail-error", null);
    const stocks = currentWeights();
    if (change) change(stocks);
    try {
      board.detail = await api("/sectors/" + encodeURIComponent(board.open), { method: "PUT", body: { name: name || board.detail.name, stocks } });
      board.editing = false;
      await loadSector(board.open, true);
    } catch (err) { showError("#sector-detail-error", err); }
  }

  function startSectors() {
    $$("#sector-filter button").forEach((b) => b.addEventListener("click", () => {
      board.filter = b.dataset.filter;
      $$("#sector-filter button").forEach((x) => x.setAttribute("aria-pressed", String(x === b))); renderBoard();
    }));
    $("#sector-sort").addEventListener("change", (event) => { board.sort = event.target.value; renderBoard(); });
    $("#sector-back").addEventListener("click", closeSector);
    $("#sector-save").addEventListener("click", () => saveSector());
    $("#sector-equal").addEventListener("click", () => saveSector((stocks) => { Object.keys(stocks).forEach((k) => { stocks[k] = 1; }); }));
    $("#form-sector-add").addEventListener("submit", (event) => {
      event.preventDefault();
      const input = event.target.symbols, added = input.value.split(/[\s,]+/).filter(Boolean);
      if (!added.length) return;
      saveSector((stocks) => { added.forEach((sym) => { stocks[sym] = 1; }); }).then(() => { input.value = ""; });
    });
    $("#sector-rename").addEventListener("click", () => {
      const name = window.prompt("New name for this sector:", board.detail.name);
      if (name) saveSector(null, name);
    });
    $("#sector-delete").addEventListener("click", async () => {
      if (!window.confirm(`Delete the sector “${board.detail.name}”? Its stocks and weights are removed from the board.`)) return;
      try { await api("/sectors/" + encodeURIComponent(board.open), { method: "DELETE" }); closeSector(); } catch (err) { showError("#sector-detail-error", err); }
    });
    $("#sector-new").addEventListener("click", async () => {
      const name = window.prompt("Name of the new sector (for example: Drones):");
      if (!name) return;
      const stocks = window.prompt(`NSE symbols for “${name}”, separated by spaces:`);
      if (!stocks) return;
      try { const made = await api("/sectors", { method: "POST", body: { name, stocks } }); await refreshSectors(); openSector(made.id); }
      catch (err) { showError("#sector-error", err); }
    });
    new MutationObserver(() => { if (board.open) loadSector(board.open, true); })
      .observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    refreshSectors();
    setInterval(() => { if (!$("#tab-markets").hidden && !document.hidden) refreshSectors(); }, 30000);
  }

  $("#llm-test").addEventListener("click", async (event) => {
    const out = $("#llm-test-out"); busy(event.target, true, "Testing…");
    try {
      const r = await api("/llm/test", { method: "POST" });
      if (r.error) out.replaceChildren(h("div", { class: "error", text: r.error }));
      else out.replaceChildren(h("p", { class: "hint", text: `Service: ${r.endpoint}` }), ...["quick", "deep"].map((tier) => {
        const t = r[tier];
        return h("div", { class: t.ok ? "okbox" : "error", text: t.ok ? `${tier} model “${t.model}” answered: ${t.reply}` : `${tier} model “${t.model}” failed.\n${t.hint}\n${t.error}` });
      }));
    } catch (err) { out.replaceChildren(h("div", { class: "error", text: err.message })); }
    busy(event.target, false);
  });


  // -- P&L and alerts ------------------------------------------------------------------------

  const pnlView = { chart: null, series: null };

  async function refreshFunds() {
    const mode = state.mode;
    let f;
    try { f = await api("/funds?mode=" + mode); }
    catch (err) { showError("#funds-error", err); return; }
    if (mode !== state.mode) return;                        // switched Paper / Live while this was loading
    showError("#funds-error", null);
    const tile = (k, v, sub, cls) => h("div", { class: "tile" }, h("div", { class: "k", text: k }), h("div", { class: "v " + (cls || ""), text: v }), sub ? h("div", { class: "s", text: sub }) : null);
    const cash = (v) => (v == null ? "–" : rupees(v, 2));
    const signed = (v) => (v == null ? "–" : (v > 0 ? "+" : v < 0 ? "−" : "") + "\u2060₹" + inr2.format(Math.abs(v)));   // word joiner: the sign stays with the number
    const tiles = [], note = [];
    if (mode === "paper") {
      $("#funds-title").textContent = "Paper account funds";
      $("#funds-source").textContent = "practice money";
      const share = f.capital ? (f.change / f.capital) * 100 : 0;
      const shareText = Math.abs(share) < 0.005 ? "0.00%" : `${share > 0 ? "+" : "−"}${Math.abs(share).toFixed(2)}%`;
      tiles.push(h("div", { class: "tiles" },
        tile("Starting capital", rupees(f.capital), "set in Settings, or on reset"),
        tile("Cash available", cash(f.cash), "free to buy with"),
        tile("Invested", cash(f.invested), `${f.positions} ${f.positions === 1 ? "position" : "positions"}, at buy price`),
        tile("Account value", cash(f.value), "cash + what you hold, at current price"),
        tile("Change since start", signed(f.change), `${shareText} of starting capital`, tone(f.change))));
      if (f.unpriced.length) note.push(`No current price for ${f.unpriced.join(", ")}: valued at buy price.`);
      note.push("Reset the paper account on the Trade tab.");
    } else {
      $("#funds-title").textContent = "Live account funds";
      const broker = state.app.kite.broker_label || "your broker";
      $("#funds-source").textContent = `real money, from ${broker}`;
      if (!f.connected) note.push(`${broker} is not connected. Connect it in Settings to see your funds here.`);
      else if (f.needs_login) note.push(`${broker} needs a login. Log in on the Trade tab; sessions expire every day.`);
      else if (f.error) showError("#funds-error", new Error(f.error));
      for (const s of f.segments) {
        tiles.push(h("h3", { text: s.segment === "commodity" ? "Commodity (MCX)" : "Equity and F&O" }), h("div", { class: "tiles" },
          tile("Available to trade", cash(s.net), "after margin in use"),
          tile("Used margin", cash(s.used), "blocked by open orders and positions"),
          tile("Cash", cash(s.cash), s.opening_balance == null ? null
            : `opening balance ${cash(s.opening_balance)}${s.added_today ? `, added today ${cash(s.added_today)}` : ""}`),
          s.collateral ? tile("Collateral", cash(s.collateral), "margin from pledged holdings") : null));
      }
      if (f.connected && !f.needs_login && !f.error && !f.segments.length) note.push(`${broker} returned no funds for this account.`);
    }
    $("#funds-tiles").replaceChildren(...tiles);
    $("#funds-note").textContent = note.join(" ");
  }

  // The P&L screen is two pages. Page 1 (P&L): the totals, account funds, what is still held, closed trades and your
  // results. Page 2 (Journal & alerts): the trade journal, P&L by algo, the P&L chart, downloads, statistics, the tax
  // statement and alerts. Each page asks only for what it shows, and a part is drawn again only when its data changed.
  const pnlTile = (k, v, sub, cls) => h("div", { class: "tile" }, h("div", { class: "k", text: k }), h("div", { class: "v " + (cls || ""), text: v }), sub ? h("div", { class: "s", text: sub }) : null);
  const pnlMoney = (v) => (v == null ? "–" : (v > 0 ? "+" : v < 0 ? "−" : "") + "₹" + inr.format(Math.abs(v)));
  const pnlPlural = (n, one) => `${n} ${one}${n === 1 ? "" : "s"}`;
  const pnlAbout = () => `${state.mode === "live" ? "LIVE account (real money)" : "Paper account (practice money)"} · switch with Paper / Live at the top`;
  const drawn = {};            // part -> the data it was last drawn from, so an unchanged part is not built again
  function changed(part, data) {
    const text = JSON.stringify(data);
    if (drawn[part] === text) return false;
    drawn[part] = text; return true;
  }
  // Long tables show their newest rows first and the rest on request: hundreds of rows make a phone slow.
  const SHOW_ROWS = 100;
  const showAll = {};
  function longTable(part, columns, rows, empty) {
    if (showAll[part] || rows.length <= SHOW_ROWS) return table(columns, rows, empty);
    return h("div", {}, table(columns, rows.slice(0, SHOW_ROWS), empty),
      h("button", { type: "button", text: `Show all ${rows.length}`, onclick: (event) => { showAll[part] = true; event.target.parentElement.replaceWith(table(columns, rows, empty)); } }));
  }

  async function refreshPnl() {
    const mode = state.mode;
    refreshFunds(); refreshResults();
    let r;
    try { r = await api("/pnl?mode=" + mode); }
    catch (err) { showError("#pnl-error", err); return; }
    if (mode !== state.mode) return;
    showError("#pnl-error", null);
    $("#pnl-about").textContent = pnlAbout();
    const plain = (v) => "₹" + inr.format(Math.abs(v || 0));
    const word = (v) => (v > 0 ? "profit" : v < 0 ? "loss" : "profit/loss");
    const total = r.realized + r.unrealized;
    $("#pnl-sentence").textContent = !r.trades && !r.open.length
      ? "Nothing traded on this account yet. Profit and loss shows here once an order fills."
      : `Booked ${word(r.realized)} of ${plain(r.realized)} on ${pnlPlural(r.trades, "closed trade")}`
        + (r.open.length ? `; ${pnlPlural(r.open.length, "position")} still held, ${r.unrealized >= 0 ? "up" : "down"} ${plain(r.unrealized)} at current prices.` : ".")
        + (r.today_total ? ` Today: ${pnlMoney(r.today_total)}.` : "");
    const used = r.loss_limit && r.today_total < 0 ? `${Math.min(100, Math.round((-r.today_total / r.loss_limit) * 100))}% of your daily loss limit used` : null;
    $("#pnl-tiles").replaceChildren(
      pnlTile("Total profit/loss", pnlMoney(total), "booked + still holding", tone(total)),
      pnlTile("Booked (closed trades)", pnlMoney(r.realized), `${pnlPlural(r.trades, "trade")}, after charges`, tone(r.realized)),
      pnlTile("Still holding", pnlMoney(r.unrealized), `${pnlPlural(r.open.length, "position")}, at current price`, tone(r.unrealized)),
      pnlTile("Today", pnlMoney(r.today_total), used || `booked ${pnlMoney(r.today_realized)}, holding ${pnlMoney(r.today_unrealized)}`, tone(r.today_total)));
    if (changed("open", [mode, r.open])) $("#pnl-open").replaceChildren(table([
      { label: "Stock / contract", get: (x) => x.symbol }, { label: "From", get: (x) => sourceLabel(x.source) },
      { label: "Bought / Sold", get: (x) => (x.quantity < 0 ? "Sold" : "Bought") }, { label: "Qty", num: true, get: (x) => Math.abs(x.quantity) },
      { label: "Entry price ₹", num: true, get: (x) => inr2.format(x.average) }, { label: "Current price ₹", num: true, get: (x) => (x.last ? inr2.format(x.last) : "–") },
      { label: "Profit/Loss", num: true, get: (x) => pnlMoney(x.unrealized), tone: (x) => tone(x.unrealized) }], r.open, "Nothing held."));
    if (changed("closed", [mode, r.closed])) $("#pnl-closed").replaceChildren(longTable("closed", [
      { label: "Closed on (IST)", get: (x) => x.time_ist }, { label: "Stock / contract", get: (x) => x.symbol }, { label: "From", get: (x) => sourceLabel(x.source) },
      { label: "Qty", num: true, get: (x) => x.quantity }, { label: "Buy price ₹", num: true, get: (x) => inr2.format(x.buy_price) },
      { label: "Sell price ₹", num: true, get: (x) => inr2.format(x.sell_price) },
      { label: "STT ₹", num: true, get: (x) => (x.stt == null ? "–" : inr2.format(x.stt)) },
      { label: "GST ₹", num: true, get: (x) => (x.gst == null ? "–" : inr2.format(x.gst)) },
      { label: "Total charges ₹", num: true, get: (x) => (x.charges == null ? "–" : h("span", { title: chargeParts(x), text: inr2.format(x.charges) })) },
      { label: "Profit/Loss", num: true, get: (x) => pnlMoney(x.pnl), tone: (x) => tone(x.pnl) },
      { label: "Return", num: true, get: (x) => pct(x.return_pct), tone: (x) => tone(x.pnl) }], r.closed, "No closed trades yet."));
  }

  async function refreshPnlMore() {
    const mode = state.mode;
    $("#pnlmore-about").textContent = pnlAbout();
    refreshJournalPanel(); refreshPriceAlerts();
    if ($("#tax-panel").open) refreshTax();
    let r, feed;
    try { [r, feed] = await Promise.all([api("/pnl?mode=" + mode), api("/alerts")]); }
    catch (err) { showError("#pnlmore-error", err); return; }
    if (mode !== state.mode) return;
    showError("#pnlmore-error", null);
    $("#pnl-stats").replaceChildren(
      pnlTile("Win rate", r.win_rate == null ? "–" : r.win_rate + "%", "closed trades in profit"),
      pnlTile("Best day", pnlMoney(r.best_day), null, tone(r.best_day)), pnlTile("Worst day", pnlMoney(r.worst_day), null, tone(r.worst_day)),
      pnlTile("Largest fall", pnlMoney(r.max_drawdown), "from a peak (max drawdown)", tone(r.max_drawdown)),
      pnlTile("Charges paid", "₹" + inr.format(r.charges), "brokerage, STT, stamp duty, GST"),
      pnlTile("Daily loss limit", r.loss_limit ? "₹" + inr.format(r.loss_limit) : "Not set", r.loss_limit ? "the kill switch turns on at this loss" : "set one in Settings"));
    const host = $("#pnl-chart");
    $("#pnl-empty").hidden = r.curve.length > 0; host.hidden = r.curve.length === 0;
    // The chart is built once and given new data; it is built again only when the colours (light/dark) changed.
    const look = cssVar("--surface") + cssVar("--good");
    if (pnlView.chart && pnlView.look !== look) { pnlView.chart.remove(); pnlView.chart = null; drawn.curve = null; }
    if (r.curve.length && !pnlView.chart) {
      pnlView.look = look;
      pnlView.chart = LightweightCharts.createChart(host, { ...chartOptions(280), timeScale: { borderColor: cssVar("--line"), timeVisible: false },
        localization: { priceFormatter: (v) => "₹" + inr.format(v) } });
      pnlView.series = pnlView.chart.addBaselineSeries({ baseValue: { type: "price", price: 0 }, lineWidth: 2,
        topLineColor: cssVar("--good"), topFillColor1: cssVar("--good") + "44", topFillColor2: cssVar("--good") + "05",
        bottomLineColor: cssVar("--bad"), bottomFillColor1: cssVar("--bad") + "05", bottomFillColor2: cssVar("--bad") + "44" });
    }
    if (changed("calendar", [mode, r.curve])) { if (calendarView.mode !== mode) { calendarView.mode = mode; calendarView.month = null; calendarView.pick = null; } renderCalendar(r.curve); renderCalendarDay(); }
    if (pnlView.chart && changed("curve", [mode, r.curve])) {
      pnlView.series.setData(r.curve.map((p) => ({ time: p.time, value: p.value })));
      pnlView.chart.timeScale().fitContent();
    }
    if (changed("sources", [mode, r.sources])) $("#pnl-sources").replaceChildren(table([
      { label: "Algo / source", get: (x) => sourceLabel(x.source) }, { label: "Booked", num: true, get: (x) => pnlMoney(x.realized), tone: (x) => tone(x.realized) },
      { label: "Still holding", num: true, get: (x) => (x.open ? pnlMoney(x.unrealized) : "–"), tone: (x) => tone(x.unrealized) },
      { label: "Total", num: true, get: (x) => pnlMoney(x.realized + x.unrealized), tone: (x) => tone(x.realized + x.unrealized) },
      { label: "Closed trades", num: true, get: (x) => x.trades }, { label: "Win rate", num: true, get: (x) => (x.win_rate == null ? "–" : x.win_rate + "%") }],
      r.sources, "No fills recorded on this account yet."));
    const s = state.app.settings, on = s.alerts_enabled && s.api_keys.TELEGRAM_BOT_TOKEN && s.telegram_chat_id;
    $("#alerts-state").textContent = feed.last_error ? `Telegram delivery failed: ${feed.last_error}` : on ? "Also sent to Telegram" : "Shown here only. Set up Telegram in Settings to get these on your phone.";
    if (changed("alerts", feed.alerts)) $("#alerts-list").replaceChildren(...(feed.alerts.length ? feed.alerts.map((a) => h("div", { class: "alert-row" },
      h("time", { text: a.time_ist }), h("div", {}, h("span", { class: "dot " + a.level }), h("strong", { text: a.title }), a.body ? h("div", { class: "b", text: a.body }) : null)))
      : [h("p", { class: "hint", text: "No alerts yet." })]));
  }
  setInterval(() => {
    if (document.hidden) return;
    if (!$("#tab-pnl").hidden) refreshPnl();
    if (!$("#tab-pnlmore").hidden) refreshPnlMore();
  }, 30000);
  // The tax statement is worked out from every fill: only when its panel is opened, not on each refresh.
  $("#tax-panel").addEventListener("toggle", () => { if ($("#tax-panel").open) refreshTax(); });

  $$("[data-export]").forEach((button) => button.addEventListener("click", async () => {
    const kind = button.dataset.export, mode = state.mode;
    showError("#export-error", null); busy(button, true, "Downloading…");
    const ext = $("#export-csv").checked ? "csv" : "xlsx";
    try { await download(`/export/${kind}.${ext}?mode=${mode}`, `${kind}-${mode}.${ext}`); }
    catch (err) { showError("#export-error", err); }
    busy(button, false);
  }));

  $("#alerts-test").addEventListener("click", async (event) => {
    const out = $("#alerts-test-out"); busy(event.target, true, "Sending…");
    try { const r = await api("/alerts/test", { method: "POST" }); out.replaceChildren(h("div", { class: r.ok ? "okbox" : "error", text: r.ok ? "Sent. Check Telegram." : r.error })); }
    catch (err) { out.replaceChildren(h("div", { class: "error", text: err.message })); }
    busy(event.target, false);
  });

  async function loadReminderStatus() {
    let r;
    try { r = await api("/kite/reminder"); } catch (err) { return; }
    const last = r.last_day ? `Last: ${r.last_day}, ${r.last_outcome}.` : "";
    const missing = !r.telegram ? "Needs the bot token and chat id above. " : !r.link ? "Open the desk once from its usual address so the message can carry a login link. " : "";
    const nse = r.nse_holidays ? ` NSE's holiday list is loaded (${r.nse_holidays} days).` : " NSE's holiday list could not be loaded, so only your own list is used: add this and next year\'s holidays in Settings → Holidays, or exit days and expiry counts will miss them.";
    $("#kr-status").textContent = r.enabled ? (missing + last + nse).trim() : "Off.";
  }

  // -- Telegram control: close positions, presets, P&L alerts and the day summary from the bot chat --------------
  const TGC_INDICES = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX"];
  const TGC_UNITS = [["premium", "premium points"], ["points", "index points"], ["rupees", "₹ on the trade"]];
  let tgcHasPin = false;

  function tgcPresetRow(p = {}) {
    const select = (cls, options, value) => h("select", { class: cls }, ...options.map(([v, t]) => {
      const o = h("option", { value: v, text: t }); if (String(v) === String(value)) o.selected = true; return o; }));
    const num = (cls, value, attrs = {}) => h("input", { class: cls, type: "number", value: value ?? "", ...attrs });
    const row = h("div", { class: "row tgc-preset", "data-id": p.id || "" },
      h("label", {}, "Name ", h("input", { class: "p-name", value: p.name || "", maxlength: "40", placeholder: "Nifty ATM CE" })),
      h("label", {}, "Index ", select("p-und", TGC_INDICES.map((n) => [n, n]), p.underlying || "NIFTY")),
      h("label", {}, "Option ", select("p-kind", [["ce", "CE"], ["pe", "PE"]], p.kind || "ce")),
      h("label", {}, "Strikes from ATM ", num("p-off", p.offset ?? 0, { min: "-10", max: "10", step: "1" })),
      h("label", {}, "Expiry ", select("p-exp", [["nearest", "Nearest"], ["next", "Next"]], p.expiry || "nearest")),
      h("label", {}, "Lots ", num("p-lots", p.lots ?? 1, { min: "1", max: "50", step: "1" })),
      h("label", {}, "Stoploss ", num("p-stop", p.stop?.value, { min: "0", step: "0.5" }), select("p-stop-unit", TGC_UNITS, p.stop?.unit || "premium")),
      h("label", {}, "Target ", num("p-target", p.target?.value, { min: "0", step: "0.5", placeholder: "none" }), select("p-target-unit", TGC_UNITS, p.target?.unit || "premium")));
    const drop = h("button", { type: "button", text: "Delete" });
    drop.addEventListener("click", () => row.parentNode.removeChild(row));
    row.append(drop);
    return row;
  }

  async function loadTgControl() {
    let c;
    try { c = await api("/telegram/control"); } catch (err) { $("#tgc-status").textContent = err.message; return; }
    tgcHasPin = c.has_pin;
    $("#tgc-enabled").checked = c.enabled; $("#tgc-mode").value = c.mode;
    $("#tgc-unlock").value = c.unlock_minutes; $("#tgc-pin").value = ""; $("#tgc-pin-clear").checked = false;
    $("#tgc-pin-clear").closest("label").hidden = !c.has_pin;
    $("#tgc-pin").placeholder = c.has_pin ? "set (type to change)" : "4 to 8 digits";
    $("#tgc-profit").value = c.alert_profit || ""; $("#tgc-loss").value = c.alert_loss || "";
    $("#tgc-summary").checked = c.summary; $("#tgc-summary-time").value = c.summary_time; $("#tgc-weekly").checked = c.weekly !== false;
    $("#tgc-presets").replaceChildren(...c.presets.map(tgcPresetRow));
    const st = c.status || {};
    $("#tgc-status").textContent = !c.token_ok ? "Save the bot token above first." :
      !c.chat_ok ? "Link your Telegram above first (a private chat with the bot)." :
      !c.enabled ? "Off." : st.error ? "Not working: " + st.error :
      st.running ? `Reading the bot chat.${st.last_message ? " Last message " + st.last_message + "." : ""}` : "Starting… (open Settings again in a few seconds)";
  }

  function tgcCollect() {
    const body = {
      enabled: $("#tgc-enabled").checked, mode: $("#tgc-mode").value,
      unlock_minutes: Number($("#tgc-unlock").value || 15),
      alert_profit: Number($("#tgc-profit").value || 0), alert_loss: Number($("#tgc-loss").value || 0),
      summary: $("#tgc-summary").checked, summary_time: $("#tgc-summary-time").value, weekly: $("#tgc-weekly").checked,
      presets: $$(".tgc-preset", $("#tgc-presets")).map((row) => {
        const v = (cls) => $(cls, row).value;
        const level = (cls) => Number(v(cls)) > 0 ? { unit: v(cls + "-unit"), value: Number(v(cls)) } : null;
        const out = { name: v(".p-name"), underlying: v(".p-und"), kind: v(".p-kind"), offset: Number(v(".p-off")),
          expiry: v(".p-exp"), lots: Number(v(".p-lots")), stop: level(".p-stop"), target: level(".p-target") };
        if (row.dataset.id) out.id = row.dataset.id;
        return out;
      }),
    };
    if ($("#tgc-pin-clear").checked) body.pin = "";
    else if ($("#tgc-pin").value) body.pin = $("#tgc-pin").value.trim();
    return body;
  }

  $("#tgc-panel").addEventListener("keydown", (event) => { if (event.key === "Enter") event.preventDefault(); });
  $("#tgc-add").addEventListener("click", () => {
    if ($$(".tgc-preset").length >= 10) return;
    $("#tgc-presets").append(tgcPresetRow({ stop: { unit: "premium", value: 20 } }));
  });
  $("#tgc-save").addEventListener("click", async (event) => {
    const out = $("#tgc-out"), body = tgcCollect();
    const pinAfter = body.pin === undefined ? tgcHasPin : Boolean(body.pin);
    if (body.enabled && body.mode === "live" && !pinAfter
        && !window.confirm("Live account without a PIN: anyone with your unlocked phone could close positions or buy presets. Save anyway?")) return;
    busy(event.target, true, "Saving…");
    try { await api("/telegram/control", { method: "PUT", body }); await loadTgControl(); out.replaceChildren(h("div", { class: "okbox", text: "Saved." })); }
    catch (err) { out.replaceChildren(h("div", { class: "error", text: err.message })); }
    busy(event.target, false);
  });
  $("#tgc-hello").addEventListener("click", async (event) => {
    const out = $("#tgc-out"); busy(event.target, true, "Sending…");
    try { const r = await api("/telegram/control/hello", { method: "POST" }); out.replaceChildren(h("div", { class: r.ok ? "okbox" : "error", text: r.ok ? "Sent. The buttons are under the chat box in Telegram." : r.error })); }
    catch (err) { out.replaceChildren(h("div", { class: "error", text: err.message })); }
    busy(event.target, false);
  });

  $("#tg-link").addEventListener("click", async (event) => {
    const out = $("#tg-link-out"), button = event.target;
    if (!state.app.settings.api_keys.TELEGRAM_BOT_TOKEN) { out.replaceChildren(h("div", { class: "error", text: "Paste the bot token first." })); return; }
    busy(button, true, "Opening…");
    try {
      const r = await api("/telegram/link", { method: "POST" });
      window.open(r.url, "_blank", "noopener");
      out.replaceChildren(h("div", { class: "warnbox" }, h("p", {}, "In Telegram, press ", h("strong", { text: "Start" }), ` in the chat with ${r.bot}. Didn't open? `,
        h("a", { href: r.url, target: "_blank", rel: "noopener noreferrer", text: "Open the bot" }), ". Waiting…")));
      const until = Date.now() + 5 * 60 * 1000;
      while (Date.now() < until) {
        await new Promise((done) => setTimeout(done, 3000));
        const found = await api("/telegram/link/check", { method: "POST" });
        if (found.linked) {
          await loadState(); fillSettings();
          out.replaceChildren(h("div", { class: "okbox", text: `Linked${found.name ? " to " + found.name : ""}. A confirmation was sent to that chat.` }));
          busy(button, false); return;
        }
      }
      out.replaceChildren(h("div", { class: "error", text: "No Start seen in 5 minutes. Press Link my Telegram again." }));
    } catch (err) { out.replaceChildren(h("div", { class: "error", text: err.message })); }
    busy(button, false);
  });

  $("#holidays-fixed").addEventListener("click", () => {
    const box = $("#form-settings").holidays, year = Number(state.app.today.slice(0, 4));
    const fixed = [year, year + 1].flatMap((y) => [`${y}-01-26`, `${y}-05-01`, `${y}-08-15`, `${y}-10-02`, `${y}-12-25`]);
    const all = new Set(box.value.split(/[\s,;]+/).filter(Boolean).concat(fixed));
    box.value = [...all].sort().join("\n");
    $("#holidays-note").textContent = "Added Republic Day, Maharashtra Day, Independence Day, Gandhi Jayanti and Christmas. The festival holidays change every year: add them from NSE's list.";
    box.dispatchEvent(new Event("change", { bubbles: true }));
  });

  // -- two-factor sign-in ---------------------------------------------------------------------

  async function startPasskeys() {
    let r;
    try { r = await api("/passkeys"); } catch (err) { return; }
    if (!r.available) return;
    $("#passkey-panel").hidden = false;
    renderPasskeys(r.passkeys);
  }
  function renderPasskeys(list) {
    const box = $("#passkeys"), fail = h("div", {});
    const run = async (fn) => { fail.replaceChildren(); try { await fn(); } catch (err) { fail.replaceChildren(h("div", { class: "error", text: Passkey.cancelled(err) ? "Cancelled." : err.message })); } };
    const rows = list.length ? table([{ label: "Name", get: (k) => k.name }, { label: "Added", get: (k) => k.created }, { label: "Last used", get: (k) => k.last_used || "never" },
      { label: "Domain", get: (k) => k.rp_id },
      { label: "", get: (k) => h("button", { type: "button", text: "Remove", onclick: () => run(async () => {
        if (!confirm(`Remove the passkey "${k.name}"? It will no longer sign in.`)) return;
        renderPasskeys((await api(`/passkeys/${encodeURIComponent(k.id)}`, { method: "DELETE" })).passkeys); }) }) }], list, "")
      : h("p", { class: "hint", text: "No passkeys yet." });
    if (!Passkey.supported()) { box.replaceChildren(rows, h("p", { class: "hint", text: "This browser cannot create passkeys here (it needs HTTPS and a recent browser)." })); return; }
    const pass = h("input", { type: "password", autocomplete: "current-password", placeholder: "Your desk password", "aria-label": "Password" });
    const name = h("input", { placeholder: "Name, e.g. My phone", maxlength: 60, "aria-label": "Passkey name" });
    box.replaceChildren(rows, h("div", { class: "row" }, name, pass, h("button", { type: "button", class: "primary", text: "Add a passkey on this device", onclick: () => run(async () => {
      const begun = await api("/passkeys/options", { method: "POST", body: { password: pass.value } });
      const credential = await Passkey.create(begun.options);
      const done = await api("/passkeys", { method: "POST", body: { token: begun.token, credential, name: name.value || navigator.platform || "Passkey" } });
      renderPasskeys(done.passkeys); }) })), fail);
  }

  // Settings → Your data loads when it is first looked at: it measures every stored file.
  function startYourData() {
    const watch = new IntersectionObserver((seen) => {
      if (!seen.some((s) => s.isIntersecting)) return;
      watch.disconnect();
      import("/static/backup.js").then((mod) => mod.mount($("#data-panel")));
    });
    watch.observe($("#data-panel"));
  }

  async function startDevices() {
    let r;
    try { r = await api("/devices"); } catch (err) { return; }
    if (!r.available) return;
    $("#devices-panel").hidden = false;
    renderDevices(r);
  }
  function renderDevices(r) {
    const box = $("#devices"), fail = h("div", {});
    const run = async (fn) => { fail.replaceChildren(); try { await fn(); } catch (err) { fail.replaceChildren(h("div", { class: "error", text: err.message })); } };
    const rows = r.devices.length ? table([
      { label: "Device", get: (d) => d.name + (d.this_device ? " (this one)" : "") }, { label: "Signed in", get: (d) => d.added },
      { label: "Last used", get: (d) => d.last_used }, { label: "From", get: (d) => d.last_ip }, { label: "Signed in until", get: (d) => d.until },
      { label: "", get: (d) => h("button", { type: "button", text: "Remove", onclick: () => run(async () => {
        if (!confirm(`Sign out ${d.name}${d.this_device ? " (this device)" : ""}? It will need the password next time.`)) return;
        renderDevices(await api(`/devices/${encodeURIComponent(d.id)}`, { method: "DELETE" })); }) }) }], r.devices, "")
      : h("p", { class: "hint", text: "No device is kept signed in." });
    box.replaceChildren(rows, r.devices.length ? h("div", { class: "row" }, h("button", { type: "button", text: "Remove all", onclick: () => run(async () => {
      if (!confirm("Sign out every remembered device? Each will need the password next time.")) return;
      renderDevices(await api("/devices", { method: "DELETE" })); }) })) : null, fail);
  }

  async function startSecurity() {
    startPasskeys();
    startDevices();
    let status;
    try { status = await api("/2fa"); } catch (err) { return; }
    if (!status.available) return;
    $("#security-panel").hidden = false;
    renderSecurity(status);
  }

  function renderSecurity(status) {
    const box = $("#twofa");
    const password = () => h("input", { type: "password", autocomplete: "current-password", placeholder: "Your desk password", "aria-label": "Password" });
    const fail = h("div", {});
    const run = async (fn) => { fail.replaceChildren(); try { await fn(); } catch (err) { fail.replaceChildren(h("div", { class: "error", text: err.message })); } };
    if (status.enabled) {
      const pass = password(), code = h("input", { inputmode: "numeric", autocomplete: "one-time-code", placeholder: "Code", "aria-label": "Code" });
      box.replaceChildren(h("div", { class: "okbox", text: `Two-factor sign-in is ON. ${status.recovery_left} recovery code${status.recovery_left === 1 ? "" : "s"} left.` }),
        h("p", { class: "hint", text: "To turn it off, enter your password and a current code from the app (or a recovery code)." }),
        h("div", { class: "row" }, pass, code, h("button", { type: "button", text: "Turn off", onclick: () => run(async () => {
          renderSecurity({ available: true, ...(await api("/2fa/disable", { method: "POST", body: { password: pass.value, code: code.value } })), recovery_left: 0 }); }) })), fail);
      return;
    }
    const pass = password();
    box.replaceChildren(h("p", { class: "hint", text: "Adds a second step to sign-in: a 6-digit code from an authenticator app on your phone (Google Authenticator, Microsoft Authenticator, Authy, 1Password). Strongly recommended: this desk can place real orders." }),
      h("div", { class: "row" }, pass, h("button", { type: "button", class: "primary", text: "Set up two-factor", onclick: () => run(async () => {
        const setup = await api("/2fa/setup", { method: "POST", body: { password: pass.value } });
        const qr = h("div", { class: "qr" }); qr.append(new DOMParser().parseFromString(setup.qr_svg, "image/svg+xml").documentElement);
        const code = h("input", { inputmode: "numeric", autocomplete: "one-time-code", placeholder: "6-digit code", "aria-label": "Code from the app" });
        box.replaceChildren(h("p", {}, "1. Scan this with your authenticator app, or type the key by hand:"), qr, h("p", {}, h("code", { text: setup.secret })),
          h("p", {}, "2. Enter the 6-digit code the app now shows:"),
          h("div", { class: "row" }, code, h("button", { type: "button", class: "primary", text: "Turn on", onclick: () => run(async () => {
            const done = await api("/2fa/enable", { method: "POST", body: { code: code.value } });
            box.replaceChildren(h("div", { class: "okbox", text: "Two-factor sign-in is ON." }),
              h("p", {}, h("strong", { text: "Save these recovery codes now. They are shown only this once." }), " Each works one time if you lose your phone."),
              h("div", { class: "codes" }, done.recovery_codes.map((c) => h("span", { text: c }))),
              h("button", { type: "button", text: "I have saved them", onclick: () => renderSecurity({ available: true, enabled: true, recovery_left: done.recovery_codes.length }) }));
          }) })), fail);
      }) })), fail);
  }

  // -- F&O expiries ----------------------------------------------------------------------

  const fno = { data: null };

  function expiryChips(item) {
    return h("div", { class: "chips" }, item.expiries.slice(0, 6).map((e, i) => h("span", { class: "chip" + (i === 0 ? " next" : ""), title: `${e.type} expiry` },
      `${e.weekday} ${e.date.slice(8)}-${["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"][Number(e.date.slice(5, 7)) - 1]}-${e.date.slice(2, 4)}`,
      h("small", { text: e.days === 0 ? "today" : `${e.days}d · ${e.type === "weekly" ? "W" : "M"}` }))));
  }

  function renderFno() {
    const d = fno.data, query = $("#fno-search").value.trim().toUpperCase();
    $("#fno-when").textContent = d.fetched ? `From ${bl()}, ${d.fetched} IST. ${d.stale ? "Out of date: " + (d.connected ? "press Refresh." : `connect ${bl()} to refresh.`) : "Updates by itself each morning and after every expiry."} W = weekly, M = monthly; the highlighted date is the next expiry.`
      : `Not loaded yet. Connect ${bl()} on the Trade tab, then press Refresh.`;
    const row = (item) => h("tr", {}, h("td", {}, h("strong", { text: item.name })), h("td", { text: item.exchange }), h("td", { class: "num", text: inr.format(item.lot_size) }),
      h("td", { class: "num", text: item.next.days === 0 ? "today" : item.next.days + " days" }), h("td", {}, expiryChips(item)));
    const head = h("thead", {}, h("tr", {}, ["Name", "Segment", "Lot size", "Next expiry in", "Expiry dates"].map((t, i) => h("th", { class: i === 2 || i === 3 ? "num" : null, text: t }))));
    $("#fno-indices").replaceChildren(d.indices.length ? h("table", {}, head.cloneNode(true), h("tbody", {}, d.indices.map(row))) : h("p", { class: "hint", text: "No index contracts loaded." }));
    const stocks = d.stocks.filter((x) => !query || x.name.includes(query));
    $("#fno-stock-title").textContent = `Stocks (${stocks.length}${query ? ` of ${d.stocks.length}` : ""})`;
    $("#fno-stocks").replaceChildren(stocks.length ? h("table", {}, head, h("tbody", {}, stocks.map(row))) : h("p", { class: "hint", text: d.stocks.length ? "No stock matches." : "No stock contracts loaded." }));
  }

  async function refreshFno(force) {
    showError("#fno-error", null);
    try { fno.data = await api(force ? "/fno/refresh" : "/fno", force ? { method: "POST" } : undefined); renderFno(); }
    catch (err) { showError("#fno-error", err); }
  }
  $("#fno-refresh").addEventListener("click", async (event) => { busy(event.target, true, "Refreshing…"); await refreshFno(true); busy(event.target, false); });
  $("#fno-search").addEventListener("input", () => { if (fno.data) renderFno(); });

  // -- install as an app --------------------------------------------------------------------

  let installPrompt = null;
  const installButtons = [$("#install-app"), $("#install-app-2")];
  window.addEventListener("beforeinstallprompt", (event) => { event.preventDefault(); installPrompt = event; installButtons.forEach((b) => { b.hidden = false; }); });
  window.addEventListener("appinstalled", () => { installPrompt = null; installButtons.forEach((b) => { b.hidden = true; }); $("#install-hint").textContent = "Installed. Open TradeSetu from your home screen or apps list."; });
  installButtons.forEach((b) => b.addEventListener("click", async () => { if (!installPrompt) return; installPrompt.prompt(); await installPrompt.userChoice; installPrompt = null; installButtons.forEach((x) => { x.hidden = true; }); }));
  if (window.matchMedia("(display-mode: standalone)").matches) $("#install-hint").textContent = "You are using the installed app.";
  $("#theme-toggle-2").addEventListener("click", () => $("#theme-toggle").click());
  $("#logout-2").addEventListener("click", () => $("#logout").click());


  // -- shared: number formats, candle charts, mini candles ---------------------------------

  const num = (v, dp = 2) => (v == null ? "–" : Number(v).toFixed(dp));
  function crore(v) {
    if (v == null) return "–";
    const cr = v / 1e7;
    return cr >= 1e5 ? `₹${(cr / 1e5).toFixed(2)} L Cr` : cr >= 1 ? `₹${inr.format(Math.round(cr))} Cr` : `₹${inr.format(v)}`;
  }
  function candleSeries(chart) {
    const up = cssVar("--good"), down = cssVar("--bad");
    return chart.addCandlestickSeries({ upColor: up, downColor: down, borderUpColor: up, borderDownColor: down, wickUpColor: up, wickDownColor: down });
  }
  function miniCandles(rows) {
    const NS = "http://www.w3.org/2000/svg", W = 240, H = 64, pad = 2;
    const svg = document.createElementNS(NS, "svg");
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`); svg.setAttribute("class", "minicandles"); svg.setAttribute("preserveAspectRatio", "none");
    svg.setAttribute("role", "img"); svg.setAttribute("aria-label", "Recent daily candles");
    if (!rows || rows.length < 2) return svg;
    const lo = Math.min(...rows.map((c) => c.low)), hi = Math.max(...rows.map((c) => c.high)), span = hi - lo || 1;
    const step = W / rows.length, body = Math.max(step * 0.62, 1);
    const y = (v) => pad + (1 - (v - lo) / span) * (H - 2 * pad);
    rows.forEach((c, i) => {
      const cls = c.close >= c.open ? "up" : "down", x = step * (i + 0.5);
      const wick = document.createElementNS(NS, "line");
      wick.setAttribute("x1", x); wick.setAttribute("x2", x); wick.setAttribute("y1", y(c.high)); wick.setAttribute("y2", y(c.low));
      wick.setAttribute("class", cls); wick.setAttribute("stroke-width", "1"); wick.setAttribute("vector-effect", "non-scaling-stroke");
      const rect = document.createElementNS(NS, "rect");
      const top = y(Math.max(c.open, c.close)), bottom = y(Math.min(c.open, c.close));
      rect.setAttribute("x", x - body / 2); rect.setAttribute("width", body); rect.setAttribute("y", top); rect.setAttribute("height", Math.max(bottom - top, 0.8));
      rect.setAttribute("class", cls);
      svg.append(wick, rect);
    });
    return svg;
  }
  function boardCard(c, onclick, sub) {
    const ready = c.candles && c.candles.length > 1;
    return h("button", { type: "button", class: "card", onclick, "aria-label": `${c.name}: ${c.trend}` },
      sub ? h("div", { class: "group", text: sub }) : null,
      h("div", { class: "name" }, h("span", { text: c.name }), trendBadge(c.trend)),
      ready ? h("div", { class: "move" }, signed(c.change_1d), h("span", { text: `today · ${c.value >= 1000 ? inr.format(c.value) : c.value.toFixed(1)}` })) : h("div", { class: "meta", text: "Loading prices…" }),
      miniCandles(c.candles),
      ready ? h("div", { class: "foot" }, h("span", {}, "1 week", signed(c.change_1w)), h("span", {}, "1 month", signed(c.change_1m)), h("span", {}, c.change_3m != null ? "3 months" : "1 year", signed(c.change_3m != null ? c.change_3m : c.change_1y))) : null);
  }

  // -- Market Pulse and the market tools ---------------------------------------------------------

  const SVGNS = "http://www.w3.org/2000/svg";
  const sv = (tag, attrs = {}) => { const el = document.createElementNS(SVGNS, tag); for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v); return el; };
  const PULSE_ZONES = [[0, 20, "Extreme fear", "--bad"], [20, 40, "Fear", "--s2"], [40, 60, "Neutral", "--s4"], [60, 80, "Greed", "--s3"], [80, 100, "Extreme greed", "--good"]];
  const pulseState = { data: null, period: "change_1d", what: "sectors" };

  function heatColour(v) {
    if (v == null) return "var(--surface-2)";
    const strength = Math.min(Math.abs(v) / 3, 1), mix = Math.round(18 + strength * 62);
    return `color-mix(in srgb, var(${v >= 0 ? "--good" : "--bad"}) ${mix}%, var(--surface))`;
  }

  function drawGauge(score) {
    const svg = $("#pulse-gauge"); svg.replaceChildren();
    const cx = 120, cy = 125, r = 95, at = (v) => Math.PI * (1 - v / 100);
    const point = (v, rad) => [cx + rad * Math.cos(at(v)), cy - rad * Math.sin(at(v))];
    for (const [from, to, label, colour] of PULSE_ZONES) {
      const [x1, y1] = point(from, r), [x2, y2] = point(to, r);
      svg.append(sv("path", { d: `M ${x1} ${y1} A ${r} ${r} 0 0 1 ${x2} ${y2}`, stroke: cssVar(colour), "stroke-width": 18, fill: "none" }));
      const t = sv("title"); t.textContent = `${label}: ${from} to ${to}`; svg.lastChild.append(t);
    }
    for (const v of [0, 20, 40, 60, 80, 100]) {
      const [x, y] = point(v, r + 17); const t = sv("text", { x, y: y + 4, "text-anchor": "middle", class: "gauge-tick" }); t.textContent = v; svg.append(t);
    }
    if (score != null) {
      const [nx, ny] = point(score, r - 14);
      svg.append(sv("line", { x1: cx, y1: cy, x2: nx, y2: ny, stroke: cssVar("--text"), "stroke-width": 3, "stroke-linecap": "round" }));
    }
    svg.append(sv("circle", { cx, cy, r: 6, fill: cssVar("--text") }));
    const value = sv("text", { x: cx, y: cy + 38, "text-anchor": "middle", class: "gauge-value" }); value.textContent = score == null ? "–" : Math.round(score); svg.append(value);
    const zoneName = sv("text", { x: cx, y: cy + 58, "text-anchor": "middle", class: "gauge-zone" }); zoneName.textContent = pulseState.data ? pulseState.data.zone : ""; svg.append(zoneName);
  }

  function renderHeat() {
    const d = pulseState.data; if (!d) return;
    const key = pulseState.period;
    const items = pulseState.what === "sectors" ? d.sectors.map((s) => ({ label: s.name.replace(/^Nifty /, ""), v: s[key], size: 1 }))
      : d.stocks.map((s) => ({ label: s.symbol.replace(/\.(NS|BO)$/, ""), v: s[key], size: s.market_cap ? Math.max(1, Math.min(4, Math.round(Math.log10(s.market_cap / 1e11) * 2) + 1)) : 1, symbol: s.symbol }));
    items.sort((a, b) => (b.size - a.size) || ((b.v ?? -99) - (a.v ?? -99)));
    $("#pulse-heat").replaceChildren(...(items.length ? items.map((it) => h("button", { type: "button", class: "heat-cell", style: `background:${heatColour(it.v)};grid-column:span ${it.size}`,
      title: `${it.label}: ${pct(it.v)}`, onclick: it.symbol ? () => openStock(it.symbol) : null },
      h("span", { class: "heat-name", text: it.label }), h("span", { class: "heat-move", text: pct(it.v) })))
      : [h("p", { class: "hint", text: pulseState.what === "sectors" ? "Sector levels are still loading." : "Nifty 50 prices are still loading." })]));
  }

  async function refreshPulse() {
    let d;
    try { d = await api("/tools/pulse"); } catch (err) { showError("#pulse-error", err); return; }
    showError("#pulse-error", null);
    pulseState.data = d;
    drawGauge(d.score);
    const then = (label, v) => h("span", {}, label, " ", h("b", { text: v == null ? "–" : Math.round(v) }));
    $("#pulse-then").replaceChildren(then("1 week ago", d.week_ago), then("1 month ago", d.month_ago));
    $("#pulse-parts").replaceChildren(...(d.parts.length ? d.parts.map((p) => h("div", { class: "pulse-part" },
      h("div", { class: "pulse-part-head" }, h("span", { text: p.name }), h("b", { text: Math.round(p.score) })),
      h("div", { class: "bar" }, h("span", { style: `width:${p.score}%;background:${heatColour((p.score - 50) / 8)}` })),
      h("div", { class: "hint", text: p.detail }))) : [h("p", { class: "hint", text: "The readings need the Nifty's history and stock prices; they are still loading." })]));
    $("#pulse-updated").textContent = `${d.universe} stocks · as of ${d.updated_ist} IST`;
    renderHeat();
  }

  function sortableTable(box, columns, rows, sortState, empty = "Nothing to show yet.") {
    const sorted = rows.slice();
    if (sortState.key) {
      const col = columns.find((c) => c.key === sortState.key);
      const val = col && col.sort ? col.sort : (r) => r[sortState.key];
      sorted.sort((a, b) => { const x = val(a), y = val(b); if (x == null) return 1; if (y == null) return -1; return (x < y ? -1 : x > y ? 1 : 0) * sortState.dir; });
    }
    const head = h("tr", {}, columns.map((c) => h("th", { class: c.num ? "num" : null, style: "cursor:pointer", text: c.label + (sortState.key === c.key ? (sortState.dir > 0 ? " ▲" : " ▼") : ""),
      onclick: () => { sortState.dir = sortState.key === c.key ? -sortState.dir : -1; sortState.key = c.key; sortableTable(box, columns, rows, sortState, empty); } })));
    box.replaceChildren(rows.length ? h("table", {}, h("thead", {}, head), h("tbody", {}, sorted.map((r) => h("tr", {}, columns.map((c) => {
      const content = c.cell ? c.cell(r) : r[c.key];
      const td = h("td", { class: (c.num ? "num " : "") + (c.tone ? tone(c.tone(r)) : "") });
      if (content != null && content.nodeType) td.append(content); else td.textContent = content == null ? "–" : content;
      return td;
    }))))) : h("p", { class: "hint", text: empty }));
  }
  const stockLink = (symbol) => h("button", { type: "button", class: "linkish", text: symbol.replace(/\.(NS|BO)$/, ""), onclick: () => openStock(symbol) });
  const toolState = { tool: "deals", deals: null, drift: null, compass: null, radar: null, compassPeriod: "weekly",
    sorts: { deals: { key: "value_cr", dir: -1 }, spikes: { key: "times", dir: -1 }, drift: { key: "", dir: -1 }, radar: { key: "score", dir: -1 }, compass: { key: "", dir: -1 }, orders: { key: "", dir: -1 }, structure: { key: "", dir: -1 } },
    structureJob: null, structureStudy: null };

  function renderDeals() {
    const d = toolState.deals; if (!d) return;
    const form = $("#form-deals"), q = form.q.value.trim().toUpperCase();
    const rows = d.deals.filter((r) => !q || r.ticker.includes(q) || r.client.toUpperCase().includes(q) || r.security.toUpperCase().includes(q));
    sortableTable($("#deals-table"), [
      { key: "date", label: "Date" }, { key: "kind", label: "Type" }, { key: "ticker", label: "Stock", cell: (r) => stockLink(r.symbol) },
      { key: "client", label: "Client" }, { key: "side", label: "Buy or sell", tone: (r) => (r.side === "Buy" ? 1 : -1) },
      { key: "quantity", label: "Shares", num: true, cell: (r) => inr.format(r.quantity) }, { key: "price", label: "Price ₹", num: true, cell: (r) => inr2.format(r.price) },
      { key: "value_cr", label: "Value ₹ Cr", num: true, cell: (r) => num(r.value_cr, 2) }], rows, toolState.sorts.deals);
    $("#spikes-note").textContent = `Stocks trading at least ${d.threshold}× their 20-day average volume today, out of ${d.universe} the desk tracks. Volume comes from Kite when it is logged in.`;
    sortableTable($("#spikes-table"), [
      { key: "symbol", label: "Stock", cell: (r) => stockLink(r.symbol) }, { key: "times", label: "× average", num: true, cell: (r) => num(r.times, 1) + "×" },
      { key: "volume", label: "Volume", num: true, cell: (r) => inr.format(r.volume) }, { key: "average", label: "20-day average", num: true, cell: (r) => inr.format(r.average) },
      { key: "change_1d", label: "Today", num: true, cell: (r) => pct(r.change_1d), tone: (r) => r.change_1d },
      { key: "value_cr", label: "Traded ₹ Cr", num: true, cell: (r) => num(r.value_cr, 1) }], d.spikes, toolState.sorts.spikes);
    $("#tool-updated").textContent = d.note || (d.fetched ? `NSE deals read ${new Date(d.fetched * 1000).toLocaleString("en-IN")}` : "NSE deals have not been read yet.");
  }

  function renderDrift() {
    const d = toolState.drift; if (!d) return;
    const only = $("#form-drift").only.value;
    const rows = d.rows.filter((r) => only === "all" || (only === "agree" ? r.agrees === true : r.signal !== "No edge"));
    sortableTable($("#drift-table"), [
      { key: "symbol", label: "Stock", cell: (r) => stockLink(r.symbol) }, { key: "company", label: "Company" },
      { key: "result_date", label: "Results" }, { key: "reaction", label: "Reaction", num: true, cell: (r) => pct(r.reaction), tone: (r) => r.reaction },
      { key: "volume_times", label: "Volume ×", num: true, cell: (r) => (r.volume_times == null ? "–" : r.volume_times + "×") },
      { key: "since", label: "Since reaction", num: true, cell: (r) => pct(r.since), tone: (r) => r.since },
      { key: "sessions", label: "Sessions", num: true }, { key: "price", label: "Price ₹", num: true, cell: (r) => inr2.format(r.price) },
      { key: "signal", label: "Signal", cell: (r) => h("span", { class: "trend " + (r.signal.endsWith("up") ? "up" : r.signal.endsWith("down") ? "down" : "flat"), text: r.signal }) },
      { key: "sales_yoy", label: "Sales vs year ago", num: true, cell: (r) => (r.sales_yoy == null ? "–" : pct(r.sales_yoy)), tone: (r) => r.sales_yoy },
      { key: "profit_yoy", label: "Profit vs year ago", num: true, cell: (r) => (r.profit_yoy == null ? "–" : pct(r.profit_yoy)), tone: (r) => r.profit_yoy },
      { key: "verdict", label: "Results", cell: (r) => (r.verdict ? h("span", { class: "trend " + (r.verdict === "Strong" ? "up" : r.verdict === "Weak" ? "down" : "flat"), text: r.verdict, title: r.quarter ? `Quarter to ${r.quarter}` : "" }) : "–") },
      { key: "agrees", label: "Results back the move", sort: (r) => (r.agrees == null ? null : r.agrees ? 1 : 0), cell: (r) => (r.agrees == null ? "–" : r.agrees ? "Yes" : "No"), tone: (r) => (r.agrees == null ? null : r.agrees ? 1 : -1) }], rows, toolState.sorts.drift, driftEmpty(d, only));
    const source = d.source === "NSE" ? "NSE's event calendar" : "BSE's calendar";
    const read = d.read_at ? new Date(d.read_at * 1000).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) : null;
    $("#tool-updated").textContent = d.note
      ? d.note + (d.calendar ? ` Showing the ${d.calendar} results dates read on ${read}.` : "")
      : `${d.calendar} results in ${source} (last 60 days), ${d.priced} priced by the desk, ${d.with_numbers} with the quarter's numbers from NSE so far.`;
  }

  function driftEmpty(d, only) {
    if (!d.calendar) return d.note ? "No results dates yet: the exchanges' calendars could not be read. The reason is shown above." : "Results dates have not been read yet. They load a minute after the desk starts.";
    if (!d.priced) return `None of the ${d.calendar} companies in the results calendar has prices on the desk yet (the desk prices the Nifty 500 and your sectors). Prices load after you log in to your broker.`;
    if (only === "all") return "Nothing to show yet.";
    return only === "agree"
      ? `No stock moved at least ${d.min_move}% on results that back the move. Try a smaller move, or Show: All results.`
      : `No stock moved at least ${d.min_move}% on its results and kept going. Try a smaller move, or Show: All results.`;
  }

  // Sector Compass: four groups from two plain numbers, in the order sectors usually move through them.
  const COMPASS_GROUPS = [
    { key: "Leading", title: "Leading", plain: (L, S) => `Ahead of the Nifty over ${L}, and still gaining on it over ${S}.`, tip: "The strongest sectors right now. Traders look here first for stocks to buy.", cls: "lead" },
    { key: "Weakening", title: "Losing pace", plain: (L, S) => `Ahead of the Nifty over ${L}, but slipping behind it over ${S}.`, tip: "Strong but slowing. Hold with a tighter stoploss; be careful with fresh buys.", cls: "fade" },
    { key: "Lagging", title: "Lagging", plain: (L, S) => `Behind the Nifty over ${L}, and still slipping over ${S}.`, tip: "The weakest sectors. Usually best avoided for new buys.", cls: "lag" },
    { key: "Improving", title: "Catching up", plain: (L, S) => `Behind the Nifty over ${L}, but gaining on it over ${S}.`, tip: "An early turn. Worth watching: these often move into Leading next.", cls: "turn" }];
  const groupTitle = (key) => (COMPASS_GROUPS.find((g) => g.key === key) || { title: key }).title;
  const shortSector = (name) => name.replace(/^(Nifty|BSE) /, "");
  const points = (v) => (v == null ? "–" : `${v >= 0 ? "+" : "−"}${Math.abs(v).toFixed(1)} pts`);
  const compassSpans = (d) => (d.weekly === false ? ["1 month", "1 week"] : ["3 months", "4 weeks"]);

  function drawCompass() {
    const d = toolState.compass; if (!d) return;
    const rows = d.rows, [L, S] = compassSpans(d);
    const ranked = rows.slice().sort((a, b) => b.ahead - a.ahead);
    const say = (r) => `${shortSector(r.name)} (${points(r.ahead)})`;
    $("#compass-summary").replaceChildren(...(rows.length ? [
      h("div", {}, h("b", { text: `Best against the Nifty over ${L}: ` }), ranked.slice(0, 3).map(say).join(", ")),
      h("div", {}, h("b", { text: "Worst: " }), ranked.slice(-3).reverse().map(say).join(", ")),
      h("div", { class: "hint", text: `"pts" is the sector's return minus the Nifty 50's return, in percentage points. Nifty 50: ${pct(rows[0].bench_long)} over ${L}, ${pct(rows[0].bench_short)} over ${S}.` })] : []));
    const line = (label, mine, nifty) => h("div", { class: "compass-figs" }, h("span", { class: "hint", text: `${label}: ` }),
      h("span", { class: mine - nifty >= 0 ? "pos" : "neg", text: pct(mine) }), h("span", { class: "hint", text: ` vs Nifty ${pct(nifty)}` }));
    $("#compass-groups").replaceChildren(...COMPASS_GROUPS.map((g) => {
      const members = rows.filter((r) => r.quadrant === g.key).sort((a, b) => b.ahead - a.ahead);
      return h("div", { class: "compass-group " + g.cls },
        h("div", { class: "compass-head" }, h("h3", { text: g.title }), h("span", { class: "compass-count", text: members.length === 1 ? "1 sector" : `${members.length} sectors` })),
        h("p", { class: "compass-plain", text: g.plain(L, S) }), h("p", { class: "hint", text: g.tip }),
        members.length ? h("ul", { class: "compass-list" }, members.map((r) => h("li", {},
          h("div", { class: "compass-name" }, h("span", { text: shortSector(r.name) }),
            r.was !== r.quadrant ? h("span", { class: "compass-was", text: ` · was ${groupTitle(r.was)}` }) : null),
          line(L, r.change_long, r.bench_long), line(S, r.change_short, r.bench_short))))
          : h("p", { class: "hint", text: "None right now." }));
    }));
    const was = rows.length ? (d.weekly === false ? `${rows[0].tail.length - 1} sessions` : `${rows[0].tail.length - 1} weeks`) : "";
    $("#compass-span").textContent = rows.length ? `${d.weekly === false ? "Daily closes" : "Friday closes"}. "was" is the group a sector was in ${was} ago.` : "";
    if ($("#compass-more").open) drawCompassChart();
    $("#tool-updated").textContent = d.note || `${rows.length} sector indices against the Nifty 50.`;
  }

  function drawCompassChart() {
    const d = toolState.compass; if (!d) return;
    const svg = $("#compass-chart"); svg.replaceChildren();
    const W = 520, pad = 40, rows = d.rows, trails = $("#compass-trails").checked;
    const pts = rows.flatMap((r) => (trails ? r.tail : r.tail.slice(-1))), [L, S] = compassSpans(d);
    const sx = Math.max(1, ...pts.map((t) => Math.abs(t.ahead))) * 1.15, sy = Math.max(1, ...pts.map((t) => Math.abs(t.gaining))) * 1.15;
    const X = (v) => pad + ((v + sx) / (2 * sx)) * (W - 2 * pad), Y = (v) => W - pad - ((v + sy) / (2 * sy)) * (W - 2 * pad);
    const quads = [["Catching up", pad, pad, "--s1"], ["Leading", W / 2, pad, "--good"], ["Lagging", pad, W / 2, "--bad"], ["Losing pace", W / 2, W / 2, "--s4"]];
    for (const [label, x, y, colour] of quads) {
      svg.append(sv("rect", { x, y, width: W / 2 - pad, height: W / 2 - pad, fill: `color-mix(in srgb, ${cssVar(colour)} 9%, transparent)` }));
      const t = sv("text", { x: x + 8, y: y === pad ? y + 18 : W - pad - 8, class: "compass-quad" }); t.textContent = label; svg.append(t);
    }
    svg.append(sv("line", { x1: W / 2, y1: pad, x2: W / 2, y2: W - pad, stroke: cssVar("--line-strong") }));
    svg.append(sv("line", { x1: pad, y1: W / 2, x2: W - pad, y2: W / 2, stroke: cssVar("--line-strong") }));
    const axis = (text, x, y, rotate) => { const t = sv("text", { x, y, "text-anchor": "middle", class: "compass-axis", ...(rotate ? { transform: `rotate(-90 ${x} ${y})` } : {}) }); t.textContent = text; svg.append(t); };
    axis(`Behind the Nifty  ·  Ahead over ${L} →`, W / 2, W - 10); axis(`Slipping  ·  Gaining over ${S} →`, 14, W / 2, true);
    const colourOf = { Leading: "--good", Weakening: "--s4", Lagging: "--bad", Improving: "--s1" };
    const placed = [];
    const spot = (x, y, w) => {               // first label position that does not overlap one already drawn
      for (const dy of [-7, 13, -19, 25, -31, 37]) {
        const box = { x1: x + 7, x2: x + 7 + w, y1: y + dy - 10, y2: y + dy + 2 };
        if (!placed.some((b) => box.x1 < b.x2 && b.x1 < box.x2 && box.y1 < b.y2 && b.y1 < box.y2)) { placed.push(box); return y + dy; }
      }
      return null;
    };
    rows.slice().sort((a, b) => b.gaining - a.gaining).forEach((r) => {
      const colour = cssVar(colourOf[r.quadrant] || "--s2"), last = r.tail[r.tail.length - 1];
      if (trails) svg.append(sv("polyline", { points: r.tail.map((t) => `${X(t.ahead)},${Y(t.gaining)}`).join(" "), fill: "none", stroke: colour, "stroke-width": 1.3, opacity: 0.55 }));
      const dot = sv("circle", { cx: X(last.ahead), cy: Y(last.gaining), r: 5, fill: colour });
      const tip = sv("title", {}); tip.textContent = `${r.name}: ${groupTitle(r.quadrant)}. ${L}: ${points(r.ahead)}, ${S}: ${points(r.gaining)} against the Nifty`; dot.append(tip); svg.append(dot);
      const label = shortSector(r.name), y = spot(X(last.ahead), Y(last.gaining), label.length * 6);
      if (y != null) { const t = sv("text", { x: X(last.ahead) + 7, y, class: "compass-label" }); t.textContent = label; svg.append(t); }
    });
  }

  function renderRadar() {
    const d = toolState.radar; if (!d) return;
    const form = $("#form-radar"), q = form.q.value.trim().toUpperCase(), only = form.only.value;
    const rows = d.rows.filter((r) => (!q || r.symbol.includes(q) || (r.name || "").toUpperCase().includes(q) || (r.sector || "").toUpperCase().includes(q))
      && (only === "all" || (only === "flags" && r.flags.length) || (only === "above" && r.above_50 && r.above_200) || (only === "near" && r.from_high >= -5)));
    const yes = (v) => h("span", { class: v ? "pos" : "neg", text: v ? "Yes" : "No" });
    sortableTable($("#radar-table"), [
      { key: "symbol", label: "Stock", cell: (r) => stockLink(r.symbol) }, { key: "name", label: "Company" }, { key: "sector", label: "Sector" },
      { key: "score", label: "Score", num: true, cell: (r) => num(r.score, 0) }, { key: "price", label: "Price ₹", num: true, cell: (r) => inr2.format(r.price) },
      ...[["change_1d", "Today"], ["change_1w", "1 week"], ["change_1m", "1 month"], ["change_3m", "3 months"], ["change_1y", "1 year"]].map(([key, label]) => ({ key, label, num: true, cell: (r) => pct(r[key]), tone: (r) => r[key] })),
      { key: "from_high", label: "From 52w high", num: true, cell: (r) => pct(r.from_high) },
      { key: "rs_3m", label: "vs Nifty 3m", num: true, cell: (r) => pct(r.rs_3m), tone: (r) => r.rs_3m },
      { key: "above_50", label: "> 50-day", cell: (r) => yes(r.above_50), sort: (r) => (r.above_50 ? 1 : 0) },
      { key: "above_200", label: "> 200-day", cell: (r) => yes(r.above_200), sort: (r) => (r.above_200 ? 1 : 0) },
      { key: "volume_x", label: "Volume ×", num: true, cell: (r) => (r.volume_x == null ? "–" : num(r.volume_x, 1) + "×") },
      { key: "trend", label: "Trend", cell: (r) => trendBadge(r.trend) },
      { key: "pe", label: "P/E", num: true, cell: (r) => num(r.pe, 1) }, { key: "roe", label: "ROE %", num: true, cell: (r) => num(r.roe, 1) },
      { key: "flags", label: "Signals", cell: (r) => r.flags.join(", "), sort: (r) => r.flags.length }], rows, toolState.sorts.radar);
    $("#tool-updated").textContent = `${rows.length} of ${d.universe} stocks · as of ${d.updated_ist} IST`;
  }

  const ORDER_SIZE = { "Very big": 0, Big: 1, Medium: 2, Small: 3, Unknown: 4 };
  function renderOrders() {
    const d = toolState.orders; if (!d) return;
    const form = $("#form-orders"), q = form.q.value.trim().toUpperCase(), only = form.only.value;
    const rows = d.rows.filter((r) => (only !== "early" || r.early) && (!q || (r.symbol || "").includes(q) || (r.company || "").toUpperCase().includes(q) || (r.customer || "").toUpperCase().includes(q)));
    const link = (r) => r.pdf ? h("a", { href: r.pdf, target: "_blank", rel: "noopener", text: "Filing" }) : "–";
    sortableTable($("#orders-table"), [
      { key: "filed_at", label: "Filed (IST)", cell: (r) => `${r.filed_at.slice(8, 10)}/${r.filed_at.slice(5, 7)} ${r.filed_at.slice(11, 16)}` },
      { key: "timing", label: "When", cell: (r) => r.timing + (r.early ? ` → ${r.reacts_on.slice(8, 10)}/${r.reacts_on.slice(5, 7)}` : ""), tone: (r) => (r.early ? 1 : 0) },
      { key: "symbol", label: "Stock", cell: (r) => (r.symbol ? stockLink(r.symbol) : (r.bse_code ? "BSE " + r.bse_code : "–")) },
      { key: "company", label: "Company" },
      { key: "value_cr", label: "Order ₹ Cr", num: true, cell: (r) => (r.value_cr == null ? "not stated" : num(r.value_cr, r.value_cr >= 10 ? 0 : 2)) },
      { key: "customer", label: "Customer", cell: (r) => r.customer || "–" },
      { key: "pct_cap", label: "% of market value", num: true, cell: (r) => (r.pct_cap == null ? "–" : num(r.pct_cap, 2) + "%") },
      { key: "pct_revenue", label: "% of yearly sales", num: true, cell: (r) => (r.pct_revenue == null ? "–" : num(r.pct_revenue, 1) + "%") },
      { key: "size", label: "Size", sort: (r) => -(ORDER_SIZE[r.size] ?? 5), cell: (r) => (r.win ? r.size : "Not an order win"), tone: (r) => (r.size === "Very big" || r.size === "Big" ? 1 : 0) },
      { key: "headline", label: "What", cell: (r) => r.summary || r.headline || (r.text || "").slice(0, 160) },
      { key: "read_by", label: "Read from" }, { key: "exchange", label: "Exchange" },
      { key: "pdf", label: "", cell: link }], rows, toolState.sorts.orders, "No order wins in this period yet.");
    const when = (t) => (t ? new Date(t * 1000).toLocaleString("en-IN") : "never");
    const rep = d.last_report ? ` Last Telegram report: ${d.last_report.at} (${d.last_report.sent ? `${d.last_report.orders} sent` : d.last_report.error}).` : "";
    $("#orders-on").checked = !!d.enabled; $("#orders-on-text").textContent = d.enabled ? "On" : "Off";
    if (!d.enabled) { $("#orders-status").textContent = `Order Wins is Off: no automatic checks, no Telegram reports and no failure messages. Check now still works. Last checked ${when(d.scanned_at)}${d.busy ? " (checking now…)" : ""}.`; }
    else $("#orders-status").textContent = (d.note ? d.note + " " : "") + `Checked ${when(d.scanned_at)}${d.busy ? " (checking now…)" : ""}.` + rep
      + ` Reports at ${d.evening} and ${d.morning} IST.` + (d.ai ? "" : " AI reading is not set up.");
    $("#tool-updated").textContent = `${rows.length} shown${d.hidden ? `, ${d.hidden} other filings hidden` : ""}`;
    const f = $("#form-orders-settings"), s = state.app.settings;
    if (!f.dataset.filled) { f.order_scan_evening.value = s.order_scan_evening; f.order_scan_morning.value = s.order_scan_morning; f.order_scan_min_pct.value = s.order_scan_min_pct; f.order_scan_ai.checked = s.order_scan_ai; f.dataset.filled = "1"; }
  }

  // -- market structure ----------------------------------------------------------------------------
  const STRUCTURE_TFS = ["15m", "1h", "1d", "1w"];
  const STRUCTURE_SHORT = { bos: "Break", choch: "Turn" };
  const arrow = (dir) => (dir === "up" ? "↑" : "↓");

  function structureCell(x) {
    if (!x) return h("span", { class: "hint", text: "Not read yet" });
    if (x.error) return h("span", { class: "hint", title: x.error, text: "Could not read" });
    const trend = x.trend === "up" ? "Up" : x.trend === "down" ? "Down" : "No trend";
    const last = x.last, ago = last ? (last.ago === 0 ? "last candle" : last.ago === 1 ? "1 candle ago" : `${last.ago} candles ago`) : "";
    const next = [x.next_up ? `${STRUCTURE_SHORT[x.next_up.kind]} up above ₹${inr2.format(x.next_up.price)}` : "",
      x.next_down ? `${STRUCTURE_SHORT[x.next_down.kind]} down below ₹${inr2.format(x.next_down.price)}` : ""].filter(Boolean).join(" · ");
    return h("div", { class: "st-cell", title: `${x.label}. Close ₹${inr2.format(x.close)} on ${x.as_of}. Prices from ${x.source}.` + (next ? ` Next: ${next}.` : "") },
      h("b", { class: x.trend === "up" ? "pos" : x.trend === "down" ? "neg" : "", text: trend }),
      last ? h("div", { class: "hint", text: `${STRUCTURE_SHORT[last.kind]} ${arrow(last.dir)} ${ago}` }) : null,
      next ? h("div", { class: "hint", text: next }) : null);
  }

  function renderStructure() {
    const d = toolState.structure; if (!d) return;
    const form = $("#form-structure-view"), q = form.q.value.trim().toUpperCase(), only = form.only.value;
    const turned = (r) => Object.values(r.timeframes || {}).some((x) => x && x.last && x.last.kind === "choch" && x.last.ago <= 2);
    const rows = d.rows.filter((r) => (!q || r.symbol.includes(q) || r.name.toUpperCase().includes(q)) && (only !== "turn" || turned(r)));
    const tfs = STRUCTURE_TFS.filter((tf) => d.timeframes.includes(tf));
    const rank = { up: 1, down: -1 };
    sortableTable($("#structure-table"), [
      { key: "name", label: "Stock or index", cell: (r) => (r.symbol.startsWith("^") || !/\.(NS|BO)$/.test(r.symbol) ? r.name : stockLink(r.symbol)) },
      ...tfs.map((tf) => ({ key: tf, label: d.timeframe_labels[tf], cell: (r) => structureCell(r.timeframes[tf]),
        sort: (r) => { const x = r.timeframes[tf]; return x && !x.error ? (rank[x.trend] || 0) : null; } })),
      { key: "summary", label: "In short", cell: (r) => r.summary || "–" }], rows, toolState.sorts.structure, "Add stocks or indices below, then press Read now.");
    const alert = d.last_alert ? ` Last Telegram message ${d.last_alert.at}: ${d.last_alert.sent ? `${d.last_alert.lines} breaks sent` : d.last_alert.error || "not sent"}.` : "";
    $("#structure-status").textContent = `${d.describe} Read ${d.scanned_at || "not yet"}${d.busy ? " (reading now…)" : ""}.`
      + (d.watch ? "" : " Not reading by itself: tick \"Keep reading the list as candles close\" and save.")
      + (d.alerts && d.watch ? (d.telegram ? " Telegram alerts are on." : " Telegram alerts are on, but no Telegram chat is linked in Settings → Alerts and Telegram.") : " Telegram alerts are off.") + alert;
    $("#tool-updated").textContent = `${rows.length} of ${d.rows.length} shown`;
    const f = $("#form-structure");
    if (!f.dataset.filled) {
      f.symbols.value = d.symbols.map((x) => x.replace(/\.NS$/, "").replace(/^(.*)\.BO$/, "BSE:$1")).join(" ");
      STRUCTURE_TFS.forEach((tf) => { f["tf_" + tf].checked = d.timeframes.includes(tf); f["alert_" + tf].checked = d.alert_timeframes.includes(tf); });
      f.watch.checked = d.watch || !d.scanned_at; f.alerts.checked = d.alerts; f.kind_bos.checked = d.alert_kinds.includes("bos"); f.kind_choch.checked = d.alert_kinds.includes("choch");
      f.width.value = d.params.width; f.atr_mult.value = d.params.atr_mult; f.atr_period.value = d.params.atr_period; f.confirm.value = d.params.confirm;
      f.dataset.filled = "1";
    }
  }

  const pctCell = (v) => (v == null ? "–" : `${v > 0 ? "+" : ""}${v.toFixed(2)}%`);
  function renderStructureStudy() {
    const r = toolState.structureStudy, box = $("#structure-study-result");
    if (!r) { box.replaceChildren(); return; }
    const hz = String(r.days), base = r.normal[hz];
    const verdict = (v) => h("span", { class: "st-verdict v-" + v.key,
      title: v.z == null ? "" : `${v.z > 0 ? "+" : ""}${v.z} standard errors from any day (counting distinct days)`, text: v.text });
    const row = (g) => { const a = g.after[hz]; return h("tr", { class: g.parent ? "st-sub" : "" },
      h("td", { text: g.name }), h("td", { class: "num", text: a.cases.toLocaleString("en-IN") }), h("td", { class: "num", text: a.days.toLocaleString("en-IN") }),
      h("td", { class: "num", text: a.with_pct == null ? "–" : `${a.with_pct.toFixed(1)}%` }), h("td", { class: "num hint", text: `${base[g.dir].with_pct == null ? "–" : base[g.dir].with_pct.toFixed(1) + "%"}` }),
      h("td", { class: "num " + (a.avg_pct > 0 ? "pos" : a.avg_pct < 0 ? "neg" : ""), text: pctCell(a.avg_pct) }), h("td", { class: "num", text: pctCell(a.median_pct) }),
      h("td", { class: "num neg", text: pctCell(a.worst_pct) }), h("td", { class: "num pos", text: pctCell(a.best_pct) }),
      h("td", { class: "num", text: a.failed_pct == null ? "–" : `${a.failed_pct.toFixed(1)}%` }), h("td", {}, verdict(a.verdict))); };
    const order = ["choch_up", "choch_up_with", "choch_up_against", "choch_up_none", "choch_down", "choch_down_with", "choch_down_against", "choch_down_none", "bos_up", "bos_down"];
    const groups = order.map((k) => r.groups.find((g) => g.key === k)).filter((g) => g && (!g.parent || g.after[hz].cases));
    const all = h("table", {}, h("thead", {}, h("tr", {}, ["Break", "Cases", "Days", "Went that way", "Any day", "Average", "Median", "Worst", "Best", "Back through the level", "Verdict"].map((t, i) => h("th", { class: i ? "num" : "", text: t })))),
      h("tbody", {}, groups.map(row)));
    const horizons = r.horizons;
    const turns = r.groups.filter((g) => g.key === "choch_up" || g.key === "choch_down");
    const byDays = h("table", {}, h("thead", {}, h("tr", {}, h("th", { text: "Days after" }), turns.flatMap((g) => [h("th", { class: "num", text: `${g.name}: went that way` }), h("th", { class: "num", text: "Average" })]))),
      h("tbody", {}, horizons.map((d) => h("tr", {}, h("td", { text: String(d) }), turns.flatMap((g) => { const a = g.after[String(d)]; return [h("td", { class: "num", text: a.with_pct == null ? "–" : `${a.with_pct.toFixed(1)}% (any day ${r.normal[String(d)][g.dir].with_pct.toFixed(1)}%)` }), h("td", { class: "num", text: pctCell(a.avg_pct) })]; })))));
    const recent = r.recent.filter((x) => x.kind === "choch").slice(0, 60);
    const recentTable = h("table", {}, h("thead", {}, h("tr", {}, ["Date", "Stock", "Turn", "Level ₹", "Close ₹", "Weekly trend then", `After ${hz} days`].map((t, i) => h("th", { class: i >= 3 && i !== 5 ? "num" : "", text: t })))),
      h("tbody", {}, recent.map((x) => h("tr", {}, h("td", { text: x.date }), h("td", { text: x.symbol.replace(/\.(NS|BO)$/, "") }), h("td", { class: x.dir === "up" ? "pos" : "neg", text: x.dir === "up" ? "Up" : "Down" }),
        h("td", { class: "num", text: inr2.format(x.level) }), h("td", { class: "num", text: inr2.format(x.close) }), h("td", { text: x.weekly === "up" ? "Up" : x.weekly === "down" ? "Down" : "Not set" }),
        h("td", { class: "num " + ((x.after[hz] || 0) > 0 ? "pos" : (x.after[hz] || 0) < 0 ? "neg" : ""), text: x.after[hz] == null ? "not yet" : pctCell(x.after[hz]) })))));
    box.replaceChildren(
      h("p", { class: "hint", text: `${r.title}: ${r.stocks} stocks. ${r.note}` + (r.skipped.length ? ` Skipped: ${r.skipped.join(", ")}.` : "") }),
      h("h3", { text: `${hz} days after the break` }), h("div", { class: "scroll tall" }, all),
      h("h3", { text: "Changes of character by days after" }), h("div", { class: "scroll" }, byDays),
      h("details", {}, h("summary", { text: `Latest changes of character (${recent.length})` }), h("div", { class: "scroll" }, recentTable)));
  }

  async function pollStructureStudy() {
    const id = toolState.structureJob; if (!id) return;
    try {
      const job = await api(`/jobs/${id}`);
      if (job.status === "done") { toolState.structureJob = null; toolState.structureStudy = job.result; $("#structure-study-status").textContent = ""; $("#structure-study-stop").hidden = true; renderStructureStudy(); return; }
      if (job.status === "error" || job.status === "stopped") { toolState.structureJob = null; $("#structure-study-stop").hidden = true; $("#structure-study-status").textContent = `Not finished: ${job.error || job.status}`; return; }
      const p = job.progress || {};
      $("#structure-study-status").textContent = p.total ? `Day candles loaded for ${p.done} of ${p.total} stocks… (the first run takes a minute or two)` : "Waiting for its turn…";
    } catch (err) { toolState.structureJob = null; $("#structure-study-status").textContent = `Lost track of the study: ${err.message}`; return; }
    setTimeout(pollStructureStudy, 1500);
  }

  function startStructureTool() {
    const view = $("#form-structure-view");
    view.q.addEventListener("input", renderStructure); view.only.addEventListener("change", renderStructure); view.addEventListener("submit", (e) => e.preventDefault());
    $("#structure-scan").addEventListener("click", async (e) => {
      busy(e.target, true, "Reading…");
      try { await api("/structure/scan", { method: "POST" }); for (let i = 0; i < 60; i++) { await new Promise((r) => setTimeout(r, 3000)); await loadTool("structure"); if (!toolState.structure.busy) break; } } catch (err) { showError("#tool-error", err); }
      busy(e.target, false);
    });
    $("#structure-from-chart").addEventListener("click", async () => {
      try {
        const items = (await api("/md/watchlist")).items.filter((x) => x.venue === "india").map((x) => x.symbol.replace(/^IDX:/, ""));
        const f = $("#form-structure"), have = f.symbols.value.split(/[\s,]+/).filter(Boolean);
        f.symbols.value = [...new Set([...have, ...items])].join(" ");
        $("#structure-saved").textContent = items.length ? `${items.length} added from the chart watchlist. Press Save.` : "The chart watchlist has no NSE or BSE symbols.";
      } catch (err) { showError("#tool-error", err); }
    });
    $("#form-structure").addEventListener("submit", async (e) => {
      e.preventDefault(); const f = e.target;
      const pick = (prefix) => STRUCTURE_TFS.filter((tf) => f[prefix + tf].checked);
      try {
        toolState.structure = await api("/structure", { method: "PUT", body: { symbols: f.symbols.value, timeframes: pick("tf_"), alert_timeframes: pick("alert_"),
          alert_kinds: [f.kind_bos.checked ? "bos" : null, f.kind_choch.checked ? "choch" : null].filter(Boolean), alerts: f.alerts.checked, watch: f.watch.checked,
          params: { width: Number(f.width.value), atr_mult: Number(f.atr_mult.value), atr_period: Number(f.atr_period.value), confirm: f.confirm.value } } });
        showError("#tool-error", null); f.dataset.filled = ""; renderStructure();
        $("#structure-saved").textContent = "Saved. Press Read now to read the list at once (it is read by itself as candles close).";
      } catch (err) { showError("#tool-error", err); }
    });
    $("#form-structure-study").addEventListener("submit", async (e) => {
      e.preventDefault(); const f = e.target, p = $("#form-structure");
      try {
        const { job } = await api("/structure/study", { method: "POST", body: { source: f.source.value, years: Number(f.years.value), days: Number(f.days.value),
          params: { width: Number(p.width.value), atr_mult: Number(p.atr_mult.value), atr_period: Number(p.atr_period.value), confirm: p.confirm.value } } });
        toolState.structureJob = job.id; toolState.structureStudy = null; renderStructureStudy(); $("#structure-study-stop").hidden = false;
        $("#structure-study-status").textContent = "Starting…"; pollStructureStudy();
      } catch (err) { $("#structure-study-status").textContent = `Not started: ${err.message}`; }
    });
    $("#structure-study-stop").addEventListener("click", async () => { if (toolState.structureJob) { try { await api(`/jobs/${toolState.structureJob}/stop`, { method: "POST" }); } catch (err) { /* finishes anyway */ } } });
  }

  // The option OI map and the crypto liquidation map live in static/oimap.js, loaded the first time one opens.
  const oiTool = { mod: null };
  const flowTool = { mod: null };
  const indexFlowTool = { mod: null };
  function showOiTool(name) {
    if (name !== "orderflow" && flowTool.mod) flowTool.mod.hide();
    if (name !== "indexflow" && indexFlowTool.mod) indexFlowTool.mod.hide();
    if (name === "indexflow") {
      if (oiTool.mod) oiTool.mod.hide();
      import("/static/indexflow.js").then((mod) => { indexFlowTool.mod = mod; return mod.mount($("#tool-indexflow")); })
        .catch((err) => { $("#tool-indexflow").replaceChildren(h("div", { class: "error", text: "This tool did not load: " + err.message })); });
      return;
    }
    if (name === "orderflow") {
      if (oiTool.mod) oiTool.mod.hide();
      import("/static/orderflow.js").then((mod) => { flowTool.mod = mod; return mod.mount($("#tool-orderflow")); })
        .catch((err) => { $("#tool-orderflow").replaceChildren(h("div", { class: "error", text: "This tool did not load: " + err.message })); });
      return;
    }
    if (name !== "oimap" && name !== "liqmap") { if (oiTool.mod) oiTool.mod.hide(); return; }
    import("/static/oimap.js").then((mod) => { oiTool.mod = mod; if (name !== "oimap") mod.hide(); return name === "oimap" ? mod.mountOI($("#tool-oimap")) : mod.mountLiq($("#tool-liqmap")); })
      .catch((err) => { $("#tool-" + name).replaceChildren(h("div", { class: "error", text: "This tool did not load: " + err.message })); });
  }

  async function loadTool(name) {
    if (name === "oimap" || name === "liqmap" || name === "orderflow" || name === "indexflow") { showError("#tool-error", null); return; }
    const paths = { deals: () => { const f = $("#form-deals"); return `/tools/deals?days=${f.days.value}&min_value=${Number(f.min_value.value) || 0}`; },
      drift: () => `/tools/drift?min_move=${Number($("#form-drift").min_move.value) || 4}`, compass: () => `/tools/rotation?period=${toolState.compassPeriod}`, radar: () => "/tools/radar",
      orders: () => { const f = $("#form-orders"); return `/order-wins?days=${f.days.value}&all=${f.only.value === "everything"}`; }, structure: () => "/structure" };
    try { toolState[name] = await api(paths[name]()); } catch (err) { showError("#tool-error", err); return; }
    showError("#tool-error", null);
    ({ deals: renderDeals, drift: renderDrift, compass: drawCompass, radar: renderRadar, orders: renderOrders, structure: renderStructure })[name]();
  }

  function showTool(name) {
    toolState.tool = name;
    $$("#tool-pick button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.tool === name)));
    $$("#tab-tools .tool").forEach((s) => { s.hidden = s.id !== "tool-" + name; });
    showOiTool(name);
    loadTool(name);
  }

  function startMarketTools() {
    $$("#heat-period button").forEach((b) => b.addEventListener("click", () => { pulseState.period = b.dataset.period; $$("#heat-period button").forEach((x) => x.setAttribute("aria-pressed", String(x === b))); renderHeat(); }));
    $$("#heat-what button").forEach((b) => b.addEventListener("click", () => { pulseState.what = b.dataset.what; $$("#heat-what button").forEach((x) => x.setAttribute("aria-pressed", String(x === b))); renderHeat(); }));
    $$("#tool-pick button").forEach((b) => b.addEventListener("click", () => showTool(b.dataset.tool)));
    $$("#compass-period button").forEach((b) => b.addEventListener("click", () => { toolState.compassPeriod = b.dataset.period; $$("#compass-period button").forEach((x) => x.setAttribute("aria-pressed", String(x === b))); loadTool("compass"); }));
    $("#compass-more").addEventListener("toggle", () => { if ($("#compass-more").open) drawCompassChart(); });
    $("#compass-trails").addEventListener("change", drawCompassChart);
    const deals = $("#form-deals"); deals.days.addEventListener("change", () => loadTool("deals")); deals.min_value.addEventListener("change", () => loadTool("deals")); deals.q.addEventListener("input", renderDeals);
    deals.addEventListener("submit", (e) => e.preventDefault());
    const drift = $("#form-drift"); drift.min_move.addEventListener("change", () => loadTool("drift")); drift.only.addEventListener("change", renderDrift); drift.addEventListener("submit", (e) => e.preventDefault());
    const orders = $("#form-orders"); orders.days.addEventListener("change", () => loadTool("orders")); orders.only.addEventListener("change", () => loadTool("orders")); orders.q.addEventListener("input", renderOrders); orders.addEventListener("submit", (e) => e.preventDefault());
    $("#orders-scan").addEventListener("click", async (e) => {
      busy(e.target, true, "Checking…");
      try { await api("/order-wins/scan", { method: "POST" }); for (let i = 0; i < 40; i++) { await new Promise((r) => setTimeout(r, 3000)); await loadTool("orders"); if (!toolState.orders.busy) break; } } catch (err) { showError("#tool-error", err); }
      busy(e.target, false);
    });
    $("#orders-send").addEventListener("click", async (e) => {
      busy(e.target, true, "Sending…");
      try { const out = await api("/order-wins/send", { method: "POST" }); $("#orders-saved").textContent = out.sent ? `${out.orders} order wins sent.` : `Not sent: ${out.error}.`; await loadTool("orders"); } catch (err) { showError("#tool-error", err); }
      busy(e.target, false);
    });
    $("#orders-on").addEventListener("change", async (e) => {
      const on = e.target.checked; $("#orders-on-text").textContent = on ? "On" : "Off";
      try { await api("/settings", { method: "PUT", body: { order_scan: on } }); await loadState(); loadTool("orders"); }
      catch (err) { e.target.checked = !on; $("#orders-on-text").textContent = on ? "Off" : "On"; showError("#tool-error", err); }
    });
    $("#form-orders-settings").addEventListener("submit", async (e) => {
      e.preventDefault(); const f = e.target;
      try {
        await api("/settings", { method: "PUT", body: { order_scan_evening: f.order_scan_evening.value, order_scan_morning: f.order_scan_morning.value, order_scan_min_pct: Number(f.order_scan_min_pct.value) || 0, order_scan_ai: f.order_scan_ai.checked } });
        await loadState(); $("#orders-saved").textContent = "Saved."; loadTool("orders");
      } catch (err) { showError("#tool-error", err); }
    });
    startStructureTool();
    const radarForm = $("#form-radar"); radarForm.q.addEventListener("input", renderRadar); radarForm.only.addEventListener("change", renderRadar); radarForm.addEventListener("submit", (e) => e.preventDefault());
    if (!$("#tab-markets").hidden) refreshPulse();
    setInterval(() => {
      if (document.hidden || !state.app.session.open) return;
      if (!$("#tab-markets").hidden) refreshPulse();
      if (!$("#tab-tools").hidden && toolState.tool !== "compass") loadTool(toolState.tool);
    }, 120000);
  }

  // -- trend rule ------------------------------------------------------------------------------

  function trendRuleEditor(box) {
    const rule = state.app.settings.trend_rule, methods = state.app.trend_methods;
    const field = (key, label, step) => h("label", {}, label, h("input", { type: "number", name: key, value: rule[key], step: step || 1 }));
    const method = h("select", { name: "method" }, Object.entries(methods).map(([k, label]) => h("option", { value: k, text: label })));
    method.value = rule.method;
    const groups = {
      ma: [field("fast", "Fast average (days)"), field("slow", "Slow average (days)")],
      price_ma: [field("period", "Average (days)"), field("band_pct", "Sideways band ±%", 0.1)],
      supertrend: [field("st_period", "ATR period"), field("st_multiplier", "Multiplier", 0.1)],
      return: [field("lookback", "Look back (days)"), field("threshold_pct", "Move needed %", 0.1)],
    };
    const fields = h("div", { class: "row" });
    const draw = () => fields.replaceChildren(...groups[method.value]);
    method.addEventListener("change", draw); draw();
    const out = h("p", { class: "hint", text: "Now: " + (board.trendText || "") });
    const fail = h("div", {});
    const save = h("button", { type: "button", class: "primary", text: "Apply to all boards", onclick: async () => {
      const body = { ...rule, method: method.value };
      $$("input", fields).forEach((input) => { body[input.name] = Number(input.value); });
      fail.replaceChildren();
      try {
        const r = await api("/trend-rule", { method: "PUT", body });
        state.app.settings.trend_rule = r.rule; board.trendText = r.text; out.textContent = "Now: " + r.text;
        refreshSectors(); refreshIndices();
      } catch (err) { fail.replaceChildren(h("div", { class: "error", text: err.message })); }
    } });
    box.replaceChildren(h("h3", { text: "How a trend is decided" }), h("p", { class: "hint", text: "One rule for every card on the Markets and Indices boards, and for each stock's trend. It is worked out on daily candles." }),
      h("div", { class: "row" }, h("label", {}, "Method", method)), fields, h("div", { class: "row" }, save), out, fail);
  }
  $$(".trend-rule-btn").forEach((button) => button.addEventListener("click", () => {
    const box = button.closest(".tab").querySelector(".trend-rule");
    box.hidden = !box.hidden;
    if (!box.hidden) trendRuleEditor(box);
  }));

  // -- Indices board (Nifty and BSE) --------------------------------------------------------------

  const ib = { cards: [], group: "all", filter: "all", sort: "", open: null, chart: null, interval: "1d", detail: null };

  function renderIndexBoard() {
    let list = ib.cards.filter((c) => (ib.group === "all" || c.group === ib.group) && (ib.filter === "all" || c.trend === ib.filter));
    if (ib.sort) list = list.slice().sort((a, b) => (b[ib.sort] ?? -1e9) - (a[ib.sort] ?? -1e9));
    $("#index-cards").replaceChildren(...(list.length ? list.map((c) => boardCard(c, () => openIndex(c.id), c.has_list === false ? `${c.group} · level only` : `${c.group} · ${c.stocks || "?"} stocks`))
      : [h("p", { class: "hint", text: "No index matches this filter." })]));
  }

  async function refreshIndices() {
    if ($("#tab-indices").hidden) return;
    let data;
    try { data = await api("/indices"); } catch (err) { showError("#index-error", err); return; }
    showError("#index-error", null);
    ib.cards = data.indices; board.trendText = data.trend_text;
    const fromKite = data.indices.filter((c) => c.source === "Kite").length;
    $("#index-updated").textContent = `${data.indices.length} indices · ${fromKite ? `${fromKite} from Kite` : "Kite not logged in: levels from Yahoo where it has them"} · as of ${data.updated_ist} IST`;
    if (ib.open) loadIndex(ib.open, false); else renderIndexBoard();
  }

  function openIndex(id) {
    ib.open = id; $("#index-board").hidden = true; $("#index-detail").hidden = false; window.scrollTo({ top: 0 });
    loadIndex(id, true);
  }
  $("#index-back").addEventListener("click", () => {
    ib.open = null; if (ib.chart) { ib.chart.remove(); ib.chart = null; }
    $("#index-detail").hidden = true; $("#index-board").hidden = false; refreshIndices();
  });
  $$("#index-group button").forEach((b) => b.addEventListener("click", () => { ib.group = b.dataset.group; $$("#index-group button").forEach((x) => x.setAttribute("aria-pressed", String(x === b))); renderIndexBoard(); }));
  $$("#index-filter button").forEach((b) => b.addEventListener("click", () => { ib.filter = b.dataset.filter; $$("#index-filter button").forEach((x) => x.setAttribute("aria-pressed", String(x === b))); renderIndexBoard(); }));
  $("#index-sort").addEventListener("change", (event) => { ib.sort = event.target.value; renderIndexBoard(); });
  $$("#index-interval button").forEach((b) => b.addEventListener("click", () => { ib.interval = b.dataset.interval; $$("#index-interval button").forEach((x) => x.setAttribute("aria-pressed", String(x === b))); drawIndexChart(); }));
  $("#index-search").addEventListener("input", () => { if (ib.detail) renderIndexStocks(ib.detail); });

  async function loadIndex(id, redraw) {
    let d;
    try { d = await api("/indices/" + encodeURIComponent(id)); } catch (err) { showError("#index-detail-error", err); return; }
    ib.detail = d;
    $("#index-title").textContent = d.name;
    $("#index-trend").replaceWith(Object.assign(trendBadge(d.trend), { id: "index-trend" }));
    $("#index-source").textContent = d.kite_name ? `Kite: ${d.kite_name}` : d.source ? `Levels from ${d.source}` : "No level data yet";
    const tile = (k, v) => h("div", { class: "tile" }, h("div", { class: "k", text: k }), h("div", { class: "v " + tone(v), text: v == null ? "–" : pct(v) }));
    $("#index-tiles").replaceChildren(h("div", { class: "tile" }, h("div", { class: "k", text: "Level" }), h("div", { class: "v", text: d.value ? inr2.format(d.value) : "–" })),
      tile("Today", d.change_1d), tile("1 week", d.change_1w), tile("1 month", d.change_1m), tile("1 year", d.change_1y));
    $("#index-weights").textContent = d.group === "BSE" && !d.stocks.length ? "BSE's stock list for this index has not loaded yet (it is read once a day from bseindia.com)."
      : `${d.stocks.length} stocks from ${d.group === "BSE" ? "BSE's market data" : "NSE's list"} · weights: ${d.weights} · prices: ${d.quote_source || "loading"}. Click a stock for its details.`;
    renderIndexStocks(d);
    if (redraw) drawIndexChart();
  }

  async function drawIndexChart() {
    const d = ib.detail; if (!d) return;
    const note = $("#index-chart-note");
    let candlesData = d.candles, source = d.source;
    if (ib.interval !== "1d" || d.kite_name) {
      try {
        const r = await api(`/chart?symbol=IDX:${encodeURIComponent(d.id)}&interval=${ib.interval}`);
        candlesData = r.candles; source = r.source;
      } catch (err) {
        if (ib.interval !== "1d") { note.textContent = err.message; return; }
      }
    }
    note.textContent = `${state.app.intervals[ib.interval]} candles · ${source || "no data"}${source && source.startsWith("built") ? " (Kite and Yahoo have no feed for this index)" : ""}`;
    if (ib.chart) ib.chart.remove();
    ib.chart = LightweightCharts.createChart($("#index-chart"), { ...chartOptions(400), timeScale: { borderColor: cssVar("--line"), timeVisible: ib.interval !== "1d" } });
    const series = candleSeries(ib.chart); series.setData(candlesData || []);
    const show = Math.min((candlesData || []).length, 160);
    ib.chart.timeScale().setVisibleLogicalRange({ from: (candlesData || []).length - show, to: (candlesData || []).length + 3 });
    ib.chart.subscribeCrosshairMove((param) => { const c = param.seriesData && param.seriesData.get(series); $("#index-ohlc").textContent = c ? `O ${inr2.format(c.open)}   H ${inr2.format(c.high)}   L ${inr2.format(c.low)}   C ${inr2.format(c.close)}` : ""; });
  }

  function renderIndexStocks(d) {
    const q = $("#index-search").value.trim().toUpperCase();
    const rows = d.stocks.filter((r) => !q || r.symbol.includes(q) || (r.name || "").toUpperCase().includes(q));
    const cell = (v, cls) => h("td", { class: "num " + (cls || ""), text: v });
    $("#index-stocks").replaceChildren(h("table", {},
      h("thead", {}, h("tr", {}, ["Stock", "Company", "Industry", "Price ₹", "Today", "Day range ₹", "Volume", "Mkt cap", "P/E", "ROE %", "Weight", "Contribution"]
        .map((t, i) => h("th", { class: i >= 3 ? "num" : null, text: t })))),
      h("tbody", {}, rows.map((r) => h("tr", {},
        h("td", {}, h("button", { type: "button", class: "linkish", text: r.symbol.replace(/\.(NS|BO)$/, ""), onclick: () => openStock(r.symbol) })),
        h("td", { text: r.name, style: "white-space:normal;min-width:160px" }), h("td", { text: r.industry }),
        cell(r.price == null ? "–" : inr2.format(r.price)), cell(r.change_1d == null ? "–" : pct(r.change_1d), tone(r.change_1d)),
        cell(r.low != null && r.high != null ? `${inr2.format(r.low)} – ${inr2.format(r.high)}` : "–"), cell(r.volume ? inr.format(r.volume) : "–"),
        cell(crore(r.market_cap)), cell(num(r.pe, 1)), cell(num(r.roe, 1)), cell(r.weight_pct.toFixed(2) + "%"),
        cell(r.contribution_1d == null ? "–" : (r.contribution_1d > 0 ? "+" : "") + r.contribution_1d.toFixed(3) + " pts", tone(r.contribution_1d)))))));
  }
  setInterval(() => { if (!$("#tab-indices").hidden && !document.hidden && state.app.session.open) refreshIndices(); }, 60000);

  // -- one stock: quote, technicals, fundamentals ------------------------------------------------

  const sd = { chart: null, symbol: null };
  async function openStock(symbol) {
    const dialog = $("#stock-dialog"), body = $("#sd-body");
    sd.symbol = symbol;
    $("#sd-title").textContent = symbol.replace(/\.(NS|BO)$/, "");
    body.replaceChildren(h("p", { class: "hint", text: "Loading quote, technicals and fundamentals…" }));
    if (!dialog.open) dialog.showModal();
    let d;
    try { d = await api("/stock?symbol=" + encodeURIComponent(symbol)); } catch (err) { body.replaceChildren(h("div", { class: "error", text: err.message })); return; }
    const facts = (pairs) => h("div", { class: "facts" }, pairs.filter(([, v]) => v !== undefined).map(([k, v]) => h("div", {}, h("span", { text: k }), h("b", { text: v == null || v === "" ? "–" : v }))));
    const q = d.quote || {}, t = d.technicals || {}, f = d.fundamentals || {}, L = state.app.fundamental_labels;
    const chartBox = h("div", { class: "tvchart short" });
    const title = (f.name ? `${f.name} · ` : "") + [d.industry || f.industry, ...(d.sectors || [])].filter(Boolean).join(" · ");
    body.replaceChildren(
      h("p", { class: "hint", text: title }),
      h("div", { class: "tiles" },
        h("div", { class: "tile" }, h("div", { class: "k", text: "Last price" }), h("div", { class: "v", text: q.last ? rupees(q.last, 2) : "–" }), h("div", { class: "s", text: d.quote_source || "" })),
        h("div", { class: "tile" }, h("div", { class: "k", text: "Today" }), h("div", { class: "v " + tone(q.change_pct), text: q.change_pct == null ? "–" : pct(q.change_pct) })),
        h("div", { class: "tile" }, h("div", { class: "k", text: "Trend" }), h("div", { class: "v" }, trendBadge(t.trend || "–"))),
        h("div", { class: "tile" }, h("div", { class: "k", text: "Market cap" }), h("div", { class: "v", text: crore(f.market_cap) })),
        h("div", { class: "tile" }, h("div", { class: "k", text: "P/E" }), h("div", { class: "v", text: num(f.pe, 1) }))),
      chartBox,
      h("h3", { text: "Today (quote)" }),
      facts([["Open", q.open && inr2.format(q.open)], ["High", q.high && inr2.format(q.high)], ["Low", q.low && inr2.format(q.low)], ["Previous close", q.prev_close && inr2.format(q.prev_close)],
        ["Volume", q.volume && inr.format(q.volume)], ["Average price", q.average_price && inr2.format(q.average_price)],
        ["Lower circuit", q.lower_circuit && inr2.format(q.lower_circuit)], ["Upper circuit", q.upper_circuit && inr2.format(q.upper_circuit)],
        ["Buy quantity", q.buy_quantity && inr.format(q.buy_quantity)], ["Sell quantity", q.sell_quantity && inr.format(q.sell_quantity)]]),
      h("h3", { text: `Technicals (${d.technicals_source || "no candles"})` }),
      facts([["RSI (14)", num(t.rsi14, 1)], ["MACD", t.macd_state], ["ADX (14)", num(t.adx14, 1)], ["Direction", t.di_state], ["Supertrend (10, 3)", t.supertrend],
        ["ATR (14) % of price", num(t.atr14_pct)], ["SMA 20", t.sma20 && `${inr2.format(t.sma20)} (${pct(t.vs_sma20)})`], ["SMA 50", t.sma50 && `${inr2.format(t.sma50)} (${pct(t.vs_sma50)})`],
        ["SMA 200", t.sma200 && `${inr2.format(t.sma200)} (${pct(t.vs_sma200)})`], ["52-week high", t.high_52w && `${inr2.format(t.high_52w)} (${pct(t.from_high_52w)})`],
        ["52-week low", t.low_52w && `${inr2.format(t.low_52w)} (${pct(t.from_low_52w)})`], ["1 week", t.return_1w != null ? pct(t.return_1w) : null], ["1 month", t.return_1m != null ? pct(t.return_1m) : null],
        ["3 months", t.return_3m != null ? pct(t.return_3m) : null], ["6 months", t.return_6m != null ? pct(t.return_6m) : null], ["1 year", t.return_1y != null ? pct(t.return_1y) : null]]),
      h("h3", { text: "Fundamentals (Yahoo Finance; Kite's API has none)" }),
      Object.keys(f).length ? facts(Object.entries(L).map(([k, label]) => [label, f[k] == null ? null : (k === "market_cap" || k === "revenue" ? crore(f[k]) : num(f[k]))]))
        : h("p", { class: "hint", text: "No fundamentals available for this company from the feed." }),
      h("h3", { text: "Financial statements (company filings on NSE)" }),
      h("div", { id: "fin-box" }, h("p", { class: "hint", text: "Loading…" })));
    loadFinancials(symbol, "");
    if (sd.chart) sd.chart.remove();
    sd.chart = LightweightCharts.createChart(chartBox, { ...chartOptions(280), timeScale: { borderColor: cssVar("--line"), timeVisible: false } });
    try {
      const r = await api("/chart?symbol=" + encodeURIComponent(symbol) + "&interval=1d");
      const series = candleSeries(sd.chart); series.setData(r.candles);
      sd.chart.timeScale().setVisibleLogicalRange({ from: r.candles.length - 120, to: r.candles.length + 2 });
    } catch (err) { chartBox.replaceChildren(h("p", { class: "hint", text: err.message })); }
  }
  // -- one stock: financial statements from the exchange filings ------------------------------

  const fin = { tab: "quarterly", timer: null, data: null, sort: { key: "market_cap", dir: -1 } };
  const FIN_TABS = [["quarterly", "Quarterly results"], ["profit_loss", "Profit & loss"], ["balance_sheet", "Balance sheet"],
    ["cash_flow", "Cash flow"], ["ratios", "Ratios"], ["peers", "Peers"]];
  function finValue(v, kind) {
    if (v == null) return "–";
    if (kind === "money") return Math.abs(v) >= 100 ? inr.format(Math.round(v)) : inr2.format(v);
    if (kind === "days") return inr.format(Math.round(v));
    if (kind === "pct") return v.toFixed(1);
    return inr2.format(v);
  }
  function finTable(t) {
    if (!t || !t.columns.length) return h("p", { class: "hint", text: "Not in the filings read so far." });
    return h("div", { class: "scroll" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", { text: t.rows.some((r) => r.kind === "money") ? "₹ crore" : "" }), t.columns.map((c) => h("th", { class: "num", text: c })))),
      h("tbody", {}, t.rows.map((r) => h("tr", {}, h("td", { text: r.label }),
        r.values.map((v) => h("td", { class: "num" + (r.kind === "pct" && r.key.endsWith("growth") ? " " + tone(v) : ""), text: finValue(v, r.kind) })))))));
  }
  function finPeers(p) {
    const box = h("div", {});
    if (!p || !p.rows.length) return h("p", { class: "hint", text: "No industry for this stock in the NSE index lists the desk reads, so no peers." });
    box.append(h("p", { class: "hint", text: `${p.industry}: ${p.count} companies in the desk's index lists, the biggest ${Math.min(p.rows.length, 12)} shown. Figures are Yahoo Finance's trailing twelve months, the same source for every company so they compare fairly.` }));
    const grid = h("div", { class: "scroll" }); box.append(grid);
    sortableTable(grid, [
      { key: "symbol", label: "Stock", cell: (r) => (r.this ? h("b", { text: r.symbol.replace(/\.(NS|BO)$/, "") }) : stockLink(r.symbol)) },
      { key: "name", label: "Company" }, { key: "price", label: "Price ₹", num: true, cell: (r) => (r.price == null ? "–" : inr2.format(r.price)) },
      { key: "market_cap", label: "Market cap", num: true, cell: (r) => crore(r.market_cap) }, { key: "pe", label: "P/E", num: true, cell: (r) => num(r.pe, 1) },
      { key: "pb", label: "P/B", num: true, cell: (r) => num(r.pb, 1) }, { key: "roe", label: "ROE %", num: true, cell: (r) => num(r.roe, 1) },
      { key: "net_margin", label: "Net margin %", num: true, cell: (r) => num(r.net_margin, 1) },
      { key: "sales_growth", label: "Sales growth %", num: true, cell: (r) => num(r.sales_growth, 1), tone: (r) => r.sales_growth },
      { key: "profit_growth", label: "Profit growth %", num: true, cell: (r) => num(r.profit_growth, 1), tone: (r) => r.profit_growth },
      { key: "dividend_yield", label: "Dividend yield %", num: true, cell: (r) => num(r.dividend_yield, 2) }], p.rows, fin.sort);
    return box;
  }
  function renderFinancials(symbol) {
    const box = $("#fin-box"), d = fin.data; if (!box || !d || sd.symbol !== symbol) return;
    const s = d.summary || {};
    const status = d.state === "loading" ? `Reading the company's results filings from NSE${d.total ? ` (${d.done} of ${d.total})` : ""}… a company seen for the first time takes about half a minute.`
      : d.note || (d.available ? `From the quarterly results filed on NSE. Latest quarter ${s.latest_quarter}${s.audited ? ` (${s.audited.toLowerCase()})` : ""}.` : "");
    const basis = h("select", { "aria-label": "Results basis", onchange: (e) => { fin.data = null; loadFinancials(symbol, e.target.value); } },
      (d.bases && d.bases.length ? d.bases : [d.basis || "consolidated"]).map((b) => h("option", { value: b, text: b === "consolidated" ? "Consolidated (group)" : "Standalone (company only)", selected: b === d.basis })));
    const refresh = h("button", { type: "button", text: "Refresh", title: "Read NSE's list of filings again",
      onclick: async () => { try { await api("/financials/refresh", { method: "POST", body: { symbol, basis: d.basis || "" } }); } catch (err) { /* shown on next load */ } loadFinancials(symbol, d.basis || ""); } });
    const tabs = h("div", { class: "seg fin-tabs", role: "group", "aria-label": "Statement" }, FIN_TABS.map(([key, name]) =>
      h("button", { type: "button", "aria-pressed": String(fin.tab === key), text: name, onclick: () => { fin.tab = key; renderFinancials(symbol); } })));
    const tile = (k, v, sub) => h("div", { class: "tile" }, h("div", { class: "k", text: k }), h("div", { class: "v", text: v }), sub ? h("div", { class: "s", text: sub }) : null);
    const pc = (v) => (v == null ? "–" : pct(v));
    const tiles = d.available ? h("div", { class: "tiles" },
      tile("Market cap", crore(s.market_cap), s.price ? `at ₹${inr2.format(s.price)}` : "no price yet"),
      tile("P/E", num(s.pe, 1), "on last 4 quarters' profit"), tile("Price / book", num(s.pb, 2)),
      tile("ROE %", num(s.roe, 1), "last full year"),
      d.bank ? tile("ROA %", num(s.roa, 2)) : tile("ROCE %", num(s.roce, 1), "last full year"),
      d.bank ? tile("Net NPA %", num(s.net_npa_pct, 2), s.gross_npa_pct != null ? `gross ${num(s.gross_npa_pct, 2)}%` : "") : tile("Debt / equity", num(s.debt_equity, 2)),
      tile(d.bank ? "Revenue (4 quarters)" : "Sales (4 quarters)", crore(s.sales_ttm)), tile("Profit (4 quarters)", crore(s.profit_ttm)),
      tile(`${s.latest_quarter || "Latest"} ${d.bank ? "revenue" : "sales"} vs year ago`, pc(s.quarter_sales_yoy)), tile(`${s.latest_quarter || "Latest"} profit vs year ago`, pc(s.quarter_profit_yoy))) : null;
    const body = fin.tab === "peers" ? finPeers(d.peers) : d.available ? finTable(d[fin.tab])
      : h("p", { class: "hint", text: d.state === "loading" ? "" : "No statements yet." });
    box.replaceChildren(h("div", { class: "row inline" }, basis, refresh), h("p", { class: "hint", text: status }), tiles || "", tabs, body,
      fin.tab === "ratios" || fin.tab === "balance_sheet" || fin.tab === "cash_flow" ? h("p", { class: "hint", text:
        "Years end in March. The balance sheet is filed every six months (March and September), the cash flow with it. Ratios are worked out from these filings: return on equity on average shareholders' equity, return on capital employed is profit before interest and tax on equity plus borrowings." }) : "");
  }
  async function loadFinancials(symbol, basis) {
    clearTimeout(fin.timer);
    try { fin.data = await api(`/financials?symbol=${encodeURIComponent(symbol)}&basis=${encodeURIComponent(basis || "")}`); }
    catch (err) { const box = $("#fin-box"); if (box && sd.symbol === symbol) box.replaceChildren(h("div", { class: "error", text: err.message })); return; }
    renderFinancials(symbol);
    if (fin.data.state === "loading" && $("#stock-dialog").open && sd.symbol === symbol) fin.timer = setTimeout(() => loadFinancials(symbol, fin.data.basis || basis), 2500);
  }

  $("#sd-close").addEventListener("click", () => $("#stock-dialog").close());
  $("#stock-dialog").addEventListener("click", (event) => { if (event.target.id === "stock-dialog") event.target.close(); });
  $("#sd-chart").addEventListener("click", () => {
    $("#stock-dialog").close(); setChartView("classic"); selectTab("charts");
    chartView("classic").then((mod) => mod.openSymbol(sd.symbol.replace(/\.NS$/, ""))).catch(() => { /* shown in the chart's place */ });
  });
  $("#sd-trade").addEventListener("click", () => { $("#stock-dialog").close(); $("#form-order").symbol.value = sd.symbol.replace(/\.NS$/, ""); selectTab("trade"); });

  // -- AI scan: every stock of an index against every strategy ------------------------------------------------

  const VERDICT_TONE = { "Beats buy and hold": "good", Works: "good", "Could be luck": "warn", Fragile: "warn",
    "Below a fixed deposit": "warn", "Too few trades": "warn", "Loses money": "bad" };
  const scanState = { options: null, job: null, result: null, chart: null };
  const chance = (p) => (p == null ? "–" : p >= 0.995 ? ">99%" : Math.round(p * 100) + "%");

  function scanEstimate() {
    const form = $("#form-scan"), o = scanState.options;
    if (!o) return;
    const index = o.indices.find((x) => x.id === form.index.value);
    const stocks = index ? index.stocks : 0, settings = o.settings[form.depth.value] || 0;
    const runs = stocks * settings, minutes = Math.max(1, Math.round(runs * 0.035 / o.workers / 60 + stocks * 0.6 / 60));
    const each = stocks ? Number(form.capital.value || 0) / stocks : 0;
    $("#scan-estimate").textContent = stocks
      ? `${stocks} stocks × ${settings} strategy settings = ${inr.format(runs)} backtests on day candles, about ${minutes} minute${minutes > 1 ? "s" : ""} (prices are saved, so a second scan of the same dates loads faster). ₹${inr.format(Math.round(each))} goes to each stock${each < 10000 ? ": too little, use at least ₹10,000 a stock" : ""}.`
      : "This index's stock list has not loaded yet. Open Indices, wait a moment and come back.";
  }

  async function startAiScan() {
    const form = $("#form-scan");
    try { scanState.options = await api("/scan/options"); } catch (err) { showError("#scan-error", err); return; }
    const o = scanState.options;
    const groups = {};
    o.indices.forEach((x) => { (groups[x.group] = groups[x.group] || []).push(x); });
    form.index.replaceChildren(...Object.entries(groups).map(([group, list]) => h("optgroup", { label: group },
      list.map((x) => h("option", { value: x.id, text: `${x.name}${x.stocks ? ` (${x.stocks})` : ""}` })))));
    form.index.value = o.indices.some((x) => x.id === "nifty50") ? "nifty50" : (o.indices[0] || {}).id;
    form.depth.replaceChildren(...Object.entries(o.depths).map(([k, label]) => h("option", { value: k, text: `${label} (${o.settings[k]} settings)` })));
    form.depth.value = "standard";
    const today = state.app.today, from = new Date(today); from.setFullYear(from.getFullYear() - 10);
    form.start.value = from.toISOString().slice(0, 10); form.end.value = today;
    form.slippage_bps.value = state.app.settings.slippage_bps ?? 5;
    const fitCapital = () => { const x = o.indices.find((i) => i.id === form.index.value); form.capital.value = Math.max(1000000, (x ? x.stocks : 50) * 20000); };
    fitCapital();
    form.index.addEventListener("change", () => { fitCapital(); scanEstimate(); });
    form.addEventListener("input", scanEstimate);
    scanEstimate();
    $("#scan-stop").addEventListener("click", async () => {
      if (!scanState.job) return;
      try { await api(`/jobs/${scanState.job}/stop`, { method: "POST" }); $("#scan-stop").disabled = true; } catch (err) { showError("#scan-error", err); }
    });
    $("#scan-download").addEventListener("click", async () => {
      if (!scanState.result) return;
      const button = $("#scan-download"); busy(button, true, "Preparing…");
      try { await download(scanState.result.workbook.replace(/^\/api/, ""), "ai-strategy-scan.xlsx"); } catch (err) { showError("#scan-error", err); }
      busy(button, false);
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = $("button[type=submit]", form); showError("#scan-error", null); busy(button, true, "Starting…");
      try {
        const { job } = await api("/scan", { method: "POST", body: { index: form.index.value, start: form.start.value, end: form.end.value,
          capital: Number(form.capital.value), depth: form.depth.value, oos_pct: Number(form.oos_pct.value),
          slippage_bps: Number(form.slippage_bps.value || 0) } });
        scanState.job = job.id;
        $("#scan-job").hidden = false; $("#scan-result").hidden = true; $("#scan-stop").disabled = false; $("#scan-stop").hidden = false;
        watchScan(job.id, button);
      } catch (err) { showError("#scan-error", err); busy(button, false); }
    });
  }

  function watchScan(jobId, button) {
    const bar = $("#scan-progress");
    const ui = { title: $("#scan-title"), status: $("#scan-status"), log: $("#scan-log") };
    const tick = async () => {
      try {
        const job = await api("/jobs/" + jobId);
        if (job.progress) { bar.max = job.progress.total || 1; bar.value = job.progress.done; }
      } catch (err) { /* watchJob reports it */ }
    };
    const timer = setInterval(tick, 1500);
    watchJob(jobId, ui, (done) => {
      clearInterval(timer); busy(button, false); $("#scan-stop").hidden = true;
      if (done.status === "done") { bar.value = bar.max; renderScan(done.result); offerDeploy("aiscan", { interval: "1d", capital: Math.min(Number(done.result.money_per_stock || 0) || 100000, 100000) }, done.result); }
    });
  }

  function renderScan(r) {
    scanState.result = r;
    $("#scan-result").hidden = false;
    const w = r.winner, bh = r.buy_hold.unseen;
    const tile = (k, v, sub, cls) => h("div", { class: "tile" }, h("div", { class: "k", text: k }), h("div", { class: "v " + (cls || ""), text: v }), sub ? h("div", { class: "s", text: sub }) : null);
    const pctv = (v) => (v == null ? "–" : pct(v));
    $("#scan-tiles").replaceChildren(
      tile("Winner", w ? w.name : "None passed", w ? `${w.settings} · ${w.exits_text}` : "every strategy failed a check on unseen data", w ? "pos" : "neg"),
      tile("Unseen return", w ? pctv(w.unseen.return_pct) : "–", `buy and hold ${pctv(bh.return_pct)} · ${r.period.unseen[0]} to ${r.period.unseen[1]}`, w ? tone(w.unseen.return_pct) : ""),
      tile("Worst fall (unseen)", w ? pctv(w.unseen.max_drawdown_pct) : "–", `buy and hold ${pctv(bh.max_drawdown_pct)}`),
      tile("Chance it is not luck", w ? chance(w.luck_test) : "–", `after ${r.luck_trials} choices made with unseen results; needs 95%`),
      tile("Stocks in profit", w ? `${w.stocks_profitable} of ${w.stocks}` : "–", w ? `${inr.format(w.oos_trades)} unseen trades` : null),
      tile("Backtests", inr.format(r.trials), `${r.strategies_compared} strategies, ${r.settings_tried} settings, ${r.stocks_tested} of ${r.stocks_asked} stocks`));
    $("#scan-explain").replaceChildren(...r.explanation.split("\n\n").map((text) => h("p", { text })));
    if (scanState.chart) scanState.chart.remove();
    scanState.chart = null;
    const days = r.equity.days;
    $("#scan-chart-note").textContent = `Settings were chosen before ${days[r.equity.cut]}; from then on the line is unseen data. Both lines start with ₹${inr.format(r.capital)}.`;
    scanState.chart = LightweightCharts.createChart($("#scan-chart"), { ...chartOptions(280), timeScale: { borderColor: cssVar("--line"), timeVisible: false }, localization: { priceFormatter: (v) => "₹" + inr.format(v) } });
    const scale = (values) => values.map((v, i) => ({ time: days[i], value: v }));
    const hold = scanState.chart.addLineSeries({ color: cssVar("--s3"), lineWidth: 1, title: "Buy and hold" });
    hold.setData(scale(r.equity.buy_hold));
    if (r.equity.winner) {
      const line = scanState.chart.addLineSeries({ color: cssVar("--s1"), lineWidth: 2, title: w.name });
      line.setData(scale(r.equity.winner));
      line.setMarkers([{ time: days[r.equity.cut], position: "aboveBar", color: cssVar("--s4"), shape: "arrowDown", text: "Unseen from here" }]);
    } else {
      hold.setMarkers([{ time: days[r.equity.cut], position: "aboveBar", color: cssVar("--s4"), shape: "arrowDown", text: "Unseen from here" }]);
    }
    scanState.chart.timeScale().fitContent();
    const verdict = (b) => h("span", { class: "pill " + (VERDICT_TONE[b.verdict] || ""), text: b.verdict, title: b.verdict });
    $("#scan-ranking").replaceChildren(table([
      { label: "Rank", num: true, get: (b) => b.rank }, { label: "Verdict", get: verdict }, { label: "Strategy", get: (b) => b.name },
      { label: "Settings (chosen in-sample)", get: (b) => b.settings }, { label: "Exits", get: (b) => b.exits_text },
      { label: "Unseen return", num: true, get: (b) => pctv(b.unseen.return_pct), tone: (b) => tone(b.unseen.return_pct) },
      { label: "A year vs buy and hold", num: true, get: (b) => pctv(b.vs_buy_hold_pct), tone: (b) => tone(b.vs_buy_hold_pct) },
      { label: "Unseen Sharpe ratio", num: true, get: (b) => (b.unseen.sharpe == null ? "–" : b.unseen.sharpe.toFixed(2)) },
      { label: "Worst fall", num: true, get: (b) => pctv(b.unseen.max_drawdown_pct) },
      { label: "Not luck", num: true, get: (b) => chance(b.luck_test) },
      { label: "Neighbours in profit", num: true, get: (b) => (b.robust == null ? "–" : Math.round(b.robust * 100) + "%") },
      { label: "Stocks in profit", num: true, get: (b) => `${b.stocks_profitable}/${b.stocks}` },
      { label: "Unseen trades", num: true, get: (b) => inr.format(b.oos_trades) }], r.ranking, ""));
    $("#scan-exits").replaceChildren(table([
      { label: "Strategy", get: (x) => x.strategy }, { label: "Exits", get: (x) => x.exits },
      { label: "Chosen", get: (x) => (x.chosen === "Yes" ? h("span", { class: "pill good", text: "Chosen" }) : "") },
      { label: "In-sample Sharpe ratio", num: true, get: (x) => (x.is_sharpe == null ? "–" : x.is_sharpe.toFixed(2)) },
      { label: "Unseen return", num: true, get: (x) => pctv(x.oos_return_pct), tone: (x) => tone(x.oos_return_pct) },
      { label: "Unseen worst fall", num: true, get: (x) => pctv(x.oos_max_drawdown_pct) },
      { label: "Unseen trades", num: true, get: (x) => inr.format(x.oos_trades) }], r.exit_trials, "Not tried: the scan was stopped early."));
    $("#scan-stocks").replaceChildren(table([
      { label: "Stock", get: (x) => x.symbol }, { label: "Best fit (in-sample)", get: (x) => x.best }, { label: "Its settings", get: (x) => x.best_settings },
      { label: "Its unseen return", num: true, get: (x) => pctv(x.best_oos_return_pct), tone: (x) => tone(x.best_oos_return_pct) },
      { label: "Winner, unseen", num: true, get: (x) => pctv(x.winner_oos_return_pct), tone: (x) => tone(x.winner_oos_return_pct) },
      { label: "Buy and hold, unseen", num: true, get: (x) => pctv(x.bh_oos_return_pct), tone: (x) => tone(x.bh_oos_return_pct) }], r.per_stock, ""));
  }

  // -- optimiser ---------------------------------------------------------------------------------

  function optRanges() {
    const form = $("#form-opt"), strategy = state.app.strategies.find((x) => x.key === form.strategy.value);
    const box = $("#opt-ranges");
    if (!strategy || !strategy.params.length) { box.replaceChildren(h("p", { class: "hint", text: "This strategy has no settings to optimise. Choose a built-in one." })); return; }
    box.replaceChildren(...strategy.params.map((p) => {
      const span = p.maximum - p.minimum;
      const lo = p.integer ? Math.max(p.minimum, Math.round(p.default / 2)) : Math.max(p.minimum, +(p.default * 0.5).toFixed(2));
      const hiv = p.integer ? Math.min(p.maximum, Math.round(p.default * 2)) : Math.min(p.maximum, +(p.default * 1.5).toFixed(2));
      const stepv = p.integer ? Math.max(1, Math.round((hiv - lo) / 6)) : +(Math.max(span / 50, (hiv - lo) / 6)).toFixed(2);
      const input = (name, value) => h("input", { type: "number", "data-param": p.name, "data-part": name, value, step: p.integer ? 1 : 0.05, min: p.minimum, max: p.maximum });
      return h("div", { class: "row" }, h("label", { class: "check" }, h("input", { type: "checkbox", "data-param": p.name, "data-part": "on", checked: true }), p.label),
        h("label", {}, "From", input("from", lo)), h("label", {}, "To", input("to", hiv)), h("label", {}, "Step", input("step", stepv)));
    }));
    countCombos();
  }
  function readRanges() {
    const ranges = {};
    $$("#opt-ranges input[data-part=on]").forEach((box) => {
      if (!box.checked) return;
      const get = (part) => Number($(`#opt-ranges input[data-param="${box.dataset.param}"][data-part="${part}"]`).value);
      ranges[box.dataset.param] = [get("from"), get("to"), get("step")];
    });
    return ranges;
  }
  function countCombos() {
    const total = Object.values(readRanges()).reduce((n, [a, b, st]) => n * (st > 0 && b >= a ? Math.floor((b - a) / st + 1e-9) + 1 : 1), 1);
    $("#opt-count").textContent = `${total} combinations × ${$("#form-opt").folds.value} windows${total > 400 ? " — too many: the limit is 400" : ""}.`;
  }
  function startOptimiser() {
    const form = $("#form-opt");
    strategyOptions(form.strategy, (x) => !x.custom && x.params.length); intervalOptions(form.interval);
    form.strategy.value = "supertrend"; watchTradeType(form);
    form.objective.replaceChildren(...Object.entries(state.app.optimise_objectives).map(([k, label]) => h("option", { value: k, text: label })));
    const today = state.app.today, from = new Date(today); from.setFullYear(from.getFullYear() - 5);
    form.start.value = from.toISOString().slice(0, 10); form.end.value = today;
    form.strategy.addEventListener("change", optRanges); $("#opt-ranges").addEventListener("input", countCombos); form.folds.addEventListener("input", countCombos);
    optRanges();
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = $("button[type=submit]", form); showError("#opt-error", null); busy(button, true, "Starting…");
      try {
        const body = { symbol: form.symbol.value, start: form.start.value, end: form.end.value,
          interval: form.interval.value, trade_type: form.trade_type.value, strategy: form.strategy.value, ranges: readRanges(), objective: form.objective.value,
          folds: Number(form.folds.value), train_pct: Number(form.train_pct.value), min_trades: Number(form.min_trades.value),
          stop_loss_pct: Number(form.stop_loss_pct.value || 0) };
        const { job } = await api("/optimise", { method: "POST", body });
        $("#opt-job").hidden = false; $("#opt-result").hidden = true;
        watchJob(job.id, { title: $("#opt-title"), status: $("#opt-status"), log: $("#opt-log") }, (done) => { busy(button, false); if (done.status === "done") { renderOptimiser(done.result); offerDeploy("optimise", body, done.result); } });
      } catch (err) { showError("#opt-error", err); busy(button, false); }
    });
  }
  let optChart = null;
  function renderOptimiser(r) {
    $("#opt-result").hidden = false;
    const wf = r.walk_forward;
    const tile = (k, v, sub, cls) => h("div", { class: "tile" }, h("div", { class: "k", text: k }), h("div", { class: "v " + (cls || ""), text: v }), sub ? h("div", { class: "s", text: sub }) : null);
    const best = r.grid[0];
    $("#opt-tiles").replaceChildren(
      tile("Walk-forward return", wf ? pct(wf.total_return_pct) : "–", wf ? `${wf.period[0]} to ${wf.period[1]}, unseen data only` : "no window chose a setting", wf ? tone(wf.total_return_pct) : ""),
      tile("Walk-forward CAGR", wf ? pct(wf.cagr_pct) : "–", wf ? `max drawdown ${pct(wf.max_drawdown_pct, false)}` : null),
      tile("Efficiency", wf && wf.efficiency_pct != null ? wf.efficiency_pct + "%" : "–", "unseen CAGR ÷ in-sample CAGR. Under ~50%: the settings were fitted to noise"),
      tile("Settings stable?", wf ? (wf.stable ? "Mostly" : "No") : "–", "whether the windows kept choosing the same setting"),
      tile("Best on whole period", best ? Object.entries(best.params).map(([k, v]) => `${k} ${v}`).join(", ") : "–", best ? `${r.objective_name} ${best.score} · in-sample` : null));
    if (optChart) optChart.remove();
    optChart = null;
    if (wf) {
      optChart = LightweightCharts.createChart($("#opt-chart"), { ...chartOptions(280), timeScale: { borderColor: cssVar("--line"), timeVisible: false }, localization: { priceFormatter: (v) => "₹" + inr.format(v) } });
      optChart.addLineSeries({ color: cssVar("--s1"), lineWidth: 2 }).setData(wf.equity.map(([time, value]) => ({ time, value })));
      optChart.timeScale().fitContent();
    }
    $("#opt-windows").replaceChildren(table([
      { label: "Window", get: (w) => w.window }, { label: "Chose on", get: (w) => `${w.train[0]} – ${w.train[1]}` },
      { label: "Setting chosen", get: (w) => (w.params ? Object.entries(w.params).map(([k, v]) => `${k} ${v}`).join(", ") : w.note) },
      { label: "In-sample CAGR", num: true, get: (w) => (w.in_sample ? pct(w.in_sample.cagr_pct) : "–") },
      { label: "Traded on", get: (w) => (w.test ? `${w.test[0]} – ${w.test[1]}` : "–") },
      { label: "Unseen return", num: true, get: (w) => (w.out_of_sample ? pct(w.out_of_sample.total_return_pct) : "–"), tone: (w) => tone(w.out_of_sample && w.out_of_sample.total_return_pct) },
      { label: "Unseen trades", num: true, get: (w) => (w.out_of_sample ? w.out_of_sample.trades : "–") }], r.windows, ""));
    $("#opt-grid").replaceChildren(table([
      ...r.params_names.map((name) => ({ label: name, num: true, get: (x) => x.params[name] })),
      { label: r.objective_name, num: true, get: (x) => (x.score == null ? "too few trades" : x.score) },
      { label: "Return", num: true, get: (x) => pct(x.metrics.total_return_pct), tone: (x) => tone(x.metrics.total_return_pct) },
      ...[["sharpe", "Sharpe"], ["calmar", "Calmar"]].filter(([k]) => k !== r.objective).map(([k, label]) => ({ label, num: true, get: (x) => (x.metrics[k] == null ? "–" : x.metrics[k].toFixed(2)) })),
      { label: "Max DD", num: true, get: (x) => pct(x.metrics.max_drawdown_pct, false) }, { label: "Trades", num: true, get: (x) => x.metrics.trades },
      { label: "Win rate", num: true, get: (x) => (x.metrics.win_rate_pct == null ? "–" : x.metrics.win_rate_pct + "%") }], r.grid, ""));
    renderLuck(r);
  }

  // Overfitting score and the settings heatmap, under the optimiser's result.
  function renderLuck(r) {
    const luck = r.luck, map = r.heatmap;
    $("#opt-luck-panel").hidden = !luck && !map;
    $("#opt-luck").replaceChildren(luck
      ? h("div", {}, h("p", {}, h("span", { class: "pill " + ({ low: "good", medium: "warn", high: "bad" }[luck.verdict]), text: `Chance it is luck: ${luck.score_pct}%` }), " ", luck.text),
        h("p", { class: "hint", text: `How this is worked out: the period is cut into ${luck.blocks} pieces. ${luck.splits} times, the best of ${luck.settings} settings is picked on half the pieces and checked on the other half. The score is how often the pick then landed in the bottom half. Under 20% is good; over 50% means the winner is mostly luck.` }))
      : h("p", { class: "hint", text: "Not enough settings with trades, or too short a period, to judge luck." }));
    if (!map) { $("#opt-heatmap").replaceChildren(h("p", { class: "hint", text: "The map needs one or two settings to vary." })); return; }
    const scores = map.cells.flat().filter((v) => v != null), lo = Math.min(...scores), hi = Math.max(...scores);
    const colour = (v) => (v == null || hi === lo ? "var(--surface-2)" : heatColour(((v - lo) / (hi - lo)) * 6 - 3));
    const best = scores.length ? hi : null;
    $("#opt-heatmap").replaceChildren(h("table", { class: "heat-table" },
      h("thead", {}, h("tr", {}, h("th", { text: map.y ? `${map.y} ↓ / ${map.x} →` : map.x }), map.xs.map((x) => h("th", { class: "num", text: x })))),
      h("tbody", {}, map.ys.map((y, row) => h("tr", {}, h("th", { class: "num", text: y == null ? "" : y }),
        map.cells[row].map((v) => h("td", { class: "num" + (v === best ? " heat-best" : ""), style: `background:${colour(v)}`, title: v == null ? "not tested (impossible setting) or too few trades" : `${r.objective_name}: ${v}`, text: v == null ? "–" : v })))))));
  }

  // -- price alerts (Journal & alerts tab) -----------------------------------------------------------

  function renderPriceAlerts(r) {
    const s = r.status || {};
    const notes = [s.india, s.crypto].filter(Boolean).join(" ");
    $("#palert-state").textContent = (r.telegram ? "Sent to Telegram and listed below." : "Listed below only. Set up Telegram in Settings to get them on your phone.")
      + (s.checked_ist ? ` Last checked ${s.checked_ist.slice(11, 16)} IST. ${notes}` : "");
    const level = (a) => `${r.conditions[a.condition]} ${inr2.format(a.price)}`;
    $("#palert-list").replaceChildren(table([
      { label: "Symbol", get: (a) => a.label }, { label: "Alert when the price", get: level },
      { label: "Price now", num: true, get: (a) => (a.last_price != null ? inr2.format(a.last_price) : a.price_when_set != null ? inr2.format(a.price_when_set) : "–") },
      { label: "Status", get: (a) => (a.status === "waiting" ? h("span", { class: "pill warn", text: "Waiting" })
        : h("span", { class: "pill good", text: `Fired ${a.triggered_ist.slice(5, 16)} at ${inr2.format(a.triggered_price)}` })) },
      { label: "Note", get: (a) => a.note || "" }, { label: "Set", get: (a) => a.created_ist },
      { label: "", get: (a) => h("button", { type: "button", text: "Delete", onclick: async () => {
        try { renderPriceAlerts({ ...r, ...(await api(`/price-alerts/${a.id}`, { method: "DELETE" })) }); } catch (err) { showError("#palert-error", err); } } }) }],
      r.alerts, "No price alerts yet."));
    $("#palert-clear").hidden = !r.alerts.some((a) => a.status !== "waiting");
  }
  async function refreshPriceAlerts() {
    try { renderPriceAlerts(await api("/price-alerts")); } catch (err) { showError("#palert-error", err); }
  }
  function startPriceAlerts() {
    const form = $("#form-palert");
    const hint = () => { form.symbol.placeholder = form.market.value === "crypto" ? "BTCUSDT" : "RELIANCE or NFO:NIFTY25DECFUT"; };
    form.market.addEventListener("change", hint); hint();
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = $("button[type=submit]", form); showError("#palert-error", null); busy(button, true, "Adding…");
      try {
        const out = await api("/price-alerts", { method: "POST", body: { market: form.market.value, symbol: form.symbol.value,
          condition: form.condition.value, price: Number(form.price.value), note: form.note.value } });
        form.price.value = ""; form.note.value = "";
        await refreshPriceAlerts(); if (!out.alert) throw new Error("Not added");
      } catch (err) { showError("#palert-error", err); }
      busy(button, false);
    });
    $("#palert-clear").addEventListener("click", async () => {
      try { await api("/price-alerts/clear", { method: "POST" }); refreshPriceAlerts(); } catch (err) { showError("#palert-error", err); }
    });
    refreshPriceAlerts();
    setInterval(() => { if (!$("#tab-pnlmore").hidden && !document.hidden) refreshPriceAlerts(); }, 15000);
  }

  // -- pair trading ------------------------------------------------------------------------------

  let pairCharts = [];
  function startPairs() {
    const form = $("#form-pair");
    const today = state.app.today, from = new Date(today); from.setFullYear(from.getFullYear() - 3);
    form.start.value = from.toISOString().slice(0, 10); form.end.value = today;
    api("/pairs/options").then((o) => {
      form.example.append(...o.examples.map((x) => h("option", { value: `${x.a}|${x.b}`, text: `${x.a} / ${x.b} (${x.group})` })));
      fillSignalOptions(o);
    }).catch((err) => showError("#pair-error", err));
    form.example.addEventListener("change", () => { if (form.example.value) [form.a.value, form.b.value] = form.example.value.split("|"); });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = $("button[type=submit]", form); showError("#pair-error", null); busy(button, true, "Running…");
      const num = (name) => Number(form[name].value);
      try {
        renderPair(await api("/pairs/backtest", { method: "POST", body: { a: form.a.value, b: form.b.value, start: form.start.value, end: form.end.value,
          capital: num("capital"), lookback: num("lookback"), entry_z: num("entry_z"), exit_z: num("exit_z"), stop_z: num("stop_z"),
          max_days: num("max_days"), cost_pct: num("cost_pct") } }));
      } catch (err) { showError("#pair-error", err); }
      busy(button, false);
    });
  }
  function renderPair(r) {
    $("#pair-result").hidden = false;
    const m = r.metrics, [a, b] = r.names;
    const tile = (k, v, sub, cls) => h("div", { class: "tile" }, h("div", { class: "k", text: k }), h("div", { class: "v " + (cls || ""), text: v }), sub ? h("div", { class: "s", text: sub }) : null);
    $("#pair-tiles").replaceChildren(
      tile("Total return", pct(m.total_return_pct), `${r.period[0]} to ${r.period[1]}`, tone(m.total_return_pct)),
      tile("Yearly return", pct(m.cagr_pct), `worst fall ${pct(m.max_drawdown_pct, false)}`),
      tile("Trades", String(m.trades), m.win_rate_pct == null ? "" : `${m.win_rate_pct}% made money`),
      tile("Sharpe", m.sharpe == null ? "–" : m.sharpe.toFixed(2), "above the safe rate in Settings"), calmarTile(m, m),
      tile("Average hold", m.avg_days == null ? "–" : `${m.avg_days} days`, m.open_position ? "a trade is still open" : null),
      tile("Move together", r.correlation.toFixed(2), "correlation of daily moves; 1 = always together"),
      tile("Gap closes in", r.half_life_days == null ? "does not" : `~${r.half_life_days} days`, "time for the gap to halve"));
    $("#pair-now").textContent = r.now;
    $("#pair-quality").replaceChildren(...[...r.quality, r.data_note].filter(Boolean).map((q) => h("li", { text: q })));
    pairCharts.forEach((c) => c.remove()); pairCharts = [];
    const money = LightweightCharts.createChart($("#pair-chart"), { ...chartOptions(260), timeScale: { borderColor: cssVar("--line"), timeVisible: false }, localization: { priceFormatter: (v) => "₹" + inr.format(v) } });
    money.addLineSeries({ color: cssVar("--s1"), lineWidth: 2 }).setData(r.equity.map(([time, value]) => ({ time, value })));
    money.timeScale().fitContent();
    const gap = LightweightCharts.createChart($("#pair-zchart"), { ...chartOptions(220), timeScale: { borderColor: cssVar("--line"), timeVisible: false } });
    const z = gap.addLineSeries({ color: cssVar("--s2"), lineWidth: 1.5 });
    z.setData(r.z.map(([time, value]) => ({ time, value })));
    [r.params.entry_z, -r.params.entry_z].forEach((price) => z.createPriceLine({ price, color: cssVar("--text2"), lineStyle: 2, lineWidth: 1, axisLabelVisible: true }));
    z.createPriceLine({ price: 0, color: cssVar("--line"), lineWidth: 1, axisLabelVisible: false });
    gap.timeScale().fitContent();
    pairCharts = [money, gap];
    $("#pair-trades").replaceChildren(table([
      { label: "Opened", get: (t) => t.entry_date }, { label: "Trade", get: (t) => t.side }, { label: "Gap", num: true, get: (t) => t.entry_z },
      { label: `${a} in → out`, num: true, get: (t) => `${inr2.format(t.entry_a)} → ${inr2.format(t.exit_a)}` },
      { label: `${b} in → out`, num: true, get: (t) => `${inr2.format(t.entry_b)} → ${inr2.format(t.exit_b)}` },
      { label: "Closed", get: (t) => t.exit_date }, { label: "Why", get: (t) => t.why }, { label: "Days", num: true, get: (t) => t.days },
      { label: "Profit/Loss", num: true, get: (t) => rupees(t.pnl), tone: (t) => tone(t.pnl) }], [...r.trades].reverse(), "No trades: the gap never stretched that far."));
  }

  // -- signal test -------------------------------------------------------------------------------

  let signalChart = null, signalJob = null;
  function fillSignalOptions(o) {
    const form = $("#form-signal");
    form.index.replaceChildren(...o.indices.map((x) => h("option", { value: x.id, text: `${x.name}${x.stocks ? ` (${x.stocks} stocks)` : " (list loading)"}` })));
    if (o.indices.some((x) => x.id === "nifty500")) form.index.value = "nifty500";
    form.signal.replaceChildren(...Object.entries(o.signals).map(([k, v]) => h("option", { value: k, text: v.name })));
    const text = () => { $("#signal-text").textContent = o.signals[form.signal.value].text; };
    form.signal.addEventListener("change", text); text();
  }
  function startSignalTest() {
    const form = $("#form-signal");
    const today = state.app.today, from = new Date(today); from.setFullYear(from.getFullYear() - 5);
    form.start.value = from.toISOString().slice(0, 10); form.end.value = today;
    $("#signal-stop").addEventListener("click", async () => {
      if (!signalJob) return;
      try { await api(`/jobs/${signalJob}/stop`, { method: "POST" }); $("#signal-stop").disabled = true; } catch (err) { showError("#signal-error", err); }
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = $("button[type=submit]", form); showError("#signal-error", null); busy(button, true, "Starting…");
      try {
        const { job } = await api("/signal-test", { method: "POST", body: { index: form.index.value, signal: form.signal.value,
          start: form.start.value, end: form.end.value, hold: Number(form.hold.value), groups: Number(form.groups.value), cost_pct: Number(form.cost_pct.value) } });
        signalJob = job.id;
        $("#signal-job").hidden = false; $("#signal-result").hidden = true; $("#signal-stop").disabled = false; $("#signal-stop").hidden = false;
        const bar = $("#signal-progress");
        const timer = setInterval(async () => {
          try { const j = await api("/jobs/" + job.id); if (j.progress) { bar.max = j.progress.total || 1; bar.value = j.progress.done; } } catch (err) { /* watchJob reports it */ }
        }, 1500);
        watchJob(job.id, { title: $("#signal-title"), status: $("#signal-status"), log: $("#signal-log") }, (done) => {
          clearInterval(timer); busy(button, false); $("#signal-stop").hidden = true;
          if (done.status === "done") { bar.value = bar.max; renderSignal(done.result); }
        });
      } catch (err) { showError("#signal-error", err); busy(button, false); }
    });
  }
  function renderSignal(r) {
    $("#signal-result").hidden = false;
    const words = { works: ["Works", "good"], weak: ["Weak", "warn"], none: ["Does not work", "bad"], reverse: ["Works in reverse", "warn"] }[r.verdict];
    $("#signal-verdict").replaceChildren(`${r.signal_name} on ${r.index_name}: `, h("span", { class: "pill " + words[1], text: words[0] }));
    $("#signal-verdict-text").textContent = r.verdict_text;
    $("#signal-caution").textContent = `Tested ${r.stocks} stocks, ranked ${r.rebalances} times from ${r.period[0]} to ${r.period[1]}, holding ${r.hold} trading days each time.`
      + " The stock list is today's index: stocks that dropped out in the past are missing, which flatters every signal a little."
      + (r.skipped && r.skipped.length ? ` ${r.skipped.length} stocks had no prices and were left out.` : "");
    const tile = (k, v, sub, cls) => h("div", { class: "tile" }, h("div", { class: "k", text: k }), h("div", { class: "v " + (cls || ""), text: v }), sub ? h("div", { class: "s", text: sub }) : null);
    $("#signal-tiles").replaceChildren(
      tile("Rank match", r.mean_ic.toFixed(3), "−1 backwards, 0 no link, +1 perfect. 0.03 or more is useful", tone(r.mean_ic)),
      tile("Right more often than not?", `${r.ic_hit_pct}%`, "share of dates the ranking pointed the right way"),
      tile("Steadiness", r.ic_t.toFixed(1), "above 2: unlikely to be chance"),
      tile("Top group, yearly", pct(r.top.cagr_pct), `all stocks ${pct(r.all.cagr_pct)}`, tone(r.top.cagr_pct - r.all.cagr_pct)),
      tile("Top minus bottom, yearly", pct(r.top_minus_bottom_yearly_pct), "before costs"),
      tile("Top group changes", `${r.avg_turnover_pct}%`, `of its stocks each time; costs ${r.cost_pct}% a trade`));
    const values = r.group_yearly_pct, top = Math.max(...values.map(Math.abs), 1);
    $("#signal-groups").replaceChildren(h("div", { class: "group-bars" }, values.map((v, i) => h("div", { class: "group-bar" },
      h("div", { class: "group-track" }, h("div", { class: "group-fill " + (v >= 0 ? "pos" : "neg"), style: `height:${Math.round(Math.abs(v) / top * 100)}%` })),
      h("div", { class: "group-value " + tone(v), text: pct(v) }), h("div", { class: "hint", text: i === 0 ? "Lowest" : i === values.length - 1 ? "Highest" : `Group ${i + 1}` })))));
    if (signalChart) signalChart.remove();
    signalChart = LightweightCharts.createChart($("#signal-chart"), { ...chartOptions(260), timeScale: { borderColor: cssVar("--line"), timeVisible: false }, localization: { priceFormatter: (v) => "₹" + v.toFixed(2) } });
    signalChart.addLineSeries({ color: cssVar("--s1"), lineWidth: 2, title: "Top group" }).setData(r.equity.map(([time, a]) => ({ time, value: a })));
    signalChart.addLineSeries({ color: cssVar("--s2"), lineWidth: 1.5, title: "All stocks" }).setData(r.equity.map(([time, , b]) => ({ time, value: b })));
    signalChart.timeScale().fitContent();
    $("#signal-top-title").textContent = `Ranked first on ${r.latest_date}`;
    $("#signal-top").replaceChildren(table([
      { label: "#", num: true, get: (x) => r.latest_top.indexOf(x) + 1 }, { label: "Stock", get: (x) => x.name }, { label: "Symbol", get: (x) => x.symbol.replace(/\.NS$/, "") },
      { label: "Last price ₹", num: true, get: (x) => inr2.format(x.price) }, { label: "Signal value", num: true, get: (x) => x.value }], r.latest_top, ""));
  }

  // -- options backtest ------------------------------------------------------------------------

  function startFuturesBacktest() {
    const form = $("#form-fbt");
    wireRR(form, ["stop_pct", "stop_rs"], ["target_pct", "target_rs"], { of: "the price", rs: "maximum loss" });
    strategyOptions(form.strategy, () => true, "futures"); intervalOptions(form.interval); form.strategy.value = "supertrend"; watchTradeType(form);
    mountSteps("fbt-steps", "futures", form);
    mountAdds("fbt-adds", "futures", form, "fbt-steps");
    const today = state.app.today, from = new Date(today); from.setFullYear(from.getFullYear() - 3);
    form.start.value = from.toISOString().slice(0, 10); form.end.value = today;
    const params = () => {
      const strategy = state.app.strategies.find((x) => x.key === form.strategy.value);
      const desc = $("#fbt-desc"); if (desc) desc.replaceChildren(strategyBlurb(strategy));
      $("#fbt-params").replaceChildren(...paramFields(strategy));
      const own = Boolean(strategy.futures_only);              // its own stoploss and target: the other exit rules do not apply
      if (own && form.dataset.own !== "1") { form.interval.value = "15m"; form.direction.value = "both"; }
      form.dataset.own = own ? "1" : "";
      syncTradeType(form);
      ["stop_pct", "target_pct", "target_rs", "rr", "carry_pct"].forEach((name) => { form.elements[name].closest("label").hidden = own; });
      $("#fbt-steps").hidden = $("#fbt-adds").hidden = own;
      [...form.direction.options].find((o) => o.value === "both").textContent = own ? "Buy and sell" : "Buy and sell (always in the market)";
      form.direction.closest("label").hidden = Boolean(strategy.overnight);        // its own Trade choice says the side
    };
    form.strategy.addEventListener("change", params); params();
    api("/fno").then((r) => {
      const group = $("#fbt-stock-group");
      group.replaceChildren(...(r.stocks || []).map((x) => h("option", { value: x.name, text: `${x.name} · lot ${x.lot_size}` })));
      if (r.stocks && r.stocks.length) group.label = "F&O stocks";
    }).catch(() => {});
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = $("button[type=submit]", form); showError("#fbt-error", null); syncSharedDates(); busy(button, true, "Running…");
      const strategyParams = readParams("#fbt-params");
      const body = { underlying: form.underlying.value, start: form.start.value, end: form.end.value, interval: form.interval.value, strategy: form.strategy.value,
        strategy_params: strategyParams, direction: form.direction.value, lots: Number(form.lots.value), margin_pct: Number(form.margin_pct.value),
        stop_pct: Number(form.stop_pct.value || 0), target_pct: Number(form.target_pct.value || 0), slippage_pct: Number(form.slippage_pct.value),
        stop_rs: Number(form.stop_rs.value || 0), target_rs: Number(form.target_rs.value || 0), ...rrFields(form, ["target_pct", "target_rs"]), carry_pct: Number(form.carry_pct.value), capital: Number(form.capital.value), steps: $("#fbt-steps").read(),
        adds: $("#fbt-adds").read(), trade_type: form.trade_type.value, ...(futuresOnly(form.strategy.value) ? { ...NO_EXTRAS, target_rs: 0 } : {}) };
      try { const r = await api("/backtest/futures", { method: "POST", body }); $("#bt-futures").append($("#bt-result")); renderBacktest(r); offerDeploy("futures", body, r); }
      catch (err) { showError("#fbt-error", err); }
      busy(button, false);
    });
  }

  function marketBadges(markets) {
    return h("span", { class: "regimes" }, h("b", { text: "Markets: " }), ...["bull", "sideways", "bear"].map((m) =>
      h("span", { class: "regime " + (markets.includes(m) ? "yes" : "no"), text: `${markets.includes(m) ? "✓" : "✗"} ${m[0].toUpperCase() + m.slice(1)}` })));
  }

  // -- real option prices: NSE history import and the live chain recorder --------------------------------------
  const chainHistory = { timer: null, ready: false };

  function historyText(d) {
    const cover = d.underlyings.map((u) => `${u.underlying} ${u.first} to ${u.last} (${u.days.toLocaleString("en-IN")} days)`);
    const snaps = d.snapshots.map((u) => `${u.underlying} live chain ${u.first} to ${u.last}`);
    let text = cover.length ? `Stored: ${cover.join("; ")}.` : "No NSE history stored yet: premiums are modelled.";
    if (snaps.length) text += ` Recorded: ${snaps.join("; ")}.`;
    if (d.size_mb) text += ` ${d.size_mb} MB on disk.`;
    const j = d.job || {}, c = j.counts || {};
    if (j.running) text += ` Downloading ${j.day || j.start}: ${j.done || 0} of ${j.total ?? "…"} days (${c.ok || 0} stored, ${c.none || 0} holidays, ${c.error || 0} errors).`;
    else if (j.finished && !j.error) text += ` Last download finished: ${c.ok || 0} days stored, ${c.none || 0} holidays, ${c.error || 0} errors.`;
    if ((d.days || {}).error && !j.running) text += ` ${d.days.error} days failed and are tried again on the next download.`;
    return text;
  }

  async function loadChainHistory() {
    let d;
    try { d = await api("/options/history"); } catch (err) { showError("#sbt-history-error", err); return; }
    $("#sbt-history-status").textContent = historyText(d);
    const j = d.job || {};
    showError("#sbt-history-error", j.error ? new Error(j.error) : null);
    $("#sbt-history-go").hidden = !!j.running; $("#sbt-history-stop").hidden = !j.running;
    if (!chainHistory.ready) {
      chainHistory.ready = true;
      $("#sbt-history-under").replaceChildren(h("legend", { text: "Indices" }), ...d.choices.map((u) =>
        h("label", { class: "check" }, h("input", { type: "checkbox", value: u, checked: d.defaults.includes(u) }), ` ${u}`)));
      const rec = d.recorder;
      $("#sbt-rec-under").replaceChildren(h("legend", { text: "Indices (up to 4; none = off)" }), ...d.spots.map((u) =>
        h("label", { class: "check" }, h("input", { type: "checkbox", value: u, checked: rec.underlyings.includes(u) }), ` ${u}`)));
      $("#sbt-rec-min").value = rec.minutes; $("#sbt-rec-far").value = rec.far_minutes; $("#sbt-rec-keep").value = rec.keep_days;
      $("#sbt-rec-dl-under").replaceChildren(...d.spots.map((u) => h("option", { value: u, text: u, selected: u === (rec.underlyings[0] || "NIFTY") })));
      $("#sbt-rec-dl-day").value = state.app.today;
    }
    const r = d.recorder, every = r.minutes === 1 ? "every minute" : `every ${r.minutes} minutes`;
    const last = Object.entries(r.last || {}).map(([u, x]) => x.error ? `${u} at ${x.at} not saved (${x.error})` : `${u} at ${x.at} (${x.rows} prices${x.later_error ? `; later expiries paused for a few minutes: ${x.later_error}` : ""})`);
    const now = { recording: "Saving now.", closed: "Waiting for the market to open.",
      "no-broker": "Waiting: connect your broker to start saving." }[r.state] || "";
    $("#sbt-rec-status").textContent = r.underlyings.length
      ? `Saves ${r.underlyings.join(", ")} option prices of every expiry, 20 strikes each side of the money: the near two and the month's expiry ${every}, later ones every ${Math.max(r.far_minutes, r.minutes)} minutes or sooner, by itself while the market is open and your broker is connected. ${now}${last.length ? " Last: " + last.join("; ") + "." : ""}`
      : "Saving option prices is off. Tick an index to switch it on.";
    clearTimeout(chainHistory.timer);
    if (j.running) chainHistory.timer = setTimeout(loadChainHistory, document.hidden ? 15000 : 3000);
  }

  function startChainHistory() {
    const today = state.app.today, from = new Date(today); from.setFullYear(from.getFullYear() - 5);
    $("#sbt-history-start").value = from.toISOString().slice(0, 10); $("#sbt-history-end").value = today;
    $("#sbt-history").addEventListener("toggle", () => { if ($("#sbt-history").open) loadChainHistory(); });
    $("#sbt-history-go").addEventListener("click", async (event) => {
      const underlyings = $$("#sbt-history-under input:checked").map((c) => c.value);
      showError("#sbt-history-error", null); busy(event.target, true, "Starting…");
      try { await api("/options/history/import", { method: "POST", body: { start: $("#sbt-history-start").value, end: $("#sbt-history-end").value, underlyings } }); }
      catch (err) { showError("#sbt-history-error", err); }
      busy(event.target, false); loadChainHistory();
    });
    $("#sbt-history-stop").addEventListener("click", async () => { await api("/options/history/stop", { method: "POST" }).catch(() => {}); loadChainHistory(); });
    $("#sbt-rec-save").addEventListener("click", async (event) => {
      showError("#sbt-history-error", null); busy(event.target, true, "Saving…");
      const chosen = $$("#sbt-rec-under input:checked").map((c) => c.value);
      try { await api("/settings", { method: "PUT", body: { chain_recorder: chosen, chain_recorder_minutes: Number($("#sbt-rec-min").value || 1), chain_recorder_far_minutes: Number($("#sbt-rec-far").value || 5), chain_recorder_keep_days: Number($("#sbt-rec-keep").value || 0) } }); }
      catch (err) { showError("#sbt-history-error", err); }
      busy(event.target, false); loadChainHistory();
    });
    $("#sbt-rec-dl").addEventListener("click", async (event) => {
      const u = $("#sbt-rec-dl-under").value, day = $("#sbt-rec-dl-day").value;
      showError("#sbt-history-error", null); busy(event.target, true, "Preparing…");
      try { await download(`/options/history/minutes.csv?underlying=${encodeURIComponent(u)}&day=${encodeURIComponent(day)}`, `option-prices-${u}-${day}.csv`); }
      catch (err) { showError("#sbt-history-error", err); }
      busy(event.target, false);
    });
  }

  // A leg's strike in words, counted from the money: ATM, ATM+2, ATM−3.
  function strikeWords(n) { return !n ? "ATM" : `ATM${n > 0 ? "+" : "−"}${Math.abs(n)}`; }
  function legsWords(legs) {
    return legs.map((g) => `${g.side === "BUY" ? "Buy" : "Sell"} ${g.lots > 1 ? g.lots + "× " : ""}${g.type === "FUT" ? "Futures" : g.premium ? `${g.type} priced ${{ min: "≥", max: "≤" }[g.premium_rule] || "~"}₹${g.premium}` : `${strikeWords(g.strikes)} ${g.type}`}${g.expiry && g.expiry !== "near" && g.type !== "FUT" ? ` (${seriesWord(g.expiry).toLowerCase()})` : ""}${g.entry_time || g.exit_time ? ` ${g.entry_time || "start"}-${g.exit_time || "end"}` : ""}${g.exits ? " (own rules)" : ""}`).join(", ");
  }
  // Option strategy picker: presets grouped by market view, then "Your own strategy".
  function structureOptions(select, list) {
    select.replaceChildren(...[["sideways", "Neutral: sell premium"], ["volatile", "Big move either way: buy premium"], ["bull", "Bullish"], ["bear", "Bearish"], ["custom", "Your own"]].map(([key, label]) =>
      h("optgroup", { label }, list.filter((x) => (key === "custom" ? x.custom : x.custom ? false : key === "volatile" ? x.markets.includes("bull") && x.markets.includes("bear") && !x.bias
        : key === "sideways" ? !x.bias && x.markets.includes("sideways") : x.bias === key)).map((x) => h("option", { value: x.key, text: x.name })))));
  }

  let sbtLegs = null;                                   // Backtest → Option strategy's leg editor, made in startStructures

  // -- Option Simulator hand-off: its positions as an option strategy, in Backtest or as a new F&O algo ----------------
  // ``plan`` comes from /api/sim/as-strategy: legs as steps from the money, the expiry, times and lots.
  function handoffNote(form, plan) {
    $$(".sim-handoff", form).forEach((el) => el.replaceWith());          // only the latest note stays
    const note = h("div", { class: "hint sim-handoff" }, h("strong", { text: "From the Option Simulator. " }),
      h("span", { text: (plan.notes || []).join(" ") }), " ");
    note.append(h("button", { type: "button", class: "link", text: "Hide", onclick: () => { note.hidden = true; } }));
    form.prepend(note);
  }
  window.deskStrategyFrom = (plan, to) => {
    const fire = (el) => el.dispatchEvent(new Event("change"));
    if (to === "backtest") {
      const form = $("#form-sbt");
      $("#bt-what").value = "structures"; showBacktestPane("structures");
      form.structure.value = "custom"; fire(form.structure);
      form.underlying.value = plan.underlying; fire(form.underlying);
      form.expiry_kind.value = plan.expiry_kind;
      form.expiry_ahead.value = String(plan.expiry_ahead); fire(form.expiry_ahead);
      form.mode.value = plan.mode; fire(form.mode);
      form.entry_time.value = plan.entry_time; form.exit_time.value = plan.exit_time;
      form.lots.value = plan.lots;
      sbtLegs.load(plan.legs);
      handoffNote(form, plan);
      selectTab("backtest"); showSetup(); sbtPage.refresh(true);
      form.scrollIntoView({ behavior: "smooth", block: "start" });
      return;
    }
    selectTab("algos"); $("#algo-kind button[data-kind=fno]").click(); endAlgoEdit("fno");
    const form = $("#form-fno");
    form.kind.value = "structure"; fire(form.kind);
    form.structure.value = "custom"; fire(form.structure);
    form.underlying.value = plan.underlying; fire(form.underlying);
    form.expiry_kind.value = plan.expiry_kind; fire(form.expiry_kind);
    form.expiry_pick.dataset.want = plan.expiry_ahead ? `ahead:${plan.expiry_ahead}` : "";
    form.expiry_pick.reload();
    form.schedule.value = plan.mode === "intraday" ? "intraday" : "positional"; fire(form.schedule);
    form.entry_time.value = plan.entry_time; form.exit_time.value = plan.exit_time;
    form.lots.value = plan.lots; form.bias.value = "";
    fnoLegs.load(plan.legs);
    form.name.value = `${plan.underlying} simulator ${plan.at.slice(5, 10)}`.slice(0, 40);
    fnoPage.refresh(true);
    handoffNote(form, { ...plan, notes: [...(plan.notes || []), "Created stopped, in Paper unless you pick Live. Backtest it first if you have not."] });
    form.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  // -- Sidebar: collapse to icons for more room (desktop); remembered on this device --------------------------------
  (() => {
    const KEY = "desk.side.min", button = $("#side-toggle");
    if (!button) return;
    const apply = (min) => {
      document.body.classList.toggle("side-min", min);
      button.setAttribute("aria-expanded", String(!min));
      button.title = min ? "Show the sidebar" : "Collapse the sidebar for more room";
      button.setAttribute("aria-label", button.title);
      $$(".tabs button, .side-foot a.navlink").forEach((b) => { const t = $("span", b); if (t) b.title = min ? t.textContent : ""; });
    };
    let min = false;
    try { min = localStorage.getItem(KEY) === "1"; } catch { /* private mode */ }
    apply(min);
    button.addEventListener("click", () => {
      min = !document.body.classList.contains("side-min");
      try { localStorage.setItem(KEY, min ? "1" : "0"); } catch { /* private mode */ }
      apply(min);
      window.dispatchEvent(new Event("resize"));             // charts size themselves to the wider page
    });
  })();

  // From the result back to the setup, which stays as it was run.
  function showSetup() { $("#sbt-setup").hidden = false; if ($("#bt-structures").contains($("#bt-result"))) $("#bt-result").hidden = true; }
  // The algo page's setup, on the backtest page.
  function openBacktestSetup(setup, name) {
    try { sbtPage.show({ name: name || "New option strategy", setup }); } finally {
      $("#bt-what").value = "structures"; showBacktestPane("structures"); showSetup(); selectTab("backtest");
      $("#sbt-setup").scrollIntoView({ block: "start" });
    }
  }

  function startStructures() {
    startChainHistory();
    const form = $("#form-sbt");
    const exits = strategyUi.sharedRules(), conds = strategyUi.conditions(), play = strategyUi.playRules();
    wireHedge(form);
    wireRR(form, ["stop_pct", "stop_rs"], ["target_pct", "target_rs"], { of: "the premium", rs: "stoploss in ₹", selling: "Option selling makes at most the premium it keeps, so a target above that is never reached." });
    form.pct_of.addEventListener("change", () => syncPctOf(form)); syncPctOf(form);
    const steps = mountSteps("sbt-steps", "structure", form), adds = mountAdds("sbt-adds", "structure", form, "sbt-steps");
    const list = state.app.structures;
    structureOptions(form.structure, list);
    strategyOptions(form.strategy, (x) => !x.intraday_only); form.strategy.value = "supertrend";
    const today = state.app.today, from = new Date(today); from.setFullYear(from.getFullYear() - 2);
    form.start.value = from.toISOString().slice(0, 10); form.end.value = today;
    // -- leg editor: every preset's legs, editable; "custom" starts from whatever legs are on screen --
    const legParts = { body: $("#sbt-legs"), add: $("#sbt-leg-add"), reset: $("#sbt-leg-reset"), expand: $("#sbt-leg-open"), spot: $("#sbt-legs-spot") };
    const legEd = strategyUi.legCards({ form, list, ...legParts, changed: () => sync() });
    sbtLegs = legEd;
    const ownLegs = legEd.own;
    const sync = () => {
      const x = list.find((y) => y.key === form.structure.value), mode = form.mode.value, legs = legEd.read(), edited = legEd.edited();
      const yours = (edited && !x.custom) ? h("span", { text: " Your strikes: " + legsWords(legs) + "." }) : null;
      $("#sbt-desc").replaceChildren(...[h("span", { text: x.about }), yours, x.custom ? null : marketBadges(x.markets)].filter(Boolean));
      const minutes = mode === "intraday" || mode === "overnight";      // both run on intraday candles
      $$(".sbt-intraday", form).forEach((el) => { el.hidden = !minutes; });
      $$(".sbt-daily", form).forEach((el) => { el.hidden = minutes; });
      $$(".sbt-positional", form).forEach((el) => { el.hidden = mode !== "positional"; });
      $("#sbt-exit-label").textContent = mode === "overnight" ? "Exit next trading day at" : "Exit time";
      if (mode === "overnight" && form.dataset.night !== "1") { form.entry_time.value = "15:15"; form.exit_time.value = "09:30"; }
      if (mode !== "overnight" && form.dataset.night === "1") { form.entry_time.value = "09:20"; form.exit_time.value = "15:15"; }
      form.dataset.night = mode === "overnight" ? "1" : "";
      $$(".sbt-signal", form).forEach((el) => { el.hidden = mode !== "signal"; });
      $$(".sbt-days", form).forEach((el) => { el.hidden = mode === "signal"; });
      [...form.mode.options].find((o) => o.value === "signal").disabled = !x.bias;
      if (mode === "signal" && !x.bias) form.mode.value = "positional";
      form.k.closest("label").hidden = !x.uses_k || edited || x.custom; form.w.closest("label").hidden = !x.uses_w || edited || x.custom;
      form.k.min = x.min_k || 0; if (Number(form.k.value) < (x.min_k || 0)) form.k.value = x.min_k;
      $$(".sbt-far", form).forEach((el) => { el.hidden = !legs.some((g) => g.expiry === "far" && g.type !== "FUT"); });
      $("#sbt-leg-reset").hidden = x.custom || !edited;
    };
    form.structure.addEventListener("change", legEd.structureChanged);
    form.mode.addEventListener("change", sync);
    // Which expiry: worded for weekly or monthly. A leg on "the expiry after" is one later than this.
    const aheadWords = () => {
      const weekly = form.expiry_kind.value === "weekly";
      const words = weekly ? ["This week", "Next week", "2 weeks ahead", "3 weeks ahead"] : ["This month", "Next month", "2 months ahead", "3 months ahead"];
      [...form.expiry_ahead.options].forEach((o, n) => { o.textContent = words[n]; });
    };
    form.expiry_kind.addEventListener("change", aheadWords);
    form.underlying.addEventListener("change", () => { if (!["NIFTY", "SENSEX"].includes(form.underlying.value)) form.expiry_kind.value = "monthly"; aheadWords(); legEd.loadSpot(); });
    form.exit_on.addEventListener("change", () => syncExitOn(form)); form.underlying.addEventListener("change", () => syncExitOn(form)); syncExitOn(form);
    legEd.reset(); aheadWords(); legEd.loadSpot();
    const readBody = () => {
      const weekdays = $$("input[name=wd]", form).filter((c) => c.checked).map((c) => Number(c.value));
      const num = (name) => Number(form[name].value || 0);
      return { structure: form.structure.value, underlying: form.underlying.value, mode: form.mode.value, start: form.start.value, end: form.end.value,
        expiry_kind: form.expiry_kind.value, expiry_ahead: Number(form.expiry_ahead.value || 0), interval: form.interval.value, entry_time: form.entry_time.value, exit_time: form.exit_time.value,
        min_days: num("min_days"), exit_days_before: num("exit_days_before"), strategy: form.strategy.value, weekdays, dte: dteOf(form, "dte"),
        ...exitOnOf(form, form.mode.value === "positional"),
        k: num("k"), w: num("w"), legs: ownLegs(), leg_exits: exits.read(), leg_scope: form.leg_scope.value, hedge_exit: form.hedge_exit.value, play: play.read(), stop_pct: num("stop_pct"), target_pct: num("target_pct"), pct_of: form.pct_of.value,
        stop_rs: num("stop_rs"), target_rs: num("target_rs"), ...rrFields(form, ["target_pct", "target_rs"]), lots: num("lots"), lock: lockOf(form),
        margin_pct: num("margin_pct"), iv_scale: num("iv_scale"), skew: num("skew"), slippage_pct: num("slippage_pct"), slippage_pts: num("slippage_pts"), capital: num("capital"),
        premiums: form.premiums.value, steps: steps.read(), adds: adds.read(), entry_filter: conds.read() };
    };
    // A saved setup (or an algo's) into this form. The period and the capital on screen stay.
    const fill = (s, name) => {
      const own = s.backtest || {}, fire = (el) => el.dispatchEvent(new Event("change"));
      if ((s.algo || {}).kind === "futures") throw new Error(`“${name}” is a futures algo. Backtest it under Index futures.`);
      if (![...form.underlying.options].some((o) => o.value === s.underlying)) throw new Error(`There are no past option prices for ${s.underlying}. Option strategy backtests cover indices only.`);
      if (!list.some((x) => x.key === s.structure)) throw new Error("This setup uses a strategy this version does not have.");
      form.structure.value = s.structure; fire(form.structure);
      form.underlying.value = s.underlying; fire(form.underlying);
      form.expiry_kind.value = s.expiry_kind; fire(form.expiry_kind);
      form.expiry_ahead.value = String(s.expiry_ahead || 0);
      form.mode.value = s.schedule; fire(form.mode);
      ["entry_time", "exit_time", "min_days", "exit_days_before", "strategy", "k", "w", "lots", "leg_scope", "hedge_exit", "stop_pct", "target_pct", "margin_pct"].forEach((key) => { if (s[key] != null) form.elements[key].value = s[key]; });
      ["interval", "iv_scale", "skew", "slippage_pct", "slippage_pts", "premiums"].forEach((key) => { if (own[key] != null) form.elements[key].value = own[key]; });
      form.exit_on.value = s.exit_expiry || (s.exit_weekday == null ? "" : String(s.exit_weekday)); syncExitOn(form);
      $$("input[name=wd]", form).forEach((c) => { c.checked = !(s.weekdays || []).length || s.weekdays.includes(Number(c.value)); });
      $$("input[name=dte]", form).forEach((c) => { c.checked = !(s.dte || []).length || s.dte.includes(Number(c.value)); });
      legEd.load(s.own_legs || s.structure === "custom" ? s.legs : null);
      form.stop_rs.value = s.max_loss || 0; form.target_rs.value = s.target || 0; form.rr.value = s.rr || 0;
      form.pct_of.value = s.pct_of || "premium"; syncPctOf(form); loadLock(form, s.lock);
      exits.load(s.leg_exits); conds.load(s.entry_filter); play.load(s.play); steps.load(s.steps); adds.load(s.adds);
      form.hedgeSync(); form.rrSync(); sync();
    };
    // The page's own period and capital follow the ones shared by the other backtests, and the other way round.
    [["start", "#bt-from"], ["end", "#bt-to"], ["capital", "#bt-capital"]].forEach(([name, id]) => form.elements[name].addEventListener("input", () => { if (form.elements[name].value) { $(id).value = form.elements[name].value; syncSharedDates(); } }));
    form.end.max = today;
    const runs = [];                                    // this visit's finished runs, newest first, for Compare
    const remember = (name, body, result) => {
      const same = runs.filter((x) => x.name === name || x.name.startsWith(name + " #")).length;
      const made = { id: Date.now() + Math.random(), name: same ? `${name} #${same + 1}` : name, body, result };
      runs.unshift(made); runs.splice(8);
      return made;
    };
    const compare = strategyResult.comparer({ runs, saved: async () => (await api("/option-setups")).items, run: async (item) => {
      if ((item.setup.algo || {}).kind === "futures") throw new Error(`“${item.name}” is a futures algo, not an option strategy.`);
      const body = strategyUi.toBacktest(item.setup, readBody());
      return remember(item.name, body, await api("/backtest/structure", { method: "POST", body }));
    } });
    const run = $("button[type=submit]", form), payoffNow = $("#sbt-payoff");
    const toAlgo = (setup) => { setupToAlgo(setup, sbtPage.title()); selectTab("algos"); $("#algo-kind button[data-kind=fno]").click(); $("#form-fno").scrollIntoView({ block: "start" }); };
    sbtPage = strategyUi.setupPage(form, { algo: false, legs: { ...legParts, api: legEd }, play, exits, conds, steps, adds, readBody, strategyName, actions: {
      error: "#sbt-error", crypto: () => { $("#bt-what").value = "delta"; showBacktestPane("delta"); }, cryptoOn: () => ![...$("#bt-what").options].find((o) => o.value === "delta").hidden,
      fill, foot: (setup, keep) => [payoffNow, h("span", { class: "sb-gap" }), h("button", { type: "button", text: "Save", onclick: keep.save }), h("button", { type: "button", text: "Save as new", onclick: keep.saveAs }),
        h("button", { type: "button", text: "Compare", onclick: compare.open }), h("button", { type: "button", text: "Create algo", onclick: () => toAlgo(setup()) }), run] } });
    sync(); sbtPage.refresh(true);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      showError("#sbt-error", null); busy(run, true, "Running…");
      const body = readBody(), name = sbtPage.title() || "Option strategy";
      try {
        const r = await api("/backtest/structure", { method: "POST", body });
        remember(name, body, r);
        $("#bt-structures").append($("#bt-result")); renderBacktest(r); offerDeploy("structure", body, r);
        $("#sbt-setup").hidden = true; $("#sbt-payoff-result").hidden = true; $("#bt-deploy").hidden = true;
        $("#bt-structure-result").hidden = false;
        strategyResult.show($("#bt-structure-result"), r, name, { change: showSetup, compare: compare.open, excel: () => exportBacktest(),
          algo: () => { const panel = $("#bt-deploy"); panel.hidden = false; panel.scrollIntoView({ behavior: "smooth", block: "center" }); } });
        $("#tab-backtest").scrollIntoView({ block: "start" });
      } catch (err) { showError("#sbt-error", err); }
      busy(run, false);
    });
    let lastPayoff = null;
    const payoff = async (button, premiums, labels) => {
      showError("#sbt-error", null); busy(button, true, "Working…");
      const opt = (name) => (form[name].value === "" ? null : Number(form[name].value));
      const body = { structure: form.structure.value, underlying: form.underlying.value, expiry_kind: form.expiry_kind.value,
        expiry_ahead: Number(form.expiry_ahead.value || 0), k: Number(form.k.value || 0), w: Number(form.w.value || 1), legs: ownLegs(), lots: Number(form.lots.value || 1), margin_pct: Number(form.margin_pct.value || 11.3),
        iv_scale: Number(form.iv_scale.value || 1), spot: opt("spot"), iv_pct: opt("iv_pct"), days: opt("days"), far_days: opt("far_days"), premiums, labels };
      if (premiums && lastPayoff) Object.assign(body, { spot: lastPayoff.spot, iv_pct: lastPayoff.iv_pct, days: lastPayoff.days, far_days: lastPayoff.far_days, series_days: lastPayoff.series_days });
      try { lastPayoff = await api("/options/payoff", { method: "POST", body }); renderPayoff(lastPayoff); }
      catch (err) { showError("#sbt-error", err); }
      busy(button, false);
    };
    $("#sbt-payoff").addEventListener("click", (event) => payoff(event.currentTarget, null));
    let resizeTimer = null, drawnWidth = 0;
    window.addEventListener("resize", () => {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        const host = $("#sbt-payoff-chart"), w = host.clientWidth;
        if (lastPayoff && !$("#sbt-payoff-result").hidden && Math.abs(w - drawnWidth) > 24) { drawnWidth = w; drawPayoff(host, $("#sbt-payoff-legend"), lastPayoff); }
      }, 200);
    });
    $("#sbt-payoff-again").addEventListener("click", (event) => {
      const boxes = $$("#sbt-payoff-inputs input[name=premium]"), legs = lastPayoff ? lastPayoff.legs : [];
      const values = [], labels = [];
      boxes.forEach((el, n) => {
        const leg = legs[n] || {}, same = el.value !== "" && Number(el.value) === leg.premium;
        if (el.value === "" || (same && leg.source === "model")) { values.push(null); labels.push(null); return; }   // modelled
        values.push(Number(el.value));
        labels.push(same ? leg.source : "typed");
      });
      payoff(event.currentTarget, values, labels);
    });
  }

  function renderPayoff(r) {
    $("#sbt-payoff-result").hidden = false;
    const tile = (k, v, s, cls) => h("div", { class: "tile" }, h("div", { class: "k", text: k }), h("div", { class: "v " + (cls || ""), text: v }), s ? h("div", { class: "s", text: s }) : null);
    const far = r.far_days != null ? ` · far ${r.far_days.toFixed(1)} days` : "";
    $("#sbt-payoff-title").textContent = `${r.name} · ${r.underlying} ${inr2.format(r.spot)} · IV ${r.iv_pct}% · ${r.days.toFixed(1)} days to expiry${far}`;
    $("#sbt-payoff-tiles").replaceChildren(
      tile(r.credit ? "Net credit" : "Net debit", rupees(Math.abs(r.net_rupees)), `${inr2.format(Math.abs(r.net_premium))} per unit × ${r.quantity}`, r.credit ? "pos" : "neg"),
      tile("Max profit", r.unlimited_profit ? "Unlimited" : rupees(r.max_profit), extremeWhere(r, r.unlimited_profit, r.max_profit_at) + " at expiry", "pos"),
      tile("Max loss", r.unlimited_loss ? "Unlimited" : rupees(r.max_loss),
        [extremeWhere(r, r.unlimited_loss, r.max_loss_at), r.reward_risk != null ? `reward : risk ${r.reward_risk}` : null].filter(Boolean).join(" · "), "neg"),
      tile("Breakeven" + (r.breakevens.length === 1 ? "" : "s"), r.breakevens.length ? r.breakevens.map((b) => inr.format(b)).join(" / ") : "–",
        r.breakevens.length ? r.breakevens.map((b) => pct((b / r.spot - 1) * 100)).join(" / ") + " from spot" : "none in range"),
      tile("Chance of profit", r.pop_pct == null ? "–" : r.pop_pct + "%", "lognormal at this IV"),
      tile("Expected move", r.expected_move ? `±${r.expected_move.pct.toFixed(2)}%` : "–",
        r.expected_move ? `${r.underlying} ${inr.format(r.expected_move.low)} to ${inr.format(r.expected_move.high)} by expiry, about a 68% chance` : "no time left to expiry"),
      tile("Margin (estimate)", rupees(r.margin), "SPAN + exposure + net premium paid; the broker's figure decides"),
      tile("Delta", inr2.format(r.greeks.delta), "₹ per 1 point move"),
      tile("Theta", rupees(r.greeks.theta), "₹ per day", r.greeks.theta >= 0 ? "pos" : "neg"),
      tile("Vega", rupees(r.greeks.vega), "₹ per 1% IV"),
      tile("Gamma", r.greeks.gamma.toFixed(3), "delta change per point"));
    drawPayoff($("#sbt-payoff-chart"), $("#sbt-payoff-legend"), r);
    $("#sbt-payoff-legs").replaceChildren(table([
      { label: "Side", get: (g) => g.side, tone: (g) => (g.side === "BUY" ? "pos" : "neg") },
      { label: "Lots", num: true, get: (g) => g.lots }, { label: "Qty", num: true, get: (g) => g.quantity },
      { label: "Contract", get: (g) => (g.type === "FUT" ? "Futures" : `${inr.format(g.strike)} ${g.type} (${strikeWords(g.strikes)})`) },
      { label: "Expiry", get: (g) => `${g.expiry === "near" ? "Near" : seriesWord(g.expiry)} (${g.days.toFixed(1)} d)` },
      { label: "Premium", num: true, get: (g) => inr2.format(g.premium) },
      { label: "Price from", get: (g) => premiumSource(g.source) },
      { label: "IV %", num: true, get: (g) => (g.iv_pct == null ? "–" : g.iv_pct.toFixed(2) + (g.iv_implied || g.source === "model" ? "" : "*")) },
      { label: "Delta", num: true, get: (g) => g.delta.toFixed(3) }, { label: "Gamma", num: true, get: (g) => g.gamma.toFixed(5) },
      { label: "Theta/day", num: true, get: (g) => inr2.format(g.theta) }, { label: "Vega", num: true, get: (g) => inr2.format(g.vega) },
    ], r.legs, "No legs."));
    $("#sbt-payoff-inputs").replaceChildren(...r.legs.map((g) => {
      const name = `${g.side === "BUY" ? "Buy" : "Sell"} ${g.type === "FUT" ? "Futures" : `${inr.format(g.strike)} ${g.type}`}${g.expiry && g.expiry !== "near" ? ` (${seriesWord(g.expiry).toLowerCase()})` : ""}`;
      return h("label", { text: name + " " }, h("input", { name: "premium", type: "number", min: "0", step: "0.05", value: g.premium, style: "width:7em" }));
    }));
    const unpriced = r.legs.some((g) => g.iv_pct != null && !g.iv_implied && g.source !== "model")
      ? ["* No volatility gives that premium, so that leg uses the IV in the title."] : [];
    $("#sbt-payoff-note").textContent = [...(r.sources || []).map((x) => x[0].toUpperCase() + x.slice(1) + "."), ...r.notes, ...unpriced].join(" ");
    $("#sbt-payoff-result").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  // Index level(s) of a maximum, in words: a run {from, to}; from 0 reaches down to a crash, to null carries on above.
  function levelWords(run) {
    if (run.from === 0 && run.to === 0) return "on a fall to 0";
    if (run.from === 0) return `${inr.format(run.to)} or lower`;
    if (run.to == null) return `${inr.format(run.from)} or higher`;
    if (run.from === run.to) return `at ${inr.format(run.from)}`;
    return `${inr.format(run.from)} to ${inr.format(run.to)}`;
  }

  function extremeWhere(r, unlimited, runs) {
    if (unlimited) return `as ${r.underlying} rises`;
    return runs && runs.length ? `${r.underlying} ${runs.map(levelWords).join(runs.length > 1 && runs.some((x) => x.from === 0 || x.to == null) ? ", or " : " or ")}` : "";
  }

  function premiumSource(source) {
    return { "Kite live": "Kite, live", "Kite last price": "Kite, last trade", "Kite previous close": "Kite, previous close",
      model: "Model", given: "Typed", typed: "Typed" }[source] || source;
  }

  function drawPayoff(host, legend, r) {
    const NS = "http://www.w3.org/2000/svg";
    // Drawn at the box's own width (labels stay 11px on a phone), redrawn when the window is resized.
    const W = Math.round(Math.min(Math.max(host.clientWidth || 1000, 340), 1000)), H = W < 640 ? 330 : 396;
    const pad = { l: W < 640 ? 62 : 78, r: 16, t: 42, b: 42 };
    const svg = (tag, attrs) => { const el = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v); return el; };
    const pts = r.payoff, xs = pts.map((p) => p.spot), all = pts.flatMap((p) => [p.expiry, p.today]);
    let lo = Math.min(0, ...all), hi = Math.max(0, ...all);
    const span = hi - lo || 1; lo -= span * 0.06; hi += span * 0.06;
    const x0 = xs[0], x1 = xs[xs.length - 1];
    const x = (v) => pad.l + ((v - x0) / (x1 - x0 || 1)) * (W - pad.l - pad.r);
    const y = (v) => pad.t + (1 - (v - lo) / (hi - lo)) * (H - pad.t - pad.b);
    const compact = (v) => { const a = Math.abs(v), sgn = v < 0 ? "−" : ""; return sgn + "₹" + (a >= 1e7 ? (a / 1e7).toFixed(2) + " Cr" : a >= 1e5 ? (a / 1e5).toFixed(2) + " L" : inr.format(a)); };
    const root = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": `Profit and loss of ${r.name} against the index level, at expiry and today` });
    for (let i = 0; i <= 4; i++) {
      const value = lo + ((hi - lo) * i) / 4, yy = y(value);
      root.append(svg("line", { class: "grid", x1: pad.l, x2: W - pad.r, y1: yy, y2: yy }));
      const label = svg("text", { x: pad.l - 8, y: yy + 4, "text-anchor": "end" }); label.textContent = compact(value); root.append(label);
    }
    const ticks = W < 640 ? 3 : 5;
    for (let i = 0; i <= ticks; i++) {
      const v = x0 + ((x1 - x0) * i) / ticks;
      const label = svg("text", { x: x(v), y: H - pad.b + 16, "text-anchor": i === 0 ? "start" : i === ticks ? "end" : "middle" }); label.textContent = inr.format(v); root.append(label);
    }
    // Expected move: one standard deviation either side of spot by the near expiry, shaded behind everything.
    const move = r.expected_move && r.expected_move.high > x0 && r.expected_move.low < x1 ? r.expected_move : null;
    if (move) {
      const a = x(Math.max(move.low, x0)), b = x(Math.min(move.high, x1));
      root.append(svg("rect", { x: a, y: pad.t, width: Math.max(b - a, 1), height: H - pad.t - pad.b, fill: "var(--s6)", opacity: 0.08 }));
      [move.low, move.high].forEach((v) => { if (v > x0 && v < x1) root.append(svg("line", { x1: x(v), x2: x(v), y1: pad.t, y2: H - pad.b, stroke: "var(--s6)", "stroke-width": 1, "stroke-dasharray": "5 4", opacity: 0.6 })); });
    }
    // Profit shaded green, loss red, under the expiry line.
    const area = (keep, color) => {
      let d = `M${x(x0).toFixed(1)},${y(0).toFixed(1)}`;
      pts.forEach((p) => { d += `L${x(p.spot).toFixed(1)},${y(keep(p.expiry)).toFixed(1)}`; });
      d += `L${x(x1).toFixed(1)},${y(0).toFixed(1)}Z`;
      root.append(svg("path", { d, fill: color, opacity: 0.14, stroke: "none" }));
    };
    area((v) => Math.max(v, 0), "var(--good)"); area((v) => Math.min(v, 0), "var(--bad)");
    root.append(svg("line", { x1: pad.l, x2: W - pad.r, y1: y(0), y2: y(0), stroke: "var(--muted)", "stroke-width": 1 }));
    root.append(svg("line", { x1: x(r.spot), x2: x(r.spot), y1: pad.t, y2: H - pad.b, stroke: "var(--s4)", "stroke-width": 1, "stroke-dasharray": "4 3" }));
    r.breakevens.forEach((b) => root.append(svg("line", { x1: x(b), x2: x(b), y1: pad.t - 4, y2: y(0), stroke: "var(--text2)", "stroke-width": 1, "stroke-dasharray": "2 3", opacity: 0.7 })));
    const line = (key, color, dash) => {
      const d = pts.map((p, i) => `${i ? "L" : "M"}${x(p.spot).toFixed(1)},${y(p[key]).toFixed(1)}`).join("");
      root.append(svg("path", { d, fill: "none", stroke: color, "stroke-width": 2, "stroke-dasharray": dash || "none", "stroke-linejoin": "round" }));
    };
    line("today", "var(--s2)", "6 4"); line("expiry", "var(--s1)");
    r.breakevens.forEach((b) => root.append(svg("circle", { cx: x(b), cy: y(0), r: 4, fill: "var(--surface)", stroke: "var(--text2)", "stroke-width": 2 })));
    const left = pad.l, right = W - pad.r;
    // Bold, with a halo in the page colour so a label stays readable where it crosses a line.
    const text = (str, attrs) => { const el = svg("text", { "font-weight": 600, "paint-order": "stroke", stroke: "var(--surface)", "stroke-width": 4, "stroke-linejoin": "round", ...attrs });
      el.textContent = str; root.append(el); return el; };
    const width = (str) => str.length * 6.4;
    // Breakevens: labels above the plot, in two rows, pushed right when both rows are taken. Spot: under the axis.
    const rowEnds = [-Infinity, -Infinity];
    r.breakevens.forEach((b) => {
      const str = `Breakeven ${inr.format(b)} (${pct((b / r.spot - 1) * 100)})`, w = width(str);
      let cx = Math.min(Math.max(x(b), left + w / 2), right - w / 2);
      let row = rowEnds.findIndex((end) => cx - w / 2 > end + 8);
      if (row < 0) { row = rowEnds[0] <= rowEnds[1] ? 0 : 1; cx = rowEnds[row] + 8 + w / 2; }
      rowEnds[row] = cx + w / 2;
      text(str, { x: cx, y: 14 + row * 16, "text-anchor": "middle", style: "fill:var(--text)" });
    });
    const spotStr = `Spot ${inr.format(r.spot)}`, sw = width(spotStr), spotX = Math.min(Math.max(x(r.spot), left + sw / 2), right - sw / 2);
    text(spotStr, { x: spotX, y: H - 4, "text-anchor": "middle", style: "fill:var(--s4)" });
    // The expected-move edges share the spot row, each shown only where it clears the spot label.
    if (move) {
      [[move.low, "end", `−1 SD ${inr.format(move.low)}`], [move.high, "start", `+1 SD ${inr.format(move.high)}`]].forEach(([v, anchor, str]) => {
        if (v <= x0 || v >= x1) return;
        const w = width(str), at = x(v) + (anchor === "end" ? -4 : 4), from = anchor === "end" ? at - w : at;
        if (from < left - pad.l + 2 || from + w > W - 2 || (from < spotX + sw / 2 + 6 && from + w > spotX - sw / 2 - 6)) return;
        text(str, { x: at, y: H - 4, "text-anchor": anchor, style: "fill:var(--s6)" });
      });
    }
    // Max profit and max loss: highlight the index range on the expiry line and say the index level(s).
    // Profit labels go above the line and loss labels below it: at an extreme the rest of the curve is on the other side.
    // A label that would overlap one already placed goes to the other side of the line.
    const placed = [];
    const extreme = (runs, value, title, color, above) => runs.forEach((run) => {
      const from = Math.max(run.from, x0), to = run.to == null ? x1 : Math.min(run.to, x1), yy = y(value);
      const words = `${title} ${compact(Math.abs(value))} · ${levelWords(run)}`, w = width(words);
      let cx, anchor = "middle";
      if (to < x0) { cx = left + 4; anchor = "start"; }
      else if (from > x1) { cx = right - 4; anchor = "end"; }
      else {
        root.append(svg("line", { x1: x(from), x2: x(Math.max(to, from)), y1: yy, y2: yy, stroke: color, "stroke-width": 6, "stroke-linecap": "round", opacity: 0.45 }));
        root.append(svg("circle", { cx: x((from + to) / 2), cy: yy, r: 4, fill: color }));
        cx = Math.min(Math.max(x((from + to) / 2), left + w / 2 + 2), right - w / 2 - 2);
      }
      const x0b = anchor === "start" ? cx : anchor === "end" ? cx - w : cx - w / 2;
      let ty = above ? yy - 10 : yy + 17;
      if (placed.some((b) => b.y === ty && x0b < b.x1 + 8 && x0b + w > b.x0 - 8)) ty = above ? yy + 17 : yy - 10;
      placed.push({ x0: x0b, x1: x0b + w, y: ty });
      text((to < x0 ? "← " : "") + words + (from > x1 ? " →" : ""), { x: cx, y: ty, "text-anchor": anchor, style: `fill:${color}` });
    });
    const unlimited = (title, color, up) => {
      const last = pts[pts.length - 1];
      text(`${title} unlimited as ${r.underlying} rises →`, { x: right - 4, y: Math.min(Math.max(y(last.expiry) + (up ? -10 : 17), pad.t - 2), H - pad.b + 2), "text-anchor": "end", style: `fill:${color}` });
    };
    if (r.unlimited_profit) unlimited("Profit", "var(--good)", true); else extreme(r.max_profit_at || [], r.max_profit, "Max profit", "var(--good)", true);
    if (r.unlimited_loss) unlimited("Loss", "var(--bad)", false); else extreme(r.max_loss_at || [], r.max_loss, "Max loss", "var(--bad)", false);
    const cross = svg("line", { class: "cross", y1: pad.t, y2: H - pad.b, visibility: "hidden" });
    root.append(cross);
    const tip = $("#tooltip");
    root.addEventListener("pointermove", (event) => {
      const box = root.getBoundingClientRect();
      const px = ((event.clientX - box.left) / box.width) * W, at = x0 + ((px - pad.l) / (W - pad.l - pad.r)) * (x1 - x0);
      let i = 0; pts.forEach((p, n) => { if (Math.abs(p.spot - at) < Math.abs(pts[i].spot - at)) i = n; });
      cross.setAttribute("x1", x(pts[i].spot)); cross.setAttribute("x2", x(pts[i].spot)); cross.setAttribute("visibility", "visible");
      tip.replaceChildren(h("div", {}, h("strong", { text: `${r.underlying} ${inr2.format(pts[i].spot)} (${pct((pts[i].spot / r.spot - 1) * 100)})` })),
        h("div", {}, h("i", { style: "background:var(--s1)" }), `At expiry: ${rupees(pts[i].expiry)}`),
        h("div", {}, h("i", { style: "background:var(--s2)" }), `Today: ${rupees(pts[i].today)}`));
      tip.hidden = false;
      const tw = tip.offsetWidth, left = event.clientX + 14 + tw > window.innerWidth ? event.clientX - tw - 14 : event.clientX + 14;
      tip.style.left = left + "px"; tip.style.top = Math.max(8, event.clientY - 20) + "px";
    });
    root.addEventListener("pointerleave", () => { cross.setAttribute("visibility", "hidden"); tip.hidden = true; });
    host.replaceChildren(root);
    legend.replaceChildren(h("span", {}, h("i", { style: "background:var(--s1)" }), "At expiry"), h("span", {}, h("i", { style: "background:var(--s2)" }), "Today (T+0)"),
      h("span", {}, h("i", { style: "background:var(--s4)" }), "Spot now"), h("span", {}, "○ Breakeven (no profit, no loss)"),
      h("span", {}, h("i", { style: "background:var(--good)" }), "Max profit"), h("span", {}, h("i", { style: "background:var(--bad)" }), "Max loss"),
      ...(r.expected_move ? [h("span", {}, h("i", { style: "background:var(--s6);opacity:.5" }), "Expected move (±1 SD, about 68%)")] : []));
  }

  function startPortfolios() {
    const form = $("#form-pbt"), list = state.app.portfolios;
    form.portfolio.replaceChildren(...list.map((p) => h("option", { value: p.key, text: p.name })), h("option", { value: "", text: "Custom…" }));
    const total = () => { const sum = $$("#pbt-weights .wrow").reduce((a, row) => a + Number($("input[name=weight]", row).value || 0), 0);
      $("#pbt-total").textContent = `Total ${sum.toFixed(1)}% ${Math.abs(sum - 100) < 0.01 ? "✓" : "(must be 100%)"}`; };
    const row = (symbol, weight) => { const el = h("div", { class: "row wrow" },
      h("label", {}, "ETF or stock", h("input", { name: "symbol", value: symbol, placeholder: "NIFTYBEES or CASH", required: true })),
      h("label", {}, "Weight %", h("input", { name: "weight", type: "number", min: 0, max: 100, step: 0.5, value: weight, required: true })),
      h("button", { type: "button", text: "Remove", onclick: () => { el.remove(); total(); } }));
      $("input[name=weight]", el).addEventListener("input", total); return el; };
    const load = () => {
      const p = list.find((x) => x.key === form.portfolio.value);
      if (p) { $("#pbt-weights").replaceChildren(...Object.entries(p.weights).map(([sym, w]) => row(sym.replace(/\.NS$/, ""), w)));
        $("#pbt-desc").replaceChildren(h("span", { text: p.about }), marketBadges(p.markets)); }
      else $("#pbt-desc").textContent = "Your own mix: any NSE ETFs or stocks, plus CASH. Weights must add up to 100%.";
      total();
    };
    form.portfolio.addEventListener("change", load); load();
    $("#pbt-add").addEventListener("click", () => { $("#pbt-weights").append(row("", 0)); form.portfolio.value = ""; total(); });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = $("button[type=submit]", form); showError("#pbt-error", null); busy(button, true, "Running…");
      const weights = {}; $$("#pbt-weights .wrow").forEach((r) => { weights[$("input[name=symbol]", r).value.trim().toUpperCase()] = Number($("input[name=weight]", r).value); });
      const preset = list.find((x) => x.key === form.portfolio.value);
      const same = preset && Object.keys(weights).length === Object.keys(preset.weights).length && Object.entries(preset.weights).every(([k, v]) => weights[k.replace(/\.NS$/, "")] === v);
      const body = { portfolio: form.portfolio.value, rebalance: form.rebalance.value, capital: Number(form.capital.value),
        cash_rate_pct: Number(form.cash_rate_pct.value), cost_pct: Number(form.cost_pct.value), start: form.start.value || null, end: form.end.value || null,
        ...(same ? {} : { weights }) };
      try { const r = await api("/backtest/portfolio", { method: "POST", body }); $("#bt-portfolio").append($("#bt-result")); renderBacktest(r); }
      catch (err) { showError("#pbt-error", err); }
      busy(button, false);
    });
  }

  function startScreens() {
    const form = $("#form-screen"), list = state.app.screens;
    form.screen.replaceChildren(...list.map((x) => h("option", { value: x.key, text: x.name })));
    const universes = ["nifty50", "nifty100", "nifty200", "nifty500", "niftymidcap150", "niftysmallcap250", "niftymicrocap250", "niftytotalmarket"];
    form.universe.replaceChildren(...universes.map((id) => h("option", { value: id, text: id.replace("nifty", "Nifty ").replace("smallcap", "Smallcap ").replace("midcap", "Midcap ").replace("microcap", "Microcap ").replace("totalmarket", "Total Market") })));
    const sync = () => { const x = list.find((y) => y.key === form.screen.value); $("#screen-desc").textContent = x.about; form.universe.value = x.universe; };
    form.screen.addEventListener("change", sync); sync();
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = $("button[type=submit]", form); showError("#screen-error", null); busy(button, true, "Screening…");
      try {
        const r = await api("/screens/run", { method: "POST", body: { screen: form.screen.value, universe: form.universe.value } });
        const pctv = (v) => (v == null ? "–" : v.toFixed(1));
        $("#screen-result").replaceChildren(
          h("p", { class: "hint", text: `${r.passed} of ${r.checked} ${r.universe_name} stocks pass (${r.missing} without figures yet). Rules: ${r.rules.join(" · ")}` }),
          r.note ? h("div", { class: "warnbox", text: r.note }) : "",
          table([{ label: "Stock", get: (x) => h("button", { type: "button", class: "linkish", text: x.symbol.replace(/\.NS$/, ""), onclick: () => openStock(x.symbol) }) },
            { label: "Company", get: (x) => x.name }, { label: "Industry", get: (x) => x.industry },
            { label: "Mkt cap", num: true, get: (x) => crore(x.market_cap) }, { label: "P/E", num: true, get: (x) => pctv(x.pe) },
            { label: "P/B", num: true, get: (x) => pctv(x.pb) }, { label: "ROE %", num: true, get: (x) => pctv(x.roe) },
            { label: "Debt/Eq", num: true, get: (x) => (x.debt_to_equity == null ? "–" : x.debt_to_equity.toFixed(2)) },
            { label: "Profit growth %", num: true, get: (x) => pctv(x.earnings_growth) }, { label: "PEG", num: true, get: (x) => (x.peg == null ? "–" : x.peg.toFixed(2)) },
            ...(r.screen === "greenblatt" ? [{ label: "Magic rank", num: true, get: (x) => x.magic }] : [])], r.stocks, "No stock passes every rule."));
      } catch (err) { showError("#screen-error", err); }
      busy(button, false);
    });
  }

  function startOptionsBacktest() {
    const form = $("#form-obt");
    wireRR(form, ["stop_pct", "stop_rs"], ["target_pct", "target_rs"], { of: "the premium", rs: "maximum loss" });
    strategyOptions(form.strategy); intervalOptions(form.interval); form.strategy.value = "supertrend"; watchTradeType(form);
    mountSteps("obt-steps", "option", form);
    mountAdds("obt-adds", "option", form, "obt-steps");
    const today = state.app.today, from = new Date(today); from.setFullYear(from.getFullYear() - 2);
    form.start.value = from.toISOString().slice(0, 10); form.end.value = today;
    const params = () => {
      const strategy = state.app.strategies.find((x) => x.key === form.strategy.value);
      const desc = $("#obt-desc"); if (desc) desc.replaceChildren(strategyBlurb(strategy));
      $("#obt-params").replaceChildren(...strategy.params.map((p) => h("label", {}, p.label, h("input", { name: "p_" + p.name, type: "number", min: p.minimum, max: p.maximum, step: p.integer ? 1 : 0.1, value: p.default, required: true }))));
    };
    form.strategy.addEventListener("change", params); params();
    form.underlying.addEventListener("change", () => { form.expiry_weekday.value = ["SENSEX", "BANKEX", "SENSEX50"].includes(form.underlying.value) ? "3" : "1"; });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = $("button[type=submit]", form); showError("#obt-error", null); syncSharedDates(); busy(button, true, "Running…");
      const strategyParams = {}; $$("#obt-params input").forEach((input) => { strategyParams[input.name.slice(2)] = Number(input.value); });
      const body = { underlying: form.underlying.value, start: form.start.value, end: form.end.value, interval: form.interval.value, strategy: form.strategy.value,
        strategy_params: strategyParams, side: form.side.value, moneyness: Number(form.moneyness.value), lots: Number(form.lots.value),
        min_days: Number(form.min_days.value), expiry_weekday: Number(form.expiry_weekday.value), stop_pct: Number(form.stop_pct.value || 0),
        target_pct: Number(form.target_pct.value || 0), iv_scale: Number(form.iv_scale.value), slippage_pct: Number(form.slippage_pct.value), capital: Number(form.capital.value),
        stop_rs: Number(form.stop_rs.value || 0), target_rs: Number(form.target_rs.value || 0), ...rrFields(form, ["target_pct", "target_rs"]), steps: $("#obt-steps").read(), adds: $("#obt-adds").read(),
        trade_type: form.trade_type.value };
      try { const r = await api("/backtest/options", { method: "POST", body }); $("#bt-options").append($("#bt-result")); renderBacktest(r); offerDeploy("options", body, r); }
      catch (err) { showError("#obt-error", err); }
      busy(button, false);
    });
  }

  // -- Previous Day Breakout backtest (NIFTY option buying) ------------------------------------------

  async function startPrevdayBacktest() {
    const form = $("#form-pdbt");
    const today = state.app.today, from = new Date(today); from.setFullYear(from.getFullYear() - 2);
    form.start.value = from.toISOString().slice(0, 10); form.end.value = today;
    let meta = null;
    try { meta = await api("/scalper/prevday"); } catch (err) { /* the table falls back to the defaults below */ }
    const strikes = (meta && meta.strikes) || { itm200: "200 ITM", itm150: "150 ITM", itm100: "100 ITM", itm50: "50 ITM", atm_itm: "ATM, ITM side",
      atm: "ATM (nearest)", atm_otm: "ATM, OTM side", otm50: "50 OTM", otm100: "100 OTM", otm150: "150 OTM", otm200: "200 OTM" };
    const rows = (meta && meta.rows) || { 0: "Expiry day (Tuesday)", 1: "1 day before (Monday)", 2: "2 days before (Friday)", 3: "3 days before (Thursday)", 4: "4 or more days before (Wednesday)" };
    const table0 = (meta && meta.settings.rules.table) || { 0: "itm150", 1: "itm100", 2: "atm_itm", 3: "atm_otm", 4: "otm100" };
    $("#pdbt-table").replaceChildren(...Object.keys(rows).sort().map((k) => h("label", {}, rows[k],
      h("select", { name: "row_" + k }, Object.entries(strikes).map(([v, t]) => h("option", { value: v, text: t, selected: table0[k] === v }))))));
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = $("button[type=submit]", form); showError("#pdbt-error", null); syncSharedDates(); busy(button, true, "Running…");
      const setups = ["breakout", "gap", "trap"].filter((k) => form["setup_" + k].checked);
      const table = {}; Object.keys(rows).forEach((k) => { table[k] = form["row_" + k].value; });
      const n = (name) => Number(form[name].value);
      const rules = { setups, table, rr: n("rr"), levels: form.levels.value, wick: n("wick") / 100, min_body: n("min_body") / 100, big: n("big"),
        trap_window: n("trap_window"), min_gap: n("min_gap"), gap_until: form.gap_until.value, last_entry: form.last_entry.value,
        buffer: n("buffer") / 100, min_risk: n("min_risk"), max_risk: n("max_risk"), be_at: n("be_at") / 100 };
      const body = { start: form.start.value, end: form.end.value, capital: n("capital"), lots: n("lots"), slippage: n("slippage"), iv_scale: n("iv_scale"), rules };
      try { const r = await api("/backtest/prevday", { method: "POST", body }); $("#bt-prevday").append($("#bt-result")); renderBacktest(r); }
      catch (err) { showError("#pdbt-error", err); }
      busy(button, false);
    });
  }

  // -- EMA Retest backtest (index option buying) ------------------------------------------------------

  function startEmaRetestBacktest() {
    const form = $("#form-erbt");
    const today = state.app.today, from = new Date(today); from.setFullYear(from.getFullYear() - 1);
    form.start.value = from.toISOString().slice(0, 10); form.end.value = today;
    const sync = () => { form.offset.disabled = form.slippage.disabled = form.iv_scale.disabled = form.trade_on.value !== "options"; };
    form.trade_on.addEventListener("change", sync); sync();
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = $("button[type=submit]", form); showError("#erbt-error", null); syncSharedDates(); busy(button, true, "Running…");
      const n = (name) => Number(form[name].value);
      const rules = { ema: n("ema"), timeframe: form.timeframe.value, cross: form.cross.value, pullback: n("pullback"), entry: form.entry.value,
        valid: n("valid"), stop: form.stop.value, hard_stop: n("hard_stop"), min_risk: n("min_risk"), max_risk: n("max_risk"), rr: n("rr"),
        start: form.start_time.value, last_entry: form.last_entry.value, max_trades: n("max_trades"), sides: form.sides.value };
      const body = { start: form.start.value, end: form.end.value, capital: n("capital"), lots: n("lots"), underlying: form.underlying.value,
        trade_on: form.trade_on.value, offset: n("offset"), slippage: n("slippage"), iv_scale: n("iv_scale"), rules };
      try { const r = await api("/backtest/emaretest", { method: "POST", body }); $("#bt-emaretest").append($("#bt-result")); renderBacktest(r); }
      catch (err) { showError("#erbt-error", err); }
      busy(button, false);
    });
  }

  // -- margin calculator: Zerodha's margin for a set of legs ------------------------------------------

  const mc = { underlyings: [], contracts: [], legs: [], loaded: "" };

  function startMarginCalc() {
    const form = $("#form-mc");
    form.underlying.addEventListener("change", () => loadMarginContracts());
    form.expiry.addEventListener("change", fillMarginStrikes);
    form.kind.addEventListener("change", fillMarginStrikes);
    form.addEventListener("submit", (event) => {
      event.preventDefault(); showError("#mc-error", null);
      const contract = marginContract();
      if (!contract) { showError("#mc-error", new Error(`${bl()} lists no such contract. Pick another strike or expiry.`)); return; }
      const lots = Number(form.lots.value);
      if (!Number.isInteger(lots) || lots < 1 || lots > 500) { showError("#mc-error", new Error("Lots must be a whole number from 1 to 500.")); return; }
      mc.legs.push({ underlying: form.underlying.value, contract, side: form.side.value, lots });
      renderMarginLegs();
    });
    $("#mc-calc").addEventListener("click", calculateMargin);
    $("#mc-clear").addEventListener("click", () => { mc.legs = []; renderMarginLegs(); });
    $("#mc-product").addEventListener("change", () => { $("#mc-result").hidden = true; });
    renderMarginLegs();
  }

  async function loadMarginUnderlyings() {
    let r;
    try { r = await api("/margin/underlyings"); } catch (err) { showError("#mc-error", err); return; }
    const note = $("#mc-unavailable");
    note.textContent = r.reason || ""; note.hidden = !r.reason;
    mc.underlyings = r.underlyings;
    const sel = $("#form-mc").underlying, keep = sel.value;
    const groups = {};
    r.underlyings.forEach((u) => { (groups[u.group] = groups[u.group] || []).push(u); });
    sel.replaceChildren(...Object.entries(groups).map(([group, rows]) => h("optgroup", { label: group },
      rows.map((u) => h("option", { value: u.name, text: u.group === "MCX" ? u.name : `${u.name} · lot ${u.lot_size}` })))));
    if (!r.underlyings.length) { showError("#mc-error", new Error(`No F&O contracts are loaded yet. Log in to ${bl()} and refresh the F&O list below.`)); return; }
    if (keep && r.underlyings.some((u) => u.name === keep)) sel.value = keep;
    if (mc.loaded !== sel.value) await loadMarginContracts();
  }

  async function loadMarginContracts() {
    const form = $("#form-mc"), name = form.underlying.value;
    if (!name) return;
    showError("#mc-error", null);
    form.expiry.replaceChildren(h("option", { value: "", text: "Loading…" }));
    try { mc.contracts = (await api(`/margin/contracts?underlying=${encodeURIComponent(name)}`)).contracts; mc.loaded = name; }
    catch (err) { mc.contracts = []; mc.loaded = ""; showError("#mc-error", err); }
    const expiries = [...new Set(mc.contracts.map((c) => c.expiry))];
    form.expiry.replaceChildren(...expiries.map((e) => h("option", { value: e, text: e })));
    fillMarginStrikes();
  }

  function fillMarginStrikes() {
    const form = $("#form-mc"), kind = form.kind.value;
    const options = mc.contracts.filter((c) => c.expiry === form.expiry.value && c.type !== "FUT");
    const futures = mc.contracts.some((c) => c.expiry === form.expiry.value && c.type === "FUT");
    [...form.kind.options].forEach((o) => { o.disabled = o.value === "FUT" ? !futures : !options.length; });
    if (form.kind.selectedOptions[0] && form.kind.selectedOptions[0].disabled) {
      const usable = [...form.kind.options].find((o) => !o.disabled); if (usable) form.kind.value = usable.value;
    }
    const isFut = form.kind.value === "FUT";
    $(".mc-strike", form).hidden = isFut;
    if (isFut) return;
    const strikes = [...new Set(options.filter((c) => c.type === form.kind.value).map((c) => c.strike))].sort((a, b) => a - b);
    const keep = Number(form.strike.value);
    form.strike.replaceChildren(...strikes.map((k) => h("option", { value: k, text: k.toLocaleString("en-IN") })));
    if (strikes.includes(keep)) form.strike.value = keep;
    else if (strikes.length) form.strike.value = strikes[Math.floor(strikes.length / 2)];
  }

  function marginContract() {
    const form = $("#form-mc"), kind = form.kind.value;
    return mc.contracts.find((c) => c.expiry === form.expiry.value && c.type === kind && (kind === "FUT" || c.strike === Number(form.strike.value)));
  }

  function renderMarginLegs() {
    const host = $("#mc-legs");
    $("#mc-result").hidden = true;
    $("#mc-calc").disabled = $("#mc-clear").disabled = !mc.legs.length;
    if (!mc.legs.length) { host.replaceChildren(h("p", { class: "hint", text: "No legs yet. Pick a contract above and press Add leg." })); return; }
    const lotsInput = (leg) => { const input = h("input", { type: "number", min: 1, max: 500, value: leg.lots, "aria-label": "Lots", style: "width:5em" });
      input.addEventListener("change", () => { const v = Number(input.value); if (Number.isInteger(v) && v >= 1 && v <= 500) leg.lots = v; else input.value = leg.lots; $("#mc-result").hidden = true; });
      return input; };
    host.replaceChildren(table([
      { label: "Buy or Sell", get: (l) => h("span", { class: l.side === "BUY" ? "up" : "down", text: l.side === "BUY" ? "Buy" : "Sell" }) },
      { label: "Contract", get: (l) => l.contract.tradingsymbol },
      { label: "Expiry", get: (l) => l.contract.expiry },
      { label: "Lots", get: lotsInput },
      { label: "Quantity", num: true, get: (l) => l.lots * (l.contract.lot_size || 1) },
      { label: "", get: (l) => h("button", { type: "button", text: "Remove", onclick: () => { mc.legs.splice(mc.legs.indexOf(l), 1); renderMarginLegs(); } }) },
    ], mc.legs, ""));
  }

  async function calculateMargin() {
    const button = $("#mc-calc"), box = $("#mc-result");
    showError("#mc-error", null); busy(button, true, "Asking Zerodha…");
    try {
      const r = await api("/margin", { method: "POST", body: { mode: state.mode, product: $("#mc-product").value,
        legs: mc.legs.map((l) => ({ underlying: l.underlying, tradingsymbol: l.contract.tradingsymbol, side: l.side, lots: l.lots })) } });
      const tile = (k, v, sub, cls) => h("div", { class: "tile" }, h("div", { class: "k", text: k }), h("div", { class: "v " + (cls || ""), text: v }), sub ? h("div", { class: "s", text: sub }) : null);
      const fundsLabel = state.mode === "live" ? `Available in ${bl()}` : "Paper cash";
      box.replaceChildren(
        h("div", { class: "tiles" },
          tile("Margin needed", rupees(r.total), `${r.owner || "Zerodha"}'s figure, with hedge benefit`),
          tile("Without hedge", rupees(r.without_hedge), "If each leg were a separate order"),
          tile("Hedge benefit", rupees(r.hedge_benefit), null, r.hedge_benefit > 0 ? "pos" : ""),
          tile(fundsLabel, rupees(r.funds), r.funds_note, r.short ? "neg" : "")),
        ...(r.short ? [h("div", { class: "warnbox", text: `Not enough funds: this needs ${rupees(r.total - r.funds)} more than the ${rupees(r.funds)} available.` })] : []),
        h("details", { class: "advanced" }, h("summary", { text: "Breakdown by leg" }),
          h("div", { class: "scroll" }, table([
            { label: "Buy or Sell", get: (x) => (x.side === "BUY" ? "Buy" : "Sell") }, { label: "Contract", get: (x) => x.tradingsymbol },
            { label: "Lots", num: true, get: (x) => x.lots }, { label: "SPAN", num: true, get: (x) => rupees(x.span) },
            { label: "Exposure", num: true, get: (x) => rupees(x.exposure) }, { label: "Premium", num: true, get: (x) => rupees(x.premium) },
            { label: "On its own", num: true, get: (x) => rupees(x.total) }], r.legs, "")),
          h("p", { class: "hint", text: `Whole position: SPAN ${rupees(r.span)}, exposure ${rupees(r.exposure)}, premium ${rupees(r.premium)}${r.additional ? `, additional ${rupees(r.additional)}` : ""}. Product ${r.product}. Your open positions are not counted.` })),
        h("p", { class: "hint", text: "Margins change through the day with prices and volatility. Zerodha checks again when each order is placed." }));
      box.hidden = false;
    } catch (err) { showError("#mc-error", err); box.hidden = true; }
    busy(button, false);
  }

  // -- option chain and options trading ------------------------------------------------------------

  const oc = { underlyings: [], chain: null, timer: null, contract: null, chart: null, interval: "5m", token: null };

  async function startOptionChain() {
    $("#oc-load").addEventListener("click", () => loadChain(true));
    $("#oc-explain-btn").addEventListener("click", async () => {
      const box = $("#oc-explain"), btn = $("#oc-explain-btn");
      if (!oc.chain) { showError("#oc-error", new Error("Load the chain first.")); return; }
      btn.disabled = true; box.hidden = false; box.textContent = "Explaining…";
      try {
        const r = await api("/explain", { method: "POST", body: { kind: "chain", language: $("#oc-explain-lang").value, data: oc.chain } });
        box.replaceChildren(h("p", { text: r.text }), h("p", { class: "hint", text: (r.source === "ai" ? "Written by your AI service from the numbers above at " : "Standard explanation of the numbers above at ") + new Date().toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" }) + ". Not advice." + (r.note ? " " + r.note : "") }));
      } catch (err) { box.hidden = true; showError("#oc-error", err); }
      finally { btn.disabled = false; }
    });
    $("#oc-underlying").addEventListener("change", () => { fillExpiries(); loadChain(true); });
    $("#oc-expiry").addEventListener("change", () => loadChain(true));
    $("#oc-width").addEventListener("change", () => loadChain(true));
    $("#oc-pos-refresh").addEventListener("click", refreshOptionPositions);
    $$("#oc-interval button").forEach((b) => b.addEventListener("click", () => { oc.interval = b.dataset.interval; $$("#oc-interval button").forEach((x) => x.setAttribute("aria-pressed", String(x === b))); drawContractChart(); }));
    $("#form-oc-order").addEventListener("submit", (event) => { event.preventDefault(); reviewOptionOrder(); });
    $("#form-oc-order").addEventListener("input", () => { $("#oc-review").hidden = true; });
    clearInterval(oc.timer);
    oc.timer = setInterval(() => { if (!$("#tab-fno").hidden && $("#oc-live").checked && state.app.session.open && oc.chain && !document.hidden) loadChain(false); }, 5000);
  }
  async function loadUnderlyings() {
    try { oc.underlyings = (await api("/options/underlyings")).underlyings; } catch (err) { showError("#oc-error", err); return; }
    const sel = $("#oc-underlying"), keep = sel.value;
    sel.replaceChildren(...oc.underlyings.map((u) => h("option", { value: u.name, text: `${u.name} · lot ${u.lot_size}` })));
    if (keep) sel.value = keep;
    fillExpiries();
    if (!oc.underlyings.length) showError("#oc-error", new Error(`No index options loaded. Connect ${bl()} on the Trade tab, then press Refresh below.`));
  }
  function fillExpiries() {
    const u = oc.underlyings.find((x) => x.name === $("#oc-underlying").value);
    const sel = $("#oc-expiry"), keep = sel.value;
    sel.replaceChildren(...(u ? u.expiries : []).map((e) => h("option", { value: e, text: e })));
    if (u && u.expiries.includes(keep)) sel.value = keep;
  }
  async function loadChain(showErrors) {
    if (!$("#oc-underlying").value) { await loadUnderlyings(); if (!$("#oc-underlying").value) return; }
    try {
      const q = new URLSearchParams({ underlying: $("#oc-underlying").value, expiry: $("#oc-expiry").value, width: $("#oc-width").value });
      oc.chain = await api("/options/chain?" + q); showError("#oc-error", null); renderChain();
    } catch (err) { if (showErrors) showError("#oc-error", err); }
  }
  function renderChain() {
    const c = oc.chain, tile = (k, v, sub) => h("div", { class: "tile" }, h("div", { class: "k", text: k }), h("div", { class: "v", text: v }), sub ? h("div", { class: "s", text: sub }) : null);
    $("#oc-tiles").replaceChildren(tile(`${c.underlying} spot`, inr2.format(c.spot), c.spot_instrument), tile("Days to expiry", c.days_left.toFixed(1), c.expiry),
      tile("PCR (OI)", c.pcr == null ? "–" : c.pcr.toFixed(2), "put OI ÷ call OI"), tile("Max pain", c.max_pain ? inr.format(c.max_pain) : "–", "where option buyers collect least"),
      tile("ATM straddle", c.straddle ? rupees(c.straddle, 2) : "–", c.expected_move ? `implied move ±${inr2.format(c.expected_move)}` : null), tile("ATM IV", c.atm_iv ? c.atm_iv + "%" : "–", `lot ${c.lot_size}`));
    const side = (x, kind) => {
      if (!x) return Array(6).fill(0).map(() => h("td", { text: "" }));
      const cls = x.itm ? "num itm" : "num";
      const ltp = h("td", { class: cls }, h("button", { type: "button", class: "ltp", text: x.ltp == null ? "–" : inr2.format(x.ltp), title: "Chart and trade", onclick: () => openContract(x, kind) }));
      const cells = [h("td", { class: cls, text: x.oi == null ? "–" : inr.format(x.oi) }), h("td", { class: cls + " " + tone(x.oi_change), text: x.oi_change == null ? "–" : (x.oi_change > 0 ? "+" : "") + inr.format(x.oi_change) }),
        h("td", { class: cls, text: x.volume == null ? "–" : inr.format(x.volume) }), h("td", { class: cls, text: x.iv == null ? "–" : x.iv.toFixed(1) }),
        h("td", { class: cls, text: x.delta == null ? "–" : x.delta.toFixed(2) })];
      const chg = h("td", { class: cls + " " + tone(x.change_pct), text: x.change_pct == null ? "–" : pct(x.change_pct) });
      return kind === "CE" ? [...cells, chg, ltp] : [ltp, chg, ...cells.reverse()];
    };
    const head = ["OI", "OI chg", "Volume", "IV %", "Delta", "Chg", "LTP"];
    $("#oc-table").replaceChildren(h("table", {},
      h("thead", {}, h("tr", {}, h("th", { colspan: 7, class: "num", text: "CALLS" }), h("th", { text: "" }), h("th", { colspan: 7, text: "PUTS" })),
        h("tr", {}, ...head.map((t) => h("th", { class: "num", text: t })), h("th", { text: "Strike" }), ...head.slice().reverse().map((t) => h("th", { class: "num", text: t })))),
      h("tbody", {}, c.rows.map((r) => h("tr", { class: r.atm ? "atm" : null }, ...side(r.CE, "CE"), h("td", { class: "strike", text: inr.format(r.strike) }), ...side(r.PE, "PE"))))));
  }
  function openContract(x, kind) {
    oc.contract = { ...x, kind };
    $("#oc-contract").hidden = false;
    $("#oc-contract-title").textContent = `${x.tradingsymbol} · lot ${x.lot_size}`;
    const form = $("#form-oc-order");
    form.side.value = "BUY"; form.lots.value = 1;
    const buffer = state.app.settings.limit_buffer_pct / 100;
    form.price.value = x.ltp ? (Math.round(x.ltp * (1 + Math.max(buffer, 0.005)) / 0.05) * 0.05).toFixed(2) : "";
    $("#oc-review").hidden = true; showError("#oc-order-error", null);
    drawContractChart();
    $("#oc-contract").scrollIntoView({ behavior: "smooth", block: "start" });
  }
  // -- index futures --------------------------------------------------------------------------
  const fut = { rows: [], contract: null, chart: null, interval: "15m", timer: null };
  async function loadFutures(showErrors) {
    try {
      const r = await api("/futures");
      fut.rows = r.futures; showError("#fut-error", null);
      if (!r.futures.length) { $("#fut-table").replaceChildren(h("p", { class: "hint", text: r.note || "No index futures." })); return; }
      $("#fut-table").replaceChildren(table([
        { label: "Contract", get: (x) => h("button", { type: "button", class: "linkish", text: x.tradingsymbol, onclick: () => openFuture(x) }) },
        { label: "Expiry", get: (x) => `${x.expiry} · ${x.days}d` }, { label: "Lot", num: true, get: (x) => x.lot_size },
        { label: "LTP", num: true, get: (x) => (x.ltp == null ? "–" : inr2.format(x.ltp)) },
        { label: "Today", num: true, get: (x) => pct(x.change_pct), tone: (x) => tone(x.change_pct) },
        { label: "Index", num: true, get: (x) => (x.spot == null ? "–" : inr2.format(x.spot)) },
        { label: "Basis", num: true, get: (x) => (x.basis == null ? "–" : inr2.format(x.basis)), tone: (x) => tone(x.basis) },
        { label: "Basis % p.a.", num: true, get: (x) => (x.basis_annual_pct == null ? "–" : x.basis_annual_pct + "%") },
        { label: "OI", num: true, get: (x) => (x.oi == null ? "–" : inr.format(x.oi)) },
        { label: "Volume", num: true, get: (x) => (x.volume == null ? "–" : inr.format(x.volume)) }], r.futures, ""));
    } catch (err) { if (showErrors) showError("#fut-error", err); }
  }
  function openFuture(x) {
    fut.contract = x; $("#fut-contract").hidden = false;
    $("#fut-title").textContent = `${x.tradingsymbol} · ${x.underlying} futures · lot ${x.lot_size}`;
    drawFutureChart(); $("#fut-contract").scrollIntoView({ behavior: "smooth", block: "start" });
  }
  async function drawFutureChart() {
    if (!fut.contract) return;
    const host = $("#fut-chart");
    if (fut.chart) { fut.chart.remove(); fut.chart = null; }
    host.replaceChildren();
    try {
      const r = await api(`/chart?instrument=${encodeURIComponent(fut.contract.instrument)}&interval=${fut.interval}&overlays=sma20,sma50`);
      fut.chart = LightweightCharts.createChart(host, { ...chartOptions(380), timeScale: { borderColor: cssVar("--line"), timeVisible: fut.interval !== "1d" } });
      const series = candleSeries(fut.chart); series.setData(r.candles);
      fut.chart.timeScale().setVisibleLogicalRange({ from: r.candles.length - 150, to: r.candles.length + 2 });
      fut.chart.subscribeCrosshairMove((param) => { const c = param.seriesData && param.seriesData.get(series); $("#fut-ohlc").textContent = c ? `O ${inr2.format(c.open)}   H ${inr2.format(c.high)}   L ${inr2.format(c.low)}   C ${inr2.format(c.close)}` : ""; });
      $("#fut-note").textContent = `${r.candles.length} ${fut.interval === "1d" ? "day candles (continuous)" : fut.interval + " candles"} · Kite`;
    } catch (err) { host.replaceChildren(h("p", { class: "hint", text: err.message })); $("#fut-note").textContent = ""; }
  }
  $$("#fut-interval button").forEach((b) => b.addEventListener("click", () => {
    fut.interval = b.dataset.interval; $$("#fut-interval button").forEach((x) => x.setAttribute("aria-pressed", String(x === b))); drawFutureChart();
  }));
  $("#fut-refresh").addEventListener("click", () => loadFutures(true));
  fut.timer = setInterval(() => { if (!$("#tab-fno").hidden && $("#fut-live").checked && state.app.session.open && !document.hidden) loadFutures(false); }, 10000);

  async function drawContractChart() {
    if (!oc.contract) return;
    const host = $("#oc-chart");
    if (oc.chart) { oc.chart.remove(); oc.chart = null; }
    try {
      const r = await api(`/chart?instrument=${encodeURIComponent(oc.contract.instrument)}&interval=${oc.interval}`);
      oc.chart = LightweightCharts.createChart(host, { ...chartOptions(280), timeScale: { borderColor: cssVar("--line"), timeVisible: oc.interval !== "1d" } });
      const series = candleSeries(oc.chart); series.setData(r.candles);
      oc.chart.timeScale().setVisibleLogicalRange({ from: r.candles.length - 120, to: r.candles.length + 2 });
      oc.chart.subscribeCrosshairMove((param) => { const c = param.seriesData && param.seriesData.get(series); $("#oc-ohlc").textContent = c ? `O ${inr2.format(c.open)}   H ${inr2.format(c.high)}   L ${inr2.format(c.low)}   C ${inr2.format(c.close)}` : ""; });
    } catch (err) { host.replaceChildren(h("p", { class: "hint", text: err.message })); }
  }
  async function reviewOptionOrder(prefill) {
    const form = $("#form-oc-order"), x = oc.contract;
    showError("#oc-order-error", null);
    const order = prefill || { exchange: x.instrument.split(":")[0], tradingsymbol: x.tradingsymbol, side: form.side.value,
      quantity: Number(form.lots.value) * x.lot_size, product: form.product.value, order_type: "LIMIT", price: Number(form.price.value), variety: "regular" };
    try {
      const review = await api("/order/preview", { method: "POST", body: { mode: state.mode, order } });
      const box = $("#oc-review"); box.hidden = false;
      const live = review.mode === "live";
      const parts = [h("h3", { text: `${live ? "LIVE" : "Paper"} order: ${order.side} ${order.quantity} ${order.tradingsymbol}` }),
        h("dl", { class: "kv" }, h("dt", { text: "Limit" }), h("dd", { text: rupees(order.price, 2) }), h("dt", { text: "Premium" }), h("dd", { text: rupees(review.value, 2) }),
          h("dt", { text: "Last price" }), h("dd", { text: review.last_price ? `${rupees(review.last_price, 2)} (${review.last_price_source})` : "–" }),
          h("dt", { text: "Est. charges" }), h("dd", { text: review.charges ? rupees(review.charges.total, 2) : "–" }))];
      review.warnings.forEach((w) => parts.push(h("div", { class: "warnbox", text: w })));
      if (!review.ok) { parts.push(h("div", { class: "error", text: "Cannot be placed:\n• " + review.errors.join("\n• ") })); box.replaceChildren(h("div", { class: "confirm" + (live ? " live" : "") }, parts)); return; }
      let token = review.token;
      const input = h("input", { type: "text", autocomplete: "off", placeholder: review.phrase });
      const send = h("button", { class: live ? "danger" : "primary", text: live ? "Place LIVE order" : "Place paper order", disabled: true });
      const result = h("div", {});
      input.addEventListener("input", () => { send.disabled = input.value.trim().toUpperCase().replace(/\s+/g, " ") !== review.phrase; });
      send.addEventListener("click", async () => {
        if (!token) return; const use = token; token = null; send.disabled = true; input.disabled = true;
        try { const placed = await api("/order/place", { method: "POST", body: { token: use, phrase: input.value } });
          result.replaceChildren(h("div", { class: "warnbox", text: live ? `Sent to ${bl()}, order ${placed.order_id}. Check that it filled.` : `Paper order ${placed.order_id} filled at ${rupees(placed.fill_price, 2)}.` })); }
        catch (err) { result.replaceChildren(h("div", { class: "error", text: "Not placed: " + err.message })); }
        refreshOptionPositions();
      });
      parts.push(h("p", {}, "Type ", h("code", { text: review.phrase }), " to confirm."), h("div", { class: "row" }, input, send), result);
      box.replaceChildren(h("div", { class: "confirm" + (live ? " live" : "") }, parts));
      box.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (err) { const reasons = err.payload && err.payload.errors; showError("#oc-order-error", reasons ? new Error(reasons.join("\n")) : err); }
  }
  async function refreshOptionPositions() {
    $("#oc-pos-mode").textContent = state.mode === "live" ? `(live, from ${bl()})` : "(paper)";
    let rows = [];
    try { rows = (await api("/options/positions?mode=" + state.mode)).positions; } catch (err) { $("#oc-positions").replaceChildren(h("p", { class: "hint", text: err.message })); return; }
    $("#oc-positions").replaceChildren(rows.length ? h("table", {},
      h("thead", {}, h("tr", {}, ["Contract", "Qty", "Avg ₹", "Last ₹", "P&L", "Expiry", ""].map((t) => h("th", { text: t })))),
      h("tbody", {}, rows.map((r) => h("tr", {}, h("td", { text: r.tradingsymbol }), h("td", { class: "num", text: r.quantity }), h("td", { class: "num", text: r.average == null ? "–" : inr2.format(r.average) }),
        h("td", { class: "num", text: r.last == null ? "–" : inr2.format(r.last) }), h("td", { class: "num " + tone(r.pnl), text: r.pnl == null ? "–" : rupees(r.pnl, 2) }),
        h("td", { text: r.contract ? r.contract.expiry : "–" }),
        h("td", {}, h("button", { type: "button", text: "Exit", onclick: () => {
          const buffer = Math.max(state.app.settings.limit_buffer_pct / 100, 0.005);
          oc.contract = { instrument: r.instrument, tradingsymbol: r.tradingsymbol, lot_size: (r.contract && r.contract.lot_size) || 1, ltp: r.last };
          $("#oc-contract").hidden = false; $("#oc-contract-title").textContent = `${r.tradingsymbol} · exit`; drawContractChart();
          reviewOptionOrder({ exchange: r.exchange, tradingsymbol: r.tradingsymbol, side: "SELL", quantity: r.quantity, product: r.product || "NRML", order_type: "LIMIT",
            price: r.last ? Math.max(0.05, Math.round(r.last * (1 - buffer) / 0.05) * 0.05) : 0.05, variety: "regular" });
        } }))))))
      : h("p", { class: "hint", text: "No option positions." }));
  }

  // -- MCX gold and silver ------------------------------------------------------------------

  const mcxs = { view: null, contract: null, chart: null, interval: "15m", chain: null };
  const mcxTick = (x) => (x && x.tick_size) || 1;
  const roundTo = (v, tick, up) => { const steps = v / tick; return Number(((up ? Math.ceil(steps - 1e-9) : Math.floor(steps + 1e-9)) * tick).toFixed(2)); };
  async function loadMcx(showErrors, reload) {
    try {
      if (reload) await api("/fno/refresh", { method: "POST" });
      const v = await api("/mcx"); mcxs.view = v; showError("#mcx-error", null);
      const s = v.session, pill = $("#mcx-session");
      pill.textContent = s.open ? `MCX open · closes ${s.closes}` : "MCX closed"; pill.className = "pill " + (s.open ? "good" : ""); pill.title = s.note;
      $("#mcx-note").textContent = [v.note, `Delivery cut-off: ${v.exit_days} days before expiry. New MCX positions ${v.trade_window[0]}–${v.trade_window[1]} IST. Contracts listed ${v.fetched || "never"}.`].filter(Boolean).join(" ");
      const rows = v.metals.flatMap((m) => m.futures.map((f) => ({ ...f, spec: m })));
      $("#mcx-futures").replaceChildren(table([
        { label: "Contract", get: (x) => h("button", { type: "button", class: "linkish", text: x.tradingsymbol, onclick: () => openMcx(x, x.spec) }) },
        { label: "Lot", get: (x) => `${x.spec.lot} · ${x.spec.quote}` },
        { label: "Expiry", get: (x) => h("span", {}, `${x.expiry} · ${x.days}d `, x.cutoff ? h("span", { class: "pill warn", text: "delivery cut-off" }) : null) },
        { label: "LTP", num: true, get: (x) => (x.ltp == null ? "–" : inr2.format(x.ltp)) },
        { label: "Today", num: true, get: (x) => pct(x.change_pct), tone: (x) => tone(x.change_pct) },
        { label: "₹ per lot", num: true, get: (x) => rupees(x.value_per_lot) },
        { label: "Margin / lot (est.)", num: true, get: (x) => rupees(x.margin_per_lot) },
        { label: "OI", num: true, get: (x) => (x.oi == null ? "–" : inr.format(x.oi)) },
        { label: "Volume", num: true, get: (x) => (x.volume == null ? "–" : inr.format(x.volume)) }], rows,
        v.connected ? "No MCX contracts loaded. Press Reload contracts." : `Connect ${bl()} on the Trade tab to load MCX gold and silver.`));
      const sel = $("#mcx-oc-name"), keep = sel.value;
      const withOptions = v.metals.filter((m) => m.option_expiries.length);
      sel.replaceChildren(...withOptions.map((m) => h("option", { value: m.name, text: `${m.name} · ${m.lot}` })));
      if (keep && withOptions.some((m) => m.name === keep)) sel.value = keep;
      fillMcxExpiries();
    } catch (err) { if (showErrors) showError("#mcx-error", err); }
  }
  function fillMcxExpiries() {
    const m = mcxs.view && mcxs.view.metals.find((x) => x.name === $("#mcx-oc-name").value);
    const sel = $("#mcx-oc-expiry"), keep = sel.value;
    sel.replaceChildren(...(m ? m.option_expiries : []).map((e) => h("option", { value: e, text: e })));
    if (m && m.option_expiries.includes(keep)) sel.value = keep;
  }
  function openMcx(x, spec, side) {
    mcxs.contract = { ...x, spec };
    $("#mcx-ticket").hidden = false;
    $("#mcx-ticket-title").textContent = `${x.tradingsymbol} · ${spec.label}`;
    $("#mcx-spec").textContent = `One lot is ${spec.lot}, quoted ${spec.quote}: ₹1 on the price is ₹${spec.units_per_lot} a lot. Tick ₹${mcxTick(x)}.` +
      (x.expiry ? ` Expires ${x.expiry}.` : "") + (x.cutoff ? " Inside the delivery cut-off: only closing orders are accepted." : "");
    const form = $("#form-mcx-order"), tick = mcxTick(x), buffer = Math.max(state.app.settings.limit_buffer_pct / 100, 0.002);
    form.side.value = side || "BUY"; form.lots.value = 1; form.price.step = tick; form.price.min = tick;
    form.price.value = x.ltp ? roundTo(x.ltp * (form.side.value === "BUY" ? 1 + buffer : 1 - buffer), tick, form.side.value === "BUY") : "";
    $("#mcx-review").hidden = true; showError("#mcx-order-error", null);
    drawMcxChart(); $("#mcx-ticket").scrollIntoView({ behavior: "smooth", block: "start" });
  }
  async function drawMcxChart() {
    if (!mcxs.contract) return;
    const host = $("#mcx-chart");
    if (mcxs.chart) { mcxs.chart.remove(); mcxs.chart = null; }
    host.replaceChildren();
    try {
      const r = await api(`/chart?instrument=${encodeURIComponent(mcxs.contract.instrument)}&interval=${mcxs.interval}`);
      mcxs.chart = LightweightCharts.createChart(host, { ...chartOptions(300), timeScale: { borderColor: cssVar("--line"), timeVisible: mcxs.interval !== "1d" } });
      const series = candleSeries(mcxs.chart); series.setData(r.candles);
      mcxs.chart.timeScale().setVisibleLogicalRange({ from: r.candles.length - 150, to: r.candles.length + 2 });
      mcxs.chart.subscribeCrosshairMove((param) => { const c = param.seriesData && param.seriesData.get(series); $("#mcx-ohlc").textContent = c ? `O ${inr2.format(c.open)}   H ${inr2.format(c.high)}   L ${inr2.format(c.low)}   C ${inr2.format(c.close)}` : ""; });
    } catch (err) { host.replaceChildren(h("p", { class: "hint", text: err.message })); }
  }
  async function reviewMcxOrder(prefill) {
    const form = $("#form-mcx-order"), x = mcxs.contract;
    showError("#mcx-order-error", null);
    const order = prefill || { exchange: "MCX", tradingsymbol: x.tradingsymbol, side: form.side.value, quantity: Number(form.lots.value),
      product: form.product.value, order_type: "LIMIT", price: Number(form.price.value), variety: "regular" };
    try {
      const review = await api("/order/preview", { method: "POST", body: { mode: state.mode, order } });
      const box = $("#mcx-review"); box.hidden = false;
      const live = review.mode === "live", future = order.tradingsymbol.endsWith("FUT");
      const parts = [h("h3", { text: `${live ? "LIVE" : "Paper"} MCX order: ${order.side} ${order.quantity} lot(s) ${order.tradingsymbol}` }),
        h("dl", { class: "kv" }, h("dt", { text: "Limit" }), h("dd", { text: rupees(order.price, 2) }),
          h("dt", { text: future ? "Contract value" : "Premium" }), h("dd", { text: rupees(review.value, 0) }),
          ...(future ? [h("dt", { text: "Margin (est.)" }), h("dd", { text: rupees(review.value * state.app.settings.mcx_margin_pct / 100, 0) })] : []),
          h("dt", { text: "Last price" }), h("dd", { text: review.last_price ? `${rupees(review.last_price, 2)} (${review.last_price_source})` : "–" }),
          h("dt", { text: "Est. charges" }), h("dd", { text: review.charges ? rupees(review.charges.total, 2) : "–" }))];
      review.warnings.forEach((w) => parts.push(h("div", { class: "warnbox", text: w })));
      if (!review.ok) { parts.push(h("div", { class: "error", text: "Cannot be placed:\n• " + review.errors.join("\n• ") })); box.replaceChildren(h("div", { class: "confirm" + (live ? " live" : "") }, parts)); return; }
      let token = review.token;
      const input = h("input", { type: "text", autocomplete: "off", placeholder: review.phrase });
      const send = h("button", { class: live ? "danger" : "primary", text: live ? "Place LIVE order" : "Place paper order", disabled: true });
      const result = h("div", {});
      input.addEventListener("input", () => { send.disabled = input.value.trim().toUpperCase().replace(/\s+/g, " ") !== review.phrase; });
      send.addEventListener("click", async () => {
        if (!token) return; const use = token; token = null; send.disabled = true; input.disabled = true;
        try { const placed = await api("/order/place", { method: "POST", body: { token: use, phrase: input.value } });
          result.replaceChildren(h("div", { class: "warnbox", text: live ? `Sent to ${bl()}, order ${placed.order_id}. Check that it filled.` : `Paper order ${placed.order_id} filled at ${rupees(placed.fill_price, 2)}.` })); }
        catch (err) { result.replaceChildren(h("div", { class: "error", text: "Not placed: " + err.message })); }
        refreshMcxPositions();
      });
      parts.push(h("p", {}, "Type ", h("code", { text: review.phrase }), " to confirm."), h("div", { class: "row" }, input, send), result);
      box.replaceChildren(h("div", { class: "confirm" + (live ? " live" : "") }, parts));
      box.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } catch (err) { const reasons = err.payload && err.payload.errors; showError("#mcx-order-error", reasons ? new Error(reasons.join("\n")) : err); }
  }
  async function loadMcxChain() {
    if (!$("#mcx-oc-name").value) { showError("#mcx-oc-error", new Error("No MCX options loaded. Reload contracts above.")); return; }
    try {
      const q = new URLSearchParams({ name: $("#mcx-oc-name").value, expiry: $("#mcx-oc-expiry").value, width: 10 });
      const c = await api("/mcx/chain?" + q); mcxs.chain = c; showError("#mcx-oc-error", null);
      const tile = (k, v, sub) => h("div", { class: "tile" }, h("div", { class: "k", text: k }), h("div", { class: "v", text: v }), sub ? h("div", { class: "s", text: sub }) : null);
      $("#mcx-oc-tiles").replaceChildren(tile("Underlying future", inr2.format(c.spot), c.future.tradingsymbol), tile("Days to expiry", c.days_left.toFixed(1), c.expiry + (c.cutoff ? " · in cut-off" : "")),
        tile("PCR (OI)", c.pcr == null ? "–" : c.pcr.toFixed(2), "put OI ÷ call OI"), tile("ATM straddle", c.straddle ? rupees(c.straddle, 2) : "–", c.straddle ? `₹${inr.format(c.straddle * c.multiplier)} a lot` : null),
        tile("ATM IV", c.atm_iv ? c.atm_iv + "%" : "–", "Black-76"), tile("Lot", c.spec.lot, `₹1 = ₹${c.multiplier} a lot`));
      const side = (x, kind) => {
        if (!x) return Array(4).fill(0).map(() => h("td", { text: "" }));
        const cls = x.itm ? "num itm" : "num";
        const open = () => openMcx({ ...x, expiry: c.expiry, cutoff: c.cutoff }, c.spec);
        const cells = [h("td", { class: cls, text: x.oi == null ? "–" : inr.format(x.oi) }), h("td", { class: cls, text: x.iv == null ? "–" : x.iv.toFixed(1) }),
          h("td", { class: cls, text: x.delta == null ? "–" : x.delta.toFixed(2) }),
          h("td", { class: cls }, h("button", { type: "button", class: "ltp", text: x.ltp == null ? "–" : inr2.format(x.ltp), title: "Chart and trade", onclick: open }))];
        return kind === "CE" ? cells : cells.reverse();
      };
      const head = ["OI", "IV", "Δ", "LTP"];
      $("#mcx-oc-table").replaceChildren(h("table", {},
        h("thead", {}, h("tr", {}, h("th", { colspan: 4, text: "Calls" }), h("th", { text: "" }), h("th", { colspan: 4, text: "Puts" })),
          h("tr", {}, ...head.map((t) => h("th", { class: "num", text: t })), h("th", { text: "Strike" }), ...head.slice().reverse().map((t) => h("th", { class: "num", text: t })))),
        h("tbody", {}, c.rows.map((r) => h("tr", { class: r.atm ? "atm" : null }, ...side(r.CE, "CE"), h("td", { class: "strike", text: inr.format(r.strike) }), ...side(r.PE, "PE"))))));
    } catch (err) { showError("#mcx-oc-error", err); }
  }
  async function refreshMcxPositions() {
    $("#mcx-pos-mode").textContent = state.mode === "live" ? `(live, from ${bl()})` : "(paper)";
    let rows = [];
    try { rows = (await api("/mcx/positions?mode=" + state.mode)).positions; } catch (err) { $("#mcx-positions").replaceChildren(h("p", { class: "hint", text: err.message })); return; }
    $("#mcx-positions").replaceChildren(table([
      { label: "Contract", get: (r) => h("span", {}, r.tradingsymbol, " ", r.cutoff ? h("span", { class: "pill warn", text: "close: delivery cut-off" }) : null, r.warning ? h("span", { class: "pill bad", title: r.warning, text: "check" }) : null) },
      { label: "Lots", num: true, get: (r) => r.quantity }, { label: "Avg ₹", num: true, get: (r) => (r.average == null ? "–" : inr2.format(r.average)) },
      { label: "Last ₹", num: true, get: (r) => (r.last == null ? "–" : inr2.format(r.last)) },
      { label: "P&L", num: true, get: (r) => (r.pnl == null ? "–" : rupees(r.pnl, 2)), tone: (r) => tone(r.pnl) },
      { label: "Expiry", get: (r) => (r.contract ? r.contract.expiry : "–") },
      { label: "", get: (r) => (r.quantity > 0 ? h("button", { type: "button", text: "Exit", onclick: () => {
        const x = { ...(r.contract || {}), instrument: r.instrument, tradingsymbol: r.tradingsymbol, ltp: r.last };
        const spec = (mcxs.view && mcxs.view.metals.find((m) => r.tradingsymbol.startsWith(m.name) && /^\d/.test(r.tradingsymbol.slice(m.name.length)))) || { label: "", lot: "", quote: "", units_per_lot: r.multiplier };
        openMcx(x, spec, "SELL");
        const tick = mcxTick(x), buffer = Math.max(state.app.settings.limit_buffer_pct / 100, 0.002);
        reviewMcxOrder({ exchange: "MCX", tradingsymbol: r.tradingsymbol, side: "SELL", quantity: r.quantity, product: r.product || "NRML", order_type: "LIMIT",
          price: r.last ? Math.max(tick, roundTo(r.last * (1 - buffer), tick, false)) : tick, variety: "regular" });
      } }) : "short: closed by its algo") }], rows, "No MCX positions."));
  }
  $("#form-mcx-order").addEventListener("submit", (event) => { event.preventDefault(); reviewMcxOrder(); });
  $("#form-mcx-order").addEventListener("input", () => { $("#mcx-review").hidden = true; });
  $$("#mcx-interval button").forEach((b) => b.addEventListener("click", () => {
    mcxs.interval = b.dataset.interval; $$("#mcx-interval button").forEach((x) => x.setAttribute("aria-pressed", String(x === b))); drawMcxChart();
  }));
  $("#mcx-refresh").addEventListener("click", () => loadMcx(true));
  $("#mcx-reload").addEventListener("click", async (event) => { busy(event.target, true, "Loading…"); await loadMcx(true, true); busy(event.target, false); });
  $("#mcx-oc-name").addEventListener("change", fillMcxExpiries);
  $("#mcx-oc-load").addEventListener("click", loadMcxChain);
  $("#mcx-pos-refresh").addEventListener("click", refreshMcxPositions);
  setInterval(() => { if (!$("#tab-mcx").hidden && $("#mcx-live").checked && mcxs.view && mcxs.view.session.open && !document.hidden) loadMcx(false); }, 10000);

  // -- tax P&L and exports -----------------------------------------------------------------

  const TAX_HEADS = [["spec", "Intraday shares (speculative)"], ["fno", "F&O (business)"], ["stcg", "Short-term capital loss"], ["ltcg", "Long-term capital loss"]];
  const CHARGE_PARTS = [["brokerage", "Brokerage"], ["stt", "STT"], ["exchange_fees", "Exchange + SEBI fees"], ["stamp_duty", "Stamp duty"], ["gst", "GST"], ["dp", "DP charge"]];
  const chargeParts = (x) => CHARGE_PARTS.filter(([k]) => x[k]).map(([k, label]) => `${label} ₹${inr2.format(x[k])}`).join(", ");

  function taxLossRow(loss) {
    const fy = h("input", { name: "fy", placeholder: "2024-25", pattern: "\\d{4}-\\d{2}", required: true, value: loss ? loss.fy : "", "aria-label": "Year the loss was made", title: "Financial year the loss was made, e.g. 2024-25" });
    const head = h("select", { name: "head", "aria-label": "Type of loss" }, TAX_HEADS.map(([v, t]) => h("option", { value: v, text: t })));
    if (loss) head.value = loss.head;
    const amount = h("input", { name: "amount", type: "number", min: "0.01", step: "any", required: true, value: loss ? loss.amount : "", "aria-label": "Loss left to set off, ₹", placeholder: "Loss left, ₹" });
    const row = h("div", { class: "row tax-loss" }, h("label", {}, "Loss made in FY", fy), h("label", {}, "Type", head), h("label", {}, "Loss left to set off, ₹", amount),
      h("button", { type: "button", text: "Remove", onclick: () => { row.remove(); $("#tax-inputs-state").textContent = "Not saved yet."; } }));
    row.read = () => ({ fy: fy.value.trim(), head: head.value, amount: Number(amount.value) });
    return row;
  }

  async function refreshTax() {
    const mode = state.mode;
    let r; try { r = await api("/tax?mode=" + mode); showError("#tax-error", null); } catch (err) { showError("#tax-error", err); return; }
    const money = (v) => (v == null ? "–" : (v < 0 ? "−" : "") + "₹" + inr.format(Math.abs(Math.round(v))));
    const st = r.statement;
    const notes = [...(mode === "paper" ? ["Paper account: practice figures, not for filing."] : []), ...st.notes];
    $("#tax-notes").replaceChildren(...notes.map((n) => h("p", { class: "hint warn", text: n })));
    if (!st.years.length) $("#tax-statement").replaceChildren(h("p", { class: "hint", text: "No closed trades and no earlier losses on this account yet." }));
    else {
      const body = r.lines.map(([label, key, kind]) => {
        if (key == null) return h("tr", { class: "section" }, h("th", { colspan: st.years.length + 1, text: label }));
        return h("tr", { class: key === "total_tax" ? "strong" : null }, h("td", { text: label }), ...st.years.map((y) => {
          const v = y[key];
          if (kind === "yes") return h("td", { class: v ? "num neg" : "num", text: v ? "Yes" : "No" });
          if (kind === "pct") return h("td", { class: "num", text: v + "%" });
          const signed = /^(spec|fno|stcg|ltcg)(_after)?$/.test(key);
          return h("td", { class: "num" + (signed ? " " + tone(v) : ""), text: money(v) });
        }));
      });
      $("#tax-statement").replaceChildren(h("table", { class: "tax-statement" },
        h("thead", {}, h("tr", {}, h("th", { text: "Financial year" }), ...st.years.map((y) => h("th", { class: "num", text: "FY " + y.fy })))),
        h("tbody", {}, body)), h("details", {}, h("summary", { text: "Read this" }), ...r.notes.map((n) => h("p", { class: "hint", text: n }))));
    }
    $("#tax-losses").replaceChildren(table([
      { label: "Loss made in", get: (l) => "FY " + l.fy }, { label: "Type of loss", get: (l) => l.head_name }, { label: "Recorded by", get: (l) => l.from },
      { label: "Loss", num: true, get: (l) => money(l.amount) }, { label: "Set off so far", num: true, get: (l) => money(l.used) },
      { label: "Still to set off", num: true, get: (l) => money(l.left) }, { label: "Usable up to", get: (l) => "FY " + l.last_year },
      { label: "Status", get: (l) => l.status }], st.losses, "No losses to carry forward."));
    $("#tax-years").replaceChildren(table([
      { label: "Financial year", get: (y) => "FY " + y.fy }, { label: "Short-term gains", num: true, get: (y) => money(y.STCG), tone: (y) => tone(y.STCG) },
      { label: "Long-term gains", num: true, get: (y) => money(y.LTCG), tone: (y) => tone(y.LTCG) },
      { label: "Intraday (speculative)", num: true, get: (y) => money(y["Speculative (intraday)"]), tone: (y) => tone(y["Speculative (intraday)"]) },
      { label: "F&O (business)", num: true, get: (y) => money(y["F&O (non-speculative)"]), tone: (y) => tone(y["F&O (non-speculative)"]) },
      { label: "F&O turnover", num: true, get: (y) => money(y.fno_turnover) },
      ...CHARGE_PARTS.map(([k, label]) => ({ label, num: true, get: (y) => money(y[k]) })),
      { label: "Total charges", num: true, get: (y) => money(y.charges) },
      { label: "Lots", num: true, get: (y) => y.trades }], r.years, "No closed trades on this account yet."));
    const form = $("#form-tax-inputs");
    if (!form.dataset.loaded || !form.dataset.dirty) {
      $("#tax-carried").replaceChildren(...r.inputs.losses.map(taxLossRow));
      form.slab_rate_pct.value = r.inputs.slab_rate_pct;
      form.dataset.loaded = "1";
    }
  }
  $("#tax-carried-add").addEventListener("click", () => { $("#tax-carried").append(taxLossRow(null)); $("#form-tax-inputs").dataset.dirty = "1"; });
  $("#form-tax-inputs").addEventListener("input", (event) => { event.currentTarget.dataset.dirty = "1"; $("#tax-inputs-state").textContent = "Not saved yet."; });
  $("#form-tax-inputs").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget, button = $("button[type=submit]", form);
    busy(button, true, "Saving…");
    try {
      await api("/tax/inputs", { method: "PUT", body: { losses: [...$("#tax-carried").children].map((row) => row.read()), slab_rate_pct: Number(form.slab_rate_pct.value) } });
      delete form.dataset.dirty;
      $("#tax-inputs-state").textContent = "Saved.";
      showError("#tax-error", null);
      await refreshTax();
    } catch (err) { showError("#tax-error", err); } finally { busy(button, false); }
  });

  // -- strategy builder ---------------------------------------------------------------------------------------------
  // Rules compare an indicator with another one or a number, or the candle's price action with a level. Every side can
  // read a bigger timeframe (its last finished candle), look back N candles, and carry simple maths: under "More".

  const builder = { editing: null };
  const operandOf = (key) => state.app.indicators.find((o) => o.key === key) || {};

  function operandControls(side, allowNumber, levelsOnly) {
    const wrap = h("span", { class: "rule operand" });
    const select = h("select", { "aria-label": "Indicator" });
    if (allowNumber) select.append(h("option", { value: "value", text: "a number" }));
    const group = (label, items) => (items.length ? h("optgroup", { label }, items.map((o) => h("option", { value: o.key, text: o.label }))) : null);
    const pivot = (o) => o.key.startsWith("pivot");
    const numbers = state.app.indicators.filter((o) => (o.kind || "number") === "number");
    const levels = numbers.filter((o) => o.group === "levels");
    select.append(...[group("Price", numbers.filter((o) => o.overlay && !pivot(o) && o.group !== "levels")),
      group("Support and resistance", levels),
      group("Pivots (traditional: daily, weekly, monthly)", numbers.filter(pivot)),
      levelsOnly ? null : group("Oscillators, trend and volume", numbers.filter((o) => !o.overlay)),
      allowNumber ? null : group("Price action, time, day and candle pattern", state.app.indicators.filter((o) => (o.kind || "number") !== "number"))].filter(Boolean));
    const extra = h("span", { class: "rule" });
    const more = h("span", { class: "more", hidden: true });
    const moreBtn = h("button", { type: "button", class: "link", text: "More", title: "Timeframe, candles ago, maths" });
    const tfSelect = h("select", { "aria-label": "Timeframe", title: "Read this on a bigger timeframe: its last finished candle" },
      Object.entries(state.app.rule_timeframes || {}).map(([k, t]) => h("option", { value: k, text: k ? "on " + t : "on this candle size" })));
    const num = (label, title, value, step) => h("label", { class: "inline", title }, label, h("input", { type: "number", step: step || "any", value: value == null ? "" : value, "aria-label": title }));
    const ago = num("candles ago", "Look back this many candles (0 = this candle)", side && side.ago ? side.ago : 0, 1);
    const times = num("×", "Multiply by (1 = as is)", side && side.times != null ? side.times : 1);
    const plus = num("+", "Add a number (points or price)", side && side.plus ? side.plus : 0);
    const plusAtr = num("+ ATR ×", "Add this many ATRs (14 candles); use a minus to subtract", side && side.plus_atr ? side.plus_atr : 0);
    more.append(tfSelect, ago, times, plus, plusAtr);
    const draw = (values) => {
      if (select.value === "value") {
        extra.replaceChildren(h("input", { type: "number", step: "any", "data-role": "value", value: values && values.value != null ? values.value : "", required: true, "aria-label": "Number" }));
        moreBtn.hidden = true; more.hidden = true;
        return;
      }
      const operand = operandOf(select.value), kind = operand.kind || "number";
      extra.replaceChildren(...operand.params.map((p) => h("input", { type: "number", "data-param": p.name, min: p.minimum, max: p.maximum,
        step: p.integer ? 1 : "any", value: values && values.params && values.params[p.name] != null ? values.params[p.name] : p.default, title: p.label, "aria-label": p.label, required: true })));
      const can = kind === "number" || kind === "pattern";
      moreBtn.hidden = !can;
      [ago, times, plus, plusAtr].forEach((el) => { el.hidden = kind !== "number" && !(el === ago && kind === "pattern"); });
      if (!can) more.hidden = true;
    };
    select.value = side && side.indicator ? side.indicator : (allowNumber ? "value" : "close");
    tfSelect.value = (side && side.tf) || "";
    select.addEventListener("change", () => draw(null));
    moreBtn.addEventListener("click", () => { more.hidden = !more.hidden; });
    draw(side);
    if (side && (side.tf || side.ago || (side.times != null && side.times !== 1) || side.plus || side.plus_atr)) more.hidden = false;
    wrap.append(select, extra, moreBtn, more);
    wrap.kind = () => (operandOf(select.value).kind || "number");
    wrap.onChange = (fn) => select.addEventListener("change", fn);
    wrap.read = () => {
      if (select.value === "value") return { value: Number($("[data-role=value]", extra).value) };
      const params = {};
      $$("[data-param]", extra).forEach((input) => { params[input.dataset.param] = Number(input.value); });
      const out = { indicator: select.value, params };
      if (!moreBtn.hidden) {
        const v = (label) => Number($("input", label).value || 0);
        if (tfSelect.value) out.tf = tfSelect.value;
        if (!ago.hidden && v(ago)) out.ago = v(ago);
        if (!times.hidden && v(times) && v(times) !== 1) out.times = v(times);
        if (!plus.hidden && v(plus)) out.plus = v(plus);
        if (!plusAtr.hidden && v(plusAtr)) out.plus_atr = v(plusAtr);
      }
      return out;
    };
    return wrap;
  }

  const DAYS = [[1, "Mon"], [2, "Tue"], [3, "Wed"], [4, "Thu"], [5, "Fri"]];
  const hhmm = (n) => `${String(Math.floor(n / 100)).padStart(2, "0")}:${String(n % 100).padStart(2, "0")}`;

  function ruleRow(rule) {
    const left = operandControls(rule && rule.left, false);
    const op = h("select", { "aria-label": "Comparison" });
    const host = h("span", { class: "rule" });
    const within = h("label", { class: "inline", hidden: true, title: "The break must be within this many candles before the retest" }, "break within",
      h("input", { type: "number", min: 1, max: 100, step: 1, value: rule && rule.within ? rule.within : 10, "aria-label": "Break within candles" }), "candles");
    const whenSel = h("select", { "aria-label": "When", title: "Must the rule hold on this candle only, on any of the last N, or on each of the last N?" },
      Object.entries(state.app.rule_when || { now: "on this candle" }).map(([k, t]) => h("option", { value: k, text: t })));
    const whenN = h("input", { type: "number", min: 1, max: 100, step: 1, value: rule && rule.when ? rule.when.bars : 3, "aria-label": "Number of candles", hidden: true });
    whenSel.value = rule && rule.when ? rule.when.mode : "now";
    const syncWhen = () => { whenN.hidden = whenSel.value === "now"; };
    whenSel.addEventListener("change", syncWhen); syncWhen();
    let right = null;
    const syncWithin = () => { within.hidden = !["retests_up", "retests_down"].includes(op.value); };
    const draw = (r) => {
      const kind = left.kind();
      const ops = kind === "time" ? state.app.rule_time_ops : kind === "weekday" || kind === "pattern" ? { is_one_of: state.app.rule_ops.is_one_of }
        : kind === "candle" ? state.app.rule_pa_ops
          : Object.fromEntries(Object.entries(state.app.rule_ops).filter(([key]) => key !== "is_one_of"));
      op.replaceChildren(...Object.entries(ops).map(([key, label]) => h("option", { value: key, text: label })));
      if (r && r.op in ops) op.value = r.op;
      if (kind === "time") {
        const input = h("input", { type: "time", min: "00:00", max: "23:59", required: true, "aria-label": "Time", value: r && r.right && r.right.value != null ? hhmm(r.right.value) : "09:30" });
        right = h("span", {}, input);
        right.read = () => { const [hh, mm] = input.value.split(":").map(Number); return { value: hh * 100 + mm }; };
      } else if (kind === "pattern") {
        const chosen = r && r.right && r.right.patterns ? r.right.patterns : [];
        const words = { up: "Textbook: up", down: "Textbook: down", neutral: "Textbook: either way" };
        right = h("span", { class: "days patterns" }, Object.entries(words).map(([signal, word]) => h("span", { class: "pattern-group" }, h("em", { class: "hint", text: word + ": " }),
          (state.app.candle_patterns || []).filter((p) => p.signal === signal).map((p) => h("label", { class: "check", title: p.about },
            h("input", { type: "checkbox", value: p.key, checked: chosen.includes(p.key) }), " " + p.name)))),
          h("span", { class: "hint", text: "True on the candle the pattern closes on. Check what followed each pattern on the Charts tab (Patterns) first." }));
        right.read = () => ({ patterns: $$("input:checked", right).map((c) => c.value) });
      } else if (kind === "weekday") {
        const chosen = r && r.right && r.right.days ? r.right.days : [1, 2, 3, 4, 5];
        right = h("span", { class: "days" }, DAYS.map(([n, label]) => h("label", { class: "check" }, h("input", { type: "checkbox", value: n, checked: chosen.includes(n) }), " " + label)));
        right.read = () => ({ days: $$("input:checked", right).map((c) => Number(c.value)) });
      } else if (kind === "candle") {
        right = operandControls(r && r.right && r.right.indicator ? r.right : { indicator: "zone_sup" }, true, true);
      } else {
        right = operandControls(r && r.right && !r.right.days ? r.right : { value: "" }, true);
      }
      host.replaceChildren(right);
      syncWithin();
    };
    left.onChange(() => draw(null));
    op.addEventListener("change", syncWithin);
    draw(rule);
    const row = h("div", { class: "rule" }, left, op, host, within, whenSel, whenN, h("button", { type: "button", text: "Remove", onclick: () => row.remove() }));
    row.read = () => {
      const out = { left: left.read(), op: op.value, right: right.read() };
      if (!within.hidden) out.within = Number($("input", within).value);
      if (whenSel.value !== "now") out.when = { mode: whenSel.value, bars: Number(whenN.value) };
      return out;
    };
    return row;
  }

  // A group of rules: ALL or ANY of them; inside a side, one level of sub-groups ("(A OR B)").
  function groupEditor(spec, first, nested) {
    const match = h("select", { "aria-label": "Match" }, [h("option", { value: "all", text: "ALL of these are true" }), h("option", { value: "any", text: "ANY of these is true" })]);
    match.value = (spec && spec.match) || first;
    const list = h("div", { class: "rule-list" });
    const add = (r) => list.append(r && r.rules ? groupEditor(r, "any", true) : ruleRow(r));
    ((spec && spec.rules) || []).forEach(add);
    const buttons = h("div", { class: "row" }, h("button", { type: "button", text: "+ Add rule", onclick: () => add(null) }),
      nested ? h("button", { type: "button", text: "Remove group", onclick: () => box.remove() })
        : h("button", { type: "button", text: "+ Add group (ANY / ALL inside)", onclick: () => add({ match: "any", rules: [null] }) }));
    const box = h("div", { class: nested ? "rule-sub" : "rule-top" }, h("div", { class: "row" }, match), list, buttons);
    box.read = () => ({ match: match.value, rules: [...list.children].map((row) => row.read()) });
    box.load = (g) => { match.value = (g && g.match) || first; list.replaceChildren(); ((g && g.rules) || []).forEach(add); };
    return box;
  }

  // Entry, stoploss and target: how a builder strategy enters and exits (desk/ruleplan.py). Empty = next open, exit rules.
  function planEditor() {
    const ch = state.app.plan_choices || { entries: {}, stops: {}, targets: {} };
    const pick = (options, value) => { const s = h("select", {}, Object.entries(options).map(([k, t]) => h("option", { value: k, text: t }))); s.value = value; return s; };
    const n = (label, value, attrs = {}) => h("label", {}, label, h("input", { type: "number", step: "any", value, ...attrs }));
    const entryKind = pick(ch.entries, "next_open"), valid = n("Order stays out for (candles)", 3, { min: 1, max: 100, step: 1 });
    let entryBuy = operandControls({ indicator: "high" }, true, true), entryShort = operandControls({ indicator: "low" }, true, true);
    const entryLevels = h("div", { class: "row" }, h("span", { class: "hint", text: "Buy level" }), entryBuy, h("span", { class: "hint", text: "Sell-short level" }), entryShort, valid);
    const part = (kinds, label) => {
      const kind = pick(kinds, "none"), value = n("Value", 1, { min: 0.01 });
      let buy = operandControls({ indicator: "swing_low" }, true, true), short = operandControls({ indicator: "swing_high" }, true, true);
      const lv = h("div", { class: "row" }, h("span", { class: "hint", text: "for a Buy" }), buy, h("span", { class: "hint", text: "for a Sell short" }), short);
      const sync = () => { value.hidden = ["none", "level"].includes(kind.value); lv.hidden = kind.value !== "level"; };
      kind.addEventListener("change", sync); sync();
      const el = h("div", {}, h("div", { class: "row" }, h("label", {}, label, kind), value), lv);
      el.read = () => { const out = { kind: kind.value }; if (!value.hidden) out.value = Number($("input", value).value); if (!lv.hidden) { out.level = buy.read(); out.short_level = short.read(); } return out; };
      el.load = (p) => {
        kind.value = (p && p.kind) || "none"; $("input", value).value = p && p.value != null ? p.value : 1;
        if (p && p.level) { const nb = operandControls(p.level, true, true); buy.replaceWith(nb); buy = nb; }
        if (p && p.short_level) { const ns = operandControls(p.short_level, true, true); short.replaceWith(ns); short = ns; }
        sync();
      };
      return el;
    };
    const stop = part(ch.stops, "Stoploss"), target = part(ch.targets, "Target");
    const toCost = n("Stoploss to cost after (× risk, 0 = off)", 0, { min: 0, max: 20 }), perDay = n("Trades a day at most (0 = no limit)", 0, { min: 0, max: 50, step: 1 }),
      losses = n("Stop for the day after this many losses (0 = never)", 0, { min: 0, max: 50, step: 1 });
    const syncEntry = () => { entryLevels.hidden = entryKind.value === "next_open"; };
    entryKind.addEventListener("change", syncEntry); syncEntry();
    const el = h("div", { class: "plan" },
      h("p", { class: "hint", text: "Leave as it is to buy at the next candle's open and sell on the Sell rules. Levels are read on the signal candle. One trade at a time; when a candle reaches both the stoploss and the target, the backtest takes the stoploss (the worse case)." }),
      h("div", { class: "row" }, h("label", {}, "Entry", entryKind)), entryLevels, stop, target, h("div", { class: "row" }, toCost, perDay, losses));
    const v = (label) => Number($("input", label).value || 0);
    el.read = () => {
      const out = { entry: { kind: entryKind.value }, stop: stop.read(), target: target.read() };
      if (entryKind.value !== "next_open") Object.assign(out.entry, { level: entryBuy.read(), short_level: entryShort.read(), valid: v(valid) });
      if (v(toCost)) out.to_cost_r = v(toCost);
      if (v(perDay)) out.max_trades_day = v(perDay);
      if (v(losses)) out.max_losses_day = v(losses);
      const plain = out.entry.kind === "next_open" && out.stop.kind === "none" && out.target.kind === "none" && !out.to_cost_r && !out.max_trades_day && !out.max_losses_day;
      return plain ? null : out;
    };
    el.load = (p) => {
      p = p || {};
      const e = p.entry || { kind: "next_open" };
      entryKind.value = e.kind;
      if (e.level) { const nb = operandControls(e.level, true, true); entryBuy.replaceWith(nb); entryBuy = nb; }
      if (e.short_level) { const ns = operandControls(e.short_level, true, true); entryShort.replaceWith(ns); entryShort = ns; }
      $("input", valid).value = e.valid || 3;
      stop.load(p.stop); target.load(p.target);
      $("input", toCost).value = p.to_cost_r || 0; $("input", perDay).value = p.max_trades_day || 0; $("input", losses).value = p.max_losses_day || 0;
      syncEntry();
    };
    return el;
  }

  // Ready-made starting points, built from the same blocks; change anything before saving.
  const C = (k, params) => ({ indicator: k, ...(params ? { params } : {}) });
  const STRATEGY_TEMPLATES = {
    retest: { name: "Breakout and retest", about: "Buy when the price comes back to a 20-candle high it broke within 10 candles and closes above it; stoploss at the last swing low, target 2 × the risk.",
      entry: { match: "all", rules: [{ left: C("candle"), op: "retests_up", right: { ...C("donchian_high", { period: 20 }), ago: 1 }, within: 10 }] },
      exit: { match: "any", rules: [] },
      plan: { entry: { kind: "next_open" }, stop: { kind: "level", level: C("swing_low"), short_level: C("swing_high") }, target: { kind: "r", value: 2 } } },
    bounce: { name: "Support bounce with the 1-hour trend", about: "Buy when a candle dips into the nearest support zone and closes above it while the price is above the 50 EMA on 1-hour candles. Stoploss half an ATR under the zone, target the next resistance zone.",
      entry: { match: "all", rules: [{ left: C("candle"), op: "bounces_up", right: C("zone_sup") }, { left: C("close"), op: ">", right: { ...C("ema", { period: 50 }), tf: "1h" } }] },
      exit: { match: "any", rules: [] },
      plan: { entry: { kind: "next_open" }, stop: { kind: "level", level: { ...C("zone_sup"), plus_atr: -0.5 }, short_level: { ...C("zone_res"), plus_atr: 0.5 } }, target: { kind: "level", level: C("zone_res"), short_level: C("zone_sup") } } },
    orb: { name: "Opening range breakout", about: "Intraday: Buy when a candle closes above the first 15 minutes' high, Sell short when one closes below its low, before 14:30. Stoploss at the other side of the range, target 2 × the risk, one trade a day.",
      entry: { match: "all", rules: [{ left: C("close"), op: "crosses_above", right: C("or_high", { minutes: 15 }) }, { left: C("time"), op: "<", right: { value: 1430 } }] },
      exit: { match: "any", rules: [] },
      short_entry: { match: "all", rules: [{ left: C("close"), op: "crosses_below", right: C("or_low", { minutes: 15 }) }, { left: C("time"), op: "<", right: { value: 1430 } }] },
      short_exit: { match: "any", rules: [] },
      plan: { entry: { kind: "next_open" }, stop: { kind: "level", level: C("or_low", { minutes: 15 }), short_level: C("or_high", { minutes: 15 }) }, target: { kind: "r", value: 2 }, max_trades_day: 1 } },
    inside: { name: "Inside bar breakout", about: "When a candle forms inside the one before it (lower high, higher low), place a Buy order above the mother candle's high (Sell short below its low) for 3 candles. Stoploss 1 ATR, target 2 × the risk.",
      entry: { match: "all", rules: [{ left: C("high"), op: "<", right: { ...C("high"), ago: 1 } }, { left: C("low"), op: ">", right: { ...C("low"), ago: 1 } }] },
      exit: { match: "any", rules: [] },
      short_entry: { match: "all", rules: [{ left: C("high"), op: "<", right: { ...C("high"), ago: 1 } }, { left: C("low"), op: ">", right: { ...C("low"), ago: 1 } }] },
      short_exit: { match: "any", rules: [] },
      plan: { entry: { kind: "stop", level: { ...C("high"), ago: 1 }, short_level: { ...C("low"), ago: 1 }, valid: 3 }, stop: { kind: "atr", value: 1 }, target: { kind: "r", value: 2 } } },
    pdh: { name: "Previous day high / low break", about: "Buy when a candle closes above yesterday's high, Sell short when one closes below yesterday's low. Stoploss 1.5 ATR, target 2 × the risk, stoploss to cost after 1 × the risk.",
      entry: { match: "all", rules: [{ left: C("close"), op: "crosses_above", right: C("prev_day_high") }] }, exit: { match: "any", rules: [] },
      short_entry: { match: "all", rules: [{ left: C("close"), op: "crosses_below", right: C("prev_day_low") }] }, short_exit: { match: "any", rules: [] },
      plan: { entry: { kind: "next_open" }, stop: { kind: "atr", value: 1.5 }, target: { kind: "r", value: 2 }, to_cost_r: 1 } },
    pullback: { name: "EMA pullback in an uptrend", about: "Buy when a candle dips to the 20 EMA and closes above it while the 20 EMA is above the 50 EMA on 1-hour candles. Sell when the price closes below the 50 EMA.",
      entry: { match: "all", rules: [{ left: C("candle"), op: "bounces_up", right: C("ema", { period: 20 }) }, { left: { ...C("ema", { period: 20 }), tf: "1h" }, op: ">", right: { ...C("ema", { period: 50 }), tf: "1h" } }] },
      exit: { match: "any", rules: [{ left: C("close"), op: "crosses_below", right: C("ema", { period: 50 }) }] } },
  };

  const sides = {};
  function loadBuilder(spec) {
    const form = $("#form-strategy");
    builder.editing = spec && spec.id ? spec.id : null;
    form.name.value = spec ? spec.name : "";
    const empty = (m) => ({ match: m, rules: [] });
    const entry = spec ? spec.entry : { match: "all", rules: [null] }, exit = spec ? spec.exit : { match: "any", rules: [null] };
    sides.entry.load(entry); sides.exit.load(exit);
    const shorts = !!(spec && spec.short_entry && spec.short_entry.rules.length);
    $("#strategy-shorts").checked = shorts; showShortSides(shorts);
    sides.short_entry.load(shorts ? spec.short_entry : { match: "all", rules: [null] }); sides.short_exit.load(shorts ? spec.short_exit : empty("any"));
    sides.plan.load(spec && spec.plan); $("#strategy-plan").open = !!(spec && spec.plan);
    $("button[type=submit]", form).textContent = builder.editing ? "Save changes" : "Save strategy";
    $("#strategy-new").hidden = !builder.editing; $("#strategy-msg").textContent = builder.editing ? `Editing “${spec.name}”` : "";
    showError("#strategy-error", null);
  }

  // The Sell-short rules sit in a fieldset that is disabled while the box is off, so their empty boxes
  // (required inputs) do not stop the browser from submitting a Buy-only strategy.
  function showShortSides(on) { const box = $("#short-sides"); box.hidden = !on; box.disabled = !on; }

  function readBuilder() {
    const form = $("#form-strategy");
    const body = { name: form.name.value, entry: sides.entry.read(), exit: sides.exit.read() };
    if ($("#strategy-shorts").checked) { body.short_entry = sides.short_entry.read(); body.short_exit = sides.short_exit.read(); }
    const plan = sides.plan.read();
    if (plan) body.plan = plan;
    return body;
  }

  function rulesEditor() {
    const entry = groupEditor({ match: "all", rules: [{ left: { indicator: "close" }, op: "crosses_above", right: { indicator: "ema", params: { period: 20 } } }] }, "all");
    const exit = groupEditor({ match: "any", rules: [{ left: { indicator: "close" }, op: "crosses_below", right: { indicator: "ema", params: { period: 20 } } }] }, "any");
    const message = h("span", { class: "hint" });
    const el = h("div", { class: "rulegroups" },
      h("div", { class: "rulegroup" }, h("h4", { text: "Entry when (buy)" }), entry),
      h("div", { class: "rulegroup" }, h("h4", { text: "Exit when (sell)" }), exit),
      h("p", { class: "hint", text: "For Sell-short rules, levels, a stoploss at a level or a target in R, build the strategy on the Strategies tab." }),
      h("div", { class: "row" }, h("button", { type: "button", text: "Save these rules as a strategy", onclick: async (event) => {
        const name = window.prompt("Name for this strategy (it will appear in Backtest and Algos):");
        if (!name) return;
        busy(event.target, true, "Saving…");
        try { const saved = await api("/strategies", { method: "POST", body: { name, ...el.read() } }); await reloadStrategies(); message.textContent = `Saved “${saved.name}”.`; }
        catch (err) { message.textContent = err.message; }
        busy(event.target, false);
      } }), message));
    el.read = () => ({ entry: entry.read(), exit: exit.read() });
    el.load = (spec) => { entry.load(spec.entry); exit.load(spec.exit); };
    return el;
  }

  async function reloadStrategies() {
    const data = await api("/strategies");
    state.app.strategies = data.strategies;
    const stock = $("#form-bt").strategy;                      // it also offers "My own rules"
    [...strategyLists].forEach(([select, filters]) => {
      if (!select.isConnected) { strategyLists.delete(select); return; }
      const before = select.value;
      if (select === stock) btStrategyOptions(); else strategyOptions(select, ...filters);
      if (!before || select.value === before) return;
      if ([...select.options].some((o) => o.value === "supertrend")) select.value = "supertrend";      // the chosen one was deleted
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    return data;
  }

  async function refreshStrategyList() {
    let data;
    try { data = await reloadStrategies(); } catch (err) { showError("#strategy-error", err); return; }
    const dl = (c) => {
      const items = [h("dt", { text: "Buy when" }), h("dd", { text: c.entry_text || "—" })];
      if (c.exit_text) items.push(h("dt", { text: "Sell when" }), h("dd", { text: c.exit_text }));
      if (c.short_entry_text) items.push(h("dt", { text: "Sell short when" }), h("dd", { text: c.short_entry_text }));
      if (c.short_exit_text) items.push(h("dt", { text: "Buy back when" }), h("dd", { text: c.short_exit_text }));
      if (c.plan_text) items.push(h("dt", { text: "Entry and exit" }), h("dd", { text: c.plan_text }));
      return h("dl", { class: "kv" }, items);
    };
    $("#strategy-list").replaceChildren(...(data.custom.length ? data.custom.map((c) => h("div", { class: "algo" },
      h("div", { class: "head" }, h("strong", { text: c.name }), h("span", { class: "actions" },
        h("button", { type: "button", class: "primary", text: "Backtest", onclick: () => { $("#bt-what").value = "strategy"; showBacktestPane("strategy"); $("#form-bt").strategy.value = c.key; renderStrategyParams(); selectTab("backtest"); } }),
        h("button", { type: "button", text: "Edit", onclick: () => { loadBuilder(c); window.scrollTo({ top: 0, behavior: "smooth" }); } }),
        h("button", { type: "button", text: "Copy", onclick: () => { loadBuilder({ ...c, id: null, name: (c.name + " copy").slice(0, 50) }); window.scrollTo({ top: 0, behavior: "smooth" }); } }),
        h("button", { type: "button", text: "Delete", onclick: async () => {
          if (!window.confirm(`Delete the strategy “${c.name}”?`)) return;
          try { await api("/strategies/" + c.id, { method: "DELETE" }); if (builder.editing === c.id) loadBuilder(null); } catch (err) { showError("#strategy-error", err); }
          refreshStrategyList(); } }))),
      dl(c)))
      : [h("p", { class: "hint", text: "None yet. Build one above, or start from a template: for example, buy when RSI(14) is below 35 AND Close is above SMA(200); sell when RSI(14) is above 60." })]));
    $("#builtin-list").replaceChildren(table([{ label: "Strategy", get: (x) => x.name }, { label: "What it does", get: (x) => x.description },
      { label: "Candles", get: (x) => (x.intraday_only ? "intraday only" : "any") }, { label: "After", get: (x) => x.source || "standard" }],
    state.app.strategies.filter((x) => !x.custom), ""));
  }

  function startBuilder() {
    const form = $("#form-strategy");
    sides.entry = groupEditor(null, "all"); sides.exit = groupEditor(null, "any");
    sides.short_entry = groupEditor(null, "all"); sides.short_exit = groupEditor(null, "any");
    sides.plan = planEditor();
    $("#rules-entry").replaceWith(Object.assign(sides.entry, { id: "rules-entry" }));
    $("#rules-exit").replaceWith(Object.assign(sides.exit, { id: "rules-exit" }));
    $("#rules-short-entry").replaceWith(Object.assign(sides.short_entry, { id: "rules-short-entry" }));
    $("#rules-short-exit").replaceWith(Object.assign(sides.short_exit, { id: "rules-short-exit" }));
    $("#plan-host").replaceWith(Object.assign(sides.plan, { id: "plan-host" }));
    $("#strategy-shorts").addEventListener("change", (e) => showShortSides(e.target.checked));
    const tpl = $("#strategy-template");
    tpl.replaceChildren(h("option", { value: "", text: "Start from a template…" }), ...Object.entries(STRATEGY_TEMPLATES).map(([k, t]) => h("option", { value: k, text: t.name })));
    tpl.addEventListener("change", () => {
      const t = STRATEGY_TEMPLATES[tpl.value];
      if (!t) { $("#strategy-template-about").textContent = ""; return; }
      loadBuilder({ ...t, id: null });
      $("#strategy-template-about").textContent = t.about + " Test it on Backtest before using it; change anything first.";
      tpl.value = "";
    });
    $("#strategy-new").addEventListener("click", () => loadBuilder(null));
    loadBuilder(null);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = $("button[type=submit]", form); showError("#strategy-error", null);
      const body = readBuilder();
      busy(button, true, "Saving…");
      try {
        const saved = await api(builder.editing ? "/strategies/" + builder.editing : "/strategies", { method: builder.editing ? "PUT" : "POST", body });
        busy(button, false); loadBuilder(null); $("#strategy-msg").textContent = `Saved “${saved.name}”. It is now in Backtest, Algos and Pro Scalper (My strategy).`;
        $("#strategy-template-about").textContent = "";
        await refreshStrategyList();
      } catch (err) { busy(button, false); showError("#strategy-error", err); }
    });
  }

  // -- scanner ----------------------------------------------------------------------------

  const SCAN_FIELDS = ["lookback", "volume_multiple", "tolerance_pct", "max_age", "stop_loss_pct", "target_pct"];
  const STATE_TEXT = { new: "new", buy_active: "buy GTT waiting", holding: "bought, stoploss placed", closed: "closed", cancelled: "cancelled",
    holding_unprotected: "bought, NO stoploss" };

  function renderScanner(view) {
    const form = $("#form-scanner");
    if (document.activeElement !== form.universe) form.universe.value = view.universe.map((s) => s.replace(/\.NS$/, "")).join(" ");
    SCAN_FIELDS.forEach((k) => { if (document.activeElement !== form[k]) form[k].value = view.params[k]; });
    $("#scanner-count").textContent = `${view.universe.length} symbols`;
    $("#scanner-live").checked = view.live;
    const scan = view.last_scan;
    $("#scanner-when").textContent = scan ? `Last scan ${scan.time_ist} IST: ${scan.scanned} stocks, ${scan.signals.length} signal${scan.signals.length === 1 ? "" : "s"}${scan.failed.length ? `, ${scan.failed.length} without data` : ""}.` : "Not scanned yet. The first scan downloads each stock's history and takes a few minutes.";
    const fresh = scan ? scan.signals.filter((x) => x.state === "new") : [];
    const place = $("#scanner-place");
    place.disabled = !fresh.length;
    place.textContent = fresh.length ? `Place ${fresh.length} buy GTT${fresh.length === 1 ? "" : "s"} (${state.mode})` : "Place buy GTTs";
    place.className = state.mode === "live" ? "danger" : "primary";
    $("#scanner-signals").replaceChildren(scan ? table([
      { label: "Stock", get: (x) => x.symbol.replace(/\.NS$/, "") }, { label: "Breakout", get: (x) => x.breakout_date },
      { label: "Age (days)", num: true, get: (x) => x.age }, { label: "Volume ×", num: true, get: (x) => x.volume_multiple.toFixed(1) },
      { label: "Breakout high", num: true, get: (x) => inr2.format(x.breakout_high) }, { label: "Last close", num: true, get: (x) => inr2.format(x.last_close) },
      { label: "Buy trigger", num: true, get: (x) => inr2.format(x.buy_trigger) }, { label: "Stoploss", num: true, get: (x) => (x.stop_loss ? inr2.format(x.stop_loss) : "–") },
      { label: "Target", num: true, get: (x) => (x.target ? inr2.format(x.target) : "–") }, { label: "Status", get: (x) => STATE_TEXT[x.state] || x.state.replace(/_/g, " ") },
    ], scan.signals, "No stock in the list has a breakout that is still holding. That is normal on most days.") : h("p", { class: "hint", text: "Run a scan to see signals." }));
    if (scan && scan.failed.length) $("#scanner-signals").append(h("p", { class: "hint", text: "No price data for: " + scan.failed.map((f) => f.symbol.replace(/\.NS$/, "")).join(", ") + ". Remove or correct these symbols." }));
    const rows = view.trades;
    $("#scanner-trades").replaceChildren(rows.length ? h("table", {},
      h("thead", {}, h("tr", {}, ["Stock", "Breakout", "Mode", "Qty", "Buy trigger", "Stoploss", "Status", "Note", ""].map((t) => h("th", { text: t })))),
      h("tbody", {}, rows.map((t) => h("tr", {}, h("td", { text: t.symbol.replace(/\.NS$/, "") }), h("td", { text: t.breakout_date }), h("td", { text: t.mode }),
        h("td", { class: "num", text: t.quantity }), h("td", { class: "num", text: inr2.format(t.buy_trigger) }), h("td", { class: "num", text: t.stop_loss ? inr2.format(t.stop_loss) : "–" }),
        h("td", { text: STATE_TEXT[t.state] || t.state.replace(/_/g, " ") }), h("td", { style: "white-space:normal;min-width:220px", text: t.note }),
        h("td", {}, ["buy_active", "holding"].includes(t.state)
          ? h("button", { type: "button", text: "Cancel", onclick: () => scannerAction("/scanner/cancel", t, `Cancel the open GTTs for ${t.symbol}? Shares already bought are not sold.`) })
          : h("button", { type: "button", text: "Remove", onclick: () => scannerAction("/scanner/forget", t) }))))))
      : h("p", { class: "hint", text: "Nothing placed yet." }));
  }

  async function scannerAction(path, trade, question) {
    if (question && !window.confirm(question)) return;
    try { renderScanner(await api(path, { method: "POST", body: { key: trade.key } })); } catch (err) { showError("#scanner-error", err); }
  }

  async function refreshScanner() {
    try { renderScanner(await api("/scanner")); } catch (err) { showError("#scanner-error", err); }
  }

  function startScanner() {
    const form = $("#form-scanner");
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = $("button[type=submit]", form); showError("#scanner-error", null);
      const params = {}; SCAN_FIELDS.forEach((k) => { params[k] = Number(form[k].value); });
      busy(button, true, "Scanning…");
      try {
        await api("/scanner", { method: "PUT", body: { universe: form.universe.value, params } });
        const { job } = await api("/scanner/scan", { method: "POST" });
        $("#scanner-job").hidden = false; $("#scanner-log").textContent = "";
        watchJob(job.id, { title: $("#scanner-title"), status: $("#scanner-status"), log: $("#scanner-log") }, () => { busy(button, false); refreshScanner(); });
      } catch (err) { showError("#scanner-error", err); busy(button, false); }
    });
    $("#scanner-reset").addEventListener("click", async () => {
      try { form.universe.blur(); renderScanner(await api("/scanner", { method: "PUT", body: { reset_universe: true } })); } catch (err) { showError("#scanner-error", err); }
    });
    $("#scanner-live").addEventListener("change", async (event) => {
      try { renderScanner(await api("/scanner/live", { method: "POST", body: { live: event.target.checked } })); } catch (err) { showError("#scanner-error", err); }
    });
    $("#scanner-place").addEventListener("click", async (event) => {
      showError("#scanner-error", null);
      const body = { mode: state.mode };
      if (state.mode === "live") {
        const typed = window.prompt("This places real GTT buy orders on Zerodha for every new signal, sized by your Settings.\n\nType  PLACE LIVE GTT  to continue.");
        if (typed == null) return;
        body.phrase = typed;
      }
      busy(event.target, true, "Placing…");
      try {
        const out = await api("/scanner/place", { method: "POST", body });
        $("#scanner-result").replaceChildren(h("div", { class: "warnbox", text: out.results.map((r) => `${r.symbol.replace(/\.NS$/, "")}: ${r.outcome}${r.gtt ? ` (GTT ${r.gtt}, qty ${r.quantity})` : ""}${r.reason ? ` — ${r.reason}` : ""}`).join("\n") || "Nothing to place.", style: "white-space:pre-wrap" }));
      } catch (err) { showError("#scanner-error", err); }
      busy(event.target, false); refreshScanner();
    });
    $$("#mode button").forEach((b) => b.addEventListener("click", () => { if (!$("#tab-scanner").hidden) refreshScanner(); if (!$("#tab-trade").hidden) refreshGtts(); if (!$("#tab-pnl").hidden) refreshPnl(); if (!$("#tab-pnlmore").hidden) refreshPnlMore(); if (!$("#tab-fno").hidden) refreshOptionPositions(); if (!$("#tab-mcx").hidden) refreshMcxPositions(); }));
    setInterval(() => { if (!$("#tab-scanner").hidden && $("#scanner-live").checked) refreshScanner(); }, 20000);
  }

  // -- GTT ---------------------------------------------------------------------------------

  async function refreshGtts() {
    $("#gtt-mode").textContent = state.mode === "live" ? "on Zerodha" : "paper";
    let rows = [];
    try { if (state.mode === "paper" || state.app.kite.connected) rows = (await api("/gtt?mode=" + state.mode)).gtts; }
    catch (err) { $("#gtt-list").replaceChildren(h("p", { class: "hint", text: err.message })); return; }
    const mode = state.mode;
    $("#gtt-list").replaceChildren(rows.length ? h("table", {},
      h("thead", {}, h("tr", {}, ["GTT", "Stock", "Side", "Qty", "Triggers at", "Status", ""].map((t) => h("th", { text: t })))),
      h("tbody", {}, rows.map((g) => {
        const levels = g.triggers ? g.triggers.map((v) => inr2.format(v)).join(" / ")
          : g.kind === "oco" ? `stop ${inr2.format(g.stop)} / target ${inr2.format(g.target)}` : inr2.format(g.trigger);
        return h("tr", {}, h("td", { text: g.id }), h("td", { text: g.tradingsymbol }), h("td", { text: g.side }), h("td", { class: "num", text: g.quantity }),
          h("td", { class: "num", text: levels }), h("td", { text: g.status + (g.leg ? ` (${g.leg})` : "") }),
          h("td", {}, g.status === "active" ? h("button", { type: "button", text: "Cancel", onclick: async () => {
            if (!window.confirm(`Cancel GTT ${g.id}?`)) return;
            try { await api("/gtt/cancel", { method: "POST", body: { mode, id: g.id } }); } catch (err) { showError("#gtt-error", err); }
            refreshGtts(); } }) : null));
      }))) : h("p", { class: "hint", text: "No GTTs." }));
  }

  function renderGttReview(review) {
    const box = $("#gtt-review"); box.hidden = false;
    const g = review.gtt, live = review.mode === "live";
    const parts = [h("h3", { text: `${live ? "LIVE" : "Paper"} GTT: ${g.side} ${g.quantity} ${g.exchange}:${g.tradingsymbol}` }),
      h("dl", { class: "kv" },
        h("dt", { text: "Triggers" }), h("dd", { text: g.kind === "oco" ? `target ${rupees(g.target, 2)}, stoploss ${rupees(g.stop, 2)} (one cancels the other)` : `at ${rupees(g.trigger, 2)}, limit ${rupees(g.limit, 2)}` }),
        h("dt", { text: "Last price" }), h("dd", { text: review.last_price ? `${rupees(review.last_price, 2)} (${review.last_price_source})` : review.last_price_source }),
        h("dt", { text: "Order value" }), h("dd", { text: rupees(review.value, 2) }))];
    review.warnings.forEach((w) => parts.push(h("div", { class: "warnbox", text: w })));
    if (!review.ok) {
      parts.push(h("div", { class: "error", text: "This GTT cannot be placed:\n• " + review.errors.join("\n• ") }));
      box.replaceChildren(h("div", { class: "confirm" + (live ? " live" : "") }, parts)); return;
    }
    let token = review.token;
    const input = h("input", { type: "text", autocomplete: "off", placeholder: review.phrase, "aria-label": "Confirmation phrase" });
    const send = h("button", { class: live ? "danger" : "primary", text: live ? "Place LIVE GTT" : "Place paper GTT", disabled: true });
    const result = h("div", {});
    input.addEventListener("input", () => { send.disabled = input.value.trim().toUpperCase().replace(/\s+/g, " ") !== review.phrase; });
    send.addEventListener("click", async () => {
      if (!token) return;
      const use = token; token = null; send.disabled = true; input.disabled = true;
      try {
        const placed = await api("/order/place", { method: "POST", body: { token: use, phrase: input.value } });
        result.replaceChildren(h("div", { class: "warnbox", text: `GTT ${placed.order_id} placed. It waits for its trigger; see the list below.` }));
      } catch (err) { result.replaceChildren(h("div", { class: "error", text: "Not placed: " + err.message })); }
      refreshGtts(); refreshJournal();
    });
    parts.push(h("p", {}, "Type ", h("code", { text: review.phrase }), ` to confirm. Valid for ${review.expires_in} seconds.`), h("div", { class: "row" }, input, send), result);
    box.replaceChildren(h("div", { class: "confirm" + (live ? " live" : "") }, parts));
  }

  async function reviewGtt() {
    const form = $("#form-gtt");
    showError("#gtt-error", null); $("#gtt-review").hidden = true;
    try {
      const resolved = await api("/symbol?q=" + encodeURIComponent(form.symbol.value));
      if (!resolved.kite) throw new Error(`${resolved.symbol} is not an NSE/BSE equity.`);
      const oco = form.kind.value === "oco";
      renderGttReview(await api("/gtt/preview", { method: "POST", body: { mode: state.mode, gtt: {
        exchange: resolved.kite.exchange, tradingsymbol: resolved.kite.tradingsymbol, side: oco ? "SELL" : form.side.value,
        quantity: Number(form.quantity.value), kind: form.kind.value, trigger: Number(form.trigger.value || 0), limit: Number(form.limit.value || 0),
        target: Number(form.target.value || 0), stop: Number(form.stop.value || 0) } } }));
    } catch (err) {
      const reasons = err.payload && err.payload.errors;
      showError("#gtt-error", reasons ? new Error(reasons.join("\n")) : err);
    }
  }

  function startGtt() {
    const form = $("#form-gtt");
    const shape = () => { const oco = form.kind.value === "oco"; $("#gtt-single").hidden = oco; $("#gtt-oco").hidden = !oco; form.side.disabled = oco; if (oco) form.side.value = "SELL"; };
    form.kind.addEventListener("change", shape); shape();
    form.addEventListener("input", () => { $("#gtt-review").hidden = true; });
    form.addEventListener("submit", (event) => { event.preventDefault(); reviewGtt(); });
  }

  // After a delivery buy with a target or stoploss asked for: prepare the GTT for confirmation.
  function protectAfter(order, price) {
    const ticket = $("#form-order"), target = Number(ticket.target_pct.value || 0), stop = Number(ticket.stop_loss_pct.value || 0);
    if (order.side !== "BUY" || order.product !== "CNC" || !(target || stop) || !price) return;
    const round = (v) => Math.round(v / 0.05) * 0.05;
    const form = $("#form-gtt");
    form.symbol.value = order.tradingsymbol + (order.exchange === "BSE" ? ".BO" : ""); form.quantity.value = order.quantity;
    if (target && stop) { form.kind.value = "oco"; form.target.value = round(price * (1 + target / 100)).toFixed(2); form.stop.value = round(price * (1 - stop / 100)).toFixed(2); }
    else { form.kind.value = "single"; form.side.value = "SELL"; form.trigger.value = round(price * (target ? 1 + target / 100 : 1 - stop / 100)).toFixed(2); form.limit.value = ""; }
    form.kind.dispatchEvent(new Event("change"));
    reviewGtt().then(() => $("#form-gtt").scrollIntoView({ behavior: "smooth", block: "center" }));
  }

  // -- trade journal and your results ------------------------------------------------------

  const signedInr = (v) => (v == null ? "–" : (v > 0 ? "+" : v < 0 ? "−" : "") + "₹" + inr.format(Math.abs(v)));
  const journalView = { data: null, group: "setup" };

  async function refreshJournalPanel() {
    const mode = state.mode;
    let d;
    try { d = await api("/journal?mode=" + mode); }
    catch (err) { showError("#journal-error", err); return; }
    if (mode !== state.mode) return;
    showError("#journal-error", null);
    journalView.data = d; journalView.results = d;
    if (changed("setups", d.setups)) $("#setup-list").replaceChildren(...d.setups.map((s) => h("option", { value: s })));
    renderResults();
    if (changed("journal", [mode, d.trades, d.pending])) renderJournal();
  }

  // "Your results" on the P&L page: the journal's summary without its list of trades.
  async function refreshResults() {
    const mode = state.mode;
    let d;
    try { d = await api(`/journal?mode=${mode}&rows=0`); }
    catch (err) { showError("#pnl-error", err); return; }
    if (mode !== state.mode) return;
    journalView.results = d;
    renderResults();
  }

  function renderResults() {
    const d = journalView.results;
    if (!d || !changed("results", [d.mode, journalView.group, d.results, d.other])) return;
    const o = d.results.overall, min = d.results.min_trades;
    const tile = (k, v, sub, cls) => h("div", { class: "tile" }, h("div", { class: "k", text: k }), h("div", { class: "v " + (cls || ""), text: v }), sub ? h("div", { class: "s", text: sub }) : null);
    let sentence;
    if (!o.trades) sentence = "No closed trades on this account yet. Your results appear here once trades are bought and sold.";
    else {
      sentence = `${o.trades} closed trade${o.trades === 1 ? "" : "s"}: ${signedInr(o.expectancy)} a trade on average, ${o.win_rate}% of them winners.`;
      const range = o.range95 ? `${signedInr(o.range95[0])} to ${signedInr(o.range95[1])}` : null;
      if (o.trades < min) sentence += ` That is too few to tell skill from luck: ${min - o.trades} more before reading much into it.`;
      else if (o.edge === "positive") sentence += ` The likely range of the average (95%), ${range}, is above zero: so far this looks like a real edge.`;
      else if (o.edge === "negative") sentence += ` The likely range of the average (95%), ${range}, is below zero: on this record the way you trade loses money.`;
      else if (range) sentence += ` The likely range of the average (95%), ${range}, includes zero: the trades so far cannot tell an edge from luck.`;
    }
    $("#results-sentence").textContent = sentence;
    $("#results-tiles").replaceChildren(...(o.trades ? [
      tile("Trades", String(o.trades), o.enough ? "closed" : `closed · ${min} needed to judge`),
      tile("Win rate", o.win_rate + "%", "trades in profit"),
      tile("Average win", signedInr(o.avg_win), null, "pos"),
      tile("Average loss", signedInr(o.avg_loss), o.payoff ? `wins are ${o.payoff}× the losses` : null, "neg"),
      tile("Expectancy", signedInr(o.expectancy), "average result a trade", tone(o.expectancy)),
      tile("Profit factor", o.profit_factor == null ? "–" : o.profit_factor.toFixed(2), "won ÷ lost"),
      tile("Expectancy in R", o.expectancy_r == null ? "–" : o.expectancy_r.toFixed(2) + "R", o.r_trades ? `${o.r_trades} trades with a planned stoploss` : "write stoplosses in the journal", tone(o.expectancy_r)),
      tile("Worst losing streak", String(o.losing_streak), "losses in a row"),
      tile("Largest fall", signedInr(o.max_drawdown), "from a peak, trade by trade", tone(o.max_drawdown))] : []));
    renderHabits(d.results.habits);
    const select = $("#results-group");
    if (!select.options.length) {
      select.replaceChildren(...Object.entries(d.results.groups).map(([k, label]) => h("option", { value: k, text: label })));
      select.value = journalView.group;
    }
    const rows = d.results.by[journalView.group] || [];
    $("#results-table").replaceChildren(o.trades ? table([
      { label: d.results.groups[journalView.group], get: (r) => (journalView.group === "source" ? sourceLabel(r.name) : r.name) },
      { label: "Trades", num: true, get: (r) => r.trades }, { label: "Win rate", num: true, get: (r) => r.win_rate + "%" },
      { label: "Average win", num: true, get: (r) => signedInr(r.avg_win) }, { label: "Average loss", num: true, get: (r) => signedInr(r.avg_loss) },
      { label: "Expectancy", num: true, get: (r) => signedInr(r.expectancy), tone: (r) => tone(r.expectancy) },
      { label: "Total", num: true, get: (r) => signedInr(r.total), tone: (r) => tone(r.total) },
      { label: "Enough trades?", get: (r) => (r.enough ? "Yes" : `No, ${r.trades} of ${min}`), tone: (r) => (r.enough ? "" : "muted") }],
      rows, "Nothing to group yet.") : h("p", { class: "hint", text: "" }));
    const other = d.other, name = other.mode === "live" ? "Live" : "Paper";
    $("#results-other").textContent = other.trades
      ? `${name} account for comparison: ${other.trades} closed trades, ${other.win_rate}% winners, ${signedInr(other.expectancy)} a trade on average.`
      : `No closed trades on the ${name.toLowerCase()} account to compare with.`;
  }
  $("#results-group").addEventListener("change", (event) => { journalView.group = event.target.value; renderResults(); });

  // Habits that cost money, from plain rules over the closed trades (desk/behaviour.py): each with its trades' result.
  function renderHabits(hb) {
    const host = $("#results-habits");
    if (!hb || !hb.trades) { host.replaceChildren(); return; }
    const pill = (c) => (c.off || c.measured === 0 || (c.key === "held_losers" && c.loss_minutes == null) ? h("span", { class: "pill", text: "Not checked" })
      : c.found && c.pnl < 0 ? h("span", { class: "pill warn", text: "Costing you" })
        : c.found ? h("span", { class: "pill", text: "Seen, not costing" }) : h("span", { class: "pill good", text: "Clear" }));
    const extra = (c) => (c.key === "too_many" && (c.days || []).length > 1
      ? h("div", { class: "hint", text: "Average day: " + c.days.map((b) => `${b.name} ${signedInr(b.avg_day)} (${b.days} day${b.days === 1 ? "" : "s"})`).join(" · ") })
      : null);
    host.replaceChildren(
      h("h3", { text: "Habits that cost you" }),
      h("p", { class: "hint", text: (hb.enough ? "" : `Only ${hb.trades} closed trades: these show habits, but ${hb.min_trades} or more are needed before the rupee figures mean much. `)
        + "Plain rules over your closed trades, after charges. A trade can show up under more than one habit, so do not add the figures together." }),
      h("div", { class: "habits" }, ...hb.checks.map((c) => h("div", { class: "habit" },
        h("div", { class: "habit-head" }, h("strong", { text: c.title }), pill(c),
          c.trades ? h("span", { class: "habit-pnl " + tone(c.pnl), text: `${c.trades} trade${c.trades === 1 ? "" : "s"} · ${signedInr(c.pnl)}` }) : null),
        h("div", { class: "habit-text", text: c.text }), extra(c)))));
  }

  // The daily P&L calendar (Journal & alerts page): one month at a time from the P&L curve's day results.
  const calendarView = { month: null, days: {}, pick: null };
  // Whole rupees in a cell; on a phone, thousands and lakhs shortened (the exact figure is in the tooltip).
  const calMoney = (v) => {
    const a = Math.abs(v), sign = v > 0 ? "+" : v < 0 ? "−" : "";
    if (window.innerWidth >= 700 || a < 1000) return signedInr(v);
    return sign + "₹" + (a >= 100000 ? (a / 100000).toFixed(1) + "L" : (a / 1000).toFixed(1) + "k");
  };
  function renderCalendar(curve) {
    if (curve) {
      calendarView.days = Object.fromEntries(curve.map((p) => [p.time, p.day]));
      if (!calendarView.month) {
        const last = curve.length ? curve[curve.length - 1].time : new Date().toISOString().slice(0, 10);
        calendarView.month = last.slice(0, 7);
      }
    }
    const month = calendarView.month || new Date().toISOString().slice(0, 7);
    const [y, m] = month.split("-").map(Number);
    const first = new Date(Date.UTC(y, m - 1, 1)), daysIn = new Date(Date.UTC(y, m, 0)).getUTCDate();
    $("#cal-month").textContent = first.toLocaleDateString("en-IN", { month: "long", year: "numeric", timeZone: "UTC" });
    const key = (d) => `${month}-${String(d).padStart(2, "0")}`;
    const values = Array.from({ length: daysIn }, (_, i) => calendarView.days[key(i + 1)]).filter((v) => v != null);
    const most = Math.max(1, ...values.map((v) => Math.abs(v)));
    const shade = (v) => {
      if (v == null || v === 0) return "";
      const a = Math.round(25 + 175 * Math.min(Math.abs(v) / most, 1)).toString(16).padStart(2, "0");
      return `background:${cssVar(v > 0 ? "--good" : "--bad")}${a}`;
    };
    const head = h("tr", {}, ...["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun", "Week"].map((d) => h("th", { text: d })));
    const rows = [];
    let cells = [], week = 0, any = false;
    const lead = (first.getUTCDay() + 6) % 7;
    for (let i = 0; i < lead; i++) cells.push(h("td", { class: "cal-empty" }));
    const close = () => {
      while (cells.length < 7) cells.push(h("td", { class: "cal-empty" }));
      cells.push(h("td", { class: "cal-week " + (any ? tone(week) : ""), text: any ? calMoney(week) : "", title: any ? signedInr(week) : "" }));
      rows.push(h("tr", {}, ...cells)); cells = []; week = 0; any = false;
    };
    for (let d = 1; d <= daysIn; d++) {
      const v = calendarView.days[key(d)];
      if (v != null) { week += v; any = true; }
      const cell = h("td", { class: "cal-day" + (v != null ? " has" : "") + (calendarView.pick === key(d) ? " picked" : ""), style: shade(v),
        title: v != null ? `${key(d)}: ${signedInr(v)}` : key(d) },
        h("div", { class: "cal-n", text: String(d) }), h("div", { class: "cal-v", text: v != null ? calMoney(v) : "" }));
      if (v != null) cell.addEventListener("click", () => { calendarView.pick = key(d); renderCalendar(); renderCalendarDay(); });
      cells.push(cell);
      if (cells.length === 7) close();
    }
    if (cells.length) close();
    const total = values.reduce((a, b) => a + b, 0), up = values.filter((v) => v > 0).length;
    $("#pnl-calendar").replaceChildren(h("table", { class: "cal" }, h("thead", {}, head), h("tbody", {}, ...rows)),
      h("p", { class: "hint", text: values.length ? `Month: ${signedInr(total)} over ${values.length} trading day${values.length === 1 ? "" : "s"}, ${up} in profit.` : "No booked trades this month." }));
  }
  function renderCalendarDay() {
    const day = calendarView.pick, trades = ((journalView.data || {}).trades || []).filter((t) => (t.closed_at || "").startsWith(day || "-"));
    $("#pnl-calendar-day").replaceChildren(...(day ? [h("h3", { text: `Trades closed on ${day}` }), table([
      { label: "Closed (IST)", get: (t) => t.closed_at.slice(11, 16) }, { label: "Stock / contract", get: (t) => t.symbol },
      { label: "From", get: (t) => sourceLabel(t.source) }, { label: "Side", get: (t) => (t.side === "SHORT" ? "Short" : "Long") },
      { label: "Setup", get: (t) => (t.note && t.note.setup) || "–" },
      { label: "Profit/Loss", num: true, get: (t) => signedInr(t.pnl), tone: (t) => tone(t.pnl) }], trades, "These trades are older than the journal list shows.")] : []));
  }
  const moveMonth = (step) => {
    const [y, m] = (calendarView.month || new Date().toISOString().slice(0, 7)).split("-").map(Number);
    const d = new Date(Date.UTC(y, m - 1 + step, 1));
    calendarView.month = d.toISOString().slice(0, 7); calendarView.pick = null;
    renderCalendar(); renderCalendarDay();
  };
  $("#cal-prev").addEventListener("click", () => moveMonth(-1));
  $("#cal-next").addEventListener("click", () => moveMonth(1));

  $("#tradebook-load").addEventListener("click", async () => {
    const file = $("#tradebook-file").files[0];
    showError("#tradebook-error", null);
    if (!file) { showError("#tradebook-error", new Error("Choose the tradebook CSV file first.")); return; }
    const button = $("#tradebook-load");
    button.disabled = true; $("#tradebook-state").textContent = "Loading…";
    try {
      const r = await api("/journal/tradebook", { method: "POST", body: { text: await file.text() } });
      $("#tradebook-state").textContent = `Read ${r.read} trades: ${r.added} added${r.from ? ` (${r.from} to ${r.to})` : ""}, ${r.duplicates} already in the journal`
        + (r.refused ? `, ${r.refused} not added` : "") + (r.skipped ? `, ${r.skipped} rows skipped (${r.skipped_rows[0]})` : "") + ". Switch to the Live account at the top to see them.";
      refreshPnlMore();
    } catch (err) { showError("#tradebook-error", err); $("#tradebook-state").textContent = ""; }
    finally { button.disabled = false; }
  });

  function renderJournal() {
    const d = journalView.data;
    const review = (t) => {
      const n = t.note;
      if (!n) return h("span", { class: "pill", text: "No note" });
      if (n.followed_plan || n.lesson || (n.mistakes || []).length) return h("span", { class: "pill " + (n.followed_plan === "no" || (n.mistakes || []).length ? "warn" : "good"), text: "Reviewed" });
      return h("span", { class: "pill", text: t.status === "Open" ? "Plan written" : "Review it" });
    };
    const reviewed = d.trades.filter((t) => t.note && (t.note.followed_plan || t.note.lesson)).length;
    $("#journal-count").textContent = d.trades.length ? `${reviewed} of ${d.trades.length} trades reviewed` : "";
    $("#journal-trades").replaceChildren(longTable("journal", [
      { label: "Opened (IST)", get: (t) => t.opened_at }, { label: "Closed (IST)", get: (t) => t.closed_at || "still open" },
      { label: "Status", get: (t) => h("span", { class: "pill " + (t.status === "Closed" ? "" : "good"), text: t.status === "Closed" ? "Closed" : t.status === "Part closed" ? "Part closed" : "Holding" }) },
      { label: "Stock / contract", get: (t) => t.symbol },
      { label: "From", get: (t) => sourceLabel(t.source) }, { label: "Side", get: (t) => (t.side === "SHORT" ? "Short" : "Long") },
      { label: "Qty", num: true, get: (t) => t.quantity }, { label: "Entry ₹", num: true, get: (t) => inr2.format(t.entry) },
      { label: "Exit ₹", num: true, get: (t) => (t.exit == null ? "open" : inr2.format(t.exit)) },
      ...(d.trades.some((t) => (t.entries || []).length > 1) ? [{ label: "Each buy (IST)", get: (t) => ((t.entries || []).length > 1
        ? h("div", { class: "closes" }, t.entries.map((x) => h("div", { text: `${x.time.slice(0, 16)} · ${inr.format(x.quantity)} @ ₹${inr2.format(x.price)}` })))
        : "–") }] : []),
      { label: "Each close (IST)", get: (t) => ((t.exits || []).length > 1
        ? h("div", { class: "closes" }, t.exits.map((x) => h("div", { text: `${x.time.slice(0, 16)} · ${inr.format(x.quantity)} @ ₹${inr2.format(x.price)} (${signedInr(x.pnl)})` })))
        : "–") },
      { label: "Profit/Loss", num: true, get: (t) => signedInr(t.pnl), tone: (t) => tone(t.pnl) },
      { label: "Highest open P&L", num: true, get: (t) => (t.best_open == null ? "–" : h("button", { type: "button", class: "linkish " + tone(t.best_open), text: signedInr(t.best_open), title: "Each day's highest and lowest open P&L", onclick: () => openDaily(t) })) },
      { label: "R", num: true, get: (t) => (t.r == null ? "–" : t.r.toFixed(2) + "R"), tone: (t) => tone(t.r) },
      { label: "Setup", get: (t) => (t.note && t.note.setup) || "–" }, { label: "Review", get: review },
      { label: "", get: (t) => h("button", { type: "button", text: t.note ? "Edit note" : "Write note", onclick: () => openNote(t) }) }],
      d.trades, "No trades on this account yet."));
    $("#journal-pending-box").hidden = !d.pending.length;
    $("#journal-pending").replaceChildren(table([
      { label: "Written (IST)", get: (n) => n.created }, { label: "Stock / contract", get: (n) => n.symbol }, { label: "Setup", get: (n) => n.setup || "–" },
      { label: "Stoploss ₹", num: true, get: (n) => (n.stop ? inr2.format(n.stop) : "–") }, { label: "Why", get: (n) => n.reason || "–" },
      { label: "", get: (n) => h("button", { type: "button", text: "Delete", onclick: async () => {
        if (!window.confirm(`Delete the plan for ${n.symbol}?`)) return;
        try { await api("/journal/" + encodeURIComponent(n.id), { method: "DELETE" }); refreshJournalPanel(); } catch (err) { showError("#journal-error", err); } } }) }],
      d.pending, ""));
  }

  function openDaily(t) {
    $("#daily-title").textContent = `${t.symbol}: open P&L each day`;
    $("#daily-trade").textContent = `${t.side === "SHORT" ? "Sold" : "Bought"} ${t.quantity} at ₹${inr2.format(t.entry)} · opened ${t.opened_at} IST`
      + (t.closed_at && t.status === "Closed" ? ` · closed ${t.closed_at} IST at ₹${inr2.format(t.exit)}, booked ${signedInr(t.pnl)}` : " · still open");
    $("#daily-body").replaceChildren(table([
      { label: "Date", get: (r) => r.day },
      { label: "Highest open P&L", num: true, get: (r) => signedInr(r.high), tone: (r) => tone(r.high) }, { label: "at (IST)", get: (r) => r.high_at },
      { label: "Lowest open P&L", num: true, get: (r) => signedInr(r.low), tone: (r) => tone(r.low) }, { label: "at (IST)", get: (r) => r.low_at }],
      t.daily || [], "Nothing recorded."));
    $("#daily-dialog").showModal();
  }
  $("#daily-close").addEventListener("click", () => $("#daily-dialog").close());

  const noteView = { trade: null };
  function openNote(trade) {
    noteView.trade = trade;
    const form = $("#form-note"), n = trade.note || {};
    $("#nd-title").textContent = (n.id ? "Edit note: " : "Write a note: ") + trade.symbol;
    $("#nd-trade").textContent = `${trade.side === "SHORT" ? "Sold" : "Bought"} ${trade.quantity} ${trade.symbol} at ₹${inr2.format(trade.entry)} on ${trade.opened_at}`
      + (trade.exit != null ? `, closed at ₹${inr2.format(trade.exit)} for ${signedInr(trade.pnl)}.` : ". Still open.");
    form.setup.value = n.setup || ""; form.reason.value = n.reason || ""; form.stop.value = n.stop || ""; form.target.value = n.target || "";
    form.followed_plan.value = n.followed_plan || ""; form.lesson.value = n.lesson || "";
    $("#nd-mistakes").replaceChildren(...journalView.data.mistakes.map((m) => h("label", { class: "check" },
      h("input", { type: "checkbox", value: m, checked: (n.mistakes || []).includes(m) }), m)));
    $("#nd-delete").hidden = !n.id; showError("#nd-error", null);
    $("#note-dialog").showModal();
  }
  $("#nd-close").addEventListener("click", () => $("#note-dialog").close());
  $("#form-note").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.target, t = noteView.trade, n = t.note || {}, button = $("button[type=submit]", form);
    const body = { setup: form.setup.value, reason: form.reason.value, stop: Number(form.stop.value || 0) || null,
      target: Number(form.target.value || 0) || null, followed_plan: form.followed_plan.value, lesson: form.lesson.value,
      mistakes: $$("#nd-mistakes input:checked").map((b) => b.value) };
    busy(button, true, "Saving…");
    try {
      if (n.id) await api("/journal/" + encodeURIComponent(n.id), { method: "PUT", body });
      else await api("/journal", { method: "POST", body: { ...body, mode: t.mode, exchange: t.exchange, symbol: t.symbol, source: t.source, key: t.key } });
      $("#note-dialog").close(); refreshJournalPanel();
    } catch (err) { showError("#nd-error", err); }
    busy(button, false);
  });
  $("#nd-delete").addEventListener("click", async () => {
    const n = noteView.trade.note;
    if (!n || !window.confirm("Delete this note? The trade stays; only your note is removed.")) return;
    try { await api("/journal/" + encodeURIComponent(n.id), { method: "DELETE" }); $("#note-dialog").close(); refreshJournalPanel(); }
    catch (err) { showError("#nd-error", err); }
  });

  // -- size by risk on the order ticket ---------------------------------------------------------

  async function ticketEntry(form) {
    const price = Number(form.price.value || 0);
    if (price) return price;
    const q = await api("/quote?symbol=" + encodeURIComponent(form.symbol.value));
    return q.last_price || null;
  }

  // The stoploss price the ticket plans: typed as a price, or worked out from "Then stoploss %".
  function ticketStop(form, entry) {
    const typed = Number(form.stop_price.value || 0);
    if (typed) return typed;
    const pctStop = Number(form.stop_loss_pct.value || 0);
    return pctStop && entry ? Math.round(entry * (1 - pctStop / 100) / 0.05) * 0.05 : null;
  }

  $("#order-size").addEventListener("click", async (event) => {
    const form = $("#form-order"), out = $("#order-size-out");
    showError("#order-error", null); out.textContent = "Working it out…"; busy(event.target, true, "Working…");
    try {
      const resolved = await api("/symbol?q=" + encodeURIComponent(form.symbol.value));
      if (!resolved.kite) throw new Error(`${resolved.symbol} is not an NSE/BSE equity that can be ordered.`);
      const entry = await ticketEntry(form);
      if (!entry) throw new Error("No price to size from. Enter a limit price.");
      const r = await api("/order/size", { method: "POST", body: { entry, stop: Number(form.stop_price.value || 0) || null,
        target: Number(form.target_price.value || 0) || null, risk_pct: Number(form.risk_pct.value || 0) || null, side: "BUY",
        exchange: resolved.kite.exchange, tradingsymbol: resolved.kite.tradingsymbol, product: form.product.value } });
      if (!r.quantity) { out.textContent = r.note; busy(event.target, false); return; }
      form.side.value = "BUY"; form.quantity.value = r.quantity; form.stop_loss_pct.value = r.stop_loss_pct;
      if (r.target_pct) form.target_pct.value = r.target_pct;
      clearReview();
      let text = `Buy ${inr.format(r.quantity)} at about ₹${inr2.format(entry)} (₹${inr.format(r.value)}). If the stoploss ₹${inr2.format(Number(form.stop_price.value))} is hit, you lose about ₹${inr.format(r.risk)}: ${r.risk_of_capital_pct}% of ₹${inr.format(r.capital)}, charges included.`;
      if (r.limited_by.length) text += ` Fewer than the ${inr.format(r.by_risk)} the risk allows, because of ${r.limited_by.join(" and ")}.`;
      if (r.reward != null) text += ` At the target you gain about ₹${inr.format(r.reward)}, ${r.reward_to_risk} times the risk: this pays over many trades only if more than ${r.breakeven_win_rate_pct}% of them reach the target.`;
      out.textContent = text + " A price that gaps through the stoploss loses more.";
    } catch (err) { out.textContent = ""; showError("#order-error", err); }
    busy(event.target, false);
  });

  // After a confirmed buy from the ticket: keep its plan in the trade journal.
  async function savePlan(order, mode, entry) {
    const form = $("#form-order");
    if (order.side !== "BUY") return null;
    const stop = ticketStop(form, entry), targetPct = Number(form.target_pct.value || 0);
    const target = Number(form.target_price.value || 0) || (targetPct && entry ? Math.round(entry * (1 + targetPct / 100) / 0.05) * 0.05 : null);
    if (!form.setup.value.trim() && !form.reason.value.trim() && !stop) return null;
    await api("/journal", { method: "POST", body: { mode, exchange: order.exchange, symbol: order.tradingsymbol, source: "manual",
      setup: form.setup.value, reason: form.reason.value, stop, target } });
    return true;
  }

  // -- explainers: a "?" on every tile the glossary knows -----------------------------------------

  const tileNumber = (text) => { const v = parseFloat(String(text).replace(/[₹,%R×\s+]/g, "").replace("−", "-")); return Number.isFinite(v) ? v : null; };
  const lakh = (v) => "₹" + inr.format(Math.round(v));
  const MANUAL = { backtest: "/manual#reading-the-result", results: "/manual#learn-from-your-trades", pnl: "/manual#pl-and-alerts", risk: "/manual#risk-per-trade" };
  const EXPLAIN = {
    "total return": { t: (v) => `The gain or loss over the whole period, after charges: ${v}. Compare it with Buy & hold under it. If simply holding did better, the strategy added work, not money.`, link: MANUAL.backtest },
    "cagr": { t: (v, n) => `Growth per year, compounded.` + (n != null && n > -100 ? ` At ${v} a year, ₹1,00,000 becomes ${lakh(100000 * Math.pow(1 + n / 100, 5))} in 5 years.` : ""), link: MANUAL.backtest },
    "max drawdown": { t: (v, n) => `The worst fall from a peak to a low: ${v}.` + (n != null && Math.abs(n) < 100 ? ` To get back from a fall of ${Math.abs(n).toFixed(1)}% needs a gain of ${((1 / (1 - Math.abs(n) / 100) - 1) * 100).toFixed(1)}%. Ask yourself whether you would have kept trading through it.` : ""), link: MANUAL.backtest },
    "sharpe": { t: (v, n) => `Return above the risk-free rate (Settings) for each unit of ups and downs, per year.` + (n == null ? "" : n < 0 ? ` ${v} is below 0: a safe deposit did better.` : n < 1 ? ` ${v}: some return, but a lot of swing for it.` : n < 2 ? ` ${v}: a good return for the swing.` : ` ${v} is unusually high: check for too few trades or settings fitted to this period.`) + " Sortino counts only the falls.", link: MANUAL.backtest },
    "calmar": { t: (v, n) => "Yearly return (CAGR) ÷ the worst fall from a peak." + (n == null ? " Not shown when the worst fall is 0.5% or less." : n < 0 ? ` ${v} is below 0: it lost money.` : n < 1 ? ` ${v}: the worst fall was bigger than a year's return.` : n < 3 ? ` ${v}: a year's return was ${v} times the worst fall.` : ` ${v} is unusually high: often a period with no bad stretch in it.`) + " It counts only the worst fall that happened in this period; a bigger one may still come. Read it with Sharpe: option selling can show a high Sharpe until its first big loss.", link: MANUAL.backtest },
    "win rate": { t: (v) => `${v} of trades made money. On its own it says little: winning 40% of trades pays if the average win is well above the average loss, and winning 80% loses money if one loss wipes out many wins. Read it with Profit factor and the average win and loss.`, link: MANUAL.results },
    "profit factor": { t: (v, n) => (n == null ? "Money won ÷ money lost." : `₹${n.toFixed(2)} won for every ₹1 lost.`) + " Under 1 loses money. About 1.5 or more after charges is healthy; very high values from a few trades are usually luck.", link: MANUAL.backtest },
    "final value": { t: (v) => `What the capital grew (or shrank) to: ${v}, after every charge.`, link: MANUAL.backtest },
    "charges paid": { t: (v) => `Brokerage, STT, stamp duty, exchange fees, SEBI fee, GST and DP charges: ${v}. They are certain, the profit is not. Many small trades make this large.`, link: MANUAL.backtest },
    "re-entries": { t: () => "Buys made again after a stoploss closed the trade, as your exit rules allow.", link: "/manual#exit-rules-stoploss-target-trailing-re-entry" },
    "trades": { t: (v, n) => `Closed trades counted: ${v}.` + (n != null && n < 30 ? " Under about 30 the averages can be luck: a few big trades decide them." : " Enough to read the averages, if they cover rising and falling markets."), link: MANUAL.results },
    "average win": { t: (v) => `The average profit of a winning trade: ${v}. Compare it with the average loss: the bigger the gap, the lower the win rate you need.`, link: MANUAL.results },
    "average loss": { t: (v) => `The average loss of a losing trade: ${v}. A stoploss that you keep holds this steady; a stoploss you move makes it grow.`, link: MANUAL.results },
    "expectancy": { t: (v, n) => `The average result of one trade: ${v}.` + (n != null ? ` Over 100 such trades that is about ${signedInr(n * 100)}.` : "") + " It is the number that decides whether a way of trading pays: win rate × average win minus loss rate × average loss.", link: MANUAL.results },
    "expectancy in r": { t: (v, n) => `The average result in units of the risk you planned (R: entry to stoploss).` + (n != null ? ` ${v} means each ₹1,000 risked came back as about ${signedInr(n * 1000)} on average.` : "") + " It compares trades of different sizes fairly.", link: MANUAL.results },
    "worst losing streak": { t: (v) => `The most losses in a row: ${v}. Even with half your trades winning, a run of 6 or 7 losses somewhere in 100 trades is normal. Size each trade so that such a run does not stop you.`, link: MANUAL.risk },
    "largest fall": { t: (v) => `The biggest drop from a high point of your booked profit/loss: ${v}. It is what you have to sit through.`, link: MANUAL.pnl },
    "total profit/loss": { t: () => "Booked profit/loss from closed trades plus the open profit/loss of what you still hold, at current prices.", link: MANUAL.pnl },
    "booked (closed trades)": { t: () => "Profit/loss of trades bought and sold, after all charges. This is money made or lost.", link: MANUAL.pnl },
    "still holding": { t: () => "Profit/loss of positions not closed yet, at the current price. It changes until you sell.", link: MANUAL.pnl },
    "today": { t: () => "Booked today plus the change today in positions opened today. The daily loss limit in Settings watches this number.", link: MANUAL.pnl },
    "best day": { t: (v) => `The best single day of booked profit/loss: ${v}.`, link: MANUAL.pnl },
    "worst day": { t: (v) => `The worst single day of booked profit/loss: ${v}. If one day can undo many good ones, trades are too big.`, link: MANUAL.pnl },
    "daily loss limit": { t: () => "When today's loss on an account reaches this, the kill switch turns on and intraday algos close their positions. Set it in Settings.", link: "/manual#daily-loss-limit" },
  };

  const pop = h("div", { class: "xp-pop", id: "xp-pop", popover: "auto", role: "dialog" });
  document.body.append(pop);
  function showExplainer(button, entry, label, value) {
    pop.replaceChildren(h("strong", { text: label }), h("div", { text: entry.t(value, tileNumber(value)) }),
      entry.link ? h("a", { href: entry.link, target: "_blank", rel: "noopener", text: "Learn more in the manual" }) : null);
    const r = button.getBoundingClientRect();
    Object.assign(pop.style, { position: "fixed", margin: "0", inset: "auto", left: Math.max(16, Math.min(r.left, window.innerWidth - 436)) + "px", top: Math.min(r.bottom + 6, window.innerHeight - 200) + "px" });
    if (pop.showPopover) { try { pop.showPopover(); } catch (err) { /* already open */ } } else pop.hidden = false;
  }
  function addExplainers() {
    $$(".tile:not([data-xp])").forEach((tile) => {
      tile.dataset.xp = "1";
      const k = $(".k", tile);
      if (!k) return;
      const label = k.textContent.trim(), entry = EXPLAIN[label.toLowerCase()];
      if (!entry) return;
      k.append(h("button", { type: "button", class: "xp", text: "?", "aria-label": "What " + label + " means",
        onclick: (event) => { event.stopPropagation(); showExplainer(event.currentTarget, entry, label, ($(".v", tile) || {}).textContent || ""); } }));
    });
  }
  let xpQueued = false;
  new MutationObserver(() => { if (!xpQueued) { xpQueued = true; requestAnimationFrame(() => { xpQueued = false; addExplainers(); }); } })
    .observe(document.body, { childList: true, subtree: true });

  // -- Monte Carlo: the same closed trades drawn again (desk/montecarlo.py) ------------------------------------------

  const MC_HINT = "Monte Carlo: the closed trades are drawn again at random, with repeats, keeping each trade's rupee result. "
    + "Random order draws them one by one. Losing runs kept draws runs of trades that came together, so a bad week stays a bad week (option selling and buying both lose in clusters). "
    + "It shows how much of the result is the order the trades came in. It never makes a loss bigger than the worst trade in the test, so it cannot show a crash this period did not have.";
  const fall = (v) => Math.abs(v).toFixed(1) + "%";

  function mcItems(mc, withSafe) {
    const item = (cls, text) => h("li", { class: cls, text });
    const st = mc.streaks || {}, out = [];
    out.push(item(mc.loss_chance_pct >= 20 ? "warn" : "",
      `Monte Carlo, the same ${inr.format(mc.trades)} trades in ${inr.format(mc.runs)} random orders: the worst fall was ${fall(mc.drawdown_pct.median)} in a typical run and ${fall(mc.drawdown_pct.bad)} or deeper in 1 run in 20 (this test: ${fall(mc.actual.drawdown_pct)}). `
      + `The final value ranged from ${rupees(mc.final.low)} to ${rupees(mc.final.high)} (9 runs in 10). ${mc.loss_chance_pct}% of runs lost money` + (withSafe ? `; ${mc.below_safe_pct}% ended below the safe rate.` : ".")));
    if (st.drawdown_pct) {
      const clustered = Math.abs(st.drawdown_pct.bad) > Math.abs(mc.drawdown_pct.bad) * 1.2;
      out.push(item(clustered || st.loss_chance_pct >= 20 ? "warn" : "",
        `With losing runs kept together (${mc.block} trades at a time): worst fall ${fall(st.drawdown_pct.median)} typical, ${fall(st.drawdown_pct.bad)} in 1 run in 20 (${rupees(Math.abs(st.drawdown_rs.bad))}); ${st.loss_chance_pct}% of runs lost money.`
        + (clustered ? " Losses in this test come in clusters: plan for this deeper fall, not the random-order one." : "")));
    }
    const worst = st.drawdown_pct ? st : mc;
    out.push(item("", `Longest run of losing trades: ${mc.actual.losing_streak} in this test, ${worst.losing_streak.median} in a typical run and ${worst.losing_streak.bad} or more in 1 run in 20. Size each trade so that many losses in a row do not stop you.`));
    const risky = worst.fall_half_pct >= 5 || worst.wiped_pct > 0;
    out.push(item(risky ? "warn" : "ok", `Chance of falling a quarter from a peak: ${worst.fall_quarter_pct}%; half: ${worst.fall_half_pct}%`
      + (worst.wiped_pct > 0 ? `; ${worst.wiped_pct}% of runs lost all the money.` : ".")
      + (risky ? " Trade fewer lots or keep more money aside." : "")));
    return out;
  }

  function mcFan(mc) {
    const f = mc.fan;
    if (!f || f.trade.length < 2) return null;
    const NS = "http://www.w3.org/2000/svg", W = 1000, H = 260, pad = { l: 70, r: 16, t: 10, b: 26 };
    const el = (tag, attrs) => { const e = document.createElementNS(NS, tag); for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v); return e; };
    const all = [...f.p5, ...f.p95, ...f.actual];
    let lo = Math.min(...all), hi = Math.max(...all);
    const span = hi - lo || Math.abs(hi) * 0.1 || 1; lo -= span * 0.05; hi += span * 0.05;
    const last = f.trade[f.trade.length - 1];
    const x = (t) => pad.l + (t / last) * (W - pad.l - pad.r), y = (v) => pad.t + (1 - (v - lo) / (hi - lo)) * (H - pad.t - pad.b);
    const line = (vals) => vals.map((v, i) => `${i ? "L" : "M"}${x(f.trade[i]).toFixed(1)},${y(v).toFixed(1)}`).join("");
    const band = (a, b) => line(a) + b.slice().reverse().map((v, i) => `L${x(f.trade[b.length - 1 - i]).toFixed(1)},${y(v).toFixed(1)}`).join("") + "Z";
    const compact = (v) => { const a = Math.abs(v), s = v < 0 ? "-" : ""; return s + "₹" + (a >= 1e7 ? (a / 1e7).toFixed(2) + " Cr" : a >= 1e5 ? (a / 1e5).toFixed(2) + " L" : inr.format(a)); };
    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, class: "mc-fan", role: "img",
      "aria-label": `Range of ${mc.runs} Monte Carlo paths over ${last} trades: 9 in 10 ended between ${rupees(mc.final.low)} and ${rupees(mc.final.high)}` });
    for (let i = 0; i <= 4; i++) {
      const v = lo + ((hi - lo) * i) / 4;
      svg.append(el("line", { class: "grid", x1: pad.l, x2: W - pad.r, y1: y(v), y2: y(v) }));
      const t = el("text", { x: pad.l - 8, y: y(v) + 4, "text-anchor": "end" }); t.textContent = compact(v); svg.append(t);
    }
    [0, Math.round(last / 2), last].forEach((t, i) => { const lbl = el("text", { x: x(t), y: H - 6, "text-anchor": ["start", "middle", "end"][i] }); lbl.textContent = i ? `trade ${t}` : "start"; svg.append(lbl); });
    svg.append(el("path", { d: band(f.p95, f.p5), fill: "var(--s1)", "fill-opacity": 0.12, stroke: "none" }),
      el("path", { d: band(f.p75, f.p25), fill: "var(--s1)", "fill-opacity": 0.22, stroke: "none" }),
      el("path", { d: line(f.p50), fill: "none", stroke: "var(--s1)", "stroke-width": 1.5, "stroke-dasharray": "5 4" }),
      el("path", { d: line(f.actual), fill: "none", stroke: "var(--s2)", "stroke-width": 2 }));
    const key = (color, text, op) => h("span", { class: "mc-key" }, h("i", { style: `background:${color};opacity:${op}` }), text);
    return h("figure", { class: "mc-box" }, h("figcaption", { text: `Range of ${inr.format(mc.runs)} random orders of the same trades` }), svg,
      h("div", { class: "mc-legend" }, key("var(--s2)", "This test", 1), key("var(--s1)", "Typical run", 1), key("var(--s1)", "Half the runs", 0.45), key("var(--s1)", "9 runs in 10", 0.2)));
  }

  // -- backtest: can you trust it? -------------------------------------------------------------

  const hasTrades = (r) => (r.trades || []).length > 0;

  function renderChecks(r) {
    const box = $("#bt-checks"), c = r.metrics && r.metrics.checks;
    box.hidden = !c;
    if (!c) return;
    const item = (cls, text) => h("li", { class: cls, text });
    const capital = r.params && r.params.capital, final = r.metrics.final_value;
    const items = [];
    const src = r.data_source, ex = r.metrics.exits;
    if (src && (src.short || src.kite_error)) items.push(item("warn", src.note));
    if (ex && (ex.stop_unused || ex.target_unused) && hasTrades(r)) {
      const u = ex.unit === "pct" ? "%" : " points", fall = ex.deepest_fall_pct, rise = ex.highest_rise_pct;
      const parts = [];
      if (ex.stop_unused) parts.push(`No trade fell ${ex.stop_loss}${u} below its entry (the deepest fall was ${Math.abs(fall).toFixed(2)}%), so the stoploss never sold anything`);
      if (ex.target_unused) parts.push(`no trade rose ${ex.target}${u} above its entry (the highest rise was ${rise.toFixed(2)}%), so the target never sold anything`);
      items.push(item("warn", parts.join("; ").replace(/^n/, "N") + ". The results are the same as with no stoploss or target. Try smaller values, or a longer period."));
    }
    items.push(
      c.few_trades
        ? item("warn", `Only ${c.trades} closed trade${c.trades === 1 ? "" : "s"}. Under ${c.min_trades}, the result can be luck: test a longer period or other stocks before trusting it.`)
        : item("ok", `${c.trades} closed trades: enough to read the averages, if the period has both rising and falling markets.`),
      ...(c.short_period ? [item("warn", `The test covers only ${c.months} month${c.months === 1 ? "" : "s"}. CAGR and Calmar stretch that to a full year, and the worst fall may not have happened yet: use at least a year, better one with a sharp fall in it.`)] : []),
      c.beats_safe
        ? item("ok", `Beat a safe ${c.safe_rate_pct}% a year (the risk-free rate in Settings). ${rupees(capital)} at that rate would be ${rupees(c.safe_final)}; this ended at ${rupees(final)}.`)
        : item("warn", `Did not beat a safe ${c.safe_rate_pct}% a year (the risk-free rate in Settings). ${rupees(capital)} at that rate would be ${rupees(c.safe_final)}; this ended at ${rupees(final)}. The risk bought nothing.`));
    if (c.monte_carlo) items.push(...mcItems(c.monte_carlo, true));
    const rnd = c.random_entries;
    if (rnd) {
      items.push(item(rnd.beat_pct >= 90 ? "ok" : "warn", rnd.beat_pct >= 90
        ? `Beat ${rnd.beat_pct}% of ${inr.format(rnd.runs)} sets of random entries held as long, on the same side (average trade ${pct(rnd.own_avg_pct)} against ${pct(rnd.random_avg_pct)}, before charges). The entries look like they carry an edge.`
        : `Beat only ${rnd.beat_pct}% of ${inr.format(rnd.runs)} sets of random entries held as long, on the same side (average trade ${pct(rnd.own_avg_pct)} against ${pct(rnd.random_avg_pct)}, before charges). Under 90%, the entries may be no better than chance.`));
    }
    const half = c.halves;
    if (half) {
      items.push(item(half.uneven ? "warn" : "ok", `Trades before ${half.split}: ${rupees(half.first)}; from then on: ${rupees(half.second)}.`
        + (half.uneven ? " One half made money and the other lost: the result leans on one stretch of the market." : " Both halves point the same way.")));
    }
    const set = c.settings;
    if (set && set.count) {
      items.push(item(set.few ? "warn" : "ok", `${set.count} rules and numbers in this strategy, ${set.trades} closed trades.`
        + (set.few ? " Fewer than 10 trades for each of them: the rules may simply fit this period. Test other periods and symbols, and keep the rules few." : "")));
    }
    items.push(item("", "Survivorship: a list of stocks chosen today leaves out companies that dropped out of the index or were delisted, so a test on today's index members looks better than trading through those years would have been."));
    box.replaceChildren(h("h3", { text: "Can you trust this result?" }), h("ul", { class: "checklist" }, items),
      c.monte_carlo ? mcFan(c.monte_carlo) : null, h("p", { class: "hint", text: MC_HINT }));
  }

  // -- index strip along the top of every page ----------------------------------------------------------------

  const tk = { ids: "", timer: null, busy: false, items: {}, live: {}, keys: "", unsubscribe: null };
  const tkNum = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const TK_LABEL = { live: "Live", stale: "Delayed", closed: "Market closed", offline: "Offline · connect your broker" };
  const tkTitle = (st, broker) => ({
    live: `Live index values from ${broker}.`,
    stale: `${broker} has not answered for a while. These values may be old.`,
    closed: "The market is closed. These are the last values.",
    offline: "Your broker is not connected. These are the last daily closes. Connect it on the Trade page for live values.",
  })[st] || "";
  function tkSetHeight() {
    const bar = $("#ticker");
    document.body.style.setProperty("--tk-h", bar.hidden ? "0px" : bar.offsetHeight + "px");
  }
  function tkOpen(item) {
    if (!item.chart || !state.app.settings.charts_enabled) return;
    setChartView("live"); selectTab("charts");
    chartView("live").then((mod) => mod.openSymbol(item.chart)).catch(() => { /* shown in the chart's place */ });
  }
  function tkItem(item) {
    const el = h("button", { type: "button", class: "tk-item", "data-id": item.id }, h("b", { text: item.label }), h("span", { class: "v" }), h("span", { class: "c" }));
    el.addEventListener("click", () => tkOpen(item));
    return el;
  }
  function tkFill(el, item) {
    const known = item.change != null, up = known && item.change >= 0;
    el.classList.toggle("up", known && up); el.classList.toggle("down", known && !up);
    el.classList.toggle("old", !item.kite);
    el.querySelector(".v").textContent = item.value == null ? "–" : tkNum.format(item.value);
    el.querySelector(".c").textContent = known ? `${up ? "▲" : "▼"} ${tkNum.format(Math.abs(item.change))} (${Math.abs(item.change_pct).toFixed(2)}%)` : "";
    el.title = `${item.label}: open its chart`;
  }
  function tkRender(d) {
    const bar = $("#ticker"), run = $("#tk-run");
    const show = d.state !== "hidden" && d.items.length > 0;
    bar.hidden = !show; document.body.classList.toggle("has-ticker", show);
    if (!show) { tk.ids = ""; tkSetHeight(); return; }
    bar.dataset.state = d.state;
    $("#tk-label").textContent = TK_LABEL[d.state] + (d.state === "stale" && d.as_of ? " · " + d.as_of : "");
    $("#tk-state").title = tkTitle(d.state, d.broker || "your broker");
    const ids = d.items.map((i) => i.id).join(",");
    if (ids !== tk.ids) {           // a new list: build it twice so the scroll loops without a gap
      tk.ids = ids;
      run.replaceChildren(...d.items.map(tkItem), ...d.items.map((i) => { const el = tkItem(i); el.tabIndex = -1; el.setAttribute("aria-hidden", "true"); el.classList.add("copy"); return el; }));
    }
    const byId = Object.fromEntries(d.items.map((i) => [i.id, tkLive(i)]));
    tk.items = byId;
    $$(".tk-item", run).forEach((el) => tkFill(el, byId[el.dataset.id]));
    tkFollow(d.items);
    // When everything fits there is nothing to scroll. Otherwise it moves about 45 pixels a second.
    $$(".tk-item.copy", run).forEach((el) => { el.hidden = false; });
    const half = run.scrollWidth / 2, still = half <= $(".tk-track", bar).clientWidth;
    run.classList.toggle("still", still);
    $$(".tk-item.copy", run).forEach((el) => { el.hidden = still; });
    run.style.setProperty("--tk-dur", Math.max(20, Math.round(half / 45)) + "s");
    tkSetHeight();
  }
  // Kite's live stream, when the desk has one: each index moves the moment Kite sends a tick. The strip's own
  // request every 15 s stays as the fallback and never overwrites a fresher streamed value.
  function tkLive(item) {
    const got = item.key && tk.live[item.key];
    if (!got || Date.now() - got.seen > 20000) return item;
    const change = got.change != null ? got.change : item.change, changePct = got.change_pct != null ? got.change_pct : item.change_pct;
    return { ...item, value: got.ltp, change, change_pct: changePct, kite: true };
  }
  function tkFollow(items) {
    const keys = [...new Set(items.map((i) => i.key).filter(Boolean))].sort().join("|");
    if (keys === tk.keys) return;
    tk.keys = keys;
    if (tk.unsubscribe) { tk.unsubscribe(); tk.unsubscribe = null; }
    if (!keys) return;
    import("/static/livefeed.js").then((feed) => {
      if (tk.keys !== keys) return;
      tk.unsubscribe = feed.subscribe(keys.split("|"), (tick, key) => {
        tk.live[key] = { ...tick, seen: Date.now() };
        Object.values(tk.items).filter((i) => i.key === key).forEach((i) => {
          const fresh = tkLive(i);
          tk.items[i.id] = fresh;
          $$(`.tk-item[data-id="${CSS.escape(i.id)}"]`, $("#tk-run")).forEach((el) => tkFill(el, fresh));
        });
        const bar = $("#ticker");
        if (bar.dataset.state !== "live") { bar.dataset.state = "live"; $("#tk-label").textContent = TK_LABEL.live; }
      });
    }).catch(() => { /* the strip keeps polling */ });
  }
  async function tkLoad() {
    clearTimeout(tk.timer);
    let every = 60;
    if (!document.hidden && !tk.busy) {
      tk.busy = true;
      try { const d = await api("/ticker"); tkRender(d); every = d.every || 60; }
      catch { /* the strip keeps its last values and tries again */ }
      tk.busy = false;
    }
    tk.timer = setTimeout(tkLoad, every * 1000);
  }
  function startTicker() {
    tkLoad();
    document.addEventListener("visibilitychange", () => { if (!document.hidden) tkLoad(); });
    let wait = null;
    window.addEventListener("resize", () => { clearTimeout(wait); wait = setTimeout(() => { if (tk.ids) { tk.ids = ""; tkLoad(); } }, 300); });
  }
  async function fillTickerPicker() {
    const box = $("#tk-pick");
    try {
      const d = await api("/ticker/choices");
      const chosen = new Set(d.chosen), groups = {};
      d.choices.forEach((c) => { (groups[c.group] = groups[c.group] || []).push(c); });
      box.dataset.order = d.chosen.join(",");
      box.replaceChildren(...Object.entries(groups).flatMap(([group, list]) => [h("h4", { text: group }),
        ...list.map((c) => h("label", { class: "check" }, h("input", { type: "checkbox", value: c.id, checked: chosen.has(c.id) }), " " + c.label))]));
    } catch (err) { box.replaceChildren(h("div", { class: "error", text: err.message })); }
  }
  function chosenTickerIndices() {
    const box = $("#tk-pick");
    if (!$("input", box)) return null;                 // the list did not load: leave the setting as it is
    const ticked = $$("input:checked", box).map((b) => b.value);
    const before = (box.dataset.order || "").split(",").filter((id) => ticked.includes(id));
    return [...before, ...ticked.filter((id) => !before.includes(id))];      // newly ticked go at the end
  }

  // -- risk disclaimer: shown until this version is accepted ------------------------

  function askDisclaimer(info) {
    const dlg = $("#disclaimer-dialog"), tick = $("#dis-tick"), ok = $("#dis-ok"), err = $("#dis-error");
    $("#dis-title").textContent = info.title;
    $("#dis-points").replaceChildren(...info.points.map((p) => h("li", {}, [h("b", { text: p.head }), " " + p.body])));
    $("#dis-agree-text").textContent = info.agree;
    $("#dis-version").textContent = `Disclaimer version ${info.version} · ${info.dated}. Shown again only if this text changes.`;
    tick.checked = false; ok.disabled = true; err.hidden = true;
    tick.onchange = () => { ok.disabled = !tick.checked; };
    dlg.addEventListener("cancel", (e) => e.preventDefault());       // Esc must not skip it
    $("#dis-exit").onclick = async () => {
      if (state.app.hosted) { try { await api("/logout", { method: "POST" }); } catch { /* already out */ } window.location.replace("/login"); return; }
      window.close();
      err.textContent = "You can close TradeSetu now. It opens only after you agree."; err.hidden = false;
    };
    return new Promise((done) => {
      ok.onclick = async () => {
        ok.disabled = true;
        try { state.app.disclaimer = await api("/disclaimer/accept", { method: "POST", body: { version: info.version } }); dlg.close(); done(); }
        catch (e) { err.textContent = e.message; err.hidden = false; ok.disabled = !tick.checked; }
      };
      dlg.showModal();
    });
  }

  // -- start -------------------------------------------------------------------

  (async () => {
    try { await loadState(); }
    catch (err) { $("#banner").textContent = err.message; $("#banner").hidden = false; return; }
    if (state.app.disclaimer && !state.app.disclaimer.accepted) await askDisclaimer(state.app.disclaimer);
    const today = state.app.today, back = new Date(today); back.setFullYear(back.getFullYear() - 3);
    const iso = (d) => d.toISOString().slice(0, 10);
    $("#form-analyze").date.value = today; $("#form-analyze").date.max = today;
    const bt = $("#form-bt");
    $("#bt-from").value = iso(back); $("#bt-to").value = today; $("#bt-to").max = today; $("#bt-capital").value = state.app.settings.paper_capital;
    btStrategyOptions(); intervalOptions(bt.interval);
    bt.strategy.value = "supertrend";
    $("#bt-rules").replaceWith(Object.assign(rulesEditor(), { id: "bt-rules", hidden: true }));
    $("#bt-exits").replaceWith(Object.assign(exitRulesBox(), { id: "bt-exits" }));
    mountSteps("bt-steps", "stock", $("#form-bt"));
    mountAdds("bt-adds", "stock", $("#form-bt"), "bt-steps");
    ["trade_start", "trade_end", "square_off"].forEach((k) => { bt[k].value = state.app.settings[k]; });
    bt.strategy.addEventListener("change", renderStrategyParams); renderStrategyParams();
    bt.interval.addEventListener("change", () => {       // intraday history is short: start where the data starts
      const kite = state.app.kite.connected;      // Kite keeps years of intraday candles; the free feed, days
      const days = (kite ? { "1d": 365 * 3, "1h": 365 * 2, "30m": 365, "15m": 365, "5m": 180, "4m": 60, "3m": 90, "2m": 60, "1m": 30 }
        : { "1d": 365 * 3, "1h": 365, "30m": 55, "15m": 55, "5m": 55, "4m": 6, "3m": 6, "2m": 55, "1m": 6 })[bt.interval.value];
      const from = new Date(today); from.setDate(from.getDate() - days); $("#bt-from").value = iso(from); syncSharedDates();
      syncStockForm();
    });
    bt.trade_type.addEventListener("change", () => { bt.trade_type.dataset.chosen = bt.trade_type.value; syncStockForm(); });
    syncStockForm();
    const bta = $("#form-bta"), month = new Date(today); month.setDate(month.getDate() - 60);
    bta.start.value = iso(month); bta.end.value = today; bta.end.max = today;
    $("#form-order").product.value = state.app.settings.product;
    $("#form-order").risk_pct.value = state.app.settings.risk_per_trade_pct;
    fillSettings(); setMode("paper"); startSectors(); startCharts(); startSecurity(); startYourData(); startOptimiser(); startPairs(); startSignalTest(); startPriceAlerts(); startAiScan(); startOptionsBacktest(); startPrevdayBacktest(); startEmaRetestBacktest(); startFuturesBacktest(); startStructures(); startPortfolios(); startScreens(); startOptionChain(); startMarginCalc(); startAlgos(); startFnoAlgos(); startDeltaAlgos(); startDeltaBacktest(); startCryptoOptions(); startBuilder(); startScanner(); startGtt(); startMarketTools(); renderTheme(); startTicker(); state.ready = true; applyFeatures();
    syncSharedDates(); showBacktestPane($("#bt-what").value);
    if (state.app.hosted) { $("#logout").hidden = false; $("#logout-2").hidden = false; $("#logout").title = "Signed in as " + state.app.user; }
    const wanted = location.hash.slice(1);        // an app shortcut or a reload opens the same section
    if (wanted && $(`.tabs button[data-tab="${wanted}"]`) && !$(`.tabs button[data-tab="${wanted}"]`).hidden) selectTab(wanted);
    else if (tabOff("markets")) selectTab(firstPage());
    if (state.app.llm_problem) showError("#analyze-error", new Error(state.app.llm_problem));
    setInterval(() => loadState().catch(() => {}), 30000);
  })();
})();
