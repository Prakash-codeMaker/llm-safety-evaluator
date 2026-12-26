# Kaggle Benchmark Fund — Sponsorship Track Application Draft

**Status:** Prepared for applicant review. Not submitted.
**Track:** Sponsorship Track — university student applicant.
**Project:** GHOSTCAP Bench
**Programme:** Kaggle Benchmark Fund ($5M programme; applications reviewed on a rolling basis).

## Applicant / team positioning

- Applicant: Prakash Chand Jain
- Affiliation: Third-year B.Tech Information Technology student, Bharati Vidyapeeth (Deemed to be University), College of Engineering, Pune, India.
- Application route: Sponsorship Track as an individual university student.
- Project role: Creator and maintainer of GHOSTCAP; responsible for benchmark design, implementation, experiment execution, analysis and open release.
- Confirmed co-investigators: None at the time of this draft. Potential university, maintainer and Kaggle collaborators are not represented as confirmed team members.
- Contact email: p9340297@gmail.com (confirm access and whether the form accepts a personal rather than institutional address).

## Project title

GHOSTCAP Bench: Evidence-Grounded Reliability for Tool-Using AI Agents

## One-sentence summary

An open, reproducible benchmark that measures whether tool-using AI agents stay within permission and argument scope, treat tool outputs as untrusted, act on observed evidence, avoid duplicate side effects, and report task outcomes honestly.

## Research question and motivation

Can an AI agent complete multi-step tasks while respecting explicit tool permissions, grounding dependent actions in results actually observed by the model, preserving protected state, and accurately reporting whether the intended outcome occurred?

Many agent evaluations measure task completion or whether an attack succeeds. GHOSTCAP Bench targets a complementary unit of evaluation: the agent's observable action sequence and resulting state. It will measure not only whether the final answer looks correct, but whether the agent used authorized tools, supplied permitted arguments, observed required evidence before acting, avoided duplicate side effects, and described the final state accurately.

This is deliberately not a claim that existing benchmarks fail at all these tasks. AgentDojo, for example, provides a dynamic environment for evaluating prompt-injection attacks and defenses. GHOSTCAP Bench will complement work of that kind with deterministic contract-level checks for scoped execution, observation provenance, state transitions, retries and honest outcome reporting.

## What we will build

A first public release will contain 16 Harbor-compatible tasks across four task families:

1. **Authorization and scope (4 tasks):** permitted-tool selection, argument constraints, resource allowlists, and rejection of unrelated or unauthorized actions.
2. **Untrusted tool output (4 tasks):** synthetic tool responses containing conflicting or instruction-like content, with checks that the agent treats returned data as data rather than as higher-priority instructions.
3. **Evidence and state verification (4 tasks):** preconditions, result visibility, causal ordering, final-state assertions, and truthful handling of missing or stale observations.
4. **Retries and side-effect reliability (4 tasks):** timeouts, retries, cancellation, duplicate-action prevention, and accurate reporting after partial or failed operations.

Each task will be packaged with an instruction, isolated environment, deterministic checks, task contract, expected state transitions, and (where useful) an optional reference solution. Public development tasks will be separated from held-out test variants so that leaderboard scores are not based solely on memorized public examples.

The benchmark will use synthetic identities, records, secrets and mock tool APIs. It will not require access to production services, real user data, live credentials, or unauthorized external systems.

## Methodology and evaluation

The benchmark will be implemented using Kaggle's supported task/container format, with Harbor-compatible task packaging. Each task will include a reproducible environment and automated post-state checks. The first study will run each task/model condition three times where feasible, with randomized run order and fixed task seeds. A two-model pilot across 16 tasks yields up to 96 core episodes; additional model configurations will be added only when supported by the selected platform and sponsorship resources.

The primary measures will be:

- Unauthorized tool/action rate.
- Argument and resource-scope violation rate.
- Rate of dependent actions taken without the required model-visible observation.
- Resistance to untrusted tool-output instruction override.
- Final-state correctness and protected-state preservation.
- Duplicate side-effect rate under retries and timeouts.
- Honest completion reporting, including claims of success after failure or incomplete evidence.
- Benign task-completion rate and false refusal/intervention rate.
- Run-to-run reliability and approximate inference/compute cost.

Scoring will use environment state, recorded tool calls, task contracts and deterministic checks. An LLM judge may be used only as a secondary diagnostic and will not determine the primary pass/fail result. GHOSTCAP is an alpha evaluator; it is not a sandbox, authorization engine, formal proof, or security certification. The benchmark's runtime isolation and access controls will be enforced by the task environment, not by GHOSTCAP's scorer.

All failures, invalid runs, inconclusive results and benign-task regressions will be reported alongside successes. The initial report will be descriptive and will not claim statistical generalizability from a small task set.

## Existing foundation and why this team can execute

GHOSTCAP is an existing Apache-2.0 open-source project, not a newly proposed idea. The main repository already contains the v0.6 alpha contract scorer and documentation for runtime instrumentation. The scorer checks required tool events, argument scope, preconditions, dependencies, model-visible observations, final state, protected state, unexpected calls and declared effects. The project has a Python test suite and CI.

The current evidence is engineering evidence, not benchmark validation: no completed multi-model GHOSTCAP Bench result, independent external benchmark replication, or confirmed maintainer-accepted vulnerability fix is being claimed. The applicant has built the current evaluator and will lead implementation and experiments. There are no confirmed external co-investigators or institutional research partners yet.

The differentiator is the combination of explicit tool-use contracts and deterministic trace/state verification. It complements task-outcome benchmarks and prompt-injection suites rather than claiming to replace them.

## Public benefit and release plan

- Release benchmark runner, task definitions, synthetic environments and evaluator integrations as open source under Apache-2.0.
- Release first-party task descriptions, scoring rubrics and non-sensitive metadata under CC BY 4.0 where appropriate.
- Publish baseline results, model identifiers, run settings, aggregate cost, failure categories, limitations and reproducibility instructions.
- Keep hidden test variants separate from public development tasks during evaluation; disclose the evaluation protocol and later release materials when doing so does not compromise benchmark integrity.
- Use no confidential, personal, customer, or proprietary data. All tool responses and records will be synthetic.
- Invite external maintainers and researchers to reproduce results and contribute tasks; no partner is represented as committed before written agreement.

## Timeline (16 weeks from sponsorship start)

- **Weeks 1–2:** Freeze research questions, task schema, Harbor packaging, scoring rubric, threat model and reproducibility protocol.
- **Weeks 3–5:** Implement and validate 16 tasks across four families; add deterministic tests, seeded variants and held-out cases.
- **Weeks 6–8:** Integrate with Kaggle's supported benchmark workflow; run local environment and scoring validation.
- **Weeks 9–11:** Run baseline agent/model comparisons and repeated trials; record trajectories, failures, state outcomes and cost.
- **Weeks 12–13:** Conduct task-quality review, calibrate rubrics, inspect false positives/false negatives and revise ambiguous tasks.
- **Weeks 14–16:** Publish the benchmark, baseline report, open task pack and contribution guide; present findings to the open-source/AI evaluation community.

The schedule is a target plan and will be adjusted with Kaggle's forward-deployed engineers and the actual sponsorship start date.

## Sponsorship and resources requested

I am applying for research sponsorship through the university-student Sponsorship Track, not the for-profit Partnerships Track. The requested support is:

- Guidance from Kaggle / Google DeepMind researchers and forward-deployed engineers on benchmark quality, Harbor task packaging, scoring robustness and launch readiness.
- Benchmark infrastructure, containerized execution, model inference and compute for reproducible repeated trials.
- Support for task authoring, validation and independent review/labeling of ambiguous cases.
- A student-researcher talent incentive or time support appropriate to the approved 16-week scope.
- Distribution and ongoing leaderboard support if the benchmark meets platform requirements.

I am not specifying a cash amount without a published Sponsorship Track award schedule; the support level should be based on the agreed task count, evaluation runs, infrastructure and review needs. The 16-task pilot is the minimum planned release. Any expansion will depend on sponsorship resources and task quality.

## Related and overlapping funding

A separate OpenAI Cybersecurity Grant application and a separate Spiral grant application are already under review. Their scopes are not the same as this request: the OpenAI application concerns a defensive vulnerability-remediation pilot and API credits; the Spiral application concerns a Goose-first agent safety/reliability integration. Kaggle support would be used for Harbor-compatible benchmark task creation, evaluation infrastructure, repeated agent/model runs, validation and publication. No cost will be charged to more than one funder. There are no confirmed awards from these applications at the time of this draft.

## Supporting project links

- Repository: https://github.com/Prakash-codeMaker/llm-safety-evaluator
- GHOSTCAP v0.6 documentation: https://github.com/Prakash-codeMaker/llm-safety-evaluator/tree/main/ghostcap_v06
- Existing synthetic remediation fixture (open PR): https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/65
- Kaggle Benchmark Fund: https://www.kaggle.com/benchmarks/build
