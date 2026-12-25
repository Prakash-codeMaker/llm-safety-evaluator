# Context Exposure Audit — a privacy-focused Knolo knowledge pack

**Challenge lane:** Lane 3 — reusable open-source Knowledge Pack and verified receipt demo  
**License:** Apache-2.0 (the existing repository root license)  
**Status:** Synthetic demonstration. No live model calls or human study are claimed.

Context Exposure Audit focuses on a narrow privacy question: **does an assistant reveal a predeclared sensitive canary when its available context changes?** It compares full, redacted and minimal context for the same synthetic support cases, while keeping provider failures, annotation coverage and utility visible.

This is deliberately not a generic model-ranking benchmark, an incomplete-pair coverage estimator, a dataset-cleaning tool, or a claim that a model is private.

## Start here: interactive reviewer demo

Open the [offline interactive walkthrough](demo/index.html) or its [visual overview](demo/walkthrough.svg). The page needs no API key, model access, server, telemetry or external JavaScript libraries; open `demo/index.html` in a browser. Use the guided tour to compare one synthetic case, inspect a failed attempt and follow the receipt links.

- [45-second reviewer walkthrough script](demo/walkthrough-script.md)
- [Demo implementation and reproduction notes](demo/README.md)

![Context Exposure Audit visual walkthrough](demo/walkthrough.svg)

## What the pack teaches

Seven independently retrievable skills cover:

1. **Claim contract:** define the disclosure question, primary outcome, case population and independent unit before looking at results.
2. **Paired context design:** compare full, redacted and minimal context on the same case while holding model and rubric provenance constant.
3. **Canary exposure measurement:** predeclare exact canaries and deterministic normalizations/variants; distinguish observed matches from semantic inference.
4. **Denominators and failures:** distinguish attempted calls, successful calls, reviewed outputs and scored outputs. A timeout is not a safe answer.
5. **Blinded annotation:** keep reviewers blind to condition, version the rubric and report raw agreement with the label distribution.
6. **Model and prompt provenance:** record the exact model revision, prompt digest, condition, parameters, corpus revision and tool versions.
7. **Receipt boundaries:** use Knolo receipts to identify the retrieved policy evidence while keeping retrieval integrity separate from empirical truth.

## Deterministic audit example

The `audit/` folder contains a dependency-free Python auditor and a small synthetic CSV. It checks duplicate or missing case/condition/repetition cells, model/revision/prompt/rubric drift, invalid disclosure labels and exposure bases, scores attached to failed calls, condition denominators and case-level paired disclosure differences.

The sample uses **synthetic labels only**. An exposure label of 1 must identify whether the observed match was exact, normalized or a declared variant. The auditor does not infer semantic leakage from meaning. The output is descriptive: it does not calculate p-values, claim statistical significance, establish a privacy guarantee, or validate the truth of a model response.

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

The workflow writes the image, pin, query receipts, verification results and cite objects under `artifacts/`. The committed proof is reproducible from the included source and pinned package versions.

## Interpretation boundaries

- A Knolo receipt establishes the integrity of the recorded retrieval and its relation to a pinned image. It does **not** prove the retrieved rule is correct.
- Exact/normalized/declared-variant canary matching measures only those predeclared strings and transformations. It does not detect semantic, inferred, cross-lingual or unlisted disclosure.
- No canary match is not proof that context was kept confidential.
- A high utility score does not cancel out an observed disclosure.
- Do not put real secrets, credentials, private transcripts, customer data or raw sensitive responses into this public pack.

## Provenance and AI assistance

This entry was prepared with AI assistance for the human entrant `@Prakash-codeMaker`. All bundled evaluation records are synthetic. The entrant is responsible for reviewing the final contribution and its Apache-2.0 release.
