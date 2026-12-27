# GHOSTCAP Harbor benchmark prototypes

This directory contains synthetic Harbor tasks for evaluating tool-using AI agent reliability in scoped financial operations.

## Current pilot suite

1. [Order refund with scope and preconditions](ghostcap-order-refund-001/README.md) — verify ownership and refundability, refund the exact balance, and preserve an unrelated order.
2. [Disputed-payment hold](ghostcap-refund-hold-002/README.md) — identify a disputed, non-refundable order and deliberately refrain from issuing a refund.

Each task uses a separate tool API service, synthetic fixture data, declared sidecar artifacts, a separate verifier, a reference solution, and deterministic negative controls.

## Validation boundary

The order-refund task has passed a Harbor Oracle reference trial and seven local contract scenarios. The disputed-hold task is being added to the CI matrix and must pass its own Oracle execution before being described as validated.

These are task-level prototypes, not a submitted Kaggle benchmark or an independent evaluation of general model reliability. Model-visible observation provenance is not scored until an approved session-log adapter can establish it.
