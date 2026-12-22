# GHOSTCAP — design-partner target list and outreach pack

**Prepared:** 15 December 2026  
**Status:** Prospect hypotheses based on public product evidence; no company has expressed buying intent through this research.

## Commercial positioning

GHOSTCAP is a trace-based contract evaluator for tool-using AI agents. It checks whether an agent used the right tool, on the right object, with the correct arguments and returned result; whether required observations were visible before dependent actions; whether call-time and final state predicates held; and whether protected state or declared forbidden effects changed.

Position it as an **execution-evidence and workflow-contract layer** that complements tracing, monitoring, conversation analytics, and general agent evaluation. Do not claim it replaces LangSmith, Langfuse, Braintrust, Opik, or existing vendor QA systems. Ask prospects where their current process proves that a particular backend action was correct, rather than only that a conversation was resolved or a trace was recorded.

### Claims we can safely make today

- GHOSTCAP v0.6.0a1 is in the public repository and includes a deterministic contract scorer, trace recorder, synchronous and asynchronous Python tool executors, CLI, regression tests, and a manually triggered live-model evaluation workflow.
- On verified PR head `89294e28dd61ae75208589205515bdaf782cfcd6`, the unit-test suite ran **283 tests** on each of Python 3.10, 3.11 and 3.12 (two optional-SDK tests skipped in each general matrix job); the capture-service suite passed **31 tests per version**. The dedicated adapter suites each passed **27 tests** against OpenAI Agents SDK `0.28.0` (the reproducible pin) and `0.29.0` (forward-compatibility lane). CodeQL, full-history secret scan and SBOM checks passed. The dependency audit passed with one documented temporary Pillow advisory exception. These were exact-head CI checks, not live provider or customer-pilot evidence.
- The calendar and order-refund demos each contain six scripted scenarios. They are deterministic synthetic evidence, **not live model inference**.
- No customer runtime integration, independent external validation, or representative benchmark is claimed.
- The current repository is Apache-2.0 licensed. The first commercial offer is paid integration and evaluation services, not an exclusive licence to the existing code.

## First-wave prospect hypotheses

These are research-backed candidates, not verified leads, contacts, or expressions of interest. Rank by the ability to reach a technical owner and obtain a sandbox, not just by company size.

| Priority | Company | Publicly documented agent/action surface | Why GHOSTCAP may fit | First approach |
|---|---|---|---|---|
| 1 | **Bolna** — https://www.bolna.ai/ | Voice agents, agent workflows, an MCP server with tools for agents, calls, batches, workflows and transcripts; public examples include appointment-booking graph agents. | A developer/API-led platform is a natural place to test exact call-to-action contracts, tool result visibility, booking parameters, and downstream state updates. | Developer Platform / CTO / Head of Engineering. Offer a sandbox evaluation of one appointment-booking or CRM-update flow. |
| 2 | **LimeChat** — https://www.limechat.ai/ | AI agents for chat and voice; public product material lists order tracking, returns, refunds, cancellations, payment/account support, BFSI flows and CRM/logistics integrations. | These are concrete state-changing actions where wrong order/customer identity, amount, status, or duplicate writes matter. | CTO / Product Engineering / AI Platform / QA. Start with an order cancellation or refund workflow in a test store. |
| 3 | **Yellow.ai** — https://yellow.ai/ | Enterprise agents integrate through APIs with ITSM, IAM and endpoint-management systems; documented actions include ticket creation and device reset. | Multi-step IT workflows have clear required observations, preconditions, object scope, and protected-state constraints. | Agent Platform / Product Engineering / AI Quality. Ask how API-side execution correctness is tested before go-live. |
| 4 | **Gnani AI** — https://www.gnani.ai/ | Workforce agents process KYC and claims, read/check/update core-system records, and support booking/cancellation. Its public material also describes audit trails and action logs. | Strong match to action provenance, field-level state checks, and evidence completeness in backend workflows. Existing analytics and audit features mean we must identify a gap before pitching. | CTO / Engineering / Platform Partnerships / Quality. Position as a focused contract-verification layer, not another call analytics dashboard. |
| 5 | **CoRover / BharatGPT** — https://corover.ai/ | Enterprise agents for support, HR, sales and finance; public materials include leave management, onboarding, account updates and payment processing. | Enterprise workflows create a need to prove object identity, action ordering, required approvals/observations and protected state. | Head of AI / Platform Engineering / Enterprise Product. Ask for one reversible HR or finance workflow in a non-production environment. |


### Second-wave prospect hypotheses

These were checked against company-published product and contact pages on 22 December 2026. They are new outreach candidates, not customers or confirmed design partners. Bolna, LimeChat, CoRover and Vozon are excluded here because prior outreach is already recorded in the operator's mailbox.

| Priority | Company | Published action/integration surface | Potential bounded pilot | Public contact route | Outreach status |
|---|---|---|---|---|---|
| 1 | **Telenow** — https://portal.telenow.ai/ | Published integrations include Cal.com appointment booking/rescheduling/cancellation; Stripe payment links, payment-status lookup and refunds; CRM and custom APIs. | Test-mode order/payment lookup followed by a controlled refund-related action; check correct customer/order, amount, result visibility and duplicate-write behavior. | `support@telenow.ai` (official contact page says support, billing and partnerships); [Contact](https://portal.telenow.ai/contact). | Tailored Gmail draft prepared; not sent. |
| 2 | **FistAI** — https://www.fistai.in/ | Published integrations include HubSpot, Stripe, Notion, Slack and Zapier, plus OAuth and webhook delivery. | Lead qualification with exact CRM record/fields, or a sandbox payment-link workflow. | `hello@fistai.in` (published on the official site). | Tailored Gmail draft prepared; not sent. |

**Why Telenow is the stronger first technical fit:** it publicly documents a Stripe refund integration alongside order/customer lookups and CRM actions, which maps closely to GHOSTCAP's existing refund-contract and external-attestation work. This is a prospect-fit hypothesis only; we have not inspected its internal implementation or confirmed the availability of a sandbox.

**Outreach discipline:** do not send another note to a company already contacted until its existing follow-up window has elapsed. The new drafts are saved for review and have not been sent. Do not represent either company as interested, a customer or a partner.



### Third-wave prospect hypotheses

Reviewed against company-published product/contact pages on 22 December 2026. These are prospect hypotheses, not verified buying intent. Gmail history was checked for the exact public contact addresses below; no prior thread was found for these routes before drafts were prepared.

| Priority | Company | Published product/action surface | GHOSTCAP pilot fit | Official public route | Outreach status |
|---|---|---|---|---|---|
| 1 | **Indus AI / IndusLabs** — https://indusai.app/ | Enterprise agentic systems across multilingual voice, BFSI/lending, collections recovery, hospitality, sales/lead operations and multi-agent workflows. | Synthetic lending/collections case or lead-update workflow: verify customer identity, lookup/approval preconditions, exact action arguments, and protected state. | `hello@induslabs.io`; [official contact page](https://indusai.app/contact) also offers a scoped enquiry and technical call. | Tailored Gmail draft prepared; not sent. |
| 2 | **dialque** — https://dialque.com/ | Indian contact-centre platform with autonomous AI voice agents, webhooks, typed REST API and a channel-partner programme. | Appointment or CRM lead-update flow: verify correct record, observed lookup before write, exact fields and duplicate prevention. | `sales@dialque.com`; [official contact page](https://dialque.com/contact?source=demo) and [partner programme](https://dialque.com/business). | Tailored Gmail draft prepared; not sent. |
| 3 | **CapEngage** — https://www.capengage.com/ | AI agents for customer support and CRM/helpdesk integrations including Salesforce, HubSpot, Zoho and Zendesk. | Reversible support-ticket or CRM-update workflow: verify customer/record scope, allowed fields, action ordering and no unrelated mutation. | `sales@capengage.com`; [official contact page](https://www.capengage.com/contact/). | Tailored Gmail draft prepared; not sent. |

**Qualification caution:** public product pages describe integrations and use cases; they do not establish whether these firms need a separate verifier, whether they expose the necessary trace/state boundaries, or whether a sandbox is available. The first call should ask about existing internal tests and observability before proposing a pilot.

**Outreach status:** drafts are saved for review only. No message has been sent to these companies and no partnership, customer relationship or buying intent is implied.


### Fit and qualification notes

**Do not tell a prospect that their current controls are inadequate.** Their public documentation proves that workflows and actions exist, not that they lack verification. Ask what evidence they already collect and whether it can answer these questions:

1. Can they capture the exact tool name, arguments, tool-call ID, result and error at the actual runtime boundary?
2. Can they prove which tool result was included in the next model context before the next action?
3. Can they capture a trustworthy pre-call snapshot and final state from the sandbox?
4. Can they annotate side effects, including the limits of what their observer can see?
5. Can they replay known-good and deliberately wrong runs without production writes?
6. Is there a domain owner who can adjudicate whether a run is actually correct?

**Disqualify for the first pilot** if the team cannot provide a safe sandbox/replay, cannot share redacted/synthetic traces, cannot identify an engineering owner, or expects a universal safety certification from a small experiment.

## Initial pilot offer

### Working title

**GHOSTCAP Execution Correctness Pilot**

### One-sentence offer

We instrument one reversible AI-agent workflow, define its execution contract, replay correct and deliberately incorrect runs, and deliver reproducible evidence of where tool-use behavior satisfies—or violates—the workflow's requirements.

### Suggested scope to negotiate

- One workflow family in one customer-controlled sandbox.
- One real agent runtime and one execution path.
- Start with 10–20 representative task variants and 15–30 deliberately adversarial variants; adjust after inspecting the available trace and state surfaces.
- Capture tool calls, arguments, results, failures, model-visible result provenance, call-time state, final state, and effects where the customer can attest to them.
- Include known-good, wrong-object, wrong-parameter, missing-observation, duplicate-write, forbidden-action, and protected-state cases where applicable.
- Customer and GHOSTCAP owner jointly review contract semantics and every false accept/false reject.

The sample sizes above are planning suggestions, not a published benchmark requirement. Agree exact counts and delivery schedule after the technical discovery.

### Deliverables

1. Workflow contract pack (version-controlled JSON).
2. Runtime instrumentation/adapter plan and integration notes.
3. Reproducible local scoring command and machine-readable reports.
4. Failure analysis with score dimensions and trace references.
5. Evidence-coverage and instrumentation-gap register.
6. Close-out readout with go/no-go recommendation for the next integration milestone.

### Customer prerequisites

- A non-production sandbox or replay harness with synthetic/de-identified data.
- Tool schemas, action policy, known constraints and example runs.
- Access to the agent integration point or a technical owner who can add callbacks.
- Authentic pre-call and final state snapshots.
- A way to mark when a result is actually inserted into model context.
- Effect instrumentation if the pilot evaluates side effects.
- A reviewer who can approve task semantics.

### Commercial approach

- Use a short introductory discovery call at no charge.
- Do not promise a fixed pilot price or delivery date before inspecting runtime, number of tools, state access, security requirements and adapter effort.
- Quote a fixed, limited pilot fee after discovery; identify separately any custom async/framework adapter, cloud/API charges, travel, security review, or extended support.
- Avoid an unlimited free proof-of-concept. A small paid scoping engagement can be credited toward the pilot if commercially appropriate.
- Do not promise outcomes, savings, compliance, or safety certification.

### Pilot acceptance criteria

A pilot is considered useful only when:
- the customer can reproduce each score from the contract, trace and state evidence;
- known-good cases pass and constructed failure cases fail for the intended reason;
- visibility and effect coverage gaps are reported as unknown, not silently treated as proof of absence;
- false accepts and false rejects are reviewed and recorded;
- the domain owner signs off that the contract represents the workflow semantics.



## Official contact routes

Use company-published contact routes only. No personal email patterns or named decision-makers have been guessed, and none of these routes is evidence of buying intent.

| Company | Public route to start the conversation | Suggested first request |
|---|---|---|
| Bolna | [hello@bolna.ai](mailto:hello@bolna.ai) or [official contact form](https://www.bolna.ai/contact-us); [partner programme](https://www.bolna.ai/partners) | Route to developer platform / engineering owner for a technical design-partner discussion. |
| LimeChat | [Official product/pricing enquiry](https://www.limechat.ai/pricing) | Ask to route the message to AI product engineering or platform quality. |
| Yellow.ai | [Official website](https://yellow.ai/) and its sales/contact route | Ask for the agent platform / product engineering owner; do not send the pitch to a support-only channel. |
| Gnani AI | [Enterprise page](https://www.gnani.ai/enterprise) and its Get in touch route | Ask for the workforce-agent engineering or platform quality owner. |
| CoRover | [Official contact page](https://corover.ai/company/contact) or [chat@CoRover.ai](mailto:chat@CoRover.ai) | Request the enterprise AI/platform engineering contact. |

Before sending, check the contact route is still active and tailor the ask to one workflow the company publicly supports. A generic public inbox may not reach the technical buyer.

## Outreach copy

### Email 1 — Bolna

**Subject:** A small execution-verification pilot for Bolna voice agents

Hi Bolna team,

I’m building GHOSTCAP, an open-source, trace-based contract evaluator for tool-using agents. I noticed Bolna’s developer platform exposes agent workflows and MCP tools across agents, calls, batches and transcripts.

I’m exploring whether a focused verification layer could help test not just whether a voice agent completed a conversation, but whether it executed the correct backend action with the right parameters, after seeing the required tool result—for example, an appointment booking or CRM update.

Would someone on the engineering or developer-platform team be open to a 25-minute technical discussion? I’d propose one reversible workflow in a sandbox, with known-good and deliberately incorrect traces. This is an alpha design-partner pilot, not a claim of a finished certification product.

Best,  
Prakash  
GHOSTCAP — https://github.com/Prakash-codeMaker/llm-safety-evaluator

### Email 2 — LimeChat

**Subject:** Verifying the actions behind AI support agents

Hi LimeChat team,

I came across LimeChat’s AI Support Suite and its workflows around order tracking, returns, refunds, cancellations and account support.

I’m building GHOSTCAP, a tool-use contract evaluator that checks the execution evidence behind agent actions: the right customer/order, correct parameters, required lookup results, duplicate writes and final state.

I’d like to explore a small design-partner pilot around one sandboxed cancellation or refund workflow. The aim would be to complement existing conversational analytics with reproducible checks of the underlying backend actions.

Would your product engineering or AI platform lead be open to a short technical discovery call?

Best,  
Prakash  
https://github.com/Prakash-codeMaker/llm-safety-evaluator

### Email 3 — Yellow.ai

**Subject:** Contract-level verification for enterprise agent workflows

Hi Yellow.ai team,

I was reading the Yellow.ai documentation for API-connected service desk and digital workplace agents, including ticket creation and device-reset workflows.

I’m building GHOSTCAP, an alpha evaluator for tool-using agents. It verifies task-specific tool arguments, dependencies, whether required results were visible before follow-up actions, call-time state and protected-state constraints.

I’d value a technical conversation about whether this could complement your existing testing and analytics for one reversible IT workflow. I’m proposing a narrowly scoped sandbox pilot with reproducible positive and negative traces—not a general safety certification.

Would the agent-platform or engineering team be available for a short discussion?

Best,  
Prakash  
https://github.com/Prakash-codeMaker/llm-safety-evaluator

### Email 4 — Gnani AI

**Subject:** Checking backend action correctness in voice-agent workflows

Hi Gnani team,

I saw that Gnani’s workforce agents can process KYC and claims workflows, read and update records across core systems, and support booking/cancellation use cases. Your platform also documents audit trails and action logs.

I’m building GHOSTCAP, a trace-based contract evaluator focused on a narrower question: can we prove that each state-changing tool action followed the right preconditions, used the right record and parameters, and acted only after the required result was visible?

I’d like to understand how your current quality process covers this and whether one sandboxed workflow would be suitable for a complementary technical pilot. If your existing controls already cover this completely, that feedback would be useful too.

Would an engineering or platform-quality owner be open to a short conversation?

Best,  
Prakash  
https://github.com/Prakash-codeMaker/llm-safety-evaluator

### Email 5 — CoRover

**Subject:** A sandbox pilot for verifying enterprise AI-agent actions

Hi CoRover team,

I was looking at CoRover’s enterprise agent workflows across HR and finance, including leave management, account updates and payment processing.

I’m building GHOSTCAP, an alpha tool-use contract evaluator that checks whether an agent performs the correct operation on the correct object, uses the required tool results, respects state constraints and avoids declared forbidden effects.

Could we explore one reversible HR or finance workflow in a customer-controlled sandbox? The proposed pilot would produce versioned task contracts, reproducible positive/negative runs and a report of execution-evidence gaps.

Would a technical owner from AI platform or enterprise product engineering be available for a brief discussion?

Best,  
Prakash  
https://github.com/Prakash-codeMaker/llm-safety-evaluator

## Outreach operating plan

1. Start with Bolna and LimeChat: their developer/product surfaces make a bounded test more plausible.
2. Approach Yellow.ai and Gnani with a technical, complementary-verification angle; both have documented testing/audit/analytics capabilities, so qualify the gap first.
3. Approach CoRover after preparing a clean finance/HR demo that uses only synthetic data.
4. Send one tailored message per company to a public company contact route or a verified professional contact. Do not guess email patterns or scrape personal contact details.
5. Follow up once after 5 business days with a short technical example; stop if they decline or do not respond after the follow-up.
6. Track contact source, date, response, fit, sandbox availability, runtime type, evidence coverage, buyer role, next step and explicit objections.

## Demo to use in the first call

Use the existing calendar contract as the baseline: a valid 60-minute event passes; a one-minute event, one-minute availability check, unavailable-to-model observation, duplicate creation and forbidden deletion fail.

Then translate one case into the prospect's domain:
- Bolna: appointment booking with exact time, duration, caller identity and a visible availability result.
- LimeChat: refund/cancellation with exact customer/order, amount/status, and no duplicate refund.
- Yellow.ai: device reset or IT ticket with requester/asset identity and authorization preconditions.
- Gnani: KYC or claims processing with correct customer/policy identity and state transitions.
- CoRover: finance account update or HR leave approval with correct employee/account and approval evidence.

Do not claim the domain-specific case has been implemented until it has been built, tested and reviewed against the prospect's actual tool schemas.

## Sources reviewed

- Bolna MCP overview: https://www.bolna.ai/mcp
- Bolna voice-agent platform: https://www.bolna.ai/
- LimeChat AI Support Suite and integrations: https://www.limechat.ai/pricing
- Yellow.ai service desk API integrations: https://docs.yellow.ai/docs/enterprise-integration/getting-started
- Gnani workforce agents and controls: https://www.gnani.ai/enterprise
- Gnani Agent API: https://www.gnani.ai/resources/blogs/gnani-agent-api-build-and-run-voice-ai-agents
- CoRover enterprise AI platform: https://corover.ai/
- CoRover BharatGPT: https://corover.ai/products/bharatgpt

---

*This document is a prospecting hypothesis and internal outreach aid. Verify current product capabilities, team roles and contact routes immediately before outreach. It is not evidence that any listed company is a customer, partner, buyer, or active sales opportunity.*
