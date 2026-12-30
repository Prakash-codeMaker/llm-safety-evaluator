# Alpha-Omega Q1 2027 — Initial Grant Form Draft (Not Submitted)

**Submission window:** January 1–31, 2027  
**Form:** https://docs.google.com/forms/d/e/1FAIpQLSe67DC5VP-a2lr_6dfYX4krX0tifg20VUG5SzZ49J7FsEuk3w/viewform  
**Status:** Draft only. No application has been submitted.

The current Alpha-Omega guidance accepts standalone open-source projects, but its mission is improving security of critical open-source software and selection weighs explicit security impact. GHOSTCAP should be candid that it is an early-stage alpha with no production adoption or downstream dependency yet.

## Form fields

**Email:** [Your email address]  
**First name:** [Confirm]  
**Last name:** [Confirm]  
**Country:** India  
**Contact email:** [Confirm; same as above if appropriate]  
**Organization or Project:** GHOSTCAP — https://github.com/Prakash-codeMaker/llm-safety-evaluator  
**Is your project open-source licensed?:** Yes — Apache-2.0 repository license.

## Describe the project's current state

GHOSTCAP is an alpha open-source project that evaluates consequential actions performed by AI agents against explicit task contracts. It checks whether required tool calls, arguments, observed results, state transitions, protected-state constraints, and side effects are supported by evidence. The evaluator is designed to fail closed: missing, incomplete, or unverifiable evidence cannot establish a strict pass.

The current draft adds a separate-process PostgreSQL observer for a bounded order/refund sandbox. The observer uses a dedicated read-only database role, checks trigger-maintained audit rows against authoritative before/after state, validates supported lookup/refund results, and signs a scoped receipt using a separate Ed25519 key. GitHub Actions passed the Python 3.10/3.11/3.12 suites, the PostgreSQL 16 observer integration, CodeQL, secret scan, SBOM generation, and Python code analysis at the current review target. The dependency audit still reports the existing Pillow 13.0.0 / CVE-2026-137940 finding.

The project remains alpha and the observer work is in an unmerged draft pull request. It has no production deployment, customer pilot, or established downstream adoption. The current observer is limited to a synthetic PostgreSQL orders schema and does not cover arbitrary external APIs or payment providers.

## Describe the desired outcomes that you expect the grant to lead to

1. Commission an independent review of GHOSTCAP's capture-ledger, external-observer, and verifier trust boundaries, with a public report and remediation evidence.
2. Harden the external observer and evidence lifecycle, including key custody/rotation, replay and concurrency behavior, completeness declarations, and fail-closed handling of missing evidence.
3. Extend the test suite with adversarial cases for forged, missing, replayed, stale, and scope-incomplete receipts.
4. Build one provider-specific sandbox integration that verifies action effects against an authoritative provider event or transaction record.
5. Publish reproducible evidence fixtures and a clear threat model so downstream users can understand exactly what a GHOSTCAP PASS does and does not establish.

Success will be measured by an independent review report, closure of all critical/high findings, green supported-platform CI, reproducible clean-environment tests, and a documented provider-sandbox workflow. No production-safety or certification claim is sought.

## Describe how you intend to achieve those outcomes

The work would be delivered in staged milestones:

- **Baseline and review scope:** freeze one immutable review commit, reproduce the PostgreSQL sandbox, document the threat model and evidence-scope limits, and agree a statement of work with an independent reviewer.
- **Independent assessment:** review the capture ledger, observer role/trigger boundary, Ed25519 receipt construction and verification, run/call correlation, replay resistance, concurrency, restart/failure handling, and scorer semantics.
- **Remediation:** address findings with regression tests; keep the observer and capture keys in distinct trust domains; document key lifecycle and operational controls; resolve existing dependency-audit findings without suppressing them.
- **Provider sandbox:** implement one provider-specific observer only after its authoritative sandbox audit/event API and test credentials are available; no live payment or customer data is required.
- **Public accountability:** release a public threat model, test/evidence corpus, reviewer report, remediation summary, and monthly progress updates.

**Potential external dependency:** a provider sandbox account and documented authoritative event/audit source would be needed for a provider-specific integration. This is not currently available and is not assumed to exist.

## Fit question to ask before a full proposal

GHOSTCAP is a standalone Apache-2.0 project addressing trustworthiness of evidence for AI-agent actions, but it is early-stage and does not yet have production adoption. Would Alpha-Omega consider this within its remit for a focused security-hardening grant, or does the programme require demonstrated ecosystem criticality/adoption before an application is competitive?

## Budget and legal applicant details

Do not invent. Confirm:
- who the legal grant recipient would be (individual or an eligible organization);
- address and tax/payment arrangements requested by the grant agreement;
- an independent auditor's scope and quotation;
- a realistic budget and maintenance commitment.

This draft is not ready to submit until those details are confirmed. The form is the only accepted submission channel; email is not a substitute.
