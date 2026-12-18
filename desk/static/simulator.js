// @ts-check
// Option Simulator: an index option chain at any past minute, positions built from it, and their payoff. Step the
// clock, add legs in any expiry, close some lots, and see the P&L at expiry and on a chosen date. The desk does the
// pricing (desk/simulator.py); nothing here places an order.

const TOKEN = /** @type {HTMLMetaElement|null} */ (document.querySelector('meta[name="desk-token"]'))?.content || "";
const SVGNS = "http://www.w3.org/2000/svg";
const STORE = "desk.simulator.v1";
const UNDERLYINGS = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX", "BANKEX"];
const BACK = [["prev_day", "« Day"], ["sod", "Start"], ["-2h", "−2h"], ["-30m", "−30m"], ["-15m", "−15m"], ["-5m", "−5m"], ["-1m", "−1m"]];
const AHEAD = [["+1m", "1m+"], ["+5m", "5m+"], ["+15m", "15m+"], ["+30m", "30m+"], ["+2h", "2h+"], ["eod", "Close"], ["next_day", "Day »"]];
const SRC = { real: "1-min history", kite: "Kite", recorded: "recorded", bhavcopy: "NSE close", model: "model", expired: "settled" };
const SRC_SHORT = { real: "real", kite: "Kite", recorded: "rec", bhavcopy: "close", model: "model", expired: "settled" };
const nf0 = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
const nf2 = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

/** @param {string} tag @param {Record<string, any>} [attrs] @param {...any} kids */
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "value") /** @type {any} */ (el).value = v;
    else if (k === "checked") /** @type {any} */ (el).checked = !!v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat()) if (c != null && c !== false) el.append(c.nodeType ? c : document.createTextNode(String(c)));
  return el;
}

/** @param {string} tag @param {Record<string, any>} [attrs] @param {any} [text] */
function s(tag, attrs = {}, text) {
  const el = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v != null) el.setAttribute(k, String(v));
  if (text != null) el.textContent = String(text);
  return el;
}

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

const rupees = (v) => v == null ? "—" : (v < 0 ? "−₹" : "₹") + nf0.format(Math.abs(v));
const signed = (v) => v == null ? "—" : (v > 0 ? "+" : v < 0 ? "−" : "") + nf2.format(Math.abs(v));
const cls = (v) => v > 0 ? "up" : v < 0 ? "down" : "";
const pad = (n) => String(n).padStart(2, "0");
const shortDate = (iso) => new Date(iso + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "2-digit" }).toUpperCase();
const dayMonth = (iso) => new Date(iso.slice(0, 10) + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" });
/** 12,34,567 as 12.3L, 2,45,00,000 as 2.45Cr, 45,600 as 45.6K. */
function compact(v) {
  const a = Math.abs(v), sign = v < 0 ? "−" : "";
  if (a >= 1e7) return sign + (a / 1e7).toFixed(2) + "Cr";
  if (a >= 1e5) return sign + (a / 1e5).toFixed(1) + "L";
  if (a >= 1e3) return sign + (a / 1e3).toFixed(1) + "K";
  return sign + String(Math.round(a));
}
const clockOf = (at) => at ? at.slice(11, 16) : "";
const newId = () => Math.random().toString(36).slice(2, 10);

function lastClose() {
  const now = new Date();
  const ist = new Date(now.getTime() + (now.getTimezoneOffset() + 330) * 60000);
  return `${ist.getFullYear()}-${pad(ist.getMonth() + 1)}-${pad(ist.getDate())}T15:29`;
}

const S = {
  root: /** @type {HTMLElement|null} */ (null), shown: false, busy: false, timer: 0, histTimer: 0,
  underlying: "NIFTY", at: "", expiry: "", atm: "spot", width: 15, legs: /** @type {any[]} */ ([]), lotSize: 0, multiplier: 1,
  notes: "", target: "", targetFollows: true, ivChange: 0, spotRef: /** @type {number|null} */ (null),
  chain: /** @type {any} */ (null), result: /** @type {any} */ (null), mtm: /** @type {any} */ (null),
  view: "payoff", lower: "positions", hideChain: false, error: "", drawer: "", saved: /** @type {any[]} */ ([]),
  history: /** @type {any} */ (null), run: false, runStep: "+1m", exitPick: /** @type {Record<string, number>} */ ({}),
};

function load() {
  try {
    const raw = JSON.parse(localStorage.getItem(STORE) || "{}");
    for (const k of ["underlying", "at", "expiry", "atm", "legs", "lotSize", "multiplier", "notes", "target", "targetFollows", "ivChange"]) if (raw[k] != null) S[k] = raw[k];
  } catch (err) { /* a broken store starts fresh */ }
  if (!S.at) S.at = lastClose();
}
function persist() {
  const keep = {}; for (const k of ["underlying", "at", "expiry", "atm", "legs", "lotSize", "multiplier", "notes", "target", "targetFollows", "ivChange"]) keep[k] = S[k];
  try { localStorage.setItem(STORE, JSON.stringify(keep)); } catch (err) { /* private mode */ }
}

// -- talking to the desk -------------------------------------------------------------------------------------------

async function loadChain(step = "") {
  const q = new URLSearchParams({ underlying: S.underlying, at: S.at, step, width: String(S.width), atm: S.atm });
  if (S.expiry) q.set("expiry", S.expiry);
  const chain = await api("/sim/chain?" + q);
  S.chain = chain; S.at = chain.at; S.expiry = chain.expiry;
  if (!S.lotSize) S.lotSize = chain.lot_size;
  if (S.targetFollows || !S.target || S.target < S.at) { S.target = S.at; S.targetFollows = true; }
}

function legsBody() {
  return S.legs.map((g) => ({ id: g.id, side: g.side, lots: g.lots, kind: g.kind, strike: g.strike, expiry: g.expiry, entry: g.entry,
    entry_at: g.entry_at, exits: g.exits, on: g.on }));
}

async function analyse() {
  if (!S.legs.length) { S.result = null; S.mtm = null; return; }
  const spotChange = S.spotRef == null || !S.chain ? 0 : S.spotRef - S.chain.spot;
  S.result = await api("/sim/analyse", { method: "POST", body: { underlying: S.underlying, at: S.at, legs: legsBody(), target_at: S.target,
    iv_change: S.ivChange, spot_change: spotChange, lot_size: S.lotSize, multiplier: S.multiplier } });
  if (S.view === "mtm") await loadMtm();
}

async function loadMtm() {
  S.mtm = S.legs.length ? await api("/sim/mtm", { method: "POST", body: { underlying: S.underlying, at: S.at, legs: legsBody(), lot_size: S.lotSize, multiplier: S.multiplier } }) : null;
}

/** Run one change (a step, a new leg) and redraw; a failure shows above the page and leaves the last view. */
async function work(fn) {
  if (S.busy) return;
  S.busy = true; S.error = "";
  try { await fn(); } catch (err) { S.error = err.message || String(err); if (S.run) toggleRun(false); }
  finally { S.busy = false; persist(); render(); }
}

const move = (step) => work(async () => { await loadChain(step); await analyse(); });

// -- actions ---------------------------------------------------------------------------------------------------------

function addLeg(side, kind, row) {
  const cell = kind === "FUT" ? null : row[kind];
  const strike = kind === "FUT" ? 0 : row.strike;
  const expiry = kind === "FUT" ? S.chain.fut_expiry : S.chain.expiry;
  const entry = kind === "FUT" ? S.chain.fut : cell.ltp;
  const match = (g, sd) => g.side === sd && g.kind === kind && g.strike === strike && g.expiry === expiry && g.entry_at === S.at && !g.exits.length;
  // Selling what you just bought at this minute (or buying back what you just sold) takes a lot off that leg,
  // as a broker would, instead of adding an opposite leg that cancels it and leaves a flat payoff.
  const opposite = S.legs.find((g) => match(g, side === "B" ? "S" : "B"));
  const same = S.legs.find((g) => match(g, side));
  if (opposite) { opposite.lots -= 1; if (opposite.lots < 1) S.legs = S.legs.filter((g) => g !== opposite); }
  else if (same) same.lots += 1;
  else S.legs.push({ id: newId(), side, lots: 1, kind, strike, expiry, entry, entry_at: S.at, exits: [], on: true });
  work(analyse);
}

/** Move a position one strike up or down. Its entry price becomes the new strike's price at the minute it was entered. */
function shiftStrike(g, dir) {
  if (g.kind === "FUT" || g.exits.length) return;
  const strike = g.strike + dir * (S.chain?.step || 50);
  if (strike <= 0) return;
  work(async () => {
    const probe = { id: g.id, side: g.side, lots: g.lots, kind: g.kind, strike, expiry: g.expiry, entry: g.entry, entry_at: g.entry_at, exits: [], on: true };
    const then = await api("/sim/analyse", { method: "POST", body: { underlying: S.underlying, at: g.entry_at, legs: [probe], lot_size: S.lotSize, multiplier: S.multiplier } });
    const leg = then.legs[0];
    if (!leg || !leg.entered) throw new Error(`No ${nf0.format(strike)} ${g.kind} price at ${clockOf(g.entry_at)}.`);
    g.strike = strike; g.entry = leg.ltp;
    await analyse();
  });
}

function legResult(g) { return S.result ? S.result.legs.find((x) => x.id === g.id) : null; }

function exitLots(g, lots) {
  const r = legResult(g);
  if (!r || !r.entered || r.open < 1) return;
  g.exits.push({ lots: Math.min(lots, r.open), price: r.ltp, at: S.at });
  work(analyse);
}

function exitAll() {
  for (const g of S.legs) {
    const r = legResult(g);
    if (g.on && r && r.entered && r.open > 0) g.exits.push({ lots: r.open, price: r.ltp, at: S.at });
  }
  work(analyse);
}

function toggleRun(on = !S.run) {
  S.run = on;
  clearInterval(S.timer);
  if (on) S.timer = window.setInterval(() => {
    if (!S.shown || S.busy) return;
    if (S.chain && clockOf(S.chain.at) >= "15:29") { toggleRun(false); render(); return; }
    move(S.runStep);
  }, 1200);
  render();
}

// -- the page --------------------------------------------------------------------------------------------------------

function render() {
  if (!S.root || !S.shown) return;
  const scroll = S.root.querySelector(".sim-chain")?.scrollTop;
  S.root.replaceChildren(...[
    toolbar(), infoBar(),
    S.error ? h("div", { class: "error" }, S.error) : null,
    S.drawer === "saved" ? savedDrawer() : S.drawer === "history" ? historyDrawer() : S.drawer === "notes" ? notesDrawer() : null,
    h("div", { class: "sim-grid" + (S.hideChain ? " wide" : "") }, S.hideChain ? null : chainPanel(), rightPanel()),
    h("p", { class: "sim-note" }, "Practice only: no order is sent. Prices marked model are worked out from the index and volatility, not traded prices. "
      + "Lot size and margin are today's rules unless you change them.")].filter(Boolean));
  const box = S.root.querySelector(".sim-chain");
  if (box && scroll != null) box.scrollTop = scroll;
}

function toolbar() {
  const [day, time] = (S.at || lastClose()).split("T");
  const [hh, mm] = (time || "15:29").split(":");
  const hours = h("select", { "aria-label": "Hour", onchange: (e) => setClock(day, e.target.value, mm) },
    ...[9, 10, 11, 12, 13, 14, 15].map((x) => h("option", { value: pad(x), selected: pad(x) === hh }, pad(x))));
  const mins = h("select", { "aria-label": "Minute", onchange: (e) => setClock(day, hh, e.target.value) },
    ...Array.from({ length: 60 }, (_, x) => h("option", { value: pad(x), selected: pad(x) === mm }, pad(x))));
  return h("div", { class: "sim-panel sim-bar" },
    h("select", { "aria-label": "Index", onchange: (e) => { S.underlying = e.target.value; S.expiry = ""; S.lotSize = 0; S.legs = []; S.result = null; move(""); } },
      ...UNDERLYINGS.map((u) => h("option", { value: u, selected: u === S.underlying }, u))),
    ...BACK.map(([k, label]) => h("button", { type: "button", onclick: () => move(k), title: "Move the clock back" }, label)),
    h("span", { class: "sim-clock" },
      h("input", { type: "date", value: day, "aria-label": "Day", onchange: (e) => e.target.value && setClock(e.target.value, hh, mm) }), hours, mins),
    ...AHEAD.map(([k, label]) => h("button", { type: "button", onclick: () => move(k), title: "Move the clock on" }, label)),
    h("span", { class: "grow" }),
    h("select", { "aria-label": "Auto run step", onchange: (e) => { S.runStep = e.target.value; } },
      ...[["+1m", "1 min / step"], ["+5m", "5 min / step"], ["+15m", "15 min / step"]].map(([v, t]) => h("option", { value: v, selected: v === S.runStep }, t))),
    h("button", { type: "button", class: "sim-run", "aria-pressed": String(S.run), onclick: () => toggleRun() }, S.run ? "❚❚ Pause" : "▶ Auto run"),
    h("button", { type: "button", onclick: () => openDrawer("saved") }, "Saved"),
    h("button", { type: "button", onclick: () => openDrawer("history") }, "History data"));
}

function setClock(day, hh, mm) {
  S.at = `${day}T${hh}:${mm}`;
  move("");
}

function infoBar() {
  const c = S.chain;
  if (!c) return h("div", { class: "sim-info" }, S.busy ? "Loading…" : "");
  const chg = c.prev_close ? c.spot - c.prev_close : null;
  const openChg = c.prev_close && c.day_open ? c.day_open - c.prev_close : null;
  return h("div", { class: "sim-info" },
    h("span", {}, c.day, " ", h("b", {}, clockOf(c.at))),
    h("span", {}, "Day open: ", h("b", {}, nf2.format(c.day_open ?? 0)), openChg == null ? "" : h("span", { class: cls(openChg) }, ` (${signed(openChg)})`)),
    h("span", {}, "Spot: ", h("b", {}, nf2.format(c.spot)), chg == null ? "" : h("span", { class: cls(chg) }, ` (${signed(chg)}, ${signed(chg / c.prev_close * 100)}%)`)),
    h("span", { title: c.fut_source === "model" ? "Worked out from the index (no futures price for that day)" : "Kite futures price" },
      "Fut: ", h("b", {}, nf2.format(c.fut)), c.fut_source === "model" ? h("span", { class: "src model" }, "model") : ""),
    h("span", { title: "At-the-money strike + call − put of the chosen expiry" }, "Synthetic fut: ", h("b", {}, nf2.format(c.synth)), ` (${dayMonth(c.expiry)})`),
    h("span", { class: "src" }, "Index: " + (c.spot_source || "—")));
}

function chainPanel() {
  const c = S.chain;
  if (!c) return h("div", { class: "sim-panel" }, h("p", { class: "hint" }, S.busy ? "Loading the option chain…" : "Pick an index, day and time."));
  const held = {};
  for (const g of S.legs) if (g.expiry === c.expiry && g.kind !== "FUT") {
    const key = g.strike + g.kind; held[key] = held[key] || { B: 0, S: 0 }; held[key][g.side] += g.lots;
  }
  const maxOi = Math.max(1, ...c.rows.flatMap((r) => [r.CE.oi || 0, r.PE.oi || 0]));
  const cell = (r, kind) => {
    const x = r[kind];
    const n = held[r.strike + kind];
    const price = h("div", { class: "px" + (x.src === "model" ? " model" : ""), title: "Price from: " + (SRC[x.src] || x.src) + (x.iv ? ` · IV ${x.iv}%` : "") },
      nf2.format(x.ltp), x.delta == null ? "" : h("span", { class: "src" }, `(${x.delta})`), x.at ? h("small", {}, "at " + x.at) : null);
    const bs = h("span", { class: "bs" + (n ? " held" : "") },
      h("button", { type: "button", class: "b", title: `Buy ${r.strike} ${kind}`, onclick: () => addLeg("B", kind, r) }, n && n.B ? `${n.B}B` : "B"),
      h("button", { type: "button", class: "s", title: `Sell ${r.strike} ${kind}`, onclick: () => addLeg("S", kind, r) }, n && n.S ? `${n.S}S` : "S"));
    return h("td", { class: "opt " + kind.toLowerCase() + ((kind === "CE" ? r.strike < c.spot : r.strike > c.spot) ? " itm" : "") },
      h("div", { class: "cellrow" }, kind === "CE" ? [bs, price] : [price, bs]));
  };
  const oiCell = (x, kind) => h("td", { class: "oi" }, x.oi ? compact(x.oi) : "—",
    x.oi_chg ? h("small", { class: cls(x.oi_chg) }, (x.oi_chg > 0 ? "+" : "") + compact(x.oi_chg)) : null,
    x.oi ? h("i", { class: kind === "CE" ? "oi-ce" : "oi-pe", style: `width:${Math.round(x.oi / maxOi * 100)}%` }) : null);
  const ceShare = c.oi_ce && c.oi_pe ? c.oi_ce / (c.oi_ce + c.oi_pe) * 100 : 50;
  const atmRadio = (v, label) => h("label", {}, h("input", { type: "radio", name: "sim-atm", checked: S.atm === v, onchange: () => { S.atm = v; move(""); } }), label);
  const table = h("table", {},
    h("thead", {}, h("tr", {}, h("th", {}, "Call LTP (Δ)"), h("th", {}, "Call OI"), h("th", {}, "IV"), h("th", {}, "Strike"), h("th", {}, "Put OI"), h("th", {}, "Put LTP (Δ)"))),
    h("tbody", {}, ...c.rows.map((r) => h("tr", { class: r.atm ? "atm" : "", "data-strike": r.strike },
      cell(r, "CE"), oiCell(r.CE, "CE"), h("td", {}, r.iv ?? "—"), h("td", { class: "k" }, nf0.format(r.strike), r.atm ? h("small", {}, "ATM") : null),
      oiCell(r.PE, "PE"), cell(r, "PE")))));
  const exp = h("div", { class: "list" }, ...c.expiries.map((e) => h("button", { type: "button", "aria-pressed": String(e.date === c.expiry),
    onclick: () => { S.expiry = e.date; move(""); } }, shortDate(e.date), h("small", {}, `${e.label ? e.label + ": " : ""}${e.dte} DTE`))));
  const panel = h("div", { class: "sim-panel" },
    h("div", { class: "sim-head" }, h("h3", {}, `Option chain (${shortDate(c.expiry)})`),
      h("span", {}, h("button", { type: "button", class: "link", onclick: () => { S.width = S.width >= 30 ? 10 : S.width + 10; move(""); } }, `Strikes: ±${S.width}`),
        h("button", { type: "button", class: "link", onclick: () => { addLeg("B", "FUT", null); } }, "+ Futures"),
        h("button", { type: "button", class: "link", onclick: () => { S.hideChain = true; render(); } }, "Hide"))),
    h("div", { class: "sim-exp" },
      h("button", { type: "button", class: "link", "aria-label": "Earlier expiries", onclick: () => { exp.scrollBy({ left: -160, behavior: "smooth" }); } }, "‹"),
      exp,
      h("button", { type: "button", class: "link", "aria-label": "Later expiries", onclick: () => { exp.scrollBy({ left: 160, behavior: "smooth" }); } }, "›")),
    h("div", { class: "sim-facts" },
      h("span", {}, "ATM IV: ", h("b", {}, c.atm_iv ?? "—")),
      h("span", {}, "ATM:", atmRadio("spot", "Spot"), atmRadio("fut", "Fut"), atmRadio("synth", "Synthetic")),
      h("span", {}, "Straddle: ", h("b", {}, nf2.format(c.straddle))),
      h("span", {}, "PCR: ", h("b", {}, c.pcr ?? "—")),
      c.oi_ce ? h("span", { title: "Open interest of the strikes shown: calls (red) and puts (green)" },
        compact(c.oi_ce), h("span", { class: "oi-bar" }, h("i", { class: "oi-ce", style: `width:${ceShare}%` }), h("i", { class: "oi-pe", style: `width:${100 - ceShare}%` })),
        compact(c.oi_pe)) : h("span", { class: "src" }, "OI: needs 1-minute history"),
      h("span", {}, "Max pain: ", h("b", {}, c.max_pain ? nf0.format(c.max_pain) : "—"))),
    h("div", { class: "sim-chain" }, table),
    h("p", { class: "sim-note" }, "Prices: " + c.sources.map((x) => SRC[x] || x).join(", ") + ". Model volatility: " + c.volatility
      + (c.sources.includes("model") ? ". Italic prices are model prices." : ".")));
  requestAnimationFrame(() => {
    const box = panel.querySelector(".sim-chain");
    const atm = panel.querySelector("tr.atm");
    if (box && atm && !box.dataset.placed) { box.scrollTop = /** @type {HTMLElement} */ (atm).offsetTop - box.clientHeight / 2; box.dataset.placed = "1"; }
  });
  return panel;
}

function rightPanel() {
  const r = S.result;
  const stat = (label, value, extra, klass) => h("span", {}, label, h("b", { class: klass || "" }, value, extra ? h("small", {}, " " + extra) : null));
  const pct = (v) => v == null ? "" : `(${v}%)`;
  const stats = r ? h("div", { class: "sim-stats" },
    stat("Est. margin", rupees(r.margin)),
    stat("P&L", rupees(r.pnl), pct(r.pnl_pct), cls(r.pnl)),
    stat("Max profit", r.unlimited_profit ? "Unlimited" : rupees(r.max_profit), pct(r.max_profit_pct), "up"),
    stat("Max loss", r.unlimited_loss ? "Unlimited" : rupees(r.max_loss), pct(r.max_loss_pct), "down"),
    stat("Risk : reward", r.rr ? `1 : ${r.rr}` : "—"),
    stat("Chance of profit", r.pop == null ? "—" : r.pop + "%"),
    stat(r.credit ? "Net credit" : "Net debit", rupees(Math.abs(r.net))),
    stat("Breakevens", r.breakevens.length ? r.breakevens.map((b) => nf0.format(b)).join(" – ") : "—")) : null;
  const views = h("div", { class: "sim-tabs" },
    ...[["payoff", "Payoff"], ["mtm", "P&L over time"], ["oi", "OI by strike"]].map(([k, t]) => h("button", { type: "button", "aria-pressed": String(S.view === k),
      onclick: () => { S.view = k; if (k === "mtm") work(loadMtm); else render(); } }, t)),
    h("span", { class: "grow" }),
    S.hideChain ? h("button", { type: "button", class: "link", onclick: () => { S.hideChain = false; render(); } }, "Show chain") : null);
  let body;
  if (S.view === "oi") body = oiChart();
  else if (!r) body = h("p", { class: "hint" }, "Buy (B) or sell (S) from the chain to build positions. Step the clock to see them move.");
  else body = S.view === "mtm" ? mtmChart() : [r.flat ? h("p", { class: "hint" }, r.legs.some((x) => x.entered)
    ? "These positions cancel each other (same option bought and sold), so the payoff is flat at the booked P&L."
    : "No position is open at this minute: your entries are later in the day. Step forward to see them.") : null, payoffBlock()];
  return h("div", { class: "sim-panel" }, views, stats, body, r ? lowerBlock() : null);
}

function payoffBlock() {
  const r = S.result, c = S.chain;
  const [tday, ttime] = S.target.split("T");
  const [th, tm] = (ttime || "15:29").split(":");
  const setTarget = (day, hh, mm) => { S.target = `${day}T${hh}:${mm}`; S.targetFollows = S.target === S.at; work(analyse); };
  const ref = S.spotRef ?? c.spot;
  const refPct = (ref - c.spot) / c.spot * 100;
  return h("div", {},
    h("div", { class: "legend" },
      h("span", {}, h("i", { style: "border-color:var(--good)" }), `At expiry (${dayMonth(r.near_expiry || c.expiry)})`),
      h("span", {}, h("i", { style: "border-color:var(--sim-target);border-top-style:dashed" }), `On target (${dayMonth(r.target_at)} ${clockOf(r.target_at)})`)),
    payoffChart(),
    h("div", { class: "sim-ctrl" },
      h("span", { class: "step" }, "Change IV:",
        h("button", { type: "button", onclick: () => { S.ivChange -= 1; work(analyse); } }, "−"),
        h("b", {}, `${S.ivChange > 0 ? "+" : ""}${S.ivChange}%`),
        h("button", { type: "button", onclick: () => { S.ivChange += 1; work(analyse); } }, "+")),
      h("span", { class: "step" }, "Target on:",
        h("input", { type: "date", value: tday, min: S.at.slice(0, 10), max: r.near_expiry || undefined, onchange: (e) => e.target.value && setTarget(e.target.value, th, tm) }),
        h("select", { onchange: (e) => setTarget(tday, e.target.value, tm) }, ...[9, 10, 11, 12, 13, 14, 15].map((x) => h("option", { value: pad(x), selected: pad(x) === th }, pad(x)))),
        h("select", { onchange: (e) => setTarget(tday, th, e.target.value) }, ...Array.from({ length: 12 }, (_, x) => pad(x * 5)).concat(tm && Number(tm) % 5 ? [tm] : [])
          .map((x) => h("option", { value: x, selected: x === tm }, x))),
        S.targetFollows ? null : h("button", { type: "button", class: "link", onclick: () => { S.target = S.at; S.targetFollows = true; work(analyse); } }, "Now")),
      h("span", { class: "step" }, "Change spot:",
        h("button", { type: "button", onclick: () => { S.spotRef = ref - c.step; work(analyse); } }, "−"),
        h("input", { class: "num", type: "number", value: Math.round(ref), onchange: (e) => { S.spotRef = Number(e.target.value) || null; work(analyse); } }),
        h("button", { type: "button", onclick: () => { S.spotRef = ref + c.step; work(analyse); } }, "+"),
        h("span", { class: cls(refPct) }, `${refPct.toFixed(1)}%`),
        S.spotRef != null ? h("button", { type: "button", class: "link", onclick: () => { S.spotRef = null; work(analyse); } }, "Reset") : null)),
    S.spotRef != null || !S.targetFollows || S.ivChange
      ? h("p", { class: "sim-note" }, `P&L if the index is at ${nf0.format(r.ref_spot)} on ${dayMonth(r.target_at)} ${clockOf(r.target_at)}`
        + (S.ivChange ? ` with IV ${S.ivChange > 0 ? "+" : ""}${S.ivChange}` : "") + ": ", h("b", { class: cls(r.projected) }, rupees(r.projected))) : null);
}

/** Line chart helper: x/y scales over the given ranges inside a padded box. */
function frame(width, height, xs, ys) {
  const pad = { l: 56, r: 12, t: 14, b: 24 };
  let [y0, y1] = [Math.min(...ys, 0), Math.max(...ys, 0)];
  if (y0 === y1) { y0 -= 1; y1 += 1; }
  const span = y1 - y0; y0 -= span * 0.06; y1 += span * 0.06;
  const [x0, x1] = [Math.min(...xs), Math.max(...xs)];
  const X = (x) => pad.l + (x - x0) / ((x1 - x0) || 1) * (width - pad.l - pad.r);
  const Y = (y) => pad.t + (y1 - y) / (y1 - y0) * (height - pad.t - pad.b);
  return { pad, X, Y, x0, x1, y0, y1 };
}

function ticks(lo, hi, n) {
  const raw = (hi - lo) / n; const mag = Math.pow(10, Math.floor(Math.log10(raw || 1)));
  const step = [1, 2, 2.5, 5, 10].map((k) => k * mag).find((k) => (hi - lo) / k <= n) || raw;
  const out = []; for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) out.push(Math.round(v * 100) / 100);
  return out;
}

function payoffChart() {
  const r = S.result, W = 720, H = 300;
  const pts = r.payoff;
  const xs = pts.map((p) => p.spot), ys = pts.flatMap((p) => [p.expiry, p.target]);
  const f = frame(W, H, xs, ys);
  const svg = s("svg", { class: "sim-chart", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Payoff chart" });
  const zero = f.Y(0);
  // Profit and loss areas under the expiry line, clipped above and below zero.
  const path = pts.map((p, i) => `${i ? "L" : "M"}${f.X(p.spot).toFixed(1)},${f.Y(p.expiry).toFixed(1)}`).join("");
  const area = `${path}L${f.X(f.x1)},${zero}L${f.X(f.x0)},${zero}Z`;
  const above = s("clipPath", { id: "sim-above" }), below = s("clipPath", { id: "sim-below" });
  above.append(s("rect", { x: 0, y: 0, width: W, height: Math.max(zero, 0) }));
  below.append(s("rect", { x: 0, y: zero, width: W, height: Math.max(H - zero, 0) }));
  const defs = s("defs"); defs.append(above, below); svg.append(defs);
  for (const v of ticks(f.y0, f.y1, 5)) {
    svg.append(s("line", { x1: f.pad.l, x2: W - f.pad.r, y1: f.Y(v), y2: f.Y(v), stroke: "var(--line)" }),
      s("text", { x: f.pad.l - 6, y: f.Y(v) + 3, "text-anchor": "end" }, nf0.format(v)));
  }
  for (const v of ticks(f.x0, f.x1, 7)) svg.append(s("text", { x: f.X(v), y: H - 6, "text-anchor": "middle" }, nf0.format(v)));
  for (const band of r.sigma) {
    if (band.level < f.x0 || band.level > f.x1) continue;
    const x = f.X(band.level);
    svg.append(s("line", { x1: x, x2: x, y1: f.pad.t, y2: H - f.pad.b, stroke: "var(--muted)", "stroke-dasharray": "4 4", "stroke-width": 0.8 }),
      s("text", { x: x + 3, y: f.pad.t + 9 }, `${band.k > 0 ? "+" : "−"}${Math.abs(band.k)}σ`));
  }
  svg.append(s("path", { d: area, fill: "var(--good)", opacity: 0.18, "clip-path": "url(#sim-above)" }),
    s("path", { d: area, fill: "var(--bad)", opacity: 0.18, "clip-path": "url(#sim-below)" }),
    s("line", { x1: f.pad.l, x2: W - f.pad.r, y1: zero, y2: zero, stroke: "var(--line-strong)" }),
    s("path", { d: path, fill: "none", stroke: "var(--text2)", "stroke-width": 1.6 }),
    s("path", { d: pts.map((p, i) => `${i ? "L" : "M"}${f.X(p.spot).toFixed(1)},${f.Y(p.target).toFixed(1)}`).join(""), fill: "none",
      stroke: "var(--sim-target)", "stroke-width": 1.6, "stroke-dasharray": "6 4" }));
  const spotX = f.X(r.spot);
  svg.append(s("line", { x1: spotX, x2: spotX, y1: f.pad.t, y2: H - f.pad.b, stroke: "var(--s2)", "stroke-width": 1 }),
    s("text", { x: spotX, y: f.pad.t - 3, "text-anchor": "middle", fill: "var(--s2)" }, `Spot ${nf0.format(r.spot)}`));
  if (r.ref_spot !== r.spot && r.ref_spot >= f.x0 && r.ref_spot <= f.x1) {
    const x = f.X(r.ref_spot);
    svg.append(s("line", { x1: x, x2: x, y1: f.pad.t, y2: H - f.pad.b, stroke: "var(--sim-target)", "stroke-dasharray": "2 3" }));
  }
  hover(svg, f, W, H, (x) => {
    const at = f.x0 + (x - f.pad.l) / (W - f.pad.l - f.pad.r) * (f.x1 - f.x0);
    let best = pts[0]; for (const p of pts) if (Math.abs(p.spot - at) < Math.abs(best.spot - at)) best = p;
    const move = (best.spot - r.spot) / r.spot * 100;
    return { x: f.X(best.spot), lines: [`Index at ${nf0.format(best.spot)} (${move >= 0 ? "+" : ""}${move.toFixed(2)}%)`,
      `Expiry ${dayMonth(r.near_expiry || S.chain.expiry)}: ${rupees(best.expiry)}`, `Target ${dayMonth(r.target_at)}: ${rupees(best.target)}`] };
  });
  return svg;
}

/** Crosshair and a tooltip box that follows the pointer. ``at(x)`` gives the snapped x and the lines to show. */
function hover(svg, f, W, H, at) {
  const line = s("line", { y1: f.pad.t, y2: H - f.pad.b, stroke: "var(--text2)", "stroke-width": 0.7, visibility: "hidden" });
  const tip = s("g", { class: "tip", visibility: "hidden" });
  svg.append(line, tip);
  const show = (evt) => {
    const box = svg.getBoundingClientRect();
    const x = (evt.clientX - box.left) / box.width * W;
    if (x < f.pad.l || x > W - f.pad.r) { line.setAttribute("visibility", "hidden"); tip.setAttribute("visibility", "hidden"); return; }
    const got = at(x);
    line.setAttribute("x1", got.x); line.setAttribute("x2", got.x); line.setAttribute("visibility", "visible");
    tip.replaceChildren();
    const width = Math.max(...got.lines.map((t) => t.length)) * 6.2 + 16, height = got.lines.length * 15 + 8;
    const left = got.x + width + 10 > W ? got.x - width - 8 : got.x + 8;
    tip.append(s("rect", { x: left, y: f.pad.t + 6, width, height, rx: 6 }));
    got.lines.forEach((t, i) => tip.append(s("text", { x: left + 8, y: f.pad.t + 21 + i * 15 }, t)));
    tip.setAttribute("visibility", "visible");
  };
  svg.addEventListener("pointermove", show);
  svg.addEventListener("pointerleave", () => { line.setAttribute("visibility", "hidden"); tip.setAttribute("visibility", "hidden"); });
}

function mtmChart() {
  const pts = S.mtm ? S.mtm.points : [];
  if (pts.length < 2) return h("p", { class: "hint" }, S.busy ? "Working out the P&L over time…" : "Step the clock past the first entry to see the P&L over time.");
  const W = 720, H = 300;
  const f = frame(W, H, pts.map((_, i) => i), pts.map((p) => p.pnl));
  const svg = s("svg", { class: "sim-chart", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "P&L over time" });
  for (const v of ticks(f.y0, f.y1, 5)) svg.append(s("line", { x1: f.pad.l, x2: W - f.pad.r, y1: f.Y(v), y2: f.Y(v), stroke: "var(--line)" }),
    s("text", { x: f.pad.l - 6, y: f.Y(v) + 3, "text-anchor": "end" }, nf0.format(v)));
  const every = Math.max(1, Math.ceil(pts.length / 6));
  pts.forEach((p, i) => { if (i % every === 0) svg.append(s("text", { x: f.X(i), y: H - 6, "text-anchor": "middle" }, `${dayMonth(p.at)} ${clockOf(p.at)}`)); });
  svg.append(s("line", { x1: f.pad.l, x2: W - f.pad.r, y1: f.Y(0), y2: f.Y(0), stroke: "var(--line-strong)" }),
    s("path", { d: pts.map((p, i) => `${i ? "L" : "M"}${f.X(i).toFixed(1)},${f.Y(p.pnl).toFixed(1)}`).join(""), fill: "none", stroke: "var(--accent)", "stroke-width": 1.7 }));
  hover(svg, f, W, H, (x) => {
    const i = Math.max(0, Math.min(pts.length - 1, Math.round((x - f.pad.l) / (W - f.pad.l - f.pad.r) * (pts.length - 1))));
    return { x: f.X(i), lines: [`${dayMonth(pts[i].at)} ${clockOf(pts[i].at)}`, `P&L ${rupees(pts[i].pnl)}`, `Index ${nf2.format(pts[i].spot)}`] };
  });
  const best = Math.max(...pts.map((p) => p.pnl)), worst = Math.min(...pts.map((p) => p.pnl));
  return h("div", {}, svg, h("p", { class: "sim-note" }, `Best ${rupees(best)}, worst ${rupees(worst)} between the first entry and now (closed lots counted at their exit).`));
}

function oiChart() {
  const c = S.chain;
  const rows = c ? c.rows.filter((r) => r.CE.oi || r.PE.oi) : [];
  if (!rows.length) return h("p", { class: "hint" }, "Open interest comes with the 1-minute history (NIFTY, SENSEX). Download it under History data.");
  const W = 720, H = 300;
  const f = frame(W, H, rows.map((r) => r.strike), rows.flatMap((r) => [r.CE.oi || 0, r.PE.oi || 0]));
  const svg = s("svg", { class: "sim-chart", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Open interest by strike" });
  const bw = Math.max(2, (f.X(rows[1]?.strike ?? rows[0].strike + c.step) - f.X(rows[0].strike)) / 2.6);
  for (const v of ticks(0, f.y1, 4)) svg.append(s("line", { x1: f.pad.l, x2: W - f.pad.r, y1: f.Y(v), y2: f.Y(v), stroke: "var(--line)" }),
    s("text", { x: f.pad.l - 6, y: f.Y(v) + 3, "text-anchor": "end" }, nf0.format(v / 1e5) + "L"));
  for (const r of rows) {
    const x = f.X(r.strike);
    svg.append(s("rect", { x: x - bw, y: f.Y(r.CE.oi || 0), width: bw, height: f.Y(0) - f.Y(r.CE.oi || 0), fill: "var(--bad)", opacity: 0.75 }),
      s("rect", { x, y: f.Y(r.PE.oi || 0), width: bw, height: f.Y(0) - f.Y(r.PE.oi || 0), fill: "var(--good)", opacity: 0.75 }));
  }
  for (const v of ticks(f.x0, f.x1, 7)) svg.append(s("text", { x: f.X(v), y: H - 6, "text-anchor": "middle" }, nf0.format(v)));
  const spotX = f.X(c.spot);
  svg.append(s("line", { x1: spotX, x2: spotX, y1: f.pad.t, y2: H - f.pad.b, stroke: "var(--s2)" }));
  return h("div", {}, h("div", { class: "legend" }, h("span", {}, h("i", { style: "border-color:var(--bad)" }), "Calls"), h("span", {}, h("i", { style: "border-color:var(--good)" }), "Puts")), svg);
}

function lowerBlock() {
  const tabs = h("div", { class: "sim-tabs" },
    ...[["positions", "Positions"], ["greeks", "Greeks"], ["table", "Target P&L"]].map(([k, t]) => h("button", { type: "button", "aria-pressed": String(S.lower === k),
      onclick: () => { S.lower = k; render(); } }, t)),
    h("span", { class: "grow" }),
    h("button", { type: "button", class: "link", onclick: () => openDrawer("notes") }, S.notes ? "Notes ✓" : "Add notes"),
    h("button", { type: "button", class: "link", onclick: exitAll }, "Exit all"),
    h("button", { type: "button", class: "link", onclick: () => { S.legs = []; S.result = null; S.mtm = null; persist(); render(); } }, "Clear"));
  const body = S.lower === "greeks" ? greeksTable() : S.lower === "table" ? targetTable() : positionsTable();
  return h("div", {}, tabs, body, footer());
}

function positionsTable() {
  const expiries = (S.chain?.expiries || []).map((e) => e.date);
  const rows = S.legs.map((g) => {
    const r = legResult(g) || { ltp: g.entry, open: 0, closed: 0, pnl: 0, entered: false, src: "", delta: null };
    const open = r.entered ? r.open : g.lots - g.exits.reduce((a, x) => a + x.lots, 0);
    const pick = Math.min(S.exitPick[g.id] || open, open) || 1;
    const options = expiries.includes(g.expiry) ? expiries : [g.expiry, ...expiries];
    return h("tr", { class: !g.on ? "off" : !r.entered ? "later" : "" },
      h("td", {}, h("input", { type: "checkbox", checked: g.on, title: "Count this position", onchange: (e) => { g.on = e.target.checked; work(analyse); } })),
      h("td", {}, h("button", { type: "button", class: g.side === "B" ? "side-b" : "side-s", title: "Switch buy / sell",
        onclick: () => { g.side = g.side === "B" ? "S" : "B"; work(analyse); } }, g.side)),
      h("td", {}, h("input", { class: "lots", type: "number", min: 1, value: g.lots, "aria-label": "Lots",
        onchange: (e) => { const v = Math.max(1, Math.round(Number(e.target.value) || 1)); g.lots = Math.max(v, g.exits.reduce((a, x) => a + x.lots, 0)); work(analyse); } })),
      h("td", {}, nf0.format(open * S.lotSize * S.multiplier)),
      h("td", { title: g.entry_at }, `${dayMonth(g.entry_at)}, ${clockOf(g.entry_at)}`),
      h("td", {}, g.kind === "FUT" ? "FUT" : h("span", { class: "step strike" },
        h("button", { type: "button", disabled: g.exits.length > 0, "aria-label": "Lower strike",
          title: g.exits.length ? "Some lots are closed: add a new position instead" : "Move to the next lower strike", onclick: () => shiftStrike(g, -1) }, "−"),
        `${nf0.format(g.strike)} ${g.kind}`,
        h("button", { type: "button", disabled: g.exits.length > 0, "aria-label": "Higher strike",
          title: g.exits.length ? "Some lots are closed: add a new position instead" : "Move to the next higher strike", onclick: () => shiftStrike(g, 1) }, "+"))),
      h("td", {}, h("select", { "aria-label": "Expiry", onchange: (e) => { g.expiry = e.target.value; work(analyse); } },
        ...options.map((d) => h("option", { value: d, selected: d === g.expiry }, shortDate(d))))),
      h("td", {}, h("input", { class: "price", type: "number", step: "0.05", value: g.entry, "aria-label": "Entry price",
        onchange: (e) => { g.entry = Math.max(0, Number(e.target.value) || 0); work(analyse); } })),
      h("td", {}, r.entered ? nf2.format(r.ltp) : "—", r.src ? h("span", { class: "src" + (r.src === "model" ? " model" : ""), title: "Price from: " + (SRC[r.src] || r.src) }, SRC_SHORT[r.src] || r.src) : null),
      h("td", {}, r.delta ?? "—"),
      h("td", { class: cls(r.pnl) }, rupees(r.pnl), r.closed ? h("span", { class: "src" }, ` (${r.closed} closed)`) : null),
      h("td", {}, open > 0 && r.entered ? h("span", { class: "step" },
        h("select", { "aria-label": "Lots to exit", onchange: (e) => { S.exitPick[g.id] = Number(e.target.value); } },
          ...Array.from({ length: open }, (_, i) => h("option", { value: i + 1, selected: i + 1 === pick }, String(i + 1)))),
        h("button", { type: "button", class: "link", title: "Close these lots at the price now", onclick: () => exitLots(g, pick) }, "Exit"))
        : h("span", { class: "src" }, r.entered ? "closed" : "later")),
      h("td", {}, h("button", { type: "button", class: "link", title: "Remove", "aria-label": "Remove", onclick: () => { S.legs = S.legs.filter((x) => x !== g); work(analyse); } }, "✕")));
  });
  return h("div", { class: "sim-pos" }, h("table", {},
    h("thead", {}, h("tr", {}, ...["", "", "Lots", "Qty", "Entered", "Strike", "Expiry", "Entry", "LTP", "Delta", "P&L", "Lots exit", ""].map((t) => h("th", {}, t)))),
    h("tbody", {}, ...rows)));
}

function greeksTable() {
  const r = S.result;
  const byId = Object.fromEntries(r.greeks.legs.map((x) => [x.id, x]));
  return h("div", { class: "sim-pos" }, h("table", {},
    h("thead", {}, h("tr", {}, ...["Position", "IV", "Delta", "Gamma", "Theta (₹/day)", "Vega (₹/IV pt)"].map((t) => h("th", {}, t)))),
    h("tbody", {}, ...S.legs.filter((g) => g.on).map((g) => {
      const x = byId[g.id] || {}; const l = legResult(g) || {};
      return h("tr", {}, h("td", {}, `${g.side} ${g.kind === "FUT" ? "FUT" : nf0.format(g.strike) + " " + g.kind} ${shortDate(g.expiry)}`), h("td", {}, l.iv ?? "—"),
        h("td", {}, x.delta ?? "—"), h("td", {}, x.gamma ?? "—"), h("td", {}, x.theta ?? "—"), h("td", {}, x.vega ?? "—"));
    }), h("tr", {}, h("td", {}, h("b", {}, "Total")), h("td", {}, ""), ...["delta", "gamma", "theta", "vega"].map((k) => h("td", {}, h("b", {}, String(r.greeks.total[k]))))))),
    h("p", { class: "sim-note" }, "Greeks are for the open lots × lot size × multiplier, at each leg's own volatility."));
}

function targetTable() {
  const r = S.result;
  return h("div", { class: "sim-pos" }, h("table", {},
    h("thead", {}, h("tr", {}, h("th", {}, "Index at"), h("th", {}, `P&L on ${dayMonth(r.target_at)} ${clockOf(r.target_at)}`), h("th", {}, `P&L at expiry (${dayMonth(r.near_expiry || S.chain.expiry)})`))),
    h("tbody", {}, ...r.target_table.map((row) => h("tr", {}, h("td", {}, nf0.format(row.spot), h("span", { class: "src" }, ` ${((row.spot - r.spot) / r.spot * 100).toFixed(1)}%`)),
      h("td", { class: cls(row.target) }, rupees(row.target)), h("td", { class: cls(row.expiry) }, rupees(row.expiry)))))));
}

function footer() {
  const r = S.result;
  const totalDelta = r ? r.greeks.total.delta : 0;
  return h("div", { class: "sim-foot" },
    h("span", { class: "step" }, "Multiplier:",
      h("button", { type: "button", onclick: () => { S.multiplier = Math.max(1, S.multiplier - 1); work(analyse); } }, "−"), h("b", {}, String(S.multiplier)),
      h("button", { type: "button", onclick: () => { S.multiplier = Math.min(100, S.multiplier + 1); work(analyse); } }, "+")),
    h("span", {}, "Lot size: ", h("input", { type: "number", min: 1, value: S.lotSize, title: "Today's lot size; change it for older days",
      onchange: (e) => { S.lotSize = Math.max(1, Math.round(Number(e.target.value) || 1)); work(analyse); } })),
    h("button", { type: "button", onclick: () => openDrawer("saved") }, "Save"),
    h("span", { class: "grow" }),
    h("span", {}, "Delta: ", h("b", {}, String(totalDelta))),
    r ? h("span", {}, "Booked: ", h("b", { class: cls(r.booked) }, rupees(r.booked))) : null,
    r ? h("span", {}, "P&L: ", h("b", { class: cls(r.pnl) }, rupees(r.pnl))) : null);
}

// -- drawers: saved simulations, history download, notes --------------------------------------------------------------

function openDrawer(name) {
  S.drawer = S.drawer === name ? "" : name;
  if (S.drawer === "saved") work(async () => { S.saved = (await api("/sim/saved")).items; });
  else if (S.drawer === "history") work(refreshHistory);
  else render();
}

function savedDrawer() {
  const name = h("input", { type: "text", placeholder: "Name, like Nifty put ratio 29 May", value: "" });
  return h("div", { class: "sim-panel sim-drawer" },
    h("div", { class: "sim-head" }, h("h3", {}, "Saved simulations"), h("button", { type: "button", class: "link", onclick: () => openDrawer("saved") }, "Close")),
    S.legs.length ? h("div", { class: "sim-bar" }, name, h("button", { type: "button", class: "primary", onclick: () => work(async () => {
      await api("/sim/saved", { method: "POST", body: { name: name.value, underlying: S.underlying, at: S.at, legs: legsBody(), lot_size: S.lotSize, multiplier: S.multiplier, notes: S.notes } });
      S.saved = (await api("/sim/saved")).items;
    }) }, "Save these positions")) : h("p", { class: "hint" }, "Build positions to save them."),
    S.saved.length ? h("table", {}, h("tbody", {}, ...S.saved.map((x) => h("tr", {},
      h("td", {}, h("b", {}, x.name)), h("td", {}, `${x.underlying} · ${x.at.replace("T", " ")} · ${x.legs.length} positions`), h("td", { class: "src" }, x.saved.replace("T", " ")),
      h("td", {}, h("button", { type: "button", class: "link", onclick: () => {
        S.underlying = x.underlying; S.at = x.at; S.legs = x.legs; S.lotSize = x.lot_size || 0; S.multiplier = x.multiplier || 1; S.notes = x.notes || "";
        S.expiry = ""; S.drawer = ""; move("");
      } }, "Open"), h("button", { type: "button", class: "link", onclick: () => work(async () => {
        await api("/sim/saved/" + encodeURIComponent(x.id), { method: "DELETE" }); S.saved = (await api("/sim/saved")).items;
      }) }, "Delete")))))) : h("p", { class: "hint" }, "Nothing saved yet."));
}

async function refreshHistory() {
  S.history = await api("/sim/history");
  clearTimeout(S.histTimer);
  if (S.history.job && S.history.job.running && S.drawer === "history") S.histTimer = window.setTimeout(() => { refreshHistory().then(render).catch(() => {}); }, 3000);
}

function historyDrawer() {
  const d = S.history;
  if (!d) return h("div", { class: "sim-panel sim-drawer" }, "Loading…");
  const job = d.job || {};
  const picks = /** @type {HTMLInputElement[]} */ ([]);
  const yearBoxes = Object.entries(d.years).map(([und, years]) => h("div", {}, h("b", {}, und + ": "),
    ...years.map((y) => { const box = h("input", { type: "checkbox", "data-und": und, value: y }); picks.push(/** @type {any} */ (box)); return h("label", {}, box, " " + y + " "); })));
  return h("div", { class: "sim-panel sim-drawer" },
    h("div", { class: "sim-head" }, h("h3", {}, "1-minute option history"), h("button", { type: "button", class: "link", onclick: () => openDrawer("history") }, "Close")),
    h("p", { class: "hint" }, "Real minute prices of the nearest weekly expiry, at the money ± 10 strikes, with IV and OI: NIFTY from Nov 2021, SENSEX from Jan 2024. "
      + "Free data shared on GitHub by a student (no warranty; it has a few gaps). Each year is about 150 MB to download and about 50 MB on disk. Other strikes and expiries stay model prices, set to the volatility these real prices show."),
    Object.keys(d.stored).length ? h("table", {}, h("tbody", {}, ...Object.entries(d.stored).map(([und, x]) => h("tr", {}, h("td", {}, h("b", {}, und)),
      h("td", {}, `${x.days} days, ${x.first} to ${x.last}`))))) : h("p", {}, "Nothing downloaded yet."),
    h("p", { class: "src" }, `On disk: ${d.size_mb} MB`),
    job.running ? h("div", {}, `Downloading ${job.year} … `, h("progress", { max: job.total_bytes || 1, value: job.done_bytes || 0 }), ` ${job.file || ""} `,
      h("button", { type: "button", onclick: () => work(async () => { await api("/sim/history/stop", { method: "POST" }); await refreshHistory(); }) }, "Stop"))
      : h("div", {}, h("div", { class: "years" }, ...yearBoxes),
        h("button", { type: "button", class: "primary", onclick: () => work(async () => {
          const chosen = picks.filter((b) => b.checked);
          if (!chosen.length) throw new Error("Tick at least one year.");
          const unds = [...new Set(chosen.map((b) => b.dataset.und))];
          const years = [...new Set(chosen.map((b) => Number(b.value)))];
          await api("/sim/history/import", { method: "POST", body: { underlyings: unds, years } });
          await refreshHistory();
        }) }, "Download")),
    job.error ? h("div", { class: "error" }, job.error) : null,
    !job.running && job.days ? h("p", { class: "src" }, `Last download added ${job.days} days.`) : null);
}

function notesDrawer() {
  return h("div", { class: "sim-panel sim-drawer" },
    h("div", { class: "sim-head" }, h("h3", {}, "Notes"), h("button", { type: "button", class: "link", onclick: () => openDrawer("notes") }, "Close")),
    h("textarea", { class: "notes", placeholder: "Why this trade, what you expect, what you learned…", oninput: (e) => { S.notes = e.target.value; persist(); } }, S.notes));
}

// -- entry points ------------------------------------------------------------------------------------------------------

export async function mount(root) {
  if (!document.querySelector('link[href="/static/simulator.css"]')) document.head.append(h("link", { rel: "stylesheet", href: "/static/simulator.css" }));
  S.root = root; S.shown = true;
  if (!S.chain) load();
  render();
  await move("");
}

export function hide() {
  S.shown = false;
  if (S.run) toggleRun(false);
  clearTimeout(S.histTimer);
}
