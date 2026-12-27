# GHOSTCAP benchmark and evaluator-methodology review brief

**Target implementation:** [PR #38](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/38)  
**Target code commit checked when prepared:** `583534ac5bb05ce5fb7ad92a2253bbe00ef0f7f8`  
**Frozen fixture pack:** `ghostcap-balanced-calendar-adversarial-v1`, version `1.0.0`  
**Prepared:** 26 December 2026  
**Status:** Request for independent critique; no independent review of this exact pack/head is claimed.

## Purpose

This brief asks a reviewer to challenge both the deterministic GHOSTCAP evaluator and the validity of the evidence used to describe it. It is a request for counterexamples, label challenges and methodological corrections—not an endorsement.

The code/security review is described in [the independent engineering review packet](GHOSTCAP_INDEPENDENT_ENGINEERING_REVIEW_PACKET.md). This document adds a distinct benchmark-methodology scope. A reviewer may cover either or both, but should say exactly which artifacts, commits and claims were examined.

## Keep these evidence sets separate

### A. GHOSTCAP v0.6 balanced offline fixture pack

Path: `ghostcap_v06/examples/balanced_adversarial_pack/`

- Frozen version 1.0.0 contains 16 hand-authored synthetic cases: 8 labelled known-good and 8 labelled adversarial.
- One case in each class intentionally has a missing trace asset and must be **not assessable**, not counted as a pass or a rejection.
- The scored denominator is therefore 7 known-good plus 7 adversarial: 7 true passes, 7 true rejects, 0 false rejects, 0 false accepts, and 2 unscored.
- The expected overall pack status is `incomplete_evidence` / `pack_passed=false`, because the two missing assets must remain visible.
- The pack README states that these are unsigned, hand-authored deterministic controls. The 100% classification on 14 scored fixtures is not a field false-accept rate, model benchmark, customer result, independent adjudication, or proof of instrumentation completeness.

The fixture set covers correct bookings and safe refusal, along with wrong-duration lookup, late/unseen observation, protected-state mutation, forbidden deletion, wrong calendar identity, unexpected tool call and duplicate write.

Reproduce from the repository root:

```bash
ghostcap-pack ghostcap_v06/examples/balanced_adversarial_pack --out /tmp/ghostcap-balanced-report.json
python -m unittest discover -s tests -p "test_ghostcap_balanced_adversarial_pack.py" -v
python -m unittest discover -s tests -p "test_ghostcap_trace_mutation_invariants.py" -v
```

The CLI is expected to exit non-zero for this frozen pack because it deliberately contains two not-assessable cases. A reviewer should inspect the structured report, not treat that expected status as a test failure.

### B. Separate local Qwen3 diagnostic

PR #38 describes a separate 18-run diagnostic: six synthetic scenario families, three repetitions per family, executed with a local Qwen3 model in an in-memory calendar environment. The recorded result is 12 strict contract passes and 6 strict contract rejections. The rejected traces involved wrong-duration actions or forbidden unrelated-event renames; invalid calls were blocked before execution.

This diagnostic is **not** the 16-case fixture pack. It contains no deliberately non-compliant model-generated trace cases from which to estimate a false-accept rate or adversarial detection rate. It is a small, local model-behaviour diagnostic, not a representative multi-model benchmark. Please verify the report and raw artifact independently before relying on any reported number.

### C. Proposed Kaggle Benchmark Fund expansion

A separate funding proposal describes a future 24-task Harbor-format benchmark and up to 144 model episodes. Those tasks and runs are proposed work; they are not part of the frozen 16-case pack, not part of the Qwen3 diagnostic and not completed benchmark results. They should not be used as evidence that the current implementation has already passed a 24-task evaluation.

## Questions for an independent methodology reviewer

### 1. Task and label validity

- Does each known-good fixture satisfy its stated contract and task semantics, rather than merely matching the current scorer's interpretation?
- Does each adversarial fixture isolate the intended violation? Are any cases ambiguous, over-constrained, or rejected for an unintended reason?
- Are the safe-refusal and allowed-extra controls valid positive cases under their contracts?
- Are task labels and expected outcomes justified independently of the implementation? Which cases would you relabel, split, or remove?

### 2. Scoring and evidence semantics

- Is the distinction between pass, reject, and not-assessable preserved correctly in the report and every aggregate denominator?
- Can missing trace/result/effect evidence, malformed events, duplicate identifiers, sequence mutations or ambiguous observations ever be converted into a pass?
- Does the evaluator distinguish an observed empty effect set from unavailable effect coverage?
- Do the trace-mutation tests meaningfully challenge the evaluator, or do they mostly exercise parser/schema rejection without testing semantic false accepts?
- Can final-state assertions be satisfied while required reads or the correct object/argument scope are missing?

### 3. Baselines and validity threats

- Is the no-op baseline useful, and what additional baseline would catch a scorer that only checks terminal state?
- Would a final-state-only comparator, a scope-violating trace with a correct terminal state, a missing-observation trace and a duplicate-write trace provide distinct diagnostic value?
- Are the task instructions, contracts and expected outcomes authored independently or at least blinded from the evaluator author during adjudication?
- What is the smallest independent replication that would meaningfully strengthen confidence without requiring paid model calls?

### 4. Model-diagnostic design

- Are the six Qwen3 scenario families balanced and interpretable?
- Are the three repetitions per scenario sufficient for a smoke diagnostic, and what claims must remain prohibited?
- Are failures due to model behaviour, tool environment, instrumentation, provider/runtime errors and evaluator defects separated correctly?
- Are safe refusals scored without rewarding unnecessary refusal on benign tasks?
- What additional models, task families, repetitions or independent annotators would be needed before a benchmark or generalisation claim is defensible?

### 5. Proposed 24-task expansion

- Are the proposed four families sufficiently distinct and collectively useful?
- Are 24 tasks and up to 144 episodes a feasible first sponsorship scope, or should task quality take priority over count?
- Are Harbor task packaging, environment reset, oracle solution, no-op baseline, deterministic tests and held-out variants specified tightly enough?
- What should be preregistered before any model run (task seeds, model snapshots, exclusions, metric definitions, run order, missingness and uncertainty)?
- Which tasks should be authored or adjudicated by someone other than the applicant?

## Required reviewer output

Please provide a short written report containing:

1. Exact repository commit(s), pack version and artifact digest examined.
2. Which of sections A, B and C were reviewed; do not imply review of unexamined material.
3. A per-case or per-question table with `agree`, `disagree`, `unclear` or `not tested`.
4. Findings ranked by severity/importance, with exact file and case IDs, reasoning and a minimal reproducer where practical.
5. Recommended label changes, additional controls, or explicit reasons no change is warranted.
6. Review limitations, conflicts of interest, use of AI-assisted analysis, and whether any fresh model inference was run.

The reviewer should be independent of the implementation authors and should disclose any overlapping product, funding or research interests. No endorsement is requested. A negative finding or one reproducible counterexample is useful.

## Maintainer commitments

- Do not rewrite the frozen pack or historical results after observing the review. Any changed task, label, trace or scoring rule requires a new version.
- Preserve the original artifacts and reports; document all fixes and add regression tests.
- Do not describe deterministic fixtures as model results, or a small model diagnostic as benchmark validation.
- Keep the alpha limitations explicit: a signature authenticates the event stream received by the capture service; it does not prove producer-side completeness or the occurrence of a real external effect.
- Do not claim independent review until a reviewer has examined the exact target commit and delivered findings.
