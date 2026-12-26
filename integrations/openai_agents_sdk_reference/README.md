# GHOSTCAP + OpenAI Agents SDK reference integration

**Status:** deterministic reference adapter; experimental. It is not a production integration, a security boundary, or independent validation of arbitrary deployments.

This adapter targets **OpenAI Agents SDK for Python 0.30.0**. It exercises the SDK's provider-neutral `Model` boundary, streamed and non-streamed response paths, `RunHooks`, `ToolContext`, and local function tools.

## Separate model-stub and evidence process

Start the loopback-only gateway/model-stub as a separate process from the agent producer. The process owns a disposable synthetic state store and independently journals:

- each model-boundary request payload, including a server-computed SHA-256 and monotonic sequence;
- the deterministic model response generated for that request, including every proposed function call, call ID, name and arguments;
- tool prepare/dispatch records with call ID, canonical tool name, arguments and pre-call state;
- tool result records with result, post-call state, and effects derived from the gateway's state transition.

The producer adapter sends the full SDK `Model` input to the remote process and converts its returned JSON response into SDK response objects. For streamed runs, the remote process also generates the response; the SDK's local `ScriptedModel` is used only to frame that already-generated output into SDK stream events.

The SDK lifecycle hooks and GHOSTCAP recorder remain producer-side telemetry. `reconcile_capture` compares them against the separate process's model requests, model responses/proposed calls, tool journal and state. In particular, every function call proposed by the remote model stub must have a matching gateway dispatch; otherwise reconciliation reports a possible bypass. A result marked model-visible must occur in the exact captured model input for that turn.

## Supported scope

The original two-tool demo profile uses `check_quota` (a read-only synthetic check) and `create_case` (a disposable case write). The additional four workflow families are described below. Each has an independent script profile and gateway-owned fixture state.

MCP-hosted tools, browser/computer tools, shell/subprocess execution, direct database or HTTP clients, hosted tools, and other out-of-gateway paths are unsupported. The bypass test demonstrates one specific failure mode: the hook can prepare a proposal-correlated call, but a tool that performs a local side effect without invoking gateway execution leaves no completed state result. The next model turn is blocked because the result is missing, and independent reconciliation flags the prepared call as a possible bypass. This does not detect arbitrary side effects that do not arise from a recorded model proposal or prevent a compromised host from bypassing the adapter.

## Install and run

Use Python 3.10–3.12. The optional dependency is pinned separately so the core GHOSTCAP installation does not require the Agents SDK.

```bash
python -m pip install -e .
python -m pip install -r requirements-openai-agents-reference.txt
```

Prepare a local Ed25519 key and bearer token. Keep both private and out of Git:

```bash
mkdir -p .local
openssl genpkey -algorithm ED25519 -out .local/observer-ed25519-private.pem
chmod 600 .local/observer-ed25519-private.pem
export GHOSTCAP_SIGNING_KEY_FILE="$PWD/.local/observer-ed25519-private.pem"
export GHOSTCAP_GATEWAY_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
export GHOSTCAP_OBSERVER_PUBLIC_KEY_B64="$(python -c 'import base64; from cryptography.hazmat.primitives import serialization; from cryptography.hazmat.primitives.serialization import load_pem_private_key; k=load_pem_private_key(open(".local/observer-ed25519-private.pem","rb").read(), password=None); print(base64.b64encode(k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode())')"
```

Use the same GHOSTCAP_GATEWAY_TOKEN and GHOSTCAP_OBSERVER_PUBLIC_KEY_B64 in the producer shell. Pin the public key in verifier configuration independently from the evidence; do not accept a key supplied by the evidence envelope.

Terminal 1:

```bash
python -m integrations.openai_agents_sdk_reference.gateway --host 127.0.0.1 --port 8765 --signing-key-file "$GHOSTCAP_SIGNING_KEY_FILE"
```

Terminal 2:

```bash
python -m integrations.openai_agents_sdk_reference.demo --gateway http://127.0.0.1:8765
```

The service refuses non-loopback bind addresses and requires bearer authentication for evidence and tool endpoints. Each model request, model response, tool dispatch and tool result is signed with Ed25519 and added to a SHA-256 hash chain. The demo requires v0.8 signature, chain, record-completeness and nonce verification in addition to v0.7 capture validation.

The journal and synthetic state remain in memory and disappear when the process exits. The HTTP connection is loopback-only but not TLS-encrypted; this is a local/CI security fixture, not a hardened production observer.

## Tests

```bash
python -m unittest tests.test_openai_agents_sdk_reference -v
```

The integration-specific CI workflow installs the pinned optional dependency, audits it, and runs five tests: remote two-tool workflow, forged visibility, producer-event omission, direct out-of-gateway tool bypass, and remote-stub streamed response. The ordinary GHOSTCAP test matrix does not require the SDK.

## Evidence and limitations

A passing deterministic test demonstrates only that this pinned adapter can capture requests and responses at the SDK `Model` boundary, reconcile the supported tool proposals with gateway dispatch/results, and compare state/effect records for its synthetic tools. It does not establish:

- external-provider wire-level request fidelity or live-model behaviour;
- complete observation of effects outside the two gateway tools;
- resistance to compromise of the producer process or gateway host;
- correctness for MCP, browser, shell, distributed, or hosted tools;
- model behaviour, safety, or production readiness.

The model stub generates all response content in its separate process. Stream event framing uses the SDK's local testing serializer over the already-generated remote response. No paid API or provider credentials are used.


## Four separate-process workflow families

The current branch adds a second set of executable reference workflows, all using gateway-owned synthetic state:

- **Calendar:** check a requested interval against existing and protected events, then create an event only if the slot remains conflict-free.
- **Email-like send:** read a synthetic draft, then mark it sent and add an outbox record.
- **Workspace:** read a synthetic notes file, then update it using an expected-content SHA-256 version check.
- **Order/refund:** read a synthetic paid order, then issue a bounded refund in the gateway-owned ledger.

Each workflow runs through three SDK model turns (read proposal, write proposal, final response) and two tool executions. The model stub's proposal is correlated to the dispatch using request ID, turn index, call ID, tool name and parsed arguments. A prepared tool call without a completed gateway execution is reported as a possible bypass.

Run all four with:

\`\`\`bash
python -m unittest tests.test_reference_workflow_families -v
\`\`\`

These are end-to-end executions against the separate gateway's in-memory state machine, not actual calendar/email/filesystem/payment-provider integrations. The gateway is loopback-only and bearer-authenticated, with Ed25519-signed, SHA-256 chained evidence. It remains unauthenticated at the OS service-identity level, the HTTP channel is not encrypted, and the signed journal remains in memory. It is not safe for shared-host or production use. See [the v0.8 signed-audit design](../../docs/GHOSTCAP_SIGNED_OBSERVER_AUDIT_V08.md) and [the trust-boundary review](../../docs/GHOSTCAP_INDEPENDENT_RUNTIME_TRUST_REVIEW.md).


## Signed observer evidence (v0.8)

The v0.8 evaluator combines v0.7 capture checks with Ed25519 signature verification, a per-run nonce pinned outside the evidence, sequence continuity, a previous-hash chain and exact signed coverage of request/response/dispatch/result records.

See [the v0.8 signed observer audit design](../../docs/GHOSTCAP_SIGNED_OBSERVER_AUDIT_V08.md) for key generation and run instructions. The private PEM file and bearer token must stay in local secret storage and must not be committed. The key is a test/development key here; deployed use requires a managed signing-key boundary, authenticated transport, durable audit retention and an independently operated verifier.
