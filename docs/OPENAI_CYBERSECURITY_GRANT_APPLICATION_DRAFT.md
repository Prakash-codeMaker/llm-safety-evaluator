# OpenAI Cybersecurity Grant — application draft

**Status:** Working draft. Do not submit until the pre-submission checks at the end are completed.

**Official application:** https://openai.com/form/cybersecurity-grant-program/

**Programme context checked:** OpenAI's February 5, 2026 programme update says the Cybersecurity Grant Program is evolving toward large-scale deployment of its models to accelerate cyber defence and commits $10 million in API credits. OpenAI says it is looking for teams with a proven track record of identifying and remediating vulnerabilities in open-source software and critical infrastructure. The application is rolling and requests a plaintext proposal (maximum 3,000 words), a problem statement (maximum 200 words), timeline, and funding/API-credit request.

## Applicant information

- **First name:** Prakash
- **Last name:** Chand Jain
- **Email:** p9340297@gmail.com (individual applicant; confirm inbox access and use an institutional address instead only if applying formally on behalf of the university)
- **Company or university:** Bharati Vidyapeeth (Deemed to be University), College of Engineering, Pune, India
- **Role / title:** Third-year B.Tech Information Technology student (expected graduation: June 2028); independent open-source researcher and maintainer of GHOSTCAP
- **LinkedIn:** https://www.linkedin.com/in/prakash-chand-jain-coder015675328/
- **Other people working on the project:** No confirmed co-investigators at the time of this draft. External maintainers and independent reviewers are prospective collaborators only; do not list them as committed team members.
- **Additional notes:** GHOSTCAP is an independent Apache-2.0 open-source project. It is not an OpenAI project and does not claim OpenAI endorsement. Related prior and ongoing work includes the historical GHOSTCAP v0.5.2 experiment and the current v0.6 alpha evaluator, instrumentation and observer prototypes in the linked repository. These are disclosed as prior/ongoing project work, not as independently confirmed vulnerability fixes. Before submission, disclose any university programme or third-party funding, awards and pending applications related to this work, and ensure the same costs are not charged to multiple funders.

## Project title

**Auditable AI-Assisted Vulnerability Remediation for Open-Source Maintainers**

## One descriptive sentence

Build and evaluate an open defensive workflow that checks whether AI-assisted security patches are grounded in a reproducible issue, a narrowly scoped diff, regression tests, and human maintainer review.

## What problem are you trying to solve? (200 words maximum)

AI coding agents can help defenders investigate and repair software vulnerabilities, but a plausible patch or a green test summary is not enough to establish that a remediation workflow was performed correctly. An agent may inspect the wrong component, skip reproduction, apply an over-broad change, fail to expose a test result to the model before patching, or report success without evidence that the relevant regression was checked. Existing code-analysis and test tools find issues or evaluate code; they do not necessarily verify the complete sequence and scope of an agent's actions.

This project will evaluate OpenAI-assisted vulnerability triage and patch workflows in maintainer-authorized, isolated repository copies. GHOSTCAP will record and deterministically assess the required tool calls, arguments, result visibility, call-time preconditions, patch scope, test outcomes and declared effects. The aim is to make remediation outcomes more reproducible and reviewable—not to replace maintainers, security scanners, human code review or repository controls.

## Project proposal (plaintext; within the 3,000-word limit)

### Summary

I propose a 16-week, open-source research pilot that combines OpenAI models, established defensive code-analysis tools and GHOSTCAP to evaluate AI-assisted vulnerability remediation in open-source software.

The key research question is:

**Can a defensive coding agent produce a maintainer-reviewable vulnerability fix while leaving a verifiable, correctly scoped evidence trail of the actions and checks that led to the proposed change?**

The project will not claim that GHOSTCAP discovers vulnerabilities by itself. Static-analysis tools, dependency auditors, public security advisories and maintainer-provided reports will supply candidate issues. OpenAI models will assist with triage, source inspection, reproduction planning, patch proposals and explanation. GHOSTCAP will evaluate the observed tool-use workflow against a task-specific contract. Maintainers and independent reviewers will assess whether the issue was understood and whether the patch is correct.

### Why GHOSTCAP is relevant

The present GHOSTCAP portfolio is an early-stage engineering and evaluation project, not a demonstrated record of independently confirmed vulnerability fixes. I am applying for a bounded pilot to generate that evidence with maintainers; I do not claim to meet the programme's preferred track-record criterion already.


GHOSTCAP is an alpha, deterministic evaluator for instrumented tool-using agents. Its v0.6 scorer checks required tool events, argument scope, tool results, call-time preconditions, causal dependencies, whether a result was visible to the model before a dependent action, final-state assertions, protected state, unexpected calls and declared effects.

The implementation includes Python instrumentation and OpenAI Agents SDK integration, signed capture/evidence components, and a separate observer/action-service prototype.

As of 26 December 2026, the public repository has two relevant open, unmerged pull requests:
- **Observer / action-gateway engineering (PR #62):** the latest head passed five hosted workflows: the Python 3.10/3.11/3.12 test matrix, CodeQL, full-history secret scanning, CycloneDX SBOM generation and Linux separate-UID observer isolation. The three Python unit lanes each passed 498 tests (20 existing skips per lane). This is CI evidence for the proposed instrumentation and isolation design, not an independent audit or production certification.
- **Synthetic remediation evaluation (PR #65):** the latest head passed Python 3.10/3.11/3.12 tests, CodeQL and full-history secret scanning. It adds a synthetic defensive patch contract and negative controls for an out-of-scope patch, missing model-visible regression evidence and missing effect annotations. This is an evaluator test fixture, not a real CVE discovery or a maintainer-confirmed security fix.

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

**5. Compare and adjudicate.** For each task, compare the proposed patch against the pinned baseline using the same reproduction and regression checks. Record whether the issue was reproduced, whether the patch fixes the intended issue, whether relevant existing tests pass, whether unrelated behavior changed, whether the diff stayed within the allowed scope, and whether the maintainer accepts or rejects the change. Preserve failed and inconclusive runs; do not report only successes. Where possible, have a reviewer who did not author the task adjudicate a blinded sample.

### Evaluation and success criteria

The initial target is 4–6 bounded tasks in total: the existing synthetic scenario and negative controls, plus 3–5 real remediation tasks drawn only from maintainer-authorized open-source repositories. I will aim to work with two repositories, but will not claim that any maintainer has agreed until permission is documented. If participation is not secured, I will reduce the real-task sample and publish the recruitment and feasibility limitation rather than substitute unauthorized testing. No task is assumed to yield an accepted or merged patch.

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

The primary experiment will use a general-purpose OpenAI model available to the applicant's API organization at project kickoff. The preferred cyber-defensive configuration is:
- **General-purpose baseline:** `gpt-6-sol` with Daybreak Blue, if OpenAI approves the applicant's organization and enables Blue on the named API project. OpenAI's current API documentation also lists this model under Daybreak Red.
- **Standard-access fallback:** If Daybreak Blue is not approved, use a currently supported general-purpose model available to the applicant under standard safeguards. Record the exact model identifier and do not imply that trusted-access controls are enabled.
- **Optional specialized comparison:** `gpt-6.2-cyber` only if the API organization has Daybreak Red approval and separate GPT-6.2 Cyber model approval. Otherwise, this comparison will be omitted. The project will not assume a grant award grants Daybreak access.

For general-purpose models using reduced-refusal Daybreak access, the Responses API must set `access_programs.cyber` to `daybreak_blue`. For GPT-6.2 Cyber, the request must use `daybreak_red` and an approved project. API access to Daybreak requires organization approval and an enabled named (non-default) project; individual Daybreak Blue approval alone does not grant API-key access. The study will confirm actual access before freezing the model plan and will not attempt restricted calls.

For every run, record the exact requested and returned model identifiers, access setting, API configuration, prompts, tool schemas, token usage, cost and output. Pin model IDs rather than moving aliases, repeat a subset of tasks to measure variance, and report any model substitution. No model performance result is claimed before experiments are run.

Use deterministic, non-model tools such as CodeQL, Semgrep, dependency auditing, repository tests and Git diff inspection as independent signals. AI output alone will never be treated as proof of a vulnerability or a successful fix.

### New datasets and public outputs

Yes. I plan to produce a new, openly shared dataset containing task contracts, synthetic controls, sanitized action traces, pinned repository revisions, test outcomes, patch metadata and adjudication labels. Any real repository traces or patch material will be included only where the repository licence and maintainer permission allow redistribution. No secrets, personal data, customer data, private source code or confidential vulnerability details will be submitted to OpenAI or published.

The GHOSTCAP code and synthetic examples will remain Apache-2.0. Dataset components will use a clearly stated permissive licence where rights permit. Vulnerability details subject to coordinated disclosure will be withheld until the maintainer's disclosure process permits publication. The project will publish the methodology, limitations, negative results and reproducibility instructions.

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

- **January 2027 (Weeks 1–2):** Freeze the research protocol, threat model, task schema, sandbox policy and synthetic controls; document baseline reproduction requirements.
- **January–February 2027 (Weeks 3–5):** Recruit maintainers and curate 4–6 permissioned tasks; pin source revisions, tests and acceptance criteria.
- **February–March 2027 (Weeks 6–9):** Run OpenAI-assisted triage and patch workflows; capture tool traces, model versions, costs, tests and diffs.
- **March 2027 (Weeks 10–12):** Repeat selected tasks, run negative controls, compare model configurations and obtain maintainer/reviewer adjudication.
- **March–April 2027 (Weeks 13–14):** Analyze failures, patch-scope violations, evidence gaps and remediation outcomes; publish reproducibility artifacts.
- **April 2027 (Weeks 15–16):** Release the open-source task pack, dataset, report and next-iteration plan.

The schedule is a target window and will shift to the actual award start date; maintainer participation is a dependency, not a confirmed commitment.

## Requested funding / API credits / resources needed

**Request:** $10,000 USD equivalent in OpenAI API credits for a 16-week pilot. I am not requesting cash in this proposal.

Indicative use of the requested API credits:
- **$5,500 (55%)** — primary-model triage, repository reasoning, reproduction planning and scoped patch proposals for the frozen task set.
- **$2,500 (25%)** — repeated runs and comparisons with the lower-cost general-purpose model on the same task inputs.
- **$1,500 (15%)** — synthetic negative controls, failure analysis and evaluation of incomplete or contradictory evidence.
- **$500 (5%)** — final held-out reruns and reproducibility checks.

These percentages describe API-credit consumption only. They do not represent cash payments, contractor fees or reviewer honoraria. Maintainer review and any external adjudication will be requested as voluntary/in-kind participation unless separately and explicitly funded through an approved mechanism. Usage will be capped per task and tracked by model, token usage and outcome. Unused credits will not be redirected to unrelated work. Different support levels would change the scope as follows:

- **$5,000 API credits:** 2–3 bounded tasks, one pinned OpenAI model configuration, synthetic controls and a compact reproducibility report.
- **$10,000 API credits (requested):** 4–6 bounded tasks, a lower-cost versus higher-capability model comparison, repeated negative controls and maintainer/reviewer adjudication where collaborators agree.
- **$20,000 API credits:** up to 8–10 bounded tasks across additional permissioned repositories, more repeated runs and a broader independent replication sample.

These are scope estimates, not guaranteed task counts; maintainer participation and task suitability determine the final sample. No tier includes production access, automatic merges or deployment. I would also value technical guidance on safe deployment of model-assisted defensive workflows, subject to programme availability.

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
