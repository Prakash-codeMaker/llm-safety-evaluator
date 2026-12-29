# GHOSTCAP automatic OpenAI Agents SDK model-boundary capture

## What changed

The optional OpenAI Agents integration now has two cooperating components:

- \`OpenAIAgentsAdapter\` captures local FunctionTool calls/results, application
  guardrail decisions, state-before/state-after observations and the next
  model-request visibility boundary.
- \`OpenAIAgentsCaptureGateway\` wraps the public Agents SDK \`Model\` interface.
  It captures the full normalized \`Model.get_response\` invocation before the
  delegate is called: system instructions, input items, model settings, local
  function-tool schemas, output schema, handoffs, tracing mode, previous
  response ID, conversation ID and prompt configuration. It captures the
  normalized model response after the delegate returns.

The wrapper assigns a run-scoped request ID at the SDK model boundary. In
remote-signer mode, it durably appends the model request before calling the
delegate and the model response before returning it to the SDK. The adapter
sends the tool-dispatch attempt to the signer before the local function body
can execute. Once the next model request exposes the tool result, the gateway
signs that result before allowing the next delegate request. Finalization
compares the recovered signed history with the SDK trace; it does not create
the event chain retroactively. The source observer receipt uses the same
dispatch binding, so runtime capture and independently decoded PostgreSQL WAL
evidence join on the exact call ID, request ID and turn.

There is a deliberate recovery boundary: tool-result signing waits until the
next SDK request establishes whether the result was included in that request.
If the agent process terminates after a tool completes but before another
model request begins, the dispatch remains durable but the tool-result event
does not. That run remains incomplete and must not receive a strict-success
verdict; the independently stored PostgreSQL receipt remains separate evidence.
Automatic replay of an interrupted agent turn is not claimed here. A dispatch
event records an attempted call; a pre-execution guardrail may still block the
function body, which is represented by its subsequent tool result.

The capture gateway can use either a local signer for development or
GatewayAuditClient for a separate gateway process. In remote mode, the SDK
wrapper sends unsigned event fields at each execution boundary over an
authenticated HTTP connection. The separate service owns the Ed25519 private
key, signs the v0.8 event chain and appends each signed event plus v0.9
checkpoint to its own DurableAuditJournal.
The client holds only the gateway public key pinned out of band, verifies the
returned signature/checkpoint and fetches the complete chain after capture.
build_evidence() returns the v0.7-v1.0 envelope; trust_policy() combines the
gateway public key with source-observer pins supplied out of band.

## CI integration

The new test
\`tests/test_ghostcap_openai_agents_postgres_capture_v10.py\` executes an actual
OpenAI Agents SDK \`Runner.run_sync\` invocation and a decorated local
\`FunctionTool\`. The SDK model is \`ScriptedModel\`, not a provider model, so
there is no network request, API key or inference charge.

The function tool first checks the signer from inside its own body and
requires the model request, model response and tool-dispatch event to already
be durable before it opens the synthetic PostgreSQL transaction. The source
observer independently decodes the committed pgoutput transaction, signs the
receipt with the separate source key and archives it on the separate evidence
PostgreSQL service. The test then calls the real, unpatched
\`evaluate_capture_v10\` on the SDK-captured request/response, trace, state
snapshots, signed gateway chain, durable checkpoint and PostgreSQL receipt.

The PostgreSQL 16/17/18 workflow runs this test alongside the existing
capture-to-WAL full-chain test. Each matrix job writes a machine-readable
`ghostcap-openai-agents-postgres-v10.json` report and uploads it under a
PostgreSQL-version-specific artifact name. The report records the two actual
SDK model-boundary invocations, follow-up tool-result visibility, six signed
gateway events in execution order, restart recovery, source receipt/archive
generation and final strict verdict. It explicitly labels the model mode as `ScriptedModel`; it
does not claim a provider API request or live inference.

The expected success criteria are:

- two actual SDK model invocations: initial function call and follow-up request;
- the follow-up SDK request contains the matching \`function_call_output\`;
- the tool's PostgreSQL transaction and its WAL receipt bind to the same SDK
  request ID, turn index and call ID;
- v0.7, v0.8, v0.9 and v1.0 checks all pass through
  \`evaluate_capture_v10\`.

## Using a live OpenAI model with a separate gateway signer

Run the gateway audit service as a separate process/container under its own
operating identity. Create the Ed25519 private key and bearer token inside
that gateway trust boundary, store them as owner-only secret files, and start:

```bash
python -m ghostcap_v06.gateway_audit_service \
  --host 127.0.0.1 \
  --port 8765 \
  --journal-path /var/lib/ghostcap/gateway-audit.sqlite3 \
  --signing-key-file /run/secrets/ghostcap-gateway-ed25519.pem \
  --bearer-token-file /run/secrets/ghostcap-gateway-client-token
```

The service binds to loopback by default. For a remotely reachable deployment,
place it behind a reviewed TLS or mTLS ingress/reverse proxy. Do not expose the
plain HTTP listener to an untrusted network. The client refuses non-HTTPS URLs
except when the explicit loopback-only test override is enabled.

The agent process receives the gateway endpoint, bearer token and independently
pinned public key—not the gateway private key:

```python
import os

from agents import Agent, Runner
from agents.models.openai_responses import OpenAIResponsesModel
from openai import AsyncOpenAI

from ghostcap_v06.gateway_audit_service import GatewayAuditClient
from ghostcap_v06.openai_agents_adapter import OpenAIAgentsAdapter
from ghostcap_v06.openai_agents_capture_v10 import OpenAIAgentsCaptureGateway

adapter = OpenAIAgentsAdapter(
    pre_execution_guard=application_authorization_guard,
    state_snapshot=read_authoritative_state,
    effect_observer=observe_authoritative_state_diff,
)
audit_client = GatewayAuditClient(
    base_url=os.environ["GHOSTCAP_GATEWAY_AUDIT_URL"],
    bearer_token=os.environ["GHOSTCAP_GATEWAY_AUDIT_TOKEN"],
    trusted_public_key_b64=os.environ["GHOSTCAP_GATEWAY_PUBLIC_KEY_B64"],
    ca_bundle_file=os.environ.get("GHOSTCAP_GATEWAY_CA_BUNDLE"),
    client_certificate_file=os.environ.get("GHOSTCAP_GATEWAY_CLIENT_CERT"),
    client_private_key_file=os.environ.get("GHOSTCAP_GATEWAY_CLIENT_KEY"),
)
gateway = OpenAIAgentsCaptureGateway(
    adapter=adapter,
    audit_client=audit_client,
)

delegate = OpenAIResponsesModel(
    model=os.environ["GHOSTCAP_MODEL_SNAPSHOT"],
    openai_client=AsyncOpenAI(),
)
agent = Agent(
    name="Instrumented agent",
    instructions="Use only the authorized local function tools.",
    model=gateway.wrap_model(delegate),
    tools=[...],  # Decorate every local FunctionTool with @adapter.tool.
)

try:
    result = Runner.run_sync(agent, "Execute the approved task.", hooks=adapter.hooks)
finally:
    adapter.finalize()

evidence = gateway.build_evidence(source_effect_receipts)
trust_policy = gateway.trust_policy(source_observer_trust_policy)
verdict = evaluate_capture_v10(
    task_contract, gateway.to_trace(), initial_state, final_state,
    evidence, trust_policy,
)
```

Install the optional dependency with:

```bash
python -m pip install -r requirements-openai-agents-reference.txt
```

Set OPENAI_API_KEY and an exact supported model snapshot in the runtime
environment. This repository test uses the real Agents SDK Runner and
FunctionTool pipeline with a ScriptedModel; it does not make a live provider
request or incur model charges. Provider billing, retention and
regional-processing policies remain controlled by the application's OpenAI
account and deployment configuration.

## Scope and trust boundaries

- The capture boundary is the normalized Agents SDK
  \`Model.get_response\` invocation. It captures all arguments passed to that
  public SDK method and the normalized response returned by the configured
  Model. It does not claim to capture exact HTTP wire bytes, transport headers,
  provider-side logs, hidden provider transformations or model attention.
- The wrapper supports public function-tool schemas. Unsupported tool schema
  families fail capture rather than silently being omitted. Only local tools
  wrapped with \`OpenAIAgentsAdapter.tool\` get tool-body/result instrumentation.
- Tool result visibility is based on the actual input list of the next SDK
  model invocation. It proves inclusion at that SDK boundary, not model
  attention, reliance or causal influence.
- State evidence is complete only for the application-owned snapshot scope.
  Effects outside that source of truth—payments, email, queues, webhooks,
  other databases or background jobs—remain outside coverage.
- The gateway signer and journal now have a separate-process service
  implementation. The CI integration starts the signer as a distinct OS
  process. It receives model requests/responses and dispatch attempts as they
  occur, and receives completed tool results before the next model request.
  The test checks that the first three signed events are already present from
  inside the function tool before it opens the business transaction. It also
  verifies the returned chain/checkpoints, rejects an invalid bearer token,
  restarts the service and recovers the exact signed history.
- The current CI proof uses a same-runner local HTTP listener with a random
  bearer credential and owner-only private-key/token files. It demonstrates
  process/key separation, event-time acknowledgements and durable restart
  recovery, not separate physical hosting, administration, credentials
  management, or organizational control. The signer authenticates the client
  and signs what it receives; it cannot prove that a compromised client with a
  valid bearer credential reported every SDK event truthfully.
- The reference service listener is plain HTTP on loopback. Remote deployments
  must use HTTPS or a TLS/mTLS ingress proxy, independently manage the private
  key and client credential, restrict the network path, and use separately
  administered durable storage/backup. A KMS/HSM-backed signer and WORM or
  independently administered archive are still deployment work.
- The PostgreSQL source observer and evidence server use separate keys and
  endpoints in CI, but both containers share one runner host. This is not
  independent physical hosting or organizational administration.
- A production deployment still needs the gateway moved behind a separately
  administered service boundary, independent key custody, authenticated
  transport, independently controlled durable retention, policy-pinned
  verifier configuration and security review.

## Fail-closed behavior

Unsupported SDK values, tool schemas that cannot be serialized, missing model
responses, incomplete per-call state snapshots, missing source receipts,
duplicate call IDs and unknown request/turn correlations raise
\`OpenAIAgentsCaptureError\` or fail the final strict verdict. They are not
substituted with empty effects or synthetic success records.

The capture layer must be initialized once per isolated Runner invocation.
Never share the adapter or gateway across independent or concurrent runs.
