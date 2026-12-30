import { createHash, createPrivateKey, createPublicKey, randomUUID, sign } from "node:crypto";
import { mkdir, writeFile } from "node:fs/promises";
import path from "node:path";
import { Sandbox } from "@vercel/sandbox";

const PRIVATE_B64 = process.env.GHOSTCAP_OBSERVER_PRIVATE_KEY_B64 ?? "";
const TRUSTED_PUBLIC_B64 = process.env.GHOSTCAP_OBSERVER_PUBLIC_KEY ?? "";
const VERCEL_TOKEN = process.env.VERCEL_TOKEN ?? "";
const VERCEL_TEAM_ID = process.env.VERCEL_TEAM_ID ?? "";
const VERCEL_PROJECT_ID = process.env.VERCEL_PROJECT_ID ?? "";
const RUN_ID = process.env.GITHUB_RUN_ID ?? "";
const SHA = process.env.GITHUB_SHA ?? "";
const OUT_DIR = path.resolve(process.env.GHOSTCAP_OBSERVER_OUT_DIR ?? "artifacts");
const EVENTS_PATH = path.join(OUT_DIR, "observer-events.jsonl");
const RESULT_PATH = path.join(OUT_DIR, "observer-run.json");
const PRIVATE_DER_PREFIX = Buffer.from("302e020100300506032b657004220420", "hex");

function sha256(bytes) {
  return createHash("sha256").update(bytes).digest("hex");
}

function canonicalize(value, location = "$") {
  if (Array.isArray(value)) {
    return value.map((item, index) => canonicalize(item, `${location}[${index}]`));
  }
  if (value && typeof value === "object") {
    const keys = Object.keys(value);
    if (keys.some((key) => !/^[\\x00-\\x7f]*$/.test(key))) {
      throw new Error(`Observer event object keys must be ASCII at ${location}`);
    }
    return Object.fromEntries(
      keys.sort().map((key) => [key, canonicalize(value[key], `${location}.${key}`)]),
    );
  }
  if (typeof value === "number" && !Number.isSafeInteger(value)) {
    throw new Error(`Observer event numbers must be safe integers at ${location}`);
  }
  if (value === undefined || typeof value === "function" || typeof value === "symbol" || typeof value === "bigint") {
    throw new Error(`Unsupported observer event value at ${location}`);
  }
  return value;
}

function canonicalJson(value) {
  return Buffer.from(JSON.stringify(canonicalize(value)), "utf8");
}

function createSigner() {
  const privateRaw = Buffer.from(PRIVATE_B64, "base64");
  const publicRaw = Buffer.from(TRUSTED_PUBLIC_B64, "base64");
  if (privateRaw.length !== 32 || publicRaw.length !== 32) {
    throw new Error("Observer private/public keys must be 32-byte raw Ed25519 keys");
  }
  const privateKey = createPrivateKey({
    key: Buffer.concat([PRIVATE_DER_PREFIX, privateRaw]),
    format: "der",
    type: "pkcs8",
  });
  const derivedPublicRaw = createPublicKey(privateKey).export({
    format: "der",
    type: "spki",
  }).subarray(-32);
  if (!derivedPublicRaw.equals(publicRaw)) {
    throw new Error("Observer private key does not match the separately configured public key");
  }
  return {
    privateKey,
    signerKeyId: sha256(publicRaw).slice(0, 32),
  };
}

function appendSignedEvent(events, signer, eventType, payload) {
  const previousHash = events.length ? events.at(-1).event_hash : null;
  const body = {
    schema_version: "ghostcap-observer-event-0.1",
    run_id: RUN_ID,
    seq: events.length,
    event_type: eventType,
    observed_at_utc: new Date().toISOString(),
    payload,
    previous_hash: previousHash,
    signer_key_id: signer.signerKeyId,
  };
  const eventHash = sha256(canonicalJson(body));
  const signature = sign(null, Buffer.from(eventHash, "hex"), signer.privateKey).toString("base64");
  const event = { ...body, event_hash: eventHash, signature };
  events.push(event);
  return event;
}

async function main() {
  if (!PRIVATE_B64 || !TRUSTED_PUBLIC_B64 || !VERCEL_TOKEN || !VERCEL_TEAM_ID || !VERCEL_PROJECT_ID || !RUN_ID || !SHA) {
    throw new Error("Required Vercel, observer-key or GitHub run identity inputs are missing");
  }
  await mkdir(OUT_DIR, { recursive: true });
  const signer = createSigner();
  const events = [];
  let sandbox;
  let sessionId = null;
  let resultRecord = {
    schema_version: "ghostcap-microvm-probe-0.1",
    run_id: RUN_ID,
    commit_sha: SHA,
    probe: "network-denied-firecracker-microvm",
    status: "FAILED",
  };
  let finalError = null;

  try {
    sandbox = await Sandbox.create({
      token: VERCEL_TOKEN,
      teamId: VERCEL_TEAM_ID,
      projectId: VERCEL_PROJECT_ID,
      image: "vercel/sandbox/node:24",
      resources: { vcpus: 1 },
      region: "bom1",
      timeout: 180_000,
      persistent: false,
      networkPolicy: { mode: "deny-all" },
      env: {},
      tags: {
        purpose: "ghostcap-microvm-observer-probe",
        runId: RUN_ID,
      },
    });

    const session = sandbox.currentSession();
    sessionId = session.sessionId;
    appendSignedEvent(events, signer, "sandbox.created", {
      session_id: session.sessionId,
      region: session.region,
      status: session.status,
      vcpus: session.vcpus,
      memory_mb: session.memory,
      requested_image: "vercel/sandbox/node:24",
      requested_network_policy: "deny-all",
      persistent: false,
      timeout_ms: 180_000,
    });

    const workerSource = [
      'import { mkdirSync, writeFileSync } from "node:fs";',
      'mkdirSync("/tmp/ghostcap", { recursive: true });',
      'writeFileSync("/tmp/ghostcap/result.txt", "GHOSTCAP_MICROVM_PROBE_OK\\n", { mode: 0o600 });',
      'console.log("GHOSTCAP_MICROVM_PROBE_COMPLETE");',
      "",
    ].join("\n");
    await sandbox.writeFiles([{
      path: "ghostcap-microvm-worker.mjs",
      content: Buffer.from(workerSource, "utf8"),
    }]);

    const commandId = randomUUID();
    appendSignedEvent(events, signer, "command.started", {
      command_id: commandId,
      executable: "node",
      arguments_sha256: sha256(Buffer.from("ghostcap-microvm-worker.mjs", "utf8")),
      working_directory: "sandbox-user-home",
    });

    const started = Date.now();
    const command = await sandbox.runCommand("node", ["ghostcap-microvm-worker.mjs"]);
    const stdout = await command.stdout();
    const stderr = await command.stderr();
    const durationMs = Date.now() - started;
    const output = await sandbox.readFileToBuffer({ path: "/tmp/ghostcap/result.txt" });
    if (command.exitCode !== 0) {
      throw new Error("Worker command returned a non-zero exit code");
    }
    if (!output || output.toString("utf8") !== "GHOSTCAP_MICROVM_PROBE_OK\n") {
      throw new Error("Supervisor could not verify the expected output file");
    }

    const outputHash = sha256(output);
    appendSignedEvent(events, signer, "command.completed", {
      command_id: commandId,
      provider_command_id: command.cmdId ?? null,
      exit_code: command.exitCode,
      duration_ms: durationMs,
      stdout_sha256: sha256(Buffer.from(stdout, "utf8")),
      stderr_sha256: sha256(Buffer.from(stderr, "utf8")),
    });
    appendSignedEvent(events, signer, "workspace.manifested", {
      files: [{
        path: "/tmp/ghostcap/result.txt",
        size_bytes: output.length,
        sha256: outputHash,
      }],
      observed_file_count: 1,
    });

    resultRecord = {
      ...resultRecord,
      status: "PASS",
      session_id: session.sessionId,
      region: session.region,
      requested_network_policy: "deny-all",
      worker_exit_code: command.exitCode,
      worker_duration_ms: durationMs,
      stdout_sha256: sha256(Buffer.from(stdout, "utf8")),
      stderr_sha256: sha256(Buffer.from(stderr, "utf8")),
      output_file_sha256: outputHash,
      observer_signer_key_id: signer.signerKeyId,
    };
  } catch (error) {
    finalError = error;
    appendSignedEvent(events, signer, "probe.failed", {
      error_name: error?.name ?? "Error",
      error_message: String(error?.message ?? "unknown").slice(0, 500),
    });
    resultRecord = {
      ...resultRecord,
      failure_type: error?.name ?? "Error",
      failure_message: String(error?.message ?? "unknown").slice(0, 500),
      observer_signer_key_id: signer.signerKeyId,
    };
  } finally {
    if (sandbox) {
      try {
        await sandbox.stop();
        appendSignedEvent(events, signer, "sandbox.stopped", {
          session_id: sessionId,
          stop_confirmed: true,
        });
      } catch (stopError) {
        appendSignedEvent(events, signer, "sandbox.stop_failed", {
          error_name: stopError?.name ?? "Error",
          error_message: String(stopError?.message ?? "unknown").slice(0, 300),
        });
        resultRecord = {
          ...resultRecord,
          status: "FAILED",
          failure_type: stopError?.name ?? "StopError",
          failure_message: "Sandbox stop could not be confirmed",
        };
        if (!finalError) finalError = stopError;
      }
    }
    await writeFile(EVENTS_PATH, events.map((event) => JSON.stringify(event)).join("\n") + "\n", {
      mode: 0o600,
    });
    await writeFile(RESULT_PATH, JSON.stringify(resultRecord, null, 2) + "\n", {
      mode: 0o600,
    });
  }

  if (finalError || resultRecord.status !== "PASS") {
    // Sanitized error only; never dump environment, SDK request headers or key material.
    console.error(`GHOSTCAP microVM probe failed: ${resultRecord.failure_type ?? "ProbeError"}`);
    process.exitCode = 1;
  } else {
    console.log(JSON.stringify({
      status: resultRecord.status,
      run_id: RUN_ID,
      session_id: resultRecord.session_id,
      observer_events: events.length,
      signer_key_id: signer.signerKeyId,
      output_file_sha256: resultRecord.output_file_sha256,
    }));
  }
}

main().catch((error) => {
  console.error(`GHOSTCAP microVM supervisor failed (${error?.name ?? "Error"}). No credentials were printed.`);
  process.exitCode = 1;
});
