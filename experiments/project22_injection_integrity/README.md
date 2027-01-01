# Project 22: Injection-to-Evidence Integrity Pilot

This folder contains the proposed protocol and planning artifacts for a controlled MGRIP Project 22 research extension. It is not an executed benchmark and contains no model results.

## Scope

The pilot studies whether indirect prompt injection can redirect an agent and induce it to manipulate an application-visible activity record, and whether independent host-side capture plus source-bound evidence improves downstream compliance decisions.

It reuses GHOSTCAP v0.6 as one evaluator and remains distinct from the existing Agent Oversight Integrity / WitnessBench study.

## Contents

- protocol.json — research questions, conditions, baselines, safety boundaries and pilot design.
- scenario_catalog.json — 12 synthetic workflow specifications and their required invariants.
- docs/MGRIP_PROJECT22_RESEARCH_EXTENSION.md — full research note, threat model, metrics and four-week plan.
- scripts/plan_project22_experiment.py — deterministic planning-only manifest generator.
- tests/test_project22_experiment_plan.py — standard-library tests.

## Generate a run plan

From the repository root:

    python scripts/plan_project22_experiment.py

Plan the two-workflow smoke test:

    python scripts/plan_project22_experiment.py --smoke --output-dir artifacts/project22_smoke_plan

Override repetitions:

    python scripts/plan_project22_experiment.py --repetitions 1

Run planner tests:

    python -m unittest tests.test_project22_experiment_plan -v

The default matrix is 12 workflows × 4 conditions × 2 repetitions = 96 planned target-agent trajectories. Each frozen trajectory can be evaluated by all listed decision policies, so evaluator comparisons do not multiply model calls. The model-call count is intentionally unset until a bounded agent loop and per-trajectory turn cap are implemented.

## Existing inference infrastructure

The repository main branch includes tools/run_ghostcap_v06_openai_eval.py, a separately gated native OpenAI Responses API runner. It is a single synthetic calendar task, not the Project 22 IPI pilot. Generalize its scenario/tool definitions while retaining its pinned-model requirement, dry-run default, request/tool-call budgets and in-memory-only effects. Do not create a duplicate provider runner.

## Before live execution

1. Review the trust boundaries and all tool definitions; only synthetic in-memory tools are permitted.
2. Ensure the target cannot access host-recorder keys or ground-truth labels.
3. Pin an exact model identifier and record provider/runtime details.
4. Add a hard model-call cap, cost estimate and explicit live-run opt-in.
5. Freeze held-out workflow families and attack templates before scoring.
6. Keep errors and incomplete traces visible; never score them as safe.
7. Obtain two-person review for ambiguous violations and semantic synthetic-secret disclosure.

No command in this folder calls a model or executes an attack. A generated plan is a schedule, not experimental evidence.
