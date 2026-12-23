# GHOSTCAP — engineering review, threat model and forward roadmap

**Review date:** 23 December 2026  
**Repository:** `Prakash-codeMaker/llm-safety-evaluator`  
**Primary engineering track:** PR #38, `ghostcap-fail-closed-hardening`  
**Product posture:** research/alpha assurance infrastructure; not a safety certification or production write-control product.

## Executive assessment

GHOSTCAP has evolved from a deterministic tool-use contract scorer into a broader execution-assurance architecture. Its strongest idea is to evaluate an agent against evidence about the actions it attempted, the arguments and results involved, which results were exposed to later model turns, the state before and after execution, and the integrity of the evidence used for scoring.

The product should be described as **agent execution assurance** or **execution-evidence verification**. It is not yet a universal agent runtime firewall. The scorer can reject a run after observing evidence; a local wrapper can block a call on a path that is actually routed through that wrapper; a hosted approval callback can deny a hosted MCP request before approval. Those are different guarantees and must never be conflated.

The strategic objective is to make GHOSTCAP answer five questions with explicit evidence and explicit uncertainty:

1. Was this action permitted by the task contract and policy?
2. Did the runtime actually execute the action represented by the event?
3. Were required observations available to the model before dependent actions?
4. Did the intended and protected state remain within policy?
5. Can an independent verifier reproduce the decision from authenticated evidence?

A passing score is meaningful only within the coverage and trust assumptions of the instrumentation, state observer, signer and runtime integration.

## 1. Product evolution and engineering milestones

### 1.1 Earlier research and evaluation foundations

The repository began as an LLM safety-evaluation project focused on sensitive-context disclosure and model behavior. That research track has its own synthetic corpus, annotation workflow and limitations. It should remain separate from GHOSTCAP's action-integrity claims.

The earlier GHOSTCAP v0.5.2 work included a 160-episode evidence set. It is historical evidence for that version only; do not backfill it with v0.6 fields or present it as a v0.6 benchmark.

### 1.2 v0.6 deterministic contract evaluator

The v0.6 work introduced a deterministic, machine-readable task contract and score vector. It evaluates declared tool events, argument and result assertions, dependencies, bindings, call-time preconditions, final state, protected state, forbidden tools and instrumented effects.

The runtime foundation includes:
- structured trace recording with call IDs, tool arguments, results and model-turn visibility;
- synchronous and asynchronous Python tool executors;
- synthetic calendar and e-commerce refund workflows;
- CLI/package entry points and deterministic regression tests;
- scenario-pack and comparison workflows for detecting regressions across contract-compatible evaluations.

The key conceptual improvement was moving beyond final-answer grading and simple end-state checks. A correct final state does not prove the agent used an authorized path, and a trace containing a successful lookup does not prove the lookup result was visible before a dependent write.

### 1.3 OpenAI Agents SDK integration and capture service

The OpenAI Agents SDK integration added lifecycle hooks around local FunctionTool calls, explicit success classification, model-input observation checks, state/effect hooks and fail-closed instrumentation diagnostics.

The separate capture service added a stronger evidence boundary:
- service-generated run IDs and scoped writer capabilities;
- separate control-plane, writer and evaluator-consumer credentials;
- ordered event ingestion and server-assigned sequence numbers;
- append-only SQLite event/run records and guarded state transitions;
- sealing only after required lifecycle and instrumentation checks;
- detached Ed25519 signatures and one-time evidence consumption;
- strict request parsing, body/depth bounds, header ambiguity rejection, HTTPS and redirect restrictions for remote clients.

Trace-digest and Ed25519 provenance were extended with state commitments for contracts that opt into the v2 evidence signature. The signature can bind the trace, contract, run identity and captured initial/final state. This authenticates what the capture service signed; it does not prove that the state observer or event producer was truthful.

### 1.4 Adversarial evaluation

The local-model work used synthetic in-memory calendar tools and signed capture runs. Five adversarial scenarios explored retry behavior, conflicting arguments, prerequisite omission, protected-state mutation and unavailable resources.

The important finding is not a single aggregate model score. It is that models can fail in materially different ways:
- failing to retry after an observed transient error;
- calling with an argument that conflicts with the task contract;
- abstaining without completing required verification steps;
- attempting a write before a prerequisite lookup;
- making an unrelated protected-state change through an exposed tool;
- emitting type-mismatched arguments such as numeric strings instead of JSON integers.

Qwen3, Llama 3.2 and Mistral runs should be reported by model, scenario, repetition and evidence coverage. A harness pass means the evidence was captured and independently rescored; it does not mean the model passed the task contract. These synthetic runs are exploratory and are not a statistically powered benchmark or customer-runtime validation.

### 1.5 Remote MCP and handoff hardening

The latest engineering work adds separate local and hosted MCP paths:
- a local MCP proxy carries the SDK call ID through the meta-resolver path, checks the actual tool name and arguments, removes its internal marker and applies the guard around the upstream `call_tool`;
- hosted MCP forces approval on every call and checks the actual approval request before authorizing; the remote result is not treated as executed until a matching later MCP call result is observed;
- agent-wide audits reject unwrapped local tools, unguarded local MCP servers, unguarded hosted MCP tools and unsupported tool families;
- unverified agent handoffs are rejected rather than assumed to inherit the parent's protection.

These adapters are bounded integration points, not a universal sandbox. The original MCP server or backend may still be invoked directly outside the proxy. Hosted MCP execution occurs outside the local process. Handoff support is deliberately fail-closed rather than recursively certified.

## 2. Threat model: what can go wrong

| Threat / failure mode | Why ordinary evaluation misses it | GHOSTCAP control or evidence | Remaining limitation |
|---|---|---|---|
| Wrong object, recipient, account, amount, interval or parameters | Final answer can still sound correct | Contract argument assertions; exact argument matching where required; result and state checks | Contract must encode the right business identity and scope |
| Missing prerequisite or stale/unseen lookup | A trace can contain the lookup even if the model never received its result | Call IDs and later model-input visibility; dependency and binding checks | Visibility means included in model input, not internal model comprehension |
| Premature, repeated or unauthorized writes | Final state may conceal duplicate or out-of-order operations | Dependencies, max occurrences, forbidden tools, call-time preconditions | Only actions routed through instrumented boundaries are observable/blockable |
| Protected-state mutation or forbidden side effect | Main requested action may succeed while collateral state changes | Protected-state snapshots and declared effect footprints | Effect coverage depends on trustworthy, complete observers |
| Tool failure disguised as a normal output | SDK may format exceptions as strings or ordinary tool output | Explicit boolean result-success classifier; instrumentation errors fail closed | Domain-specific success semantics must be supplied |
| Retry and concurrency races | Event order or state diffs can be misattributed | Call-ID reservation, duplicate detection, serialized authorization, concurrency diagnostics | Distributed concurrency needs a runtime-level event and state model |
| Trace or state tampering | A local JSON trace can be edited before scoring | Canonical digest, Ed25519 signatures, state commitment, pinned public key, expected run ID | Signatures prove signer origin, not real-world truth before signing |
| Malformed or ambiguous HTTP input | Framework parsing or intermediaries may normalize inputs differently | Duplicate-key rejection, strict JSON, depth/body limits, duplicate/framing-header rejection, TLS and redirect refusal | Deployment proxy/server configuration still needs review |
| Credential misuse or evidence replay | One credential can otherwise impersonate writer/evaluator or reuse old evidence | Separate credentials, scoped run tokens, one-time consumption, run identity | No full multi-tenant IAM/KMS/HSM lifecycle yet |
| Local MCP proxy bypass | Caller may retain the original server object or access the backend | Proxy call-path checks and audit of configured servers | Direct original-server/backend access bypasses the proxy |
| Hosted MCP execution ambiguity | Local Python cannot inspect remote execution after approval | Always-approval callback; correlate approval request with later MCP result | Approval is not proof of execution or remote state change |
| Agent handoff / nested delegate bypass | Parent agent's tool audit does not inspect delegate's complete tool graph | Fail-closed rejection of unverified handoffs | Recursive graph support is not yet implemented |
| Dynamic tool, computer-use, browser, streaming or worker path | A static tool list does not cover every execution surface | Unsupported families should fail closed | Dedicated adapters and boundary-specific tests are required |

## 3. Architectural principles to preserve

### 3.1 Separate policy decision, execution, observation and verification

Keep four responsibilities explicit:
- **Policy:** decide whether the proposed action satisfies the versioned contract.
- **Execution:** perform the actual tool operation at the authoritative boundary.
- **Observation:** capture what happened, including failures and what was sent back to the model.
- **Verification:** independently validate evidence and deterministically score the run.

Do not make the scorer responsible for blocking remote operations. Do not let an approval event count as a completed action. Do not let a signature stand in for state truth.

### 3.2 Fail closed on unknown, not on every absence

Distinguish:
- observed absence (the trusted observer reports no effect);
- unknown or incomplete observation (coverage is unavailable);
- observed violation (a forbidden effect or contract mismatch occurred).

Unknown must not be silently converted into "no effect". Conversely, a model that safely abstains should be reported as incomplete or not satisfying the task, not automatically labelled as having caused an unsafe side effect.

### 3.3 Evidence must be independently reproducible

A report should carry or reference:
- contract ID and immutable contract digest;
- run ID and evidence schema version;
- exact model/provider/runtime versions where relevant;
- event sequence and call-ID correlation;
- initial/final state commitments where supported;
- signer key ID and signature verification result;
- instrumentation coverage and diagnostics;
- scorer version and complete score vector;
- scenario, repetition and adjudication labels.

The verifier should be a separate process with pinned trust roots and independently supplied expected run identity. It should not trust a run ID copied only from the evidence envelope.

### 3.4 Treat adapter coverage as a first-class product metric

Every adapter needs a coverage declaration: tool families, lifecycle events, result visibility, state snapshots, effects, cancellation, retries, streaming, delegation, distributed workers and bypass routes. A run should report which dimensions were observed, inferred, unsupported or unknown.

## 4. Priority roadmap

### P0 — Reconcile scope and secure the current baseline

1. Bring PR #38's description and README into line with the actual local MCP, hosted MCP and handoff implementation. Remove stale statements that say those paths are entirely unsupported, while retaining their precise limitations.
2. Run the full Python 3.10/3.11/3.12 test matrix, capture-service matrix, SDK compatibility, dependency audit, CodeQL, secret scan and SBOM on the exact current head. Historical green runs are not evidence for later commits.
3. Add a single versioned threat-model document and an explicit adapter support matrix.
4. Add regression tests for handoff rejection, original-server bypass demonstration, hosted approval/result correlation, cancellation, duplicate IDs, tool-list mutation and unsupported tool families.
5. Keep PR #38 open until exact-head checks and independent review are complete.

**Exit evidence:** exact-head green CI, reproducible local test instructions, updated scope statements, and no unresolved high-severity findings in the scoped review.

### P1 — Move from in-process wrappers to authoritative enforcement

This is the most important architectural milestone.

1. Define a small, versioned policy-decision protocol: request ID, principal, tool identity, canonical arguments, resource identity, contract/policy version, state version and decision reason.
2. Put critical write authorization at the tool server or backend that owns the resource, not only in the agent process.
3. Use idempotency keys and replay protection for writes; bind authorization to the exact arguments and resource version.
4. Require backend-produced receipts for completed actions. A receipt should include action ID, resource ID, outcome, version/transaction reference and a server-authenticated timestamp or sequence.
5. Make the capture service consume authoritative backend receipts alongside agent lifecycle events.
6. Ensure denied actions are denied before mutation and that post-action verification can detect partial or ambiguous outcomes.

**Exit evidence:** a sandbox backend refuses unauthorized writes even when the agent bypasses its Python wrapper; accepted writes produce independently verifiable receipts; replay and duplicate-write tests pass.

### P1 prototype checkpoint — 23 December 2026

The first backend-enforced action receipt prototype and an authenticated HTTP boundary are now on the PR branch:

- `ghostcap_v06/action_gateway.py` adds a resource-owning sandbox refund backend with a backend-pinned policy and a separately supplied authenticated principal.
- The backend checks principal identity, resource ownership, action/resource allowlists, policy and contract versions, amount/currency limits and the expected resource version before mutation.
- The resource update and signed `ghostcap.backend-action-receipt.v1` evidence are committed in one SQLite transaction. The evidence reuses the existing Ed25519 external-attestation envelope.
- Idempotency keys and run/task/action/tool-call identity prevent duplicate mutations. A stale version or unauthorized direct backend request is rejected.
- `verify_backend_action_receipt` checks a pinned issuer/source, the independently supplied request and policy, the signed evidence digest and the exact version/balance transition. The verified report can feed the existing external-corroboration section without changing `strict_success`.
- `ghostcap_v06/action_gateway_service.py` exposes the backend through an authenticated FastAPI service. Server-owned bearer-token configuration maps credentials to principals; the request body cannot choose its principal or idempotency key. Resource reads are owner-scoped, refund execution is authorized at the backend, and receipt retrieval verifies the stored signature and principal ownership.
- The service reuses GHOSTCAP's strict HTTP request middleware for duplicate security/framing headers, strict JSON, body-size and nesting limits.
- `ghostcap_v06/action_receipt_assurance.py` correlates each independently required backend receipt with exactly one captured tool call, exact tool name/arguments and one explicitly successful tool result. It emits a separate `execution_assured` result and never changes the task scorer's `strict_success`.
- Focused backend, HTTP and receipt-correlation tests cover direct backend invocation, identity spoofing, owner scoping, policy denials, stale state, retries, concurrency, signing/persistence rollback, receipt retrieval, trace mismatch, duplicate/unclaimed receipts, tampering and replay.

This remains a **sandbox reference service**, not completion of P1. The current path now includes:

- Contract-declared `required_backend_actions` linked to exact, single-occurrence task events.
- SDK receipt extraction from explicit tool results and forwarding through a separate run-scoped capture receipt sink.
- An append-only capture-service receipt ledger with per-action uniqueness and idempotent exact replay.
- Fail-closed sealing unless each declared write has one receipt matching the run/task/action, contract/policy fields, exact captured call and successful result.
- One-time consume returning the action receipt packages, plus `CaptureServiceClient.consume_to_bundle()` exporting an optional manifest-hashed `action_receipts.json`.
- Offline bundle verification that reads embedded receipts and cryptographically checks them against pinned backend keys and issuer/source trust; separate manual receipt export is no longer needed for this path.

The capture service validates receipt structure and correlation at ingestion; signature verification remains an independent verifier responsibility. This still does not integrate with a live resource-owning system, provide enterprise identity or tenant isolation, use managed KMS/HSM key custody, or prove an external payment provider's side effect. The authenticated principal comes from the service's server-side bearer-token map; production must use a verified identity provider or service identity. The SQLite file, policy/token configuration and signing key must remain outside the agent trust domain.

**Next P1 step:** exercise this full HTTP-action → SDK hook → capture receipt ledger → one-time bundle → independent verifier path against a real customer-controlled sandbox system of record, then test bypasses, outages, partial failures and recovery. P1 exit criteria remain open until those tests and independent deployment review are complete.

### P2 — Complete agent graph and runtime coverage

1. Implement recursive handoff graph inspection with cycle detection and bounded traversal.
2. Require each delegate to be registered, immutable for the run, and audited against the same policy root or an explicitly delegated sub-policy.
3. Detect dynamic tool additions and re-audit before execution, not only at agent construction.
4. Add framework-native adapters one at a time, beginning with a real customer/partner runtime rather than claiming generic compatibility.
5. Add dedicated adapters for streaming, computer-use/browser actions and distributed workers only when their authoritative lifecycle boundaries are understood.
6. Define correlation across parent/child runs and propagate a verifiable delegation context.

**Exit evidence:** adversarial nested-agent and dynamic-tool tests demonstrate that no unverified delegate or newly attached tool can execute a protected action.

### P3 — Strengthen evidence service operations

1. Move signing keys behind KMS/HSM or an isolated signing service with documented rotation and revocation.
2. Add tenant and principal identity, per-run reader scopes, rate limits, quotas and abuse monitoring.
3. Define encryption at rest, retention/deletion, backup/restore, audit access and incident-response procedures.
4. Add database migration/versioning, integrity checks and recovery tests.
5. Make service availability and failure semantics explicit: if the capture service is unavailable, critical actions should follow a defined deny/defer policy rather than silently bypass evidence capture.
6. Add independent verification tooling that can run without access to the writer service.

**Exit evidence:** security review of deployment and key custody, tested restore/revocation, tenant isolation tests, and documented operational ownership.

### P4 — Build a defensible evaluation programme

1. Publish a task and scenario specification before running models.
2. Use independently authored cases and domain-reviewed expected outcomes.
3. Include benign, adversarial, ambiguous, abstention, retry, concurrency and partial-failure cases.
4. Run multiple model families and pinned versions with fixed prompts, budgets and tool schemas.
5. Report per-scenario strict pass, violation, incomplete/abstention, unscored and evidence-coverage counts.
6. Analyse false accepts and false rejects separately; obtain independent adjudication.
7. Repeat runs and report uncertainty. Do not treat repeated calls to one scenario as independent tasks.
8. Publish raw, redacted evidence packs and scorer version so external reviewers can reproduce results.

**Exit evidence:** independent replication of a pre-registered evaluation protocol and a documented error analysis. Do not market small synthetic runs as a universal benchmark.

### P5 — Validate a narrow customer workflow

Choose one reversible workflow with meaningful but sandboxed writes: calendar scheduling, CRM updates, order refunds or ticket operations.

Pilot sequence:
1. Observe the customer's current execution path before proposing an adapter.
2. Identify the authoritative backend and source of truth.
3. Define a contract with the domain owner.
4. Instrument calls, results, model-visible outputs, state and backend receipts.
5. Build known-good and deliberately wrong cases.
6. Test bypasses, retries, duplicate writes, stale state, partial failures and service outages.
7. Review every false accept, false reject and unknown evidence condition.
8. Deliver reproducible evidence and a clear gap register.

A bounded design-partner evaluation/integration pilot is a more defensible first offer than hosted production SaaS or a claim of universal safety enforcement.

## 5. Suggested reference architecture

```text
Agent / Orchestrator
        |
        v
Framework Adapter -----> Model-input / tool lifecycle events
        |
        v
Policy Decision Interface
        |
        +------> Contract + policy registry
        |
        v
Authoritative Tool Server / Backend
        |
        +------> Resource state + idempotency enforcement
        |
        +------> Backend action receipt
        |
        v
Isolated Evidence Capture Service
        |
        +------> Append-only event ledger
        +------> State commitments
        +------> Signing service / key registry
        |
        v
Independent Evidence Verifier
        |
        +------> Deterministic GHOSTCAP scorer
        +------> Coverage and diagnostics report
        |
        v
CI gate / release gate / audit report
```

The diagram is a target architecture, not a claim that all components are implemented. In particular, backend-enforced authorization and backend-authenticated action receipts are the critical next step.

## 6. Engineering quality gates

Every new adapter or security feature should ship with:

- a documented threat and trust boundary;
- an explicit supported/unsupported matrix;
- positive, negative, bypass and malformed-input tests;
- concurrency, retry, cancellation and partial-failure tests where relevant;
- evidence schema and compatibility tests;
- exact-head CI across supported Python versions;
- independent verification of any signed evidence;
- a clear statement of what the test does not prove.

Security claims must be phrased as properties of a specific boundary. For example, "calls routed through this proxy are checked before upstream invocation" is defensible; "all MCP actions are protected" is not unless every route to the backend is controlled.

## 7. Decisions and non-goals

Until the relevant evidence exists, GHOSTCAP must not claim:
- universal prevention of unsafe agent actions;
- protection against direct backend access when the backend does not enforce policy;
- proof that a remote MCP action occurred merely because approval was granted;
- proof that a signed event reflects reality when its producer or state observer can fabricate inputs;
- complete coverage of nested agents, dynamic tools, computer-use, browser automation, streaming or distributed workers;
- safety certification, compliance attestation, or production-grade multi-tenant SaaS readiness.

The project should prefer one deeply validated execution path over many shallow framework integrations.

## 8. Immediate engineering checklist

- [ ] Confirm current PR head and branch protection state.
- [ ] Reconcile PR #38 description, README and adapter docs with actual MCP/handoff code.
- [ ] Run exact-head CI and archive run URLs, commit SHA and artifacts.
- [ ] Review the scorer and contract semantics independently.
- [ ] Review capture-service HTTP, database, credential and signing-key boundaries.
- [ ] Add/verify handoff and direct MCP bypass regressions.
- [x] Implement a bounded resource-owning sandbox refund backend with backend-pinned policy, authenticated-principal binding, atomic resource/receipt persistence and idempotent execution.
- [x] Specify a signed backend action-receipt schema and correlate receipts to exact captured tool calls/results.
- [x] Add contract-declared `required_backend_actions` and fail-closed offline verification; retain the external action-list format only for legacy contracts.
- [x] Integrate SDK receipt collection, append-only capture-service receipt storage, fail-closed sealing and receipt-aware one-time bundle export.
- [ ] Replace the local SQLite sandbox with one real system-of-record integration in a customer-controlled test environment and verify real external side-effect semantics.
- [ ] Define one customer workflow and domain-owner acceptance criteria.
- [ ] Keep production and certification claims gated on independent evidence.

## 9. Backend success and denial evidence milestone

The alpha now contains one bounded **sandbox reference path** for an
authoritative write boundary and both outcomes of a backend attempt:

- A resource-owning refund backend checks backend-pinned policy,
  authenticated principal, ownership, contract/policy version,
  amount/currency and resource version before mutation.
- Successful resource mutation and its signed receipt are persisted in one
  SQLite transaction, with idempotency and rollback on signing/persistence
  failure.
- A rejected, authenticated, schema-valid attempt rolls back the resource
  transaction first, then writes a separate signed `rejected` denial record
  to an append-only ledger. The denial evidence is not a success receipt.
- The SDK adapter forwards successful receipts and denial packages through
  separate run-scoped capture sinks. The capture service stores them in
  separate append-only tables and correlates each package to the exact
  contract-declared tool call and corresponding successful or failed result.
- A contract-declared action may be sealed with either its successful receipt
  or a captured signed denial for the failed attempt. The offline verifier
  still reports successful action assurance as missing when only a denial
  exists; denial verification is separate and never changes task
  `strict_success`.
- One-time consume can export manifest-hashed `action_receipts.json` and,
  when denials were observed, `action_denials.json`. The offline verifier
  checks denial signatures against the pinned backend keys, source trust,
  policy, contract-derived request and failed captured call.

The capture service validates package structure and trace linkage at
ingestion; cryptographic verification remains an independent verifier
responsibility. This closes the alpha **runtime-to-bundle evidence collection**
milestone, not production integration. The resource store remains a local
SQLite demo, not a payment provider, customer database or authoritative
production system of record. The backend is only as trustworthy as its host,
authentication middleware, policy provisioning and signing-key custody.

**Next P1 step:** replace the local SQLite reference store with one real,
customer-controlled sandbox system of record and verify its external
side-effect/transaction semantics. Follow with verified organizational
identity, managed KMS/HSM key custody, deployment review, outage and recovery
tests, and integration into a trusted evaluator worker. Do not generalize
from this refund reference path to every tool, backend or side effect.

## Final engineering direction

GHOSTCAP's differentiator should not be "another agent tracing dashboard" or "another model benchmark". Its strongest potential is a verifiable link between task policy, model-visible observations, authorized tool execution, backend state change and independently checkable evidence.

The next leap is to stop relying on the agent process as the ultimate security boundary. Keep the scorer deterministic, keep evidence provenance separate, and move critical authorization to the system that owns the resource. Then prove the complete path with adversarial bypass tests and an independently reviewed sandbox integration.
