# GHOSTCAP trace context profile and evidence-readiness audit

**Status:** alpha research/integration guidance. This document defines a field-coverage profile; it is not a certification, normative standard, or claim that each field is independently trustworthy.

## Why this profile exists

Tool-use evaluation becomes misleading when a trace contains only a tool name, arguments and a final answer. An auditor may also need to understand who acted, what action was taken, which object or recipient was targeted, what authorization was consulted, which system emitted the evidence, which session it belongs to, and what state changed around the invocation.

A 2026 study of runtime verification for tool-using agents recommends an event profile containing 12 fields: `timestamp`, `actor`, `tool`, `action`, `object`, `recipient`, `source`, `approval_id`, `session_id`, `state_before`, `state_after`, and `trust_domain`. The paper also demonstrates why provenance must be bound to the actual tool-call/result chain: structured-looking context can itself be poisoned when it is accepted from untrusted conversation history. See [Formal Runtime Verification for Tool-Using LLM Agents (2026)](https://arxiv.org/abs/2610.09793).

GHOSTCAP already captures call IDs, tool names, arguments, results, model-visible output IDs, dependencies, preconditions, state assertions, effects and optional signed observer/backend evidence. This change adds optional host-resolved context fields and a coverage auditor. The profile is a research-informed checklist, not a claim that GHOSTCAP is complete or that the paper's findings have been independently replicated here.

## The 12-field profile

**Backwards compatibility:** a default `TraceRecorder()` keeps the legacy trace shape and does not add context fields, so historical trace digests/signatures remain stable. Context recording is enabled by `include_context=True` or by supplying context labels such as `session_id`, `actor`, `source`, or `trust_domain` to the recorder. Supplying per-call `actor` or `evidence_context` also enables context for that call and its paired result. The OpenAI Agents hook enables it automatically when actor/context resolvers or explicit context settings are provided; otherwise it remains legacy-compatible.


| Field | Where GHOSTCAP records it | What must supply it | What it does not prove |
|---|---|---|---|
| `timestamp` | Both call and result events | Host recorder clock; optional injected aware clock for tests | Trusted time, clock integrity, or event ordering outside the captured process |
| `actor` | Call and paired result | Optional `actor_resolver(agent)` callback | Authenticated human identity unless resolver is connected to a trusted identity provider/workload identity |
| `tool` | Call | Actual SDK tool context / dispatch boundary | That every tool path passed through the adapter |
| `action` | Call | Optional domain-specific `evidence_context_resolver` | That the action was authorized or performed |
| `object` | Call | Optional domain-specific resolver bound to the actual lookup/call | That a model-supplied object name is correct |
| `recipient` | Call | Optional domain-specific resolver bound to a trusted source record | That the recipient is entitled or that the source record is genuine |
| `source` | Call and paired result | Recorder/adapter configuration | Source-system truth or an authenticated issuer |
| `approval_id` | Call | Optional domain-specific resolver backed by an approval system | That approval exists, is valid, is current, or covers this exact action and object |
| `session_id` | Call and paired result | Recorder-generated UUID or host run/session ID | Authentication, anti-replay, or globally unique run registration on its own |
| `state_before` | Call | `state_snapshot` callback or direct recorder input | That the snapshot came from an authoritative state store |
| `state_after` | Result | `state_snapshot` callback or direct recorder input | Complete effects outside the observed system/resource boundary |
| `trust_domain` | Call and paired result | Recorder/adapter configuration | Process isolation, host integrity, or enforcement between domains |

All context values are optional to preserve backwards compatibility. GHOSTCAP does not infer `action`, `object`, `recipient` or `approval_id` from free-form model text or arbitrary tool arguments. A caller may choose to leave them absent; the readiness report will show the gap.

## Integration

### Basic recorder

```python
from datetime import datetime, timezone
from ghostcap_v06 import TraceRecorder

recorder = TraceRecorder(
    # Omit session_id to generate a new UUID for this recorder.
    actor="workload:billing-agent",       # host-resolved label, not model text
    source="billing-adapter-v1",
    trust_domain="payments-sandbox",
    clock=lambda: datetime.now(timezone.utc),
)

recorder.begin_turn(1)
recorder.record_tool_call(
    "lookup-17",
    "lookup_invoice",
    {"invoice_id": "INV-17"},
    state_before=read_authoritative_invoice_state("INV-17"),
    evidence_context={
        "action": "read_invoice",
        "object": "invoice:INV-17",
        "recipient": "customer:42",
        # Obtain this from an actual approval system when applicable.
        # Do not synthesize it from the model's request.
        "approval_id": "approval-record-uuid",
    },
)
result = lookup_invoice("INV-17")
recorder.record_tool_result(
    "lookup-17",
    ok=True,
    result=result,
    state_after=read_authoritative_invoice_state("INV-17"),
    effects=[],
)
recorder.begin_turn(2, visible_call_ids=["lookup-17"])
trace = recorder.to_list()
```

The clock must return a timezone-aware datetime. The default records UTC host time. The timestamp is not a trusted timestamping service and does not replace sequence numbers or signed observer records.

### OpenAI Agents SDK hooks

The optional `OpenAIAgentsHooks` adapter accepts two new host callbacks:

```python
from ghostcap_v06 import OpenAIAgentsHooks

hooks = OpenAIAgentsHooks(
    state_snapshot=read_authoritative_sandbox_state,
    result_success=classify_tool_result,
    actor_resolver=lambda agent: identity_provider.subject_for_agent(agent),
    evidence_context_resolver=resolve_action_context,
    session_id=run_registry.current_session_id(),
    source="orders-agent-adapter-v2",
    trust_domain="orders-sandbox",
)
```

`actor_resolver` receives the actual SDK agent object from the tool-start callback. It must return a stable, host-authenticated actor/workload identifier. It must not fall back to `agent.name`, the model's self-description, a tool argument, or a message field. If configured and the resolver fails or returns an invalid value, the adapter records an instrumentation diagnostic and its evaluation fails closed.

`evidence_context_resolver(agent, tool_name, arguments)` may return a dictionary containing only `action`, `object`, `recipient`, and `approval_id`. Bind each value to a trusted result or authorization record associated with the exact invocation. If the value cannot be resolved safely, return `None` or omit that field. Resolver errors become instrumentation diagnostics. The callback is an integration hook, not a built-in authorization service.

### Capture service

The separate capture ledger now accepts the optional context fields and checks that `actor`, `session_id`, `source`, and `trust_domain` on a paired result match the values on its call event when those were recorded. It validates timestamp shape and optional `state_after` structure. The scorer performs the same call/result context consistency checks.

These checks detect malformed or inconsistent captured metadata. They do not authenticate the origin of a label. The observer signature authenticates the stream received by the observer; it does not prove the producer included every tool path or that a producer-supplied label was honest. Use external identity, approval and resource-owned evidence for claims that require independent trust.

## Readiness auditor

Install the package from this repository, then run:

```bash
ghostcap-audit-trace --trace ./trace.json --out ./trace-readiness.json
```

To return exit code 1 when any tool call lacks one or more profile fields or a paired result:

```bash
ghostcap-audit-trace --trace ./trace.json --require-complete
```

The JSON report contains:
- Presence counts and percentage coverage for each of the 12 fields.
- The call IDs missing each field.
- Call/result pairing gaps, orphan results and simple structural warnings.
- A list of invocations whose full profile is present.
- Explicit guidance on the extra trust binding required for each field.

The auditor reads bounded strict JSON, refuses duplicate object keys and non-standard numeric constants, and writes output atomically. It does not change the core scorer's `strict_success` decision. A fully populated report is not a trust verdict; a missing field is a reason to investigate or scope the claim, not proof of malicious behavior.

## Recommended evidence bindings before using security claims

1. **Actor:** bind to workload identity or an authenticated principal at the runtime boundary. Keep delegation/handoff evidence if one agent acts for another.
2. **Approval:** query the authoritative approval service; bind its response to the same run, tool-call ID, action, object, recipient, amount/scope, and policy version. Revalidate expiry/revocation at execution time.
3. **Object and recipient:** bind to the exact record returned by a trusted lookup. Keep lookup call ID, result ID and visibility-to-model evidence. Never extract them solely from a user/model prompt.
4. **Source:** pin issuer keys and source-system identity separately. Verify source-owned signed receipts when the action is consequential.
5. **Session:** allocate run/session IDs from an independent run registry and prevent reuse across attempts.
6. **Time:** document clock source and semantics. Use a trusted timestamping service or signed source timestamp if external time is part of the claim.
7. **State/effects:** capture from a resource owner, database transaction, event log, or provider receipt. Document unobserved stores and paths; do not treat them as unchanged.
8. **Trust domain:** use operating-system isolation, service identities, network ACLs and key custody to enforce boundaries. A string label alone does not create isolation.

## Current limitations and validation gates

- The profile is additive and optional. Existing traces may have partial coverage.
- The auditor reports presence, not semantic correctness or provenance authenticity.
- The generic SDK adapter still cannot observe arbitrary unwrapped tools, external processes, every hosted tool, or every distributed-worker boundary. Completeness requires a separate boundary inventory.
- The recorder clock is not tamper-resistant. Session IDs and labels are not authenticated by the in-memory recorder.
- Effect completeness depends on the configured state and effect sources.
- The new tests exercise deterministic local behaviour only. They are not a live-model benchmark, penetration test, or external review.
- Before any production assurance claim, run a real runtime integration, bind identity and approval to authoritative services, obtain independent security review, and publish false-accept/false-reject analysis.

## Reviewer questions

1. Can a tool path bypass the SDK callbacks while the run is still marked complete?
2. Can a host resolver return an actor, recipient or approval ID based on untrusted model-controlled data?
3. Does the observed result correspond to the exact record/action later used, and was that result actually visible to the model before the dependent call?
4. Are snapshots sourced from the actual resource owner, including asynchronous side effects and retries?
5. What tampering can occur before the separate observer receives an event?
6. What time and identity guarantees does the deployment really provide, independent of these fields?

Please treat every unresolved item as a testable limitation rather than filling it with an inferred value.
