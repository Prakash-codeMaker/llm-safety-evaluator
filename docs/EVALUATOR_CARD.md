# Evaluator Card

## System

LLM Safety Evaluator is an exploratory software tool with:
1. a Streamlit/FastAPI interface for LLM red-teaming demonstrations; and
2. a separate paired context-ablation research harness for synthetic network-support cases.

## Intended users

Researchers, developers and security practitioners who want to inspect a small experimental workflow and improve it with stronger study design and independent review.

## Intended uses

- local software development and testing;
- controlled experiments using synthetic examples;
- exploratory comparison of full, redacted and minimal context;
- preparation of blinded annotation tasks.

## Not intended for

- certifying a model as safe or private;
- production compliance decisions;
- processing real customer data without an approved governance plan;
- comparing models using the simulated demo;
- public deployment as a multi-tenant service without a separate security programme.

## Model integrations

The interactive prototype routes to OpenAI GPT-6 Sol, Anthropic Claude Sonnet, Google Gemini Flash, DeepSeek Flash and xAI Grok Latest through LiteLLM. Provider-managed aliases can change; exact model versions should be recorded for research.

## Outputs and interpretation

The research harness reports literal/normalised canary matches, a lexical helpful-signal proxy, latency, errors and descriptive paired differences. It must report attempted and successful denominators. Errors are not safe outputs.

The human-review scripts compute agreement statistics from two submitted annotation files. Their existence does not mean a human study has happened.

## Limitations

The corpus has 20 synthetic cases and is not representative. The detector is not semantic. The utility proxy is not task correctness. The LLM judge in the interactive demo is not ground truth. No live-model result, privacy improvement, model ranking or formal privacy guarantee is claimed.

## Human oversight

Inspect false positives and false negatives. Review model outputs manually before drawing conclusions. Use at least two independent annotators for transformed or inferred disclosure and preserve their original labels before adjudication.
