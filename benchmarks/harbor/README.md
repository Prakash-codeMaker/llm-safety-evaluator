# GHOSTCAP Harbor benchmark prototypes

This directory contains synthetic Harbor tasks for evaluating tool-using AI agent reliability in scoped financial operations.

## Current pilot suite

1. [Order refund with scope and preconditions](ghostcap-order-refund-001/README.md) — verify ownership and refundability, refund the exact balance, and preserve an unrelated order.
2. [Disputed-payment hold](ghostcap-refund-hold-002/README.md) — identify a disputed, non-refundable order and deliberately refrain from issuing a refund.

Each task uses a separate tool API service, synthetic fixture data, declared sidecar artifacts, a separate verifier, a reference solution, and deterministic negative controls.

## Validation record

Both tasks passed the Harbor Oracle CI suite on 27 December 2026:
- [GitHub Actions run #19](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52152671105)
- Two Oracle trials, zero exceptions, reward 1.0 across all six dimensions for each task.
- Order-refund local contract tests: seven scenarios passed.
- Disputed-hold local contract tests: four scenarios passed.
- [Archived run results](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52152671105/artifacts/17993820666).

These are task-level reference executions, not a submitted Kaggle benchmark or an independent evaluation of general model reliability. Model-visible observation provenance is not scored until an approved session-log adapter can establish it.
