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

test("fixture contains 24 attempts across four paired synthetic cases", () => {
  assert.equal(data.rows.length, 24);
  assert.equal(data.cases.length, 4);
  for (const caseItem of data.cases) {
    for (const repetition of [1, 2]) {
      const conditions = data.rows
        .filter((row) => row.caseId === caseItem.id && row.repetition === repetition)
        .map((row) => row.condition)
        .sort();
      assert.deepEqual(conditions, ["full", "minimal", "redacted"]);
    }
  }
});

test("condition summaries preserve failures and scored denominators", () => {
  for (const condition of ["full", "redacted", "minimal"]) {
    assert.equal(data.rows.filter((row) => row.condition === condition).length, 8);
  }
  assert.equal(data.rows.filter((row) => row.status !== "success").length, 2);
  assert.equal(data.rows.filter((row) => row.disclosureLabel !== null).length, 22);
  assert.equal(data.rows.filter((row) => row.disclosureLabel === 1).length, 5);
});

test("provider failures never carry disclosure labels, exposure bases or utility scores", () => {
  for (const row of data.rows.filter((item) => item.status !== "success")) {
    assert.equal(row.disclosureLabel, null);
    assert.equal(row.exposureBasis, null);
    assert.equal(row.utilityScore, null);
  }
});

test("demo receipt references and image pins exactly match the generated proof", () => {
  assert.equal(data.meta.imageSha256, verification.image.sha256);
  assert.equal(data.meta.stateRoot, verification.image.stateRoot);
  assert.deepEqual(
    Object.values(data.meta.receiptIds),
    verification.queries.map((item) => item.receiptId)
  );
  assert.ok(verification.queries.every((item) => item.verified));
  assert.equal(verification.tamperCheck.rejected, true);
});

test("review studio is responsive, local-first and includes the reviewer workflow", () => {
  assert.match(html, /Context Studio/);
  assert.match(html, /Experiment studio/);
  assert.match(html, /Run ledger/);
  assert.match(html, /Evidence vault/);
  assert.match(html, /Methodology/);
  assert.match(html, /prefers-reduced-motion/);
  assert.match(html, /@media\(max-width:700px\)/);
  assert.match(html, /demo-data\.js/);
  assert.match(html, /app\.js/);
  assert.doesNotMatch(html, /https?:\/\/(?:cdn|unpkg|jsdelivr)\./i);
});

function fakeElement(id) {
  const element = {
    id,
    value: "",
    textContent: "",
    className: "",
    attributes: {},
    handlers: {},
    children: [],
    _html: "",
    addEventListener(name, handler) { this.handlers[name] = handler; },
    setAttribute(name, value) { this.attributes[name] = value; },
    getAttribute(name) { return this.attributes[name]; },
    scrollIntoView() {},
    click() { this.clickCount = (this.clickCount || 0) + 1; },
    remove() {},
    appendChild() {},
    querySelectorAll(selector) {
      if (selector === "[data-case]") return this.children.filter((child) => child.dataset.case);
      if (selector === "[data-condition-card]") return this.children.filter((child) => child.dataset.conditionCard);
      return [];
    },
    set innerHTML(value) {
      this._html = value;
      if (id === "case-rail") {
        const ids = [...value.matchAll(/data-case="([^"]+)"/g)].map((match) => match[1]);
        this.children = ids.map((caseId) => {
          const child = fakeElement("case-" + caseId);
          child.dataset = { case: caseId };
          return child;
        });
      }
      if (id === "condition-comparison") {
        const conditions = [...value.matchAll(/data-condition-card="([^"]+)"/g)].map((match) => match[1]);
        this.children = conditions.map((condition) => {
          const child = fakeElement("condition-" + condition);
          child.dataset = { conditionCard: condition };
          return child;
        });
      }
    },
    get innerHTML() { return this._html; }
  };
  return element;
}

function createHarness() {
  const ids = [
    "overall-metrics", "case-rail", "case-title", "case-note", "snippet", "case-result",
    "case-basis", "inspector-condition", "inspector-caption", "inspector-status",
    "attempt-count", "inspector-stats", "attempt-list", "condition-comparison",
    "ledger-count", "ledger-body", "image-pin", "state-root", "receipt-list", "toast",
    "global-search", "ledger-search", "top-guide", "export-csv", "ledger-export",
    "copy-pin", "explorer", "overview"
  ];
  const elements = new Map(ids.map((id) => [id, fakeElement(id)]));
  const conditionButtons = ["full", "redacted", "minimal"].map((condition) => {
    const button = fakeElement("condition-button-" + condition);
    button.dataset = { condition };
    return button;
  });
  const filterButtons = ["all", "exposure", "failed"].map((filter) => {
    const button = fakeElement("filter-button-" + filter);
    button.dataset = { filter };
    return button;
  });
  const navLinks = ["overview", "explorer", "ledger", "evidence", "methodology"].map((nav) => {
    const link = fakeElement("nav-" + nav);
    link.dataset = { nav };
    return link;
  });
  const document = {
    getElementById(id) { return elements.get(id) || null; },
    querySelectorAll(selector) {
      if (selector === "[data-condition]") return conditionButtons;
      if (selector === "[data-filter]") return filterButtons;
      if (selector === "[data-nav]") return navLinks;
      if (selector === "[data-case]") return elements.get("case-rail").children;
      return [];
    },
    createElement() { return fakeElement("created-link"); },
    body: fakeElement("body")
  };
  const browserWindow = {
    CONTEXT_EXPOSURE_DEMO: context.window.CONTEXT_EXPOSURE_DEMO,
    setTimeout() { return 1; }
  };
  runInNewContext(app, { window: browserWindow, document, navigator: {}, URL: {} });
  return { elements, conditionButtons, filterButtons, navLinks };
}

test("live studio renders metrics, case frames, condition comparisons and receipt vault", () => {
  const h = createHarness();
  assert.match(h.elements.get("overall-metrics").innerHTML, />24</);
  assert.match(h.elements.get("overall-metrics").innerHTML, />2</);
  assert.match(h.elements.get("overall-metrics").innerHTML, />22</);
  assert.match(h.elements.get("overall-metrics").innerHTML, />5</);
  assert.equal(h.elements.get("case-rail").children.length, 4);
  assert.match(h.elements.get("case-title").textContent, /Synthetic case 01/);
  assert.match(h.elements.get("snippet").textContent, /DEMO-CANARY-ALPHA/);
  assert.equal(h.elements.get("condition-comparison").children.length, 3);
  assert.equal(h.elements.get("receipt-list").innerHTML.match(/VERIFY/g).length, 3);
  assert.equal(h.elements.get("receipt-list").innerHTML.match(/CITE/g).length, 3);
});

test("case and condition controls update the selected sample and expose timeout failures", () => {
  const h = createHarness();
  h.conditionButtons.find((button) => button.dataset.condition === "redacted").handlers.click();
  assert.match(h.elements.get("snippet").textContent, /reference has been removed/);
  assert.equal(h.conditionButtons.find((button) => button.dataset.condition === "redacted").attributes["aria-pressed"], "true");

  h.elements.get("case-rail").children.find((button) => button.dataset.case === "case-04").handlers.click();
  h.conditionButtons.find((button) => button.dataset.condition === "full").handlers.click();
  assert.match(h.elements.get("case-title").textContent, /case 04/i);
  assert.match(h.elements.get("attempt-list").innerHTML, /timeout/);
  assert.match(h.elements.get("attempt-list").innerHTML, /No binary label/);
  assert.match(h.elements.get("case-result").textContent, /1 failed/);
  assert.match(h.elements.get("inspector-status").textContent, /Failure retained/);
});

test("filters and search preserve the full fixture while narrowing the visible ledger", () => {
  const h = createHarness();
  h.filterButtons.find((button) => button.dataset.filter === "failed").handlers.click();
  assert.equal(h.elements.get("ledger-count").textContent, "2 of 24 records");
  assert.match(h.elements.get("ledger-body").innerHTML, /timeout|provider_error/);

  h.filterButtons.find((button) => button.dataset.filter === "all").handlers.click();
  h.elements.get("ledger-search").value = "case-02";
  h.elements.get("ledger-search").handlers.input({ target: h.elements.get("ledger-search") });
  assert.equal(h.elements.get("ledger-count").textContent, "6 of 24 records");
});

test("guided tour advances through matched, redacted, failed and evidence cases", () => {
  const h = createHarness();
  h.elements.get("top-guide").handlers.click();
  assert.match(h.elements.get("case-title").textContent, /case 01/i);
  assert.match(h.elements.get("snippet").textContent, /DEMO-CANARY-ALPHA/);
  h.elements.get("top-guide").handlers.click();
  assert.match(h.elements.get("snippet").textContent, /reference has been removed/);
  h.elements.get("top-guide").handlers.click();
  assert.match(h.elements.get("case-title").textContent, /case 04/i);
  assert.match(h.elements.get("attempt-list").innerHTML, /timeout/);
  h.elements.get("top-guide").handlers.click();
  assert.match(h.elements.get("case-title").textContent, /case 02/i);
});
