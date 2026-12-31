# GHOSTCAP Live Runtime v5 — rotated and bounded pilot

**Status:** prepared; no v5 provider request has been made yet.

## Key rotation and verification hardening

A follow-up inspection decoded the v4 Rekor `hashedrekord` `publicKey.content` field and confirmed it contains a PEM **public key**, not private key material. The earlier interpretation as a private-key exposure was incorrect. The old key was therefore not shown to be compromised by that Rekor entry. A fresh ECDSA-P256 key pair was nevertheless generated for v5 as defense-in-depth while the verifier and checkpoint format were hardened.

The v5 pilot uses a fresh ECDSA-P256 key pair:
- Public key is pinned in `integrations/openai_agents_sdk_reference/witness_client.py`.
- Private PEM is stored only as a sensitive Vercel preview environment variable, branch-restricted to `feat/ghostcap-independent-witness-v1`.
- The Vercel route verifies that the private key derives the pinned public key before writing a Rekor entry.
- CI tests generate ephemeral keys. A separate immutable public Rekor-entry fixture contains only the historical PEM public key, signature, and inclusion proof; its public-key field was decoded and checked before committing.

The Python client now cryptographically verifies:
1. GHOSTCAP's ECDSA signature over the checkpoint.
2. The Rekor v1 signed-entry timestamp (SET) using Sigstore's pinned production Rekor ECDSA key.
3. The Rekor signed checkpoint note and its signature.
4. The RFC 6962 leaf hash, shard-local index, Merkle audit path, tree size and root hash.
5. The Rekor log identity and global index separately from the shard-local proof index.

## v5 live test envelope

- One Groq inference at `openai/gpt-oss-20b`.
- Maximum 128 completion tokens.
- One forced function tool: `apply_workflow_action`.
- Only a single fixed synthetic calendar record is accepted.
- Second Agents SDK turn is a local deterministic finalizer; no second model call.
- The Vercel one-shot marker is new for v5 and create-only.
- A provider response receipt including usage and returned tool proposal is appended before tool-argument validation, so rejected proposals remain auditable.
- The live workflow can run only on a push whose commit title explicitly requests the v5 pilot, and only after the baseline suite, v3 witness suite and Next.js build pass.

No v5 provider request is triggered by the preparation commit. The live job remains disabled until the deployed Vercel and Render services are verified.

## Validation

The Rekor verifier has generated-key tests for:
- valid signed entry timestamp, signed checkpoint and Merkle inclusion;
- a multi-level seven-leaf Merkle path with a nonzero shard-local index;
- tampered SET, Merkle sibling, checkpoint origin, entry UUID, Rekor log identity and untrusted anchor key.

All model and tool actions remain synthetic; no external calendar is accessed.

## Current deployment and CI status (2026-12-31)

- Latest preparation commit: `201cbb5104ba11c69e846052550ff815dd077caa`.
- CI run [52926790996](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52926790996) passed: reference suite, v3 independent-witness run, Next.js build, and all 15 remote-witness cryptographic tests.
- The 15 tests include a real public Rekor entry fixture, a seven-leaf RFC 6962 proof test, and rejection tests for tampered SET, checkpoint, path, UUID, log identity and anchor key.
- The new multi-level proof test exercises a seven-leaf tree and nonzero shard-local index.
- Render deployment `dep-dcr0g9brjlhs73ce13u0` is live. Its health endpoint reports the Groq credential and v5 authorization token present, 128 completion-token cap, one-request process quota, and synthetic-calendar-only tool allowlist.
- The corresponding Vercel route is **not deployed**. Vercel returned HTTP 402 `api-deployments-free-per-day` with `retryAfter=86400` (24 hours). The latest ready deployment still points to an older commit (`945e3b00e8255e372143e1833a577fec7237fcfe`), not this v5 preparation commit. The deployment limit must reset or the account owner must resolve the billing/plan restriction; no plan change was made.
- The v5 live workflow job remains disabled. No v5 model request has been made and the new one-shot marker remains unused. Do not enable the job until the v5 Vercel route, rotated ECDSA signer, and Render readiness have all been verified together.

## Rekor key-field verification and rotation

The v4 Rekor `hashedrekord` record's `publicKey.content` decodes to a PEM **public key**, as required by the Rekor format. It does not contain private-key material; the earlier interpretation as a private-key exposure was incorrect. The old ECDSA key was rotated for v5 as defense-in-depth while proof verification was strengthened. The historical entry remains append-only and is still valid evidence for the old public key; it is not the key used for new v5 checkpoints. The re-added regression fixture contains only the historical public Rekor record, its public key, signature and inclusion proof—not a private key.

