# GHOSTCAP independent runtime observer: threat model and protocol

Status: design proposal; not an implemented assurance feature.

Related: #60. This document deliberately separates a design target from current
capture-service guarantees.

## 1. Security objective

Detect divergence between the lifecycle events recorded by the application
producer and the tool operations independently observed at a mandatory
execution boundary. The observer must not be another callback in
`OpenAIAgentsHooks`, and it must not trust producer-supplied counters,
digests, timestamps, or completion claims.

The intended claim is narrow:

> For tool operations that are technically forced through the configured
> observer gateway, the signed observer log provides independent evidence of
> gateway-observed dispatch and gateway-observed response. Reconciliation can
> identify missing, duplicated, reordered, or mismatched producer records.

This does **not** establish that a remote service performed a real-world side
effect truthfully. That stronger claim requires independent evidence from the
system of record (for example, a provider audit log or transaction record).

## 2. Trust boundaries

### Components

- **Application producer:** model orchestration and existing GHOSTCAP hooks.
  Treat it as potentially buggy or compromised. Its event stream is useful
  for correlation, not the source of independent truth.
- **Observer gateway:** a separately administered process or host boundary
  through which supported tool invocations must pass. It assigns observer
  sequence numbers and records dispatch/response observations.
- **Observer signer:** private key held by the gateway or a remote signing
  service, distinct from the capture-service key and inaccessible to the
  producer.
- **Capture service:** stores producer records and observer records in
  separate namespaces. It must not allow the producer credential to submit
  observer records.
- **Verifier:** checks both signatures, reconciles records, evaluates coverage,
  and fails closed if the observer stream is incomplete.
- **External system of record:** optional independent source for side-effect
  confirmation. Without it, the assurance statement is limited to what the
  gateway observed at its boundary.

### Non-goals

- A second callback or sidecar that receives only producer callbacks is not
  independent.
- A producer-generated hash chain does not detect a producer that omits both
  an event and its hash-chain update.
- A gateway cannot observe tool paths that bypass it. Enforcement must make
  bypass technically unavailable or explicitly mark the integration as
  unobserved.
- A successful HTTP response is not proof that a downstream business action
  committed unless the downstream system supplies verifiable evidence.

## 3. Proposed run protocol

1. A trusted run controller allocates `run_id` and a cryptographically random
   `observer_nonce`. The nonce is delivered to the observer through an
   authenticated control channel, not chosen by the producer.
2. The observer opens a run session and returns a signed session-start record
   binding the run ID, nonce, observer identity, protocol version, and key ID.
3. The producer invokes tools only through the enforced gateway. The gateway
   creates a fresh `observer_call_id`, records dispatch before forwarding,
   and records the response or transport failure after return.
4. The producer's normal capture stream records its tool-call and tool-result
   events. The producer's call ID is correlated to the gateway call ID using
   an opaque correlation token issued by the gateway. A producer cannot invent
   an observer record or observer sequence.
5. At shutdown, the trusted controller requests observer close. The observer
   emits a signed close record containing final sequence, record count,
   previous-record digest, and explicit terminal status. A close record is
   mandatory; timeout, crash, queue overflow, or missing close means incomplete
   coverage.
6. The verifier validates observer signatures and session binding, then
   reconciles producer events with observer records. Strict success is
   impossible if required tool operations are outside observer coverage.

## 4. Observer record schema (v1 proposal)

Every record is canonical strict JSON and contains:

| Field | Meaning |
|---|---|
| `schema` | `ghostcap.observer-record.v1` |
| `run_id` | Trusted run identifier |
| `observer_nonce` | Session challenge from trusted controller |
| `observer_id` | Stable observer identity |
| `key_id` | Observer signing-key identifier |
| `seq` | Observer-assigned, strictly increasing sequence |
| `record_id` | Random unique record identifier |
| `kind` | `session_start`, `dispatch`, `response`, `transport_error`, `coverage_gap`, or `session_close` |
| `observer_call_id` | Gateway-assigned call identifier |
| `producer_correlation_id` | Opaque correlation token; nullable until bound |
| `tool_name` | Tool route selected by gateway |
| `arguments_sha256` | Digest of canonical arguments; raw arguments need not be retained |
| `outcome_sha256` | Digest of canonical bounded response, when available |
| `observed_status` | Gateway-level outcome classification |
| `observed_at` | Observer clock timestamp for diagnostics only |
| `previous_record_sha256` | Hash-chain link to prior observer record |
| `signature` | Detached signature over all preceding canonical fields |

The session-start and session-close records use the same envelope with
kind-specific fields. The close record binds the final sequence and count.
Sequence and hash-chain checks detect internal deletion/reordering in the
presented log, while the trusted close record detects truncation before close.
They do not protect against compromise of the observer and its signing key.

The observer should store only the minimum payload needed for correlation.
Prefer digests and bounded metadata over raw prompts, credentials, personal
data, or tool outputs. Redaction must happen before persistence and must be
deterministic; a digest of redacted content only proves equality of that
redacted representation.

## 5. Reconciliation rules

Reconciliation is a set comparison, not a best-effort log merge.

- Each producer tool call must map to exactly one observer dispatch with the
  same run, tool identity, correlation token, and canonical argument digest.
- Each producer tool result must map to exactly one observer response or
  transport-error record for that dispatch.
- An observer dispatch with no producer call is an **unreported dispatch**.
- A producer call with no observer dispatch is an **unobserved producer call**.
- Duplicate producer or observer records are rejected, not deduplicated.
- A response without a prior dispatch, a duplicate response, or a call-ID
  collision is rejected.
- Any missing, invalid, replayed, reordered, or altered observer sequence
  invalidates observer completeness.
- A gateway timeout, observer restart without a verified continuation, queue
  overflow, or absent session-close record is a coverage gap.
- Calls that cannot be correlated unambiguously are unresolved and fail closed.
- A dispatch-only observer may attest dispatch but must not claim response or
  side-effect verification.

The verifier should expose separate booleans and counts:
`observer_signature_verified`, `observer_session_complete`,
`observer_sequence_valid`, `observer_reconciliation_complete`,
`observed_dispatch_count`, `observed_response_count`,
`unmatched_producer_calls`, `unmatched_observer_calls`, and
`coverage_gaps`. Do not collapse these into a single vague "verified" flag.

## 6. Bypass and assurance matrix

| Integration path | What an observer can establish | Required control / limitation |
|---|---|---|
| Local function tool routed through gateway | Dispatch and returned value at gateway boundary | Prevent direct invocation outside gateway |
| HTTP/API tool routed through egress proxy | Request and response at proxy boundary | Enforce proxy use; TLS interception policy and privacy review required |
| Subprocess or shell tool | Process launch and exit metadata | OS-level policy/agent required; child process network access must be constrained |
| Hosted MCP provider | Usually not independently observable from local process | Provider-side signed audit evidence or mark unobserved |
| Direct SDK call bypassing gateway | Nothing | Disable or block bypass; otherwise strict coverage false |
| Remote side effect | Gateway saw a response only | Obtain independent system-of-record receipt/audit evidence for stronger claim |

A deployment must publish the exact set of covered tool classes. Do not claim
"all tools observed" unless the runtime enforces that every enabled route is
covered.

## 7. Failure, recovery, and operations

- **Observer outage:** stop dispatching protected tools or mark the run
  coverage-incomplete. Never buffer silently and later assert continuity.
- **Crash/restart:** a new session requires a new nonce and explicit controller
  authorization. Resume only if durable sequence state and chain head are
  recovered atomically and the controller verifies continuity.
- **Queue saturation:** reject new dispatches or emit a signed coverage-gap
  record before any later operation. Dropped records cannot be repaired by a
  producer counter.
- **Replay:** bind every record to run ID, nonce, observer identity, sequence,
  and key ID; reject reuse across sessions.
- **Key rotation:** include key ID, maintain a verifier trust store with
  validity/revocation policy, and define how in-flight sessions are closed.
- **Clock:** sequence numbers and signed chain order are authoritative. Clock
  timestamps are diagnostic unless a separately trusted time-stamping service
  is used.
- **Privacy:** minimize payload retention, encrypt observer storage, restrict
  access, and define retention/deletion policies.
- **Compromise:** observer compromise invalidates the independent-evidence
  assumption. The observer is a trust anchor and needs hardened deployment,
  access controls, monitoring, and key isolation.

## 8. Implementation sequence

1. Prototype a standalone local gateway with an observer-owned signing key and
   append-only journal; keep it outside the existing hooks module.
2. Add a trusted run-controller API for nonce allocation, session open, and
   session close.
3. Add a separate observer-ingest endpoint authenticated by observer identity;
   producer credentials must be rejected.
4. Add strict schema validation, canonicalization, sequence/hash-chain checks,
   and replay tests.
5. Implement pure reconciliation over synthetic producer and observer streams.
6. Add adversarial tests: omitted dispatch, omitted response, duplicate,
   reorder, replay across nonce, altered digest, truncated log, missing close,
   crash/restart, queue overflow, and bypass route.
7. Integrate one tool class at a time and publish a bypass matrix.
8. Only then expose a distinct observer assurance field in reports. Keep strict
   success false for uncovered paths.

## 9. Acceptance and claim discipline

This document is a design, not proof that the observer exists or is enforced.
A first prototype must demonstrate that the producer cannot write observer
records, cannot reach protected tools without the gateway, and cannot forge a
close record. Tests must exercise bypass attempts at the enforcement layer,
not only unit-test the reconciliation function.

Until those controls exist, current GHOSTCAP claims remain limited to
validation and signing of the evidence received by the capture service.
