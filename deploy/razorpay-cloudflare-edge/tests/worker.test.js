import test from "node:test";
import assert from "node:assert/strict";
import worker, {
  normalizeRazorpayEvent,
  verifyRazorpaySignature,
} from "../src/index.js";

const SECRET = "unit-test-only-secret";

async function signature(body) {
  const key = await crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(SECRET),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const mac = new Uint8Array(await crypto.subtle.sign(
    "HMAC",
    key,
    new TextEncoder().encode(body),
  ));
  return Array.from(mac, (byte) => byte.toString(16).padStart(2, "0")).join("");
}

class FakeD1 {
  constructor() {
    this.events = new Map();
    this.conflicts = new Set();
  }

  prepare(sql) {
    let values = [];
    return {
      bind: (...args) => {
        values = args;
        return {
          run: async () => {
            if (sql.includes("INSERT INTO webhook_events")) {
              const [id, type, digest, outcome, reason, observation, receivedAt] = values;
              if (this.events.has(id)) return { meta: { changes: 0 } };
              this.events.set(id, {
                event_id: id,
                event_type: type,
                payload_sha256: digest,
                outcome,
                reason_code: reason,
                observation_json: observation,
                received_at: receivedAt,
                sync_status: "pending",
              });
              return { meta: { changes: 1 } };
            }
            if (sql.includes("INSERT INTO webhook_event_conflicts")) {
              this.conflicts.add(values.join(":"));
              return { meta: { changes: 1 } };
            }
            if (sql.includes("UPDATE webhook_events")) {
              const [status, error, at, id] = values;
              const row = this.events.get(id);
              if (row) Object.assign(row, {
                sync_status: status,
                last_sync_error: error,
                last_sync_at: at,
              });
              return { meta: { changes: row ? 1 : 0 } };
            }
            throw new Error("unexpected_sql");
          },
          first: async () => {
            if (sql.includes("SELECT payload_sha256 FROM webhook_events")) {
              const row = this.events.get(values[0]);
              return row ? { payload_sha256: row.payload_sha256 } : null;
            }
            return null;
          },
          all: async () => ({ results: [] }),
        };
      },
    };
  }
}

function paymentBody(overrides = {}) {
  return JSON.stringify({
    event: "payment.captured",
    payload: {
      payment: {
        entity: {
          id: "pay_test_123",
          status: "captured",
          amount: 12500,
          currency: "INR",
          created_at: 1800000000,
          amount_refunded: 0,
          receipt: "receipt-1",
          email: "should-not-be-stored@example.invalid",
          contact: "+910000000000",
          ...overrides,
        },
      },
    },
  });
}

async function signedRequest(body, eventId = "evt_test_1") {
  return new Request("https://edge.example/webhooks/razorpay", {
    method: "POST",
    headers: {
      "content-type": "application/json",
      "x-razorpay-event-id": eventId,
      "x-razorpay-signature": await signature(body),
    },
    body,
  });
}

test("normalises payment data and drops customer fields", () => {
  const input = JSON.parse(paymentBody());
  const result = normalizeRazorpayEvent(input.event, input);
  assert.equal(result.outcome, "OBSERVED");
  assert.equal(result.observation.payment_id, "pay_test_123");
  assert.equal(JSON.stringify(result).includes("should-not-be-stored"), false);
  assert.equal(JSON.stringify(result).includes("+910000000000"), false);
});

test("ignores unsupported events without retaining their payload", () => {
  const result = normalizeRazorpayEvent("payment.dispute.created", { event: "payment.dispute.created" });
  assert.deepEqual(result, {
    outcome: "IGNORED",
    reason_code: "unsupported_event_type",
    observation: null,
  });
});

test("verifies exact raw-body HMAC", async () => {
  const body = new TextEncoder().encode(paymentBody());
  const validSignature = await signature(new TextDecoder().decode(body));
  assert.equal(await verifyRazorpaySignature(SECRET, body, validSignature), true);
  assert.equal(await verifyRazorpaySignature(SECRET, body, "0".repeat(64)), false);
});

test("returns 200 only after the D1 event row is committed", async () => {
  const db = new FakeD1();
  const body = paymentBody();
  const request = await signedRequest(body);
  const response = await worker.fetch(request, {
    DB: db,
    RAZORPAY_WEBHOOK_SECRET: SECRET,
  }, { waitUntil() {} });
  assert.equal(response.status, 200);
  assert.equal(db.events.size, 1);
  const row = db.events.get("evt_test_1");
  assert.equal(row.sync_status, "pending");
  assert.equal(row.observation_json.includes("should-not-be-stored"), false);
  assert.equal(row.observation_json.includes("+910000000000"), false);
});

test("is idempotent for the same event ID and raw payload", async () => {
  const db = new FakeD1();
  const body = paymentBody();
  const env = { DB: db, RAZORPAY_WEBHOOK_SECRET: SECRET };
  const first = await worker.fetch(await signedRequest(body), env, { waitUntil() {} });
  const second = await worker.fetch(await signedRequest(body), env, { waitUntil() {} });
  assert.equal(first.status, 200);
  assert.equal(second.status, 200);
  assert.equal((await second.json()).status, "duplicate");
  assert.equal(db.events.size, 1);
});

test("quarantines a reused event ID with a different signed payload", async () => {
  const db = new FakeD1();
  const env = { DB: db, RAZORPAY_WEBHOOK_SECRET: SECRET };
  await worker.fetch(await signedRequest(paymentBody(), "evt_reused"), env, { waitUntil() {} });
  const changed = paymentBody({ amount: 999 });
  const response = await worker.fetch(await signedRequest(changed, "evt_reused"), env, { waitUntil() {} });
  assert.equal(response.status, 200);
  assert.equal((await response.json()).status, "quarantined_conflict");
  assert.equal(db.conflicts.size, 1);
});

test("rejects duplicate JSON keys, including escaped aliases, without writing to D1", async () => {
  const db = new FakeD1();
  const body = '{"event":"payment.captured","ev\\u0065nt":"payment.failed"}';
  const request = await signedRequest(body, "evt_duplicate_keys");
  const response = await worker.fetch(request, {
    DB: db,
    RAZORPAY_WEBHOOK_SECRET: SECRET,
  }, { waitUntil() {} });
  assert.equal(response.status, 400);
  assert.equal((await response.json()).error, "duplicate_json_key");
  assert.equal(db.events.size, 0);
});

test("rejects bad signatures without writing to D1", async () => {
  const db = new FakeD1();
  const request = new Request("https://edge.example/webhooks/razorpay", {
    method: "POST",
    headers: {
      "x-razorpay-event-id": "evt_bad",
      "x-razorpay-signature": "0".repeat(64),
    },
    body: paymentBody(),
  });
  const response = await worker.fetch(request, {
    DB: db,
    RAZORPAY_WEBHOOK_SECRET: SECRET,
  }, { waitUntil() {} });
  assert.equal(response.status, 401);
  assert.equal(db.events.size, 0);
});
