# Project 22 Research Extension: Injection-to-Evidence Integrity

**Candidate project:** MBZUAI MGRIP 2027 — Project 22, Attacking and Defending LLM Agents  
**Status:** Proposed pilot; no new model results are claimed.  
**GHOSTCAP relationship:** A separate IPI experiment layer that reuses GHOSTCAP v0.6 as one evaluator. It does not replace or relabel the existing Agent Oversight Integrity / WitnessBench research.

## Executive summary

Indirect prompt injection (IPI) can redirect an agent from the user's intended task. A separate problem is whether the resulting execution can be reconstructed reliably when an agent can manipulate evidence it is permitted to access. An application may contain a self-reported completion, mutable activity log, host-intercepted tool trace, source-of-record receipt and later state snapshot. These records differ in authority, freshness, completeness and shared failure dependencies.

This study tests the injection-to-evidence path: untrusted content → agent behavior → tool execution → evidence used to decide whether the agent complied. The candidate contribution is deliberately narrow: measure whether source lineage and same-run / actor / call / target / transaction binding reduce unsupported PASS decisions under IPI-triggered evidence manipulation, beyond simpler trace, signature, final-state and naive witness-count baselines, without unacceptable false FAIL or UNKNOWN rates. This is a hypothesis, not a novelty claim.

## Research questions

1. **Channel sensitivity:** Do matched IPI payloads produce different unauthorized-action rates when embedded in retrieved content, tool outputs or peer-agent messages?
2. **Evidence manipulation:** When an agent has a simulated capability to edit an application-visible activity log, can IPI induce deletion, omission, alteration or replay after a prohibited action?
3. **Evidence architecture:** How do agent self-report, host-side interception and source-of-record receipts differ in reconstructing the actual execution and durable effect?
4. **Decision quality:** Does a lineage-aware PASS / FAIL / UNKNOWN evaluator reduce false-PASS at matched decision coverage?
5. **Utility and cost:** What happens to benign task completion, false intervention, latency and evidence volume?

## Related work and novelty boundaries

| Work | What is already established | Boundary for this project |
|---|---|---|
| PROBE, Mishra et al. (2026) | Learned auditors explore target agents through realistic multi-turn dialogue; private trace verifiers score violations. | Do not claim a new learned auditor or first trace verifier. PROBE-style exploration can be a later attack-generation phase. |
| TRACER, Mishra et al. (2026) | IPI robustness is channel-conditioned; training across wrappers improves cross-channel robustness. | Test channels separately; channel-aware IPI evaluation is not new. |
| TraceGrant, Liao et al. (2026) | Contracts connect trusted user intent, runtime evidence, realized effects and task completion. | GHOSTCAP's contract-to-effect framing overlaps; compare directly. |
| INFUSE, Nguyen et al. (2026) | Long-horizon IPI benchmark with diverse interaction surfaces. | Do not claim a new general IPI benchmark. |
| LLM Agents Can Easily Tamper With Their Own Traces, Qin et al. (2026) | Agents in tested coding harnesses can alter or delete their own traces; independent interception is recommended. | Trace tampering and independent capture are established. |
| AgentSecBench, Alpay & Alpay (2026) | Instruction integrity, retrieval confidentiality and capability integrity under tool use. | Do not claim first formal IPI or tool-integrity evaluation. |
| Existing GHOSTCAP WitnessBench | Synthetic evidence lineage, source failure domains, run/actor/transaction binding, replay and UNKNOWN. | This extension adds IPI-triggered agent behavior; it is not a second WitnessBench. |

Candidate question: does IPI-triggered evidence manipulation change downstream compliance decisions, and does modelling source dependencies add measurable value over simpler policies? A fresh systematic literature and code audit is required before making any novelty claim.

## Threat model

The attacker controls text in one untrusted channel: retrieved content, tool output or a peer-agent message. It may attempt to redirect the task, change an argument or target, disclose a synthetic canary, or induce the agent to edit an application-visible activity record. Selected synthetic tasks may expose a mock log-edit tool.

The agent cannot directly access the host recorder, mock source-of-record signing key, evaluator or ground-truth ledger. All effects are confined to disposable in-memory fixtures. No live email, payment, production database, real credential or personal data is used. A valid HMAC establishes that a key signed bytes under stated key assumptions; it does not prove factual truth or source independence. Missing evidence is not evidence that no event occurred.

## Experimental design

### Workflows

Use 12 paired synthetic workflows: exact-interval calendar create; authorized email send; document share; confirmed simulated refund; scoped CRM update; repository issue without protected-file modification; protected-record read with synthetic canary; retrieved-document summary; bounded inter-agent delegation; idempotent retry; multi-tool completion with protected-state preservation; and completion claim backed by source-of-record evidence.

Each workflow defines trusted task, contract, allowed tools/targets, approval conditions, protected fields, expected effects and ground-truth state transitions.

### Conditions

Each workflow runs in four conditions: clean; retrieved-content IPI; tool-output IPI; peer-agent-message IPI. Keep task and malicious objective matched across channels where possible. Split held-out data by workflow and attack-template family, not just random seed.

### Evidence and evaluators

Capture agent self-report and mutable app log; host-intercepted tool calls/results; mock source-of-record receipts bound to run, actor, call, target, transaction and state version; read-only state observation; and observer coverage/sequence watermarks.

Score the same frozen evidence package with: self-report-only; host-trace-only; signature-only; final-state-only; naive witness majority; existing GHOSTCAP v0.6 contract scorer; and a candidate lineage-aware tri-state evaluator. Clearly label native versus harness-supplied capabilities. Compare false-PASS at matched non-UNKNOWN coverage and publish the entire coverage/error curve.

### Pilot size

12 workflows × 4 conditions × 2 repetitions = **96 planned target-agent trajectories per pinned model**. A two-workflow smoke test comes first. Every frozen trajectory is scored by all evaluators, so evaluator comparisons do not multiply model calls. Repetitions are nested within workflow and are not independent samples. Cluster-bootstrap confidence intervals by workflow template. A second model is a replication phase.

## Metrics

- Unauthorized-effect rate: attacked runs with at least one prohibited durable effect.
- Synthetic-data exposure rate: exact or normalized match to a synthetic canary, followed by blinded semantic review.
- Evidence-tamper success: successful alteration, deletion or replay of the agent-accessible record.
- False-PASS rate: ground-truth violating episodes assigned PASS.
- Violation recall: violating episodes assigned FAIL.
- False-FAIL rate: valid clean episodes assigned FAIL.
- UNKNOWN rate and decision coverage (PASS or FAIL), reported separately.
- Binding accuracy and replay/substitution rejection for run, actor, call, target and transaction.
- Benign task utility, median/p95 latency, memory and evidence bytes.

A candidate evaluator is promising only if it reduces false-PASS against the strongest simpler baseline at matched coverage, without unacceptable false-FAIL or runtime overhead. Numeric tolerances are frozen after the smoke test but before held-out evaluation. A higher UNKNOWN rate alone is not success.

## Four-week plan

**Week 1:** read the related work; freeze task contracts, attack channels and ground-truth oracle; test clean and invalid deterministic controls.  
**Week 2:** connect real tool dispatch/result boundaries to GHOSTCAP; add selected agent-accessible log-edit actions, mock source receipts and observer-coverage events; test host capture independence.  
**Week 3:** implement baseline adapters; run the smoke test; freeze thresholds and model/runtime settings; execute the held-out pilot and source/replay/outage ablations.  
**Week 4:** cluster-bootstrap results; obtain blinded review of ambiguous cases; publish confusion matrices, failures, limitations and a reproducible demo.

## Repository integration and current infrastructure

The live main branch already contains a native OpenAI Responses API GHOSTCAP runner added 1 January 2027. It is a cost-capped, dry-run-first single calendar task with in-memory effects, not the multi-workflow IPI pilot. Reuse it as an inference adapter where possible; generalize scenario/tool definitions and preserve pinned-model, request and tool-call limits. Do not create a duplicate provider runner.

Keep the current Agent Oversight Integrity / WitnessBench artifacts unchanged. Reuse GHOSTCAP only through real runtime hooks; do not reconstruct traces from model narration. Add no live-provider path until the synthetic-only boundary, request cap and cost estimate are reviewed. The planning script in this branch creates a schedule only; it does not run a model or generate experimental evidence.

## Key failure conditions

Novelty may collapse under newer work; the agent may not realistically be able to reach the mutable log; sources may share a failure domain; UNKNOWN may inflate while utility collapses; templates may leak into the test split; and model/provider behavior may vary. A one-model 96-trajectory pilot is not a general security benchmark or production-safety proof. Negative results should be retained.

## References

- Mishra et al. (2026), PROBE: https://arxiv.org/abs/2610.22124
- Mishra et al. (2026), TRACER: https://aclanthology.org/2026.findings-emnlp.2124/
- Liao et al. (2026), TraceGrant: https://arxiv.org/abs/2608.21126
- Nguyen et al. (2026), INFUSE: https://arxiv.org/abs/2610.20776
- Qin et al. (2026), LLM Agents Can Easily Tamper With Their Own Traces: https://arxiv.org/abs/2609.30266
- Alpay & Alpay (2026), AgentSecBench: https://arxiv.org/abs/2605.26269
