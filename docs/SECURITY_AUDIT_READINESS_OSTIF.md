# GHOSTCAP — Security audit readiness plan (OSTIF feedback)

**Prepared:** 28 December 2026  
**Status:** internal maintainer work plan; not an external audit, certification or OSTIF endorsement.

## 1. OSTIF response and correct interpretation

OSTIF has politely declined to scope, fund or perform security work for GHOSTCAP at its current stage because its capacity is focused on widely adopted infrastructure, critical infrastructure dependencies, or widely contributed projects approaching security-relevant releases. OSTIF did not say GHOSTCAP has a confirmed vulnerability or is permanently ineligible.

OSTIF provided two useful next steps:
- Maintainer funding programme list: https://github.com/mechko/awesome-maintainer-funding
- OSTIF / Least Authority security best-practices guide: https://github.com/ostif-org/best-practices-guide

Revisit OSTIF when there is demonstrable adoption, external contributions, real deployment/dependency use, or an independently justified security-sensitive release.

## 2. Current GHOSTCAP evidence baseline

Repository: https://github.com/Prakash-codeMaker/llm-safety-evaluator  
License: Apache-2.0.  
Security policy: https://github.com/Prakash-codeMaker/llm-safety-evaluator/blob/main/SECURITY.md

Relevant engineering PRs (all open/draft when reviewed on 28 Dec):
- PR #75 — independent synthetic state runtime for calendar, email-like send, workspace file update and refund workflows. It adds a separate process/gateway, gateway-owned state deltas, bypass reconciliation and negative cases. Its documented limits include loopback-only operation, synthetic state, no authentication at that stage, in-memory journal and deterministic model stub.
- PR #78 — Ed25519-signed observer audit chain, bearer authentication, nonce binding, event-chain continuity and verification against an out-of-band public key. Its limits include shared bearer token, loopback HTTP without TLS, in-memory chain and dependence on secure private-key custody.
- PR #79 — optional SQLite WAL durability with synchronous FULL, atomic event/checkpoint persistence, startup chain/checkpoint verification, recovery and fail-closed journal errors. Its documentation explicitly says this is not WORM storage or an independent trust anchor; control of both database and signing key permits history replacement.

The most important frozen research disclosure remains unchanged: the synthetic 36-case capture-to-verdict experiment includes 8 known scorer false passes. Do not hide or overwrite them. Preserve the original manifest and report, version any scorer correction, and run a newly frozen holdout before claiming improved performance.

CI evidence on PR #79 head 991da02b947343b2c9f46d0606a3fb5c86dad2c2 includes successful Actions run #51934949794: SDK reference 5/5, capture regressions 11/11, state invariants 2/2, signed audit 10/10, durability 5/5, gateway auth/key permissions 7/7, workflow families 4/4, and pip-audit no known vulnerabilities. These are automated tests on the stated synthetic/local reference architecture, not external assurance.

## 3. OSTIF seven-step guide translated into GHOSTCAP actions

### A. Private security reporting and public disclosure
- Keep SECURITY.md prominent and ensure GitHub private vulnerability reporting is enabled.
- Define a real handler, private access permissions, response/acknowledgement targets, remediation process and coordinated disclosure expectations.
- Add a public /.well-known/security.txt to the project website with a monitored contact and policy URL, after verifying website ownership and routing.
- Do not promise a response SLA unless the maintainer can meet it.

### B. Vulnerability response and incident handling
- Create an internal-only incident register with report ID, severity, affected versions/commits, reproduction, impact, owner, mitigation, disclosure date and closure evidence.
- Document triage, reproduce, patch, regression test, verify, release, communicate and post-incident review steps.
- Establish a credential/key compromise procedure, including Ed25519 key rotation/revocation and independent trust-pin update.
- Never publish sensitive reports or exploit details in public issue threads.

### C. Secure development and CI
- Require review before merge for security-sensitive changes; protect release/default branches.
- Add focused negative tests, property/fuzz tests for parser and evidence-verifier boundaries, crash injection and concurrency tests for the journal, replay/order/nonce tests, and cross-platform permission tests.
- Keep CodeQL, secret scanning, dependency audit and SBOM generation enabled; pin and review actions/dependencies.
- Add reproducible build/package verification where practical.
- Review secrets, CI permissions, deployment tokens, local developer environments and release process. Avoid giving workflows write permissions unless required.

### D. Dependency and ecosystem currency
- Enable Dependabot or Renovate with a maintainer review policy.
- Subscribe to Python, cryptography, FastAPI/Uvicorn, SQLite, GitHub Actions and framework-adapter security advisories.
- Maintain an exception register with justification, exposure, mitigation, owner and expiry date. A clean pip-audit snapshot is not a guarantee of absence of vulnerabilities.

### E. Security knowledgebase and SBOM
- Publish architecture and trust-boundary documentation, safe deployment guidance, data handling/retention policy, cryptographic key lifecycle, supported versions, and third-party dependency inventory.
- Generate and retain CycloneDX SBOMs for release artifacts; compare SBOMs between releases.
- Maintain role/access inventory for GitHub, Vercel/Render, package registry, secrets and signing keys. No secret values belong in these records.

### F. Release and audit milestones
- Before any public multi-user or customer-data deployment: independent threat-model review, authn/authz review, TLS/ingress review, privacy/data-retention review, backup/restore drill and incident response exercise.
- Before a stable/security-sensitive release: freeze scope and commit, provide reproducible setup and test commands, enumerate known limitations, provide SBOM and CI artifacts, prepare a reviewer environment with synthetic data, and allocate time for remediation/retest.
- Do not market the local synthetic gateway as a production enforcement boundary or certified observer.

### G. Independent trust and evidence coverage
- Explicitly identify who controls the producer, observer, gateway, signing key, public-key pin, database, clock and archive.
- Test compromise scenarios: producer-only, gateway-only, database-only, signing-key-only and combined control.
- Export signed checkpoints to a separately controlled append-only archive; document what it does and does not defend against.
- State exactly which state/effect surfaces are covered. Unknown or unobservable effects must remain unknown, never be represented as an empty effect set.
- Commission external reviewers only with a bounded scope and source revision; record findings and remediations publicly after coordinated disclosure.

## 4. Initial focused review scope (future reviewer brief)

1. Trust-boundary and threat-model validation: observer independence, producer/gateway compromise and evidence completeness.
2. Ed25519 key lifecycle, canonicalization, signature verification, nonce/run identity, replay protection, checkpoint anchoring and rotation/revocation.
3. SQLite WAL journaling: atomicity, crash consistency, checkpoint restoration, concurrent writers, corruption, truncation and rollback.
4. Authentication/authorization, process isolation, local socket exposure, TLS termination, request limits and secret handling.
5. False-pass pathways: partial traces, missing result, unobserved model input, duplicate/replayed calls, unannotated effects and protected-state drift.
6. Dependency/supply-chain, CI permissions, release artifacts and reproducibility.

Review outcome requested: prioritized findings with severity/rationale, proof-of-concept or regression test, remediation recommendation and retest record. No assumption of a paid engagement or funding is made by this plan.

## 5. Funding exploration — verified shortlist, not awards

The OSTIF-recommended maintainer funding list currently identifies these as open at the time of review (28 Dec 2026); eligibility and current windows must be checked with each programme before applying:
- FLOSS/fund — ecosystem-agnostic, India-based; https://floss.fund/ and https://dir.floss.fund/submit
- FOSS United Fellowships — ecosystem-agnostic, India; https://fossunited.org/grants/fellowships and https://fossunited.org/grants/apply/new
- FUTO Grants — global, application by email; https://futo.org/grants/
- Open Source Sustainability Fund (HeroDevs) — global; https://www.herodevs.com/sustainability-fund
- Research Software Maintenance Fund (Software Sustainability Institute) — research software; https://www.software.ac.uk/programmes/research-software-maintenance-fund
- Sequoia Open Source Fellowship — global; https://www.sequoiacap.com/oss/
- Sovereign Tech Fellowship — global; https://sovereign.tech/programs/fellowship

The same list marks Clojurists Together and Gem Fellowship as active but ecosystem-specific; do not prioritize unless GHOSTCAP's language/ecosystem fits. It lists GitHub Secure Open Source Fund and Alpha-Omega under security-improvement programmes rather than generic maintenance funding; investigate only against their actual current calls. This curated third-party snapshot is not programme-owner confirmation of eligibility, open capacity, award amount or acceptance.

## 6. Current Alpha-Omega Q1 2027 grant window

The Alpha-Omega Q1 2027 intake is open **1–31 January 2027**. Its official guidance says standalone projects are eligible when they use an OSI-approved open-source license; the stated selection emphasis is the security impact of the funding and collaborative alignment during the February co-design phase. The application must be submitted through the [official grant inquiry form](https://docs.google.com/forms/d/e/1FAIpQLSe67DC5VP-a2lr_6dfYX4krX0tifg20VUG5SzZ49J7FsEuk3w/viewform), not by email. See the [application calendar and eligibility](https://alpha-omega.dev/grants/how-to-apply/).

GHOSTCAP's checked-in LICENSE is Apache-2.0, so it satisfies the license type stated in the published baseline eligibility. However, the 2026 recipients listed by Alpha-Omega are predominantly major open-source foundations, package infrastructure and ecosystem projects, with awards directed at broad security impact. GHOSTCAP is research-stage with limited adoption and is therefore a **stretch application**, not a high-confidence funding prospect. The application should state that clearly and focus on security hardening before wider integration, rather than claim current critical-infrastructure status.

A field-by-field, candid response draft is in [ALPHA_OMEGA_Q1_2027_APPLICATION_DRAFT.md](ALPHA_OMEGA_Q1_2027_APPLICATION_DRAFT.md). It requests support for a scoped independent threat model/code review, remediation, reproducible security tests, SBOM and vulnerability-response process. It does not assume that grant funding has been awarded or that Alpha-Omega will pay for an external audit. The form's applicant name and contact email still require maintainer confirmation; no response has been submitted.

## 6. Existing repository controls

The repository already includes a SECURITY.md, Dependabot configuration, and GitHub Actions automation for testing and security checks. These are positive foundations, not a substitute for confirming private-report intake, incident handling, least-privilege permissions, and response ownership. Avoid claiming that private vulnerability reporting is enabled until the repository Security settings have been checked directly.

## 7. Immediate next actions

1. Ensure SECURITY.md reflects a monitored reporting channel and a feasible response policy.
2. Confirm GitHub private vulnerability reporting and create a non-secret access/handler record.
3. Add security.txt and a short incident response policy.
4. Generate a current SBOM and attach it to a release or security documentation.
5. Add crash/concurrency/fuzz/replay test milestones and report the known 8 false passes prominently.
6. Prepare a public external-review brief once the PR stack is consolidated and a stable commit can be supplied.
7. Apply selectively to funding programmes based on fit; ask for maintenance/research funding first, and do not frame any listed programme as committed security-audit funding.

## 7. Explicit claims policy

Until a qualified independent review is completed, GHOSTCAP must not claim:
- externally audited, certified, production-secure or tamper-proof;
- cryptographically independent evidence when the same operator controls producer, gateway, key or archive;
- complete side-effect capture outside the explicitly instrumented state boundary;
- no vulnerabilities solely because CI, CodeQL or pip-audit passed;
- that OSTIF endorsed the project, accepted an audit request or agreed to fund it.
