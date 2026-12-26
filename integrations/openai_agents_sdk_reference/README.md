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

Only two synthetic local function tools are supported:

- `check_quota`: read-only synthetic check, explicitly observed with `effects: []`;
- `create_case`: writes a disposable case record and returns state-derived effect annotations.

The reference workflow uses three remote model responses: check quota, create a case, then produce a final message. The independent model-response journal gives the reconciliation logic a separate expected set of tool proposals.

MCP-hosted tools, browser/computer tools, shell/subprocess execution, direct database or HTTP clients, hosted tools, and other out-of-gateway paths are unsupported. The bypass test demonstrates one specific failure mode: a model-proposed tool call executes directly without gateway instrumentation, and the next model turn is blocked because its result is absent from the recorder; independent reconciliation also sees the proposed call without a gateway dispatch. This does not detect arbitrary side effects that do not arise from a recorded model proposal or prevent a compromised host from bypassing the adapter.

## Install and run

Use Python 3.10–3.12. The optional dependency is pinned separately so the core GHOSTCAP installation does not require the Agents SDK.

```bash
python -m pip install -e .
python -m pip install -r requirements-openai-agents-reference.txt
```

Terminal 1:

```bash
python -m integrations.openai_agents_sdk_reference.gateway --host 127.0.0.1 --port 8765
```

Terminal 2:

```bash
python -m integrations.openai_agents_sdk_reference.demo --gateway http://127.0.0.1:8765
```

The service refuses non-loopback bind addresses. Its journal and synthetic state are in memory and disappear when the process exits. The demo performs no paid API calls and needs no provider key.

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

- **Calendar:** check an available slot, then create a calendar event.
- **Email-like send:** read a synthetic draft, then mark it sent and add an outbox record.
- **Workspace:** read a synthetic notes file, then update it using an expected-content SHA-256 version check.
- **Order/refund:** read a synthetic paid order, then issue a bounded refund in the gateway-owned ledger.

Each workflow runs through three SDK model turns (read proposal, write proposal, final response) and two tool executions. The model stub's proposal is correlated to the dispatch using request ID, turn index, call ID, tool name and parsed arguments. A prepared tool call without a completed gateway execution is reported as a possible bypass.

Run all four with:

\`\`\`bash
python -m unittest tests.test_reference_workflow_families -v
\`\`\`

These are end-to-end executions against the separate gateway's in-memory state machine, not actual calendar/email/filesystem/payment-provider integrations. The gateway is intentionally loopback-only and unauthenticated; it is not safe for shared-host or production use. See [the trust-boundary review](../../docs/GHOSTCAP_INDEPENDENT_RUNTIME_TRUST_REVIEW.md) for the adversarial self-review and required hardening.
