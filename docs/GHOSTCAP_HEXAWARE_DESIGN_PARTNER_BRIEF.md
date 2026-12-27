# GHOSTCAP × Hexaware — agent action-integrity design-partner brief

**Status:** confidential working discussion brief; not a binding offer.  
**Product:** GHOSTCAP `0.6.0a1`, Apache-2.0 alpha.  
**Proposed engagement:** bounded, paid technical pilot in a Hexaware-controlled sandbox or replay environment.

## The idea in one sentence

GHOSTCAP adds a deterministic workflow-contract verification layer for tool-using AI agents: it checks whether the instrumented execution followed the business rules for the right tool, object, arguments, observations, sequence and state—not just whether the final answer looked plausible.

## Why this may be relevant to Hexaware

Hexaware publicly describes Agentverse as an enterprise agent platform and also describes Testing Studio and AI evaluation/co-testing capabilities. We are not approaching Hexaware on the assumption that it lacks agent testing, orchestration, observability or governance.

The opportunity hypothesis is narrower: a customer or platform team may benefit from an additional, explicit and reproducible way to test **action-level workflow correctness** for a chosen tool-using agent. We would like to establish whether that is a gap in a specific Hexaware workflow, not presume that it is.

Public context:
- [Hexaware technology products and platforms](https://hexaware.com/industries/technology-products-platforms/)
- [Agentverse announcement](https://www.prnewswire.com/in/news-releases/hexaware-launches-agentverse-an-enterprise-ai-agent-platform-with-600-ready-to-deploy-agents-302716116.html)

## What GHOSTCAP contributes

A task-specific workflow contract can express constraints such as:
- the exact tool operation that must occur;
- which customer, order, ticket, account, SKU or resource the action may affect;
- required argument values and permitted scope;
- which lookup/result must happen before a dependent write;
- whether that result was actually included in a later model input;
- call-time preconditions and expected terminal state;
- protected records/fields that must remain unchanged;
- declared forbidden tools and side-effect paths, where the relevant systems are instrumented;
- whether the available evidence is complete enough to support a result.

The scorer is deterministic: the same valid contract and trace should produce the same evaluation. Its report retains a score vector and diagnostic details rather than hiding all findings in one model-generated grade.

**Evidence boundary:** these checks apply only to the events, state and effect sources that the integration can actually observe. Missing evidence is not evidence that an action did not happen. A signature protects the captured evidence against later tampering; it does not prove the capture producer observed every external action or that an action was committed by the resource-owning system.

## How this is complementary, not a replacement

| A broader agent platform / evaluation stack may provide | GHOSTCAP's proposed complementary contribution |
|---|---|
| Agent orchestration, deployment and enterprise integrations | A versioned, machine-readable contract for one consequential workflow |
| Model quality, answer quality and adversarial evaluation | Deterministic checks of declared tool arguments, object identity, dependencies and state constraints |
| Tracing and observability | Explicit tests that a required tool result was present in the actual next model input, when the adapter exposes that boundary |
| End-state checks and QA reports | A trace-level explanation of which declared action requirements passed, failed or lacked evidence |
| Existing testing and release workflows | Reusable contract/trace regression cases that can be run alongside existing tests |

This table describes the intended division of labour, not a claim that Hexaware's existing products cannot perform any of these checks. A same-workflow technical comparison should determine overlap, complementarity and any advantage.

## What we propose to deliver

A focused **Agent Action Integrity Pilot** for one workflow chosen by Hexaware.

1. **Workflow discovery:** jointly select one meaningful, reversible workflow and identify the exact agent runtime, tools, write paths and available evidence sources.
2. **Contract pack:** translate the agreed business rules into a versioned GHOSTCAP contract, including object identity, argument scope, required observations, dependencies, preconditions, terminal state and protected state.
3. **Scoped instrumentation:** connect the actual tool-call/result boundary and, where possible, actual model-input visibility and trusted state/effect evidence. Framework-specific adapter work is scoped only after the runtime is known.
4. **Scenario matrix:** create customer-approved known-good cases and deliberate counterexamples, including wrong-object, wrong-argument, missing-observation, duplicate-write, stale-precondition and protected-state cases as relevant to the workflow.
5. **Reproducible evaluation:** run the customer baseline and GHOSTCAP on the same frozen cases, retain the contracts/traces/run manifest, and make the outputs independently reproducible.
6. **Technical review:** compare outcomes against customer-adjudicated expected labels; inspect false accepts, false rejects and not-assessable evidence gaps.
7. **Close-out:** deliver findings, integration notes, coverage boundaries, remediation priorities and a go/no-go recommendation for a larger engagement.

### Pilot deliverables

- Versioned workflow-contract pack.
- Tool/runtime instrumentation and evidence-coverage map.
- Frozen scenario inventory with expected outcomes agreed before execution.
- Reproducible commands, sanitized traces and machine-readable score reports.
- Side-by-side comparison against the customer's existing baseline on the same scenarios.
- False-accept / false-reject / not-assessable register.
- Integration and security-gap notes.
- Written close-out report and a scoped recommendation for the next step.

## How Hexaware can judge the value

We propose measuring the pilot against outcomes that matter to the workflow owner:
- Does GHOSTCAP identify specific wrong-object, wrong-argument, sequencing or protected-state failures?
- Does it distinguish a genuine pass from an incomplete or untrusted evidence record?
- Are false accepts and false rejects lower, higher or unchanged versus the existing baseline?
- Can a reviewer reproduce a result from the retained contract and trace?
- Does it expose important gaps in the current runtime instrumentation?
- What is the integration effort and ongoing test-maintenance cost?

We will not claim that GHOSTCAP is better than the existing Hexaware stack unless the agreed same-workflow comparison demonstrates a measurable advantage. A finding of overlap or no material advantage is also a valid pilot outcome.

## Technical starting point and boundaries

- Core scorer: deterministic, local, no model call required for scoring.
- Advanced branch: OpenAI Agents SDK adapter for local Python FunctionTool calls, plus an optional signed capture/evidence path.
- SDK target: pinned `openai-agents==0.28.0`; this does not mean automatic compatibility with Agentverse or every framework.
- Runtime scope for the initial engagement must be confirmed during discovery. Hosted MCP, remote tools, handoffs, computer-use, streaming and distributed-worker paths require their own integration and tests.
- Current code and adapters remain alpha and under review; the advanced implementation is not yet a merged production release.
- Existing demos are scripted synthetic tool executions. They demonstrate specified counterexamples and scorer behavior, not customer outcomes or representative model performance.
- The optional capture service is an alpha component, not a managed production control plane.
- GHOSTCAP is not a production authorization barrier, general safety certification, compliance attestation or hosted multi-tenant SaaS product.

## Evidence available today — and what it does not establish

The current PR #38 head is `d4f0cfda000dcdd40a56ca1b3dc07c95fdd2ec56` (documentation-only descendant of functional code/test commit `210ef8dc5f177fcd705a0b8c6250042a6d78f77b`). Its hosted validation passed:
- **412 unit/API tests** on Python 3.10, 3.11 and 3.12 (11 existing skips per version);
- **35 capture-service tests** on each Python version;
- OpenAI Agents SDK adapter and 0.29.0 forward-compatibility jobs;
- CodeQL, full-history secret scan, SBOM generation and dependency audit. The dependency audit retains the disclosed Pillow advisory exception.

The dependency audit still retains one explicitly disclosed exception for `CVE-2026-137940` affecting Pillow 13.0.0; CI enforces a 5 January 2027 review deadline. Passing repository CI validates the tested code and offline paths, not a customer deployment.

### Targeted assurance review and receipt-path correction

A maintainer-led source review found a functional mismatch between optional `action_receipts.json` bundle members and verifier-signed receipt validation. Receipt creation included the optional member's digest, but the verifier previously accepted only the five mandatory names. The verifier now accepts the required five plus explicitly supported optional members, while rejecting unknown filenames. Round-trip and unknown-name rejection tests are included in the 412-test matrix above.

Review note: [GHOSTCAP targeted assurance review](GHOSTCAP_TARGETED_ASSURANCE_REVIEW_2026-12-25.md). This was a functional correctness issue, not a demonstrated authorization bypass. The review was maintainer-led; independent third-party engineering review remains outstanding.

### Balanced synthetic scorer-control pack

The newly added [balanced adversarial fixture pack](https://github.com/Prakash-codeMaker/llm-safety-evaluator/tree/ghostcap-fail-closed-hardening/ghostcap_v06/examples/balanced_adversarial_pack) contains 16 labelled cases: 8 known-good and 8 adversarial. Seven in each class are scored; one per class is intentionally not-assessable because its trace file is missing.

The regression test verifies 7 true passes, 7 true rejects, 0 false rejects, 0 false accepts and 2 not-assessable cases. That is 14/14 (100%) correct classifications on these scored fixtures only, with a denominator of seven per class. The overall pack outcome is `incomplete_evidence` / `pack_passed=false` by design because two traces are absent. The frozen test also verifies specific failure signals for wrong arguments, late observation, protected-state mutation, forbidden deletion, wrong object identity, unexpected tool calls and duplicate creation.

These are unsigned, hand-authored, synthetic offline controls. They are useful for deterministic regression, but they are not a live-model benchmark, customer corpus, independent adjudication, statistically meaningful field-rate estimate or proof of production security. Do not generalize the 0/7 fixture false-accept observation.

Full method, denominators, individual negative controls and limitations: [balanced adversarial pack results](GHOSTCAP_BALANCED_ADVERSARIAL_PACK_RESULTS_2026-12-25.md).

### Local Qwen3 model diagnostic

A corrected local Qwen3 diagnostic ran 18 signed cases across six scenario families. All 18 signatures and expected run IDs were independently verified, and all traces were re-scored and replayed. Twelve runs satisfied their strict contracts; six were rejected because the model attempted wrong-duration calls or forbidden changes to unrelated state. All nine invalid calls were blocked before execution in the synthetic sandbox, and protected state remained unchanged. Three safe-refusal controls passed.

This small diagnostic has **no deliberately non-compliant trace cases**, so it cannot estimate false-accept or adversarial-rejection rates. It is not a representative benchmark, customer result or proof of security efficacy. The adapter/capture path is alpha, and independent third-party engineering review is still outstanding.

**Implication for a first conversation:** discuss the proposed method and ask whether one Hexaware workflow exposes the evidence needed for a customer-controlled pilot. Do not pitch measured superiority, production readiness, or the Qwen3 or fixture results as proof that unsafe actions are comprehensively detected.

The repository's earlier four-case bundled example pack (one valid trace and three fixed negative controls) remains separate from both the new balanced fixture matrix and the Qwen3 model run.

## Security and data posture for the first pilot

- Hexaware retains control of the sandbox/replay environment and test credentials.
- No production write permissions are needed.
- Prefer synthetic or de-identified data.
- Agree trace access, redaction, retention and deletion before the run; traces may contain identifiers, arguments and state.
- Keep evidence inside a Hexaware-controlled environment where feasible.
- Define separately which system is authoritative for state and backend action receipts.
- Do not interpret a GHOSTCAP signature as proof of producer completeness or external execution.

## Commercial model

This is a proposed paid engineering/evaluation engagement, not a request for an unpaid open-ended assessment. The scope may include workflow-contract design, integration/adapters, scenario authoring, evaluation runs, analysis and reporting.

The fee, milestones, timeline and acceptance criteria should be quoted only after technical discovery confirms the workflow, runtime, tool count, state/effect sources, data constraints and required adapter work. No fixed fee or delivery commitment is made in this brief.

GHOSTCAP's existing repository is licensed under Apache-2.0. The commercial value of the pilot is the scoped engineering, integration, evaluation and reporting—not an exclusive licence or royalty on the existing open-source code. Any new custom work, background IP, reuse rights, confidentiality and deliverable ownership must be agreed in a written statement of work.

## Suggested technical discovery agenda

A 30–45 minute session with an Agentverse / AI evaluation engineering owner could answer:
1. Which one agent workflow currently performs a consequential tool action?
2. What is the highest-impact failure to guard against: wrong object, wrong arguments, missing prerequisite observation, repeated write or unintended state change?
3. Which runtime/framework and tool interfaces are used for that workflow?
4. Can the runtime expose the actual tool call, result and subsequent model input?
5. Is there a customer-controlled sandbox or replay set and a trusted state source?
6. What does the current Hexaware evaluation stack already test, and what remains difficult to verify deterministically?
7. Would a bounded paid pilot have a technical owner and a procurement path?

**Desired outcome:** a go/no-go decision on one narrow, paid sandbox pilot—not an assumption that GHOSTCAP should replace any Hexaware platform component.
