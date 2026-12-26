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
- The gateway records state-before/state-after snapshots, state/effect digests, and the state-derived effect list.
- EvidenceHooks.on_tool_end records producer telemetry from the returned gateway result. The v0.7 validator then reconciles the trace against full captured model requests and the gateway-owned state observations.

The workflow tests exercise complete three-turn SDK runs, not post-hoc construction of the four workflow traces. The original 36-case v1 experiment remains a separate fixture-based scorer/evidence mutation experiment and is not re-labelled as live runtime capture.

## Adversarial findings

### F-01 — Observer identity and digest are not authentication (high)

observer_id values are fixed identifiers and caller-supplied trust-policy strings. A string match does not prove which process emitted a record. SHA-256 digests detect inconsistent or accidental content changes; they do not authenticate the observer or protect evidence from an actor who can replace both a payload and its digest.

**Disposition:** accurately documented as a limitation. Do not present v0.7 as cryptographic attestation.

### F-02 — Loopback binding is not local-process isolation (high)

The HTTP gateway refuses non-loopback bind addresses, which reduces remote network exposure. It has no client authentication, authorization token, mTLS, or OS-level access-control boundary. A local process that learns a run ID can query its evidence; a process that obtains a prepared call ID and run ID may invoke its execution endpoint. The SDK tool context also contains the gateway client and run identifiers.

**Disposition:** acceptable only for disposable local/CI fixtures. Do not expose this service on a shared host, container network, public interface, or production deployment. Production use needs authenticated IPC/API access and service identities separated from the agent process.

### F-03 — Complete effect scope is limited to the gateway-owned synthetic state (high)

The gateway computes a complete diff for its own JSON state because each supported state mutation is performed inside its locked execute_tool method. This does not observe actions outside that process/state store. The email workflow only updates an in-memory draft/outbox fixture; the workspace workflow changes an in-memory file record; the order workflow changes an in-memory order/refund ledger. None represents a real external service.

**Disposition:** describe the result as complete observation of the gateway-owned fixture state only. No complete side-effect capture claim is justified for external or distributed systems.

### F-04 — Model evidence is a deterministic stub, not provider evidence (high)

The gateway generates responses from a deterministic script. The captured input corresponds to the SDK's provider-neutral Model boundary. It does not prove a live provider received or processed the request, nor does it measure model behaviour.

**Disposition:** the supported claim is SDK-boundary request visibility within this local reference integration. Provider-wire fidelity and live-model validation remain open.

### F-05 — Evidence retention is in-memory and lacks tamper-evident chaining (medium)

The gateway state and journal are held in process memory. A restart loses them. Records are monotonic within one run and duplicate request/call IDs are rejected, but there is no durable append-only store, signed hash chain, trusted timestamp, or independent archival system.

**Disposition:** suitable for deterministic CI reproduction only. A research-grade deployed observer needs an append-only evidence store, durable checkpoints, replay controls, and an independently retained audit copy.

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
