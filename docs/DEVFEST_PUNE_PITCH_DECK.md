# DevFest Pune — Pitch Deck Source

This Markdown file is the editable source for a short, evidence-first showcase deck. Each numbered section is one slide. Keep the deck to 5–7 minutes and retain the limitation statements.

## Slide 1 — Context minimisation for safer AI support

**LLM Safety Evaluator**  
An open-source research pilot for testing whether support assistants need every field in their context.

**Say:** "We're investigating a narrow, practical question: can an assistant solve a support task without seeing or repeating unnecessary sensitive information?"

## Slide 2 — The problem

Support context can mix:
- diagnostic facts needed to solve the task;
- identifiers and contact details that should not be repeated; and
- untrusted text embedded in tickets or operational records.

Sending everything is convenient but expands exposure. Removing too much can reduce utility.

**Say:** "This is a privacy–utility trade-off, not a binary model leaderboard."

## Slide 3 — The experiment

For each of 20 synthetic network-support cases, the harness compares:
1. Full context.
2. Redacted context.
3. Minimal task-scoped context.

A seeded schedule preserves paired case comparisons. One repetition plans 60 provider calls.

**Say:** "The comparison holds the underlying scenario constant and changes which context fields are supplied."

## Slide 4 — What is measured

- Exact and normalised matches to synthetic sensitive canaries.
- Predeclared helpful-signal coverage (a lexical proxy).
- Latency and provider errors.
- Descriptive paired differences, with errors excluded from success denominators.

**Say:** "The detector is not semantic, and helpful-signal coverage is not answer correctness."

## Slide 5 — Human review and safeguards

- Blinded task preparation and separate coordinator key.
- Disclosure categories: none, direct, transformed, inferred, unclear.
- Task-utility rubric: 1–5.
- Agreement calculations for two independent annotators.
- Local API authentication, request bounds and explicit unscored errors.

**Say:** "The workflow exists and is tested; the independent annotation study has not yet happened."

## Slide 6 — Evidence today

**Implemented:** public Apache-2.0 repository, 20 synthetic cases, offline/API/UI tests, three-version CI, CodeQL, Gitleaks and dependency audit.

**Not yet demonstrated:** live-model outcomes, privacy improvement, external validation, completed human annotation, production deployment.

**Say:** "We are being explicit about what is built versus what remains to be measured."

## Slide 7 — The collaboration ask

We are looking for:
- a researcher to critique the threat model and paired analysis;
- network-support practitioners to help design realistic synthetic cases;
- two independent annotators for a small blinded pilot; and
- open-source contributors interested in AI evaluation and privacy.

**Say:** "A strong next step is not more features; it is a carefully designed empirical study."

## Presenter rules

- Do not claim a benchmark, privacy reduction, semantic detection or completed human study.
- Do not use the randomised demo output as a model result.
- Do not run paid provider calls on stage.
- Show the GitHub Actions results only from the real run page.
- Use the one-pager and FAQ as takeaways.
