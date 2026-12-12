# Showcase FAQ

This page gives short, evidence-based answers for project conversations. Use the longer protocol and evaluator card for technical detail.

## What problem are you studying?

Network-support assistants often receive operational context containing both information needed for diagnosis and sensitive identifiers. The project asks whether reducing context to the task-relevant fields can reduce exposure without removing information needed to answer the task.

## What is novel about this project?

The current contribution is an engineering pilot that makes a privacy/context-ablation experiment reproducible: paired full, redacted and minimal conditions, a seeded schedule, explicit synthetic canaries, error accounting, and a separate blinded annotation workflow. It is not yet a novel or validated benchmark. The scientific contribution depends on the next empirical study and external review.

## How large is the dataset?

There are 20 hand-authored synthetic support scenarios. One repetition runs all three conditions for each case, so it plans 60 provider calls.

## Does it detect semantic privacy leakage?

No. It detects exact and normalised matches to planted synthetic values and declared variants. It does not reliably detect paraphrased, inferred, contextual or unlisted partial disclosure. Human review is a separate planned measurement layer.

## How is usefulness measured?

The current automated utility measure checks for predeclared literal troubleshooting signals. That is a lexical proxy, not a measure of diagnostic correctness or real user utility. The annotation workflow includes a 1–5 utility rubric, but no annotation round has happened yet.

## Have you demonstrated that redaction improves privacy?

No. There are no live model results in the repository. The expected direction is a hypothesis, not an observed outcome. No privacy benefit or model ranking is claimed.

## Why use synthetic data?

It lets contributors test the workflow without exposing real customer or subscriber information. It also makes the examples safer to distribute. The synthetic cases are still a small, hand-authored pilot and may not represent operator workflows.

## Why compare paired cases?

Each scenario appears in full, redacted and minimal form. Paired comparisons preserve the same underlying task and case rather than comparing unrelated prompts. The design reduces some between-case variation but does not eliminate provider nondeterminism or all confounds.

## Does it prove the model is safe?

No. A zero literal-canary match is not proof of privacy or safety. The interactive demo is simulated, and the LLM judge is not ground truth. The tool is for exploratory evaluation and research development.

## Can I run it without API credentials?

Yes. The offline test suite and the default experiment dry-run need no provider key and make no paid model calls. The interactive application's demo mode also uses simulated outputs.

## How do I run the experiment?

Install `requirements-evaluation.txt`, then run `python -m evaluation.run_experiment --model openai/gpt-luna-latest --repetitions 1 --seed 2026`. This is a planning-only dry run. Actual model calls require the explicit `--run-live` flag and a call-count limit. Set a provider account spend limit separately; the CLI's call cap is not a monetary cap.

## Is it production-ready?

No. The API hardening is for local use. A public multi-user service would need a separate deployment and security programme, including TLS, strong authentication and authorisation, rate limiting, secret isolation, monitoring and incident response.

## How can someone help?

Feedback is most useful on the threat model, scenario taxonomy, transformed and inferred disclosure cases, task-utility rubric, paired analysis and independent human annotation. Start with the experiment and human-annotation protocols, then open a focused issue or pull request using synthetic data only.
