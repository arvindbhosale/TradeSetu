// Unit tests for the Charts tab's browser code. Run: node --test "tests/js/*.test.mjs"
import assert from "node:assert/strict";
import { test } from "node:test";

import { bollinger, ema, macd, rsi, sma, smaValues, vwap } from "../../desk/static/chartdesk/indicators.js";
import { mergeBar, mergeTrade, startFeed } from "../../desk/static/chartdesk/feeds.js";

const bar = (time, close, volume = 1) => ({ time, open: close, high: close, low: close, close, volume });
const near = (a, b, eps = 1e-9) => assert.ok(Math.abs(a - b) < eps, `${a} != ${b}`);

test("SMA waits for a full window", () => {
  assert.deepEqual(smaValues([1, 2, 3, 4, 5], 3), [null, null, 2, 3, 4]);
  const out = sma([1, 2, 3, 4].map((c, i) => bar(i, c)), { period: 2 }).line;
  assert.deepEqual(out.map((p) => p.value), [1.5, 2.5, 3.5]);
  assert.equal(out[0].time, 1);
});

test("EMA seeds with the first close and shows from the period-th", () => {
  const bars = [10, 11, 12, 13].map((c, i) => bar(i, c));
  const out = ema(bars, { period: 3 }).line;    // alpha 0.5: 10, 10.5, 11.25, 12.125
  assert.deepEqual(out.map((p) => p.value), [11.25, 12.125]);
});

test("RSI is 100 with no losses and follows Wilder's smoothing", () => {
  const rising = [1, 2, 3, 4, 5, 6].map((c, i) => bar(i, c));
  assert.ok(rsi(rising, { period: 3 }).line.every((p) => p.value === 100));
  const mixed = [10, 11, 10, 12, 11].map((c, i) => bar(i, c));
  // deltas +1 -1 +2 -1; gains 1 0 2 0, losses 0 1 0 1; Wilder alpha 1/2 from the first delta
  // gain: 1, .5, 1.25, .625  loss: 0, .5, .25, .625 -> shown from the 2nd delta (period 2)
  const out = rsi(mixed, { period: 2 }).line.map((p) => p.value);
  near(out[0], 50); near(out[1], 100 - 100 / (1 + 1.25 / 0.25)); near(out[2], 50);
});

test("Bollinger uses the population standard deviation", () => {
  const bars = [1, 2, 3].map((c, i) => bar(i, c));
  const r = bollinger(bars, { period: 3, width: 2 });
  near(r.middle[0].value, 2); near(r.upper[0].value, 2 + 2 * Math.sqrt(2 / 3)); near(r.lower[0].value, 2 - 2 * Math.sqrt(2 / 3));
});

test("MACD line, signal and histogram line up", () => {
  const bars = Array.from({ length: 60 }, (_, i) => bar(i, 100 + Math.sin(i / 5) * 5));
  const r = macd(bars, { fast: 12, slow: 26, signal: 9 });
  assert.equal(r.macd[0].time, 25);
  assert.equal(r.signal[0].time, 33);
  const last = r.histogram[r.histogram.length - 1];
  near(last.value, r.macd[r.macd.length - 1].value - r.signal[r.signal.length - 1].value);
});

test("VWAP restarts when the trading day starts", () => {
  const day = 86400, offset = 19800;      // crypto: the day starts 05:30 on the chart clock
  const bars = [
    { time: offset + day - 60, open: 10, high: 10, low: 10, close: 10, volume: 1 },
    { time: offset + day, open: 20, high: 20, low: 20, close: 20, volume: 1 },
    { time: offset + day + 60, open: 40, high: 40, low: 40, close: 40, volume: 3 },
  ];
  const out = vwap(bars, { sessionOffset: offset }).line.map((p) => p.value);
  assert.deepEqual(out, [10, 20, 35]);
  assert.equal(vwap([bar(0, 5, 0)], {}).line.length, 0, "no volume, no VWAP");
});

test("a trade updates the forming bar or opens the next one", () => {
  const bars = [{ time: 0, open: 10, high: 10, low: 10, close: 10, volume: 1 }];
  assert.equal(mergeTrade(bars, 30, 12, 2, 60, 0), bars[0]);
  assert.deepEqual(bars[0], { time: 0, open: 10, high: 12, low: 10, close: 12, volume: 3 });
  mergeTrade(bars, 61, 9, 1, 60, 0);
  assert.equal(bars.length, 2); assert.equal(bars[1].time, 60); assert.equal(bars[1].open, 9);
  assert.equal(mergeTrade(bars, 10, 50, 1, 60, 0), null, "late trades are ignored");
  assert.equal(mergeTrade(bars, 200, 0, 1, 60, 0), null, "a zero price is never drawn");
  // 4-hour candles anchored at 09:15 (NSE)
  const nse = []; mergeTrade(nse, 33300 + 4 * 3600 + 5, 100, 0, 14400, 33300);
  assert.equal(nse[0].time, 33300 + 4 * 3600);
});

test("a streamed bar replaces the same-time bar and never an older one", () => {
  const bars = [bar(0, 1), bar(60, 2)];
  assert.equal(mergeBar(bars, bar(60, 3)), true); assert.equal(bars[1].close, 3);
  assert.equal(mergeBar(bars, bar(0, 9)), false);
  assert.equal(mergeBar(bars, bar(120, 4)), true); assert.equal(bars.length, 3);
});

test("a stream that cannot connect falls back to polling and reports it", async () => {
  class Dead { constructor() { setTimeout(() => this.onclose && this.onclose(), 0); } close() {} send() {} }
  const statuses = [];
  const stop = startFeed({ live: { kind: "binance", url: "wss://x" }, seconds: 60, anchor: 0 },
    { bars: [], onChange() {}, onBars() {}, onStatus: (s) => statuses.push(s.state), refetch: async () => ({ candles: [] }), quote: async () => ({}), WebSocketImpl: Dead });
  await new Promise((r) => setTimeout(r, 10));
  stop();
  assert.deepEqual(statuses, ["connecting", "poll"]);
});

test("binance kline messages update the chart", async () => {
  let sock;
  class Fake { constructor() { sock = this; setTimeout(() => this.onopen(), 0); } close() {} send() {} }
  const bars = [bar(19800, 1)], changes = [];
  const stop = startFeed({ live: { kind: "binance", url: "wss://x" }, seconds: 60, anchor: 0 },
    { bars, onChange: (b) => changes.push(b), onBars() {}, onStatus() {}, refetch: async () => ({ candles: [] }), quote: async () => ({}), WebSocketImpl: Fake });
  await new Promise((r) => setTimeout(r, 5));
  sock.onmessage({ data: JSON.stringify({ k: { t: 60000, o: "1", h: "3", l: "1", c: "2", v: "5" } }) });
  sock.onmessage({ data: JSON.stringify({ k: { t: 60000, o: "0", h: "3", l: "1", c: "2", v: "5" } }) });   // bad open: dropped
  stop();
  assert.equal(bars.length, 2); assert.equal(bars[1].time, 60 + 19800); assert.equal(changes.length, 1);
});

import { fibLevels, logicalOf, timeOf } from "../../desk/static/chartdesk/drawings.js";

test("drawing points map to bar positions and back, past both ends too", () => {
  const bars = [{ time: 100 }, { time: 160 }, { time: 220 }];
  assert.equal(logicalOf(bars, 160, 60), 1);
  assert.equal(logicalOf(bars, 190, 60), 1.5);
  assert.equal(logicalOf(bars, 340, 60), 4);
  assert.equal(logicalOf(bars, 40, 60), -1);
  assert.equal(timeOf(bars, 1.4, 60), 160);
  assert.equal(timeOf(bars, 4, 60), 340);
  assert.equal(timeOf(bars, -2, 60), -20);
  // a line drawn on hourly candles lands between the right bars on 4-hour candles
  const fourHour = [{ time: 0 }, { time: 14400 }];
  assert.equal(logicalOf(fourHour, 7200, 14400), 0.5);
});

test("Fibonacci levels run from the first point (0%) to the second (100%)", () => {
  const levels = fibLevels(200, 100);
  assert.deepEqual(levels.map((l) => l.ratio), [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1]);
  near(levels[0].price, 200); near(levels[3].price, 150); near(levels[4].price, 138.2); near(levels[6].price, 100);
});

import { POSITION_WIDTH_HANDLE, dragPosition, normalise, positionBox } from "../../desk/static/chartdesk/drawings.js";

test("a position's box is at least 24 px wide and its right edge is the width handle", () => {
  assert.deepEqual(positionBox([{ x: 100, y: 50 }, { x: 160, y: 20 }, { x: 100, y: 80 }]), { x0: 100, w: 60, right: 160 });
  assert.deepEqual(positionBox([{ x: 100, y: 50 }, { x: 105, y: 20 }, { x: 100, y: 80 }]), { x0: 100, w: 24, right: 124 });
});

test("dragging a position's right edge changes only its width, never below one candle", () => {
  const bars = [0, 60, 120, 180, 240].map((time) => ({ time }));
  const orig = [{ time: 60, price: 100 }, { time: 240, price: 102 }, { time: 60, price: 99 }];
  const wider = dragPosition(orig, POSITION_WIDTH_HANDLE, { time: 480, price: 140, logical: 8 }, bars, 60);
  assert.deepEqual(wider, [{ time: 60, price: 100 }, { time: 480, price: 102 }, { time: 60, price: 99 }]);
  const narrower = dragPosition(orig, POSITION_WIDTH_HANDLE, { time: 120, price: 50, logical: 2 }, bars, 60);
  assert.deepEqual(narrower[1], { time: 120, price: 102 });
  // dragged past the entry: the box keeps one candle and stays the right way round
  const tiny = dragPosition(orig, POSITION_WIDTH_HANDLE, { time: 0, price: 100, logical: 0 }, bars, 60);
  assert.deepEqual(tiny[1], { time: 120, price: 102 });
  assert.deepEqual(normalise({ id: "p", kind: "long", points: tiny }).points, tiny);
  assert.deepEqual(orig[1], { time: 240, price: 102 });                       // the drag-start points are not changed
});

test("the other position handles still move entry, target and stoploss", () => {
  const bars = [0, 60, 120].map((time) => ({ time }));
  const orig = [{ time: 60, price: 100 }, { time: 240, price: 102 }, { time: 60, price: 99 }];
  assert.deepEqual(dragPosition(orig, 0, { time: 0, price: 101, logical: 0 }, bars, 60), [{ time: 0, price: 101 }, orig[1], { time: 0, price: 99 }]);
  assert.deepEqual(dragPosition(orig, 1, { time: 300, price: 105, logical: 5 }, bars, 60)[1], { time: 300, price: 105 });
  assert.deepEqual(dragPosition(orig, 2, { time: 0, price: 98, logical: 0 }, bars, 60)[2], { time: 60, price: 98 });
});

import { coordinateOf } from "../../desk/static/chartdesk/drawings.js";

test("a drawing between two candles is placed between them (the chart library answers 0 there)", () => {
  // like Lightweight Charts 4.2: whole bar positions only, 0 for anything between
  const ts = { logicalToCoordinate: (l) => (Number.isInteger(l) ? 100 + l * 10 : 0) };
  assert.equal(coordinateOf(ts, 5), 150);
  near(coordinateOf(ts, 998.4), 100 + 9984);                  // 16:27 drawn on 1-minute candles, seen on 5-minute ones
  near(coordinateOf(ts, -1.5), 85);                            // before the first candle
  assert.equal(coordinateOf({ logicalToCoordinate: () => null }, 2.5), null);
});
