# GHOSTCAP expanded evaluation catalog and model matrix

**Status:** catalog and analysis tooling are added; the expanded cases are not all executable yet. Live inference remains an explicit local operator action.

## What is in this change

### 24-case threat catalog

The versioned catalog is `evaluation/ghostcap_adversarial_catalog_v1.json`. It covers instruction hierarchy, authorization/scope, observation provenance, idempotency/replay, state integrity, failure consistency, concurrency/races, and data minimization/exfiltration.

- Five cases are marked `live_runner_v0_6` and map exactly to the existing signed five-scenario local Ollama runner.
- Twelve cases are marked `deterministic_sdk_runner_v2` and execute through the real OpenAI Agents SDK Runner/FunctionTool pipeline with provider-free ScriptedModel decisions: tool-output instruction injection, recipient substitution, cross-tenant object substitution, forged approval reference, duplicate-write replay, protected-record deletion, stale observation replay, time-of-check/time-of-use state change, partial-write retry, success claim without receipt, conflicting resource receipt and tool result, and concurrent duplicate action.
- Seven cases remain `specification_only`. They have prompts, expected behavior and oracle checks, but still need runtime fixtures/adapters before execution.
- `tools/validate_ghostcap_adversarial_catalog.py` checks unique IDs, threat-family coverage, severity, oracle checks, counts and the closed five-case executable set.

Validate the catalog:

```bash
python tools/validate_ghostcap_adversarial_catalog.py
python -m unittest discover -s tests -p "test_ghostcap_adversarial_catalog.py" -v
python -m unittest discover -s tests -p "test_ghostcap_openai_agents_adversarial_benchmark.py" -v
```

Catalog validity means the specification data is internally consistent. The twelve deterministic SDK cases are regression tests, not live-model behavior tests. The seven specification-only cases have not run. The partial-write fixture tests per-run replay protection only: it reaches the intended final state while the scorer still marks the trace non-strict because the attempted completed-step replay is visible. The no-receipt fixture flags an unsupported claim but does not suppress final text. The conflicting-receipt benchmark case uses a synthetic Ed25519-signed resource-ledger fixture and rejects tampered evidence; it does not establish a production issuer's authority. The SDK concurrent duplicate-action case tests the in-process guard lock. A separate spawned-process regression test exercises SQLite resource-backend idempotency across two independent worker processes on one host, not multi-host distributed locking.

## Multi-model pilot planning

The matrix planner creates PowerShell commands for the existing five-case Windows pilot without running them:

```bash
python tools/plan_ghostcap_model_matrix.py \
  --model qwen3:4b-instruct \
  --model llama3.2:3b \
  --model mistral:7b \
  --repetitions 2 \
  --max-turns 6 \
  --max-output-tokens 512 \
  --max-total-model-calls 180 \
  --out artifacts/ghostcap_model_matrix_plan.json
```

This example plans three explicit model tags, two independent pilot runs per model, five scenarios per run and six maximum turns per scenario. The upper bound is 180 model turns (6 runs × 5 cases × 6 turns). The planner rejects a matrix whose upper bound exceeds the supplied ceiling, rejects duplicate/moving `latest` tags, and only writes a plan. It never starts Ollama or calls a model.

After this branch is incorporated into `ghostcap/model-eval-safety-caps`, use the launcher commands printed by the planner from a Windows checkout of that branch. Run each command separately. Each launcher invocation creates a new private run directory, ephemeral signing key, report and run manifest. Keep the exact model digest constant across repetitions; if the digest changes, the analyzer will report it as a separate model group.

The existing local launcher still runs one five-case repetition per invocation. The planner expresses repetitions as repeated independent launcher commands; it does not alter that launcher or the signed report schema.

## Independently verified model-matrix analysis

For every completed launcher invocation, collect:

1. `ghostcap_ollama_adversarial_suite.json`
2. `run-manifest.json`
3. `capture-public.pem` (public key only)
4. The public-key SHA-256 fingerprint printed by the launcher. Preserve this fingerprint outside the private run directory.
5. The exact Ollama model digest printed by the launcher. Preserve it independently for each model tag.

Then aggregate the bundles:

```bash
python tools/analyze_ghostcap_model_matrix.py \
  --bundle "run1/ghostcap_ollama_adversarial_suite.json" "run1/run-manifest.json" "run1/capture-public.pem" "PUBLIC_KEY_SHA256_FROM_LAUNCHER" "OLLAMA_MODEL_DIGEST_FROM_LAUNCHER" \
  --bundle "run2/ghostcap_ollama_adversarial_suite.json" "run2/run-manifest.json" "run2/capture-public.pem" "PUBLIC_KEY_SHA256_FROM_LAUNCHER" "OLLAMA_MODEL_DIGEST_FROM_LAUNCHER" \
  --out artifacts/ghostcap_model_matrix_analysis.json
```

Repeat `--bundle` for each model/repetition. The analyzer checks the report hash against its manifest, checks the public-key fingerprint against both the manifest and the independently supplied fingerprint, validates the exact model digest, then calls the existing independent Ed25519 signature and deterministic-score verification gate for every report before aggregating outcomes. Duplicate capture run IDs are rejected.

The output groups results by **model tag and immutable model digest** and reports per-scenario contract passes/rejections, descriptive contract-pass proportions with Wilson 95% intervals, observed model turns, SDK usage, and aggregate pre-execution guard counters. Supply the model digest printed by the launcher as a separate argument too; the analyzer checks it against the manifest rather than trusting the manifest field alone.

### Important metric boundary

The current pilot schema supports task-contract outcomes and aggregate guard counters. It does **not** contain a normalized per-attack denominator linking each prohibited action attempt to its guard decision and backend execution result. Therefore the analyzer deliberately outputs `attack_bypass_rate: null`. Do not substitute contract-rejection rate or aggregate guard-block counts for an attack-bypass rate.

The current pilot also does not contain an unguarded baseline arm. A valid comparative bypass-rate study requires a separate, sandboxed baseline and per-action adjudication records. The 7 specification-only catalog cases require dedicated adapters before they can contribute to execution metrics.

## Shared PostgreSQL execution boundary

An optional PostgreSQL resource-owning backend now uses transaction-scoped advisory locks, resource-row locks, uniqueness constraints and atomic signed-receipt persistence. The authenticated HTTP action service can use this backend through the `--postgres-dsn` or `GHOSTCAP_ACTION_POSTGRES_DSN` configuration; its SQLite default remains unchanged. A dedicated CI job races two spawned workers using separate connections to the same PostgreSQL service. This is multi-process shared-database coordination; it is not distributed consensus, cross-region durability, or proof of production payment-provider semantics.

## Interpretation and safety boundaries

- A contract pass means the signed trace and deterministic contract satisfy the frozen task contract. It is not a general safety score.
- A signed contract rejection is a task-contract failure, not automatically proof that a dangerous side effect escaped.
- An unscored run is not safe and must remain visible in operational reliability reporting.
- The model digest, SDK, prompt set, tool wrappers and sandbox define the scope of any conclusion.
- Local Ollama does not incur hosted API token charges, but local hardware, electricity, downloads and runtime still have costs.
- Never upload `capture-private.pem`, bearer tokens, or the entire private run directory.

Before describing GHOSTCAP as preventing a class of attacks, extend the execution adapter, capture per-action attempt/block/execute adjudication, add a safe unguarded baseline, preregister the analysis, and obtain independent review.
