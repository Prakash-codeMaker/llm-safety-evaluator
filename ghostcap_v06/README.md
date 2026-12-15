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
- The recorder is an in-memory instrumentation helper. The host application remains responsible for authentic snapshots, effect capture, persistence, retention, access control, and integration with its model runtime.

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
