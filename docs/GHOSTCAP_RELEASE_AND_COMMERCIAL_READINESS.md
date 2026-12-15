# GHOSTCAP v0.6 — release and commercial readiness register

**Last reviewed:** 15 December 2026  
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
| CI and basic code hygiene | Passing | **87 tests passed** on Python 3.10/3.11/3.12; dependency audit, CodeQL and secret scan all passed on the order-refund integration commit |
| Live-model evaluation workflow | Implemented, not executed | Manual Actions workflow on `main`; private `OPENAI_API_KEY` secret; pinned-model input; bounded request count |
| Customer materials | Implemented | Pilot brief, launch kit, target list/outreach, proposal template |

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

## Next milestone sequence

1. **Complete:** calendar and order-refund demos now run in CI; the latest verified commit passed all 87 tests and all security/audit checks.
2. Perform the first pinned live-model evaluation using the repository Actions workflow.
3. Secure one technical discovery call and identify a sandboxed candidate workflow.
4. Write a customer-specific integration plan and quote a paid pilot.
5. Run the pilot, independently review its false accepts/false rejects, then decide whether a stable package release or further adapters are justified.
