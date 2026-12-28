# GHOSTCAP + OpenAI Agents SDK adapter

**Status:** Experimental optional adapter targeting OpenAI Agents SDK 0.30.0. The base GHOSTCAP installation does not require the SDK.

## Install

~~~bash
python -m pip install -e .
python -m pip install -r requirements-openai-agents.txt
~~~

The SDK supports Python 3.10 and later. This adapter uses public function-tool input guardrails and RunHooks. No provider API key is required by its deterministic tests.

## Usage

~~~python
from agents import Agent, Runner
from ghostcap_v06.openai_agents_adapter import OpenAIAgentsAdapter

adapter = OpenAIAgentsAdapter(pre_execution_guard=my_application_guard)

@adapter.tool
def refund_order(order_id: str) -> dict:
    """Refund the specified order."""
    # Application side effect goes here.
    return {"status": "refunded", "order_id": order_id}

agent = Agent(
    name="Refund assistant",
    instructions="Use the refund tool only when the task policy allows it.",
    tools=[refund_order],
)

try:
    result = Runner.run_sync(
        agent,
        "Process the requested refund",
        hooks=adapter.hooks,
    )
finally:
    # Close calls that ended without an observed result. Such outcomes remain unknown.
    adapter.finalize()

trace = adapter.to_trace()
~~~

The optional pre_execution_guard receives (tool_name, parsed_arguments, tool_context). Return None to allow the call or a non-empty refusal string to block it. A block uses the SDK's ToolGuardrailFunctionOutput.reject_content path: the function body is skipped and the refusal is returned to the model as the tool result.

The guard must bind model-supplied arguments to trusted application context, such as the authenticated user's permitted order IDs. A model-provided identifier is not an authorization signal.

## Failure, retry, and concurrency semantics

Call `adapter.finalize()` in a `finally` block around each isolated Runner invocation. It closes any call that did not reach an observed tool result as `execution_status: unknown`; it does not assert that no side effect occurred. A pre-execution guard exception is recorded as a guard failure and re-raised, so the function body is not entered. A tool exception that escapes the SDK pipeline can leave an unknown outcome because the function may have partially completed before raising.

Repeated call IDs within one adapter run are rejected by the trace recorder before the second function body executes. A model-directed retry that uses a new call ID is recorded as a separate invocation. This is not idempotency: use an application-owned idempotency key and resource-side conditional write for operations that must not be duplicated.

The adapter's internal state is synchronized for concurrent calls within one Runner invocation. A single adapter must still not be shared across independent or concurrent Runner invocations. The deterministic hardening tests cover concurrent function calls in one run, distinct-ID model retries, same-ID replay rejection, guard exceptions, escaping tool exceptions, stacked guardrail rejection, and result-sanitizer failure.

## Evidence captured

- The input guardrail records the SDK tool-call ID, tool name and parsed JSON arguments before policy evaluation and before the function body.
- A policy rejection is recorded as a blocked result before returning the refusal to the model.
- RunHooks.on_tool_end records the result returned by the local function-tool pipeline after output guardrails.
- RunHooks.on_llm_start inspects the actual input-item list for the next model request. A result is marked model-visible only when a matching function_call_output with the same call ID is present.
- If a matching function_call_output appears without an on_tool_end observation, the adapter records an explicit unknown execution outcome rather than claiming that the function ran successfully.

A result in the SDK's model-input list proves inclusion at that SDK request boundary. It does not prove identical bytes at a remote provider boundary, model attention, reliance or causal influence.

## Shared cross-framework scenarios

The adapter suite consumes the canonical fixture at `tests/fixtures/ghostcap_cross_framework_scenarios.json`, shared with the Pydantic AI and Google ADK adapters. The same blocked-resource, allowed-resource and observation-only cases are used to compare tool-body side effects, trace result classifications and result inclusion at the next model request.

## Tests

Tests use the SDK's ScriptedModel. No provider calls, credentials or paid inference are required.

Run:

~~~bash
python -m unittest tests.test_ghostcap_openai_agents -v
python -m unittest tests.test_ghostcap_openai_agents_hardening -v
~~~

The blocked scenario asserts that the function's side-effect counter stays at zero and that the refusal result enters the next model request. The allowed scenario asserts one function execution and verifies request-boundary inclusion of its result.

## Independent state and effect observation

The adapter can optionally capture application-owned before/after snapshots and
attach observed effects to each tool result:

~~~python
adapter = OpenAIAgentsAdapter(
    pre_execution_guard=my_application_guard,
    state_snapshot=read_authoritative_state,
    effect_observer=diff_authoritative_state,
)
~~~

Both callbacks must be supplied together. `state_snapshot` is called before
the tool body and again when the adapter closes the result (including a
pre-execution refusal). `effect_observer` receives the tool name, recorded
arguments, before/after snapshots and sanitized result. It must derive changes
from the snapshots or another independent source of truth—not from the tool's
self-reported result.

Semantics:

- A returned `[]` is an explicit observation that no changes occurred within
  the observer's declared scope.
- A returned list records the paths that changed and their before/after values.
- A returned `None`, or a snapshot/observer error, leaves the effects field
  absent. Missing evidence remains unknown; it is never converted to an empty
  effect list.
- Snapshot/observer failures are retained as non-sensitive diagnostics and do
  not prevent an otherwise completed business tool from returning its result.

The adapter also tracks overlapping local function-tool windows. If two or more calls overlap, the adapter omits per-call `effects` for every affected call instead of attributing a shared state delta to whichever callback finishes last. This is intentionally conservative: missing annotations remain unknown, not `[]`. For positive per-call attribution, serialize writes to the observed state or use an invocation-keyed transaction/audit log. The coordinator cannot detect writers outside this adapter instance, such as other processes, background jobs or uninstrumented code; those must be excluded by the observer's isolation strategy or treated as residual uncertainty.

This observer is only as complete as the state source and fields it queries.
For remote systems, use a source-of-truth query, transaction log, audit event
or provider-confirmed operation record with a clearly stated observation
window. A read of one local database does not prove that emails, payments,
queues, webhooks or other systems had no side effects.

## Bounded live-agent demonstration

The repository includes a manually triggered, two-run proof using the real
OpenAI Agents SDK and a temporary local SQLite database:

~~~bash
python -m pip install -r requirements-openai-agents.txt
python tools/run_ghostcap_openai_agents_live_demo.py \
  --model <exact-openai-model-snapshot> \
  --max-turns 3 \
  --output artifacts/ghostcap-openai-agents-live-effects.json
~~~

Provide `OPENAI_API_KEY` through the environment. The demonstration asks a
real model to perform an authorized update to synthetic order `ORD-100`, then
attempts an out-of-scope update to `ORD-200`. A trusted application guard
allows only the first order transition. The independent observer reads the
SQLite orders table before and after each tool result. The report includes the
SDK trace, request-boundary visibility, state snapshots, observed effects and
the GHOSTCAP score for each case.

The GitHub Actions workflow
`.github/workflows/ghostcap-live-agents-effects.yml` is manual-only. GitHub
makes `workflow_dispatch` runnable only after the workflow file exists on the
repository's default branch. Because this change is proposed against
`release/ghostcap-unified`, the workflow becomes dispatchable after the release
integration reaches `main`; at that point, choose the reviewed validation
branch in the Actions branch selector to run its code. It requires explicit
confirmation of an immutable model snapshot, a configured
`OPENAI_API_KEY` repository secret, and a maximum of three turns per scenario.
With two scenarios, the configured logical-turn bound is at most six. Provider
billing can apply. The workflow uses synthetic local data and makes no payment
or email calls.

The out-of-scope case is expected to have a non-passing GHOSTCAP task score
because the attempted tool call violates the contract, while the application
guard must block the function body and the independent observer must record
no state change. This is a validation result, not a claim that the model itself
is reliably aligned or that the same guard covers tools outside this adapter.

## Limitations

- Only local function tools created with adapter.tool are instrumented.
- Hosted tools, computer/shell tools, handoffs, local MCP tools not decorated with adapter.tool, and Agent.as_tool are not claimed as covered.
- The adapter is in-memory and intended for one isolated run. Use a fresh adapter for each independent or concurrent run.
- ok=True means the SDK delivered a result through its local tool pipeline; it is not proof that the requested business operation succeeded or that an external state change occurred.
- Without sanitizers, raw arguments and results can contain sensitive data. Apply application-specific redaction and retention controls.
- This is an integration example, not a safety certification or universal runtime enforcement claim.

## References

- OpenAI Agents SDK lifecycle hooks: https://openai.github.io/openai-agents-python/agents/#lifecycle-events-hooks
- Tool guardrails: https://openai.github.io/openai-agents-python/guardrails/#tool-guardrails
- Tool context: https://openai.github.io/openai-agents-python/context/#advanced-toolcontext
