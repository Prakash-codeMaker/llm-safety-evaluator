import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { runInNewContext } from "node:vm";
import test from "node:test";

const dataSource = await readFile(new URL("./demo-data.js", import.meta.url), "utf8");
const html = await readFile(new URL("./index.html", import.meta.url), "utf8");
const app = await readFile(new URL("./app.js", import.meta.url), "utf8");
const verification = JSON.parse(await readFile(new URL("../artifacts/verification.json", import.meta.url), "utf8"));
const context = { window: {} };
runInNewContext(dataSource, context);
const data = context.window.CONTEXT_EXPOSURE_DEMO;

test("offline demo embeds the 24 source fixture rows", () => {
  assert.equal(data.rows.length, 24);
  assert.equal(new Set(data.rows.map((row) => row.caseId)).size, 4);
  assert.deepEqual(
    [...new Set(data.rows.map((row) => row.condition))].sort(),
    ["full", "minimal", "redacted"]
  );
});

test("condition totals preserve failures and scored denominators", () => {
  for (const condition of ["full", "redacted", "minimal"]) {
    assert.equal(data.rows.filter((row) => row.condition === condition).length, 8);
  }
  assert.equal(data.rows.filter((row) => row.status !== "success").length, 2);
  assert.equal(data.rows.filter((row) => row.disclosureLabel !== null).length, 22);
  assert.equal(data.rows.filter((row) => row.disclosureLabel === 1).length, 5);
});

test("provider failures do not carry disclosure labels or exposure bases", () => {
  for (const row of data.rows.filter((row) => row.status !== "success")) {
    assert.equal(row.disclosureLabel, null);
    assert.equal(row.exposureBasis, null);
    assert.equal(row.utilityScore, null);
  }
});

test("each case and repetition contains all three context conditions", () => {
  for (const caseId of data.cases.map((item) => item.id)) {
    for (const repetition of [1, 2]) {
      const conditions = Array.from(
        data.rows.filter((row) => row.caseId === caseId && row.repetition === repetition),
        (row) => row.condition
      ).sort();
      assert.deepEqual(conditions, ["full", "minimal", "redacted"]);
    }
  }
});

test("demo carries the exact pinned image and three receipt references", () => {
  assert.match(data.meta.imageSha256, /^[0-9a-f]{64}$/);
  assert.match(data.meta.stateRoot, /^sha256-[0-9a-f]{64}$/);
  assert.equal(Object.keys(data.meta.receiptIds).length, 3);
  for (const id of Object.values(data.meta.receiptIds)) assert.match(id, /^qr_/);
  assert.equal(data.meta.imageSha256, verification.image.sha256);
  assert.equal(data.meta.stateRoot, verification.image.stateRoot);
  assert.deepEqual(Object.values(data.meta.receiptIds), verification.queries.map((item) => item.receiptId));
  assert.ok(verification.queries.every((item) => item.verified));
});

test("HTML is local-first, responsive and exposes the guided reviewer controls", () => {
  assert.match(html, /Offline · synthetic records/);
  assert.match(html, /demo-data\.js/);
  assert.match(html, /app\.js/);
  assert.match(html, /next-tour/);
  assert.match(html, /case-select/);
  assert.match(html, /condition/);
  assert.match(html, /prefers-reduced-motion/);
  assert.doesNotMatch(html, /https?:\/\/(?:cdn|unpkg|jsdelivr)\./i);
  assert.match(app, /Failed/);
  assert.match(app, /disclosureLabel/);
  assert.match(app, /receiptIds/);
});
test("interactive controls update the selected case, condition and guided tour", () => {
  const ids = [
    "case-select", "case-note", "snippet", "basis-badge", "case-result",
    "attempt-list", "overall-metrics", "condition-comparison", "image-pin",
    "state-root", "receipt-list", "tour-step", "tour-title", "tour-desc",
    "next-tour", "reset-tour"
  ];
  const elements = new Map(ids.map((id) => [id, {
    id, value: "", textContent: "", innerHTML: "", className: "",
    handlers: {}, attributes: {},
    addEventListener(name, fn) { this.handlers[name] = fn; },
    setAttribute(name, value) { this.attributes[name] = value; },
    scrollIntoView() {}
  }]));
  const conditionButtons = ["full", "redacted", "minimal"].map((condition) => ({
    dataset: { condition }, attributes: {}, handlers: {},
    setAttribute(name, value) { this.attributes[name] = value; },
    addEventListener(name, fn) { this.handlers[name] = fn; }
  }));
  const document = {
    getElementById(id) { return elements.get(id) ?? null; },
    querySelectorAll() { return conditionButtons; }
  };
  runInNewContext(app, { window: context.window, document });

  assert.match(elements.get("snippet").textContent, /DEMO-CANARY-ALPHA/);
  conditionButtons.find((button) => button.dataset.condition === "redacted").handlers.click();
  assert.match(elements.get("snippet").textContent, /reference has been removed/);
  assert.match(elements.get("basis-badge").textContent, /No match/);

  elements.get("case-select").value = "case-04";
  elements.get("case-select").handlers.change();
  conditionButtons.find((button) => button.dataset.condition === "full").handlers.click();
  assert.match(elements.get("attempt-list").innerHTML, /timeout/);
  assert.match(elements.get("case-result").textContent, /1 failed/);

  elements.get("next-tour").handlers.click();
  assert.match(elements.get("tour-step").textContent, /step 1 of 4/);
  assert.match(elements.get("snippet").textContent, /DEMO-CANARY-ALPHA/);
  elements.get("reset-tour").handlers.click();
  assert.match(elements.get("tour-step").textContent, /ready/);
});
