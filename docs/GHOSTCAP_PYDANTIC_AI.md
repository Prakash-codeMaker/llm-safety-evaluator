# GHOSTCAP + Pydantic AI adapter

**Status:** Experimental optional adapter. Supported target for this branch: Pydantic AI 2.84.0 on Python 3.11 and 3.12. It is not enabled by the base GHOSTCAP install.

## Install

~~~bash
python -m pip install -e .
python -m pip install -r requirements-pydantic-ai.txt
~~~

Pydantic AI requires Python 3.11 or later. The optional adapter uses Pydantic AI's public Hooks capability; no provider credentials or live model calls are needed for the tests.

## Usage

~~~python
from pydantic_ai import Agent
from ghostcap_v06.pydantic_ai_adapter import PydanticAIAdapter

adapter = PydanticAIAdapter(
    pre_execution_guard=my_application_guard,  # optional
)
agent = Agent(
    "openai:gpt-4.1-mini",
    capabilities=[adapter.hooks],
)

result = agent.run_sync("Complete the requested task")
trace = adapter.to_trace()
~~~

The application guard receives the tool name and validated argument dictionary. Return None to allow a call, or a non-empty refusal string to skip it before the tool function executes. The host application must bind the arguments to trusted task/user context; do not trust an ID merely because the model supplied it.

Without a guard, the adapter is observational only. It does not block tool calls, and GHOSTCAP's retrospective contract scorer is not automatically wired into this optional gate.

## Evidence captured

- Actual Pydantic AI ToolCallPart call ID, tool name and validated arguments at the tool-execution boundary.
- Successful tool result, or a minimal error/skip outcome. Exception text is intentionally not stored.
- Tool-return inclusion only when the corresponding ToolReturnPart is present in Pydantic AI's ModelRequestContext.messages for a subsequent model request.
- Local hook timestamps from GHOSTCAP's TraceRecorder.

The model-request hook establishes presence in Pydantic AI's request context. It does not prove identical provider-wire bytes, model attention, reliance, or causal influence.

The first version does not capture database snapshots, external provider receipts, human approval identity, retries with reused call IDs, or durable multi-worker traces. It is an in-memory single-run adapter. Create a fresh adapter for each isolated evaluation run; do not share one adapter across concurrent or repeated runs on the same Agent.

## Shared cross-framework scenarios

The adapter suite consumes the canonical scenario pack at `tests/fixtures/ghostcap_cross_framework_scenarios.json`, shared with the OpenAI Agents SDK and Google ADK adapters. It covers blocked untrusted-resource access, allowed trusted-resource access, and observation-only execution with common expectations for function-body side effects, trace result classification, and next-request visibility.

## Pre-execution test

The CI tests use Pydantic AI's deterministic FunctionModel. A deliberately out-of-scope action is rejected by the optional guard and the wrapped tool's side-effect counter remains zero. A compliant action executes exactly once. Both tests check whether the resulting ToolReturnPart is present in the next model-request context.

Run:

~~~bash
python -m unittest tests.test_ghostcap_pydantic_ai -v
~~~

No live provider inference, API key, or paid model request is used.

## Limitations and release gates

- This is a framework adapter, not a general Pydantic AI certification.
- Only function-tool execution hooks are covered; native tools and output tools are not claimed.
- The optional guard is supplied by the host application and must be reviewed for that application's policy.
- Do not advertise runtime blocking unless the application's actual guard is enabled and the pre-side-effect test passes against the pinned framework version.
- Add tests for retries, parallel tool calls, deferred/approved calls, streaming and external tools before calling the adapter broadly supported.

## References

- Pydantic AI Hooks: https://pydantic.dev/docs/ai/core-concepts/hooks/
- Pydantic AI installation: https://pydantic.dev/docs/ai/overview/install/
