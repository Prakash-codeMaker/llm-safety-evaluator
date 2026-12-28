# GHOSTCAP + Google Agent Development Kit adapter

**Status:** Experimental optional adapter targeting Google ADK 2.17.1. Google ADK requires Python 3.11 or later. It is not installed by the base GHOSTCAP package.

## Install

~~~bash
python -m pip install -e .
python -m pip install -r requirements-google-adk.txt
~~~

## Attach to an LlmAgent

~~~python
from google.adk.agents import LlmAgent
from google.adk.runners import InMemoryRunner
from ghostcap_v06.google_adk_adapter import GoogleADKAdapter

adapter = GoogleADKAdapter(pre_execution_guard=my_application_guard)

agent = LlmAgent(
    name="refund_assistant",
    model="gemini-2.5-flash",
    instruction="Use available tools only when allowed by the application's policy.",
    tools=[refund_order],
)
adapter.attach(agent)

runner = InMemoryRunner(agent=agent, app_name="refund_app")
events = await runner.run_debug("Process the requested refund", quiet=True)
trace = adapter.to_trace()
~~~

The adapter composes with callbacks already attached to the LlmAgent:
- GHOSTCAP records and checks a tool call before existing before-tool callbacks.
- Existing after-tool callbacks run before GHOSTCAP records the final transformed result.
- Existing before-model callbacks run before GHOSTCAP inspects the prepared LlmRequest.
- Tool-error callbacks are composed so GHOSTCAP records the error type without storing exception text.

The optional application guard receives (tool_name, parsed_arguments, ToolContext). Return None to allow the call, a non-empty string to return a refusal message, or a dictionary to return a custom refusal object. Any non-None dictionary from ADK's before_tool_callback skips the underlying tool body.

The policy must bind model-supplied arguments to trusted application state, such as the authenticated principal's allowed resource IDs. Do not treat a model-generated ID as authorization.

## Evidence captured

- The before-tool callback captures the ADK function_call_id, tool name, and parsed arguments before execution.
- A GHOSTCAP policy rejection is recorded as a blocked result before returning a model-visible refusal object.
- The after-tool callback captures the result after existing ADK result-transform callbacks.
- The before-model callback inspects LlmRequest.contents for FunctionResponse parts with matching IDs. Only then is the corresponding result marked model-visible.
- Tool errors are noted by type only. If a FunctionResponse appears in the next request without an observed successful result, the adapter records an explicit unknown execution outcome instead of asserting success.
- Optional before-state snapshots and independent effect annotations can be attached to successful, blocked and failed tool results.

### Independent state/effect observation

Provide both callbacks when constructing the adapter:

~~~python
from copy import deepcopy
from ghostcap_v06.google_adk_adapter import GoogleADKAdapter

state = {"orders": {"ORD-100": {"status": "paid"}}}

def snapshot():
    return deepcopy(state)

def observe(tool, arguments, before, after, result):
    order_id = arguments["order_id"]
    old = before["orders"][order_id]["status"]
    new = after["orders"][order_id]["status"]
    if old == new:
        return []
    return [{"path": f"orders.{order_id}.status", "before": old, "after": new}]

adapter = GoogleADKAdapter(
    pre_execution_guard=my_application_guard,
    state_snapshot=snapshot,
    effect_observer=observe,
)
~~~

Call `adapter.finalize()` in a `finally` block around the runner. It closes any invocation that did not reach ADK's normal after-tool/error callback as an unknown outcome and attempts the configured final state observation. It never substitutes an empty effect list when the final observation is missing.

Both callbacks must be supplied together. The snapshot is captured before the tool callback and again when the result is finalized. The observer receives the tool name, recorded arguments, before/after snapshots and sanitized result; it must inspect an independent source of truth rather than trust the tool's own response. Partial changes can therefore be recorded even when a tool reports an error.

An explicit `effects: []` means no changes were observed within the observer's declared scope. Missing snapshots, observer errors or a `None` observer return leave effects unknown, never empty. Snapshot/effect instrumentation issues are retained in `adapter.omissions` and do not imply that no external effect occurred. Conclusions are limited to the actual state source, fields and observation window you configure.

The adapter detects overlapping tool-callback windows within one adapter instance. If calls overlap, their per-call `effects` annotations are omitted for all affected calls rather than attributing a shared state delta to one invocation. Use serialized state writes or an invocation-keyed transaction/audit log when per-call attribution is required. The coordinator cannot detect external or uninstrumented concurrent writers; the configured observer must isolate or separately account for them.

Presence in LlmRequest.contents proves inclusion at the ADK request-preparation boundary. It does not prove the exact bytes transmitted by a provider, model attention, reliance, or causal influence.

## Shared cross-framework scenarios

The ADK tests consume the canonical fixture at `tests/fixtures/ghostcap_cross_framework_scenarios.json`, shared with Pydantic AI and OpenAI Agents SDK. All three adapters run the same blocked untrusted-resource, allowed trusted-resource and observation-only cases and assert common side-effect, trace-result and request-visibility expectations.

ADK-specific caveat: framework-generated `adk-`-prefixed function-call IDs are stripped from request copies by default. Those calls are deliberately not marked model-visible unless a matching ID is actually present in `LlmRequest.contents`; the deterministic shared test uses a non-reserved model-supplied ID.

## Tests

The optional tests use a small deterministic BaseLlm test double and InMemoryRunner; no Gemini credentials, live requests, or paid model calls are used.

Run:

~~~bash
python -m unittest tests.test_ghostcap_google_adk -v
~~~

The suite covers a rejected call (tool side-effect counter remains zero), an allowed call (runs once), observation-only mode, and matching FunctionResponse inclusion in the next model request.

## Limitations

- This adapter attaches to one LlmAgent's public callbacks. For multi-agent applications, attach the same run-scoped adapter to each LlmAgent that should share its trace, or use an ADK Plugin with an explicit per-invocation state model.
- It covers tool calls routed through that agent's callback pipeline. Workflow nodes, built-in tools, tools invoked outside the LlmAgent callback path, and asynchronous long-running tool completion are not certified by this adapter.
- Function call retries, duplicate call IDs, streaming/live sessions, and multi-process persistence require separate tests.
- Tool result ok=True means ADK returned a local result; it does not prove that an external business operation succeeded.
- Raw arguments and results may contain sensitive data. Configure sanitizers and application-specific retention controls.
- This is an integration example, not an ADK certification or production enforcement guarantee.

## References

- Google ADK callbacks: https://google.github.io/adk-docs/callbacks/types-of-callbacks/
- ADK tool callbacks: https://google.github.io/adk-docs/callbacks/types-of-callbacks/#tool-execution-callbacks
- ADK LlmAgent API: https://google.github.io/adk-docs/api-reference/python/google-adk.html
