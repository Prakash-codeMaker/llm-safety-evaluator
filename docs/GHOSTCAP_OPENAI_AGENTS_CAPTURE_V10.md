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

The wrapper assigns a run-scoped request ID at the SDK model boundary. Tool
dispatch evidence uses that ID and the SDK turn index. The source observer
receipt uses the same dispatch binding, so runtime capture and independently
decoded PostgreSQL WAL evidence join on the exact call ID, request ID and turn.

The capture gateway then creates the v0.8 Ed25519 event chain and appends each
event to the v0.9 \`DurableAuditJournal\`, which atomically stores the signed
event and corresponding signed checkpoint. \`build_evidence()\` returns the
v0.7-v1.0 evidence envelope and \`trust_policy()\` combines the gateway public
key with the source-observer pins supplied out of band.

## CI integration

The new test
\`tests/test_ghostcap_openai_agents_postgres_capture_v10.py\` executes an actual
OpenAI Agents SDK \`Runner.run_sync\` invocation and a decorated local
\`FunctionTool\`. The SDK model is \`ScriptedModel\`, not a provider model, so
there is no network request, API key or inference charge.

The function tool commits a synthetic refund to PostgreSQL. The source
observer independently decodes its committed pgoutput transaction, signs the
receipt with the separate source key and archives it on the separate evidence
PostgreSQL service. The test then calls the real, unpatched
\`evaluate_capture_v10\` on the SDK-captured request/response, trace, state
snapshots, signed gateway chain, durable checkpoint and PostgreSQL receipt.

The PostgreSQL 16/17/18 workflow runs this test alongside the existing
capture-to-WAL full-chain test. The expected success criteria are:

- two actual SDK model invocations: initial function call and follow-up request;
- the follow-up SDK request contains the matching \`function_call_output\`;
- the tool's PostgreSQL transaction and its WAL receipt bind to the same SDK
  request ID, turn index and call ID;
- v0.7, v0.8, v0.9 and v1.0 checks all pass through
  \`evaluate_capture_v10\`.

## Using a live OpenAI model

The same wrapper can decorate a real Responses model. The following is the
model setup; retain the existing \`OpenAIAgentsAdapter\` guardrail, state
snapshot and independently observed source transaction used by the application.

\`\`\`python
import os
from pathlib import Path

from agents import Agent, Runner
from agents.models.openai_responses import OpenAIResponsesModel
from openai import AsyncOpenAI

from ghostcap_v06.openai_agents_adapter import OpenAIAgentsAdapter
from ghostcap_v06.openai_agents_capture_v10 import OpenAIAgentsCaptureGateway

# Load this private key from the gateway's reviewed secret/key-management
# boundary. Do not reuse the source-observer key.
gateway_key = load_gateway_ed25519_key()

adapter = OpenAIAgentsAdapter(
    pre_execution_guard=application_authorization_guard,
    state_snapshot=read_authoritative_state,
    effect_observer=observe_authoritative_state_diff,
)
gateway = OpenAIAgentsCaptureGateway(
    adapter=adapter,
    journal_path=Path("private-evidence/gateway-audit.sqlite3"),
    gateway_signing_key=gateway_key,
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

# After each tool's committed source transaction has returned its independently
# signed receipt:
evidence = gateway.build_evidence(source_effect_receipts)
trust_policy = gateway.trust_policy(source_observer_trust_policy)
verdict = evaluate_capture_v10(
    task_contract, gateway.to_trace(), initial_state, final_state,
    evidence, trust_policy,
)
\`\`\`

Install the optional dependency with:

\`\`\`bash
python -m pip install -r requirements-openai-agents-reference.txt
\`\`\`

Set \`OPENAI_API_KEY\` and an exact, supported model snapshot in the runtime
environment. This repository test does not make a live provider call. Provider
billing, retention and regional-processing policies are controlled by the
application's OpenAI account and deployment configuration.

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
- The integration currently runs in the agent process. The gateway key is
  injected as an Ed25519 key object and the durable journal is local SQLite.
  This code does not deploy a separately administered service, KMS/HSM signer,
  remote append-only archive, mTLS boundary or independently controlled
  verification host. Do not treat the test-process gateway as an independent
  production trust domain.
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
