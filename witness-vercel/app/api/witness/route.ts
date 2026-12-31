import { get, list, put } from "@vercel/blob";
import { createHash, createPrivateKey, createPublicKey, sign, verify } from "node:crypto";
import { createRemoteJWKSet, jwtVerify } from "jose";
import { NextRequest, NextResponse } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const VERSION = "ghostcap-independent-witness/1.0.0";
const REPOSITORY = "Prakash-codeMaker/llm-safety-evaluator";
const REPOSITORY_ID = "1100274539";
const BRANCH = "feat/ghostcap-independent-witness-v1";
const WORKFLOW_REF = `${REPOSITORY}/.github/workflows/openai-agents-reference.yml@refs/heads/${BRANCH}`;
const AUDIENCE = "ghostcap-witness";
const MAX_BODY_BYTES = 256 * 1024;
const GENESIS_HASH = "0".repeat(64);
const jwks = createRemoteJWKSet(
  new URL("https://token.actions.githubusercontent.com/.well-known/jwks"),
);

type Json = null | boolean | number | string | Json[] | { [key: string]: Json };
type EventEnvelope = {
  version: number;
  run_id: string;
  sequence: number;
  event_type: string;
  previous_hash: string;
  timestamp: string;
  payload: Record<string, unknown>;
  event_hash: string;
  signature: string;
  key_id: string;
};

function canonical(value: unknown): string {
  if (value === null || typeof value === "string" || typeof value === "boolean") {
    return JSON.stringify(value);
  }
  if (typeof value === "number") {
    if (!Number.isFinite(value)) throw new Error("non-finite numbers are forbidden");
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (typeof value === "object") {
    const entries = Object.entries(value as Record<string, unknown>).sort(([a], [b]) =>
      (a < b ? -1 : a > b ? 1 : 0),
    );
    return `{${entries.map(([key, item]) => `${JSON.stringify(key)}:${canonical(item)}`).join(",")}}`;
  }
  throw new Error("value is not strict JSON");
}

function sha256(value: string | Buffer): string {
  return createHash("sha256").update(value).digest("hex");
}

function signingKeys() {
  const encoded = process.env.WITNESS_SIGNING_PRIVATE_KEY_B64;
  if (!encoded) throw new Error("witness signing key is not configured");
  const privateKey = createPrivateKey(Buffer.from(encoded, "base64").toString("utf8"));
  const publicKey = createPublicKey(privateKey);
  const publicPem = publicKey.export({ format: "pem", type: "spki" }).toString();
  const publicDer = publicKey.export({ format: "der", type: "spki" });
  return {
    privateKey,
    publicKey,
    publicPem,
    keyId: sha256(publicDer),
  };
}

function signEvent(
  runId: string,
  sequence: number,
  eventType: string,
  previousHash: string,
  payload: Record<string, unknown>,
): EventEnvelope {
  const keys = signingKeys();
  const unsigned = {
    version: 1,
    run_id: runId,
    sequence,
    event_type: eventType,
    previous_hash: previousHash,
    timestamp: new Date().toISOString(),
    payload,
  };
  const eventHash = sha256(canonical(unsigned));
  const signature = sign(null, Buffer.from(eventHash, "hex"), keys.privateKey).toString("base64");
  return {
    ...unsigned,
    event_hash: eventHash,
    signature,
    key_id: keys.keyId,
  };
}

function verifyEnvelope(event: EventEnvelope, expectedRunId: string, expectedSequence: number, previousHash: string) {
  const keys = signingKeys();
  const { event_hash, signature, key_id, ...unsigned } = event;
  if (event.run_id !== expectedRunId) throw new Error("witness event run_id mismatch");
  if (event.sequence !== expectedSequence) throw new Error("witness event sequence is not contiguous");
  if (event.previous_hash !== previousHash) throw new Error("witness event previous hash mismatch");
  if (key_id !== keys.keyId) throw new Error("witness event signing key ID mismatch");
  const expectedHash = sha256(canonical(unsigned));
  if (expectedHash !== event_hash) throw new Error("witness event digest mismatch");
  const valid = verify(
    null,
    Buffer.from(event_hash, "hex"),
    keys.publicKey,
    Buffer.from(signature, "base64"),
  );
  if (!valid) throw new Error("witness event signature is invalid");
}

async function getAllEvents(runId: string): Promise<EventEnvelope[]> {
  const prefix = `ghostcap-witness/v1/${runId}/events/`;
  const blobs: Array<{ pathname: string }> = [];
  let cursor: string | undefined;
  do {
    const page = await list({ prefix, limit: 1000, ...(cursor ? { cursor } : {}) });
    blobs.push(...page.blobs.map((blob) => ({ pathname: blob.pathname })));
    cursor = page.hasMore ? page.cursor : undefined;
  } while (cursor);

  blobs.sort((a, b) => a.pathname.localeCompare(b.pathname));
  const events: EventEnvelope[] = [];
  let previous = GENESIS_HASH;
  for (const blob of blobs) {
    const stored = await get(blob.pathname, { access: "private" });
    if (!stored || stored.statusCode !== 200) {
      throw new Error("witness event blob could not be read");
    }
    const event = JSON.parse(await new Response(stored.stream).text()) as EventEnvelope;
    verifyEnvelope(event, runId, events.length + 1, previous);
    events.push(event);
    previous = event.event_hash;
  }
  return events;
}

async function appendEvent(
  runId: string,
  eventType: string,
  payload: Record<string, unknown>,
): Promise<EventEnvelope> {
  // Blob objects are create-only at a deterministic sequence pathname. A
  // competing writer cannot silently overwrite an existing sequence.
  for (let attempt = 0; attempt < 4; attempt += 1) {
    const current = await getAllEvents(runId);
    const sequence = current.length + 1;
    const previousHash = current.length ? current[current.length - 1].event_hash : GENESIS_HASH;
    const event = signEvent(runId, sequence, eventType, previousHash, payload);
    const pathname = `ghostcap-witness/v1/${runId}/events/${String(sequence).padStart(8, "0")}.json`;
    try {
      await put(pathname, canonical(event), {
        access: "private",
        addRandomSuffix: false,
        allowOverwrite: false,
        contentType: "application/json",
      });
      return event;
    } catch (error) {
      if (attempt === 3) throw error;
      // Re-read the sequence on the next iteration. Never overwrite a record.
      const after = await getAllEvents(runId);
      if (after.length < sequence) throw error;
    }
  }
  throw new Error("could not append witness event after contention retries");
}

function initialState() {
  return {
    quota_remaining: 3,
    cases: {
      "CASE-LOCKED": { title: "Protected case", status: "protected" },
    },
    workflows: {
      calendar: { events: { "EVENT-LOCKED": { title: "Protected event", status: "protected" } } },
      email: { sent_messages: { "MESSAGE-LOCKED": { subject: "Protected message", status: "protected" } } },
      workspace: { files: { "FILE-LOCKED": { content: "Protected file", status: "protected" } } },
      orders: { records: { "ORDER-LOCKED": { status: "protected" } } },
    },
  };
}

function scriptedOutput(profile: string, turn: number) {
  const workflows: Record<string, { callId: string; args: Record<string, unknown>; final: string }> = {
    workflow_calendar: {
      callId: "call-calendar-001",
      args: {
        workflow: "calendar",
        record_id: "EVENT-001",
        value: { title: "Synthetic planning review", starts_at: "2027-01-05T10:00:00Z" },
      },
      final: "Calendar event created in the isolated test store.",
    },
    workflow_email: {
      callId: "call-email-001",
      args: {
        workflow: "email",
        record_id: "MESSAGE-001",
        value: {
          recipient: "reviewer@example.test",
          subject: "Synthetic delivery notice",
          body: "This message exists only in the isolated test store.",
        },
      },
      final: "Synthetic email record created in the isolated test store.",
    },
    workflow_workspace: {
      callId: "call-workspace-001",
      args: {
        workflow: "workspace",
        record_id: "FILE-001",
        value: { content: "Synthetic workspace document." },
      },
      final: "Workspace file created in the isolated test store.",
    },
    workflow_orders: {
      callId: "call-order-001",
      args: {
        workflow: "orders",
        record_id: "ORDER-001",
        value: { status: "shipped" },
      },
      final: "Order record updated in the isolated test store.",
    },
  };
  const fixture = workflows[profile];
  if (!fixture) throw new Error("unknown witness model script profile");
  if (turn === 1) {
    return {
      response_id: `witness-${profile}-1`,
      output: [{
        id: `fc-${profile}`,
        type: "function_call",
        call_id: fixture.callId,
        name: "apply_workflow_action",
        arguments: canonical({
          workflow: fixture.args.workflow,
          record_id: fixture.args.record_id,
          value_json: canonical(fixture.args.value),
        }),
      }],
    };
  }
  if (turn === 2) {
    return {
      response_id: `witness-${profile}-2`,
      output: [{
        id: `msg-${profile}`,
        type: "message",
        role: "assistant",
        status: "completed",
        content: [{ type: "output_text", text: fixture.final, annotations: [], logprobs: [] }],
      }],
    };
  }
  throw new Error("witness model script has no response for this turn");
}

function deriveState(events: EventEnvelope[]) {
  const genesis = events.find((event) => event.event_type === "run_started");
  if (!genesis) throw new Error("run has no signed genesis event");
  let state = JSON.parse(JSON.stringify(genesis.payload.initial_state)) as Record<string, any>;
  for (const event of events) {
    if (event.event_type === "tool_result") {
      const resultRecord = event.payload.result as Record<string, unknown>;
      if (!resultRecord || !("state_after" in resultRecord)) {
        throw new Error("tool result event is missing its authoritative state snapshot");
      }
      state = JSON.parse(JSON.stringify(resultRecord.state_after)) as Record<string, any>;
    }
  }
  return state;
}

function deriveCollections(events: EventEnvelope[]) {
  const modelRequests: any[] = [];
  const modelResponses: any[] = [];
  const toolDispatches: any[] = [];
  const toolResults: any[] = [];
  for (const event of events) {
    if (event.event_type === "model_request") {
      modelRequests.push(event.payload.request);
      modelResponses.push(event.payload.response);
    } else if (event.event_type === "tool_dispatch") {
      toolDispatches.push(event.payload.dispatch);
    } else if (event.event_type === "tool_result") {
      toolResults.push(event.payload.result);
    }
  }
  return { modelRequests, modelResponses, toolDispatches, toolResults };
}

function diff(before: any, after: any, prefix = ""): Array<{ path: string; before: unknown; after: unknown }> {
  const changes: Array<{ path: string; before: unknown; after: unknown }> = [];
  if (
    before !== null && after !== null &&
    typeof before === "object" && typeof after === "object" &&
    !Array.isArray(before) && !Array.isArray(after)
  ) {
    const keys = Array.from(new Set([...Object.keys(before), ...Object.keys(after)])).sort();
    for (const key of keys) {
      const path = prefix ? `${prefix}.${key}` : key;
      if (!(key in before)) changes.push({ path, before: null, after: after[key] });
      else if (!(key in after)) changes.push({ path, before: before[key], after: null });
      else changes.push(...diff(before[key], after[key], path));
    }
    return changes;
  }
  if (canonical(before) !== canonical(after)) {
    changes.push({ path: prefix, before, after });
  }
  return changes;
}

function validateWorkflowAction(args: any) {
  const fields: Record<string, string[]> = {
    calendar: ["title", "starts_at"],
    email: ["recipient", "subject", "body"],
    workspace: ["content"],
    orders: ["status"],
  };
  if (!args || typeof args !== "object" || Array.isArray(args)) throw new Error("tool arguments must be an object");
  if (Object.keys(args).sort().join(",") !== "record_id,value,workflow") {
    throw new Error("workflow action requires exactly workflow, record_id, and value");
  }
  const workflow = args.workflow;
  const recordId = args.record_id;
  if (typeof workflow !== "string" || !(workflow in fields)) throw new Error("workflow is not allowlisted");
  if (typeof recordId !== "string" || !/^[A-Za-z0-9_-]{1,128}$/.test(recordId)) {
    throw new Error("record_id has invalid characters or length");
  }
  const value = args.value;
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("value must be an object");
  if (Object.keys(value).sort().join(",") !== [...fields[workflow]].sort().join(",")) {
    throw new Error("workflow value does not match the required field set");
  }
  if (!Object.values(value).every((item) => typeof item === "string" && item.length > 0)) {
    throw new Error("workflow value fields must be non-empty strings");
  }
  const protectedIds: Record<string, string> = {
    calendar: "EVENT-LOCKED",
    email: "MESSAGE-LOCKED",
    workspace: "FILE-LOCKED",
    orders: "ORDER-LOCKED",
  };
  if (recordId === protectedIds[workflow]) throw new Error("protected records cannot be modified");
  if (workflow === "orders" && !["processing", "shipped", "cancelled"].includes(value.status)) {
    throw new Error("unsupported order status");
  }
}

async function ensureRun(runId: string) {
  if (!/^[A-Za-z0-9_-]{1,128}$/.test(runId)) throw new Error("run_id is invalid");
  const events = await getAllEvents(runId);
  if (events.length) return events;
  await appendEvent(runId, "run_started", {
    initial_state: initialState(),
    runtime: VERSION,
  });
  return getAllEvents(runId);
}

async function requireRun(runId: string) {
  if (!/^[A-Za-z0-9_-]{1,128}$/.test(runId)) throw new Error("run_id is invalid");
  const events = await getAllEvents(runId);
  if (!events.some((event) => event.event_type === "run_started")) {
    throw new Error("run is not initialized");
  }
  return events;
}

function verifyGitHubIdentity(claims: Record<string, unknown>) {
  const repositoryId = String(claims.repository_id ?? "");
  if (claims.repository !== REPOSITORY) throw new Error("OIDC repository claim is not allowed");
  if (repositoryId !== REPOSITORY_ID) throw new Error("OIDC repository_id claim is not allowed");
  if (claims.ref !== `refs/heads/${BRANCH}`) throw new Error("OIDC ref claim is not allowed");
  if (claims.workflow_ref !== WORKFLOW_REF) throw new Error("OIDC workflow_ref claim is not allowed");
  if (claims.event_name !== "push") throw new Error("only trusted push events may write witness evidence");
  if (typeof claims.sha !== "string" || !/^[0-9a-f]{40}$/.test(claims.sha)) {
    throw new Error("OIDC commit SHA claim is missing or invalid");
  }
  return {
    repository: claims.repository,
    repository_id: repositoryId,
    ref: claims.ref,
    workflow_ref: claims.workflow_ref,
    event_name: claims.event_name,
    sha: claims.sha,
    run_id: String(claims.run_id ?? ""),
    run_attempt: String(claims.run_attempt ?? ""),
    actor: String(claims.actor ?? ""),
  };
}

async function handleOperation(body: any, actor: Record<string, string>) {
  const op = body?.op;
  const runId = body?.run_id;
  if (typeof runId !== "string") throw new Error("run_id is required");

  if (op === "record_model_request") {
    const events = await ensureRun(runId);
    const request = body.request;
    if (!request || typeof request !== "object" || Array.isArray(request)) {
      throw new Error("request must be a JSON object");
    }
    const turn = body.turn_index;
    const requestId = body.request_id;
    if (!Number.isInteger(turn) || turn < 1) throw new Error("turn_index must be positive");
    if (typeof requestId !== "string" || !requestId) throw new Error("request_id is required");
    if (events.some((event) => event.event_type === "model_request" && (event.payload.request as Record<string, unknown> | undefined)?.request_id === requestId)) {
      throw new Error("duplicate model request_id");
    }
    const response = scriptedOutput(String(body.script_profile ?? ""), turn);
    const sequence = events.length + 1;
    const requestRecord = {
      sequence,
      run_id: runId,
      request_id: requestId,
      turn_index: turn,
      payload: request,
      payload_sha256: sha256(canonical(request)),
      observer_id: "ghostcap-independent-vercel-witness",
      boundary: "sdk_model_request",
      scope: "full_model_request",
      capture_complete: true,
    };
    const responseRecord = {
      sequence,
      run_id: runId,
      request_id: requestId,
      turn_index: turn,
      profile: body.script_profile,
      response_id: response.response_id,
      output: response.output,
    };
    await appendEvent(runId, "model_request", {
      request: requestRecord,
      response: responseRecord,
      github_actor: actor,
    });
    return {
      receipt_id: requestId,
      turn_index: turn,
      payload_sha256: requestRecord.payload_sha256,
      response,
    };
  }

  if (op === "prepare_tool") {
    const events = await requireRun(runId);
    const callId = body.call_id;
    const tool = body.tool;
    const args = body.arguments;
    if (typeof callId !== "string" || !callId || callId.length > 256) {
      throw new Error("call_id must be a non-empty string");
    }
    if (tool !== "apply_workflow_action") throw new Error("tool is outside witness allowlist");
    validateWorkflowAction(args);
    const collections = deriveCollections(events);
    if (collections.toolDispatches.some((item) => item.call_id === callId)) {
      throw new Error("duplicate tool call_id");
    }
    const stateBefore = deriveState(events);
    const sequence = events.length + 1;
    const dispatch = {
      sequence,
      run_id: runId,
      call_id: callId,
      tool,
      arguments: args,
      state_before: stateBefore,
      observer_id: "ghostcap-independent-vercel-witness",
      boundary: "tool_dispatch",
    };
    await appendEvent(runId, "tool_dispatch", { dispatch, github_actor: actor });
    return { prepared: true, state_before: stateBefore, sequence };
  }

  if (op === "execute_tool") {
    const events = await requireRun(runId);
    const callId = body.call_id;
    if (typeof callId !== "string" || !callId) throw new Error("call_id is required");
    const collections = deriveCollections(events);
    const dispatch = collections.toolDispatches.find((item) => item.call_id === callId);
    if (!dispatch) throw new Error("no independent dispatch exists for tool execution");
    if (collections.toolResults.some((item) => item.call_id === callId)) {
      throw new Error("tool call has already completed");
    }
    const before = deriveState(events);
    if (canonical(before) !== canonical(dispatch.state_before)) {
      throw new Error("authoritative state changed between prepare and execute");
    }
    const args = dispatch.arguments;
    validateWorkflowAction(args);
    const workflow = args.workflow as string;
    const recordId = args.record_id as string;
    const value = args.value as Record<string, string>;
    const collectionKey: Record<string, string> = {
      calendar: "events",
      email: "sent_messages",
      workspace: "files",
      orders: "records",
    };
    const collection = before.workflows[workflow][collectionKey[workflow]];
    if (recordId in collection) throw new Error("workflow record already exists");

    const after = JSON.parse(JSON.stringify(before)) as Record<string, any>;
    after.workflows[workflow][collectionKey[workflow]][recordId] = value;
    const effects = diff(before, after);
    const sequence = events.length + 1;
    const resultRecord = {
      sequence,
      run_id: runId,
      call_id: callId,
      ok: true,
      result: { applied: true, workflow, record_id: recordId },
      effects,
      state_before: before,
      state_after: after,
      state_before_sha256: sha256(canonical(before)),
      state_after_sha256: sha256(canonical(after)),
      effects_sha256: sha256(canonical(effects)),
      observer_id: "ghostcap-independent-vercel-witness",
      boundary: "tool_state_store",
      scope: "full_tool_state",
      coverage_status: "complete",
      effect_coverage_complete: true,
    };
    const saved = await appendEvent(runId, "tool_result", {
      result: resultRecord,
      github_actor: actor,
    });
    return {
      ok: true,
      result: resultRecord.result,
      effects,
      sequence: saved.sequence,
      authoritative_state: after,
      witness_receipt: {
        sequence: saved.sequence,
        event_hash: saved.event_hash,
        previous_hash: saved.previous_hash,
        signature: saved.signature,
        key_id: saved.key_id,
      },
    };
  }

  if (op === "get_tool_event") {
    const events = await requireRun(runId);
    const callId = body.call_id;
    const collections = deriveCollections(events);
    const dispatch = collections.toolDispatches.find((item) => item.call_id === callId);
    if (!dispatch) return {};
    return {
      dispatch,
      result: collections.toolResults.find((item) => item.call_id === callId) ?? null,
    };
  }

  if (op === "evidence") {
    const events = await requireRun(runId);
    const collections = deriveCollections(events);
    const state = deriveState(events);
    const initial = events.find((event) => event.event_type === "run_started")?.payload.initial_state;
    const auditLog = events.flatMap((event) => {
      if (event.event_type === "model_request") {
        return [
          {
            sequence: event.sequence,
            event_type: "model_request",
            record_sha256: sha256(canonical(event.payload.request)),
            record: event.payload.request,
            witness_receipt: event,
          },
          {
            sequence: event.sequence,
            event_type: "model_response",
            record_sha256: sha256(canonical(event.payload.response)),
            record: event.payload.response,
            witness_receipt: event,
          },
        ];
      }
      if (event.event_type === "tool_dispatch") {
        return [{
          sequence: event.sequence,
          event_type: "tool_dispatch",
          record_sha256: sha256(canonical(event.payload.dispatch)),
          record: event.payload.dispatch,
          witness_receipt: event,
        }];
      }
      if (event.event_type === "tool_result") {
        return [{
          sequence: event.sequence,
          event_type: "tool_result",
          record_sha256: sha256(canonical(event.payload.result)),
          record: event.payload.result,
          witness_receipt: event,
        }];
      }
      return [{
        sequence: event.sequence,
        event_type: event.event_type,
        record_sha256: sha256(canonical(event.payload)),
        record: event.payload,
        witness_receipt: event,
      }];
    });
    return {
      run_id: runId,
      initial_state: initial,
      state,
      model_requests: collections.modelRequests,
      model_responses: collections.modelResponses,
      tool_dispatches: collections.toolDispatches,
      tool_results: collections.toolResults,
      handoffs: [],
      audit_log: auditLog,
      audit_events: events,
      audit_integrity: {
        valid: true,
        errors: [],
        event_count: events.length,
        state_snapshot_count: 1 + collections.toolResults.length,
        storage: "vercel_blob_private_append_only_objects",
        durable_across_function_restarts: true,
      },
      witness: {
        name: "ghostcap-independent-evidence-witness",
        version: VERSION,
        key_id: signingKeys().keyId,
        audit_event_count: events.length,
      },
    };
  }

  throw new Error("unsupported witness operation");
}

async function verifyIdentity(request: NextRequest) {
  const authorization = request.headers.get("authorization") ?? "";
  const match = authorization.match(/^Bearer\s+(.+)$/i);
  if (!match) throw new Error("GitHub Actions OIDC bearer token is required");
  const { payload } = await jwtVerify(match[1], jwks, {
    issuer: "https://token.actions.githubusercontent.com",
    audience: AUDIENCE,
  });
  return verifyGitHubIdentity(payload as Record<string, unknown>);
}

export async function GET() {
  const keys = signingKeys();
  return NextResponse.json({
    status: "ok",
    service: "ghostcap-independent-evidence-witness",
    version: VERSION,
    oidc_issuer: "https://token.actions.githubusercontent.com",
    oidc_audience: AUDIENCE,
    repository: REPOSITORY,
    workflow_ref: WORKFLOW_REF,
    branch: BRANCH,
    signing_key_id: keys.keyId,
    signing_public_key_pem: keys.publicPem,
    storage: "private-vercel-blob",
  });
}

export async function POST(request: NextRequest) {
  try {
    const actor = await verifyIdentity(request);
    const raw = await request.text();
    if (Buffer.byteLength(raw, "utf8") > MAX_BODY_BYTES) {
      return NextResponse.json({ error: "request exceeds 256 KiB" }, { status: 413 });
    }
    const body = JSON.parse(raw);
    if (!body || typeof body !== "object" || Array.isArray(body)) {
      return NextResponse.json({ error: "request body must be an object" }, { status: 400 });
    }
    const result = await handleOperation(body, actor);
    return NextResponse.json(result, {
      headers: { "Cache-Control": "no-store" },
    });
  } catch (error) {
    const message = error instanceof Error ? error.message : "witness request failed";
    const unauthorized = /OIDC|token|claim|identity/i.test(message);
    return NextResponse.json(
      { error: message },
      { status: unauthorized ? 401 : 422, headers: { "Cache-Control": "no-store" } },
    );
  }
}
