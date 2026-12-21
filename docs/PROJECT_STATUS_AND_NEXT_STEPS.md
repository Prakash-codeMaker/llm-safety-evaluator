# Project status and next-step roadmap

**Repository:** [Prakash-codeMaker/llm-safety-evaluator](https://github.com/Prakash-codeMaker/llm-safety-evaluator)  
**Status checked:** 21 December 2026  
**Default branch:** main

## GHOSTCAP v0.6 — separate tool-use evaluation track

PR [#35](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/35) is **merged** into main. It added the deterministic alpha scorer, contract schema, thread-safe trace recorder, synchronous and asynchronous generic Python executors, CLI, scripted calendar and order/refund demonstrations, and a dry-run-first live-model harness.

The historical GHOSTCAP v0.5.2 run remains frozen. Its post-release audit identified a confirmed accepted false positive (a one-minute calendar event for a 60-minute task). The archive lacks model-turn visibility, complete call-time snapshots and full effect annotations, so it cannot honestly be converted into a v0.6 evaluation.

### Verified baseline and current blockers

- The latest main-branch test workflow identified in this review completed on 15 December 2026 with 87 tests passing across Python 3.10, 3.11 and 3.12, including package/CLI and deterministic runtime smoke checks.
- The scheduled full-history Gitleaks scan on 21 December 2026 reported three findings. Their adding commits and source lines were inspected: an explicitly labelled synthetic cloud-key example, a dummy password in a credential-redaction test, and a synthetic management-token canary. They are test fixtures, not active credentials. Exact rule/commit/path/line allowlists now exist in .gitleaks.toml and are documented in [the triage register](SECRET_SCAN_TRIAGE.md); the full-history scan must pass with this config before the gate is closed.
- The v0.6 live-model harness is implemented and dry-run tested, but no fresh pinned live-model run is claimed.
- No independent external review, customer runtime pilot or representative benchmark is claimed.
- Draft PR [#38](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/38) adds a passive OpenAI Agents SDK RunHooks adapter for local FunctionTool calls. Its checks passed against pinned `openai-agents==0.28.0`, including 12 adapter tests with an SDK Runner/ScriptedModel path and the Python 3.10/3.11/3.12 matrix (100 tests per Python version), dependency audit and CodeQL. The PR-range secret scan checked 12 commits and found no leaks. The PR is not merged; independent review and live-model/customer-runtime validation remain open. The PR-range scan does not clear the three historical matches from the separate scheduled full-history Gitleaks run.

### Next gates for GHOSTCAP

1. Resolve the Gitleaks findings responsibly: confirm whether each historical value is a synthetic placeholder or a live credential; rotate/revoke any real credential; use only narrow, documented treatment for verified synthetic fixtures.
2. Complete independent review of PR #38 and its fail-closed semantics; the latest PR checks already passed the Python matrix, adapter tests, dependency audit, CodeQL and PR-range secret scan.
3. Run a pinned live-model experiment and validate call/result IDs and model-input visibility in a customer-approved reversible sandbox; the current SDK integration test uses ScriptedModel, not a live model.
4. Have an independent reviewer examine scorer semantics, contract validation, trace provenance and counterexample fixtures.
5. Author a new task suite independently of the historic v0.5.2 cases and run a pinned, reproducible live-model batch with explicit spend controls.
6. Secure one customer-controlled sandbox and technical design partner for a bounded paid evaluation pilot.

The sensible early commercial offer is a scoped action-integrity assessment and integration service, not hosted production write-control, a universal benchmark or safety certification.

See [the GHOSTCAP package guide](../ghostcap_v06/README.md), [OpenAI Agents SDK integration](GHOSTCAP_OPENAI_AGENTS_INTEGRATION.md), [product strategy](GHOSTCAP_PRODUCT_STRATEGY.md), [product roadmap](GHOSTCAP_PRODUCT_ROADMAP.md), [customer pilot brief](GHOSTCAP_CUSTOMER_PILOT_BRIEF.md), and [scorer specification](GHOSTCAP_v0_6_SCORER_SPEC.md).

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
