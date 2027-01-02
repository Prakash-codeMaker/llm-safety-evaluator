const MAX_BODY_BYTES = 1_048_576;
const EVENT_ID_RE = /^[\x21-\x7e]{1,128}$/;
const STATUS_RE = /^[A-Za-z0-9_]{1,32}$/;
const RECEIVER_INGEST_URL =
  "https://ghostcap-razorpay-neon-stage.onrender.com/internal/ingest-edge-event";

const encoder = new TextEncoder();

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
    },
  });
}

function isObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function assertNoDuplicateJsonKeys(source) {
  let cursor = 0;
  const fail = () => { throw new Error("invalid_json"); };
  const isWhitespace = (character) =>
    character === " " ||
    character.charCodeAt(0) === 9 ||
    character.charCodeAt(0) === 10 ||
    character.charCodeAt(0) === 13;
  const skipWhitespace = () => {
    while (cursor < source.length && isWhitespace(source[cursor])) cursor += 1;
  };
  const parseString = () => {
    const start = cursor;
    if (source[cursor] !== '"') fail();
    cursor += 1;
    let escaped = false;
    while (cursor < source.length) {
      const code = source.charCodeAt(cursor);
      cursor += 1;
      if (escaped) {
        escaped = false;
      } else if (code === 92) {
        escaped = true;
      } else if (code === 34) {
        return JSON.parse(source.slice(start, cursor));
      }
    }
    fail();
  };
  const parseValue = () => {
    skipWhitespace();
    const character = source[cursor];
    if (character === "{") {
      cursor += 1;
      skipWhitespace();
      const keys = new Set();
      if (source[cursor] === "}") { cursor += 1; return; }
      while (cursor < source.length) {
        skipWhitespace();
        const key = parseString();
        if (keys.has(key)) throw new Error("duplicate_json_key");
        keys.add(key);
        skipWhitespace();
        if (source[cursor] !== ":") fail();
        cursor += 1;
        parseValue();
        skipWhitespace();
        if (source[cursor] === "}") { cursor += 1; return; }
        if (source[cursor] !== ",") fail();
        cursor += 1;
      }
      fail();
    } else if (character === "[") {
      cursor += 1;
      skipWhitespace();
      if (source[cursor] === "]") { cursor += 1; return; }
      while (cursor < source.length) {
        parseValue();
        skipWhitespace();
        if (source[cursor] === "]") { cursor += 1; return; }
        if (source[cursor] !== ",") fail();
        cursor += 1;
      }
      fail();
    } else if (character === '"') {
      parseString();
    } else {
      const start = cursor;
      while (
        cursor < source.length &&
        !isWhitespace(source[cursor]) &&
        source[cursor] !== "," &&
        source[cursor] !== "}" &&
        source[cursor] !== "]"
      ) cursor += 1;
      if (cursor === start) fail();
      JSON.parse(source.slice(start, cursor));
    }
  };

  parseValue();
  skipWhitespace();
  if (cursor !== source.length) fail();
}
function safeText(value, field, limit = 200, optional = false) {
  if (value === undefined || value === null) {
    if (optional) return null;
    throw new Error(field);
  }
  if (typeof value !== "string" || value.length > limit || (!optional && value.length === 0)) {
    throw new Error(field);
  }
  return value;
}

function safeInteger(value, field, { minimum = 0, optional = false } = {}) {
  if (value === undefined || value === null) {
    if (optional) return null;
    throw new Error(field);
  }
  if (!Number.isSafeInteger(value) || value < minimum || value > 9_000_000_000_000_000) {
    throw new Error(field);
  }
  return value;
}

export function normalizeRazorpayEvent(eventType, payload) {
  if (typeof eventType !== "string" || eventType.length < 1 || eventType.length > 128) {
    throw new Error("invalid_event_type");
  }

  const paymentTypes = new Set([
    "payment.authorized",
    "payment.captured",
    "payment.failed",
    "order.paid",
  ]);
  const refundTypes = new Set([
    "refund.created",
    "refund.processed",
    "refund.failed",
    "refund.speed_changed",
  ]);

  let entity;
  let entityType;
  if (paymentTypes.has(eventType)) {
    entity = payload?.payload?.payment?.entity;
    entityType = "payment";
  } else if (refundTypes.has(eventType)) {
    entity = payload?.payload?.refund?.entity;
    entityType = "refund";
  } else {
    return {
      outcome: "IGNORED",
      reason_code: "unsupported_event_type",
      observation: null,
    };
  }

  if (!isObject(entity)) throw new Error("invalid_entity");
  const id = safeText(entity.id, "invalid_entity_id", 200);
  const paymentId = entityType === "payment"
    ? id
    : safeText(entity.payment_id, "invalid_payment_id", 200);
  const status = safeText(entity.status, "invalid_status", 32);
  if (!STATUS_RE.test(status)) throw new Error("invalid_status");
  if (entityType === "payment" && !id.startsWith("pay_")) throw new Error("invalid_payment_id");
  if (entityType === "refund" && !id.startsWith("rfnd_")) throw new Error("invalid_refund_id");
  if (!paymentId.startsWith("pay_")) throw new Error("invalid_payment_id");

  const amount = safeInteger(entity.amount, "invalid_amount", {
    minimum: entityType === "refund" ? 1 : 0,
  });
  const currency = safeText(entity.currency, "invalid_currency", 3);
  if (!/^[A-Z]{3}$/.test(currency)) throw new Error("invalid_currency");
  const createdAt = safeInteger(entity.created_at, "invalid_created_at", {
    minimum: 0,
    optional: true,
  });
  if (createdAt !== null && createdAt > 9_000_000_000) throw new Error("invalid_created_at");
  const receipt = safeText(entity.receipt, "invalid_receipt", 200, true);

  let amountRefunded = null;
  let refundStatus = null;
  if (entityType === "payment") {
    amountRefunded = safeInteger(entity.amount_refunded, "invalid_amount_refunded", {
      minimum: 0,
      optional: true,
    });
    refundStatus = safeText(entity.refund_status, "invalid_refund_status", 32, true);
    if (refundStatus !== null && !STATUS_RE.test(refundStatus)) {
      throw new Error("invalid_refund_status");
    }
  }

  return {
    outcome: "OBSERVED",
    reason_code: entityType === "payment"
      ? "payment_snapshot_observed"
      : "refund_snapshot_only_not_refund_finalization",
    observation: {
      entity_type: entityType,
      entity_id: id,
      payment_id: paymentId,
      receipt,
      status,
      amount_paise: amount,
      currency,
      created_at_epoch: createdAt,
      amount_refunded_paise: amountRefunded,
      refund_status: refundStatus,
    },
  };
}

export async function sha256Hex(bytes) {
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  return Array.from(digest, (value) => value.toString(16).padStart(2, "0")).join("");
}

export async function verifyRazorpaySignature(secret, body, suppliedSignature) {
  if (typeof secret !== "string" || secret.length === 0) return false;
  if (typeof suppliedSignature !== "string" || !/^[0-9a-f]{64}$/i.test(suppliedSignature)) {
    return false;
  }
  const key = await crypto.subtle.importKey(
    "raw",
    encoder.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const signed = new Uint8Array(await crypto.subtle.sign("HMAC", key, body));
  let mismatch = 0;
  for (let index = 0; index < signed.length; index += 1) {
    const supplied = Number.parseInt(suppliedSignature.slice(index * 2, index * 2 + 2), 16);
    mismatch |= signed[index] ^ supplied;
  }
  return mismatch === 0;
}

async function recordEvent(env, eventRow) {
  const result = await env.DB.prepare(
    `INSERT INTO webhook_events (
      event_id, event_type, payload_sha256, outcome, reason_code,
      observation_json, received_at, sync_status
    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')
    ON CONFLICT(event_id) DO NOTHING`,
  ).bind(
    eventRow.event_id,
    eventRow.event_type,
    eventRow.payload_sha256,
    eventRow.outcome,
    eventRow.reason_code,
    eventRow.observation_json,
    eventRow.received_at,
  ).run();

  if ((result?.meta?.changes ?? 0) > 0) {
    return { status: "recorded", inserted: true };
  }

  const existing = await env.DB.prepare(
    "SELECT payload_sha256 FROM webhook_events WHERE event_id = ?",
  ).bind(eventRow.event_id).first();

  if (existing?.payload_sha256 === eventRow.payload_sha256) {
    return { status: "duplicate", inserted: false };
  }

  await env.DB.prepare(
    `INSERT INTO webhook_event_conflicts (event_id, incoming_payload_sha256, seen_at)
     VALUES (?, ?, ?)
     ON CONFLICT(event_id, incoming_payload_sha256) DO NOTHING`,
  ).bind(eventRow.event_id, eventRow.payload_sha256, eventRow.received_at).run();

  return { status: "quarantined_conflict", inserted: false };
}

async function updateSyncState(env, eventId, status, errorCode = null) {
  await env.DB.prepare(
    `UPDATE webhook_events
       SET sync_status = ?, sync_attempts = sync_attempts + 1,
           last_sync_error = ?, last_sync_at = ?
     WHERE event_id = ?`,
  ).bind(status, errorCode, new Date().toISOString(), eventId).run();
}

async function syncEvent(env, eventRow) {
  if (!env.GHOSTCAP_EDGE_SYNC_SECRET) return;
  const message = {
    event_id: eventRow.event_id,
    event_type: eventRow.event_type,
    payload_sha256: eventRow.payload_sha256,
    outcome: eventRow.outcome,
    reason_code: eventRow.reason_code,
    observation: eventRow.observation_json ? JSON.parse(eventRow.observation_json) : null,
  };
  try {
    const response = await fetch(RECEIVER_INGEST_URL, {
      method: "POST",
      headers: {
        "authorization": `Bearer ${env.GHOSTCAP_EDGE_SYNC_SECRET}`,
        "content-type": "application/json",
      },
      body: JSON.stringify(message),
      signal: AbortSignal.timeout(3500),
    });
    if (response.ok) {
      await updateSyncState(env, eventRow.event_id, "synced", null);
    } else if (response.status === 409) {
      await updateSyncState(env, eventRow.event_id, "conflict", "receiver_event_conflict");
    } else {
      await updateSyncState(env, eventRow.event_id, "retry", `receiver_http_${response.status}`);
    }
  } catch (error) {
    await updateSyncState(env, eventRow.event_id, "retry", "receiver_unreachable");
  }
}

async function syncPending(env, limit = 10) {
  if (!env.GHOSTCAP_EDGE_SYNC_SECRET) return;
  const result = await env.DB.prepare(
    `SELECT event_id, event_type, payload_sha256, outcome, reason_code,
            observation_json, received_at
       FROM webhook_events
      WHERE sync_status IN ('pending', 'retry')
      ORDER BY received_at ASC
      LIMIT ?`,
  ).bind(limit).all();
  for (const eventRow of (result?.results ?? [])) {
    await syncEvent(env, eventRow);
  }
}

async function readBodyLimited(request) {
  const reader = request.body?.getReader();
  if (!reader) return new Uint8Array();
  const chunks = [];
  let total = 0;
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > MAX_BODY_BYTES) {
      await reader.cancel();
      throw new Error("body_too_large");
    }
    chunks.push(value);
  }
  const body = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    body.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return body;
}

async function handleWebhook(request, env, ctx) {
  if (!env.DB) return json({ error: "durable_inbox_not_configured" }, 503);
  if (!env.RAZORPAY_WEBHOOK_SECRET) return json({ error: "webhook_secret_not_configured" }, 503);

  const eventId = request.headers.get("x-razorpay-event-id") ?? "";
  if (!EVENT_ID_RE.test(eventId)) return json({ error: "invalid_event_id" }, 400);

  let body;
  try {
    body = await readBodyLimited(request);
  } catch (error) {
    if (error.message === "body_too_large") return json({ error: "body_too_large" }, 413);
    return json({ error: "body_read_failed" }, 400);
  }

  const valid = await verifyRazorpaySignature(
    env.RAZORPAY_WEBHOOK_SECRET,
    body,
    request.headers.get("x-razorpay-signature") ?? "",
  );
  if (!valid) return json({ error: "invalid_signature" }, 401);

  let payload;
  try {
    const rawJson = new TextDecoder("utf-8", { fatal: true }).decode(body);
    assertNoDuplicateJsonKeys(rawJson);
    payload = JSON.parse(rawJson);
  } catch (error) {
    return json({ error: error?.message === "duplicate_json_key" ? "duplicate_json_key" : "invalid_json" }, 400);
  }
  if (!isObject(payload)) return json({ error: "invalid_payload" }, 400);

  let normalized;
  try {
    normalized = normalizeRazorpayEvent(payload.event, payload);
  } catch (error) {
    const allowed = new Set([
      "invalid_event_type", "invalid_entity", "invalid_entity_id",
      "invalid_payment_id", "invalid_status", "invalid_amount",
      "invalid_currency", "invalid_created_at", "invalid_receipt",
      "invalid_amount_refunded", "invalid_refund_status", "invalid_refund_id",
    ]);
    return json({ error: allowed.has(error.message) ? error.message : "invalid_entity" }, 400);
  }

  const eventRow = {
    event_id: eventId,
    event_type: payload.event,
    payload_sha256: await sha256Hex(body),
    outcome: normalized.outcome,
    reason_code: normalized.reason_code,
    observation_json: normalized.observation === null
      ? null
      : JSON.stringify(normalized.observation),
    received_at: new Date().toISOString(),
  };

  try {
    // This D1 commit is the acknowledgement boundary. No 2xx is returned before it.
    const recorded = await recordEvent(env, eventRow);
    if (recorded.inserted) {
      ctx?.waitUntil?.(syncEvent(env, eventRow));
    }
    if (recorded.status === "quarantined_conflict") {
      return json({ status: recorded.status, event_id: eventId, review_required: true }, 200);
    }
    return json({ status: recorded.status, event_id: eventId, financial_mutations_enabled: false }, 200);
  } catch {
    return json({ error: "durable_inbox_unavailable" }, 503);
  }
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === "/healthz") {
      return json({
        status: env.DB ? "ok" : "degraded",
        durable_inbox: Boolean(env.DB),
        sync_configured: Boolean(env.GHOSTCAP_EDGE_SYNC_SECRET),
        financial_mutations_enabled: false,
      }, env.DB ? 200 : 503);
    }
    if (request.method !== "POST" || url.pathname !== "/webhooks/razorpay") {
      return json({ error: "not_found" }, request.method === "POST" ? 404 : 405);
    }
    return handleWebhook(request, env, ctx);
  },

  async scheduled(_controller, env, ctx) {
    ctx.waitUntil(syncPending(env, 10));
  },
};
