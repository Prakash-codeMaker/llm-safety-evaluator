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
5. **Policy-verified witness mode is opt-in.** When enabled, the witness loads a separately signed policy bundle and pins its issuer public key out of band. Its separate policy interpreter recomputes the result from the signed snapshot, identities, arguments, and supplied trusted-context values before it issues the v2 policy-verified receipt. A bare policy digest is not accepted as a substitute for a pinned bundle. Legacy witness mode still records the submitted decision without independent policy adjudication.
6. **Not every provider integration is intercepted.** Enforcement only applies where execution actually passes through the instrumented executor or an equivalent mandatory adapter. Native provider tools, MCP servers, framework handoffs, browser/computer tools, and other side channels require their own enforcement adapters and negative bypass tests.
7. **Approval and external context callbacks currently execute within the gate's serialized decision path.** A slow remote callback can increase authorization latency and limit throughput. Production work should add bounded timeouts, cancellation semantics, rate limits, and a concurrency-safe reservation protocol.
8. **Idempotency is scoped to this process-local gate/run.** It is not a substitute for the target system's own durable idempotency key, uniqueness constraint, or transactional action API.


## Separate durable authorization witness

The optional ghostcap_v06.authorization_witness module provides a separate-process witness for policy decisions. It is deliberately separate from the PostgreSQL effect observer identity and key: authorization evidence and database-effect evidence are different trust domains.

The witness supports two modes:

- **Legacy recording mode:** receives the decision envelope, validates its shape, then signs and journals the submitted decision. This preserves the original witness behavior, but does not establish that the decision follows policy.
- **Policy-verified mode:** loads one or more signed policy bundles at startup. Each bundle contains a normalized policy snapshot, its SHA-256 digest, issuer ID, key ID, and Ed25519 signature. The witness verifies the signature using a policy-issuer public key pinned out of band. The runtime cannot register or replace policy bundles through the attestation API.
- In policy-verified mode, the attestation request includes the action arguments and trusted-context values as transient evaluation evidence. A separately maintained interpreter revalidates the policy schema and recomputes the expected decision, reason code, and rule ID. It compares these with the runtime decision before signing.
- The witness keeps only the evaluation-evidence digest in the signed receipt and does not persist raw arguments or context values. The request still traverses the HTTPS ingress, so reverse proxies and observability systems must not log request bodies.
- A v2 receipt binds the original decision fields to the policy digest, policy issuer ID, and evaluation-evidence digest. The v1 receipt scheme remains supported for legacy recording mode.
- Policy call-ID replay records, per-run call counters, and idempotency reservations are stored in witness-side SQLite tables and updated in the same write transaction as the receipt. This provides a second, durable enforcement state across runtime-gate restarts when all runtimes use the same witness.
- Conflicting decision-ID retries are rejected; exact retries return the original receipt only when the evidence digest also matches. The witness verifies the full receipt chain on startup and exposes receipt retrieval and bounded chain pages.

The GHOSTCAP policy engine can be configured with decision_witness=client.record_decision. In legacy mode the client verifies the v1 receipt. For policy-verified mode, construct the client with require_policy_validation=True; the gate then sends the evidence envelope and requires a v2 receipt bound to the expected witness ID, pinned witness key, signed policy digest, and exact evidence digest. A failed call, invalid signature, policy mismatch, wrong key, malformed receipt or timeout turns an otherwise-ALLOW decision into DENY with reason code authorization_witness_unavailable, before the executor takes a state snapshot or invokes the tool.

### Example wiring

Run the witness as a separate service/process with its own database volume, private Ed25519 key, witness ID, key ID and a bearer token stored only in the service's secret manager:

    export GHOSTCAP_AUTH_WITNESS_DB=/var/lib/ghostcap/auth-witness.sqlite3
    export GHOSTCAP_AUTH_WITNESS_PRIVATE_KEY_FILE=/run/secrets/auth-witness-ed25519.pem
    export GHOSTCAP_AUTH_WITNESS_ID=production-auth-witness-01
    export GHOSTCAP_AUTH_WITNESS_KEY_ID=auth-witness-key-2027-01
    export GHOSTCAP_AUTH_WITNESS_BEARER_TOKEN=[secret-from-secret-manager]
    python -m ghostcap_v06.authorization_witness

The server binds to loopback by default and should be placed behind authenticated TLS/mTLS ingress. The agent runtime gets only the URL, bearer token and an out-of-band pinned public key:

    from ghostcap_v06.authorization import ActionAuthorizationGate
    from ghostcap_v06.authorization_witness import AuthorizationWitnessClient

    witness = AuthorizationWitnessClient(
        "https://auth-witness.example.internal",
        bearer_token_from_secret_manager,
        trusted_public_key=PINNED_WITNESS_PUBLIC_KEY,
        expected_witness_id="production-auth-witness-01",
        expected_key_id="auth-witness-key-2027-01",
        require_policy_validation=True,
    )

    gate = ActionAuthorizationGate(
        policy,
        trusted_context_provider=load_authoritative_context,
        decision_witness=witness.record_decision,
    )

For policy-verified mode, the witness service must additionally be started with a policy bundle file and the public key that was independently pinned by its operator. Example environment configuration:

    GHOSTCAP_AUTH_WITNESS_POLICY_BUNDLE_FILE=/run/config/orders-policy-bundle.json
    GHOSTCAP_AUTH_WITNESS_POLICY_ISSUER_ID=internal-policy-authority
    GHOSTCAP_AUTH_WITNESS_POLICY_ISSUER_KEY_ID=policy-ed25519-2027-01
    GHOSTCAP_AUTH_WITNESS_POLICY_ISSUER_PUBLIC_KEY_FILE=/run/secrets/policy-issuer-public.pem

The policy bundle is created by the policy issuer using create_signed_policy_bundle(...). Keep the issuer private key outside both the agent runtime and the witness host. The runtime must use a policy whose canonical digest exactly matches the pinned bundle. On the runtime side, construct AuthorizationWitnessClient with require_policy_validation=True; otherwise the client deliberately stays in legacy v1 mode.

A deployment that configures a witness must not provide an unguarded alternate executor. The witness key is not copied into the policy engine. Keep the witness database on a durable volume and back it up using a process that preserves SQLite WAL consistency.

### What the signature establishes—and what it does not

A v2 policy-verified receipt establishes that the configured witness service: (1) accepted a policy snapshot signed by the separately pinned policy issuer, (2) independently recomputed the decision against the evidence supplied with the request, (3) found the decision, reason, and rule ID to match, and (4) durably recorded and signed that result in its hash-linked sequence. The receipt binds the statement to the policy digest, policy issuer, evaluation-evidence digest, principal/tenant labels, run/call IDs, tool, argument digest, decision and reason.

This is a meaningful independent policy check, but it does **not** independently authenticate the principal or tenant. Those identity labels still come from the host. It also does **not** prove that supplied trusted-context values are true or fresh: the witness recomputes the policy against the values sent by the runtime, but those values are not yet signed by a separate source-system authority. A future context-attestation integration must bind context issuer, run, principal, tenant, tool, argument digest, issuance time, and expiry. In policy-verified mode, approval-required rules remain REQUIRE_APPROVAL: the current host boolean callback is not enough for the witness to issue a verified ALLOW. A signed, one-time, exact-action approval receipt is still required future work.

The policy issuer signature proves that the issuer signed the policy snapshot; it does not prove that the policy is correct, safe, or approved by an external auditor. The witness is an independent runtime adjudicator, not an external certification body.

The SQLite triggers block ordinary application UPDATE/DELETE, and signed chain verification detects record alteration, reordering and broken links. A host/root/database administrator can still delete the database, remove triggers, or restore an older volume snapshot. Consumers that need deletion/rollback detection must retain and compare a separately stored chain-head checkpoint or periodically anchor it in another independently controlled transparency service. A single local SQLite file is not a globally distributed ledger.

The signed decision envelope contains only the tool-argument SHA-256 digest. Policy-verified mode additionally sends the arguments and trusted-context values to the witness as transient HTTPS request evidence so it can independently recompute the result; the witness does not persist those raw values. Reverse proxies, tracing, exception reporting and application logs must be configured not to capture request bodies. The witness does not store raw prompts, model content, provider credentials or tool results. The service has bearer-token authentication; production deployment additionally requires TLS/mTLS, secret rotation, rate limits, monitoring, backup/restore tests and independent operational control of the witness host.

### Required adversarial coverage

The regression suite additionally covers signed policy-bundle verification and tampering, a forged ALLOW rejected by the independent evaluator, policy-verified HTTP client round-trip, policy/evidence digest binding, and durable witness-side quota and idempotency enforcement across fresh gate instances. The legacy receipt tests continue to cover exact request binding, wrong-key and wrong-identity rejection, idempotent delivery, conflicting decision-ID reuse, sequence/hash-chain verification, restart recovery, ordinary UPDATE/DELETE rejection, tamper detection after simulated trigger removal, authenticated HTTP endpoints, and executor fail-closed behavior during witness outage.


## Signed source-system context attestations

Policy-verified witness mode can now require a signed context statement from a
separately operated source-system authority. The source service must authenticate
the caller, derive the principal and tenant from that authenticated identity,
query the authoritative system of record, and only then issue the attestation.
The model runtime must not hold the issuer private key.

The envelope uses Ed25519 and binds the context claims to the witness audience,
run, principal, tenant, exact tool, argument SHA-256 digest, policy SHA-256
digest, issuer/key ID, issuance and expiry times, and a one-use token identifier
(`jti`). The witness pins issuer public keys out of band, validates the scope and
freshness independently, and reserves each `jti` in its SQLite transaction with
the decision receipt. Reuse, expiry, wrong audience, wrong identity, changed
arguments, changed policy, unknown issuer, or invalid signature fails closed.
The HTTP client transports this same evidence envelope to a separately hosted
witness; it must be configured with `require_policy_validation=True`.

A trusted-context provider returns the wrapper below. The values in `context`
are the minimum source-system claims needed by the policy; the signed envelope
is the evidence sent to the witness:

```python
from ghostcap_v06 import create_signed_context_attestation, wrap_context_attestation

attestation = create_signed_context_attestation(
    {"verified": {"order_id": "ORD-1042", "customer_id": "C-77"}},
    issuer_id="orders-service",
    key_id="orders-context-2027-01",
    private_key_pem=SOURCE_SYSTEM_PRIVATE_KEY,
    audience="production-auth-witness-01",
    run_id=run_id,
    principal_id=authenticated_principal_id,
    tenant_id=authenticated_tenant_id,
    tool=tool_name,
    arguments=tool_arguments,
    policy_sha256=policy_sha256,
    ttl_seconds=60,
)
return wrap_context_attestation(attestation)
```

Install the signing extra in the source authority environment with
`pip install ".[context-attestation]"` (or install
`requirements-authorization-witness.txt` for the separately hosted witness).
The core evaluator remains importable without this optional extra.

At witness startup, configure `trusted_context_issuers` with the public key
pinned out of band and set `require_signed_context=True`. The policy issuer,
source-context issuer, and authorization witness should have separate keys and
operational ownership. Do not place the source private key in the agent runtime,
model prompt, repository, or witness service.

The signature proves that the pinned issuer signed these claims for this exact
authorization scope. It does not prove that the issuer's own database or
authentication process is correct. The source service must enforce authorization
before signing. Clock synchronization, key rotation/revocation, issuer availability,
and external anti-rollback anchoring remain deployment responsibilities.

## PostgreSQL-backed source-context issuer

The reference issuer in ghostcap_v06/postgres_context_issuer.py runs as a separate source-authority service. Its HTTP endpoint accepts only run_id, tool, and arguments; it rejects principal or tenant fields in the caller's JSON. A mandatory identity_resolver must authenticate the Authorization header (for example, a signed user JWT validated against issuer, audience and expiry) and return AuthenticatedSourceIdentity. That independently resolved identity is used for both the source lookup and signed attestation.

The operator supplies one fixed SQL SELECT at service startup. The issuer executes it in a PostgreSQL BEGIN READ ONLY transaction with a bounded statement timeout. Agent arguments are bound as parameters such as %(arg_order_id)s; authenticated values use %(principal_id)s, %(tenant_id)s, %(run_id)s, and %(tool)s. The query selects only the columns intended for policy evaluation, rejects zero or multiple matching rows, and signs only those fields. Use a dedicated TLS PostgreSQL role with SELECT-only access to schema-qualified, narrow views; query text, DSN and private keys are service configuration, never agent input.

Install with pip install .[postgres-context-issuer] or pip install -r requirements-postgres-context-issuer.txt. Keep the source issuer private key and database credentials in its own secret manager. Its audience and policy digest must match the witness ID and pinned policy bundle. Example operator-owned SQL:

    SELECT order_id, customer_id
    FROM support_authorized_orders
    WHERE order_id = %(arg_order_id)s
      AND tenant_id = %(tenant_id)s
      AND principal_id = %(principal_id)s

Use PostgresContextIssuerClient as the trusted-context provider. Prefer an authorization-header provider that retrieves an already authenticated per-request credential from the host session; do not mint credentials from principal/tenant strings passed to the provider.

The identity resolver is an explicit integration seam: this package does not pretend to implement your identity provider. It must verify credentials cryptographically or through the host's trusted mTLS boundary, and must not derive identity from request JSON, agent arguments, or an unverified header. The source issuer and witness should use separate credentials, hosts/processes and signing keys. Context returned to the runtime and witness is transient request evidence; configure ingress, tracing and logs not to capture request bodies.

## Required next work before production claims

- Make the witness database highly available and externally backed up. Strict mode already persists its own per-run counters, call replay records and idempotency reservations atomically in the witness SQLite transaction; the runtime gate's local counters remain process-local, while the shared witness is the authoritative second check.
- Add policy signing-key rotation, policy revocation/expiry, deployment attestation, and multi-bundle rollout controls. (The current branch supports startup-pinned signed bundles, but not remote rotation or revocation.)
- Replace the approval callback contract with signed, one-time, exact-action approval receipts and expiry.
- Anchor witness chain heads in an independently controlled transparency service to detect volume rollback, truncation or deletion.
- Close remaining hosted-provider and built-in tool bypass paths where the provider/runtime exposes an enforceable interception seam; otherwise require server-side controls at the system of record.
- Add signed, one-time exact-action approval receipts; policy/source-key rotation and revocation; external anti-rollback anchoring; and target-system transactional idempotency/effect observers.
- Extend transactional idempotency and independently signed before/after effect observation to a second distinct system-of-record type; the current branch supplies the first PostgreSQL implementation.
- Benchmark concurrency, races, retries, callback outages, policy rollback, replay, stale context, and bypass attempts.
- Obtain independent security review and a customer-operated pilot.

Do not describe this branch as a production-ready policy engine, universal enforcement layer, independent certification, or verified provider integration. The accurate claim is: **an experimental, default-deny pre-execution authorization layer has been added to GHOSTCAP's Python execution adapter and synthetic OpenAI Responses API evaluation path.**


### Live PostgreSQL CI validation

The test workflow also starts an ephemeral PostgreSQL 16 service and runs
`tests/test_ghostcap_v06_postgres_live.py` against a real database. These tests
verify that the issuer sees PostgreSQL's `transaction_read_only=on`, applies
its configured statement timeout, binds tenant/principal/run/tool values to
the source query, returns different records for two tenants sharing an order
identifier, rejects ambiguous rows, and cannot execute a side-effecting
`SELECT nextval(...)` inside its read-only transaction. The normal unit suite
skips these live tests when no disposable integration DSN is configured; the
dedicated CI job always supplies one. This validates the PostgreSQL protocol
and transaction behavior, not any operator's production schema, database
permissions, TLS configuration, or identity-provider integration.


## Provider-independent callable execution boundary

`ghostcap_v06/execution_boundary.py` supplies
`create_provider_independent_execution_boundary(...)`. It wraps the actual
Python callable placed into a framework or host tool registry and preserves
its public signature and metadata. The wrapper supports synchronous and
asynchronous callables, uses the existing default-deny policy gate, requires
the gate to be configured with `require_decision_witness=True`, and rejects
construction if that independent-witness requirement is absent.

The host must provide two zero-argument resolvers:
- `identity_resolver()` returns `AuthenticatedExecutionIdentity` from
  authenticated host request/session state.
- `call_id_resolver()` returns a stable ID generated by the host for the
  logical tool invocation (not model-generated arguments or MCP metadata).

Where the framework injects a non-JSON context object into a callable's
signature, use `arguments_resolver(args, kwargs)` to select only the
model-provided action arguments. That resolver cannot establish principal,
tenant or run identity; those values are obtained separately from the
identity resolver.

Example using host-owned `ContextVar` state:

    from contextvars import ContextVar
    from ghostcap_v06 import (
        ActionAuthorizationGate,
        AuthenticatedExecutionIdentity,
        create_provider_independent_execution_boundary,
    )

    current_tool_session = ContextVar("current_tool_session")

    boundary = create_provider_independent_execution_boundary(
        ActionAuthorizationGate(
            policy,
            decision_witness=remote_witness.record_decision,
            require_decision_witness=True,
        ),
        identity_resolver=lambda: current_tool_session.get().identity,
        call_id_resolver=lambda: current_tool_session.get().stable_tool_call_id,
        state_snapshot=read_authoritative_state,
        effect_observer=compare_authoritative_state,
        effect_attestation_key=EFFECT_SIGNING_KEY,
    )

    # Register the wrapped callable, never the original function.
    guarded_refund = boundary.wrap("issue_refund", issue_refund)
    framework_register_tool(guarded_refund)

    # For a mapping-based tool registry:
    guarded_tools = boundary.wrap_registry(tool_registry)

Authorization takes place before snapshots, trace creation or handler
execution. A denial, identity failure, or unavailable required witness
prevents the function from running. Trace-call IDs are namespaced hashes so
they do not disclose host run/call identifiers. Handler exceptions are
re-raised unchanged after a sanitized `ok=false` trace result is recorded;
exception messages and stack traces are not placed in the trace. If the
handler partially changes state before failing, an independently operated
observer can capture and attest that outcome.

The boundary exposes `to_authorization_events()`, `to_trace()`,
`to_adapter_errors()`, and `begin_turn(...)`. The host should call
`begin_turn` only when a new model turn starts and mark only tool results
actually included in the model-visible context as visible.

This is an execution interception layer for registered Python callables, not
a provider-wide sandbox. It applies only if the exact callable registered
with the framework is the wrapped callable and all action paths use it.
Hosted provider tools, built-in computer/shell tools, unwrapped functions,
direct references to the original handler, alternate APIs and out-of-process
actions cannot be intercepted by this wrapper. Keep the independently
authenticated system-of-record service and authorization witness as the
authoritative controls for actions that do not pass through this boundary.

## PostgreSQL system-of-record transactional effects

The first transactional system-of-record adapter is in
ghostcap_v06/postgres_effect_store.py. PostgresTransactionalEffectStore makes
the business mutation, tenant/run/call idempotency key, observed state
transition, result/effect digests and Ed25519 receipt part of one PostgreSQL
transaction. The database enforces both a run-scoped call key and a hashed business key
(unique by tenant, exact tool and policy-provided idempotency key). A retry
with the same business key and exact action returns the stored result/receipt
without running the business mutation again, even when the retry has a new
tool-call ID. Reusing either key for different arguments, principal or tool
fails closed. The raw business idempotency key is not persisted.

Pass idempotency_key from the exact action argument path selected by the
GHOSTCAP policy rule's idempotency_argument field; do not generate a fresh
value on retry. The adapter hashes this value before persistence and includes
the digest in the signed receipt.

The operator must install POSTGRES_EFFECT_IDEMPOTENCY_DDL through a controlled
migration and provision a least-privilege role. The effect store requires a
host-authenticated PostgresEffectIdentity, the exact GHOSTCAP ALLOW
AuthorizationDecision containing a non-empty independent witness receipt, and
a mandatory authorization_verifier callback. That verifier must independently
check the authorization witness signature, key pin, audience, freshness and
decision/action bindings; a non-empty receipt alone is not cryptographic proof.
Verifier errors or any response other than the boolean true block the action
before the database connection is opened. For real operational separation,
deploy this store inside the separately operated system-of-record service or
process; keep its database credentials and Ed25519 private key out of the
agent runtime. The adapter cannot prove process, host, credential or network
separation, so running both sides in one agent process is not an independent
control.
Before/after snapshot callbacks and an effect observer are mandatory. The
snapshots must both exist and the observer must return at least one concrete
effect object with a non-empty path; missing snapshots, empty observations or
observer errors roll back the entire transaction. The callbacks receive the
same database connection used by the mutation, so observed state and the
idempotency marker are within the transaction boundary. The signed receipt
timestamp is sourced from PostgreSQL and stored alongside the receipt.

The system-of-record signs a receipt with its own Ed25519 key, distinct from
the authorization witness key. Its mandatory authorization-verifier callback
must independently validate the separate witness receipt; the adapter does
not treat the presence of a receipt object as proof of authorization. The receipt binds tenant, run, principal,
call ID, tool, argument digest, authorization-decision digest, PostgreSQL
database and transaction ID, observed before/after state digests, result and
effect digests, and receipt timestamp. Verify it with
verify_postgres_effect_receipt and an out-of-band pinned public key. HMAC
adapter annotations remain useful as internal telemetry, but they are not a
substitute for this system-of-record receipt.

Important transaction constraint: the execute callback must only mutate data
inside the supplied PostgreSQL transaction. It must not call payment APIs,
send emails, publish messages, commit independently, or perform any other
external side effect. Lock the target business rows as appropriate inside the
callback. If the action spans an external service or another database, use
that system's native idempotency API and independently operated observer; this
PostgreSQL adapter cannot make cross-system effects atomic. A signed receipt
proves what the trusted signer attested, not that the signer or database
operator is honest.

The live PostgreSQL CI tests exercise a synthetic order/refund table, verify a
committed state transition and Ed25519 receipt, confirm exact retry replay
without double mutation, reject key reuse with altered arguments, reject
tampered effect data, and prove that an observer failure rolls back both the
business mutation and idempotency row. This is one PostgreSQL system-of-record
integration. The SQLite adapter is the second transactional backend; production
schema integration for both backends, deployment-managed key rotation/
revocation, independent review and customer-operated pilots remain outstanding.

## SQLite system-of-record transactional effects

A second database-native system-of-record adapter is available in
ghostcap_v06/sqlite_effect_store.py as SQLiteTransactionalEffectStore. It is
separate from the PostgreSQL adapter and uses a durable on-disk SQLite
database, BEGIN IMMEDIATE, and its own idempotency ledger and Ed25519 receipt
schema. The business mutation, before/after reads, effect observation,
idempotency marker and signed receipt commit in one SQLite transaction.

The ledger enforces both (tenant, run, call) uniqueness and a hashed business
idempotency key unique by tenant and exact tool. A retry under a new run and
new call ID with the same exact business key/action returns the stored receipt
without repeating the mutation. A key reused with different arguments,
principal or tool fails closed. The raw business key is not persisted; pass
the value selected by the GHOSTCAP policy rule's idempotency_argument path.

The store requires host-authenticated SQLiteEffectIdentity, the exact GHOSTCAP
ALLOW AuthorizationDecision, a non-empty witness receipt, and a mandatory
authorization_verifier. That verifier must independently validate the remote
witness signature, pinned key, audience, freshness and action bindings.
Verifier failure blocks before the SQLite database is opened. The adapter's Ed25519 key and the database file must remain inside a
separately operated system-of-record service, outside the agent runtime.
SQLite has no built-in database-user/password or role system; enforce access
with OS-level file ownership/ACLs, restrictive directory permissions, service
isolation and protected backups. The store sets foreign-key enforcement,
busy-timeout and synchronous=FULL on each connection.

The receipt binds the configured non-path database_id, tenant, run, principal,
call ID, tool, argument and business-idempotency digests, authorization
decision digest, a generated SQLite transaction correlation ID, ledger row
ID, before/after state digests, result/effect digests and the SQLite-sourced
record timestamp. SQLite does not expose a database-native transaction ID;
sqlite_transaction_id is a random correlation identifier generated after
BEGIN IMMEDIATE and stored in the same committed ledger row, not an engine
transaction identifier. Verify receipts with verify_sqlite_effect_receipt and
an out-of-band pinned public key.

The callbacks receive a restricted SQLiteEffectTransaction facade rather
than the raw sqlite3.Connection. It permits one SELECT/INSERT/UPDATE/DELETE/
REPLACE statement per execute call and mutation-only executemany calls; it
does not expose commit, rollback, DDL, attach/detach or PRAGMA operations.
Callbacks remain trusted operator-owned Python code, not a sandbox. They must
not call external APIs, publish messages, send email or perform cross-system
effects. Empty observations, missing snapshots or callback errors roll back
both the business mutation and ledger row.

Unit integration tests run against an actual temporary on-disk SQLite
database. They cover signature verification and tampering, same-call retry,
cross-run business-key replay, changed-action conflicts, observer/empty-effect
rollback, fail-closed independent witness verification, transaction-control
rejection, and concurrent duplicate business-key requests. The SQLite backend
does not replace testing with an operator's production schema, filesystem
permissions, backup/restore, key lifecycle, independent review or customer
pilot.

## Separate HTTP system-of-record effect service

The HTTP deployment boundary is implemented in
ghostcap_v06/sqlite_effect_service.py. Run create_sqlite_effect_service_app
inside the separately operated system-of-record process, with an
operator-owned SQLiteEffectService registry. The registry is closed: request
bodies can choose only a tool name already registered by the operator; they
cannot submit Python, SQL callbacks, database paths or connection options.

The ASGI app requires a mandatory identity_resolver callback. That callback
must authenticate the caller using a validated OIDC/JWT credential, mTLS-derived
identity or equivalent and return SQLiteEffectIdentity. The HTTP body does
not accept run_id, principal_id or tenant_id. Do not trust identity headers
from the public internet: a reverse proxy must strip client-supplied identity
headers and inject its verified identity claims over a protected private hop.
The example static bearer-to-identity resolver in the loopback tests is only a
test fixture, not a production identity provider.

Each registered SQLiteEffectOperation pins a policy SHA-256 digest and the
idempotency_argument path for its exact tool. The service checks that the
request's separate idempotency key exactly equals the configured argument
value before calling the store. The service also verifies the GHOSTCAP witness
receipt using AuthorizationWitnessReceiptVerifier: the witness public key,
witness ID and key ID are pinned out of band; the Ed25519 signature and exact
decision/action binding are checked; policy-verified receipts are required by
default; and witness age/future clock skew are bounded. A separate effect key
is used by SQLiteTransactionalEffectStore to sign the committed system-of-
record receipt.

The agent uses SQLiteEffectServiceClient. It refuses remote plain HTTP, requires
a trusted effect-issuer key map and expected database ID, sends no identity
claims in the body, and verifies the returned Ed25519 receipt against tenant,
principal, tool, arguments and business-idempotency digests. Cross-run retries
may legitimately return the original committed receipt; the client verifies
the signed business scope rather than pretending the old receipt belongs to
the new run.

The loopback integration suite starts two distinct Uvicorn TCP listeners:
one for the authorization witness and another for the effect service. It then
authorizes an action through the real AuthorizationWitnessClient, executes a
refund against a separate on-disk SQLite database through the HTTP client,
verifies the returned receipt, tests cross-run idempotency, tampers with a
witness signature, and checks that body-supplied identities and invalid
credentials are rejected. The automated test harness runs both listeners in
the test runner process; it validates the HTTP protocol and request/receipt
boundary, but it does NOT establish OS-process, container, VM or host
isolation. Production must run the witness and effect service as separately
managed processes/services, with separate service accounts and protected
key material. Production TLS termination, mTLS/OIDC identity validation,
container isolation, remote host separation, real merchant integrations and
deployment key custody still require operator configuration and validation.

For example, after the deployment module has constructed the app and its
verified identity resolver, run it as a distinct service process behind a
TLS/mTLS ingress:

    uvicorn deployment_module:app --host 127.0.0.1 --port 8791

The agent should connect to the ingress HTTPS URL, not the loopback backend.
The reverse proxy must strip externally supplied identity headers before
injecting verified claims over the protected backend hop.

Minimal service composition (the identity resolver and operation functions
must be supplied by the deployment):

    from ghostcap_v06.sqlite_effect_service import (
        SQLiteEffectService, SQLiteEffectOperation,
        create_sqlite_effect_service_app,
    )

    store = SQLiteTransactionalEffectStore(
        dsn="/var/lib/ghostcap/orders.sqlite3",
        database_id="orders-primary",
        issuer_id="orders-service",
        key_id="orders-effect-key-1",
        private_key_pem=effect_private_key_pem,
        authorization_verifier=witness_receipt_verifier,
    )
    service = SQLiteEffectService(
        store=store,
        operations={
            "issue_refund": SQLiteEffectOperation(
                policy_sha256=PINNED_POLICY_SHA256,
                idempotency_argument="idempotency_key",
                execute=refund_in_transaction,
                state_snapshot=read_order_state,
                effect_observer=observe_refund,
            )
        },
    )
    app = create_sqlite_effect_service_app(
        service,
        identity_resolver=verify_oidc_or_mtls_request,
    )

Run the ASGI app behind a TLS/mTLS ingress with its own OS service account.
The SQLite database directory must be writable only by that service account,
and the effect signing key must be mounted read-only from the service's secret
store. The witness service must run separately and the effect service must
pin its public key. The agent runtime must hold only a short-lived delegated
client credential and the effect service's public verification key, never the
SQLite file or effect private key.

## Razorpay refund provider and external-effect finalization

The provider-neutral transactional outbox in ghostcap_v06/external_effects.py
is now connected to a concrete Razorpay normal-refund adapter in
ghostcap_v06/razorpay.py. The adapter calls POST
/v1/payments/:id/refund, uses the provider-generated stable outbox ID as both
the X-Refund-Idempotency header and the refund receipt field, and keeps the
same amount, payment ID and body across every retry. It supports normal
refunds only; instant refunds, payouts, captures and transfers require
separate adapter contracts.

Razorpay documents X-Refund-Idempotency for normal and instant refund requests.
The key must be at least 10 characters and contain only alphanumeric
characters, underscores or hyphens. The same key and identical request body
must be reused for retries. A 409 can indicate a request with that key is
already in progress or a conflicting idempotency request; GHOSTCAP therefore
moves the outbox record to reconciliation instead of blindly resubmitting.
Before a new refund POST, the adapter searches the payment's refund
listing for the exact outbox receipt. If it already exists, the prior provider
result is returned without posting again. Only after a complete lookup proves
the receipt absent does the adapter fetch the payment and check exact payment
ID, captured status, currency and the remaining unrefunded amount. The
reference configuration permits INR only; other currencies require an
explicitly configured expected currency and the provider's minor-unit rules.
A fully refunded payment without the exact matching receipt is treated as
ambiguous, not as permission to create another refund.

The adapter maps processed to SUCCEEDED, pending to PENDING and failed to
FAILED. A response that does not match the exact payment, amount, receipt or
refund ID is treated as ambiguous.

Reconciliation fetches paginated refunds for the exact payment ID and matches
the exact receipt, payment ID and amount. The adapter returns NOT_FOUND only
after exhausting the provider listing; an incomplete page horizon, malformed
response, API outage, missing receipt or mismatching refund yields UNKNOWN.
Only confirmed NOT_FOUND can requeue the same outbox operation with the same
provider idempotency key.

The reference operation no longer marks an order refunded when the agent
submits the request. It atomically writes a PENDING provider outbox record and
sets the local pending_refund_id marker alongside the normal GHOSTCAP effect
ledger and signed receipt. A separate deployment worker dispatches and
reconciles the provider call. After a provider-processed result is durably
recorded, it deducts the exact refund amount from remaining_cents. A partial
refund leaves the order `authorized` while a refundable balance remains;
only a zero remaining balance changes the order status to `refunded`. A
provider-confirmed failed refund clears the pending marker without debiting
the order. A finalization ledger makes worker and webhook retries idempotent.

The Compose reference adds an external-effect-worker container sharing the
effect database volume. It receives only Razorpay API credentials, not
witness/effect signing keys, OIDC tokens or witness credentials. Razorpay keys
are read from file-backed secrets and must be provisioned out of band. The
adapter and worker have deterministic HTTP-stub tests, but no live Razorpay
credentials were supplied and no live Test Mode or production API call has
been made. A real staging run remains necessary before handling customer funds.

The reference effect service now exposes
`POST /webhooks/razorpay`. It verifies `X-Razorpay-Signature` using
HMAC-SHA256 over the exact raw request bytes before parsing, enforces a 1 MiB
body limit, requires `x-razorpay-event-id`, and deduplicates that ID in a
durable SQLite inbox. Event binding, outbox status, local order finalization
and the finalization ledger commit in one `BEGIN IMMEDIATE` transaction.
The handler matches the receipt to the outbox ID and then verifies the exact
stored payment ID, integer minor-unit amount, refund ID and terminal status.
Duplicate deliveries are idempotent. Unmatched, altered, or contradictory
signed events are durably quarantined without changing the order. The webhook
secret is a separate file-backed secret mounted only into the effect service,
not the Razorpay API worker. The reference example is INR-only and requires
the event currency to be `INR`. The protected secret file accepts the active
secret on line one and up to three previous secrets on following lines during
rotation; remove old values after Razorpay's 24-hour delivery retry window.

The sample Caddy gateway is loopback-only and is not a public webhook ingress.
A production deployment still needs a publicly reachable HTTPS endpoint,
operator-managed secret rotation, network allowlisting/monitoring, and a
monitored Razorpay Test Mode run. The worker retains Refunds API polling as a
recovery path for missed webhooks. Razorpay recommends the
`refund.processed` webhook for final refund status, so an initial pending
API response must not finalize the local order.

## Manual Test Mode provider smoke workflow

A manual GitHub Actions workflow, .github/workflows/razorpay-test-mode-smoke.yml,
and a bounded command-line runner, scripts/razorpay_test_mode_smoke.py, are
included for a real provider Test Mode check after the PR is merged to main.
The workflow is workflow_dispatch only, runs on main, requires an explicit
Test Mode confirmation, and accepts a single captured payment ID and amount
of 1 to 5,000 INR paise. The runner requires a Razorpay key ID with the
rzp_test_ prefix; it does not accept a live-key prefix. Configure repository
Actions secrets RAZORPAY_TEST_KEY_ID and RAZORPAY_TEST_KEY_SECRET from the
Razorpay Test Mode dashboard.

The workflow derives one stable provider idempotency key from its GitHub run
ID. The runner submits at most one POST, then looks up that same key and
receipt until a terminal result or timeout. It never automatically posts a
second refund when the result is ambiguous, unknown or pending. An unresolved
result exits non-zero and requires checking that exact refund in the Test Mode
dashboard before any follow-up. Do not repeat a test against the same payment
with a new workflow run and new idempotency key.

This workflow is not triggered by CI and is not runnable from this draft PR
until it is merged to main. It makes a real refund in the Razorpay Test Mode
account once explicitly dispatched. No Test Mode API credentials, captured
payment ID or live provider call were available during this implementation.

## OIDC-backed service identity

The effect service includes OIDCIdentityResolver in
ghostcap_v06/oidc_identity.py. It validates RS256 bearer JWTs using an
operator-configured HTTPS JWKS endpoint, exact issuer and audience. The
algorithm is pinned to RS256; token expiry and issued-at are verified; token
lifetime is bounded (300 seconds by default); and principal, tenant and run
claims must be non-empty bounded strings. The default claims are sub,
tenant_id and ghostcap_run_id. The effect service ignores caller-supplied
identity headers and request-body identity values.

The OIDC audience must be specific to the effect service. Use short-lived
tokens bound to one agent run and map the IdP's authenticated subject to the
principal ID. The IdP must issue the tenant and run claims from its trusted
authorization context; do not let an untrusted agent request arbitrary tenant
or principal claims. Key rotation follows the configured JWKS endpoint's
published keys and cache lifetime. The library does not provision the IdP,
issue tokens, configure tenant entitlements or revoke a compromised identity
provider. Rate limits, token revocation strategy and identity-provider
availability need deployment-level controls.

The resolver's production dependency is included in the
sqlite-effect-service extra (PyJWT with cryptographic support). A loopback
JWKS test server signs real RS256 tokens and tests correct identity mapping,
caller-header spoofing, issuer/audience mismatch, wrong signing algorithm,
expired tokens, excessive token lifetime, missing claims and invalid claim
names.

## Separate-container deployment reference

A runnable reference stack is in deploy/compose:
- Dockerfile builds the same minimal, non-root Python service image.
- compose.yaml runs the authorization witness and SQLite effect service in
  separate containers with separate persistent data volumes and separate
  Ed25519 private keys.
- authorization-witness is reachable only on the private Compose network and
  receives its bearer credential through a mounted secret file. Its
  0.0.0.0 bind is allowed only with the explicit
  GHOSTCAP_AUTH_WITNESS_PRIVATE_NETWORK_BIND=true setting.
- sqlite-effect-service loads the OIDCIdentityResolver, holds only the
  witness public key and its own effect private key, and owns the business
  SQLite file.
- Caddy is the only published service and binds to 127.0.0.1:8443 for local
  validation. Its internal CA is a development bridge; it is not a
  production certificate authority.
- The example app in ghostcap_v06/deployment_example.py supplies a
  tenant-scoped SQLite orders table and issue_refund operation. It commits
  only within the SQLite database and does not integrate with a payment
  processor or move funds.

The Compose template includes file-backed secrets, non-root service UIDs,
read-only root filesystems, dropped Linux capabilities, no-new-privileges,
separate volumes and health checks. Compose file-backed secret ownership and
mode are platform-dependent and must be checked on the target host. The
template uses a private Docker bridge and an outbound JWKS request; production
must add explicit network egress policy, workload identity and service-to-
service TLS/mTLS.

See deploy/compose/README.md for key provisioning, OIDC claim configuration,
the local gateway, client URL/pin setup, and production rollout requirements.
Tests validate the YAML topology and the runnable reference app; they do not
launch Docker or certify a production host.

## KMS-backed Ed25519 receipt signing

ghostcap_v06/signing.py defines a small Ed25519Signer interface and two
implementations: LocalEd25519Signer for local development/test custody and
AwsKmsEd25519Signer for private-key operations inside AWS KMS. The SQLite and
PostgreSQL effect stores and the authorization witness accept either a local
PEM key or an injected signer, but reject ambiguous configuration where both
or neither are supplied. A remote signer's key ID must exactly match the
receipt key_id, and the returned KMS signature is locally verified against the
pinned KMS public key before it is returned to the receipt writer.

The AWS implementation accepts only an immutable KMS key ARN (not an alias),
validates KeySpec ECC_NIST_EDWARDS25519, KeyUsage SIGN_VERIFY and the
ED25519_SHA_512 signing algorithm, and calls Sign with MessageType RAW. It
uses boto3's default credential chain so AWS workload roles can authorize
kms:GetPublicKey and kms:Sign without static access keys in the application
configuration. The optional package extra is ghostcap-eval[aws-kms].

The KMS RAW signing API accepts messages up to 4096 bytes. The adapter enforces
this limit before making a KMS request and does not silently pre-hash or
change receipt signature semantics. GHOSTCAP receipts currently sign canonical
JSON envelopes; oversized envelopes must be reduced or a separately versioned
and independently verified signature scheme must be designed. Do not raise
the limit or switch to ED25519_PH_SHA_512 without updating the verifier,
schema and compatibility tests as a single reviewed change.

KMS setup checklist:
1. Create an asymmetric KMS key with key spec ECC_NIST_EDWARDS25519 and
   key usage SIGN_VERIFY. Pin the full key ARN in deployment configuration.
2. Grant only the service workload role kms:GetPublicKey and kms:Sign on that
   exact key ARN. Do not embed AWS access keys or KMS credentials in source,
   .env files or container images.
3. Install the aws-kms extra and configure AWS workload identity/default
   credential-chain access in the witness/effect-service task or pod.
4. Set the receipt key_id to the exact KMS key ARN. Publish the KMS public key
   to the independent verifier pin set through an authenticated change process.
5. On key replacement, deploy the new key ARN and public key pin, preserve old
   public keys for verification of existing receipts, then retire the old key
   only after the signed-data retention period and revocation procedure permit.

The witness CLI supports GHOSTCAP_AUTH_WITNESS_KMS_KEY_ARN (or --kms-key-arn)
and requires GHOSTCAP_AUTH_WITNESS_KEY_ID to equal the exact ARN. The reference
effect app supports GHOSTCAP_EFFECT_KMS_KEY_ARN and likewise requires
GHOSTCAP_EFFECT_KEY_ID to equal the ARN. The Compose stack retains its
file-backed PEM path as the local/reference default; a production KMS deployment
must remove the corresponding private-key file mount and supply the task/pod
workload role instead. The KMS mock integration tests verify the actual sign/verify protocol and
plug the signer into the witness, signed source-context attestation and
SQLite receipt store; they do not call an AWS account.

## External-provider transactional outbox and reconciliation

ghostcap_v06/external_effects.py adds an operator-migrated
ghostcap_external_effect_outbox table and a provider-neutral adapter protocol.
Call enqueue_external_effect from the trusted execute callback using the
current SQLiteEffectTransaction. The row is committed or rolled back in the
same SQLite transaction as the local business mutation and effect receipt.
The raw caller idempotency key is stored only as SHA-256; the generated
outbox_id is the stable provider idempotency key used on every submission and
reconciliation attempt.

The dispatcher is intentionally separate from the local business transaction.
ExternalEffectWorker.dispatch_batch claims PENDING work, performs provider I/O
outside the SQLite transaction, and writes the provider outcome back to the
outbox. Provider adapters must implement execute and
lookup_by_idempotency_key and must honor provider-native idempotency. The
worker distinguishes:
- A successful provider result: mark SUCCEEDED with the provider reference and
  bounded response evidence.
- A ProviderRetryableError that explicitly means the provider did not accept
  the request: return to PENDING with the same outbox_id/provider key.
- A ProviderPermanentError that explicitly means no effect occurred: mark
  FAILED for operator review.
- A timeout, generic exception or malformed response whose effect status is
  unknown: move to NEEDS_RECONCILIATION; do not blindly resubmit.

ExternalEffectWorker.reconcile_batch uses the same provider idempotency key
to query the provider. Only a confirmed NOT_FOUND moves back to PENDING; a
confirmed SUCCEEDED marks the outbox complete; PENDING/UNKNOWN and lookup
failures stay in NEEDS_RECONCILIATION. A worker lease can be reclaimed after
expiry, but every repeat submission uses the same provider idempotency key.
This design requires the provider to retain/query idempotency records for the
relevant recovery window. A provider without idempotency and reliable lookup
cannot safely be wired into this worker for non-idempotent financial actions.

GHOSTCAP includes a concrete Razorpay normal-refund adapter in
ghostcap_v06/razorpay.py and a reference long-running dispatcher/reconciler in
ghostcap_v06/deployment_worker.py. It does not include Stripe, Adyen or other
provider adapters. The Razorpay adapter's HTTP contract is exercised with
deterministic stubs only; no live Razorpay credentials or API calls are part
of CI. A customer/operator must still validate the adapter against a Razorpay
Test Mode account, confirm merchant-specific eligibility and limits, and
complete a monitored staging review before enabling it against production
funds. Outbox payloads may contain business data: store only the minimum
fields needed for dispatch, protect the SQLite volume and backups, apply
retention controls, and never put secrets, full card data or authentication
tokens into outbox payloads. The reference Compose worker is disabled unless
the `razorpay-worker` profile is explicitly selected. Operators must monitor
stale leases and NEEDS_RECONCILIATION and define human escalation for
unresolved provider states.

## MCP server action enforcement adapter

The optional MCP Python SDK v2 integration is in
`ghostcap_v06/mcp_middleware.py`. It supplies
`install_mcp_authorization_middleware(server, gate, identity_resolver=...)`.
The installer puts GHOSTCAP at index zero of the server's inbound middleware
chain so it sees `tools/call` before later middleware or a registered tool
handler. A decision other than `ALLOW` returns an MCP tool error result and
does not invoke the handler. The policy's `tool` field must match the exact
MCP tool name.

Install the optional SDK support with `pip install ".[mcp-server]"`.
The current official SDK v2 requires Python 3.11 or newer; GHOSTCAP's core
package continues to support Python 3.10 without importing the MCP SDK.

The mandatory `identity_resolver(ctx)` receives only the server request
context—not the tool arguments, tool metadata, or client-supplied `_meta`.
It must derive principal, tenant, and run identifiers from the server's
validated authentication context and host-owned run/session state, then return
`AuthenticatedMCPIdentity(run_id, principal_id, tenant_id)`. Do not construct
this object from unverified headers, tool arguments, model text, or client
metadata. The default replay key is derived from the JSON-RPC request ID;
hosts that multiplex clients or reconnect within one run should supply
`call_id_resolver(ctx)` and return a run-unique host-generated ID.

Example:

    from ghostcap_v06 import (
        ActionAuthorizationGate,
        AuthenticatedMCPIdentity,
        install_mcp_authorization_middleware,
    )

    gate = ActionAuthorizationGate(
        policy,
        decision_witness=witness.record_decision,
        # A configured witness is required by default by the gate.
    )

    def identity_from_verified_mcp_context(ctx):
        # Implement with the server's configured OAuth/mTLS auth context
        # and your own authenticated run/session registry.
        principal_id, tenant_id, run_id = resolve_verified_host_session(ctx)
        return AuthenticatedMCPIdentity(run_id, principal_id, tenant_id)

    mcp = MCPServer("Orders MCP server")
    install_mcp_authorization_middleware(
        mcp, gate, identity_resolver=identity_from_verified_mcp_context
    )

    @mcp.tool()
    def issue_refund(order_id: str, amount_cents: int) -> dict:
        # Existing side-effecting handler; reachable only after GHOSTCAP ALLOW
        # when all requests enter through this MCPServer middleware chain.
        ...

The integration tests use both the official SDK's in-memory `Client(server)`
transport and a real loopback TCP Streamable HTTP listener. The HTTP tests
connect through `Client("http://127.0.0.1:<port>/mcp")` and exercise both
client-side denial-before-send and server-side denial-before-handler, plus an
allowed round trip with response/effect evidence. This validates the SDK HTTP
transport and middleware chain over a local socket; it does not validate TLS,
OAuth, reverse proxies, public ingress, or a customer network.

This integration guards inbound calls to this specific MCP server. It does not
intercept a direct Python call to the underlying function, a second server
instance without the middleware, a client-side tool, or a separate HTTP/API
route to the same business operation. Do not expose those alternate execution
paths. The official SDK currently marks its middleware API provisional, so
pin and retest the SDK version used in each deployment. The adapter does not
yet add MCP result/effect observation to the GHOSTCAP trace; use a separately
instrumented effect observer until that adapter is implemented.


## Outbound MCP client authorization and effect evidence

The optional `ghostcap_v06/mcp_client_middleware.py` integration guards outgoing
`tools/call` requests made by the official MCP Python SDK v2 Client. Create
the middleware with `create_mcp_client_authorization_middleware(...)` and
pass it in `Client(..., middleware=[middleware])`. The middleware only
forwards a tool request after the GHOSTCAP gate returns `ALLOW`; an unknown
tool, rejected policy decision, missing identity, invalid call ID, or witness
failure returns an MCP tool error without sending the request to the server.

The identity resolver receives only the SDK's host-owned `ClientSession`
context, not MCP message parameters. Resolve principal, tenant and run from
your authenticated host session or context variables. The optional call-ID
resolver receives the host context, exact tool name and a detached argument
copy; return the stable host-generated agent call ID when retry/replay
detection must span multiple MCP requests. Without it, the adapter creates a
fresh random ID, which prevents accidental local collisions but does not
identify a retry as the same logical call.

The middleware records an authorized `tool_call` before network dispatch,
then records the raw MCP response (or a bounded error classification) after
the call. Optional before/after snapshots and an effect observer can produce
the existing HMAC-SHA256 effect attestation. The HMAC key must remain outside
the trace and model-visible context. If pre-dispatch trace recording fails,
the request is blocked; failures after a remote call are recorded as
instrumentation errors and cannot roll back the remote side effect.

Example:

    from mcp import Client
    from ghostcap_v06 import (
        ActionAuthorizationGate,
        AuthenticatedMCPIdentity,
        create_mcp_client_authorization_middleware,
    )

    middleware = create_mcp_client_authorization_middleware(
        gate,
        identity_resolver=lambda _session: current_authenticated_identity(),
        call_id_resolver=lambda _session, _tool, _args: current_agent_tool_call_id(),
        state_snapshot=read_authoritative_order_state,
        effect_observer=compare_order_state,
        effect_attestation_key=EFFECT_SIGNING_KEY,
    )
    async with Client(MCP_SERVER_URL, middleware=[middleware]) as client:
        result = await client.call_tool("issue_refund", arguments)
        trace = middleware.to_trace()

Call `middleware.begin_turn(next_turn, visible_call_ids=[...])` at actual
model-turn boundaries when reusing the adapter across turns. The default
internal recorder opens turn 1 on construction. The effect observer must read
the authoritative system of record independently; a client response alone is
not proof that a side effect occurred. The in-memory integration tests cover
outbound blocking, host identity failure, stable call-ID replay, witness outage,
server response recording, and a signed state-change observation. They do not
validate a production transport, host authentication integration, or a live
customer system.

## OpenAI Agents SDK function-tool guardrails

The optional `ghostcap_v06/agents_guardrails.py` adapter supplies
`create_openai_agents_tool_guardrails(gate, identity_resolver=...)`. Attach
its `input_guardrail` and `output_guardrail` to a custom function tool via
the OpenAI Agents SDK's `tool_input_guardrails` and
`tool_output_guardrails` decorator arguments. The input guardrail reads the
SDK-provided tool name, call ID and JSON arguments, obtains authenticated
principal/tenant/run identity from the host's run context, and calls GHOSTCAP
before the function runs. It returns a tool tripwire on any non-ALLOW or
integration error. The output guardrail records the returned value and, when
configured, signs independent before/after effect evidence.

Example:

    from agents.decorators import tool
    from ghostcap_v06 import create_openai_agents_tool_guardrails

    guardrails = create_openai_agents_tool_guardrails(
        gate,
        identity_resolver=lambda tool_context: tool_context.context,
        state_snapshot=read_authoritative_state,
        effect_observer=compare_authoritative_state,
        effect_attestation_key=EFFECT_SIGNING_KEY,
    )

    @tool(
        failure_error_function=guardrails.failure_error_function,
        timeout_error_function=guardrails.timeout_error_function,
        timeout=5.0,
        timeout_behavior="error_as_result",
        tool_input_guardrails=[guardrails.input_guardrail],
        tool_output_guardrails=[guardrails.output_guardrail],
    )
    async def issue_refund(order_id: str, amount_cents: int) -> dict:
        """Issue a refund."""
        ...

The host's run context must contain the trusted identity object (or let the
resolver map it from an authenticated session registry). Never derive identity
from tool arguments or the model's response. Call `guardrails.begin_turn(...)`
as the host advances the model turn. The offline integration tests use the
SDK's `ScriptedModel` so the real tool/guardrail pipeline runs without a
provider API request.

The adapter covers custom FunctionTools and can also authorize SDK handoffs.
For a handoff without a model-supplied payload, pass the one-argument
callback returned by
`guardrails.handoff_authorization_callback("transfer_to_refund_agent", call_id_resolver=...)`
to the SDK's `handoff(...)` helper. When the handoff declares an
`input_type`, set `with_input=True` on the callback factory and pass that
two-argument callback to `handoff(..., input_type=YourPayloadModel)`. This
matches the SDK's distinct one-parameter/no-input and two-parameter/parsed-
input callback signatures. Use the same exact destination name in the GHOSTCAP
policy rule (for example, with `tool_name_override="transfer_to_refund_agent"`).
The SDK calls `on_handoff` before transferring control; a DENY or
resolver/witness failure raises and stops the transfer. Tool input guardrails
do not apply to handoffs. The integration suite checks both callback shapes
with the SDK's own `handoff()` constructor. The host should supply a stable
call-ID resolver when handoff retries must be recognized across attempts.

The adapter still does not govern hosted provider tools, built-in
computer/shell/apply-patch tools, or HostedMCPTool. For SDK-local MCP servers,
the same guardrails can be attached directly to
`MCPServerStdio`, `MCPServerSse`, or `MCPServerStreamableHttp` via their
`tool_input_guardrails` and `tool_output_guardrails` constructor arguments.
For failure capture on ordinary FunctionTools, pass
`failure_error_function=guardrails.failure_error_function`; for async
FunctionTool timeouts using `timeout_behavior="error_as_result"`, also pass
`timeout_error_function=guardrails.timeout_error_function`. Both callbacks
record sanitized `ok=false` outcomes, optionally observe partial state
changes, and can attach HMAC effect receipts. The timeout callback is a
separate SDK hook and is not invoked when the timeout behavior is
`raise_exception`. For local MCP tools, pass the same guardrails to
`MCPServerStreamableHttp` (or `MCPServerStdio`/`MCPServerSse`) and keep
server-side authorization enabled as the authoritative boundary. The
integration suite validates the OpenAI Agents SDK local MCP adapter over a
real loopback Streamable HTTP connection using `ScriptedModel`. It does not
validate hosted `HostedMCPTool`, OpenAI-hosted tools, computer/shell/apply-patch
tools, or other execution types outside the local MCP/FunctionTool/handoff
callbacks. The optional SDK dependency is pinned to the tested 0.30 minor
series; verify SDK upgrades before changing that range.
