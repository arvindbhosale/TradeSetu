// Order flow (estimate) helpers in desk/static/orderflow.js.
import assert from "node:assert/strict";
import { test } from "node:test";

const { amount, nearestZones, shortRange } = await import("../../desk/static/orderflow.js");

test("amounts stay short enough for a footprint cell", () => {
  assert.equal(amount(7), "7");
  assert.equal(amount(2.5), "2.5");
  assert.equal(amount(240), "240");
  assert.equal(amount(1240), "1.2k");
  assert.equal(amount(19500), "20k");
  assert.equal(amount(null), "–");
});

test("nearest buyers zone below the price and sellers zone above it, ignoring ended ones", () => {
  const zones = [
    { kind: "buyers", lo: 100, hi: 115, end: null }, { kind: "buyers", lo: 120, hi: 130, end: null },
    { kind: "buyers", lo: 131, hi: 140, end: 4 }, { kind: "sellers", lo: 160, hi: 170, end: null },
    { kind: "sellers", lo: 150, hi: 155, end: null }, { kind: "sellers", lo: 90, hi: 95, end: null },
  ];
  const near = nearestZones(zones, 140);
  assert.equal(near.buyers.lo, 120);
  assert.equal(near.sellers.lo, 150);
  assert.deepEqual(nearestZones([], 100), { buyers: null, sellers: null });
});

test("zone ranges are written short when they can be", () => {
  assert.equal(shortRange(24575, 24590), "24,575–590");
  assert.equal(shortRange(24990, 25005), "24,990–25,005");
  assert.equal(shortRange(1250.5, 1252), "1,250.50–1,252");
});
