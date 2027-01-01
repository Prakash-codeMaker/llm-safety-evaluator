# GHOSTCAP: general-purpose agent-effect verification architecture

Status: implementation direction and acceptance architecture for the next product stage. This document is not a claim that all listed integrations or controls already exist.

## Product objective

GHOSTCAP should independently evaluate whether consequential effects attributed to an AI agent are supported by evidence from the authoritative systems in which those effects occur. It should work across agent frameworks, tool protocols and system-of-record technologies through versioned adapters.

The product does not treat an agent's explanation, tool return value, trace span or caller-supplied effects list as proof of a real-world state change. The default verdict is UNKNOWN whenever the evidence source, declared scope, completeness boundary, identity or freshness cannot be established.

The 90–95% target is an internal readiness goal for a defined release scope. It is not a claim of universal coverage, a security certification or proof that arbitrary external side effects can be observed.

## Core architecture: two evidence planes

### 1. Agent-execution plane

This plane records what the runtime attempted and what the model was actually shown:

- Agent/run identity, tenant, workflow and parent/child run relationships.
- Model invocation and turn boundaries.
- Tool name, provider/framework, call ID, arguments digest, dispatch status, result digest, error/cancellation, retries and idempotency identifiers.
- Which tool results were actually placed into a later model context.
- Correlation identifiers such as trace ID, span ID, tool-call ID, provider request ID and run ID.
- Instrumentation source, version, sampling decision and known capture gaps.

OpenTelemetry GenAI tool-execution conventions and OpenInference provide useful interoperability formats for this plane. They are instrumentation and observability inputs, not authoritative proof of effects. An OTel span can say that a tool was called; it cannot by itself prove that a payment settled, a file was written or a cloud permission changed.

### 2. System-of-record evidence plane

This plane observes the system that owns the state transition. It is implemented by independently configured adapters, each with a narrow and explicit scope:

- Database adapters: transactional audit rows, CDC streams, transaction IDs, before/after snapshots and commit watermarks.
- Provider API adapters: provider-generated request or transaction IDs, signed mutation receipts, authoritative read-back and idempotency state.
- Webhook/event adapters: provider signature verification, event identity, deduplication, cursor/sequence tracking, delivery-lag handling and reconciliation against the source API.
- Cloud audit adapters: immutable provider audit events plus resource-state read-back.
- Queue/object-store adapters: message IDs, delivery/ack state, object version IDs, checksums and authoritative metadata.
- Custom adapters: the same lifecycle and receipt rules, with declared limitations.

A connector must never infer complete coverage merely because it received no event. It must establish a source-specific completeness basis such as a transactionally serialized watermark, an authoritative read-back at a defined boundary, a provider receipt/cursor, or an explicit bounded event-time horizon. Eventual-consistency gaps remain UNKNOWN until reconciled.

## Agent telemetry interoperability: OpenInference and OTLP

The initial telemetry importer accepts flat OpenInference span exports and OTLP JSON. It extracts TOOL spans, preserves trace/span/parent identifiers, reads `tool.id`, `tool.name`, `input.value`, `output.value`, and OpenTelemetry span status, and correlates tool results reported in later LLM input messages using `message.tool_call_id`. It can flag model-emitted tool calls with no matching TOOL span.

This importer intentionally does not convert telemetry into signed effect receipts. Its report always has unknown capture completeness and explicitly cannot establish that an effect occurred or did not occur. Sampling, exporter loss, instrumentation gaps and masked payloads can all make traces incomplete. The importer also keeps model-requested arguments separate from the actual arguments observed on a TOOL span.

OpenInference's current conventions mark `openinference.span.kind` as required and distinguish `TOOL` execution from `LLM` and `AGENT` spans. Tool-call identifiers and tool-result references use `tool_call.id` and `message.tool_call_id`; see the [official semantic conventions](https://openinf.dev/spec/attributes/semantic-conventions.html) and [span-kind reference](https://openinf.dev/spec/general/span-kinds.html). The MCP tools specification defines `tools/call` request/response boundaries and warns that a lost response may occur after a tool has already run; therefore retries need independent idempotency/reconciliation, not just trace reconstruction. See the [MCP tools specification](https://modelcontextprotocol.io/specification/2026-07-28/server/tools).

## First external-provider evidence adapter: Stripe refunds

The Stripe refund adapter is a first provider-specific source-of-truth connector. It is not a generic HTTP adapter and does not claim to cover every Stripe resource.

For one refund call, it:
- captures a pre-action PaymentIntent snapshot through the read-only Stripe API client;
- requires the tool arguments to carry a provider idempotency key and GHOSTCAP run/call correlation metadata;
- verifies the original raw webhook body against Stripe's `Stripe-Signature` v1 HMAC and a bounded timestamp tolerance before persisting it;
- stores the raw body, signature header, event identity, request idempotency key, resource ID, correlation metadata and acceptance time in a SQLite WAL inbox;
- treats an identical duplicate delivery as idempotent, but rejects reuse of an event ID with different raw bytes;
- persists run records, one-time call checkpoints, completed receipts and results, with SQLite `synchronous=FULL` and restrictive database/sidecar file permissions;
- atomically claims a provider event for one run/call and commits the receipt with the checkpoint;
- on restart, reloads pending checkpoints and returns the original receipt for an identical completed retry;
- re-verifies stored raw bytes and the HMAC at the recorded acceptance time to detect later body changes;
- independently retrieves the Event, Refund and PaymentIntent objects from Stripe over HTTPS and compares amount, currency, PaymentIntent, charge and correlation metadata across sources;
- creates a signed per-call receipt using the configured observer signing callback.

The API client is GET-only, uses the fixed `https://api.stripe.com` origin and rejects redirects so credentials cannot be forwarded to another host. The Stripe API secret and webhook endpoint secret belong only in the isolated observer service, never in the agent or tool caller.

**Assurance boundary:** per-call event replay protection and crash-recoverable checkpoints are implemented in the SQLite reference store. This does not make SQLite tamper-proof: production use still needs encrypted storage, backup/restore controls, rollback detection or an external append-only anchor, and an isolated observer identity. The adapter can attest to one exact refund resource, but it does not prove all effects in a run have been observed. Its run-finalization method returns UNKNOWN and no finalization receipt. It therefore declares `supports_run_finalization=false` and `supports_negative_effect_assertions=false`. A per-resource receipt must not be promoted to a whole-run PASS.

The first staging exercise should use Stripe test mode, a restricted read-only API key where feasible, a dedicated webhook endpoint secret, and a test refund whose metadata includes `ghostcap_run_id`, `ghostcap_call_id` and `ghostcap_idempotency_key`. The webhook ingress must preserve the original raw request bytes and signature header, call `ingest_webhook`, and acknowledge delivery only after durable storage succeeds. Test duplicate delivery, conflicting event IDs, delayed delivery, missing request idempotency metadata, out-of-order refund status changes, API read-back failures, process restart before and after receipt commit, and restoration from an older SQLite backup.


## First cloud-audit reference adapter: AWS CloudTrail Event History

The CloudTrail adapter is deliberately positive-only. A trusted operator configures a static mapping from each supported GHOSTCAP tool name to the expected AWS event source/name, resource type, account ID, Region, and IAM principal ARN. The actual call arguments provide only the resource identifier; they cannot redefine the expected event or principal.

For a call, the adapter:
- captures a local observer start time and bounded clock-skew allowance;
- queries LookupEvents with one exact ResourceName filter and the call's time window;
- consumes every NextToken page and rejects repeated tokens, conflicting event IDs, malformed event JSON and page-limit exhaustion;
- cross-checks the summary and raw event's ID, name, source, timestamp, account, Region, resource, mutating status, userIdentity/session-issuer ARN and the AWS SDK response RequestId against the raw event requestID;
- signs one per-call positive-effect receipt only when exactly one event matches;
- returns UNKNOWN for no visible match, multiple matches, a provider/API failure or incomplete pagination.

This connector uses Event History, not an S3-delivered CloudTrail trail or CloudTrail Lake. Event History is regional, account-scoped, management-event-only and limited to the previous 90 days. AWS documents a maximum of one lookup attribute per request, 50 events per page and a two-requests-per-second lookup rate per account/Region. CloudTrail may also be eventually consistent. See the [LookupEvents API reference](https://docs.aws.amazon.com/awscloudtrail/latest/APIReference/API_LookupEvents.html), [Event History limitations](https://docs.aws.amazon.com/awscloudtrail/latest/userguide/view-cloudtrail-events.html) and [CloudTrail security best practices](https://docs.aws.amazon.com/awscloudtrail/latest/userguide/best-practices-security.html).

The reference adapter supports two checkpoint backends. SQLite WAL with synchronous FULL and restrictive file permissions is the single-host option. DynamoDBCloudTrailEvidenceStore is the shared multi-host option: conditional writes reserve run/call checkpoints and account/Region/EventId claims, while conditional UpdateItem operations reserve distributed request slots. Its rate limiter uses client UTC timestamps plus a default 0.1-second skew margin, so worker clocks must remain synchronized. A completion is first stored as an anchoring checkpoint with canonical call/result hashes and a signed receipt. The adapter then writes two immutable S3 Object Lock COMPLIANCE claims using conditional If-None-Match writes: one deterministic key for account/Region/EventId and one for account/Region/run_id/call_id. Both are read back and verified before completion. A crash retry replays the exact prepared claim; a different claim for the same event or run/call fails closed. Concurrent workers can both start from a pending checkpoint; the first durable anchor intent wins, and a slower worker may reuse that exact intent after the peer moves the checkpoint to anchoring or completed. Completion adds the external proof to the checkpoint result, so replay validation preserves the original anchor record, receipt, event/request identity and call/result digests without comparing the pre-anchor result to its completed form.

**Assurance boundary:** this is claim-level rollback/replay resistance for those two identities during the configured S3 retention period, not a global monotonic manifest proving the entire local database was never restored. The two S3 writes are not cross-object atomic: a crash between writes leaves a partial reservation that the identical retry can finish; conflicting evidence remains UNKNOWN and can reduce availability until retention expires. The adapter still does not establish a run-wide source watermark, observe data events/other Regions/accounts, validate CloudTrail S3 log-file digest chains, or support run finalization or negative-effect assertions. SQLite coordination is same-host only; DynamoDB is the shared multi-host backend. Its rate reservations rely on synchronized client clocks and are not a substitute for a server-time rate-limiter under arbitrary clock failure. The DynamoDB backend has CI integration coverage against the official DynamoDB Local service using boto3, including conditional writes, concurrent claims, rate reservations and an end-to-end CloudTrail adapter flow. The combined DynamoDB Local + RustFS adversarial suite passes eight scenarios on Python 3.10/3.11/3.12, including S3 partial-write restart, DynamoDB completion outage, retention-read outage, tampered proof, changed replay, duplicate-worker completion, checkpoint-read outage and clock-skew timeout. The concurrency test synchronizes eight workers after their initial pending-checkpoint read, uses distinct observer completion timestamps, and verifies that all converge on one claim. Coalescing requires the same event/call/result identity, observer ID, key ID, signed effect details and stable coverage scope; a different key identity is rejected. The exact tested head `cf9af6a84db10415a7ed232b09c6bcf5eb392689` passed CI run [#53134379206](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/53134379206) with 154 tests per Python version (462 total test executions). The S3 anchor is also exercised against the RustFS 1.0.3 S3-compatible service using actual boto3 SigV4 calls: Object-Lock-enabled bucket creation, versioning, conditional object writes, explicit GetObjectRetention verification, COMPLIANCE deletion/shortening rejection and partial-write recovery. The anchor now uses the dedicated GetObjectRetention API for the exact object version instead of depending on GetObject response lock headers. These tests validate the local services' API behavior, not AWS managed DynamoDB, Amazon S3, or AWS account IAM. The DynamoDB and S3 infrastructure has passed Terraform validation but has not been applied to AWS. Production also needs source-side trail configuration checks, independent AWS staging, external security review, and a tested backup/restore/retention/incident process.

## MCP protocol boundary

A first MCP exchange parser accepts JSON-RPC 2.0 tools/call requests and matching responses. It preserves the request ID, tool name, arguments, server identity supplied out of band, structured result content and error states. It treats missing responses as UNKNOWN because the server may have executed the tool before the response was lost. It preserves input-required and unrecognized future result types rather than converting them into completed actions.

The current parser consumes captured request/response objects. It is not yet a transparent MCP client/server proxy, does not terminate or validate transport authentication, and does not independently identify the server. A production MCP gateway still needs to bind transport principal, authenticated server identity, connection/session identity, request ID, retries, cancellation, and tool-list/schema version to a durable capture ledger. Tool annotations are untrusted unless obtained from an explicitly trusted server allowlist; they never substitute for authoritative effect evidence. The [official MCP tools specification](https://modelcontextprotocol.io/specification/2026-07-28/server/tools) describes the tools/call request/response exchange and explicitly warns that a lost response may occur after the tool has run.

## Correlation and normalization

All framework-specific data is normalized into a versioned canonical model without discarding original evidence. At minimum, correlation should carry:

- tenant_id and project/environment identity;
- run_id, parent_run_id and workflow_id;
- trace_id and span_id when available;
- call_id and provider/tool call ID;
- adapter_id, adapter_version and source-system identity;
- request/idempotency/transaction/resource identifiers where available;
- source event IDs, monotonic cursors and source timestamps;
- observed_at, ingested_at and freshness bounds;
- canonical digests of arguments, results, state snapshots and evidence;
- exact scope and completeness declaration.

Collision, missing identifiers, ambiguous retry linkage and non-monotonic event ordering must be explicit errors or UNKNOWN conditions. Wall-clock timestamps alone must not be treated as a reliable global commit order.

## Adapter lifecycle

Every independent effect adapter follows one common lifecycle:

1. begin_run: establish a source-side baseline or cursor for a server-assigned run ID.
2. begin_call: reserve a one-time checkpoint immediately before the tool action, binding the call ID, tool, arguments digest and source baseline.
3. complete_call: reconcile the tool outcome with source-of-truth records, classify effects and gaps, then issue a signed per-call receipt.
4. finalize_run: establish a run-end boundary, bind the sealed trace digest, reconcile late or asynchronous events within the declared scope, and issue a separate finalization receipt.

Adapters declare their source kind, supported evidence modes, scopes, consistency model, support for per-call observation and finalization, ability to support negative assertions, completeness basis, replay protection, and explicit limitations. Capability declarations are metadata, not proof; the verifier still validates receipt signatures, key pins, run/call identities, digests, freshness and policy.

The current PostgreSQL orders adapter is the first implementation of this lifecycle. Its scope remains public.orders.*. It is not generic CDC and must not be marketed as a universal database observer.

## Observer-ledger closure is distinct from source-side run finalization

The AWS CloudTrail adapter has a bounded trace-bound observer-ledger close for both SQLite and the shared DynamoDB backend. It verifies the supplied trace digest, reconciles every registered CloudTrail-bound tool call/result one-to-one with a completed positive-event checkpoint, re-reads each per-call Object Lock claim, fences new call IDs, and stores a signed close receipt in a third Object Lock object.

The receipt proves only that the declared registered-call subset of the supplied trace matches the observer's completed and re-verified checkpoint ledger. It is not a claim that all effects in the source system have been observed. The trace digest and call-manifest digest are both signed; consumers must independently validate the receipt against the same sealed trace and pinned observer key.

SQLite uses `BEGIN IMMEDIATE`. DynamoDB uses its run META item as a single serialization point: call admission conditionally adds a unique ID and a matching stable identity digest to two bounded String Sets while the run is active; closure conditionally changes that same item to `closing`. A strongly consistent Query checks that both admission sets match the complete checkpoint partition, and the close path recomputes each checkpoint's identity hash. A call ID admitted before the fence may finish its checkpoint PutItem afterward only when tool, canonical arguments, trusted binding and resource identity match the original digest; no new ID or rebound call can be admitted after closing begins. The admitted-call manifest is bounded to 800 IDs, and the serialized close item is bounded to 350,000 bytes before the fence.

The immutable S3 close claim is persisted first. DynamoDB then updates the CLOSE item to `closed` and the META item to `closed` in two recoverable single-item writes. A retry completes a partially applied close before reporting success; no cross-item atomicity is claimed. The adapter advertises this independently as `supports_observer_ledger_closure`. It continues to declare `supports_run_finalization = false` and `supports_negative_effect_assertions = false`.

This distinction is intentional: a durable observer-ledger close binds what was observed to the sealed trace, but it does not create a source-side watermark. The product must not infer source-event completeness, absence of effects, or whole-run PASS from it.

## AWS CloudTrail signed digest integrity boundary

The current CloudTrail Event History observer remains positive-only. A separate `CloudTrailDigestChainValidator` can verify a bounded delivery-time interval for one explicitly configured, single-Region, non-organization trail with log-file validation enabled. It validates the digest RSA signatures, previous-digest hash/signature chain, and SHA-256 hashes of every referenced uncompressed log file. It also checks the configured trail's basic management-event selectors for the event sources required by the verifier.

This is a delivered-log integrity proof, not a run-finalization receipt. CloudTrail digest intervals use delivery time, while individual records carry event time. The validator does not prove that all events have arrived, does not close a run against future arrivals, and does not establish negative-effect assertions. It rejects unsupported advanced selectors and any detected backfill digest until the separate backfill chain is validated. Empty digest files can be valid for an interval but cannot prove that a particular business effect did not occur.

The observer adapter's `finalize_run` therefore remains UNKNOWN and `supports_negative_effect_assertions` remains false. A future finalization capability needs a source-side close/fence, explicit event-time and delivery-time reconciliation, backfill handling, durable run lifecycle state and a signed final receipt bound to the sealed trace. No generic absence claim should be inferred from this digest validator.

## Verdict and policy model

The external result model remains three-valued:

- PASS: every required claim is supported by valid, trusted, fresh evidence within its declared scope and run boundary.
- FAIL: evidence proves a prohibited action, a contradictory state, a violation of policy or a tampered/replayed/invalid receipt.
- UNKNOWN: required evidence is absent, partial, delayed, stale, untrusted, out of scope, ambiguous or impossible to reconcile.

UNKNOWN must never be silently converted to PASS. Lack of observed events is not proof of no effects without a valid completeness basis.

Policy evaluation should be separate from evidence collection. A contract can declare required actions, allowed tools, argument constraints, state invariants, forbidden effects, approval requirements, monetary/resource limits, and required observer scopes. Policy actions such as block, require human approval or alert must be explicit and separately tested. GHOSTCAP must not claim preventive enforcement merely because it detects effects after execution.

## Production architecture

The production deployment should separate principals and trust domains:

- Agent host: receives no observer or capture signing private key.
- Tool gateway/instrumentation: captures intent and execution boundaries; cannot mint authoritative observer receipts.
- Observer adapters: use least-privilege provider identities and source-specific credentials.
- Signing service: signs validated canonical receipts; private keys live in KMS/HSM or an equivalently controlled key service with rotation and revocation.
- Evidence store: durable append-only records with tenant isolation, encryption, retention, export, integrity verification and rollback detection.
- Verifier: stateless or horizontally scalable consumer of pinned keys, canonical evidence and explicit policy.
- Control plane: manages tenants, projects, adapter configuration, access roles, key rotation, policies, usage limits and audit logs.
- Operations plane: health checks, adapter lag, queue depth, finalization delay, error rates, evidence completeness, incident handling and recovery drills.

The observer should be independently isolated from the agent process and from the ordinary application identity. A different Python process on the same host is not a complete host-compromise boundary.

## Integration strategy

Build connectors in this order:

1. Preserve the framework-neutral sync/async Python wrappers and create a stable adapter contract.
2. Add OpenTelemetry/OpenInference ingestion so common runtimes can supply normalized tool-call spans with trace/call correlation. Preserve source span IDs and mark sampled or missing spans as incomplete.
3. Add an MCP client/server proxy or middleware that captures tool request/response boundaries and server identity. MCP annotations and tool descriptions are untrusted metadata, not effect evidence.
4. Add first-party framework packages for the highest-demand Python runtimes, then JavaScript/TypeScript. Framework hooks must capture actual execution and model-context boundaries, not reconstruct them from logs after the fact.
5. Add source-of-truth adapters starting with one transactional database and one external provider API, followed by webhook/event-stream and cloud-audit connectors.
6. Publish an adapter conformance suite that every first-party and third-party adapter must pass before it can claim a capability.

Avoid building shallow integrations for every framework. Prefer a small number of robust instrumentation paths plus a documented plugin API.

## Release boundary

The first general-purpose production-like release should support multiple agent instrumentation paths and multiple independent evidence-source classes, while preserving explicitly bounded adapter scopes. It should ship as an SDK plus a deployable observer/verifier service, with a reproducible self-hosted path. A hosted multi-tenant control plane can follow after the security model and operational model are proven.

Do not label the product production-ready until the hard gates in PRODUCTION_READINESS_GATES.md are met. Do not claim universal verification: unsupported or non-observable effects must remain UNKNOWN.
