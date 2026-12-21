// @ts-check
// Market tools → Index stocks flow: for every Nifty 50 (or Sensex) stock, the points it adds to the index and
// whether it is being bought or sold (estimate). The desk records the broker's stream and builds the numbers
// (desk/indexflow.py); this file draws them. Loaded the first time the tool opens.

const TOKEN = typeof document === "undefined" ? "" : /** @type {HTMLMetaElement|null} */ (document.querySelector('meta[name="desk-token"]'))?.content || "";
const SVGNS = "http://www.w3.org/2000/svg";
const nf0 = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
const nf1 = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const nf2 = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const REFRESH_MS = 5000;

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

async function call(path, options = {}) {
  const headers = { "X-Desk-Token": TOKEN, ...(options.body ? { "Content-Type": "application/json" } : {}) };
  let response;
  try { response = await (window.deskFetch || fetch)("/api" + path, { ...options, headers }); }
  catch (err) { throw window.deskFetch ? err : new Error("The desk is not answering."); }
  return response;
}

async function api(path, options = {}) {
  const response = await call(path, options);
  let payload = null;
  try { payload = await response.json(); } catch (err) { /* empty */ }
  if (!response.ok) {
    if (response.status === 401 && payload && payload.signed_out) window.location.replace("/login");
    throw new Error((payload && (payload.error || payload.detail)) || `Request failed (${response.status})`);
  }
  return payload;
}

/** Signed number: "+12.3", "−4.0". */
export function signed(v, digits = 1) {
  if (v == null || !Number.isFinite(v)) return "–";
  const f = digits === 0 ? nf0 : digits === 2 ? nf2 : nf1;
  return (v > 0 ? "+" : v < 0 ? "−" : "") + f.format(Math.abs(v));
}
/** Rupees in crore with the sign first: "+₹12 cr", "−₹4 cr". */
export function rupeesCr(v) {
  if (v == null || !Number.isFinite(v)) return "–";
  return (v > 0 ? "+" : v < 0 ? "−" : "") + "₹" + nf0.format(Math.abs(v)) + " cr";
}
const cls = (v) => (v == null ? "" : v > 0 ? "pos" : v < 0 ? "neg" : "");
const price = (p) => (p == null ? "–" : nf2.format(p));

/** Sort rows by a column; text columns A→Z, numbers biggest first (by size for points). */
export function sortRows(rows, by) {
  const out = [...rows];
  if (by === "symbol") return out.sort((a, b) => a.symbol.localeCompare(b.symbol));
  const key = by === "points" || by === "net_cr" || by === "win_lean" || by === "lean" ? (r) => Math.abs(r[by] ?? 0) : (r) => r[by] ?? -Infinity;
  return out.sort((a, b) => key(b) - key(a));
}

// -- state ------------------------------------------------------------------------------------------------------

const IX = {
  root: /** @type {HTMLElement|null} */ (null), built: false, data: /** @type {any} */ (null), timer: 0, seq: 0,
  name: "NIFTY", day: "", window: 15, lean: 20, band: 0.05, sort: "points", all: true,
};
const KEEP = ["name", "window", "lean", "band", "sort"];
const remember = () => { try { localStorage.setItem("indexflow", JSON.stringify(Object.fromEntries(KEEP.map((k) => [k, IX[k]])))); } catch (err) { /* private window */ } };
try { const saved = JSON.parse(localStorage.getItem("indexflow") || "{}"); for (const k of KEEP) if (k in saved) IX[k] = saved[k]; } catch (err) { /* none */ }

export function hide() { clearInterval(IX.timer); IX.timer = 0; }

/** @param {HTMLElement} root */
export async function mount(root) {
  IX.root = root;
  if (!IX.built) build(root);
  await load();
  hide();
  IX.timer = window.setInterval(() => { if (IX.data && IX.data.live && !IX.day && !document.hidden && root.offsetParent) load(true); }, REFRESH_MS);
}

const $ = (sel) => /** @type {any} */ (IX.root?.querySelector(sel));

function seg(id, label, options, current, onPick) {
  return h("span", { class: "seg", id, role: "group", "aria-label": label },
    options.map(([v, text]) => h("button", { type: "button", "data-v": String(v), "aria-pressed": String(String(v) === String(current)), onclick: () => onPick(v) }, text)));
}
function press(id, v) { IX.root?.querySelectorAll(`#${id} button`).forEach((b) => b.setAttribute("aria-pressed", String(/** @type {HTMLElement} */ (b).dataset.v === String(v)))); }

function build(root) {
  IX.built = true;
  root.replaceChildren(
    h("div", { class: "panel" },
      h("div", { class: "jobhead" }, h("h2", {}, "Index stocks flow"), h("span", { class: "hint", id: "ix-status" })),
      h("div", { class: "of-warn" }, h("b", {}, "Points are exact, Buy and Sell are estimates. "),
        "An index moves only through its stocks' prices: points = index previous close × the stock's weight × its change. Buy and Sell come from the broker's stream (about one update a second): volume at the offer counts as bought, at the bid as sold. Treat it as a lean, not an exact count. The desk records by itself every trading day while it runs with a broker's live stream; there is no history before that."),
      h("div", { class: "oim-controls" },
        seg("ix-name", "Index", [["NIFTY", "Nifty 50"], ["SENSEX", "Sensex"]], IX.name, (v) => { IX.name = v; IX.day = ""; remember(); press("ix-name", v); load(); loadWeights(); }),
        h("label", { class: "inline" }, "Day ", h("select", { id: "ix-day", onchange: (e) => { IX.day = e.target.value; load(); } }, h("option", { value: "" }, "Today"))),
        h("span", { class: "hint inline-label" }, "Last"),
        seg("ix-window", "Window", [[5, "5 min"], [15, "15 min"], [30, "30 min"], [60, "60 min"]], IX.window, (v) => { IX.window = Number(v); remember(); press("ix-window", v); load(); }),
        h("button", { type: "button", id: "ix-xlsx", onclick: () => exportXlsx() }, "Download in Excel")),
      h("details", { class: "oim-adv", id: "ix-dl" }, h("summary", {}, "Download several days"),
        h("div", { class: "row" },
          h("label", {}, "From ", h("select", { id: "ix-from" })),
          h("label", {}, "To ", h("select", { id: "ix-to" })),
          h("button", { type: "button", onclick: () => exportXlsx(true) }, "Download in Excel")),
        h("p", { class: "hint" }, "Up to 10 recorded days in one file. A file with 3 days or fewer also has a Seconds sheet (index, future and the stocks' totals every second) for testing which moves first.")),
      h("details", { class: "oim-adv" }, h("summary", {}, "Advanced"),
        h("div", { class: "row" },
          h("label", { class: "check" }, h("input", { type: "checkbox", id: "ix-on", onchange: (e) => savePrefs({ on: e.target.checked }) }), " Record every trading day"),
          h("label", { class: "check" }, h("input", { type: "checkbox", id: "ix-rec-NIFTY", onchange: () => savePrefs({ indexes: picked() }) }), " Nifty 50"),
          h("label", { class: "check" }, h("input", { type: "checkbox", id: "ix-rec-SENSEX", onchange: () => savePrefs({ indexes: picked() }) }), " Sensex"),
          h("label", {}, "Keep days (0 = keep every day) ", h("input", { id: "ix-keep", type: "number", min: 0, max: 3650, step: 1, onchange: (e) => savePrefs({ keep_days: Number(e.target.value) || 0 }) })),
          h("label", {}, "Strong lean at ", h("input", { type: "number", min: 1, max: 90, step: 1, value: IX.lean, onchange: (e) => { IX.lean = Math.max(1, Math.min(90, Number(e.target.value) || 20)); remember(); load(); } }), " %"),
          h("label", {}, "Price counts as flat within ", h("input", { type: "number", min: 0, max: 2, step: 0.01, value: IX.band, onchange: (e) => { IX.band = Math.max(0, Math.min(2, Number(e.target.value) || 0)); remember(); load(); } }), " %")),
        h("p", { class: "hint" }, "Selling absorbed: in the window a stock's sold value beats its bought value by the strong lean or more, yet its price did not fall more than the flat band. A big buyer may be taking the other side. Buying absorbed is the reverse. A stock needs ₹1 crore traded in the window to be flagged. About 3 MB a day is kept for Nifty and Sensex together."),
        h("h3", {}, "Stocks and weights"),
        h("p", { class: "hint", id: "ix-wsource" }),
        h("textarea", { id: "ix-wtext", rows: 10, spellcheck: "false", class: "ix-wtext", "aria-label": "Stocks and weights, one a line" }),
        h("div", { class: "row" },
          h("button", { type: "button", onclick: () => saveWeights() }, "Save my list"),
          h("button", { type: "button", onclick: () => saveWeights(true) }, "Use NSE's weights")),
        h("p", { class: "hint" }, "One stock a line: NSE symbol and weight in %, e.g. HDFCBANK 11.3. Weights are scaled to add up to 100. Use your own list when the index changes its stocks and NSE's daily figures are not reachable; NSE's weights are read again every morning otherwise. Your own weights are used as typed every day, so update them when you can."),
        h("p", { class: "hint", id: "ix-wmsg" }))),
    h("div", { id: "ix-error", class: "error", hidden: true }),
    h("div", { class: "tiles", id: "ix-tiles" }),
    h("div", { class: "panel" },
      h("div", { class: "jobhead" }, h("h2", { id: "ix-title" }, "Points from stocks and their buying"), h("div", { class: "oim-legend", id: "ix-legend" })),
      h("p", { class: "hint", id: "ix-agree" }),
      h("div", { class: "ix-chart", id: "ix-chart" }),
      h("div", { class: "ix-flags", id: "ix-flags" })),
    h("div", { class: "panel" },
      h("div", { class: "jobhead" }, h("h2", {}, "Each stock"),
        h("label", { class: "check" }, h("input", { type: "checkbox", checked: IX.all, onchange: (e) => { IX.all = e.target.checked; table(); } }), " Show every stock (off = top 10 by points)")),
      h("div", { class: "ix-wrap" }, h("table", { id: "ix-table" }))),
    h("div", { id: "ix-notes" }));
  window.addEventListener("resize", () => { if (IX.root && IX.root.offsetParent) chart(); });
  loadWeights();
}

function picked() { return ["NIFTY", "SENSEX"].filter((n) => $("#ix-rec-" + n)?.checked); }

function showError(err) {
  const box = $("#ix-error");
  if (!box) return;
  box.hidden = !err; box.textContent = err ? err.message : "";
}

async function savePrefs(body) {
  try { await api("/tools/indexflow/prefs", { method: "PUT", body: JSON.stringify(body) }); load(true); }
  catch (err) { showError(err); }
}

async function loadWeights() {
  try {
    const w = await api("/tools/indexflow/weights?name=" + IX.name);
    const rows = Object.entries(w.stocks || {}).sort((a, b) => b[1][0] - a[1][0]);
    $("#ix-wtext").value = rows.map(([sym, v]) => `${sym} ${v[0]}`).join("\n");
    $("#ix-wsource").textContent = `${IX.name === "NIFTY" ? "Nifty 50" : "Sensex"}: ${rows.length} stocks · ${w.source || ""}${w.as_of ? " · weights at " + w.as_of : ""}${w.checked ? " · read " + w.checked : ""}`;
    $("#ix-wmsg").textContent = w.error || "";
  } catch (err) { $("#ix-wmsg").textContent = err.message; }
}

async function saveWeights(exchange = false) {
  const msg = $("#ix-wmsg");
  msg.textContent = exchange ? "Reading NSE's weights…" : "Saving…";
  try {
    const body = exchange ? { name: IX.name, use: "exchange" } : { name: IX.name, text: $("#ix-wtext").value };
    await api("/tools/indexflow/weights", { method: "PUT", body: JSON.stringify(body) });
    await loadWeights();
    if (!$("#ix-wmsg").textContent) $("#ix-wmsg").textContent = exchange ? "Using NSE's weights." : "Saved. Today's recording uses it from now on.";
    load(true);
  } catch (err) { msg.textContent = err.message; }
}

async function exportXlsx(range = false) {
  const d = IX.data;
  const start = range ? $("#ix-from").value : (IX.day || (d && d.day) || "");
  const end = range ? $("#ix-to").value : start;
  if (!start) { showError(new Error("Nothing recorded yet to download.")); return; }
  try {
    const response = await call(`/tools/indexflow/export.xlsx?name=${IX.name}&start=${start}&end=${end}`);
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw new Error(payload.error || payload.detail || `Download failed (${response.status})`);
    }
    showError(null);
    const blob = await response.blob();
    const match = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") || "");
    const name = match ? match[1] : "stocks-flow.xlsx";
    if (window.deskSaveBlob) { await window.deskSaveBlob(blob, name); return; }
    const url = URL.createObjectURL(blob);
    const link = h("a", { href: url, download: name, hidden: true });
    document.body.append(link); link.click(); link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  } catch (err) { showError(err); }
}

async function load(quiet = false) {
  if (!IX.root) return;
  const seq = ++IX.seq;
  const status = $("#ix-status");
  if (!quiet) status.textContent = "Reading…";
  const q = new URLSearchParams({ name: IX.name, window: String(IX.window), lean: String(IX.lean), band: String(IX.band) });
  if (IX.day) q.set("day", IX.day);
  try {
    const data = await api("/tools/indexflow?" + q);
    if (seq !== IX.seq) return;
    IX.data = data;
    showError(null);
    status.textContent = `${data.live ? "Live" : "Day " + data.day} · updated ${data.at.slice(11, 19)}`;
    const today = data.at.slice(0, 10);
    $("#ix-day").replaceChildren(h("option", { value: "", selected: !IX.day }, "Today"),
      ...data.days.filter((d) => d !== today).map((d) => h("option", { value: d, selected: d === IX.day }, d)));
    const from = $("#ix-from"), to = $("#ix-to"), keepFrom = from.value, keepTo = to.value;
    from.replaceChildren(...data.days.map((d) => h("option", { value: d, selected: d === keepFrom }, d)));
    to.replaceChildren(...data.days.map((d) => h("option", { value: d, selected: d === keepTo }, d)));
    $("#ix-on").checked = data.prefs.on;
    for (const n of ["NIFTY", "SENSEX"]) $("#ix-rec-" + n).checked = data.prefs.indexes.includes(n);
    if (document.activeElement !== $("#ix-keep")) $("#ix-keep").value = String(data.prefs.keep_days);
    draw();
  } catch (err) {
    if (seq !== IX.seq) return;
    status.textContent = "";
    showError(err);
  }
}

function tile(k, v, sub, extra = "") {
  return h("div", { class: "tile " + extra }, h("div", { class: "k" }, k), h("div", { class: "v" }, v), h("div", { class: "s" }, sub));
}

function draw() {
  const d = IX.data;
  if (!d) return;
  const t = d.totals || {};
  const win = `last ${d.window} min`;
  $("#ix-tiles").replaceChildren(
    tile(d.label, t.index == null ? "–" : nf2.format(t.index), t.index_points == null ? "not recorded yet" : `${signed(t.index_points)} points vs previous close`),
    tile("Points from stocks", t.stock_points == null ? "–" : signed(t.stock_points), t.gap == null ? "weights × each stock's change" : `gap to the index ${signed(t.gap, 2)}${t.covered_weight < 99.5 ? ` · prices for ${t.covered_weight}% of the weight` : ""}`),
    h("div", { class: "tile " + cls(t.lean) }, h("div", { class: "k" }, "Stocks lean (today)"),
      h("div", { class: "v" }, t.lean == null ? "–" : signed(t.lean) + "%"), h("div", { class: "s" }, `${win}: ${signed(t.win_lean)}% · by weight, + = buying`)),
    tile("Stocks net bought", rupeesCr(t.net_cr), "bought − sold value today (estimate)", cls(t.net_cr)),
    tile(`${d.label} future`, t.future_lots == null ? "–" : signed(t.future_lots, 0) + " lots", t.future_lots == null ? "no future recorded" : `bought − sold today · ${win}: ${signed(t.future_win_lots, 0)} lots`, cls(t.future_lots)));
  $("#ix-agree").textContent = t.agree ? `${win}: ${t.agree}` : "";
  $("#ix-title").textContent = `${d.label} · ${d.live ? "today" : d.day}`;
  $("#ix-legend").replaceChildren(
    h("span", {}, h("i", { class: "ix-key ix-k1" }), "Index points"), h("span", {}, h("i", { class: "ix-key ix-k2" }), "Points from stocks"),
    h("span", {}, h("i", { class: "ix-key ix-k3" }), "Stocks lean %"), h("span", {}, h("i", { class: "ix-key ix-k4" }), "Future bought − sold"));
  const flags = d.flags || [];
  $("#ix-flags").replaceChildren(...(flags.length ? [h("b", {}, `Flow and price disagree (${win}): `), ...flags.map((r, i) =>
    h("span", { class: "ix-flag " + (r.flag === "selling absorbed" ? "pos" : "neg") },
      `${i ? " · " : ""}${r.symbol} ${r.flag} (lean ${signed(r.win_lean)}%, price ${signed(r.win_change_pct, 2)}%, weight ${nf1.format(r.weight)}%)`))] : []));
  chart();
  table();
  const w = d.weights || {};
  $("#ix-notes").replaceChildren(...[
    ...d.notes.map((n) => h("p", { class: "hint" }, n)),
    h("p", { class: "hint" }, `Weights: ${w.count} stocks · ${d.weights_source || w.source || ""}${d.weights_as_of ? " · read at " + d.weights_as_of : ""}, moved to each stock's previous close.`),
  ]);
}

function chart() {
  const box = $("#ix-chart");
  const d = IX.data;
  if (!box || !d) return;
  const series = (d.series || []).filter((p) => p.index_points != null || p.stock_points != null);
  if (series.length < 2) { box.replaceChildren(h("p", { class: "hint" }, "The chart starts after two recorded minutes.")); return; }
  const W = Math.max(320, box.clientWidth || 800), H1 = 180, H2 = 120, pad = { l: 52, r: 52, t: 8, m: 26, b: 22 };
  const H = pad.t + H1 + pad.m + H2 + pad.b;
  const n = series.length, x = (i) => pad.l + (i / (n - 1)) * (W - pad.l - pad.r);
  const ext = (vals) => { const v = vals.filter((a) => a != null && Number.isFinite(a)); if (!v.length) return [-1, 1]; let lo = Math.min(0, ...v), hi = Math.max(0, ...v); if (hi - lo < 1e-9) { lo -= 1; hi += 1; } return [lo, hi]; };
  const [p0, p1] = ext(series.flatMap((p) => [p.index_points, p.stock_points]));
  const [l0, l1] = ext(series.map((p) => p.lean));
  const [f0, f1] = ext(series.map((p) => p.future_delta));
  const y1 = (v) => pad.t + H1 - ((v - p0) / (p1 - p0)) * H1;
  const top2 = pad.t + H1 + pad.m;
  const y2 = (v) => top2 + H2 - ((v - l0) / (l1 - l0)) * H2;
  const y3 = (v) => top2 + H2 - ((v - f0) / (f1 - f0)) * H2;
  const path = (key, y) => { let dstr = ""; series.forEach((p, i) => { const v = p[key]; if (v == null) return; dstr += (dstr ? "L" : "M") + x(i).toFixed(1) + " " + y(v).toFixed(1); }); return dstr; };
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, width: W, height: H, class: "ix-svg", role: "img", "aria-label": "Index points, points from stocks, stocks lean and future buying through the day" });
  svg.append(
    s("line", { x1: pad.l, x2: W - pad.r, y1: y1(0), y2: y1(0), class: "ix-zero" }),
    s("line", { x1: pad.l, x2: W - pad.r, y1: y2(0), y2: y2(0), class: "ix-zero" }),
    s("text", { x: 4, y: pad.t + 10, class: "ix-ax" }, "points"),
    s("text", { x: 4, y: y1(p1) + 22, class: "ix-ax" }, signed(p1, 0)),
    s("text", { x: 4, y: y1(p0), class: "ix-ax" }, signed(p0, 0)),
    s("text", { x: 4, y: top2 + 10, class: "ix-ax ix-c3" }, "lean %"),
    s("text", { x: 4, y: y2(l1) + 22, class: "ix-ax ix-c3" }, signed(l1, 0)),
    s("text", { x: 4, y: y2(l0), class: "ix-ax ix-c3" }, signed(l0, 0)),
    s("text", { x: W - pad.r + 4, y: top2 + 10, class: "ix-ax ix-c4" }, "future"),
    s("text", { x: W - pad.r + 4, y: y3(f1) + 22, class: "ix-ax ix-c4" }, signed(f1 / (d.totals.lot_size || 1), 0)),
    s("text", { x: W - pad.r + 4, y: y3(f0), class: "ix-ax ix-c4" }, signed(f0 / (d.totals.lot_size || 1), 0)),
    s("path", { d: path("index_points", y1), class: "ix-l1" }),
    s("path", { d: path("stock_points", y1), class: "ix-l2" }),
    s("path", { d: path("lean", y2), class: "ix-l3" }),
    s("path", { d: path("future_delta", y3), class: "ix-l4" }));
  const ticks = Math.min(8, n);
  for (let k = 0; k < ticks; k++) {
    const i = Math.round((k / Math.max(1, ticks - 1)) * (n - 1));
    svg.append(s("text", { x: x(i), y: H - 6, class: "ix-ax", "text-anchor": "middle" }, series[i].t));
  }
  const cursor = s("line", { y1: pad.t, y2: H - pad.b, class: "ix-cursor", visibility: "hidden" });
  const tip = h("div", { class: "ix-tip", hidden: true });
  svg.append(cursor);
  svg.addEventListener("mousemove", (ev) => {
    const r = svg.getBoundingClientRect();
    const px = ((ev.clientX - r.left) / r.width) * W;
    const i = Math.max(0, Math.min(n - 1, Math.round(((px - pad.l) / (W - pad.l - pad.r)) * (n - 1))));
    const p = series[i];
    cursor.setAttribute("x1", String(x(i))); cursor.setAttribute("x2", String(x(i))); cursor.setAttribute("visibility", "visible");
    tip.hidden = false;
    tip.textContent = `${p.t} · index ${price(p.index)} (${signed(p.index_points)}) · stocks ${signed(p.stock_points)} · lean ${signed(p.lean)}% · net ${rupeesCr(p.net_cr)} · future ${signed(p.future_delta / (d.totals.lot_size || 1), 0)} lots`;
  });
  svg.addEventListener("mouseleave", () => { cursor.setAttribute("visibility", "hidden"); tip.hidden = true; });
  box.replaceChildren(svg, tip);
}

const COLS = [
  ["symbol", "Stock"], ["weight", "Weight %"], ["price", "Price"], ["change_pct", "Change %"], ["points", "Points"],
  ["bought_cr", "Bought ₹ cr"], ["sold_cr", "Sold ₹ cr"], ["net_cr", "Net ₹ cr"], ["lean", "Lean % today"],
  ["win_lean", "Lean % window"], ["pending_lean", "Pending buy − sell %"], ["flag", "Flow vs price"],
];

function table() {
  const d = IX.data;
  const tbl = $("#ix-table");
  if (!tbl || !d) return;
  let rows = sortRows(d.rows || [], IX.sort);
  if (!IX.all) rows = sortRows(d.rows || [], "points").slice(0, 10);
  const head = h("tr", {}, COLS.map(([k, label]) => h("th", { class: k === "symbol" || k === "flag" ? "" : "num", "aria-sort": IX.sort === k ? "descending" : null },
    h("button", { type: "button", class: "linklike", onclick: () => { IX.sort = k; remember(); table(); } }, label))));
  const body = rows.map((r) => h("tr", {},
    h("td", {}, h("b", {}, r.symbol)),
    h("td", { class: "num" }, nf2.format(r.weight)),
    h("td", { class: "num" }, price(r.price)),
    h("td", { class: "num " + cls(r.change_pct) }, signed(r.change_pct, 2)),
    h("td", { class: "num " + cls(r.points) }, signed(r.points)),
    h("td", { class: "num" }, r.bought_cr ? nf2.format(r.bought_cr) : "–"),
    h("td", { class: "num" }, r.sold_cr ? nf2.format(r.sold_cr) : "–"),
    h("td", { class: "num " + cls(r.net_cr) }, r.bought_cr || r.sold_cr ? signed(r.net_cr, 2) : "–"),
    h("td", { class: "num " + cls(r.lean) }, r.lean == null ? "–" : signed(r.lean)),
    h("td", { class: "num " + cls(r.win_lean) }, r.win_lean == null ? "–" : signed(r.win_lean)),
    h("td", { class: "num " + cls(r.pending_lean), title: r.pending_buy == null ? "" : `waiting to buy ${nf0.format(r.pending_buy)} · to sell ${nf0.format(r.pending_sell)}` }, r.pending_lean == null ? "–" : signed(r.pending_lean)),
    h("td", { class: r.flag === "selling absorbed" ? "pos" : r.flag ? "neg" : "" }, r.flag ? r.flag[0].toUpperCase() + r.flag.slice(1) : "")));
  tbl.replaceChildren(h("thead", {}, head), h("tbody", {}, body));
}
