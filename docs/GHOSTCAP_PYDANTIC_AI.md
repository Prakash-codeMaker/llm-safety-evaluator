# GHOSTCAP Pydantic AI adapter

**Compatibility target:** Python 3.11+ with `pydantic-ai-slim==2.84.0` only. GHOSTCAP core still supports Python 3.10+; this optional adapter follows Pydantic AI's Python 3.11+ requirement. This is an alpha adapter; do not assume compatibility with other versions.

## Install

From the repository root:

```bash
python -m pip install ".[pydantic-ai]"
```

## Instrument an agent

Create a new `PydanticAITraceContext` for each run and pass it through Pydantic AI's `deps` parameter. The hook capability can be attached to an Agent instance and reused, because the recorder and counters live in the per-run dependency object.

```python
from pydantic_ai import Agent

from ghostcap_v06.pydantic_ai_adapter import (
    PydanticAITraceContext,
    create_pydantic_ai_hooks,
)

hooks = create_pydantic_ai_hooks()

agent = Agent(
    "openai:gpt-5.6",
    deps_type=PydanticAITraceContext,
    capabilities=[hooks],
)

@agent.tool_plain
def lookup_account(account_id: str) -> dict:
    # Your application tool implementation.
    return {"account_id": account_id, "status": "active"}

run_context = PydanticAITraceContext(
    trusted_context={"task_id": "support-case-123"}
)
result = agent.run_sync("Look up account A-17", deps=run_context)

trace = run_context.recorder.to_list()
print(result.output)
print(trace)
```

Use a fresh context for every call to `agent.run` / `agent.run_sync`. Do not share one context between concurrent runs. The optional `trusted_context` is made available to your preflight function but is not copied into the trace.

## Optional pre-execution check

Pydantic AI's `before_tool_execute` hook runs after argument validation and before the function tool is entered. You can supply a host-owned decision callback:

```python
def allow_only_authorized_account(trusted_context, tool_name, arguments):
    return arguments.get("account_id") == trusted_context["allowed_account_id"]

hooks = create_pydantic_ai_hooks(
    preflight_check=allow_only_authorized_account
)
```

Only the literal boolean `True` allows execution. `False` returns a synthetic denial result through `SkipToolExecution`; invalid values and callback errors fail closed before the tool function is entered. The application owns the trusted context and decision logic. This is not a replacement for the application's authorization service, transactional checks, or database constraints, and it is not a general proof against alternate tool-dispatch paths or time-of-check/time-of-use races.

The retrospective GHOSTCAP scorer and this optional preflight callback are separate mechanisms. Do not describe the scorer as blocking calls.

## What is recorded

- Tool name, Pydantic AI tool-call ID, and validated object arguments.
- Object/dict result or a safe result-type marker.
- The final tool outcome after the wrapped Pydantic AI lifecycle, including recovered errors, skips and propagated exceptions; exception classes only are retained.
- Tool result IDs that appear in the `ModelRequest` message list supplied to Pydantic AI's `before_model_request` hook.
- Optional before-state snapshots and per-call effect annotations from an independent application-owned observer.

The adapter does **not** retain full prompts, credentials, error messages, or raw model transcripts.

### Independent state/effect observation

Provide both callbacks on the per-run context when you want effect evidence:

```python
from copy import deepcopy
from ghostcap_v06.pydantic_ai_adapter import PydanticAITraceContext

state = {"orders": {"ORD-100": {"status": "paid"}}}

def snapshot():
    # Read authoritative application state; return a JSON-compatible object.
    return deepcopy(state)

def observe(tool, arguments, before, after, result):
    order_id = arguments["order_id"]
    old = before["orders"][order_id]["status"]
    new = after["orders"][order_id]["status"]
    if old == new:
        return []
    return [{"path": f"orders.{order_id}.status", "before": old, "after": new}]

run_context = PydanticAITraceContext(
    state_snapshot=snapshot,
    effect_observer=observe,
)
```

Both callbacks must be supplied together. The snapshot is captured before tool execution and again when the tool result is finalized, including a preflight refusal or a tool exception that may have partially committed. The observer receives the tool name, recorded arguments, before/after snapshots and sanitized result. It must derive effects from the independent state source—not from the tool's self-reported output.

The lifecycle wrapper also records a tool result when execution is interrupted by a `BaseException` such as task cancellation, then re-raises the original interruption. If the tool partially committed before cancellation, the configured observer may capture that state delta; if observation is unavailable, effects remain unknown.

An explicit `effects: []` means no changes were observed within the observer's declared scope. Missing snapshots, `None` results, or observer errors leave the annotation unknown; they are not converted into an empty list. Instrumentation diagnostics are stored in `instrumentation_errors` and do not replace a completed business result.

The adapter detects overlapping tool-execution windows within the same run context. When calls overlap, effect annotations for all overlapping calls are omitted rather than assigning the combined state delta to one call. This prevents a concurrent write from being presented as a per-call observation. If per-call attribution is required, serialize writes to the observed state or use an invocation-keyed transaction/audit log. This detector cannot see writes from other processes or uninstrumented code; the application's observer must account for those separately.

A contract requiring `forbidden_effect_paths` can pass its effect-coverage check only when every tool result has valid observer annotations and no forbidden path was observed. The conclusion is limited to the resources and observation window covered by your snapshot/observer; it does not prove that email, payment, queues, webhooks, or other systems were unchanged.

## Coverage limits

- The adapter wraps Pydantic AI's complete function-tool execution lifecycle with `wrap_tool_execute`, including the framework's before/after hooks and error-recovery path. Hosted/native tools and tools executed outside this Pydantic AI lifecycle are not covered.
- Visibility means a `ToolReturnPart` was present in the message list at the `before_model_request` hook. It does not prove the model relied on it, and later hooks or provider serialization could still transform the request.
- JSON-compatible results are preserved; non-object values are wrapped under `value`. Non-JSON result types receive a type marker and a diagnostic; exact result assertions are unavailable.
- Effects and external provider state are not independently observed by this adapter.
- The in-memory recorder is run-scoped, not durable, multi-process, or restart-safe.

## Tests

```bash
python -m pip install ".[pydantic-ai]"
python -m unittest discover -s tests -p "test_ghostcap_v06_pydantic_ai_adapter.py" -v
```

CI runs the deterministic adapter tests on Python 3.11 and 3.12, including structured array-result serialization. The tests use Pydantic AI's `FunctionModel`; no API key, network inference, or provider call is required.
