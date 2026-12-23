// Standalone reproduction of the fictional examples in docs/orbital-model-02.md.
// Run with node tests/reference_model02.mjs. Never import the Python observatory.
import assert from "node:assert/strict";
import { argon2Sync, createHash, createHmac } from "node:crypto";

const twoDigits = (n) => String(n).padStart(2, "0");
const year = (epoch) => String(epoch).padStart(4, "0");
const cycleText = (epoch, cycle) => `${year(epoch)}/${twoDigits(cycle)}`;
const constant = Buffer.from("cafe\u0301 under stars".normalize("NFC"), "utf8");

function calendarPhases(epoch, cycle) {
  // Day zero of the next month. setUTCFullYear preserves years below 100.
  const end = new Date(0);
  end.setUTCFullYear(epoch, cycle, 0);
  const days = Array.from({ length: end.getUTCDate() }, (_, i) => i + 1);
  const month = cycleText(epoch, cycle);
  const ranked = days.map((day) => ({
    day,
    value: createHash("sha256").update(`parade/02/phase/${month}/${twoDigits(day)}`, "ascii").digest(),
  }));
  ranked.sort((a, b) => Buffer.compare(a.value, b.value) || a.day - b.day);
  const selected = new Set(ranked.slice(0, 27).map(({ day }) => day));
  return {
    available: days.filter((day) => selected.has(day)),
    silent: days.filter((day) => !selected.has(day)),
  };
}

function epochKey(epoch) {
  return argon2Sync("argon2id", {
    message: constant,
    nonce: Buffer.from(`parade/02/y/${year(epoch)}`, "ascii"),
    memory: 2_097_152,
    passes: 1,
    parallelism: 4,
    tagLength: 32,
  });
}

function pairCycle(epoch, cycle, key) {
  const { available } = calendarPhases(epoch, cycle);
  const month = cycleText(epoch, cycle);
  const bodies = [..."abcdefghijklmnopqrstuvwxyz "].map((body, index) => ({
    body,
    index,
    signature: createHmac("sha256", key).update(`parade/02/body/${month}/${twoDigits(index)}`, "ascii").digest(),
  }));
  bodies.sort((a, b) => Buffer.compare(a.signature, b.signature) || a.index - b.index);
  return new Map(bodies.map(({ body }, i) => [body, available[i]]));
}

function readChart(cycles, recorded) {
  return recorded.map((day, i) => {
    if (day === "?") return "?";
    const pair = [...cycles[i]].find(([, phase]) => phase === day);
    assert.ok(pair, `No body at cycle ${i + 1}, phase ${day}`);
    return pair[0];
  }).join("");
}

for (const [epoch, cycle, silent] of [
  [1, 1, [12, 20, 21, 29]],
  [1900, 2, [25]],
  [2000, 2, [7, 28]],
  [2026, 1, [5, 12, 21, 22]],
  [2028, 2, [12, 13]],
  [9999, 12, [6, 19, 23, 24]],
]) {
  const phases = calendarPhases(epoch, cycle);

  assert.deepEqual(phases.silent, silent, `Silent phases in ${epoch}/${cycle}`);
}

function checkObservation(epoch, constellation, recorded) {
  const key = epochKey(epoch);
  const cycles = recorded.map((_, i) => pairCycle(epoch, i + 1, key));
  const chart = [...constellation].map((body, i) => cycles[i].get(body));

  assert.deepEqual(chart, recorded, `Chart for ${epoch}`);
  assert.equal(readChart(cycles, recorded), constellation, `Reading for ${epoch}`);
  console.log(`${epoch} "${constellation}" and ${recorded.join(",")} agree in both directions.`);
  return cycles;
}

assert.deepEqual(constant, Buffer.from("636166c3a920756e646572207374617273", "hex"));

const cycles2026 = checkObservation(2026, "cat", [24, 9, 9]);
checkObservation(2027, "cat", [16, 25, 4]);
checkObservation(2028, "a b", [30, 20, 20]);
checkObservation(2029, " abcdefghij ", [4, 24, 18, 27, 8, 7, 24, 31, 12, 16, 10, 21]);

const january = [...cycles2026[0]];
assert.deepEqual([january[0], january[19], january[26]], [[" ", 1], ["c", 24], ["u", 31]]);

assert.equal(readChart(cycles2026, [24, "?", 9]), "c?t");
console.log("Silent phases, January 2026 positions and incomplete chart agree.");
