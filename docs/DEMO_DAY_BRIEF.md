# DevFest Pune 2026 — Showcase Brief

**Target event:** DevFest Pune 2026, Sunday 13 December 2026, 9:00 AM–5:00 PM, JW Marriott Hotel Pune. Confirm registration and entry requirements through the official event page before travelling.

## 30-second introduction

"I am building an open-source LLM evaluation prototype focused on a practical privacy question: when a support assistant needs operational context, does it need every field? The research harness compares full, redacted and minimal context on synthetic network-support cases. It measures literal sensitive-value exposure and a simple utility proxy, and includes a blinded human-review workflow. The code and offline tests are public; live results and independent annotations are still the next stage."

## 90-second project explanation

"Many LLM applications pass a long context window to the model because it is convenient. That context can mix details needed to solve a task with information that should not be repeated. We want to study the privacy–utility trade-off rather than simply label a model safe or unsafe.

This repository contains a paired experiment with 20 synthetic network-support scenarios. Each case is tested under full, redacted and minimal context, with a seeded schedule. The harness checks exact and normalised matches to planted canaries, records provider errors and latency, and compares the paired conditions. It does not pretend to understand semantic leakage. A second workflow prepares blinded tasks so two people can independently assess direct, transformed or inferred disclosure and rate task utility.

The implementation, offline tests and local API safeguards are merged. The next research milestone is a carefully budgeted live run, independent annotation and external review of the methodology."

## Current model integrations

The app currently exposes GPT-6 Sol, Claude Sonnet, Gemini Flash, DeepSeek Flash and Grok Latest through LiteLLM. The judge uses GPT-Luna. These are provider-managed aliases; live availability and account access must be verified by the presenter before any provider call. The demo itself does not need credentials.

## Five-minute demo sequence

1. **Show the repository and README** — point out the licence, contribution guide, security policy, dataset card and evaluator card once this release PR is merged.
2. **Show the 20-case corpus** — explain that all records are synthetic.
3. **Run the offline tests** — `python -m pip install -r requirements-test.txt`, then `python -m unittest discover -s tests -v`.
4. **Run a no-cost experiment plan** — `python -m pip install -r requirements-evaluation.txt`, then `python -m evaluation.run_experiment --model openai/gpt-luna-latest --repetitions 1 --seed 2026`. This is a dry run and should display 60 planned calls without making provider requests.
5. **Show the annotation protocol** — explain how the coordinator key is kept separate from the annotator file.
6. **Close with limitations and an ask** — seek feedback on threat modelling, dataset coverage, semantic leakage categories, utility evaluation and independent annotation.

## Demo safety rules

- Do not show real API keys, personal data, production tickets or customer logs.
- Do not run a paid live experiment on stage.
- Do not present simulated demo responses as live model outputs.
- Do not claim that the prototype has demonstrated a privacy improvement or is production-secure.
- If the network is unreliable, use screenshots of the repository and the documented output from tests, not fabricated experiment results.

## Questions to ask potential collaborators

- What realistic support workflows could be represented with synthetic data?
- Which transformed/inferred disclosure cases are missing?
- Which utility rubric would practitioners trust?
- Would anyone review the protocol or participate in an independent annotation pilot?
