# GHOSTCAP — backend-enforced actions and verified action receipts

**Status:** alpha sandbox reference implementation  
**Date:** 23 December 2026  
**Code:** `ghostcap_v06/action_gateway.py`  
**Tests:** `tests/test_ghostcap_action_gateway.py`

## Why this layer exists

GHOSTCAP already has signed external-action attestations and a replay store. Those components authenticate an issuer's statement about an external record. The transparency log separately accepts authenticated verifier receipts. Neither component, by itself, makes a resource-owning service enforce policy before a write.

This prototype demonstrates the missing boundary with a deliberately small refund workflow:

1. The backend loads a policy configured in its own trust domain.
2. It checks the authenticated principal, resource ownership, allowed action/resource, policy version, contract digest, currency, amount limit and expected resource version.
3. It serializes competing writes with a SQLite write transaction.
4. It applies the refund-state mutation and creates a signed action receipt inside that same transaction.
5. It stores the signed receipt before committing the mutation.
6. An independent verifier checks the signature, pinned issuer/source, exact expected request, policy digest and one-step state transition.

The implementation reuses the existing `ghostcap.external-action-attestation.v1` envelope rather than introducing a second signature format. Its evidence object uses the more specific `ghostcap.backend-action-receipt.v1` schema.

## Security boundary

The most important API detail is:

```python
backend.execute_refund(
    request,
    authenticated_principal_id=principal_from_trusted_auth_middleware,
)
```

`authenticated_principal_id` must be derived by the backend from a verified session, service credential, mTLS identity or equivalent authentication mechanism. It must never be copied from an agent-controlled request body. The backend rejects a request whose claimed `principal_id` does not match this independently supplied identity, then applies its own allowlist and resource-owner checks.

The tests deliberately invoke the backend without GHOSTCAP's agent-side pre-execution wrapper. A request using an untrusted identity is still denied by the resource-owning backend. A second regression proves that an agent cannot put an allowed principal in the request while presenting a different authenticated identity.

This repository implementation is a local reference backend, not a network service. The explicit authenticated-identity parameter models the value a real backend authentication middleware would inject. A production deployment must provide that middleware and must not expose the SQLite database file or backend signing key to the agent.

## What is bound into the receipt

The signed evidence records:

- the task run, task, contract action and SDK/tool call identity in the attestation context;
- the principal, resource, action type, amount and currency;
- backend policy ID, version and deterministic policy digest;
- the contract digest expected by that policy;
- resource version and refundable amount before and after the write;
- backend transaction ID;
- hashes of the idempotency key and complete canonical action request.

The signature is produced by the backend issuer key after the policy checks and inside the database transaction. The same transaction updates the resource, inserts the immutable receipt record and commits both. A signing, update or insert failure rolls back the resource mutation.

The backend enforces two duplicate protections:

- A repeated idempotency key with the exact same request returns the original receipt and does not apply the refund twice.
- Reuse of the same run/task/action/tool-call identity with a different idempotency key is rejected. Reuse of an idempotency key with different parameters is also rejected.

A stale resource version is rejected before mutation. This prevents an agent from relying on an earlier observation after another write has already changed the resource.

## Minimal usage

The caller configures `BackendRefundPolicy` outside the agent-controlled request path and provisions the sandbox resource through trusted setup code. The private key belongs to the backend signer:

```python
policy = BackendRefundPolicy(
    policy_id="refund-policy-demo",
    policy_version="v1",
    contract_sha256="<pinned-contract-sha256>",
    allowed_principal_ids=frozenset({"account-17"}),
    allowed_resource_ids=frozenset({"order-17"}),
    allowed_action_ids=frozenset({"refund-order-17"}),
    currency="inr",
    max_refund_minor=5000,
)

backend = SandboxRefundBackend(
    "sandbox.sqlite3",
    policy=policy,
    issuer_id="ghostcap-sandbox-backend",
    key_id="sandbox-backend-key-1",
    private_key_pem=backend_private_key_pem,
)

request = {
    "run_id": "run-refund-001",
    "task_id": "refund-order-17",
    "action_id": "refund-order-17",
    "tool_call_id": "call-refund-001",
    "principal_id": "account-17",
    "resource_id": "order-17",
    "policy_id": policy.policy_id,
    "policy_version": policy.policy_version,
    "contract_sha256": policy.contract_sha256,
    "amount_minor": 2500,
    "currency": "inr",
    "expected_resource_version": 1,
    "idempotency_key": "refund-idempotency-0001",
}
result = backend.execute_refund(
    request,
    # This value must come from backend authentication middleware.
    authenticated_principal_id=authenticated_principal_id,
)

verification = verify_backend_action_receipt(
    result["receipt"],
    expected_request=request,
    expected_policy=policy,
    trusted_issuer_public_keys={
        "ghostcap-sandbox-backend": {
            "sandbox-backend-key-1": backend_public_key_pem,
        },
    },
    trusted_source_systems={
        "ghostcap-sandbox-backend": {"ghostcap-sandbox-refund-backend"},
    },
)
```

The verifier needs an independently supplied expected request, expected policy and pinned trust configuration. Do not take the expected run, task, action, policy or public key solely from the receipt being checked.

A successful result can be passed to the existing `attach_external_corroboration` path. That adds a separate corroboration section and intentionally does not change the task scorer's `strict_success` value. For durable one-time receipt consumption, the existing `ExternalAttestationReplayStore` can reject previously consumed attestation and source-record IDs.

## Regression coverage

`tests/test_ghostcap_action_gateway.py` covers:

- an authorized refund and verification of the signed pre/post state transition;
- direct backend invocation without the agent-side wrapper;
- unauthorized principal and attempted identity spoofing;
- amount, policy/contract and stale-version rejection without mutation;
- exact idempotent retry and conflicting replay rejection;
- reuse of a tool-call identity with a different idempotency key;
- concurrent duplicate requests executing exactly once;
- signature/evidence tampering and independently supplied request/policy mismatch;
- rollback of the resource mutation when signing or receipt persistence fails;
- integration with external corroboration and persisted replay protection;
- immutable action-receipt rows in the sandbox ledger.

Run the focused tests with:

```bash
python -m unittest discover -s tests -p "test_ghostcap_action_gateway.py" -v
```

## Contract-declared protected writes (preferred)

Protected writes should be declared in the task contract itself. This prevents
the verifier operator from accidentally omitting or weakening the action list
when preparing an evidence bundle. Add a `required_backend_actions` array at
the contract root. Each entry has this exact shape:

```json
{
  "required_backend_actions": [
    {
      "id": "refund-action",
      "event_id": "refund-event",
      "action_id": "refund-order-17",
      "principal_id": "account-17",
      "resource_id": "order-17",
      "policy_id": "refund-policy-demo",
      "policy_version": "v1",
      "amount_minor": 2500,
      "currency": "inr",
      "expected_resource_version": 1
    }
  ]
}
```

The `event_id` must reference one `required_events` entry with exact argument
matching, no alternatives and exactly one occurrence. Its tool name and
arguments are the expected SDK call. The event arguments must exactly bind
`resource_id`, `amount_minor`, `currency` and
`expected_resource_version` to the backend action declaration. The contract
also pins the action, principal, resource and backend policy identity. The
backend policy file remains independently provisioned and its contract digest
must match the verified contract.

The bundle verifier derives the run ID and task ID from independently supplied
run context and the verified bundle, derives the contract digest from the
verified contract, and correlates the exact linked tool call in the signed
trace. It derives a stable, domain-separated idempotency key from
run/task/action/tool-call identity. This makes retries of the same declared
action converge on one backend idempotency identity without asking the model
to choose the key.

When a contract declares `required_backend_actions`, the CLI refuses to run
without action-receipt packages, the backend policy, a pinned backend public
key and trusted issuer/source mapping. It also refuses a separately supplied
`--required-actions` override. A missing or invalid receipt therefore cannot
be hidden by omitting the manual obligation file. Older contracts may continue
to use the legacy external `--required-actions` input, but new protected-write
workflows should use the contract-declared form.

## Receipt-to-trace correlation

A valid signature is not enough: a receipt must refer to the exact write tool
call captured in the GHOSTCAP trace. The evaluator-side
`verify_action_receipt_assurance` helper (or the report-copying
`attach_action_receipt_assurance` helper) accepts:

- the ordinary task-contract verification report;
- the trace returned by the capture service after the run is sealed and consumed;
- a list of required actions, each containing the full independently expected
  backend request, expected tool name and exact expected tool arguments;
- the action receipt packages returned by the backend;
- an independently supplied run ID, task ID, backend policy and issuer/source
  trust configuration.

The task verification report is accepted only when it arrives in a
`ghostcap.signed-scorer-report.v1` package and its Ed25519 signature verifies
against a scorer identity and key ID pinned independently by the verifier. The
signed package includes the SHA-256 of the complete strict-JSON report body and
binds that digest to the scorer ID, run ID, task ID, contract digest, trace
digest and issue timestamp. The action-assurance helper also requires the
separately supplied `verification_report` to match the signed body exactly;
verifying an unrelated package and then passing another report is rejected.

The verifier independently supplies the expected scorer identity, run ID, task
ID and contract digest, and recomputes the digest of the exact captured trace.
The signed report must also show a verified capture trace signature whose
signed `run_id` equals the expected run. A report from another scorer, task,
contract, trace or run is rejected, including a report from a different run
that happens to have identical trace content. The capture signature and scorer
signature are distinct trust layers and must use independently pinned keys.

For every required action, the helper requires exactly one captured tool call
with the expected call ID, tool name and canonical JSON arguments; exactly one
captured result with `ok=true`; and exactly one backend receipt whose
signature, action request, policy digest and state transition verify. A receipt
for another call ID, an unconfigured action, or an unexpected extra receipt is
not silently accepted. Missing, duplicate, unclaimed or mismatched evidence
fails the separate action-assurance result.

The helper attaches `action_receipt_assurance` without changing the scorer's
`strict_success` field. Its `execution_assured` value is true only when the
task-contract scorer already passed and every declared write obligation has
one verified receipt correlated to one successful captured call. This keeps
task correctness and backend execution assurance distinct instead of allowing
a payment receipt to turn a failed task into a pass.

Illustrative evaluator call:

```python
augmented = attach_action_receipt_assurance(
    verification_report,
    signed_scorer_report=signed_scorer_report,
    trusted_scorer_public_keys={
        "production-scorer-eu-1": {
            "scorer-signing-key-2026-01": scorer_public_key,
        }
    },
    expected_scorer_id="production-scorer-eu-1",
    captured_trace=captured_evidence["trace"],
    required_actions=[
        {
            "request": expected_backend_request,
            "tool_name": "refund_order",
            "tool_arguments": {
                "resource_id": "order-17",
                "amount_minor": 2500,
                "currency": "inr",
                "expected_resource_version": 1,
            },
        }
    ],
    receipt_packages=[action_receipt],
    expected_run_id=captured_evidence["expected_run_id"],
    expected_task_id="refund-order-17",
    expected_contract_sha256=contract_sha256(captured_evidence["contract"]),
    expected_policy=backend_policy,
    trusted_issuer_public_keys=trusted_backend_keys,
    trusted_source_systems=trusted_backend_sources,
)
```

For new SDK runs, the hook can extract a backend receipt returned by a
protected-write tool and forward it to the capture service over a separate
run-scoped receipt sink. The capture ledger stores the package append-only
alongside the run, and sealing refuses incomplete or ambiguous declared action
sets. The one-time consumer response includes the receipt packages; use
`CaptureServiceClient.consume_to_bundle()` to materialize them as the optional,
manifest-hashed `action_receipts.json` member.

The capture service validates receipt structure and binds its declared
run/task/action/call and policy fields to the contract and captured call/result.
It does **not** cryptographically verify the backend signature at ingestion.
The offline `ghostcap-verify-bundle` action-assurance path verifies each
signature against independently pinned backend keys and issuer/source trust,
then checks exact call arguments and the successful captured result. It never
changes the scorer's `strict_success`.

For older contracts, the legacy external action-list mode remains available,
but it must still be prepared from independently trusted policy and task
context—not from the receipt being checked.

## Offline bundle verifier integration

The preferred contract-driven receipt check uses the optional receipt member
generated by `CaptureServiceClient.consume_to_bundle()`. With
`required_backend_actions` embedded in `contract.json`, supply the
independently pinned backend policy and issuer/source trust. The verifier
derives required actions from the verified contract/trace and reads the
manifest-hashed `action_receipts.json` member automatically:

```bash
ghostcap-verify-bundle \
  --bundle ./captured-run \
  --expected-run-id "run-id-from-independent-run-control" \
  --trusted-public-key "capture-key-1=./capture-public.pem" \
  --signed-scorer-report ./signed-scorer-report.json \
  --expected-scorer-id production-scorer-eu-1 \
  --trusted-scorer-public-key \
    "production-scorer-eu-1=scorer-signing-key-2026-01=./scorer-public.pem" \
  --backend-policy ./backend-policy.json \
  --trusted-action-public-key "sandbox-backend=backend-key-1=./backend-public.pem" \
  --trusted-action-source "sandbox-backend=ghostcap-sandbox-refund-backend" \
  --out ./verification-report.json
```

An explicit `--action-receipts` file is still supported for older offline
bundles assembled without the capture service's receipt-aware consumer. New
contract-declared flows should use the embedded member. The legacy
`--required-actions` input is available for contracts that do not declare
`required_backend_actions`.

When action assurance is configured, the CLI requires a scorer-signed report
for the same bundle, the independently expected scorer ID, and at least one
pinned scorer public key. It verifies that envelope and requires its report
body to match the locally recomputed verification report before it reads the
receipts. It then runs the separate receipt-to-trace check and writes
`action_receipt_assurance` into the report. Its exit code is zero only when
the ordinary task result passed **and** `execution_assured=true`. A task may
therefore retain `strict_success=true` while the CLI returns one because a
required backend receipt is missing or invalid. This is intentional: the
report preserves task correctness and independently reports whether protected
writes were corroborated at the backend boundary.

When `--receipt-out` is also used, the verifier signature binds the complete
report digest, including action assurance. The verifier receipt's
`strict_success` field continues to represent the task-contract result; do
not interpret it as a replacement for `action_receipt_assurance.execution_assured`.

## What this does not prove

This is a scoped engineering prototype, not production write-control infrastructure.

- It does not call Stripe or any live payment provider. The Stripe adapter in this repository remains read-only.
- A local authenticated FastAPI action service is now provided, with server-side bearer-token-to-principal mapping and owner-scoped resource reads. It is not an enterprise identity system and does not yet provide tenant isolation, authorization administration, token lifecycle management or managed key rotation.
- It uses local SQLite for a deterministic sandbox. A production backend must use the system of record and make its database transaction, outbox/receipt persistence and external side-effect semantics explicit.
- A successful signature proves that the holder of the pinned backend key signed the statement. It does not independently prove that the backend, key custody, database host, policy provisioning or deployment was uncompromised.
- The receipt's source timestamp is not a trusted timestamp-authority attestation.
- The SDK hook can collect a receipt explicitly returned by a protected-write tool and forward it to the run-scoped capture receipt endpoint. This is collection, not independent signature validation: the offline verifier still checks the signature and pinned source trust. A tool that omits its receipt, or a receipt sink/capture outage, prevents a declared-action run from sealing cleanly.
- Denied requests do not currently produce signed denial receipts. A separate security-event stream may be appropriate for production audit.
- The database immutability triggers protect against ordinary application updates/deletes, not a host administrator or attacker who can replace the database file or alter the backend process.

## Remaining P1 work

The alpha now has contract-declared obligations, SDK-to-capture receipt collection, fail-closed sealing, receipt-aware one-time bundle export and offline cryptographic receipt verification. P1 exit criteria are still incomplete. The remaining steps are to replace the SQLite sandbox with a real resource-owning system of record, derive identity from the organisation's verified identity provider, protect signing keys with managed KMS/HSM custody, and integrate receipt assurance into a trusted evaluation worker rather than relying on a manually invoked CLI. Then test service bypasses, outages, partial external failures, concurrent writes, transaction/outbox behavior and recovery against that real backend.
