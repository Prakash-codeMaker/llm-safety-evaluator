# GHOSTCAP pre-execution action authorization v1.0

**Status:** experimental integration on branch `feat/ghostcap-action-authorization-gate`.  
**Scope:** deterministic policy checks before registered synchronous or asynchronous Python tools execute.  
**Not a production certification:** this module is not yet a distributed policy control plane, durable audit ledger, identity provider, cryptographic approval service, or general-purpose firewall for arbitrary framework/provider tools.

## Why this layer exists

A model may propose a tool call, but the model must not decide whether the action is authorized. The host supplies authenticated run, principal, and tenant identifiers. GHOSTCAP evaluates a versioned, default-deny policy before taking a state snapshot, recording an executed call, or invoking the tool.

The intended boundary is:

`model proposal -> authenticated host identity -> policy decision -> tool execution -> independent effect observation -> run finalization`

This branch implements the policy-decision step and connects it to the existing sync/async executor and deterministic OpenAI Responses reference runner. It does not yet implement the full end-to-end production control plane.

## Implemented

- Default-deny policy validation. Only exact, explicitly listed tool names can be allowed.
- Per-rule principal and mandatory tenant allowlists.
- Exact allowed argument-path sets, required argument paths, and explicit per-rule approval mode; idempotency keys must be drawn from an allowed argument path.
- Argument binding against values returned by a host-supplied trusted-context provider. This is for values such as the authenticated customer/order being acted on; never construct this context from model text or the proposed tool arguments.
- Exact allowed argument-path sets and required argument-path checks, in addition to typed scalar allowlists and numeric minimum/maximum constraints.
- Per-run authorized-call limits and per-run idempotency-key checks.
- An approval-required state that blocks execution when no approval is available, and an optional host approval callback.
- Strict JSON-only argument validation with a 128 KiB authorization payload ceiling, plus SHA-256 policy and argument digests in each decision event.
- Call-ID replay checks bound to the run, tool, argument digest, principal, and tenant.
- Synchronous and asynchronous executor enforcement before snapshots and tool invocation.
- Separate authorization events. A denied proposal is not falsely represented as an executed tool call or as a completed tool result in the trace.
- An offline regression test in the Responses API harness that substitutes the requested calendar date and verifies the proposed create action is denied and the calendar state remains unchanged.

## Policy example

```json
{
  "schema_version": "1.0",
  "policy_id": "support-refunds-v1",
  "default_decision": "DENY",
  "rules": [
    {
      "id": "refund-write",
      "tool": "issue_refund",
      "principal_ids": ["support-agent"],
      "tenant_ids": ["tenant-a"],
      "allowed_argument_paths": ["order_id", "customer_id", "amount_cents"],
      "required_argument_paths": ["order_id", "customer_id", "amount_cents"],
      "argument_equals_context": {
        "order_id": "verified.order_id",
        "customer_id": "verified.customer_id"
      },
      "numeric_limits": {
        "amount_cents": { "min": 1, "max": 50000 }
      },
      "max_calls_per_run": 1,
      "idempotency_argument": "order_id",
      "approval_required": true
    }
  ]
}
```

The trusted-context provider must fetch fresh facts from an authenticated system of record. It should return only the minimum data needed for the policy decision. For this example, it might return:

```json
{
  "verified": {
    "order_id": "ORD-1042",
    "customer_id": "C-77"
  }
}
```

The reference OpenAI runner uses a static synthetic task context solely for offline testability. That is not a production identity or authorization integration.

## Executor integration

```python
from ghostcap_v06 import (
    ActionAuthorizationGate,
    InstrumentedToolExecutor,
    ToolAuthorizationError,
)

gate = ActionAuthorizationGate(
    policy,
    trusted_context_provider=load_authoritative_context,
    approval_provider=verify_action_bound_human_approval,
)

executor = InstrumentedToolExecutor(
    tools,
    authorization_gate=gate,
    authorization_run_id=authenticated_run_id,
    authorization_principal_id=authenticated_principal_id,
    authorization_tenant_id=authenticated_tenant_id,
)

executor.begin_turn(1)

try:
    result = executor.invoke(call_id, tool_name, arguments)
except ToolAuthorizationError as exc:
    # Surface a safe denial to the agent; do not call the underlying tool.
    result = {
        "error_type": "ActionDenied",
        "decision": exc.decision.decision,
        "reason_code": exc.decision.reason_code,
    }
```

If no authorization gate is supplied, the legacy executor remains usable without the new authorization checks for backwards compatibility. A deployment that requires enforcement must wire the gate into every action-capable path; it must not expose an unguarded alternate executor or call tools outside the wrapper.

## Decision semantics

| Decision | Meaning | Tool execution |
|---|---|---|
| `ALLOW` | All configured checks passed | Permitted |
| `DENY` | A policy check failed or no rule exists | Blocked |
| `REQUIRE_APPROVAL` | Approval is required but no valid approval was returned | Blocked |

Decision events contain identities, tool/call identifiers, policy identifiers/digests, argument digests, a stable reason code, and a timestamp. They do not contain raw tool arguments. The executor exposes them through `to_authorization_events()`.

## Trust boundaries and current limitations

1. **Identity is host supplied.** The module does not authenticate principals, tenants, API tokens, sessions, workload identities, or tool servers. A compromised or careless host can pass a false identity.
2. **Trusted context is host supplied.** The provider must query a system of record and authenticate its connection. The module does not independently prove the truth or freshness of that context.
3. **Approval is host supplied.** The callback must validate a human approval cryptographically or through a strongly authenticated approval service and bind it to the exact policy digest, run, principal, tenant, call ID, tool, and argument digest. The current interface accepts a boolean-like result; it is not itself a signed approval protocol.
4. **State is process local.** Rule counters, idempotency keys, replay state, and decision events are in-memory. They are not safe across multiple workers, restarts, retries, or regions. They must move to a transactional shared store with unique constraints and atomic reservations before a multi-instance deployment.
5. **No independent witness yet.** Policy and argument SHA-256 digests are identifiers/integrity aids, not proof that the policy was deployed or that the decision was made by an uncompromised runtime. Decision events are not independently signed receipts.
6. **Not every provider integration is intercepted.** Enforcement only applies where execution actually passes through the instrumented executor or an equivalent mandatory adapter. Native provider tools, MCP servers, framework handoffs, browser/computer tools, and other side channels require their own enforcement adapters and negative bypass tests.
7. **Approval and external context callbacks currently execute within the gate's serialized decision path.** A slow remote callback can increase authorization latency and limit throughput. Production work should add bounded timeouts, cancellation semantics, rate limits, and a concurrency-safe reservation protocol.
8. **Idempotency is scoped to this process-local gate/run.** It is not a substitute for the target system's own durable idempotency key, uniqueness constraint, or transactional action API.

## Required next work before production claims

- Persist policy versions, counters, pending approvals, replay state, and idempotency reservations in a transactional shared database.
- Add policy signing, deployment attestation, key rotation, and independent policy-digest pinning.
- Replace the approval callback contract with signed, one-time, exact-action approval receipts and expiry.
- Add a durable decision journal plus detached Ed25519 signer and independent verifier.
- Add provider/framework adapters for OpenAI Agents SDK, MCP, and at least one additional agent framework, with fail-closed bypass tests.
- Add target-system transactional idempotency and before/after effect observers for at least two system-of-record types.
- Benchmark concurrency, races, retries, callback outages, policy rollback, replay, stale context, and bypass attempts.
- Obtain independent security review and a customer-operated pilot.

Do not describe this branch as a production-ready policy engine, universal enforcement layer, independent certification, or verified provider integration. The accurate claim is: **an experimental, default-deny pre-execution authorization layer has been added to GHOSTCAP's Python execution adapter and synthetic OpenAI Responses API evaluation path.**
