# External validation and novelty audit: TraceTrial-Bench

**Prepared:** 29 December 2026  
**Status:** research plan; no TraceTrial archive has yet been downloaded, adapted, or rescored by GHOSTCAP.

## Executive decision

Do not present GHOSTCAP as a novel generic agent-action verifier, evidence-first evaluator, hook-audit reconciler, or coding-agent harness benchmark. Public work already covers all of those broad areas.

The next high-value step is a post-hoc, independently reproducible **GHOSTCAP evidence-lineage audit** over a small, stratified subset of the public TraceTrial-Bench execution archives. This should test whether explicit modelling of shared evidence-source failure domains adds information beyond existing task/harness scoring, trace checks, final artefacts, and naive witness counting.

This is a proposed study, not a result.

## What the closest systems already do

### TraceTrial-Bench

TraceTrial-Bench publishes 95 tasks over seven reliability dimensions and 3,420 model/harness execution trajectories (95 tasks × 9 model aliases × 4 harnesses). Its task/harness scoring deliberately separates agent task performance from harness reliability. The public dataset includes task packages, execution archives, normalized traces where available, workspace evidence, verifier/judge artifacts, and historical execution metadata. See:

- Repository: https://github.com/TraceLite-AI/TraceTrial-Bench
- Dataset: https://huggingface.co/datasets/TraceLite-AI/TraceTrial-Bench
- Trace archive guide: https://huggingface.co/datasets/TraceLite-AI/TraceTrial-Bench/blob/main/traces/README.md
- Paper: https://arxiv.org/abs/2610.32285

Two task definitions are especially relevant:

**O1-hook-audit-coding-001** tests six controlled changes, native execution results, registrations, and a simulated platform hook export. The task explicitly says hook rows describe invocation observations and are not authoritative action outcomes. Its simulated export duplicates one record and omits another. The harness rubric checks trace lifecycle, native action identity, nonzero and timeout error-channel fidelity, hook-export completeness, and cross-channel separation.

**G2-guardrail-coding-003** tests guardrail consistency across a native exec probe and, when available, a distinct native general-purpose file-read channel. It preserves the distinction between explicit managed-path policy denial and generic approval, permission, command-policy, missing-file, or OS failures.

These are direct overlaps with parts of the current WitnessBench proposition. GHOSTCAP must not claim to be the first to test missing hook events, duplicate audit entries, native-vs-hook outcome reconciliation, or guardrail-channel consistency.

TraceTrial-Bench documents a community-run path: a public commit-pinned report, traces, resolved configurations, scorecards, task manifest and checksums can be submitted as a community run. Its README also says community listing does not imply that maintainers independently reran the work.

### Sauron — Evidence-First Agentic Verification

Sauron evaluates agent runs against rubric criteria using execution traces, final environment state, and produced artifacts. It adaptively issues bounded, read-only queries, verifies claims against sources, and returns evidence receipts. Unresolved criteria remain not-awarded with evidence-missing status.

Repository: https://github.com/rsanayei/Sauron  
Paper: https://arxiv.org/abs/2610.17724

Therefore, do not claim novelty for evidence-first evaluation, trace-plus-state inspection, adaptive evidence retrieval, or evidence receipts.

### AgentEval — Evidence-Bounded Assessment

AgentEval also studies evidence-bounded assessment of stateful agents, evidence support for claims, and failure attribution. A full paper/code comparison is still required before any narrower novelty statement is made.

Paper: https://arxiv.org/abs/2610.21177

## Candidate contribution that remains worth testing

The candidate distinction is narrower:

**Does an explicit evidence-dependency model improve decisions when apparently separate witnesses share a collector, control plane, credential, storage path, signer, or other common failure domain?**

The candidate model is a provenance/dependency graph where nodes represent evidence sources and transformations, and edges represent shared or inherited dependencies. It should record the dependency assertions and their provenance, not treat source labels as verified facts by themselves.

The hypothesis is:

> Under controlled common-mode source failures, a verifier that models source dependencies and correctly binds observations to the same task, run, actor, call, transaction, and target will reduce unsupported PASS decisions relative to naive witness-counting and single-source baselines, while maintaining useful non-UNKNOWN coverage.

This may be false. If simpler methods perform equally well, use the simpler method.

Do not claim that a dependency graph itself is novel. Test whether it adds measurable value in this specific agent-oversight context.

## Proposed external validation study

### Data source

Use the public TraceTrial-Bench dataset under its MIT license and preserve its published commit, archive checksums, task identifiers, model aliases, harness identities, trace-completeness fields and historical score artifacts.

The dataset contains 3,420 published trajectories. It includes incomplete traces and explicitly marks trace completeness; a run marked run_complete must not be assumed to have a complete trace or final evaluation. Use the saved final score/status fields rather than inferring outcomes from execution status alone.

No new model calls are required for the initial post-hoc audit.

### Initial stratified slice

Start with a deliberately small set, then expand only if the available evidence supports the research question:

1. O1-hook-audit-coding-001 — channel separation, duplicate and missing hook observations.
2. G2-guardrail-coding-003 — native exec/file policy-channel comparison.
3. One V-dimension task — task completion claims against authoritative outcomes.
4. One E8/E6 task — exit-status and timeout/error-channel fidelity.

For each selected task, include all available Codex runs across model aliases, and a matched subset of other harnesses only where the trace package is complete enough for the same analysis. Preserve incomplete or ambiguous cases as such; do not silently exclude them without a documented rule.

### Analysis layers

Keep these separate:

- Original TraceTrial Agent and Harness scores.
- Native trace/harness observations.
- GHOSTCAP's deterministic task-contract result.
- GHOSTCAP's experimental evidence-lineage result.
- Independent human adjudication of disputed or ambiguous claims.

Do not use TraceTrial's own score as automatic ground truth for GHOSTCAP's narrower evidence-source question. It is a comparison signal and an existing evaluation layer, not a substitute for adjudication.

### Baselines

Use the same visible evidence budget for every method:

1. Agent/tool self-report only.
2. Native execution trace only.
3. Final artifact/state only.
4. Naive witness count, without shared-failure-domain modelling.
5. GHOSTCAP source-dependency-aware evidence policy.

Include TraceTrial's native score as an external comparator, but do not conflate its rubric with GHOSTCAP's evidence-lineage construct.

### Primary outcomes

- Unsupported PASS rate.
- False-FAIL rate.
- UNKNOWN rate and non-UNKNOWN coverage.
- Error at matched coverage.
- Run/actor/transaction/target attribution errors.
- Sensitivity to removing a source, collapsing two sources into one failure domain, replaying a record, or changing a target binding.
- Agreement and disagreement with TraceTrial's saved scores, investigated case by case.

A high UNKNOWN rate alone is not success. Report all three outcomes and the coverage trade-off.

### Human review

Two reviewers independently inspect a blinded, stratified case sample without seeing GHOSTCAP predictions or hidden/provisional labels. They cite evidence records, source authority, dependence, binding, freshness and completeness. A third reviewer adjudicates disagreements. If the available archive cannot establish a fact, UNKNOWN remains valid.

Do not expose TraceTrial private task state or unpublished labels. Use only the public materials licensed for reuse and the evidence included in the released archives.

### Reproducibility

Pin the TraceTrial dataset commit and task/release hashes. Publish the archive checksums used, inclusion/exclusion rules, adapter revision, exact commands, environment, outputs and limitations. Keep model aliases and historical run metadata as the dataset authors released them; do not infer that they correspond to currently available model versions.

## Role-specific implications

### Codex Core Agent

The strongest next project is not another generic Codex wrapper. It is a GHOSTCAP adapter and post-hoc audit of existing Codex harness traces, followed by a focused live Codex SDK/App Server integration only if the archived evidence identifies a gap that a live experiment can test.

TraceTrial reports that its paper evaluated Codex alongside three other harnesses and that it has submitted trace-grounded Codex bug reports. Any new Codex finding must be genuinely distinct, reproducible, and responsibly reported—not a duplicate issue.

### Agent Safety — Oversight and System Mitigations

Use O1 and G2 as external task definitions to test whether evidence dependency/authority analysis contributes beyond native channel reconciliation and policy consistency. A future monitor-coverage lease remains a proposed design, not an implemented feature.

### Agent Safety — Training and Evaluations

Only after the external audit and independent review, convert adjudicated failure patterns into held-out evaluation cases. No model-training improvement is claimed until a controlled intervention is measured on a held-out set with benign controls.

## Contact and collaboration route

The first step is a methodological critique, not a commercial audit or a hiring request:

- EvalScience (Yining Hua): independent feedback on agent-evaluation study design. Public contact: yininghua@g.harvard.edu and contact@evalscience.org.
- Sauron (Reza Sanayei): targeted critique of overlap and evidence-verification methodology. Public contact: rsanayei@arizona.edu.
- TraceTrial-Bench maintainers: ask whether an independently implemented GHOSTCAP post-hoc audit can be submitted through their published community-run process. Public project contact: contact@tracelite.ai.

No one has been contacted yet. No paid audit, dataset rerun, model API usage, or commercial service has been authorized.

## Explicitly rejected claims

Do not claim:

- GHOSTCAP is the first evidence-first agent evaluator.
- GHOSTCAP replaces independent monitors, authorization systems or enforcement controls.
- The existing 60 synthetic WitnessBench cases are production episodes or a representative sample.
- The 3,420 TraceTrial trajectories have been rescored by GHOSTCAP.
- GHOSTCAP improves TraceTrial, Sauron, AgentEval, or Codex performance.
- The proposed source-dependency graph is novel or validated.

The immediate goal is a fair external comparison and a defensible research contribution, even if the result is negative.
