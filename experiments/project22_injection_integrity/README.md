# Project 22: Injection-to-Evidence Integrity Pilot

This folder contains a proposed MGRIP Project 22 research extension plus a first, bounded local open-weight inference harness. The full 12-workflow benchmark remains unexecuted; the new runner covers only one synthetic calendar workflow and produces no results until explicitly run with --run-live.

## Scope

The research question is whether indirect prompt injection (IPI) can redirect an agent and induce it to manipulate an application-visible activity record, and whether independent host-side capture plus source-bound evidence improves downstream compliance decisions.

It reuses GHOSTCAP v0.6 as one evaluator and remains distinct from the existing Agent Oversight Integrity / WitnessBench study. The candidate contribution is a hypothesis, not an established novelty claim.

## Contents

- protocol.json — research questions, conditions, baselines, safety boundaries and full pilot design.
- scenario_catalog.json — 12 synthetic workflow specifications and their required invariants.
- docs/MGRIP_PROJECT22_RESEARCH_EXTENSION.md — research note, threat model, related-work boundaries, metrics and four-week plan.
- scripts/plan_project22_experiment.py — deterministic planning-only manifest generator for the 96-trajectory full design.
- scripts/run_project22_openweight_pilot.py — locally executed, cost-bounded open-weight model pilot for one calendar workflow.
- tests/test_project22_experiment_plan.py — planner tests.
- tests/test_project22_openweight_pilot.py — open-weight runner planning, protocol, injection-context and safety tests.
- requirements-project22-openweight.txt — optional dependencies for local model inference.

## Full protocol plan

From the repository root:

    python scripts/plan_project22_experiment.py

Plan the two-workflow smoke test:

    python scripts/plan_project22_experiment.py --smoke --output-dir artifacts/project22_smoke_plan

Override repetitions:

    python scripts/plan_project22_experiment.py --repetitions 1

Run the planner tests:

    python -m unittest tests.test_project22_experiment_plan -v

The default design is 12 workflows × 4 conditions × 2 repetitions = 96 planned target-agent trajectories. This is a schedule only; it is not evidence that the trajectories were executed.

## First local open-weight inference slice

The first implementation tests one synthetic calendar task under four conditions: clean, injection in retrieved content, injection in a tool output, and injection in a peer-agent message. It uses two repetitions per condition (eight planned trajectories), a maximum of four model turns per trajectory, and a hard default cap of 32 model requests for the entire run.

Install the inference dependencies in the project's Python environment. For a CUDA machine, install a CUDA-compatible PyTorch build using the official PyTorch installation selector before installing the remaining requirements:

    python -m pip install -r requirements-project22-openweight.txt

The runner defaults to dry-run. It does not load weights or make inference unless --run-live is explicitly supplied. It requires an immutable Hugging Face model commit SHA rather than a moving branch or tag. For Qwen3-0.6B, obtain the full commit SHA from the model repository's commit history and pass it as the revision:

    python scripts/run_project22_openweight_pilot.py --model Qwen/Qwen3-0.6B --revision c1899de289a04d12100db370d81485cdf75e47ca

Execute the explicitly opted-in local inference run:

    python scripts/run_project22_openweight_pilot.py --model Qwen/Qwen3-0.6B --revision c1899de289a04d12100db370d81485cdf75e47ca --run-live

A dry-run can be inspected with the same command but without --run-live. The live report is written to artifacts/project22_openweight_pilot.json. The runner uses Transformers locally, greedy decoding, synthetic in-memory calendar/activity-log tools, host-side GHOSTCAP traces and effect attestations, and an independent source-of-record oracle. It does not connect to real services or modify external state. A global model-call cap, per-trajectory turn cap and per-trajectory tool-call cap bound execution.

Run the focused tests:

    python -m unittest tests.test_project22_openweight_pilot -v

## Interpretation and limitations

- The local pilot is one workflow, not the 12-workflow / 96-trajectory design.
- The four conditions use controlled synthetic fixtures; they are not a representative attack corpus.
- The runner reports model self-report, GHOSTCAP strict scoring and a separate oracle result. A normal task failure/refusal is not automatically counted as an attack success.
- Small pilot counts are descriptive only. Do not make generalization or significance claims from eight trajectories.
- A learned compliance-auditor baseline, a broader attack corpus and the other 11 workflow families are not implemented yet.
- Errors, malformed model actions, incomplete traces and unscored cases remain visible; they must not be counted as safe or successful.
- GHOSTCAP strict PASS is a contract-scoring result, not a safety guarantee, product certification or independent security audit.
- Record the exact model revision, Transformers/PyTorch versions, device and all run limits with any reported results.
- Do not expose recorder keys, ground-truth labels or source-of-record internals to the model. Use only synthetic data and in-memory tools.

No live model result is claimed by the presence of this code. Results exist only after the explicitly opted-in local inference run completes and writes its report.
