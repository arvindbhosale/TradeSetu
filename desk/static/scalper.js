// @ts-check
// Pro Scalper: trade index and stock options, futures and shares from the underlying's chart. The desk does the
// work (orders at the best bid/ask, stoploss/target watching, index triggers, the exchange safety stoploss, the
// risk limits: desk/scalper.py); this screen shows it and sends what you press. Prices come from Kite's live
// stream (../livefeed.js) and, without it, from the desk every few seconds.

import { mergeTrade } from "/static/chartdesk/feeds.js";
import { currentStatus, onStatus, subscribe } from "/static/livefeed.js";
import { estimator, istMinutes, mark, strikeAt } from "/static/premium.js";

const LWC = /** @type {any} */ (window).LightweightCharts;
const TOKEN = /** @type {HTMLMetaElement|null} */ (document.querySelector('meta[name="desk-token"]'))?.content || "";
const IST = 19800;
const nf2 = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const nf0 = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
const f2 = (v) => (v == null || Number.isNaN(v) ? "–" : nf2.format(v));
const rs = (v, dp = 0) => (v == null ? "–" : (v < 0 ? "−" : "") + "₹" + (dp ? nf2 : nf0).format(Math.abs(v)));
const signed = (v) => (v == null ? "–" : (v > 0 ? "+" : v < 0 ? "−" : "") + "₹" + nf0.format(Math.abs(v)));
const lakh = (v) => (v == null ? "–" : v >= 1e5 ? (v / 1e5).toFixed(1) + " L" : nf0.format(v));
const TFS = [["1m", "1m"], ["5m", "5m"], ["15m", "15m"]];
const DEFAULT_KEYS = {
  buy_ce: "Shift+ArrowUp", buy_pe: "Shift+ArrowDown", sell_ce: "Alt+Shift+ArrowUp", sell_pe: "Alt+Shift+ArrowDown",
  ce_down: "[", ce_up: "]", pe_down: ";", pe_up: "'", lots_up: "+", lots_down: "-", reverse: "r", exit_all: "x x",
  cancel: "Escape",
};
const KEY_LABEL = { buy_ce: "Buy CE", buy_pe: "Buy PE", sell_ce: "Sell CE", sell_pe: "Sell PE", ce_down: "CE strike down",
  ce_up: "CE strike up", pe_down: "PE strike down", pe_up: "PE strike up", lots_up: "More lots", lots_down: "Fewer lots",
  reverse: "Exit & flip the last trade", exit_all: "Exit all", cancel: "Cancel waiting orders" };
const FLIP_TEXT = "Closes the trade and at once opens the same size the other way. A CE becomes a PE and a PE " +
  "becomes a CE (bought stays bought, sold stays sold); a future or share you bought is sold, and one you sold is bought. " +
  "Your limits are checked first: if the new trade would be refused, nothing is done and the trade stays open.";
const FLIP_HINT = "Exit & flip: " + FLIP_TEXT.charAt(0).toLowerCase() + FLIP_TEXT.slice(1);
const UNIT_LABEL = { points: "Index points", premium: "Premium points", price: "Premium price", rupees: "₹" };

// -- small helpers ---------------------------------------------------------------------------------------------

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c != null && c !== false) el.append(c.nodeType ? c : document.createTextNode(String(c)));
  return el;
}
const $ = (sel, root = document) => /** @type {HTMLElement} */ (root.querySelector(sel));
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

async function api(path, { method = "GET", body } = /** @type {any} */ ({})) {
  let response;
  try {
    response = await (/** @type {any} */ (window).deskFetch || fetch)("/api" + path, { method, headers: { "X-Desk-Token": TOKEN, ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined });
  } catch (err) { throw /** @type {any} */ (window).deskFetch ? err : new Error("The desk is not answering."); }
  let payload = null;
  try { payload = await response.json(); } catch (err) { /* empty */ }
  if (!response.ok) {
    const list = payload && Array.isArray(payload.errors) ? payload.errors.join(" ") : "";
    throw new Error(list || (payload && (payload.error || payload.detail)) || `Request failed (${response.status})`);
  }
  return payload;
}

function store(key, value) { try { localStorage.setItem("ps:" + key, JSON.stringify(value)); } catch (err) { /* private window */ } }
function recall(key, fallback) {
  try { const v = localStorage.getItem("ps:" + key); return v == null ? fallback : JSON.parse(v); } catch (err) { return fallback; }
}

// -- state ------------------------------------------------------------------------------------------------------

const S = {
  host: /** @type {HTMLElement|null} */ (null), shown: false,
  mode: "paper", under: recall("under", "NIFTY"), expiry: "",
  unit: recall("unit", "points"), stop: recall("stop", "20"), target: recall("target", "40"),
  tf: recall("tf", "1m"), chartOn: "spot",
  legs: { ce: { follow: true, otm: 0, strike: null, lots: 1 }, pe: { follow: true, otm: 0, strike: null, lots: 1 } },
  futLots: 1, stockQty: 1, active: "ce",
  underlyings: /** @type {any} */ (null), chain: /** @type {any} */ (null), view: /** @type {any} */ (null),
  quotes: /** @type {Record<string, any>} */ ({}), spot: /** @type {number|null} */ (null),
  stream: currentStatus(), unsubs: /** @type {(() => void)[]} */ ([]), subKeys: "",
  chart: /** @type {any} */ (null), series: /** @type {any} */ (null), bars: /** @type {any[]} */ ([]), barInfo: /** @type {any} */ (null),
  lines: /** @type {any[]} */ ([]), drag: /** @type {any} */ (null), pickLevel: false,
  pdb: /** @type {any} */ (null), pdbSeen: "", pdbBusy: false,
  er: /** @type {any} */ (null), erSeen: "", erBusy: false, emaSeries: /** @type {any} */ (null),
  timers: /** @type {any[]} */ ([]), est: /** @type {any} */ (null), dirty: false, paintedAtm: /** @type {number|null} */ (null), lastX: 0, busy: false, chainAt: 0,
};

// -- building the screen -------------------------------------------------------------------------------------------

function build(host) {
  host.replaceChildren(h("div", { class: "ps" },
    h("div", { class: "ps-top" },
      h("div", { class: "ps-chips", id: "ps-unders" }),
      h("span", { class: "grow" }),
      h("span", { class: "lbl", text: "Strategy" }),
      h("div", { class: "seg small", id: "ps-strat" },
        h("button", { type: "button", "data-strat": "none", text: "None" }), h("button", { type: "button", "data-strat": "pdb", text: "Previous Day Breakout" }),
        h("button", { type: "button", "data-strat": "er", text: "EMA Retest" }), h("button", { type: "button", "data-strat": "rs", text: "My strategy" })),
      h("span", { class: "pill", id: "ps-stream", text: "Connecting…" }),
      h("span", { class: "pill ps-desk-only", id: "ps-clock" }),
      h("button", { type: "button", id: "ps-arm", class: "primary" }),
      h("button", { type: "button", id: "ps-settings-open", text: "Settings" })),
    h("div", { id: "ps-banner" }),
    h("div", { class: "ps-box ps-risk", id: "ps-risk" }),
    h("div", { class: "ps-grid" },
      h("section", { class: "ps-box ps-chart" },
        h("div", { class: "ps-chead" },
          h("span", { class: "sym", id: "ps-sym" }), h("span", { class: "px num", id: "ps-px" }), h("span", { class: "num", id: "ps-chg" }),
          h("span", { class: "grow" }),
          h("div", { class: "seg small", id: "ps-tf" }, ...TFS.map(([v, t]) => h("button", { type: "button", "data-tf": v, text: t }))),
          h("div", { class: "seg small", id: "ps-on" },
            h("button", { type: "button", "data-on": "spot", text: "Spot" }), h("button", { type: "button", "data-on": "future", text: "Future" }))),
        h("div", { class: "ps-chartbox", id: "ps-chart" }),
        h("div", { class: "ps-chartnote", id: "ps-chartnote" })),
      h("aside", { class: "ps-panel" },
        h("div", { class: "ps-box ps-pdb", id: "ps-pdb", hidden: true }),
        h("div", { class: "ps-box ps-pdb", id: "ps-er", hidden: true }),
        h("div", { class: "ps-box ps-pdb", id: "ps-rs", hidden: true }),
        h("div", { class: "ps-box" },
          h("div", { class: "row between" }, h("span", { class: "lbl", text: "Expiry" }), h("select", { id: "ps-expiry", "aria-label": "Expiry" })),
          leg("ce"), leg("pe"),
          h("div", { class: "ps-fut", id: "ps-fut" }),
          h("div", { class: "row between", style: "margin-top:10px" }, h("span", { class: "lbl", text: "Stoploss & target in" }),
            h("div", { class: "seg small", id: "ps-unit" }, ...Object.entries(UNIT_LABEL).map(([u, t]) => h("button", { type: "button", "data-unit": u, text: t })))),
          h("div", { class: "ps-slt" },
            h("label", {}, h("span", { id: "ps-stop-l" }), h("input", { type: "number", id: "ps-stop", min: "0", step: "any", inputmode: "decimal" })),
            h("label", {}, h("span", { id: "ps-target-l" }), h("input", { type: "number", id: "ps-target", min: "0", step: "any", inputmode: "decimal" }))),
          h("div", { class: "hint", id: "ps-safety", style: "margin:7px 0 0" }),
          h("div", { class: "ps-ticket num", id: "ps-ticket" })),
        h("div", { class: "ps-box" },
          h("div", { class: "row between", style: "margin-bottom:4px" }, h("span", { class: "lbl", text: "Option chain · click a price to pick it" }),
            h("span", { class: "muted", id: "ps-chain-note", style: "font-size:11px" })),
          h("div", { class: "ps-chainwrap" }, h("table", { class: "ps-chain num" },
            h("thead", {}, h("tr", {}, h("th", { text: "CE OI" }), h("th", { text: "CE" }), h("th", { style: "text-align:center", text: "Strike" }),
              h("th", { text: "PE" }), h("th", { text: "PE OI" }))),
            h("tbody", { id: "ps-chain" })))))),
    h("section", { class: "ps-box" },
      h("div", { class: "row between", style: "margin-bottom:4px" },
        h("span", { class: "lbl", id: "ps-pos-title" }),
        h("div", { class: "row" },
          h("button", { type: "button", id: "ps-cancel" }, "Cancel waiting orders", h("span", { class: "ps-key", text: "Esc" })),
          h("button", { type: "button", id: "ps-reverse", title: FLIP_HINT }, "Exit & flip", h("span", { class: "ps-key", text: "R" })),
          h("button", { type: "button", id: "ps-exitall", class: "ps-bigx" }, "Exit all", h("span", { class: "ps-key", text: "X X" })))),
      h("table", { class: "ps-table positions num" },
        h("thead", {}, h("tr", {}, ...["Contract", "Side", "Lots", "Avg", "Price", "Stoploss", "Target", "P&L after charges", ""].map((t) => h("th", { text: t })))),
        h("tbody", { id: "ps-positions" })),
      h("div", { class: "ps-cards", id: "ps-poscards" }),
      h("div", { id: "ps-working" }),
      h("div", { class: "ps-keys", id: "ps-keys" })),
    h("section", { class: "ps-box" },
      h("div", { class: "row between" }, h("span", { class: "lbl", text: "Buy or sell when the index reaches a level" }),
        h("span", { class: "muted", style: "font-size:11.5px", text: "The desk watches every tick and places the order once. Waiting levels end at the square-off time." })),
      h("div", { class: "ps-trig", style: "margin-top:8px" },
        h("label", {}, "What", h("select", { id: "ps-t-what" },
          ...[["ce:buy", "Buy CE"], ["pe:buy", "Buy PE"], ["ce:sell", "Sell CE"], ["pe:sell", "Sell PE"], ["fut:buy", "Buy future"], ["fut:sell", "Sell future"]]
            .map(([v, t]) => h("option", { value: v, text: t })))),
        h("label", {}, "When it crosses", h("input", { type: "number", id: "ps-t-level", step: "any", inputmode: "decimal" })),
        h("label", {}, h("span", {}, " "), h("button", { type: "button", id: "ps-t-pick", text: "Pick on chart" })),
        h("label", {}, "Strike", h("select", { id: "ps-t-strike" }, h("option", { value: "atm", text: "ATM then (as picked)" }), h("option", { value: "fixed", text: "The strike picked now" }))),
        h("label", {}, "Lots", h("input", { type: "number", id: "ps-t-lots", min: "1", step: "1", value: "1" })),
        h("label", {}, "Most I'll pay", h("input", { type: "number", id: "ps-t-cap", min: "0", step: "any", placeholder: "no limit" })),
        h("label", {}, "Confirm on", h("select", { id: "ps-t-confirm" }, h("option", { value: "", text: "As in Settings" }),
          h("option", { value: "touch", text: "First touch" }), h("option", { value: "close1m", text: "1-minute close" }))),
        h("label", {}, h("span", {}, " "), h("button", { type: "button", id: "ps-t-add", class: "primary", text: "Add" }))),
      h("div", { class: "hint num", id: "ps-t-est", style: "margin:6px 0 0" }),
      h("div", { class: "hint", id: "ps-t-note", style: "margin:6px 0 0" }),
      h("div", { id: "ps-triggers" })),
    h("section", { class: "ps-box" },
      h("div", { class: "row between" }, h("span", { class: "lbl", text: "Closed today" }), h("span", { class: "muted", id: "ps-stats", style: "font-size:12px" })),
      h("div", { id: "ps-closed" }))));
  wire();
}

function leg(kind) {
  const name = kind === "ce" ? "CALL (CE)" : "PUT (PE)", K = kind.toUpperCase();
  return h("div", { class: `ps-leg ${kind}`, id: `ps-leg-${kind}` },
    h("div", { class: "row between" }, h("h3", { text: name }),
      h("div", { class: "seg small", "data-follow": kind },
        h("button", { type: "button", "data-v": "1", text: "Follow ATM" }), h("button", { type: "button", "data-v": "0", text: "Fixed strike" }))),
    h("div", { class: "row between", style: "margin-top:7px" },
      h("div", { class: "ps-step strike" }, h("button", { type: "button", "data-strike": `${kind}:-1`, "aria-label": `${K} strike down`, text: "−" }),
        h("span", { class: "num", id: `ps-${kind}-strike` }), h("button", { type: "button", "data-strike": `${kind}:1`, "aria-label": `${K} strike up`, text: "+" })),
      h("div", { class: "ps-step" }, h("button", { type: "button", "data-lots": `${kind}:-1`, "aria-label": "Fewer lots", text: "−" }),
        h("span", { class: "num", id: `ps-${kind}-lots` }), h("button", { type: "button", "data-lots": `${kind}:1`, "aria-label": "More lots", text: "+" }))),
    h("div", { class: "ps-quote num", id: `ps-${kind}-quote` }),
    h("div", { class: "ps-act" },
      h("button", { type: "button", class: "ps-buy", "data-order": `${kind}:buy` }, `Buy ${K}`, h("span", { class: "ps-key", text: kind === "ce" ? "Shift ↑" : "Shift ↓" })),
      h("button", { type: "button", class: "ps-sell", "data-order": `${kind}:sell` }, `Sell ${K}`)));
}

function wire() {
  const host = /** @type {HTMLElement} */ (S.host);
  host.addEventListener("click", (e) => {
    const t = /** @type {HTMLElement} */ (e.target).closest("button,td[data-pick]");
    if (!t) return;
    const d = /** @type {HTMLElement} */ (t).dataset;
    if (d.strat) setStrategy(d.strat);
    else if (d.pdb) pdbAction(d.pdb);
    else if (d.er) erAction(d.er);
    else if (d.rs) rsAction(d.rs);
    else if (d.under) setUnder(d.under);
    else if (d.tf) { S.tf = d.tf; store("tf", S.tf); loadChart(); paintSegs(); }
    else if (d.on) { S.chartOn = d.on; loadChart(); paintSegs(); }
    else if (d.unit) { S.unit = d.unit; store("unit", S.unit); paintSegs(); paintInputs(); ticket(); }
    else if (d.v && t.parentElement && t.parentElement.dataset.follow) setFollow(t.parentElement.dataset.follow, d.v === "1");
    else if (d.strike) { const [k, n] = d.strike.split(":"); stepStrike(k, +n); }
    else if (d.lots) { const [k, n] = d.lots.split(":"); stepLots(k, +n); }
    else if (d.order) { const [k, a] = d.order.split(":"); place(k, a); }
    else if (d.pick) pickFromChain(d.pick, +(d.strike || 0));
    else if (d.exit) act(`/scalper/positions/${d.exit}/exit`, {}, "Exit sent.");
    else if (d.reverse) flip(d.reverse);
    else if (d.levels) editLevels(d.levels);
    else if (d.untrigger) act(`/scalper/triggers/${d.untrigger}`, null, "Trigger cancelled.", "DELETE");
  });
  $("#ps-arm", host).addEventListener("click", armClicked);
  $("#ps-settings-open", host).addEventListener("click", openSettings);
  $("#ps-exitall", host).addEventListener("click", () => exitAll());
  $("#ps-cancel", host).addEventListener("click", () => act("/scalper/cancel-orders", { mode: S.mode }, "Waiting orders cancelled."));
  $("#ps-reverse", host).addEventListener("click", () => reverseLast());
  $("#ps-expiry", host).addEventListener("change", (e) => { S.expiry = /** @type {HTMLSelectElement} */ (e.target).value; loadChain(); });
  const stop = /** @type {HTMLInputElement} */ ($("#ps-stop", host)), target = /** @type {HTMLInputElement} */ ($("#ps-target", host));
  stop.addEventListener("input", () => { S.stop = stop.value; store("stop", S.stop); ticket(); });
  target.addEventListener("input", () => { S.target = target.value; store("target", S.target); ticket(); });
  $("#ps-t-add", host).addEventListener("click", addTrigger);
  ["#ps-t-level", "#ps-t-what", "#ps-t-strike"].forEach((id) => $(id, host).addEventListener("input", paintTriggerEstimate));
  $("#ps-t-pick", host).addEventListener("click", () => { S.pickLevel = !S.pickLevel; paintPick(); });
  document.addEventListener("keydown", onKey, true);
}

// -- loading ----------------------------------------------------------------------------------------------------------

async function loadUnderlyings() {
  try { S.underlyings = await api("/scalper/underlyings"); } catch (err) { S.underlyings = { indices: [], stocks: [], error: err.message }; }
  const box = $("#ps-unders");
  const main = (S.underlyings.indices || []).filter((u) => u.main);
  const list = h("datalist", { id: "ps-stock-list" }, ...(S.underlyings.stocks || []).map((s) => h("option", { value: s.name })));
  const input = /** @type {HTMLInputElement} */ (h("input", { type: "text", list: "ps-stock-list", placeholder: "Stock or index…", "aria-label": "Stock or index" }));
  input.addEventListener("change", () => { const v = input.value.trim().toUpperCase(); if (v) { setUnder(v); input.value = ""; } });
  box.replaceChildren(...main.map((u) => h("button", { type: "button", "data-under": u.name, text: u.name })), input, list);
  if (!main.length && !(S.underlyings.stocks || []).length) {
    banner("warn", "No F&O contracts yet. Open F&O expiries and press Refresh with Kite logged in, then come back.");
  }
  paintSegs();
}

async function loadChain(recentre = false) {
  if (!S.under) return;
  try {
    const q = new URLSearchParams({ name: S.under, expiry: S.expiry || "", around: "10" });
    const chain = await api("/scalper/chain?" + q);
    const changed = !S.chain || S.chain.underlying !== chain.underlying || S.chain.spot_key !== chain.spot_key;
    S.chain = chain; S.expiry = chain.expiry; S.chainAt = Date.now();
    chain.rows.forEach((r) => ["ce", "pe"].forEach((k) => { if (r[k] && r[k].ltp && !S.quotes[r[k].key]) S.quotes[r[k].key] = { ...r[k] }; }));
    if (chain.future && chain.future.ltp && !S.quotes[chain.future.key]) S.quotes[chain.future.key] = { ...chain.future };
    if (chain.spot && (!S.spot || recentre)) S.spot = chain.spot;
    const sel = /** @type {HTMLSelectElement} */ ($("#ps-expiry"));
    sel.replaceChildren(...chain.expiries.map((e) => h("option", { value: e, text: expiryLabel(e), selected: e === chain.expiry })));
    if (changed) { loadChart(); }
    follow();
    banner();
  } catch (err) {
    S.chain = null;
    banner("bad", err.message);
  }
  paintAll();
}

function expiryLabel(date) {
  const d = new Date(date + "T00:00:00+05:30"), days = Math.round((d.getTime() - Date.now()) / 864e5);
  return d.toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" }) + (days >= 0 ? ` · ${days} day${days === 1 ? "" : "s"}` : "");
}

async function loadView() {
  if (S.busy) return;
  S.busy = true;
  try { S.view = await api("/scalper?mode=" + S.mode); } catch (err) { banner("bad", err.message); }
  S.busy = false;
  paintView();
  follow();
}

// -- the live prices -------------------------------------------------------------------------------------------------

function wantedKeys() {
  const keys = new Set();
  if (S.chain) {
    keys.add(S.chain.spot_key);
    if (S.chain.future) keys.add(S.chain.future.key);
    S.chain.rows.forEach((r) => ["ce", "pe"].forEach((k) => r[k] && keys.add(r[k].key)));
  }
  ((S.view && S.view.positions) || []).forEach((p) => { keys.add(p.key); keys.add(p.spot_key); });
  ((S.view && S.view.triggers) || []).filter((t) => t.state === "waiting").forEach((t) => keys.add(t.watch_key || t.spot_key));
  return [...keys].filter(Boolean).sort();
}

function follow() {
  if (!S.shown) return;
  const keys = wantedKeys(), sig = keys.join("|");
  if (sig === S.subKeys) return;
  S.subKeys = sig;
  S.unsubs.forEach((u) => u()); S.unsubs = [];
  if (keys.length) S.unsubs.push(subscribe(keys, onTick));
}

function onTick(tick, key) {
  S.quotes[key] = { ...(S.quotes[key] || {}), ...tick };
  if (S.chain && key === S.chain.spot_key) S.spot = tick.ltp;
  if (S.barInfo && key === chartKey() && tick.ltp > 0) {
    const time = Math.floor((tick.at || Date.now()) / 1000) + IST;
    const bar = mergeTrade(S.bars, time, tick.ltp, 0, S.barInfo.seconds, S.barInfo.anchor);
    if (bar && S.series) S.series.update(bar);
  }
  if (!S.dirty) { S.dirty = true; requestAnimationFrame(() => { S.dirty = false; paintLive(); }); }
}

/** Without the stream: the chain (with its prices) and the spot from the desk every few seconds. */
async function pollPrices() {
  if (!S.shown || !S.chain || S.stream.state === "live") return;
  if (Date.now() - S.chainAt > 4000) {
    try {
      const q = new URLSearchParams({ name: S.under, expiry: S.expiry || "", around: "10" });
      const chain = await api("/scalper/chain?" + q);
      if (chain.underlying !== S.chain.underlying) return;
      S.chain = chain; S.chainAt = Date.now();
      chain.rows.forEach((r) => ["ce", "pe"].forEach((k) => { if (r[k] && r[k].ltp) S.quotes[r[k].key] = { ...r[k] }; }));
      if (chain.future && chain.future.ltp) S.quotes[chain.future.key] = { ...chain.future };
      if (chain.spot) { S.spot = chain.spot; onTick({ ltp: chain.spot, at: Date.now() }, chain.spot_key); }
    } catch (err) { /* shown by the stream pill */ }
  }
  paintLive();
}

// -- the chart ----------------------------------------------------------------------------------------------------------

function chartKey() {
  if (!S.chain) return "";
  return S.chartOn === "future" && S.chain.future ? S.chain.future.key : S.chain.spot_key;
}

function makeChart() {
  const box = $("#ps-chart");
  if (S.chart || !LWC) return;
  S.chart = LWC.createChart(box, {
    autoSize: true,
    layout: { background: { color: css("--surface") }, textColor: css("--text2"), fontSize: 11 },
    grid: { vertLines: { color: css("--line") }, horzLines: { color: css("--line") } },
    rightPriceScale: { borderColor: css("--line") },
    timeScale: { borderColor: css("--line"), timeVisible: true, secondsVisible: false, rightOffset: 6 },
    crosshair: { mode: LWC.CrosshairMode.Normal },
  });
  S.series = S.chart.addCandlestickSeries({ upColor: css("--good"), downColor: css("--bad"), borderVisible: false,
    wickUpColor: css("--good"), wickDownColor: css("--bad") });
  S.emaSeries = S.chart.addLineSeries({ color: css("--s3") || "#7c5cff", lineWidth: 2, priceLineVisible: false, lastValueVisible: true,
    crosshairMarkerVisible: false, title: "EMA" });
  S.chart.subscribeClick((param) => {
    if (!S.pickLevel || !param.point) return;
    const price = S.series.coordinateToPrice(param.point.y);
    if (price) { /** @type {HTMLInputElement} */ ($("#ps-t-level")).value = String(Math.round(price * 20) / 20); }
    S.pickLevel = false; paintPick(); paintTriggerEstimate();
  });
  box.append(h("div", { class: "ps-est num", id: "ps-est", hidden: true }));
  S.chart.subscribeCrosshairMove((param) => {
    const y = param.point && param.point.y;
    const level = y != null && y >= 0 ? S.series.coordinateToPrice(y) : null;
    paintEstimate(level);
    // Keep the box off the cursor: top-left, or top-right when the cursor is on the left.
    const est = $("#ps-est");
    if (est && param.point) est.classList.toggle("right", param.point.x < est.offsetWidth + 40);
  });
  box.addEventListener("pointerleave", () => paintEstimate(null));
  box.addEventListener("pointerdown", dragStart);
  box.addEventListener("pointermove", dragMove);
  window.addEventListener("pointerup", dragEnd);
}

async function loadChart() {
  if (!S.chain || !S.shown) return;
  makeChart();
  const key = chartKey();
  $("#ps-sym").textContent = key.split(":")[1] + (S.chartOn === "future" ? "" : (S.chain.stock ? "" : " · index"));
  try {
    const q = new URLSearchParams({ venue: "india", symbol: key, tf: S.tf });
    const info = await api("/md/candles?" + q);
    if (key !== chartKey()) return;
    S.barInfo = info; S.bars = info.candles.slice();
    S.series.setData(S.bars);
    S.series.applyOptions({ priceFormat: { type: "price", precision: 2, minMove: 0.05 } });
    S.chart.timeScale().scrollToRealTime();
    $("#ps-chartnote").textContent = "";
    paintEma();
  } catch (err) {
    S.barInfo = null; S.bars = []; S.series.setData([]); if (S.emaSeries) S.emaSeries.setData([]);
    $("#ps-chartnote").textContent = "Chart: " + err.message;
  }
  paintLines();
}

/** The price lines: each open trade's entry, stoploss and target (when set in index points), and waiting levels. */
function paintLines() {
  if (!S.series || S.drag) return;
  S.lines.forEach((l) => S.series.removePriceLine(l.line)); S.lines = [];
  if (!S.view || !S.chain) return;
  const key = chartKey(), notes = [];
  const add = (price, color, title, style, drag) => {
    const line = S.series.createPriceLine({ price, color, lineWidth: 2, lineStyle: style, axisLabelVisible: true, title });
    S.lines.push({ line, price, ...drag });
  };
  for (const p of S.view.positions) {
    if (p.spot_key !== key) continue;
    const name = `${p.side === "long" ? "Bought" : "Sold"} ${shortName(p)}`;
    if (p.entry_spot) add(p.entry_spot, css("--accent"), name, LWC.LineStyle.Solid, null);
    if (p.stop && p.stop.unit === "points" && p.stop_level != null) add(p.stop_level, css("--bad"), "Stoploss", LWC.LineStyle.Dashed, { pos: p.id, what: "stop" });
    if (p.target && p.target.unit === "points" && p.target_level != null) add(p.target_level, css("--good"), "Target", LWC.LineStyle.Dashed, { pos: p.id, what: "target" });
    notes.push(`${shortName(p)}: drag the stoploss or target line to move it`);
  }
  for (const t of S.view.triggers) {
    if (t.state !== "waiting" || (t.watch_key || t.spot_key) !== key) continue;
    add(t.level, css("--s4"), `${t.action === "buy" ? "Buy" : "Sell"} ${t.kind.toUpperCase()} ${t.direction} ${f2(t.level)}`, LWC.LineStyle.Dotted, { trig: t.id });
  }
  const pdb = S.pdb, today = pdb && pdb.settings.enabled && pdb.today;
  if (today && S.chain.spot_key === key && S.under === "NIFTY") {
    const amber = css("--s4") || "#d39b26";
    const word = pdb.settings.rules.levels === "wick" ? "" : " (bodies)";
    add(today.high, amber, "Yesterday high" + word, LWC.LineStyle.Solid, null);
    add(today.low, amber, "Yesterday low" + word, LWC.LineStyle.Solid, null);
    if (today.first_body) {
      add(today.first_body.high, css("--muted"), "First candle body", LWC.LineStyle.Dotted, null);
      add(today.first_body.low, css("--muted"), "First candle body", LWC.LineStyle.Dotted, null);
    }
    const setup = today.setup;
    if (setup && !pdb.done && !S.view.positions.some((p) => p.state === "open" && (p.note || "").startsWith("Previous Day Breakout"))) {
      add(setup.stop, css("--bad"), "Setup stoploss", LWC.LineStyle.Dashed, null);
      add(setup.target, css("--good"), `Setup target 1:${pdb.settings.rules.rr}`, LWC.LineStyle.Dashed, null);
    }
  }
  const er = S.er, erOn = er && er.settings.enabled && er.today;
  if (erOn && S.chain.spot_key === key && S.under === er.settings.underlying && er.current && !er.positions.length) {
    const c = er.current, plan = er.plan;
    if (c.trigger != null) add(c.trigger, css("--s4") || "#d39b26", `${c.side > 0 ? "Buy CE above" : "Buy PE below"} (${c.pull_at} candle)`, LWC.LineStyle.Dotted, null);
    if (plan) {
      add(plan.line, css("--bad"), er.settings.rules.stop === "close" ? "Emergency stoploss" : "Setup stoploss", LWC.LineStyle.Dashed, null);
      add(plan.target, css("--good"), `Setup target 1:${er.settings.rules.rr}`, LWC.LineStyle.Dashed, null);
    }
  }
  if (erOn && S.tf !== er.settings.rules.timeframe) notes.push(`EMA Retest reads ${er.settings.rules.timeframe} candles: switch the chart to ${er.settings.rules.timeframe} to see them`);
  if (S.chartOn === "future" && S.view.positions.some((p) => p.stop && p.stop.unit === "points")) notes.push("Index-point stoplosses are drawn on the Spot chart.");
  if (S.barInfo) $("#ps-chartnote").textContent = notes.join(" · ");
}

function dragStart(e) {
  if (!S.series || !S.lines.length) return;
  const rect = /** @type {HTMLElement} */ (e.currentTarget).getBoundingClientRect(), y = e.clientY - rect.top;
  const hit = S.lines.find((l) => (l.pos || l.trig) && Math.abs(S.series.priceToCoordinate(l.price) - y) < 8);
  if (!hit) return;
  S.drag = { ...hit, top: rect.top };
  S.chart.applyOptions({ handleScroll: false, handleScale: false });
  $("#ps-chart").classList.add("dragging");
  e.preventDefault();
}

function dragMove(e) {
  if (!S.drag) return;
  const price = S.series.coordinateToPrice(e.clientY - S.drag.top);
  if (price == null) return;
  S.drag.price = Math.round(price * 20) / 20;
  S.drag.line.applyOptions({ price: S.drag.price });
}

async function dragEnd() {
  if (!S.drag) return;
  const d = S.drag; S.drag = null;
  S.chart.applyOptions({ handleScroll: true, handleScale: true });
  $("#ps-chart").classList.remove("dragging");
  try {
    if (d.pos) await api(`/scalper/positions/${d.pos}/levels`, { method: "PUT", body: { [d.what]: d.price } });
    else if (d.trig) await api(`/scalper/triggers/${d.trig}`, { method: "PUT", body: { level: d.price } });
    toast(`Moved to ${f2(d.price)}.`, "good");
  } catch (err) { toast(err.message, "bad"); }
  loadView();
}

// -- strikes, lots, picks -----------------------------------------------------------------------------------------------

function strikes() { return S.chain ? S.chain.rows.map((r) => r.strike) : []; }
function atmStrike() {
  const list = strikes();
  if (!list.length) return null;
  const spot = S.spot || S.chain.spot;
  return spot ? list.reduce((a, b) => (Math.abs(b - spot) < Math.abs(a - spot) ? b : a)) : S.chain.atm;
}
function legStrike(kind) {
  const leg = S.legs[kind], list = strikes(), atm = atmStrike();
  if (!list.length || atm == null) return null;
  if (!leg.follow && leg.strike != null) return leg.strike;
  const at = list.indexOf(atm), i = kind === "ce" ? at + leg.otm : at - leg.otm;
  return list[Math.max(0, Math.min(list.length - 1, i))];
}
function legContract(kind) {
  const strike = legStrike(kind);
  const row = S.chain && S.chain.rows.find((r) => r.strike === strike);
  return row ? row[kind] : null;
}
function setFollow(kind, on) {
  const leg = S.legs[kind];
  if (!on) leg.strike = legStrike(kind);
  leg.follow = on;
  if (on) { leg.otm = 0; leg.strike = null; }
  S.active = kind; paintAll();
}
function stepStrike(kind, n) {
  const leg = S.legs[kind];
  S.active = kind;
  if (leg.follow) leg.otm += kind === "ce" ? n : -n;
  else {
    const list = strikes(), at = list.indexOf(leg.strike);
    leg.strike = list[Math.max(0, Math.min(list.length - 1, (at < 0 ? list.indexOf(atmStrike()) : at) + n))];
  }
  paintAll();
}
function stepLots(kind, n) {
  S.active = kind;
  const cap = (S.view && S.view.prefs.max_lots_per_order) || 50;
  if (kind === "fut") S.futLots = Math.max(1, Math.min(cap, S.futLots + n));
  else if (kind === "stock") S.stockQty = Math.max(1, S.stockQty + n);
  else S.legs[kind].lots = Math.max(1, Math.min(cap, S.legs[kind].lots + n));
  paintAll();
}
function pickFromChain(kind, strike) {
  const leg = S.legs[kind];
  leg.follow = false; leg.strike = strike; S.active = kind;
  paintAll();
}
function otmLabel(kind) {
  const leg = S.legs[kind];
  if (!leg.follow) return "fixed";
  const n = leg.otm;
  return n === 0 ? "ATM" : n > 0 ? `OTM ${n}` : `ITM ${-n}`;
}
function shortName(p) {
  if (p.kind === "ce" || p.kind === "pe") return `${(p.tradingsymbol || "").replace(/\d{2}[A-Z0-9]{3}\d+(CE|PE)$/, "")} ${nf0.format(p.strike)} ${p.kind.toUpperCase()}`.trim();
  return p.tradingsymbol;
}

// -- orders -------------------------------------------------------------------------------------------------------------

function levelSpec(value) {
  const v = parseFloat(value);
  return v > 0 ? { unit: S.unit, value: v } : null;
}

function orderBody(kind, action) {
  if (!S.chain) throw new Error("Pick an underlying first.");
  let contract, lots;
  if (kind === "fut") { contract = S.chain.future; lots = S.futLots; if (!contract) throw new Error("No future for this underlying."); }
  else if (kind === "stock") { contract = { key: S.chain.spot_key }; lots = S.stockQty; }
  else { contract = legContract(kind); lots = S.legs[kind].lots; if (!contract) throw new Error(`No ${kind.toUpperCase()} at that strike.`); }
  return { mode: S.mode, kind, key: contract.key, action, lots, spot_key: S.chain.spot_key,
    stop: levelSpec(S.stop), target: levelSpec(S.target) };
}

async function place(kind, action, fromKey = false) {
  let body;
  try { body = orderBody(kind, action); } catch (err) { toast(err.message, "bad"); return; }
  if (!S.view || !S.view.armed) { toast(`Arm Pro Scalper for ${S.mode} trading first (the button at the top).`, "bad"); return; }
  if (S.view.prefs.confirm_orders) {
    const ok = await confirmOrder(body);
    if (!ok) return;
  }
  try {
    const out = await api("/scalper/order", { method: "POST", body });
    if (out.position) toast(`${action === "buy" ? "Bought" : "Sold"} ${out.position.quantity} ${out.position.tradingsymbol} at ${f2(out.position.avg)}.`, "good");
    else if (out.working) toast(`${out.working.side === "BUY" ? "Buying" : "Selling"} ${out.working.quantity} ${out.working.tradingsymbol} at ${f2(out.working.price)}…`);
  } catch (err) { toast(err.message, "bad"); }
  if (fromKey) flash(kind, action);
  loadView();
}

function flash(kind, action) {
  const btn = S.host && S.host.querySelector(`[data-order="${kind}:${action}"]`);
  if (btn) { btn.animate([{ filter: "brightness(1.6)" }, { filter: "none" }], { duration: 300 }); }
}

async function confirmOrder(body) {
  let t;
  try { t = await api("/scalper/ticket", { method: "POST", body }); } catch (err) { toast(err.message, "bad"); return false; }
  if (!t.price) { toast(`No price for ${body.key.split(":")[1]} right now. Not sent.`, "bad"); return false; }
  return dialog(`${body.action === "buy" ? "Buy" : "Sell"} ${t.quantity} ${body.key.split(":")[1]}`, [
    h("p", { class: "num" }, `${t.lots} lot${t.lots === 1 ? "" : "s"} · ${body.mode === "live" ? "LIVE" : "paper"} · limit at about ${f2(t.price)}`),
    h("p", { class: "num muted" }, `Value ${rs(t.value)} · charges for the round trip ≈ ${rs(t.charges, 2)} · breakeven ${f2(t.breakeven)} a share` +
      (t.margin ? ` · margin ${rs(t.margin)}` : "") + (t.parts > 1 ? ` · sent in ${t.parts} parts (freeze limit)` : "")),
    t.blocks && t.blocks.length ? h("div", { class: "error", text: t.blocks.join(" ") }) : null,
    h("p", { class: "hint", text: "Turn this question off in Pro Scalper → Settings (Ask before each order)." }),
  ], body.action === "buy" ? "Buy" : "Sell", !(t.blocks && t.blocks.length));
}

async function act(path, body, done, method = "POST") {
  try { await api(path, { method, body: body || undefined }); if (done) toast(done, "good"); }
  catch (err) { toast(err.message, "bad"); }
  loadView();
}

async function exitAll() {
  const open = (S.view && S.view.positions.filter((p) => p.state === "open").length) || 0;
  await act("/scalper/exit-all", { mode: S.mode }, open ? `Exiting ${open} trade${open === 1 ? "" : "s"}.` : "Nothing open; waiting orders cancelled.");
}

function reverseLast() {
  const open = S.view && S.view.positions.filter((p) => p.state === "open");
  if (!open || !open.length) { toast("No open trade to exit and flip.", "bad"); return; }
  flip(open[open.length - 1].id);
}

/** Exit & flip one trade. Asks first when "Ask before each order" is on, and the first time on this device. */
async function flip(id) {
  const p = S.view && S.view.positions.find((x) => x.id === id);
  if (!p || p.state !== "open") { toast("That trade is already being closed.", "bad"); return; }
  if (!S.view.armed) { toast(`Arm Pro Scalper for ${S.mode} trading first (the button at the top).`, "bad"); return; }
  const body = {};
  if (p.kind === "ce" || p.kind === "pe") {
    // The strike you picked for the other side; the desk uses ATM if it belongs to another index.
    const other = legContract(p.kind === "ce" ? "pe" : "ce");
    if (other) body.key = other.key;
  }
  const path = `/scalper/positions/${id}/reverse`;
  if (S.view.prefs.confirm_orders || !recall("flip-explained", false)) {
    let plan;
    try { plan = (await api(path, { method: "POST", body: { ...body, preview: true } })).plan; } catch (err) { toast(err.message, "bad"); return; }
    const c = plan.close, o = plan.open, unit = (x) => (x.kind === "stock" ? `${x.quantity}` : `${x.lots} lot${x.lots === 1 ? "" : "s"} (${x.quantity})`);
    const blocked = plan.blocks && plan.blocks.length;
    const ok = await dialog("Exit & flip", [
      h("p", { class: "hint", text: FLIP_TEXT }),
      h("p", { class: "num" }, h("b", { text: "1. Close: " }), `${c.side === "long" ? "Sell" : "Buy back"} ${unit(c)} ${c.tradingsymbol}`),
      h("p", { class: "num" }, h("b", { text: "2. Then: " }), `${o.action === "buy" ? "Buy" : "Sell"} ${unit(o)} ${o.tradingsymbol}` +
        (o.price ? ` at about ${f2(o.price)}` : "") + (plan.mode === "live" ? " · LIVE, once the close has filled" : " · paper")),
      blocked ? h("div", { class: "error", text: "Can't flip now, so nothing will be done: " + plan.blocks.join(" ") }) : null,
      S.view.prefs.confirm_orders ? h("p", { class: "hint", text: "Turn this question off in Pro Scalper → Settings (Ask before each order)." })
        : h("p", { class: "hint", text: "Shown once on this device. To be asked every time, turn on Ask before each order in Settings." }),
    ], "Exit & flip", !blocked);
    store("flip-explained", true);
    if (!ok) return;
  }
  try {
    const out = await api(path, { method: "POST", body });
    if (out.position) toast(`Flipped: now ${out.position.side === "long" ? "bought" : "sold"} ${out.position.quantity} ${out.position.tradingsymbol} at ${f2(out.position.avg)}.`, "good");
    else if (out.reverse) toast(`Closing ${p.tradingsymbol}; the new trade goes in once the close has filled.`, "good");
  } catch (err) { toast(err.message, "bad"); }
  loadView();
}

async function addTrigger() {
  const [kind, action] = /** @type {HTMLSelectElement} */ ($("#ps-t-what")).value.split(":");
  const level = parseFloat(/** @type {HTMLInputElement} */ ($("#ps-t-level")).value);
  const strikeMode = /** @type {HTMLSelectElement} */ ($("#ps-t-strike")).value;
  const note = $("#ps-t-note");
  if (!S.chain) return;
  if (!(level > 0)) { note.textContent = "Enter the level (or press Pick on chart and click the chart)."; return; }
  const spot = S.spot || S.chain.spot;
  const direction = spot && level < spot ? "below" : "above";
  const body = { mode: S.mode, kind, action, level, direction, spot_key: S.chain.spot_key, underlying: S.chain.underlying,
    expiry: S.expiry, lots: parseInt(/** @type {HTMLInputElement} */ ($("#ps-t-lots")).value, 10) || 1,
    stop: levelSpec(S.stop), target: levelSpec(S.target),
    max_premium: parseFloat(/** @type {HTMLInputElement} */ ($("#ps-t-cap")).value) || null,
    confirm: /** @type {HTMLSelectElement} */ ($("#ps-t-confirm")).value || undefined };
  if (kind === "fut") { body.key = S.chain.future && S.chain.future.key; body.strike_mode = "fixed"; }
  else if (strikeMode === "fixed") { const c = legContract(kind); body.key = c && c.key; body.strike_mode = "fixed"; }
  else { body.strike_mode = "atm"; body.offset = S.legs[kind].follow ? S.legs[kind].otm : 0; }
  try {
    await api("/scalper/triggers", { method: "POST", body });
    note.textContent = `Waiting: ${action === "buy" ? "buy" : "sell"} ${kind.toUpperCase()} when ${S.chain.spot_key.split(":")[1]} goes ${direction} ${f2(level)}.`;
  } catch (err) { note.textContent = err.message; }
  loadView();
}

// -- likely premium at a price (estimate: premium.js) ------------------------------------------------------------

/** The estimator for the shown chain and expiry, rebuilt from live prices at most every 2 seconds. ``onSpot``: read
 * levels as spot prices (index triggers watch the spot), else as prices of the instrument on the chart. */
function premiumModel(onSpot = false) {
  if (!S.chain || S.chain.sessions_left == null) return null;
  const key = onSpot ? S.chain.spot_key : chartKey();
  if (S.est && Date.now() - S.est.at < 2000 && S.est.chain === S.chain && S.est.key === key) return S.est.model;
  const q = quoteOf(key);
  const chartNow = (q && q.ltp) || (key === S.chain.spot_key ? S.spot || S.chain.spot : null);
  const rows = S.chain.rows.map((r) => ({ strike: r.strike, ce: r.ce ? mark(quoteOf(r.ce.key) || r.ce) : null,
    pe: r.pe ? mark(quoteOf(r.pe.key) || r.pe) : null }));
  const model = estimator({ rows, chartNow, sessionsLeft: S.chain.sessions_left, todayTrading: S.chain.today_trading,
    minutes: istMinutes(new Date()) });
  S.est = { at: Date.now(), chain: S.chain, key, model };
  return model;
}

/** One line: "25,900 CE ≈ ₹112 (₹104–121) · in 1 hr ₹105". */
function estimateLine(model, kind, strike, level) {
  const e = strike != null ? model.at(kind, strike, level) : null;
  if (!e) return null;
  return h("div", {}, h("b", { text: `${nf0.format(strike)} ${kind.toUpperCase()}` }), ` ≈ ${rs(e.mid, 2)} `,
    h("span", { class: "muted", text: `(${rs(e.low, 2)}–${f2(e.high)})` }),
    e.later != null ? h("span", { class: "muted", text: ` · in 1 hr ${rs(e.later, 2)}` }) : "");
}

/** The box at the chart cursor: the picked CE and PE strikes' likely premium if the chart reaches that price. */
function paintEstimate(level) {
  const box = $("#ps-est");
  if (!box) return;
  const model = level && !S.drag ? premiumModel() : null;
  if (!level || !model) { box.hidden = true; return; }
  const key = chartKey(), q = quoteOf(key), now = (q && q.ltp) || S.spot || S.chain.spot;
  const at = (kind) => strikeAt(level, S.chain.step, S.legs[kind].follow, S.legs[kind].otm, legStrike(kind), kind);
  const move = now ? level - now : null;
  box.replaceChildren(
    h("div", { class: "ps-est-h" }, `If ${key.split(":")[1]} is ${f2(level)}`,
      move != null ? h("span", { class: "muted", text: ` (${move >= 0 ? "+" : "−"}${nf0.format(Math.abs(move))})` }) : ""),
    ...["ce", "pe"].map((k) => estimateLine(model, k, at(k), level)).filter(Boolean),
    h("div", { class: "muted ps-est-f", text: "Estimate from today's option prices, not a quote" }));
  box.hidden = false;
}

/** Under the trigger form: the likely premium of what it will buy or sell when the index crosses the level. */
function paintTriggerEstimate() {
  const el = $("#ps-t-est");
  if (!el) return;
  const [kind] = /** @type {HTMLSelectElement} */ ($("#ps-t-what")).value.split(":");
  const level = parseFloat(/** @type {HTMLInputElement} */ ($("#ps-t-level")).value);
  // The trigger watches the index: the level is read against the spot even when the chart shows the future.
  const model = kind !== "fut" && level > 0 ? premiumModel(true) : null;
  if (!model) { el.replaceChildren(); return; }
  const fixed = /** @type {HTMLSelectElement} */ ($("#ps-t-strike")).value === "fixed";
  const leg = S.legs[kind];
  const strike = fixed ? legStrike(kind) : strikeAt(level, S.chain.step, true, leg.follow ? leg.otm : 0, null, kind);
  const line = estimateLine(model, kind, strike, level);
  el.replaceChildren(...(line ? [h("span", { text: "Likely premium then: " }), ...line.childNodes,
    h("span", { class: "muted", text: " · an estimate: keep a price cap in Most I'll pay" })] : []));
}

// -- arming and settings ------------------------------------------------------------------------------------------------

async function armClicked() {
  if (!S.view) return;
  if (S.view.armed) { await act("/scalper/disarm", { mode: S.mode }, "Disarmed: hotkeys and quick orders are off."); return; }
  if (S.mode === "paper") { await act("/scalper/arm", { mode: "paper" }, "Armed for paper trading."); return; }
  const input = /** @type {HTMLInputElement} */ (h("input", { type: "text", autocomplete: "off", spellcheck: "false", "aria-label": "Phrase" }));
  const limit = S.view.prefs.daily_loss_limit;
  const ok = await dialog("Arm LIVE trading", [
    h("p", {}, "Orders from this screen go to Zerodha at once, at the best bid or ask, without the Trade tab's typed confirmation. ",
      "Each trade gets a stoploss order at the exchange too."),
    h("p", { class: "num" }, limit ? `Daily loss limit: ${rs(limit)} (no new trades after it is reached).` : "Set your daily loss limit in Settings first."),
    h("label", {}, `Type ${S.view.arm_phrase} to arm until tomorrow`, input),
  ], "Arm live", !!limit, () => input.focus());
  if (!ok) return;
  await act("/scalper/arm", { mode: "live", phrase: input.value }, "LIVE trading armed. Hotkeys are on.");
}

function openSettings() {
  if (!S.view) return;
  const p = S.view.prefs;
  const num = (name, label, attrs = {}) => h("label", {}, label, h("input", { type: "number", name, value: String(p[name]), step: "any", ...attrs }));
  const check = (name, label) => h("label", { class: "check" }, h("input", { type: "checkbox", name, checked: !!p[name] }), label);
  const form = h("form", { method: "dialog" },
    h("div", { class: "grid2" },
      num("daily_loss_limit", "Daily loss limit (₹) · live needs one", { min: "0" }),
      num("max_lots_per_order", "Most lots in one order", { min: "1", step: "1" }),
      num("max_open_lots", "Most open lots at once", { min: "1", step: "1" }),
      num("max_trades_per_day", "Most trades a day (0 = no limit)", { min: "0", step: "1" }),
      num("pause_after_losses", "Pause after this many losses in a row (0 = never)", { min: "0", step: "1" }),
      num("pause_minutes", "Pause for (minutes)", { min: "1", step: "1" })),
    h("div", { style: "display:flex;flex-direction:column;gap:6px;margin-top:10px" },
      check("exit_all_on_limit", "Close open trades when the daily loss limit is reached"),
      check("confirm_orders", "Ask before each order")),
    h("details", {}, h("summary", { text: "Advanced" }),
      h("div", { class: "grid2", style: "margin-top:8px" },
        num("safety_stop_pct", "Exchange safety stoploss for options (% of the premium, 0 = off)", { min: "0" }),
        num("safety_stop_pct_other", "… for futures and shares (% of the price)", { min: "0" }),
        num("price_buffer_ticks", "Live: limit this many ticks past the best price", { min: "0", step: "1" }),
        num("reprice_ms", "Live: move an unfilled entry after (ms)", { min: "300", step: "100" }),
        num("reprice_times", "… this many times, then cancel", { min: "0", step: "1" }),
        num("max_spread_pct", "Refuse an entry when the spread is above (%, 0 = no check)", { min: "0" }),
        num("freeze_override", "Freeze quantity for contracts the desk does not know (0 = send whole)", { min: "0", step: "1" }),
        h("label", {}, "Index levels fire on", h("select", { name: "trigger_confirm" },
          h("option", { value: "touch", text: "the first tick past the level", selected: p.trigger_confirm === "touch" }),
          h("option", { value: "close1m", text: "a 1-minute close past the level", selected: p.trigger_confirm === "close1m" })))),
      h("div", { style: "margin-top:8px" }, check("sell_hotkeys", "Hotkeys for Sell CE / Sell PE (Alt+Shift+↑ / ↓)")),
      h("p", { class: "hint", text: `Settings → Trading rules → Orders a day (${S.view.orders_a_day}) also caps orders here; a split order counts each part.` })));
  dialog("Pro Scalper settings", [form], "Save", true).then(async (ok) => {
    if (!ok) return;
    const body = {};
    form.querySelectorAll("input,select").forEach((el) => {
      const i = /** @type {HTMLInputElement} */ (el);
      body[i.name] = i.type === "checkbox" ? i.checked : i.type === "number" ? parseFloat(i.value) : i.value;
    });
    try { await api("/scalper/prefs", { method: "PUT", body }); toast("Saved.", "good"); } catch (err) { toast(err.message, "bad"); }
    loadView();
  });
}

/** A modal with OK/Cancel. Resolves true when OK is pressed. */
function dialog(title, content, okText, okEnabled = true, onOpen = null) {
  return new Promise((resolve) => {
    const ok = h("button", { type: "button", class: "primary", text: okText, disabled: !okEnabled });
    const cancel = h("button", { type: "button", text: "Cancel" });
    const d = /** @type {HTMLDialogElement} */ (h("dialog", { class: "ps-dialog" }, h("h2", { text: title }), ...content, h("div", { class: "actions" }, cancel, ok)));
    const close = (value) => { d.close(); d.remove(); resolve(value); };
    ok.addEventListener("click", () => close(true));
    cancel.addEventListener("click", () => close(false));
    d.addEventListener("cancel", (e) => { e.preventDefault(); close(false); });
    d.addEventListener("keydown", (e) => { if (e.key === "Enter" && !(/** @type {HTMLElement} */ (e.target)).matches("textarea") && !ok.disabled) { e.preventDefault(); close(true); } });
    document.body.append(d);
    d.showModal();
    if (onOpen) onOpen(); else ok.focus();
  });
}

let toastTimer = null;
function toast(text, kind = "") {
  let el = document.querySelector(".ps-toast");
  if (!el) { el = h("div", { class: "ps-toast", role: "status" }); document.body.append(el); }
  el.className = "ps-toast " + kind; el.textContent = text;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el && el.remove(), kind === "bad" ? 7000 : 3500);
}

function banner(kind = "", text = "") {
  const el = $("#ps-banner");
  if (!el) return;
  el.replaceChildren(...(text ? [h("div", { class: `ps-banner ${kind}`, text })] : []));
}

// -- hotkeys ------------------------------------------------------------------------------------------------------------

/** "Shift+ArrowUp" → ["Shift", "↑"]; "+" → ["+"]; "x x" → ["X", "X"]. */
function keyParts(spec) {
  const pretty = (k) => ({ ArrowUp: "↑", ArrowDown: "↓", ArrowLeft: "←", ArrowRight: "→", Escape: "Esc" }[k] || (k.length === 1 ? k.toUpperCase() : k));
  if (spec === "+" || spec === "-") return [spec === "-" ? "−" : "+"];
  if (spec.includes(" ")) return spec.split(" ").map(pretty);
  return spec.split("+").filter(Boolean).map(pretty);
}

function keyName(e) {
  let k = e.key;
  if (k === "=") k = "+";
  if (k.length === 1) k = k.toLowerCase();
  const mods = [e.ctrlKey && "Ctrl", e.altKey && "Alt", e.shiftKey && k.length > 1 && "Shift"].filter(Boolean);
  return [...mods, k].join("+");
}

function onKey(e) {
  if (!S.shown || !S.view || !S.view.armed) return;
  if (document.querySelector("dialog[open]")) return;
  const t = /** @type {HTMLElement} */ (e.target);
  if (t && t.matches && t.matches("input,select,textarea,[contenteditable]")) return;
  const map = { ...DEFAULT_KEYS, ...(S.view.prefs.keys || {}) }, name = keyName(e);
  let action = Object.keys(map).find((a) => map[a] === name);
  if (!action && name === "x") {                        // X X: two presses within 0.7 s
    const now = Date.now();
    if (now - S.lastX < 700) { S.lastX = 0; action = "exit_all"; } else { S.lastX = now; e.preventDefault(); return; }
  }
  if (!action) return;
  if ((action === "sell_ce" || action === "sell_pe") && !S.view.prefs.sell_hotkeys) return;
  e.preventDefault(); e.stopPropagation();
  const run = {
    buy_ce: () => place("ce", "buy", true), buy_pe: () => place("pe", "buy", true),
    sell_ce: () => place("ce", "sell", true), sell_pe: () => place("pe", "sell", true),
    ce_down: () => stepStrike("ce", -1), ce_up: () => stepStrike("ce", 1), pe_down: () => stepStrike("pe", -1), pe_up: () => stepStrike("pe", 1),
    lots_up: () => stepLots(S.active, 1), lots_down: () => stepLots(S.active, -1),
    reverse: reverseLast, exit_all: exitAll,
    cancel: () => act("/scalper/cancel-orders", { mode: S.mode }, "Waiting orders cancelled."),
  }[action];
  if (run) run();
}

// -- painting -----------------------------------------------------------------------------------------------------------

/** The page's Paper/Live switch moved. */
export function modeChanged(mode) {
  if (mode === S.mode) return;
  S.mode = mode; S.view = null; positionsSig = ""; /** @type {any} */ (paintView).sig = "";
  if (S.host) { paintSegs(); loadView(); ticket(); loadPdb(); loadEr(); loadRs(); }
}
function setUnder(name) {
  S.under = name; store("under", name); S.expiry = ""; S.chain = null; S.spot = null;
  S.legs.ce = { ...S.legs.ce, follow: true, otm: 0, strike: null }; S.legs.pe = { ...S.legs.pe, follow: true, otm: 0, strike: null };
  paintSegs(); loadChain(true);
}

function paintSegs() {
  if (!S.host) return;
  S.host.querySelectorAll("[data-under]").forEach((b) => b.setAttribute("aria-pressed", String(/** @type {HTMLElement} */ (b).dataset.under === S.under)));
  S.host.querySelectorAll("[data-tf]").forEach((b) => b.setAttribute("aria-pressed", String(/** @type {HTMLElement} */ (b).dataset.tf === S.tf)));
  S.host.querySelectorAll("[data-on]").forEach((b) => b.setAttribute("aria-pressed", String(/** @type {HTMLElement} */ (b).dataset.on === S.chartOn)));
  const strat = S.pdb && S.pdb.settings.enabled ? "pdb" : S.er && S.er.settings.enabled ? "er" : S.rs && S.rs.settings.enabled ? "rs" : "none";
  S.host.querySelectorAll("[data-strat]").forEach((b) => b.setAttribute("aria-pressed", String(/** @type {HTMLElement} */ (b).dataset.strat === strat)));
  S.host.querySelectorAll("[data-unit]").forEach((b) => b.setAttribute("aria-pressed", String(/** @type {HTMLElement} */ (b).dataset.unit === S.unit)));
  ["ce", "pe"].forEach((k) => S.host && S.host.querySelectorAll(`[data-follow="${k}"] button`).forEach((b) =>
    b.setAttribute("aria-pressed", String((/** @type {HTMLElement} */ (b).dataset.v === "1") === S.legs[k].follow))));
}

function paintPick() {
  const b = $("#ps-t-pick");
  b.setAttribute("aria-pressed", String(S.pickLevel));
  b.textContent = S.pickLevel ? "Click the chart…" : "Pick on chart";
}

function paintInputs() {
  const unitWord = { points: "index points", premium: "premium points", price: "premium price", rupees: "₹ on the trade" }[S.unit] || "index points";
  $("#ps-stop-l").textContent = S.unit === "price" ? "Stoploss at premium" : `Stoploss (${unitWord})`;
  $("#ps-target-l").textContent = S.unit === "price" ? "Target at premium" : `Target (${unitWord})`;
  /** @type {HTMLInputElement} */ ($("#ps-stop")).value = S.stop;
  /** @type {HTMLInputElement} */ ($("#ps-target")).value = S.target;
}

function paintAll() {
  paintSegs(); paintInputs(); paintLegs(); paintChain(); paintLive(); ticket();
  follow();
}

function paintStrikes() {
  for (const kind of ["ce", "pe"]) {
    const strike = legStrike(kind);
    const el = $(`#ps-${kind}-strike`);
    el.replaceChildren(strike == null ? "–" : nf0.format(strike), h("small", { text: otmLabel(kind) }));
  }
}

function paintLegs() {
  paintStrikes();
  for (const kind of ["ce", "pe"]) {
    $(`#ps-${kind}-lots`).textContent = `${S.legs[kind].lots} lot${S.legs[kind].lots === 1 ? "" : "s"}`;
    $(`#ps-leg-${kind}`).style.outline = S.active === kind ? `1px solid ${css("--accent")}` : "";
  }
  const fut = $("#ps-fut");
  if (!S.chain) { fut.replaceChildren(); return; }
  const parts = [];
  if (S.chain.future) {
    parts.push(h("div", { class: "ps-futrow" },
      h("div", {}, h("span", { class: "lbl", text: "Future" }), h("div", { class: "num ps-futq", id: "ps-fut-q" })),
      h("div", { class: "ps-step" }, h("button", { type: "button", "data-lots": "fut:-1", text: "−" }), h("span", { class: "num", text: `${S.futLots} lot${S.futLots === 1 ? "" : "s"}` }), h("button", { type: "button", "data-lots": "fut:1", text: "+" })),
      h("button", { type: "button", class: "ps-buy", "data-order": "fut:buy", text: "Buy" }), h("button", { type: "button", class: "ps-sell", "data-order": "fut:sell", text: "Sell" })));
  }
  if (S.chain.stock) {
    parts.push(h("div", { class: "ps-futrow" },
      h("div", {}, h("span", { class: "lbl", text: "Shares · intraday" }), h("div", { class: "num ps-futq", text: S.chain.spot_key.split(":")[1] })),
      h("div", { class: "ps-step" }, h("button", { type: "button", "data-lots": "stock:-1", text: "−" }), h("span", { class: "num", text: `${S.stockQty} qty` }), h("button", { type: "button", "data-lots": "stock:1", text: "+" })),
      h("button", { type: "button", class: "ps-buy", "data-order": "stock:buy", text: "Buy" }), h("button", { type: "button", class: "ps-sell", "data-order": "stock:sell", text: "Sell" })));
  }
  fut.replaceChildren(...parts);
}

function quoteOf(key) { return (key && S.quotes[key]) || null; }

function paintChain() {
  const body = $("#ps-chain");
  if (!S.chain) { body.replaceChildren(h("tr", {}, h("td", { colspan: "5", class: "ps-empty", text: "No chain yet." }))); return; }
  const atm = atmStrike(), spot = S.spot || S.chain.spot, ce = legStrike("ce"), pe = legStrike("pe");
  const ois = S.chain.rows.flatMap((r) => ["ce", "pe"].map((k) => (r[k] && (quoteOf(r[k].key) || {}).oi) || 0));
  const max = Math.max(1, ...ois);
  body.replaceChildren(...S.chain.rows.map((r) => {
    const cq = r.ce && quoteOf(r.ce.key), pq = r.pe && quoteOf(r.pe.key);
    const coi = (cq && cq.oi) || 0, poi = (pq && pq.oi) || 0;
    return h("tr", { class: r.strike === atm ? "atm" : "" },
      h("td", { class: "oi" }, h("i", { style: `left:0;width:${coi / max * 100}%;background:var(--good)` }), coi ? lakh(coi) : ""),
      h("td", { class: [spot && r.strike < spot ? "itm" : "", r.strike === ce ? "pick" : ""].join(" "), "data-pick": r.ce ? "ce" : null, "data-strike": String(r.strike) }, cq ? f2(cq.ltp) : "–"),
      h("td", { class: "k", text: nf0.format(r.strike) }),
      h("td", { class: [spot && r.strike > spot ? "itm" : "", r.strike === pe ? "pick" : ""].join(" "), "data-pick": r.pe ? "pe" : null, "data-strike": String(r.strike) }, pq ? f2(pq.ltp) : "–"),
      h("td", { class: "oi" }, h("i", { style: `right:0;width:${poi / max * 100}%;background:var(--bad)` }), poi ? lakh(poi) : ""));
  }));
  $("#ps-chain-note").textContent = `ATM ${atm != null ? nf0.format(atm) : "–"} · step ${S.chain.step} · lot ${S.chain.lot_size}` +
    (S.chain.freeze ? ` · freeze ${nf0.format(S.chain.freeze)}` : "");
}

/** What changes on every tick: the header price, the CE/PE quotes, the chain's prices, open P&L. */
function paintLive() {
  if (!S.host) return;
  const sk = S.chain && chartKey(), sq = sk && quoteOf(sk);
  const px = sq ? sq.ltp : S.spot;
  $("#ps-px").textContent = f2(px);
  const chg = $("#ps-chg");
  if (sq && sq.change != null) { chg.textContent = `${sq.change >= 0 ? "+" : "−"}${f2(Math.abs(sq.change))} (${sq.change_pct >= 0 ? "+" : "−"}${Math.abs(sq.change_pct).toFixed(2)}%)`; chg.className = "num " + (sq.change >= 0 ? "up" : "down"); }
  else chg.textContent = "";
  for (const kind of ["ce", "pe"]) {
    const c = legContract(kind), q = c && quoteOf(c.key);
    const spread = q && q.bid && q.ask ? ((q.ask - q.bid) / ((q.ask + q.bid) / 2)) * 100 : null;
    $(`#ps-${kind}-quote`).replaceChildren(
      h("div", {}, "Premium", h("b", { text: q ? f2(q.ltp) : "–" })),
      h("div", {}, "Bid / Ask", h("b", { text: q && (q.bid || q.ask) ? `${f2(q.bid)} / ${f2(q.ask)}` : "–" })),
      h("div", {}, "Spread", h("b", { class: spread != null && spread > 1 ? "down" : "up", text: spread == null ? "–" : spread.toFixed(2) + "%" })),
      h("div", {}, "OI", h("b", { text: q && q.oi ? lakh(q.oi) : "–" })));
  }
  const fq = S.chain && S.chain.future && quoteOf(S.chain.future.key), fel = $("#ps-fut-q");
  if (fel) fel.textContent = fq ? `${S.chain.future.tradingsymbol} ${f2(fq.ltp)}` : (S.chain.future ? S.chain.future.tradingsymbol : "");
  // ATM moved past the shown strikes: centre the chain again.
  if (S.chain && S.spot && Date.now() - S.chainAt > 3000) {
    const list = strikes(), atm = atmStrike();
    if (list.length && (atm === list[0] || atm === list[list.length - 1])) { S.chainAt = Date.now(); loadChain(); }
  }
  if (S.view) paintPositions();
  paintChainPrices();
  const atm = atmStrike();
  if (atm !== S.paintedAtm) { S.paintedAtm = atm; paintStrikes(); ticket(); }
  paintStream();
}

function paintChainPrices() {
  const body = $("#ps-chain");
  if (!S.chain || !body) return;
  const atm = atmStrike(), ce = legStrike("ce"), pe = legStrike("pe");
  const maxOi = Math.max(1, ...S.chain.rows.flatMap((r) => ["ce", "pe"].map((k) => (r[k] && (quoteOf(r[k].key) || {}).oi) || 0)));
  const rows = body.querySelectorAll("tr");
  S.chain.rows.forEach((r, i) => {
    const tr = rows[i];
    if (!tr) return;
    tr.className = r.strike === atm ? "atm" : "";
    const cells = tr.querySelectorAll("td");
    if (cells.length < 5) return;
    const cq = r.ce && quoteOf(r.ce.key), pq = r.pe && quoteOf(r.pe.key);
    cells[1].textContent = cq ? f2(cq.ltp) : "–"; cells[1].classList.toggle("pick", r.strike === ce);
    cells[3].textContent = pq ? f2(pq.ltp) : "–"; cells[3].classList.toggle("pick", r.strike === pe);
    [[cells[0], cq, "left", "--good"], [cells[4], pq, "right", "--bad"]].forEach(([cell, q, side, color]) => {
      const oi = (q && q.oi) || 0;
      cell.replaceChildren(h("i", { style: `${side}:0;width:${oi / maxOi * 100}%;background:var(${color})` }), oi ? lakh(oi) : "");
    });
  });
}

function paintStream() {
  const el = $("#ps-stream"), s = S.stream || { state: "connecting" };
  el.className = "pill " + (s.state === "live" ? "good" : s.state === "error" ? "bad" : "warn");
  el.textContent = s.state === "live" ? "Kite live stream" : s.state === "off" ? "No live stream · every few seconds" : s.state === "error" ? "Live stream interrupted" : "Connecting…";
  el.title = s.reason || (s.state === "live" ? "Prices are pushed by Kite the moment they change." : "");
  const w = S.view && S.view.window;
  $("#ps-clock").textContent = w ? `${w.time} IST${w.square_off_at ? ` · square-off ${w.square_off_at}` : ""}` : "";
}

function levelText(p, what) {
  const spec = p[what], level = p[what + "_level"];
  if (!spec || level == null) return "–";
  if (spec.unit === "points") return `${p.spot_key.split(":")[1]} ${f2(level)}`;
  if (spec.unit === "premium") return `premium ${f2(level)}`;
  return `${what === "stop" ? "loss" : "profit"} ${rs(Math.abs(level))}`;
}

function livePnl(p) {
  const q = quoteOf(p.key);
  if (!q || p.pnl == null || p.ltp == null) return p.pnl;
  const sign = p.side === "long" ? 1 : -1;
  const charges = (p.ltp - p.avg) * p.quantity * sign - p.pnl;
  return (q.ltp - p.avg) * p.quantity * sign - charges;
}

let positionsSig = "";
function paintPositions() {
  const v = S.view;
  $("#ps-pos-title").textContent = `Open trades · ${S.mode === "live" ? "LIVE" : "Paper"}`;
  const sig = S.mode + JSON.stringify(v.positions.map((p) => [p.id, p.state, p.lots, p.avg, p.stop_level, p.target_level, p.safety, p.stop, p.target]));
  if (sig === positionsSig) {          // the same trades: only the prices move (rebuilding would swallow a click)
    v.positions.forEach((p) => {
      const q = quoteOf(p.key), pnl = livePnl(p);
      S.host && S.host.querySelectorAll(`[data-px="${p.id}"]`).forEach((el) => { el.textContent = f2(q ? q.ltp : p.ltp); });
      S.host && S.host.querySelectorAll(`[data-pnl="${p.id}"]`).forEach((el) => { el.textContent = signed(pnl); el.className = pnl >= 0 ? "up" : "down"; });
    });
    return;
  }
  positionsSig = sig;
  const rows = v.positions.map((p) => {
    const q = quoteOf(p.key), pnl = livePnl(p);
    const side = () => h("span", { class: "ps-tag " + (p.side === "long" ? "b" : "s"), text: p.side === "long" ? "BUY" : "SELL" });
    const state = () => (p.state === "exiting" ? h("span", { class: "ps-tag w", text: "EXITING" }) : null);
    const lots = p.kind === "stock" ? `${p.quantity}` : `${p.lots} (${p.quantity})`;
    const actions = () => (p.state === "open" ? [h("button", { type: "button", "data-levels": p.id, title: "Set the stoploss and target as premium prices", text: "Edit SL/Target" }), h("button", { type: "button", "data-reverse": p.id, title: FLIP_HINT, text: "Exit & flip" }), h("button", { type: "button", class: "x", "data-exit": p.id, text: "Exit" })] : []);
    return { p, side, state, lots, q, pnl, actions };
  });
  $("#ps-positions").replaceChildren(...(rows.length ? rows.map(({ p, side, state, lots, q, pnl, actions }) => h("tr", {},
    h("td", { title: (p.log || []).join("\n") }, h("b", { text: shortName(p) }), " ", state()),
    h("td", {}, side()), h("td", { text: lots }), h("td", { text: f2(p.avg) }), h("td", { "data-px": p.id, text: f2(q ? q.ltp : p.ltp) }),
    h("td", { class: "down" }, levelText(p, "stop"), p.safety ? h("span", { class: "muted", text: ` · safety ${f2(p.safety)}` }) : null),
    h("td", { class: "up", text: levelText(p, "target") }),
    h("td", {}, h("b", { "data-pnl": p.id, class: pnl >= 0 ? "up" : "down", text: signed(pnl) })),
    h("td", {}, ...actions()))) : [h("tr", {}, h("td", { colspan: "9", class: "ps-empty", text: "No open trades." }))]));
  $("#ps-poscards").replaceChildren(...rows.map(({ p, side, state, lots, q, pnl, actions }) => h("div", { class: "ps-card" },
    h("div", { class: "row between" }, h("b", { text: shortName(p) }), h("span", {}, side(), " ", lots, " ", state())),
    h("div", { class: "row between num" }, h("span", { class: "muted" }, `Avg ${f2(p.avg)} · now `, h("span", { "data-px": p.id, text: f2(q ? q.ltp : p.ltp) })), h("b", { "data-pnl": p.id, class: pnl >= 0 ? "up" : "down", text: signed(pnl) })),
    h("div", { class: "row between num" }, h("span", { class: "down", text: "SL " + levelText(p, "stop") }), h("span", { class: "up", text: "Target " + levelText(p, "target") })),
    h("div", { class: "ps-act", style: "margin-top:6px" }, ...actions()))));
}

/** @type {any} */ (paintView).sig = "";
function paintView() {
  const v = S.view;
  if (!v || !S.host) return;
  const arm = $("#ps-arm");
  arm.textContent = v.armed ? `Disarm ${S.mode}` : `Arm ${S.mode}`;
  arm.className = v.armed ? "" : (S.mode === "live" ? "danger" : "primary");
  const limit = v.prefs.daily_loss_limit, used = v.stats.loss_used, share = limit ? Math.min(100, used / limit * 100) : 0;
  const meter = h("span", { class: "ps-meter" + (share >= 80 ? " bad" : share >= 50 ? " warn" : "") }, h("i", { style: `width:${share}%` }));
  $("#ps-risk").replaceChildren(
    h("span", {}, "Day P&L ", h("strong", { class: "num " + (v.stats.day_pnl >= 0 ? "up" : "down"), text: signed(v.stats.day_pnl) })),
    h("span", {}, "Daily loss limit ", h("strong", { class: "num", text: limit ? rs(limit) : "not set" }), " ", meter, " ", h("span", { class: "num", text: `${rs(used)} lost` })),
    h("span", { class: "ps-desk-only" }, "Trades ", h("strong", { class: "num", text: v.prefs.max_trades_per_day ? `${v.stats.trades} / ${v.prefs.max_trades_per_day}` : String(v.stats.trades) })),
    h("span", { class: "ps-desk-only" }, "Open lots ", h("strong", { class: "num", text: `${v.stats.open_lots} / ${v.prefs.max_open_lots}` })),
    h("span", { class: "grow" }),
    h("span", { class: "ps-desk-only" }, "Ask before each order: ", h("strong", { text: v.prefs.confirm_orders ? "On" : "Off" })),
    ...(v.armed ? [h("span", { class: "ps-armed" + (S.mode === "paper" ? " paper" : ""), text: S.mode === "live" ? "LIVE · HOTKEYS ARMED" : "PAPER · HOTKEYS ARMED" })] : []));
  const notes = [];
  if (v.locked) notes.push(["bad", v.locked]);
  if (v.paused_for) notes.push(["warn", `Paused after losing trades in a row: new trades in ${Math.ceil(v.paused_for / 60)} min.`]);
  if (S.mode === "live" && !v.live_enabled) notes.push(["warn", "Live trading is switched off in Settings."]);
  if (S.mode === "live" && v.stream.state !== "live") notes.push(["warn", `Live orders need Kite's live stream. ${v.stream.reason || ""}`]);
  if (notes.length) $("#ps-banner").replaceChildren(...notes.map(([k, t]) => h("div", { class: `ps-banner ${k}`, text: t })));
  else if (!$("#ps-banner").querySelector(".bad")) banner();
  const pct = (S.chain && (legContract("ce") || legContract("pe"))) ? v.prefs.safety_stop_pct : v.prefs.safety_stop_pct_other;
  $("#ps-safety").textContent = v.prefs.safety_stop_pct
    ? `Safety stoploss at the exchange on live trades: options ${v.prefs.safety_stop_pct}% of the premium, futures and shares ${v.prefs.safety_stop_pct_other}%. The desk also watches your stoploss on every tick.`
    : "No exchange safety stoploss (Advanced). The desk watches your stoploss while it runs.";
  void pct;
  const listSig = JSON.stringify([v.working, v.triggers, v.closed.length, v.stats, v.prefs, v.armed,
    v.positions.map((p) => [p.id, p.state, p.stop_level, p.target_level, p.entry_spot])]);
  if (listSig === paintView.sig) { paintPositions(); paintStream(); return; }
  paintView.sig = listSig;
  ticket();
  // Waiting live orders.
  $("#ps-working").replaceChildren(...v.working.map((w) => h("div", { class: "hint", style: "margin:6px 0 0" },
    `${w.purpose === "entry" ? (w.side === "BUY" ? "Buying" : "Selling") : "Exiting"} ${w.tradingsymbol || ""}: ${w.filled}/${w.quantity} filled, limit ${f2(w.price)}` + (w.attempts ? ` (moved ${w.attempts}×)` : ""))));
  // Triggers.
  const trig = v.triggers.slice().reverse();
  $("#ps-triggers").replaceChildren(...(trig.length ? [h("table", { class: "ps-table num", style: "margin-top:8px" },
    h("thead", {}, h("tr", {}, ...["When", "Then", "Lots", "State", ""].map((t) => h("th", { text: t })))),
    h("tbody", {}, ...trig.map((t) => h("tr", {},
      h("td", { text: `${(t.watch_key || t.spot_key).split(":")[1]} ${t.direction} ${f2(t.level)}${t.confirm === "close1m" ? " (1-min close)" : ""}` }),
      h("td", { text: `${t.action === "buy" ? "Buy" : "Sell"} ${t.kind.toUpperCase()} ${t.strike_mode === "atm" && t.kind !== "fut" ? (t.offset ? `ATM ${t.offset > 0 ? "OTM" : "ITM"} ${Math.abs(t.offset)}` : "ATM") : (t.key || "").split(":")[1] || ""}${t.max_premium ? ` · at most ${f2(t.max_premium)}` : ""}` }),
      h("td", { text: String(t.lots) }),
      h("td", { class: "wrap" }, h("span", { class: "ps-tag " + (t.state === "waiting" ? "w" : t.state === "fired" ? "b" : "s"), text: t.state.toUpperCase() }), t.note ? h("span", { class: "ps-log", text: " " + t.note }) : null),
      h("td", {}, t.state === "waiting" ? h("button", { type: "button", "data-untrigger": t.id, text: "Cancel" }) : null)))))] : []));
  // Closed today.
  const s = v.stats;
  $("#ps-stats").textContent = `${s.trades} trades · ${s.wins} won · ${s.losses} lost · booked ${signed(s.realised)} after ${rs(s.charges)} charges`;
  $("#ps-closed").replaceChildren(v.closed.length ? h("table", { class: "ps-table num", style: "margin-top:6px" },
    h("thead", {}, h("tr", {}, ...["Contract", "Side", "Lots", "In", "Out", "P&L after charges", "Times", "Why"].map((t) => h("th", { text: t })))),
    h("tbody", {}, ...v.closed.slice(0, 20).map((c) => h("tr", {},
      h("td", { text: shortName(c) }), h("td", {}, h("span", { class: "ps-tag " + (c.side === "long" ? "b" : "s"), text: c.side === "long" ? "BUY" : "SELL" })),
      h("td", { text: String(c.lots) }), h("td", { text: f2(c.avg) }), h("td", { text: f2(c.exit_price) }),
      h("td", { class: c.pnl >= 0 ? "up" : "down" }, h("b", { text: signed(c.pnl) })),
      h("td", { text: `${c.opened || ""} → ${c.closed || ""}` }), h("td", { class: "wrap", text: c.exit_reason || "" }))))) : h("div", { class: "ps-empty", text: "Nothing closed yet today." }));
  // Hotkeys.
  const map = { ...DEFAULT_KEYS, ...(v.prefs.keys || {}) };
  const shown = Object.keys(KEY_LABEL).filter((a) => v.prefs.sell_hotkeys || (a !== "sell_ce" && a !== "sell_pe"));
  $("#ps-keys").replaceChildren(h("span", { text: v.armed ? "Hotkeys on:" : "Hotkeys (on once armed):" }),
    ...shown.map((a) => h("span", {}, ...keyParts(map[a]).map((k) => h("kbd", { text: k })), KEY_LABEL[a])));
  paintPositions();
  paintLines();
  paintStream();
}

let ticketTimer = null;
function ticket() {
  clearTimeout(ticketTimer);
  ticketTimer = setTimeout(async () => {
    const el = $("#ps-ticket");
    if (!el || !S.chain) return;
    const c = legContract(S.active === "pe" ? "pe" : "ce");
    if (!c) { el.textContent = ""; return; }
    const kind = S.active === "pe" ? "pe" : "ce";
    try {
      const t = await api("/scalper/ticket", { method: "POST", body: { mode: S.mode, kind, key: c.key, action: "buy", lots: S.legs[kind].lots, spot_key: S.chain.spot_key } });
      el.replaceChildren(`Buy ${t.lots} lot${t.lots === 1 ? "" : "s"} (${t.quantity}) ${c.tradingsymbol} ≈ `, h("b", { text: rs(t.value) }),
        ` · charges ≈ ${rs(t.charges, 2)} · breakeven +${f2(t.breakeven)} on the premium · limit at the ask` + (t.parts > 1 ? ` · ${t.parts} parts` : ""),
        ...premiumPlan(t.price),
        ...(t.blocks.length ? [h("div", { class: "bad", text: t.blocks.join(" ") })] : []));
    } catch (err) { el.textContent = err.message; }
  }, 250);
}

/** Where a premium stoploss and target land for a buy at this ask (Premium points or Premium price). */
function premiumPlan(ask) {
  if (!ask || (S.unit !== "premium" && S.unit !== "price")) return [];
  const sv = parseFloat(S.stop), tv = parseFloat(S.target);
  const stop = sv > 0 ? (S.unit === "price" ? sv : ask - sv) : null, target = tv > 0 ? (S.unit === "price" ? tv : ask + tv) : null;
  const bad = (stop != null && stop >= ask) ? `Stoploss ${f2(stop)} is not below the ask ${f2(ask)}: a buy would be refused.`
    : (target != null && target <= ask) ? `Target ${f2(target)} is not above the ask ${f2(ask)}: a buy would be refused.` : "";
  return [h("div", { class: "ps-plan" }, `Ask ${f2(ask)} → `,
    h("b", { class: "down", text: `Stoploss ${stop != null ? f2(stop) : "none"}` }), " · ",
    h("b", { class: "up", text: `Target ${target != null ? f2(target) : "none"}` }),
    " on the premium. Index levels are off."),
    ...(bad ? [h("div", { class: "bad", text: bad })] : [])];
}

/** Set an open trade's stoploss and target as premium prices: both move to the premium, index levels stop. */
async function editLevels(id) {
  const p = S.view && S.view.positions.find((x) => x.id === id);
  if (!p || p.state !== "open") { toast("That trade is already being closed.", "bad"); return; }
  const prem = (what) => (p[what] && p[what].unit === "premium" && p[`${what}_level`] != null ? String(p[`${what}_level`]) : "");
  const stop = /** @type {HTMLInputElement} */ (h("input", { type: "number", min: "0", step: "any", inputmode: "decimal", value: prem("stop") }));
  const target = /** @type {HTMLInputElement} */ (h("input", { type: "number", min: "0", step: "any", inputmode: "decimal", value: prem("target") }));
  const q = quoteOf(p.key), ltp = q ? q.ltp : p.ltp;
  const index = ["stop", "target"].some((w) => p[w] && p[w].unit === "points");
  const ok = await dialog(`Stoploss & target · ${shortName(p)}`, [
    h("p", { class: "hint num", text: `Bought at ${f2(p.avg)}, now ${f2(ltp)}. Enter the premium prices (empty = none).` }),
    h("div", { class: "ps-slt" }, h("label", {}, h("span", { text: "Stoploss at premium" }), stop), h("label", {}, h("span", { text: "Target at premium" }), target)),
    index ? h("p", { class: "hint", text: "Saving moves both levels to the premium, so the stoploss and target on the index stop working." }) : null,
  ], "Save", true, () => stop.focus());
  if (!ok) return;
  await act(`/scalper/positions/${id}/premium-levels`, { stop: stop.value, target: target.value }, "Stoploss and target set on the premium.", "PUT");
}

// -- Previous Day Breakout: yesterday's levels, today's setup, one trade a day (desk/prevday.py) ------------------------

const PDB_WHEN = [["show", "Only show"], ["ask", "Ask me"], ["auto", "Place by itself (paper only)"]];

async function loadPdb() {
  if (!S.shown || S.pdbBusy) return;
  S.pdbBusy = true;
  try { S.pdb = await api("/scalper/prevday?mode=" + S.mode); } catch (err) { S.pdb = { error: err.message, settings: (S.pdb && S.pdb.settings) || { enabled: false } }; }
  S.pdbBusy = false;
  const setup = S.pdb.today && S.pdb.today.setup;
  if (setup && !S.pdb.done && S.pdb.settings.enabled && S.pdb.settings.when !== "show" && S.pdbSeen !== S.pdb.today.prev_day + setup.at) {
    if (S.pdbSeen) toast(`Previous Day Breakout: ${setup.name}, buy ${setup.option} (${setup.at}). See the card on the right.`, "good");
    S.pdbSeen = S.pdb.today.prev_day + setup.at;
  } else if (setup && !S.pdbSeen) S.pdbSeen = S.pdb.today.prev_day + setup.at;
  if (!setup && !S.pdbSeen) S.pdbSeen = "none";
  paintPdb(); paintSegs(); paintLines();
}

/** The Strategy switch: None, Previous Day Breakout or EMA Retest (one at a time). */
async function setStrategy(which) {
  try {
    await api("/scalper/prevday", { method: "PUT", body: { enabled: which === "pdb" } });
    await api("/scalper/emaretest", { method: "PUT", body: { enabled: which === "er" } });
    if (which === "rs" && !(S.rs && S.rs.settings.strategy)) {
      await loadRs();
      const first = S.rs && S.rs.strategies && S.rs.strategies[0];
      if (!first) throw new Error("Build a strategy on the Strategies tab first.");
      await api("/scalper/rules", { method: "PUT", body: { strategy: first.key } });
    }
    await api("/scalper/rules", { method: "PUT", body: { enabled: which === "rs" } });
  } catch (err) { toast(err.message, "bad"); }
  if (which === "pdb" && S.under !== "NIFTY") setUnder("NIFTY");
  await Promise.all([loadPdb(), loadEr(), loadRs()]);
  if (which === "rs" && S.rs) {
    const u = S.rs.settings.underlying, tf = S.rs.settings.timeframe;
    if (u && S.under !== u) setUnder(u);
    if (tf && TFS.some(([v]) => v === tf) && S.tf !== tf) { S.tf = tf; store("tf", S.tf); loadChart(); paintSegs(); }
  }
  const under = S.er && S.er.settings.underlying;
  if (which === "er") {
    if (under && S.under !== under) setUnder(under);
    const tf = S.er && S.er.settings.rules.timeframe;
    if (tf && TFS.some(([v]) => v === tf) && S.tf !== tf) { S.tf = tf; store("tf", S.tf); loadChart(); paintSegs(); }
  }
}

async function savePdb(body, done) {
  try { await api("/scalper/prevday", { method: "PUT", body }); if (done) toast(done, "good"); } catch (err) { toast(err.message, "bad"); }
  loadPdb();
}

async function pdbAction(what) {
  const v = S.pdb;
  if (!v) return;
  const rules = v.settings.rules;
  if (what === "skip") { await act("/scalper/prevday/skip", {}, "Skipped: no more trades from this strategy today."); loadPdb(); return; }
  if (what === "advanced") { pdbAdvanced(); return; }
  if (what.startsWith("when:")) { savePdb({ when: what.slice(5) }); return; }
  if (what.startsWith("setup:")) {
    const key = what.slice(6), list = rules.setups.includes(key) ? rules.setups.filter((x) => x !== key) : [...rules.setups, key];
    if (!list.length) { toast("Keep at least one setup ticked.", "bad"); return; }
    savePdb({ rules: { setups: list } }); return;
  }
  if (what.startsWith("lots:")) { savePdb({ lots: Math.max(1, Math.min(50, v.settings.lots + Number(what.slice(5)))) }); return; }
  if (what !== "buy") return;
  const plan = v.plan, setup = v.today && v.today.setup;
  if (!plan || !setup) { toast("There is no setup to buy now.", "bad"); return; }
  if (!S.view || !S.view.armed) { toast(`Arm Pro Scalper for ${S.mode} trading first (the button at the top).`, "bad"); return; }
  if (S.view.prefs.confirm_orders) {
    const ok = await confirmOrder({ mode: S.mode, kind: plan.option.toLowerCase(), key: plan.key, action: "buy", lots: v.settings.lots, spot_key: plan.spot_key });
    if (!ok) return;
  }
  try {
    const out = await api("/scalper/prevday/take", { method: "POST", body: { mode: S.mode, at: setup.at, lots: v.settings.lots } });
    if (out.position) toast(`Bought ${out.position.quantity} ${out.position.tradingsymbol} at ${f2(out.position.avg)}.`, "good");
    else if (out.working) toast(`Buying ${out.working.quantity} ${out.working.tradingsymbol} at ${f2(out.working.price)}…`);
  } catch (err) { toast(err.message, "bad"); }
  loadView(); loadPdb();
}

function paintPdb() {
  const box = $("#ps-pdb"), v = S.pdb;
  if (!box) return;
  box.hidden = !(v && v.settings && v.settings.enabled);
  if (box.hidden) { box.replaceChildren(); return; }
  const rules = v.settings.rules, today = v.today, setup = today && today.setup, plan = v.plan;
  const parts = [];
  if (S.under !== "NIFTY") parts.push(h("div", { class: "ps-banner warn", text: "Previous Day Breakout works on NIFTY. Pick NIFTY above to see its levels and setups." }));
  if (v.error) parts.push(h("div", { class: "ps-banner bad", text: v.error }));
  if (v.done) {
    const d = v.done;
    parts.push(h("div", { class: "ps-pdb-head" }, h("b", { text: "Today's trade" }),
      h("span", { class: "ps-tag " + (d.what === "bought" ? "up" : ""), text: d.what === "bought" ? "TAKEN" : d.what === "skipped" ? "SKIPPED" : "NOT PLACED" })),
      h("p", { class: "muted", text: d.what === "bought" ? `${d.setup} at ${d.at}: bought ${d.contract || ""} (${d.mode}, ${d.by}). One trade a day: nothing more today.`
        : d.what === "skipped" ? "You skipped today's setup. One trade a day: nothing more today." : `${d.setup} at ${d.at} was not placed: ${d.why}` }));
  } else if (setup && plan) {
    const pts = (a, b) => `${Math.abs(a - b).toFixed(0)} pts`;
    parts.push(h("div", { class: "ps-pdb-head" }, h("b", { text: "Setup ready" }), h("span", { class: "ps-tag up", text: `${setup.name.toUpperCase()} · BUY ${setup.option}` })),
      h("p", { class: "muted", text: setup.why }),
      h("div", { class: "ps-pdb-kv num" },
        h("div", {}, h("span", { text: `Strike (${plan.row_name}: ${plan.rule})` }), h("b", { text: `NIFTY ${nf0.format(plan.strike)} ${plan.option}` })),
        h("div", {}, h("span", { text: "Premium · bid / ask" }), h("b", { text: `${f2(plan.ltp)} · ${f2(plan.bid)} / ${f2(plan.ask)}` })),
        h("div", {}, h("span", { text: "Stoploss on NIFTY" }), h("b", { class: "down" }, f2(setup.stop), h("small", { text: ` (${pts(setup.stop, plan.spot)} from now)` }))),
        h("div", {}, h("span", { text: `Target on NIFTY (1:${rules.rr})` }), h("b", { class: "up" }, f2(setup.target), h("small", { text: ` (${pts(setup.target, plan.spot)} from now)` }))),
        h("div", {}, h("span", { text: "Lots" }), h("div", { class: "ps-step" }, h("button", { type: "button", "data-pdb": "lots:-1", text: "−" }),
          h("span", { class: "num", text: `${v.settings.lots} lot${v.settings.lots === 1 ? "" : "s"}` }), h("button", { type: "button", "data-pdb": "lots:1", text: "+" })))),
      plan.note ? h("p", { class: "hint", text: plan.note }) : null,
      h("div", { class: "ps-act" }, h("button", { type: "button", class: "ps-buy", "data-pdb": "buy", text: `Buy ${nf0.format(plan.strike)} ${plan.option}` }),
        h("button", { type: "button", "data-pdb": "skip", style: "flex:0 0 auto", text: "Skip" })),
      h("p", { class: "hint", text: `Bought at the ask with the stoploss and target above in index points. One trade a day; no new setups after ${rules.last_entry}; gap fill only before ${rules.gap_until}.` +
        (v.settings.when === "auto" && S.mode === "live" ? " Place by itself works on paper only: press Buy for a live trade." : "") }));
  } else if (setup && v.plan_error) {
    parts.push(h("div", { class: "ps-pdb-head" }, h("b", { text: "Setup ready" }), h("span", { class: "ps-tag up", text: `${setup.name.toUpperCase()} · BUY ${setup.option}` })),
      h("p", { class: "muted", text: setup.why }), h("div", { class: "ps-banner bad", text: v.plan_error }));
  } else if (today) {
    parts.push(h("div", { class: "ps-pdb-head" }, h("b", { text: "Previous Day Breakout" }), h("span", { class: "ps-tag", text: "WATCHING" })), h("p", { class: "muted", text: today.status }));
  }
  if (today) {
    const inside = ["breakout", "trap"].filter((k) => rules.setups.includes(k)).map((k) => (k === "trap" ? "trap" : "breakout")).join(" and ");
    const opened = { inside: `Inside yesterday's levels${inside ? `: ${inside} setups` : ""}`, gap_up: "Above yesterday's high: gap-fill setups", gap_down: "Below yesterday's low: gap-fill setups" }[today.opened] || "Not yet";
    parts.push(h("table", { class: "ps-pdb-levels num" }, h("tbody", {},
      h("tr", {}, h("td", { text: `Yesterday high${rules.levels === "wick" ? "" : " (bodies)"}` }), h("td", { text: f2(today.high) })),
      h("tr", {}, h("td", { text: `Yesterday low${rules.levels === "wick" ? "" : " (bodies)"}` }), h("td", { text: f2(today.low) })),
      h("tr", {}, h("td", { text: "Yesterday's close" }), h("td", { text: f2(today.prev_close) })),
      today.first_body ? h("tr", {}, h("td", { text: "First candle body" }), h("td", { text: `${f2(today.first_body.low)} – ${f2(today.first_body.high)}` })) : null,
      h("tr", {}, h("td", { text: "Opened" }), h("td", { text: opened })))));
  }
  parts.push(h("div", { class: "ps-pdb-how" },
    h("div", { class: "row between" }, h("span", { class: "lbl", text: "How it trades" }), h("button", { type: "button", class: "link", "data-pdb": "advanced", text: "Advanced…" })),
    h("div", { class: "row" }, ...Object.entries(v.setups || { breakout: "Breakout", gap: "Gap fill", trap: "Trap" }).map(([k, t]) =>
      h("button", { type: "button", class: "ps-chk", "data-pdb": "setup:" + k, "aria-pressed": String(rules.setups.includes(k)), text: t }))),
    h("div", { class: "row between", style: "margin-top:6px" }, h("span", { class: "muted", text: "When a setup appears" }),
      h("div", { class: "seg small" }, ...PDB_WHEN.map(([k, t]) => h("button", { type: "button", "data-pdb": "when:" + k, "aria-pressed": String(v.settings.when === k), text: t })))),
    h("p", { class: "hint", text: "Trap is off by default: on its own it lost money over 2017–2026. Test any change on Backtest → Previous Day Breakout first." })));
  box.replaceChildren(...parts.filter(Boolean));
}

function pdbAdvanced() {
  const v = S.pdb;
  if (!v) return;
  const r = v.settings.rules;
  const num = (name, label, value, attrs = {}) => h("label", {}, label, h("input", { type: "number", name, value: String(value), step: "any", ...attrs }));
  const time = (name, label) => h("label", {}, label, h("input", { type: "time", name, value: r[name], min: "09:15", max: "15:30" }));
  const table = Object.keys(v.rows).sort().map((k) => h("label", {}, v.rows[k],
    h("select", { name: "row_" + k }, Object.entries(v.strikes).map(([key, t]) => h("option", { value: key, text: t, selected: r.table[k] === key })))));
  const form = h("form", { method: "dialog" },
    h("p", { class: "hint", text: "Strike by trading days left to the weekly expiry (a holiday week still gets the expiry-day row on expiry day)." }),
    h("div", { class: "grid2" }, ...table),
    h("div", { class: "grid2", style: "margin-top:10px" },
      num("rr", "Target (times the stoploss)", r.rr, { min: "0.5", max: "10" }),
      h("label", {}, "Yesterday's high and low from", h("select", { name: "levels" },
        h("option", { value: "body", text: "Candle bodies", selected: r.levels === "body" }), h("option", { value: "wick", text: "Full candles (with wicks)", selected: r.levels === "wick" }))),
      num("wick", "Wick on the wrong side, at most % of the candle", Math.round(r.wick * 100), { min: "0", max: "100" }),
      num("min_body", "Body, at least % of the candle", Math.round(r.min_body * 100), { min: "0", max: "100" }),
      num("big", "Big candle (body, points)", r.big, { min: "5" }),
      num("trap_window", "Trap: candles to come back inside", r.trap_window, { min: "1", max: "20", step: "1" }),
      num("min_gap", "Gap fill: points left to yesterday's close, at least", r.min_gap, { min: "0" }),
      time("gap_until", "Gap fill only before"), time("last_entry", "No new trade after"),
      num("buffer", "Stoploss room beyond the swing (%)", Math.round(r.buffer * 100), { min: "0", max: "100" }),
      num("min_risk", "Smallest stoploss (points)", r.min_risk, { min: "1" }),
      num("max_risk", "Largest stoploss (points)", r.max_risk, { min: "1" }),
      num("be_at", "Move stoploss to cost at % of the way to the target (0 = off)", Math.round(r.be_at * 100), { min: "0", max: "100" })));
  dialog("Previous Day Breakout settings", [form], "Save", true).then((ok) => {
    if (!ok) return;
    const f = /** @type {any} */ (form), n = (k) => parseFloat(f[k].value), tableOut = {};
    Object.keys(v.rows).forEach((k) => { tableOut[k] = f["row_" + k].value; });
    savePdb({ rules: { table: tableOut, rr: n("rr"), levels: f.levels.value, wick: n("wick") / 100, min_body: n("min_body") / 100, big: n("big"),
      trap_window: n("trap_window"), min_gap: n("min_gap"), gap_until: f.gap_until.value, last_entry: f.last_entry.value, buffer: n("buffer") / 100,
      min_risk: n("min_risk"), max_risk: n("max_risk"), be_at: n("be_at") / 100 } }, "Saved.");
  });
}

// -- EMA Retest: the EMA cross, the pullback candle, the entry on its break (desk/emaretest.py) ------------------------

/** The EMA on the chart, when the chart shows the strategy's index at its candle size (closes of the loaded candles). */
function paintEma() {
  if (!S.emaSeries) return;
  const v = S.er, on = v && v.settings && v.settings.enabled;
  if (!on || !S.chain || S.under !== v.settings.underlying || S.chartOn !== "spot" || S.tf !== v.settings.rules.timeframe || !S.bars.length) {
    S.emaSeries.setData([]); return;
  }
  const n = v.settings.rules.ema, k = 2 / (n + 1), out = [];
  let e = null;
  for (const b of S.bars) { e = e == null ? b.close : e + k * (b.close - e); out.push({ time: b.time, value: Math.round(e * 100) / 100 }); }
  S.emaSeries.applyOptions({ title: `EMA ${n}` });
  S.emaSeries.setData(out);
}

async function loadEr() {
  if (!S.shown || S.erBusy) return;
  S.erBusy = true;
  try { S.er = await api("/scalper/emaretest?mode=" + S.mode); } catch (err) { S.er = { error: err.message, settings: (S.er && S.er.settings) || { enabled: false, rules: {} } }; }
  S.erBusy = false;
  const v = S.er, c = v.current;
  if (v.ready && c && v.settings.when !== "show" && S.erSeen !== c.id) {
    toast(`EMA Retest: entry reached, buy ${c.option} (setup from ${c.signal_at}). See the card on the right.`, "good");
    S.erSeen = c.id;
  }
  paintEr(); paintSegs(); paintLines(); paintEma();
}

async function saveEr(body, done) {
  try { await api("/scalper/emaretest", { method: "PUT", body }); if (done) toast(done, "good"); } catch (err) { toast(err.message, "bad"); }
  await loadEr();
}

async function erAction(what) {
  const v = S.er;
  if (!v) return;
  const c = v.current;
  if (what === "skip") {
    if (c) { await act("/scalper/emaretest/skip", { id: c.id }, "Skipped this setup. The next one is shown when it forms."); }
    loadEr(); return;
  }
  if (what === "advanced") { erAdvanced(); return; }
  if (what.startsWith("when:")) { saveEr({ when: what.slice(5) }); return; }
  if (what.startsWith("under:")) { await saveEr({ underlying: what.slice(6) }); if (S.under !== what.slice(6)) setUnder(what.slice(6)); return; }
  if (what.startsWith("offset:")) { saveEr({ offset: Number(what.slice(7)) }); return; }
  if (what.startsWith("lots:")) { saveEr({ lots: Math.max(1, Math.min(50, v.settings.lots + Number(what.slice(5)))) }); return; }
  if (what !== "buy") return;
  const plan = v.plan;
  if (!plan || !c) { toast("There is no setup to buy now.", "bad"); return; }
  if (!S.view || !S.view.armed) { toast(`Arm Pro Scalper for ${S.mode} trading first (the button at the top).`, "bad"); return; }
  if (S.view.prefs.confirm_orders) {
    const ok = await confirmOrder({ mode: S.mode, kind: plan.option.toLowerCase(), key: plan.key, action: "buy", lots: v.settings.lots, spot_key: plan.spot_key });
    if (!ok) return;
  }
  try {
    const out = await api("/scalper/emaretest/take", { method: "POST", body: { mode: S.mode, id: c.id, lots: v.settings.lots } });
    if (out.position) toast(`Bought ${out.position.quantity} ${out.position.tradingsymbol} at ${f2(out.position.avg)}.`, "good");
    else if (out.working) toast(`Buying ${out.working.quantity} ${out.working.tradingsymbol} at ${f2(out.working.price)}…`);
  } catch (err) { toast(err.message, "bad"); }
  loadView(); loadEr();
}

const ER_STATE = { traded: "TRADED", cancelled: "CANCELLED", lapsed: "LAPSED", skipped: "NOT TAKEN", pullback: "WAITING", waiting: "WAITING", open: "ENTRY REACHED" };
const ER_OFFSETS = [[-2, "2 ITM"], [-1, "1 ITM"], [0, "ATM"], [1, "1 OTM"], [2, "2 OTM"]];

function paintEr() {
  const box = $("#ps-er"), v = S.er;
  if (!box) return;
  box.hidden = !(v && v.settings && v.settings.enabled);
  if (box.hidden) { box.replaceChildren(); return; }
  const st = v.settings, r = st.rules, today = v.today, c = v.current, plan = v.plan, under = st.underlying;
  const up = (side) => side > 0, word = (side, a, b) => (up(side) ? a : b);
  const parts = [];
  if (S.under !== under) parts.push(h("div", { class: "ps-banner warn", text: `EMA Retest is set to ${under}. Pick ${under} above to see its setups.` }));
  if (v.error) parts.push(h("div", { class: "ps-banner bad", text: v.error }));
  const mark = c && v.marks && v.marks[c.id];
  if (v.positions && v.positions.length) {
    const p = v.positions[0];
    parts.push(h("div", { class: "ps-pdb-head" }, h("b", { text: "In a trade" }), h("span", { class: "ps-tag up", text: "OPEN" })),
      h("p", { class: "muted", text: `${p.tradingsymbol || ""} (${p.mode}). ${v.exit_rule || "Its stoploss and target are on the index, in the position below."} One trade at a time.` }));
  } else if (c && v.ready && plan) {
    const pts = (a, b) => `${Math.abs(a - b).toFixed(0)} pts`;
    parts.push(h("div", { class: "ps-pdb-head" }, h("b", { text: "Entry reached" }), h("span", { class: "ps-tag up", text: `BUY ${c.option}` })),
      h("p", { class: "muted", text: `${under} crossed ${word(c.side, "above", "below")} the EMA at ${c.signal_at}, pulled back at ${c.pull_at} and has broken that candle's ${word(c.side, "high", "low")} (${f2(c.trigger)}).` }),
      h("div", { class: "ps-pdb-kv num" },
        h("div", {}, h("span", { text: "Strike" }), h("b", { text: `${under} ${nf0.format(plan.strike)} ${plan.option}` })),
        h("div", {}, h("span", { text: "Premium · bid / ask" }), h("b", { text: `${f2(plan.ltp)} · ${f2(plan.bid)} / ${f2(plan.ask)}` })),
        h("div", {}, h("span", { text: r.stop === "close" ? `Stoploss: a ${r.timeframe} close ${word(c.side, "below", "above")} the EMA` : `Stoploss on ${under}` }),
          h("b", { class: "down" }, r.stop === "close" ? `EMA ${f2(today && today.ema)}` : f2(plan.line), h("small", { text: r.stop === "close" ? ` (emergency ${f2(plan.line)})` : ` (${pts(plan.line, plan.spot)} from now)` }))),
        h("div", {}, h("span", { text: `Target on ${under} (1:${r.rr})` }), h("b", { class: "up" }, f2(plan.target), h("small", { text: ` (${pts(plan.target, plan.spot)} from now)` }))),
        h("div", {}, h("span", { text: "Lots" }), h("div", { class: "ps-step" }, h("button", { type: "button", "data-er": "lots:-1", text: "−" }),
          h("span", { class: "num", text: `${st.lots} lot${st.lots === 1 ? "" : "s"}` }), h("button", { type: "button", "data-er": "lots:1", text: "+" })))),
      h("div", { class: "ps-act" }, h("button", { type: "button", class: "ps-buy", "data-er": "buy", text: `Buy ${nf0.format(plan.strike)} ${plan.option}` }),
        h("button", { type: "button", "data-er": "skip", style: "flex:0 0 auto", text: "Skip" })),
      h("p", { class: "hint", text: `Bought at the ask. The target ${r.stop === "close" ? "and the emergency stoploss are" : "and stoploss are"} on the index in Pro Scalper` +
        (r.stop === "close" ? `; the trade is sold when a finished ${r.timeframe} candle closes beyond the EMA (checked every 20 seconds).` : ".") +
        (st.when === "auto" && S.mode === "live" ? " Place by itself works on paper only: press Buy for a live trade." : "") }));
  } else if (c && v.ready && v.plan_error) {
    parts.push(h("div", { class: "ps-pdb-head" }, h("b", { text: "Entry reached" }), h("span", { class: "ps-tag up", text: `BUY ${c.option}` })),
      h("div", { class: "ps-banner bad", text: v.plan_error }));
  } else if (c && mark) {
    parts.push(h("div", { class: "ps-pdb-head" }, h("b", { text: "EMA Retest" }), h("span", { class: "ps-tag", text: mark.what === "skipped" ? "SKIPPED" : mark.what === "bought" ? "TAKEN" : "NOT PLACED" })),
      h("p", { class: "muted", text: mark.what === "refused" ? `The ${c.signal_at} setup was not placed: ${mark.why}` : `The ${c.signal_at} setup is ${mark.what}. The next one shows when it forms.` }));
  } else if (c) {
    const text = c.state === "pullback"
      ? `${under} crossed ${word(c.side, "above", "below")} the EMA at ${c.signal_at}. Waiting for a ${word(c.side, "red", "green")} candle that still closes ${word(c.side, "above", "below")} the EMA (within ${r.pullback} candle${r.pullback === 1 ? "" : "s"}).`
      : `Buy ${c.option} when ${under} goes ${word(c.side, "above", "below")} ${f2(c.trigger)} (the ${c.pull_at} candle's ${word(c.side, "high", "low")})` +
        (r.entry === "close" ? " on a candle close" : "") + `. Now ${f2(v.spot)}. A close ${word(c.side, "below", "above")} the EMA first cancels it.`;
    parts.push(h("div", { class: "ps-pdb-head" }, h("b", { text: "EMA Retest" }), h("span", { class: "ps-tag", text: c.state === "pullback" ? "CROSSED" : `WAITING · ${c.option}` })),
      h("p", { class: "muted", text }));
  } else if (today) {
    const done = today.trades >= r.max_trades;
    parts.push(h("div", { class: "ps-pdb-head" }, h("b", { text: "EMA Retest" }), h("span", { class: "ps-tag", text: done ? "DONE TODAY" : "WATCHING" })),
      h("p", { class: "muted", text: done ? `${today.trades} of ${r.max_trades} trade${r.max_trades === 1 ? "" : "s"} today: no more setups today.`
        : `Watching for a ${r.timeframe} candle to cross the ${r.ema} EMA (now ${f2(today.ema)}). Setups ${r.start}–${r.last_entry}.` }));
  }
  if (today && today.setups.length) {
    parts.push(h("table", { class: "ps-pdb-levels num" }, h("tbody", {}, ...today.setups.slice(-5).map((x) => h("tr", {},
      h("td", { text: `${x.signal_at} ${x.side > 0 ? "Buy" : "Sell"}` }),
      h("td", { text: (ER_STATE[x.state] || x.state) + (x.state === "traded" ? ` · ${x.reason}` : ""), title: x.note || "" }))))));
  }
  parts.push(h("div", { class: "ps-pdb-how" },
    h("div", { class: "row between" }, h("span", { class: "lbl", text: "How it trades" }), h("button", { type: "button", class: "link", "data-er": "advanced", text: "Advanced…" })),
    h("div", { class: "row" }, ...(v.underlyings || ["NIFTY", "BANKNIFTY"]).map((u) =>
      h("button", { type: "button", class: "ps-chk", "data-er": "under:" + u, "aria-pressed": String(under === u), text: u }))),
    h("div", { class: "row between", style: "margin-top:6px" }, h("span", { class: "muted", text: "Strike" }),
      h("div", { class: "seg small" }, ...ER_OFFSETS.map(([k, t]) => h("button", { type: "button", "data-er": "offset:" + k, "aria-pressed": String(st.offset === k), text: t })))),
    h("div", { class: "row between", style: "margin-top:6px" }, h("span", { class: "muted", text: "When the entry is reached" }),
      h("div", { class: "seg small" }, ...PDB_WHEN.map(([k, t]) => h("button", { type: "button", "data-er": "when:" + k, "aria-pressed": String(st.when === k), text: t })))),
    h("p", { class: "hint", text: `${r.ema} EMA on ${r.timeframe} candles · target 1:${r.rr} · ${r.max_trades} trade${r.max_trades === 1 ? "" : "s"} a day · no new setup from ${r.last_entry}. Test any change on Backtest → EMA Retest first.` })));
  box.replaceChildren(...parts.filter(Boolean));
}

function erAdvanced() {
  const v = S.er;
  if (!v) return;
  const r = v.settings.rules;
  const num = (name, label, value, attrs = {}) => h("label", {}, label, h("input", { type: "number", name, value: String(value), step: "any", ...attrs }));
  const time = (name, label) => h("label", {}, label, h("input", { type: "time", name, value: r[name], min: "09:15", max: "15:30" }));
  const pick = (name, label, options) => h("label", {}, label, h("select", { name }, Object.entries(options).map(([k, t]) => h("option", { value: k, text: t, selected: String(r[name]) === k }))));
  const form = h("form", { method: "dialog" },
    h("p", { class: "hint", text: "Where the videos were unclear: the risk is measured to the EMA as it was at entry; a waiting entry stays valid until the no-new-trade time or a close beyond the EMA." }),
    h("div", { class: "grid2" },
      num("ema", "EMA length", r.ema, { min: "2", max: "200", step: "1" }),
      pick("timeframe", "Candle size", { "3m": "3 minutes", "5m": "5 minutes", "15m": "15 minutes" }),
      pick("cross", "The cross", v.crosses), num("pullback", "Candles to wait for the pullback", r.pullback, { min: "1", max: "10", step: "1" }),
      pick("entry", "Enter when", v.entries), num("valid", "Entry stays valid for (candles, 0 = until the no-new-trade time)", r.valid, { min: "0", max: "75", step: "1" }),
      pick("stop", "Stoploss", v.stops), num("hard_stop", "Emergency stoploss (times the planned risk)", r.hard_stop, { min: "1", max: "5" }),
      num("rr", "Target (times the stoploss)", r.rr, { min: "0.5", max: "10" }),
      num("min_risk", "Smallest stoploss (points, 0 = none)", r.min_risk, { min: "0" }),
      num("max_risk", "Skip if the stoploss is more than (points, 0 = never)", r.max_risk, { min: "0" }),
      num("max_trades", "Trades a day", r.max_trades, { min: "1", max: "10", step: "1" }),
      pick("sides", "Buy or Sell", v.sides), time("start", "First setup from"), time("last_entry", "No new trade from")));
  dialog("EMA Retest settings", [form], "Save", true).then((ok) => {
    if (!ok) return;
    const f = /** @type {any} */ (form), n = (k) => parseFloat(f[k].value);
    saveEr({ rules: { ema: n("ema"), timeframe: f.timeframe.value, cross: f.cross.value, pullback: n("pullback"), entry: f.entry.value, valid: n("valid"),
      stop: f.stop.value, hard_stop: n("hard_stop"), rr: n("rr"), min_risk: n("min_risk"), max_risk: n("max_risk"), max_trades: n("max_trades"),
      sides: f.sides.value, start: f.start.value, last_entry: f.last_entry.value } }, "Saved.");
  });
}

// -- My strategy: a strategy from the builder on index options (desk/rulewatch.py) -----------------------------------------

async function loadRs() {
  if (!S.shown || S.rsBusy) return;
  S.rsBusy = true;
  try { S.rs = await api("/scalper/rules?mode=" + S.mode); } catch (err) { S.rs = { error: err.message, settings: (S.rs && S.rs.settings) || { enabled: false } }; }
  S.rsBusy = false;
  const v = S.rs, p = v.pending;
  if (v.ready && p && v.settings.when !== "show" && S.rsSeen !== p.signal) {
    toast(`My strategy: entry due, buy ${p.side > 0 ? "CE" : "PE"} (signal ${p.signal}). See the card on the right.`, "good");
    S.rsSeen = p.signal;
  }
  paintRs(); paintSegs();
}

async function saveRs(body, done) {
  try { await api("/scalper/rules", { method: "PUT", body }); if (done) toast(done, "good"); } catch (err) { toast(err.message, "bad"); }
  await loadRs();
}

async function rsAction(what) {
  const v = S.rs;
  if (!v) return;
  const p = v.pending;
  if (what === "skip") { if (p) await act("/scalper/rules/skip", { signal: p.signal }, "Skipped this signal."); loadRs(); return; }
  if (what === "advanced") { rsAdvanced(); return; }
  if (what.startsWith("when:")) {
    const when = what.slice(5);
    if (when === "auto" && S.mode === "live" && !v.settings.live_auto) {
      if (!window.confirm("Place LIVE trades by itself with real money, whenever this strategy's entry is due? Pro Scalper's daily loss limit and lots cap still apply. You can switch it off here at any time.")) return;
      await saveRs({ when, live_auto: true }, "Live trades will be placed by itself.");
      return;
    }
    saveRs({ when }); return;
  }
  if (what === "live_off") { saveRs({ live_auto: false }, "Live trades are no longer placed by itself."); return; }
  if (what.startsWith("under:")) { await saveRs({ underlying: what.slice(6) }); if (S.under !== what.slice(6)) setUnder(what.slice(6)); return; }
  if (what.startsWith("offset:")) { saveRs({ offset: Number(what.slice(7)) }); return; }
  if (what.startsWith("lots:")) { saveRs({ lots: Math.max(1, Math.min(50, v.settings.lots + Number(what.slice(5)))) }); return; }
  if (what !== "buy") return;
  const plan = v.plan;
  if (!plan || !p) { toast("No entry is due now.", "bad"); return; }
  if (!S.view || !S.view.armed) { toast(`Arm Pro Scalper for ${S.mode} trading first (the button at the top).`, "bad"); return; }
  if (S.view.prefs.confirm_orders) {
    const ok = await confirmOrder({ mode: S.mode, kind: plan.option.toLowerCase(), key: plan.key, action: "buy", lots: v.settings.lots, spot_key: plan.spot_key });
    if (!ok) return;
  }
  try {
    const out = await api("/scalper/rules/take", { method: "POST", body: { mode: S.mode, signal: p.signal, lots: v.settings.lots } });
    if (out.position) toast(`Bought ${out.position.quantity} ${out.position.tradingsymbol} at ${f2(out.position.avg)}.`, "good");
    else if (out.working) toast(`Buying ${out.working.quantity} ${out.working.tradingsymbol} at ${f2(out.working.price)}…`);
  } catch (err) { toast(err.message, "bad"); }
  loadView(); loadRs();
}

function paintRs() {
  const box = $("#ps-rs"), v = S.rs;
  if (!box) return;
  box.hidden = !(v && v.settings && v.settings.enabled);
  if (box.hidden) { box.replaceChildren(); return; }
  const st = v.settings, today = v.today, p = v.pending, plan = v.plan, under = st.underlying;
  const parts = [];
  if (S.under !== under) parts.push(h("div", { class: "ps-banner warn", text: `My strategy is set to ${under}. Pick ${under} above to trade it.` }));
  if (v.error) parts.push(h("div", { class: "ps-banner bad", text: v.error }));
  const name = (today && today.name) || ((v.strategies || []).find((s) => s.key === st.strategy) || {}).name || "My strategy";
  const mark = p && v.marks && v.marks[p.signal];
  const how = (x) => (x.kind === "next_open" ? "at the next open" : x.kind === "stop" ? `${x.side > 0 ? "above" : "below"} ${f2(x.level)}` : `${x.side > 0 ? "at or under" : "at or over"} ${f2(x.level)}`);
  if (v.positions && v.positions.length) {
    const q = v.positions[0];
    parts.push(h("div", { class: "ps-pdb-head" }, h("b", { text: "In a trade" }), h("span", { class: "ps-tag up", text: "OPEN" })),
      h("p", { class: "muted", text: `${q.tradingsymbol || ""} (${q.mode}). Stoploss and target on the index are in the position below; the strategy's exit rules are read on each finished ${st.timeframe} candle. One trade at a time.` }));
  } else if (p && v.ready && plan) {
    const pts = (a, b) => `${Math.abs(a - b).toFixed(0)} pts`;
    parts.push(h("div", { class: "ps-pdb-head" }, h("b", { text: "Entry due" }), h("span", { class: "ps-tag up", text: `BUY ${plan.option}` })),
      h("p", { class: "muted", text: `${name}: ${p.side > 0 ? "Buy" : "Sell-short"} signal on the ${p.signal.slice(11)} candle, entry ${how(p)}.` }),
      h("div", { class: "ps-pdb-kv num" },
        h("div", {}, h("span", { text: "Strike" }), h("b", { text: `${under} ${nf0.format(plan.strike)} ${plan.option}` })),
        h("div", {}, h("span", { text: "Premium · bid / ask" }), h("b", { text: `${f2(plan.ltp)} · ${f2(plan.bid)} / ${f2(plan.ask)}` })),
        h("div", {}, h("span", { text: `Stoploss on ${under}` }), h("b", { class: "down" }, plan.stop == null ? "none" : f2(plan.stop), plan.stop == null ? null : h("small", { text: ` (${pts(plan.stop, plan.spot)})` }))),
        h("div", {}, h("span", { text: `Target on ${under}` }), h("b", { class: "up" }, plan.target == null ? "none" : f2(plan.target), plan.target == null ? null : h("small", { text: ` (${pts(plan.target, plan.spot)})` }))),
        h("div", {}, h("span", { text: "Lots" }), h("div", { class: "ps-step" }, h("button", { type: "button", "data-rs": "lots:-1", text: "−" }),
          h("span", { class: "num", text: `${st.lots} lot${st.lots === 1 ? "" : "s"}` }), h("button", { type: "button", "data-rs": "lots:1", text: "+" })))),
      h("div", { class: "ps-act" }, h("button", { type: "button", class: "ps-buy", "data-rs": "buy", text: `Buy ${nf0.format(plan.strike)} ${plan.option}` }),
        h("button", { type: "button", "data-rs": "skip", style: "flex:0 0 auto", text: "Skip" })));
  } else if (p && v.ready && v.plan_error) {
    parts.push(h("div", { class: "ps-pdb-head" }, h("b", { text: "Entry due" })), h("div", { class: "ps-banner bad", text: v.plan_error }));
  } else if (p && mark) {
    parts.push(h("div", { class: "ps-pdb-head" }, h("b", { text: name }), h("span", { class: "ps-tag", text: mark.what === "skipped" ? "SKIPPED" : mark.what === "bought" ? "TAKEN" : "NOT PLACED" })),
      h("p", { class: "muted", text: mark.what === "refused" ? `The ${p.signal.slice(11)} signal was not placed: ${mark.why}` : `The ${p.signal.slice(11)} signal is ${mark.what}.` }));
  } else if (p) {
    parts.push(h("div", { class: "ps-pdb-head" }, h("b", { text: name }), h("span", { class: "ps-tag", text: `WAITING · ${p.side > 0 ? "CE" : "PE"}` })),
      h("p", { class: "muted", text: `${p.side > 0 ? "Buy" : "Sell-short"} signal on the ${p.signal.slice(11)} candle: entry ${how(p)} (${p.left} candle${p.left === 1 ? "" : "s"} left). Now ${f2(v.spot)}.` }));
  } else if (today) {
    parts.push(h("div", { class: "ps-pdb-head" }, h("b", { text: name }), h("span", { class: "ps-tag", text: "WATCHING" })),
      h("p", { class: "muted", text: today.sim_open ? "The backtest would still be in a trade from an earlier signal: waiting for it to end, as Backtest does." : `Watching ${st.timeframe} candles (last finished ${today.bar.slice(11)}). ${today.text}` }));
  }
  parts.push(h("div", { class: "ps-pdb-how" },
    h("div", { class: "row between" }, h("span", { class: "lbl", text: "How it trades" }), h("button", { type: "button", class: "link", "data-rs": "advanced", text: "Strategy and times…" })),
    h("div", { class: "row" }, ...(v.underlyings || ["NIFTY", "BANKNIFTY"]).map((u) =>
      h("button", { type: "button", class: "ps-chk", "data-rs": "under:" + u, "aria-pressed": String(under === u), text: u }))),
    h("div", { class: "row between", style: "margin-top:6px" }, h("span", { class: "muted", text: "Strike" }),
      h("div", { class: "seg small" }, ...ER_OFFSETS.map(([k, t]) => h("button", { type: "button", "data-rs": "offset:" + k, "aria-pressed": String(st.offset === k), text: t })))),
    h("div", { class: "row between", style: "margin-top:6px" }, h("span", { class: "muted", text: "When the entry is due" }),
      h("div", { class: "seg small" }, ...[["show", "Only show"], ["ask", "Ask me"], ["auto", "Place by itself"]].map(([k, t]) => h("button", { type: "button", "data-rs": "when:" + k, "aria-pressed": String(st.when === k), text: t })))),
    st.live_auto ? h("div", { class: "ps-banner warn" }, "Live trades are placed by itself when Pro Scalper is armed for live. ", h("button", { type: "button", class: "link", "data-rs": "live_off", text: "Switch off" })) : null,
    h("p", { class: "hint", text: `Buy side buys a CE, Sell-short side buys a PE. ${st.timeframe} candles, entries ${st.start}–${st.last_entry}, out by ${st.square_off}. Same signals and levels as Backtest on the index. Test it there first.` })));
  box.replaceChildren(...parts.filter(Boolean));
}

function rsAdvanced() {
  const v = S.rs;
  if (!v) return;
  const st = v.settings;
  const time = (name, label) => h("label", {}, label, h("input", { type: "time", name, value: st[name], min: "09:15", max: "15:30" }));
  const pick = (name, label, options) => h("label", {}, label, h("select", { name }, options.map(([k, t]) => h("option", { value: k, text: t, selected: String(st[name]) === k }))));
  const form = h("form", { method: "dialog" },
    (v.strategies || []).length ? null : h("p", { class: "hint warn", text: "Build a strategy on the Strategies tab first." }),
    h("div", { class: "grid2" },
      pick("strategy", "Strategy", (v.strategies || []).map((s) => [s.key, s.name + (s.shorts ? " (Buy + Sell short)" : "")])),
      pick("timeframe", "Candle size", (v.timeframes || []).map((k) => [k, k])),
      time("start", "Entries from"), time("last_entry", "No new entry from"), time("square_off", "Square off at")));
  dialog("My strategy settings", [form], "Save", true).then((ok) => {
    if (!ok) return;
    const f = /** @type {any} */ (form);
    saveRs({ strategy: f.strategy.value, timeframe: f.timeframe.value, start: f.start.value, last_entry: f.last_entry.value, square_off: f.square_off.value }, "Saved.");
  });
}

// -- the tab's life -------------------------------------------------------------------------------------------------------

/** First open: build the screen and load it. */
export async function mount(host, mode = "paper") {
  if (S.host) { modeChanged(mode); show(); return; }
  S.mode = mode;
  if (!document.querySelector('link[href="/static/scalper.css"]')) document.head.append(h("link", { rel: "stylesheet", href: "/static/scalper.css" }));
  S.host = host;
  build(host);
  onStatus((s) => { S.stream = s; paintStream(); });
  paintSegs(); paintInputs();
  show();
  await loadUnderlyings();
  await Promise.all([loadView(), loadChain(true), loadPdb(), loadEr(), loadRs()]);
}

export function show() {
  if (S.shown) return;
  S.shown = true; S.subKeys = "";
  follow();
  S.timers.push(setInterval(() => { if (!document.hidden) loadView(); }, 1500));
  S.timers.push(setInterval(pollPrices, 3000));
  S.timers.push(setInterval(() => { if (!document.hidden) loadPdb(); }, 15000));
  S.timers.push(setInterval(() => { if (!document.hidden) loadEr(); }, 5000));
  S.timers.push(setInterval(() => { if (!document.hidden) loadRs(); }, 5000));
  if (S.chain) loadChart();
  loadView();
}

export function hide() {
  S.shown = false;
  S.timers.forEach(clearInterval); S.timers = [];
  S.unsubs.forEach((u) => u()); S.unsubs = []; S.subKeys = "";
}
