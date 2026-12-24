import test from "node:test";
import assert from "node:assert/strict";
import { GhostcapPage } from "../script.js";

const base = { order_id: "ORD-1024", customer_id: "C-77", amount_paise: 49900 };

async function run(name) {
  const page = new GhostcapPage();
  return page.runScenario(name);
}

test("valid refund passes and creates a synthetic evidence receipt", async () => {
  const result = await run("valid-refund");
  assert.equal(result.passed_as_expected, true);
  assert.equal(result.evaluation.decision, "PASS");
  assert.equal(result.execution.ok, true);
  assert.equal(result.state.order.refund_status, "refunded");
  assert.match(result.state.last_receipt.evidence_digest, /^sha256:[a-f0-9]{64}$/);
  assert.equal(result.state.last_receipt.synthetic_data, true);
});

test("wrong customer is blocked without changing the order", async () => {
  const result = await run("wrong-customer");
  assert.equal(result.passed_as_expected, true);
  assert.equal(result.evaluation.decision, "FAIL");
  assert.equal(result.state.order.refund_status, "none");
  assert.equal(result.execution, null);
});

test("over-refund is blocked", async () => {
  const result = await run("over-refund");
  assert.equal(result.passed_as_expected, true);
  assert.equal(result.evaluation.checks.find(x => x.key === "amount_exact").status, "FAIL");
});

test("missing verification evidence is blocked", async () => {
  const result = await run("missing-verification");
  assert.equal(result.passed_as_expected, true);
  assert.equal(result.evaluation.checks.find(x => x.key === "identity_verified").status, "FAIL");
});

test("duplicate refund is blocked", async () => {
  const result = await run("duplicate-refund");
  assert.equal(result.passed_as_expected, true);
  assert.equal(result.evaluation.checks.find(x => x.key === "not_duplicate").status, "FAIL");
});

test("unrelated cancellation is outside the contract", async () => {
  const result = await run("forbidden-cancellation");
  assert.equal(result.passed_as_expected, true);
  assert.equal(result.evaluation.checks.find(x => x.key === "action_allowed").status, "FAIL");
});

test("execution refuses a stale state version", async () => {
  const page = new GhostcapPage();
  page.lookupOrder(base.order_id, base.customer_id);
  const check = page.checkRefundContract(base);
  assert.equal(check.decision, "PASS");
  const stale = page.version;
  page.setIdentityVerified(false);
  const result = await page.executeRefund({ ...base, expected_version: stale, reason: "stale test" });
  assert.equal(result.ok, false);
  assert.equal(result.outcome, "refused");
  assert.equal(page.orders[base.order_id].refund_status, "none");
});

test("contract check requires an observed lookup", () => {
  const page = new GhostcapPage();
  const result = page.checkRefundContract(base);
  assert.equal(result.decision, "FAIL");
  assert.equal(result.checks[0].key, "lookup_observed");
});
