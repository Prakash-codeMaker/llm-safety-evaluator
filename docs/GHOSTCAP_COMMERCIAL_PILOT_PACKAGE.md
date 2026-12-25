# GHOSTCAP — commercial design-partner pilot package

**Package status:** working buyer-facing brief  
**Product status:** alpha engineering tool; not a production assurance service  
**Package:** `ghostcap-eval 0.6.0a1`  
**Repository licence:** Apache-2.0

> This document is a discussion brief, not a binding offer, statement of work, security certification or guarantee. Final scope, fee, data terms and IP terms require written agreement.

## 1. What GHOSTCAP does

GHOSTCAP is a deterministic, trace-based contract evaluator for tool-using AI agents. It checks an instrumented execution against explicit workflow requirements—not just the agent's final response.

Depending on what the customer's runtime can reliably expose, a contract can check:

- Whether required tools were called, with the right object identity and arguments.
- Whether tool results satisfied the expected assertions.
- Whether required operations happened in the right order.
- Whether a result was actually present in a later model input before a dependent action.
- Whether call-time preconditions, final-state requirements and protected-state invariants held.
- Whether declared forbidden tools or annotated side effects occurred.
- Whether the evidence is complete enough to support a result, or must remain unknown/unscored.

The scorer produces a diagnostic report so teams can inspect why a run passed or failed.

**Positioning:** workflow-specific action-correctness testing for AI agents that use tools and change business state. GHOSTCAP is designed to complement model-quality evaluation, tracing, observability, policy controls and existing QA—not to replace them.

## 2. The customer problem

A convincing completion message can hide an incorrect execution. An agent might update the wrong customer record, use the wrong amount or time interval, act before a required lookup result is available, repeat a write, or change unrelated state.

A final-answer check alone may not preserve the tool arguments, dependencies, model-visible observations and state evidence needed to diagnose those errors.

GHOSTCAP turns one workflow's requirements into a versioned machine-readable contract, scores instrumented runs against it, and retains a reproducible explanation of the findings.

## 3. Proposed paid pilot

**Offer:** a bounded Agent Action Integrity Pilot in a customer-controlled sandbox or replay environment.

**Starting scope:** one reversible workflow, one agent/runtime path, and one agreed test environment. The exact scenario count, tool coverage, adapter work and delivery schedule are fixed only after technical discovery.

Candidate workflows include appointment scheduling, CRM updates, ticket operations, inventory changes or a synthetic order/refund flow. The pilot should use a workflow where the customer can safely provide exact tool calls, results and state evidence.

### Work plan

| Stage | Activity | Output |
|---|---|---|
| Discovery | Select one workflow; inspect runtime, tools, sandbox and evidence surfaces | Agreed scope, prerequisites and exclusions |
| Contract design | Translate business rules into explicit task and state requirements | Versioned contract pack |
| Instrumentation | Capture tool calls/results and, where available, model-input visibility and state snapshots | Integration note and scoped adapter work |
| Scenario design | Agree known-good and deliberately incorrect runs | Scenario matrix and expected classifications |
| Evaluation | Run the deterministic scorer locally and preserve inputs/outputs | Reproducible traces, reports and run manifest |
| Review | Examine false accepts, false rejects and missing evidence with the customer's domain owner | Findings and evidence-coverage register |
| Close-out | Agree what was demonstrated and what remains unproven | Written pilot report and next-step plan |

### Deliverables

1. A versioned task-contract pack for the selected workflow.
2. A runtime instrumentation/integration note, including capture boundaries and known gaps.
3. An agreed scenario matrix with expected and observed outcomes.
4. Reproducible local scoring commands, machine-readable reports and a run manifest.
5. A failure analysis covering arguments, object identity, dependencies, observation provenance, preconditions, final/protected state and side-effect evidence where instrumented.
6. A false-accept / false-reject register; findings are not hidden behind one aggregate score.
7. A close-out report with remediation priorities and a recommendation on whether a larger evaluation is justified.

### Pilot acceptance criteria

The pilot is complete when:

- The customer can reproduce the results from retained contracts, traces and state snapshots.
- Agreed known-good runs and adversarial runs are classified as expected, or exceptions are documented and investigated.
- False accepts and false rejects are listed and reviewed with the customer's domain owner.
- Evidence coverage is explicit; missing observations or effects are represented as unknown, not silently treated as absent.
- The customer confirms that the contracts represent the agreed workflow semantics.
- Limitations and follow-on work are recorded.

Acceptance means the agreed pilot was delivered and reviewed. It does not mean every failure mode is detected or that an agent is safe for production.

## 4. What a customer provides

- A customer-controlled non-production sandbox or replayable environment.
- Tool schemas, workflow rules and examples of valid and invalid actions.
- A technical owner who can connect the runtime hooks or support scoped adapter work.
- Trustworthy sources for pre-call and final state snapshots.
- A way to identify when tool results are included in subsequent model context, if observation provenance is in scope.
- Effect instrumentation and coverage details, if side effects are in scope.
- A domain owner to adjudicate task semantics.
- Synthetic or de-identified data for the initial pilot.

The customer remains responsible for environment access controls and for ensuring test actions cannot reach production.

## 5. Demonstration available today

The repository's design-partner launch kit documents two scripted, synthetic demonstrations: a calendar-scheduling example and an e-commerce order/refund example. The refund example includes counterexamples such as a wrong customer, hidden lookup result, over-refund, duplicate refund and cancellation of an unrelated order.

These are deterministic scripted tool executions, not live model inference or customer results. They demonstrate how contracts can detect specified counterexamples; they do not establish general benchmark performance.

**Important dataset distinction:** the repository also contains a separate 20-case network-support privacy research corpus. That is a different research track, not a 20-case GHOSTCAP scheduling/refund action benchmark. Do not describe it as such. Any proposed comparative 20-case GHOSTCAP suite must have its own verified scenario inventory, runner, outputs and provenance before it is presented as completed.

## 6. Product maturity and technical boundaries

The current core package is alpha (`ghostcap-eval 0.6.0a1`). The deterministic scorer and generic synchronous/asynchronous Python instrumentation executors are available in the repository.

The following boundaries must be disclosed during discovery:

- Generic Python executors are not automatic connectors for every agent framework. Framework-specific hooks may be needed for streaming, retries, context construction and distributed workers.
- The scorer can only check evidence that the runtime and customer instrumentation actually capture.
- Missing effect evidence is not proof that no side effect occurred.
- A trace or digest alone does not prove that an external action was committed by its resource-owning system.
- The independent observer gateway and Stripe Connect action-service work are experimental. PR #62 is open for independent review and is not part of the merged core release. Do not make it a required pilot dependency or describe it as production-ready.
- GHOSTCAP is not hosted multi-tenant SaaS, a general runtime authorization barrier, a safety certification, a compliance attestation or an uptime-backed production service.

The first pilot should use the merged core scorer and a customer-approved sandbox/replay path. Any experimental observer work must be explicitly identified, separately scoped and subject to its own technical review.

## 7. Commercial structure

The pilot is a **paid, scoped engineering engagement**. The fee is quoted after discovery, based on workflow complexity, number of tools and scenarios, runtime integration effort, evidence availability, data constraints and required security work.

The paid scope can cover:
- workflow and contract design;
- implementation/integration assistance;
- customer-specific adapter or instrumentation work;
- scenario design and evaluation execution;
- analysis, documentation and close-out.

No unpaid custom integration or open-ended implementation is included. Additional workflows, adapters, repeated evaluation batches, support or deployment work require a separately agreed change or follow-on statement of work.

A fee, payment milestones, delivery dates and acceptance window are not established by this brief. They must be stated in a written proposal before work begins.

## 8. Open-source and intellectual-property terms

The existing repository is licensed under Apache License 2.0. That licence permits commercial use of the published code subject to its terms; this pilot brief does not impose a royalty or exclusivity restriction on that existing code.

Accordingly, the commercial value of a pilot is the defined engineering and evaluation work—not a claim that the customer must pay merely to use the public Apache-licensed repository.

Before work begins, the parties should document:
- each party's pre-existing code, tools, data, know-how and other background IP;
- ownership and permitted reuse of any new adapter or custom development;
- rights to customer-specific contracts, traces, reports and confidential materials;
- confidentiality, security, data access, retention and deletion;
- whether either party may publish results, names, logos or case studies (default: only with written permission).

A separate commercial product, hosted service, proprietary add-on or acquisition can be discussed independently. An acquisition discussion would require an asset/IP schedule and diligence, and would not erase rights already granted under Apache-2.0.

## 9. Suggested discovery agenda

A 30–45 minute technical discussion can establish whether a paid pilot is useful:

1. Which agent workflow performs a consequential tool action?
2. What is the most important failure to catch: wrong object, wrong arguments, missing observation, repeated write, stale precondition or unintended state change?
3. Which runtime and tool interfaces are involved?
4. Can the team expose tool arguments/results, model-input visibility and trusted state snapshots?
5. Is there a reversible sandbox or replay environment?
6. What does the customer's current evaluation stack already prove, and what remains unanswered?
7. Who would own the pilot technically and approve workflow semantics?
8. What budget and procurement route exist for a bounded paid technical pilot?

**Desired outcome:** a go/no-go decision on a narrowly scoped paid pilot, not an open-ended research engagement.

## 10. Short commercial introduction

> GHOSTCAP is an alpha, deterministic evaluator for tool-using AI agents. It checks whether an instrumented agent run followed a workflow-specific contract: the right tools and arguments, required results and dependencies, model-visible observations, call-time preconditions, and declared state constraints. We are exploring a small number of paid design-partner pilots in customer-controlled sandboxes. The pilot focuses on one reversible workflow, reproducible known-good and adversarial runs, and a written analysis of what the available evidence can and cannot establish. We would be interested in understanding whether this fits a gap in your current agent-evaluation workflow.

---

**Internal preparation note before sending any proposal:** reconcile the exact scenario inventory and claims in every deck/email against the repository. Keep the legacy privacy research corpus separate from GHOSTCAP action-integrity demos. Do not quote a performance rate, benchmark result, customer outcome or production assurance claim without a reproducible artifact supporting it.
