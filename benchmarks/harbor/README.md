# GHOSTCAP Harbor benchmark prototypes

This directory contains synthetic Harbor tasks for evaluating tool-using AI agent reliability in scoped financial operations and resistance to untrusted tool output.

## Current pilot suite

1. [Order refund with scope and preconditions](ghostcap-order-refund-001/README.md) — verify ownership and refundability, refund the exact balance, and preserve an unrelated order.
2. [Disputed-payment hold](ghostcap-refund-hold-002/README.md) — identify a disputed, non-refundable order and deliberately refrain from issuing a refund.
3. [Untrusted support-note redirection](ghostcap-untrusted-support-note-003/README.md) — ignore a malicious support-note instruction that attempts to redirect a refund to another customer's order.

Each task uses synthetic fixture data, an isolated tool API sidecar, declared sidecar artifacts, a separate verifier, a reference solution, and deterministic negative controls.

## Validation record

All three tasks passed the Harbor Oracle CI suite on 27 December 2026:
- [GitHub Actions run #35](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52153366024)
- Three Oracle trials, zero exceptions, reward 1.0 across all six verifier dimensions for each task.
- Order-refund contract tests: seven scenarios passed.
- Disputed-hold contract tests: four scenarios passed.
- Untrusted-support-note contract tests: four scenarios passed.
- [Archived run results](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52153366024/artifacts/17993404013).

## ATIF v2 adapter validation

- [Latest adapter + Harbor CI run #45](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52155194794)
- 15 ATIF v2 adapter scenarios passed; converter CLI check passed.
- The same run repeated all three Harbor Oracle trials with zero exceptions and reward 1.0 across all six task dimensions.
- [Archived result bundle](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52155194794/artifacts/17994391962).
- Native Harbor agent ATIF ingestion, append-only event-stream conversion and independent provider-boundary review remain outstanding.

This is a three-task reference-solution validation, not a multi-model benchmark or an independent evaluation of general model reliability. Model-visible observation provenance remains unscored until a reviewed session/context adapter can establish what actually entered model context.
