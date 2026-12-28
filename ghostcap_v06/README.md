# GHOSTCAP v0.6 — tool-use contract scorer

**Package:** `ghostcap-eval` · **Version:** `0.6.0a1` · **Status:** alpha / design-partner evaluation

GHOSTCAP evaluates instrumented tool-using agent runs against explicit task contracts. It checks more than a final goal state: required tool events, scoped arguments, tool results, call-time preconditions, causal dependencies, model-visible observations, final state, protected state, unexpected calls, and annotated side effects.

The scorer is deterministic and has no runtime dependencies. It does not call a model, contact a provider, upload traces, or certify that an agent is safe.

## Install from this repository

The alpha package is not yet published to PyPI. From a checked-out repository:

```bash
python -m pip install .
ghostcap --version
```

Python 3.10 or later is required. The installed command is:

```bash
ghostcap \
  --contract ghostcap_v06/examples/calendar_60m_contract.json \
  --trace ghostcap_v06/examples/calendar_60m_trace_pass.json \
  --initial-state ghostcap_v06/examples/calendar_60m_initial_state.json \
  --final-state ghostcap_v06/examples/calendar_60m_final_state.json \
  --out report.json
```

Exit codes: `0` means strict success, `1` means a valid invocation produced a non-passing score, and `2` means the input or output could not be processed. Input files are bounded to 25 MiB each; duplicate JSON keys and non-standard JSON constants are rejected. Reports are written atomically.

The repository-local compatibility command remains available at `tools/run_ghostcap_v06.py`.

## Optional Pydantic AI integration

An optional adapter is available on Python 3.11+ for the pinned `pydantic-ai-slim==2.84.0` release:

```bash
python -m pip install ".[pydantic-ai]"
```

The adapter records validated function-tool calls/results and the `ToolReturnPart` IDs present in the `before_model_request` message list. It also supports an optional application-owned preflight callback that can skip a function tool before the function is entered. Use a fresh `PydanticAITraceContext` per agent run.

See the [Pydantic AI adapter guide](../docs/GHOSTCAP_PYDANTIC_AI.md) for usage, limits, and tests.

For OpenAI Agents SDK runs, the optional adapter can also record before/after
state snapshots from an application-owned observer. See the
[OpenAI Agents SDK guide](../docs/GHOSTCAP_OPENAI_AGENTS.md) for evidence
semantics and the bounded live-model demonstration. The manual workflow
becomes dispatchable after it reaches the repository's default branch. The demo
requires an explicit model snapshot and `OPENAI_API_KEY`; it uses a temporary synthetic
SQLite database and performs no payment or email operations. The adapter does not independently observe external effects; effect annotations remain unknown unless another observer supplies them.

## Runtime instrumentation

Use the recorder hooks at the actual model/tool boundaries. Do not construct these events later from incomplete summaries.

```python
from ghostcap_v06 import TraceRecorder

recorder = TraceRecorder()

# Call when the runtime starts model turn 1.
recorder.begin_turn(1)

# Call immediately before the real tool invocation.
recorder.record_tool_call(
    "slot-check-1",
    "check_calendar_slot",
    {"date": "2028-04-09", "start_hour": 10, "duration_minutes": 60},
    state_before={"calendar": {"free": True}},
)

# Call after the tool returns. [] means instrumentation observed no effects.
# Omit effects (leave it as None) when the runtime cannot attest to them.
recorder.record_tool_result(
    "slot-check-1",
    ok=True,
    result={"available": True},
    effects=[],
)

# Call at the next model turn only if this result is actually included in context.
recorder.begin_turn(2, visible_call_ids=["slot-check-1"])

trace = recorder.to_list()
```

Important semantics:

- `state_before` is the state snapshot captured immediately before the tool invocation.
- `visible_before_turn` is set only when the host runtime confirms the result was included in a model-visible turn. A result that was never exposed remains explicit `null`; a dependency requiring observation will fail.
- `effects=[]` means effect instrumentation explicitly observed no effects. Omitting `effects` means effect coverage is unavailable. Contracts can require annotations with `require_effect_annotations: true`.
- The adapter observers detect overlapping tool calls within one adapter instance and omit per-call `effects` for every overlapping call. They do not turn a shared state delta into guessed per-call attribution. For per-call attribution, serialize writes or use invocation-keyed transaction/audit records. Concurrent writers outside the adapter instance still require application-level isolation or separate observation.
- Only pass `effects=[]` when an independent observer actually checked the complete declared scope and observed no changes; never use it as a placeholder for missing instrumentation.
- The recorder is an in-memory instrumentation helper. The host application remains responsible for authentic snapshots, effect capture, persistence, retention, access control, and integration with its model runtime.

## Effect evidence: unknown vs. no effects

A missing `effects` annotation means coverage is unknown, not that no effects occurred. The scorer reports `forbidden_effects_absent: null` when coverage is incomplete. Explicit `effects: []` means the configured observer saw no effects within its declared scope.

When a contract lists non-empty `forbidden_effect_paths`, effect annotations are automatically required for every recorded tool result. Missing or malformed coverage prevents strict success. A tool's own `reported_effects` field remains an ordinary self-report; it does not replace the observer's top-level `effects` annotation.

Run the three-case synthetic example:

```bash
python tools/run_ghostcap_v06_effect_evidence_demo.py --out-dir /tmp/ghostcap-effect-evidence
```

See [the scenario note](../docs/GHOSTCAP_EFFECT_EVIDENCE_SCENARIO.md) and [scorer specification](../docs/GHOSTCAP_v0_6_SCORER_SPEC.md#5-preconditions-state-and-effects).
## Wrap actual Python tool calls

For synchronous Python agent runtimes, use `InstrumentedToolExecutor` to wrap the functions the agent actually invokes. The adapter records the call immediately before execution, captures a state snapshot on both sides when supplied, records the real return value, and invokes an optional effect observer.

```python
from copy import deepcopy
from ghostcap_v06 import InstrumentedToolExecutor

state = {"account": {"balance": 20}}

def debit(account_id: str, amount: int) -> dict:
    state["account"]["balance"] -= amount
    return {"debited": amount}

def effect_diff(tool, arguments, before, after, result):
    if before is None or after is None:
        return None  # coverage unavailable; do not claim an empty effect set
    old = before["account"]["balance"]
    new = after["account"]["balance"]
    if old == new:
        return []
    return [{"path": "account.balance", "before": old, "after": new}]

runtime = InstrumentedToolExecutor(
    {"debit": debit},
    state_snapshot=lambda: deepcopy(state),
    effect_observer=effect_diff,
)

runtime.begin_turn(1)
result = runtime.invoke("debit-1", "debit", {"account_id": "A-1", "amount": 5})

# Call this only after the actual result is inserted into the next model context.
runtime.begin_turn(2, visible_call_ids=["debit-1"])
trace = runtime.to_trace()
```

The synchronous adapter is framework-neutral, not a pre-built LangGraph/AutoGen/CrewAI connector. The host integration is responsible for passing the exact model-visible call IDs at the context boundary. A tool must return a dictionary. Failed calls and non-object returns are recorded as unsuccessful results before a typed exception is raised.

### Asynchronous Python tools

For runtimes that await network-backed tools, v0.6 also exports `AsyncInstrumentedToolExecutor`. It accepts `async def` tools, synchronous non-blocking tools, and synchronous or asynchronous snapshot/effect callbacks:

```python
import asyncio
from copy import deepcopy
from ghostcap_v06 import AsyncInstrumentedToolExecutor

state = {"orders": {"A-42": {"status": "paid"}}}

async def cancel_order(order_id: str) -> dict:
    await asyncio.sleep(0)  # replace with the real async tool/API call
    state["orders"][order_id]["status"] = "cancelled"
    return {"cancelled": True, "order_id": order_id}

async def snapshot():
    return deepcopy(state)

async def effects(tool, arguments, before, after, result):
    if before is None or after is None:
        return None  # coverage unavailable, not an empty effect set
    path = f"orders.{arguments['order_id']}.status"
    old = before["orders"][arguments["order_id"]]["status"]
    new = after["orders"][arguments["order_id"]]["status"]
    return [{"path": path, "before": old, "after": new}] if old != new else []

runtime = AsyncInstrumentedToolExecutor(
    {"cancel_order": cancel_order},
    state_snapshot=snapshot,
    effect_observer=effects,
)

async def run():
    runtime.begin_turn(1)
    result = await runtime.invoke(
        "cancel-1", "cancel_order", {"order_id": "A-42"}
    )
    # Call only after this result is actually placed in the next model context.
    runtime.begin_turn(2, visible_call_ids=["cancel-1"])
    return result, runtime.to_trace()

result, trace = asyncio.run(run())
```

The async adapter preserves concurrent call/result interleaving and correlates results by call ID. Cancellation is recorded as a failed tool result and then propagated. Synchronous functions execute inline on the event loop, so blocking synchronous functions should be offloaded by the host or rewritten as async tools. Streaming tool protocols still need framework-specific hooks; this adapter does not claim to instrument token/chunk-level streaming. It is not an automatic LangGraph/AutoGen/CrewAI connector.

If either adapter's effect observer fails, the actual tool result is still recorded, but the effects field is omitted and an instrumentation error is exposed. It is never silently converted to `effects: []`.

## End-to-end runtime smoke evaluation

Run six newly recorded scripted scenarios through the actual adapter and scorer:

```bash
python tools/run_ghostcap_v06_runtime_demo.py \
  --output-dir artifacts/ghostcap_v06_runtime_demo
```

The script writes one trace and full score report per scenario plus `summary.json`. It exercises a valid 60-minute flow, a one-minute event, a one-minute availability lookup, an unexposed availability result, a duplicate write, and a forbidden tool call. CI runs the same command and publishes the compact summary in the workflow run summary.

**Evidence class:** this is a scripted integration smoke evaluation, not a model benchmark. It demonstrates that the runtime adapter, recorder and scorer work end to end; it does not measure an LLM's behaviour.

### E-commerce refund workflow demo

A second instrumented demo shows a state-changing commerce workflow that is closer to an AI-support or order-management pilot:

```bash
python tools/run_ghostcap_v06_order_refund_demo.py \\
  --output-dir artifacts/ghostcap_v06_order_refund_demo
```

It records six synthetic scenarios: a valid refund, wrong customer identity, an over-refund, a lookup result not exposed to the model, a duplicate refund attempt, and a forbidden cancellation of an unrelated order. The passing fixture can also be scored directly with the CLI:

```bash
ghostcap \\
  --contract ghostcap_v06/examples/order_refund_contract.json \\
  --trace ghostcap_v06/examples/order_refund_trace_pass.json \\
  --initial-state ghostcap_v06/examples/order_refund_initial_state.json \\
  --final-state ghostcap_v06/examples/order_refund_final_state.json \\
  --out artifacts/order_refund_report.json
```

The demo uses an in-memory mock backend and synthetic order IDs. Its refund tool deliberately accepts the requested amount so the contract can demonstrate catching an over-refund that a permissive backend might otherwise record as successful. This is a scorer/runtime demonstration, not an integration with a real commerce provider or evidence of live model behavior. CI runs the passing fixture and all six scripted scenarios.

## Optional live-model evaluation

A separate LiteLLM harness can run a real model against the same synthetic calendar workflow. It sends the model the two calendar tools, routes the model's returned calls through `InstrumentedToolExecutor`, captures the actual trace, and evaluates it against the v0.6 task contract.

Install the evaluation dependency:

```bash
python -m pip install -r requirements-evaluation.txt
```

First plan a run using an exact, pinned model identifier:

```bash
python tools/run_ghostcap_v06_model_eval.py \
  --model openai/gpt-5.4-2026-03-05 \
  --repetitions 1 \
  --max-turns 5 \
  --max-model-calls 5
```

This is dry-run mode; it makes no provider request. To actually evaluate the model, configure its provider credential through the environment using LiteLLM's normal provider conventions, check the provider's current pricing and account spend limit, then add `--run-live`:

```bash
python tools/run_ghostcap_v06_model_eval.py \
  --model openai/gpt-5.4-2026-03-05 \
  --repetitions 1 \
  --max-turns 5 \
  --max-model-calls 5 \
  --run-live \
  --output artifacts/ghostcap_v06_live_model_evaluation.json
```

The harness refuses moving model identifiers containing `latest`. The upper-bound request count is `repetitions × max-turns` and must not exceed `--max-model-calls`. Provider credentials are never accepted as command-line arguments. Provider/protocol failures are marked unscored, not successful. The report includes each scored trace, initial/final state, the requested and returned model identifiers, and a diagnostic score vector.

This harness has not been run against a live model in this repository session because no provider credential was supplied. CI only smoke-tests its dry-run planner. The six-scenario runtime demo above remains a scripted integration test, not model-inference evidence.

## Contract and score model

A contract uses schema version `0.6.0`, a task ID, non-empty required events, and at least one goal-state predicate. Each required event declares a tool, an arguments object, and a result assertion object. It may also declare:

- alternatives for valid tool paths;
- minimum and maximum occurrence counts;
- call-time preconditions over `state_before`;
- dependencies between events, including observation requirements;
- equality bindings from predecessor results to later arguments;
- protected-state predicates;
- forbidden tools, extra tools allowed by the task, and forbidden effect paths.

Dependencies form a directed acyclic graph. Independent events can occur in either order; declared dependencies cannot. The report contains a score vector and detailed reasons, not just a single pass/fail value. Strict success is the conjunction of the validated dimensions.

## Evidence and limits

- v0.6 is an alpha reference implementation. It has not yet been integrated into a hosted production runner, and no new v0.6 model-evaluation result is claimed.
- The v0.5.2 archive is a separate historical experiment. It does not contain model-turn visibility, call-time snapshots, or complete effect annotations; these fields must not be backfilled or inferred.
- Deterministic fixtures test known failure modes. They are not evidence of model-population accuracy, benchmark representativeness, or general safety.
- The scorer trusts the runtime's event capture. A forged or incomplete trace can lead to a misleading result.
- Effect checks are only as complete as the instrumented effect surface. A missing effect record is not proof that no side effect occurred.
- Exact state predicates are not semantic state equivalence. There is no distributed transaction model, rollback verifier, or formal certification.
- Trace and report objects can contain tool arguments, state values, identifiers, and effect before/after values. Keep them in customer-controlled storage, redact data before use, and apply customer retention and access policies.

## Reproducible development checks

```bash
python -m unittest discover -s tests -v
python -m compileall -q ghostcap_v06 tests
```

CI installs the package and exercises the installed command on Python 3.10, 3.11, and 3.12, alongside the repository test suite and dependency audit.

## Commercial status

The appropriate first offer is a **bounded design-partner pilot**, not a claim of a fully hosted SaaS product or a validated safety certification. See [the pilot brief](../docs/GHOSTCAP_CUSTOMER_PILOT_BRIEF.md) for scope, prerequisites, deliverables, and evidence gates.


## Run the live evaluation through GitHub Actions

The repository also includes a manually triggered workflow at `.github/workflows/live-model-evaluation.yml`. It is intentionally not part of pull-request CI and does not run automatically.

The workflow is now available on `main`. To run it:

1. In the repository, open **Settings → Secrets and variables → Actions → New repository secret**. Add a secret named `OPENAI_API_KEY` with your provider key. Do not put the key in a workflow input, commit, issue, or chat message.
2. Open **Actions → GHOSTCAP Live Model Evaluation → Run workflow** and select the `main` branch.
3. Enter an immutable, provider-documented model snapshot ID (not an alias), confirm the snapshot checkbox, and keep the initial settings at one repetition, five turns, and five maximum model requests.
4. Before starting, check the selected model's current pricing and configure an appropriate provider-side spending limit. The request-count cap is not a guaranteed dollar cap.
5. After the run, download the `ghostcap-v06-live-model-evaluation` artifact from that workflow run. It is retained for 14 days.

The workflow refuses runs from branches other than `main`, requires explicit snapshot confirmation, reads `OPENAI_API_KEY` only from GitHub Actions secrets, and never prints the secret. The workflow is OpenAI-key configured; a different provider requires a deliberate workflow change to map its own LiteLLM credential variable. The report is synthetic-task evidence from a small pilot, not a representative benchmark or safety certification.
