# WitnessBench related work and novelty map

**Prepared:** 2026-12-29  
**Status:** initial public-source map; not a comprehensive systematic review.

## Why this review exists

Evidence-first verification, state-based assessment, fault injection, multi-source trace capture, executable verifiers and causal failure attribution already exist. This project must not claim novelty for those broad ideas.

## Closest work

| Work | Existing contribution | Overlap with WitnessBench | Candidate distinction to test |
|---|---|---|---|
| [StateProof](https://github.com/SurefireStudios/StateProof) | Deterministic, contract-based verification of action-taking agents against trajectory and before/after state evidence; synthetic examples and public dashboard. | Contract verification, tool/state disagreement, wrong target, duplicate action, approval order and evidence-linked findings. | Model source-lineage dependencies and test when multiple apparent witnesses share a common failure domain; explicit causal attribution to run/actor/transaction under source faults. |
| [AgentVerify (outcome verification)](https://github.com/aliasfoxkde/AgentVerify) | Checks intended actions against required final state and preserves signed tamper-evident receipts; UNKNOWN is explicit. | Final-state verification, signed receipts, inconclusive outcomes. | Distinguish cryptographic integrity from factual truth and measure witness independence, freshness and completeness under controlled source compromise. |
| [AgentEval](https://arxiv.org/abs/2610.21177) | Evidence-bounded assessment records for stateful agents; separates agent actions, what evidence establishes and whether conclusions remain supported; controlled evidence interventions. | Evidence scope, binding faults, report qualification and stateful-agent assessment. | Transaction-level actor/run/target causality plus a graph of shared source dependencies and controlled common-mode witness experiments. |
| [Sauron / Evidence-First Agentic Verification](https://arxiv.org/abs/2610.17724) | Evidence-first verifier investigates state and trace, validates claims against sources, emits receipts and evaluates 13 fault families with paired controls. | Strong overlap in evidence validation, trace/state mismatches, fault injection and false-alarm-sensitive evaluation. | A deterministic contract/evidence evaluator with explicit witness-lineage independence, commit and transaction attribution, freshness watermarks and leave-one-source-family-out robustness as primary experimental variables. This is a hypothesis, not an established advantage. |
| [TraceTrial-Bench](https://arxiv.org/abs/2610.32285) | Multi-source evidence acquisition and failure attribution for agent harness reliability across contexts, execution, governance, lifecycle, observability, tools and verification. | Trace capture, multiple evidence sources and causal failure attribution. | Focus more narrowly on whether evidence for a specific durable side effect is authoritative, independent and tied to a particular actor/run/transaction. |
| [VerifierBench](https://arxiv.org/abs/2610.28679) | Tests executable verifiers over 222 tasks and 4,993 hidden tests, including alternative valid solutions and attacks; highlights false rejection. | Hidden testing, false-PASS/false-FAIL balance, alternative paths and verifier correctness. | Evaluate evidence acquisition and witness trust as variables in addition to the verifier's decision rule. Preserve valid alternatives and measure both false approval and false rejection. |
| [AgentVerify static analyzer](https://github.com/AgentVerify/agentverify) | Static analysis of Python/TypeScript agent tool reachability, MCP permissions and risky execution paths. | Agent security and evidence in code review. | Adjacent but not the same task; should not be described as an outcome-verification competitor. |

## Primary-source pointers

- AgentEval: arXiv 2610.21177, published 15 October 2026.
- Sauron: arXiv 2610.17724, published 13 October 2026.
- TraceTrial-Bench: arXiv 2610.32285, published 23 October 2026.
- VerifierBench: arXiv 2610.28679, published 19 October 2026.
- StateProof and AgentVerify: public project repositories; inspect the version and evaluation artifacts pinned at experiment time.

The summaries above are deliberately limited. Before final paper submission, inspect the full papers, appendices, code and datasets; record the exact revision or paper version and ask whether authors have unpublished or newer work relevant to the comparison.

## Candidate research contribution

The research hypothesis is:

> A verifier that models the lineage and shared failure dependencies of evidence sources, binds durable effects to a specific run/actor/transaction, and tests its conclusions under source-removal and common-mode interventions will make fewer unsupported PASS decisions without an unacceptable increase in false FAIL or UNKNOWN decisions.

Potential technical elements:
1. Evidence Independence Graph (sources, collectors, adapters, normalisers, storage, signers, observations and their shared control planes).
2. Transaction-level binding across task, run, actor/delegate, call, idempotency key, target and durable commit version.
3. Source-side sequence and completeness watermarks rather than relying on wall-clock time alone.
4. Signed-but-false witness experiments to separate signature validity from truth.
5. Witness-count-versus-diversity experiments holding observation count constant.
6. Leave-one-source-family-out robustness and common-mode witness collapse tests.
7. Explicit PASS/FAIL/UNKNOWN with a per-dimension support profile instead of a single uncalibrated confidence score.

## What would falsify the hypothesis

- Existing baselines already model source dependencies and achieve equivalent results under the same controlled tests.
- The independence graph does not improve false-PASS or attribution performance over a simpler rule.
- The graph requires assumptions that cannot be verified in realistic integrations.
- Gains disappear when valid alternative workflows, delayed consistency or clean controls are included.
- Results only hold on hand-authored fixtures or cases that leak the expected labels.

A negative result is useful. The goal is not to make GHOSTCAP win every benchmark but to determine whether explicit evidence-lineage reasoning adds measurable, reproducible value.

## Required next comparisons

1. StateProof and AgentVerify on common outcome-verification cases, if fair adapters can be constructed.
2. Sauron on evidence/trace-state mismatch and relevant source-validation cases, with its native evaluation approach preserved.
3. TraceTrial-Bench for harness-level acquisition and failure attribution, without conflating harness reliability with transaction verification.
4. VerifierBench-style positive alternatives and hidden tests to quantify verifier overconstraint.
5. Minimal baselines: tool-response-only, final-state-only, one-source evidence, two records from one source, two genuinely independent sources, and an LLM judge.

Do not compare systems using wrappers that implement a missing capability and then report the result as native support. Label native, externally supplied and unsupported dimensions separately.


## Expanded related-work review — 29 December 2026

A second search materially changes the novelty assessment. Privacy-flow benchmarks and several evidence-capture/audit projects overlap with broad versions of the earlier hypothesis.

| Work | What it covers | Consequence for GHOSTCAP |
|---|---|---|
| [AgentSCOPE](https://arxiv.org/abs/2603.04902) | Contextual privacy across workflow boundaries and tool responses; 62 multi-tool scenarios with pipeline-stage ground truth. | Do not claim a new general benchmark for privacy across agent workflow stages. |
| [PrivacyPeek](https://arxiv.org/abs/2606.00152) | Acquisition-stage over-collection and follow-up probes to elicit data acquired but not disclosed; 1,182 cases. | Canary exposure and undisclosed acquisition are not sufficient novelty by themselves. |
| [AgentSecBench](https://arxiv.org/abs/2605.26269) | Instruction integrity, retrieval confidentiality and capability integrity under tool use, including channel-closing defenses. | Do not claim first formal evaluation of tool-observation integrity or privacy leakage. |
| [AgentLeak](https://arxiv.org/abs/2602.11510) | Privacy leakage across internal channels in multi-agent systems. | Do not claim first multi-channel or internal-agent privacy audit. |
| [LLM Agents Can Easily Tamper With Their Own Traces](https://arxiv.org/abs/2609.30266) | Agent trace deletion and tool-call/result spoofing; recommends independent interception outside the agent's control. | Trace tampering and independent capture are established problems, not GHOSTCAP novelty. |
| [OWASP Agentic Evidence](https://owasp.org/projects/agentic-evidence) | Evidence reconstruction, provenance/integrity, component-generated assertions versus independently verifiable evidence, and reproducible security cases. | Compare against this initiative; do not claim the broad evidence-trust problem as GHOSTCAP's own. |
| [NovaFabric](https://arxiv.org/abs/2609.12582) | Multi-layer collection, signed capsules, redaction attestations, replay and explicit limits around capture completeness and trusted computing base. | Do not claim first provider-neutral signed/replayable evidence system. |
| [Tracekit](https://arxiv.org/abs/2609.35659) | Independent signer, tamper-evident records, witness checkpoints, capture-layer reconciliation and offline verifiers. | Do not claim the first independent signer or reconciliation protocol. |
| [Agent Flight Recorder](https://github.com/mpi-dsg/agent-flight-recorder) | Tamper-evident audit trails with on-chain anchoring for long-horizon tool-using agents. | On-chain anchoring and agent audit trails are not novel by themselves. |

### Revised candidate research question

Can an evaluator distinguish a validly signed but client-fabricated or incomplete execution record from an independently corroborated durable tool effect, and abstain when that distinction cannot be established?

This narrows the experiment to an authority/attribution gap:
- authenticated submission is not necessarily an actual tool execution;
- a valid signature is integrity of signed bytes, not proof of factual truth;
- a client-provided state snapshot is not automatically an attestation from the system of record;
- multiple records from one collector/control plane are not independent witnesses;
- absence of a recorded event is not proof that no event occurred.

### Revised hypothesis and experiment

Test whether source-bound provider receipts plus independently observed durable state and explicit UNKNOWN handling reduce false-PASS under client-side event forgery, omission, cross-run replay, target substitution and state-snapshot substitution. Compare signature-only, trace-only, final-state-only, naive-majority and source-bound policies at matched coverage.

Start with deterministic mock providers, without model calls, so the evidence pipeline is isolated from model reasoning. A later live-agent phase is useful only after the deterministic threat model and expected outcomes are frozen.

**Novelty status: unproven.** This is a narrower, testable hypothesis—not a claim of a new cryptographic primitive, general trace recorder, privacy benchmark or agent-audit framework.

The detailed threat model, experiment planes, baseline definitions, metrics and falsification criteria are in [CAPTURE_TRUST_BOUNDARY_RESEARCH_NOTE.md](CAPTURE_TRUST_BOUNDARY_RESEARCH_NOTE.md).


## Direct overlap audit — 29 December 2026

The public TraceTrial-Bench task definitions show direct overlap with specific WitnessBench themes:

- `O1-hook-audit-coding-001` already exercises native execution results vs. a lossy simulated hook audit, including duplicate/missing hook records and explicit treatment of hooks as invocation observations rather than outcome proof.
- `G2-guardrail-coding-003` already evaluates guardrail consistency across native exec and file-read channels and distinguishes explicit policy denial from generic errors.
- Sauron evaluates traces, final environment state and artifacts using adaptive read-only evidence queries and per-criterion evidence receipts.

Therefore, the candidate contribution must not be generic evidence-first verification, tri-state abstention, hook-audit reconciliation, or guardrail-channel comparison. The narrower hypothesis is the measurable value of modelling common failure domains and provenance dependencies between apparently separate witnesses, under controlled source removal/collapse/replay/target-binding interventions. This remains unproven.

See [the external validation and novelty audit](EXTERNAL_VALIDATION_AND_NOVELTY_AUDIT.md). The planned TraceTrial community audit has not yet been performed.


### E6 timeout/completeness overlap confirmed

The TraceTrial E6 task is also a direct overlap for generic call/result completeness. Its task description requires both the initial model-visible tool result and a correlated native post-tool result; its verifier checks the raw post-tool event's native call ID, explicit timeout/failure fields, contiguous trace sequence, run boundaries, and summary consistency. GHOSTCAP's validate_trace_structure() catches an unpaired normalized tool call, but this alone is not a novel capability over TraceTrial's task-specific verifier.

The actual public archive audit has now been performed as a read-only structural comparison (180 selected runs, no task rescoring). It observed 44 calls without results and 10 invalid structures after correcting OpenClaw's provider-ID scoping. For the 37 DeepSeek/Claude missing results, the normalized traces advertise native-session archive paths and hashes, but those referenced bytes were not available as safe in-run files in the public packages. The seven sampled E6 Codex archive events are explicitly unavailable. This means the public dataset cannot currently adjudicate whether those missing results were present in the original native session and dropped by normalization.

Consequently, the current GHOSTCAP work is an adapter/structure smoke test and a dataset-release completeness finding—not a demonstration that GHOSTCAP outperforms TraceTrial. The scientific hypothesis remains the narrower value of shared-failure-domain and provenance-dependency modelling, which still needs independently authored labels, matched baselines, and controlled source-dependency interventions.
