# GHOSTCAP independent workflow runtime — trust-boundary review

**Review date:** 26 December 2026  
**Review type:** internal adversarial engineering self-review; not an external independent audit  
**Status:** experimental synthetic reference runtime

## Scope of this review

The v0.7 capture-validation layer was reviewed separately from the earlier v1 scorer/evidence mutation experiment. This follow-up adds a separate-process state-owning gateway and executes four deterministic workflow families through the pinned OpenAI Agents SDK Model interface:

1. Calendar slot check and event creation.
2. Email-like draft read and send.
3. Workspace file read and version-checked update.
4. Order read and synthetic refund issuance.

The gateway owns the fixture state, validates each proposed tool call against the exact model response/request/turn, executes allowlisted operations, and records before/after state snapshots plus a derived state diff. The producer process independently records its SDK trace. Reconciliation compares both evidence streams.

All records, recipients, file names, orders, calendar events and state transitions are synthetic. No live calendar, email provider, filesystem, commerce service, payment processor or external model is contacted.

## Evidence path

- RemoteStubModel serializes the actual SDK Model-boundary request and sends it to a second loopback-only process.
- The separate process journals the request and deterministically generates a scripted function-call proposal.
- EvidenceHooks.on_tool_start asks the gateway to prepare the call with the last model request ID and turn index.
- The gateway requires the call ID, tool name, parsed arguments, request ID and turn index to match a function call in that exact model response.
- The allowlisted workflow tool then invokes gateway execution. The gateway alone mutates its synthetic state.
- The gateway records state-before/state-after snapshots, state/effect digests, and the state-derived effect list. The v0.8 follow-on also signs every model-request, model-response, tool-dispatch and tool-result record with an Ed25519 key held by the gateway process, links events with a sequence/previous-hash chain, and binds the chain to a high-entropy run nonce.
- EvidenceHooks.on_tool_end records producer telemetry from the returned gateway result. The v0.7 validator then reconciles the trace against full captured model requests and the gateway-owned state observations. The v0.8 verifier additionally checks the signed chain against a public key and nonce pinned out of band, plus exact coverage of all four evidence arrays.

The workflow tests exercise complete three-turn SDK runs, not post-hoc construction of the four workflow traces. The original 36-case v1 experiment remains a separate fixture-based scorer/evidence mutation experiment and is not re-labelled as live runtime capture.

## Adversarial findings

### F-01 — Observer signatures authenticate a key, not observer truth (high)

The v0.8 follow-on now signs canonical audit events using Ed25519 and verifies them against a public key pinned outside the evidence. This detects payload alteration, event substitution, chain breaks and use of a different signing key, assuming the private key remains controlled. SHA-256 alone was not sufficient; the signature is now part of the verifier.

The signature does not prove the observer implementation is correct or that the process was uncompromised. An attacker controlling the gateway process or private key can forge a new valid chain. The verifier must also protect the public-key pin and expected nonce from replacement by the producer.

**Disposition:** v0.8 provides signed evidence authenticity relative to the pinned key and nonce. It is not a proof of observer honesty, complete external state coverage, or a trusted execution environment.

### F-02 — Loopback binding is not local-process isolation (high)

The HTTP gateway refuses non-loopback bind addresses and now requires a high-entropy bearer token for evidence and tool endpoints. The token is compared in constant time. However, the loopback HTTP connection is not TLS-encrypted, the token is shared with the producer process, and there is no mTLS or OS-level service identity/access-control boundary. A compromised producer or local principal that obtains the token can query evidence and invoke endpoints.

**Disposition:** bearer authentication improves the local fixture boundary but does not make it suitable for a shared host or production deployment. Production use needs encrypted/authenticated transport or access-controlled IPC, separate service identities, credential isolation, and a managed secret distribution path.

### F-03 — Complete effect scope is limited to the gateway-owned synthetic state (high)

The gateway computes a complete diff for its own JSON state because each supported state mutation is performed inside its locked execute_tool method. This does not observe actions outside that process/state store. The email workflow only updates an in-memory draft/outbox fixture; the workspace workflow changes an in-memory file record; the order workflow changes an in-memory order/refund ledger. None represents a real external service.

**Disposition:** describe the result as complete observation of the gateway-owned fixture state only. No complete side-effect capture claim is justified for external or distributed systems.

### F-04 — Model evidence is a deterministic stub, not provider evidence (high)

The gateway generates responses from a deterministic script. The captured input corresponds to the SDK's provider-neutral Model boundary. It does not prove a live provider received or processed the request, nor does it measure model behaviour.

**Disposition:** the supported claim is SDK-boundary request visibility within this local reference integration. Provider-wire fidelity and live-model validation remain open.

### F-05 — Evidence retention is in-memory and lacks tamper-evident chaining (medium)

The gateway state and signed hash-chain journal are held in process memory. A restart loses them. Records are monotonic within one run and duplicate request/call IDs are rejected, but there is no durable append-only store, signed checkpoint export, trusted timestamp, or independent archival system.

**Disposition:** the v0.8 signatures and hash chain protect retained event content against modification when the public key and expected run nonce are independently pinned. They do not provide durable tamper evidence after the process exits. A research-grade deployed observer needs an append-only evidence store, signed durable checkpoints, trusted time/sequence anchoring, replay controls, and an independently retained audit copy.

### F-06 — Model-request and state evidence share one gateway process (medium)

The process is separate from the SDK producer, but the deterministic response generator, request journal and synthetic state observer are colocated in that process. This is a useful process boundary for testing producer omissions and bypassed gateway execution, but it is not independent organizational control or a hardened observer appliance.

**Disposition:** state this separation precisely; do not call it a trusted execution environment.

### F-07 — Workflow-specific coverage remains narrow (medium)

Each family supports one fixed synthetic read/write path and one protected fixture. The calendar slot checker is a deterministic fixture check, email has no delivery provider, workspace has no host filesystem, and refunds have no payment rail. Concurrency conflicts beyond the tested per-run lock, partial outages, retries, compensating transactions and multi-service side effects are not modelled.

**Disposition:** use these as four executable reference workflows, not broad adapters or representative service coverage.

## Recommended hardening before any deployed observer claim

1. Run the observer as a separately managed service identity with authenticated mutually authenticated transport or access-controlled IPC.
2. Keep signing keys exclusively in the observer boundary. Sign canonical, versioned event records with Ed25519 or an equivalent asymmetric signature; pin verifier public keys outside the producer trace.
3. Chain records with monotonic sequence numbers and previous-record hashes; anchor checkpoints in append-only or WORM storage.
4. Bind every tool execution to a model-response proposal and request receipt, and bind every effect observation to one dispatch, one transaction, and one authoritative state version.
5. Derive effects from the authoritative system-of-record audit stream or transaction log, not from agent-supplied annotations.
6. Add explicit partial-coverage and unavailable-observer outcomes. Missing or incomplete evidence must remain non-pass.
7. Test process restart, replay, duplicated requests, concurrent writes, observer outage, partial state reads, forged records and unauthorized local callers.
8. Obtain an external reviewer to audit the threat model, observer implementation, state coverage and evidence-verification protocol.

## Review conclusion

The new runtime makes a meaningful step beyond the original 36 synthetic trace mutations: all four named workflow families now execute through a separately running, gateway-owned state machine; tool preparations are correlated to the exact deterministic model proposal; and state observations are derived from the gateway's before/after state.

It does **not** close the trust-boundary findings above. In particular, the current loopback HTTP gateway is not authenticated or hardened against other local processes, the observer evidence is not cryptographically signed, and the four workflows remain in-memory synthetic integrations. The work is suitable as an executable reference harness and an input to external review—not as a production side-effect monitor or AI safety certification.


## v0.8 signed-evidence reassessment (26 December 2026)

The experimental follow-on in PR #77 addresses several implementation gaps:

- **Client authentication:** all evidence/tool API routes except the non-sensitive health endpoint now require a high-entropy bearer token. The token is delivered through process environment configuration and compared using a constant-time comparison.
- **Observer signatures:** the gateway loads an Ed25519 private key from an owner-only PEM file and signs canonical event digests. The private key is not returned in evidence.
- **Tamper-evident event chain:** each signed event includes a monotonic sequence, event type, run ID, out-of-band run nonce, payload, previous hash, event hash, signature and key fingerprint.
- **Verifier trust anchors:** the verifier requires an Ed25519 public key and expected nonce supplied outside the evidence. It rejects a public key supplied only by the evidence.
- **Completeness/replay checks:** the verifier checks chain continuity and exact signed coverage of model requests, model responses, tool dispatches and tool results.

These changes support a narrower claim: the supplied evidence was signed by the holder of the pinned Ed25519 key and its event sequence/content is internally consistent for the verifier's expected run nonce. They do not prove the gateway process was uncompromised, that its state observer covers anything outside the synthetic state store, or that the producer/model behaviour is truthful.

The hash chain is still in memory. No durable signed checkpoint or independently retained chain head is created. A compromised signing process or stolen private key can create a replacement valid chain. The shared bearer token is not an OS service identity and the loopback transport is not encrypted. The demo's Ed25519 key and token are generated for tests, not a managed production key lifecycle.

The self-review remains internal. External reviewer engagement and approval are still open under [Issue #76](https://github.com/Prakash-codeMaker/llm-safety-evaluator/issues/76). Do not claim external audit, production hardening, provider-wire capture, complete external side-effect observation, or safety certification.


## v0.9 durable journal reassessment (26 December 2026)

The follow-on in draft PR #79 adds an opt-in SQLite WAL journal with synchronous=FULL, and atomically records each signed event with a signed checkpoint. Startup recovery verifies the retained event/checkpoint sequence and reconstructs the gateway-owned synthetic run state. A dispatch left incomplete across a gateway restart is not automatically replayed.

This partially addresses the previous in-memory retention finding (F-05): local process restart recovery and detection of event/checkpoint modification or partial deletion are now exercised by regression tests. The scope is deliberately narrow. The SQLite database is not WORM storage, checkpoints are stored beside the journal, the checkpoint timestamp is the host clock, and the event/checkpoint signatures use the same observer key. If an attacker controls both the database and signing key, they can replace the history. A controller must export and retain checkpoints in a separately controlled system and pin the expected run ID, nonce, key, sequence and head to obtain an independent truncation/replacement check.

No new claim is made about external effect completeness, provider-wire capture, real services, production deployment or safety certification. The gateway remains a synthetic reference process with loopback HTTP and a shared bearer token. External review remains outstanding under Issue #76. The v0.9 layer is a durability improvement, not closure of the observer trust-boundary review.
