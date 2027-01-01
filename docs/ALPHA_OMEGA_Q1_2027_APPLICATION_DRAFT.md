# GHOSTCAP — Alpha-Omega Q1 2027 grant inquiry draft

**Status:** prepared for maintainer review; not submitted.  
**Submission window:** 1–31 January 2027.  
**Official form:** https://docs.google.com/forms/d/e/1FAIpQLSe67DC5VP-a2lr_6dfYX4krX0tifg20VUG5SzZ49J7FsEuk3w/viewform  
**Application guidance:** https://alpha-omega.dev/grants/how-to-apply/

Alpha-Omega's published criteria allow standalone projects, foundations and core ecosystem services, provided they use an OSI-approved open-source license. Selection is strongly informed by the security impact of the grant and collaborative alignment during co-design. This is a plausible but not assured fit: GHOSTCAP is still research-stage and has limited adoption, so the submission must not imply that it is already critical infrastructure.

## Required form fields

| Form field | Draft answer |
|---|---|
| Email | [Applicant email — maintainer to confirm] |
| First name | [Applicant first name — maintainer to confirm] |
| Last name | [Applicant last name — maintainer to confirm] |
| Country | India |
| Contact Email | [Preferred contact email — maintainer to confirm] |
| Organization or Project | GHOSTCAP — standalone Apache-2.0 open-source project. No separate legal entity is claimed. |
| Is your project open source licensed? | Yes — Apache License 2.0. Repository license: https://github.com/Prakash-codeMaker/llm-safety-evaluator/blob/main/LICENSE |

## Describe the project's current state

GHOSTCAP is an Apache-2.0 research-stage Python project exploring independent verification of consequential effects produced by tool-using AI agents. It evaluates captured agent runs against explicit task contracts and distinguishes an agent's narrative or tool response from evidence returned by a configured system of record. When evidence is missing, delayed, out of scope or contradictory, the intended result is UNKNOWN rather than an unsupported success claim.

The current alpha includes framework-neutral synchronous and asynchronous Python instrumentation, OpenInference/OTLP and MCP exchange import foundations, and two bounded independent evidence adapters: Stripe refund API/webhook evidence and AWS CloudTrail management-event evidence. The CloudTrail path includes signed observer receipts, S3 Object Lock COMPLIANCE claims, a shared DynamoDB checkpoint/rate-reservation backend, and explicit limits around source-event completeness and negative-effect assertions.

The project has credential-free CI and local integration tests across Python 3.10, 3.11 and 3.12. The current reviewed branch has passed 237 tests per Python version and Terraform formatting/initialization/validation. Recent adversarial work added cross-checks between mutable checkpoint state and immutable S3 claims, plus a non-production AWS acceptance harness that is ready for a staging operator to run.

The current limitations are material: GHOSTCAP is not yet a hosted multi-tenant service, has no broad adoption claim, has not completed live AWS managed-service acceptance, and has not undergone an independent third-party security audit. Local CI and simulated services are not represented as proof of production readiness. The intended audience is maintainers and developers integrating agents with systems of record, but the project is currently an alpha and not a production enforcement boundary.

## Describe the desired outcomes that you expect the grant to lead to

The grant would help establish a defensible security baseline before GHOSTCAP is adopted in more consequential agent workflows.

1. Commission an independent, scoped threat-model and code review of evidence integrity, cryptographic receipt validation, observer trust separation, replay/correlation protection, immutable claim anchoring, least-privilege cloud permissions, and crash/concurrency recovery.
2. Resolve or explicitly mitigate all critical and high-severity findings, with a regression test or reproducible verification artifact for each remediation.
3. Strengthen the secure development lifecycle with a maintained threat model, software bill of materials, dependency and CI supply-chain checks, fuzz/adversarial test coverage, and a documented vulnerability response process.
4. Publish an auditor-reviewed report that separates verified controls from residual risks and unsupported assurance claims.
5. Improve end-user protection by making false-positive evidence claims harder to produce and by preserving UNKNOWN whenever the configured source cannot establish the relevant effect.

Success would be measured by a documented threat model; a fixed review commit and reproducible test environment; a finding register with severity, owner and retest evidence; closure or explicit compensating controls for critical/high findings; regression tests integrated into CI; a published SBOM and response policy; and a public report that accurately states residual limitations. No security certification or universal side-effect coverage is requested or implied.

## Describe how you intend to achieve those outcomes

The work would be maintainer-led and co-designed with Alpha-Omega during the review phase. The initial activities would be:

- Freeze one review candidate and prepare a synthetic-data environment, architecture map, trust-boundary inventory, dependency inventory, CI artifacts and existing adversarial tests.
- Agree a bounded statement of work with a qualified independent application-security reviewer. Prioritize the CloudTrail and Stripe evidence paths, signature and key-lifecycle handling, local checkpoint integrity, AWS IAM/Terraform scopes, and recovery/fail-closed behavior.
- Provide the reviewer with the exact commit, reproducible test commands, system assumptions and known limitations. Do not provide production credentials, customer data or signing private keys.
- Triage findings with the reviewer, implement fixes, add failing-before/fixed-after regression tests, and run the full supported Python matrix plus applicable local service integrations.
- Complete the outstanding non-production AWS acceptance steps under a separate approved staging role. Preserve the live evidence independently; do not represent local tests as a substitute.
- Publish the sanitized audit report, remediation record, SBOM, threat model and updated security documentation. Keep sensitive vulnerability details private until a coordinated disclosure plan is agreed.

The maintainer can begin scope preparation immediately and can contribute implementation and remediation effort. External review capacity, final scope and any procurement must be agreed during co-design; this draft does not assume an auditor has been selected or quote a price. Any grant expenditure would follow Alpha-Omega's approved statement of work and grant conditions.

## Fit and honesty notes for the maintainer

- Do not describe GHOSTCAP as widely deployed, critical infrastructure, independently audited, certified, production-secure or tamper-proof.
- Do not claim that the 237-per-runtime test matrix proves live AWS behavior. The live acceptance harness is not yet executed.
- State plainly that GHOSTCAP is an emerging security tool for agent-system integrations and that its own security must be independently reviewed before its conclusions are relied on in critical workflows.
- The strongest application argument is the prospective public benefit: making it harder for agent systems to claim consequential outcomes without independent, scoped evidence, while giving maintainers transparent limitations and repeatable security tests.
- This grant intake is not itself an audit procurement commitment. The detailed scope, work plan and eligible expenditure must be agreed in the Month 2 co-design phase if invited.

## Maintainer details still required

Before this form can be filled, confirm the applicant's full legal/preferred name and the email address for both Email and Contact Email fields. The form should be inspected live before entry; TinyFish browser automation is currently blocked because its wallet balance is negative. No form data has been entered or submitted.
