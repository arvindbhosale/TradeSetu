// @ts-check
// Kite's live prices in the browser. The desk keeps the one WebSocket to Kite (the Kite key never reaches the
// page) and passes the ticks on over /api/live/stream: one JSON line per update, at most ten a second. Every part
// of a page (the index strip, a chart, Pro Scalper) subscribes here and the page keeps ONE stream for all of them.
// When the desk has no stream (Kite's hosted MCP server, or not logged in), the status says so and each screen
// falls back to its own polling.

const meta = typeof document !== "undefined" ? document.querySelector('meta[name="desk-token"]') : null;
const TOKEN = meta ? /** @type {HTMLMetaElement} */ (meta).content : "";

/** @typedef {{ ltp: number, bid?: number, ask?: number, change?: number, change_pct?: number, open?: number,
 *   high?: number, low?: number, close?: number, volume?: number, oi?: number, at: number,
 *   bids?: number[][], asks?: number[][] }} Tick */
/** @typedef {{ state: string, reason?: string, instruments?: number, last_tick_ms?: number|null }} StreamStatus */

/** @type {Map<string, Set<(tick: Tick, key: string) => void>>} */
const subscribers = new Map();
/** @type {Map<string, number>} */
const deepCount = new Map();
/** @type {Map<string, Tick>} */
const last = new Map();
/** @type {Set<(s: StreamStatus) => void>} */
const statusHooks = new Set();
/** @type {StreamStatus} */
let status = { state: "connecting" };
let controller = /** @type {AbortController|null} */ (null);
let wanted = "", restartTimer = /** @type {any} */ (null), retryTimer = /** @type {any} */ (null), backoff = 1000;

function setStatus(/** @type {StreamStatus} */ s) {
  status = s;
  statusHooks.forEach((fn) => { try { fn(s); } catch (err) { console.error(err); } });
}

function keysNow() {
  return [...subscribers.keys()].filter((k) => (subscribers.get(k) || new Set()).size).sort();
}

function scheduleRestart(delay = 120) {
  clearTimeout(restartTimer);
  restartTimer = setTimeout(restart, delay);
}

function restart() {
  const keys = keysNow();
  const deep = [...deepCount.keys()].filter((k) => (deepCount.get(k) || 0) > 0 && keys.includes(k));
  const signature = keys.join("|") + "#" + deep.join("|");
  if (signature === wanted && controller) return;
  wanted = signature;
  if (controller) controller.abort();
  controller = null;
  clearTimeout(retryTimer);
  if (!keys.length) return;
  open(keys, deep);
}

async function open(/** @type {string[]} */ keys, /** @type {string[]} */ deep) {
  const mine = new AbortController();
  controller = mine;
  const query = new URLSearchParams();
  keys.forEach((k) => query.append("i", k));
  deep.forEach((k) => query.append("depth", k));
  let gotLive = false;
  try {
    const response = await fetch("/api/live/stream?" + query, { headers: { "X-Desk-Token": TOKEN }, signal: mine.signal,
      cache: "no-store" });
    if (!response.ok || !response.body) throw new Error(`the desk answered ${response.status}`);
    const reader = response.body.getReader(), decoder = new TextDecoder();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let at;
      while ((at = buffer.indexOf("\n")) >= 0) {
        const line = buffer.slice(0, at); buffer = buffer.slice(at + 1);
        if (!line) continue;
        let msg; try { msg = JSON.parse(line); } catch (err) { continue; }
        if (msg.type === "ticks") {
          for (const [key, tick] of Object.entries(msg.ticks)) {
            const merged = { ...(last.get(key) || {}), ...tick };
            last.set(key, merged);
            (subscribers.get(key) || new Set()).forEach((fn) => { try { fn(merged, key); } catch (err) { console.error(err); } });
          }
          if (status.state !== "live") setStatus({ ...status, state: "live" });
        } else if (msg.type === "status") {
          if (msg.state === "live") { gotLive = true; backoff = 1000; }
          setStatus(msg);
          if (msg.state === "off") {      // no stream on this desk: close, look again in a minute
            mine.abort();
            if (controller === mine) { controller = null; wanted = ""; retryTimer = setTimeout(restart, 60000); }
            return;
          }
        }
      }
    }
    throw new Error("the stream ended");
  } catch (err) {
    if (mine.signal.aborted && controller !== mine) return;          // replaced by a new subscription list
    if (controller === mine) controller = null;
    wanted = "";
    setStatus({ state: "error", reason: `Live prices interrupted (${/** @type {Error} */ (err).message}). Reconnecting…` });
    backoff = gotLive ? 1000 : Math.min(backoff * 2, 15000);
    retryTimer = setTimeout(restart, backoff);
  }
}

/** Follow `keys` (EXCHANGE:SYMBOL as Kite names them). `depth` asks for the five best bids and asks too.
 * @param {string[]} keys @param {(tick: Tick, key: string) => void} fn @param {{ depth?: boolean }} [opts]
 * @returns {() => void} unsubscribe */
export function subscribe(keys, fn, opts = {}) {
  const list = [...new Set(keys.map((k) => String(k).trim().toUpperCase()).filter(Boolean))];
  list.forEach((k) => {
    if (!subscribers.has(k)) subscribers.set(k, new Set());
    /** @type {Set<any>} */ (subscribers.get(k)).add(fn);
    if (opts.depth) deepCount.set(k, (deepCount.get(k) || 0) + 1);
    const known = last.get(k);
    if (known) setTimeout(() => fn(known, k), 0);
  });
  scheduleRestart();
  let done = false;
  return () => {
    if (done) return;
    done = true;
    list.forEach((k) => {
      const set = subscribers.get(k);
      if (set) { set.delete(fn); if (!set.size) subscribers.delete(k); }
      if (opts.depth) deepCount.set(k, Math.max(0, (deepCount.get(k) || 1) - 1));
    });
    scheduleRestart(400);
  };
}

/** @param {(s: StreamStatus) => void} fn @returns {() => void} */
export function onStatus(fn) {
  statusHooks.add(fn);
  setTimeout(() => fn(status), 0);
  return () => statusHooks.delete(fn);
}

/** @param {string} key @returns {Tick|undefined} */
export function latest(key) { return last.get(String(key).toUpperCase()); }

export function currentStatus() { return status; }

if (typeof document !== "undefined") {
  // A hidden tab keeps its stream (Pro Scalper's watchers run at the desk, not here), but a page coming back
  // from sleep reconnects at once.
  document.addEventListener("visibilitychange", () => { if (!document.hidden && !controller) { wanted = ""; scheduleRestart(0); } });
}
