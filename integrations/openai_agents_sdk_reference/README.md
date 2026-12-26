# GHOSTCAP + OpenAI Agents SDK reference integration

**Status:** deterministic reference adapter; experimental. It is not a production integration, a security boundary, or independent validation of arbitrary deployments.

This adapter targets **OpenAI Agents SDK for Python 0.30.0**. It exercises the SDK's provider-neutral `Model` boundary, both its streamed and non-streamed response paths, `RunHooks`, `ToolContext`, and local function tools.

## What is independently observed

Run the evidence gateway as a separate process. It owns a disposable synthetic state store and records:

- every model-boundary request payload received from the adapter, with a server-computed SHA-256 digest and monotonic sequence;
- tool prepare/dispatch records with the actual call ID, canonical tool name, arguments, and pre-call state;
- tool result records with the result, post-call state, and effects derived from the gateway's own state transition.

The SDK lifecycle hooks and GHOSTCAP recorder are producer-side telemetry. The external gateway journal is the reference evidence used by `reconcile_capture`. The scorer receives the recorder trace and gateway-derived initial/final states.

The reference model wrapper records the exact payload presented to the SDK's `Model` interface and delegates the response to the SDK's deterministic `ScriptedModel`. Therefore the model request capture is real for this local SDK adapter boundary, but the model responses are scripted. It does not exercise an external model provider or prove provider-wire fidelity.

## Supported scope

Only two synthetic local function tools are supported:

- `check_quota`: read-only synthetic check, explicitly observed with `effects: []`;
- `create_case`: writes a disposable case record and returns state-derived effect annotations.

The test makes three model calls: one tool call, a second model request containing the first tool result, a second tool call, and a final model request containing the second result. This allows the test to verify model-input visibility at the exact model adapter boundary.

MCP-hosted tools, browser/computer tools, shell/subprocess execution, direct database or HTTP clients, and hosted tools are outside this reference gateway's coverage. A side effect that bypasses the gateway is not verified. Do not claim that these controls prevent bypasses in a real host process.

## Install and run

Use Python 3.10–3.12. The optional dependency is pinned separately so the core GHOSTCAP installation does not require the Agents SDK.

```bash
python -m pip install -e .
python -m pip install -r requirements-openai-agents-reference.txt
```

Terminal 1:

```bash
python -m integrations.openai_agents_sdk_reference.gateway --host 127.0.0.1 --port 8765
```

Terminal 2:

```bash
python -m integrations.openai_agents_sdk_reference.demo --gateway http://127.0.0.1:8765
```

The gateway refuses non-loopback bind addresses. Its journal and synthetic database are in memory and disappear when the process exits. The demo performs no paid API calls and needs no provider key.

## Tests

```bash
python -m unittest tests.test_openai_agents_sdk_reference -v
```

The integration-specific CI workflow installs the pinned optional dependency and runs this suite. The ordinary GHOSTCAP test matrix does not require the SDK and skips the optional tests when it is absent.

## Evidence and limitations

A passing deterministic test demonstrates only that this pinned adapter can capture its model-interface inputs, tool gateway dispatches/results, and its own synthetic state changes. It does not establish:

- external-provider wire-level request fidelity;
- complete observation of effects outside the two gateway tools;
- resistance to compromise of the producer process or gateway host;
- correctness for MCP, streaming tools, browser, shell, distributed, or hosted tools;
- model behaviour, safety, or production readiness.

A separate streaming test verifies that the adapter captures requests on the SDK's `stream_response` path. It uses a scripted response stream and no network provider.
