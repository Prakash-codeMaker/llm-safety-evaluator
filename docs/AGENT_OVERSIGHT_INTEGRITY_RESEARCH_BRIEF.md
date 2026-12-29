# GHOSTCAP: Agent Oversight Integrity

**Research status:** early research-engineering project; synthetic pilot; candidate contribution unproven.

## First-principles question

When an AI agent can change its environment—and may be able to interfere with the systems observing it—what evidence is sufficient to establish that the agent acted within its authority, that the observation process remained trustworthy, and that the claimed durable outcome was actually caused by that execution?

The central proposition is not that one monitor or evaluator can guarantee agent safety. It is that an oversight decision should expose the quality and limits of the evidence on which it depends.

## Current hypothesis

A verifier that models evidence-source dependencies and binds durable effects to the correct task, run, actor, call, transaction, and target will reduce unsupported PASS decisions under event forgery, omission, replay, source compromise, and state substitution compared with simpler signature-only, trace-only, final-state-only, and naive-majority baselines—without unacceptable loss of non-UNKNOWN coverage.

This hypothesis has not been tested in a fair baseline comparison. It may be falsified by simpler methods performing equivalently, by realistic integrations failing to expose sufficient source metadata, or by the added conservatism producing unacceptable uncertainty or false rejection.

## What exists today

- GHOSTCAP v0.6: a deterministic evaluator for captured tool-use traces against explicit task contracts.
- Capture/evidence work: server-side run identity and sequence, sealing, and signatures over submitted evidence in the documented alpha design.
- WitnessBench v0.1: 60 authored synthetic evidence packages across calendar, refund, and CRM/repository workflows.
- Experimental reference policy: checks source-record binding and declared independence, and returns PASS, FAIL, or UNKNOWN.
- Metamorphic tests and a deterministic fault-intervention script.
- A public unlabelled case package and review protocol.

These are engineering artifacts and a synthetic research pilot. They do not establish external provider truth, complete capture, cryptographic verification in the WitnessBench evaluator, production readiness, or validated performance.

## Integrity is not truth

A signature can establish that a key signed particular bytes. It cannot prove that the signed observation came from the actual tool boundary, that no relevant event was omitted, that the client-supplied state corresponds to the external system of record, or that two sources are independent.

A system-of-record receipt, host observation, and client trace must be tied to the same run, actor/delegate, call, transaction, resource, and relevant state version. Where the binding or coverage is insufficient, the evaluator should return UNKNOWN.

## Candidate architecture

1. Authorization contract: task, principal, delegated actors, allowed tools, targets, preconditions, approval constraints, limits, and postconditions.
2. Agent/capture plane: observed tool calls, results, model-visible observations, lifecycle events, and submitted state.
3. Independent evidence plane: host observations, provider-side receipts, durable commit/version evidence, and monitor-health events.
4. Evidence lineage: source authority, independence groups, collector/control-plane dependencies, identity binding, integrity, freshness, and coverage.
5. Decision layer: evidence-linked PASS/FAIL/UNKNOWN with per-dimension support and explicit abstention reasons.
6. External controls: independently enforced pause/deny/review mechanisms. The evaluator itself is not an enforcement boundary.
7. Learning/evaluation loop: verified failures become regression cases, held-out evaluations, and candidate training signals.

### Proposed monitoring-coverage lease (not implemented)

A possible next experiment is a short-lived, independently issued coverage record describing which monitoring channels are active, which execution identity they observe, and what interval or sequence range is covered. If the record expires, loses binding, or cannot be verified, the evaluator must not claim that the interval was fully monitored.

This is a research proposal, not a feature in the current pilot.

## WitnessBench v0.1

The public synthetic pilot currently covers tool-result and durable-state disagreement, wrong-target and duplicate effects, receipt replay and actor/run/target mismatch, shared witness failure domains, stale/missing/incomplete evidence, and approval ordering where sequence domains permit a valid comparison.

The public case set intentionally excludes provisional labels and hidden-world rationales. The runner does not score against human answers.

## Required evaluation

1. Execute the public validator, tests, evaluator self-test, 60-case runner, and deterministic fault interventions.
2. Obtain at least two independent case reviews and third-party adjudication.
3. Compare signature-only, trace-only, final-state-only, naive witness count, and source-dependency-aware evaluation under identical case inputs and information budgets.
4. In a disposable coding-agent sandbox, test benign execution, monitor removal, alert suppression, event omission, forged completion reports, observer outage, and legitimate alternative workflows.
5. Integrate with a real coding-agent harness; use supported lifecycle telemetry as one evidence source, not as the root of trust.

## Falsification and success criteria

The work is not successful merely because the evaluator returns UNKNOWN more often. Report false-PASS and false-FAIL alongside non-UNKNOWN coverage and conditional error at matched coverage. A useful result must show that the evidence-lineage model adds value over simpler baselines without blocking legitimate alternative workflows or imposing disproportionate runtime overhead.

Negative results are publishable. If a simpler method performs as well, prefer the simpler method.

## Relationship to OpenAI's three role areas

- Agent Safety — Oversight and System Mitigations: monitoring integrity, permissions, source compromise, independent observations, and system-level evidence.
- Agent Safety — Training and Evaluations: turning well-adjudicated failures into reproducible evaluation cases and measuring held-out improvements.
- Applied AI Engineer — Codex Core Agent: integrating with a real coding-agent harness and evaluating long-horizon task completion, tool-use reliability, recovery, context, and repository state.

These are technical alignments, not claims of employment eligibility, referral, sponsorship, or hiring-manager endorsement.

## Current limitations

Synthetic cases are authored; they are not representative samples of production usage. Source authority and independence groups are fixture declarations. The WitnessBench evaluator does not cryptographically verify signatures. Human labels have not been independently adjudicated. No fair competitor baseline, production-provider integration, or real-agent monitor-tampering experiment is yet claimed.


## Reproducibility status — 29 December 2026

The public unlabelled pilot completed on Python 3.10.22, 3.11.18, and 3.12.16. Each run executed the 60-case package and 80 deterministic fault interventions, including the 19-test metamorphic/regression suite. The native GHOSTCAP trace-contract adapter returned `strict_success=true` on all 60 fixture traces. Decision-bearing outputs were identical across the three Python versions.

The same commit passed the broader unit/API/runtime test matrix, CodeQL, secret scanning, and Python code analysis. The repository-wide dependency audit remains failed on Pillow 13.0.0 / CVE-2026-137940.

This is execution and cross-version reproducibility evidence only. It is not human adjudication, a real-agent experiment, external replication, a baseline comparison, or evidence of production safety. See the [execution report](../benchmarks/witnessbench_v0_1/EXECUTION_REPORT_2026-12-29.md) for run identifiers and hashes.


## External benchmark overlap and next validation

A detailed novelty audit now explicitly compares GHOSTCAP with TraceTrial-Bench, Sauron, and AgentEval. In particular, TraceTrial's public O1 hook-audit task already tests native outcome evidence against a simulated hook export with duplicate and missing rows, while G2 tests guardrail consistency across native channels. These overlaps rule out a broad novelty claim for hook reconciliation or generic evidence-first evaluation.

The candidate contribution to test is narrower: whether modelling shared source failure domains and binding evidence to the same run/actor/transaction/target adds measurable value over naive witness counting and existing task/harness scoring. A post-hoc audit has now downloaded and checksum-verified five public TraceTrial task archives, selected 180 matched runs, and run GHOSTCAP's structural-only call/result validator. It observed 44 unpaired call events across 10 runs after correcting provider-ID scoping. The 180-run task outcomes were not rescored, and no accuracy or superiority claim is made. The raw session files referenced by many native-session events are not present as safe files at the paths in the public package, so native-source adjudication of the 37 DeepSeek/Claude gaps remains impossible from this release. TraceTrial's E6 verifier already covers correlated native post-tool completeness, so generic trace pairing is not claimed as novel. The remaining research hypothesis is shared failure-domain and provenance-dependency modelling. See [the post-hoc findings report](TRACETRIAL_POSTHOC_FINDINGS_2026-12-29.md) and [the external validation and novelty audit](EXTERNAL_VALIDATION_AND_NOVELTY_AUDIT.md).
