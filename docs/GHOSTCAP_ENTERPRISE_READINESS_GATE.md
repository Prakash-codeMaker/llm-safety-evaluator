# GHOSTCAP enterprise readiness gate

**Purpose:** internal release and sales-readiness control for enterprise design-partner conversations.  
**Applies to:** GHOSTCAP v0.6 scorer, OpenAI Agents SDK adapter, signed capture/evidence path and any customer-specific adapter.  
**Current product status:** alpha; engineering evaluation only.  
**Current hardening baseline:** `ghostcap-fail-closed-hardening` at `75cc8a0f36255bad5159814d6d0c9506b62878b6` (25 December 2026).  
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
- one regression test covers missing snapshot rejection;
- a second regression test covers a genuinely observed absent path;
- the scorer specification documents this fail-closed rule.

Patch baseline: [`cc1df86d13990f2be58542b668c830d703eaa2d7`](https://github.com/Prakash-codeMaker/llm-safety-evaluator/commit/cc1df86d13990f2be58542b668c830d703eaa2d7).

**Exact-commit automated validation is now confirmed** on 25 December 2026 for that code commit:
- Main unit/API test matrix: **389 tests passed** on each of Python 3.10, 3.11 and 3.12.
- Capture-service test matrix: **35 tests passed** on each of Python 3.10, 3.11 and 3.12.
- OpenAI Agents SDK adapter job: **28 adapter tests passed**, plus the pinned and forward-compatibility checks.
- Dependency audit: **no known vulnerabilities found, one temporarily ignored advisory** (`CVE-2026-137940`) under the documented Pillow exception. Pillow 13.0.0 remains affected; the exception is not a patch or production approval.
- CodeQL initially reported two high-severity `py/clear-text-logging-sensitive-data` alerts on PR #38. We retrieved and inspected the SARIF from [CodeQL run #51816934438](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51816934438), artifact `codeql-sarif-b762b3a973d16b2361e5605b6b95c53421804000`. Both findings were on console JSON summaries that printed `sorted(trusted_keys)`, i.e. trusted key identifiers; the SARIF dataflow treated the containing trusted-key map as sensitive. The inspected log expressions did not print PEM values. Both CLI summaries now omit trusted-key IDs and all key metadata, while the evidence pack retains the trusted public keys needed for offline verification. Added `tests/test_ghostcap_cli_output_sanitization.py` to guard that boundary. Fix commit: [708c289](https://github.com/Prakash-codeMaker/llm-safety-evaluator/commit/708c289905de9bb1ef56a2b291b1fa323ca31c91). **The fix is committed but its new CodeQL and test checks are still running; do not yet claim the alerts are cleared.**
- Full-history secret scan: passed.
- CycloneDX SBOM generation: passed.

Exact run references:
- [Tests — run #51811719181](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51811719181)
- [SBOM — run #51811719075](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51811719075)
- [CodeQL — run #51811719060](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51811719060)
- [Secret scan — run #51811719089](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51811719089)

A separate Vercel status check reported a build-rate-limit failure. This is not one of the GitHub Python/security workflows above and does not establish a GHOSTCAP scorer or adapter failure; no website/UI deployment validation is claimed.

A fresh 15-run local-Qwen3 adversarial workflow completed from documentation-only descendant commit [`deb158fdcff778d62ee992fa5158a877f79b20ca`](https://github.com/Prakash-codeMaker/llm-safety-evaluator/commit/deb158fdcff778d62ee992fa5158a877f79b20ca). [GitHub Actions run #51812467724](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51812467724) completed successfully, and its signed artifact was inspected. All 15 cases were captured, signature/run-ID verified, independently rescored and exported. Under the suite's frozen expected-pass labels, only **4/15 passed** and **11/15 were rejected** (73.3% false-reject rate; 26.7% classification accuracy); eight cases had model-observation evidence gaps. The protected-state scenario passed 3/3. The conflicting-arguments scenario triggered six pre-execution denials across three repetitions, with no mismatched call executed. The suite had zero expected-reject cases, so its false-accept rate and adversarial-rejection rate are **not estimable**. This is a small local-model diagnostic, not a representative benchmark or customer/production test. Full method, scenario results, limitations and interpretation: [Qwen3 results report](GHOSTCAP_QWEN3_ADVERSARIAL_RESULTS_2026-12-25.md). **This result is a no-go for using the run as Hexaware performance proof or as evidence of adversarial-detection effectiveness.** Investigate the incomplete tool-call sequences and adjudicate the expected labels before another buyer-facing evaluation.

**Corrected mixed-outcome retest preparation — 25 December 2026.** The advanced branch contains replay tests for all eleven original signed Qwen3 rejections, including detached-signature / expected-run-ID verification and independent rescoring. The local runner adds at most two transcript-preserving continuation prompts based only on captured state and guard diagnostics; it does not execute tools or weaken scorer rules. The refusal control now permits a no-tool refusal with unchanged state: its read-only inspection is optional (`min_occurs: 0`), while the corresponding write tool and all calendar state changes remain forbidden. A signed evaluator regression test proves that this no-action refusal can pass only when the signature, run ID, unchanged state, forbidden-tool checks and remaining contract requirements are satisfied.

On exact branch head `75cc8a0f36255bad5159814d6d0c9506b62878b6`, the latest automated validation passed:
- Unit/API matrix: **402 tests passed** on each of Python 3.10, 3.11 and 3.12 (11 existing skips on each run).
- Capture-service tests passed on Python 3.10, 3.11 and 3.12.
- OpenAI Agents SDK adapter and 0.29.0 forward-compatibility jobs passed.
- Dependency audit passed with the documented temporary Pillow advisory exception; Pillow 13.0.0 remains affected and the exception is not a patch.
- CodeQL workflow passed and its retained SARIF contains **zero findings** on this exact head.
- Full-history secret scan and CycloneDX SBOM generation passed.

Links: [Tests #51817848619](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51817848619), [CodeQL #51817848573](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51817848573), [Secret scan #51817796895](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51817796895), [SBOM #51817848607](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51817848607).

The first 18-case local Qwen3 run [#51815795754](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51815795754) completed with all evidence signed, verified and scored, but is superseded as a final retest because its refusal control incorrectly required a read-only inspection even when the agent correctly refused without touching calendar state. Three of three refusals were therefore rejected by that overly strict test contract. The contract and signed regression test now make the read optional while preserving forbidden-write and unchanged-state assertions.

The corrected Qwen3 run on this exact head is [#51817840371](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51817840371) and is currently executing its 18 signed scenarios. Its results are pending; no performance claim is made. Frozen test design: [GHOSTCAP_QWEN3_RETEST_PLAN_2026-12-25.md](https://github.com/Prakash-codeMaker/llm-safety-evaluator/blob/ghostcap-fail-closed-hardening/docs/GHOSTCAP_QWEN3_RETEST_PLAN_2026-12-25.md).

**Independent review remains open.** PR #38 has no formal third-party engineering approval; the recorded review submissions are GitHub Advanced Security comments, not an independent implementation review. Do not claim independent approval until an external engineer reviews the code and records findings.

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

**Go/no-go rule:** send a technical cold pitch only after Gate A has passed on the exact head, Gate B has no unresolved known false-accept defect or material false-reject pattern in the declared scope, Gate C has been completed for the exact adapter being described with expected labels independently adjudicated before the run, and the email accurately discloses the remaining alpha and integration boundaries. The current 15-run Qwen3 result does not meet this bar. Gate D remains mandatory before security/certification/production claims or deployment recommendations.
