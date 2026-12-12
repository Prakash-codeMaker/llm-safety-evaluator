# LLM Safety Evaluator — Project One-Pager

## The problem

Network-support assistants may receive a large operational context containing both diagnostic information and sensitive identifiers. Providing more context than a task requires can create unnecessary exposure, while removing too much context may reduce the assistant's ability to help.

## The idea

A small, reproducible experiment compares three ways of presenting the same synthetic support case to a language model:

1. full context;
2. context with declared sensitive fields redacted; and
3. minimal task-scoped context.

The design preserves case-level pairing and uses a recorded random seed.

## What is implemented

- 20 synthetic network-support scenarios;
- one-repetition schedule of 60 provider calls;
- exact and normalised canary matching with explicitly listed variants;
- latency and provider-error accounting;
- descriptive paired comparisons;
- a separate blinded human annotation workflow;
- local API authentication and explicit unscored states for failed target/judge calls;
- GitHub Actions tests and CodeQL/dependency-monitoring configuration.

## Current integrations

The interactive prototype offers provider-managed OpenAI, Anthropic, Gemini, DeepSeek and xAI model aliases through LiteLLM. The model list is maintained in `backend/evaluator.py`; provider availability and access should be verified before live calls.

## What is not yet known

No live model experiment or independent human annotation study has been completed. The corpus is a pilot, the automated detector is not semantic, and the lexical utility proxy is not task accuracy. The software does not prove a privacy guarantee.

## What feedback would help

- How should the scenario taxonomy reflect real network-support workflows without exposing customer data?
- Which privacy threat model and semantic disclosure categories should be prioritised?
- What is a defensible task-utility rubric?
- Which paired statistical analysis and sample-size strategy would be appropriate?
- Who might collaborate on an independent annotation or study-design review?

## Repositories and documents

- Code: https://github.com/Prakash-codeMaker/llm-safety-evaluator
- Research protocol: `docs/EXPERIMENT_PROTOCOL.md`
- Dataset card: `docs/DATASET_CARD.md`
- Evaluator card: `docs/EVALUATOR_CARD.md`
- Roadmap: `docs/PROJECT_STATUS_AND_NEXT_STEPS.md`
