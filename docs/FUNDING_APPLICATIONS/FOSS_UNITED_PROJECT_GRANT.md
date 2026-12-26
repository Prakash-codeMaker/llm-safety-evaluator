# FOSS United Fellowship Grant — Application Draft

**Status:** Prepared for final applicant review. Not submitted.
**Programme:** FOSS United grant programme — preferred classification: individual maintainer fellowship. The published funding.json application route is prepared; the exact fellowship routing within the form should be confirmed with FOSS United if it is not exposed as a separate option.
**Applicant type:** Individual Indian FOSS maintainer.
**Confirmed proposed request:** INR 150,000 for a six-month, part-time individual maintainer fellowship. The applicant has confirmed the requested amount; submission is still pending final review of the form declarations and grant terms.

## Applicant / entity

Prakash Chand Jain is a third-year B.Tech Information Technology student at Bharati Vidyapeeth (Deemed to be University), College of Engineering, Pune, India. He is the individual maintainer of GHOSTCAP, an Apache-2.0 open-source project. This application is made by the individual maintainer; it is not submitted on behalf of the university.

## Project

**GHOSTCAP — deterministic tool-use contract evaluator for AI agents**

GHOSTCAP is an open-source evaluator for instrumented tool-using agents. It evaluates a run against an explicit task contract, including required tool events, argument and resource scope, call-time preconditions, causal dependencies, model-visible observations, final-state assertions, protected state, unexpected calls and declared effects.

The current v0.6 line is alpha. It includes a deterministic Python scorer, runtime instrumentation and documentation for integrating instrumentation at real model/tool boundaries. It is intended to help developers and maintainers understand whether an agent's observed action sequence and outcome satisfy an explicit contract. It is not a sandbox, authorization system, formal verification tool or security certification.

The project is India-maintained and Apache-2.0 licensed. The public repository and current CI provide evidence of an existing software project and engineering work. The project does not claim a substantial external user base, independent security audit, or completed production deployments.

## Why FOSS United

FOSS United currently lists a fellowship-grant category for individuals contributing to FOSS projects and communities, explicitly including developers and students who need dedicated time for open-source work. Because the largest part of this request supports an individual student maintainer's time, the preferred classification is an individual maintainer fellowship, with GHOSTCAP as the open-source project and the six-month plan as the work programme. The public application route is a funding.json form; this draft asks the programme team to route or classify it appropriately if the form does not expose a separate fellowship option.

GHOSTCAP is a developer tool in the Indian FOSS ecosystem. It aims to give open-source maintainers a reusable way to test tool-using agents against explicit execution and evidence requirements. The core scorer is deterministic and can be run locally without a hosted service or model API call. This keeps the essential evaluation path accessible and avoids locking contributors into a proprietary platform.

The project operates in a crowded agent-evaluation ecosystem. AgentDojo evaluates prompt-injection attacks and defenses in dynamic agent environments; Inspect AI provides a general-purpose evaluation framework; Harbor provides a format and execution infrastructure for agent benchmark tasks. GHOSTCAP's proposed contribution is a focused contract-level evaluator for actual tool-call sequences, model-visible observation provenance, scoped arguments, protected state and annotated effects. It should integrate with, complement or be compared against existing tools rather than duplicate their general-purpose functions.

The present weakness is limited external adoption and the absence of confirmed design partners. I am not claiming users, organizational partners or maintainers who have not agreed. The grant period will prioritize packaging, documentation, external feedback and community engagement, not just adding features.

## Six-month work plan and personal milestones

The grant would support part-time maintainer time to make the alpha more usable, document its evidence boundaries, and establish a modest contributor and user-feedback loop.

1. **Month 1 — Stabilize and package:** Review the v0.6 schema and scorer; improve installation and quick-start documentation; add reproducible examples; publish a tagged alpha maintenance release after CI verification.
2. **Month 2 — Improve task coverage:** Expand deterministic synthetic fixtures for permission/scope violations, missing observations, causal ordering, protected state and unannotated effects. Document expected outcomes and limits for every fixture.
3. **Month 3 — Usability and first community engagement:** Create an integration walkthrough for one supported agent runtime and host a public demo or technical discussion through an appropriate FOSS community channel. Publish an update and invite issue-based feedback.
4. **Month 4 — External feedback:** Recruit prospective users to test the install and integration guide; record feedback and fix high-priority usability defects. Any pilot participant will be named only after they agree.
5. **Month 5 — Reproducibility and contributor onboarding:** Publish a reproducible evaluation/task pack, contribution guide, release checklist and test matrix; triage community issues.
6. **Month 6 — Second community engagement and sustainability:** Publish a results/limitations report and next-six-month roadmap; hold a second public demo or community update; identify maintainers/contributors who wish to continue.

These are personal milestones and targets, not claims of confirmed collaborators or guaranteed adoption numbers. At least one community engagement per quarter is planned in line with FOSS United's grant expectations.

## Deliverables

- A maintained, documented GHOSTCAP v0.6 alpha release with reproducible installation and examples.
- A versioned set of deterministic contract and trace fixtures covering the core evaluation dimensions.
- Runtime integration guidance and a contributor guide.
- A test/reproducibility report documenting what passes, what is not assessable, and limitations.
- Two public community updates/demos and a public maintenance roadmap.

## Funding request and use

**Confirmed proposed request: INR 150,000 as a one-time individual maintainer fellowship supporting six months of part-time open-source work on GHOSTCAP.**

Indicative budget:
- **INR 120,000 (80%) — maintainer time:** part-time implementation, packaging, documentation, issue triage, releases and community support across six months.
- **INR 15,000 (10%) — test and development infrastructure:** CI/test execution, storage and small development-service costs not covered by free tiers.
- **INR 15,000 (10%) — community and release work:** documentation production, demo materials and contributor onboarding.

This is the applicant-confirmed requested budget, not a prior award or confirmed income. The applicant is flexible on the disbursement cadence. If FOSS United evaluates it as a project grant in the INR 1–3 lakh band, its published heuristic suggests quarterly payments; a possible six-month schedule is two tranches of INR 75,000. If evaluated as a fellowship, the payment schedule should follow the fellowship award terms. All timing is subject to FOSS United's approval.

**Disbursement:** Flexible. If classified as a INR 1–3 lakh project grant, two quarterly tranches of INR 75,000 are proposed; if classified as a fellowship, the schedule will follow FOSS United's fellowship terms.

## Sustainability

The core evaluator will remain Apache-2.0 and usable locally without a paid backend. The project will keep its schema, examples, CI and documentation public; accept contributions through the repository; publish release and compatibility notes; and use community feedback to prioritize features. The long-term goal is a small, dependable maintenance project supported through a mix of individual contributions, community participation, institutional or grant support and voluntary maintainer time—not a proprietary hosted service required to use the scorer.

## Other funding applications and non-duplication

A separate OpenAI Cybersecurity Grant application and a separate Spiral grant application are under review. A Kaggle Benchmark Fund Sponsorship Track application is being prepared. Their scopes are distinct: OpenAI concerns a defensive remediation research pilot and API credits; Spiral concerns a Goose-first agent safety/reliability integration; Kaggle concerns Harbor-compatible benchmark tasks and evaluation infrastructure. This FOSS United request would support general open-source maintainer time, packaging, documentation, contributor onboarding and community maintenance. No expenditure will be charged to more than one funder. No grant or sponsorship has been confirmed at the time of this draft.

## Programme fit and risks

FOSS United's thesis evaluates the maintainer, use case, user impact, alternatives, support needs, other funding and long-term sustainability. This application is candid that GHOSTCAP is an early-stage alpha with limited visible external adoption. The six-month plan therefore prioritizes making the existing code usable and creating a real feedback loop. Funding would not be used for unauthorized testing, exploit development, production deployment or claims of security certification.
