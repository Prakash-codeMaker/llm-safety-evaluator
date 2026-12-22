# GHOSTCAP Independent Evidence Network

**Status:** local transparency-log and independent-witness foundation / alpha. Portable evidence bundles, verifier-signed receipts, signed checkpoints, Merkle inclusion/consistency proofs and local witness acceptance are implemented in PR #38. Network transport, a shared registry and multi-node consensus are not implemented.

For a focused review of the external-attestation verifier and persistent replay-store threat model, see the [independent review packet](GHOSTCAP_EXTERNAL_ATTESTATION_REVIEW_PACKET.md).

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

This PR implements a single configured HTTP API for controlled cross-organization receipt exchange, but it does **not** implement a decentralized or multi-registry network. In particular, there is no:

- node discovery, registry discovery or automatic receipt exchange between independent registry instances;
- publicly operated shared registry or hosted, highly available transparency service;
- multi-witness quorum, witness gossip or split-view monitoring across separate witness operators;
- consensus, reputation scoring or automatic disagreement resolution;
- trusted timestamp authority;
- built-in TLS termination/mTLS or external identity-provider integration;
- dynamic organization enrollment, credential issuance/rotation endpoints or per-organization signing-key revocation API.

The API requires static organization bearer credentials and verifier public-key assignments supplied out of band. Remote deployments must place it behind a TLS/mTLS reverse proxy. `ghostcap-verify-inclusion` validates a receipt path against a pinned signed checkpoint; `ghostcap-verify-consistency` validates append-only growth between two pinned signed checkpoints. Multiple independent registry instances do not yet discover, synchronize or exchange records automatically.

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

**Stage D1 protocol foundation implemented in this branch:** a generic signed
attestation envelope, independent issuer/source trust configuration, strict
run/task/action binding, evidence-digest verification, caller-supplied replay
checks, and a corroboration report that cannot alter `strict_success`.

**Stage D2 Stripe refund adapter implemented in this branch:** a read-only
Stripe Connect path retrieves a caller-pinned connected account and an existing
refund, validates the provider response, binds it to the GHOSTCAP run/task/action,
and signs a separately verified external attestation. The integration has
mock-transport regression coverage; a live test-mode account run remains an
operational validation step. Never infer external truth solely from multiple
verifiers re-scoring the same capture trace.

Each stage requires a separate threat model and interoperability review. No stage should silently expand the claim made by the underlying evidence.

## 9. Stage D1 — signed external-action attestations

The current branch adds a generic, offline Ed25519 attestation protocol in
`ghostcap_v06/external_attestations.py`. This is the protocol/verification
foundation for Stage D, not a live payment, calendar, commerce or cloud-provider
adapter. A real adapter must obtain records from an authoritative provider-side
audit/export/API under a separately reviewed credential and trust model. The
Stripe D2 adapter is one provider-specific implementation of this boundary.

Each package contains an `attestation` envelope and an `evidence` JSON object.
The signed envelope binds:

- issuer ID and key ID, plus a caller-configured allow-list of source systems
  that issuer is authorized to attest;
- stable attestation and source-record IDs;
- the independently expected run ID, task ID and action ID;
- source timestamp and its explicit semantics
  (`provider_event_time`, `provider_record_time`,
  `auditor_observation_time` or `unknown`);
- a normalized external outcome (`succeeded`, `failed`, `rejected`,
  `pending`, `canceled`, `reversed` or `unknown`);
- SHA-256 of the exact canonical strict-JSON evidence object; and
- issuer-local `issued_at`, which is not a trusted timestamp.

Verification requires both (1) issuer public keys pinned out of band and
(2) an explicit issuer-to-source-system allow-list. The expected run, task and
action IDs are separately supplied by the caller. Python callers can provide
persisted `seen_attestation_ids` and `seen_source_record_ids` to reject
replays. The CLI also supports `--replay-db ./attestation-replay.sqlite3`,
which atomically verifies and records successful attestations in a local
append-only SQLite database. It scopes attestation IDs by issuer and source
record IDs by source system, rejects duplicates after process restarts, and
does not consume IDs for failed verification attempts. The local database is
created with mode 0600 on POSIX and rejects symlink/non-regular paths, weak
permissions, unknown schema versions and corrupt files. It is single-host/local
state, not a replicated replay service; its durability depends on protecting
and retaining the database and its backups. The verifier also refuses report
output paths that alias the attestation package, pinned public-key files or the
replay database, preventing accidental destruction of evidence or replay state.
The evidence object is bounded to
1 MiB after canonical serialization.

Install the signature extra and verify a package:

```bash
python -m pip install ".[trace-signatures]"
ghostcap-verify-attestation \
  --attestation ./provider-attestation.json \
  --expected-run-id "run-id-from-independent-run-control" \
  --expected-task-id "refund-order-17" \
  --expected-action-id "refund-attempt-1" \
  --trusted-issuer-public-key "payment-auditor:auditor-key-1=./keys/auditor.pub.pem" \
  --trusted-source-system "payment-auditor=stripe-audit-api" \
  --replay-db ./attestation-replay.sqlite3 \
  --out ./external-attestation-report.json
```

The package has exactly two top-level fields: `attestation` and `evidence`.
The envelope is strict and versioned; duplicate JSON object keys and
non-standard JSON constants are rejected by the CLI. Python callers can use
`create_external_attestation`, `verify_external_attestation`,
`evaluate_external_corroboration` and `attach_external_corroboration`.
A production issuer should sign only after fetching or independently validating
the authoritative external record. Do not generate attestations inside the agent
runtime from the same untrusted tool response being evaluated.

The corroboration report is separate from the normal scorer result. It reports
`complete`, `partial`, `conflict` or `not_configured` coverage and labels
individual action evidence as `corroborated_succeeded`,
`corroborated_non_success`, `conflict` or `missing`. A valid signed
`failed` or `rejected` outcome is still valid external evidence, but it is
not a successful action. `attach_external_corroboration` returns a report
copy and preserves `strict_success` exactly; it never promotes or demotes
the task-contract score.

**What this does not establish:** an issuer signature proves possession of a
pinned key and integrity of the signed statement. It does not prove the issuer
is honest, the source system is authentic, a payment settled, a calendar event
occurred, or the source clock is correct. The verifier checks timestamp syntax,
not freshness or trusted time. Source identity is only as strong as the
out-of-band issuer/source authorization policy. There are no provider adapters,
automatic source lookups, provider credential management, persistent global
replay service, trusted timestamp authority, or built-in conflict-resolution
policy in the Stage D1 protocol foundation. Stage D2 adds the first provider
adapter described below; future providers still require their own adapter-
specific threat model and independent end-to-end tests.

## 10. Stage D2 — Stripe refund adapter

The branch adds `ghostcap_v06/stripe_refunds.py` and the
`ghostcap-stripe-refund-attest` CLI. This adapter is deliberately read-only.
It accepts one independently configured Stripe connected-account ID and one
existing refund ID. It first retrieves the connected Account object using
`GET /v1/accounts/{account_id}`, checks that the returned account ID matches,
then retrieves the existing refund using `GET /v1/refunds/{refund_id}` in
the connected-account request context. No POST, PATCH, DELETE, refund creation,
refund cancellation or payment retry exists in this adapter.

The default API version is pinned to `2026-12-16.endive`. Requests use
Stripe's secret/restricted API key through HTTP Basic authentication over
certificate-validated HTTPS. The key is read only from
`GHOSTCAP_STRIPE_SECRET_KEY`; it is never accepted as a CLI argument or
written into the attestation. Redirects are refused so an authenticated
request is not forwarded to another host. Responses are size-bounded,
application/json-only and parsed with duplicate-key/non-standard-constant
rejection.

The adapter validates account/refund identity, positive integer minor-unit
amount, three-letter lowercase currency, Unix creation time, authenticated
test/live API-key scope and provider status. It copies only an allow-list into
the evidence: account and refund IDs, amount, currency, charge/PaymentIntent
IDs, status, reason and creation time. The test/live mode is derived from the
authenticated API-key prefix; Stripe's Refund object does not expose a
`livemode` field. A null provider status is normalized to `unknown`.
The adapter deliberately omits customer data, metadata, receipt numbers, card
details and unrelated provider fields.

Run it from the auditor-controlled environment:

```bash
python -m pip install ".[trace-signatures]"
export GHOSTCAP_STRIPE_SECRET_KEY="sk_test_..."
ghostcap-stripe-refund-attest \
  --account-id "acct_..." \
  --refund-id "re_..." \
  --run-id "run-id-from-independent-run-control" \
  --task-id "refund-order-17" \
  --action-id "refund-attempt-1" \
  --issuer-id "payments-auditor" \
  --key-id "payments-auditor-key-1" \
  --issuer-private-key-file ./stripe-auditor-key.pem \
  --test-mode-only \
  --out ./stripe-refund-attestation.json
```

The output file must not already exist and is created with mode 0600. Verify it
with `ghostcap-verify-attestation`, independently pinning the auditor key and
allowing the exact source name `stripe-connect:acct_...`. The expected
run/task/action identifiers must come from independent run control and task
configuration, not the bundle or Stripe response.

Provider status mapping is explicit: `succeeded` → `succeeded`,
`failed` → `failed`, `pending` and `requires_action` → `pending`,
`canceled` → `canceled`; an unrecognized future status → `unknown`.
The source timestamp semantics are `provider_record_time`, because the
attestation binds the refund object's Stripe `created` field. It is not a
trusted timestamp.

**Validation boundary:** the adapter's automated tests use a mocked transport;
they make no Stripe API requests and require no Stripe credentials. The
current branch has not been exercised against a live or test-mode Stripe
account. A live operational check must use an account controlled by the
operator, a least-privilege read key, and an existing test-mode refund. The
issuer private key must be in a separate auditor-controlled trust domain, not
the untrusted agent runtime. A valid attestation proves that the pinned auditor
key signed the retrieved provider fields; it does not prove the customer's
bank has credited the refund, that Stripe's source systems are infallible, or
that the auditor host was uncompromised. The adapter does not yet cover
PaymentIntents, charges, payouts, disputes or non-Stripe providers.

## 11. Security and privacy invariants

- A bundle or receipt cannot nominate its own trusted public key or expected run ID.
- Capture and verifier private keys are distinct and independently controlled.
- The receipt binds the exact bundle manifest, evidence-file digests and verification-report digest.
- A receipt signature proves key possession and payload integrity, not truthfulness or independence of the signer.
- A valid verifier receipt can record either a passing or failing outcome.
- Public receipts should omit raw tool arguments, results, prompts, state snapshots, credentials and personal data.
- Hashes and task/run identifiers can still be linkable metadata; publish them only under an explicit disclosure policy.
- Unknown or revoked key IDs fail closed at verification time.
- A registry, if later added, must not silently rewrite, delete or conceal conflicting receipts.

## 12. Release boundary

GHOSTCAP remains an alpha evaluation toolkit. This protocol foundation is suitable for controlled experiments between trusted reviewers, not a production compliance registry, safety certification, decentralized consensus system or proof of real-world action execution. The next engineering gate is a separately reviewed transparency-log design and independent verifier interoperability tests.
