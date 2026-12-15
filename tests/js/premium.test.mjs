// Unit tests for the likely-premium estimate (premium.js). Run: node --test "tests/js/*.test.mjs"
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  cdf, estimator, forwardOf, impliedVol, istMinutes, ivAt, mark, minutesLeftToday, price, smileOf, strikeAt, yearsLeft,
} from "../../desk/static/premium.js";

const close = (a, b, tol) => assert.ok(Math.abs(a - b) <= tol, `${a} vs ${b} (±${tol})`);

test("normal CDF", () => {
  close(cdf(0), 0.5, 1e-7);
  close(cdf(1.96), 0.975, 1e-4);
  close(cdf(-1), 0.158655, 1e-6);
});

test("Black-76: ATM is about 0.4 x F x IV x √T and CE - PE = F - K", () => {
  const t = 5 / 252, ce = price("ce", 25900, 25900, t, 0.12);
  close(ce, 0.3989 * 25900 * 0.12 * Math.sqrt(t), 0.5);
  close(price("ce", 26000, 25800, t, 0.15) - price("pe", 26000, 25800, t, 0.15), 200, 1e-6);
  assert.equal(price("ce", 26000, 25800, 0, 0.15), 200);       // expired: intrinsic
});

test("implied vol reads back the IV that made the price", () => {
  const t = 3 / 252;
  for (const iv of [0.08, 0.13, 0.4]) {
    close(impliedVol("ce", price("ce", 25820, 25900, t, iv), 25820, 25900, t), iv, 1e-6);
    close(impliedVol("pe", price("pe", 25820, 25700, t, iv), 25820, 25700, t), iv, 1e-6);
  }
  assert.equal(impliedVol("ce", 100, 26000, 25900, t), null);   // all intrinsic, no time value to read
});

test("trading-day clock: expiry-day afternoon is a fraction of a day, a weekend adds nothing", () => {
  close(yearsLeft(0, true, 14 * 60 + 15) * 252, 0.8 * 75 / 375, 1e-9);   // 14:15 on expiry day: 75 min left
  close(yearsLeft(2, true, 9 * 60), 3 / 252, 1e-12);                     // before the open: today counts whole
  close(yearsLeft(2, false, 11 * 60), 2 / 252, 1e-12);                   // Saturday: only the sessions to come
  assert.ok(yearsLeft(0, true, 16 * 60) > 0);                            // after the close: a floor, never 0
  assert.equal(minutesLeftToday(true, 14 * 60 + 30), 60);
  assert.equal(minutesLeftToday(false, 11 * 60), 0);
  close(istMinutes(new Date("2026-12-15T09:12:00Z")), 14 * 60 + 42, 1e-9);
});

test("a bid/ask mark only when the spread is sane", () => {
  assert.equal(mark({ bid: 99, ask: 101, ltp: 100.5 }), 100);
  assert.equal(mark({ bid: 50, ask: 101, ltp: 100.5 }), 100.5);
  assert.equal(mark({ ltp: 0 }), null);
});

// A chain made from a known forward, clock and put skew, so the estimate can be checked against the truth.
const F = 25850, T = 2 / 252, skew = (k) => 0.12 * (1 - 2 * Math.log(k / F));
const ROWS = [];
for (let k = 25500; k <= 26200; k += 50) ROWS.push({ strike: k, ce: price("ce", F, k, T, skew(k)), pe: price("pe", F, k, T, skew(k)) });

test("forward from put-call parity and the smile read back", () => {
  close(forwardOf(ROWS), F, 1e-6);
  const smile = smileOf(ROWS, F, T);
  assert.equal(smile.length, ROWS.length);
  close(ivAt(smile, Math.log(25900 / F)), skew(25900), 1e-6);
  close(ivAt(smile, 1), smile[smile.length - 1].iv, 0);          // flat beyond the ends
});

test("estimate at a cursor price: the CE gains about delta x move, the range holds the middle", () => {
  // Spot 25,820 with a 30-point basis to the forward; the cursor at 25,900 moves the forward 80 points.
  const est = estimator({ rows: ROWS, chartNow: 25820, sessionsLeft: 1, todayTrading: true, minutes: 9 * 60 });   // before the open: T = 2 days
  assert.ok(est);
  close(est.forward, F, 1e-6);
  close(est.years, T, 1e-12);
  const now = price("ce", F, 25900, T, skew(25900));
  const at = est.at("ce", 25900, 25900);
  assert.ok(at.low <= at.mid && at.mid <= at.high);
  assert.ok(at.mid > now + 30 && at.mid < now + 60, `CE ${now.toFixed(1)} -> ${at.mid}`);
  const pe = est.at("pe", 25900, 25900);
  assert.ok(pe.mid < price("pe", F, 25900, T, skew(25900)));
  // Unchanged price: back to today's premium (to the 0.05 tick), give or take the range.
  close(est.at("ce", 25900, 25820).mid, now, 0.05);
  // An hour later the same price is worth less (time decay); after the close there is no "later".
  assert.ok(at.later != null && at.later < at.mid);
  const late = estimator({ rows: ROWS, chartNow: 25820, sessionsLeft: 1, todayTrading: true, minutes: 15 * 60 + 10 });
  assert.equal(late.at("ce", 25900, 25900).later, null);
});

test("no prices, no estimate", () => {
  assert.equal(estimator({ rows: [{ strike: 25900, ce: null, pe: null }], chartNow: 25820, sessionsLeft: 1, todayTrading: true, minutes: 600 }), null);
});

test("the strike a leg trades at a level: fixed stays, Follow ATM moves with the level", () => {
  assert.equal(strikeAt(25912, 50, true, 0, null, "ce"), 25900);
  assert.equal(strikeAt(25912, 50, true, 2, null, "ce"), 26000);
  assert.equal(strikeAt(25912, 50, true, 2, null, "pe"), 25800);
  assert.equal(strikeAt(25912, 50, false, 0, 25700, "pe"), 25700);
});
