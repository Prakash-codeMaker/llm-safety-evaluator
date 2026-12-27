# GHOSTCAP positioning and design-partner selection

**Research date:** 22 December 2026  
**Product status:** alpha. This document records public-source observations and positioning hypotheses, not validated competitor benchmarks or customer demand.

## 1. Product thesis

GHOSTCAP is a workflow-specific execution-correctness evaluator and evidence-verification toolkit for tool-using AI agents.

It evaluates whether an instrumented agent execution satisfied a versioned task contract: required tool events, object and argument scope, result assertions, causal dependencies, model-visible observations, call-time preconditions, goal/protected state and declared effects. Optional signed capture and external attestations help make selected evidence independently checkable.

**Core message:** Test whether the agent performed the right action, on the right object, with the required evidence and state constraints—not merely whether the conversation or final answer looked successful.

GHOSTCAP is currently an observational alpha evaluator. It is not a production authorization barrier, general runtime policy-enforcement system, safety certification or proof that an external action happened merely because an agent emitted a trace.

## 2. Competitive and adjacent landscape

Public product descriptions change. The observations below are based on the linked public material checked on 22 December 2026. They are not independent product audits; capabilities should be tested hands-on before making comparative claims.

| Project | Publicly described emphasis | Strategic implication for GHOSTCAP |
|---|---|---|
| [Tracekit](https://github.com/Cygnux-Labs/Tracekit) | Pre-execution decisions for tool calls, allow/deny/hold policies, human approval, tamper-evident signed records, offline verification, and broad framework integrations. Its README also describes a proof workflow for coding-agent sessions. | Do not compete on generic signed logs, human approval or broad agent hooks. Test whether GHOSTCAP's task-specific contract semantics and source corroboration complement its runtime controls. |
| [Agentegrity](https://github.com/Cogensec/agentegrity) | Publicly positions itself as an open standard/framework for evaluating, enforcing and proving agent integrity across multiple runtimes/frameworks. | Treat broad integrity and enforcement as an adjacent category. Differentiate through reproducible workflow contracts and explicit evidence requirements; validate overlap against a real scenario. |
| [OWASP Agentic Evidence](https://owasp.org/projects/agentic-evidence) | Open research/engineering effort around execution reconstruction, evidence provenance, investigation, evidence taxonomy and reproducible scenarios. | Align with relevant evidence vocabulary and consider interoperability/contribution. Do not claim GHOSTCAP owns the general agent-evidence category. |
| [AgentProvenance](https://github.com/ByteYellow/AgentProvenance) | Provenance and observability that connect model intent, application context and runtime telemetry into evidence graphs. | Treat as an observability/evidence neighbour. Explore whether GHOSTCAP can consume or export richer provenance rather than recreate telemetry infrastructure. |
| [Formal Runtime Verification for Tool-Using LLM Agents](https://arxiv.org/abs/2610.09793) | Studies formal temporal monitoring over AgentDojo and STAC traces, including the importance and attackability of provenance and trace fields. | GHOSTCAP must show precisely what its recorded trace supports; provenance fields themselves need trustworthy binding to the lookup/result that generated them. |
| [Do Agent Benchmarks Do What They Say?](https://arxiv.org/abs/2609.37315) and [artifact](https://github.com/rohithreddybc/tool-contract-conformance) | Audits whether tools behave consistently with their advertised contracts and whether evaluators verify the actual state changes they claim. | This is a highly relevant independent-review source. Engage respectfully and ask for adversarial critique; do not imply the work is equivalent to GHOSTCAP. |

### Positioning decision

Avoid broad claims such as:
- “The only agent integrity platform.”
- “A tamper-proof audit log for all AI agents.”
- “Stops unsafe actions.”
- “Certifies agent safety.”
- “Proves every external action occurred.”

Prefer:
- “A deterministic workflow-contract evaluator for tool-using agents.”
- “Checks action sequence, arguments, observation provenance and state constraints.”
- “Produces reproducible evidence and reports missing instrumentation explicitly.”
- “Can attach separately trusted source attestations to a specific run, task and action.”
- “Complements runtime authorization, guardrails, observability and audit logging.”

The potential differentiator is the semantic layer: *what should this workflow do, in what order, with what evidence, against which object and state?* The signed trace, transparency and external-attestation components are supporting evidence mechanisms, not the entire product.

Before publishing a comparison, run the same small scenario against GHOSTCAP and the relevant project. Record input contract, runtime, event coverage, state observer, expected result, false accepts, false rejects and deployment assumptions. Do not infer feature absence from a README omission.

## 3. Design-partner qualification

A prospect is a good fit only when all of these can be established in discovery:

1. It operates an AI agent that performs a consequential backend action—not just conversational response generation.
2. A single reversible workflow can be isolated in a customer-owned sandbox or replay environment.
3. The team can expose tool schemas and a trustworthy execution boundary.
4. Required tool results and their presence in subsequent model context can be observed.
5. Pre-call and final state can be inspected; effect evidence is available if effects are in scope.
6. A named engineering owner and business/domain owner can adjudicate task semantics.
7. The company has a specific unanswered assurance question not already fully covered by its current tests, guardrails, audit trail or quality tooling.

Disqualify or pause when there is no sandbox, no reliable state/effect observation, no runtime owner, no permission to inspect evidence, or an expectation that GHOSTCAP provides universal certification.

## 4. Prospect hypotheses

These are fit hypotheses based on public product material, not evidence of buying intent, product deficiencies or a confirmed sandbox.

| Priority | Company | Publicly described action surface | Best first workflow hypothesis | Public route and status |
|---|---|---|---|---|
| 1 | **Telenow** | Calendar booking/rescheduling, customer/order lookup, Stripe payment and refund actions, CRM integrations. | Refund-status or appointment workflow with exact customer/order identity, required lookup, amount/slot, observation provenance and duplicate-write checks. | https://docs.telenow.ai/integrations/ — tailored draft prepared to support@telenow.ai; not sent. |
| 2 | **Voicegun** | CRM sync, REST API/webhooks, appointments, lead qualification, collections, payment links and multichannel follow-ups. | Lead-to-booking or collections follow-up: correct customer identity, source lookup, exact CRM update, required confirmation and no duplicate write. | sales@voicegun.ai; https://voicegun.ai/ — tailored draft prepared; not sent. |
| 3 | **FistAI** | Public integrations include CRM, Stripe, Notion, Slack and Zapier. | CRM lead update or payment-link workflow with exact record and parameter checks. | hello@fistai.in — tailored draft prepared; not sent. |
| 4 | **Indus AI / IndusLabs** | Enterprise agentic work across multilingual voice, BFSI/lending, collections and lead operations. | Synthetic collections case with identity, approval/precondition, action and protected-state checks. | hello@induslabs.io — tailored draft prepared; not sent. |
| 5 | **dialque** | Voice-agent platform with REST API, webhooks and channel-partner programme. | Appointment or CRM update workflow with call-result to backend-state reconciliation. | sales@dialque.com — tailored draft prepared; not sent. |
| 6 | **CapEngage** | AI support agents with CRM/helpdesk integrations including Salesforce, HubSpot, Zoho and Zendesk. | Reversible support-ticket update with requester/object scope and protected-field checks. | sales@capengage.com — tailored draft prepared; not sent. |
| 7 | **Edesy** | Public developer material describes REST APIs, webhooks, custom HTTP functions, data writes and payment-received events. | Payment-received to CRM/order-state reconciliation in a sandbox. | https://edesy.in/ai-voice-agent/developers and https://www.edesy.in/ai-voice-agent — contact/demo route; no direct email selected. |
| 8 | **Exotel** | Publicly describes tool/function calling, backend APIs, synthetic-call simulations, guardrails, required actions and broad call-quality scoring. | Discovery only: understand whether its existing quality/guardrail stack can already verify exact backend action semantics and source state. | https://exotel.com/products/gen-ai-voice-agents/ — demo/contact route; no email guessed. |

### Existing outreach exclusions

Do not create a new first-touch message to companies already contacted. The mailbox contains prior outreach to Bolna, LimeChat, CoRover, Vozon, Gnani, Yellow.ai, Sarvam, Sprio and Ravan.ai. Respect the existing follow-up windows and stop conditions.

The six tailored prospect drafts listed above are drafts only. A prepared draft is not a sent message, a response or a partnership.

## 5. Independent-review route

A particularly relevant review candidate is **Rohith Reddy Bellibatlu**, author of the executable tool-contract conformance audit and maintainer of its public replication artifact:

- Paper: https://arxiv.org/abs/2609.37315
- Artifact: https://github.com/rohithreddybc/tool-contract-conformance
- Publicly listed contact route: rohithreddybc@gmail.com

Ask for a narrow critique of false accepts, contract coverage, probes, evidence gaps and the relationship between tool-reported outcomes and underlying state. Ask for technical criticism only—not endorsement, certification or equivalence.

Other prior GHOSTCAP reviewer invitations are recorded in PR #38 and should not be repeated without a meaningful new reason.

## 6. Pilot offer and measurement

Offer a bounded **Agent Action Integrity Assessment** in one customer-owned sandbox.

### Suggested initial scope

- One workflow family and one runtime path.
- A small set of known-good examples plus deliberately incorrect counterexamples. A planning range of 10–20 normal variants and 15–30 negative variants is a starting hypothesis, not a fixed requirement.
- One domain owner to approve the workflow contract.
- Synthetic or de-identified data by default.
- No production write access.

### Required outputs

1. Versioned task-contract pack.
2. Runtime instrumentation and evidence-coverage note.
3. Raw reproducible trace/state evidence, with agreed redaction and retention.
4. Machine-readable score vectors and evaluator reports.
5. False-accept and false-reject analysis.
6. Remediation and retest plan.

### Pilot metrics

Report at least:
- Tool-call/result pairing coverage.
- Percentage of required results demonstrably visible to the model before dependent actions.
- Pre-call state and final-state coverage.
- Declared effect coverage and unknown/unobserved effects.
- Known-good pass rate and adversarial rejection rate.
- False accepts and false rejects after domain-owner adjudication.
- Time to reproduce a finding and validate a fix.

Do not summarize a pilot with one aggregate score alone. Keep unscored runs and missing evidence visible in the denominator and report.

## 7. Immediate execution order

1. Send the focused independent-review request to the new reviewer only after approving the saved draft.
2. Prioritise one design-partner discovery conversation, initially Telenow or Voicegun, only after approving the corresponding saved draft.
3. Qualify sandbox, runtime hooks, state visibility and domain owner before promising pilot scope.
4. Complete the controlled OpenAI SDK and Stripe test-mode validations under the existing spend/credential gates.
5. Run the pilot; publish only findings the customer permits and the retained evidence supports.

The guiding rule is: **win one painful workflow, prove the evidence loop, then expand.**
