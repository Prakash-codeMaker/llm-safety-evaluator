# GHOSTCAP v0.6 — release and commercial readiness register

**Last reviewed:** 21 December 2026  
**Current release posture:** alpha reference implementation; suitable for bounded paid integration/evaluation pilots after customer scope and evidence access are agreed. Not a hosted production SaaS product or safety certification.

## Completed and verified

| Area | Current status | Evidence |
|---|---|---|
| Contract scorer | Implemented | v0.6 scorer, score vector, argument/result assertions, dependencies, bindings, preconditions, final/protected state, forbidden tool/effect checks |
| CLI and installable package | Implemented as source alpha | `ghostcap-eval==0.6.0a1`, console command and package smoke tests in CI |
| Runtime event recorder | Implemented | Call/result events, call IDs, model-turn visibility and optional effects |
| Synchronous Python executor | Implemented | `InstrumentedToolExecutor` wraps real sync Python tools |
| Asynchronous Python executor | Implemented | `AsyncInstrumentedToolExecutor` supports awaitable tools/callbacks and concurrent calls; blocking sync functions must be offloaded |
| Deterministic runtime tests | Implemented | Six calendar scenarios and six synthetic order-refund scenarios; both generated from instrumented tool execution |
| CI baseline | Passing at the last verified main commit (15 Dec) | **87 tests passed** on Python 3.10/3.11/3.12, dependency audit and CodeQL passed. The latest scheduled full-history Gitleaks run on 21 Dec failed on three historical fixture matches; triage remains open. |
| Live-model evaluation workflow | Implemented, not executed | Manual Actions workflow on `main`; private `OPENAI_API_KEY` secret; pinned-model input; bounded request count |
| Customer materials | Implemented | Pilot brief, launch kit, target list/outreach, proposal template |
| OpenAI Agents SDK adapter | Draft PR #38; automated checks passed for pinned openai-agents 0.28.0 | 12 adapter tests pass, including an SDK Runner/ScriptedModel path. Coverage is limited to local FunctionTool callbacks; no live-model or customer-runtime result is claimed. |

## Current security and integration status

The latest scheduled Gitleaks run on 21 December 2026 failed with three detector matches in historical synthetic/test fixture content. The log identifies an AWS-token pattern and two generic API-key patterns in fixture files. Review each exact fingerprint and underlying value privately before deciding whether it is synthetic. If any may be real, revoke/rotate it. Do not add broad path or rule suppressions. The release gate remains open until the matches are resolved and the scan is green.

The OpenAI Agents SDK adapter is in draft PR [#38](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/38), on branch `ghostcap-fail-closed-hardening`. Automated checks passed against the pinned `openai-agents==0.28.0`: 12 adapter tests, including a real SDK Runner path driven by ScriptedModel, plus the Python 3.10/3.11/3.12 test matrix, dependency audit and CodeQL. This supports a narrow compatibility claim for local FunctionTool callbacks only. It is not yet merged, independently reviewed, tested against a live model or validated in a customer runtime.

The PR secret scan checked the 12 commits in the PR range and found no leaks. That does **not** resolve the separate scheduled full-history Gitleaks finding described above; its three historical fixture matches still require individual review.

## Critical open gates

| Priority | Gate | Required evidence before claiming completion |
|---|---|---|
| P0 | Live model evaluation | One successful pinned-model run with raw traces, requested/returned model IDs, exact model request count, report, and spend recorded. Provider failures must remain unscored. |
| P0 | First real runtime integration | One customer-approved sandbox runtime; captured call/result/context boundaries; real pre-call/final state and effect evidence; integration-specific tests. |
| P0 | Domain correctness review | Customer domain owner reviews contract semantics, expected outcomes, false accepts and false rejects. |
| P1 | Independent technical review | Reviewer examines scorer correctness, event semantics, trace integrity and known limitations. |
| P1 | Repeatability and test corpus | Independently authored tasks and repeated pinned evaluations; report per-task results and evidence coverage, not only one aggregate. |
| P1 | Framework-native adapters | Build and test actual hooks for the chosen framework/version. Generic sync/async executors are not automatic LangGraph, AutoGen, CrewAI, streaming or distributed-worker integrations. |
| P2 | Stable package release | Versioning, release process, dependency constraints, install test from clean environment, changelog, signed/tagged release and published package. |
| P2 | Hosted SaaS readiness (only if pursued) | Tenant isolation, authentication/authorization, encrypted storage, audit logs, data retention/deletion, secrets management, billing, monitoring, backups, incident response, secure deployment, support and service-level terms. |

## Current live evaluation runbook

1. In GitHub Settings → Secrets and variables → Actions, create `OPENAI_API_KEY` as a repository secret. Do not commit the key or put it in an Action input.
2. Open Actions → GHOSTCAP Live Model Evaluation and choose the `main` branch.
3. Start with `openai/gpt-5.4-2026-03-05`, confirm it is an immutable provider snapshot, and keep repetitions = 1, max turns = 5, max model calls = 5.
4. Check current provider pricing and set a provider-side spending cap before triggering. A request-count cap is not a dollar cap.
5. Download the 14-day evaluation artifact and preserve it with the exact model ID, run ID, date, score report and raw trace.
6. Inspect any unscored records and actual tool argument/result sequence before interpreting the score.

The workflow is only configured for an OpenAI API key. Other providers require a deliberate workflow credential mapping and separate verification. No live-model result is claimed until this gate has actually passed.

## Commercial boundary

### Sell now

A **bounded paid design-partner evaluation/integration pilot**:
- one reversible workflow;
- one customer-controlled sandbox;
- scope fixed after technical discovery;
- defined task contracts and adversarial cases;
- local reproducible scoring;
- findings report, evidence-gap register and close-out review.

Quote a fixed fee only after assessing tools, runtime, state access, security requirements and custom-adapter effort. Third-party model/API costs and travel should be separately agreed.

### Do not sell yet

- Hosted multi-tenant SaaS subscription;
- production write-control or runtime blocking;
- guaranteed prevention of harmful actions;
- universal agent-safety benchmark;
- compliance certification or audit attestation;
- uptime/SLA-backed enterprise service.

The current repository is Apache-2.0 licensed. Commercial positioning should focus on implementation, workflow contract authoring, integration assistance and evaluation services—not exclusive licensing of the existing code.

## Product direction

The long-term direction is an action-integrity assurance layer for tool-using AI agents. See [product strategy](GHOSTCAP_PRODUCT_STRATEGY.md) and [product roadmap](GHOSTCAP_PRODUCT_ROADMAP.md). The initial commercial wedge is a bounded paid assessment of one consequential, reversible workflow in a customer-controlled sandbox. The current alpha remains an SDK/CLI and integration service, not hosted enterprise SaaS.

## Next milestone sequence

1. **Complete:** calendar and order-refund demos now run in CI; the latest verified commit passed all 87 tests and all security/audit checks.
2. Perform the first pinned live-model evaluation using the repository Actions workflow.
3. Secure one technical discovery call and identify a sandboxed candidate workflow.
4. Write a customer-specific integration plan and quote a paid pilot.
5. Run the pilot, independently review its false accepts/false rejects, then decide whether a stable package release or further adapters are justified.
