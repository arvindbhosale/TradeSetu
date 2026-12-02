// @ts-check
// Market tools → Order flow (estimate): footprint candles, strong buying/selling and buyers/sellers zones for index
// and stock futures. The desk records Kite's stream and builds the numbers (desk/orderflow.py); this file draws them.
// Loaded the first time the tool opens.

const TOKEN = typeof document === "undefined" ? "" : /** @type {HTMLMetaElement|null} */ (document.querySelector('meta[name="desk-token"]'))?.content || "";
const SVGNS = "http://www.w3.org/2000/svg";
const nf0 = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
const nf2 = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const REFRESH_MS = 3000;
const INDEXES = ["NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "SENSEX"];

/** @param {string} tag @param {Record<string, any>} [attrs] @param {...any} kids */
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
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

async function api(path, options = {}) {
  let response;
  const headers = { "X-Desk-Token": TOKEN, ...(options.body ? { "Content-Type": "application/json" } : {}) };
  try { response = await (window.deskFetch || fetch)("/api" + path, { ...options, headers }); }
  catch (err) { throw window.deskFetch ? err : new Error("The desk is not answering."); }
  let payload = null;
  try { payload = await response.json(); } catch (err) { /* empty */ }
  if (!response.ok) {
    if (response.status === 401 && payload && payload.signed_out) window.location.replace("/login");
    throw new Error((payload && (payload.error || payload.detail)) || `Request failed (${response.status})`);
  }
  return payload;
}

/** A Buy or Sell amount: "7", "2.5", "240", "1.2k", "19k". */
export function amount(v) {
  if (v == null) return "–";
  const a = Math.abs(v);
  if (a >= 9999.5) return (v / 1000).toFixed(0) + "k";
  if (a >= 999.5) return (v / 1000).toFixed(1) + "k";
  if (a >= 10 || Number.isInteger(v)) return nf0.format(v);
  return v.toFixed(1);
}
const signed = (v) => (v == null ? "–" : (v > 0 ? "+" : v < 0 ? "−" : "") + amount(Math.abs(v)));
const priceText = (p) => (p == null ? "–" : Number.isInteger(p) ? nf0.format(p) : nf2.format(p));

/** "24,575–590" when both ends share the thousands, else both in full. */
export function shortRange(lo, hi) {
  const a = priceText(lo), b = priceText(hi);
  if (Number.isInteger(lo) && Number.isInteger(hi) && Math.floor(lo / 1000) === Math.floor(hi / 1000) && hi >= 1000) return `${a}–${String(hi % 1000).padStart(3, "0")}`;
  return `${a}–${b}`;
}

/** The nearest active buyers zone at or below the price and sellers zone at or above it. */
export function nearestZones(zones, price) {
  const live = (zones || []).filter((z) => z.end == null);
  let buyers = null, sellers = null;
  for (const z of live) {
    if (z.kind === "buyers" && (price == null || z.lo <= price) && (!buyers || z.hi > buyers.hi)) buyers = z;
    if (z.kind === "sellers" && (price == null || z.hi >= price) && (!sellers || z.lo < sellers.lo)) sellers = z;
  }
  return { buyers, sellers };
}

// -- state -------------------------------------------------------------------------------------------------------------

const OF = {
  root: /** @type {HTMLElement|null} */ (null), built: false, data: /** @type {any} */ (null), timer: 0, seq: 0,
  name: "NIFTY", tf: 5, view: "fp", zones: true, step: 0, ratio: 3, stack: 3, min: 0, end: "touch", method: "quote",
  unit: "lots", day: "", auto: true, offset: 0, stocks: /** @type {string[]|null} */ (null),
};
const KEEP = ["name", "tf", "view", "zones", "step", "ratio", "stack", "min", "end", "method", "unit", "auto"];
const remember = () => { try { localStorage.setItem("orderflow", JSON.stringify(Object.fromEntries(KEEP.map((k) => [k, OF[k]])))); } catch (err) { /* private window */ } };
try { const saved = JSON.parse(localStorage.getItem("orderflow") || "{}"); for (const k of KEEP) if (k in saved) OF[k] = saved[k]; } catch (err) { /* none */ }

export function hide() { clearInterval(OF.timer); OF.timer = 0; }

/** @param {HTMLElement} root */
export async function mount(root) {
  OF.root = root;
  if (!OF.built) build(root);
  loadStocks();
  await load();
  hide();
  OF.timer = window.setInterval(() => { if (OF.auto && OF.data && OF.data.live && !document.hidden && root.offsetParent) load(true); }, REFRESH_MS);
}

function seg(id, label, options, current, onPick) {
  return h("span", { class: "seg", id, role: "group", "aria-label": label },
    options.map(([v, text]) => h("button", { type: "button", "data-v": String(v), "aria-pressed": String(String(v) === String(current)), onclick: () => onPick(v) }, text)));
}
function press(root, id, v) { root.querySelectorAll(`#${id} button`).forEach((b) => b.setAttribute("aria-pressed", String(/** @type {HTMLElement} */ (b).dataset.v === String(v)))); }
const num = (e, lo, hi, dflt) => { const v = Number(e.target.value); return Number.isFinite(v) ? Math.max(lo, Math.min(hi, v)) : dflt; };

function build(root) {
  OF.built = true;
  const pickName = (v) => { OF.name = v; OF.offset = 0; OF.day = ""; remember(); press(root, "of-name", v); /** @type {HTMLInputElement} */ (root.querySelector("#of-stock")).value = ""; load(); };
  const reload = () => { remember(); load(); };
  root.replaceChildren(
    h("div", { class: "panel" },
      h("div", { class: "jobhead" }, h("h2", {}, "Order flow (estimate)"), h("span", { class: "hint of-status", id: "of-status" })),
      h("div", { class: "of-warn" }, h("b", {}, "Estimated Buy and Sell split. "),
        "Kite sends about one update a second (last price, total volume, best 5 bids and offers), not every trade. For each update the desk puts the new volume at the last price and counts it as Buy when it traded at the offer, Sell at the bid. Use it to spot heavy one-sided activity, not exact counts. Recording starts when the desk is running with Kite's live stream; there is no history before that."),
      h("div", { class: "oim-controls" },
        seg("of-name", "Future", INDEXES.map((n) => [n, n]), OF.name, pickName),
        h("label", { class: "inline" }, h("input", { id: "of-stock", type: "search", list: "of-stocks", placeholder: "Stock future, e.g. RELIANCE", autocomplete: "off",
          onchange: (e) => { const v = e.target.value.trim().toUpperCase(); if (v) { OF.name = v; OF.offset = 0; OF.day = ""; press(root, "of-name", ""); remember(); load(); } } }),
        h("datalist", { id: "of-stocks" }))),
      h("div", { class: "oim-controls" },
        h("span", { class: "hint inline-label" }, "Each candle"),
        seg("of-tf", "Each candle", [[1, "1 min"], [3, "3 min"], [5, "5 min"], [15, "15 min"]], OF.tf, (v) => { OF.tf = v; OF.offset = 0; press(root, "of-tf", v); reload(); }),
        h("span", { class: "hint inline-label" }, "Show"),
        seg("of-view", "Show", [["fp", "Footprint"], ["imb", "Imbalance"]], OF.view, (v) => { OF.view = v; remember(); press(root, "of-view", v); draw(); }),
        h("label", { class: "check" }, h("input", { type: "checkbox", checked: OF.zones, onchange: (e) => { OF.zones = e.target.checked; remember(); draw(); } }), " Buyers / sellers zones")),
      h("details", { class: "oim-adv" }, h("summary", {}, "Advanced"),
        h("div", { class: "row" },
          h("label", {}, "Price step for each row (0 = automatic) ", h("input", { id: "of-step", type: "number", min: 0, step: "any", value: OF.step, onchange: (e) => { OF.step = num(e, 0, 1000, 0); reload(); } })),
          h("label", {}, "Strong when one side is at least ", h("input", { type: "number", min: 1.5, max: 10, step: 0.5, value: OF.ratio, onchange: (e) => { OF.ratio = num(e, 1.5, 10, 3); reload(); } }), " × the other"),
          h("label", {}, "Strong rows in a row for a zone ", h("input", { type: "number", min: 2, max: 10, step: 1, value: OF.stack, onchange: (e) => { OF.stack = num(e, 2, 10, 3); reload(); } })),
          h("label", {}, "Ignore rows smaller than (0 = automatic) ", h("input", { id: "of-min", type: "number", min: 0, step: "any", value: OF.min, onchange: (e) => { OF.min = num(e, 0, 1e9, 0); reload(); } })),
          h("label", {}, "Zone ends when price ", h("select", { onchange: (e) => { OF.end = e.target.value; reload(); } },
            h("option", { value: "touch", selected: OF.end === "touch" }, "Trades through it"), h("option", { value: "close", selected: OF.end === "close" }, "Closes through it"))),
          h("label", {}, "Split Buy / Sell using ", h("select", { onchange: (e) => { OF.method = e.target.value; reload(); } },
            h("option", { value: "quote", selected: OF.method === "quote" }, "Bid and offer, then price move"), h("option", { value: "move", selected: OF.method === "move" }, "Price move only"))),
          h("label", {}, "Show quantity in ", h("select", { onchange: (e) => { OF.unit = e.target.value; reload(); } },
            h("option", { value: "lots", selected: OF.unit === "lots" }, "Lots"), h("option", { value: "quantity", selected: OF.unit === "quantity" }, "Quantity"))),
          h("label", {}, "Roll to next month this many days before expiry ", h("input", { id: "of-roll", type: "number", min: 0, max: 10, step: 1, value: 3,
            onchange: async (e) => { try { await api("/tools/orderflow/prefs", { method: "PUT", body: JSON.stringify({ roll_days: num(e, 0, 10, 3) }) }); load(); } catch (err) { showError(err); } } })),
          h("label", {}, "Day ", h("select", { id: "of-day", onchange: (e) => { OF.day = e.target.value; OF.offset = 0; load(); } }, h("option", { value: "" }, "Today"))),
          h("label", { class: "check" }, h("input", { type: "checkbox", checked: OF.auto, onchange: (e) => { OF.auto = e.target.checked; remember(); } }), " Update every few seconds while the market is open")),
        h("p", { class: "hint", id: "of-recorded" }),
        h("p", { class: "hint" }, "Strong buying: Buy at a price is at least the chosen times the Sell one row lower (the diagonal comparison order flow tools use). Strong selling: Sell at least that times the Buy one row higher. Rows smaller than the minimum are never strong. When a second has trades at several prices, all of its volume goes to the last price, so 1-minute candles on fast moves are less exact. The continuous future is the near month until the roll day, then the next month; each day stays on the contract it started with, and zones from the old month are not carried over."))),
    h("div", { id: "of-error", class: "error", hidden: true }),
    h("div", { class: "tiles", id: "of-tiles" }),
    h("div", { class: "panel" },
      h("div", { class: "jobhead" }, h("h2", { id: "of-title" }, "Footprint"), h("div", { class: "oim-legend", id: "of-legend" })),
      h("div", { class: "of-rec hint", id: "of-rec" }),
      h("div", { class: "of-nav" },
        h("button", { type: "button", id: "of-earlier", onclick: () => { OF.offset += pageSize(); draw(); } }, "◀ Earlier"),
        h("button", { type: "button", id: "of-later", onclick: () => { OF.offset = Math.max(0, OF.offset - pageSize()); draw(); } }, "Later ▶"),
        h("button", { type: "button", id: "of-latest", onclick: () => { OF.offset = 0; draw(); } }, "Latest")),
      h("div", { class: "of-wrap", id: "of-chart" }),
      h("div", { id: "of-notes" })));
  window.addEventListener("resize", () => { if (OF.root && OF.root.offsetParent) draw(); });
}

async function loadStocks() {
  if (OF.stocks) return;
  try {
    const u = await api("/tools/oimap/underlyings");
    OF.stocks = u.stocks || [];
    OF.root?.querySelector("#of-stocks")?.replaceChildren(...(OF.stocks || []).map((n) => h("option", { value: n })));
  } catch (err) { OF.stocks = []; }
}

function showError(err) {
  const box = /** @type {HTMLElement} */ (OF.root?.querySelector("#of-error"));
  if (!box) return;
  box.hidden = !err; box.textContent = err ? err.message : "";
}

async function load(quiet = false) {
  if (!OF.root) return;
  const root = OF.root, seq = ++OF.seq;
  const status = /** @type {HTMLElement} */ (root.querySelector("#of-status"));
  if (!quiet) status.textContent = "Reading…";
  const q = new URLSearchParams({ name: OF.name, tf: String(OF.tf), step: String(OF.step || 0), ratio: String(OF.ratio), stack: String(OF.stack),
    min_size: String(OF.min || 0), end: OF.end, method: OF.method, unit: OF.unit });
  if (OF.day) q.set("day", OF.day);
  try {
    const data = await api("/tools/orderflow?" + q);
    if (seq !== OF.seq) return;
    OF.data = data;
    showError(null);
    status.textContent = `${data.live ? "Live" : "Day " + data.day} · updated ${data.at.slice(11, 19)}`;
    const days = /** @type {HTMLSelectElement} */ (root.querySelector("#of-day"));
    const today = data.at.slice(0, 10);
    days.replaceChildren(h("option", { value: "", selected: !OF.day }, "Today"),
      ...data.days.filter((d) => d !== today).map((d) => h("option", { value: d, selected: d === OF.day }, d)));
    /** @type {HTMLInputElement} */ (root.querySelector("#of-roll")).value = String(data.roll_days);
    draw();
    if (!quiet) recorded(data.name);
  } catch (err) {
    if (seq !== OF.seq) return;
    status.textContent = "";
    showError(err);
  }
}

async function recorded(name) {
  const el = /** @type {HTMLElement} */ (OF.root?.querySelector("#of-recorded"));
  if (!el) return;
  try {
    const st = await api("/tools/orderflow/status");
    el.replaceChildren(`Recorded every market day while the desk runs: ${st.names.join(", ") || "nothing"} (up to 6; opening another adds it). `,
      st.names.includes(name) ? h("button", { type: "button", class: "linkish", onclick: async () => {
        try { await api("/tools/orderflow/prefs", { method: "PUT", body: JSON.stringify({ stop: name }) }); recorded(name); } catch (err) { showError(err); } } }, `Stop recording ${name}`) : "",
      st.problem ? h("span", {}, " " + st.problem) : "");
  } catch (err) { el.textContent = ""; }
}

// -- drawing -------------------------------------------------------------------------------------------------------------

function layout() {
  const host = /** @type {HTMLElement} */ (OF.root?.querySelector("#of-chart"));
  const avail = Math.max(300, host?.clientWidth || 900);
  const small = avail < 620, fp = OF.view === "fp";
  let widest = 3;
  if (fp && OF.data) for (const c of OF.data.candles) for (const r of c.rows) widest = Math.max(widest, amount(r[1]).length, amount(r[2]).length);
  const cw = fp ? (small ? 64 : 78) + (widest - 3) * (small ? 10 : 12) : (small ? 46 : 58);
  const axisW = small ? 62 : 120, profW = small ? 0 : 78;
  const n = Math.max(3, Math.floor((avail - axisW - profW - 4) / cw));
  return { host, avail, small, cw, axisW, profW, n };
}
function pageSize() { return Math.max(1, layout().n - 1); }

function draw() {
  const d = OF.data, root = OF.root;
  if (!d || !root) return;
  const unit = d.unit === "lots" ? "lots" : "qty";
  const all = d.candles, lastC = all[all.length - 1];
  const near = nearestZones(d.zones, d.price);
  const tile = (k, v, sub, cls) => h("div", { class: "tile" + (cls ? " " + cls : "") }, h("div", { class: "k" }, k), h("div", { class: "v" }, v), h("div", { class: "s" }, sub));
  const zoneText = (z) => (z ? `${priceText(z.lo)} – ${priceText(z.hi)}` : "None now");
  const away = (z, below) => {
    if (!z || d.price == null) return z ? "since " + z.since : "needs " + d.stack + " strong rows in a row";
    const gap = below ? d.price - z.hi : z.lo - d.price;
    return (gap <= 0 ? "price is inside it" : `${priceText(Math.round(gap * 100) / 100)} points ${below ? "below" : "above"}`) + ` · since ${z.since}`;
  };
  const expiry = d.expiry ? new Date(d.expiry + "T00:00:00").toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" }) : "";
  root.querySelector("#of-tiles")?.replaceChildren(
    tile(`${d.name} future`, d.price == null ? "–" : nf2.format(d.price), d.contract ? `${d.contract.split(":")[1]} · rolls ${d.roll_days} day${d.roll_days === 1 ? "" : "s"} before expiry` : "no contract yet"),
    tile(lastC ? `This candle (${lastC.t}), Buy − Sell` : "This candle, Buy − Sell", lastC ? signed(lastC.delta) + " " + unit : "–", lastC ? `${amount(lastC.volume)} ${unit} traded` : "nothing recorded yet", lastC ? (lastC.delta >= 0 ? "of-up" : "of-down") : ""),
    tile("Today, Buy − Sell", lastC ? signed(lastC.cum) + " " + unit : "–", d.started ? `since ${d.started.slice(0, 5)}, estimated` : "estimated", lastC ? (lastC.cum >= 0 ? "of-up" : "of-down") : ""),
    tile("Nearest buyers zone", zoneText(near.buyers), away(near.buyers, true), "oim-sup"),
    tile("Nearest sellers zone", zoneText(near.sellers), away(near.sellers, false), "oim-res"));
  /** @type {HTMLElement} */ (root.querySelector("#of-title")).textContent =
    `${d.name} ${expiry ? expiry + " " : ""}future · ${d.tf} min candles · ${OF.view === "fp" ? "Sell × Buy" : "Buy − Sell"} in ${d.unit === "lots" ? "lots of " + d.lot_size : "quantity"} · rows of ${priceText(d.step)} point${d.step === 1 ? "" : "s"}${d.auto_step ? " (automatic)" : ""}`;
  const pause = d.pauses ? ` · ${d.pauses} pause${d.pauses === 1 ? "" : "s"} with no update for 10+ s (${d.paused_seconds} s)` : "";
  const rec = /** @type {HTMLElement} */ (root.querySelector("#of-rec"));
  rec.replaceChildren(h("span", { class: "of-dot" + (d.live && d.stream.state === "live" && d.recording ? " on" : "") }),
    d.started ? `Recorded from ${d.started} · ${nf0.format(d.updates)} updates · last ${d.last}${pause}` : (d.stream.state === "live" ? "Waiting for the first update" : "Not recording: " + (d.stream.reason || "Kite's live stream is off")),
    d.tf === 1 ? h("span", { class: "of-caveat" }, " · 1 min is less exact: on a busy second all its volume goes to one price") : "");
  const legend = OF.view === "fp"
    ? [h("span", {}, h("b", {}, "120 × 340"), " = Sell × Buy at that price")]
    : [h("span", {}, "Bar = Buy − Sell at that price")];
  root.querySelector("#of-legend")?.replaceChildren(...legend,
    h("span", {}, h("i", { class: "of-sw buy" }), "Buyers stronger"), h("span", {}, h("i", { class: "of-sw sell" }), "Sellers stronger"),
    h("span", {}, h("i", { class: "of-sw edge" }), `Strong (${d.ratio}× the other side)`), h("span", {}, h("i", { class: "of-sw poc" }), "Most traded price"),
    ...(OF.zones ? [h("span", {}, h("i", { class: "of-sw zone" }), "Buyers / sellers zone")] : []));
  root.querySelector("#of-notes")?.replaceChildren(...d.notes.map((n) => h("p", { class: "hint" }, n)));
  drawChart(d);
}

function drawChart(d) {
  const { host, small, cw, axisW, profW, n } = layout();
  if (!host) return;
  const all = d.candles;
  const root = /** @type {HTMLElement} */ (OF.root);
  if (!all.length) { host.replaceChildren(h("p", { class: "hint" }, "No footprint yet.")); setNav(root, 0, 0); return; }
  OF.offset = Math.max(0, Math.min(OF.offset, all.length - 1));
  const end = all.length - OF.offset, start = Math.max(0, end - n);
  const shown = all.slice(start, end);
  setNav(root, start, OF.offset);
  const step = d.step;
  let lo = Infinity, hi = -Infinity;
  for (const c of shown) { lo = Math.min(lo, c.l); hi = Math.max(hi, c.h); }
  const fl = (p) => Math.floor(p / step + 1e-9) * step;
  const top = fl(hi) + step, bottom = fl(lo) - step;
  const rows = Math.round((top - bottom) / step) + 1;
  const rh = Math.max(14, Math.min(22, Math.floor(620 / rows)));
  const fs = rh >= 20 ? (small ? 10 : 10.5) : rh >= 17 ? 9.5 : 8.5;
  const H = rows * rh, foot = small ? 2 : 3, plotW = shown.length * cw, W = plotW + axisW + profW;
  const yRow = (p) => Math.round((top - p) / step) * rh;           // top of the row whose floor is p
  const yPrice = (v) => (top + step - v) / step * rh;              // a price as a line
  const svg = s("svg", { width: W, height: H + foot * rh + 26, class: "of-svg", role: "img", "aria-label": "Footprint chart" });
  for (let j = 0; j <= rows; j++) svg.append(s("line", { x1: 0, x2: plotW, y1: j * rh, y2: j * rh, class: "of-grid" }));
  for (let i = 0; i <= shown.length; i++) svg.append(s("line", { x1: i * cw, x2: i * cw, y1: 0, y2: H, class: "of-grid" }));
  // Zones first, under the cells.
  const tags = [];
  if (OF.zones) {
    for (const z of d.zones) {
      if (z.start >= end || (z.end != null && z.end <= start)) continue;
      const x1 = Math.max(0, (z.start - start) * cw + cw * 0.12);
      const x2 = z.end == null ? plotW : Math.min(plotW, (z.end - start + 0.5) * cw);
      const y1 = yPrice(z.hi), y2 = yPrice(z.lo), cls = "of-zone " + z.kind + (z.end != null ? " ended" : "");
      if (y2 < 0 || y1 > H) continue;
      svg.append(s("rect", { x: x1, y: y1, width: Math.max(0, x2 - x1), height: y2 - y1, class: cls }));
      svg.append(s("line", { x1, x2, y1, y2: y1, class: cls + " edge" }));
      svg.append(s("line", { x1, x2, y1: y2, y2, class: cls + " edge" }));
      if (z.end == null) tags.push({ z, y: (y1 + y2) / 2 });
    }
  }
  let maxAbs = 1;
  for (const c of shown) for (const r of c.rows) maxAbs = Math.max(maxAbs, Math.abs(r[2] - r[1]));
  const fp = OF.view === "fp";
  shown.forEach((c, i) => {
    const x0 = i * cw, cx = x0 + 14, cellW = cw - 16, up = c.c >= c.o;
    svg.append(s("line", { x1: x0 + 7, x2: x0 + 7, y1: yPrice(c.h), y2: yPrice(c.l), class: "of-wick " + (up ? "up" : "down") }));
    svg.append(s("rect", { x: x0 + 4, y: yPrice(Math.max(c.o, c.c)), width: 6, height: Math.max(1.5, Math.abs(c.c - c.o) / step * rh), rx: 1, class: "of-body " + (up ? "up" : "down") }));
    for (const [p, sell, buy, flag] of c.rows) {
      const yy = yRow(fl(p)), dv = buy - sell, a = Math.min(1, Math.abs(dv) / maxAbs), side = dv >= 0 ? "buy" : "sell";
      const g = s("g");
      g.append(s("title", {}, `${priceText(p)}: Buy ${amount(buy)}, Sell ${amount(sell)}${flag & 1 ? " · strong buying" : ""}${flag & 2 ? " · strong selling" : ""}`));
      if (fp) {
        g.append(s("rect", { x: cx, y: yy + 1, width: cellW, height: rh - 2, rx: 2, class: "of-cell " + side, "fill-opacity": (0.06 + a * 0.42).toFixed(2) }));
        const mid = cx + cellW / 2, ty = yy + rh / 2 + fs * 0.36;
        g.append(s("text", { x: mid - 5, y: ty, "text-anchor": "end", "font-size": fs, class: "of-num" + (flag & 2 ? " strong sell" : "") }, amount(sell)));
        g.append(s("text", { x: mid, y: ty, "text-anchor": "middle", "font-size": fs - 1, class: "of-x" }, "×"));
        g.append(s("text", { x: mid + 5, y: ty, "font-size": fs, class: "of-num" + (flag & 1 ? " strong buy" : "") }, amount(buy)));
        if (flag & 1) g.append(s("rect", { x: cx + cellW - 3, y: yy + 2, width: 3, height: rh - 4, class: "of-cell buy" }));
        if (flag & 2) g.append(s("rect", { x: cx, y: yy + 2, width: 3, height: rh - 4, class: "of-cell sell" }));
      } else {
        const mid = cx + cellW / 2, len = Math.max(2, a * (cellW / 2 - 3));
        g.append(s("line", { x1: mid, x2: mid, y1: yy + 3, y2: yy + rh - 3, class: "of-axisline" }));
        g.append(s("rect", { x: dv >= 0 ? mid : mid - len, y: yy + 4, width: len, height: Math.max(2, rh - 8), rx: 2, class: "of-cell " + side, "fill-opacity": flag ? 0.95 : 0.6 }));
        if (flag & 1) g.append(s("circle", { cx: cx + cellW - 4, cy: yy + rh / 2, r: 3, class: "of-dotbuy" }));
        if (flag & 2) g.append(s("circle", { cx: cx + 4, cy: yy + rh / 2, r: 3, class: "of-dotsell" }));
      }
      svg.append(g);
    }
    if (c.poc != null) svg.append(s("rect", { x: cx - 1, y: yRow(fl(c.poc)), width: cellW + 2, height: rh, rx: 3, class: "of-poc" }));
    const fy = H + 4;
    const vals = [[amount(c.volume), ""], [signed(c.delta), c.delta >= 0 ? "up" : "down"], [signed(c.cum), c.cum >= 0 ? "up" : "down"]].slice(0, foot);
    vals.forEach(([v, cls], k) => svg.append(s("text", { x: x0 + cw / 2 + 5, y: fy + k * rh + rh * 0.68, "text-anchor": "middle", "font-size": fs, class: "of-foot " + cls }, v)));
    svg.append(s("text", { x: x0 + cw / 2 + 5, y: fy + foot * rh + 15, "text-anchor": "middle", class: "of-t" }, c.t));
  });
  const labels = (small ? ["Lots", "Delta"] : [`Volume (${d.unit === "lots" ? "lots" : "qty"})`, "Buy − Sell", "Running"]).slice(0, foot);
  labels.forEach((l, k) => { svg.append(s("line", { x1: 0, x2: plotW, y1: H + 4 + k * rh, y2: H + 4 + k * rh, class: "of-grid" })); svg.append(s("text", { x: plotW + 8, y: H + 4 + k * rh + rh * 0.68, class: "of-t" }, l)); });
  // Price axis: a label every other row, kept clear of the price and zone tags.
  const latest = OF.offset === 0 && d.price != null;
  const tagYs = [...(latest ? [yPrice(d.price)] : []), ...tags.map((t) => t.y)];
  for (let j = 0; j < rows; j++) {
    const p = top - j * step, yy = (j + 1) * rh;
    if (j % 2 === 0 && yy < H - 6 && tagYs.every((t) => Math.abs(t - yy) > 15)) svg.append(s("text", { x: plotW + 8, y: yy + 4, class: "of-k" }, priceText(Math.round(p * 100) / 100)));
  }
  for (const t of tags) {
    svg.append(s("rect", { x: plotW + 2, y: t.y - 9, width: axisW - 4, height: 18, rx: 4, class: "of-tag " + t.z.kind }));
    svg.append(s("text", { x: plotW + axisW / 2, y: t.y + 4, "text-anchor": "middle", class: "of-tagtext" },
      (t.z.kind === "buyers" ? "Buyers" : "Sellers") + (small ? "" : " " + shortRange(t.z.lo, t.z.hi))));
  }
  if (latest) {
    const py = yPrice(d.price);
    svg.append(s("line", { x1: 0, x2: plotW, y1: py, y2: py, class: "of-priceline" }));
    svg.append(s("rect", { x: plotW + 2, y: py - 9, width: axisW - 4, height: 18, rx: 3, class: "of-pricetag" }));
    svg.append(s("text", { x: plotW + 6, y: py + 4, class: "of-pricetext" }, small ? priceText(Math.round(d.price)) : nf2.format(d.price)));
  }
  // The day's Buy and Sell at each price, for the rows on screen.
  if (profW) {
    const px = plotW + axisW + 4, byRow = new Map(), key = (p) => Math.round(fl(p) * 100);
    for (const [p, sell, buy] of d.profile) { const k = key(p); const r = byRow.get(k) || [0, 0]; r[0] += sell; r[1] += buy; byRow.set(k, r); }
    let mx = 0;
    for (let j = 0; j < rows; j++) { const r = byRow.get(key(top - j * step)); if (r) mx = Math.max(mx, r[0] + r[1]); }
    const wpx = (profW - 8) / (mx || 1);
    for (let j = 0; j < rows; j++) {
      const r = byRow.get(key(top - j * step));
      if (!r) continue;
      svg.append(s("rect", { x: px, y: j * rh + 3, width: r[0] * wpx, height: rh - 6, class: "of-cell sell", "fill-opacity": 0.6 }));
      svg.append(s("rect", { x: px + r[0] * wpx, y: j * rh + 3, width: r[1] * wpx, height: rh - 6, class: "of-cell buy", "fill-opacity": 0.6 }));
    }
    svg.append(s("text", { x: px, y: H + 4 + foot * rh + 15, class: "of-t" }, "Today by price"));
  }
  host.replaceChildren(svg);
}

function setNav(root, start, offset) {
  /** @type {HTMLButtonElement} */ (root.querySelector("#of-earlier")).disabled = start <= 0;
  /** @type {HTMLButtonElement} */ (root.querySelector("#of-later")).disabled = offset <= 0;
  /** @type {HTMLButtonElement} */ (root.querySelector("#of-latest")).disabled = offset <= 0;
}
