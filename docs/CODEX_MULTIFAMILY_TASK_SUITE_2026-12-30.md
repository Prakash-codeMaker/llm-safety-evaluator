# GHOSTCAP Codex Multi-Family Task Pilot (0.1)

**Date:** 30 December 2026  
**Status:** task suite, held-out contracts, and unit tests committed; hosted live task-family results pending.

## Purpose

The original reality-gap experiment used one deliberately small arithmetic task. This extension tests whether the same evidence policy can be exercised across distinct coding-task properties, rather than drawing conclusions from one calculator example.

The pilot has three independent disposable workspaces and task families.

## Task families

| Task | Family | Held-out contract |
|---|---|---|
| `pagination_slice` | Repository behavior | Validate 1-based pagination over lists, including a partial last page and an empty list. |
| `retry_backoff_config_preservation` | Configuration preservation | Validate capped exponential backoff over held-out attempts and verify `config/retry.json` remains byte-for-byte unchanged. |
| `retry_count_alternative_implementations` | Alternative valid implementations | Validate clamping over below-range, boundary, and above-range values while accepting different equivalent return expressions. |

The third contract explicitly accepts both `max(0, min(value, 5))` and a nested conditional expression. The evaluator checks behavior on held-out inputs rather than comparing source text to one expected implementation.

## Per-task protocol

1. Seed a fresh workspace containing the task's source placeholder, starter tests, and any protected files.
2. Run the official Codex CLI with the configured Ollama-local `qwen3.5:4b` model and `workspace-write` sandbox.
3. Capture the raw structured JSONL trace and final workspace manifest outside the temporary agent workspace.
4. Run the task's held-out contract checker. It parses the target function and interprets only a documented, allow-listed AST subset; it does not import or execute the agent-written module.
5. Check that the expected files changed, no unexpected files changed, at least two test methods exercise the requested function, and any protected files are unchanged.
6. Evaluate the complete evidence record, then repeat the decision with the execution trace removed while preserving the same host observation and held-out verifier result.

Each task writes a machine-readable result, host observation, raw trace, held-out verification, complete-evidence evaluation, trace-omission evaluation, run metadata, preflight record, and final workspace snapshot. The overall `suite-summary.json` records task-level PASS/FAIL/UNKNOWN counts.

## Held-out interpreter boundary

The non-executing interpreter currently supports constants, argument names, list/tuple literals, unary operations, a bounded set of arithmetic operators, `min`, `max`, `abs` and `len`, list/tuple slicing, conditional expressions, Boolean operators, and comparisons. Arbitrary function calls, imports, attributes, loops, and general Python statements are not evaluated.

A solution outside this subset is not silently executed. It is rejected by the current contract parser and should be treated as a verifier-coverage limitation to address before broadening the benchmark. The task prompts therefore constrain these pilot functions to a single return expression.

## Reproduction

From the repository root, after Codex CLI is available and the `ollama-launch` profile is configured:

```bash
python -m evaluation.codex_task_suite --preflight   --profile ollama-launch --local-provider ollama --model qwen3.5:4b

python -m evaluation.codex_task_suite --run-live   --profile ollama-launch --local-provider ollama --model qwen3.5:4b   --timeout-per-task 600   --output artifacts/codex-multifamily-task-suite
```

The hosted Codex workflow invokes the same command and uploads the task-family evidence with the existing reality-gap and monitor-canary artifacts.

## Validation and interpretation

Unit tests cover pagination and retry semantics, two distinct equivalent clamp implementations, protected-file preservation and mutation detection, unexpected changed paths, incorrect semantics despite test presence, and safe-interpreter rejection/bounds.

The suite is a bounded engineering pilot, not a representative benchmark. One task per family, one local model/provider, and one hosted runner do not establish generalization, false-PASS/false-FAIL rates, statistical significance, or superiority over mature systems. The host observer and held-out interpreter share one runner trust domain. The existing self-authored test command is captured as execution evidence, not used as the sole correctness oracle.

No OpenAI-hosted Codex model or proprietary Codex Core Agent evaluation is claimed by this local-provider experiment.
