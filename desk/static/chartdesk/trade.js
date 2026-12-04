// @ts-check
// Trading from the chart: Buy, Sell and Short sell, with a stoploss and a target drawn as lines on the price chart.
// Drag the Stoploss, Target or Limit price line to set it before the order; drag a placed order's line to move
// its stoploss or target, which asks for a confirmation first. Every order is reviewed before it is sent:
// NSE/BSE orders take the desk's own order path (paper or live, the same risk limits, kill switch and trade window
// as the Trade tab), crypto and currency orders go to their paper books only (practice money, never real orders).
// A short sale of NSE/BSE shares is intraday only; a crypto or currency paper short can be held for days.
// Risk reward: the stoploss comes from the chart line, the last swing low/high, ATR or a %, the target from the
// reward-to-risk ratio, and the quantity from a rupee risk per trade (charges counted by the desk). NSE/BSE orders can
// wait for a price (a GTT at Zerodha or the desk's own watch), book part at a first target, move the stoploss to the
// entry after it, and trail the stoploss. An index chart trades the index's near-month future.

const POLL_MS = 10000;
const HIT_PX = 7;
const DEFAULT_STOP = 0.01;      // "Add on chart" puts the stoploss 1% from the price and the target 2% (mirrored for a short)
const DEFAULT_TARGET = 0.02;

/** @param {string} tag @param {Record<string, any>} [attrs] @param {...any} kids @returns {HTMLElement} */
function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v; else if (k === "text") el.textContent = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v); else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  return el;
}

/** Round a dragged or typed price to what the market accepts: 0.05 rupee ticks, or the coin's or currency's decimals.
 * @param {string} venue @param {number} price @param {number} decimals */
export function roundPrice(venue, price, decimals) {
  if (!(price > 0)) return 0;
  if (venue === "india") return Math.round(Math.round(price / 0.05) * 0.05 * 100) / 100;
  const f = 10 ** decimals;
  return Math.round(price * f) / f;
}

/** Profit (above zero) or loss (below) if a position of ``quantity`` opened at ``entry`` closes at ``exit``, before
 * charges. A short sale gains when the price falls.
 * @param {number} quantity @param {number} entry @param {number} exit @param {boolean} [short] */
export function outcome(quantity, entry, exit, short = false) { return (short ? entry - exit : exit - entry) * quantity; }

/** Starting stoploss and target around a price: under and over it for a buy, over and under it for a short sale.
 * @param {number} price @param {boolean} [short] */
export function defaultLevels(price, short = false) {
  const s = short ? -1 : 1;
  return { stop: price * (1 - s * DEFAULT_STOP), target: price * (1 + s * DEFAULT_TARGET) };
}

const KIND_TITLE = { long: "Buy", short: "Short sell", sell: "Sell", cover: "Buy back" };
const STOP_FROM = { chart: "Chart line", swing: "Last swing", atr: "ATR", pct: "% from entry" };
const RR_KEY = "desk-chart-rr";
const RR_DEFAULTS = { auto: true, ratio: 2, from: "chart", risk: "", split: false, splitPct: 50, ratio1: 1, breakeven: true,
  trail: false, trailBy: "pct", trailValue: 1, swingBars: 10, atrLength: 14, atrMult: 1.5, stopPct: 1, buffer: 0.5 };

/** The ticket's risk-reward settings, as last used on this device. */
function loadRR() {
  try { return { ...RR_DEFAULTS, ...JSON.parse(localStorage.getItem(RR_KEY) || "{}") }; } catch (err) { return { ...RR_DEFAULTS }; }
}
function saveRR(rr) { try { localStorage.setItem(RR_KEY, JSON.stringify(rr)); } catch (err) { /* private window */ } }
const PAST = { buy: "Bought", sell: "Sold", short: "Sold short", cover: "Bought back" };

/** The paper book that takes a market's orders, or null for NSE/BSE and imported files. @param {string} venue */
export function paperPath(venue) { return venue === "crypto" ? "/cpaper" : venue === "forex" ? "/fxpaper" : venue === "delta" ? "/dpaper" : null; }

/** What the order line, the trade ticket and the paper book call an instrument: a share's name, a coin without
 * its USDT, a currency pair as it is. @param {string} venue @param {string} symbol */
export function shortName(venue, symbol) {
  return venue === "india" ? symbol.replace(/^(NSE|BSE):/, "") : venue === "crypto" ? symbol.replace(/USDT$/, "") : symbol;
}

/** The stoploss a method gives for a trade entered at ``entry``: the lowest low (highest high for a short) of the
 * last ``bars`` candles, ``mult`` times the average true range away, or ``pct`` % away. Null when it cannot be had.
 * @param {"swing"|"atr"|"pct"} method @param {{high: number, low: number, close: number}[]} candles @param {number} entry
 * @param {boolean} short @param {{ bars?: number, length?: number, mult?: number, pct?: number }} p */
export function stopFrom(method, candles, entry, short, p = {}) {
  if (!(entry > 0)) return null;
  if (method === "pct") { const pct = (p.pct ?? 1) / 100; return pct > 0 ? entry * (short ? 1 + pct : 1 - pct) : null; }
  if (method === "swing") {
    const n = Math.max(2, Math.floor(p.bars ?? 10)), last = candles.slice(-n);
    if (!last.length) return null;
    const level = short ? Math.max(...last.map((b) => b.high)) : Math.min(...last.map((b) => b.low));
    return (short ? level > entry : level < entry) ? level : null;
  }
  const len = Math.max(1, Math.floor(p.length ?? 14));
  if (candles.length < len + 1) return null;
  let atr = 0;
  for (let i = 1; i < candles.length; i++) {           // Wilder's average true range, as indicators.js draws it
    const b = candles[i], prev = candles[i - 1].close;
    const tr = Math.max(b.high - b.low, Math.abs(b.high - prev), Math.abs(b.low - prev));
    atr = i <= len ? atr + tr / len : (atr * (len - 1) + tr) / len;
  }
  const d = atr * (p.mult ?? 1.5);
  return d > 0 ? entry + (short ? d : -d) : null;
}

/** The target ``ratio`` times the risk away from the entry, on the profit side.
 * @param {number} entry @param {number} stop @param {number} ratio */
export function targetFor(entry, stop, ratio) { return entry + (entry - stop) * ratio; }

/** Reward to risk of a plan, before charges. @param {number} entry @param {number} stop @param {number} target */
export function ratioOf(entry, stop, target) {
  const risk = entry - stop, reward = target - entry;
  return risk && reward / risk > 0 ? reward / risk : null;
}

/** Units to trade so a stoploss hit loses about ``risk``, the fee (% a side) counted, for coins and currencies
 * (the desk works out NSE/BSE sizes itself, with Zerodha's charges). @param {number} risk @param {number} entry
 * @param {number} stop @param {number} feePct @param {number} [step] the smallest unit */
export function sizeForRisk(risk, entry, stop, feePct, step = 0) {
  const per = Math.abs(entry - stop) + (entry + stop) * feePct / 100;
  if (!(per > 0) || !(risk > 0)) return 0;
  const raw = risk / per;
  return step > 0 ? Math.floor(raw / step) * step : raw;
}

/** The price line nearest a y coordinate, if within reach. @param {{y: number|null}[]} lines @param {number} y */
export function nearest(lines, y) {
  let best = -1, gap = HIT_PX + 1;
  lines.forEach((l, i) => { if (l.y != null && Math.abs(l.y - y) < gap) { gap = Math.abs(l.y - y); best = i; } });
  return best;
}

/**
 * @param {HTMLElement} root
 * @param {{ api: (path: string, opts?: any) => Promise<any>, venue: () => string, symbol: () => string,
 *   lastPrice: () => number|null, decimals: () => number, mode: () => string, money: (v: number) => string,
 *   chart: () => ({ main: any, price: any, box: HTMLElement }|null), onBook: (book: any) => void,
 *   bars?: () => {high: number, low: number, close: number}[],
 *   pairOf?: () => ({ base: string, quote: string, unit?: string|null }|null), contract?: () => number|null }} deps
 */
export function mountTrade(root, deps) {
  const { api } = deps;
  const st = {
    side: "BUY", type: "LIMIT", product: "MIS", visible: false, timer: /** @type {any} */ (null),
    stop: /** @type {number|null} */ (null), target: /** @type {number|null} */ (null), price: /** @type {number|null} */ (null),
    items: /** @type {any[]} */ ([]), live: /** @type {any[]} */ ([]), book: /** @type {any} */ (null), lines: /** @type {any[]} */ ([]),
    drag: /** @type {any} */ (null), busy: false, scaled: /** @type {any} */ (null), levels: /** @type {number[]} */ ([]),
    rr: loadRR(), target1: /** @type {number|null} */ (null), future: /** @type {any} */ (null), indexError: "",
    sized: /** @type {any} */ (null), sizeTimer: /** @type {any} */ (null), sizeSeq: 0,
  };
  const rr = st.rr;
  const qtyIn = /** @type {HTMLInputElement} */ (h("input", { type: "number", min: "0", step: "any", inputmode: "decimal", name: "cd-t-qty", "aria-label": "Quantity" }));
  const priceIn = /** @type {HTMLInputElement} */ (h("input", { type: "number", min: "0", step: "any", inputmode: "decimal", name: "cd-t-price", "aria-label": "Limit price" }));
  const stopIn = /** @type {HTMLInputElement} */ (h("input", { type: "number", min: "0", step: "any", inputmode: "decimal", name: "cd-t-stop", "aria-label": "Stoploss" }));
  const targetIn = /** @type {HTMLInputElement} */ (h("input", { type: "number", min: "0", step: "any", inputmode: "decimal", name: "cd-t-target", "aria-label": "Target" }));
  const sideSeg = h("div", { class: "seg cd-side", role: "group", "aria-label": "Buy, sell or short sell" });
  const typeSeg = h("div", { class: "seg", role: "group", "aria-label": "Order type" });
  const productSeg = h("div", { class: "seg", role: "group", "aria-label": "Intraday or positional" });
  const priceLabel = h("label", {}, "Limit price", priceIn);
  const stopLabel = h("label", {}, "Stoploss", stopIn);
  const targetLabel = h("label", {}, "Target", targetIn);
  const levelsBtn = /** @type {HTMLButtonElement} */ (h("button", { type: "button", class: "cd-t-lines", onclick: () => toggleLevels() }));
  // -- risk reward ------------------------------------------------------------------------------------------------
  const numIn = (/** @type {string} */ name, /** @type {string} */ label, /** @type {any} */ value, step = "any") =>
    /** @type {HTMLInputElement} */ (h("input", { type: "number", min: "0", step, inputmode: "decimal", name, "aria-label": label, value: String(value ?? "") }));
  const check = (/** @type {string} */ name, /** @type {boolean} */ on) => /** @type {HTMLInputElement} */ (h("input", { type: "checkbox", name, checked: on }));
  const fromSel = /** @type {HTMLSelectElement} */ (h("select", { name: "cd-t-from", "aria-label": "Stoploss from" },
    ...Object.entries(STOP_FROM).map(([k, v]) => h("option", { value: k, text: v, selected: k === rr.from }))));
  const ratioIn = numIn("cd-t-ratio", "Reward to risk", rr.ratio);
  const autoBox = check("cd-t-auto", rr.auto);
  const riskIn = numIn("cd-t-risk", "Risk per trade", rr.risk);
  const splitBox = check("cd-t-split", rr.split);
  const splitPctIn = numIn("cd-t-split-pct", "Part booked at Target 1, %", rr.splitPct, "1");
  const ratio1In = numIn("cd-t-ratio1", "Target 1 reward to risk", rr.ratio1);
  const beBox = check("cd-t-be", rr.breakeven);
  const trailBox = check("cd-t-trail", rr.trail);
  const trailIn = numIn("cd-t-trail-v", "Trailing distance", rr.trailValue);
  const trailBySel = /** @type {HTMLSelectElement} */ (h("select", { name: "cd-t-trail-by", "aria-label": "Trailing distance in" },
    h("option", { value: "pct", text: "% of price", selected: rr.trailBy === "pct" }), h("option", { value: "points", text: "price points", selected: rr.trailBy === "points" })));
  const swingIn = numIn("cd-t-swing", "Swing: candles to look back", rr.swingBars, "1");
  const atrLenIn = numIn("cd-t-atr-len", "ATR length", rr.atrLength, "1");
  const atrMultIn = numIn("cd-t-atr-mult", "ATR times", rr.atrMult);
  const stopPctIn = numIn("cd-t-stop-pct", "Stoploss %", rr.stopPct);
  const bufferIn = numIn("cd-t-buffer", "Stoploss order limit gap %", rr.buffer);
  const riskLabel = h("label", {}, "Risk per trade ₹", riskIn);
  const splitRow = h("div", { class: "cd-rr-row" }, h("label", { class: "cd-check" }, splitBox, "Book part at Target 1"),
    h("label", {}, "Part %", splitPctIn), h("label", {}, "Target 1 at reward : risk", ratio1In),
    h("label", { class: "cd-check" }, beBox, "Then move stoploss to entry"));
  const trailRow = h("div", { class: "cd-rr-row" }, h("label", { class: "cd-check" }, trailBox, "Trailing stoploss"),
    h("label", {}, "Stays behind by", trailIn), h("label", {}, "In", trailBySel));
  const adv = h("details", { class: "cd-adv cd-rr-adv" }, h("summary", { text: "Advanced" }),
    h("div", { class: "cd-rr-row" }, h("label", {}, "Swing: last candles", swingIn), h("label", {}, "ATR length", atrLenIn),
      h("label", {}, "ATR ×", atrMultIn), h("label", {}, "Stoploss %", stopPctIn),
      h("label", { title: "How far past the stoploss trigger its order's limit price sits, so a fast move still fills" }, "Stoploss order gap %", bufferIn)));
  const rrBox = h("fieldset", { class: "cd-rr" }, h("legend", { text: "Risk reward" }),
    h("div", { class: "cd-rr-row" }, h("label", {}, "Stoploss from", fromSel), h("label", {}, "Reward : risk  1 :", ratioIn),
      h("label", { class: "cd-check" }, autoBox, "Target from ratio"), riskLabel),
    splitRow, trailRow, adv);
  const submit = /** @type {HTMLButtonElement} */ (h("button", { type: "submit", class: "primary" }));
  const summary = h("p", { class: "hint cd-t-sum" });
  const modePill = h("span", { class: "pill" });
  const msg = h("div", { class: "cd-paper-msg", role: "status", hidden: true });
  const list = h("div", { class: "cd-t-list" });
  const off = h("p", { class: "hint", hidden: true });
  const qtyLabel = h("label", {}, "Quantity", qtyIn);
  const futureNote = h("p", { class: "hint cd-t-future", hidden: true });
  const form = h("form", { class: "cd-ticket cd-t-form", onsubmit: (e) => { e.preventDefault(); review(); } },
    sideSeg, typeSeg, productSeg, qtyLabel, priceLabel, stopLabel, targetLabel, levelsBtn, rrBox, submit);
  const dialog = /** @type {HTMLDialogElement} */ (h("dialog", { class: "cd-confirm" }));
  root.replaceChildren(
    h("div", { class: "cd-paper-headline" }, h("strong", { text: "Trade from the chart" }), modePill),
    off, futureNote, form, summary, msg, list, dialog,
    h("p", { class: "hint cd-t-help" }));
  const help = /** @type {HTMLElement} */ (root.querySelector(".cd-t-help"));

  const venue = () => deps.venue();
  const india = () => venue() === "india";
  const forex = () => venue() === "forex";
  const delta = () => venue() === "delta";
  /** Real Delta orders: the Delta chart while the desk is in live mode. */
  const deltaLive = () => delta() && deps.mode() === "live";
  /** The coin a Delta contract is in (BTC for BTCUSD, XAUT for XAUTUSD). */
  const coin = () => deps.symbol().replace(/USDT?$/, "");
  const path = () => paperPath(venue()) || "/cpaper";
  const fmt = (/** @type {number} */ v) => deps.money(v);
  const num = (/** @type {HTMLInputElement} */ el) => { const v = Number(el.value); return el.value !== "" && Number.isFinite(v) && v > 0 ? v : null; };
  const round = (/** @type {number} */ p) => roundPrice(venue(), p, deps.decimals());
  const entry = () => (st.type !== "MARKET" && num(priceIn)) || deps.lastPrice();
  /** An index chart: it trades the index's future (the desk names it), or nothing when the index has none. */
  const isIndex = () => india() && (deps.symbol().toUpperCase().startsWith("IDX:") || !!st.future || !!st.indexError);
  const lot = () => (isIndex() && st.future ? st.future.lot_size : 1);
  /** Units to order: lots times the lot size for an index future, else the quantity typed. */
  const units = () => { const q = num(qtyIn); return q ? (isIndex() ? Math.round(q) * lot() : q) : null; };
  /** The currency a price (and a profit at that price) is in: rupees for shares, USDT for coins, a pair's second
   * currency for currencies (US dollars for EURUSD). */
  /** A currency pair's (or gold's) first and price currency, from the catalog; split from the symbol if missing. */
  const fx = () => { const p = deps.pairOf ? deps.pairOf() : null, s = deps.symbol(); return p || { base: s.slice(0, 3), quote: s.slice(3), unit: null }; };
  const cap = (/** @type {string} */ t) => t.charAt(0).toUpperCase() + t.slice(1);
  const unit = () => (india() ? "" : forex() ? ` ${fx().quote}` : delta() ? "" : " USDT");   // Delta prices already carry their "$"
  const signedMoney = (/** @type {number} */ v) => `${v >= 0 ? "+" : "−"}${fmt(Math.abs(v))}${unit()}`;
  const shorting = () => st.side === "SHORT";
  const withLevels = () => st.side === "BUY" || shorting();

  function seg(host, options, current, pick) {
    host.replaceChildren(...Object.entries(options).map(([k, label]) => h("button", { type: "button", "aria-pressed": String(k === current), text: label, onclick: () => pick(k) })));
  }

  function show(text, bad) { msg.textContent = text; msg.className = "cd-paper-msg " + (bad ? "error" : "ok"); msg.hidden = !text; }

  // -- the ticket ----------------------------------------------------------------------------------------------
  function render() {
    const v = venue(), canTrade = (v === "india" && !(isIndex() && st.indexError)) || !!paperPath(v);
    off.hidden = canTrade; form.hidden = !canTrade; summary.hidden = !canTrade;
    off.textContent = canTrade ? "" : isIndex() ? st.indexError : venue() === "delta" ? "Buying and selling Delta contracts from the chart is coming in the next update. For now, Delta trades run through Algos → Crypto (Delta)." : "Imported prices are not live, so there is nothing to trade. Open NSE / BSE, Crypto or Currencies to trade from the chart.";
    const fut = isIndex() ? st.future : null;
    futureNote.hidden = !fut || !canTrade;
    futureNote.textContent = fut ? `An index cannot be bought itself: this chart trades ${fut.tradingsymbol} (${fut.lot_size} a lot, expires ${fut.expiry}), overnight (NRML). `
      + `Lines are drawn on the index and moved onto the future by the basis${fut.basis != null ? ` (now ${fut.basis >= 0 ? "+" : ""}${fut.basis.toFixed(2)})` : ""}. Zerodha holds its stoploss and target as GTTs.` : "";
    const live = (india() || delta()) && deps.mode() === "live";
    modePill.textContent = !canTrade ? "" : india() || delta() ? (live ? `LIVE · real money${delta() ? " on Delta" : ""}` : "Paper · practice money")
      : `Paper · practice money (${forex() ? (fx().unit ? "gold is" : "currencies are") : "crypto is"} paper only)`;
    modePill.className = "pill " + (live ? "bad" : "");
    help.textContent = "Drag the Stoploss, Target or Limit price line on the chart to set it. Drag a placed order's line to move its stoploss or target; you are asked to confirm first. "
      + (isIndex() ? "Lines here are index levels; the order, its GTTs and its profit and loss are on the future."
        : india() ? "Short sell of shares is intraday only: it sells first and is bought back the same day."
        : deltaLive() ? "Real Delta orders are market orders. Sell opens a short (or reduces a long); Delta holds the stoploss and target on the mark price. Close in the list below closes the whole position."
        : "Short sell sells first, to buy back later with Buy: it gains when the price falls. A paper short can stay open for days.");
    seg(sideSeg, isIndex() || deltaLive() ? { BUY: "Buy", SHORT: "Sell" } : { BUY: "Buy", SELL: "Sell", SHORT: "Short sell" }, st.side, (k) => {
      const flipped = (k === "SHORT") !== (st.side === "SHORT");
      st.side = k;
      if (k === "SELL" || flipped) { st.stop = st.target = null; stopIn.value = targetIn.value = ""; }
      if (k === "SHORT" && !isIndex()) st.product = "MIS";
      applyRR(); render(); drawLines();
    });
    if (st.type === "TRIGGER" && !india()) st.type = "LIMIT";
    if (deltaLive() && st.side === "SELL") st.side = "SHORT";
    if (deltaLive()) st.type = "MARKET";
    seg(typeSeg, india() ? { MARKET: "Market", LIMIT: "Limit", TRIGGER: "When price reaches" } : deltaLive() ? { MARKET: "Market" } : { MARKET: "Market", LIMIT: "Limit" }, st.type, (k) => {
      st.type = k;
      if (k !== "MARKET" && !priceIn.value && deps.lastPrice()) priceIn.value = String(round(/** @type {number} */ (deps.lastPrice())));
      applyRR(); render(); drawLines();
    });
    seg(productSeg, { MIS: "Intraday", CNC: "Positional" }, st.product, (k) => {
      if (k === "CNC" && shorting()) { show("Shares can be sold short only intraday: Indian exchanges allow no positional (delivery) short.", true); return; }
      st.product = k; render();
    });
    const positional = /** @type {HTMLButtonElement|null} */ (productSeg.querySelector("button:last-child"));
    if (positional) { positional.disabled = shorting(); positional.title = shorting() ? "A short sale of shares is intraday only" : "Delivery (CNC): hold for days"; }
    productSeg.hidden = !india() || isIndex();
    sideSeg.dataset.side = st.side === "BUY" ? "BUY" : "SELL";
    priceLabel.hidden = st.type === "MARKET";
    const buy = st.side === "BUY", short = shorting();
    /** @type {Node} */ (priceLabel.firstChild).textContent = st.type === "TRIGGER" ? `${buy ? "Buy" : "Sell"} when price reaches` : "Limit price";
    /** @type {Node} */ (qtyLabel.firstChild).textContent = isIndex() ? `Lots (${lot()} each)` : "Quantity";
    stopLabel.hidden = targetLabel.hidden = levelsBtn.hidden = rrBox.hidden = !withLevels();
    splitRow.hidden = trailRow.hidden = !india();
    /** @type {Node} */ (riskLabel.firstChild).textContent = `Risk per trade${unit() ? unit() : delta() ? " $" : " ₹"}`;
    for (const el of [splitPctIn, ratio1In, beBox]) el.disabled = !rr.split;
    for (const el of [trailIn, trailBySel]) el.disabled = !rr.trail;
    levelsBtn.textContent = st.stop || st.target ? "Remove lines" : "Add stoploss and target on chart";
    const name = shortName(venue(), deps.symbol());
    submit.textContent = `Review ${deltaLive() ? "LIVE " : ""}${buy ? "buy" : short ? (isIndex() || deltaLive() ? "sale" : "short sale") : "sell"}`;
    submit.className = "primary " + (buy ? "cd-buy" : "cd-sell");
    const cv = delta() && deps.contract ? deps.contract() : null;
    qtyIn.placeholder = india() ? "Shares" : delta() ? `${coin()} amount${cv ? `, ${cv} a contract` : ""}` : forex() ? (fx().unit ? cap(String(fx().unit).replace(/ \(.*$/, "")) : `${fx().base} amount`) : `${name} amount`;
    qtyIn.step = india() ? "1" : "any";
    qtyIn.readOnly = !!(num(riskIn) && withLevels() && st.stop);
    const q = units(), p = entry();
    const parts = [];
    const shown = isIndex() && st.future ? `${num(qtyIn)} lot${num(qtyIn) === 1 ? "" : "s"} (${q}) of ${st.future.tradingsymbol}` : `${q} ${name}`;
    if (q && p) parts.push(`${st.type === "TRIGGER" ? "When the price reaches " + fmt(p) + ": " : ""}${buy ? "Buy" : short ? (isIndex() ? "Sell" : "Short sell") : "Sell"} ${shown}${isIndex() ? "" : ` ≈ ${fmt(q * p)}${unit()}`}`);
    if (q && p && st.stop) parts.push(`Stoploss ${fmt(st.stop)}: ${signedMoney(outcome(q, p, st.stop, short))}`);
    if (q && p && st.target) parts.push(`Target ${fmt(st.target)}: ${signedMoney(outcome(q, p, st.target, short))}`);
    const ratio = p && st.stop && st.target ? ratioOf(p, st.stop, st.target) : null;
    if (ratio) {
      const after = st.sized && st.sized.reward && st.sized.reward.after_charges;
      parts.push(`Reward : risk 1 : ${ratio.toFixed(2)}${after != null ? ` (1 : ${after.toFixed(2)} after charges)` : ""}`);
      if (after != null && after < ratio * 0.85) parts.push(`Charges eat ${Math.round((1 - after / ratio) * 100)}% of the ratio: a wider stoploss and target, or more quantity, suffers less`);
    }
    if (num(riskIn) && withLevels() && st.stop && st.sized && st.sized.quantity === 0) parts.push(`₹${num(riskIn)} risk is less than one ${isIndex() ? "lot" : "share"} at this stoploss`);
    else if (num(riskIn) && withLevels() && st.stop && st.sized && st.sized.loss != null) parts.push(`Loss at stoploss about ${fmt(st.sized.loss)} with charges`);
    if (india() && rr.split && st.target1 && q) parts.push(`Target 1 ${fmt(st.target1)} for ${rr.splitPct}%`);
    if (india() && st.side === "SELL") parts.push("Sell sells shares you hold. To sell first and buy back later today, use Short sell.");
    if (!india() && st.side === "SELL") parts.push("Sell sells what you hold. To sell first and buy back later, use Short sell.");
    if (short) parts.push(india() ? "Intraday only: buy it back before the close (a Buy, intraday, buys it back)." : "Gains when the price falls. Buy buys it back.");
    if (india() && buy && st.product === "MIS" && !isIndex()) parts.push("If you are short this share intraday, Buy buys it back.");
    if (isIndex() && short) parts.push("Sell opens a short future (it gains when the price falls) unless you hold this future; it needs a stoploss.");
    if (!india() && buy) parts.push("If you are short, Buy buys it back first.");
    if (delta() && q && cv && Math.abs(Math.round(q / cv) * cv - q) > cv * 1e-6) parts.push(`Delta trades in contracts of ${cv} ${coin()}: enter a multiple of ${cv}`);
    else if (delta() && q && cv) parts.push(`${Math.round(q / cv)} contract${Math.round(q / cv) === 1 ? "" : "s"}`);
    summary.textContent = parts.join(" · ") + (parts.length && withLevels() && (st.stop || st.target) ? " (profit and loss before charges)" : "");
  }

  /** Work out the stoploss (unless it comes from the chart line), the target from the ratio and Target 1, then
   * ask the desk for the quantity and the ratio after charges. */
  function applyRR() {
    if (!withLevels()) { st.target1 = null; return; }
    const p = entry();
    if (!p) return;
    const short = shorting();
    if (rr.from !== "chart") {
      const s = stopFrom(/** @type {any} */ (rr.from), deps.bars ? deps.bars() : [], p, short,
        { bars: rr.swingBars, length: rr.atrLength, mult: rr.atrMult, pct: rr.stopPct });
      if (s) { st.stop = round(s); stopIn.value = String(st.stop); }
    }
    if (rr.auto && st.stop && rr.ratio > 0 && (short ? st.stop > p : st.stop < p)) {
      st.target = round(targetFor(p, st.stop, rr.ratio)); targetIn.value = String(st.target);
    }
    st.target1 = rr.split && st.stop && rr.ratio1 > 0 && (short ? st.stop > p : st.stop < p) ? round(targetFor(p, st.stop, rr.ratio1)) : null;
    requestSize();
  }

  function requestSize() {
    clearTimeout(st.sizeTimer);
    const p = entry(), seq = ++st.sizeSeq;
    if (!withLevels() || !p || !st.stop) { st.sized = null; return; }
    const risk = num(riskIn);
    if (!india()) {
      const fee = (st.book && st.book.fee_pct) || (forex() ? 0.02 : delta() ? 0.059 : 0.1);
      if (risk) { const q = sizeForRisk(risk, p, st.stop, fee); if (q > 0) qtyIn.value = String(Number(q.toPrecision(6))); }
      st.sized = null; render(); return;
    }
    st.sizeTimer = setTimeout(async () => {
      try {
        const r = await api("/chart-orders/size", { method: "POST", body: { symbol: deps.symbol(), side: shorting() ? "SHORT" : "BUY",
          product: st.product, entry: p, stop: st.stop, target: st.target, risk, quantity: units() } });
        if (seq !== st.sizeSeq) return;
        st.sized = r;
        if (risk && r.quantity) qtyIn.value = String(isIndex() ? r.quantity / (r.lot || 1) : r.quantity);
      } catch (err) { if (seq === st.sizeSeq) st.sized = null; }
      render(); drawLines();
    }, 300);
  }

  function rrChanged() {
    const n = (/** @type {HTMLInputElement} */ el, /** @type {number} */ d) => { const v = Number(el.value); return el.value !== "" && Number.isFinite(v) && v > 0 ? v : d; };
    Object.assign(rr, { from: fromSel.value, ratio: n(ratioIn, rr.ratio), auto: autoBox.checked, risk: riskIn.value,
      split: splitBox.checked, splitPct: Math.min(99, Math.max(1, Math.round(n(splitPctIn, 50)))), ratio1: n(ratio1In, 1),
      breakeven: beBox.checked, trail: trailBox.checked, trailBy: trailBySel.value, trailValue: n(trailIn, 1),
      swingBars: Math.round(n(swingIn, 10)), atrLength: Math.round(n(atrLenIn, 14)), atrMult: n(atrMultIn, 1.5),
      stopPct: n(stopPctIn, 1), buffer: Number.isFinite(Number(bufferIn.value)) && bufferIn.value !== "" ? Math.min(5, Math.max(0, Number(bufferIn.value))) : 0.5 });
    saveRR(rr);
    if (withLevels() && !st.stop && !st.target && rr.from !== "chart") { const p = entry(); if (p) { st.stop = round(defaultLevels(p, shorting()).stop); } }
    applyRR(); render(); drawLines();
  }
  for (const el of [fromSel, ratioIn, autoBox, riskIn, splitBox, splitPctIn, ratio1In, beBox, trailBox, trailIn, trailBySel, swingIn, atrLenIn, atrMultIn, stopPctIn, bufferIn]) {
    el.addEventListener(el.tagName === "SELECT" || /** @type {HTMLInputElement} */ (el).type === "checkbox" ? "change" : "input", rrChanged);
  }

  function toggleLevels() {
    if (st.stop || st.target) { st.stop = st.target = null; stopIn.value = targetIn.value = ""; }
    else {
      const p = entry();
      if (!p) { show("No price yet to place the lines at.", true); return; }
      const d = defaultLevels(p, shorting());
      st.stop = round(d.stop); st.target = round(d.target);
      stopIn.value = String(st.stop); targetIn.value = String(st.target);
      applyRR();
    }
    render(); drawLines();
  }

  for (const el of [qtyIn, priceIn, stopIn, targetIn]) el.addEventListener("input", () => {
    st.stop = num(stopIn); st.target = num(targetIn); st.price = num(priceIn);
    if (el === stopIn && rr.from !== "chart") { rr.from = "chart"; fromSel.value = "chart"; saveRR(rr); }
    if (el === targetIn && rr.auto && st.stop && st.target) { const r = ratioOf(entry() || 0, st.stop, st.target); if (r) { rr.ratio = Math.round(r * 100) / 100; ratioIn.value = String(rr.ratio); saveRR(rr); } }
    if (el !== targetIn) applyRR(); else requestSize();
    render(); drawLines();
  });

  // -- review and place ----------------------------------------------------------------------------------------
  function row(label, value, cls = "") { return [h("dt", { text: label }), h("dd", { class: cls, text: value })]; }

  /** @param {string} title @param {any[]} body @param {{ label: string, cls?: string, phrase?: string, run: () => Promise<void> }|null} action
   * @param {() => void} [onCancel] */
  function ask(title, body, action, onCancel) {
    const send = /** @type {HTMLButtonElement} */ (h("button", { type: "button", class: action ? action.cls || "primary" : "", text: action ? action.label : "" }));
    const typed = /** @type {HTMLInputElement} */ (h("input", { type: "text", autocomplete: "off", spellcheck: "false", "aria-label": "Confirmation phrase" }));
    const out = h("div", { class: "cd-confirm-out" });
    let done = false;
    const close = () => { if (dialog.open) dialog.close(); };
    dialog.onclose = () => { if (!done && onCancel) onCancel(); };
    const cancel = h("button", { type: "button", text: action ? "Cancel" : "Close", onclick: close });
    if (action && action.phrase) {
      send.disabled = true;
      typed.placeholder = action.phrase;
      typed.addEventListener("input", () => { send.disabled = typed.value.trim().toUpperCase().replace(/\s+/g, " ") !== action.phrase; });
    }
    send.addEventListener("click", async () => {
      send.disabled = true; cancel.setAttribute("disabled", "");
      try { await action?.run(); done = true; close(); }
      catch (err) {
        const reasons = /** @type {any} */ (err).payload && /** @type {any} */ (err).payload.errors;
        out.replaceChildren(h("div", { class: "error", text: "Not done: " + (reasons ? reasons.join(" ") : /** @type {Error} */ (err).message) }));
        cancel.removeAttribute("disabled");
      }
    });
    dialog.replaceChildren(h("div", { class: "cd-confirm-body" }, h("h3", { text: title }), ...body,
      action && action.phrase ? h("p", {}, "Type ", h("code", { text: action.phrase }), " to confirm.") : null,
      action && action.phrase ? typed : null, out,
      h("div", { class: "cd-confirm-buttons" }, cancel, action ? send : null)));
    if (typeof dialog.showModal === "function") dialog.showModal(); else dialog.setAttribute("open", "");
    (action && action.phrase ? typed : send).focus();
  }

  function notes(warnings, errors) {
    return [...(warnings || []).map((w) => h("div", { class: "warnbox", text: w })),
      errors && errors.length ? h("div", { class: "error", text: "This cannot be placed:\n• " + errors.join("\n• ") }) : null];
  }

  async function review() {
    const q = units();
    if (!q) { show(isIndex() ? "Enter the number of lots." : "Enter a quantity.", true); return; }
    if (st.type === "LIMIT" && !num(priceIn)) { show("Enter a limit price, or choose Market.", true); return; }
    if (st.type === "TRIGGER" && !num(priceIn)) { show("Enter the price to wait for.", true); return; }
    show("", false);
    if (india()) await reviewIndia(q); else if (deltaLive()) await reviewDeltaLive(q); else reviewPaper(q);
  }

  async function reviewIndia(q) {
    const short = shorting();
    const trigger = st.type === "TRIGGER" ? num(priceIn) : null;
    const levels = withLevels();
    const body = { mode: deps.mode(), symbol: deps.symbol(), side: short ? "SELL" : st.side, short, quantity: q,
      product: isIndex() ? "NRML" : short ? "MIS" : st.product, order_type: trigger ? "LIMIT" : st.type,
      price: st.type === "LIMIT" ? num(priceIn) : 0, trigger,
      stop: levels ? st.stop : null, target: levels ? st.target : null,
      split: levels && rr.split && st.target1 ? { pct: rr.splitPct, target: st.target1 } : null,
      breakeven: levels && rr.split && rr.breakeven, trail: levels && rr.trail ? { by: rr.trailBy, value: rr.trailValue } : null,
      stop_buffer_pct: rr.buffer };
    let r;
    submit.disabled = true;
    try { r = await api("/chart-orders/preview", { method: "POST", body }); }
    catch (err) { const reasons = err.payload && err.payload.errors; show(reasons ? reasons.join(" ") : err.message, true); submit.disabled = false; return; }
    submit.disabled = false;
    const o = r.order, live = r.mode === "live", pct = (v) => `${v}%`;
    const what = KIND_TITLE[r.kind] || (o.side === "BUY" ? "Buy" : "Sell");
    const lines = [h("dl", { class: "kv" },
      row("Order", `${what} ${o.quantity} ${o.tradingsymbol} (${o.exchange})${r.kind === "cover" ? ": buys back your intraday short" : ""}`),
      r.future ? row("Trades", `${r.future.tradingsymbol}, expires ${r.future.expiry}: chart levels moved by the basis ${r.future.basis >= 0 ? "+" : ""}${r.future.basis}. Prices below are on the future.`) : null,
      r.trigger ? row("Waits for", `${fmt(r.trigger)}, then a limit ${o.side === "BUY" ? "buy" : "sale"} at ${fmt(o.price)} (${r.entry_kind === "gtt" ? "a GTT at Zerodha" : "watched by the desk"})`)
        : row("Price", o.order_type === "MARKET" ? "Market (fills at the price available)" : `Limit ${fmt(o.price)}`),
      row("Product", o.product === "MIS" ? "Intraday (MIS)" : o.product === "NRML" ? "Overnight future (NRML)" : "Positional, delivery (CNC)"),
      row("Last price", r.last_price ? `${fmt(r.last_price)} (${r.last_price_source})` : r.last_price_source),
      row("Order value", fmt(r.value)),
      r.margin ? row("Margin needed", `${fmt(r.margin.amount)}${r.margin.source === "Zerodha" ? " (Zerodha)" : " (estimate)"}`) : null,
      r.charges ? row("Charges (about)", fmt(r.charges.total)) : null,
      r.stop ? row("Stoploss", `${fmt(r.stop)}${r.risk ? `: lose about ${fmt(r.risk.loss)}, ${pct(r.risk.of_capital_pct)} of capital${r.risk.limit_pct ? ` (limit ${pct(r.risk.limit_pct)})` : ""}` : ""}`, "down") : null,
      r.parts ? row("Target 1", `${fmt(r.parts[0].target)} for ${r.parts[0].quantity}${r.parts[0].plan ? ` (1 : ${r.parts[0].plan.ratio}, ${r.parts[0].plan.after_charges} after charges)` : ""}${r.breakeven ? "; then the rest's stoploss moves to the entry" : ""}`, "up") : null,
      r.target ? row(r.parts ? "Final target" : "Target", `${fmt(r.target)}${r.parts ? ` for ${r.parts[1].quantity}` : ""}${r.reward != null ? `: gain about ${fmt(r.reward)} after charges${r.parts ? " if all of it got there" : ""}` : ""}`, "up") : null,
      r.plan ? row("Reward : risk", `1 : ${r.plan.ratio} before charges, 1 : ${r.plan.after_charges} after`) : null,
      r.trail ? row("Trailing stoploss", `Stays ${r.trail.by === "pct" ? r.trail.value + "%" : fmt(r.trail.value)} behind the best price`) : null),
    r.protection ? h("p", { class: "hint", text: r.protection }) : null,
    r.margin && r.margin.note ? h("p", { class: "hint", text: r.margin.note }) : null,
    ...notes(r.warnings, r.ok ? [] : r.errors)];
    ask(`${live ? "LIVE order (real money)" : "Paper order"}: ${what} ${o.quantity} ${o.tradingsymbol}`, lines,
      r.ok ? { label: live ? "Place LIVE order" : "Place paper order", cls: live ? "danger" : "primary", phrase: live ? r.phrase : undefined,
        run: async () => {
          const placed = await api("/chart-orders/place", { method: "POST", body: { token: r.token, phrase: r.phrase } });
          const p = placed.placed;
          if (!p) {
            const c = placed.chart_order;
            show(`${(c.log || []).slice(-1)[0] || "Waiting for the price."} ${placed.chart_orders && placed.chart_orders.length > 1 ? "Two parts: Target 1 and the final target." : ""}`, false);
            clearDraft(); refresh(); return;
          }
          show(live ? `Sent to Kite: order ${p.order_id || "(no id)"}. Sent is not filled; ${placed.chart_order ? "the stoploss and target follow the fill." : "check Today's orders."}`
            : `Paper ${what.toLowerCase()} filled at ${fmt(p.fill_price)}.${placed.chart_order ? " " + (placed.chart_order.state === "protected" ? (placed.chart_order.protection && placed.chart_order.protection.kind === "watch" ? "The desk watches the stoploss and target." : "Stoploss and target are placed.") : (placed.chart_order.log || []).slice(-1)[0] || "") : ""}`,
          !!(placed.chart_order && placed.chart_order.state === "unprotected"));
          clearDraft(); refresh();
        } } : null);
  }

  /** A crypto or currency paper order: reviewed here, booked by the paper book on the server. */
  function reviewPaper(q) {
    const p = /** @type {number} */ (entry()), book = st.book && st.book.account === (forex() || delta() ? "INR" : "USDT") ? st.book : null;
    const fee = (p * q) * ((book && book.fee_pct) || (forex() ? 0.02 : delta() ? 0.059 : 0.1)) / 100, short = shorting();
    const name = shortName(venue(), deps.symbol()), what = short ? "Short sell" : st.side === "BUY" ? "Buy" : "Sell";
    const margin = forex() ? (book ? book.margin_pct : 5) : delta() ? (book ? book.margin_pct : 10) : 100, levels = st.side === "BUY" || short;
    const lines = [h("dl", { class: "kv" },
      row("Order", `${what} ${q} ${name}`),
      row("Price", st.type === "MARKET" ? `Market, about ${fmt(p)}${unit()}` : `Limit ${fmt(p)}${unit()}`),
      row("Order value", `${fmt(q * p)}${unit()}`), row("Fee (about)", `${fmt(fee)}${unit()}`),
      (forex() || delta()) && st.side !== "SELL" ? row("Margin held", `${margin}% of the value, in rupees at ${delta() ? "the rupee rate in Settings" : "the live rate"}`) : null,
      levels && st.stop ? row("Stoploss", `${fmt(st.stop)}: ${signedMoney(outcome(q, p, st.stop, short))}`, "down") : null,
      levels && st.target ? row("Target", `${fmt(st.target)}: ${signedMoney(outcome(q, p, st.target, short))}`, "up") : null),
    short ? h("p", { class: "hint", text: `A short sale gains when the price falls and loses when it rises. Buy buys it back. ${forex() || delta() ? "If the loss reaches the margin held, the position is closed (a margin call)." : "The sale's value is set aside from your cash; if the price doubles the short is bought back (a margin call)."}` }) : null,
    levels && (st.stop || st.target) ? h("p", { class: "hint", text: `Once the order fills, the stoploss ${short ? "buys back at the last price when the price rises to it and the target buys back when the price falls to it" : "sells at the last price when the price falls to it and the target sells when the price reaches it"}. Whichever goes first cancels the other. Checked every few seconds on the server.` }) : null];
    ask(`Paper order: ${what} ${q} ${name}`, lines, { label: "Place paper order", run: async () => {
      const body = { symbol: deps.symbol(), side: short ? "SELL" : st.side, short, type: st.type, quantity: q, price: st.type === "LIMIT" ? p : undefined,
        stop: levels ? st.stop : undefined, target: levels ? st.target : undefined };
      const r = await api(`${path()}/order`, { method: "POST", body });
      const done = r.filled ? (r.trades || [r.trade]).map((t) => `${PAST[t.action] || (t.side === "BUY" ? "Bought" : "Sold")} ${t.quantity} ${name}`).join(", then ") : "";
      show(r.filled ? `${done} at ${fmt(r.trade.price)}${unit()}.${r.bracket ? " Stoploss and target are set." : ""}`
        : `Limit order placed at ${fmt(r.order.price)}${unit()}. It fills when the price gets there${r.order.stop || r.order.target ? ", then its stoploss and target start" : ""}.`, false);
      clearDraft(); bookChanged(r.book); deps.onBook(r.book);
    } });
  }

  /** A real Delta order: the desk checks it and shows contracts, value and fee; the typed phrase sends it. */
  async function reviewDeltaLive(q) {
    const side = shorting() ? "sell" : "buy";
    const body = { symbol: deps.symbol(), side, quantity: q, stop: st.stop, target: st.target };
    let r;
    submit.disabled = true;
    try { r = await api("/delta/order/preview", { method: "POST", body }); }
    catch (err) { show(/** @type {Error} */ (err).message, true); submit.disabled = false; return; }
    submit.disabled = false;
    const rupees = (/** @type {number} */ v) => `₹${v.toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
    const lines = [h("dl", { class: "kv" },
      row("Order", `${side === "buy" ? "Buy" : "Sell"} ${r.contracts} contract${r.contracts === 1 ? "" : "s"} of ${r.symbol} (${r.quantity} ${coin()}) at market`),
      row("Price now", `${fmt(r.price)} (mark)`), row("Order value", `${fmt(r.value_usd)} ≈ ${rupees(r.value_inr)}`),
      row("Fee with GST (about)", rupees(r.fee_inr)),
      r.stop ? row("Stoploss", `${fmt(r.stop)}: ${signedMoney(outcome(q, r.price, r.stop, side === "sell"))}`, "down") : null,
      r.target ? row("Target", `${fmt(r.target)}: ${signedMoney(outcome(q, r.price, r.target, side === "sell"))}`, "up") : null),
    h("p", { class: "warnbox", text: "This is a REAL order on your Delta Exchange account. It fills at market at once. Margin comes from your Delta wallet at the leverage set on Delta." }),
    r.stop || r.target ? h("p", { class: "hint", text: "Delta holds the stoploss and target for the whole position and triggers them on the mark price." }) : null];
    ask(`LIVE Delta order: ${side === "buy" ? "Buy" : "Sell"} ${r.contracts} ${r.symbol}`, lines, { label: "Send to Delta", cls: "danger", phrase: r.phrase, run: async () => {
      const out = await api("/delta/order", { method: "POST", body: { ...body, confirm: r.phrase } });
      const avg = out.order && out.order.average_price;
      show(`Delta took the order: ${side === "buy" ? "bought" : "sold"} ${out.contracts} ${out.symbol}${avg ? ` at ${fmt(avg)}` : ""}.${out.bracket ? " Stoploss and target are on Delta." : ""}${out.warning ? " " + out.warning : ""}`, !!out.warning);
      clearDraft(); refresh();
    } });
  }

  function clearDraft() { st.stop = st.target = st.target1 = null; st.sized = null; stopIn.value = targetIn.value = ""; render(); drawLines(); }

  function fillPrice() {
    const p = deps.lastPrice();
    if (st.type === "LIMIT" && !priceIn.value && p) { priceIn.value = String(round(p)); render(); }
  }

  // -- placed orders: the list and its lines ----------------------------------------------------------------------
  /** The open stoploss/target sets for this symbol, the same shape for both venues. */
  function placed() {
    if (india()) {
      return st.items.filter((i) => ["armed", "waiting", "protected", "unprotected"].includes(i.state)).map((i) => {
        const b = i.chart && i.basis != null ? i.basis : 0, off = (/** @type {number|null} */ v) => (v ? round(v - b) : v);
        const waits = i.state === "armed" && i.entry ? i.entry : null;
        const what = i.side === "short" ? (/FUT$/.test(i.tradingsymbol) ? "sale" : "short sale") : "buy";
        return {
          id: i.id, quantity: i.quantity, entry: off(i.entry_price), stop: off(i.stop), target: off(i.target), mode: i.mode, short: i.side === "short",
          trigger: waits ? off(waits.trigger) : null, group: i.group || null, part: i.part || null,
          label: `${i.mode === "live" ? "LIVE" : "Paper"} ${i.product === "MIS" ? "intraday" : i.product === "NRML" ? i.tradingsymbol : "positional"} ${what} of ${i.quantity}${i.part ? ` (part ${i.part} of ${i.parts})` : ""}`,
          state: { armed: waits ? `Waiting for ${fmt(off(waits.trigger) || 0)} (${waits.kind === "gtt" ? "GTT at Zerodha" : "watched by the desk"})` : "Waiting",
            waiting: `Waiting for the ${i.side === "short" ? "sale" : "buy"} to fill`,
            protected: (i.protection && i.protection.kind === "watch" ? "Stoploss and target watched by the desk" : "Stoploss and target placed") + (i.trail ? ", trailing" : ""),
            unprotected: "NOT protected" }[i.state],
          bad: i.state === "unprotected", note: (i.log || []).slice(-1)[0] || "" };
      });
    }
    const sym = deps.symbol();
    if (deltaLive()) {
      return st.live.filter((p) => p.symbol === sym).map((p) => ({
        id: p.symbol, quantity: Math.abs(p.size), entry: p.entry_price, stop: null, target: null, mode: "live", short: p.size < 0, delta: true,
        label: `LIVE Delta ${p.size < 0 ? "short" : "long"} of ${Math.abs(p.size)} contract${Math.abs(p.size) === 1 ? "" : "s"}`,
        state: `entry ${fmt(p.entry_price || 0)}${p.open_inr != null ? `, open P&L ₹${p.open_inr.toLocaleString("en-IN")}` : ""}`, bad: false, note: "" }));
    }
    return ((st.book && st.book.brackets) || []).filter((b) => b.symbol === sym).map((b) => ({
      id: b.id, quantity: b.quantity, entry: b.entry, stop: b.stop, target: b.target, mode: "paper", short: b.side === "short",
      label: `Paper ${b.side === "short" ? "short sale" : "buy"} of ${b.quantity} ${shortName(venue(), sym)}`, state: "Stoploss and target set", bad: false, note: "" }));
  }

  function renderList() {
    const rows = placed();
    const done = india() ? st.items.filter((i) => !["waiting", "protected", "unprotected"].includes(i.state)).slice(0, 3) : [];
    list.replaceChildren(
      ...(rows.length ? [h("div", { class: "lbl", text: deltaLive() ? "Your Delta position (stoploss and target are on Delta)" : "Your stoploss and target orders" })] : []),
      ...rows.map((r) => h("div", { class: "cd-t-row" + (r.bad ? " bad" : "") + (r.trigger ? " armed" : "") },
        h("span", {}, h("strong", { text: r.label }), ` · ${r.stop ? "Stoploss " + fmt(r.stop) : "no stoploss"} · ${r.target ? "Target " + fmt(r.target) : "no target"} · `,
          h("span", { class: r.bad ? "down" : "hint", text: r.state })),
        r.note ? h("span", { class: "hint cd-t-note", text: r.note }) : null,
        h("button", { type: "button", class: "cd-cancel", text: r.delta ? "Close" : "Remove", onclick: () => (r.delta ? closeDelta(r) : removePlaced(r)) }))),
      ...done.map((i) => h("div", { class: "cd-t-row done" }, h("span", { class: "hint", text: `${i.mode === "live" ? "LIVE" : "Paper"} ${i.side === "short" ? "short sale" : "buy"} of ${i.quantity}: ${i.closed || i.state}` }))));
  }

  /** Close the whole Delta position at market and cancel its stoploss and target. */
  function closeDelta(r) {
    const words = `CLOSE ${r.id}`;
    ask(`Close your LIVE Delta ${r.short ? "short" : "long"} in ${r.id}?`, [h("p", { class: "warnbox", text: `Sends a real market order on Delta that ${r.short ? "buys back" : "sells"} all ${r.quantity} contracts, and cancels their stoploss and target.` })],
      { label: "Close on Delta", cls: "danger", phrase: words, run: async () => {
        await api("/delta/close", { method: "POST", body: { symbol: r.id } }); show(`${r.id} closed on Delta.`, false); refresh();
      } });
  }

  function removePlaced(r) {
    if (r.trigger) {
      ask("Cancel the waiting entry?", [h("p", { text: "Nothing has been bought or sold yet. This cancels the entry and its stoploss and target" + (r.mode === "live" ? " (and its GTT at Zerodha, if any)." : ".") })],
        { label: r.mode === "live" ? "Cancel at Kite" : "Cancel", cls: "danger", run: async () => {
          await api(`/chart-orders/${r.id}`, { method: "DELETE" }); show("Waiting entry cancelled.", false); refresh();
        } });
      return;
    }
    ask(`Remove the stoploss and target?`, [h("p", { text: india() && r.state.startsWith("Waiting")
      ? `The ${r.short ? "short sale" : "buy"} has not filled: this cancels that order too.`
      : r.short ? `Your short of ${r.quantity} stays open; nothing will buy it back at the stoploss or target any more.`
        : `The ${r.quantity} you hold stay; nothing will sell them at the stoploss or target any more.` })],
    { label: r.mode === "live" ? "Remove from Kite" : "Remove", cls: "danger", run: async () => {
      if (india()) await api(`/chart-orders/${r.id}`, { method: "DELETE" });
      else { const book = await api(`${path()}/bracket/${r.id}`, { method: "DELETE" }); bookChanged(book); deps.onBook(book); }
      show("Stoploss and target removed.", false); refresh();
    } });
  }

  /** A placed order's line was dragged to a new price: confirm, then change it, or put the line back. */
  function moved(r, key, price) {
    const after = { stop: r.stop, target: r.target, [key]: price };
    const run = async () => {
      const out = await api(`${path()}/bracket/${r.id}`, { method: "PUT", body: after });
      bookChanged(out.book); deps.onBook(out.book);
      show(`${key === "stop" ? "Stoploss" : "Target"} moved to ${fmt(price)}.`, false); refresh();
    };
    const name = key === "stop" ? "stoploss" : key === "trigger" ? "price to wait for" : "target";
    const was = r[key];
    const body = [h("dl", { class: "kv" }, row("From", was ? fmt(was) : "none"), row("To", fmt(price), key === "stop" ? "down" : "up"),
      r.entry ? row("If it hits", signedMoney(outcome(r.quantity, r.entry, price, r.short)) + " before charges", key === "stop" ? "down" : "up") : null),
    r.mode === "live" ? h("p", { class: "warnbox", text: "This changes your LIVE order at Zerodha." }) : null];
    if (india()) {
      // Ask the desk first so a refused change shows its reasons before anything is confirmed.
      api(`/chart-orders/${r.id}/change/preview`, { method: "POST", body: after }).then((p) => {
        ask(`Move the ${name} of ${r.label}?`, [...body, ...notes(p.warnings, p.ok ? [] : p.errors)],
          p.ok ? { label: r.mode === "live" ? "Change LIVE order" : "Change", cls: r.mode === "live" ? "danger" : "primary", run: async () => {
            await api(`/chart-orders/${r.id}/change`, { method: "POST", body: { token: p.token } });
            show(`${key === "stop" ? "Stoploss" : key === "trigger" ? "Waiting price" : "Target"} moved to ${fmt(price)}.`, false); refresh();
          } } : null, () => drawLines());
      }).catch((err) => { show(err.message, true); drawLines(); });
      return;
    }
    ask(`Move the ${name}?`, body, { label: "Change", run }, () => drawLines());
  }

  // -- lines on the chart ------------------------------------------------------------------------------------------
  function css(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }

  function clearLines() {
    const c = deps.chart();
    st.lines.forEach((l) => { try { c && c.price.removePriceLine(l.line); } catch (err) { /* chart redrawn */ } });
    st.lines = [];
  }

  function title(kind, price, quantity, from, tag, short) {
    const base = { stop: "Stoploss", target: "Target", target1: "Target 1", trigger: short ? "Sell at (waiting)" : "Buy at (waiting)",
      price: st.type === "TRIGGER" ? (short ? "Sell when reached" : "Buy when reached") : "Limit price" }[kind] + (tag ? ` ${tag}` : "");
    return kind !== "price" && kind !== "trigger" && quantity && from ? `${base} ${signedMoney(outcome(quantity, from, price, short))}` : base;
  }

  /** Keep every line inside the price scale: the chart's autoscale looks at the candles only, so a stoploss or
   * target beyond the visible range would be drawn off the chart. The levels are not changed while a line is
   * being dragged, so the scale holds still under the pointer. */
  function keepInView(c) {
    if (st.scaled !== c.price) {
      st.scaled = c.price;
      c.price.applyOptions({ autoscaleInfoProvider: (/** @type {() => any} */ original) => {
        const r = original();
        if (!r || !r.priceRange || !st.levels.length) return r;
        const pad = (r.priceRange.maxValue - r.priceRange.minValue) * 0.02;
        return { ...r, priceRange: { minValue: Math.min(r.priceRange.minValue, Math.min(...st.levels) - pad),
          maxValue: Math.max(r.priceRange.maxValue, Math.max(...st.levels) + pad) } };
      } });
    }
  }

  function drawLines() {
    clearLines();
    const c = deps.chart();
    if (!c || !st.visible) { st.levels = []; return; }
    keepInView(c);
    const add = (kind, price, owner, tag, quantity, from, short) => {
      const color = kind === "stop" ? css("--bad") : kind === "target" || kind === "target1" ? css("--good") : css("--accent");
      const line = c.price.createPriceLine({ price, color, lineWidth: 2, lineStyle: owner ? 0 : 2,   // solid for a placed order, dashed while still a plan
        axisLabelVisible: true, title: title(kind, price, quantity, from, tag, short) });
      st.lines.push({ line, kind, owner, price, tag, quantity, from, short });
    };
    const q = units() || 0, e = entry() || 0, draftShort = shorting();
    const part1 = india() && rr.split && st.target1 ? Math.floor(q * rr.splitPct / 100 / lot()) * lot() : 0;
    if (withLevels()) {
      if (st.stop) add("stop", st.stop, null, "", q, e, draftShort);
      if (st.target) add("target", st.target, null, part1 ? "final" : "", part1 ? q - part1 : q, e, draftShort);
      if (part1 && st.target1) add("target1", st.target1, null, "", part1, e, draftShort);
    }
    if (st.type !== "MARKET" && (st.stop || st.target) && num(priceIn)) add("price", /** @type {number} */ (num(priceIn)), null, "", 0, 0, draftShort);
    // The parts of a split trade share their entry and (until one is moved) their stoploss: one line for both.
    const rows = placed(), shared = new Map();
    for (const r of rows) {
      if (!r.group) continue;
      for (const key of ["trigger", "stop"]) {
        const k = `${r.group}|${key}|${r[key]}`;
        shared.set(k, (shared.get(k) || 0) + r.quantity);
      }
    }
    rows.forEach((r) => {
      const tag = (r.part ? `${r.part} ` : "") + (r.short ? "short " : "") + (r.mode === "live" ? "(live)" : "(paper)");
      const once = (/** @type {string} */ key) => !r.group || r.part === Math.min(...rows.filter((x) => x.group === r.group && x[key] === r[key]).map((x) => x.part));
      const qty = (/** @type {string} */ key) => (r.group ? shared.get(`${r.group}|${key}|${r[key]}`) || r.quantity : r.quantity);
      const plain = (r.short ? "short " : "") + (r.mode === "live" ? "(live)" : "(paper)");
      if (r.trigger && once("trigger")) add("trigger", r.trigger, r, plain, qty("trigger"), 0, r.short);
      const from = r.trigger || r.entry;
      if (r.stop && once("stop")) add("stop", r.stop, r, r.group && qty("stop") !== r.quantity ? plain : tag, qty("stop"), from, r.short);
      if (r.target) add("target", r.target, r, tag, r.quantity, from, r.short);
    });
    st.levels = st.lines.map((l) => l.price);
  }

  /** Move a draft line that follows another one (the target with the ratio) while that one is dragged. */
  function moveDraftLine(kind, price) {
    const l = st.lines.find((x) => !x.owner && x.kind === kind);
    if (l && price) { l.price = price; l.line.applyOptions({ price, title: title(kind, price, l.quantity, entry() || 0, l.tag, l.short) }); }
  }

  function hit(y) {
    const c = deps.chart();
    if (!c) return -1;
    return nearest(st.lines.map((l) => ({ y: c.price.priceToCoordinate(l.price) })), y);
  }

  let bound = /** @type {HTMLElement|null} */ (null);
  function bind() {
    const c = deps.chart();
    if (!c || bound === c.box) return;
    bound = c.box;
    const box = c.box;
    const yOf = (/** @type {PointerEvent} */ e) => e.clientY - box.getBoundingClientRect().top;
    box.addEventListener("pointerdown", (e) => {
      if (!st.visible || !st.lines.length) return;
      const i = hit(yOf(e));
      if (i < 0) return;
      const chart = deps.chart();
      if (!chart) return;
      e.stopPropagation(); e.preventDefault();
      st.drag = { i, id: e.pointerId };
      chart.main.applyOptions({ handleScroll: false, handleScale: false });
      try { box.setPointerCapture(e.pointerId); } catch (err) { /* old browsers */ }
    }, true);
    // The chart library listens for mouse and touch events: keep them from panning the chart while a line moves.
    for (const type of ["mousedown", "touchstart"]) box.addEventListener(type, (e) => { if (st.drag) { e.stopPropagation(); if (e.cancelable) e.preventDefault(); } }, { capture: true, passive: false });
    box.addEventListener("pointermove", (e) => {
      const chart = deps.chart();
      if (!chart) return;
      if (!st.drag) { box.style.cursor = st.visible && hit(yOf(e)) >= 0 ? "ns-resize" : ""; return; }
      e.stopPropagation();
      const l = st.lines[st.drag.i];
      const p = chart.price.coordinateToPrice(yOf(e));
      if (!l || p == null || !(p > 0)) return;
      l.price = round(p);
      l.line.applyOptions({ price: l.price, title: title(l.kind, l.price, l.owner ? l.quantity : l.quantity || units() || 0, l.owner ? l.from : entry() || 0, l.tag, l.short) });
      if (!l.owner) {
        const e = entry() || 0;
        if (l.kind === "stop") {
          st.stop = l.price; stopIn.value = String(l.price);
          if (rr.from !== "chart") { rr.from = "chart"; fromSel.value = "chart"; saveRR(rr); }
          if (rr.auto && rr.ratio > 0) { st.target = round(targetFor(e, l.price, rr.ratio)); targetIn.value = String(st.target); }
          if (rr.split && rr.ratio1 > 0) st.target1 = round(targetFor(e, l.price, rr.ratio1));
          moveDraftLine("target", st.target); moveDraftLine("target1", st.target1);
        } else if (l.kind === "target") {
          st.target = l.price; targetIn.value = String(l.price);
          const r = st.stop ? ratioOf(e, st.stop, l.price) : null;
          if (r && rr.auto) { rr.ratio = Math.round(r * 100) / 100; ratioIn.value = String(rr.ratio); }
        } else if (l.kind === "target1") {
          st.target1 = l.price;
          const r = st.stop ? ratioOf(e, st.stop, l.price) : null;
          if (r) { rr.ratio1 = Math.round(r * 100) / 100; ratio1In.value = String(rr.ratio1); }
        } else {
          priceIn.value = String(l.price);
          if (rr.auto && st.stop && rr.ratio > 0) { st.target = round(targetFor(l.price, st.stop, rr.ratio)); targetIn.value = String(st.target); moveDraftLine("target", st.target); }
        }
        render();
      }
    }, true);
    const end = (/** @type {PointerEvent} */ e) => {
      if (!st.drag) return;
      const dragged = st.lines[st.drag.i];
      if (dragged && !dragged.owner) { saveRR(rr); requestSize(); }
      e.stopPropagation();
      const l = st.lines[st.drag.i];
      st.drag = null;
      const chart = deps.chart();
      if (chart) chart.main.applyOptions({ handleScroll: true, handleScale: true });
      if (!l) return;
      if (l.owner) {
        const was = l.owner[l.kind];
        if (was != null && Math.abs(was - l.price) < 1e-12) return;
        moved(l.owner, l.kind, l.price);
      } else drawLines();
    };
    box.addEventListener("pointerup", end, true);
    box.addEventListener("pointercancel", (e) => { if (st.drag) { st.drag = null; const chart = deps.chart(); if (chart) chart.main.applyOptions({ handleScroll: true, handleScale: true }); drawLines(); } e.stopPropagation(); }, true);
  }

  // -- data ---------------------------------------------------------------------------------------------------
  async function refresh() {
    if (india()) {
      const wasError = st.indexError, hadFuture = !!st.future;
      try {
        const r = await api("/chart-orders?" + new URLSearchParams({ symbol: deps.symbol() }));
        st.items = r.items; st.future = r.future || null; st.indexError = r.index_error || "";
      } catch (err) {
        st.items = [];
        if (deps.symbol().toUpperCase().startsWith("IDX:")) { st.future = null; st.indexError = /** @type {Error} */ (err).message; }
      }
      if (wasError !== st.indexError || hadFuture !== !!st.future) { if (st.future && st.side === "SELL") st.side = "SHORT"; render(); drawLines(); }
    }
    if (deltaLive()) {
      try { const r = await api("/delta/positions"); st.live = r.positions || []; if (r.error) show(r.error, true); }
      catch (err) { st.live = []; }
    }
    renderList(); if (!st.drag && !dialog.open) drawLines();
  }

  function bookChanged(book) { st.book = book; if (!india()) { renderList(); if (!st.drag && !dialog.open) drawLines(); } }

  render();
  return {
    show() {
      st.visible = true; root.hidden = false; render(); refresh();
      if (!st.timer) st.timer = setInterval(() => { if (india() || deltaLive()) refresh(); }, POLL_MS);
    },
    hide() { st.visible = false; root.hidden = true; clearLines(); if (st.timer) { clearInterval(st.timer); st.timer = null; } },
    symbolChanged() {
      st.items = []; st.future = null; st.indexError = ""; st.sized = null; priceIn.value = ""; qtyIn.value = "";
      if (isIndex() && st.side === "SELL") st.side = "SHORT";
      clearDraft(); show("", false); fillPrice(); refresh();
    },
    /** The chart was drawn again (new symbol, candle size, theme): its lines went with the old series. */
    chartDrawn() { st.lines = []; bind(); fillPrice(); drawLines(); },
    priceChanged() { if (st.type === "MARKET") { if (rr.auto && st.stop && !st.drag) { applyRR(); drawLines(); } render(); } },
    modeChanged() { render(); refresh(); },
    /** Whether a press at this height on the price chart is on one of the order lines (they take the press). @param {number} y */
    claims(y) { return st.visible && st.lines.length > 0 && hit(y) >= 0; },
    /** Fill the ticket from a Long or Short position drawing: entry as the limit price, its stoploss, target and
     * quantity. A Short drawing becomes a short sale (intraday for NSE/BSE shares).
     * @param {{ side: string, entry: number, stoploss: number, target: number, quantity: number }} plan */
    fill(plan) {
      st.side = plan.side === "BUY" ? "BUY" : "SHORT"; st.type = "LIMIT";
      if (st.side === "SHORT") st.product = "MIS";
      priceIn.value = String(round(plan.entry));
      qtyIn.value = String(isIndex() ? 1 : india() ? Math.max(1, Math.floor(plan.quantity)) : plan.quantity);
      st.stop = round(plan.stoploss); st.target = round(plan.target);
      stopIn.value = String(st.stop); targetIn.value = String(st.target);
      rr.from = "chart"; fromSel.value = "chart";
      const r = ratioOf(plan.entry, plan.stoploss, plan.target);
      if (r) { rr.ratio = Math.round(r * 100) / 100; ratioIn.value = String(rr.ratio); }
      requestSize();
      show(`Filled from the position drawing. Check it, then press Review ${st.side === "BUY" ? "buy" : "short sale"}.`, false);
      render(); drawLines(); root.scrollIntoView({ block: "nearest", behavior: "smooth" });
    },
    bookChanged,
  };
}
