// @ts-check
// The chart's Structure overlay: each break of structure and change of character drawn as a line from the swing
// it broke to the candle that closed through it, the swings themselves if wanted, the two prices the next break
// needs, and (for NSE/BSE) the same reading on 15 minutes, 1 hour, daily and weekly candles from the desk.
//
// Only closed candles count: on a live chart in market hours the forming candle is left out, as in the
// scanner and the Telegram alerts. The sums are in structure.js.

import { DEFAULTS, KIND_WORDS, LIMITS, analyse, cleanParams } from "./structure.js";

/** @typedef {import("./indicators.js").Bar} Bar */
/** @typedef {{ on: boolean, swings: boolean, width: number, atrMult: number, atrPeriod: number, confirm: "close"|"wick" }} Settings */

export const DEFAULT_SETTINGS = /** @type {Settings} */ ({ on: false, swings: false, ...DEFAULTS });
const SWING_WORDS = { HH: "Higher high", LH: "Lower high", HL: "Higher low", LL: "Lower low" };
const SHORT = { bos: "Break", choch: "Turn" };

/** Settings as saved: known values only. @param {any} raw @returns {Settings} */
export function cleanSettings(raw) {
  const r = raw && typeof raw === "object" ? raw : {};
  return { on: r.on === true, swings: r.swings === true, ...cleanParams(r) };
}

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
const css = (/** @type {string} */ name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

/** The newest candle that has closed: on a live chart during market hours the last one is still forming.
 * @param {number} n @param {{ replaying: boolean, live: boolean }} s */
export function closedCount(n, s) { return s.replaying || !s.live ? n : Math.max(0, n - 1); }

/** Where the chart stands, in words. @param {ReturnType<typeof analyse>} r @param {Bar[]} bars
 * @param {(v: number) => string} fmt @param {(t: number) => string} when */
export function describeState(r, bars, fmt, when) {
  const n = r.trend.length, trend = n ? r.trend[n - 1] : null;
  const setter = trend ? [...r.events].reverse().find((e) => e.dir === trend) : null;
  const lines = [];
  if (!trend) lines.push("No trend yet: no swing has been broken on these candles.");
  else {
    const e = /** @type {any} */ (setter);
    lines.push(`${trend === "up" ? "Uptrend" : "Downtrend"} since ${when(bars[e.at].time)}: ${e.first ? "first break" : KIND_WORDS[/** @type {"bos"|"choch"} */ (e.kind)].toLowerCase()} ${e.dir} through ${fmt(e.level)}.`);
  }
  const next = [];
  if (r.levels.up) next.push(`a close above ${fmt(r.levels.up.price)} is a ${trend === "down" ? "change of character up" : "break of structure up"}`);
  if (r.levels.down) next.push(`a close below ${fmt(r.levels.down.price)} is a ${trend === "up" ? "change of character down" : "break of structure down"}`);
  if (next.length) lines.push(`Next: ${next.join("; ")}.`);
  else if (trend) lines.push(`Next: waiting for a new swing ${trend === "up" ? "high" : "low"} to form.`);
  return lines;
}

/**
 * @param {HTMLElement|null} root the panel (none on a small chart of several)
 * @param {{ api: (path: string, opts?: any) => Promise<any>, bars: () => Bar[], venue: () => string, symbol: () => string, tf: () => string,
 *   replaying: () => boolean, live: () => boolean, chart: () => ({ main: any, price: any }|null), settings: () => Settings,
 *   save: (s: Settings) => void, format: (v: number) => string, when: (t: number) => string, blind: () => boolean, heikinAshi: () => boolean }} deps
 */
export function mountStructure(root, deps) {
  const st = { result: /** @type {any} */ (null), closed: -1, lastTime: 0, key: "", lines: /** @type {any[]} */ ([]),
    layer: /** @type {StructureLayer|null} */ (null), others: /** @type {any} */ (null), othersMsg: "", othersFor: "" };
  const S = () => deps.settings();
  /** @param {Partial<Settings>} change */
  const set = (change) => { deps.save({ ...S(), ...change }); };

  function compute(force = false) {
    const bars = deps.bars(), s = S();
    if (!s.on || !bars.length) { st.result = null; st.closed = -1; return true; }
    const closed = closedCount(bars.length, { replaying: deps.replaying(), live: deps.live() });
    const lastTime = closed ? bars[closed - 1].time : 0;
    const key = JSON.stringify([s.width, s.atrMult, s.atrPeriod, s.confirm]);
    if (!force && closed === st.closed && lastTime === st.lastTime && key === st.key) return false;
    st.closed = closed; st.lastTime = lastTime; st.key = key;
    st.result = analyse(bars.slice(0, closed), s);
    return true;
  }

  function paint() {
    const c = deps.chart(), s = S();
    if (!c) return;
    const colors = { up: css("--good"), down: css("--bad"), muted: css("--text2") };
    if (st.layer) st.layer.set(s.on ? st.result : null, s.swings, colors);
    st.lines.forEach((line) => { try { c.price.removePriceLine(line); } catch (err) { /* chart redrawn */ } });
    st.lines = [];
    const r = st.result;
    if (!s.on || !r) return;
    const n = r.trend.length, trend = n ? r.trend[n - 1] : null;
    /** @type {[any, string, string][]} */ const want = [];
    if (r.levels.up) want.push([r.levels.up.price, colors.up, trend === "down" ? "Turn up" : "Break up"]);
    if (r.levels.down) want.push([r.levels.down.price, colors.down, trend === "up" ? "Turn down" : "Break down"]);
    st.lines = want.map(([price, color, title]) => c.price.createPriceLine({ price, color, lineWidth: 1, lineStyle: 1, axisLabelVisible: true, title }));
  }

  // -- the panel ---------------------------------------------------------------------------------------
  async function loadOthers() {
    const s = S(), symbol = deps.symbol();
    st.othersFor = symbol; st.others = null; st.othersMsg = "Reading 15 minutes, 1 hour, daily and weekly candles…"; render();
    try {
      const q = new URLSearchParams({ symbol, width: String(s.width), atr_mult: String(s.atrMult), atr_period: String(s.atrPeriod), confirm: s.confirm });
      const r = await deps.api("/structure/symbol?" + q);
      if (st.othersFor !== symbol) return;
      st.others = r; st.othersMsg = "";
    } catch (err) { st.othersMsg = `Not read: ${err.message}`; }
    render();
  }

  function othersPart() {
    if (deps.venue() !== "india" || deps.replaying() || deps.blind()) return null;
    const r = st.others && st.othersFor === deps.symbol() ? st.others : null;
    return h("div", { class: "cd-st-block" },
      h("div", { class: "cd-pat-row" }, h("button", { type: "button", class: "cd-btn", text: r ? "Read again" : "All timeframes", onclick: () => loadOthers() }),
        h("span", { class: "hint", text: st.othersMsg || (r ? r.summary : "This symbol on 15 minutes, 1 hour, daily and weekly candles, side by side.") })),
      r ? h("div", { class: "cd-table-wrap" }, h("table", { class: "cd-table" },
        h("thead", {}, h("tr", {}, h("th", { text: "Candles" }), h("th", { text: "Trend" }), h("th", { text: "Last break" }), h("th", { text: "Next break up" }),
          h("th", { text: "Next break down" }), h("th", { text: "Prices from" }))),
        h("tbody", {}, r.rows.map((/** @type {any} */ x) => x.error
          ? h("tr", {}, h("td", { text: x.label }), h("td", { colspan: "5", class: "hint", text: x.error }))
          : h("tr", {}, h("td", { text: x.label }), h("td", { class: x.trend === "up" ? "up" : x.trend === "down" ? "down" : "", text: x.trend === "up" ? "Up" : x.trend === "down" ? "Down" : "Not set" }),
            h("td", { text: x.last ? `${x.last.text}, ${x.last.time}` : "–" }),
            h("td", { class: "num", text: x.next_up ? `${deps.format(x.next_up.price)} (${x.next_up.kind === "choch" ? "turn" : "break"})` : "–" }),
            h("td", { class: "num", text: x.next_down ? `${deps.format(x.next_down.price)} (${x.next_down.kind === "choch" ? "turn" : "break"})` : "–" }),
            h("td", { class: "hint", text: x.source }))))) ) : null);
  }

  function controls() {
    const s = S();
    const num = (/** @type {string} */ label, /** @type {number} */ value, /** @type {[number, number]} */ [min, max], /** @type {number} */ step, /** @type {(v: number) => void} */ pick) =>
      h("label", {}, label, h("input", { type: "number", inputmode: "decimal", value: String(value), min: String(min), max: String(max), step: String(step),
        onchange: (/** @type {Event} */ e) => { const el = /** @type {HTMLInputElement} */ (e.target), v = Number(el.value); if (!(v >= min && v <= max)) { el.value = String(value); return; } pick(v); } }));
    return h("div", { class: "cd-pat-controls" },
      h("label", { class: "check" }, h("input", { type: "checkbox", checked: s.swings, onchange: (/** @type {Event} */ e) => set({ swings: /** @type {HTMLInputElement} */ (e.target).checked }) }), "Show swing highs and lows"),
      h("details", { class: "cd-pat-adv" }, h("summary", { text: "Advanced" }),
        h("div", { class: "cd-pat-controls" },
          num("Candles each side of a swing", s.width, /** @type {[number, number]} */ (LIMITS.width), 1, (v) => set({ width: Math.round(v) })),
          num("Smallest swing (× ATR)", s.atrMult, /** @type {[number, number]} */ (LIMITS.atrMult), 0.1, (v) => set({ atrMult: v })),
          num("ATR candles", s.atrPeriod, /** @type {[number, number]} */ (LIMITS.atrPeriod), 1, (v) => set({ atrPeriod: Math.round(v) })),
          h("label", {}, "A break counts on the", h("select", { onchange: (/** @type {Event} */ e) => set({ confirm: /** @type {any} */ (/** @type {HTMLSelectElement} */ (e.target).value) }) },
            h("option", { value: "close", text: "candle's close", selected: s.confirm === "close" }), h("option", { value: "wick", text: "candle's high or low", selected: s.confirm === "wick" }))),
          h("button", { type: "button", class: "cd-btn", text: "Defaults", onclick: () => set({ ...DEFAULTS }) }),
          h("p", { class: "hint", text: "A swing high is a candle whose high is above the highs of the set number of candles before it and not below those after it; it is known only once those later candles have closed. A swing counts only if the move to it from the last swing the other way is at least the set times the average true range (0 counts every swing). The same rules run the scanner, the Telegram alerts and the study on Market tools." }))));
  }

  function render() {
    if (!root) return;
    const s = S();
    root.hidden = !s.on;
    if (!s.on) { root.replaceChildren(); return; }
    const r = st.result, bars = deps.bars();
    root.replaceChildren(.../** @type {HTMLElement[]} */ ([
      h("div", { class: "cd-pat-head" }, h("h3", { text: "Market structure" }),
        h("span", { class: "hint", text: "Turn = change of character: the close went through the last swing against the trend, so the trend flipped. Break = break of structure: the close went past the end of the trend's last leg, so the trend went on." })),
      r ? h("div", { class: "cd-st-state" }, describeState(r, bars, deps.format, deps.when).map((line) => h("p", { text: line }))) : h("p", { class: "hint", text: "No candles yet." }),
      deps.heikinAshi() ? h("p", { class: "hint", text: "Worked out on the real candles, not the Heikin Ashi ones drawn." }) : null,
      controls(),
      othersPart()].filter(Boolean)));
  }

  return {
    chartDrawn() {
      const c = deps.chart();
      if (!c) return;
      st.layer = new StructureLayer();
      c.price.attachPrimitive(st.layer);
      compute(true); paint(); render();
    },
    /** Candles changed: cheap unless a candle closed. @param {boolean} [force] */
    update(force) { if (compute(force)) { paint(); render(); } },
    changed() { compute(true); paint(); render(); },
    /** A new symbol or timeframe. */
    reset() { st.closed = -1; st.others = null; st.othersMsg = ""; },
  };
}

/** Draws each break as a line from the swing it broke to the candle that closed through it, with a short word,
 * and (when asked) the swings, on the price chart through the chart library's plugin interface. */
class StructureLayer {
  constructor() {
    /** @type {any} */ this.result = null; this.swings = false; /** @type {any} */ this.colors = {};
    /** @type {any} */ this.chart = null; /** @type {any} */ this.series = null; /** @type {null|(() => void)} */ this.request = null;
  }
  /** @param {{ chart: any, series: any, requestUpdate: () => void }} p */
  attached({ chart, series, requestUpdate }) { this.chart = chart; this.series = series; this.request = requestUpdate; }
  detached() { this.chart = this.series = this.request = null; }
  updateAllViews() { /* worked out when drawing */ }
  /** @param {any} result @param {boolean} swings @param {any} colors */
  set(result, swings, colors) { this.result = result; this.swings = swings; this.colors = colors; if (this.request) this.request(); }
  paneViews() { return [{ zOrder: () => "top", renderer: () => ({ draw: (/** @type {any} */ t) => this.draw(t) }) }]; }
  /** @param {any} target */
  draw(target) {
    if (!this.chart || !this.series || !this.result) return;
    const ts = this.chart.timeScale(), s = this.series, range = ts.getVisibleLogicalRange();
    if (!range) return;
    const r = this.result, c = this.colors;
    target.useBitmapCoordinateSpace((/** @type {any} */ scope) => {
      const ctx = scope.context, hr = scope.horizontalPixelRatio, vr = scope.verticalPixelRatio;
      ctx.save();
      ctx.font = `${11 * vr}px system-ui, sans-serif`;
      ctx.textAlign = "center";
      /** @type {{ x1: number, x2: number, y1: number, y2: number }[]} */ const boxes = [];
      /** A word where it does not cover one already drawn (break words first, so they always show).
       * @param {string} text @param {number} x @param {number} y bitmap pixels @param {boolean} above @param {boolean} force */
      const word = (text, x, y, above, force) => {
        const w = ctx.measureText(text).width, hgt = 12 * vr;
        const box = { x1: x - w / 2 - 2 * hr, x2: x + w / 2 + 2 * hr, y1: above ? y - hgt : y, y2: above ? y : y + hgt };
        if (!force && boxes.some((b) => box.x1 < b.x2 && b.x1 < box.x2 && box.y1 < b.y2 && b.y1 < box.y2)) return;
        boxes.push(box);
        ctx.textBaseline = above ? "bottom" : "top";
        ctx.fillText(text, x, y);
      };
      for (const e of r.events) {
        if (e.at < range.from - 1 || e.swing > range.to + 1) continue;
        const x1 = ts.logicalToCoordinate(e.swing), x2 = ts.logicalToCoordinate(e.at), y = s.priceToCoordinate(e.level);
        if (x1 == null || x2 == null || y == null) continue;
        const colour = e.dir === "up" ? c.up : c.down;
        ctx.strokeStyle = colour; ctx.fillStyle = colour; ctx.lineWidth = (e.kind === "choch" ? 1.5 : 1) * hr;
        ctx.setLineDash(e.kind === "choch" ? [] : [4 * hr, 3 * hr]);
        ctx.beginPath(); ctx.moveTo(x1 * hr, y * vr); ctx.lineTo(x2 * hr, y * vr); ctx.stroke();
        ctx.setLineDash([]);
        word(SHORT[/** @type {"bos"|"choch"} */ (e.kind)] + (e.dir === "up" ? " ↑" : " ↓"), ((x1 + x2) / 2) * hr, (y + (e.dir === "up" ? -2 : 2)) * vr, e.dir === "up", true);
      }
      if (this.swings) {
        ctx.font = `${10 * vr}px system-ui, sans-serif`;
        ctx.fillStyle = c.muted;
        for (const w of r.swings) {
          if (w.i < range.from - 1 || w.i > range.to + 1 || !w.label) continue;
          const x = ts.logicalToCoordinate(w.i), y = s.priceToCoordinate(w.price);
          if (x == null || y == null) continue;
          word(SWING_WORDS[/** @type {"HH"|"LH"|"HL"|"LL"} */ (w.label)], x * hr, (y + (w.kind === "high" ? -8 : 8)) * vr, w.kind === "high", false);
        }
      }
      ctx.restore();
    });
  }
}
