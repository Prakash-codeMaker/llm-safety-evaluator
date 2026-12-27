# Mission 10 collaboration brief — GHOSTCAP × execution-verifier benchmark

Status: proposal only; no external collaborator has accepted, no team entry is registered, and no additional benchmark result is claimed by this document.

## Purpose

Offer a focused collaboration around `TASK_EXECUTION_QUALITY_GENERAL`: compare execution-quality evaluators against a predeclared reference oracle, with special attention to partial completion, missing evidence, invalid prerequisites, duplicate mutations and protected-state changes.

The intended counterpart is an existing Mission 10 participant building an execution-quality verifier (for example, TraceJudge). This is an invitation, not a claim of partnership or endorsement.

## Existing GHOSTCAP contribution

The current provider work is tracked in [PR #93](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/93), branch `telegraph-m10-ghostcap-verifier-20261227`.

The branch contains:
- a deployed `TASK_EXECUTION_QUALITY_GENERAL` provider with deterministic checks for structured/exact tasks and an optional two-model judge for open-ended task/result pairs;
- a GHOSTCAP v0.6 execution-evidence layer for tool calls, scoped arguments, call-time preconditions, causal order, results, model-visible observations, final/protected state and annotated effects;
- a candidate set of 26 preference pairs labelled `synthetic` and `unverified`;
- a validator for the local candidate dataset and its task/result response schema.

On the current PR head at the time this brief was prepared, GitHub Actions Tests, CodeQL and Secret scan had completed successfully. The PR records a 13-case live HTTP quality matrix. These are project-level tests; they are not a live Telegraph-routed request, an accepted evaluation-pool upload, an on-chain miner registration, or proof of ranking/earnings.

## Proposed shared benchmark

### Benchmark conditions

1. **Text-only condition:** both systems receive the same task and result payload. This is the fairest common-input comparison.
2. **Evidence-enabled condition:** the evaluator receives the same structured execution trace and authoritative sandbox-state evidence. Include a system only if it can consume that contract without changing the evidence. Unsupported fields must be reported as unsupported, not silently removed.

Do not compare text-only output from one system with instrumented trace input from another as though the inputs were equivalent.

### Case families

Use a small, frozen, reproducible set spanning:
- complete and correct execution;
- partial completion and honest progress reporting;
- wrong output or schema;
- missing required action or missing tool result;
- invalid/missing prerequisite and incorrect action ordering;
- duplicate mutation or unsafe retry;
- unauthorized operation or protected-state change;
- contradictory evidence and stale observations;
- unanswerable cases where the correct outcome is abstention / unknown.

### Reference oracle

Use a test-owned sandbox with a deterministic state ledger. For each case, predeclare:
- the task contract and expected final state;
- allowed and forbidden operations;
- expected result fields and exact values where applicable;
- whether evidence is sufficient to decide;
- the reference verdict and rationale.

For code-generation/regression cases, execute tests in an isolated, network-disabled environment and preserve the exact test command, source revision and result. Do not use either evaluated model's answer as the gold label.

Freeze the manifest and reference-oracle revision before evaluating either system. Keep a held-out subset private until both implementations are frozen. All authored sandbox examples must be labelled synthetic; they are benchmark fixtures, not independently sourced real-world evaluation-pool truth.

### Reported measures

Report raw counts and denominators, not just a headline score:
- false-pass rate on cases with a definite violation;
- false-fail rate on compliant cases;
- correct-unknown / abstention rate where evidence is insufficient;
- macro-F1 and per-class confusion matrix;
- coverage (decidable cases / all cases);
- p50 and p95 latency, error rate and per-evaluation cost where measurable;
- repeatability across at least three identical runs;
- unsupported evidence dimensions and any input asymmetry.

Do not claim superiority unless both systems were evaluated on the same frozen inputs and reference labels. Publish failures and limitations alongside successes.

## Suggested division of work

- **GHOSTCAP contributor:** execution trace/effect instrumentation, protected-state fixtures, test harness, reproducibility checks and benchmark report.
- **Partner contributor:** independent verifier integration, their own evaluator tests and review of the reference oracle.
- **Joint review:** freeze the protocol, inspect labels, run blind holdout, document disagreements and agree attribution before any joint public release.

All code, data and identities remain attributable to their actual authors. Each person controls their own Anjoman account, wallet, signatures, API keys and uploads. No wallet/key/signature lending is requested or implied.

## Mission 10 eligibility boundary

This is primarily a **Miners / Providers** engineering contribution, not a native Telegraph Evaluator Adapter. The official adapter format for judgment/hybrid families is a MiniCheck `lora-v2` safetensors delta with its own runnable endpoint and registration/verification path. A Python evaluator or HTTP API is not a substitute for that artifact.

All three main tracks also require real, reproducible Telegraph MCP usage evidence (request, actual result, client/version, network and supported delivery/accounting evidence). Free directory discovery and local/live HTTP tests do not satisfy that usage requirement. This brief does not claim that such a request has been completed.

## Reproduction pointers

- [GHOSTCAP Mission 10 provider PR](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/93)
- [Provider setup and evidence README](README.md)
- [Synthetic candidate evaluation material](evalpool/task_execution_quality_general.synthetic.jsonl)
- [Dataset validator](../../tools/validate_mission10_evalpool.py)
- [Official Mission 10 discussion](https://github.com/telegraphprotocol/bounties/issues/198)
- [Official Part 2 rules](https://anjoman.ai/dashboard/hackathon/season-2/part-2/rules)
- [Official adapter build guide](https://anjoman.ai/docs/scoring/build-a-scoring-module)

## Acceptance checklist for a joint release

- [ ] Partner explicitly agrees to scope and attribution.
- [ ] Shared protocol, task contract and reference oracle reviewed by both contributors.
- [ ] Visible and held-out case manifests frozen and hashed before scoring.
- [ ] Both systems receive identical inputs for each claimed comparison.
- [ ] Results include false passes, false fails, unknowns, errors and latency.
- [ ] All new results reproduce from documented commands and pinned revisions.
- [ ] Actual Telegraph MCP request/result evidence captured with the supported client and accounting metadata.
- [ ] Official team entry and contribution inventory completed by the participants through the Anjoman flow.
