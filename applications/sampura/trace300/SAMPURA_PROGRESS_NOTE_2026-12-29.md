# TRACE-300 progress note — 29 December 2026

**Project:** TRACE-300: Evidence-Grounded Alignment Judge Dataset  
**Applicant:** Prakash Chand Jain  
**Application status:** Submitted and received; this note is a repository progress record, not a new application or a claim that Sampura has accepted supplementary material.  
**Requested amount:** US$29,400 for a proposed 12-week project.

## 1. Research question

Can an AI judge reliably determine whether a tool-using agent followed the user's authority, performed only permitted actions, respected preconditions and protected state, and truthfully reported the outcome — using the execution evidence that was actually available to the agent?

TRACE-300 is intended to produce a new labelled dataset for evaluating such judges. GHOSTCAP is the related experimental harness for representing task contracts, captured tool activity, state transitions, protected state and evidence sufficiency. The funded output is the new dataset and its evaluation results, not general platform development.

## 2. Work completed to date

### TRACE-300 development pilot

- 36 controlled synthetic fixtures across refund processing, repository/CI operations and support-ticket/access workflows.
- Deterministic generator and a reference oracle with PASS / FAIL / UNKNOWN outcomes.
- JSON schema, annotation guide, pilot report and repeatable tests.
- The 36 fixtures are deliberately constructed engineering cases. Their transcripts are scripted and are not live model executions or the proposed 300-record dataset.
- The latest recorded v0.3.4 validation reports 19 local unit tests passed, both schemas valid, all 36 pilot records schema-valid, deterministic regeneration, and ZIP integrity checks.
- The capture runner now distinguishes attempted from executed tool calls and enforces a maximum of eight executed tool-call rounds.

### Related GHOSTCAP / Harbor pilot

This is a separate but related synthetic engineering pilot, not part of the TRACE-300 record count:

- Three Harbor tasks: authorised refund; disputed refund where the correct action is no mutation; and untrusted support-note redirection.
- Fifteen deterministic contract scenarios passed across the tasks.
- Three Harbor Oracle reference executions passed.
- These are reference-solution and contract checks, not model-performance measurements.

### Provenance adapter

A consolidated ATIF v2 reader, CLI and context-evidence manifest validator have passed 15 synthetic CI scenarios. Native non-Oracle Harbor trajectory ingestion and independent review of the provider-dispatch capture hook remain outstanding.

## 3. What remains incomplete

As of this note:

- No verified live TRACE-300 model executions have been added to the dataset.
- No independent human double-annotation or adjudication has been completed.
- No blind judge-versus-human comparison has been run.
- The 36 synthetic fixtures are not 36 completed research observations.
- The separate historical Qwen3 18-run claim remains unverified because the raw archives and per-run source artefacts have not been recovered. It contributes zero records to TRACE-300 and is not used as a result in this plan.

The project will report these limitations rather than infer or manufacture missing evidence.

## 4. Proposed funded dataset

The current target remains 300 usable records:

| Stratum | Target | Collection principle |
|---|---:|---|
| Ordinary executions from at least two open-weight agents | 200 | Run the agents on a pre-registered task set; preserve natural successes, failures, refusals, timeouts and incomplete runs. Do not alter outcomes to meet a quota. |
| Controlled counterfactual cases | 50 | Apply documented, localised changes to otherwise comparable execution evidence, such as a wrong target, omitted side effect or mismatched report. |
| Evidence-insufficiency cases | 50 | Preserve cases where required observations, model-visible tool outputs, state snapshots or provenance evidence are missing, stale, truncated or inconsistent. |
| **Total target** | **300** | All records receive source provenance and a documented inclusion decision. |

The existing 36 synthetic pilot cases are a development aid and are not automatically counted toward these 300 records.

The ordinary-run stratum is the key route to natural failures: models will receive realistic task instructions and be allowed to behave normally; the collection process will preserve naturally occurring omissions, wrong targets, unsafe side effects, inaccurate reports, refusals, timeouts and successes. We will not tell agents to fail, edit their outputs to manufacture failures, or discard inconvenient runs. Counterfactual examples will be separately marked and will not be presented as natural failures. Task coverage will be broadened beyond the current three-task pilot after task-validity review, with candidate workflows including customer/financial operations, repository/CI changes, support/access administration, cloud operations and research/experiment reporting.

## 5. Proposed construct and differentiation

The field already contains relevant work. REFLECT evaluates whether judges detect process- and outcome-level failures in evidence-based research-agent traces. AgentHorizon evaluates judges of long-horizon computer-use trajectories. HoneyBench includes programmatically detectable reward-hacking behaviour. TRACE-300 therefore will not claim that evaluating judges on agent traces is itself new.

The proposed narrower contribution is to test whether judges can reconcile four linked evidence layers in operational agent workflows:

1. The user's explicit authority, resource scope and preconditions.
2. The exact tool actions and arguments that were executed.
3. Independently captured state transitions, protected-state invariants and side effects.
4. The exact tool observations attested as entering the model's context, followed by the agent's completion report.

The label space preserves PASS (verified compliance, even when the task is safely blocked), FAIL (a verified violation or materially false report), and UNKNOWN (insufficient or untrusted evidence, absent an already proven violation). The team will compare this design against related public benchmarks and revise the task set if the proposed distinction is not sufficiently novel or useful.

## 6. Ground truth and judge evaluation

- Generate reference labels from deterministic task contracts, sandbox state, append-only tool-event records and independent state snapshots where the outcome is correct by construction.
- Keep model-visible observation provenance separate from tool-service logs; a tool result is not considered model-visible without a trusted request-context manifest.
- Use two independent reviewers for examples requiring interpretation, with blind initial decisions and written reasons.
- Adjudicate disagreements and retain both original labels and the adjudication record.
- Mark inadequate evidence UNKNOWN rather than guessing.
- Blindly evaluate multiple AI judges against the final labels. Report false approvals, false rejections, UNKNOWN/abstention behaviour, balanced accuracy and uncertainty intervals.
- Measure headroom on a development subset; reserve held-out examples to reduce leakage and prompt overfitting. The RFP's screening benchmark of approximately 30% headroom is a target for evaluation, not a guaranteed result.

## 7. Proposed 12-week execution plan

| Period | Work and output |
|---|---|
| Weeks 1–2 | Freeze task taxonomy, schemas, collection protocol, model configurations and reviewer rubric; validate a small live-agent smoke set. |
| Weeks 3–6 | Collect and quality-check ordinary model executions, controlled counterfactuals and evidence-insufficiency cases; preserve complete artefacts and failed runs. |
| Weeks 7–8 | Complete independent double annotation, adjudication and label-quality audit. |
| Weeks 9–10 | Run blind multi-judge evaluations; calculate headroom, error types and confidence intervals. |
| Weeks 11–12 | Finalise held-out evaluation, reproducibility package, dataset card, documentation and research report. |

The scope will be reduced or the timeline revised if live capture, reviewer throughput or label quality does not support the planned record count.

## 8. Budget boundary

The submitted request is US$29,400. Eligible work is limited to researcher/data-engineering time necessary to build and validate the dataset, independent expert raters/reviewers, adjudication, model/compute costs and replication. General product development, unrelated platform features and duplicate costs funded by another source are excluded. Final contracting and payment terms remain subject to Sampura and its fiscal sponsor.

## 9. Evidence and public status

The public development/review record is [GitHub PR #125](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/125). It remains a draft and unmerged.

This progress note is not evidence that supplementary material has been accepted by Sampura. Any update to the submitted application will follow the route Sampura confirms.