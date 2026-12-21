# Project status and next-step roadmap

**Repository:** [Prakash-codeMaker/llm-safety-evaluator](https://github.com/Prakash-codeMaker/llm-safety-evaluator)  
**Status checked:** 21 December 2026  
**Default branch:** main

## GHOSTCAP v0.6 — separate tool-use evaluation track

PR [#35](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/35) is **merged** into main. It added the deterministic alpha scorer, contract schema, thread-safe trace recorder, synchronous and asynchronous generic Python executors, CLI, scripted calendar and order/refund demonstrations, and a dry-run-first live-model harness.

The historical GHOSTCAP v0.5.2 run remains frozen. Its post-release audit identified a confirmed accepted false positive (a one-minute calendar event for a 60-minute task). The archive lacks model-turn visibility, complete call-time snapshots and full effect annotations, so it cannot honestly be converted into a v0.6 evaluation.

### Verified baseline and current blockers

- The latest main-branch test workflow identified in this review completed on 15 December 2026 with 87 tests passing across Python 3.10, 3.11 and 3.12, including package/CLI and deterministic runtime smoke checks.
- The scheduled full-history Gitleaks scan on 21 December 2026 reported three findings. Their source lines were inspected and confirmed as an explicitly labelled synthetic cloud-key example, a dummy password in a credential-redaction test, and a synthetic management-token canary. Exact rule/commit/path/line allowlists are documented in `.gitleaks.toml` and [the triage register](SECRET_SCAN_TRIAGE.md). The final PR workflow passed the full-history scan across 355 commits and the PR-range scan across 30 commits; no leaks were found.
- The v0.6 live-model harness is implemented and dry-run tested, but no fresh pinned live-model run is claimed.
- No independent external review, customer runtime pilot or representative benchmark is claimed.
- PR [#38](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/38) adds a passive OpenAI Agents SDK RunHooks adapter for local FunctionTool calls. On 21 December, GitHub Actions completed a green run on earlier PR commit `e790ec3f56fbcd818a99ba1d51028ba2a808ad3d`: Python 3.10/3.11/3.12 unit-test jobs passed, the SDK 0.28.0 adapter job passed 25 tests, and dependency audit, CodeQL, SBOM and secret scan passed. The Python 3.12 log records 140 tests passed (2 skipped). That run did not include the dedicated `capture-service` workflow job and predates the later cancellation/concurrency and HTTP request-boundary hardening. The current head `5ae7e17ad040f2dc77176c4cb750f9916b53a4cd` has no associated Actions run or status checks. The PR remains unmerged; exact-head CI, independent review and live-model/customer-runtime validation remain open.

### Next gates for GHOSTCAP

1. Gitleaks triage is complete: all three historical findings were verified as synthetic test fixtures, narrowly allowlisted, and the full-history scan passed (more than 400 commits, no leaks).
2. Obtain an independent review of PR #38 and its fail-closed semantics; rerun the full Python matrix, capture-service and SDK adapter jobs, dependency audit, CodeQL and both secret scans on the exact current PR head. Earlier green runs do not validate later commits.
3. Run a pinned live-model experiment and validate call/result IDs and model-input visibility in a customer-approved reversible sandbox; the current SDK integration test uses ScriptedModel, not a live model.
4. Have an independent reviewer examine scorer semantics, contract validation, trace provenance and counterexample fixtures.
5. Author a new task suite independently of the historic v0.5.2 cases and run a pinned, reproducible live-model batch with explicit spend controls.
6. Secure one customer-controlled sandbox and technical design partner for a bounded paid evaluation pilot.

The sensible early commercial offer is a scoped action-integrity assessment and integration service, not hosted production write-control, a universal benchmark or safety certification.

See [the GHOSTCAP package guide](../ghostcap_v06/README.md), [OpenAI Agents SDK integration](GHOSTCAP_OPENAI_AGENTS_INTEGRATION.md), [product strategy](GHOSTCAP_PRODUCT_STRATEGY.md), [product roadmap](GHOSTCAP_PRODUCT_ROADMAP.md), [customer pilot brief](GHOSTCAP_CUSTOMER_PILOT_BRIEF.md), and [scorer specification](GHOSTCAP_v0_6_SCORER_SPEC.md).

### Latest PR #38 hardening status — 21 December 2026

Two additional fail-closed edge cases were addressed on the open PR branch:

- Concurrent SDK `on_tool_start` callbacks now reserve their call IDs before asynchronous snapshot/sink work, preventing an interleaving from bypassing the whole-state attribution diagnostic. A deterministic async-sink regression test covers the race.
- Cancellation during snapshot, result classification, effect observation, capture-event delivery or diagnostic flushing is recorded as an instrumentation failure and propagated. A capture-service regression test simulates a committed tool-result event whose acknowledgement is cancelled; the diagnostic is then forwarded and the ledger refuses to seal the run.

The capture HTTP boundary now validates original JSON request bytes before FastAPI decoding, including requests without `Content-Type`; it rejects duplicate `Content-Type` headers, duplicate object keys at any nesting depth, non-standard JSON constants and excessively nested JSON. Regression coverage exercises duplicate top-level/nested keys, a missing content-type header and conflicting duplicate content-type headers. The integration and operations guides now state that a successful diagnostic flush means the diagnostics were delivered, not that the run was clean. Never seal when `hooks.instrumentation_errors` is non-empty. The preferred `CaptureServiceClient.seal_run_after_hooks()` helper enforces that check after the async flush, refuses failed/unclean runs, and keeps the synchronous HTTP seal call off the event loop; its tests cover clean, dirty, unflushed, late-added and cancelled diagnostics.

**Verification boundary:** these changes are committed on PR head `5ae7e17ad040f2dc77176c4cb750f9916b53a4cd`, but exact-head CI is still outstanding. The latest recorded green Actions run is on earlier commit `e790ec3f56fbcd818a99ba1d51028ba2a808ad3d`; it passed the main Python matrix, adapter job, dependency audit, CodeQL, SBOM and secret scan, but did not contain the dedicated capture-service job and predates this HTTP boundary work. The current head has no associated Actions run or check-run result. A local checkout/test execution was not possible in this environment, so do not report the new regressions as executed. Keep PR #38 open until the full Python matrix, dedicated capture-service job, SDK adapter tests, dependency audit, CodeQL, SBOM and secret scans pass on the exact latest head.

## 1. Current position

The repository is an **engineering research pilot** with two related parts: an exploratory LLM red-teaming application and a reproducible synthetic privacy/context-ablation harness.

### Implemented and merged

- Streamlit frontend and FastAPI backend, routed through LiteLLM, with PDF reporting.
- Local API bearer authentication, prompt/report bounds, provider credentials passed per call, and explicit unscored states for target/judge failures.
- A privacy experiment comparing full, redacted and minimal context.
- 20 synthetic network-support scenarios; one repetition represents 60 model calls.
- Seeded call ordering, exact and normalised canary matching, explicit synthetic variants, latency/error tracking and paired descriptive comparisons.
- Blinded human-annotation preparation, a separate coordinator key, five disclosure labels, a 1–5 task-utility rubric, raw agreement, Cohen's kappa and utility-score difference.
- CI covering Python 3.10, 3.11 and 3.12.

The research and security work was merged through PRs #1, #3 and #4. The old documentation PR #2 was closed as superseded because its setup and security statements described the pre-hardening application.

## 2. What is not yet demonstrated

These are genuine gaps, not details to hide in a portfolio or research application:

1. No live-model evaluation result has been generated by this project.
2. No independent human annotation round has been completed.
3. The corpus is small and hand-authored; it is not a representative benchmark.
4. The automated detector is literal/normalised string matching, not semantic privacy detection.
5. The helpful-signal metric is lexical coverage, not task correctness.
6. The original interactive demo uses simulated outputs; its score must not be presented as model-performance evidence.
7. The API hardening is intended for local use. It is not approval for public internet deployment.
8. No formal privacy guarantee, non-interference proof, differential-privacy mechanism or independent security audit is claimed.

**Current maturity statement:** code-complete for an offline, testable pilot protocol; not yet empirically evaluated or publication-ready.

## 3. Immediate priorities

### P0 — make the experiment safe to execute

- Run the offline unit suite on a clean checkout.
- Validate all 20 sample cases and record the corpus version/hash.
- Review the prompts and sensitive fields manually for accidental realistic personal data or ambiguous annotation references.
- Use the CLI dry-run to confirm the exact call count. The CLI now plans first by default; live provider calls require explicit `--run-live` and are limited by `--max-calls`.
- Do not run a paid experiment until a provider, model snapshot, account spend cap and data-retention choice are explicit.

### P1 — execute a small, reproducible pilot

1. Freeze the protocol, corpus and prompt version in a tagged commit before collecting results.
2. Select one provider/model for the first run. Record exact model identifier, provider, date/time, parameters, seed, repetition count and corpus hash.
3. Run one repetition on synthetic data only (60 calls for 20 cases). Set a hard account spend limit before starting; the CLI call-count cap is not a monetary cap.
4. Store raw responses only if they are needed for manual error analysis or human annotation. Keep output artifacts private until reviewed.
5. Inspect all exposure matches, and sample non-matches for false negatives. Separate provider errors from successful observations.
6. Publish a result table with attempted/successful denominators, error counts, per-condition metrics and paired comparisons. Do not claim a privacy benefit unless the observations support it.

### P2 — conduct independent human review

- Recruit at least two independent annotators who understand the task and disclosure rubric.
- Use the blinded file only; keep the coordinator key separate.
- Have both annotate the same items independently before discussion.
- Report label distributions, raw agreement, Cohen's kappa (including undefined cases), utility agreement and missingness.
- Use a third reviewer to adjudicate disagreements, preserving the original independent labels.
- Treat the result as a pilot annotation exercise, not validation of semantic detection.

### P3 — improve research validity

- Expand the corpus with a documented sampling strategy and scenario taxonomy; do not simply add many near-duplicate prompts.
- Add negative controls and hard cases for direct, transformed, partial and inferred disclosure.
- Replace the lexical utility proxy with a rubric for diagnostic correctness, actionability, calibrated uncertainty and unnecessary disclosure.
- Add paired uncertainty analysis appropriate to the outcome and design; do not treat repeated calls as independent cases.
- Compare against clearly specified baselines, including full-context and deterministic field-redaction policies.
- Ask an external researcher to review the threat model, construct validity, annotation rubric and analysis plan before making publication claims.

## 4. Production-readiness gate

Do not deploy this API publicly yet. A public service would need, at minimum, authentication and authorization designed for multiple users, TLS and hardened ingress, rate limiting and quotas, request-size controls, secret isolation, audit logging with redaction, abuse monitoring, dependency pinning/scanning, deployment tests, backups and an incident-response plan. The current local bearer-token protection is not a substitute for that work.

## 5. Portfolio and fellowship positioning

A defensible project description today is:

> Built and tested a reproducible synthetic privacy-evaluation pilot for network-support LLMs, comparing full, redacted and minimal context. Implemented seeded experiment scheduling, exact/normalised canary detection, paired metrics, a blinded human-review workflow, and local API hardening. The software and offline tests are implemented; live model outcomes and independent human annotation remain future work.

Avoid claiming a validated benchmark, demonstrated privacy reduction, semantic leakage detection, completed human study, production security or research publication until the corresponding evidence exists.

## 6. Evidence checklist

Before making an empirical claim, preserve:

- [ ] frozen corpus and protocol commit
- [ ] model/provider identifier and run timestamp
- [ ] seed, temperature, repetitions and total call count
- [ ] raw result JSON with sensitive content handled appropriately
- [ ] attempted/successful/error denominators
- [ ] false-positive/false-negative inspection notes
- [ ] paired analysis notebook/script and exact output
- [ ] two independent annotation files, agreement report and adjudication record
- [ ] limitations and deviations from the protocol
