import { createHash, createPrivateKey, createPublicKey, sign } from "node:crypto";
import { writeFile } from "node:fs/promises";

const RUN_ID = process.env.GITHUB_RUN_ID ?? "observer-interop-local";
const OUT = process.env.GHOSTCAP_INTEROP_OUT ?? "/tmp/ghostcap-observer-interop";
const rawPrivate = Buffer.alloc(32, 0x11); // Public, deterministic test-only key; never a production key.
const pkcs8Prefix = Buffer.from("302e020100300506032b657004220420", "hex");
const privateKey = createPrivateKey({
  key: Buffer.concat([pkcs8Prefix, rawPrivate]),
  format: "der",
  type: "pkcs8",
});
const publicDer = createPublicKey(privateKey).export({ format: "der", type: "spki" });
const publicRaw = publicDer.subarray(-32);
const publicKeyB64 = publicRaw.toString("base64");
const signerKeyId = createHash("sha256").update(publicRaw).digest("hex").slice(0, 32);

function canonicalize(value) {
  if (Array.isArray(value)) return value.map(canonicalize);
  if (value && typeof value === "object") {
    const keys = Object.keys(value);
    if (keys.some((key) => !/^[\x00-\x7f]*$/.test(key))) throw new Error("non-ASCII test key");
    return Object.fromEntries(keys.sort().map((key) => [key, canonicalize(value[key])]));
  }
  if (typeof value === "number" && !Number.isSafeInteger(value)) throw new Error("non-integer test value");
  return value;
}

function canonicalJson(value) {
  return Buffer.from(JSON.stringify(canonicalize(value)), "utf8");
}

const events = [];
function append(eventType, payload, timestamp) {
  const body = {
    schema_version: "ghostcap-observer-event-0.1",
    run_id: RUN_ID,
    seq: events.length,
    event_type: eventType,
    observed_at_utc: timestamp,
    payload,
    previous_hash: events.length ? events.at(-1).event_hash : null,
    signer_key_id: signerKeyId,
  };
  const eventHash = createHash("sha256").update(canonicalJson(body)).digest("hex");
  const signature = sign(null, Buffer.from(eventHash, "hex"), privateKey).toString("base64");
  events.push({ ...body, event_hash: eventHash, signature });
}

append("probe.started", {
  command_id: "interop-001",
  elapsed_ms: 0,
  greeting: "नमस्ते — GHOSTCAP",
  policy: "deny-all",
}, "2026-12-30T12:00:00.000Z");
append("command.completed", {
  command_id: "interop-001",
  elapsed_ms: 12345,
  exit_code: 0,
  output_sha256: "a".repeat(64),
}, "2026-12-30T12:00:12.345Z");

await writeFile(`${OUT}.jsonl`, events.map((event) => JSON.stringify(event)).join("\n") + "\n");
await writeFile(`${OUT}.pub`, publicKeyB64 + "\n");
console.log(JSON.stringify({ status: "created", event_count: events.length, signer_key_id: signerKeyId }));
