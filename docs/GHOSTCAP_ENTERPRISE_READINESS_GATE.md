# GHOSTCAP enterprise readiness gate

**Purpose:** internal release and sales-readiness control for enterprise design-partner conversations.  
**Applies to:** GHOSTCAP v0.6 scorer, OpenAI Agents SDK adapter, signed capture/evidence path and any customer-specific adapter.  
**Current product status:** alpha; engineering evaluation only.  
**Current hardening baseline:** `ghostcap-fail-closed-hardening` at `cc1df86d13990f2be58542b668c830d703eaa2d7` (25 December 2026).  
**Decision:** do not describe GHOSTCAP as production-ready, independently validated or error-free.

## 1. Non-negotiable claims policy

GHOSTCAP must never be sold as a system that guarantees zero errors or catches every unsafe action.

The claim we can test is narrower:

> Given a valid workflow contract and sufficiently complete, trustworthy instrumentation, GHOSTCAP deterministically evaluates whether the recorded execution evidence satisfies that contract and explains which declared requirements passed, failed or could not be established.

Always distinguish:
- **Scorer determinism** — the same valid contract and evidence should produce the same score.
- **Capture completeness** — whether every relevant event was actually captured.
- **Evidence authenticity** — whether the captured records and state snapshots are protected against later tampering.
- **Execution truth** — whether the external system really performed the claimed action.
- **Coverage** — which tools, systems, fields, turns and effects were actually observed.

A signature or hash protects the evidence it covers; it does not prove that the producer captured every action or that an external action occurred. Missing evidence must remain unknown / insufficiently evidenced, never be silently interpreted as proof of absence.

Never make broad superiority claims against Agentverse, Testing Studio, an incumbent evaluator, or an entire platform without a same-workflow comparison against a customer-approved baseline and independently adjudicated outcomes.

## 2. Current known product boundaries

- Core package: `ghostcap-eval 0.6.0a1`, Apache-2.0, alpha.
- Core scorer is deterministic and local; it does not call a model or upload traces by itself.
- The advanced OpenAI Agents SDK adapter targets pinned `openai-agents==0.28.0` and local Python `FunctionTool` calls. It is not a universal connector.
- Hosted MCP, remote tools, handoffs, computer-use, streaming chunks and distributed workers are not generally claimed as covered by the current adapter. Any such support requires a separately scoped and tested integration.
- The optional capture/signing service is alpha, not a production-managed hosted control plane.
- Backend action receipts are meaningful only where the resource-owning backend issues a receipt and its key/source/policy are independently trusted.
- A capture-service signature authenticates records received and signed by that service. It does not by itself prove producer-side completeness or the real-world truth of a tool action.
- No production customer-runtime validation, independent security review, certification, compliance attestation, hosted multi-tenant SaaS or SLA is currently claimed.
- Existing calendar and order/refund scenarios are synthetic deterministic tool executions. They are not a representative public benchmark or proof of live-model/customer performance.
- The separate 20-case network-support privacy corpus is a different research track and must not be described as a GHOSTCAP action benchmark.

## 3. Immediate hardening change: call-time state evidence

A review found that a `not_exists` precondition could pass when a tool-call event had no `state_before` snapshot: a missing snapshot was treated as if the requested path had been observed to be absent.

The hardening branch now changes this behavior:
- every precondition fails when the call-time state snapshot is missing;
- `not_exists` passes only when an actual dictionary snapshot is present and omits the requested path;
- a regression test covers missing snapshot rejection;
- a second regression test covers a genuinely observed absent path;
- the scorer specification documents this fail-closed rule.

Patch baseline: `cc1df86d13990f2be58542b668c830d703eaa2d7`.

**Validation status at the time this document was written:** the code, tests and spec changes are committed to the advanced hardening branch. Fresh GitHub Actions results for this exact commit have not yet been confirmed. Earlier green checks on the previous head do not validate this commit. The combined status currently reports a Vercel build-rate-limit failure; it is not a substitute for the required test matrix. Do not claim this patch has passed CI until new results are visible.

## 4. Required release gates before an enterprise cold pitch

### Gate A — exact-commit automated validation

On the exact proposed head, require:
- Python 3.10, 3.11 and 3.12 test matrix passes;
- package installation and CLI smoke test pass;
- all scorer, runtime, SDK-adapter and capture-service tests pass;
- calendar/refund synthetic runners pass expected-classification checks;
- dry-run planners for the supported model and SDK paths pass without provider calls;
- dependency audit has no unreviewed high/critical finding (any temporary exception is explicit, narrow, time-bounded and disclosed);
- CodeQL passes;
- full-history secret scan passes;
- SBOM generation succeeds;
- no CI result from an older commit is represented as current-head evidence.

A green build is necessary, not sufficient. Retain the exact commit SHA and links to every run.

### Gate B — scorer and evidence adversarial suite

The regression suite must explicitly challenge:
- wrong object, customer, tenant, account, SKU, warehouse or resource identity;
- wrong amount, units, dates, duration, currency, arguments or extra/unexpected keys;
- missing, failed, duplicate, out-of-order or mismatched tool calls/results;
- a result that exists in a tool callback but is absent from the next actual model input;
- dependency and result-to-argument binding violations;
- stale or failing call-time preconditions, including missing snapshots for `exists` and `not_exists`;
- changed protected state and declared forbidden tools/effect paths;
- absent effect annotations versus an explicitly observed empty effect set;
- duplicate JSON keys, non-standard JSON constants, malformed and over-deep input;
- callback exceptions, missing/non-boolean result classifiers, cancellation and concurrent event attribution;
- tampering, replay, wrong run IDs, missing signatures, wrong signer keys and altered state snapshots where signed commitment is required;
- duplicate, missing or mismatched backend action receipts for workflows that claim backend-action assurance.

Each adversarial test must state the expected result before it runs. Keep rejected executions, false accepts, false rejects and not-assessable evidence gaps visible in the report. Do not weaken contracts to make a model or test suite pass.

### Gate C — real adapter smoke, but no external business writes

Before saying the OpenAI Agents adapter has been exercised live:
- run a pinned model through the actual `Runner.run` path and the adapter;
- use only synthetic in-memory tools with no real calendar, CRM, payment, email or customer system connected;
- run the separate capture service with distinct control-plane, writer and evaluator-consumer credentials;
- verify the detached signature using a separately pinned public key and independently retained expected run ID;
- consume the signed evidence once and independently re-run the deterministic scorer;
- preserve the raw sanitized report, exact model identifier, package/SDK versions, commit SHA and artifact digest;
- explicitly report whether the task passed, failed, or was not assessable due to evidence gaps.

Local Ollama inference is useful for low hosted-token cost, but must be labelled as local-model evidence. A single successful smoke run is a plumbing demonstration, not a benchmark. Any provider-hosted model request requires explicit review of current pricing and spend limits first.

### Gate D — independent review

Obtain a review from an engineer who did not author the implementation. The review must cover scorer semantics, trace completeness assumptions, SDK lifecycle hooks, capture trust boundaries, cryptographic key custody, backend receipt trust, dependency posture and deployment assumptions.

Before outreach claims any security assurance:
- resolve all blocking and high-severity findings;
- document medium/low findings and acceptance owners;
- rerun affected tests and the full CI suite on the resulting exact head;
- keep the PR open until maintainer review is complete.

Independent review is not certification. A lack of reported findings is not proof of no defects.

### Gate E — customer-specific pilot feasibility

Do not quote a fixed schedule, fixed scope or fixed fee until discovery confirms:
- exact agent framework and version;
- tool execution boundary and all write-capable tools in scope;
- where tool results are placed into model context;
- trusted source for pre-call/final state;
- which system can provide authoritative side-effect or action receipts;
- safe sandbox/replay environment and reversible test data;
- data access, retention, deletion and redaction requirements;
- technical and business owners who can adjudicate workflow correctness.

If the target runtime cannot expose reliable evidence, mark that part out of scope or not assessable. Do not claim the product can see through an uninstrumented boundary.

## 5. Pilot measurement design

For a customer-selected workflow, freeze the task contract, scenario set and expected outcomes before evaluation. Have the customer domain owner (and, where possible, a second independent reviewer) adjudicate the gold labels.

Run the same agreed traces through:
1. the customer's current evaluation or QA baseline;
2. GHOSTCAP;
3. the customer-adjudicated expected outcome.

Report at least:
- false accepts: incorrect executions that were accepted;
- false rejects: correct executions that were rejected;
- not-assessable cases caused by missing/ambiguous evidence;
- coverage by tool, argument field, object identity, model-visible result, state path and effect source;
- repeatability on repeated runs over identical inputs;
- instrumentation/integration effort and runtime overhead where measured;
- concrete failure explanations and remediation candidates.

Do not collapse this into one accuracy percentage. Show the confusion matrix, underlying scenario inventory, disagreements, confidence limits where statistically meaningful, and exclusions. Do not set arbitrary pass-rate targets after seeing results; agree acceptance thresholds with the customer before the run.

## 6. Sales readiness decision

### Allowed now
- Describe the alpha as a deterministic, contract-based evaluator for instrumented tool-using agent workflows.
- Offer a technical discovery conversation and a bounded, paid, customer-controlled sandbox pilot, subject to readiness gates.
- Explain the specific evidence and integration prerequisites.
- Share public source code and clearly labelled synthetic demonstrations.

### Not allowed yet
- “Zero errors”, “100% safe”, “catches every bad action”, “unbreakable”, “production-ready”, “fully secure”, “certified” or “compliance-ready”.
- “Better than Agentverse” or “more accurate than Hexaware” without same-workflow, independently adjudicated comparative evidence.
- Claiming that every tool, MCP integration, remote action or external side effect is covered.
- Describing synthetic scripted runs as live-model results, customer outcomes or a representative benchmark.
- Claiming independent approval when none has been completed.

**Go/no-go rule:** send a technical cold pitch only after Gate A has passed on the exact head, Gate B has no unresolved known false-accept defect in the declared scope, Gate C has been completed for the exact adapter being described, and the email accurately discloses the remaining alpha and integration boundaries. Gate D remains mandatory before security/certification/production claims or deployment recommendations.
