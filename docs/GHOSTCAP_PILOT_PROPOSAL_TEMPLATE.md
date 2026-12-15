# GHOSTCAP — design-partner pilot proposal template

> **Working proposal template, not a signed contract or legal advice.** Complete only after a technical discovery call. Have commercial, privacy and legal terms reviewed by the parties before signature.

## 1. Proposal details

| Field | Complete after discovery |
|---|---|
| Customer | [Company / business unit] |
| Customer technical owner | [Name / role] |
| Customer business owner | [Name / role] |
| GHOSTCAP lead | Prakash Chand Jain |
| Proposal date | [Date] |
| Proposal validity | [Date / period] |
| Selected workflow | [One reversible agent workflow] |
| Environment | [Customer-controlled sandbox / replay environment] |
| Runtime/framework | [Exact product and version] |
| Target start and finish | [Agree after technical review] |

## 2. Executive summary

GHOSTCAP is a trace-based contract evaluator for tool-using AI agents. It checks whether a recorded agent execution satisfies task-specific requirements for tool selection, arguments, results, dependencies, model-visible observations, call-time state, final state, protected state and declared side effects.

This proposal covers a bounded design-partner evaluation of **one workflow** in a customer-controlled non-production environment. The purpose is to determine whether GHOSTCAP can produce accurate, reproducible execution-evidence findings for that workflow.

This is an alpha technical pilot. It is not a general safety certification, compliance attestation, production service, or guarantee that an agent is safe.

## 3. Customer problem and selected workflow

**Business problem:** [Describe a specific execution failure or control gap.]

**Agent under evaluation:** [Name, version, runtime, model/provider where applicable.]

**Workflow under evaluation:** [Example: order cancellation/refund, appointment booking, IT ticket creation, CRM record update.]

**Why this workflow is suitable:** [Explain how it is reversible, sandboxed and bounded.]

**Tools and systems in scope:** [List exact tools, APIs, object types and systems.]

**Out-of-scope actions or data:** [List exclusions.]

## 4. Scope and work plan

The parties agree the exact task count, tools, data surfaces and schedule after reviewing the runtime and its evidence hooks.

| Workstream | Planned activity | Output |
|---|---|---|
| Discovery | Review workflow, tool schemas, expected outcomes, sandbox and data boundaries | Agreed scope and technical entry criteria |
| Contract design | Translate task rules into versioned GHOSTCAP contracts | Contract pack and review notes |
| Instrumentation | Connect actual tool calls/results, model-context visibility and state snapshots | Integration plan or tested adapter changes |
| Scenario design | Create known-good and deliberately incorrect cases | Scenario matrix with expected classifications |
| Evaluation | Run the cases locally and preserve the raw evidence | Trace files, score reports and hashes |
| Review | Review false accepts, false rejects and evidence gaps with customer owner | Findings and prioritised next-step register |
| Close-out | Present results, limitations and recommended next experiment | Pilot close-out report |

## 5. Evidence to be captured

Where available in the customer sandbox, the runtime integration will capture:

- Exact tool/function name, arguments, call ID and model-turn index.
- Actual tool result, success/failure and matching result ID.
- The specific model turn in which each result was actually included in context.
- Pre-call state snapshots and final state snapshots from a source the customer trusts.
- Observed side effects, with the covered systems/fields and any known instrumentation gaps.
- Contract version, scorer version, scenario ID and report hashes.

**Important:** missing visibility or effect evidence is reported as missing/unknown. It is not treated as proof that the agent saw a result or that no side effect occurred.

## 6. Customer responsibilities and prerequisites

The customer will provide:

- A non-production sandbox, replay harness or other reversible test surface.
- Synthetic or de-identified data for the initial pilot.
- Tool/API schemas, expected business rules and examples of valid/invalid actions.
- A technical owner to connect the runtime hooks or support an adapter.
- Trustworthy sources for pre-call and final state snapshots.
- A way to identify which returned tool results enter the next model context.
- A domain reviewer who can adjudicate task correctness and approve contract semantics.
- Any required access approvals, test credentials, rate limits and safe test accounts.

The customer remains responsible for the safety and access controls of its environment and for preventing test operations from reaching production systems.

## 7. Deliverables

1. Versioned GHOSTCAP contract pack for the selected workflow.
2. Runtime instrumentation and integration notes, including any framework-specific adapter changes agreed in scope.
3. Reproducible local evaluation command(s).
4. Machine-readable traces, score reports and run manifest.
5. Scenario matrix with expected/observed outcomes.
6. Failure analysis covering tool arguments, object identity, dependencies, observation provenance, call-time state, final/protected state and side-effect evidence where instrumented.
7. Evidence-coverage and instrumentation-gap register.
8. Close-out report with recommended follow-on work and a go/no-go decision.

## 8. Pilot acceptance criteria

The pilot is considered complete when all of the following are reviewed with the customer:

- The customer can reproduce the reported results from retained contracts, traces and state snapshots.
- Agreed known-good traces are classified as passing.
- Agreed adversarial traces are classified as failing for the intended reasons.
- False accepts and false rejects are enumerated and investigated; they are not hidden by an aggregate score.
- Model-visible result provenance and effect coverage are explicitly described.
- The customer domain owner signs off that the contracts reflect the selected workflow's agreed semantics.
- Open issues, limitations and follow-on work are documented.

Acceptance does not mean that every possible failure mode is detected or that the agent is safe for production.

## 9. Data handling and security boundaries

**Default pilot posture:** use a customer-controlled non-production environment and synthetic or de-identified data.

GHOSTCAP's local scorer does not need to transmit trace files to a GHOSTCAP-hosted service. However, the customer runtime, model provider, framework, observability platform and any connected APIs may process data under their own configurations. Confirm those flows separately before testing.

Trace files may contain customer identifiers, arguments, state values, records and before/after effect data. The parties must agree before the pilot:
- where raw traces and reports are stored;
- which people can access them;
- what is redacted or pseudonymised;
- retention and deletion dates;
- whether any model/provider receives the prompt or tool context;
- whether data may be used for debugging or future product development.

No customer data should be copied into public GitHub issues, commits, public examples or unapproved services.

## 10. Commercial terms to complete after discovery

| Item | Agreed value |
|---|---|
| Fixed pilot fee | [Quote after scope and integration review] |
| Currency and taxes | [Specify] |
| Payment milestones | [Specify] |
| Third-party API/model usage | [Customer-owned account or separately agreed cap] |
| Travel / on-site costs | [Included / excluded / pre-approved] |
| Additional framework adapter | [Included scope or separate change request] |
| Support window | [Specify] |
| Change requests | [Written scope and fee approval before work] |

Do not quote a fixed fee before the parties know the number of tools, state surfaces, runtime type, security requirements and expected adapter effort. Do not promise a fixed delivery date until those dependencies have been checked.

## 11. Licensing and intellectual property

The current GHOSTCAP repository is Apache-2.0 licensed. This proposal does not grant an exclusive licence to the existing repository code. Any customer-specific code, integration changes, deliverable ownership, confidentiality, patent/copyright treatment and rights to reuse generic improvements must be explicitly agreed in the final contract.

## 12. Exclusions

Unless added by written change request, this pilot excludes:

- Production write access or autonomous production deployment.
- A hosted multi-tenant GHOSTCAP SaaS subscription.
- Formal safety, security, regulatory or compliance certification.
- A universal benchmark or statistically representative estimate of agent reliability.
- Penetration testing, red-team certification or independent audit.
- Guaranteed detection of effects outside the instrumented surface.
- Support for every agent framework or streaming protocol.
- SLA, uptime, incident-response or 24/7 support commitments.

## 13. Sign-off

**Customer representative:** [Name, title, organisation, date]

**GHOSTCAP representative:** [Name, title, date]

The signed statement of work and any data-processing/security addenda supersede this working template.
