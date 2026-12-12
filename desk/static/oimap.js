// @ts-check
// Market tools → Option OI map, and Crypto liquidation map (estimate). The desk reads the numbers
// (desk/oimap.py, desk/liqmap.py); this file draws them. Loaded the first time either tool opens.

const TOKEN = /** @type {HTMLMetaElement|null} */ (document.querySelector('meta[name="desk-token"]'))?.content || "";
const SVGNS = "http://www.w3.org/2000/svg";
const nf0 = new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 });
const nf2 = new Intl.NumberFormat("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const us0 = new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 });
const CALL = "240,82,82", PUT = "34,180,94", LESS = "120,140,190";
const REFRESH_MS = 60_000;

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

/** @param {string} tag @param {Record<string, any>} [attrs] */
function s(tag, attrs = {}, text) {
  const el = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) if (v != null) el.setAttribute(k, String(v));
  if (text != null) el.textContent = String(text);
  return el;
}

/** @param {string} path @param {any} [body] POSTs ``body`` as JSON when given. */
async function api(path, body) {
  let response;
  const init = body === undefined ? { headers: { "X-Desk-Token": TOKEN } }
    : { method: "POST", headers: { "X-Desk-Token": TOKEN, "Content-Type": "application/json" }, body: JSON.stringify(body) };
  try { response = await (window.deskFetch || fetch)("/api" + path, init); }
  catch (err) { throw window.deskFetch ? err : new Error("The desk is not answering."); }
  let payload = null;
  try { payload = await response.json(); } catch (err) { /* empty */ }
  if (!response.ok) {
    if (response.status === 401 && payload && payload.signed_out) window.location.replace("/login");
    throw new Error((payload && (payload.error || payload.detail)) || `Request failed (${response.status})`);
  }
  return payload;
}

/** Open interest in shares → "1.42 Cr" / "38.5 L" / "9,500"; in lots when asked. */
function qty(v, lot, inLots) {
  if (v == null) return "–";
  const n = inLots ? v / (lot || 1) : v;
  const a = Math.abs(n), sign = n < 0 ? "−" : "";
  if (a >= 1e7) return sign + (a / 1e7).toFixed(2) + " Cr";
  if (a >= 1e5) return sign + (a / 1e5).toFixed(1) + " L";
  return sign + nf0.format(a);
}
const signedQty = (v, lot, inLots) => (v == null ? "–" : (v >= 0 ? "+" : "") + qty(v, lot, inLots));
const strikeText = (k) => (k == null ? "–" : Number.isInteger(k) ? nf0.format(k) : nf2.format(k));
const timeText = (t, step) => {
  if (!t) return "";
  if (step === "1d") { const d = new Date(t.slice(0, 10) + "T00:00:00"); return d.toLocaleDateString("en-IN", { day: "2-digit", month: "short" }); }
  return t.slice(11, 16);
};
const usd = (v) => (v == null ? "–" : v >= 1e9 ? "$" + (v / 1e9).toFixed(2) + "B" : v >= 1e6 ? "$" + (v / 1e6).toFixed(1) + "M" : "$" + us0.format(v));

// -- shared state ------------------------------------------------------------------------------------------------------

const OI = {
  root: /** @type {HTMLElement|null} */ (null), built: false, data: /** @type {any} */ (null), timer: 0, busy: false,
  name: "NIFTY", expiry: "", step: "15m", show: "both", colour: "oi", width: 10, days: 10, day: "", units: "shares",
  scale: "even", box: "bigger", auto: true, underlyings: /** @type {any} */ (null), seq: 0,
};
const LQ = { root: /** @type {HTMLElement|null} */ (null), built: false, data: /** @type {any} */ (null), symbol: "BTCUSDT", span: "2d", seq: 0 };

const remember = () => { try { localStorage.setItem("oimap", JSON.stringify({ name: OI.name, step: OI.step, show: OI.show, colour: OI.colour, width: OI.width, days: OI.days, units: OI.units, scale: OI.scale, box: OI.box, auto: OI.auto })); } catch (err) { /* private window */ } };
try { Object.assign(OI, JSON.parse(localStorage.getItem("oimap") || "{}")); } catch (err) { /* none */ }

export function hide() { clearInterval(OI.timer); OI.timer = 0; }

// -- Option OI map -----------------------------------------------------------------------------------------------------

/** @param {HTMLElement} root */
export async function mountOI(root) {
  OI.root = root;
  if (!OI.built) buildOI(root);
  await loadUnderlyings();
  await loadOI();
  hide();
  OI.timer = window.setInterval(() => { if (OI.auto && OI.data && OI.data.live && !document.hidden && root.offsetParent) loadOI(true); }, REFRESH_MS);
}

function seg(id, label, options, current, onPick) {
  return h("span", { class: "seg", id, role: "group", "aria-label": label },
    options.map(([v, text]) => h("button", { type: "button", "data-v": v, "aria-pressed": String(v === current), onclick: () => onPick(v) }, text)));
}
function press(root, id, v) { root.querySelectorAll(`#${id} button`).forEach((b) => b.setAttribute("aria-pressed", String(/** @type {HTMLElement} */ (b).dataset.v === v))); }

function buildOI(root) {
  OI.built = true;
  const pickName = (v) => { OI.name = v; OI.expiry = ""; remember(); press(root, "oim-name", v); /** @type {HTMLInputElement} */ (root.querySelector("#oim-stock")).value = ""; loadOI(); };
  root.replaceChildren(
    h("div", { class: "panel" },
      h("div", { class: "jobhead" }, h("h2", {}, "Option OI map"), h("span", { class: "hint oim-status", id: "oim-status" }),
        h("span", { class: "actions" },
          h("select", { id: "oim-explain-lang", "aria-label": "Explain in" }, h("option", { value: "en" }, "English"), h("option", { value: "hi" }, "हिंदी")),
          h("button", { type: "button", id: "oim-explain-btn", title: "Explain this map in plain words (describes the numbers, no buy or sell advice)", onclick: explainOI }, "Explain this"))),
      h("p", { class: "hint" }, "Open interest (contracts still open) of each strike of one expiry, through the day. A strike where many calls are open often acts as a ceiling (call sellers defend it): ",
        h("b", {}, "resistance"), ". One with many puts often acts as a floor: ", h("b", {}, "support"),
        ". The dashed lines follow those strikes; when the support line steps up, support is moving up. This is not a liquidation map: Indian brokers do not publish liquidation levels."),
      h("div", { class: "oim-controls" },
        seg("oim-name", "Index", [["NIFTY", "NIFTY"], ["BANKNIFTY", "BANKNIFTY"], ["FINNIFTY", "FINNIFTY"], ["SENSEX", "SENSEX"]], OI.name, pickName),
        h("label", { class: "inline" }, h("input", { id: "oim-stock", type: "search", list: "oim-stocks", placeholder: "F&O stock, e.g. RELIANCE", autocomplete: "off",
          onchange: (e) => { const v = e.target.value.trim().toUpperCase(); if (v) { OI.name = v; OI.expiry = ""; press(root, "oim-name", ""); remember(); loadOI(); } } }),
          h("datalist", { id: "oim-stocks" })),
        h("label", { class: "inline" }, "Expiry ", h("select", { id: "oim-expiry", onchange: (e) => { OI.expiry = e.target.value; loadOI(); } }))),
      h("div", { class: "oim-controls" },
        h("span", { class: "hint inline-label" }, "Show"),
        seg("oim-show", "Show", [["ce", "Calls (CE)"], ["pe", "Puts (PE)"], ["both", "Calls and puts"]], OI.show, (v) => { OI.show = v; remember(); press(root, "oim-show", v); draw(); }),
        h("span", { class: "hint inline-label" }, "Colour by"),
        seg("oim-colour", "Colour by", [["oi", "Open interest"], ["change", "Change since the first column"]], OI.colour, (v) => { OI.colour = v; remember(); press(root, "oim-colour", v); draw(); }),
        h("span", { class: "hint inline-label" }, "Each column"),
        seg("oim-step", "Each column", [["5m", "5 min"], ["15m", "15 min"], ["30m", "30 min"], ["1d", "1 day"]], OI.step, (v) => { OI.step = v; remember(); press(root, "oim-step", v); loadOI(); })),
      h("details", { class: "oim-adv" }, h("summary", {}, "Advanced"),
        h("div", { class: "row" },
          h("label", {}, "Strikes each side of the price ", h("input", { type: "number", min: 2, max: 25, step: 1, value: OI.width, onchange: (e) => { OI.width = Math.max(2, Math.min(25, Number(e.target.value) || 10)); remember(); loadOI(); } })),
          h("label", {}, "Days (when each column is a day) ", h("input", { type: "number", min: 2, max: 30, step: 1, value: OI.days, onchange: (e) => { OI.days = Math.max(2, Math.min(30, Number(e.target.value) || 10)); remember(); if (OI.step === "1d") loadOI(); } })),
          h("label", {}, "Day ", h("input", { type: "date", id: "oim-day", onchange: (e) => { OI.day = e.target.value; loadOI(); } })),
          h("label", {}, "Count open interest in ", h("select", { onchange: (e) => { OI.units = e.target.value; remember(); draw(); } },
            h("option", { value: "shares", selected: OI.units === "shares" }, "Shares (lakh, crore)"), h("option", { value: "lots", selected: OI.units === "lots" }, "Lots"))),
          h("label", {}, "Colour scale ", h("select", { onchange: (e) => { OI.scale = e.target.value; remember(); draw(); } },
            h("option", { value: "even", selected: OI.scale === "even" }, "Even"), h("option", { value: "soft", selected: OI.scale === "soft" }, "Brighter small strikes"))),
          h("label", {}, "With calls and puts, each box shows ", h("select", { onchange: (e) => { OI.box = e.target.value; remember(); draw(); } },
            h("option", { value: "bigger", selected: OI.box === "bigger" }, "The bigger side"), h("option", { value: "split", selected: OI.box === "split" }, "Both, split in two"))),
          h("label", { class: "check" }, h("input", { type: "checkbox", checked: OI.auto, onchange: (e) => { OI.auto = e.target.checked; remember(); } }), " Update every minute while the market is open")),
        h("p", { class: "hint" }, "Past columns come from Kite's candles, which carry open interest (Kite's historical data add-on). The newest column is Kite's live quote. Without the add-on the map uses the option chain recorder's snapshots (Settings), from the day it was switched on. The first load of a map asks Kite for each strike, about 15 seconds for 10 strikes each side; after that only new candles are read. Leave Day empty for today (or the last trading day)."))),
    h("div", { id: "oim-error", class: "error", hidden: true }),
    h("div", { class: "explain-box", id: "oim-explain", hidden: true }),
    h("div", { class: "tiles", id: "oim-tiles" }),
    h("div", { class: "panel" },
      h("div", { class: "jobhead" }, h("h2", { id: "oim-title" }, "Open interest by strike and time"), h("div", { class: "oim-legend", id: "oim-legend" })),
      h("p", { class: "hint", id: "oim-read" }),
      h("div", { class: "oim-body" },
        h("div", { class: "oim-heat" }, h("div", { class: "oim-sub" }, h("b", { id: "oim-heat-title" }, "Through the day"), h("span", { class: "hint" }, "Hover or tap a box for its numbers.")),
          h("div", { class: "oim-wrap", id: "oim-heat" }), h("div", { class: "oim-tip", id: "oim-tip", hidden: true })),
        h("div", { class: "oim-side" }, h("div", { class: "oim-sub" }, h("b", { id: "oim-now-title" }, "Now"), h("span", { class: "hint" }, "Bar: open now. Thin line: change since the first column.")),
          h("div", { id: "oim-profile" })))));
  window.addEventListener("resize", () => { if (OI.root && OI.root.offsetParent) draw(); });
}

async function loadUnderlyings() {
  if (OI.underlyings) return;
  try {
    OI.underlyings = await api("/tools/oimap/underlyings");
    const root = /** @type {HTMLElement} */ (OI.root);
    const names = [...new Set(["NIFTY", "BANKNIFTY", "FINNIFTY", "SENSEX", ...OI.underlyings.indices.map((u) => u.name)])].filter((n) => n !== "BANKEX" && n !== "SENSEX50");
    if (names.length) {
      const old = root.querySelector("#oim-name");
      old?.replaceWith(seg("oim-name", "Index", names.map((n) => [n, n]), OI.name, (v) => { OI.name = v; OI.expiry = ""; remember(); press(root, "oim-name", v); loadOI(); }));
    }
    root.querySelector("#oim-stocks")?.replaceChildren(...OI.underlyings.stocks.map((n) => h("option", { value: n })));
  } catch (err) { /* the map call says what is wrong */ }
}

async function loadOI(quiet = false) {
  if (!OI.root) return;
  const root = OI.root, seq = ++OI.seq;
  const status = /** @type {HTMLElement} */ (root.querySelector("#oim-status"));
  if (!quiet) status.textContent = OI.data ? "Updating…" : "Reading open interest from Kite… the first map takes about 15 seconds.";
  const q = new URLSearchParams({ name: OI.name, step: OI.step, width: String(OI.width), days: String(OI.days) });
  if (OI.expiry) q.set("expiry", OI.expiry);
  if (OI.day) q.set("day", OI.day);
  try {
    const data = await api("/tools/oimap?" + q);
    if (seq !== OI.seq) return;
    OI.data = data; OI.expiry = data.expiry;
    showError(root, "#oim-error", null);
    const sel = /** @type {HTMLSelectElement} */ (root.querySelector("#oim-expiry"));
    sel.replaceChildren(...data.expiries.slice(0, 12).map((e) => h("option", { value: e, selected: e === data.expiry }, expiryText(e))));
    status.textContent = `${data.live ? "Live" : "Day " + data.day} · ${data.source} · updated ${data.at.slice(11, 16)}`;
    draw();
  } catch (err) {
    if (seq !== OI.seq) return;
    status.textContent = "";
    showError(root, "#oim-error", err);
  }
}

async function explainOI() {
  const root = OI.root, d = OI.data;
  if (!root) return;
  if (!d) { showError(root, "#oim-error", new Error("Load the map first.")); return; }
  const box = /** @type {HTMLElement} */ (root.querySelector("#oim-explain"));
  const btn = /** @type {HTMLButtonElement} */ (root.querySelector("#oim-explain-btn"));
  const lang = /** @type {HTMLSelectElement} */ (root.querySelector("#oim-explain-lang")).value;
  btn.disabled = true; box.hidden = false; box.textContent = "Explaining…";
  try {
    // Only what the explanation reads: the map itself (every strike and time) stays here.
    const data = { name: d.name, expiry: d.expiry, spot: d.spot, summary: d.summary,
      times: d.times.length ? [d.times[0], d.times[d.times.length - 1]] : [], spot_line: d.spot_line.filter((v) => v != null).slice(0, 1) };
    const r = await api("/explain", { kind: "oimap", language: lang, data });
    box.replaceChildren(h("p", { text: r.text }), h("p", { class: "hint", text: (r.source === "ai" ? "Written by your AI service from the map's numbers. " : "Standard explanation of the map's numbers. ") + "Not advice." + (r.note ? " " + r.note : "") }));
  } catch (err) { box.hidden = true; showError(root, "#oim-error", err); }
  finally { btn.disabled = false; }
}

function expiryText(e) {
  const d = new Date(e + "T00:00:00"), today = new Date(); today.setHours(0, 0, 0, 0);
  const days = Math.round((d.getTime() - today.getTime()) / 86400000);
  return d.toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" }) + (days >= 0 ? ` · ${days === 0 ? "today" : days === 1 ? "1 day" : days + " days"}` : "");
}

function showError(root, sel, err) {
  const box = /** @type {HTMLElement} */ (root.querySelector(sel));
  box.hidden = !err; box.textContent = err ? err.message : "";
}

function last(row) { for (let i = row.length - 1; i >= 0; i--) if (row[i] != null) return row[i]; return null; }
function first(row) { for (const v of row) if (v != null) return v; return null; }

function draw() {
  const d = OI.data, root = OI.root;
  if (!d || !root) return;
  const lot = d.lot_size, inLots = OI.units === "lots", sm = d.summary || {};
  const unit = inLots ? "lots" : "shares";
  const nowT = d.times.length ? timeText(d.times[d.times.length - 1], d.step) : "";
  const tile = (k, v, sub, cls) => h("div", { class: "tile" + (cls ? " " + cls : "") }, h("div", { class: "k" }, k), h("div", { class: "v" }, v), h("div", { class: "s" }, sub));
  const moved = (a, b) => (a == null || b == null ? "–" : a === b ? strikeText(b) + " (same)" : `${strikeText(a)} → ${strikeText(b)}`);
  root.querySelector("#oim-tiles")?.replaceChildren(
    tile(`${d.name} price`, d.spot == null ? "–" : nf2.format(d.spot), d.live ? "now" : "last price of " + d.day),
    tile("Resistance · most calls", strikeText(sm.resistance), `${qty(sm.resistance_oi, lot, inLots)} open · ${signedQty(sm.resistance_change, lot, inLots)}`, "oim-res"),
    tile("Support · most puts", strikeText(sm.support), `${qty(sm.support_oi, lot, inLots)} open · ${signedQty(sm.support_change, lot, inLots)}`, "oim-sup"),
    tile("Support moved", moved(sm.support_first, sm.support), "resistance " + moved(sm.resistance_first, sm.resistance)),
    tile("Puts for every call", sm.puts_per_call == null ? "–" : sm.puts_per_call.toFixed(2), `calls ${signedQty(sm.calls_change, lot, inLots)} · puts ${signedQty(sm.puts_change, lot, inLots)}`));
  /** @type {HTMLElement} */ (root.querySelector("#oim-title")).textContent = `${d.name} · ${expiryText(d.expiry).split(" · ")[0]} expiry · open interest by strike and time (${unit})`;
  /** @type {HTMLElement} */ (root.querySelector("#oim-heat-title")).textContent = d.step === "1d" ? "Day by day" : `Through the day (${d.step.replace("m", " min")} each)`;
  /** @type {HTMLElement} */ (root.querySelector("#oim-now-title")).textContent = `Now (${nowT})`;
  const both = OI.show === "both", change = OI.colour === "change";
  /** @type {HTMLElement} */ (root.querySelector("#oim-read")).textContent = change
    ? "Each box is one strike at one time. Red: calls added since the first column, green: puts added, blue-grey: reduced. Darker means a bigger change."
    : both ? (OI.box === "split" ? "Each box is one strike at one time: left half calls (red), right half puts (green). Darker means more open." : "Each box is one strike at one time, red where more calls are open, green where more puts are. Darker means more open.")
      : `Each box is one strike at one time. Darker means more ${OI.show === "ce" ? "calls" : "puts"} open.`;
  const sw = (rgb, text) => h("span", {}, h("i", { class: "oim-sw", style: `background:linear-gradient(90deg,rgba(${rgb},.08),rgba(${rgb},.95))` }), text);
  const ln = (cls, text) => h("span", {}, h("i", { class: "oim-ln " + cls }), text);
  root.querySelector("#oim-legend")?.replaceChildren(
    ...(OI.show !== "pe" ? [sw(CALL, change ? "Calls added" : "Calls")] : []), ...(OI.show !== "ce" ? [sw(PUT, change ? "Puts added" : "Puts")] : []),
    ...(change ? [sw(LESS, "Reduced")] : []), ln("price", "Price"), ...(OI.show !== "pe" ? [ln("res", "Most calls (resistance)")] : []), ...(OI.show !== "ce" ? [ln("sup", "Most puts (support)")] : []));
  drawHeat(d);
  drawProfile(d);
}

function drawHeat(d) {
  const root = /** @type {HTMLElement} */ (OI.root);
  const host = /** @type {HTMLElement} */ (root.querySelector("#oim-heat"));
  const n = d.times.length, rows = d.strikes.length;
  if (!n || !rows) { host.replaceChildren(h("p", { class: "hint" }, "No open interest for this day yet.")); return; }
  const avail = Math.max(260, host.clientWidth || 600);
  const lw = 58, rw = 76;
  const cw = Math.max(8, Math.min(40, Math.floor((avail - lw - rw) / n)));
  const rh = Math.max(16, Math.min(26, Math.floor(560 / rows)));
  const W = lw + n * cw + rw, H = rows * rh + 22;
  const svg = s("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, class: "oim-svg", role: "img", "aria-label": "Open interest heat map" });
  const showC = OI.show !== "pe", showP = OI.show !== "ce", change = OI.colour === "change";
  const base = (row) => first(row);
  let maxC = 0, maxP = 0, maxD = 0;
  d.ce.forEach((row) => row.forEach((v) => { if (v != null) maxC = Math.max(maxC, v); }));
  d.pe.forEach((row) => row.forEach((v) => { if (v != null) maxP = Math.max(maxP, v); }));
  [...d.ce, ...d.pe].forEach((row) => { const b = base(row); row.forEach((v) => { if (v != null && b != null) maxD = Math.max(maxD, Math.abs(v - b)); }); });
  const shade = (x) => { const t = Math.max(0, Math.min(1, x)); return (0.06 + (OI.scale === "soft" ? Math.sqrt(t) : t) * 0.9).toFixed(3); };
  const y = (k) => { // price → y, between strike rows (strikes run high to low)
    const ks = d.strikes; if (k >= ks[0]) return rh / 2 - (k - ks[0]) / ((ks[0] - ks[1]) || 1) * rh;
    for (let j = 1; j < ks.length; j++) if (k >= ks[j]) return (j - 1) * rh + rh / 2 + (ks[j - 1] - k) / (ks[j - 1] - ks[j]) * rh;
    return (ks.length - 1) * rh + rh / 2 + (ks[ks.length - 1] - k) / ((ks[ks.length - 2] - ks[ks.length - 1]) || 1) * rh;
  };
  const g = s("g");
  for (let j = 0; j < rows; j++) {
    const K = d.strikes[j], atm = d.spot != null && Math.abs(K - d.spot) === Math.min(...d.strikes.map((k) => Math.abs(k - d.spot)));
    svg.append(s("text", { x: lw - 6, y: j * rh + rh / 2 + 4, "text-anchor": "end", class: "oim-k" + (atm ? " atm" : "") }, strikeText(K)));
    const bc = base(d.ce[j]), bp = base(d.pe[j]);
    for (let i = 0; i < n; i++) {
      const c = d.ce[j][i], p = d.pe[j][i], x = lw + i * cw, yy = j * rh;
      const cell = (fill, xx, ww) => g.append(s("rect", { x: xx + 0.5, y: yy + 0.5, width: Math.max(1, ww - 1), height: rh - 1, fill, "data-i": i, "data-j": j }));
      if (c == null && p == null) { cell("var(--surface-2)", x, cw); continue; }
      if (change) {
        const dc = c != null && bc != null ? c - bc : 0, dp = p != null && bp != null ? p - bp : 0;
        const useC = showC && (!showP || Math.abs(dc) >= Math.abs(dp)), dv = useC ? dc : dp;
        cell(`rgba(${dv < 0 ? LESS : useC ? CALL : PUT},${shade(maxD ? Math.abs(dv) / maxD : 0)})`, x, cw);
      } else if (showC && showP && OI.box === "split") {
        cell(`rgba(${CALL},${shade(maxC ? (c || 0) / maxC : 0)})`, x, cw / 2);
        cell(`rgba(${PUT},${shade(maxP ? (p || 0) / maxP : 0)})`, x + cw / 2, cw / 2);
      } else if (showC && showP) {
        const callSide = (c || 0) >= (p || 0);
        cell(callSide ? `rgba(${CALL},${shade(maxC ? (c || 0) / maxC : 0)})` : `rgba(${PUT},${shade(maxP ? (p || 0) / maxP : 0)})`, x, cw);
      } else if (showC) cell(`rgba(${CALL},${shade(maxC ? (c || 0) / maxC : 0)})`, x, cw);
      else cell(`rgba(${PUT},${shade(maxP ? (p || 0) / maxP : 0)})`, x, cw);
    }
  }
  svg.append(g);
  // Lines that follow the most-calls and most-puts strikes.
  const follow = (key, cls) => {
    let path = "";
    d.levels.forEach((m, i) => { const k = m[key]; if (k == null) return; const j = d.strikes.indexOf(k), yy = j * rh + rh / 2; path += `${path ? "L" : "M"}${lw + i * cw} ${yy}L${lw + (i + 1) * cw} ${yy}`; });
    if (path) svg.append(s("path", { d: path, class: "oim-follow " + cls }));
  };
  if (showC) follow("calls", "res");
  if (showP) follow("puts", "sup");
  // Price line.
  let pl = "";
  d.spot_line.forEach((v, i) => { if (v == null) return; pl += `${pl ? "L" : "M"}${(lw + i * cw + cw / 2).toFixed(1)} ${y(v).toFixed(1)}`; });
  if (pl) { svg.append(s("path", { d: pl, class: "oim-price-halo" })); svg.append(s("path", { d: pl, class: "oim-price" })); }
  if (d.spot != null) {
    const ly = Math.max(8, Math.min(rows * rh - 8, y(d.spot))), lx = lw + n * cw + 4;
    svg.append(s("rect", { x: lx, y: ly - 9, width: rw - 6, height: 18, rx: 4, class: "oim-price-tag" }));
    svg.append(s("text", { x: lx + (rw - 6) / 2, y: ly + 4, "text-anchor": "middle", class: "oim-price-text" }, nf2.format(d.spot)));
  }
  const every = Math.max(1, Math.ceil(44 / cw));
  d.times.forEach((t, i) => { if (i % every === 0) svg.append(s("text", { x: lw + i * cw, y: rows * rh + 15, class: "oim-t" }, timeText(t, d.step))); });
  const tip = /** @type {HTMLElement} */ (root.querySelector("#oim-tip"));
  let marked = null;
  const point = (ev) => {
    const t = /** @type {Element} */ (ev.target);
    if (!(t instanceof SVGRectElement) || t.dataset.i == null) { tip.hidden = true; return; }
    const i = Number(t.dataset.i), j = Number(t.dataset.j), K = d.strikes[j], lot = d.lot_size, inLots = OI.units === "lots";
    const c = d.ce[j][i], p = d.pe[j][i], pc = i ? d.ce[j][i - 1] : null, pp = i ? d.pe[j][i - 1] : null, bc = first(d.ce[j]), bp = first(d.pe[j]);
    const line = (name, v, prev, b) => h("div", {}, h("b", {}, `${name} `), qty(v, lot, inLots), h("span", { class: "hint" }, ` · last column ${prev == null || v == null ? "–" : signedQty(v - prev, lot, inLots)} · since first ${b == null || v == null ? "–" : signedQty(v - b, lot, inLots)}`));
    tip.replaceChildren(h("div", {}, h("b", {}, `${strikeText(K)} · ${timeText(d.times[i], d.step)}${d.times[i] === d.live_column ? " (live)" : ""}`)),
      line("Calls (CE)", c, pc, bc), line("Puts (PE)", p, pp, bp), h("div", { class: "hint" }, `Price ${d.spot_line[i] == null ? "–" : nf2.format(d.spot_line[i])}`));
    tip.hidden = false;
    const box = host.getBoundingClientRect(), r = t.getBoundingClientRect();
    const left = r.left - box.left + host.scrollLeft, top = r.top - box.top;
    tip.style.left = Math.max(0, Math.min(left - 120, box.width - 260)) + "px";
    tip.style.top = (top > 120 ? top - tip.offsetHeight - 6 : top + rh + 6) + 32 + "px";
    if (marked) marked.remove();
    marked = s("rect", { x: lw + i * cw + 0.5, y: j * rh + 0.5, width: cw - 1, height: rh - 1, class: "oim-mark" });
    svg.append(marked);
  };
  svg.addEventListener("mousemove", point);
  svg.addEventListener("click", point);
  svg.addEventListener("mouseleave", () => { tip.hidden = true; if (marked) { marked.remove(); marked = null; } });
  host.replaceChildren(svg);
}

function drawProfile(d) {
  const root = /** @type {HTMLElement} */ (OI.root);
  const host = /** @type {HTMLElement} */ (root.querySelector("#oim-profile"));
  const rows = d.strikes.length;
  if (!rows || !d.times.length) { host.replaceChildren(); return; }
  const lot = d.lot_size, inLots = OI.units === "lots";
  const nowC = d.ce.map(last), nowP = d.pe.map(last), wasC = d.ce.map(first), wasP = d.pe.map(first);
  const mx = Math.max(1, ...nowC.map((v) => v || 0), ...nowP.map((v) => v || 0));
  const rh = Math.max(16, Math.min(26, Math.floor(560 / rows)));
  const bw = Math.max(80, Math.min(130, Math.floor(((host.clientWidth || 340) - 62 - 110) / 2)));
  const mid = 62, W = bw * 2 + mid + 110, H = rows * rh + 22, px = 55 + bw + mid;
  const svg = s("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, class: "oim-svg", role: "img", "aria-label": "Open interest now by strike" });
  const iC = nowC.indexOf(Math.max(...nowC.map((v) => v || 0))), iP = nowP.indexOf(Math.max(...nowP.map((v) => v || 0)));
  for (let j = 0; j < rows; j++) {
    const yy = j * rh + 3, hh = rh - 6, cx = 55 + bw;
    const wc = (nowC[j] || 0) / mx * bw, wp = (nowP[j] || 0) / mx * bw;
    const dc = nowC[j] != null && wasC[j] != null ? (nowC[j] - wasC[j]) / mx * bw : 0, dp = nowP[j] != null && wasP[j] != null ? (nowP[j] - wasP[j]) / mx * bw : 0;
    if (OI.show !== "pe") {
      svg.append(s("rect", { x: cx - wc, y: yy, width: wc, height: hh, rx: 2, fill: `rgba(${CALL},.35)` }));
      svg.append(s("rect", { x: cx - Math.abs(dc), y: yy + hh - 4, width: Math.abs(dc), height: 4, fill: dc >= 0 ? `rgb(${CALL})` : `rgb(${LESS})` }));
      if (j === iC) svg.append(s("text", { x: cx - wc - 4, y: yy + hh / 2 + 4, "text-anchor": "end", class: "oim-v res" }, qty(nowC[j], lot, inLots)));
    }
    if (OI.show !== "ce") {
      svg.append(s("rect", { x: px, y: yy, width: wp, height: hh, rx: 2, fill: `rgba(${PUT},.35)` }));
      svg.append(s("rect", { x: px, y: yy + hh - 4, width: Math.abs(dp), height: 4, fill: dp >= 0 ? `rgb(${PUT})` : `rgb(${LESS})` }));
      if (j === iP) svg.append(s("text", { x: px + wp + 4, y: yy + hh / 2 + 4, class: "oim-v sup" }, qty(nowP[j], lot, inLots)));
    }
    svg.append(s("text", { x: cx + mid / 2, y: yy + hh / 2 + 4, "text-anchor": "middle", class: "oim-k" }, strikeText(d.strikes[j])));
  }
  svg.append(s("text", { x: 55 + bw / 2, y: rows * rh + 15, "text-anchor": "middle", class: "oim-t res" }, "Calls (CE)"));
  svg.append(s("text", { x: px + bw / 2, y: rows * rh + 15, "text-anchor": "middle", class: "oim-t sup" }, "Puts (PE)"));
  host.replaceChildren(svg);
}

// -- Crypto liquidation map (estimate) ------------------------------------------------------------------------------------

/** @param {HTMLElement} root */
export async function mountLiq(root) {
  LQ.root = root;
  if (!LQ.built) buildLiq(root);
  await loadLiq();
}

function buildLiq(root) {
  LQ.built = true;
  root.replaceChildren(
    h("div", { class: "panel oim-warn" }, h("b", {}, "This is an estimate, not real liquidations. "),
      "No exchange publishes where its traders get liquidated. The desk guesses it from the futures exchange's open interest and an assumed mix of leverage (10x, 25x, 50x and 100x). Bright bands are prices where many guessed positions would be forced to close. Crypto only, for learning and paper trading."),
    h("div", { class: "panel" },
      h("div", { class: "jobhead" }, h("h2", {}, "Crypto liquidation map (estimate)"), h("span", { class: "hint", id: "lqm-status" })),
      h("div", { class: "oim-controls" },
        seg("lqm-sym", "Coin", [["BTCUSDT", "BTCUSDT"], ["ETHUSDT", "ETHUSDT"], ["SOLUSDT", "SOLUSDT"]], LQ.symbol, (v) => { LQ.symbol = v; press(root, "lqm-sym", v); loadLiq(); }),
        h("label", { class: "inline" }, h("input", { type: "search", placeholder: "Other coin, e.g. XRPUSDT", onchange: (e) => { const v = e.target.value.trim().toUpperCase(); if (v) { LQ.symbol = v; press(root, "lqm-sym", ""); loadLiq(); } } })),
        seg("lqm-span", "Period", [["12h", "12 hours"], ["2d", "2 days"], ["1w", "1 week"]], LQ.span, (v) => { LQ.span = v; press(root, "lqm-span", v); loadLiq(); })),
      h("details", { class: "oim-adv" }, h("summary", {}, "Advanced"), h("p", { class: "hint", id: "lqm-how" })),
      h("div", { id: "lqm-error", class: "error", hidden: true }),
      h("div", { class: "tiles", id: "lqm-tiles" }),
      h("div", { class: "oim-legend" }, h("span", {}, "Estimated amount ", h("i", { class: "oim-sw lqm-scale" })), h("span", {}, h("i", { class: "oim-ln price" }), "Price"), h("span", { class: "hint" }, "A band disappears once the price trades through it.")),
      h("div", { class: "oim-wrap", id: "lqm-heat" })));
  window.addEventListener("resize", () => { if (LQ.root && LQ.root.offsetParent) drawLiq(); });
}

async function loadLiq() {
  const root = /** @type {HTMLElement} */ (LQ.root), seq = ++LQ.seq;
  /** @type {HTMLElement} */ (root.querySelector("#lqm-status")).textContent = "Reading futures data…";
  try {
    const data = await api(`/tools/liqmap?symbol=${encodeURIComponent(LQ.symbol)}&span=${LQ.span}`);
    if (seq !== LQ.seq) return;
    LQ.data = data; showError(root, "#lqm-error", null);
    /** @type {HTMLElement} */ (root.querySelector("#lqm-status")).textContent = `${data.symbol} · ${data.source} futures · ${data.interval} candles`;
    drawLiq();
  } catch (err) {
    if (seq !== LQ.seq) return;
    /** @type {HTMLElement} */ (root.querySelector("#lqm-status")).textContent = "";
    showError(root, "#lqm-error", err);
  }
}

const VIRIDIS = [[15, 19, 32], [55, 60, 150], [60, 110, 180], [70, 170, 170], [160, 210, 110], [255, 235, 30]];
function heatColour(t) {
  if (t <= 0.015) return "var(--surface-2)";
  const x = Math.min(1, t) * (VIRIDIS.length - 1), i = Math.floor(x), f = x - i;
  const a = VIRIDIS[i], b = VIRIDIS[Math.min(i + 1, VIRIDIS.length - 1)];
  return `rgb(${a.map((v, k) => Math.round(v + (b[k] - v) * f)).join(",")})`;
}

function drawLiq() {
  const d = LQ.data, root = LQ.root;
  if (!d || !root) return;
  const tile = (k, v, sub) => h("div", { class: "tile" }, h("div", { class: "k" }, k), h("div", { class: "v" }, v), h("div", { class: "s" }, sub));
  const px = (v) => (v == null ? "–" : v >= 100 ? us0.format(v) : v.toPrecision(5));
  root.querySelector("#lqm-tiles")?.replaceChildren(
    tile("Price", px(d.price), d.symbol),
    tile("Biggest band above", d.above ? "≈ " + px(d.above.price) : "–", d.above ? `${usd(d.above.usd)} of guessed shorts would be forced to buy` : "none on the map"),
    tile("Biggest band below", d.below ? "≈ " + px(d.below.price) : "–", d.below ? `${usd(d.below.usd)} of guessed longs would be forced to sell` : "none on the map"),
    tile("Guessed forced closes in this period", usd((d.forced_longs_usd || 0) + (d.forced_shorts_usd || 0)), `longs ${usd(d.forced_longs_usd)} · shorts ${usd(d.forced_shorts_usd)}`));
  /** @type {HTMLElement} */ (root.querySelector("#lqm-how")).textContent =
    `Assumed leverage: ${d.leverage.map((l) => `${l.times}x for ${Math.round(l.share * 100)}%`).join(", ")}; maintenance margin ${(d.maintenance * 100).toFixed(1)}%. ` +
    "When open interest rises, new positions are placed at the candle's average price, a little more longs on a rising candle and more shorts on a falling one. When it falls, every guessed position shrinks in proportion. " +
    `Data: ${d.source} futures open interest and candles (Binance first, Bybit when Binance does not answer). The real leverage, side and price of each position are unknown.`;
  const host = /** @type {HTMLElement} */ (root.querySelector("#lqm-heat"));
  const n = d.times.length, rows = d.prices.length;
  const lw = 72, rw = 86, avail = Math.max(280, host.clientWidth || 600);
  const cw = Math.max(5, Math.floor((avail - lw - rw) / n)), rh = Math.max(5, Math.min(10, Math.floor(620 / rows)));
  const W = lw + n * cw + rw, H = rows * rh + 22;
  const svg = s("svg", { width: W, height: H, viewBox: `0 0 ${W} ${H}`, class: "oim-svg", role: "img", "aria-label": "Estimated liquidation heat map" });
  let mx = 0; d.grid.forEach((r) => r.forEach((v) => { mx = Math.max(mx, v); }));
  d.grid.forEach((r, j) => r.forEach((v, i) => svg.append(s("rect", { x: lw + i * cw, y: j * rh, width: cw, height: rh, fill: heatColour(mx ? Math.pow(v / mx, 0.6) : 0) }))));
  const top = d.prices[0], step = rows > 1 ? d.prices[0] - d.prices[1] : 1;
  const y = (p) => (top - p) / step * rh + rh / 2;
  const every = Math.max(1, Math.ceil(26 / rh));
  d.prices.forEach((p, j) => { if (j % every === 0) svg.append(s("text", { x: lw - 6, y: j * rh + rh / 2 + 4, "text-anchor": "end", class: "oim-k" }, px(p))); });
  let path = "";
  d.close.forEach((c, i) => { path += `${path ? "L" : "M"}${lw + i * cw + cw / 2} ${y(c).toFixed(1)}`; });
  svg.append(s("path", { d: path, class: "oim-price-halo" })); svg.append(s("path", { d: path, class: "oim-price" }));
  const ly = Math.max(8, Math.min(rows * rh - 8, y(d.price)));
  svg.append(s("rect", { x: lw + n * cw + 4, y: ly - 9, width: rw - 8, height: 18, rx: 4, class: "oim-price-tag" }));
  svg.append(s("text", { x: lw + n * cw + 4 + (rw - 8) / 2, y: ly + 4, "text-anchor": "middle", class: "oim-price-text" }, px(d.price)));
  const tEvery = Math.max(1, Math.ceil(84 / cw));
  d.times.forEach((t, i) => { if (i % tEvery === 0) svg.append(s("text", { x: lw + i * cw, y: rows * rh + 15, class: "oim-t" }, LQ.span === "12h" ? t.slice(11, 16) : `${t.slice(8, 10)}/${t.slice(5, 7)} ${t.slice(11, 16)}`)); });
  host.replaceChildren(svg);
}
