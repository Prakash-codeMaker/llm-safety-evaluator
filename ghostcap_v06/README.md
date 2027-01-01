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
ghostcap --version
```

The checked-in calendar JSON is a schema/trace example, not a signed runtime capture. Because its tool results do not contain keyed effect receipts, evaluating it against a contract with `forbidden_effect_paths` must fail closed with exit code `1`. This is intentional: a static `effects: []` or an omitted annotation cannot prove that an independent observer saw no side effects.

For an actual strict pass, capture the run with `InstrumentedToolExecutor` or `AsyncInstrumentedToolExecutor`, configure the observer's signing key, persist the resulting trace without the key, and evaluate it with the same key supplied out of band:

```bash
export GHOSTCAP_EFFECT_ATTESTATION_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
# Configure the trusted runtime observer with the decoded key, then evaluate
# its signed trace using the CLI. Never save this variable in the trace/artifact.
ghostcap \
  --contract path/to/contract.json \
  --trace path/to/signed-trace.json \
  --initial-state path/to/initial-state.json \
  --final-state path/to/final-state.json \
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
- `effects=[]` is only an observer claim; by itself it is not trusted evidence. If `require_effect_annotations: true` or `forbidden_effect_paths` is present, every tool result must also carry a valid keyed `effect_attestation`. Missing or invalid receipts make effect absence unknown and prevent strict success.
- `TraceRecorder` is an in-memory capture helper and does not sign receipts by itself. For effect checks that must pass strict evaluation, use an instrumented executor with a signing key or have the trusted observer create a receipt. The host remains responsible for authentic snapshots, effect capture, persistence, retention, access control, and integration with its model runtime.

## Authenticated effect evidence

A caller-controlled JSON field such as `effects: []` cannot prove that an observer ran. The scorer therefore accepts effect coverage only when each tool result includes an HMAC-SHA256 receipt that verifies against a key supplied separately to the scorer.

Configure the same high-entropy secret at the trusted observer and verifier. Use at least 32 random bytes; for the CLI, set `GHOSTCAP_EFFECT_ATTESTATION_KEY` to its 64-character hexadecimal representation. Never put this key in a trace, model prompt, tool arguments, source control, or public artifact.

```python
import os
from ghostcap_v06 import InstrumentedToolExecutor, evaluate

# The secret is loaded from a protected runtime setting, not from the trace.
effect_key = bytes.fromhex(os.environ["GHOSTCAP_EFFECT_ATTESTATION_KEY"])

runtime = InstrumentedToolExecutor(
    tools,
    state_snapshot=state_snapshot,
    effect_observer=effect_observer,
    effect_attestation_key=effect_key,
)
# ...record the actual model/tool run...
report = evaluate(
    contract,
    runtime.to_trace(),
    initial_state,
    final_state,
    effect_attestation_key=effect_key,
)
```

The receipt binds the call ID, tool name, arguments, result, observed effects and before/after snapshot digests. Editing the call/result or replacing a non-empty effect list with `[]` invalidates the signature. The key must remain outside the trace and outside the trust domain of an untrusted model/tool caller. HMAC provides keyed integrity, not independent proof against compromise of the observer process or leakage of the secret; for stronger isolation, run the observer in a separately controlled service and protect/rotate its signing key. The scorer deliberately fails closed when effect evidence is required but no verification key or valid receipt is available.

## Standalone capture ledger and independent observers

The optional capture service is installed with:

```bash
python -m pip install ".[capture-service]"
```

The service stores an append-only event stream, derives model-result visibility from captured model-input events, seals the trace with an Ed25519 capture-ledger signature, and permits one-time consumption. Before scoring, verify the sealed envelope using a capture public key pinned outside the evidence bundle:

```python
from ghostcap_v06.capture_service import CaptureServiceClient

client = CaptureServiceClient(
    "https://capture.example.internal",
    bearer_token=load_capture_service_token(),
)
report = client.consume_and_score(
    run_id,
    initial_state,
    final_state,
    trusted_capture_public_keys={
        "capture-ledger-prod-v1": load_capture_ledger_public_key(),
    },
    trusted_observer_public_keys={
        "orders-db-observer-v1": load_orders_observer_public_key(),
    },
)
```

The capture-ledger signature proves that the returned contract and trace match the sealed bytes. It does **not** prove that the caller supplied complete or truthful side-effect observations. The `consume_and_score` path requires an `effect_observer_receipt` for every tool result when effect coverage is part of the contract; it never falls back to the local HMAC receipt mode. The ordinary in-process `evaluate()` API retains HMAC support for backward-compatible local instrumentation. Independent strict effect coverage in the capture-service path uses a receipt signed by a separately trusted observer. The receipt binds the run ID, call ID, tool, argument and result digests, observed effects, before/after state digests, and an explicit coverage declaration. GHOSTCAP accepts the receipt only when its key ID is present in the externally configured observer public-key map. An invalid, missing, replayed, or untrusted receipt leaves effect absence unknown and prevents strict success.

Keep the capture-ledger signing key and observer signing key in separate trust domains. The agent/tool caller must not have access to the observer private key. Configure the observer to read the authoritative system of record (for example, database audit/CDC records or provider mutation receipts); do not sign an effect list derived only from tool narration or caller-supplied JSON. The capture service itself preserves and seals receipts but does not manufacture observer evidence.

The repository test `tests/test_ghostcap_capture_service.py` exercises this path against a controlled SQLite orders database with trigger-maintained audit rows. It is a reproducible integration test, not a deployed independent-observer service, production database integration, customer pilot, or live commerce provider result.

## MCP tools/call exchange parsing

The MCP boundary parser accepts one JSON-RPC 2.0 tools/call request and its matching response:

```python
from ghostcap_v06 import parse_mcp_tool_exchange

report = parse_mcp_tool_exchange(
    request_message,
    response_message,  # pass None for a lost/timeout response
    server_id="configured-server-identity",
)
exchange = report.exchange
```

A lost response is classified UNKNOWN because the tool may already have run. A JSON-RPC error, an MCP tool-reported error, an input-required response, and an unrecognized future result type are kept distinct. The parser does not treat server annotations or returned text as proof of a real effect, and does not automatically retry.

This is currently a parser for captured exchanges, not a transparent network proxy, MCP server wrapper or complete authenticated transport integration. Server identity must come from trusted transport configuration out of band. Actual effects still require a separate authoritative observer adapter.

## OpenInference and OTLP trace import

GHOSTCAP can import OpenInference TOOL spans from flat span exports or OTLP JSON. It preserves trace/span/parent IDs, tool-call IDs, tool names, parsed JSON arguments when valid, raw input/output values, status and the LLM input spans that report a matching tool result as visible.

```python
from ghostcap_v06 import import_openinference_spans

report = import_openinference_spans(otlp_or_flat_export)
for execution in report.tool_executions:
    print(execution.tool_call_id, execution.tool_name, execution.status)
```

This is **agent-execution telemetry, not system-of-record evidence**. The importer always reports capture completeness as unknown and does not create effect-observer receipts, prove a state change, prove that no state change happened, or authorize a strict PASS. Missing tool spans for model-requested calls are reported as import issues. Arguments that are missing, oversized, malformed or not strict JSON are not guessed. A model-requested argument is never substituted for the actual tool input.

OpenInference conventions define TOOL spans and correlate model tool calls and results with `tool_call.id` and `message.tool_call_id`; see the [semantic conventions](https://openinf.dev/spec/attributes/semantic-conventions.html) and [span kinds](https://openinf.dev/spec/general/span-kinds.html). For MCP interception, see the [MCP tools specification](https://modelcontextprotocol.io/specification/2026-07-28/server/tools). These standards describe execution and protocol boundaries, not authoritative side-effect verification.

## Provider-neutral observer adapter contract

The general-purpose adapter foundation defines a common run/call/finalize lifecycle and immutable capability descriptors for independently observing systems of record. Adapter capabilities declare the exact effect scope, evidence modes, consistency model, completeness basis and limitations. These declarations help the verifier reject unsupported requirements; they are not proof by themselves and never replace signed receipts or trusted key configuration.

The PostgreSQL client now advertises its actual bounded scope, public.orders.*, through this contract. No other production source adapter is claimed yet.

See the [general-purpose agent verification architecture](../docs/GENERAL_PURPOSE_AGENT_VERIFICATION.md) and [production readiness gates](../docs/PRODUCTION_READINESS_GATES.md) for the intended instrumentation, source-adapter, security, reliability and release acceptance criteria.

## Separate PostgreSQL observer sandbox

For a bounded database-backed example, GHOSTCAP now includes a separate-process PostgreSQL observer. It uses a read-only PostgreSQL identity to reconcile before/after state against trigger-maintained audit rows, then signs the result with a distinct Ed25519 key. The sandbox integration test runs against an ephemeral PostgreSQL 16 service container and uses synthetic order data.

See [the PostgreSQL observer sandbox guide](../docs/POSTGRES_OBSERVER_SANDBOX.md) for the trust model, two-phase checkpoint protocol, supported schema, CI evidence, and deployment limitations. The adapter covers only the declared `public.orders.*` effect surface; it is not a generic CDC implementation or a live payment-provider integration.

### Final-state provenance in capture-service scoring

In the standalone capture-service path, the scorer also compares the caller-supplied final-state subtree named by the last verified observer receipt's signed `coverage.state_path` against its signed `state_after_sha256`. For the PostgreSQL orders observer, this path is `orders`. A mismatch, missing receipt, or unverified receipt makes `final_state_provenance_verified` false and forces `strict_success` false. This authenticates only the observer's declared state scope, not arbitrary application state.

## Wrap actual Python tool calls

For synchronous Python agent runtimes, use `InstrumentedToolExecutor` to wrap the functions the agent actually invokes. The adapter records the call immediately before execution, captures a state snapshot on both sides when supplied, records the real return value, and invokes an optional effect observer.

```python
import os
from copy import deepcopy
from ghostcap_v06 import InstrumentedToolExecutor, evaluate

effect_key = bytes.fromhex(os.environ["GHOSTCAP_EFFECT_ATTESTATION_KEY"])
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
    effect_attestation_key=effect_key,
)

runtime.begin_turn(1)
result = runtime.invoke("debit-1", "debit", {"account_id": "A-1", "amount": 5})

# Call this only after the actual result is inserted into the next model context.
runtime.begin_turn(2, visible_call_ids=["debit-1"])
trace = runtime.to_trace()
report = evaluate(
    contract, trace, initial_state, state,
    effect_attestation_key=effect_key,
)
```

The synchronous adapter is framework-neutral, not a pre-built LangGraph/AutoGen/CrewAI connector. The host integration is responsible for passing the exact model-visible call IDs at the context boundary. A tool must return a dictionary. Failed calls and non-object returns are recorded as unsuccessful results before a typed exception is raised.

### Asynchronous Python tools

For runtimes that await network-backed tools, v0.6 also exports `AsyncInstrumentedToolExecutor`. It accepts `async def` tools, synchronous non-blocking tools, and synchronous or asynchronous snapshot/effect callbacks:

```python
import asyncio
import os
from copy import deepcopy
from ghostcap_v06 import AsyncInstrumentedToolExecutor, evaluate

effect_key = bytes.fromhex(os.environ["GHOSTCAP_EFFECT_ATTESTATION_KEY"])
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
    effect_attestation_key=effect_key,
)

async def run():
    runtime.begin_turn(1)
    result = await runtime.invoke(
        "cancel-1", "cancel_order", {"order_id": "A-42"}
    )
    # Call only after this result is actually placed in the next model context.
    runtime.begin_turn(2, visible_call_ids=["cancel-1"])
    trace = runtime.to_trace()
    report = evaluate(
        contract, trace, initial_state, state,
        effect_attestation_key=effect_key,
    )
    return result, trace, report

result, trace, report = asyncio.run(run())
```

The async adapter preserves concurrent call/result interleaving and correlates results by call ID. Cancellation is recorded as a failed tool result and then propagated. Synchronous functions execute inline on the event loop, so blocking synchronous functions should be offloaded by the host or rewritten as async tools. Streaming tool protocols still need framework-specific hooks; this adapter does not claim to instrument token/chunk-level streaming. It is not an automatic LangGraph/AutoGen/CrewAI connector.

If either adapter's effect observer fails, the actual tool result is still recorded, but the effects field is omitted and an instrumentation error is exposed. If the observer succeeds but no signing key is configured, the effects remain diagnostic only and required-effect contracts fail closed.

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
- The scorer validates keyed effect receipts when effect coverage is required, but it still trusts the observer and key-management boundary. A compromised observer process or leaked signing key can forge receipts; unsigned, incomplete or altered evidence is treated as unknown and cannot establish that no side effect occurred.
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
