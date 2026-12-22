# GHOSTCAP Independent Evidence Network

**Status:** local transparency-log and independent-witness foundation / alpha. Portable evidence bundles, verifier-signed receipts, signed checkpoints, Merkle inclusion/consistency proofs and local witness acceptance are implemented in PR #38. Network transport, a shared registry and multi-node consensus are not implemented.

## 1. Objective

The Independent Evidence Network is a proposed way for separate organizations to evaluate the same signed agent-run evidence and publish portable attestations of their findings. It separates three statements that must not be conflated:

1. **Capture provenance:** a capture signer signed a particular contract, trace, run ID and (when configured) state snapshots.
2. **Evaluation outcome:** a verifier ran a specific GHOSTCAP evaluator and task contract against that evidence and obtained a particular result.
3. **External action truth:** the real-world system actually performed the actions represented by the trace.

The first two can be cryptographically bound to evidence and software outputs. They do not, by themselves, establish the third. Real-world action truth requires independent authoritative observations such as provider audit records, transaction receipts, signed API responses or other separately controlled evidence.

## 2. Roles and trust domains

| Role | Key / authority | Responsibility |
|---|---|---|
| Agent runtime | No capture-signing authority | Emits instrumented events; must not control the capture private key |
| Capture service | Capture Ed25519 private key | Allocates run ID, records events and signs sealed evidence |
| Evidence verifier | Independent verifier Ed25519 private key | Checks the bundle and signs a receipt describing its result |
| Receipt consumer | Pinned verifier public keys and expected run ID | Authenticates a verifier's receipt; may independently re-run the evidence |
| Future registry | Separately governed append-only log key | Would publish receipt inclusion/checkpoint evidence; not part of this implementation |

The capture signer and verifier must be separate trust domains for the second signature to add meaningful independent assurance. If one operator controls both keys and both processes, the two signatures do not provide organizational independence.

## 3. Implemented portable workflow

The evidence bundle is an offline directory containing:

- manifest.json
- contract.json
- trace.json
- initial_state.json
- final_state.json
- trace_signature.json

The manifest maps each required evidence filename to the SHA-256 digest of its exact bytes. It is an integrity index only. The verifier does not accept a public key or expected run ID from the bundle as a trust anchor.

The verifier requires the run ID from trusted run control and capture-service public key(s) from an independently maintained trust store. It checks the manifest and file digests, binds the contract/run identity, verifies the capture signature and re-runs the deterministic scorer.

### 3.1 Verifier-signed receipt

After bundle verification, ghostcap-verify-bundle can issue ghostcap.verification-receipt.v1. The receipt signs a canonical JSON payload containing:

- receipt schema and Ed25519 algorithm;
- verifier key ID;
- run ID and task ID;
- exact manifest digest and all five evidence-file digests;
- SHA-256 of the complete verification report;
- strict pass/fail and capture-signature verification outcomes;
- capture signer key ID and evaluator schema version;
- verifier-local issued_at timestamp.

The verifier private key is supplied out of band through a protected file and must not be the capture-service key. The receipt contains no raw trace, tool arguments, tool results or state snapshots.

A third party can authenticate the receipt with ghostcap-verify-receipt, a verifier public key it independently trusts and the independently obtained expected run ID. Supplying the expected manifest digest additionally pins the receipt to a particular bundle manifest. A valid receipt signature authenticates the verifier's assertion; it does not prove that the verifier host was uncompromised or that the result is correct. The report digest allows a separately retained report to be matched to the receipt.

### 3.2 Clock and timestamp boundary

issued_at is generated using the verifier machine's local clock. The receipt format does not provide trusted timestamping, clock attestation, revocation-at-time semantics or proof that the private key was uncompromised at the stated time. Do not use this field alone to prove when verification occurred. A future registry should provide signed, append-only inclusion checkpoints with externally witnessed consistency proofs; trusted timestamping can be evaluated separately.

## 4. Independent verifier operation

A verifier organization should:

1. Receive the evidence bundle and obtain the expected run ID through a channel independent of the bundle.
2. Obtain and pin the capture public key through its own key-distribution process.
3. Verify the bundle offline and preserve the JSON verification report.
4. Issue a receipt using a verifier-only Ed25519 key held in its own security boundary.
5. Distribute the receipt, report and manifest under its evidence-retention policy.
6. Publish the verifier public key and key lifecycle/revocation process to intended receipt consumers.

A receipt consumer should pin the verifier public key independently. For stronger assurance, the consumer should also obtain the original bundle, run GHOSTCAP independently and compare the report and bundle hashes. Receipt verification without the original bundle authenticates only the signed verifier statement.

## 5. Receipt lifecycle and rotation

Verifier key IDs are stable identifiers and must never be reused for different key material. Publish new verifier public keys before use. During a controlled rotation, recipients may temporarily trust both old and new verifier keys. Revoke a key by removing its key ID from each recipient's trust store and recording the effective revocation policy out of band.

A receipt remains cryptographically verifiable under the old public key after key revocation. Whether an old receipt remains acceptable is a policy decision that must consider the incident window and the absence of trusted timestamping. Do not assume the receipt's local issued_at proves it was signed before a compromise.

## 6. Implemented transparency-log foundation

The current branch adds a local SQLite receipt log. It accepts only verifier receipts that pass Ed25519 verification against caller-pinned verifier keys and an independently supplied expected run ID. Exact duplicate receipts are rejected. Log leaf and checkpoint rows have database triggers that reject update/delete statements.

Merkle leaf hashes use SHA-256 over a 0x00 domain byte plus canonical receipt bytes; internal nodes use SHA-256 over a 0x01 domain byte plus their two child hashes. The module can create and verify inclusion paths and append-only consistency paths. A signed checkpoint binds a log ID, key ID, tree size, root hash and local issue timestamp.

An independent witness maintains a separate SQLite history. It verifies the log's checkpoint signature and, after its first accepted checkpoint, requires a valid consistency proof from its last accepted tree head. It refuses rollback and conflicting roots at the same tree size, then signs a witness statement binding the exact checkpoint digest and previous observed head. Recipients verify both the log checkpoint and witness statement using independently pinned keys.

These are library/CLI primitives for controlled pilots. The local database is not a network service. The witness can only detect equivocation for clients that consult it and whose witness database has retained its state.

## 7. What is not implemented

This PR does **not** implement a live network or registry. In particular, there is no:

- node discovery, peer identity service, registry discovery or automatic receipt exchange between independent registry instances;
- publicly operated shared registry or hosted transparency service;
- multi-witness quorum, witness gossip, split-view monitoring across separate witness operators, or automatic disagreement resolution;
- quorum consensus, reputation scoring or automatic disagreement resolution;
- trusted timestamp authority;
- multi-registry synchronization, peer discovery or witness gossip;
- built-in TLS termination/mTLS or an external identity-provider integration;
- dynamic organization enrollment, credential issuance/rotation endpoints or per-organization signing-key revocation API;
- hosted highly available service or automated dispute resolution.

The current implementation includes a single-endpoint HTTP API for controlled cross-organization receipt exchange. `ghostcap-verify-inclusion` validates a receipt path against a pinned signed checkpoint; `ghostcap-verify-consistency` validates append-only growth between two pinned signed checkpoints. Multiple independent registry instances do not yet discover, synchronize or exchange records automatically.

## 8. Proposed staged network roadmap

### Stage A — Portable verification and receipts (implemented in this PR)

- Bundle format and deterministic digest checks.
- Offline signature and run-ID verification.
- Signed verifier receipt bound to exact bundle and report hashes.
- Separate commands to issue and verify receipts.
- Regression tests for modified files, wrong run IDs, unknown keys, receipt tampering, replay against a different manifest and bundle mutation between scoring and receipt issuance.

### Stage B — Local append-only transparency log and witnesses (core primitives implemented; federation remains open)

- Define a canonical receipt record envelope and registry identity policy. (The log currently stores authenticated canonical verifier receipts; a cross-organization registry identity policy remains open.)
- Add an append-only receipt log with sequence numbers. (Local SQLite implementation added.)
- Publish signed checkpoints and Merkle inclusion proofs. (Signed tree heads and proof generation/verification added.)
- Require independent witnesses to retain and compare checkpoints to detect equivocation. (A local persistent witness flow is added; independent operators still need a distribution/gossip process.)
- Define retention, privacy, deletion exceptions and incident procedures before accepting customer evidence. (Not yet implemented as an operational service.)

The code implements local SQLite receipts, signed checkpoints, inclusion and consistency paths, and a persistent witness acceptance flow. A hosted transparency service, multi-witness quorum, witness gossip and registry operations are still future work.

### Stage C — Cross-organization verification (single-endpoint alpha API implemented; multi-registry federation remains open)

- Build a documented submission/retrieval API around the portable format. (Implemented in `ghostcap-federation`.)
- Require explicit organization identity, access control, rate limits and replay protection. (Static organization bearer credentials, verifier-key assignment, scoped reads, SQLite-backed per-organization request windows and atomic idempotency are implemented.)
- Allow separate verifier implementations to submit signed receipts. (Only receipts signed by verifier keys explicitly assigned to the authenticated organization are accepted.)
- Return signed checkpoints and Merkle inclusion proofs with receipt retrieval so clients can independently verify log inclusion.
- Keep disagreements visible; do not convert a count of passing receipts into a safety guarantee.

The current API is one configured registry endpoint. Organization enrollment and credential lifecycle APIs, peer discovery, automatic replication between registries, multi-registry conflict resolution and witness gossip remain future work.

### Stage D — Evidence-backed external action corroboration

- Add adapters for authoritative provider-side audit records and transaction receipts.
- Bind external records to the same run/task context with explicit source identity and timestamp semantics.
- Report corroboration coverage and gaps separately from trace-contract success.
- Never infer external truth solely from multiple verifiers re-scoring the same capture trace.

Each stage requires a separate threat model and interoperability review. No stage should silently expand the claim made by the underlying evidence.

## 9. Security and privacy invariants

- A bundle or receipt cannot nominate its own trusted public key or expected run ID.
- Capture and verifier private keys are distinct and independently controlled.
- The receipt binds the exact bundle manifest, evidence-file digests and verification-report digest.
- A receipt signature proves key possession and payload integrity, not truthfulness or independence of the signer.
- A valid verifier receipt can record either a passing or failing outcome.
- Public receipts should omit raw tool arguments, results, prompts, state snapshots, credentials and personal data.
- Hashes and task/run identifiers can still be linkable metadata; publish them only under an explicit disclosure policy.
- Unknown or revoked key IDs fail closed at verification time.
- A registry, if later added, must not silently rewrite, delete or conceal conflicting receipts.

## 10. Release boundary

GHOSTCAP remains an alpha evaluation toolkit. This protocol foundation is suitable for controlled experiments between trusted reviewers, not a production compliance registry, safety certification, decentralized consensus system or proof of real-world action execution. The next engineering gate is a separately reviewed transparency-log design and independent verifier interoperability tests.
