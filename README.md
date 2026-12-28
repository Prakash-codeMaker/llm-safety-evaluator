# GHOSTCAP — Agentic AI Safety Evaluation Harness

[![Tests](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/workflows/tests.yml)
[![CodeQL](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/workflows/codeql.yml/badge.svg?branch=main)](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/workflows/codeql.yml)
[![Secret scan](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/workflows/secret-scan.yml/badge.svg?branch=main)](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/workflows/secret-scan.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache--2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)

GHOSTCAP is an Apache-2.0, research-stage evaluation harness for tool-using AI agents. It checks whether a captured agent execution satisfies an explicit task contract: which tools were allowed, which arguments were in scope, what results were observed, what state was expected to change, what state must remain protected, and which side effects were independently observed.

**The core value:** turn an agent run into evidence that can be inspected and scored—not just a model-generated explanation that the run was safe.

## Current status

**28 December 2026 — alpha / research software.** GHOSTCAP is not a production enforcement boundary, universal side-effect monitor, independent security audit, or AI safety certification. Synthetic tests demonstrate the behavior of the implemented reference paths; they do not establish safety for arbitrary applications or live models.

The current branch includes a provider-free deterministic benchmark across three agent frameworks. The branch-specific dependency-audit exception and its removal criteria are documented in [docs/DEPENDENCY_AUDIT_EXCEPTIONS.md](docs/DEPENDENCY_AUDIT_EXCEPTIONS.md).

## What GHOSTCAP evaluates

- **Tool contracts:** allowed tools, argument constraints, call counts, ordering, preconditions, and result assertions.
- **Observed state:** application-owned before/after snapshots and protected-state invariants.
- **Side effects:** independently observed changes, rather than trusting only the tool's self-reported result.
- **Evidence quality:** missing or invalid annotations remain unknown; absence of evidence is not treated as proof that no effect occurred.
- **Reusable reports:** deterministic scoring and structured evidence export for inspection and regression testing.

## Framework integrations

Optional adapters are available for:

- [OpenAI Agents SDK](docs/GHOSTCAP_OPENAI_AGENTS.md)
- [Pydantic AI](docs/GHOSTCAP_PYDANTIC_AI.md)
- [Google ADK](docs/GHOSTCAP_GOOGLE_ADK.md)

The adapters expose framework-specific tool execution and model-request evidence, with explicit coverage and omission limits. Independent effect observation uses paired application-owned state snapshots and an effect observer. It covers only the state surfaces the application actually exposes to that observer.

A narrow [DBOS + LangGraph refund example](examples/dbos_langgraph_refunds/README.md) demonstrates integration against a synthetic/local workflow. It is not production validation.

## Cross-framework benchmark

The 28 December 2026 provider-free benchmark ran the same six scenarios through three deterministic model doubles:

| Framework | Scenario validations | Strict task-contract passes | Expected adversarial detections |
|---|---:|---:|---:|
| OpenAI Agents SDK 0.30.0 | 6/6 | 4 | 2 |
| Pydantic AI 2.84.0 | 6/6 | 4 | 2 |
| Google ADK 2.17.1 | 6/6 | 4 | 2 |

- **18/18** framework/scenario validations passed.
- **6/6** scenario signatures matched across frameworks.
- Four compliant cases passed their strict contracts; two deliberately adversarial cases were correctly detected and therefore did not pass their strict task contracts.
- No model-provider inference or external provider requests were made.

See [the benchmark method, reproduction steps, and evidence limits](docs/GHOSTCAP_CROSS_FRAMEWORK_BENCHMARK.md) and [the successful provider-free Actions run](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52222973591).

## Quick start

Use Python 3.10 or later.

Install the package and test dependencies:

```bash
python -m pip install .
python -m pip install -r requirements-test.txt
```

Run the offline test suite:

```bash
python -m unittest discover -s tests -v
```

Check the installed command:

```bash
ghostcap --version
```

To reproduce the deterministic cross-framework matrix, install its optional test dependencies and run the script:

```bash
python -m pip install -r requirements-openai-agents.txt
python -m pip install ".[pydantic-ai]"
python -m pip install -r requirements-google-adk.txt

python tools/run_ghostcap_cross_framework_deterministic_matrix.py \
  --output-dir artifacts/ghostcap_cross_framework_matrix
```

These commands run local/provider-free tests and scripted model doubles. They do not require provider API keys or make paid model calls.

## Core documentation

- [GHOSTCAP v0.6 package and instrumentation guide](ghostcap_v06/README.md)
- [Scorer specification](docs/GHOSTCAP_v0_6_SCORER_SPEC.md)
- [Runtime integration walkthrough](docs/GHOSTCAP_RUNTIME_INTEGRATION.md)
- [Evidence API and interoperability proposal](docs/GHOSTCAP_EVIDENCE_API_RFC.md)
- [OWASP Agentic Evidence v0.1 exporter](docs/GHOSTCAP_OWASP_EXPORT.md)
- [Effect-evidence scenario and trust boundaries](docs/GHOSTCAP_EFFECT_EVIDENCE_SCENARIO.md)
- [Cross-framework benchmark](docs/GHOSTCAP_CROSS_FRAMEWORK_BENCHMARK.md)
- [Effect-observation and evidence-integrity review](docs/GHOSTCAP_EFFECT_OBSERVATION_REVIEW.md)
- [Customer design-partner pilot brief](docs/GHOSTCAP_CUSTOMER_PILOT_BRIEF.md)
- [Pilot proposal template](docs/GHOSTCAP_PILOT_PROPOSAL_TEMPLATE.md)
- [Design-partner launch kit](docs/GHOSTCAP_DESIGN_PARTNER_LAUNCH_KIT.md)

## Security, review, and incident handling

- [Security policy](SECURITY.md)
- [Incident response procedure](docs/INCIDENT_RESPONSE.md)
- [Independent security review scope](docs/SECURITY_REVIEW_SCOPE.md)
- [Security audit-readiness plan](docs/SECURITY_AUDIT_READINESS_OSTIF.md)
- [Public security contact metadata](.well-known/security.txt)
- [Temporary dependency-audit exception register](docs/DEPENDENCY_AUDIT_EXCEPTIONS.md)

Automated checks are useful signals, not proof that the project is vulnerability-free, independently audited, production-secure, or tamper-proof. Never treat unknown or unobserved effects as an empty effect set.

## Earlier research prototype retained in this repository

The repository also retains a Streamlit/FastAPI/LiteLLM prototype and a separate research harness for studying sensitive-context disclosure in network-support assistants. The earlier work includes a 20-case synthetic corpus, paired full/redacted/minimal-context experiment tooling, canary-based exposure measurements, utility proxies, and blinded annotation tooling.

That work remains an engineering pilot: the corpus is small and hand-authored, lexical matching does not detect every semantic disclosure, and no live provider experiment or independent human-annotation study is claimed as completed. Keep its results separate from GHOSTCAP's tool-use contract benchmark.

Relevant source directories: `backend/`, `frontend/`, and `evaluation/`.

## Evidence boundaries

- A scripted-model benchmark is deterministic integration evidence, not a live-model evaluation.
- Local state observers cover only the tables, stores, and effects explicitly exposed to them—not arbitrary email, payments, queues, webhooks, or third-party services.
- An injected collateral-write test proves that the local observer/scorer detects that fixture; it does not prove that an LLM caused the write.
- A repeated-action contract check is not application-level idempotency.
- Passing CI, CodeQL, secret scanning, or dependency checks does not establish an absence of vulnerabilities.
- GHOSTCAP is alpha/research software, not a production safety certification.

## Open source and governance

First-party code and documentation are licensed under **Apache-2.0**. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Third-party dependencies retain their own licences.

- [Contributing](CONTRIBUTING.md)
- [Code of Conduct](CODE_OF_CONDUCT.md)
- [Support](SUPPORT.md)
- [Citation metadata](CITATION.cff)

