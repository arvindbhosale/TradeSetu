// @ts-check
// Market structure in the browser: swing highs and lows, break of structure and change of character. The same
// rules as desk/structure.py (a test runs both on the same candles and compares them), so the chart, the
// scanner and the Telegram alerts agree.
//
// A swing is known only when the candles after it have closed, and a break is dated on the candle whose close
// went through the level: nothing here looks ahead.

/** @typedef {import("./indicators.js").Bar} Bar */
/** @typedef {{ width: number, atrMult: number, atrPeriod: number, confirm: "close"|"wick" }} Params */
/** @typedef {{ kind: "high"|"low", i: number, at: number, price: number, label: string|null, broken: boolean }} Swing */
/** @typedef {{ at: number, kind: "bos"|"choch", dir: "up"|"down", level: number, swing: number, swingLabel: string|null, first: boolean }} Event */

export const DEFAULTS = /** @type {Params} */ ({ width: 3, atrMult: 1, atrPeriod: 14, confirm: "close" });
export const LIMITS = { width: [1, 10], atrMult: [0, 5], atrPeriod: [2, 100] };
export const KIND_WORDS = { bos: "Break of structure", choch: "Change of character" };

/** Known settings within their limits; anything else takes the default. @param {any} raw @returns {Params} */
export function cleanParams(raw) {
  const r = raw && typeof raw === "object" ? raw : {};
  /** @param {"width"|"atrMult"|"atrPeriod"} k @param {boolean} whole */
  const pick = (k, whole) => {
    const v = Number(r[k]), [lo, hi] = LIMITS[k];
    return Number.isFinite(v) && v >= lo && v <= hi && (!whole || Number.isInteger(v)) ? v : DEFAULTS[k];
  };
  return { width: pick("width", true), atrMult: pick("atrMult", false), atrPeriod: pick("atrPeriod", true),
    confirm: r.confirm === "wick" ? "wick" : "close" };
}

/** Wilder's average true range, as pandas' ewm(alpha=1/p, adjust=False, min_periods=p) gives it.
 * @param {Bar[]} bars @param {number} p @returns {number[]} NaN until it has p candles */
export function atr(bars, p) {
  const out = new Array(bars.length).fill(NaN);
  let y = NaN;
  bars.forEach((b, i) => {
    const tr = i ? Math.max(b.high - b.low, Math.abs(b.high - bars[i - 1].close), Math.abs(b.low - bars[i - 1].close)) : b.high - b.low;
    y = i ? y * (1 - 1 / p) + tr / p : tr;
    if (i >= p - 1) out[i] = y;
  });
  return out;
}

/**
 * Swings, breaks and the trend after every candle.
 * @param {Bar[]} bars @param {Partial<Params>} [params]
 * @returns {{ swings: Swing[], events: Event[], trend: (string|null)[], levels: { up: { price: number, swing: number, label: string|null }|null, down: { price: number, swing: number, label: string|null }|null } }}
 */
export function analyse(bars, params) {
  const p = cleanParams(params), n = bars.length, w = p.width, mult = p.atrMult, wick = p.confirm === "wick";
  const size = atr(bars, p.atrPeriod);
  /** @type {Swing[]} */ const zig = [];
  /** @type {{ high: Swing|null, low: Swing|null }} */ const last = { high: null, low: null };
  /** @type {{ high: Swing|null, low: Swing|null }} */ const leg = { high: null, low: null };
  /** @type {string|null} */ let trend = null;
  /** @type {(string|null)[]} */ const trends = new Array(n).fill(null);
  /** @type {Event[]} */ const events = [];

  const levels = () => {
    const up = trend === "up" ? leg.high : last.high, down = trend === "down" ? leg.low : last.low;
    return { up: up && !up.broken ? up : null, down: down && !down.broken ? down : null };
  };

  /** @param {"high"|"low"} kind @param {number} i @param {number} t */
  function add(kind, i, t) {
    const high = kind === "high", price = high ? bars[i].high : bars[i].low, a = size[i];
    if (Number.isNaN(a)) return;
    const prev = zig.length ? zig[zig.length - 1] : null;
    if (prev) {
      if (prev.kind === kind) {
        if (!(high ? price > prev.price : price < prev.price)) return;
        zig.pop();
      } else {
        const move = high ? price - prev.price : prev.price - price;
        if (move <= 0 || move < mult * a) return;
      }
    }
    /** @type {Swing|null} */ let before = null;
    for (let k = zig.length - 1; k >= 0; k--) if (zig[k].kind === kind) { before = zig[k]; break; }
    const label = before ? (high ? (price > before.price ? "HH" : "LH") : (price > before.price ? "HL" : "LL")) : null;
    /** @type {Swing} */ const entry = { kind, i, at: t, price, label, broken: false };
    zig.push(entry);
    last[kind] = entry;
    if ((high && trend === "up") || (!high && trend === "down")) {
      const mark = leg[kind];
      if (!mark || (high ? price > mark.price : price < mark.price)) leg[kind] = entry;
    }
  }

  for (let t = 0; t < n; t++) {
    const { up, down } = levels(), b = bars[t];
    /** @type {["up"|"down", Swing][]} */ const hits = [];
    if (up && (wick ? b.high : b.close) > up.price) hits.push(["up", up]);
    if (down && (wick ? b.low : b.close) < down.price) hits.push(["down", down]);
    if (hits.length === 2 && b.close >= b.open) hits.reverse();
    for (const [dir, swing] of hits) {
      swing.broken = true;
      events.push({ at: t, kind: trend === null || trend === dir ? "bos" : "choch", dir, level: swing.price, swing: swing.i, swingLabel: swing.label, first: trend === null });
      trend = dir;
      leg.high = null; leg.low = null;
    }
    trends[t] = trend;
    const i = t - w;
    if (i >= w) {
      let isHigh = true, isLow = true;
      for (let k = i - w; k < i; k++) { if (!(bars[i].high > bars[k].high)) isHigh = false; if (!(bars[i].low < bars[k].low)) isLow = false; }
      for (let k = i + 1; k <= t; k++) { if (!(bars[i].high >= bars[k].high)) isHigh = false; if (!(bars[i].low <= bars[k].low)) isLow = false; }
      const order = !zig.length || zig[zig.length - 1].kind === "low" ? ["high", "low"] : ["low", "high"];
      for (const kind of order) if (kind === "high" ? isHigh : isLow) add(/** @type {"high"|"low"} */ (kind), i, t);
    }
  }
  const lv = levels();
  return { swings: zig.map((z) => ({ ...z })), events, trend: trends,
    levels: { up: lv.up ? { price: lv.up.price, swing: lv.up.i, label: lv.up.label } : null,
      down: lv.down ? { price: lv.down.price, swing: lv.down.i, label: lv.down.label } : null } };
}
