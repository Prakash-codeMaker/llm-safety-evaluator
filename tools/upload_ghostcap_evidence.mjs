import { createHash } from "node:crypto";
import { readdir, readFile, lstat, writeFile } from "node:fs/promises";
import path from "node:path";
import { put } from "@vercel/blob";

const STORE_ID = "store_7W0yxO0HANX9gj0q";
const ROOT = path.resolve(process.env.GHOSTCAP_ARTIFACT_ROOT ?? "evidence-raw");
const ARCHIVE = path.resolve(process.env.GHOSTCAP_EVIDENCE_ARCHIVE ?? "");
const TOKEN = process.env.GHOSTCAP_BLOB_READ_WRITE_TOKEN;

function sha256(data) {
  return createHash("sha256").update(data).digest("hex");
}

function safeSegment(value, label) {
  const segment = String(value ?? "").trim().replace(/[^A-Za-z0-9._-]+/g, "-");
  if (!/^[A-Za-z0-9._-]{1,120}$/.test(segment) || segment === "." || segment === "..") {
    throw new Error(`Invalid ${label} in evidence metadata`);
  }
  return segment;
}

async function collectFiles(dir, relative = "") {
  const found = [];
  for (const entry of await readdir(dir, { withFileTypes: true })) {
    const absolute = path.join(dir, entry.name);
    const rel = relative ? `${relative}/${entry.name}` : entry.name;
    const stat = await lstat(absolute);
    if (stat.isSymbolicLink()) throw new Error(`Symlink rejected in evidence bundle: ${rel}`);
    if (stat.isDirectory()) {
      found.push(...await collectFiles(absolute, rel));
    } else if (stat.isFile()) {
      if (rel !== "evidence-manifest.json" && rel !== "evidence-manifest.sha256") {
        found.push(rel);
      }
    } else {
      throw new Error(`Unsupported file type in evidence bundle: ${rel}`);
    }
  }
  return found.sort();
}

async function verifyEvidenceManifest() {
  const manifestBytes = await readFile(path.join(ROOT, "evidence-manifest.json"));
  const digestLine = (await readFile(path.join(ROOT, "evidence-manifest.sha256"), "utf8")).trim();
  const manifestHash = sha256(manifestBytes);
  if (digestLine !== `${manifestHash}  evidence-manifest.json`) {
    throw new Error("Evidence manifest digest does not match its sidecar");
  }

  const manifest = JSON.parse(manifestBytes.toString("utf8"));
  if (manifest.schema_version !== "ghostcap-evidence-manifest-0.1" || !Array.isArray(manifest.files)) {
    throw new Error("Unsupported or malformed GHOSTCAP evidence manifest");
  }

  const expected = new Map();
  for (const item of manifest.files) {
    if (!item || typeof item.path !== "string" || item.path.startsWith("/") || item.path.split("/").some(part => part === ".." || part === ".")) {
      throw new Error("Unsafe or malformed path in evidence manifest");
    }
    if (expected.has(item.path)) throw new Error("Duplicate path in evidence manifest");
    expected.set(item.path, item);
  }

  const actualPaths = await collectFiles(ROOT);
  if (actualPaths.length !== expected.size || actualPaths.some(file => !expected.has(file))) {
    throw new Error("Evidence bundle file inventory differs from the manifest");
  }

  for (const relative of actualPaths) {
    const bytes = await readFile(path.join(ROOT, ...relative.split("/")));
    const item = expected.get(relative);
    if (bytes.length !== item.size_bytes || sha256(bytes) !== item.sha256) {
      throw new Error(`Evidence file hash/size mismatch: ${relative}`);
    }
  }
  return { manifestHash, manifest };
}

async function main() {
  if (!TOKEN) throw new Error("GHOSTCAP_BLOB_READ_WRITE_TOKEN is not configured");
  if (!ARCHIVE || !path.isAbsolute(ARCHIVE)) throw new Error("GHOSTCAP_EVIDENCE_ARCHIVE must be an absolute path");

  const { manifestHash, manifest } = await verifyEvidenceManifest();
  const runId = safeSegment(process.env.GITHUB_RUN_ID, "workflow run ID");
  const attempt = safeSegment(process.env.GITHUB_RUN_ATTEMPT ?? "1", "workflow attempt");
  let modelManifest = {};
  try {
    modelManifest = JSON.parse(await readFile(path.join(ROOT, "model-manifest.json"), "utf8"));
  } catch (error) {
    if (error?.code !== "ENOENT") throw new Error("Model manifest exists but is unreadable");
  }

  let commitMessage = "";
  if (process.env.GITHUB_EVENT_PATH) {
    try {
      const event = JSON.parse(await readFile(process.env.GITHUB_EVENT_PATH, "utf8"));
      commitMessage = event?.head_commit?.message ?? "";
    } catch {
      commitMessage = "";
    }
  }
  const pairMatch = commitMessage.match(/\[ghostcap-pair:([A-Za-z0-9._-]+)\]/);
  const inferredModel = commitMessage.includes("[ghostcap-run:llama]")
    ? "llama3.2:3b"
    : commitMessage.includes("[ghostcap-run:qwen]")
      ? "qwen3.5:4b"
      : "unknown";
  const pairId = safeSegment(modelManifest.pair_id ?? pairMatch?.[1] ?? `unpaired-${runId}`, "pair ID");
  const modelTag = String(modelManifest.model_tag ?? inferredModel);
  const modelTagPath = safeSegment(modelTag, "model tag");
  const modelDigest = modelManifest.model_digest ?? null;
  if (modelDigest !== null && !/^sha256:[a-f0-9]{64}$/i.test(String(modelDigest))) {
    throw new Error("Model digest is malformed");
  }

  const archiveBytes = await readFile(ARCHIVE);
  const archiveHash = sha256(archiveBytes);
  const basePath = `runs/${pairId}/${modelTagPath}/${runId}/attempt-${attempt}`;
  const archivePath = `${basePath}/${archiveHash}.zip`;
  const archiveBlob = await put(archivePath, archiveBytes, {
    access: "private",
    token: TOKEN,
    storeId: STORE_ID,
    addRandomSuffix: false,
    allowOverwrite: false,
    contentType: "application/zip",
    multipart: archiveBytes.length > 5 * 1024 * 1024,
  });

  let observerVerification = { status: "NOT_PRESENT" };
  const verificationPath = process.env.GHOSTCAP_OBSERVER_VERIFICATION_PATH;
  if (verificationPath) {
    try {
      const candidate = JSON.parse(await readFile(verificationPath, "utf8"));
      if (candidate.status !== "PASS") {
        throw new Error("Observer verification was not a PASS");
      }
      observerVerification = {
        status: "PASS",
        verified_event_count: candidate.verified_event_count ?? null,
        signer_key_id: candidate.signer_key_id ?? null,
        last_event_hash: candidate.last_event_hash ?? null,
        run_id: candidate.run_id ?? null,
        trust_anchor: candidate.trust_anchor ?? null,
      };
    } catch {
      throw new Error("Observer verification receipt is missing or invalid");
    }
  }

  const receipt = {
    schema_version: "ghostcap-remote-escrow-receipt-0.1",
    created_at_utc: new Date().toISOString(),
    observer_verification: observerVerification,
    pair_id: pairId,
    model_tag: modelTag,
    model_digest: modelDigest,
    workflow_run_id: runId,
    workflow_run_attempt: Number(attempt),
    git_commit_sha: process.env.GITHUB_SHA ?? null,
    evidence_manifest_sha256: manifestHash,
    evidence_archive_sha256: archiveHash,
    evidence_archive_size_bytes: archiveBytes.length,
    store_id: STORE_ID,
    access: "private",
    blob_pathname: archiveBlob.pathname,
    blob_etag: archiveBlob.etag ?? null,
    integrity_scope: "Private remote storage receipt for the uploaded archive. This is not a digital signature or independent attestation of runner execution.",
  };
  const receiptBytes = Buffer.from(JSON.stringify(receipt, null, 2) + "\n", "utf8");
  const receiptPath = `${basePath}/${archiveHash}.receipt.json`;
  const receiptBlob = await put(receiptPath, receiptBytes, {
    access: "private",
    token: TOKEN,
    storeId: STORE_ID,
    addRandomSuffix: false,
    allowOverwrite: false,
    contentType: "application/json",
  });

  const localReceipt = path.join(ROOT, "remote-escrow-receipt.json");
  await writeFile(localReceipt, JSON.stringify({
    ...receipt,
    blob_url: archiveBlob.url,
    receipt_blob_pathname: receiptBlob.pathname,
    receipt_blob_url: receiptBlob.url,
  }, null, 2) + "\n", { mode: 0o600 });

  const summary = [
    "## GHOSTCAP private evidence escrow",
    "- Status: **UPLOADED**",
    `- Pair: \`${pairId}\``,
    `- Model: \`${modelTag}\``,
    `- Workflow run: \`${runId}\` (attempt ${attempt})`,
    `- Archive SHA-256: \`${archiveHash}\``,
    `- Manifest SHA-256: \`${manifestHash}\``,
    `- Private Blob pathname: \`${archiveBlob.pathname}\``,
    `- Receipt pathname: \`${receiptBlob.pathname}\``,
    "- The agent execution job did not receive the Blob token.",
    "- Remote content hashes provide integrity checking; this receipt is not a signature or independent attestation.",
  ].join("\n") + "\n";
  if (process.env.GITHUB_STEP_SUMMARY) {
    const { appendFile } = await import("node:fs/promises");
    await appendFile(process.env.GITHUB_STEP_SUMMARY, summary, "utf8");
  }
  console.log(summary);
}

main().catch(error => {
  // Do not print SDK error text: it may contain request metadata or credentials.
  console.error(`GHOSTCAP private evidence upload failed (${error?.name ?? "Error"}). See the Actions step for a sanitized failure; credentials were not printed.`);
  process.exitCode = 1;
});
