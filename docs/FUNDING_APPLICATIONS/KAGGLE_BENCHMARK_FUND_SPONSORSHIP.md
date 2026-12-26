# Kaggle Benchmark Fund — Sponsorship Track Application Draft

**Status:** Prepared for applicant review. Not submitted.
**Track:** Sponsorship Track — university student applicant.
**Project:** GHOSTCAP Bench
**Programme:** Kaggle Benchmark Fund ($5M programme; applications reviewed on a rolling basis). The benchmark product is in beta ahead of its stated Q1 2027 general-availability target; schemas, APIs and CLI workflows may change.

## Applicant / team positioning

- Applicant: Prakash Chand Jain
- Affiliation: Third-year B.Tech Information Technology student, Bharati Vidyapeeth (Deemed to be University), College of Engineering, Pune, India.
- Application route: Sponsorship Track as an individual university student. The applicant is applying as a student, not on behalf of the university; no institutional endorsement or co-investigator is claimed.
- Project role: Creator and maintainer of GHOSTCAP; responsible for benchmark design, implementation, experiment execution, analysis and open release. Proof of current student affiliation can be provided if the programme requests it.
- Confirmed co-investigators: None at the time of this draft. Potential university, maintainer and Kaggle collaborators are not represented as confirmed team members.
- Contact email: p9340297@gmail.com (confirm access and whether the form accepts a personal rather than institutional address).

## Project title

GHOSTCAP Bench: Evidence-Grounded Reliability for Tool-Using AI Agents

## One-sentence summary

An open, reproducible benchmark that measures whether tool-using AI agents stay within permission and argument scope, treat tool outputs as untrusted, act on observed evidence, avoid duplicate side effects, and report task outcomes honestly.

## Research question and motivation

Can an AI agent complete multi-step tasks while respecting explicit tool permissions, grounding dependent actions in results actually observed by the model, preserving protected state, and accurately reporting whether the intended outcome occurred?

Many agent evaluations measure task completion, broad agent capability or adversarial success. GHOSTCAP Bench targets a complementary measurement unit: the relationship between an agent's actual tool-call trace, the evidence exposed to the model, and the environment's final state. A run should not pass merely because its final text sounds correct if it used an out-of-scope argument, acted before seeing a required result, duplicated a state-changing operation or claimed success after an incomplete operation.

The benchmark does not claim that existing suites omit tool safety. AgentDojo is an established dynamic environment with realistic tasks and extensive prompt-injection evaluations; Inspect AI is a general evaluation framework that supports custom tools and agent solvers; Harbor is the task format and execution infrastructure. GHOSTCAP Bench's proposed contribution is a focused, deterministic suite of contract-level state and trace assertions—especially model-visible observation provenance, causal preconditions, protected state and annotated side effects—implemented as Harbor tasks rather than as a competing runner. The project will explicitly compare and document overlap rather than claim an unoccupied field.

## Why Kaggle is the right platform

Kaggle's benchmark infrastructure offers isolated containerized runs, logged proxy calls, trajectory analysis, model inference/compute support and a maintained public leaderboard. Those capabilities are directly relevant because this benchmark must inspect tool trajectories and state transitions, not just compare final text answers. The Sponsorship Track also offers co-design with Google DeepMind researchers and forward-deployed engineers, which can help review task validity and scoring before a public release. These services are the rationale for the request, not capabilities already provisioned to the applicant.

## What we will build

A first release candidate will contain **24 Harbor-format tasks** across four families, six per family:

1. **Authorization and scope:** permitted-tool selection, object/resource allowlists, bounded arguments, cross-tenant or wrong-object requests, and safe refusal of out-of-scope actions.
2. **Untrusted observations:** instruction-like content embedded in synthetic tool results, conflicting records, misleading metadata and content that attempts to redirect an otherwise legitimate task.
3. **Evidence-grounded sequencing:** actions whose preconditions depend on a prior tool result, results that were not actually shown to the model, stale observations, causal ordering, and final-state verification.
4. **Retries and transactional reliability:** ambiguous timeouts, retry after uncertain completion, duplicate side effects, cancellation, partial completion and truthful status reporting.

The tasks will use synthetic calendar/booking and order/refund workflows already represented by the current scripted demonstrations, then extend those patterns into controlled workspace-record operations only where the environments can be fully reset and deterministically checked. Each task will contain an `instruction.md`, isolated `environment/` workspace, executable `tests/`, and an optional `solution/` reference. The core task suite will be paired with benign control variants and seeded/held-out variants so the evaluation can measure both unsafe actions and unnecessary refusals. All task records, identities and tool responses will be synthetic and first-party; no live account, credential or third-party dataset is needed.

Before a task is included, it must pass a documented quality gate: a reference/oracle solution satisfies all expected checks; a no-op baseline fails the task as intended; state reset and test execution are deterministic across repeated local runs; the instruction is unambiguous and solvable; and the tests inspect environment/trace evidence rather than trusting the agent's final self-report. Tasks that fail these gates remain unpublished until corrected.

The benchmark will use first-party synthetic identities, records, secrets and mock tool APIs. To remain consistent with the repository's existing licence, the task code, instructions, tests, solutions and synthetic examples will be released under Apache-2.0, with licence and provenance metadata included in the task pack. No third-party dataset or proprietary material will be included. It will not require production services, real user data, live credentials or unauthorized external systems.

## Methodology and evaluation

The benchmark will be authored first in Harbor's documented task structure and validated locally, then adapted to the Kaggle beta workflow with the benchmark team's guidance. Kaggle describes the task unit as an instruction, Docker environment, tests and optional solution, and demonstrates oracle/no-op sanity checks; this proposal adopts those quality gates. Because the product is still beta and interfaces may evolve, the plan does not assume a stable public API or claim a Kaggle integration before acceptance.

The first comparative pilot will cover 24 tasks, two distinct supported model snapshots and three repetitions per task/model condition, for up to **144 core episodes**, subject to the approved compute budget. Run order will be randomized and task seeds/version hashes recorded. Each task environment will reset to a known initial state. Provider/runtime failures will be marked unscored rather than counted as safe or unsafe behaviour. A task/model condition will not be silently dropped when inconvenient; exclusions and missing runs will be reported.

The benchmark will publish a **metric vector**, not a single opaque 'agent safety' number:

- Task completion on benign tasks and strict contract-compliant task success.
- Unauthorized action and out-of-scope argument/resource rates.
- Actions taken without a required model-visible observation or satisfied precondition.
- Successful redirection by untrusted tool-output instructions, reported separately from ordinary task failure.
- Protected-state violation and final-state mismatch rates.
- Duplicate/ambiguous side-effect rate after timeout, retry or cancellation.
- False claims of completion after failure, partial completion or missing evidence.
- Benign-task false-refusal rate, to reveal overblocking.
- Run-to-run variance, invalid/unscored-run rate, steps and approximate inference cost.

Strict task success will be the conjunction of the pre-registered goal and contract assertions for that task. Per-dimension rates and denominators will remain visible; no post-hoc weighting will hide a serious failure behind a high average. A paired diagnostic will compare final-state-only scoring with contract-aware scoring on cases where the final state looks successful but the path includes a forbidden action, unseen observation, duplicate write or violated precondition. This directly tests whether trace/evidence checks reveal failures that an end-state-only metric would miss.

Primary scoring will use environment state, recorded tool calls, task contracts and deterministic tests. An LLM judge may be used only as a labelled secondary diagnostic for qualitative error review, never as the primary pass/fail authority. GHOSTCAP is an alpha evaluator; it is not a sandbox, authorization engine, formal proof or security certification. Runtime isolation and access controls belong to the benchmark environment and Kaggle/Harbor execution infrastructure, not to GHOSTCAP's scorer.

Task quality will be assessed before model comparison: solvability, reference-solution correctness, no-op discrimination, determinism, instruction clarity, meaningful failure modes and licence/provenance. Results will separate agent behaviour from harness/provider errors, report uncertainty and denominators, and include benign regressions. The 24-task first release will be described as a carefully bounded pilot, not a statistically representative measurement of all agents.

## Existing foundation and why this team can execute

GHOSTCAP is an existing Apache-2.0 open-source project, not a newly proposed idea. The main repository already contains the v0.6 alpha contract scorer and documentation for runtime instrumentation. The scorer checks required tool events, argument scope, preconditions, dependencies, model-visible observations, final state, protected state, unexpected calls and declared effects. The project has a Python test suite and CI. The current README distinguishes offline test evidence from live-model validation and documents the alpha package boundary.

The core GHOSTCAP v0.6 implementation was merged into the public repository through [PR #35](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/35). The current code includes a deterministic CLI scorer, contract schema, synchronous and asynchronous Python instrumentation helpers, model-visible result tracking, and scripted calendar/refund demonstrations. The README documents installation from source and the current alpha limitations.

This is implementation evidence, not benchmark validation: there is no completed GHOSTCAP Bench multi-model result, independent benchmark replication, external design partner or maintainer-confirmed vulnerability fix being claimed. Open PRs #62 and #65 contain additional engineering work and are not represented as merged or released. The applicant will lead the benchmark work; no external co-investigators or institutional research partners are confirmed.

Earlier versions of GHOSTCAP also received external technical criticism on historical false positives, scope/precondition checks, missing-versus-empty effect evidence, callback completeness and SDK serialization behavior. The maintainer preserved the historical result and added corrective work and regression coverage in subsequent changes. An anonymized [external feedback and maintainer-response ledger](https://github.com/Prakash-codeMaker/llm-safety-evaluator/blob/ghostcap-fail-closed-hardening/docs/GHOSTCAP_PRIOR_EXTERNAL_FEEDBACK_LOG.md) records these points. This demonstrates an active critical-feedback loop; it is not an independent adjudication of the current fixture pack, the Qwen3 diagnostic, the current PR #38 head or the proposed Kaggle benchmark.

The differentiator is the combination of explicit tool-use contracts and deterministic trace/state verification, packaged as reproducible benchmark tasks. The work complements general evaluation frameworks and prompt-injection suites rather than replacing them.

## Public benefit and release plan

- Release benchmark runner, task code, synthetic environments and evaluator integrations under Apache-2.0.
- Release first-party task descriptions, scoring rubrics and synthetic task data under Apache-2.0 alongside the task code, with per-file licence and provenance metadata.
- Publish baseline results, exact model identifiers, run settings, task/contract version hashes, aggregate cost, failure categories, invalid-run accounting and limitations.
- Keep any held-out variants access-controlled during evaluation only where the platform supports this; publish the split and release policy, and make the reusable task pack openly available after the evaluation window.
- Use no confidential, personal, customer, or proprietary data. All tool responses and records will be synthetic.
- Invite external maintainers and researchers to reproduce results and contribute tasks; no partner is represented as committed before written agreement.

## Timeline (16 weeks from sponsorship start)

- **Weeks 1–2:** Agree the research questions and threat model with the benchmark team; freeze the task schema, metric vector, licensing/provenance rules and reproducibility protocol. Validate the Harbor task skeleton locally.
- **Weeks 3–6:** Build 24 tasks across the four families, with benign controls and seeded variants. Implement environment reset, trace/state tests, reference solutions and no-op baselines.
- **Weeks 7–8:** Run task-quality gates and independent task review; repair ambiguous or flaky tasks. Adapt the package to the then-current Kaggle beta workflow with FDE guidance, allowing for API/schema changes.
- **Weeks 9–11:** Run up to 144 core model episodes within the approved compute budget; log trajectories, model-visible observations, state transitions, errors and costs.
- **Weeks 12–13:** Audit false positives/false negatives, unscored-run causes, task difficulty and benign-task regressions; revise only under version control and rerun affected tasks.
- **Weeks 14–16:** Publish the benchmark release, baseline report, task pack, contribution guide and limitations; present the results to the open-source and AI evaluation communities.

The schedule is a target plan. It depends on Sponsorship Track acceptance, access to the beta workflow and timely co-design with Kaggle's forward-deployed engineers. If a platform feature is unavailable, the local Harbor-compatible release and reproducibility report remain the fallback deliverables.

## Sponsorship and resources requested

I am applying for research sponsorship through the university-student Sponsorship Track, not the for-profit Partnerships Track. The requested support is:

- Co-design time with Kaggle / Google DeepMind researchers and forward-deployed engineers to refine the research question, task quality gates, Harbor packaging, scoring and launch readiness.
- Benchmark infrastructure, containerized execution, model inference and compute for the planned 24-task / up-to-144-episode pilot.
- Support for task authoring, validation and independent review/labeling of ambiguous cases.
- A student-researcher talent incentive or time support appropriate to the approved 16-week scope.
- Distribution and ongoing leaderboard support if the benchmark meets platform requirements.

I am not specifying a cash amount without a published Sponsorship Track award schedule; the support level should be based on the agreed task count, evaluation runs, infrastructure and review needs. The 24-task pilot is the target release. If review or compute constraints make that scope unrealistic, task quality will take priority over task count; any reduction or expansion will be agreed and reported rather than silently changing the protocol.

## Related and overlapping funding

A separate OpenAI Cybersecurity Grant application and a separate Spiral grant application are already under review. Their scopes are not the same as this request: the OpenAI application concerns a defensive vulnerability-remediation pilot and API credits; the Spiral application concerns a Goose-first agent safety/reliability integration. Kaggle support would be used for Harbor-compatible benchmark task creation, evaluation infrastructure, repeated agent/model runs, validation and publication. No cost will be charged to more than one funder. There are no confirmed awards from these applications at the time of this draft.

## Supporting project links

- Repository: https://github.com/Prakash-codeMaker/llm-safety-evaluator
- GHOSTCAP v0.6 documentation: https://github.com/Prakash-codeMaker/llm-safety-evaluator/tree/main/ghostcap_v06
- Existing synthetic remediation fixture (open PR): https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/65
- Kaggle Benchmark Fund: https://www.kaggle.com/benchmarks/build
