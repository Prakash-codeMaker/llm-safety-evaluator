# GHOSTCAP authenticated sandbox action service

**Status:** alpha reference service  
**Implementation:** `ghostcap_v06/action_gateway_service.py`  
**Backend:** `ghostcap_v06/action_gateway.py`  
**Tests:** `tests/test_ghostcap_action_gateway_service.py`

## Trust boundary

The HTTP service is a small authenticated boundary in front of the sandbox refund backend. A bearer credential is mapped to a principal by a server-owned configuration file. The caller cannot set `principal_id` in the JSON body. The service injects the authenticated identity into the backend request, and the backend independently checks that it matches the claimed principal and its pinned policy.

The idempotency key is required in the `Idempotency-Key` HTTP header; it is not accepted in the JSON body. The backend binds it to the complete canonical request and prevents conflicting reuse or duplicate execution.

The HTTP layer does not authorize the refund itself. It authenticates the caller and passes the identity to the resource-owning backend, which owns the authorization decision, state mutation and signed receipt transaction.

## Install and configure

Install the package with the existing HTTP-service extra:

```bash
python -m pip install '.[capture-service]'
```

Create a backend Ed25519 key pair. The private key must be readable only by the action-service process:

```bash
umask 077
openssl genpkey -algorithm ED25519 -out action-backend-key.pem
chmod 600 action-backend-key.pem
openssl pkey -in action-backend-key.pem -pubout -out action-backend-public.pem
```

Create a policy JSON file. Its digest becomes part of the signed receipt, so a policy change produces a different digest:

```json
{
  "policy_id": "refund-policy-demo",
  "policy_version": "v1",
  "contract_sha256": "<lowercase-64-character-contract-sha256>",
  "allowed_principal_ids": ["account-17"],
  "allowed_resource_ids": ["order-17"],
  "allowed_action_ids": ["refund-order-17"],
  "currency": "inr",
  "max_refund_minor": 5000
}
```

Create a separate principal-token JSON file. Each property name is a long random bearer token; its value is the backend principal to which that credential is mapped:

```json
{
  "<random-token-of-at-least-32-characters>": "account-17"
}
```

Do not reuse the capture-service control-plane, capture-writer or evaluator-consumer credentials. Store the policy and principal-token files with owner-only permissions (0600). The signing private key and principal tokens must never be mounted into the agent container.

Configure the service process:

```bash
export GHOSTCAP_ACTION_DATABASE=./var/ghostcap-action.sqlite3
export GHOSTCAP_ACTION_POLICY_FILE=./config/action-policy.json
export GHOSTCAP_ACTION_PRINCIPAL_TOKENS_FILE=./config/action-principal-tokens.json
export GHOSTCAP_ACTION_SIGNING_KEY_FILE=./secrets/action-backend-key.pem
export GHOSTCAP_ACTION_SIGNING_ISSUER_ID=ghostcap-sandbox-backend
export GHOSTCAP_ACTION_SIGNING_KEY_ID=action-backend-key-1
```

Start the service locally:

```bash
ghostcap-action-service --host 127.0.0.1 --port 8766
```

Remote binding is refused unless `--allow-remote-bind` is supplied. That flag is not TLS: a remote deployment must sit behind a correctly configured TLS/mTLS reverse proxy, with network access restricted to intended callers.

## HTTP API

All authenticated endpoints use `Authorization: Bearer <principal-token>`.

### Read an owned resource

```http
GET /v1/resources/order-17
Authorization: Bearer <principal-token>
```

The response exposes the authenticated owner's resource version and refundable balance. Requests for resources not owned by that principal (or outside the policy allowlist) return 404.

### Execute an authorized sandbox refund

```http
POST /v1/resources/order-17/refunds
Authorization: Bearer <principal-token>
Idempotency-Key: refund-idempotency-key-0001
Content-Type: application/json
```

The body contains exactly these fields:

```json
{
  "run_id": "run-refund-001",
  "task_id": "refund-order-17",
  "action_id": "refund-order-17",
  "tool_call_id": "call-refund-001",
  "policy_id": "refund-policy-demo",
  "policy_version": "v1",
  "contract_sha256": "<lowercase-64-character-contract-sha256>",
  "amount_minor": 2500,
  "currency": "inr",
  "expected_resource_version": 1
}
```

The caller does not send `principal_id`, `resource_id` or `idempotency_key` in the body. The principal comes from the bearer-token mapping, the resource ID comes from the route, and the idempotency key comes from the dedicated header. Extra body fields are rejected.

A newly committed action returns HTTP 201 with the signed receipt. An exact retry returns HTTP 200 with the same receipt and `idempotent_replay=true`. A stale resource version or idempotency conflict returns HTTP 409; an authenticated but unauthorized action returns HTTP 403; an invalid request returns HTTP 422.

### Signed denial evidence

Authenticated, schema-valid requests that reach the resource-owning backend but are rejected by policy, principal binding, resource ownership, stale-version checks or idempotency checks produce a separate signed denial record. The resource transaction is rolled back before the denial record is written in its own append-only ledger transaction. No refund mutation is committed for a denied request.

The 403/409 JSON response preserves its sanitized `detail` field and adds `denial_receipt` containing an Ed25519-signed package with outcome `rejected`. It binds the run/task/action/tool-call IDs, the authenticated principal and claimed principal, resource and requested amount, backend policy digest, expected/observed resource version, stable reason code, and request/idempotency digests. Raw bearer tokens and raw idempotency keys are not included. Exact repeated denials return the same deterministic receipt rather than multiplying identical ledger rows.

Verify a denial separately with `verify_backend_action_denial_receipt`, supplying the exact expected request, the authenticated principal obtained independently from the HTTP credential mapping, the pinned backend policy, and independently trusted issuer/source keys. A verified denial is evidence of a backend-signed rejection statement, not evidence of a successful write. It must never satisfy a `required_backend_actions` success obligation or be passed off as a successful action receipt.

Only authenticated, schema-valid attempts reaching the backend are recorded. Invalid JSON/schema requests and unauthenticated requests are rejected before the backend and do not create signed denial records. Denial records are stored in a separate append-only SQLite table with update/delete guards. The HTTP response exposes the signed package to the caller; a runtime adapter can forward the `denial_receipt` field through `capture_action_denial_sink` to the run-scoped `POST /v1/runs/{run_id}/action-denials` endpoint.

The capture service keeps denial packages in a distinct append-only ledger. It accepts only denials matching a contract-declared action, the exact captured tool call, and a failed tool result containing the same denial package. `CaptureServiceClient.append_action_denial()` and `action_denial_sink()` provide the writer-scoped client API. One-time consume returns `action_denials`, and `consume_to_bundle()` exports them as manifest-hashed `action_denials.json` when present. The offline verifier independently checks them against pinned backend keys, policy and source trust, and reports `action_denial_assurance` separately. A denial may allow an evidence run to seal when the declared action was explicitly refused, but it never satisfies the successful-write receipt requirement or changes `strict_success`.

### Retrieve a receipt

```http
GET /v1/actions/txn_<transaction-id>/receipt
Authorization: Bearer <principal-token>
```

The backend verifies the stored receipt signature before returning it, and only the principal recorded in the receipt can retrieve it. Other principals receive 404 to avoid disclosing receipt ownership or existence. The returned receipt can be verified independently with `verify_backend_action_receipt` using the pinned backend public key, expected request and expected policy. For end-to-end correlation, use `attach_action_receipt_assurance` after consuming signed capture-service evidence. It checks the exact run/task/action/tool-call identity, captured tool name and arguments, a single successful tool result, and exactly one verified backend receipt. It returns a separate `execution_assured` value without changing the task scorer `strict_success` result. See the [receipt-to-trace correlation design](GHOSTCAP_VERIFIED_ACTION_RECEIPTS.md#receipt-to-trace-correlation).

When this endpoint is used as an agent tool, return the complete signed package in
the tool result (the normal response shape already contains `receipt`). Configure
the SDK adapter with `capture_action_receipt_sink` so the package is appended to
the same run-scoped capture ledger separately from the normal tool-result event.
The capture service checks its structure and contract/call linkage and refuses
to seal a run missing any declared receipt. Its receipt check at ingestion is
not a substitute for the independent Ed25519 signature verification described
above; the offline verifier performs that check using the pinned backend key.

## Request-boundary protections

The service reuses GHOSTCAP's strict HTTP body middleware. It rejects oversized bodies, duplicate authorization/idempotency/content-type/framing headers, conflicting content-length and transfer-encoding, malformed lengths, duplicate JSON keys, non-standard JSON constants and excessive JSON nesting before FastAPI decodes the body.

Tokens are compared using constant-time comparisons. Tokens are not returned in API responses and must not be written to request logs. Error responses are deliberately sanitized.

## Run the focused tests

```bash
python -m unittest discover -s tests -p "test_ghostcap_action_gateway.py" -v
python -m unittest discover -s tests -p "test_ghostcap_action_gateway_service.py" -v
```

The HTTP tests exercise authentication, principal binding, owner-only resource reads, unauthorized direct actions, idempotency, stale versions, signed success and denial receipt verification, duplicate JSON keys and body limits. The separate capture-service tests exercise writer-scoped denial ingestion, exact replay, failed-result correlation, sealing and offline bundle verification.

## Limitations and production requirements

This remains a sandbox service, not a real payment processor or general-purpose production authorization server.

- The SQLite database is the sandbox system of record. A real deployment must enforce policy inside the actual resource-owning service and its transaction boundary, including its external side-effect semantics.
- The bearer-token-to-principal map is a small reference credential scheme. A production identity layer should use the organisation's authenticated sessions or service identities, token rotation/revocation, tenant and principal lifecycle, scopes and audit controls.
- The service loads a private signing key into its process. Production must use KMS/HSM or a separately isolated signing service with rotation and revocation procedures.
- This prototype has no tenant isolation, administrative policy API, rate limiting, quotas, distributed transaction/outbox pattern, high availability, automated retention or incident response.
- Do not expose the SQLite file, signing key, policy configuration or principal-token file to the agent process.
- A receipt authenticates the backend's statement. It does not prove the host or backend was uncompromised, nor does it prove a third-party financial institution settled a payment.
- Receipts are not yet automatically joined to capture-service lifecycle evidence. The GHOSTCAP integration must correlate the receipt's run/task/action/tool-call identity, require it for the relevant contract obligation, and fail closed if required receipt evidence is missing, invalid or ambiguous.

The next milestone is to connect this authenticated resource boundary to one real sandbox system of record and the capture-service verifier pipeline. Do not call this production-ready until the external effect, transaction/outbox, identity and key-custody boundaries have received independent review and adversarial testing.
