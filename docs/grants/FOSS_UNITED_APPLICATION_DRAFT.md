# GHOSTCAP — FOSS United Maintainer Fellowship / Grant Readiness Pack

**Status:** preparation draft only. This file is not a submitted application, funding.json manifest, offer, or representation that funding has been approved.  
**Prepared:** 2 January 2027  
**Repository:** https://github.com/Prakash-codeMaker/llm-safety-evaluator  
**Licence:** Apache-2.0

## 1A. Near-term FOSS Hack 2027 route (competition, not a grant)

FOSS Hack 2027 runs **1–28 February 2027**. Registrations open **15 January 2027**; each team member must register by **15 February**; final submission closes **28 February at 6:00 PM IST**. Solo participation is allowed, and the published eligibility is Indian nationals with a valid Indian bank account and PAN. The total prize pool is **₹5 lakh**, divided across tracks and problem statements; individual award amounts had not been published at the time of preparation.

GHOSTCAP can be submitted as an existing FOSS project, but only work completed in February is evaluated. The strongest bounded scope is a local, synthetic, reproducible agent-evidence challenge suite—not further speculative integrations. FOSS Hack is a competition with uncertain prize outcomes, not a project grant, fellowship or guaranteed stipend.

The partner-project/problem-statement intake is open until **15 January 2027**. There are two options:
- Full partner-project/organisation route: nominates a point of contact who is available during the 18–31 January preparation period, the February event and the 1–25 March review period.
- Problem-statements-only route: suitable if the maintainer cannot commit to the full point-of-contact responsibilities; list scoped tasks and links to issues for participants to pick up independently.

For this project, the problem-statements-only route is safer unless the maintainer explicitly confirms availability for the full partner obligations. Official form: https://fossunited.org/fosshack/2026/partner-project-poc/new

**Mandatory AI-policy caution:** FOSS United permits AI assistance but requires an `AI_USAGE.md` file and actual coding prompt logs in `/prompts`. It also prohibits using AI to write or auto-send issue descriptions, PR descriptions, review replies or messages to maintainers, mentors, organisers or participants. The issue and problem-statement material prepared with AI in this branch is an internal planning aid only; do not paste it verbatim into the FOSS Hack form or treat the AI-authored issue #148 as a final participant-facing statement. Rewrite any issue/form/message yourself, understand and verify all implementation work, and preserve actual prompts for any AI-assisted February code.

Official rules and policy:
- FOSS Hack 2027 announcement: https://forum.fossunited.org/t/foss-hack-2027-is-coming-in-february-2027/9757
- FOSS Hack 2027 rules: https://www.fossunited.org/fosshack/rules
- FOSS Hack AI usage policy: https://docs.fossunited.org/fosshack-ai-usage/

## 1. Recommended route — revised after checking the 2026 process

**Lowest-friction stipend route to target: Season of Commits, after joining an established FOSS project and earning maintainer support.**  
**Second choice: an individual maintainer fellowship, once a stronger public contribution record exists.**  
**Third choice: a project grant for GHOSTCAP, after a stable release and evidence of real downstream use.**

This is a strategic recommendation, not a claim that a 2027 call is open. FOSS United's official 2026 Season of Commits announcement says there was no formal application process: the Foundation worked with projects that requested support for an existing contributor or identified participants through programmes such as FOSSHack. Participants work with a project and mentor over multiple weeks and receive a small stipend. No 2027 Season of Commits intake or partner-project list was found as of 2 January 2027.

FOSS United's fellowship programme does support individuals, including developers and students, and its 2026 directory shows a range of awarded amounts. However, its published criteria place significant weight on a person's prior FOSS participation, the project's impact on actual users, and a credible sustainability path. GHOSTCAP is too early to be the easiest standalone funding case today.

A GHOSTCAP project grant is a later option. The project needs to demonstrate a reproducible release, actual users, useful feedback and meaningful participation in the wider FOSS ecosystem—not merely a large body of AI-assisted code. Do not request AI/API subscriptions.

## 2. Timing and process constraints

FOSS United's 28 December 2026 update says the 2026 grants budget was exhausted and most non-urgent grant requests would be deferred until **April 2027**. It also states that more than 300 applications had been received since April 2026, with fewer than 40 approved; the Foundation is cautious about AI projects, does not fund ideas or project proposals, values prior FOSS ecosystem participation and demonstrated impact on users, and says it will not reply to grant-enquiry emails. Do not send repeated email follow-ups.

The project-grant application uses a public `funding.json` manifest. Submitting it makes the funding request discoverable and creates an application; it is not just a private draft. The current public application page does not establish a separate 2027 Season of Commits application route or deadline. Do not submit a public funding manifest until GHOSTCAP passes the readiness gates in Section 8 and the intended grant category is confirmed.

Useful official references:
- Grants thesis and evaluation criteria: https://www.fossunited.org/grants/thesis
- Fellowships directory: https://www.fossunited.org/grants/fellowships
- Maintainers programme: https://www.fossunited.org/maintainers
- Maintainers thesis: https://www.fossunited.org/maintainers/thesis
- Season of Commits 2026 process note: https://forum.fossunited.org/t/season-of-commits-2026/7501
- December 2026 grant-budget and evaluation update: https://forum.fossunited.org/t/bi-weekly-grants-updates/7202
- Project grant manifest form: https://www.fossunited.org/grants/apply/new

## 3. Project summary

GHOSTCAP is an Apache-2.0 Python research-stage evaluation harness for tool-using AI agents. It evaluates captured agent execution against explicit task contracts and evidence from configured systems of record. It is designed to distinguish an agent's statement or tool trace from evidence that an external state change actually occurred. Missing, partial, delayed or untrusted evidence must remain **UNKNOWN**, rather than being promoted to verified success.

**Problem:** Agent traces and model-generated summaries can show that a tool was called; by themselves they do not establish that a downstream system committed the intended effect. Developers need reproducible ways to test whether evidence is complete, correctly correlated and sufficient for a particular claim.

**Target users:** developers and maintainers integrating tool-using agents with databases, payment workflows or cloud control planes; researchers evaluating evidence integrity and false-pass behaviour.

**Narrow initial value proposition:** a local, inspectable test harness for checking whether captured tool calls can be reconciled with bounded, independently sourced state evidence. It is not a universal side-effect monitor.

## 4. Current state — claims we can safely make

The following is grounded in the repository state inspected on 2 January 2027:

- The repository is public and Apache-2.0 licensed.
- The package metadata describes GHOSTCAP as alpha software and declares Python 3.10 or later.
- The changelog still labels its work as **Unreleased**. No GitHub Release was present when checked.
- The general-purpose observer work remains in open pull requests; PR #142 is still a draft and unmerged. The code should not be described as an integrated stable release.
- The PR records a focused adapter-contract test matrix that passed on Python 3.10, 3.11 and 3.12 at a specific implementation commit. A later documentation/workflow-only update and subsequent branch activity mean the exact proposed release head must be rerun before publishing a release claim.
- The code and design notes describe bounded reference paths for PostgreSQL, Stripe and AWS CloudTrail. Each has explicit limits. For example, the Stripe reference connector does not currently establish run finalization or negative-effect assertions; the CloudTrail work still requires real AWS managed-service staging and source-completeness evidence.
- No independent third-party security audit or production customer pilot is claimed. Automated CI and scanners are not independent security certification.

Do not claim production readiness, complete observation of arbitrary tools, universal absence-of-effect proofs, customer adoption, a third-party audit, or broad provider acceptance unless new evidence independently supports those statements.

## 4A. Updated technical and community evidence — 2 January 2027

- An independent contributor, GitHub user `latentatlas`, has opened [PR #145](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/145) addressing [issue #136](https://github.com/Prakash-codeMaker/llm-safety-evaluator/issues/136). The change separates tool-result capture status from business-result fields across OpenAI Agents, Pydantic AI and Google ADK adapters. The contributor reports a 10-environment local matrix with 602 passes and 4 skips, using synthetic tools and no provider keys. These are contributor-reported local results, not maintainer CI or an independent third-party audit. The PR remains open and unmerged; no PR-head GitHub Actions runs were visible at the time of this check.
- The latest push workflow on `main` (commit `19738a00c144c817cdb638339dd5cd09a152a23f`) showed Secret scan and CodeQL passing, but the unit-test matrix failed on Python 3.10, 3.11 and 3.12. The cause was an orphan CloudTrail digest test in `tests/`: it imported a validator module that is not present on `main` (the implementation and matching test suite are together on the feature branch for PR #142). The failure first reported a missing `cryptography` import; installing that dependency alone would not supply the missing validator module.
- [PR #146](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/146) was merged into `main` (merge commit `e657d1a392516ec1be32af3c5baca77af15266f0`). Its pull-request CI passed the Secret scan, CodeQL, dependency audit and Python 3.10/3.11/3.12 unit-test matrix. On the post-merge push, Secret scan, CodeQL, dependency audit and the Python 3.10/3.11/3.12 unit-test matrix all completed successfully. This repairs the default-branch test baseline, but it does not validate unmerged feature branches.
- A draft reviewer invitation was withdrawn before it could be used as a FOSS Hack task because the issue description had been AI-written. No public reviewer call is currently active; any replacement issue must be written by the maintainer in their own words in compliance with the FOSS Hack policy.
- Repository metadata at this check showed 0 stars and 2 forks. Stars are not the principal grant criterion, but this does not establish downstream adoption. No independent end-user pilot or stable tagged release is claimed.

## 5. Why this matters to the Indian FOSS ecosystem

GHOSTCAP is an Indian-origin, openly licensed developer tool aimed at a growing software-engineering problem: how to test claims made by AI agents that interact with real systems. The public value is not another general chatbot or model wrapper. It is a reusable, inspectable set of contracts, reference adapters, fixtures and tests that other developers can run, fork and improve.

The application must demonstrate that this niche is real rather than speculative. Before submission, obtain evidence from people outside the maintainer's own repository: a reproducible user run, a substantive issue or integration request, an independently reviewed test case, or an upstream contribution that shows the problem matters to an existing FOSS project.

## 6. Proposed four-month fellowship work plan

This is a proposed plan for discussion, not a promise already made to FOSS United.

### Month 1 — converge the code and establish a release candidate
- Select one narrow, supportable release scope; avoid adding more provider integrations.
- Resolve the current stacked-PR/release topology so users can install and test one coherent branch from a clean checkout.
- Re-run the complete relevant CI matrix on the exact release candidate and publish immutable run links.
- Publish a clear threat model, supported capability matrix and known-limitations page.

**Deliverable:** one reproducible release candidate with a clean-checkout quickstart and a versioned test report.

### Month 2 — make the core independently reproducible
- Keep the initial reference workflow synthetic and local-first.
- Freeze a versioned adversarial fixture set covering missing, duplicate, reordered, stale, partial and mismatched evidence.
- Verify the PASS / FAIL / UNKNOWN rules against those fixtures; do not alter historical labels to improve scores.
- Publish a one-command reproduction path and expected outputs.

**Deliverable:** reproducible test harness, frozen fixtures and a transparent results report.

### Month 3 — validate with external developers
- Recruit at least two independent developers or maintainers to reproduce the quickstart or review the bounded reference workflow.
- Record their setup, issues, limitations and proposed changes publicly, with consent.
- Fix high-impact usability or correctness issues and preserve before/after evidence.
- Do not describe this as a formal security audit.

**Deliverable:** independent reproduction notes and public issue/PR trail.

### Month 4 — publish and sustain
- Publish a tagged alpha/beta release only if all release gates pass.
- Provide SBOM, changelog, supported-version matrix, security policy, responsible-disclosure route and upgrade notes.
- Publish a maintainer report covering user feedback, unresolved risks, project costs and the next bounded roadmap.
- Make contributor tasks small, documented and reviewable.

**Deliverable:** public release, reproducibility report, adopter feedback summary and a sustainable maintenance roadmap.

## 7. Indicative fellowship budget (for review, not submitted)

**Planning figure: ₹1,00,000 over four months**, equivalent to ₹25,000 per month of dedicated maintainer time. This is a proposed stipend request, not a FOSS United rate or promise of approval. It should be changed to match the applicant's actual weekly availability and the programme's guidance.

- Maintainer time: ₹1,00,000 (four months; code consolidation, release engineering, issue triage, documentation, reproducibility and external contributor support).
- AI/API subscriptions: ₹0 requested.
- Additional infrastructure: ₹0 in this initial fellowship budget. Use existing free CI and local/synthetic fixtures; only request infrastructure support later if a measured need and eligible cost are documented.

No spend should be incurred in anticipation of an award. Any final request must include a realistic time commitment, milestone schedule and a transparent accounting of how funds would be used.

## 8. Readiness gates before any formal submission

All must be completed or explicitly explained:

1. **Single public release line:** consolidate or clearly separate stacked work; users must not need to assemble multiple draft PRs to reproduce the main claim.
2. **Tagged release:** publish a tagged release from the default branch, with package installation and a clean-checkout test.
3. **Fresh CI evidence:** rerun the full release matrix on the exact tag/commit; distinguish code tests from static scans and staging tests.
4. **Bounded claim:** document exactly what each adapter proves, what it cannot prove, and when it returns UNKNOWN.
5. **External use:** obtain at least two independent reproductions or one real downstream integration plus documented feedback. Do not manufacture users or testimonials.
6. **Contributor practice:** maintain useful issues, review genuine external contributions promptly, and document how others can help.
7. **Maintainer track record:** assemble links to substantive upstream/community contributions, code reviews, documentation work, releases or community participation. Do not count self-authored PRs in this repository as independent upstream contributions.
8. **Sustainability:** explain who will maintain the project after the fellowship, what ongoing costs exist, and why a FOSS grant is the appropriate support route.

If these gates are not met by April 2027, do not submit merely because the budget may reopen. Continue building evidence first.

## 9. Application narrative — draft

> I am an India-based undergraduate developer and the maintainer of GHOSTCAP, an Apache-2.0 open-source project exploring evidence-based verification for tool-using AI agents. The project addresses a narrow reliability gap: a tool trace or agent-generated summary can show that an action was requested, but it does not by itself prove that the intended external state change occurred.
>
> GHOSTCAP is research-stage software. Its current work explores explicit task contracts, evidence correlation and a fail-closed UNKNOWN outcome when evidence is incomplete. The repository contains bounded reference workflows and automated tests, but it is not a production security product, does not observe arbitrary side effects, and has not undergone an independent third-party security audit.
>
> I am seeking individual maintainer support to consolidate the code into a reproducible public release, validate a frozen adversarial test suite, improve documentation and onboarding, and work with independent developers to reproduce and challenge the results. The fellowship would support maintainer time rather than AI/API subscriptions. I will publish milestone evidence, limitations and a final report, and keep the project Apache-2.0.
>
> The proposed work is deliberately limited: one coherent release line, a bounded reference workflow, transparent evidence semantics and external reproducibility. I will not claim production readiness or general security assurance beyond the evidence obtained.

## 10. Items the applicant must supply before submission

- Confirm actual weekly hours available during the proposed four-month period.
- Add 3–5 links showing substantive FOSS contributions or community participation outside this repository, where available.
- Add independent adopter/reviewer names only after they consent to be named.
- Replace planning budget with actual, defensible costs and confirm whether fellowship or project-grant treatment is preferred.
- Confirm the programme's current 2027 intake route and timing after the April deferral update.
- Create the public `funding.json` only when ready to make the funding request discoverable; validate it against the current schema and submit through the official form.

**Decision:** prepare for an individual maintainer fellowship first. Keep the project-grant route as a secondary option after a stable release and external use have been demonstrated.
