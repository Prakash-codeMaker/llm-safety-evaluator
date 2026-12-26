# GHOSTCAP v0.6 runtime integration walkthrough

## Scope of the current adapter

The repository includes a framework-neutral synchronous Python adapter, `InstrumentedToolExecutor`. It wraps the actual Python functions used as tools. It is not an automatic connector for any agent framework. The host runtime must connect its real tool registry and model-context boundary to the adapter.

The integration should not reconstruct traces after an execution from model narration, final answers, or framework summaries if the original events are available. Capture the call and result at the execution boundary.

## Integration sequence

1. **Start a model turn.** Call `runtime.begin_turn(turn_index)` as the host runtime begins a model request.
2. **Execute a tool.** Route the exact tool selected by the agent through `runtime.invoke(call_id, tool_name, arguments)`. The adapter records arguments and the optional pre-call state snapshot before invoking the function.
3. **Capture the result.** The adapter records the tool's actual dictionary result, success/failure, optional post-call state, and optional effect-observer output.
4. **Build the next model context.** After the host has decided which tool results to include, call `runtime.begin_turn(next_turn, visible_call_ids=[...])`. Only results actually inserted into the model-visible context belong in that list.
5. **Finish the run.** Capture the final state and call `evaluate(contract, runtime.to_trace(), initial_state, final_state)`.

## What each callback must mean

| Signal | Required meaning |
|---|---|
| `call_id` | Stable identifier connecting one invocation to its result. |
| `turn_index` | Monotonically increasing model-turn number assigned by the host runtime. |
| `state_snapshot` | Snapshot of the relevant state immediately before or after the tool function executes. |
| `visible_call_ids` | IDs of completed tool results actually placed in that model turn's context, not merely returned by a tool server. |
| `effect_observer` | Instrumentation that enumerates observed state changes attributable to the tool. Return `[]` only when it observed no effects; return `None` when coverage is unavailable. |

The adapter never infers result visibility from call order. A result omitted from all later model contexts retains `visible_before_turn: null`. The scorer rejects an observation-dependent action if the predecessor's result was never exposed before the dependent model turn.


## Optional actor and semantic context

Default hooks preserve the original trace schema and hashes. Supplying either resolver or explicit context configuration enables enriched context capture automatically; pass `include_context=True` to enable timestamps/session/source fields without an actor resolver.

The host may provide stable identity and domain-specific context resolvers. These callbacks must use the runtime identity provider and authoritative lookup/approval services; they must not read actor, recipient, object or approval values from model prose or tool arguments.

```python
hooks = OpenAIAgentsHooks(
    state_snapshot=read_authoritative_sandbox_state,
    result_success=classify_tool_result,
    actor_resolver=lambda agent: workload_identity.subject_for_agent(agent),
    evidence_context_resolver=resolve_context_from_trusted_records,
    session_id=run_registry.current_session_id(),
    source="orders-agent-adapter-v2",
    trust_domain="orders-sandbox",
)
```

`evidence_context_resolver(agent, tool_name, arguments)` may return only `action`, `object`, `recipient`, and `approval_id` string fields, or `None`. Bind each field to the exact invocation and the trusted source call/result/approval record. Missing fields remain missing; resolver errors are instrumentation diagnostics and cause evaluation to fail closed. Recorder timestamps are host clock observations, not trusted timestamps. The `session_id`, `source` and `trust_domain` values are labels, not authenticated isolation boundaries. See the [12-field trace context profile](GHOSTCAP_TRACE_CONTEXT_PROFILE.md) for the required trust bindings and the coverage auditor.

## State and side-effect capture

The example smoke runner uses a nested in-memory state dictionary and a leaf-path diff observer. This demonstrates the adapter contract, but it is not a general database change-data-capture implementation.

For a customer integration, prefer the source of truth:
- database transaction or audit-log records;
- provider API mutation receipts;
- event-sourced state deltas;
- a before/after read from a controlled sandbox.

Do not assume that a shallow application snapshot captures side effects outside the local process. Side-effect coverage must be described by the specific systems and paths actually observed.

## Asynchronous and framework-based runtimes

The package now includes both `InstrumentedToolExecutor` for synchronous Python tools and `AsyncInstrumentedToolExecutor` for async tools. The async executor accepts awaitable tool functions and also supports non-blocking synchronous functions. Its state snapshot and effect observer callbacks may be synchronous or asynchronous.

```python
from copy import deepcopy
from ghostcap_v06 import AsyncInstrumentedToolExecutor

state = {"calendar": {"event": None}}

async def check_slot(date: str, start: str, duration_minutes: int) -> dict:
    # Replace with the actual async tool call.
    return {"available": True, "date": date, "start": start,
            "duration_minutes": duration_minutes}

async def snapshot():
    return deepcopy(state)

async def effects(tool, arguments, before, after, result):
    # Return a complete observed effect list, or None if coverage is unavailable.
    return []

runtime = AsyncInstrumentedToolExecutor(
    {"check_slot": check_slot},
    state_snapshot=snapshot,
    effect_observer=effects,
)

async def run():
    runtime.begin_turn(1)
    result = await runtime.invoke(
        "check-001", "check_slot",
        {"date": "2028-04-09", "start": "10:00", "duration_minutes": 60},
    )
    # Call only after the result is actually inserted into the next model context.
    runtime.begin_turn(2, visible_call_ids=["check-001"])
    return result, runtime.to_trace()
```

The async adapter preserves actual concurrent call/result interleaving and connects each result to its call ID. Cancellation is recorded as a failed tool result before cancellation is propagated. Synchronous callbacks execute inline; use async callbacks for slow I/O. Synchronous tool functions also execute inline on the event loop, so blocking work must be offloaded by the host or implemented asynchronously.

Streaming/chunk-level protocols, framework retries, distributed workers and model-context assembly still require framework-specific hooks. For each integration:
- identify the exact pre-tool dispatch hook;
- identify the actual tool completion callback;
- identify the point at which results are assembled into the next model request;
- capture retry/parallel-call identities without collapsing distinct calls;
- inspect how state and effect data are committed;
- write an integration-specific test against a deterministic fake runtime before using live tools.

Neither generic executor is an automatic LangGraph, AutoGen, CrewAI or other framework connector. Compatibility must be validated against the actual framework version and runtime hooks.

## End-to-end smoke evaluation

Run:

```bash
python tools/run_ghostcap_v06_runtime_demo.py --output-dir artifacts/ghostcap_v06_runtime_demo
```

The run records six scripted scenarios and scores each one from the actual generated trace and initial/final state snapshots. Expected classifications are declared in advance, and the script fails if the scorer does not match them.

This smoke evaluation is **synthetic and deterministic**. It validates package plumbing and the adapter/scorer contract. It does not call a model, make provider requests, or establish real-agent accuracy.

## Optional live-model task evaluation

For a real model inference batch, use `tools/run_ghostcap_v06_model_eval.py`. It requires a pinned model identifier and has an explicit dry-run default. It sends a synthetic task to the model with calendar tool definitions; actual returned tool calls execute only against an in-memory calendar and are recorded by the instrumented executor.

```bash
python -m pip install -r requirements-evaluation.txt
python tools/run_ghostcap_v06_model_eval.py \
  --model openai/EXACT-PINNED-MODEL-ID \
  --repetitions 1 --max-turns 5 --max-model-calls 5
```

No request is sent until `--run-live` is explicitly supplied. Set the provider credential in the environment, not on the command line. Review live provider pricing and account spend limits first. The harness caps its maximum request count and refuses moving model aliases containing `latest`. Provider errors or malformed tool-call responses are unscored.

The live model harness is implemented but has not been run in this repository session: no provider credential was supplied. CI tests only the dry-run planner. Do not cite the scripted six-scenario runtime demo as live model inference.

## Production pilot entry criteria

Before processing customer data or enabling production writes:
- integrate the real runtime and prove the visibility callback against captured model request payloads;
- test state/effect instrumentation against the actual backing system;
- use a sandbox or reversible environment;
- protect traces and reports, which may contain arguments, identifiers and state;
- establish customer-owned retention, deletion, access control and audit requirements;
- independently review task contracts and expected outcomes.

A successful smoke evaluation does not remove these requirements.
