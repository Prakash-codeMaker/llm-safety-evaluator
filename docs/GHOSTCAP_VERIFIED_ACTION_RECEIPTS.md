# GHOSTCAP — backend-enforced actions and verified action receipts

**Status:** alpha sandbox reference implementation  
**Date:** 23 December 2026  
**Code:** \`ghostcap_v06/action_gateway.py\`  
**Tests:** \`tests/test_ghostcap_action_gateway.py\`

## Why this layer exists

GHOSTCAP already has signed external-action attestations and a replay store. Those components authenticate an issuer's statement about an external record. The transparency log separately accepts authenticated verifier receipts. Neither component, by itself, makes a resource-owning service enforce policy before a write.

This prototype demonstrates the missing boundary with a deliberately small refund workflow:

1. The backend loads a policy configured in its own trust domain.
2. It checks the authenticated principal, resource ownership, allowed action/resource, policy version, contract digest, currency, amount limit and expected resource version.
3. It serializes competing writes with a SQLite write transaction.
4. It applies the refund-state mutation and creates a signed action receipt inside that same transaction.
5. It stores the signed receipt before committing the mutation.
6. An independent verifier checks the signature, pinned issuer/source, exact expected request, policy digest and one-step state transition.

The implementation reuses the existing \`ghostcap.external-action-attestation.v1\` envelope rather than introducing a second signature format. Its evidence object uses the more specific \`ghostcap.backend-action-receipt.v1\` schema.

## Security boundary

The most important API detail is:

\`\`\`python
backend.execute_refund(
    request,
    authenticated_principal_id=principal_from_trusted_auth_middleware,
)
\`\`\`

\`authenticated_principal_id\` must be derived by the backend from a verified session, service credential, mTLS identity or equivalent authentication mechanism. It must never be copied from an agent-controlled request body. The backend rejects a request whose claimed \`principal_id\` does not match this independently supplied identity, then applies its own allowlist and resource-owner checks.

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

The caller configures \`BackendRefundPolicy\` outside the agent-controlled request path and provisions the sandbox resource through trusted setup code. The private key belongs to the backend signer:

\`\`\`python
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
\`\`\`

The verifier needs an independently supplied expected request, expected policy and pinned trust configuration. Do not take the expected run, task, action, policy or public key solely from the receipt being checked.

A successful result can be passed to the existing \`attach_external_corroboration\` path. That adds a separate corroboration section and intentionally does not change the task scorer's \`strict_success\` value. For durable one-time receipt consumption, the existing \`ExternalAttestationReplayStore\` can reject previously consumed attestation and source-record IDs.

## Regression coverage

\`tests/test_ghostcap_action_gateway.py\` covers:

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

\`\`\`bash
python -m unittest discover -s tests -p "test_ghostcap_action_gateway.py" -v
\`\`\`

## What this does not prove

This is a scoped engineering prototype, not production write-control infrastructure.

- It does not call Stripe or any live payment provider. The Stripe adapter in this repository remains read-only.
- It does not provide an HTTP API, authentication middleware, customer identity system, tenant isolation, authorization administration or key rotation. The authenticated-principal argument is a backend integration seam, not a substitute for implementing the real identity boundary.
- It uses local SQLite for a deterministic sandbox. A production backend must use the system of record and make its database transaction, outbox/receipt persistence and external side-effect semantics explicit.
- A successful signature proves that the holder of the pinned backend key signed the statement. It does not independently prove that the backend, key custody, database host, policy provisioning or deployment was uncompromised.
- The receipt's source timestamp is not a trusted timestamp-authority attestation.
- The agent runtime does not automatically discover or verify these receipts yet. An integration must correlate the receipt's run/task/action/tool-call identity with captured lifecycle evidence and the verifier must fail closed when a required receipt is missing or ambiguous.
- Denied requests do not currently produce signed denial receipts. A separate security-event stream may be appropriate for production audit.
- The database immutability triggers protect against ordinary application updates/deletes, not a host administrator or attacker who can replace the database file or alter the backend process.

## Remaining P1 work

This prototype is useful evidence for the P1 architecture, but the P1 exit criteria are not complete. The next steps are to expose the method through a real authenticated resource-owning service, derive principal identity from verified credentials, bind the action to the service's actual resource version/transaction, protect signing keys with managed key custody, and connect backend receipts to GHOSTCAP's capture and independent-verification pipeline. Then test service bypasses, outages, partial external failures, concurrent writes and recovery against that real backend.
