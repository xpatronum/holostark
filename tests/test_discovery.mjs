import test from "node:test";
import assert from "node:assert/strict";
import {discoverySummary} from "../src/holostark/ui/archive.js";

test("discovery shows zeroes but never renders missing or arbitrary fields", () => {
  const values = {discovered: 5, excluded: 2, recent: 3, reviewed: null, queued: 0, text: "private"};
  assert.equal(discoverySummary(values), "В выдаче 5 · Исключено 2 · Уже проверено 3 · В очереди 0");
});
