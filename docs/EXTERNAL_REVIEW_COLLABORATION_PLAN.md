# External Review and OWASP Collaboration Plan

**GHOSTCAP review target:** `9e10a2b274b2539a3ae82606440e416d3d39de5c`  
**Draft PR:** https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/137

## 1. Strongest technical peer: OWASP Agentic Evidence

OWASP Agentic Evidence is directly relevant because it focuses on agent execution reconstruction, evidence provenance/integrity, evidence gaps, and whether security conclusions are supported by collected records. Its current README says the project is in incubation: it has a v0.1 record/gap/bundle-manifest schema and a read-only `ae inspect` command, but does not yet have a recorder, scenario runner, gap rules, or claim evaluator.

That is a useful complement rather than a reason to claim equivalence:
- **OWASP Agentic Evidence:** general evidence taxonomy, record provenance, trust labelling, execution reconstruction, and investigation.
- **GHOSTCAP:** task contracts, deterministic action/outcome scoring, strict-success dimensions, and a bounded PostgreSQL source-of-truth observer that signs effect receipts.

Potential collaboration should be framed as an interoperability experiment, not a request to endorse GHOSTCAP.

## 2. Existing OWASP issues that matter

The following public issues already cover nearby questions; avoid creating duplicate work:

- [OWASP Agentic Evidence #33](https://github.com/OWASP/Agentic-Evidence/issues/33): recorder assigns channel/trust from the ingest point, not emitter-supplied values. This is central to trust-domain separation.
- [OWASP Agentic Evidence #121](https://github.com/OWASP/Agentic-Evidence/issues/121): research on signed pre-execution limits and enforcement receipts; its current discussion explicitly distinguishes what a receipt's issuer attests from independently established event ordering.
- [OWASP Agentic Evidence #109](https://github.com/OWASP/Agentic-Evidence/issues/109): `ae verify`, including the limits of unsigned bundles.
- [OWASP Agentic Evidence #125](https://github.com/OWASP/Agentic-Evidence/issues/125): evidence about a single model call.

The OWASP contribution guide asks contributors to find/open an issue and wait for a maintainer to confirm scope before investing in non-trivial work. Schema, trust-model, or storage changes require an ADR before code. GHOSTCAP should respect that process and should not open a speculative schema PR.

## 3. Narrow interoperability question to propose

Could a synthetic GHOSTCAP PostgreSQL observer receipt be used as a research example for the distinction between:
- an agent/tool component asserting a result;
- an instrumented recorder observing a tool boundary;
- an external observer checking the system of record and signing a scoped effect statement;
- a verifier checking the issuer's signature and the declared evidence scope?

The experiment should map GHOSTCAP's run/call IDs, tool/argument/result digests, effect paths, audit watermark/transaction IDs, before/after snapshot digests, observer identity/key ID, and coverage declaration to the OWASP record/trust model. Any field not represented by the current OWASP schema should be documented as a gap, not forced into an existing record kind.

**No schema mapping or integration is claimed yet.** A maintainer should confirm whether this is useful and identify the correct milestone before implementation.

## 4. Proposed external-review ask

The ask should be narrow and bounded:
1. Review the independent-observer trust boundary in the PostgreSQL sandbox.
2. Try to falsify one of the key claims (no HMAC fallback, no fabricated lookup result, no over-refund, tampered receipt remains non-pass).
3. Give a written assessment of what the signature proves versus what it does not prove.
4. Identify the next two tests needed for a real provider-specific observer.

This request is not asking OWASP to certify the product, adopt a new schema, or act as the sole auditor.

## 5. Other routes and fit

### Trail of Bits — Patch the Planet (best review route to check first)
Trail of Bits' official Patch the Planet page says selected open-source maintainers receive a week of dedicated security engineering, vulnerability triage, and patches. It explicitly frames the programme around software the world depends on. This is the strongest direct-review route discovered because it includes hands-on human security engineering rather than only automated scanning.

**Fit risk:** GHOSTCAP is Apache-2.0 and operates in agentic security, but it is an alpha project without production deployments, downstream dependents, or a critical-infrastructure user. Eligibility is therefore uncertain. The correct next step is a transparent eligibility inquiry, not an inflated application claiming criticality.

Apply: https://trailofbits.com/patch-the-planet/  
Contact: https://trailofbits.com/contact/ (the page lists contact@trailofbits.com)

### Trail of Bits — paid Software Assurance / AI/ML Security
Trail of Bits also offers paid Software Assurance, Application Security, Cryptography, and AI/ML Security reviews that explicitly include deployed agent loops. A formal quote request could scope a limited review of the PostgreSQL observer boundary, Ed25519 receipt verification, and fail-closed scorer semantics. The public pages do not list engagement prices, so do not invent a budget.

Services: https://trailofbits.com/services/  
AI/ML security: https://trailofbits.com/services/ai-ml-security/  
Contact: https://trailofbits.com/contact/

### Enclave Open Source Security Program — supplemental automated review
The program currently offers contributed credits for AI code audits and pull-request security review, targeting actively maintained, openly licensed projects that other people build on. It is a potentially useful additional review layer, but it is an AI-based audit/PR-review service, not a substitute for a human independent security assessment. GHOSTCAP's limited adoption may reduce fit.

Apply page: https://enclave.ai/open-source

### Alpha-Omega Q1 2027 — low fit; do not submit as an audit request
The submission window is January 1–31, 2027, but Alpha-Omega's official proposal guidance prioritizes shovel-ready security improvements with measurable downstream ecosystem impact. It explicitly says the programme is not designed to certify or validate an audit and is skeptical of new AI-generated projects without human community engagement or traction. GHOSTCAP has no production adoption or downstream dependency yet, and its immediate need is an independent review. Recommendation: do not submit this cycle unless a real downstream integration and human maintainer group emerge before the window closes.

Official guidance: https://alpha-omega.dev/grants/how-to-apply/ and https://alpha-omega.dev/blog/what-makes-a-good-alpha-omega-grant-proposal/

### OSTIF — defer until usage/adoption is stronger
OSTIF says third-party-funded audits require evidence of use/adoption, either widespread or by critical infrastructure, and estimates initial audits can range from roughly $30k to $200k. With no customer pilot or downstream adoption evidenced yet, a full OSTIF audit request is premature. Use its scope preparation guidance later.

Preparation page: https://ostif.org/get-an-audit/

### NLnet Restack / CodeSupply — do not force a fit
- Restack's current call explicitly excludes GenAI projects unless they already have more than one million active human users, so it is not a realistic fit for GHOSTCAP now.
- CodeSupply's current call supports software supply-chain metadata, provenance, vulnerabilities, and quality metrics. GHOSTCAP's core deliverable is agent-action contract/effect evidence, not package metadata; applying would require a genuinely aligned work package, not relabelling the project.

Current pages:
- https://nlnet.nl/restack/
- https://nlnet.nl/codesupply/

## 6. What would strengthen future eligibility

Before pursuing a larger audit grant:
- one externally operated observer instance under a separate service/host identity;
- one provider-specific sandbox observer with authoritative provider event or transaction IDs;
- one customer/design-partner integration using synthetic or approved test data;
- three independent clean-environment reproductions;
- public, immutable review reports and remediation records;
- documented downstream use or adoption, without overstating it.
