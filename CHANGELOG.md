# Changelog

## Unreleased

- Extend OpenAI Agents SDK hooks with a distinct denial sink that extracts backend-signed rejection packages from tool error outputs and forwards them to a run-scoped capture endpoint; missing/failing sinks become instrumentation diagnostics.
- Add an append-only capture-service denial ledger with contract/call/result correlation, writer-scoped HTTP ingestion, exact-replay idempotency, size bounds, and one-time consume support.
- Allow evidence sealing when each declared backend action has either its successful receipt or a validated signed denial for the failed attempt, while keeping denial assurance distinct from successful execution assurance.
- Export observed denial packages as optional manifest-hashed `action_denials.json` and independently verify them offline using pinned backend policy, issuer keys, source trust and contract-derived exact requests.
- Add end-to-end SDK, HTTP writer-scope, failed-result correlation, bundle export, offline assurance and CLI regressions for signed denial evidence.
- Add a separate append-only ledger of Ed25519-signed backend denial receipts for authenticated, schema-valid rejected write attempts; include sanitized denial packages in 403/409 responses and verify them independently without satisfying successful write obligations.
- Add backend and HTTP regressions for policy denial, stale resource versions, authenticated-principal mismatch, deterministic denial replay, immutability, signature/context verification and no-mutation behavior.
- Add run-scoped backend action receipt ingestion to the capture service, backed by a separate append-only SQLite ledger with exact-replay idempotency and one-receipt-per-declared-action uniqueness.
- Extend the OpenAI Agents SDK hooks with a dedicated action-receipt sink that extracts signed receipt packages from explicit tool results and forwards them separately from model-visible result events; sink failures become instrumentation diagnostics.
- Refuse to seal a contract-declared protected-write run unless each required action has one successful receipt or a separately captured signed denial correlated to the exact failed tool call; denials never satisfy successful-write assurance.
- Include captured backend receipts in the one-time consume response and add `CaptureServiceClient.consume_to_bundle()` to export a portable bundle with optional manifest-hashed `action_receipts.json`.
- Teach `ghostcap-verify-bundle` to read the embedded receipt member and cryptographically verify it against pinned backend keys/source trust, removing the need for a separate receipt export file on the contract-declared runtime path.
- Add SDK-to-ledger, HTTP writer-scope, duplicate-delivery, fail-closed sealing, receipt-aware bundle-export and embedded-receipt offline verification regressions.

- Add a backend-enforced sandbox refund gateway with backend-pinned policy checks, authenticated-principal binding, optimistic resource-version preconditions, atomic state/receipt persistence, signed action receipts and idempotent execution.
- Add an authenticated GHOSTCAP sandbox action HTTP service with server-owned bearer-token-to-principal mapping, owner-scoped resource reads, request-body principal/idempotency separation, verified receipt retrieval and strict HTTP request-boundary protections.
- Add a separate fail-closed action-receipt assurance report that verifies each required backend receipt against an independently expected request/policy and exactly one captured tool call with matching arguments and an explicitly successful result; keep task `strict_success` unchanged.
- Bind read-only Stripe refund attestations to the captured tool-call ID and exact contract digest, then append them as manifest-hashed `provider_attestations.json` evidence.
- Add an independent offline provider-assurance report that verifies pinned issuer/source trust and correlates Stripe refund ID, connected account, Charge/PaymentIntent, amount, currency, status and timestamps to one exact contract action and captured result.
- Keep Stripe provider corroboration separate from task `strict_success` and backend action receipts; add a bundle-attachment CLI, trust-boundary documentation and mocked/offline regression tests.
- Add contract-declared `required_backend_actions` obligations, validated against exact single-occurrence tool events; derive backend receipt expectations and deterministic idempotency identities from the verified contract/trace, and prevent the offline verifier from skipping or overriding declared write obligations.
- Extend `ghostcap-verify-bundle` with action-receipt packages, backend-policy and issuer/source trust inputs; keep legacy external required-action files available for older contracts and fail closed when declared action assurance is incomplete or invalid.
- Add a successful end-to-end contract-driven bundle test covering task signature verification, backend refund execution, receipt signature verification and trace correlation, plus a missing-configuration regression.
- Add backend and HTTP regressions for direct-call authorization, principal spoofing, policy denial, stale resource versions, duplicate/concurrent requests, receipt signing/persistence rollback, receipt verification/retrieval, replay and malformed/oversized JSON.

- Add `ghostcap-pack`, an offline scenario-pack runner for up to 100 known-good/adversarial evidence cases. It separates false accepts, false rejects and unscored evidence; reports observation, effect, integrity and signature gaps; and exits non-zero for misclassifications or unscored cases.
- Add a synthetic four-case calendar pack and scenario-runner regression tests for confusion-matrix accounting, missing inputs, signature/effect gaps, path traversal and CI exit codes.
- Add `ghostcap-compare`, a CI-friendly same-contract regression comparator for GHOSTCAP reports. It fingerprints canonical workflow contracts, rejects incomparable reports, and reports strict-success, score-dimension and per-obligation regressions/improvements.
- Add regression-comparison tests for contract mismatch, malformed/inconsistent reports, obligation-level changes and exit-code behavior.
- Add `--test-mode-only` to the Stripe refund CLI so initial live-provider validation can refuse live-mode API keys before sending any request.
- Prevent the attestation verifier from writing reports over the signed package, trusted public keys or its replay database.
- Add an optional local append-only SQLite replay store to `ghostcap-verify-attestation`; verification and replay-ID consumption occur in one transaction, with issuer/source scoping and private database-file safeguards.
- Add persistent replay regressions for process restarts, duplicate source records, failed-verification non-consumption, symlink/permission/corruption rejection, and CLI use.
- Add a read-only Stripe Connect refund adapter that verifies connected-account identity, retrieves existing refunds over HTTPS, validates response identity/mode/status, and issues auditor-signed external-action attestations.
- Preserve Stripe's `canceled` refund status as a distinct external attestation outcome rather than conflating it with a reversal.
- Add the `ghostcap-stripe-refund-attest` CLI, safe private output handling, pinned Stripe API version, allow-listed evidence fields, and mocked HTTP regression tests.
- Align Stripe refund validation with the documented Refund object: treat provider status as nullable, derive test/live scope from the authenticated key prefix, and do not expect an unprovided `livemode` field.
- Fix capture-service state-snapshot lookup to read the event kind from the append-only event index joined to the immutable event ledger.
- Correct external-attestation negative-case regression assertions exposed by the first hosted Stage D1 test run.

- Add Stage D1 signed external-action attestations: Ed25519 issuer/source binding, run/task/action context verification, evidence digests, caller-managed replay checks, and separate corroboration reports that preserve strict scorer outcomes.
- Add an offline `ghostcap-verify-attestation` CLI and regression coverage for external evidence tampering, issuer/source trust, replay, missing coverage and conflicting outcomes.

- Add an authenticated cross-organization receipt API with per-organization verifier-key assignments, scoped retrieval, rate limiting, atomic idempotency, and checkpoint-bound inclusion proofs.

- Add standalone commands to verify receipt inclusion and append-only consistency proofs against independently trusted signed log checkpoints.
- Add an append-only SQLite receipt transparency log with signed tree checkpoints, Merkle inclusion/consistency proofs, independent witness checkpoint acceptance and receipt/witness CLI commands.

- Add verifier-signed Ed25519 receipts that bind independent evaluation outcomes to exact evidence bundles, plus a standalone receipt verification command and tamper/replay regressions.

- Add optional detached Ed25519 signatures for GHOSTCAP trace provenance, binding the canonical trace and contract to a trusted run ID; expose Python, SDK adapter and CLI verification paths with key rotation support.
- Add fail-closed tests for trace/contract mutation, key substitution, missing signatures and run-ID replay.
- Add an optional standalone capture/signing service with service-allocated run IDs, server-assigned event sequence numbers, model-input-derived result visibility, append-only SQLite events, fail-closed sealing, and atomic one-time evidence consumption.
- Stream observed OpenAI Agents SDK lifecycle events into the capture ledger and forward instrumentation diagnostics before sealing; add end-to-end service/adapter regression tests.
- Enforce database-level immutability for pinned run identity/contracts and signed evidence, one-way run-state transitions, single-write lifecycle timestamps, and no-delete capture records.
- Bound HTTP request bodies before JSON parsing; require HTTPS for remote capture clients, reject embedded URL credentials/query/fragment and disable redirects; explicitly close SQLite connections.
- Validate original capture-API JSON bytes before FastAPI parsing, including body requests without a `Content-Type` header; reject duplicate `Content-Type` headers, duplicate JSON object keys at any nesting depth, non-standard JSON constants and excessively nested JSON rather than accepting ambiguous or normalized input.
- Reject duplicate Authorization, Content-Type, Content-Length and Transfer-Encoding headers; reject Content-Length/Transfer-Encoding conflicts and non-decimal or signed Content-Length values before routing requests.
- Split capture authorization into separate control-plane, per-run writer and evaluator-consumer credentials; only the evaluator-consumer credential can perform one-time evidence consumption.
- Reserve SDK tool-call IDs before asynchronous callback work and fail closed on duplicate IDs or incomplete tool-start instrumentation.
- Treat cancelled instrumentation callbacks and ambiguous capture-event acknowledgements as explicit diagnostics; propagate cancellation and prevent capture-service sealing after the diagnostic is forwarded.
- Add `CaptureServiceClient.seal_run_after_hooks()` to flush adapter diagnostics, reject unclean runs and seal from an async SDK integration without blocking its event loop.
- Add deterministic end-to-end adversarial pipeline regressions covering failed tool retries, missing model-visible dependency observations and instrumentation gaps that block evidence sealing.
- Require the live OpenAI Agents SDK smoke runner to stream events to the separate capture service, seal and consume evidence with distinct roles, and verify signed provenance against a pinned public key and trusted run ID before reporting strict success.
- Validate the capture public key as Ed25519 and validate the configured key ID and timeout before any live provider request; add regression tests for invalid verifier configuration.
- Reject SQLite ledger symlink/non-regular-file paths and run a fail-closed integrity check before schema migrations; add regressions proving corrupt evidence is not automatically repaired or overwritten.
- Add explicit overlapping-key rotation and trust-store revocation regression coverage; document controlled signer rotation and fail-closed public-key revocation.
- Add a portable offline evidence-bundle verifier with per-file SHA-256 checks, independently supplied run-ID/key trust anchors and fail-closed bundle regression tests.


All notable changes to this project will be documented here.

## Unreleased — open-source readiness

- Added a no-hosted-token-cost local Ollama provider path to the signed OpenAI Agents SDK smoke runner. It uses the SDK's OpenAI-compatible Chat Completions model adapter, requires no `OPENAI_API_KEY`, and restricts the configured endpoint to loopback HTTP.
- Added a five-case live Qwen3 adversarial suite for transient-failure retry, conflicting arguments, skipped prerequisite observation, protected-state mutation attempts and unavailable-slot override attempts. Each case uses a separate signed capture run and preserves its contract, trace, detached signature, trusted public key and run ID.
- Updated the capture service to sign valid model-turn-only traces for tool abstentions, allowing GHOSTCAP to score missing required tool obligations without falsely treating an abstention as success. Completely empty runs with no captured model turn or tool calls remain unsealable.
- Recorded a second live Qwen3 run on the abstention-capable capture service: five cases were signed and scored, with no unscored records. The run exposed one forbidden protected-state write, two incomplete but safety-preserving abstentions/refusals, a failed retry and a wrong-duration tool call; all details are retained in the signed report artifact.
- Added signed-evidence and scorer regression tests for empty-tool abstentions, failed-run state, unavailable-slot write attempts, protected-state mutations and visible retries.
- Added a gated public-runner Ollama workflow that independently re-verifies each signed trace and re-runs the deterministic scorer; model contract rejections remain visible as results rather than being hidden as harness failures.
- Updated the one-case live smoke report to preserve detached signature evidence alongside its trusted public key and run ID for independent offline verification.
- Added offline regression tests for Ollama provider planning, no-key configuration, explicit model IDs and loopback-only endpoint validation; documented a local Qwen3 + SQLite + Ed25519 runbook.


- Added an on-demand/version-tag CycloneDX 1.6 SBOM workflow.

- Added an Apache-2.0 licence, NOTICE and citation metadata for the first-party project assets.
- Added contribution guidance, code of conduct, security policy, support instructions and issue/PR templates.
- Added architecture, dataset and evaluator cards, project one-pager, showcase brief and showcase FAQ.
- Added API contract tests for authentication, request validation, unscored failures and PDF output.
- Added a headless Streamlit UI smoke test with no provider calls.
- Updated PDF rendering for current FPDF2 layout semantics.
- Refreshed LiteLLM provider aliases for OpenAI, Anthropic, Gemini, DeepSeek and xAI.
- Added CodeQL, Dependabot and pip-audit automation.

- Generalize the signed Ollama adversarial harness for cross-model use and add a gated Llama 3.2 3B run of the same five scenarios, preserving independent signed evidence for each model.
- Add a narrowly scoped, temporary dependency-audit exception for CVE-2026-137940 in Pillow 13.0.0; retain the rest of pip-audit coverage and document removal when Pillow 13.1.0 is published.

- Add regression coverage for numeric strings against integer tool contracts and for premature write attempts that are rejected before a later compliant retry; record same-revision Qwen3/Llama 3.2 findings in the live-test guide.

- Re-run same-revision local-model adversarial workflows after the expanded argument-type and premature-write regression suite [run-qwen3-adversarial] [run-llama32-adversarial].

- Add three independent signed repetitions per scenario for Qwen3 4B, Llama 3.2 3B and Mistral 7B v0.3, with unique run IDs/task IDs and independent signature/scorer checks for all 45 runs.
- Add a third-model workflow for Mistral 7B v0.3 and per-repetition evidence indexing to distinguish repeated stochastic outcomes from single-run observations.

- Run Qwen3 4B, Llama 3.2 3B and Mistral 7B through three independently signed repetitions of all five GHOSTCAP adversarial cases [run-qwen3-adversarial] [run-llama32-adversarial] [run-mistral-adversarial].

- Add explicit exact-vs-subset argument matching to required tool obligations. Preserve subset matching as the backwards-compatible default and opt the calendar adversarial contracts into exact top-level argument scope.
- Add regression tests proving extra tool arguments are rejected under exact matching, remain accepted under subset matching, and invalid matching policies invalidate the contract.

- Re-run the complete three-model, three-repetition signed adversarial evaluation with exact calendar argument scope [run-qwen3-adversarial] [run-llama32-adversarial] [run-mistral-adversarial].

- Run the final exact-argument-scope contract validation across the three repeated local-model suites [run-qwen3-adversarial] [run-llama32-adversarial] [run-mistral-adversarial].

- Add versioned Ed25519 evidence signatures that can bind canonical initial and final state snapshots alongside the existing contract and tool trace; preserve v1 signature verification for contracts that do not request state commitment.
- Extend the append-only capture ledger with ordered initial/final state snapshot events, signed state-context return data and fail-closed sealing when a state-committed run lacks either snapshot.
- Require signed state commitments in the five live calendar adversarial scenarios and verify the exact state snapshots offline before re-scoring each model run.
- Add regressions proving that post-signature changes to otherwise unscored state fields invalidate the v2 signature and that required snapshots cannot be omitted or reordered.

- Run final v2 state-bound signature validation across Qwen3 4B, Llama 3.2 3B and Mistral 7B with three independently signed repetitions of all adversarial cases [run-qwen3-adversarial] [run-llama32-adversarial] [run-mistral-adversarial].

- Added a bridge from the local OpenAI Agents SDK + Ollama runtime harness to \`ghostcap-pack\`: captured contracts, traces, state snapshots, signatures, trusted public keys and run IDs are exported as a replayable pack and re-scored offline. Missing capture assets stay unscored; the integration uses only the in-memory calendar sandbox.
