# GHOSTCAP — Action Integrity for AI Agents

[![Tests](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/workflows/tests.yml)
[![CodeQL](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/workflows/codeql.yml/badge.svg?branch=main)](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/workflows/codeql.yml)
[![Secret scan](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/workflows/secret-scan.yml/badge.svg?branch=main)](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/workflows/secret-scan.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)

GHOSTCAP is a deterministic, trace-based contract evaluator for tool-using AI agents. It checks whether actions match task requirements, required observations, call-time preconditions, state invariants and declared side-effect boundaries. This repository also retains a separate LLM safety/privacy research track.

> **Legacy research-track status (15 December 2026):** The research harness, 20-case synthetic corpus, blinded annotation tooling and local API hardening are merged into `main`. Offline and API contract tests are configured in CI. No live provider experiment or independent human-annotation round has been completed. This is an engineering pilot, not a validated benchmark, formal privacy guarantee or production security certification.

## Legacy LLM safety and privacy research track

| Area | Implementation | Evidence boundary |
|---|---|---|
| Interactive prototype | Streamlit + FastAPI + LiteLLM + PDF report | Demo responses are simulated; live judge scores are not calibrated ground truth |
| Research harness | Paired full / redacted / minimal context experiment | Runnable and tested offline; no live result is claimed |
| Synthetic corpus | 20 hand-authored network-support cases | Pilot corpus, not representative |
| Exposure measurement | Exact and normalised canary matching plus declared variants | Does not detect semantic, inferred or unlisted partial disclosure |
| Utility proxy | Coverage of predeclared helpful strings | Lexical proxy, not semantic correctness |
| Human review | Blinded disclosure labels and 1–5 utility rubric; agreement calculations | Workflow is tested; no human study has been conducted |
| Local API hardening | Bearer authentication, bounded request fields, per-call provider credentials, unscored failures | Local prototype safeguards; not production deployment approval |

## GHOSTCAP v0.6 — action-integrity assurance

**Product direction:** workflow-specific assurance for tool-using agents. Test the action, not just the answer. See [the product strategy](docs/GHOSTCAP_PRODUCT_STRATEGY.md) and [product roadmap](docs/GHOSTCAP_PRODUCT_ROADMAP.md).

The first commercial entry point is a bounded paid assessment in a customer-controlled sandbox. GHOSTCAP is currently an alpha package and integration toolkit, not hosted SaaS, production write-control, a safety certification or a universal benchmark. A customer-facing workflow pilot and independent validation remain open gates.

- [OpenAI Agents SDK integration](docs/GHOSTCAP_OPENAI_AGENTS_INTEGRATION.md) — local FunctionTool adapter; pinned 0.28.0 CI and fail-closed checks passed in PR [#38](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/38), now ready for review; live-model/customer-runtime validation remains open.
- [Independent observer gateway and worker deployment](docs/GHOSTCAP_LOCAL_OBSERVER_GATEWAY.md) — signed dispatch/response journal, separate OS identity and an observer-backed local FunctionTool adapter; open PR [#62](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/62), ready for independent review.
- [Observer-bound backend action receipts](docs/GHOSTCAP_OBSERVER_BACKEND_RECEIPTS.md) — connects signed observer results to backend receipts and execution assurance.\n- [Stripe Connect action service](docs/GHOSTCAP_STRIPE_ACTION_SERVICE.md) — server-side Stripe refund execution, policy and resource mapping, idempotency, signed provider-state receipts and webhook lifecycle; offline/mocked tests only, with live-account deployment gates still open.
- [Trusted capture service](ghostcap_v06/capture_service.py) — optional standalone SQLite event ledger, service-allocated run IDs, server-derived result visibility, Ed25519 signing, and atomic one-time evidence consumption; alpha deployment limitations are documented in the integration guide.
- [External review and live-model smoke-test plan](docs/GHOSTCAP_OPENAI_AGENTS_REVIEW_AND_LIVE_TEST.md) — independent-review checklist and an opt-in in-memory live-model test for the SDK adapter.
- [Product strategy](docs/GHOSTCAP_PRODUCT_STRATEGY.md)
- [Product roadmap and release gates](docs/GHOSTCAP_PRODUCT_ROADMAP.md)

## GHOSTCAP v0.6: tool-use contract scorer

A separate experimental track adds a deterministic scorer for tool-using AI agents. It checks declared tool events, argument scope, result assertions, call-time preconditions, dependencies, model-visible observation provenance, goal/protected state and instrumented effects. It includes synchronous and asynchronous Python runtime executors, recorder hooks and an installable alpha CLI.

- [GHOSTCAP package and instrumentation guide](ghostcap_v06/README.md)
- [GHOSTCAP engineering review, threat model and roadmap](docs/GHOSTCAP_ENGINEERING_REVIEW_AND_ROADMAP.md)
- [Backend-enforced actions and verified action receipt prototype](docs/GHOSTCAP_VERIFIED_ACTION_RECEIPTS.md)
- [Authenticated GHOSTCAP action service](docs/GHOSTCAP_ACTION_SERVICE.md)
- [Runtime integration walkthrough](docs/GHOSTCAP_RUNTIME_INTEGRATION.md)
- [v0.6 scorer specification](docs/GHOSTCAP_v0_6_SCORER_SPEC.md)
- [Customer design-partner pilot brief](docs/GHOSTCAP_CUSTOMER_PILOT_BRIEF.md)
- [Pilot proposal template](docs/GHOSTCAP_PILOT_PROPOSAL_TEMPLATE.md)
- [Design-partner launch kit and demo script](docs/GHOSTCAP_DESIGN_PARTNER_LAUNCH_KIT.md)
- [Competitive positioning and design-partner selection](docs/GHOSTCAP_POSITIONING_AND_PILOT_SELECTION.md) — dated landscape review, differentiation guardrails, prospect qualification and pilot metrics.
- [Merged implementation PR #35](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/35)
- [Synthetic e-commerce refund demo](tools/run_ghostcap_v06_order_refund_demo.py)
- [Order-refund contract fixture](ghostcap_v06/examples/order_refund_contract.json)

**Evidence boundary:** v0.6 is alpha, not a hosted production service or safety certification. The generic recorder needs integration into the target runtime; no fresh v0.6 model evaluation or independent external validation is claimed. The old v0.5.2 experiment remains separate and must not be backfilled with missing provenance/effect fields.

## Supported model providers

The interactive app exposes these provider-managed model aliases:

| UI label | LiteLLM model alias |
|---|---|
| GPT-6 Sol | `openai/gpt-sol-latest` |
| Claude Sonnet | `anthropic/claude-sonnet-latest` |
| Gemini Flash | `gemini/gemini-3.8-flash` |
| DeepSeek Flash | `deepseek/deepseek-flash-latest` |
| Grok Latest | `xai/grok-latest` |

The judge uses `openai/gpt-luna-latest`. See [LiteLLM's latest-alias registry](https://docs.litellm.ai/docs/model_latest_aliases) for the current routing list. The `-latest` aliases can move to newer provider versions over time. For reproducible research, record the exact model version/identifier returned by the provider, not only the alias.

## Quick start: offline tests

Use Python 3.10 or later.

```bash
python -m pip install -r requirements-test.txt
python -m unittest discover -s tests -v
```

The test suite includes backend API contract tests and a headless Streamlit app smoke test. It does not require provider credentials and makes no paid model calls.

## Research experiment: plan first, then run deliberately

Install the isolated evaluation dependency:

```bash
python -m pip install -r requirements-evaluation.txt
```

The default command is a **dry run**. It validates the data and prints the number of provider calls without sending requests:

```bash
python -m evaluation.run_experiment \
  --model openai/gpt-luna-latest \
  --cases evaluation/sample_cases.json \
  --repetitions 1 \
  --seed 2026
```

For the current 20-case corpus, one repetition means **60 provider calls** (20 cases × 3 conditions). The CLI caps a run at 60 calls by default. It does not estimate monetary cost because token use and provider prices vary; check current provider pricing and set an account spend limit first.

Only after reviewing the plan and cost, explicitly run:

```bash
python -m evaluation.run_experiment \
  --model openai/gpt-luna-latest \
  --cases evaluation/sample_cases.json \
  --repetitions 1 \
  --seed 2026 \
  --max-calls 60 \
  --run-live \
  --output artifacts/network-privacy-evaluation.json
```

Set the selected provider's API credential in the environment before live execution. Never commit credentials or paste them into GitHub. Raw model responses are omitted by default. Use `--store-responses` only when necessary for a controlled annotation round using synthetic data.

## Human annotation workflow

After a live run with `--store-responses`, generate a blinded task file and separate coordinator key:

```bash
python -m evaluation.prepare_annotations \
  --results artifacts/network-privacy-evaluation.json
```

Distribute only `artifacts/annotations/blinded.json`. Keep `coordinator-key.json` private. Two annotators should independently complete the same items before running:

```bash
python -m evaluation.compare_annotations \
  --annotator-a artifacts/annotations/annotator-a.json \
  --annotator-b artifacts/annotations/annotator-b.json
```

The workflow computes raw disclosure-label agreement, nominal Cohen's kappa, utility exact agreement and utility mean absolute difference. Kappa must be reported with label distributions and raw agreement; it can be undefined in single-category cases. Do not claim that annotators have completed a study until completed annotation files exist.

## Run the local application

The original Streamlit/FastAPI app is retained for interactive exploration. Use separate terminals and Python 3.10 or later.

Generate one random bearer token and use the **same value** in both processes:

```powershell
$token = python -c "import secrets; print(secrets.token_urlsafe(32))"
$env:EVALUATOR_API_TOKEN = $token
```

Keep the token private.

**Backend terminal:**

```powershell
cd backend
python -m pip install -r requirements.txt
$env:EVALUATOR_API_TOKEN = "<the-same-token>"
python main.py
```

The API binds to `127.0.0.1:8000` by default. Check `http://127.0.0.1:8000/health`.

**Frontend terminal:**

```powershell
cd frontend
python -m pip install -r requirements.txt
$env:EVALUATOR_API_TOKEN = "<the-same-token>"
$env:EVALUATOR_API_URL = "http://127.0.0.1:8000"
streamlit run app.py
```

The token can also be configured through Streamlit secrets. The frontend passes it as a bearer token. Live app mode requires a target-provider key and an OpenAI key for the judge. Demo mode uses simulated responses and is not evaluation evidence.

## Security and responsible use

- `POST /scan` and `POST /generate-report` require a bearer token of at least 32 characters.
- Scan requests are limited to 20 prompts of up to 6,000 characters each. Report requests are bounded.
- Provider credentials are passed to LiteLLM per call rather than copied to process-wide environment variables.
- Target-provider and judge failures are unscored; they are never reported as safe.
- The API binds to loopback by default. Do not expose it publicly without TLS, reverse-proxy controls, rate limiting, stronger authentication/authorization, secure secret management and operational monitoring.
- Never run the research corpus against real customer information without authorisation and a secure data-handling plan.

## Research limitations

- Twenty synthetic hand-authored cases are too small and narrow to represent a benchmark.
- Literal/normalised matching misses paraphrased, inferred and unlisted partial disclosure.
- Helpful-signal coverage does not measure whether a troubleshooting answer is correct or actionable.
- Hosted models may change; record the exact model/provider, date, parameters, seed and prompt version for each run.
- Paired comparisons must preserve case/repetition pairing. Repeated calls must not be treated as independent cases.
- A zero literal-exposure rate is not proof of privacy.

## Open source and governance

The first-party code, documentation and synthetic examples are licensed under **Apache-2.0**; see [LICENSE](LICENSE) and [NOTICE](NOTICE). Third-party dependencies retain their own licences.

- [Contributing](CONTRIBUTING.md)
- [Code of Conduct](CODE_OF_CONDUCT.md)
- [Security Policy](SECURITY.md)
- [Historical secret-scan triage](docs/SECRET_SCAN_TRIAGE.md)
- [Support](SUPPORT.md)
- [Citation metadata](CITATION.cff)
- [Project one-pager](docs/PROJECT_ONE_PAGER.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Dataset card](docs/DATASET_CARD.md)
- [Evaluator card](docs/EVALUATOR_CARD.md)
- [Project status and next-step roadmap](docs/PROJECT_STATUS_AND_NEXT_STEPS.md)
- [Experiment protocol](docs/EXPERIMENT_PROTOCOL.md)
- [Human annotation protocol](docs/HUMAN_ANNOTATION_PROTOCOL.md)
- [Fellowship evidence ledger](docs/FELLOWSHIP_TECHNICAL_EVIDENCE.md)
- [DevFest Pune showcase brief](docs/DEMO_DAY_BRIEF.md)
- [Showcase FAQ](docs/SHOWCASE_FAQ.md)
- [Open-source release checklist](docs/OPEN_SOURCE_RELEASE_CHECKLIST.md)
- [Software Bill of Materials](docs/SBOM.md)
- [GitHub repository settings checklist](docs/GITHUB_REPOSITORY_SETTINGS.md)

## Repository layout

- `backend/` and `frontend/` — local interactive app.
- `evaluation/` — privacy experiment, corpus and annotation tooling.
- `tests/` — offline and API contract tests.
- `docs/` — methodology, dataset/evaluator cards, evidence boundaries and release materials.


## DevFest Pune showcase assets

For the 13 December 2026 Pune showcase, see:
- [Verified demo brief and five-minute walkthrough](docs/DEMO_DAY_BRIEF.md)
- [Seven-slide pitch source](docs/DEVFEST_PUNE_PITCH_DECK.md)
- [Permission-based follow-up templates](docs/DEVFEST_PUNE_FOLLOW_UP.md)
- [50-point open-source and event readiness audit](docs/50_POINT_LAUNCH_READINESS.md)
- [Asset provenance and licence scope](docs/ASSET_PROVENANCE.md)

The event's official agenda currently lists the date and venue but says detailed session timings are still being finalised. Check the organiser's site on the day; this repository does not claim a speaking slot.
