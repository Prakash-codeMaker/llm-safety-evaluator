# GHOSTCAP-WitnessBench v0.1 — public unlabelled pilot

WitnessBench is a small synthetic research pilot for testing whether evidence supports a specific agent action and its claimed durable side effect.

## What is public

- `cases.json`: 60 verifier-visible synthetic packages across calendar, refund, and CRM/repository workflows.
- `run_witnessbench.py`: experimental evaluator; it does not read case labels.
- `simulate_witness_faults.py`: deterministic evidence-removal, common-mode, replay, and target-substitution interventions.
- `tests/test_witnessbench.py`: metamorphic regression tests.
- `validate_public_cases.py`: structural checks that do not read a label file.
- `PILOT_PROTOCOL.md`: review and reporting procedure.
- `reviewer_template.csv`: blank independent-review form.

No provisional case labels, hidden-world rationales, adjudication answers, or scoring script are included in this public pilot.

## Run locally

From the repository root:

```bash
python -m pip install -e .
python benchmarks/witnessbench_v0_1/run_all.py
```

Outputs are written to `artifacts/witnessbench_v0_1/`: predictions, synthetic interventions, and a SHA-256 run manifest.

## Reproducible execution

See [the 29 December 2026 execution report](EXECUTION_REPORT_2026-12-29.md) for the three-version CI run, cross-version decision comparison, run artifacts, SHA-256 hashes, broader checks, and limitations. The run executed the 60-case public package and 80 deterministic interventions on Python 3.10, 3.11, and 3.12. It is not independent scientific validation.

## Important status

This is an authored synthetic pilot, not 60 independently executed real-world agent episodes. Its source authority and independence declarations are part of the synthetic fixtures. Its signature dimension is not cryptographically verified by this runner. It does not yet include human-adjudicated labels, external-provider receipts, comparative baseline results, or production agent experiments.

A successful run demonstrates that the code executed on this fixture set. It does not establish benchmark validity, generalization, safety certification, or superiority over another evaluator.

## Research question

Can an evaluator distinguish a validly signed but client-fabricated or incomplete execution record from an independently corroborated durable tool effect—and abstain when the available evidence cannot establish that distinction?

The candidate contribution is still a hypothesis. Existing work already covers outcome verification, evidence-first evaluation, trace integrity, harness reliability, and agent failure attribution. See [the related-work review](../../docs/WITNESSBENCH_RELATED_WORK_AND_NOVELTY.md) and [the research specification](../../docs/WITNESSBENCH_RESEARCH_SPEC.md).

## Independent review

We welcome careful, independent review of case consistency, evidence sufficiency, valid alternative workflows, and the evaluator's PASS/FAIL/UNKNOWN behaviour. Reviewers should use the blank template and follow the blinding procedure in `PILOT_PROTOCOL.md`. Do not send private customer or production data.
