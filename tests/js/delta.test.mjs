import test from "node:test";
import assert from "node:assert/strict";
import { deltaBar, mergeBar } from "../../desk/static/chartdesk/feeds.js";
import { formatPrice } from "../../desk/static/chartdesk/watchlist.js";

test("a Delta candlestick message becomes an IST bar and updates the forming candle", () => {
  const msg = { type: "candlestick_1m", symbol: "BTCUSD", candle_start_time: 1796396760000000, open: 51239.5, high: 51346, low: 51238.5, close: 51326.5, volume: 26049 };
  const bar = deltaBar(msg, 19800);
  assert.equal(bar.time, 1796396760 + 19800);
  assert.equal(bar.close, 51326.5);
  const bars = [{ ...bar, close: 51300 }];
  assert.equal(mergeBar(bars, bar), true);
  assert.equal(bars.length, 1);
  assert.equal(bars[0].close, 51326.5);
  assert.equal(deltaBar({ ...msg, close: 0 }, 19800), null);
});

test("Delta prices show in dollars", () => {
  assert.equal(formatPrice("delta", 51326.5), "$51,326.50");
});
