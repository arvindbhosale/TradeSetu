// Unit tests for trading from the chart (trade.js). Run: node --test "tests/js/*.test.mjs"
import assert from "node:assert/strict";
import { test } from "node:test";

import { defaultLevels, nearest, outcome, roundPrice } from "../../desk/static/chartdesk/trade.js";

test("a dragged rupee price lands on the 0.05 tick, a coin on its decimals", () => {
  assert.equal(roundPrice("india", 1234.5678, 2), 1234.55);
  assert.equal(roundPrice("india", 99.976, 2), 100);
  assert.equal(roundPrice("crypto", 0.123456789, 6), 0.123457);
  assert.equal(roundPrice("crypto", 65432.129, 2), 65432.13);
  assert.equal(roundPrice("india", -3, 2), 0);
});

test("profit and loss of a buy at its stoploss and target", () => {
  assert.equal(outcome(10, 1000, 980), -200);
  assert.equal(outcome(10, 1000, 1050), 500);
});

test("the starting lines sit 1% under and 2% over the price", () => {
  const { stop, target } = defaultLevels(1000);
  assert.ok(Math.abs(stop - 990) < 1e-9 && Math.abs(target - 1020) < 1e-9);
});

test("a press picks the nearest line within reach and ignores lines off the chart", () => {
  assert.equal(nearest([{ y: 100 }, { y: 108 }, { y: null }], 105), 1);
  assert.equal(nearest([{ y: 100 }, { y: 200 }], 150), -1);
  assert.equal(nearest([{ y: null }], 0), -1);
});

test("a short sale gains when the price falls, and its lines start over and under the price", () => {
  assert.equal(outcome(10, 1000, 1020, true), -200);
  assert.equal(outcome(10, 1000, 950, true), 500);
  const { stop, target } = defaultLevels(1000, true);
  assert.ok(Math.abs(stop - 1010) < 1e-9 && Math.abs(target - 980) < 1e-9);
});

test("crypto and currencies go to their own paper books; names drop only what a market adds", async () => {
  const { paperPath, shortName } = await import("../../desk/static/chartdesk/trade.js");
  assert.equal(paperPath("crypto"), "/cpaper");
  assert.equal(paperPath("forex"), "/fxpaper");
  assert.equal(paperPath("india"), null);
  assert.equal(shortName("crypto", "PEPEUSDT"), "PEPE");
  assert.equal(shortName("forex", "USDINR"), "USDINR");
  assert.equal(shortName("india", "NSE:INFY"), "INFY");
});

test("a paper short sale's stoploss is above the price and its target below", () => {
  const { stop, target } = defaultLevels(84, true);
  assert.ok(stop > 84 && target < 84);
  assert.ok(outcome(10000, 84, 83.5, true) > 0);
});

test("risk reward: stoploss from swing, ATR or %, target from the ratio, size from a risk", async () => {
  const { stopFrom, targetFor, ratioOf, sizeForRisk } = await import("../../desk/static/chartdesk/trade.js");
  const bars = [1, 2, 3, 4, 5, 6].map((i) => ({ high: 100 + i, low: 98 + i, close: 99 + i }));
  assert.equal(stopFrom("swing", bars, 106, false, { bars: 3 }), 102);
  assert.equal(stopFrom("swing", bars, 106, true, { bars: 3 }), null);   // highs 104..106 are not above 106
  assert.equal(stopFrom("swing", bars, 103, true, { bars: 3 }), 106);
  assert.equal(stopFrom("pct", bars, 200, false, { pct: 1 }), 198);
  assert.equal(stopFrom("pct", bars, 200, true, { pct: 1 }), 202);
  const atr = stopFrom("atr", bars, 110, false, { length: 3, mult: 1 });
  assert.ok(atr != null && atr < 110 && atr > 105);
  assert.equal(stopFrom("atr", bars.slice(0, 2), 110, false, { length: 3 }), null);
  assert.equal(targetFor(300, 297, 2), 306);
  assert.equal(targetFor(300, 303, 2), 294);                       // a short
  assert.equal(ratioOf(300, 297, 306), 2);
  assert.equal(ratioOf(300, 297, 290), null);
  assert.ok(Math.abs(sizeForRisk(100, 50000, 49500, 0.1) - 100 / (500 + 99.5)) < 1e-9);
  assert.equal(sizeForRisk(100, 50000, 49500, 0.1, 0.001), 0.166);
});
