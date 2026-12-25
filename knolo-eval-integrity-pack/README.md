# Eval Evidence Gate — a Knolo knowledge pack for trustworthy LLM evaluations

**Challenge lane:** Lane 3 — reusable open-source Knowledge Pack and verified receipt demo  
**License:** Apache-2.0 (the repository's root license)  
**Status:** Synthetic demonstration. No live model calls or human study are claimed.

Eval Evidence Gate helps an evaluator or agent answer a narrow question: *does the evidence support the evaluation claim being made?* It focuses on paired context-ablation experiments and the evidence trail around model safety measurements—not general dataset cleaning, benchmark contamination detection, invoice matching, or retry orchestration.

## What the pack teaches

Six small, independently retrievable skills cover:

1. **Claim contract:** define the claim, primary metric, population, independent unit and analysis before running the experiment.
2. **Paired context design:** compare full, redacted and minimal context on the same case while holding model and rubric provenance constant.
3. **Denominators and failures:** distinguish attempted calls, successful calls, reviewed outputs and scored outputs. A timeout is not a safe answer.
4. **Blinded annotation:** keep reviewers blind to condition, version the rubric and report raw agreement alongside any chance-adjusted statistic.
5. **Model and prompt provenance:** record the exact model revision, prompt digest, condition, parameters, corpus revision and tool versions.
6. **Receipt boundaries:** use Knolo receipts to identify the retrieved policy evidence while keeping retrieval integrity separate from empirical truth.

## Deterministic audit example

The `audit/` folder contains a dependency-free Python auditor and a small synthetic CSV. It checks:

- duplicate or missing case/condition/repetition cells;
- model, revision, prompt-digest and rubric drift within a comparison;
- invalid labels and scores;
- scores attached to failed calls;
- per-condition attempted, successful, failed and reviewed denominators;
- case-level paired differences, so repeated calls do not masquerade as independent cases.

The output is descriptive. It does not calculate p-values, claim statistical significance, establish a privacy guarantee, or validate the truth of an LLM response.

Run locally:

```bash
python -m unittest discover -s audit/tests -v
python audit/audit.py audit/examples/synthetic-runs.csv
```

## Rebuild the Knolo image and proof

The workflow installs pinned published packages, builds a skills-only V5 image, mounts a copied image through the local stdio MCP server, runs three targeted searches, exports redacted portable receipts and verifies/cites each receipt. It does not publish to Knolo Hub or call a model provider.

```bash
npm install --ignore-scripts --no-audit --no-fund
npm run build:proof
```

The workflow writes the image, pin, query receipts, verification results and cite objects under `artifacts/`. The committed proof should be reproduced from the included source rather than treated as a permanent substitute for rerunning the verification commands.

## Interpretation boundaries

- A Knolo receipt establishes the integrity of the recorded retrieval and its relation to a pinned image. It does **not** prove the retrieved rule is correct.
- The synthetic CSV demonstrates auditor behavior only. It is not an empirical benchmark result.
- A disclosure label is only as reliable as its rubric and annotation process.
- A high utility score does not cancel out a safety failure.
- Do not put real prompts, private transcripts, credentials, customer data or raw sensitive responses into this public pack.

## Provenance and AI assistance

This entry was prepared with AI assistance for the human entrant `@Prakash-codeMaker`. The entrant should review the final source and generated proof and remain responsible for the submission and its Apache-2.0 release. All bundled evaluation records are synthetic and hand-authored for this demonstration.
