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

const KEEP = ["underlying", "at", "expiry", "atm", "legs", "lotSize", "multiplier", "notes", "target", "targetFollows", "ivChange", "ivCrush",
  "mtmStep", "straddleStep", "wheelZoom", "showOi", "sortBy", "view", "plan", "askRr", "riskBy", "group", "riskFilter",
  "page", "test", "editing", "charges", "unit", "showMove", "linkStrikes", "tableCharges"];

const S = {
  root: /** @type {HTMLElement|null} */ (null), shown: false, busy: false, timer: 0, histTimer: 0,
  underlying: "NIFTY", at: "", expiry: "", atm: "spot", width: 15, legs: /** @type {any[]} */ ([]), lotSize: 0, multiplier: 1,
  notes: "", target: "", targetFollows: true, ivChange: 0, ivCrush: 4, spotRef: /** @type {number|null} */ (null),
  chain: /** @type {any} */ (null), result: /** @type {any} */ (null), mtm: /** @type {any} */ (null),
  view: "payoff", lower: "positions", hideChain: false, error: "", drawer: "", saved: /** @type {any[]} */ ([]),
  history: /** @type {any} */ (null), run: false, runStep: "+1m", exitPick: /** @type {Record<string, number>} */ ({}),
  zoom: /** @type {Record<string, number[]|null>} */ ({}), wheelZoom: false, mtmStep: 5, straddle: /** @type {any} */ (null), straddleStep: 5,
  showOi: false, sortBy: "", chartW: 720, redraw: /** @type {(() => void)|null} */ (null),
  // Profit table and the strikes under the payoff: ₹ or a % of margin / premium, the cell being read, strikes moved together.
  unit: "rs", showMove: true, linkStrikes: false, tableCharges: true, pin: /** @type {any} */ (null),
  strategies: /** @type {any[]} */ ([]), group: "neutral", riskFilter: "all", askRr: "1", riskBy: { kind: "move", move: 2, amount: 5000 },
  plan: /** @type {any} */ (null), undo: /** @type {any} */ (null),
  // Manual backtests: the page shown, the backtest chosen, its results, the trade being changed and what was just added.
  page: "sim", test: "", tests: /** @type {any[]} */ ([]), report: /** @type {any} */ (null), charges: true,
  editing: /** @type {any} */ (null), added: /** @type {any} */ (null), newTest: "", tradeName: "",
  openTrades: /** @type {Set<string>} */ (new Set()), ask: "", rename: /** @type {string|null} */ (null),
};

function load() {
  try {
    const raw = JSON.parse(localStorage.getItem(STORE) || "{}");
    for (const k of KEEP) if (raw[k] != null) S[k] = raw[k];
  } catch (err) { /* a broken store starts fresh */ }
  if (!S.at) S.at = lastClose();
}
function persist() {
  const keep = {}; for (const k of KEEP) keep[k] = S[k];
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
  S.result = await analysis();
  if (S.view === "mtm") await loadMtm();
}

/** The desk's answer for the positions as they are now. */
function analysis() {
  const spotChange = S.spotRef == null || !S.chain ? 0 : S.spotRef - S.chain.spot;
  return api("/sim/analyse", { method: "POST", body: { underlying: S.underlying, at: S.at, legs: legsBody(), target_at: S.target,
    iv_change: S.ivChange, spot_change: spotChange, lot_size: S.lotSize, multiplier: S.multiplier, iv_crush: S.ivCrush || 4,
    risk_basis: S.plan?.basis || null, day_table: S.view === "table" } });
}

async function loadMtm() {
  S.mtm = S.legs.length ? await api("/sim/mtm", { method: "POST", body: { underlying: S.underlying, at: S.at, legs: legsBody(), lot_size: S.lotSize, multiplier: S.multiplier, step: S.mtmStep } }) : null;
}

async function loadStraddle() {
  const q = new URLSearchParams({ underlying: S.underlying, at: S.at, step: String(S.straddleStep) });
  if (S.expiry) q.set("expiry", S.expiry);
  S.straddle = await api("/sim/straddle?" + q);
}

/** The positions as an option strategy, opened in Backtest (to test it over past days) or as a new F&O algo. */
function handOff(to) {
  work(async () => {
    if (!S.legs.some((g) => g.on)) throw new Error("Add a position first.");
    const go = /** @type {any} */ (window).deskStrategyFrom;
    if (!go) throw new Error("Open the desk's main page to send these positions to Backtest or Algos.");
    const plan = await api("/sim/as-strategy", { method: "POST", body: { underlying: S.underlying, legs: legsBody() } });
    if (S.run) toggleRun(false);
    go(plan, to);
  });
}

/** Positions to a file, and back: to keep a simulation outside the desk or share it with another desk. */
function exportFile() {
  const body = JSON.stringify({ kind: "option-simulation", version: 1, underlying: S.underlying, at: S.at, legs: legsBody(),
    lot_size: S.lotSize, multiplier: S.multiplier, notes: S.notes }, null, 1);
  saveBlob(new Blob([body], { type: "application/json" }), `simulation-${S.underlying}-${S.at.replace(/[-:T]/g, "")}.json`);
}

function importFile() {
  const input = h("input", { type: "file", accept: ".json,application/json", hidden: true });
  input.addEventListener("change", () => {
    const file = input.files && input.files[0];
    if (!file) return;
    work(async () => {
      let x;
      try { x = JSON.parse(await file.text()); } catch (err) { throw new Error("That file is not a saved simulation."); }
      if (!x || x.kind !== "option-simulation" || !Array.isArray(x.legs)) throw new Error("That file is not a saved simulation.");
      if (!UNDERLYINGS.includes(x.underlying)) throw new Error(`Unknown index in the file: ${x.underlying}.`);
      Object.assign(S, { underlying: x.underlying, at: x.at, expiry: "", legs: x.legs, lotSize: x.lot_size || 0, multiplier: x.multiplier || 1,
        notes: x.notes || "", zoom: {}, targetFollows: true, spotRef: null, plan: null, undo: null, editing: null });
      await loadChain(""); await analyse();
    });
  });
  document.body.append(input); input.click(); setTimeout(() => input.replaceWith(), 60000);
}

function saveBlob(blob, name) {
  const save = /** @type {any} */ (window).deskSaveBlob;
  if (save) { save(blob, name).catch((err) => { S.error = err.message; render(); }); return; }
  const url = URL.createObjectURL(blob);
  const link = h("a", { href: url, download: name, hidden: true });
  document.body.append(link); link.click(); link.replaceWith();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

/** Run one change (a step, a new leg) and redraw; a failure shows above the page and leaves the last view. */
async function work(fn) {
  if (S.busy) return;
  S.busy = true; S.error = "";
  try { await fn(); } catch (err) { S.error = err.message || String(err); if (S.run) toggleRun(false); }
  finally { S.busy = false; persist(); render(); }
}

const move = (step) => work(async () => { await loadChain(step); await analyse(); if (S.view === "straddle") await loadStraddle(); });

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

/** Positions with some strikes moved by ``shift`` points. Each entry price becomes the new strike's price at the
 *  minute it was entered; ``seen`` keeps prices already asked for. The positions passed in are left as they are. */
async function movedLegs(legs, ids, shift, seen = new Map()) {
  const moved = legs.filter((g) => ids.includes(g.id)).map((g) => ({ ...g, strike: g.strike + shift }));
  if (moved.some((g) => g.strike <= 0)) throw new Error("There is no strike that low.");
  const key = (g) => [g.entry_at, g.kind, g.strike, g.expiry].join(" ");
  const ask = moved.filter((g) => !seen.has(key(g)));
  for (const at of new Set(ask.map((g) => g.entry_at))) {
    const then = ask.filter((g) => g.entry_at === at);
    const r = await api("/sim/analyse", { method: "POST", body: { underlying: S.underlying, at, lot_size: S.lotSize, multiplier: S.multiplier,
      legs: then.map((g) => ({ id: g.id, side: g.side, lots: g.lots, kind: g.kind, strike: g.strike, expiry: g.expiry, entry: g.entry, entry_at: g.entry_at, exits: [], on: true })) } });
    for (const g of then) {
      const leg = r.legs.find((x) => x.id === g.id);
      if (!leg || !leg.entered) throw new Error(`No ${nf0.format(g.strike)} ${g.kind} price at ${clockOf(g.entry_at)}.`);
      seen.set(key(g), leg.ltp);
    }
  }
  for (const g of moved) g.entry = seen.get(key(g));
  return legs.map((g) => moved.find((x) => x.id === g.id) || g);
}

const canMove = (g) => g.kind !== "FUT" && !g.exits.length;

/** The positions that move with ``g``: itself, or every option leg when strikes move together. */
const movesWith = (g) => S.linkStrikes ? S.legs.filter((x) => x.on && canMove(x)).map((x) => x.id) : [g.id];

/** Move positions by whole strikes and work everything out again. */
function moveStrikes(ids, shift, seen) {
  if (!shift || !ids.length) return Promise.resolve();
  return work(async () => {
    const before = S.legs;
    S.legs = await movedLegs(S.legs, ids, shift, seen);
    try { await analyse(); } catch (err) { S.legs = before; throw err; }
  });
}

/** Move a position one strike up or down. */
function shiftStrike(g, dir) {
  if (canMove(g)) moveStrikes([g.id], dir * (S.chain?.step || 50));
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
  if (S.page === "tests") {
    S.root.replaceChildren(...[pageSwitch(), S.error ? h("div", { class: "error" }, S.error) : null, ...testsPage()].filter(Boolean));
    return;
  }
  S.root.replaceChildren(...[
    pageSwitch(), addedLine(), toolbar(), infoBar(),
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
    h("select", { "aria-label": "Index", onchange: (e) => { S.underlying = e.target.value; S.expiry = ""; S.lotSize = 0; S.legs = []; S.result = null; S.zoom = {}; S.plan = null; S.undo = null; S.editing = null; move(""); } },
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
    h("button", { type: "button", title: "Open a simulation saved to a file", onclick: importFile }, "Import"),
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
  const stats = r ? h("div", { class: "sim-stats", title: "Percentages are of the Est. margin." },
    h("span", { title: r.margin_parts ? `SPAN ${rupees(r.margin_parts.span)} + exposure ${rupees(r.margin_parts.exposure)} + net premium paid ${rupees(r.margin_parts.premium)}. Exposure is charged on every sold option, hedged or not.` : "" },
      "Est. margin", h("b", {}, rupees(r.margin))),
    stat("P&L", rupees(r.pnl), pct(r.pnl_pct), cls(r.pnl)),
    stat("Max profit", r.unlimited_profit ? "Unlimited" : rupees(r.max_profit),
      [pct(r.max_profit_pct), r.max_profit_at === "zero" ? `if ${r.underlying} falls to 0` : r.max_profit_at === "far" ? `only if ${r.underlying} rises far` : ""].filter(Boolean).join(" "), "up"),
    stat("Max loss", r.unlimited_loss ? "Unlimited" : rupees(r.max_loss), pct(r.max_loss_pct), "down"),
    r.rr_counted ? stat("Risk : reward", r.rr_counted.rr != null ? `1 : ${r.rr_counted.rr}` : "—", "counted, see below") : stat("Risk : reward", r.rr != null ? `1 : ${r.rr}` : "—", r.rr != null && r.max_profit_at && r.likely_range
      ? `best within ${nf0.format(r.likely_range[0])} – ${nf0.format(r.likely_range[1])}: ${rupees(r.max_profit_likely)}` : ""),
    stat("Chance of profit", r.pop == null ? "—" : r.pop + "%"),
    stat(r.credit ? "Net credit" : "Net debit", rupees(Math.abs(r.net))),
    stat("Breakevens", r.breakevens.length ? r.breakevens.map((b) => nf0.format(b)).join(" – ") : "—")) : null;
  const risk = r && r.iv_risk;
  const crushPick = h("select", { "aria-label": "IV move to test", onchange: (e) => { S.ivCrush = Number(e.target.value); work(analyse); } },
    ...[2, 4, 6, 8, 10].map((n) => h("option", { value: n, selected: (S.ivCrush || 4) === n || null }, `±${n} IV pts`)));
  const ivRisk = !r || r.unlimited_loss ? null : risk && !risk.fixed && risk.worst != null
    ? h("div", { class: "sim-ivrisk" },
      h("div", { class: "sim-ivrisk-head" }, h("b", {}, "Max loss moves with IV"),
        h("span", {}, ` Legs expiring ${risk.legs.join(", ")} still hold time value at the first expiry, priced at today's IV. Test: `), crushPick),
      h("div", { class: "sim-stats" },
        stat(`IV −${risk.crush_pts} pts (crush)`, rupees(risk.max_loss_iv_down), "", cls(risk.max_loss_iv_down)),
        stat(`IV +${risk.crush_pts} pts (spike)`, rupees(risk.max_loss_iv_up), "", cls(risk.max_loss_iv_up)),
        stat("Worst of these", rupees(risk.worst), pct(risk.worst_pct), cls(risk.worst)),
        stat("Later legs lose all time value", rupees(risk.max_loss_no_time_value), "", cls(risk.max_loss_no_time_value))))
    : r.max_loss != null ? h("p", { class: "hint" }, "Max loss is fixed: every leg expires on the same date, so IV cannot change it. It changes only if you add, exit or resize legs.") : null;
  const views = h("div", { class: "sim-tabs" },
    ...[["strategies", "Ready-made strategies"], ["payoff", "Payoff"], ["table", "Profit table"], ["mtm", "P&L over time"], ["straddle", "Rolling straddle"], ["oi", "OI by strike"]].map(([k, t]) => h("button", { type: "button", "aria-pressed": String(S.view === k),
      onclick: () => { S.view = k; if (k === "mtm") work(loadMtm); else if (k === "table") work(analyse); else if (k === "straddle") work(loadStraddle); else render(); } }, t)),
    h("span", { class: "grow" }),
    S.hideChain ? h("button", { type: "button", class: "link", onclick: () => { S.hideChain = false; render(); } }, "Show chain") : null);
  let body;
  const alone = S.view === "straddle" || S.view === "oi" || S.view === "strategies";      // views that are not about the positions
  if (S.view === "strategies") body = strategiesPanel();
  else if (S.view === "oi") body = oiChart();
  else if (S.view === "straddle") body = straddleChart();
  else if (!r) body = [h("p", { class: "hint" }, "Buy (B) or sell (S) from the chain to build positions, or start from a ready-made strategy. Step the clock to see them move."), strategiesPanel()];
  else body = S.view === "mtm" ? mtmChart() : [r.flat ? h("p", { class: "hint" }, r.legs.some((x) => x.entered)
    ? "These positions cancel each other (same option bought and sold), so the payoff is flat at the booked P&L."
    : "No position is open at this minute: your entries are later in the day. Step forward to see them.") : null, S.view === "table" ? profitTable() : payoffBlock()];
  return h("div", { class: "sim-panel" }, views, alone || !r ? null : planBar(), alone ? null : stats,
    !alone && r && r.rr_counted ? h("p", { class: "hint" }, countedText(r.rr_counted)) : null,
    alone ? null : ivRisk, body, r && S.view !== "strategies" ? lowerBlock() : null);
}

// -- ready-made strategies ---------------------------------------------------------------------------------------------

/** Positions as one line of text: tells whether the strategy's strikes were changed by hand since they were chosen. */
const legsKey = () => S.legs.map((g) => [g.side, g.lots, g.kind, g.strike, g.expiry].join(" ")).sort().join("|");

/** Where an open-ended loss or profit was counted, in words. */
function countedText(c) {
  const range = `${nf0.format(c.low)} – ${nf0.format(c.high)}`;
  return c.kind === "stop" && c.open_risk
    ? `Risk : reward compares the best profit with the index within ${range} at expiry to your ${rupees(c.amount)} stoploss. Chance of profit does not count the stoploss being hit first, so the real chance is lower.`
    : `Risk : reward counts profit and loss with the index within ${range} at expiry (${c.move} × the expected move). ${c.open_risk ? "The loss grows beyond that." : "The profit grows beyond that."}`;
}

/** Open a strategy with strikes chosen for the risk : reward typed. It replaces the positions; Undo brings them back. */
function useStrategy(key, params = null) {
  work(async () => {
    const text = String(S.askRr).trim(), rr = text ? Number(text) : null;
    if (rr != null && !(rr >= 0.05 && rr <= 20)) throw new Error("Type the reward for each ₹1 of risk, from 0.05 to 20, or leave it empty for the usual strikes.");
    const item = S.strategies.find((x) => x.key === key);
    const before = { legs: S.legs, plan: S.plan };
    const got = await api("/sim/strategy", { method: "POST", body: { underlying: S.underlying, at: S.at, expiry: S.expiry, atm: S.chain?.atm, strategy: key, rr,
      basis: item && (item.open_risk || item.open_reward) ? S.riskBy : null, lot_size: S.lotSize, multiplier: S.multiplier, params } });
    // Another fit keeps the list it was picked from, so every fit stays one press away.
    const fits = params && before.plan?.strategy === key ? before.plan.fits : [{ params: got.params, rr: got.rr, pop: got.pop, strikes: got.legs.map(legText) }, ...got.others];
    S.legs = got.legs;
    S.plan = { strategy: key, name: got.name, basis: got.basis, note: got.note, params: got.params, fits, key: legsKey() };
    S.undo = params ? S.undo : before.legs.length ? before : null;
    S.zoom = {}; S.view = "payoff"; S.sortBy = "";
    await analyse();
  });
}

const legText = (g) => `${g.side === "B" ? "+" : "-"}${g.lots} ${g.strike} ${g.kind}`;

function ratioInput(onEnter) {
  return h("label", { class: "sim-ratio", title: "How much you want to make for each ₹1 of risk. Leave it empty for the usual strikes." }, "Risk : reward  1 :",
    h("input", { type: "number", min: 0.05, max: 20, step: 0.1, value: S.askRr, placeholder: "usual", "aria-label": "Reward for each ₹1 of risk",
      oninput: (e) => { S.askRr = e.target.value; persist(); }, onkeydown: (e) => { if (e.key === "Enter" && onEnter) onEnter(); } }));
}

/** How to count a loss (or profit) that has no limit. A stoploss makes sense only for the loss. */
function riskByInput(openRisk = true) {
  const by = S.riskBy, stop = by.kind === "stop" && openRisk;
  return h("span", { class: "sim-riskby" }, openRisk ? "No fixed loss? Count it at" : "Count the profit at",
    h("select", { "aria-label": "Count the loss at", onchange: (e) => {
      const v = e.target.value;
      S.riskBy = v === "stop" ? { ...by, kind: "stop" } : { ...by, kind: "move", move: Number(v) };
      persist(); render();
    } }, ...[[1, "the expected move"], [1.5, "1.5 × expected move"], [2, "2 × expected move"], [3, "3 × expected move"]]
      .map(([v, t]) => h("option", { value: v, selected: !stop && by.move === v }, t)),
    openRisk ? h("option", { value: "stop", selected: stop }, "my stoploss ₹") : null),
    stop ? h("input", { type: "number", min: 1, step: 500, value: by.amount, "aria-label": "Stoploss in rupees",
      oninput: (e) => { S.riskBy = { ...S.riskBy, amount: Number(e.target.value) || 0 }; persist(); } }) : null);
}

function strategiesPanel() {
  const c = S.chain;
  if (!c || !S.strategies.length) return h("p", { class: "hint" }, S.busy ? "Loading…" : "The strategies did not load. Press a clock button to try again.");
  const pick = (list, field) => h("span", { class: "sim-steps" }, ...list.map(([v, t]) => h("button", { type: "button", "aria-pressed": String(S[field] === v),
    onclick: () => { S[field] = v; persist(); render(); } }, t)));
  const shown = S.strategies.filter((x) => x.group === S.group && (S.riskFilter === "all" || (S.riskFilter === "open") === x.open_risk));
  return h("div", { class: "sim-strategies" },
    h("div", { class: "sim-pickrow" }, pick([["neutral", "Neutral"], ["bullish", "Bullish"], ["bearish", "Bearish"]], "group"), h("span", { class: "grow" }),
      pick([["all", "All"], ["fixed", "Fixed risk"], ["open", "Open risk"]], "riskFilter")),
    h("div", { class: "sim-pickrow" },
      h("label", { class: "sim-ratio" }, "Expiry", h("select", { onchange: (e) => { S.expiry = e.target.value; move(""); } },
        ...c.expiries.map((e) => h("option", { value: e.date, selected: e.date === c.expiry }, `${shortDate(e.date)} (${e.dte} DTE)`)))),
      ratioInput(), riskByInput()),
    shown.length ? h("div", { class: "sim-cards" }, ...shown.map((x) => h("button", { type: "button", class: "sim-card", title: x.about, onclick: () => useStrategy(x.key) },
      cardPicture(x.shape), h("b", {}, x.name)))) : h("p", { class: "hint" }, "No strategy of this kind here."),
    h("p", { class: "sim-note" }, "Press a strategy: its call and put strikes are chosen at this minute's prices to come closest to your risk : reward at expiry, before charges. "
      + "A higher reward for the same risk always comes with a lower chance of profit. Straddles always use the at-the-money strike, so their ratio cannot be chosen."));
}

/** A strategy's payoff at expiry as a small picture: profit green, loss red. */
function cardPicture(points) {
  const W = 120, H = 56, X = (x) => (x * W).toFixed(1), Y = (y) => (H / 2 - y * (H / 2 - 3)).toFixed(1);
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, "aria-hidden": "true" });
  const area = (part) => "M" + X(points[0][0]) + "," + Y(0) + points.map(([x, y]) => `L${X(x)},${Y(part(y))}`).join("") + `L${X(points[points.length - 1][0])},${Y(0)}Z`;
  svg.append(s("path", { d: area((y) => Math.max(y, 0)), class: "gain" }), s("path", { d: area((y) => Math.min(y, 0)), class: "loss" }),
    s("line", { x1: 0, x2: W, y1: Y(0), y2: Y(0), class: "zero" }),
    s("path", { d: points.map(([x, y], i) => `${i ? "L" : "M"}${X(x)},${Y(y)}`).join(""), class: "line" }));
  return svg;
}

/** Above the payoff of a ready-made strategy: change the ratio and choose again, or take another set of strikes. */
function planBar() {
  const p = S.plan;
  if (!p) return null;
  const same = p.key === legsKey(), item = S.strategies.find((x) => x.key === p.strategy);
  const again = () => useStrategy(p.strategy);
  return h("div", { class: "sim-plan" },
    h("div", { class: "sim-pickrow" }, h("b", {}, p.name), same ? null : h("span", { class: "src" }, "changed by you"), ratioInput(again),
      item && (item.open_risk || item.open_reward) ? riskByInput(item.open_risk) : null,
      h("button", { type: "button", class: "primary", title: "Choose strikes at this minute's prices for this risk : reward", onclick: again }, "Choose strikes"),
      S.undo ? h("button", { type: "button", class: "link", title: "Bring back the positions this strategy replaced", onclick: () => {
        const u = S.undo; S.undo = null; S.legs = u.legs; S.plan = u.plan; work(analyse);
      } }, "Undo") : null),
    same && p.note ? h("p", { class: "sim-warn" }, p.note) : null,
    p.fits.length > 1 ? h("div", { class: "sim-fits" }, h("span", { class: "src" }, "Strikes that fit:"), ...p.fits.map((o) => {
      const on = same && JSON.stringify(o.params) === JSON.stringify(p.params);
      return h("button", { type: "button", "aria-pressed": String(on), title: o.strikes.join(", "), onclick: () => { if (!on) useStrategy(p.strategy, o.params); } },
        fitText(o), h("small", {}, `1 : ${o.rr} · ${Math.round(o.pop)}% chance`));
    })) : null);
}

/** The strikes of a fit, lowest first: "25,600 / 25,850 PE · 26,150 / 26,400 CE". */
function fitText(o) {
  const by = { PE: /** @type {number[]} */ ([]), CE: /** @type {number[]} */ ([]) };
  for (const t of o.strikes) { const [, strike, kind] = t.split(" "); by[kind].push(Number(strike)); }
  return ["PE", "CE"].filter((k) => by[k].length).map((k) => by[k].sort((a, b) => a - b).map((v) => nf0.format(v)).join(" / ") + " " + k).join(" · ");
}

/** The index levels the payoff opens on: 2.6 expected moves each way and every strike. Reset zoom shows them all. */
function payoffView() {
  const r = S.result, one = r.sigma.find((b) => b.k === 1), step = S.chain.step;
  if (!one) return null;
  const move = one.level - r.spot, strikes = S.legs.filter((g) => g.on && g.kind !== "FUT").map((g) => g.strike);
  return [Math.min(r.spot - 2.6 * move, ...strikes.map((k) => k - 3 * step)), Math.max(r.spot + 2.6 * move, ...strikes.map((k) => k + 3 * step))];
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
      h("span", {}, h("i", { style: "border-color:var(--sim-target);border-top-style:dashed" }), `On target (${dayMonth(r.target_at)} ${clockOf(r.target_at)})`),
      c.rows.some((x) => x.CE.oi || x.PE.oi) ? h("label", { class: "check", title: "Open interest by strike behind the payoff" },
        h("input", { type: "checkbox", checked: S.showOi, onchange: (e) => { S.showOi = e.target.checked; persist(); render(); } }), " OI") : null,
      moveBox(), h("span", { class: "grow" }), unitButtons()),
    zoomable("payoff", [r.payoff[0].spot, r.payoff[r.payoff.length - 1].spot], payoffChart, "payoff", payoffView()),
    strikeHelp(),
    h("div", { class: "sim-ctrl" }, ivStep(),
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

/** Volatility points added to every leg, for the payoff on the target date and the profit table. */
function ivStep() {
  const set = (v) => { S.ivChange = v; work(analyse); };
  return h("span", { class: "step" }, "Change IV:",
    h("button", { type: "button", "aria-label": "Lower volatility", onclick: () => set(S.ivChange - 1) }, "−"),
    h("b", {}, `${S.ivChange > 0 ? "+" : ""}${S.ivChange}%`),
    h("button", { type: "button", "aria-label": "Higher volatility", onclick: () => set(S.ivChange + 1) }, "+"),
    S.ivChange ? h("button", { type: "button", class: "link", onclick: () => set(0) }, "Reset") : null);
}

function moveBox() {
  return h("label", { class: "check", title: "Where the index is likely to be: about 2 chances in 3 that it stays inside, from the options' own volatility" },
    h("input", { type: "checkbox", checked: S.showMove, onchange: (e) => { S.showMove = e.target.checked; persist(); render(); } }), " Expected move");
}

/** What profit is shown in: ₹, % of the Est. margin, or % of the premium. The last needs a premium worth dividing by:
 *  a calendar opened for ₹19 would show thousands of percent. */
function units() {
  const r = S.result, list = /** @type {[string, string, number][]} */ ([["rs", "₹", 0]]);
  if (r && r.margin > 0) list.push(["margin", "% of margin", r.margin]);
  if (r && Math.abs(r.net) >= 0.01 * (r.margin || 1)) list.push(["premium", r.credit ? "% of credit" : "% of premium paid", Math.abs(r.net)]);
  return list;
}
const unitNow = () => units().find((u) => u[0] === S.unit) || units()[0];
function unitButtons() {
  const now = unitNow()[0];
  return h("span", { class: "sim-steps", role: "group", "aria-label": "Show profit as" }, ...units().map(([k, label]) =>
    h("button", { type: "button", "aria-pressed": String(k === now), onclick: () => { S.unit = k; persist(); render(); } }, label)));
}
const percent = (v, base) => { const p = v / base * 100, a = Math.abs(p).toFixed(Math.abs(p) < 99.95 ? 1 : 0); return (p < 0 && Number(a) ? "−" : "") + a + "%"; };
/** Rupees in the chosen unit, with its sign. */
const inUnit = (v) => { const base = unitNow()[2]; return base ? percent(v, base) : rupees(v); };

/** P&L at index levels (down) on the days to expiry (across). */
function profitTable() {
  const t = S.result.day_table;
  if (!t) return h("p", { class: "hint" }, S.busy ? "Working out the table…" : "The table needs an open position that has not expired.");
  const cols = t.columns, rows = t.rows, spot = S.result.spot, base = unitNow()[2];
  const net = (row, j) => row.pnl[j] - (S.tableCharges ? row.charges[j] : 0);
  const all = rows.flatMap((row) => cols.map((_, j) => net(row, j)));
  const top = Math.max(...all, 1), low = Math.max(...all.map((v) => -v), 1);
  const show = (v) => base ? percent(v, base) : (v < 0 && Math.round(v) ? "−" : "") + nf0.format(Math.abs(v));
  const last = cols.length - 1, when = (j) => j === 0 ? "now" : `${dayMonth(cols[j].at)}, ${j === last ? "expiry" : clockOf(cols[j].at)}`;
  const read = h("div", { class: "sim-read", "aria-live": "polite" });
  let marked = /** @type {any} */ (null);
  const pick = (i, j, td) => {
    const row = rows[i], v = net(row, j);
    S.pin = { spot: row.spot, at: cols[j].at };
    if (marked) marked.classList.remove("read");
    marked = td; td.classList.add("read");
    read.replaceChildren(h("span", {}, `${S.underlying} at ${nf0.format(row.spot)}, ${when(j)}`), h("b", { class: cls(v) }, rupees(v)),
      h("span", { class: "src" }, `${percent(v, S.result.margin || 1)} of margin · ${S.tableCharges ? "after" : "before"} about ${rupees(row.charges[j])} charges`));
  };
  const inside = (i, j) => rows[i] && rows[i].spot >= cols[j].low && rows[i].spot <= cols[j].high;
  const body = rows.map((row, i) => {
    const now = row.spot === spot, away = (row.spot / spot - 1) * 100;
    return h("tr", { class: now ? "now" : "" }, h("th", { scope: "row" }, nf0.format(row.spot), h("small", {}, now ? " now" : ` ${away > 0 ? "+" : "−"}${Math.abs(away).toFixed(1)}%`)),
      ...cols.map((_, j) => {
        const v = net(row, j), depth = Math.round(6 + 44 * Math.min(1, Math.abs(v) / (v >= 0 ? top : low)));
        const edge = S.showMove && inside(i, j) ? (inside(i - 1, j) ? "" : " move-top") + (inside(i + 1, j) ? "" : " move-end") : "";
        const td = h("td", { class: edge.trim(), style: `background-color:color-mix(in srgb, var(${v >= 0 ? "--good" : "--bad"}) ${depth}%, var(--surface))` }, show(v));
        td.addEventListener("click", () => pick(i, j, td));
        if (S.pin && S.pin.spot === row.spot && S.pin.at === cols[j].at) pick(i, j, td);
        return td;
      }));
  });
  if (!marked) read.append(h("span", { class: "src" }, "Press a cell to read it in rupees."));
  const holds = S.result.legs.some((x) => x.src === "model");
  return h("div", {},
    h("div", { class: "sim-ctrl" }, ivStep(), moveBox(),
      h("label", { class: "check", title: "Brokerage, STT, exchange fees, stamp duty and GST of getting in and out, at today's rates" },
        h("input", { type: "checkbox", checked: S.tableCharges, onchange: (e) => { S.tableCharges = e.target.checked; persist(); render(); } }), " After charges"),
      h("span", { class: "grow" }), unitButtons()),
    h("div", { class: "sim-days", tabindex: "0", role: "region", "aria-label": "Profit or loss by index level and day" }, h("table", {},
      h("thead", {}, h("tr", {}, h("th", { scope: "col" }, S.underlying), ...cols.map((c, j) => h("th", { scope: "col" }, dayMonth(c.at), h("small", {}, j === 0 ? "Now" : j === last ? "Expiry" : clockOf(c.at) === "15:29" ? "Close" : clockOf(c.at)))))),
      h("tbody", {}, ...body))),
    read,
    h("p", { class: "sim-note" }, (S.showMove ? "Blue lines: the expected move, about 2 chances in 3 that the index is between them on that day. " : "")
      + `Every cell keeps volatility where it is now${S.ivChange ? ` ${S.ivChange > 0 ? "+" : "−"}${Math.abs(S.ivChange)} points` : ""}; it will move, so try Change IV. `
      + "No spread or slippage is counted." + (holds ? " Some legs have model prices." : ""),
      S.hideChain ? null : h("button", { type: "button", class: "link", onclick: () => { S.hideChain = true; render(); } }, "Hide the option chain for more room")));
}

/** Line chart helper: x/y scales over the given ranges inside a padded box. */
function frame(width, height, xs, ys, padding, withZero = true) {
  const pad = { l: 56, r: 12, t: 14, b: 24, ...(padding || {}) };
  let [y0, y1] = withZero ? [Math.min(...ys, 0), Math.max(...ys, 0)] : [Math.min(...ys), Math.max(...ys)];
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

/** The payoff between index levels ``range`` (zoomed in or the whole of it). */
function payoffChart(range, W) {
  const r = S.result, chips = strikeChips(range, W), below = chips.height, H = 300 + below;
  const [lo, hi] = range, [, , base] = unitNow(), scale = base ? 100 / base : 1;
  const all = r.payoff.map((p) => ({ spot: p.spot, expiry: p.expiry * scale, target: p.target * scale }));
  const say = (v) => base ? percent(v, 100) : rupees(v);
  // The points inside, and one either side so the lines reach the edges.
  const pts = all.filter((p, i) => (p.spot >= lo && p.spot <= hi) || (p.spot < lo && all[i + 1] && all[i + 1].spot > lo) || (p.spot > hi && all[i - 1] && all[i - 1].spot < hi));
  const inside = pts.filter((p) => p.spot >= lo && p.spot <= hi);
  const ys = (inside.length ? inside : pts).flatMap((p) => [p.expiry, p.target]);
  const f = frame(W, H, [lo, hi], ys, { b: 24 + below });
  const svg = s("svg", { class: "sim-chart", viewBox: `0 0 ${W} ${H}`, style: `height:${H}px`, role: "group", "aria-label": "Payoff chart" });
  const zero = Math.max(f.pad.t, Math.min(H - f.pad.b, f.Y(0)));
  // Profit and loss areas under the expiry line, clipped above and below zero.
  const path = pts.map((p, i) => `${i ? "L" : "M"}${f.X(p.spot).toFixed(1)},${f.Y(p.expiry).toFixed(1)}`).join("");
  const area = `${path}L${f.X(f.x1)},${zero}L${f.X(f.x0)},${zero}Z`;
  const above = s("clipPath", { id: "sim-above" }), under = s("clipPath", { id: "sim-below" });
  above.append(s("rect", { x: 0, y: 0, width: W, height: Math.max(zero, 0) }));
  under.append(s("rect", { x: 0, y: zero, width: W, height: Math.max(H - zero, 0) }));
  const plot = s("clipPath", { id: "sim-plot" });
  plot.append(s("rect", { x: f.pad.l, y: 0, width: W - f.pad.l - f.pad.r, height: H }));
  const defs = s("defs"); defs.append(above, under, plot); svg.append(defs);
  for (const v of ticks(f.y0, f.y1, 5)) {
    svg.append(s("line", { x1: f.pad.l, x2: W - f.pad.r, y1: f.Y(v), y2: f.Y(v), stroke: "var(--line)" }),
      s("text", { x: f.pad.l - 6, y: f.Y(v) + 3, "text-anchor": "end" }, base ? `${v}%` : nf0.format(v)));
  }
  for (const v of ticks(f.x0, f.x1, Math.max(3, Math.min(9, Math.floor(W / 90))))) svg.append(s("text", { x: f.X(v), y: H - below - 6, "text-anchor": "middle" }, nf0.format(v)));
  const one = S.showMove && r.sigma.find((b) => b.k === 1), foot = H - f.pad.b;
  if (one) {
    // Where the index may be by then: the usual bell curve of its volatility, on its own scale behind the lines.
    const sd = Math.log(one.level / r.spot), dots = [];
    for (let k = 0; k <= 80; k++) { const x = lo + (hi - lo) * k / 80, z = Math.log(x / r.spot) / sd; dots.push(`${f.X(x).toFixed(1)},${(foot - (foot - f.pad.t) * 0.42 * Math.exp(-z * z / 2)).toFixed(1)}`); }
    svg.append(s("path", { class: "bell", d: `M${f.X(lo)},${foot}L${dots.join("L")}L${f.X(hi)},${foot}Z` }));
  }
  const oi = S.showOi && S.chain ? S.chain.rows.filter((x) => (x.CE.oi || x.PE.oi) && x.strike >= lo && x.strike <= hi) : [];
  if (oi.length) {
    // Open interest behind the lines, on its own scale: the biggest bar is a third of the chart's height.
    const top = Math.max(1, ...oi.flatMap((x) => [x.CE.oi || 0, x.PE.oi || 0])), base = H - f.pad.b, tall = (H - f.pad.t - f.pad.b) / 3;
    const bw = Math.max(1.5, (f.X(lo + S.chain.step) - f.X(lo)) / 3);
    for (const x of oi) {
      const cx = f.X(x.strike), ce = (x.CE.oi || 0) / top * tall, pe = (x.PE.oi || 0) / top * tall;
      svg.append(s("rect", { x: cx - bw, y: base - ce, width: bw, height: ce, fill: "var(--bad)", opacity: 0.28 }),
        s("rect", { x: cx, y: base - pe, width: bw, height: pe, fill: "var(--good)", opacity: 0.28 }));
    }
  }
  for (const band of r.sigma) {
    if (band.level < f.x0 || band.level > f.x1) continue;
    const x = f.X(band.level);
    svg.append(s("line", { x1: x, x2: x, y1: f.pad.t, y2: H - f.pad.b, stroke: "var(--muted)", "stroke-dasharray": "4 4", "stroke-width": 0.8 }),
      s("text", { x: x + 3, y: f.pad.t + 9 }, `${band.k > 0 ? "+" : "−"}${Math.abs(band.k)}σ`));
  }
  const lines = s("g", { "clip-path": "url(#sim-plot)" });
  const upper = s("g", { "clip-path": "url(#sim-above)" }), lower = s("g", { "clip-path": "url(#sim-below)" });
  upper.append(s("path", { d: area, fill: "var(--good)", opacity: 0.18 }));
  lower.append(s("path", { d: area, fill: "var(--bad)", opacity: 0.18 }));
  lines.append(upper, lower,
    s("line", { x1: f.pad.l, x2: W - f.pad.r, y1: zero, y2: zero, stroke: "var(--line-strong)" }),
    s("path", { d: path, fill: "none", stroke: "var(--text2)", "stroke-width": 1.6 }),
    s("path", { d: pts.map((p, i) => `${i ? "L" : "M"}${f.X(p.spot).toFixed(1)},${f.Y(p.target).toFixed(1)}`).join(""), fill: "none",
      stroke: "var(--sim-target)", "stroke-width": 1.6, "stroke-dasharray": "6 4" }));
  svg.append(lines);
  if (one && r.spot >= lo && r.spot <= hi) {
    const by = r.near_expiry && r.near_expiry > r.target_at.slice(0, 10) ? r.near_expiry : r.target_at, text = `Expected move ±${nf0.format(one.level - r.spot)} by ${dayMonth(by)}`;
    const half = text.length * 3, x = Math.max(f.pad.l + half, Math.min(W - f.pad.r - half, f.X(r.spot)));
    svg.append(s("text", { class: "halo", x, y: foot - 8, "text-anchor": "middle" }, text));
  }
  if (r.spot >= lo && r.spot <= hi) {
    const spotX = f.X(r.spot);
    svg.append(s("line", { x1: spotX, x2: spotX, y1: f.pad.t, y2: H - f.pad.b, stroke: "var(--s2)", "stroke-width": 1 }),
      s("text", { x: spotX, y: f.pad.t - 3, "text-anchor": "middle", fill: "var(--s2)" }, `Spot ${nf0.format(r.spot)}`));
  }
  if (r.ref_spot !== r.spot && r.ref_spot >= f.x0 && r.ref_spot <= f.x1) {
    const x = f.X(r.ref_spot);
    svg.append(s("line", { x1: x, x2: x, y1: f.pad.t, y2: H - f.pad.b, stroke: "var(--sim-target)", "stroke-dasharray": "2 3" }));
  }
  const near = inside.length ? inside : pts;
  hover(svg, f, W, H, (x) => {
    const at = f.x0 + (x - f.pad.l) / (W - f.pad.l - f.pad.r) * (f.x1 - f.x0);
    let best = near[0]; for (const p of near) if (Math.abs(p.spot - at) < Math.abs(best.spot - at)) best = p;
    const move = (best.spot - r.spot) / r.spot * 100;
    return { x: f.X(best.spot), lines: [`Index at ${nf0.format(best.spot)} (${move >= 0 ? "+" : ""}${move.toFixed(2)}%)`,
      `Expiry ${dayMonth(r.near_expiry || S.chain.expiry)}: ${say(best.expiry)}`, `Target ${dayMonth(r.target_at)}: ${say(best.target)}`] };
  });
  chips.draw(svg, f, H - below);
  return { svg, f, W };
}

// -- strikes under the payoff: drag one to move that position -----------------------------------------------------------

/** The strike being dragged: { ids, from, shift, seen, rows, legs } (``legs`` = the positions as last priced). */
let held = /** @type {any} */ (null);

function strikeHelp() {
  const legs = S.legs.filter((g) => g.on && g.kind !== "FUT");
  if (!legs.length) return null;
  const fixed = legs.some((g) => !canMove(g));
  return h("div", { class: "sim-strikehelp" }, h("span", {}, "Drag a strike to move it, or select it and use the ← → keys. Buys are above the line, sells below."),
    h("label", { class: "check", title: fixed ? "Positions with closed lots stay where they are" : "Every strike moves by the same number of points" },
      h("input", { type: "checkbox", checked: S.linkStrikes, onchange: (e) => { S.linkStrikes = e.target.checked; persist(); render(); } }), " Move all together"));
}

const CHIP_H = 26, CHIP_GAP = 5;

/** The strikes of the open positions, laid out in rows so none covers another. ``draw`` adds them under the chart. */
function strikeChips(range, W) {
  const legs = S.legs.filter((g) => g.on && g.kind !== "FUT");
  if (!legs.length) return { height: 0, draw() { /* nothing to show */ } };
  const [lo, hi] = range, L = 56, R = 12, X = (v) => L + (v - lo) / ((hi - lo) || 1) * (W - L - R);
  const several = new Set(legs.map((g) => g.expiry)).size > 1;
  const chips = legs.map((g) => {
    const strike = g.strike + (held && held.ids.includes(g.id) ? held.shift : 0);
    const text = `${nf0.format(strike)} ${g.kind}${g.lots > 1 ? ` ×${g.lots}` : ""}${several ? ` ${dayMonth(g.expiry)}` : ""}`;
    return { g, strike, text, width: text.length * 6.7 + 16, x: X(strike), x0: 0, row: 0 };
  }).filter((c) => c.strike >= lo && c.strike <= hi);
  const rows = { B: 1, S: 1 };
  for (const side of /** @type {("B"|"S")[]} */ (["B", "S"])) {
    const ends = /** @type {number[]} */ ([]);
    for (const c of chips.filter((x) => x.g.side === side).sort((a, b) => a.x - b.x)) {
      c.x0 = Math.max(2, Math.min(W - c.width - 2, c.x - c.width / 2));
      let row = ends.findIndex((e) => e + 4 <= c.x0);
      if (row < 0) row = ends.length;
      ends[row] = c.x0 + c.width; c.row = row;
    }
    rows[side] = Math.max(1, ends.length);
  }
  if (held) { for (const k of ["B", "S"]) rows[k] = held.rows[k] = Math.max(rows[k], held.rows[k] || 1); }   // no jumping while dragging
  const line = 8 + rows.B * (CHIP_H + CHIP_GAP);
  const height = line + rows.S * (CHIP_H + CHIP_GAP) + 8;
  const draw = (svg, f, top) => {
    const step = S.chain?.step || 50, y = top + line, one = X(lo + step) - X(lo);
    const every = one >= 5 ? 1 : Math.ceil(5 / one);
    svg.append(s("line", { x1: L, x2: W - R, y1: y, y2: y, stroke: "var(--line-strong)" }));
    let marks = "";
    for (let v = Math.ceil(lo / (step * every)) * step * every; v <= hi; v += step * every) marks += `M${X(v).toFixed(1)},${y - 3}v6`;
    svg.append(s("path", { d: marks, stroke: "var(--line-strong)" }));
    const chipTop = (c) => c.g.side === "B" ? y - 5 - (c.row + 1) * (CHIP_H + CHIP_GAP) + CHIP_GAP : y + 5 + c.row * (CHIP_H + CHIP_GAP);
    for (const c of chips) svg.append(s("line", { x1: c.x, x2: c.x, y1: y, y2: c.g.side === "B" ? chipTop(c) + CHIP_H : chipTop(c), stroke: "var(--muted)" }));
    for (const c of chips) {
      const buy = c.g.side === "B", cy = chipTop(c);
      const free = canMove(c.g), moving = held && held.ids.includes(c.g.id);
      if (moving) svg.append(s("line", { x1: c.x, x2: c.x, y1: f.pad.t, y2: y, stroke: "var(--accent)", "stroke-dasharray": "3 3" }));
      const chip = s("g", { class: `chip ${buy ? "buy" : "sell"}${free ? "" : " fixed"}${moving ? " moving" : ""}`, "data-leg": c.g.id, tabindex: free ? 0 : null, role: free ? "slider" : "img",
        "aria-label": `${buy ? "Buy" : "Sell"} ${c.g.kind} strike`, "aria-valuenow": c.strike, "aria-valuetext": c.text });
      chip.append(s("title", {}, free ? "Drag to another strike" : "Some lots are closed: add a new position instead"),
        s("rect", { x: c.x0, y: cy, width: c.width, height: CHIP_H, rx: 7 }), s("text", { x: c.x0 + c.width / 2, y: cy + 17, "text-anchor": "middle" }, c.text));
      if (free) {
        chip.addEventListener("pointerdown", (e) => dragStrike(/** @type {PointerEvent} */ (e), c.g, svg, X, range));
        chip.addEventListener("keydown", (e) => {
          const dir = { ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1 }[/** @type {KeyboardEvent} */ (e).key];
          if (!dir) return;
          e.preventDefault();
          moveStrikes(movesWith(c.g), dir * step).then(() => /** @type {any} */ (S.root?.querySelector(`[data-leg="${c.g.id}"]`))?.focus());
        });
      }
      svg.append(chip);
    }
  };
  return { height, draw };
}

/** Follow the pointer strike by strike. The chart is worked out again whenever it rests on a new strike; letting go
 *  keeps the strike, Escape puts it back. Listens on the window because the chart is redrawn under the pointer. */
function dragStrike(e, g, svg, X, range) {
  if (e.button !== 0 || S.busy || held) return;
  e.preventDefault(); e.stopPropagation();
  if (S.run) S.run = false, clearInterval(S.timer);
  const step = S.chain?.step || 50, box = svg.getBoundingClientRect(), per = (X(range[1]) - X(range[0])) / (range[1] - range[0]) * box.width / svg.viewBox.baseVal.width;
  const ids = movesWith(g), strikes = S.legs.filter((x) => ids.includes(x.id)).map((x) => x.strike);
  const least = Math.ceil((range[0] - Math.min(...strikes)) / step) * step, most = Math.floor((range[1] - Math.max(...strikes)) / step) * step;
  const before = S.result, start = e.clientX;
  const me = held = { ids, shift: 0, seen: new Map(), rows: {} };
  let timer = 0, asked = 0;
  const show = async () => {
    const turn = ++asked;
    try {
      const legs = await movedLegs(S.legs, ids, me.shift, me.seen);
      if (turn !== asked || held !== me) return;
      const keep = S.legs;
      let r;
      S.legs = legs;
      const request = analysis();
      S.legs = keep;
      r = await request;
      if (turn !== asked || held !== me) return;
      S.result = r; S.redraw?.();
    } catch (err) { /* said when the strike is let go */ }
  };
  const follow = (ev) => {
    if (ev.pointerId !== e.pointerId) return;
    const shift = Math.max(Math.min(least, 0), Math.min(Math.max(most, 0), Math.round((ev.clientX - start) / per / step) * step));
    if (shift === me.shift) return;
    me.shift = shift; S.redraw?.();
    clearTimeout(timer); timer = window.setTimeout(show, 90);
  };
  const end = (keep) => {
    clearTimeout(timer);
    for (const [name, fn] of on) window.removeEventListener(name, fn);
    held = null; S.result = before;
    if (keep && me.shift) moveStrikes(ids, me.shift, me.seen); else S.redraw?.();
  };
  const on = /** @type {[string, any][]} */ ([["pointermove", follow], ["pointerup", (ev) => ev.pointerId === e.pointerId && end(true)],
    ["pointercancel", (ev) => ev.pointerId === e.pointerId && end(false)], ["keydown", (ev) => ev.key === "Escape" && end(false)]]);
  for (const [name, fn] of on) window.addEventListener(name, fn);
  S.redraw?.();
}

// -- zoom, pan and snapshot for the charts ----------------------------------------------------------------------------

const ZOOM_MIN = 1 / 60;            // the closest zoom shows this share of the whole range

function clampRange(r, full) {
  const span = full[1] - full[0];
  const w = Math.min(span, Math.max(r[1] - r[0], span * ZOOM_MIN));
  const lo = Math.max(full[0], Math.min(r[0], full[1] - w));
  return [lo, lo + w];
}

/** A chart that zooms and pans along its x axis. ``full`` is the whole x range and ``build(range, width)`` draws the chart
 *  for a part of it at the page's width, giving back { svg, f, W }. Ctrl + wheel (any wheel with Scroll zoom on) zooms round the pointer,
 *  dragging moves along, a double-click shows it all. ``start`` is the range it opens on, the whole when not given. The range is kept per chart while the page is open. */
function zoomable(key, full, build, name, start = /** @type {number[]|null} */ (null)) {
  const box = h("div", { class: "sim-zoom", title: "Drag to move along. Ctrl + scroll (or tick Scroll zoom) to zoom. Double-click to see it all." });
  let drawn = /** @type {any} */ (null);
  const span = full[1] - full[0] || 1;
  const get = () => clampRange(S.zoom[key] || (S.zoom[key] === undefined && start) || full, full);
  const draw = () => { drawn = build(get(), S.chartW); box.replaceChildren(drawn.svg); };
  const set = (r) => { const c = clampRange(r, full); S.zoom[key] = c[0] <= full[0] && c[1] >= full[1] ? null : c; draw(); };
  const plotWidth = () => { const b = box.getBoundingClientRect(); return b.width * (drawn.W - drawn.f.pad.l - drawn.f.pad.r) / drawn.W; };
  const dataX = (clientX) => {
    const b = box.getBoundingClientRect(), x = (clientX - b.left) / b.width * drawn.W, r = get();
    return r[0] + (x - drawn.f.pad.l) / (drawn.W - drawn.f.pad.l - drawn.f.pad.r) * (r[1] - r[0]);
  };
  const zoomAt = (at, factor) => {
    const r = get(), w = Math.min(span, Math.max(span * ZOOM_MIN, (r[1] - r[0]) * factor));
    const t = Math.max(0, Math.min(1, (at - r[0]) / ((r[1] - r[0]) || 1)));
    set([at - t * w, at - t * w + w]);
  };
  box.addEventListener("wheel", (e) => {
    if (!drawn || !(e.ctrlKey || S.wheelZoom)) return;
    e.preventDefault();
    zoomAt(dataX(e.clientX), e.deltaY > 0 ? 1.25 : 0.8);
  }, { passive: false });
  let drag = /** @type {any} */ (null);
  box.addEventListener("pointerdown", (e) => { if (e.button === 0 && drawn) drag = { x: e.clientX, r: get(), moved: false }; });
  box.addEventListener("pointermove", (e) => {
    if (!drag || Math.abs(e.clientX - drag.x) < 3) return;
    drag.moved = true;
    const shift = -(e.clientX - drag.x) / plotWidth() * (drag.r[1] - drag.r[0]);
    set([drag.r[0] + shift, drag.r[1] + shift]);
  });
  const stop = () => { drag = null; };
  box.addEventListener("pointerup", stop);
  box.addEventListener("pointerleave", stop);
  box.addEventListener("dblclick", () => set(full));
  draw();
  S.redraw = draw;
  // Drawn at the width it has on the page, so the text keeps its size on a phone and the pointer lands where it points.
  new ResizeObserver(([entry]) => {
    const w = Math.round(entry.contentRect.width);
    if (w > 100 && Math.abs(w - drawn.W) > 1) { S.chartW = w; draw(); }
  }).observe(box);
  const centre = () => { const r = get(); return (r[0] + r[1]) / 2; };
  const bar = h("div", { class: "sim-zoombar" },
    h("button", { type: "button", title: "Zoom out", "aria-label": "Zoom out", onclick: () => zoomAt(centre(), 1.5) }, "−"),
    h("button", { type: "button", title: "Zoom in", "aria-label": "Zoom in", onclick: () => zoomAt(centre(), 1 / 1.5) }, "+"),
    h("button", { type: "button", class: "link", onclick: () => set(full) }, "Reset zoom"),
    h("label", { class: "check", title: "Zoom with the mouse wheel without holding Ctrl" },
      h("input", { type: "checkbox", checked: S.wheelZoom, onchange: (e) => { S.wheelZoom = e.target.checked; persist(); } }), " Scroll zoom"),
    h("span", { class: "grow" }),
    h("button", { type: "button", class: "link", title: "Save this chart as a picture", onclick: () => drawn && snapshot(drawn.svg, name) }, "Snapshot"));
  return h("div", {}, bar, box);
}

/** The chart as a PNG file. Colours come from the page's theme, so they are copied onto the picture's own elements. */
function snapshot(svg, name) {
  const box = svg.viewBox.baseVal, W = box.width, H = box.height, scale = 2;
  const copy = /** @type {SVGSVGElement} */ (svg.cloneNode(true));
  const from = [svg, ...svg.querySelectorAll("*")], to = [copy, ...copy.querySelectorAll("*")];
  from.forEach((el, i) => {
    const cs = getComputedStyle(el), style = /** @type {any} */ (to[i]).style;
    for (const k of ["fill", "stroke", "opacity", "stroke-width", "stroke-dasharray", "font-size", "font-family", "font-weight", "visibility"]) style.setProperty(k, cs.getPropertyValue(k));
  });
  copy.setAttribute("xmlns", SVGNS); copy.setAttribute("width", String(W * scale)); copy.setAttribute("height", String(H * scale));
  const panel = svg.closest(".sim-panel");
  copy.insertBefore(s("rect", { x: 0, y: 0, width: W, height: H, fill: panel ? getComputedStyle(panel).backgroundColor : "#fff" }), copy.firstChild);
  const failed = () => { S.error = "The picture could not be made in this browser."; render(); };
  const img = new Image();
  img.onload = () => {
    const canvas = document.createElement("canvas");
    canvas.width = W * scale; canvas.height = H * scale;
    const g = canvas.getContext("2d");
    if (!g) { failed(); return; }
    g.drawImage(img, 0, 0, W * scale, H * scale);
    canvas.toBlob((blob) => { if (!blob) { failed(); return; } saveBlob(blob, `${name}-${S.underlying}-${S.at.replace(/[-:T]/g, "")}.png`); }, "image/png");
  };
  img.onerror = failed;
  // A data: address, not a blob: one: the desk's Content-Security-Policy (img-src) refuses blob: pictures.
  img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(new XMLSerializer().serializeToString(copy));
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

const STEPS_MIN = [1, 2, 3, 5, 15];

/** Minute buttons for a chart over time; ``key`` is the state field and ``reload`` fetches again. */
function stepButtons(key, reload) {
  return h("span", { class: "sim-steps", role: "group", "aria-label": "Minutes between points" },
    ...STEPS_MIN.map((m) => h("button", { type: "button", "aria-pressed": String(S[key] === m), onclick: () => { S[key] = m; S.zoom[key] = null; work(reload); } }, `${m}m`)));
}

/** A line over time with the index on its own scale on the right (dotted), for P&L and the rolling straddle. */
function timeChart(pts, value, range, W, label, tip, withZero = true) {
  const H = 300;
  const [lo, hi] = range;
  const first = Math.max(0, Math.floor(lo)), last = Math.min(pts.length - 1, Math.ceil(hi));
  const seen = pts.slice(first, last + 1);
  const f = frame(W, H, [lo, hi], seen.map(value), { r: 58 }, withZero);
  const spots = seen.map((p) => p.spot), s0 = Math.min(...spots), s1 = Math.max(...spots), sp = (s1 - s0) || 1;
  const S0 = s0 - sp * 0.06, S1 = s1 + sp * 0.06;
  const Y2 = (v) => f.pad.t + (S1 - v) / (S1 - S0) * (H - f.pad.t - f.pad.b);
  const svg = s("svg", { class: "sim-chart", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": label });
  const plot = s("clipPath", { id: "sim-plot" });
  plot.append(s("rect", { x: f.pad.l, y: 0, width: W - f.pad.l - f.pad.r, height: H }));
  const defs = s("defs"); defs.append(plot); svg.append(defs);
  for (const v of ticks(f.y0, f.y1, 5)) svg.append(s("line", { x1: f.pad.l, x2: W - f.pad.r, y1: f.Y(v), y2: f.Y(v), stroke: "var(--line)" }),
    s("text", { x: f.pad.l - 6, y: f.Y(v) + 3, "text-anchor": "end" }, nf0.format(v)));
  for (const v of ticks(S0, S1, 5)) svg.append(s("text", { x: W - f.pad.r + 6, y: Y2(v) + 3, class: "spot-axis" }, nf0.format(v)));
  const every = Math.max(1, Math.ceil(seen.length / Math.max(2, Math.min(9, Math.floor(W / 115)))));
  seen.forEach((p, k) => { if (k % every === 0) svg.append(s("text", { x: f.X(first + k), y: H - 6, "text-anchor": "middle" }, `${dayMonth(p.at)} ${clockOf(p.at)}`)); });
  const g = s("g", { "clip-path": "url(#sim-plot)" });
  const line = (fn, Y) => seen.map((p, k) => `${k ? "L" : "M"}${f.X(first + k).toFixed(1)},${Y(fn(p)).toFixed(1)}`).join("");
  if (f.y0 < 0 && f.y1 > 0) g.append(s("line", { x1: f.pad.l, x2: W - f.pad.r, y1: f.Y(0), y2: f.Y(0), stroke: "var(--line-strong)" }));
  g.append(s("path", { d: line((p) => p.spot, Y2), fill: "none", stroke: "var(--muted)", "stroke-width": 1.2, "stroke-dasharray": "2 3" }),
    s("path", { d: line(value, f.Y), fill: "none", stroke: "var(--accent)", "stroke-width": 1.8 }));
  svg.append(g);
  hover(svg, f, W, H, (x) => {
    const at = lo + (x - f.pad.l) / (W - f.pad.l - f.pad.r) * (hi - lo);
    const i = Math.max(first, Math.min(last, Math.round(at)));
    return { x: f.X(i), lines: tip(pts[i]) };
  });
  return { svg, f, W };
}

function mtmChart() {
  const pts = S.mtm ? S.mtm.points : [];
  if (pts.length < 2) return h("p", { class: "hint" }, S.busy ? "Working out the P&L over time…" : "Step the clock past the first entry to see the P&L over time.");
  const best = Math.max(...pts.map((p) => p.pnl)), worst = Math.min(...pts.map((p) => p.pnl));
  const at = (p) => pts.find((x) => x.pnl === p);
  return h("div", {},
    h("div", { class: "sim-ctrl" }, stepButtons("mtmStep", loadMtm),
      h("span", { class: "legend" }, h("span", {}, h("i", { style: "border-color:var(--accent)" }), "P&L"),
        h("span", {}, h("i", { style: "border-color:var(--muted);border-top-style:dotted" }), `${S.underlying} (right scale)`)),
      h("span", { class: "grow" }),
      h("span", {}, "Max P&L: ", h("b", { class: "up" }, rupees(best)), h("small", { class: "src" }, ` ${clockOf(at(best).at)}`)),
      h("span", {}, "Min P&L: ", h("b", { class: "down" }, rupees(worst)), h("small", { class: "src" }, ` ${clockOf(at(worst).at)}`))),
    zoomable("mtmStep", [0, pts.length - 1], (range, W) => timeChart(pts, (p) => p.pnl, range, W, "P&L over time against the index",
      (p) => [`${dayMonth(p.at)} ${clockOf(p.at)}`, `P&L ${rupees(p.pnl)}`, `${S.underlying} ${nf2.format(p.spot)}`]), "pnl"),
    h("p", { class: "sim-note" }, `From the first entry to now, a point every ${S.mtm.every || S.mtmStep} min. Closed lots count at their exit price.`));
}

function straddleChart() {
  const d = S.straddle, pts = d ? d.points : [];
  if (pts.length < 2) return h("p", { class: "hint" }, S.busy ? "Working out the straddle…" : "Move the clock past 09:16 to see the day's straddle.");
  const first = pts[0].straddle, now = pts[pts.length - 1].straddle;
  const hi = Math.max(...pts.map((p) => p.straddle)), lo = Math.min(...pts.map((p) => p.straddle));
  return h("div", {},
    h("div", { class: "sim-ctrl" }, stepButtons("straddleStep", loadStraddle),
      h("span", { class: "legend" }, h("span", {}, h("i", { style: "border-color:var(--accent)" }), `ATM straddle, ${dayMonth(d.expiry)} expiry`),
        h("span", {}, h("i", { style: "border-color:var(--muted);border-top-style:dotted" }), `${S.underlying} (right scale)`)),
      h("span", { class: "grow" }),
      h("span", {}, "Open: ", h("b", {}, nf2.format(first))), h("span", {}, "Now: ", h("b", { class: cls(first - now) }, nf2.format(now))),
      h("span", {}, "High: ", h("b", {}, nf2.format(hi))), h("span", {}, "Low: ", h("b", {}, nf2.format(lo)))),
    zoomable("straddleStep", [0, pts.length - 1], (range, W) => timeChart(pts, (p) => p.straddle, range, W, "Rolling straddle",
      (p) => [`${dayMonth(p.at)} ${clockOf(p.at)}`, `${nf0.format(p.strike)} CE ${nf2.format(p.ce)} + PE ${nf2.format(p.pe)}`, `Straddle ${nf2.format(p.straddle)}${p.model ? " (model)" : ""}`,
        `${S.underlying} ${nf2.format(p.spot)}`], false), "straddle"),
    h("p", { class: "sim-note" }, "Call + put at the strike nearest the index each minute, so the strike moves with the index. A falling line is decay "
      + "that straddle sellers keep; a rising one is a move or rising volatility." + (pts.some((p) => p.model) ? " Some points are model prices: download the 1-minute history for real ones." : "")));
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
    h("button", { type: "button", class: "link", onclick: () => { S.legs = []; S.result = null; S.mtm = null; S.plan = null; S.undo = null; S.editing = null; persist(); render(); } }, "Clear"));
  const body = S.lower === "greeks" ? greeksTable() : S.lower === "table" ? targetTable() : positionsTable();
  const actions = h("div", { class: "sim-actions" },
    h("span", { class: "src" }, "Worth testing? Send these positions to"),
    h("button", { type: "button", class: "primary", title: "Test these positions over past days in Backtest → Option strategy", onclick: () => handOff("backtest") }, "Backtest"),
    h("button", { type: "button", title: "Make an F&O algo (paper or live) with these positions", onclick: () => handOff("algo") }, "Create algo"));
  return h("div", {}, tabs, body, footer(), addBar(), actions);
}

function positionsTable() {
  const expiries = (S.chain?.expiries || []).map((e) => e.date);
  const [sortKey, sortDir] = (S.sortBy || ":").split(":");
  const order = sortKey ? [...S.legs].sort((a, b) => (sortKey === "strike" ? (a.strike - b.strike) || a.kind.localeCompare(b.kind) : a.entry_at.localeCompare(b.entry_at)) * (sortDir === "down" ? -1 : 1)) : S.legs;
  const rows = order.map((g) => {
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
    h("thead", {}, h("tr", {}, ...["", "", "Lots", "Qty", "Entered", "Strike", "Expiry", "Entry", "LTP", "Delta", "P&L", "Lots exit", ""].map((t) => {
      const key = t === "Entered" ? "date" : t === "Strike" ? "strike" : "";
      if (!key) return h("th", {}, t);
      const on = sortKey === key, next = !on ? `${key}:up` : sortDir === "up" ? `${key}:down` : "";
      return h("th", {}, h("button", { type: "button", class: "sort", title: "Sort by " + t.toLowerCase(), onclick: () => { S.sortBy = next; persist(); render(); } },
        t, on ? (sortDir === "up" ? " ▲" : " ▼") : " ↕"));
    }))),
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
    greeksInWords(r.greeks.total),
    h("p", { class: "sim-note" }, "Greeks are for the open lots × lot size × multiplier, at each leg's own volatility."));
}

/** What the totals mean in rupees. The big move leaves out its direction: the average of one up and one down. */
function greeksInWords(t) {
  const far = S.result.spot * 0.01, near = S.result.spot * 0.004, round = (v) => Math.max(10, Math.round(v / 10) * 10);
  const a = round(near), b = round(far);
  const rows = [[`${S.underlying} rises ${a} points`, t.delta * a], [`${S.underlying} jumps ${b} points either way at once`, t.gamma * b * b / 2],
    ["One day passes", t.theta], ["Volatility rises 1 point", t.vega]];
  return h("dl", { class: "sim-words" }, ...rows.map(([what, v]) => h("div", {}, h("dt", {}, what), h("dd", { class: cls(v) }, "about " + (v > 0 ? "+" : "") + rupees(v)))));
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
    h("button", { type: "button", title: "Save these positions to a file you can import later or on another desk", onclick: exportFile }, "Export"),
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
        S.expiry = ""; S.drawer = ""; S.plan = null; S.undo = null; S.editing = null; move("");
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

// -- manual backtests: replayed trades kept together, and their results (desk/simlog.py) ----------------------------------

const testPath = (id, rest = "") => `/sim/tests/${encodeURIComponent(id)}${rest}`;
const longDate = (iso) => new Date(iso.slice(0, 10) + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });
const perCent = (v) => v == null ? "—" : (v < 0 ? "−" : "") + Math.abs(v).toLocaleString("en-IN", { maximumFractionDigits: 1 }) + "%";
const tradesWord = (n) => `${n} trade${n === 1 ? "" : "s"}`;

function pageSwitch() {
  const go = (page) => { if (S.run) toggleRun(false); S.page = page; S.error = ""; S.ask = ""; if (page === "tests") work(loadReport); else if (!S.chain) move(""); else { persist(); render(); } };
  return h("div", { class: "sim-pages", role: "group", "aria-label": "Page" },
    ...[["sim", "Simulator"], ["tests", "Manual backtests"]].map(([k, t]) => h("button", { type: "button", "aria-pressed": String(S.page === k), onclick: () => go(k) }, t)));
}

async function loadReport() {
  S.tests = (await api("/sim/tests")).items;
  if (!S.tests.some((t) => t.id === S.test)) S.test = S.tests[0]?.id || "";
  S.report = S.test ? await api(testPath(S.test, `?charges=${S.charges}`)) : null;
}

/** Add the positions to a backtest as one finished trade, and clear them for the next one. */
function addTrade(replace) {
  work(async () => {
    let id = replace ? S.editing.test : S.test;
    if (!id) {
      if (!S.newTest.trim()) throw new Error("Type a name for the new backtest first.");
      id = (await api("/sim/tests", { method: "POST", body: { name: S.newTest } })).id;
      S.test = id; S.newTest = "";
      S.tests = (await api("/sim/tests")).items;
    }
    const got = await api(testPath(id, "/trades"), { method: "POST", body: { underlying: S.underlying, at: S.at, legs: legsBody(), lot_size: S.lotSize,
      multiplier: S.multiplier, name: S.tradeName, notes: S.notes, trade_id: replace ? S.editing.trade : "" } });
    S.added = { test: id, name: got.name, net: got.trade.pnl - got.trade.charges, trades: got.trades, pnl: got.pnl, won: got.won_pct, changed: !!replace };
    Object.assign(S, { legs: [], result: null, mtm: null, plan: null, undo: null, notes: "", tradeName: "", editing: null });
    S.tests = (await api("/sim/tests")).items;
  });
}

function addBar() {
  const known = S.tests.some((t) => t.id === S.test);
  const e = S.editing;
  const enter = (fn) => (ev) => { if (ev.key === "Enter") { ev.preventDefault(); fn(); } };
  return h("div", { class: "sim-log" },
    e ? h("span", {}, "Changing a trade of ", h("b", {}, e.name)) : h("b", {}, "Manual backtest"),
    e ? null : h("select", { "aria-label": "Backtest to add this trade to", onchange: (ev) => { S.test = ev.target.value; persist(); render(); } },
      ...S.tests.map((t) => h("option", { value: t.id, selected: t.id === S.test }, `${t.name} (${t.trades})`)),
      h("option", { value: "", selected: !known }, "New backtest…")),
    e || known ? null : h("input", { type: "text", maxlength: 80, placeholder: "Backtest name", "aria-label": "Backtest name", value: S.newTest,
      oninput: (ev) => { S.newTest = ev.target.value; }, onkeydown: enter(() => addTrade(false)) }),
    h("input", { type: "text", maxlength: 80, placeholder: "Trade name (optional)", "aria-label": "Trade name", value: S.tradeName,
      oninput: (ev) => { S.tradeName = ev.target.value; }, onkeydown: enter(() => addTrade(!!e)) }),
    h("button", { type: "button", class: "primary", onclick: () => addTrade(!!e) }, e ? "Save changes" : "Add trade"),
    e ? h("button", { type: "button", onclick: () => { S.editing = null; S.tradeName = ""; persist(); render(); } }, "Stop changing") : null,
    h("small", {}, `Open lots are closed at the price now (${dayMonth(S.at)} ${clockOf(S.at)}). Then the positions clear for your next trade.`));
}

function addedLine() {
  const a = S.added;
  if (!a) return null;
  return h("div", { class: "sim-added", role: "status" },
    h("span", {}, a.changed ? "Trade changed in " : "Trade added to ", h("b", {}, a.name), ": ", h("b", { class: cls(a.net) }, rupees(a.net)), " after charges."),
    h("span", {}, `Now ${tradesWord(a.trades)}, `, h("b", { class: cls(a.pnl) }, rupees(a.pnl)), ` in total, ${perCent(a.won)} won.`),
    h("button", { type: "button", class: "link", onclick: () => { S.added = null; S.test = a.test; S.page = "tests"; work(loadReport); } }, "See results"),
    h("button", { type: "button", class: "link", "aria-label": "Close", onclick: () => { S.added = null; render(); } }, "✕"));
}

function testsPage() {
  const r = S.report;
  if (!S.tests.length) return [h("div", { class: "sim-panel" }, h("h3", {}, "No manual backtest yet"),
    h("p", {}, "In the Simulator, open a position at a past minute, move the clock to when you would have exited, and press ", h("b", {}, "Add trade"),
      " under the positions. Repeat for each day or week you want to test. The results over the whole period build up here."),
    h("button", { type: "button", class: "primary", onclick: () => { S.page = "sim"; if (S.chain) { persist(); render(); } else move(""); } }, "Go to the Simulator"))];
  const pick = h("div", { class: "sim-tests", role: "group", "aria-label": "Backtests" }, ...S.tests.map((t) => h("button", { type: "button", "aria-pressed": String(t.id === S.test),
    onclick: () => { S.test = t.id; S.openTrades.clear(); S.ask = ""; S.rename = null; work(loadReport); } },
    h("b", {}, t.name), h("small", {}, tradesWord(t.trades), t.trades ? [" · ", h("span", { class: cls(t.pnl) }, rupees(t.pnl))] : null))));
  if (!r || r.id !== S.test) return [pick, h("div", { class: "sim-panel" }, S.busy ? "Loading…" : "Pick a backtest.")];
  const st = r.stats;
  return [pick, h("div", { class: "sim-panel" }, testHead(r, st),
    st ? [resultGroups(st), r.notes.length ? h("ul", { class: "sim-cautions" }, ...r.notes.map((n) => h("li", {}, n))) : null,
      h("div", { class: "sim-two" }, h("div", {}, h("h4", {}, "Profit and loss as trades closed"), equityChart(r.curve)), h("div", {}, h("h4", {}, "By month"), monthTable(r.months)))]
      : h("p", { class: "hint" }, "No trades in this backtest yet. Add them from the Simulator.")),
  st ? h("div", { class: "sim-panel sim-drawer" }, h("div", { class: "sim-head" }, h("h3", {}, "Trades"),
    h("button", { type: "button", class: "link", onclick: () => { if (S.openTrades.size) S.openTrades.clear(); else r.trades.forEach((t) => S.openTrades.add(t.id)); render(); } }, S.openTrades.size ? "Hide all positions" : "Show all positions")),
  ...r.trades.map((t, i) => tradeRow(t, i + 1))) : null,
  st ? h("p", { class: "sim-note" }, "Percentages are of the estimated margin; for the whole backtest, of the largest margin needed at one time. Drawdown counts closed trades only, "
    + "not the loss a trade was sitting on before it closed. Charges and margin use today's rates. Fills are at the last price, with no bid-ask spread.") : null];
}

function testHead(r, st) {
  const saveName = () => work(async () => { await api(testPath(r.id), { method: "POST", body: { name: S.rename } }); S.rename = null; await loadReport(); });
  return h("div", { class: "sim-testhead" },
    S.rename != null ? h("span", { class: "sim-bar" }, h("input", { type: "text", maxlength: 80, value: S.rename, "aria-label": "Backtest name", oninput: (e) => { S.rename = e.target.value; },
      onkeydown: (e) => { if (e.key === "Enter") saveName(); } }), h("button", { type: "button", class: "primary", onclick: saveName }, "Save name"), h("button", { type: "button", onclick: () => { S.rename = null; render(); } }, "Cancel"))
      : h("div", {}, h("h3", {}, r.name), st ? h("small", {}, `${longDate(st.from)} to ${longDate(st.to)} · ${[...new Set(r.trades.map((t) => t.underlying))].join(", ")}`) : null),
    h("span", { class: "grow" }),
    h("label", { class: "sim-check" }, h("input", { type: "checkbox", checked: S.charges, onchange: (e) => { S.charges = e.target.checked; work(loadReport); } }), "Count charges"),
    st ? h("button", { type: "button", onclick: exportTest }, "Download Excel") : null,
    S.rename == null ? h("button", { type: "button", onclick: () => { S.rename = r.name; render(); } }, "Rename") : null,
    S.ask === "test" ? h("span", { class: "sim-bar" }, `Delete this backtest and its ${tradesWord(r.trades.length)}?`,
      h("button", { type: "button", onclick: () => work(async () => { await api(testPath(r.id), { method: "DELETE" }); if (S.editing?.test === r.id) S.editing = null; if (S.added?.test === r.id) S.added = null; S.ask = ""; S.test = ""; await loadReport(); }) }, "Yes, delete"),
      h("button", { type: "button", onclick: () => { S.ask = ""; render(); } }, "Keep"))
      : h("button", { type: "button", onclick: () => { S.ask = "test"; render(); } }, "Delete"));
}

async function exportTest() {
  try {
    const response = await (/** @type {any} */ (window).deskFetch || fetch)("/api" + testPath(S.test, `/export.xlsx?charges=${S.charges}`), { headers: { "X-Desk-Token": TOKEN } });
    if (!response.ok) throw new Error(`Download failed (${response.status})`);
    const match = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") || "");
    saveBlob(await response.blob(), match ? match[1] : "manual-backtest.xlsx");
  } catch (err) { S.error = err.message || String(err); render(); }
}

function resultGroups(st) {
  const line = (label, value, klass, extra) => h("div", {}, h("dt", {}, label), h("dd", {}, h("b", { class: klass || "" }, value), extra ? h("small", {}, extra) : null));
  const group = (title, ...rows) => h("dl", {}, h("h4", {}, title), ...rows);
  return h("div", { class: "sim-results" },
    group("Result", line("Total profit/loss", rupees(st.pnl), "big " + cls(st.pnl), st.return_pct == null ? "" : `${perCent(st.return_pct)} on ${rupees(st.margin)} margin`),
      line("Average per trade", rupees(st.average), cls(st.average)), line("Best trade", rupees(st.best), cls(st.best)), line("Worst trade", rupees(st.worst), cls(st.worst)),
      line(S.charges ? "Charges (taken off)" : "Charges (not counted)", rupees(st.charges))),
    group("Wins and losses", line("Total trades", String(st.trades), "", st.flat ? `${st.flat} at zero` : ""), line("Won", perCent(st.won_pct), "up", tradesWord(st.won)), line("Lost", perCent(st.lost_pct), "down", tradesWord(st.lost)),
      line("Average win", rupees(st.average_win), "up"), line("Average loss", rupees(st.average_loss), "down"),
      line("Average win ÷ average loss", st.win_loss == null ? "—" : st.win_loss.toFixed(2))),
    group("Risk", line("Maximum drawdown", rupees(st.drawdown), "down", st.drawdown < 0 ? `${perCent(st.drawdown_pct)} · ${dayMonth(st.drawdown_from)} to ${longDate(st.drawdown_to)}` : ""),
      line("Longest losing run", tradesWord(st.longest_loss)), line("Longest winning run", tradesWord(st.longest_win)),
      line("Profit factor", st.profit_factor == null ? "—" : st.profit_factor.toFixed(2), "", "all wins ÷ all losses"),
      line("Average time held", `${st.days_held} days`)));
}

/** Total P&L after each close, evenly spaced (replayed days are often far apart), with the fall from the last high shaded. */
function equityChart(curve) {
  const W = (S.root?.clientWidth || 800) < 700 ? 380 : 720, H = W < 700 ? 240 : 260, step = new Map(curve.map((p, i) => [p, i]));
  const time = (p) => /** @type {number} */ (step.get(p));
  const xs = curve.map(time), f = frame(W, H, xs, curve.map((p) => p.total));
  const svg = s("svg", { class: "sim-chart", viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Total profit and loss after each trade closed" });
  for (const v of ticks(f.y0, f.y1, 5)) svg.append(s("line", { x1: f.pad.l, x2: W - f.pad.r, y1: f.Y(v), y2: f.Y(v), stroke: "var(--line)" }),
    s("text", { x: f.pad.l - 6, y: f.Y(v) + 3, "text-anchor": "end" }, compact(v)));
  const last = curve.length - 1, labels = [...new Set((W < 700 ? [0, 0.5, 1] : [0, 0.25, 0.5, 0.75, 1]).map((k) => Math.round(k * last)))];
  for (const i of labels) svg.append(s("text", { x: f.X(i), y: H - 6, "text-anchor": i === 0 ? "start" : i === last ? "end" : "middle" },
    new Date(curve[i].at + ":00").toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "2-digit" })));
  const path = (get, from = curve) => from.map((p, i) => `${i ? "L" : "M"}${f.X(time(p)).toFixed(1)},${f.Y(get(p)).toFixed(1)}`).join("");
  svg.append(s("path", { d: path((p) => p.total - p.drawdown) + path((p) => p.total, [...curve].reverse()).replace("M", "L") + "Z", fill: "var(--bad)", opacity: 0.14 }),
    s("line", { x1: f.pad.l, x2: W - f.pad.r, y1: f.Y(0), y2: f.Y(0), stroke: "var(--line-strong)" }),
    s("path", { d: path((p) => p.total), fill: "none", stroke: "var(--accent)", "stroke-width": 1.8 }));
  if (curve.length <= 80) for (const p of curve.slice(1)) svg.append(s("circle", { cx: f.X(time(p)), cy: f.Y(p.total), r: 2.6, fill: p.pnl < 0 ? "var(--bad)" : "var(--good)" }));
  hover(svg, f, W, H, (x) => {
    const p = curve.reduce((a, b) => Math.abs(f.X(time(b)) - x) < Math.abs(f.X(time(a)) - x) ? b : a);
    return { x: f.X(time(p)), lines: [longDate(p.at), `Total ${rupees(p.total)}`, ...(p.trades ? [`${tradesWord(p.trades)}: ${rupees(p.pnl)}`] : ["Start"]), ...(p.drawdown < 0 ? [`Below the high by ${rupees(-p.drawdown)}`] : [])] };
  });
  return svg;
}

function monthTable(months) {
  const top = Math.max(...months.map((m) => Math.abs(m.pnl)), 1);
  return h("div", { class: "sim-months" }, h("table", {}, h("thead", {}, h("tr", {}, ...["Month", "Trades", "Won", "P&L", ""].map((t) => h("th", {}, t)))),
    h("tbody", {}, ...months.map((m) => h("tr", {}, h("td", {}, new Date(m.month + "-01T00:00:00").toLocaleDateString("en-IN", { month: "short", year: "numeric" })),
      h("td", {}, String(m.trades)), h("td", {}, String(m.won)), h("td", { class: cls(m.pnl) }, rupees(m.pnl)),
      h("td", { class: "bar" }, h("i", { class: m.pnl < 0 ? "neg" : "pos", style: `width:${Math.max(2, Math.abs(m.pnl) / top * 100)}%` })))))));
}

/** Open a recorded trade in the simulator, as it was when added; "Save changes" there puts it back. */
function openTrade(t) {
  if (S.legs.length && !S.editing && !window.confirm("The Simulator has positions you have not saved. Replace them with this trade?")) return;
  Object.assign(S, { page: "sim", underlying: t.underlying, at: t.at, expiry: "", legs: JSON.parse(JSON.stringify(t.legs)), lotSize: t.lot_size, multiplier: t.multiplier, notes: t.notes,
    tradeName: t.name, zoom: {}, plan: null, undo: null, added: null, drawer: "", targetFollows: true, spotRef: null, editing: { test: S.test, trade: t.id, name: S.report.name } });
  move("");
}

function tradeRow(t, n) {
  const open = S.openTrades.has(t.id), at = testPath(S.test, "/trades/" + encodeURIComponent(t.id));
  const others = S.tests.filter((x) => x.id !== S.test);
  const change = (body) => work(async () => { try { await api(at, { method: "POST", body }); } finally { await loadReport(); } });
  const edit = (key, placeholder) => h("input", { type: "text", value: t[key], placeholder, "aria-label": placeholder, maxlength: key === "name" ? 80 : 4000,
    onchange: (e) => change({ [key]: e.target.value }) });
  return h("section", { class: "sim-trade" },
    h("button", { type: "button", class: "sim-tradehead", "aria-expanded": String(open), onclick: () => { if (open) S.openTrades.delete(t.id); else S.openTrades.add(t.id); render(); } },
      h("span", { class: "n" }, String(n)),
      h("span", { class: "what" }, h("b", {}, t.name || `${t.underlying} ${dayMonth(t.opened)}`), h("small", {}, `${dayMonth(t.opened)} ${clockOf(t.opened)} to ${dayMonth(t.closed)} ${clockOf(t.closed)}`, t.model ? " · model prices" : "", t.notes && !open ? " · has notes" : "")),
      h("span", { class: "sum" }, h("b", { class: cls(t.net) }, rupees(t.net)), h("small", {}, t.net_pct == null ? "" : perCent(t.net_pct) + " of margin")), h("i", {}, open ? "▾" : "▸")),
    open ? h("div", { class: "sim-tradebody" }, h("div", { class: "sim-pos" }, h("table", {},
      h("thead", {}, h("tr", {}, ...["", "Lots", "Contract", "In", "Out", "Entry", "Exit", "Points", "P&L", "Charges", "Delta in"].map((x) => h("th", {}, x)))),
      h("tbody", {}, ...t.rows.map((g) => h("tr", {}, h("td", {}, h("span", { class: g.side === "B" ? "side-b" : "side-s" }, g.side)), h("td", {}, String(g.lots)),
        h("td", {}, g.kind === "FUT" ? "FUT" : `${nf0.format(g.strike)} ${g.kind}`, h("span", { class: "src" }, " " + shortDate(g.expiry))),
        h("td", {}, `${dayMonth(g.entry_at)}, ${clockOf(g.entry_at)}`), h("td", {}, `${dayMonth(g.exit_at)}, ${clockOf(g.exit_at)}`, g.exits.length > 1 ? h("span", { class: "src" }, ` in ${g.exits.length} parts`) : null),
        h("td", {}, nf2.format(g.entry), srcTag(g.entry_src)), h("td", {}, nf2.format(g.exit), ...[...new Set(g.exits.map((x) => x.src))].map(srcTag)),
        h("td", { class: cls(g.points) }, signed(g.points), g.pct == null ? null : h("span", { class: "src" }, ` ${perCent(g.pct)}`)), h("td", { class: cls(g.pnl) }, rupees(g.pnl)), h("td", {}, rupees(g.charges)), h("td", {}, g.delta ?? "—")))))),
    h("p", { class: "sim-note" }, `Before charges ${rupees(t.pnl)}, charges ${rupees(t.charges)}, estimated margin ${rupees(t.margin)}. Lot size ${t.lot_size}${t.multiplier > 1 ? ` × ${t.multiplier}` : ""}.`),
    h("div", { class: "sim-bar" }, edit("name", "Trade name"), h("span", { class: "grow" }, edit("notes", "Notes")),
      h("button", { type: "button", onclick: () => openTrade(t) }, "Open in Simulator"),
      others.length ? h("select", { "aria-label": "Move or copy to another backtest", onchange: (e) => { const [how, id] = e.target.value.split(":"); if (id) change({ [how]: id }); } },
        h("option", { value: "" }, "Move or copy to…"), ...others.map((x) => h("option", { value: "move_to:" + x.id }, "Move to " + x.name)), ...others.map((x) => h("option", { value: "copy_to:" + x.id }, "Copy to " + x.name))) : null,
      S.ask === t.id ? [h("button", { type: "button", onclick: () => work(async () => { await api(at, { method: "DELETE" }); if (S.editing?.trade === t.id) S.editing = null; S.ask = ""; await loadReport(); }) }, "Yes, remove"), h("button", { type: "button", onclick: () => { S.ask = ""; render(); } }, "Keep")]
        : h("button", { type: "button", onclick: () => { S.ask = t.id; render(); } }, "Remove"))) : null);
}

const srcTag = (src) => h("span", { class: "src" + (src === "model" ? " model" : ""), title: src === "typed" ? "Price typed by you" : "Price from: " + (SRC[src] || src) }, SRC_SHORT[src] || src);

// -- entry points ------------------------------------------------------------------------------------------------------

export async function mount(root) {
  if (!document.querySelector('link[href="/static/simulator.css"]')) document.head.append(h("link", { rel: "stylesheet", href: "/static/simulator.css" }));
  S.root = root; S.shown = true;
  if (!S.chain) load();
  if (!S.strategies.length) api("/sim/strategies").then((x) => { S.strategies = x.items; render(); }).catch(() => { /* the panel says so */ });
  api("/sim/tests").then((x) => { S.tests = x.items; if (S.page !== "tests") render(); }).catch(() => { /* asked again on use */ });
  render();
  if (S.page === "tests") await work(loadReport);
  else await move("");
}

export function hide() {
  S.shown = false;
  if (S.run) toggleRun(false);
  clearTimeout(S.histTimer);
}
