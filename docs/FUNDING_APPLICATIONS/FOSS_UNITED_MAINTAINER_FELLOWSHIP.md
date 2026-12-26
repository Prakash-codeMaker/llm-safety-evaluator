# FOSS United Fellowship Grant — Application Draft

**Status:** Prepared for final applicant review. Not submitted.
**Programme:** FOSS United grant programme — preferred classification: individual maintainer fellowship. The published funding.json application route is prepared; the exact fellowship routing within the form should be confirmed with FOSS United if it is not exposed as a separate option.
**Applicant type:** Individual Indian student-maintainer. This is a part-time fellowship alongside undergraduate study, not a claim of full-time availability.
**Confirmed proposed request:** INR 150,000 for a six-month, part-time individual maintainer fellowship. The applicant has confirmed the requested amount; submission is still pending final review of the form declarations and grant terms.

## Applicant / entity

Prakash Chand Jain is a third-year B.Tech Information Technology student at Bharati Vidyapeeth (Deemed to be University), College of Engineering, Pune, India. He is the individual maintainer of GHOSTCAP, an Apache-2.0 open-source project. This application is made by the individual maintainer; it is not submitted on behalf of the university.

## Project

**GHOSTCAP — deterministic tool-use contract evaluator for AI agents**

GHOSTCAP is an open-source evaluator for instrumented tool-using agents. It evaluates a run against an explicit task contract, including required tool events, argument and resource scope, call-time preconditions, causal dependencies, model-visible observations, final-state assertions, protected state, unexpected calls and declared effects.

The current v0.6 line is alpha. It includes a deterministic Python scorer, installable CLI, synchronous and asynchronous Python tool-execution instrumentation, trace recording and documentation for connecting instrumentation at real model/tool boundaries. It is intended to help developers and maintainers understand whether an agent's observed action sequence and outcome satisfy an explicit contract. It is not a sandbox, authorization system, formal verification tool or security certification.

The implementation is no longer only a proposal: the core v0.6 implementation was merged into the public repository through [PR #35](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/35). The repository includes scripted calendar and synthetic order/refund workflow demonstrations, with scenarios covering missing model-visible observations, duplicate writes, forbidden tools, wrong-object actions and over-refunds. The package remains alpha and is installed from source rather than PyPI. These are deterministic software/integration demonstrations, not live-model benchmark results.

The project is India-maintained and Apache-2.0 licensed. The public repository and current CI provide evidence of an existing software project and engineering work. The project does not claim a substantial external user base, independent security audit, or completed production deployments.

## Why FOSS United

FOSS United's fellowship category is designed for individuals—including developers and students—who need time to contribute to FOSS projects and communities. This request is therefore framed as an individual maintainer fellowship, with GHOSTCAP as the public project and the six-month plan as the work programme. The published application route is the general funding.json grants form; the fellowship classification should be confirmed with the grants team if the form does not provide a dedicated fellowship selector.

The use case is concrete: maintainers and developers increasingly review or rely on agents that can call tools, alter records, create tickets, schedule events or process refunds. A final answer can look correct even when the agent used an out-of-scope argument, acted before seeing a required tool result, duplicated a side effect or changed protected state. GHOSTCAP provides a deterministic, local way to inspect those action and state invariants from runtime instrumentation. Its core scorer has no hosted-service or model-API dependency.

### Position among existing FOSS tools

- **AgentDojo** is a dynamic environment for evaluating prompt-injection attacks and defences across realistic agent tasks. GHOSTCAP does not claim to replace its attack suite; it focuses on contract-level assertions over tool-call traces, observation visibility and resulting state/effects.
- **Inspect AI** is a broad evaluation framework with reusable tasks, solvers, tools and scorers. GHOSTCAP is narrower: a scorer and runtime instrumentation model that can be used alongside a broader evaluation harness.
- **Harbor** provides benchmark task packaging and execution infrastructure. GHOSTCAP is not a sandbox or runner; it can provide deterministic contract checks within an environment whose isolation is enforced separately.

The contribution is therefore a focused evaluator and instrumentation layer, not another general-purpose agent harness. Compatibility with Inspect or Harbor is a goal for the maintenance period, not a claim that a production integration is already complete.

### Maintainer track record and current limitations

The strongest evidence is the applicant-authored work merged into the public repository: [PR #35](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/35) introduced the GHOSTCAP v0.6 scorer, instrumentation, evaluation harness and pilot kit; [PR #1](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/1), [PR #3](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/3) and [PR #4](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/4) added a separate privacy-evaluation pilot, blinded annotation workflow and local API hardening. The GHOSTCAP and privacy-pilot workstreams are distinct; the earlier privacy work is evidence of software/research maintenance, not evidence of GHOSTCAP model performance.

Earlier versions have also received written external technical criticism. Reviewers identified a historical scoring false positive, a wrong-object/precondition-scope counterexample, missing-versus-empty effect-evidence ambiguity, callback-completeness limits and an SDK serialization regression. The maintainer preserved the old result, recorded the findings, and added follow-up fixes and regression coverage in later PRs. This feedback is documented in an anonymized [external feedback and response ledger](https://github.com/Prakash-codeMaker/llm-safety-evaluator/blob/ghostcap-fail-closed-hardening/docs/GHOSTCAP_PRIOR_EXTERNAL_FEEDBACK_LOG.md). The ledger distinguishes historical findings and targeted review from a full independent review of the current PR #38 head; no approval or certification is claimed.

The applicant's public FOSS work is currently concentrated in this self-maintained repository; this application does not claim a long history as an upstream maintainer or a large contributor community.

There is not yet a substantial external user base, a confirmed design partner, a live multi-model study or an independent audit. The fellowship is intended to address the adoption and maintainability gap: make installation and integration repeatable, invite external review, act on user feedback and publish an honest technical report. The target audience is open-source maintainers and developers building tool-using agents, not end users of a hosted product.

## Six-month work plan and personal milestones

The grant would support a defined part-time maintainer work block alongside undergraduate study. The milestones below are personal commitments and measurable outputs; they do not assume that users, reviewers or partner organisations are already committed.

1. **Month 1 — Reproducible installation:** audit the v0.6 contract schema and CLI; test installation from a clean checkout; publish a concise quick-start, three complete example workflows and a release checklist. Prepare a tagged alpha release only after the documented CI gates pass.
2. **Month 2 — Contract/trace coverage:** publish a versioned fixture pack with at least 20 clearly documented positive and negative cases, covering argument/resource scope, preconditions, missing or unseen observations, causal ordering, protected state, unexpected calls and incomplete effect annotations. Record what each fixture does and does not prove.
3. **Month 3 — Runtime integration and public demo:** publish one end-to-end Python integration walkthrough showing where real tool calls, results and model-visible observations are recorded. Demonstrate the workflow through a public technical session or written walkthrough; do not describe the example as a framework-native connector unless one is actually implemented.
4. **Month 4 — External usability review:** invite at least five relevant open-source agent/tool maintainers or developers to review the installation and integration path; seek two independent trial reviews, record actual responses, and fix the highest-priority reproducible issues. These are outreach targets, not confirmed participants.
5. **Month 5 — Contributor readiness:** publish contributor onboarding, issue triage guidance, a compatibility/test matrix and reproducibility instructions. Make at least one low-risk contribution path available to first-time contributors and document incoming feedback honestly.
6. **Month 6 — Release and sustainability report:** publish a tagged alpha maintenance release if quality gates pass, an evidence/limitations report, a public roadmap and a second community update or demo. Summarise adoption signals without inventing user counts or attributing unverified outcomes.

Quarterly public progress updates will accompany the six-month milestones. FOSS United's periodic check-ins can use the same public milestone record.

## Deliverables

- A clean-checkout installation and quick-start guide, three end-to-end examples, and a tagged alpha maintenance release if quality gates pass.
- At least 20 versioned positive/negative contract and trace fixtures with documented expected outcomes and evidence boundaries.
- One end-to-end runtime instrumentation walkthrough and a contributor onboarding guide.
- A compatibility/test matrix and public reproducibility report that separates deterministic fixture evidence from live-model or external validation evidence.
- Two public progress updates/demos and a six-month sustainability roadmap.

## Funding request and use

**Confirmed proposed request: INR 150,000 as a one-time individual maintainer fellowship supporting six months of part-time open-source work on GHOSTCAP.**

Indicative budget:
- **INR 120,000 (80%) — maintainer time:** INR 20,000 per month for six months of part-time implementation, packaging, documentation, issue triage, releases and community support.
- **INR 15,000 (10%) — test and development infrastructure:** CI/test execution, storage and small development-service costs not covered by free tiers.
- **INR 15,000 (10%) — community and release work:** documentation production, demo materials and contributor onboarding.

This is the applicant-confirmed requested budget, not a prior award or confirmed income. The applicant is flexible on the disbursement cadence. If FOSS United evaluates it as a project grant in the INR 1–3 lakh band, its published heuristic suggests quarterly payments; a possible six-month schedule is two tranches of INR 75,000. If evaluated as a fellowship, the payment schedule should follow the fellowship award terms. All timing is subject to FOSS United's approval.

**Disbursement:** Flexible. If classified as a INR 1–3 lakh project grant, two quarterly tranches of INR 75,000 are proposed; if classified as a fellowship, the schedule will follow FOSS United's fellowship terms.

## Sustainability

The core evaluator will remain Apache-2.0 and usable locally without a paid backend. The project will keep its schema, examples, CI and documentation public; accept contributions through the repository; publish release and compatibility notes; and use community feedback to prioritize features. The long-term goal is a small, dependable maintenance project that can remain useful without continuing grant support: keep the CLI local and dependency-light; maintain a documented contract schema and compatibility policy; publish versioned releases and reproducible fixtures; make issues and contribution paths public; and seek additional maintainers only through demonstrated contributions. If sustained adoption does not materialise, the code, test corpus and limitations report will still remain usable as an openly licensed research artefact rather than requiring a paid hosted backend.

## Other funding applications and non-duplication

A separate OpenAI Cybersecurity Grant application and a separate Spiral grant application are under review. A Kaggle Benchmark Fund Sponsorship Track application is being prepared. Their scopes are distinct: OpenAI concerns a defensive remediation research pilot and API credits; Spiral concerns a Goose-first agent safety/reliability integration; Kaggle concerns benchmark task authoring, Harbor task validation, model runs and benchmark infrastructure. This FOSS United fellowship would support the core GHOSTCAP maintainer's general open-source time, CLI/packaging quality, core instrumentation/scorer maintenance, contributor documentation, issue triage and community engagement. Benchmark-specific task authoring, Kaggle-hosted model runs and any compute paid for by Kaggle will be kept outside this fellowship budget. Separate time and expense records will be maintained so no cost is claimed twice. No grant or sponsorship has been confirmed at the time of this draft.

## Programme fit and risks

FOSS United's thesis evaluates the maintainer, use case, user impact, alternatives, support needs, other funding and long-term sustainability. This application is candid that GHOSTCAP is an early-stage alpha with limited visible external adoption. The six-month plan therefore prioritizes making the existing code usable and creating a real feedback loop. Funding would not be used for unauthorized testing, exploit development, production deployment or claims of security certification.
