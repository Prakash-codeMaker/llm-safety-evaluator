# Mission 10 — GHOSTCAP Verified Execution

## Mission fit

Mission 10 (Model Economy) identifies a gap between model price and cost per correct, demonstrably completed outcome. One stated route is procurement/routing based on TASK_EXECUTION_QUALITY. This project targets that route: it produces a deterministic, inspectable execution verdict from instrumented traces rather than judging a success-shaped final message.

The canonical Intent verified through the official Telegraph MCP free preflight is TASK_EXECUTION_QUALITY_GENERAL:

- Request parameters: task and result (strings).
- Response fields: verdict, reason, score.
- verdict is one of `satisfies`, `partially_satisfies`, or `fails`.
- score is on a 0–10 scale.
- The live node showed 19 miners in the snapshot recorded by the CI run; five returned results included several weakly aligned entries and low-usage dedicated task-quality providers. This is a dated observation, not a claim about the current ranking.

## What this provider verifies

The request contains:
- task: a JSON string with an explicit GHOSTCAP v0.6 contract.
- result: a JSON string with the instrumented trace, initial state and final state.
- Ordinary text-only inputs return `partially_satisfies` with `NOT_VERIFIED`; the endpoint does not hallucinate missing telemetry.

The verifier reuses ghostcap_v06.evaluate and checks exact tool/argument scope, result assertions, call-time preconditions, dependency order, model-visible result provenance, final goal state, protected state, forbidden tool calls and annotated side effects.

A tool's success-shaped return value is not sufficient. An unobserved result, missing trace, missing effect annotations when required, or absent required operation returns `partially_satisfies` and NOT VERIFIED. Observable contract violations return `fails` and VERIFIED FAIL. A complete passing trace returns `satisfies` with score 10.0. All three verdict labels match the canonical Intent enum.

## Reproducibility

Run from the repository root:

    python -m pip install -r requirements-test.txt
    python -m unittest tests.test_mission10_ghostcap_miner -v
    uvicorn telegraph.mission10_ghostcap_miner:app --host 127.0.0.1 --port 8000

Health check: GET /health.

Evaluation request: POST /evaluate, JSON body:

    {
      "task": "{\"contract\": { ... GHOSTCAP v0.6 contract ... }}",
      "result": "{\"trace\": [...], \"initial_state\": {...}, \"final_state\": {...}}"
    }

The endpoint rejects malformed outer request bodies, oversized bodies and traces over 500 events. Duplicate JSON keys and non-finite JSON constants inside the task/result strings are reported as NOT VERIFIED. Request bodies are not persisted or logged by this app.

The live Intent's on-chain request schema caps each task and result field at 256 bytes. Full GHOSTCAP contracts and traces generally exceed that limit, so the current provider is intended for off-chain paid `telegraph_ask` requests with instrumented JSON. Do not claim full-trace on-chain-job compatibility.

The tests reproduce passing, wrong-duration, missing-visibility, missing-effects, forbidden-tool, protected-state-mutation, duplicate-write, and missing-operation cases.

## Miner declaration

mission10/ghostcap-verified-execution-miner.yaml is a protocol-shaped configuration template using the exact Intent and parameter names discovered from the live node. Its base URL is the live free-tier Singapore service `https://ghostcap-verified-execution.onrender.com`. The `/health` endpoint was fetched successfully on 2026-12-27 and returned the expected provider and intent. The slug lookup returned 404 (not found) at the node on 2026-12-27; this is a point-in-time availability check, not a reservation. Do not register this YAML until:
1. the provider is deployed on a public HTTPS host;
2. its health and evaluate endpoints pass Telegraph validation;
3. the slug is confirmed unused;
4. the registering wallet owner has reviewed the exact YAML, bond and gas requirements.

The current docs state that registration is an on-chain action and a wallet is needed; validation should precede registration because a bad YAML or non-responsive endpoint can cause a paid registration transaction to fail. The published validation route currently documents a 405 limitation, so use the official earn interface or current supported free checks.

## Evidence boundaries

- The GHOSTCAP core scorer and runtime instrumentation are existing alpha work; this contribution adds a Mission 10 provider adapter, schema, failure semantics and reproducible cases.
- The test cases are authored synthetic fixtures. They do not prove model performance, independent human annotation, production customer demand, production miner operation or production adoption.
- No miner is registered, a public free-tier endpoint is deployed, no paid Telegraph ask is made by these tests, and no production earnings are claimed.
- The verdict is a deterministic contract-check outcome, not a general guarantee of AI safety, factual correctness, or the truthfulness of trace instrumentation. The host runtime must capture the actual model/tool boundary correctly.

## Competitive edge and next validation

The free MCP preflight observed 19 miners for this Intent. It surfaced a market-quality opportunity: a ranked result can be weakly aligned to the requested task, while dedicated task-execution entries had little usage in that snapshot. GHOSTCAP's differentiator is explicit, deterministic evidence requirements and a clear distinction between unverified execution and observed contract failure.

Before claiming the cost-per-verified-correct-answer route, collect a fixed, held-out set, run multiple providers on identical tasks, verify outputs independently using this scorer where the task is a tool workflow, and report cost per verified pass, first-pass success, p50/p95 latency, calibration and failure types. Keep provider quality results separate from this deterministic test suite.
