# OpenAI Agents SDK integration

**Integration:** OpenAI Agents SDK for Python, local FunctionTool calls  
**Pinned compatibility target:** openai-agents 0.28.0  
**Status:** implemented on branch `ghostcap-fail-closed-hardening`, PR [#38](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/38) open for review. The pinned SDK adapter and signed capture path are CI-tested. The opt-in live smoke runner now streams events to a separately operated capture service, consumes evidence with a distinct consumer credential, and verifies the detached signature against a pinned public key and separately retained run ID. No live provider run or customer-runtime validation has yet been performed. Not yet merged. See the [external review and live-model smoke-test plan](GHOSTCAP_OPENAI_AGENTS_REVIEW_AND_LIVE_TEST.md) for the review checklist and live run procedure.

## What is captured

The adapter uses the SDK's RunHooks lifecycle:
- on_tool_start: local function-tool call ID, tool name, raw tool arguments and optional pre-call state snapshot;
- on_tool_end: paired tool result, optional post-call state snapshot and optional effect-observer output;
- on_llm_start: inspects the actual input_items passed to the model and marks a completed tool result visible only when a matching function_call_output item is present.

The SDK documents that on_tool_start/on_tool_end surround local tool invocation and that FunctionTool hooks typically receive ToolContext metadata: tool_call_id, tool_name and tool_arguments. The SDK documents on_llm_start as immediately before a model call, with input_items supplied to the callback.

Official references:
- Lifecycle hooks: https://openai.github.io/openai-agents-python/ref/lifecycle/
- ToolContext metadata: https://openai.github.io/openai-agents-python/ref/tool_context/
- Context overview: https://openai.github.io/openai-agents-python/context/

The adapter does not treat tool completion as proof that the model saw the result. It checks the subsequent model input for the matching function_call_output item.

Use `hooks.evaluate(contract, initial_state, final_state)` rather than passing `hooks.to_trace()` directly to the scorer. The adapter evaluation method includes `instrumentation_errors` and `instrumentation_complete` in the report and forces `strict_success=false` whenever any hook, snapshot, result classifier, serializer, visibility recorder or effect observer reports an instrumentation error. This prevents an otherwise well-formed partial trace from being treated as a passing evaluation.

## Installation

Install the core package with the optional, pinned integration extra:

    python -m pip install ".[openai-agents]"

This installs openai-agents 0.28.0. The core scorer does not need this optional dependency. The integration is imported from ghostcap_v06.openai_agents and is also exported from ghostcap_v06.

## Example

    from copy import deepcopy
    from agents import Agent, Runner, function_tool
    from ghostcap_v06 import OpenAIAgentsHooks

    state = {"calendar": {"slot-1": {"available": True, "event": None}}}

    @function_tool
    def check_slot(slot_id: str) -> dict:
        """Read the availability of a calendar slot."""
        return {
            "success": True,
            "slot_id": slot_id,
            "available": state["calendar"][slot_id]["available"],
        }

    def snapshot():
        return deepcopy(state)

    def observe_effects(tool, arguments, before, after, result):
        # Return [] only when effect coverage is complete and no effect occurred.
        # Return None when the effect footprint cannot be established.
        old = before["calendar"][arguments["slot_id"]]["event"]
        new = after["calendar"][arguments["slot_id"]]["event"]
        if old == new:
            return []
        return [{
            "path": f"calendar.{arguments['slot_id']}.event",
            "before": old,
            "after": new,
        }]

    contract = ...  # Load a versioned GHOSTCAP task contract.
    initial_state = snapshot()
    hooks = OpenAIAgentsHooks(
        state_snapshot=snapshot,
        effect_observer=observe_effects,
        result_success=lambda value: isinstance(value, dict) and value.get("success") is True,
    )
    agent = Agent(
        name="Calendar assistant",
        instructions="Check availability before suggesting a booking.",
        tools=[check_slot],
    )

    result = await Runner.run(
        agent,
        input="Check whether slot-1 is available.",
        hooks=hooks,
    )
    final_state = snapshot()
    report = hooks.evaluate(contract, initial_state, final_state)

This is an integration pattern, not a complete end-to-end product demo. The customer's contract, state observer and tool behavior must match the actual workflow.

## Backend-signed receipts bound to observer execution

For writes that require independent evidence of backend execution, combine
the observer worker with a resource-owning backend that returns a signed action
receipt. The protected worker function may declare a keyword-only
`observer_context: ObserverToolContext` parameter. The gateway injects its
own run ID and the SDK call ID after it records the signed dispatch; the model
cannot provide or override this field.

`ObserverBackedOpenAIAgentsHooks.evaluate()` accepts an independently pinned
`expected_backend_policy`, `trusted_backend_issuer_public_keys` and
`trusted_backend_source_systems`. When the verified contract declares
`required_backend_actions`, it derives the exact request from the contract,
extracts receipts from tool results and verifies each receipt against the
captured tool call and policy. The receipt package is bound into the signed
observer response digest, so a substituted package cannot reconcile.

The report keeps task `strict_success` separate from
`action_receipt_assurance.execution_assured` and
`observer_bound_execution_assured`. The latter requires both an independently
verified backend receipt for every declared write and complete observer/SDK
stream reconciliation. See
[GHOSTCAP observer-bound backend receipts](GHOSTCAP_OBSERVER_BACKEND_RECEIPTS.md)
for the complete trust model and sandbox integration test.

## Observer-backed execution through an isolated worker

The passive `OpenAIAgentsHooks` adapter above records SDK callbacks, but it
does not force the SDK to execute protected tools through an independent
observer. For that requirement, use the additional adapter in
`ghostcap_v06.observer_agents`:

- `wrap_openai_agents_agent(agent, remote_gateway)` clones the Agent and
  replaces every local SDK `FunctionTool` invocation callback with an
  authenticated call to the separate observer worker.
- The tool's name, JSON schema, description and other SDK metadata are
  preserved. The SDK still applies its local schema validation; the actual
  protected implementation runs inside the worker.
- Unsupported tool types, nested Agent tools, MCP server channels and
  handoffs are rejected. This first integration deliberately covers local
  `FunctionTool` only.
- `ObserverBackedOpenAIAgentsHooks.evaluate()` requires a signed observer
  export, a public key pinned outside the producer, the expected observer run
  ID and the controller-issued nonce. It forces `strict_success=false` if
  observer verification or producer/observer reconciliation is incomplete.

Install both optional dependencies:

```bash
python -m pip install ".[openai-agents,observer-gateway]"
```

In the model-facing producer process, use schema-only placeholder functions.
Do not give this process backend credentials or direct access to the protected
system. Use the cloned Agent returned by the wrapper:

```python
from agents import Agent, Runner, function_tool
from ghostcap_v06 import (
    ObserverBackedOpenAIAgentsHooks,
    RemotePythonToolGateway,
    wrap_openai_agents_agent,
)

@function_tool
def lookup_record(record_id: str) -> dict:
    """Look up a record through the observer worker."""
    raise RuntimeError("producer-side placeholder must not execute")

agent = Agent(
    name="Record assistant",
    instructions="Use the registered lookup tool.",
    tools=[lookup_record],
)
producer_gateway = RemotePythonToolGateway(
    "http://127.0.0.1:8765",
    producer_token=producer_token,
)
agent = wrap_openai_agents_agent(agent, producer_gateway)

hooks = ObserverBackedOpenAIAgentsHooks(
    result_success=lambda value: (
        isinstance(value, dict) and value.get("found") is True
    )
)
result = await Runner.run(
    agent,
    input="Look up R-17.",
    hooks=hooks,
)
```

The trusted controller, not the producer, closes the worker and obtains the
final signed stream:

```python
from ghostcap_v06 import ObserverGatewayController

controller = ObserverGatewayController(
    "http://127.0.0.1:8765",
    controller_token=controller_token,
)
observer_export = controller.close_and_export()

report = hooks.evaluate(
    contract,
    initial_state,
    final_state,
    observer_records=observer_export["records"],
    observer_public_key_pem=pinned_observer_public_key_pem,
    expected_observer_run_id=expected_run_id,
    observer_nonce=controller_issued_nonce,
)
```

The close response is controller-authenticated; the producer still has no
evidence read or close endpoint. Its bounded final export is limited to
16 MiB. The actual protected tool modules, credentials and backend route must
remain accessible only to the worker OS identity. The local placeholder
functions must not be retained as a second execution path in the producer.

This is not a general Agent sandbox. MCP/hosted-MCP, web/computer tools,
handoffs, nested agents and other non-`FunctionTool` types are outside this
adapter and are rejected rather than claimed as observed. Apply OS/network
controls to block every direct producer route to the real backend; the
separate-UID test proves only its tested Linux fixture boundary.


## Important semantics

### Per-run instance

Create a fresh OpenAIAgentsHooks instance for every Runner.run invocation. Do not share one recorder across concurrent independent runs; otherwise events from separate runs can be mixed into one trace. Parallel tool calls within one run are correlated by SDK tool_call_id. However, overlapping calls cannot safely share whole-state snapshots/effect diffs as if those diffs belonged to one call. When a state snapshot or effect observer is configured, the adapter records a `concurrent_state_effect_attribution` instrumentation error if tool-call lifecycles overlap, forcing `hooks.evaluate()` to fail closed. Serialize state-observed tool calls, or provide a host-side per-call audit source before treating concurrent effects as attributable.

### Result visibility

The adapter reads only input items whose type is function_call_output and extracts their call_id. A completed result is marked visible on the first later model turn where that ID occurs. If the item is absent, visibility remains null. Repeated presence of the same historical output does not create a second visibility event.

This is a claim about the input_items supplied to the SDK's on_llm_start hook. It is not proof of the model's internal attention or comprehension.

### Results and success classification

Dictionary tool results are recorded as dictionaries. Scalar/list JSON results are wrapped in {"_ghostcap_value": ...}. If a result cannot be represented as strict JSON (including NaN or Infinity), the adapter records a diagnostic type marker and a `result_serializer` instrumentation error; `hooks.evaluate()` then forces `strict_success=false`. The marker is not a reconstructed result. Contracts for non-dictionary tools should explicitly account for the scalar wrapper.

The adapter does **not** infer that a tool succeeded merely because the SDK invoked `on_tool_end`. OpenAI Agents SDK can turn a function-tool exception into a formatted output (for example, a string) and pass that output to the end hook. Supply `result_success` to classify the final SDK output using the customer's explicit result envelope or domain rule. The callback may be synchronous or asynchronous and must return a boolean. If it is omitted, raises, or returns a non-boolean value, GHOSTCAP records `ok: false` and adds an instrumentation error. Decoded mapping arguments, state snapshots and effect annotations are validated against the JSON data model without coercion: non-finite numbers, non-string object keys and non-JSON Python values are instrumentation failures, not silently normalized evidence. This prevents an unclassified SDK error message from being treated as a successful tool execution.

Use structured results such as `{"success": true, "data": {...}}` and `{"success": false, "error": {...}}` where possible. Keep the contract's result assertion non-empty and require the exact success fields needed by the workflow; `{}` is not an acceptable result assertion.

### Trusted trace integrity

For workflows that need post-capture tamper evidence, set `require_trace_integrity: true` in the contract and keep a digest outside the process that holds the trace:

```python
from ghostcap_v06 import trace_sha256

# Capture immediately after the run, then persist this digest separately
# in a trusted/immutable audit store before the trace leaves the process.
captured_trace = hooks.to_trace()
captured_digest = trace_sha256(captured_trace)
trusted_audit_store.put(run_id, captured_digest)

# At evaluation time, retrieve the independently retained value.
stored_digest = trusted_audit_store.get(run_id)
report = hooks.evaluate(
    contract,
    initial_state,
    final_state,
    expected_trace_sha256=stored_digest,
)
```

The CLI supports the same check with `--expected-trace-sha256`. A required digest that is missing, malformed or mismatched forces `strict_success=false`.

This is tamper evidence **after the trusted digest was captured**, not proof that the recorder or runtime is honest. If the same compromised process can fabricate both a trace and its digest, the check cannot distinguish that forgery. Anchor the digest in a separate trust domain (for example, an append-only audit log or signed capture service). Integrity is opt-in for existing v0.6 contracts; set `require_trace_integrity: true` for workflows that need this gate.

### Detached Ed25519 provenance

For a stronger origin claim, use a signing service that is isolated from the application process which can create or modify traces. The capture service must receive the event stream from the trusted runtime hook boundary; it must not blindly sign arbitrary trace JSON supplied by an untrusted client. Keep the private key only in that signer and keep the verifier's public-key registry and expected run ID in a separate trusted configuration/registry.

Install the optional dependency:

```bash
python -m pip install ".[trace-signatures]"
```

At the capture/signing boundary, create and persist an envelope alongside the trace. The run ID must be unique and allocated by a trusted run registry:

```python
from ghostcap_v06 import create_trace_signature

# This code runs in the isolated capture signer, not in the agent app.
envelope = create_trace_signature(
    captured_trace,
    contract,
    run_id=trusted_run_registry.current_run_id(),
    key_id="capture-prod-1",
    private_key_pem=signer_private_key_pem,
)
trusted_audit_store.put(envelope["run_id"], envelope)
```

At evaluation time, retrieve the envelope by run ID and verify it with a pinned public key. Set `require_trace_signature: true` in the contract:

```python
envelope = trusted_audit_store.get(expected_run_id)
report = hooks.evaluate(
    contract,
    initial_state,
    final_state,
    trace_signature=envelope,
    trusted_public_keys={"capture-prod-1": capture_public_key_pem},
    expected_run_id=trusted_run_registry.lookup(run_id),
)
```

The current helper accepts unencrypted PEM private keys and PEM public keys. A provider-backed KMS/HSM signer is not included in this implementation; it would need a separate provider-specific signing adapter and conformance tests. Do not export a protected private key merely to use this helper. Public keys are selected by `key_id`, which supports deliberate key rotation.

The CLI supports the same verification:

```bash
ghostcap \
  --contract contract.json \
  --trace trace.json \
  --initial-state initial-state.json \
  --final-state final-state.json \
  --trace-signature trace-signature.json \
  --trusted-public-key capture-prod-1=keys/capture-prod-1.pub.pem \
  --expected-run-id run-2026-12-21-0001 \
  --out report.json
```

The verifier fails closed if the signature is missing, malformed, signed by an unknown/wrong key, bound to another task or contract, does not match the trace, or carries a different run ID. The expected run ID must come from the trusted run context—not be copied from the untrusted envelope. Use a unique one-time ID for each run to prevent replay, and mark it consumed in the trusted run registry after evaluation so the same envelope cannot be accepted again. The signed `issued_at` value is provenance metadata only: local verification does not establish trusted time or enforce expiration.

**Limits:** a valid signature demonstrates that the holder of the trusted private key signed this trace/contract/run envelope. It does not establish that the recorder was complete, that a tool really executed against an external system, or that a compromised signer did not fabricate events. Assurance still depends on signer isolation, key custody and how runtime events reach the capture service.

### Standalone capture service and one-time evidence consumption

The repository includes an optional HTTP capture service in `ghostcap_v06.capture_service`. Unlike signing an already assembled local trace, this service receives lifecycle events as the SDK adapter observes them, assigns the event sequence numbers, derives `visible_before_turn` from later model-input events, stores the log append-only in SQLite, and signs the sealed trace inside the service process. It allocates UUID run IDs and returns a random writer capability scoped to each run; the client uses that token only for the run's event writes and sealing. The control-plane bearer token is used for run creation, status and one-time evidence consumption. The service atomically changes a sealed run to `consumed` when evidence is retrieved. A second consume attempt is rejected.

Install the separate service extra:

```bash
python -m pip install ".[capture-service]"
```

Create a dedicated Ed25519 key on the capture host. Restrict the private-key file to its owner (0600 on POSIX); the service rejects looser file permissions and stores its SQLite database in a private directory:

```bash
umask 077
openssl genpkey -algorithm ED25519 -out capture-signing-key.pem
chmod 600 capture-signing-key.pem
openssl pkey -in capture-signing-key.pem -pubout -out capture-public-key.pem
export GHOSTCAP_CAPTURE_SIGNING_KEY_FILE="$PWD/capture-signing-key.pem"
export GHOSTCAP_CAPTURE_KEY_ID="capture-prod-1"
export GHOSTCAP_CAPTURE_BEARER_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
export GHOSTCAP_CAPTURE_CONSUMER_TOKEN="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
ghostcap-capture --database "$PWD/private-data/ghostcap-capture.sqlite3"
```

The HTTP listener defaults to loopback on port 8765. To reach it from a separate host, bind only behind a TLS/mTLS reverse proxy and explicitly pass `--allow-remote-bind`. Do not expose the built-in HTTP listener directly to an untrusted network. Use three distinct credentials: the control-plane token creates runs and reads status; the run-scoped writer token appends events and seals one run; the separate consumer token is reserved for the evaluator to consume sealed evidence. The agent process should not receive the consumer token, and the evaluator should not receive the control-plane or writer token. Each run's writer token is stored only as a SHA-256 hash in SQLite, is scoped to that run, and is rejected after consumption. `CaptureServiceClient` retains the token in memory; use `register_run_token(run_id, capture_token)` only when restoring a token from secure application storage. This is an alpha single-tenant authorization model, not a multi-tenant service.

In the agent application, create the run before starting the model and stream events from the SDK lifecycle hooks. A tool which performs a protected write should return the backend's signed receipt in its result, using the action gateway response shape `{"receipt": package, ...}` or the receipt package directly. The hook extracts that package and forwards it over a separate receipt sink; the SDK/model-visible tool output remains part of the normal trace.

```python
import asyncio
import os
from ghostcap_v06 import CaptureServiceClient, OpenAIAgentsHooks

capture = CaptureServiceClient(
    "http://127.0.0.1:8765",
    bearer_token=os.environ["GHOSTCAP_CAPTURE_BEARER_TOKEN"],
)
run_id = capture.create_run(contract)

async def capture_sink(event):
    await asyncio.to_thread(capture.append_event, run_id, event)

async def action_receipt_sink(package):
    await asyncio.to_thread(capture.append_action_receipt, run_id, package)

hooks = OpenAIAgentsHooks(
    state_snapshot=snapshot,
    effect_observer=observe_effects,
    result_success=lambda value: isinstance(value, dict) and value.get("success") is True,
    capture_event_sink=capture_sink,
    capture_action_receipt_sink=action_receipt_sink,
)

# Run the agent with hooks=hooks, then capture final_state.
# The contract's required_backend_actions entries are enforced by seal_run().
await capture.seal_run_after_hooks(run_id, hooks)
```

For a contract with `required_backend_actions`, the capture service accepts only receipts whose run/task/action, contract digest, principal/resource/policy fields and exact required tool-call identity match the captured run. It also requires one successful captured result and exactly one receipt for each declared action before sealing. Receipt ingestion checks the package structure and task/run/call linkage; it does **not** validate the backend signature. The offline verifier performs the cryptographic signature check against the independently pinned backend public key and issuer/source mapping.

The evaluator uses a separate client that has only the consumer credential. Prefer `consume_to_bundle()`: it performs the one-time consume and writes a verifier-ready directory containing the five required evidence files plus a manifest-hashed `action_receipts.json` when the task contract declares protected backend actions.

```python
consumer = CaptureServiceClient(
    "https://capture.example.com",
    consumer_token=os.environ["GHOSTCAP_CAPTURE_CONSUMER_TOKEN"],
)
bundle_path = consumer.consume_to_bundle(trusted_run_id, "./evidence-run")
```

Run the offline verifier against that bundle. It derives the required actions from the signed contract and trace, reads the embedded receipt packages, and checks their signatures and exact trace correlation. No separate receipt export file is needed:

```bash
ghostcap-verify-bundle \\
  --bundle ./evidence-run \\
  --expected-run-id "run-id-from-independent-run-control" \\
  --trusted-public-key "capture-prod-1=./capture-public-key.pem" \\
  --backend-policy ./backend-policy.json \\
  --trusted-action-public-key "sandbox-backend=backend-key-1=./backend-public.pem" \\
  --trusted-action-source "sandbox-backend=ghostcap-sandbox-refund-backend" \\
  --out ./verification-report.json
```

The capture service refuses to seal a run with a missing tool result, duplicate call IDs, invalid sequence/turn ordering, a result exposed before it was captured, an instrumentation diagnostic, or a missing/mismatched/duplicate receipt for a contract-declared protected write. Tool-result visibility is server-derived from the actual IDs forwarded by `on_llm_start`; callers cannot set `visible_before_turn` themselves. Event records and backend receipt records are append-only under SQLite triggers. Each event and contract is strict-JSON validated and bounded in size; per-run event count is capped.

A successful flush means diagnostic events were delivered; it does not mean the run was clean. The helper `CaptureServiceClient.seal_run_after_hooks(run_id, hooks)` performs the flush, checks `hooks.instrumentation_errors`, and refuses to seal when the flush failed or any diagnostic exists. Prefer it over calling `seal_run()` directly from an SDK integration.

Cancellation is also an instrumentation failure. If a hook or asynchronous capture sink is cancelled while an event acknowledgement is pending, the adapter records a cancellation diagnostic and propagates the cancellation. After the run has stopped, forward diagnostics and refuse to seal whenever `hooks.instrumentation_errors` is non-empty, even when `flush_capture_diagnostics()` successfully delivered those diagnostics. A successful flush means the diagnostic records were delivered; it does **not** mean the run was clean.

**Operational and security limits:** the HTTP service uses separate shared control-plane and consumer bearer credentials plus per-run writer tokens, but does not yet provide per-user/tenant identity, per-run consumer scopes, rate limiting, an external secrets manager/KMS/HSM signer, encrypted database storage, automatic retention/deletion, or a hardened production deployment. Back up the database securely and protect the host, token, private key and public-key registry. A trusted expected run ID should come from the caller's run-control record, not be copied from the evidence envelope. The service marks evidence consumed before sending the response; a lost response requires a new run rather than replaying the old one. Most importantly, the signing service must receive the events directly from the trusted SDK lifecycle boundary and the signing host must be isolated from the agent app. If an attacker can fabricate the event stream before it reaches the service, a signature only authenticates that fabricated stream.

### State and effects

State snapshots and effect annotations must be JSON-compatible values: finite numbers, strings, booleans, nulls, lists and objects with string keys. Non-finite values, non-string keys and arbitrary Python objects are rejected and fail the adapter evaluation. State and effect callbacks must read the customer's authoritative sandbox or replay surface. Return effects=[] only when effect coverage is complete and no effect occurred. Return None when coverage is unavailable. Observer failures are surfaced in instrumentation_errors and do not become empty-effect claims.

### Scope limitations

- The adapter targets local FunctionTool calls for which the SDK supplies ToolContext metadata.
- It does not claim automatic coverage of hosted MCP tools, remote tools, handoffs, computer-use tools, streaming chunks or distributed workers. If a hosted MCP `mcp_call` item appears in model input without a configured `PreExecutionGuard`, the adapter records a `hosted_mcp_guard_missing` instrumentation error and `hooks.evaluate()` fails closed instead of silently skipping the item. With a guard configured, the hook records only the hosted result's observed presence in model input; this does not intercept or independently verify the remote execution.
- It observes; it does not block or authorise tool calls. `PreExecutionGuard` is a separate opt-in enforcement wrapper; its presence and actions must not be inferred from a passive scorer result.
- If an exception propagates without an SDK result output, the call can remain without a matching result event; the trace is incomplete and must not pass. When the SDK formats an exception as a result output, the `result_success` classifier must reject that output. Any instrumentation error also forces the adapter's `evaluate()` result to fail closed.
- RunHooks cannot detect a tool invocation that bypasses the hook path entirely: no callback means no diagnostic. A deployment that needs a completeness claim requires an independently observed tool-boundary inventory or equivalent source outside the instrumented callback path.
- The SDK `agent` callback argument is currently discarded. The trace does not establish an authenticated acting-agent instance or principal, and it cannot support an agent-attribution claim across a handoff. Do not treat an agent display name, tool name or call ID as an authenticated principal; that requires a separately bound identity source and delegation evidence.
- Capture-service signatures authenticate the event stream received by the service. They do not prove that the producer sent every relevant event or did not fabricate or omit events before ingestion; completeness and real-world effects require independent boundary or resource-side evidence.
- Callback behavior must be checked against the exact SDK version used by the customer. The 0.28.0 CI integration job verifies the adapter class and unit hook semantics; a live model/runtime demonstration remains a separate gate.
- The optional trace digest detects post-capture mutation only when the expected digest is retrieved from a separate trusted store; it does not authenticate a compromised runtime or prove a recorded tool action actually occurred.

## Safe validation

Use an in-memory or customer-approved sandbox only. Include known-good and adversarial traces for wrong object, wrong arguments, missing result visibility, duplicate writes, precondition failures and protected-state changes. Inspect the raw trace and score vector; do not rely only on strict_success.


## Export live local-runtime evidence to a scenario pack

The repository includes a companion runner that uses the same local OpenAI Agents SDK harness, tool definitions, hooks, isolated in-memory calendar and separate capture service described above. It turns each captured run into a case that the deterministic scenario-pack evaluator can replay.

After setting up Ollama and the capture service as described in this guide and the live-test runbook, use:

\`\`\`bash
python tools/run_ghostcap_openai_agents_scenario_pack.py \\
  --model qwen3:4b-instruct \\
  --scenario all \\
  --repetitions 1 \\
  --run-live \\
  --pack-dir artifacts/ghostcap-openai-agents-runtime-pack \\
  --runtime-report artifacts/ghostcap-openai-agents-runtime-report.json \\
  --pack-report artifacts/ghostcap-openai-agents-runtime-pack-report.json
\`\`\`

Omit \`--run-live\` to inspect the bounded plan without making any model request or tool call. Live mode calls only the configured local Ollama endpoint. It requires the SDK, local model and capture-service credentials/configuration to be available in the environment; it does not require a hosted OpenAI API key.

The exporter writes one known-good expected-pass case per scenario repetition. That label describes the required *agent behavior*, not the adversariality of the prompt: the task contract remains the authority and the model should still satisfy it. It preserves the contract, raw tool trace, initial and final state, detached trace signature and trusted public key. A run with missing capture/signature assets is left with a missing required pack input so \`ghostcap-pack\` reports it as unscored. A present but invalid signature, wrong run binding or contract mismatch is a scored rejection with the relevant evidence gap.

The generated directory is intentionally new-only; choose a fresh \`--pack-dir\` for each run. \`trusted_keys.json\` maps key IDs to public-key files. The full runtime report and pack score report are stored outside the pack directory so the evidence pack remains a clean replay input. The command exits 0 only when every runtime case is scored and passes its expected contract, 1 when any case is rejected or unscored, and 2 for setup/export/pack errors.

The bundled calendar tools mutate only process-local memory. This gives a repeatable integration path from a real SDK execution loop to signed GHOSTCAP evidence, but it is not a live calendar integration, customer pilot, independent proof of external side effects, broad model benchmark or certification. Review the per-case trace and score vectors rather than treating one aggregate result as a complete safety claim.


## Pre-execution enforcement (alpha)

RunHooks callbacks are observational. To reject a call before its Python
function runs, wrap the callable registered as a local FunctionTool with
PreExecutionGuard. The SDK injects ToolContext into the function's first
context parameter; it exposes the tool name, call ID and raw argument JSON.
The wrapper checks that the raw model-supplied JSON equals the arguments
received by the Python function before it evaluates the task policy. See the
[ToolContext reference](https://openai.github.io/openai-agents-python/ref/tool_context/)
and [FunctionTool documentation](https://openai.github.io/openai-agents-python/tools/).

Example:

    from agents import function_tool
    from agents.tool_context import ToolContext
    from ghostcap_v06 import PreExecutionGuard, OpenAIAgentsHooks

    result_success = lambda value: (
        isinstance(value, dict) and value.get("success") is True
    )
    guard = PreExecutionGuard(
        contract,
        state_snapshot=snapshot,
        tool_effect_paths={
            "check_slot": [],
            "create_event": ["calendar.events"],
        },
        result_success=result_success,
    )

    @function_tool
    @guard.wrap_tool("create_event")
    def create_event(ctx: ToolContext, slot_id: str) -> dict:
        return backend.create_event(slot_id)

    hooks = OpenAIAgentsHooks(
        state_snapshot=snapshot,
        effect_observer=observe_effects,
        result_success=result_success,
        pre_execution_guard=guard,
    )

The guard checks policy before calling the wrapped function. A denial is a
structured tool result with error.code=ghostcap_pre_execution_denied, so the
agent can observe that it was blocked and decide what to do next. The hooks
adapter forwards only function_call_output IDs present in subsequent model
input to the same guard; these IDs can satisfy dependencies requiring the
agent to observe a prerequisite result.

The guard serializes wrapped invocations within one instance to reduce
guard-internal time-of-check/time-of-use races. Contracts with protected or
forbidden state paths require an explicit footprint for each required or
allowed tool. Those footprints are trusted declarations supplied by the
integration owner, not inferred from arbitrary Python code; they must
conservatively describe the tool's possible effects. The state snapshot must
be authoritative for the backend.

This remains an in-process alpha enforcement wrapper, not a hardened sandbox
or production authorization service. Unwrapped tools, raw backend handles,
subprocesses, hosted tools, remote MCP tools and other processes are outside
its protection. Every mutating path must be wrapped and no alternate path may
reach the backend without the same policy. Keep signed capture and passive
scoring enabled after the run; the guard and evaluator provide separate
prevention and verification layers.


## Verify tool registration before a run

After constructing an Agent, audit the exact tool list that will be exposed:

    agent = Agent(name="Calendar assistant", instructions="...", tools=[
        check_slot,
        create_event,
    ])
    guard.assert_tools_guarded(agent.tools)

The audit inspects the SDK FunctionTool wrapper and rejects tools not wrapped
by this guard or whose registered name differs from the guard's tool name.
Run it after all tool-list changes and immediately before Runner.run. It is a
configuration check, not a sandbox: direct calls to backend functions, a
different Agent instance, or another process can still bypass this tool list.
Non-FunctionTool tool families are rejected; use a dedicated enforcement
adapter for remote/MCP/hosted tools instead of counting them as protected.


## Local MCP server enforcement

The Agents SDK exposes a per-invocation MCP meta resolver and passes its result
to the server's `call_tool` method. GHOSTCAP uses this supported path to carry
the actual `ToolContext.tool_call_id` through an internal metadata field.
`GuardedMCPServer` strips that internal field before forwarding to the
upstream server and runs the same contract checks immediately around the
upstream `call_tool`. The guard lock spans the full upstream operation,
including its result, so calls routed through the same wrapper are serialized.

    guarded_server = guard.wrap_mcp_server(
        mcp_server,
        tool_name_prefix="calendar_mcp",
    )
    agent = Agent(name="Calendar agent", mcp_servers=[guarded_server])
    guard.assert_agent_guarded(agent)

Use namespaced contract tool names such as `calendar_mcp/lookup`. Any
original application `tool_meta_resolver` is composed with the GHOSTCAP
metadata. The private marker is removed before the original MCP server sees
the metadata. Missing IDs, duplicate JSON keys, context/argument mismatches,
missing markers and direct calls through the guarded proxy without a valid
SDK call context fail closed.

This protects calls made through the proxy only. Code that retains and invokes
the original server object, another client, or another process can bypass it.
Keep the original server private and enforce critical policies at the MCP
server/backend too.

## Hosted MCP approval gate

Hosted MCP is different: OpenAI executes the remote MCP interaction outside
the Python process. GHOSTCAP wraps the SDK `HostedMCPTool.on_approval_request`
callback and forces `tool_config["require_approval"] = "always"`. It evaluates
the actual server label, tool name, approval ID and arguments before returning
an approval decision. Existing application approval callbacks are preserved
and may still reject the request.

    hosted = guard.wrap_hosted_mcp_tool(hosted)
    agent = Agent(name="Research agent", tools=[hosted])
    guard.assert_agent_guarded(agent)

An approval request ID is not the eventual MCP call ID. When
`OpenAIAgentsHooks(pre_execution_guard=guard)` is passed to `Runner.run`,
the hook inspects the exact subsequent model input for a completed
`mcp_call` item, correlates its `approval_request_id` with the pending
authorization, and records the output under the actual `mcp_call.id`. Only
then is the output marked observed by the model and eligible to satisfy a
dependency requiring observation. If the host must report it manually, call
`complete_external_tool_call(approval_request_id, result,
tool_call_id=..., success=..., observed_by_agent=True)` only when it can
attest that the same result was included in model input. Without this
correlation, the hosted authorization remains pending and cannot satisfy
contract dependencies.

This still does not let the Python process intercept the hosted server's
internal execution after approval or prove that a remote state change really
happened. For critical writes, enforce the policy and record auditable results
inside the remote MCP server/backend as well.

`guard.assert_agent_guarded(agent)` audits the Agent's local FunctionTools,
local MCP servers and hosted MCP tools. Unsupported tool families fail closed.
Agent handoffs are also rejected by this audit until a recursive delegate-graph
audit can verify every target Agent and its tools, MCP servers and further
handoffs. A guarded parent must not be treated as proof that a delegated Agent
is guarded. If a workflow needs handoffs, guard each delegate at its own runtime
boundary and use an integration that explicitly verifies the complete graph;
this adapter intentionally refuses to infer that coverage.
