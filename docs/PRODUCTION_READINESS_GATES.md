# GHOSTCAP production-like readiness gates

Status: target scorecard for the general-purpose product. This is an acceptance framework, not a measured current score. Each point is awarded only when implementation and reproducible evidence exist on one immutable release candidate.

## Target

Target 90–95 out of 100 for a defined product release with no unresolved critical or high-severity security/correctness blockers. A high weighted score cannot override a failed hard gate.

## Weighted score

| Area | Weight | Evidence required for full credit |
|---|---:|---|
| Evidence correctness and verdict integrity | 20 | Versioned canonical evidence model; signed trace and observer receipts; explicit coverage/completeness; freshness; replay protection; run-finalization; PASS/FAIL/UNKNOWN invariants; adversarial and property-based tests |
| Agent instrumentation interoperability | 15 | Framework-neutral sync/async SDK; OpenInference/OTLP ingestion; MCP request/response capture; tested connectors for at least three widely used agent runtimes and more than one language/runtime |
| Independent source-of-truth adapters | 20 | At least three materially different source classes, including one database and one external provider API; adapter contract; conformance suite; source-specific completeness and consistency proofs |
| Production security and isolation | 15 | Multi-tenant authorization; least privilege; KMS/HSM-backed signing; key rotation/revocation; service isolation; TLS/mTLS; secret hygiene; threat model and independent security review |
| Durability, concurrency and recovery | 10 | Durable evidence store; crash/power-loss/replay/rollback tests; bounded queues; idempotent retries; recovery procedures; load and chaos tests |
| Operations and developer experience | 10 | Deployment manifests; configuration validation; health/readiness; metrics and traces; dashboards/alerts; documented SLOs; SDK/API versioning; migration and support docs |
| External validation and real use | 10 | Independent review closed or mitigated; reproducible end-to-end staging pilot; measured false-pass/false-unknown rates, latency, throughput and evidence lag; clear limitations and incident process |

## Hard gates (must all pass)

1. No known path from missing, sampled, delayed, untrusted or out-of-scope evidence to strict PASS.
2. A tool trace or model narration alone can never establish that an external side effect occurred or did not occur.
3. Negative assertions require an adapter-specific completeness basis and a source-side run-finalization boundary.
4. Retries, idempotency keys, duplicate webhooks, out-of-order events, partial failures, cancellation and late commits are covered by tests.
5. Adapter credentials and signing keys are separate from the agent/tool caller; production keys are not embedded in traces, environment dumps or logs.
6. Tenant isolation, authorization, retention, deletion/export behavior and audit access are tested.
7. Critical and high findings from an independent review are resolved or explicitly accepted with compensating controls before a production claim.
8. A staging integration against an actual provider sandbox or real system of record has completed; mocks alone do not satisfy this gate.

## Current evidence baseline

Based on the current repository review target and recorded validation:

| Capability | Status | What is actually supported |
|---|---|---|
| Contract-based deterministic scorer | Implemented / tested | Generic tool-call contract checks in the current Python package |
| Sync and async Python instrumentation | Implemented / tested | Framework-neutral wrappers; no automatic framework integrations |
| Capture ledger and Ed25519 provenance | Implemented / tested | Sealed run/trace and trusted-key verification |
| Independent PostgreSQL observer | Implemented / tested in bounded scope | Synthetic public.orders.* workflow |
| Detached Ed25519 signing with GitHub OIDC | Implemented / tested | Separate signer integration in CI |
| Provider-neutral observer contract | Foundation added in this branch | A common lifecycle, capability descriptors, registry and explicit PostgreSQL scope declaration; orchestration/conformance suite still incomplete |
| OpenInference/OTLP import | Foundation implemented; validation pending | Imports TOOL spans, correlates LLM tool-call IDs and flags gaps; trace completeness remains unknown and it cannot establish effects |
| MCP captured-exchange parser | Foundation implemented; validation pending | Parses tools/call request/response, preserves errors and lost-response UNKNOWN; no transport proxy or authenticated gateway yet |
| Stripe refund provider evidence | Implemented; focused CI passed Python 3.10/3.11/3.12; Stripe test-mode staging pending | Signed webhook ingress, durable SQLite inbox/checkpoints, duplicate-event handling, one-event/one-call claim, independent Event/Refund/PaymentIntent read-back and signed per-call receipt; run finalization and negative assertions remain unsupported; SQLite rollback/tamper protection remains a production gate |
| AWS CloudTrail management-event evidence | Implemented; CI run #53165919907 passed 46 CloudTrail evidence tests per Python 3.10/3.11/3.12 (138 executions) within a 225-test full matrix per runtime (675 executions); Terraform validation passed | Positive-only exact tool/action/resource/account/Region/principal/request-ID matching; explicit `readOnly=false` required; `eventCategory` must be exactly `Management` (missing and `Data` records fail closed). S3 COMPLIANCE claims validate minimum retention against the exact object's `LastModified`, bind it into the proof and close streaming bodies. Delayed identical retries remain idempotent while active retention is valid. SQLite single-host and DynamoDB shared multi-host checkpoint backends; conditional account/Region rate reservations. Local services do not verify AWS IAM, managed DynamoDB or Amazon S3. Real AWS staging, clock-synchronization operations, source-event completeness, source-side finalization and negative-effect assertions remain open. |
| AWS CloudTrail trace-bound observer-ledger closure | Implemented for SQLite and shared DynamoDB single-item fencing; exact-head CI run #53169159293 passed 237 tests per Python 3.10/3.11/3.12 (711 executions total), including 49 CloudTrail observer tests per runtime; Terraform validation passed | Requires exact sealed trace; verifies digest; reconciles configured CloudTrail-bound call/results with completed checkpoints; re-verifies per-call Object Lock claims; fences calls through SQLite `BEGIN IMMEDIATE` or DynamoDB conditional META-item `UpdateItem` with paired bounded admitted-ID and identity-digest String Sets (800 calls) plus strongly consistent partition Query; pre-admitted retries must match stable tool/argument/binding/resource identity. Completed retries, interrupted anchor recovery and finalization now cross-check mutable checkpoint fields/result JSON against the exact immutable anchor record and its signed receipt effect. Closes only registered observer ledger, not CloudTrail source stream. `supports_observer_ledger_closure` remains distinct from source finalization. Real AWS staging remains pending. |
| AWS CloudTrail checkpoint-to-anchor integrity | Implemented; exact-head CI run #53168427869 passed 49 CloudTrail observer tests per Python 3.10/3.11/3.12 (147 executions) within a 237-test full matrix per runtime (711 total) | The adapter now rejects mutable checkpoint/anchor divergence during completed retries, interrupted recovery and run closure. It binds account, Region, event ID/hash, request ID, run/call/tool identity, call/result hashes, the stored result snapshot and signed receipt effect back to the externally anchored S3 record. Regression tests mutate checkpoint event ID and result consistently while leaving the immutable claim untouched; all three paths return UNKNOWN instead of completing or closing. This guards against inconsistent local-ledger tampering/restore; SQLite itself remains mutable and is not represented as tamper-proof storage. |
| AWS CloudTrail signed digest-chain validator | Implemented; CI run #53165919907 passed 22 tests per Python 3.10/3.11/3.12 (66 executions) within a 225-test full matrix per runtime (675 executions); Terraform validation passed | Bounded, single-Region, non-organization trail validation for delivery-time intervals: RSA signatures, previous-digest chain, referenced uncompressed log-file SHA-256, basic selector and trail-status checks. Each digest fingerprint must resolve to a CloudTrail ListPublicKeys key whose returned validity window includes that digest's `digestEndTime`; malformed/reversed/conflicting key metadata fails closed, distinct fingerprints with overlapping windows remain supported, and the proof report lists used fingerprints and validity windows. Backfill digests and advanced event selectors fail closed. This is delivered-log integrity only; event completeness, run finalization and negative-effect assertions remain unsupported. Real AWS staging remains pending. |
| AWS live acceptance harness | Implemented; exact-head CI run #53169159293 passed 2 offline harness safety tests per Python 3.10/3.11/3.12 as part of the 237-test matrix; Terraform validation passed | Opt-in script reruns the read-only AWS verifier, writes and reads two S3 Object Lock COMPLIANCE claims, tests identical retry convergence and conflicting-claim rejection, and contends on a synthetic DynamoDB rate-slot key using same-host concurrent workers. It requires an explicit acknowledgement of persistent S3/DynamoDB artifacts and performs no cleanup. The harness has **not** been executed against AWS; it does not test live CloudTrail event capture, effective IAM denials, separate-host contention, or full agent-run recovery. |
| AWS read-only staging verifier and S3 anchor policy contract | Implemented; CI run #53165919907 passed 17 offline verifier tests plus 6 credential-free IAM/bucket-policy contract tests; full matrix passed 225 tests per Python 3.10/3.11/3.12 runtime (675 executions total); Terraform validation passed | The verifier checks STS identity, CloudTrail LookupEvents, S3 bucket Region/versioning/Object Lock/default COMPLIANCE retention/public-access block/encryption, and DynamoDB table status/schema/deletion protection/encryption/PITR. The six AST/HCL contract tests map verifier SDK calls to exact IAM actions, enforce bucket/table resource scoping, reject broad administrative/deletion grants, and guard S3 transport/deletion/conditional-write policy, observer-prefix access, versioning, COMPLIANCE retention, public-access block and AES256 encryption. These source-level guards do not establish effective AWS permissions or live service behavior. No AWS resources were changed. Live non-production AWS smoke check and managed-service acceptance remain pending. |
| Durable provider webhook/checkpoint storage | Implemented for Stripe; focused CI passed Python 3.10/3.11/3.12 | SQLite WAL, synchronous=FULL, restrictive file permissions, acceptance-time signature revalidation and restart recovery for pending/completed Stripe calls; storage is not tamper-proof and not yet a multi-tenant evidence service |
| Additional provider API / webhook / cloud audit adapters | Partially implemented | Stripe refund API/webhook and AWS CloudTrail Event History are two bounded reference connectors. CloudTrail event/call identity claims are durably anchored, but neither connector supplies run-wide completeness; actual Stripe/AWS staging and independent review remain open |
| Multi-tenant hosted service and control plane | Not implemented | Architecture target only |
| KMS/HSM production key management | Not demonstrated | External key custody remains a production gate |
| Independent third-party audit | Not completed | Review package exists; no completed independent audit |
| Actual customer/staging integration | Not completed | Synthetic fixtures only |

## Scoring discipline

Do not assign a 90–95 score based on code volume, number of tests or the number of frameworks named in documentation. Score each area against the evidence required above, on one immutable release candidate. If one hard gate is not met, the result must be stated as "not release-ready" regardless of the weighted score.

A 90–95 target means a strong, limited-scope production-like release with clearly declared supported adapters. It does not mean every agent, model, tool or external system is observable. Unsupported paths must remain UNKNOWN.
