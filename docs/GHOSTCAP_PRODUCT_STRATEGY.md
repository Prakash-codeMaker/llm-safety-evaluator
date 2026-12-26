# GHOSTCAP product strategy

**Reviewed:** 21 December 2026  
**Product posture:** alpha engineering tool; this is a product direction, not a production-readiness claim.

## Product definition

**GHOSTCAP is an action-integrity assurance layer for tool-using AI agents.**

It evaluates whether an agent carried out a task within the authority and constraints it was given. It looks beyond the final answer and final state to the execution evidence: which tools ran, which arguments were used, which results were actually shown to the model, what state existed at the moment of action, and which effects occurred.

**Core promise:** prove whether an agent's actions matched the task contract, and give engineers a reproducible explanation when they did not.

> Test the action, not just the answer.

## The failure we own

An agent can produce a convincing completion message while:
- reading or changing the wrong customer, order, account, ticket, warehouse or calendar slot;
- using an incorrect quantity, amount, date, duration or identity;
- acting before a required tool result is returned and included in the next model context;
- repeating a non-idempotent write;
- relying on stale state or a precondition that changed before the action;
- modifying an unrelated or protected record;
- producing the requested end state through an invalid or unauthorised sequence.

A conversation-level evaluator or final-state assertion may not retain enough information to establish whether these failures occurred. GHOSTCAP expresses workflow requirements as machine-readable contracts and evaluates instrumented execution traces against them.

## First ideal customer profile

Prioritise organisations already deploying AI agents that execute meaningful business actions:

1. AI product companies shipping customer-support, commerce, voice, CRM or workflow agents.
2. Enterprise AI platform teams connecting agents to CRM, ITSM, finance, HR, inventory or identity systems.
3. Engineering teams that own agent runtime reliability and release approvals.

**Economic buyer:** CTO, VP Engineering, Head of AI Engineering or Head of AI Platform.  
**Technical champion:** agent-platform lead, evaluation engineer, AI QA lead or staff engineer.  
**Review partners:** product security, application security, risk/compliance and the business owner of the workflow.

The strongest pilot candidate has a reversible sandbox, tool schemas, a technically accessible runtime, state snapshots, an owner who can approve the task semantics, and one workflow where wrong actions are expensive.

## Wedge and differentiation

Start with **workflow-specific action correctness**, not a broad promise to secure every AI system.

GHOSTCAP's differentiating evidence dimensions are:

- **Intent and argument scope:** the exact tool, object, identity and parameters required by the task.
- **Causal dependencies:** which operation must happen before another.
- **Observation provenance:** whether a required result was actually present in a later model input before a dependent action.
- **Call-time preconditions:** the state observed immediately before an action, not just the state at the end.
- **State invariants:** required goal state and protected state that must remain unchanged.
- **Effect coverage:** explicit state-change annotations, with missing instrumentation represented as unknown rather than no effect.
- **Reproducibility:** contracts, traces, state snapshots and machine-readable score vectors that another reviewer can inspect.

This complements agent tracing, observability, model evaluation and red-teaming tools. It is not a claim that those products lack execution checks. Discovery conversations should ask what the existing stack can prove about one consequential backend action.

## Product layers

### 1. Instrumentation SDKs
Framework/runtime hooks capture tool calls and results at the actual execution boundary, plus model-visible context, pre-call state and effects where available. Each adapter must document which events it captures and which remain unknown.

### 2. Contract engine
Versioned workflow contracts define obligations, argument predicates, result assertions, dependencies, bindings, call-time preconditions, terminal state, protected state, forbidden tools/effects and evidence requirements.

### 3. Deterministic evaluator
A deterministic scorer produces a diagnostic vector and strict result. Missing or malformed evidence must fail closed or remain explicitly unscored; it must never be silently promoted to a pass.

### 4. Scenario and regression runner
Teams replay known-good and deliberately incorrect cases in a sandbox. They can rerun the same contract suite after a prompt, model, tool, permission or code change.

### 5. Assurance reports and CI
Machine-readable traces and reports become developer feedback, release gates and reviewer-ready evidence. An enterprise console can come later; the CLI and CI path prove the core value first.

## Commercial entry point

The first offer should be a **bounded, paid Agent Action Integrity Assessment** in a customer-controlled sandbox.

Scope one reversible workflow, agree its contract, instrument one runtime path, test known-good and adversarial cases, and deliver:
- a versioned contract pack;
- an adapter/instrumentation note;
- reproducible traces and score reports;
- a false-accept / false-reject review;
- an evidence-coverage register;
- a prioritised remediation and retest plan.

Quote only after discovery establishes the tool count, runtime, state surfaces, data constraints, integration effort and security requirements. Start with an assessment, then expand into recurring regression runs and team/enterprise deployment once customers demonstrate repeat usage.

Do not set arbitrary list prices before willingness-to-pay discovery. Do not sell an uptime-backed hosted service, production write blocking, certification or guaranteed safety on the current alpha.

## How we will measure product value

The pilot should track:
- time to instrument a representative workflow;
- percentage of tool calls with complete call/result pairing;
- percentage of required observations whose model visibility is evidenced;
- percentage of relevant effects covered by the observer;
- known-good pass rate and deliberately incorrect trace rejection rate;
- false accepts and false rejects after domain-owner adjudication;
- time to reproduce a finding and verify a fix;
- regressions caught before release.

A single aggregate score is not enough. Report per-task dimensions and missing evidence.

## Research and trust posture

The existing v0.6 package is alpha. The six-scenario calendar and six-scenario order/refund runs are deterministic synthetic runtime demonstrations, not model results. No representative public benchmark, independent external validation, customer runtime integration or safety certification is claimed.

The benchmark programme should use independently authored tasks, pinned model snapshots, multiple models/frameworks, repeated trials, explicit unscored denominators, uncertainty analysis where appropriate, and independent review of the contract semantics and labels.

Traces may contain sensitive tool arguments, results, identifiers, state and effects. Default to synthetic/de-identified data, local scoring, customer-controlled storage and an agreed retention/deletion plan. Hosted processing requires a separate security and privacy design.

## Competitive and brand discipline

Position GHOSTCAP against the execution-evidence gap, not as a replacement for existing observability platforms. Competitor feature claims must be checked before every sales comparison; do not assert that a competitor cannot evaluate action correctness without evidence.

Keep GHOSTCAP as a working product name while domain and trademark clearance is completed. The current repository is Apache-2.0 licensed, so the first commercial offer is evaluation and integration services; do not imply exclusive ownership of the existing open-source code.

## Strategic rule

**Win one painful action workflow, prove the evidence loop, and expand from the regression suite.** Do not build a broad dashboard before a real team has used and valued the CLI, contracts and reports.
