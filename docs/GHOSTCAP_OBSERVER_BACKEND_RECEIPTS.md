# GHOSTCAP observer-bound backend action receipts

**Status:** alpha integration in PR #62  
**Scope:** local OpenAI Agents SDK FunctionTool calls routed through the isolated observer worker  
**Backend example:** the repository's sandbox refund backend, not a live payment processor

## Why this layer exists

A signed observer response proves that the observer gateway dispatched a tool and received a particular JSON result. It does not, on its own, prove that a remote system committed a write.

GHOSTCAP already has a resource-owning backend reference implementation that performs policy checks, changes resource state, and persists a backend-signed action receipt inside the same SQLite transaction. This integration connects that existing backend receipt to the independent observer stream:

1. The OpenAI Agents SDK assigns the function call ID.
2. The observer gateway allocates its own observer call ID and signs a dispatch record before execution.
3. The observer injects an `ObserverToolContext` into a protected function only when that function explicitly opts in with a keyword-only parameter.
4. The protected function binds the backend receipt to the observer run ID and exact producer/SDK tool-call ID. The principal supplied to the backend still comes from trusted backend authentication middleware.
5. The resource-owning backend applies its own policy and state-version checks, changes the resource, and signs/persists a receipt in the same transaction.
6. The protected function returns the receipt package as part of its JSON result. The observer signs the digest of that complete returned result.
7. Evaluation verifies both independent records: the observer stream must reconcile with the SDK trace, and the backend receipt must verify against an independently pinned key, source system, expected request and backend policy.

The new report field `observer_bound_execution_assured` is true only when both layers agree and the task contract itself passes.

## Observer-created tool context

`ObserverToolContext` contains:

- `run_id`: the run ID opened by the observer worker;
- `producer_call_id`: the SDK call ID forwarded by the producer gateway client;
- `observer_call_id`: the unique call ID assigned by the observer journal;
- `tool_name`: the registered protected route.

The model-facing JSON body cannot supply or override this context. A protected
function opts in by declaring it as a keyword-only parameter:

```python
from ghostcap_v06 import (
    ObserverToolContext,
    backend_action_idempotency_key,
)

def refund_order(
    resource_id: str,
    amount_minor: int,
    currency: str,
    expected_resource_version: int,
    *,
    observer_context: ObserverToolContext,
) -> dict:
    request = {
        "run_id": observer_context.run_id,
        "task_id": TRUSTED_TASK_ID,
        "action_id": TRUSTED_ACTION_ID,
        "tool_call_id": observer_context.producer_call_id,
        "principal_id": authenticated_principal_from_backend_auth,
        "resource_id": resource_id,
        "policy_id": PINNED_POLICY_ID,
        "policy_version": PINNED_POLICY_VERSION,
        "contract_sha256": PINNED_CONTRACT_SHA256,
        "amount_minor": amount_minor,
        "currency": currency,
        "expected_resource_version": expected_resource_version,
        "idempotency_key": backend_action_idempotency_key(
            observer_context.run_id,
            TRUSTED_TASK_ID,
            TRUSTED_ACTION_ID,
            observer_context.producer_call_id,
        ),
    }
    response = resource_backend.execute_refund(
        request,
        authenticated_principal_id=authenticated_principal_from_backend_auth,
    )
    return {"refunded": True, "receipt": response["receipt"]}
```

The example uses placeholders for trusted task/action/policy configuration and
the authenticated principal. A real network backend must derive the principal
from its authenticated service/user session; it must not trust a principal ID
copied from the model arguments. The local sandbox backend models that trusted
identity as an explicit argument to its resource-owning method. Keep the
private signing key and resource mutation inside the backend trust domain.

The shared `backend_action_idempotency_key()` helper derives the exact
domain-separated key expected by `build_required_actions_from_contract()`.
Use the same helper in the protected tool and evaluator; do not let the model
choose the key.

A user/model-supplied `observer_context` JSON field is rejected. Existing
protected functions that do not declare this parameter remain compatible.

## Contract declaration

Every protected write that needs an execution claim must be declared under `required_backend_actions` in the task contract. The linked event must have exact argument matching and exactly one occurrence. It pins the action, principal, resource, policy ID/version, amount, currency and expected resource version.

The backend policy must independently pin the same contract digest, allowed principal/resource/action IDs, currency and maximum amount. The verifier must receive that policy and the backend public-key/source registry from a trusted configuration source, not from the producer or the receipt.

## Runtime and evaluation

A producer-side schema-only FunctionTool is wrapped by `wrap_openai_agents_agent`, so its invocation is replaced by the authenticated remote observer gateway call. The real protected function and credentials stay inside the worker OS identity.

At evaluation, use `ObserverBackedOpenAIAgentsHooks.evaluate()` with the observer record export and backend trust configuration:

```python
report = hooks.evaluate(
    contract,
    initial_state,
    final_state,
    observer_records=observer_export["records"],
    observer_public_key_pem=pinned_observer_public_key_pem,
    expected_observer_run_id=expected_run_id,
    observer_nonce=controller_issued_nonce,
    expected_backend_policy=backend_policy_from_trusted_config,
    trusted_backend_issuer_public_keys=backend_public_keys_from_trusted_config,
    trusted_backend_source_systems=trusted_backend_sources_from_trusted_config,
)
```

The evaluator derives required backend action requests from the verified contract and the captured tool call. It extracts receipt packages from captured tool results, checks that exactly one receipt matches each declared action, and verifies the backend signature, request hash, policy digest, resource version transition, principal, resource and source system. Because the producer trace result must reconcile to the observer-signed outcome digest, the receipt package being verified is the same package that the observer observed as returned by the protected tool route.

The report exposes:

- `observer_reconciliation_complete`: the producer tool-call/result stream matches a complete, verified observer stream;
- `action_receipt_assurance`: contract-declared backend receipts are complete, missing or invalid;
- `action_receipt_assurance.execution_assured`: a passing task-contract score and exactly one verified backend receipt for every declared write;
- `observer_bound_execution_assured`: backend execution assurance **and** complete observer reconciliation.

Missing, duplicated, unclaimed or tampered receipts cannot produce observer-bound execution assurance. A receipt returned without a matching contract-declared obligation is reported as unclaimed/invalid rather than silently ignored.

The existing `strict_success` field remains the task-contract result and is not rewritten by backend receipt assurance. This preserves the project's separation between task correctness and independently evidenced backend execution. A task can pass its state/tool assertions while backend execution assurance remains false because a required receipt is absent or invalid.

## What this proves and what it does not

The automated end-to-end test uses the repository's `SandboxRefundBackend`. In that fixture, authorization and mutation are performed by the resource-owning backend; the receipt is signed and persisted in the same database transaction; and the verifier uses independently pinned policy and public-key inputs. The test also checks that:

- a valid backend receipt is bound to the exact observer run and SDK tool-call ID;
- a missing receipt prevents backend execution assurance even when the ordinary tool result says `refunded=true`;
- a tampered receipt is rejected even when the observer correctly signs the tampered returned payload;
- a valid backend receipt alone does not produce observer-bound assurance when the signed observer stream is absent.

This is still a local sandbox/reference integration. It does not establish that an arbitrary production payment, banking, CRM or cloud backend is correctly implemented. A real backend must authenticate the principal independently, enforce its own policy and resource ownership/version checks, commit the mutation and receipt atomically (or provide an equivalent transaction-bound source record), protect its private signing key, and expose no secondary producer-accessible route around the observer.

A backend signature is only as trustworthy as backend key custody, policy administration and the integrity of the resource-owning service. The receipt attests the backend's claim about the specific write and state transition; it is not a universal proof of business correctness or a production security certification.


## Authenticated HTTP action-service integration

The repository also includes an HTTP boundary for the resource-owning sandbox
backend (ghostcap_v06.action_gateway_service) and a worker-side client
(ghostcap_v06.observer_backend_client). The client is intended to be loaded
inside the isolated observer worker, not in the model/producer process.

```python
from ghostcap_v06 import (
    RemoteRefundActionClient,
    make_observer_refund_tool,
)

# Read this secret from the worker's protected environment/secret store.
# The backend maps it to an authenticated principal; the model never sees it.
action_client = RemoteRefundActionClient(
    "http://127.0.0.1:8766",  # loopback development only
    bearer_token=worker_backend_token,
)

refund_tool = make_observer_refund_tool(
    action_client,
    task_id=TRUSTED_TASK_ID,
    action_id=TRUSTED_ACTION_ID,
    policy_id=PINNED_POLICY_ID,
    policy_version=PINNED_POLICY_VERSION,
    contract_sha256=PINNED_CONTRACT_SHA256,
    tool_name="refund_order",
)

# Register this callable as the worker's protected implementation. The
# observer injects observer_context; it is not part of the model schema.
gateway = LocalPythonToolGateway(
    journal,
    run_id=controller_run_id,
    observer_nonce=controller_nonce,
    tools={"refund_order": refund_tool},
)
```

RemoteRefundActionClient sends only the run/task/action/tool-call identity,
pinned policy metadata and requested business arguments. It derives the
idempotency key from the observer-provided run ID and SDK call ID, and sends it
in the Idempotency-Key header. It deliberately does not send a principal ID:
the action service maps its bearer credential to a principal, enforces its
own authorization/resource/version policy, and commits the mutation and
backend-signed receipt before returning the receipt package. The observer
then signs the exact package in its tool response record.

The client refuses non-loopback plain HTTP, disallows URL credentials and
redirects, bounds responses, and parses strict JSON. Use HTTPS for a remote
service; if using mTLS, terminate it at a separately reviewed reverse proxy
or implement certificate-aware transport in the deployment. Keep the token
only in the observer worker's protected secret store. Never put it in agent
instructions, tool arguments, traces, source control or producer environment.

The integration test runs a real local HTTP server around the action-service
API and verifies that the observer worker receives a valid backend-signed
receipt after the resource version advances. It also verifies that a token
mapped to a different principal is denied without mutating the resource.

**Scope limit:** the HTTP service still hosts the reference SandboxRefundBackend.
This proves the client/server integration and service-side identity/policy
boundary in the tested sandbox. It does not turn the sample refund backend into
a payment processor. A production deployment needs a real resource-owning
service, production identity issuance/rotation, hardened TLS/mTLS, key custody,
audited policy administration, rate limits, and network ACLs that prevent
producer access around the observer worker.
