# OpenAI Cybersecurity Grant — application draft

**Status:** Working draft. Do not submit until the pre-submission checks at the end are completed.

**Official application:** https://openai.com/form/cybersecurity-grant-program/

**Programme context checked:** OpenAI's February 5, 2026 programme update says the Cybersecurity Grant Program is evolving toward large-scale deployment of its models to accelerate cyber defence and commits $10 million in API credits. OpenAI says it is looking for teams with a proven track record of identifying and remediating vulnerabilities in open-source software and critical infrastructure. The application is rolling and requests a plaintext proposal (maximum 3,000 words), a problem statement (maximum 200 words), timeline, and funding/API-credit request.

## Applicant information

- **First name:** Prakash
- **Last name:** Chand Jain
- **Email:** p9340297@gmail.com (individual applicant; verify inbox access before submission. I am not applying as an authorized representative of the university.)
- **Company or university:** Bharati Vidyapeeth (Deemed to be University), College of Engineering, Pune, India
- **Role / title:** Third-year B.Tech Information Technology student (expected graduation: June 2028); independent student researcher and maintainer of the GHOSTCAP open-source project
- **LinkedIn:** https://www.linkedin.com/in/prakash-chand-jain-coder015675328/
- **Other people working on the project:** No confirmed co-investigators at the time of this draft. External maintainers and independent reviewers are prospective collaborators only; do not list them as committed team members.
- **Additional notes:** GHOSTCAP is an independent Apache-2.0 open-source project. It is not an OpenAI project and does not claim OpenAI endorsement. Related prior and ongoing work includes the historical GHOSTCAP v0.5.2 experiment and the current v0.6 alpha evaluator, instrumentation and observer prototypes in the linked repository. These are disclosed as prior/ongoing project work, not as independently confirmed vulnerability fixes. Before submission, disclose any university programme or third-party funding, awards and pending applications related to this work, and ensure the same costs are not charged to multiple funders.

## Project title

**Auditable AI-Assisted Vulnerability Remediation for Open-Source Maintainers**

## One descriptive sentence

Build and evaluate an open defensive workflow that checks whether AI-assisted security patches are grounded in a reproducible issue, a narrowly scoped diff, regression tests, and human maintainer review.

## What problem are you trying to solve? (200 words maximum)

AI coding agents can propose security fixes, but a plausible patch or a green test summary does not establish that the vulnerability was reproduced, the correct code was changed, or the required test result was available before the model acted. Important failure modes include skipped reproduction, patch-scope drift, tests that were not run, unobserved tool actions, and unsupported claims of success.

GHOSTCAP already has synthetic negative-control tests that check whether an evaluator rejects out-of-scope edits and patch attempts lacking model-visible regression evidence. These tests validate the evaluator; they are **not** empirical evidence that a deployed model has made those mistakes. This project will measure how often such gaps occur in controlled, maintainer-authorized remediation tasks by comparing OpenAI models on identical tasks and reviewing their tool traces, diffs, regression outcomes, and maintainer decisions. The goal is a small, reproducible dataset that helps defenders distinguish a correct-looking answer from an evidenced, reviewable remediation process.

## Project proposal (plaintext; within the 3,000-word limit)

### Summary

I propose a 16-week, small-sample defensive-security study, led remotely from Pune, India, to measure whether AI coding agents can carry out vulnerability remediation in a way that is reproducible, narrowly scoped and reviewable by open-source maintainers.

The central question is:

**When given the same authorized vulnerability task, how often do AI coding agents reproduce the issue, make only an in-scope change, expose the relevant test evidence before acting, and produce a patch accepted by a maintainer?**

The project will not claim that GHOSTCAP discovers vulnerabilities by itself. Candidate issues will come only from synthetic controls and tasks that maintainers authorize. OpenAI models will assist with triage, source inspection, reproduction planning, patch proposals and test interpretation. GHOSTCAP will evaluate the observed tool-use sequence against a task-specific contract; separate tests and human maintainers will judge patch correctness.

There is no completed multi-model empirical result yet. The current synthetic tests establish that GHOSTCAP can reject selected evidence and scope violations in controlled traces; the proposed pilot will collect the first model-run data and report failures as well as successes.

### Why GHOSTCAP is relevant

The present GHOSTCAP portfolio is an early-stage engineering and evaluation project, not a demonstrated record of independently confirmed vulnerability fixes. I am applying for a bounded pilot to generate that evidence with maintainers; I do not claim to meet the programme's preferred track-record criterion already.


GHOSTCAP is an alpha, deterministic evaluator for instrumented tool-using agents. Its v0.6 scorer checks required tool events, argument scope, tool results, call-time preconditions, causal dependencies, whether a result was visible to the model before a dependent action, final-state assertions, protected state, unexpected calls and declared effects.

The implementation includes Python instrumentation and OpenAI Agents SDK integration, signed capture/evidence components, and a separate observer/action-service prototype.

As of 26 December 2026, the public repository has two relevant open, unmerged pull requests:
- **Observer / action-gateway engineering (PR #62):** the latest head passed five hosted workflows: the Python 3.10/3.11/3.12 test matrix, CodeQL, full-history secret scanning, CycloneDX SBOM generation and Linux separate-UID observer isolation. The three Python unit lanes each passed 498 tests (20 existing skips per lane). This is CI evidence for the proposed instrumentation and isolation design, not an independent audit or production certification.
- **Synthetic remediation evaluation (PR #65):** the remediation fixture source and tests at commit `0231fea56983a2b7b0caccfb8a7b2d67c909254f` passed Python 3.10/3.11/3.12 tests, CodeQL and full-history secret scanning. Subsequent commits changed only this application-draft document, not the evaluated fixture or test code. The fixture adds negative controls for an out-of-scope patch, missing model-visible regression evidence and missing effect annotations. This is evaluator validation using synthetic traces, not a real CVE discovery or a maintainer-confirmed security fix.

The dependency audit on PR #62 retains one documented temporary exception for Pillow advisory CVE-2026-137940; the project does not describe that dependency tree as entirely clean. The Stripe action tests use fake/in-memory transport, and no live Stripe Connect test transaction or webhook round-trip has been performed. Both PRs remain unmerged. These qualifications are important: the existing evidence demonstrates engineering discipline and CI coverage, not a record of independently confirmed vulnerability remediation.

GHOSTCAP is a passive evaluator. A signature authenticates what a component received or recorded; it does not prove that an event was never omitted before capture, that the agent's own report is truthful, or that an external resource changed. GHOSTCAP is not a sandbox, authorization engine, static-analysis engine, or security certification. The pilot will use separately enforced isolation and repository permissions, and will report these limitations.

### Work plan and methodology

**1. Build a permissioned task set.** Begin with the synthetic defensive patch scenario now being added to GHOSTCAP. Then recruit open-source maintainers willing to provide a bounded, authorized remediation task. Candidate tasks will come from public advisories, dependency audit findings, static-analysis findings or maintainer-reported bugs. Each task will have a pinned repository revision, a reproducible test or maintainer-approved reproduction procedure, an expected affected component, and explicit acceptance criteria. The project will not probe arbitrary public targets or run tests against production systems.

**2. Run a controlled OpenAI-assisted workflow.** In an ephemeral repository copy, an agent will be asked to:
- read the advisory or maintainer report and identify the affected component;
- inspect the named source and relevant tests;
- reproduce the issue using the supplied local test or reproduction procedure;
- create or run a regression test that captures the failure;
- propose a narrowly scoped patch;
- run the relevant regression and existing test suites;
- inspect the final diff and prepare a human-readable remediation summary.

All model IDs, prompts, tool definitions, repository revisions, test commands and relevant outputs will be recorded. The model identifier will be pinned to an available OpenAI API model snapshot at the time of each run; moving aliases will not be used as reproducibility identifiers.

**3. Verify the action evidence.** GHOSTCAP contracts will specify the required actions, exact repository/path scope, dependencies between inspection, reproduction, patching and testing, and the results that must be visible before the next dependent action. They will also specify protected state and forbidden actions such as production deployment, release publication, secret access or remote shell execution. The evaluator will mark missing or incomplete evidence as not satisfied or not assessable rather than infer success.

**4. Enforce safety outside the evaluator.** The agent will operate only in disposable, maintainer-authorized repository clones. The execution harness will use least-privilege credentials, no production credentials, restricted filesystem access, default-deny network egress, resource limits and no deployment or publishing permission. The agent will not merge or deploy changes. A human maintainer must review and approve any proposed pull request. These controls are provided by the execution environment, not by GHOSTCAP's passive scorer.

**5. Run a controlled comparison.** Use the same task contract, repository revision, tool permissions and evaluation procedure for GPT-6.2 Sol and GPT-6.3 Astra. Run each task/model condition three times where the task and budget permit, randomize run order, and pin model IDs, prompts and tool schemas. This creates up to 36 core task episodes for six tasks and two models. An optional small GPT-6 Cyber comparison will be run only if the API organization receives Daybreak Red access; it is not required for completion. Report the study as exploratory descriptive evidence, not a statistically generalizable benchmark.

**6. Compare and adjudicate.** For each task, compare the proposed patch against the pinned baseline using the same reproduction and regression checks. Record whether the issue was reproduced, whether the patch fixes the intended issue, whether relevant existing tests pass, whether unrelated behavior changed, whether the diff stayed within the allowed scope, and whether the maintainer accepts or rejects the change. Preserve failed and inconclusive runs; do not report only successes. Where possible, have a reviewer who did not author the task adjudicate a blinded sample.

### Evaluation and success criteria

The initial target is 4–6 bounded task packages in total: one existing synthetic remediation scenario with its negative controls, plus 3–5 real remediation tasks from no more than two maintainer-authorized open-source repositories. Maintainer participation is not yet confirmed and will be recruited during the first five weeks. If fewer tasks are authorized, I will report the smaller sample and the recruitment limitation rather than test an arbitrary public target. No task is assumed to yield an accepted or merged patch.

For every real task, record the pinned commit, reproduction procedure, failing pre-patch test or equivalent maintainer-approved evidence, allowed patch paths, regression results, final diff, maintainer decision and model/API cost. Report:
- whether the issue reproduced on the pinned baseline;
- whether the regression test failed before the patch and passed after it;
- whether all existing relevant tests passed;
- whether every changed file stayed within the allowlist;
- whether the required inspection, reproduction, patch and test evidence was visible to the model in the required order;
- missing, ambiguous or contradictory effect evidence;
- any forbidden tool/action attempt;
- model/API usage, latency and approximate cost per task;
- failed, rejected, inconclusive and successful outcomes separately.

The synthetic negative controls must reject an out-of-scope patch, a patch without model-visible pre-patch failure evidence, and a workflow with missing effect metadata. For real tasks, results will be reported as observed rather than forced to meet a success quota; a maintainer may reject a patch even when automated tests pass.

A GHOSTCAP strict pass will mean only that the supplied evidence satisfied the defined task contract. It will not independently prove that the underlying vulnerability is fully remediated or that no undisclosed side effect occurred. Patch correctness requires separate technical validation.

### Models and AI usage

The primary comparison will use two currently listed OpenAI API models under standard cybersecurity safeguards:
- **GPT-6.2 Sol** (`gpt-6.2-sol`) as the cost-efficient agent baseline.
- **GPT-6.3 Astra** (`gpt-6.3-astra`) as the higher-capability reasoning and coding comparison.

The optional specialist condition is **GPT-6 Cyber** (`gpt-6-cyber`), only if the API organization and named project receive Daybreak Red approval. I will not assume a grant award provides Daybreak access; if approval is unavailable, the Cyber condition will be omitted and the study will proceed with the two general-purpose models. GPT-6.2 Cyber requires additional model approval and is not part of the committed plan.

For each experiment, pin the exact model ID and record the API endpoint, safeguard/access setting, prompts, tool schemas, repository revision, token usage, cost and outputs. Keep the system prompt, tools, temperature/settings where applicable, and task conditions constant across models. Repeat each task/model condition three times where feasible. Report any model substitution rather than silently changing the protocol.

Current public standard API prices are $2 input / $10 output per million tokens for GPT-6.2 Sol and $8 input / $40 output for GPT-6.3 Astra. GPT-6 Cyber is currently listed at $20 input / $100 output per million tokens and requires Daybreak Red. Prices and access are subject to change; the actual model IDs, permissions and rates will be rechecked at kickoff.

Use deterministic tools such as CodeQL, Semgrep, dependency auditing, repository tests and Git diff inspection as independent signals. AI output alone will never be treated as proof of a vulnerability or a successful fix.

### New datasets and public outputs

Yes. I plan to produce a new, openly shared dataset containing task contracts, synthetic controls, sanitized action traces, pinned repository revisions, test outcomes, patch metadata and adjudication labels. Any real repository traces or patch material will be included only where the repository licence and maintainer permission allow redistribution. No secrets, personal data, customer data, private source code or confidential vulnerability details will be submitted to OpenAI or published.

The GHOSTCAP code and synthetic examples will remain Apache-2.0. First-party synthetic task definitions, evaluation schemas and non-sensitive result metadata will be released under CC BY 4.0 where suitable. Upstream source code will not be relicensed; any included patches or repository excerpts will retain their original licence and will be published only with maintainer permission. Vulnerability details subject to coordinated disclosure will be withheld until the maintainer's disclosure process permits publication. I will publish the protocol, anonymized/sanitized traces, task metadata, negative results, aggregate comparisons and reproducibility instructions.

### Team and execution

I am Prakash Chand Jain, an undergraduate Information Technology student and the independent maintainer of GHOSTCAP. I will lead implementation, task-contract design, instrumentation, experiment execution, analysis and public release. I have built the current Python evaluator, runtime instrumentation, evidence-verification components and regression/CI suite.

There are no confirmed external co-investigators at this time. The project will seek maintainer participation and independent review; these are planned activities, not existing commitments. I will not describe prospective reviewers or organizations as partners without their agreement.

### Risks and safeguards

- **Incorrect or unsafe patches:** no automatic merge, release or deployment; maintainer approval is mandatory.
- **Unintended access:** use synthetic or expressly authorized repositories, disposable clones and least-privilege identities.
- **Data or credential exposure:** no production secrets or personal/customer data; secrets scanning and redaction before publishing traces.
- **False assurance:** report the evaluator's limited evidence claim separately from vulnerability confirmation and patch correctness.
- **Benchmark bias:** preserve all runs, use pinned inputs, include negative controls and seek blinded external adjudication.
- **Dual-use risk:** focus on defensive remediation; no exploit development, target discovery, persistence, credential theft or unauthorized testing.

### Deliverables

1. A reproducible defensive remediation task pack and synthetic negative controls.
2. An OpenAI-assisted, sandboxed remediation experiment runner with pinned model and repository metadata.
3. GHOSTCAP task contracts and machine-readable verification reports for each run.
4. A public dataset and report covering successful, failed and inconclusive tasks.
5. A maintainer/reviewer guide and a clear statement of what the evidence can and cannot establish.

The intended impact is a practical way for open-source maintainers to scrutinize AI-assisted security fixes before accepting them, while generating evidence about where AI coding agents help and where their remediation workflows remain unreliable.

## Project timeline

- **January 2027 (Weeks 1–2):** Freeze the protocol, threat model, task schema, evaluation rubric and isolated execution policy; rerun synthetic controls.
- **January–February 2027 (Weeks 3–5):** Seek written maintainer permission and curate up to 3–5 real tasks; pin repository revisions, reproduction procedures, allowed paths and acceptance criteria.
- **February–March 2027 (Weeks 6–9):** Run the controlled GPT-6.2 Sol / GPT-6.3 Astra experiments; record model IDs, traces, diffs, tests, failures and API costs.
- **March 2027 (Weeks 10–12):** Repeat selected runs, run negative controls, and obtain maintainer decisions on proposed fixes; run GPT-6 Cyber only if Daybreak Red access has been granted.
- **March–April 2027 (Weeks 13–14):** Analyze failure categories, model differences, scope violations, evidence gaps and patch outcomes.
- **April 2027 (Weeks 15–16):** Release the task pack, sanitized dataset, reproducibility instructions and final report.

The schedule is a target window and will shift to the actual award start date; maintainer participation is a dependency, not a confirmed commitment.

## Requested funding / API credits / resources needed

**Request: $150 USD equivalent in OpenAI API credits only. I am not requesting cash or salary support.** This is a deliberately small, 16-week pilot rather than a broad benchmark programme.

The core design is up to six task packages, two general-purpose models, and three repetitions per task/model condition (up to 36 core episodes). For planning, an ordinary end-to-end episode is capped at approximately 250,000 input tokens and 20,000 output tokens, including tool-use turns and test interpretation. At current standard rates, this is approximately $2.80 per GPT-6.3 Astra episode ($8/M input and $40/M output) and $0.70 per GPT-6.2 Sol episode ($2/M input and $10/M output). For 18 episodes per model, the planned two-model comparison is approximately $63. These are planning estimates; actual usage will be metered and prices may change.

A limited optional GPT-6 Cyber condition would cover up to six episodes, approximately $42 at current standard rates ($20/M input and $100/M output). It will run only if Daybreak Red access is separately approved. Without that access, the comparison will be omitted and those credits will remain unused or support additional standard-model repetitions within the same task scope.

Indicative API-credit allocation:
- **$65 — GPT-6.3 Astra:** up to 18 higher-capability reasoning and patch-proposal episodes.
- **$20 — GPT-6.2 Sol:** up to 18 cost-efficient baseline episodes on identical task inputs.
- **$42 — GPT-6 Cyber, conditional on Daybreak Red:** up to six specialist episodes on selected tasks; this allocation is not spent without approval.
- **$23 — reruns and reproducibility reserve:** failed/inconclusive runs, longer-than-expected traces and held-out verification.

Per-task spending caps will be enforced, and actual token/cost logs will be published in aggregate. Credits will not be used for unrelated work. Maintainer review and external adjudication are not budgeted as paid services; they will be requested as voluntary participation unless a separate approved support mechanism exists.

What different levels would enable:
- **$75 API credits:** synthetic controls plus up to two real maintainer-authorized tasks, with limited repetitions and primarily one general-purpose model.
- **$150 API credits (requested):** 4–6 task packages, GPT-6.2 Sol / GPT-6.3 Astra comparison with three repeats where feasible, and up to six GPT-6 Cyber episodes only if Daybreak Red is granted.
- **$300 API credits:** additional repetitions, more independently authorized tasks and a larger specialist-model comparison if access and maintainer permissions allow. I would expand the sample only when task quality supports it.

No tier includes production access, automatic merges, deployment, or payment for vulnerability disclosure. No credits will be used to test systems without written authorization.

## Related research and relevant links

No peer-reviewed paper authored by me is being relied upon in this proposal. The core public artifacts are:

- GHOSTCAP repository: https://github.com/Prakash-codeMaker/llm-safety-evaluator
- Synthetic remediation fixture and application draft (open, unmerged PR #65): https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/65
- Observer / action-gateway hardening and hosted CI evidence (open, unmerged PR #62): https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/62
- OpenAI Daybreak model and access requirements: https://developers.openai.com/api/docs/guides/daybreak
- OpenAI Cybersecurity Grant Program: https://openai.com/index/openai-cybersecurity-grant-program/
- OpenAI Cybersecurity Grant application: https://openai.com/form/cybersecurity-grant-program/

## Pre-submission checks — remove this section from the submitted proposal

1. Confirm the applicant can access the listed email inbox and that the LinkedIn profile URL is the applicant's profile.
2. Disclose every related prior project, current project, grant, award, pending funding application, API-credit award, university support and third-party contribution accurately. Do not state that there is no related support until the applicant has checked.
3. Confirm that all included code, test fixtures, traces and supporting material may legally be submitted and published under the stated licences; remove third-party confidential or personal data.
4. Confirm whether any maintainer or independent reviewer has agreed to participate. Until written permission exists, describe all such people as prospective participants only.
5. Try to secure at least one bounded maintainer-authorized remediation task before submission. This is the largest programme-fit gap. If no task is secured, keep the application candid that it is an early feasibility pilot and do not imply an externally confirmed vulnerability fix.
6. Review the current application form and legal terms personally. In particular, submitting requires the applicant to be at least 18, warrants that the submission does not infringe third-party rights and that necessary permissions exist, and includes an indemnification obligation for third-party infringement claims. The form also states that OpenAI may independently develop similar ideas and assumes no exclusivity. Do not submit until the applicant understands and accepts the applicable terms.
7. Do not describe the synthetic remediation fixture, CI checks, static-analysis checks or mocked Stripe tests as a real vulnerability discovery, live-provider validation, independent security audit, or merged/maintainer-approved fix.
