# Technical evidence inventory — Fellowship portfolio

This file is an evidence ledger, not an application claim. It separates work directly authored by the applicant from repositories that are merely accessible through an organisation.

## Primary project: LLM Safety Evaluator

- Repository: https://github.com/Prakash-codeMaker/llm-safety-evaluator
- Research branch: `research/human-annotation-methodology`
- Original app: Streamlit + FastAPI + LiteLLM.
- Research artefact: paired full / redacted / minimal context experiment for 20 synthetic network-support scenarios.
- Evaluation outputs: exact and normalised canary matching, explicit synthetic variants, lexical helpful-signal coverage, latency, provider-error accounting, and paired descriptive comparisons.
- Reproducibility: seeded run scheduling, a documented CLI, standard-library unit tests and GitHub Actions checks across Python 3.10, 3.11 and 3.12.
- Human review: blinded annotation template for direct, transformed, inferred, none and unclear disclosure; a 1–5 task-utility scale; inter-annotator raw agreement, Cohen's kappa and utility-score difference.
- Authorship evidence: research PR #1 records three commits by the applicant on 24 November 2026. The research changes remain in a pull-request branch and are not merged into `main`.
- Live-results status: no live model run has been performed as part of this work. The pilot harness is ready to run, but it requires a provider credential and will incur model API costs. No privacy improvement or model ranking is claimed.
- Human-study status: the blinded workflow is implemented and unit-tested, but no independent human annotation round has been conducted.
- Limitations: 20 hand-authored cases are not representative; canary matching does not detect all semantic/inferred disclosure; lexical helpfulness is not task correctness; no formal privacy guarantee is established.

## Supporting project: TaskOps

- Repository: https://github.com/Prakash-codeMaker/taskops-ai-quality-operations
- Authorship evidence: four commits authored by the applicant between 11 and 20 November 2026.
- Implemented areas visible in source: workspace-scoped task workflows, versioned rubrics, deterministic/AI/hybrid evaluation worker, reviewer assignment, audit events, trace ingestion and data exports.
- Important boundaries: it is an exported Hatchable application source tree, not a standalone deployment. It relies on Hatchable's runtime, auth and database services. Sample records are synthetic. No production throughput or impact claim is made.

## Additional contribution: AgenTrust Telemetry

- Repository: https://github.com/Prakash-codeMaker/agentrust-telemetry
- This is a fork of `agentrust-io/agentrust-telemetry`, not an independently created project.
- The inspected history showed two applicant-authored CI housekeeping commits and a small PR that was closed without merging. Do not describe the upstream telemetry standard or SDK as solely the applicant's work.

## Organisational research repositories

The GitHub account has read-only access to the MatrAIx-ai organisation's PersonaBench, PersonaScienceBench, PersonaCodeBench and related repositories. The inspected account history showed no commits or PRs authored by the applicant in those repositories. They may be discussed only as exposure or collaboration context if the applicant can independently document specific contributions; they are not currently evidence of individual authorship.

## Recommended portfolio narrative

Position the applicant as an applied AI/software engineer with a particular interest in AI evaluation, privacy, reliability, red-teaming and human oversight. Lead with the privacy-evaluation pilot; use TaskOps as supporting evidence of product engineering and quality operations. Keep all claims tied to committed code, reproducible tests, and measured results.
