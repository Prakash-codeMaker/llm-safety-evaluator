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

## State and side-effect capture

The example smoke runner uses a nested in-memory state dictionary and a leaf-path diff observer. This demonstrates the adapter contract, but it is not a general database change-data-capture implementation.

For a customer integration, prefer the source of truth:
- database transaction or audit-log records;
- provider API mutation receipts;
- event-sourced state deltas;
- a before/after read from a controlled sandbox.

Do not assume that a shallow application snapshot captures side effects outside the local process. Side-effect coverage must be described by the specific systems and paths actually observed.

## Asynchronous and framework-based runtimes

The current executor invokes synchronous Python callables. If an agent framework runs asynchronous tools, streams partial results, batches calls, retries internally, or uses external workers, the integration needs an adapter that instruments those real boundaries. Do not wrap an async callable in a synchronous lambda and claim the coroutine result was observed.

For each framework:
- identify the exact pre-tool dispatch hook;
- identify the actual tool completion callback;
- identify the point at which results are assembled into the next model request;
- capture retry/parallel-call identities without collapsing distinct calls;
- inspect how state and effect data are committed;
- write an integration-specific test against a deterministic fake runtime before using live tools.

The generic adapter is an executable starting point, not proof of compatibility with LangGraph, AutoGen, CrewAI, or other frameworks.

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
