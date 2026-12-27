# GHOSTCAP independent engineering review packet

**Target:** [PR #38](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/38)  
**Review type requested:** independent engineering/security review by an engineer who did not author the implementation  
**Project status:** alpha; PR open and unmerged  
**Prepared:** 25 December 2026; benchmark-methodology addendum added 26 December 2026

## What is being reviewed

GHOSTCAP is a deterministic workflow-contract evaluator for evidence captured from instrumented tool-using agents. The current PR adds a scoped OpenAI Agents SDK adapter for local Python `FunctionTool` calls, an optional capture/signing service, trace and bundle verification, and regression tests.

The review should determine whether the implementation's stated guarantees are supported by its code and evidence. Please do not treat passing CI, CodeQL, synthetic fixtures, or signatures as substitutes for a security review.

## Scope and priority

### P0 — trust boundaries and evidence integrity

1. **Producer-to-capture trust:** establish exactly which process controls event creation and delivery. Can a compromised or buggy producer omit, reorder, fabricate, replay, or misattribute events while still producing a sealed trace?
2. **Capture service authorization:** inspect control-plane, run-writer and evaluator-consumer credential separation; run-ID binding; token scope; lifecycle transitions; one-time consumption; replay resistance; and failure behavior.
3. **Signing and key custody:** assess private-key loading, process exposure, key rotation/revocation, key-ID handling, verifier trust-anchor pinning, and whether signatures prove only received-event integrity or something stronger.
4. **Trace completeness:** challenge callback ordering, cancellation, concurrency, missing callbacks, duplicate IDs, tool-result/model-input correlation and the distinction between SDK callback visibility and actual model-visible observations.
5. **External effects:** determine whether action receipts are independently tied to resource-side effects or merely producer assertions. Identify what evidence would be required to prove a real write occurred or did not occur.

### P1 — scorer and policy correctness

Inspect `ghostcap_v06/scorer.py`, `provenance.py`, `verification_bundle.py`, `action_receipt_assurance.py`, and relevant tests. Challenge:

- argument, result, identity and state predicates;
- ordering, dependencies, cardinality and duplicate writes;
- forbidden-tool precedence and allowed-extra semantics;
- missing/unknown evidence handling and not-assessable outcomes;
- canonicalization, duplicate JSON keys, non-finite values and serialization ambiguity;
- receipt/bundle digest validation and signature verification;
- whether malformed or incomplete evidence can ever become a pass.

### P2 — adapter and operations

Inspect `openai_agents.py`, `capture_service.py`, `pre_execution_guard.py`, the workflow files, dependency configuration and operations documentation. Verify the documented support boundary and identify deployment risks, including tenant isolation, rate limiting, retention/deletion, encrypted storage, incident response and operational key management.

## Suggested review order

1. `ghostcap_v06/scorer.py`, `provenance.py`, `verification_bundle.py`, `cli.py`
2. `ghostcap_v06/openai_agents.py`, `capture_service.py`, `pre_execution_guard.py`
3. `action_gateway.py`, `action_gateway_service.py`, `action_receipt_assurance.py`, `stripe_refunds.py`
4. `external_attestations.py`, `federation_service.py`, `transparency_log.py`
5. matching tests, CI workflows and operations docs

## Evidence currently available — not independent assurance

The PR description records the following maintainer-reported evidence:

- hosted test matrix: 412 unit/API tests on each of Python 3.10, 3.11 and 3.12, with 11 existing skips per version;
- capture-service matrix: 35 tests on each supported Python version;
- OpenAI Agents SDK adapter and SDK 0.29.0 forward-compatibility checks passed;
- CodeQL, full-history secret scan and SBOM workflows passed;
- one disclosed Pillow advisory exception, `CVE-2026-137940`, remains open and is subject to a CI review deadline;
- the 16-case balanced synthetic pack has 7 scored known-good and 7 scored adversarial fixtures, with one not-assessable case in each class; the observed 7/7 and 7/7 classifications are hand-authored offline controls, not field rates;
- the corrected 18-run local Qwen3 diagnostic had 12 strict contract passes and 6 rejections; it is not a representative benchmark and contains no deliberately non-compliant trace cases from which to estimate false-accept performance.

These figures should be independently reproduced against the exact current PR head before being relied upon. The earlier snapshot recorded head `583534ac5bb05ce5fb7ad92a2253bbe00ef0f7f8`, but PR #38 has since advanced. This SHA is historical, not the current review target. Retrieve the live PR head SHA from GitHub immediately before testing and record that exact commit in the report.

## Required reviewer output

Please submit a GitHub review on PR #38 using **Approve**, **Request changes**, or **Comment**, and include:

- findings ranked Critical / High / Medium / Low;
- exact file and line references, affected assumptions and realistic impact;
- a minimal reproducer or test where feasible;
- whether each issue is exploitable, a correctness defect, a documentation/claim mismatch, or a hardening recommendation;
- the reviewer's tested commit SHA and environment;
- explicit confirmation that the reviewer did not author the implementation.

If no findings are identified, state the limits of the review and what was not tested. An approval is not a certification or production-security guarantee.

## Non-goals and claim restrictions

This review request does not claim GHOSTCAP is production-ready, universally compatible, an authorization boundary, or superior to any existing platform. The adapter is currently scoped to local Python `FunctionTool` workflows. A capture-service signature authenticates the event stream received by the service; it does not independently prove producer-side completeness or the occurrence of an external effect.

No customer data, production credentials or production write permissions are required for this review. Please use a local/replay environment and disclose any additional access requested before using it.

## Prior external feedback

A privacy-preserving summary of earlier independent feedback and the maintainer's follow-up fixes is available in [GHOSTCAP prior external feedback and maintainer response](GHOSTCAP_PRIOR_EXTERNAL_FEEDBACK_LOG.md). It distinguishes earlier-version findings from a review of the current PR head; no approval of the current full implementation is claimed.

## Additional benchmark-methodology scope

For reviewers assessing task labels, positive/negative controls, missing evidence, the local Qwen3 diagnostic or the proposed benchmark expansion, use the companion [GHOSTCAP benchmark and evaluator-methodology review brief](GHOSTCAP_BENCHMARK_INDEPENDENT_REVIEW_BRIEF.md). It distinguishes the frozen 16-case offline fixture pack, the separate 18-run Qwen3 diagnostic and the future 24-task Kaggle proposal. These evidence sets must not be combined.

## Maintainer follow-up

The maintainer will triage every finding, preserve the original report, make fixes on a separate commit, add regression coverage, and rerun exact-head CI. No finding will be closed solely by changing documentation or weakening a test expectation.
