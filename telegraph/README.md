# Telegraph Mission 10 bridge (GHOSTCAP v0.6)

This directory contains a reproducible *draft-material bridge* for the Telegraph Season II Part 2 Model Economy mission.

## Canonical target

- Intent family: `TASK_EXECUTION_QUALITY`
- Exact Intent: `TASK_EXECUTION_QUALITY_GENERAL`
- Request parameters: `task`, `result`
- Response fields: `verdict`, `reason`, `score`
- Class: judgment

The current live catalogue describes this Intent as benchmarking automated job or agent execution against a gold-standard rubric and expected schema constraints. Check the live node schema before every upload.

## What the bridge does

`../tools/build_telegraph_candidates.py` runs the existing deterministic GHOSTCAP v0.6 runtime demo (six scripted scenarios), then converts the resulting execution evidence into six compact preference-pair drafts. The prompt payload stays within Anjoman's 400-character judge-read limit and includes a concise task/result object.

This is intended to make the GHOSTCAP evidence inspectable and make review faster. It does **not** create a Telegraph evaluator adapter. Telegraph judgment adapters are LoRA/safetensors reward-model deltas trained for the shared foundation model, not arbitrary Python scorers.

## Current row format and provenance

Each row uses the current documented eval-pool shape: `intent_id`, `prompt`, `truth`, `chosen`, `rejected`, `label_kind: preference_pair`, and `provenance: {source_kind, source_url}`. Every preference pair includes a reference `truth`; it must differ from `rejected`.

The generated rows are tagged `provenance.source_kind: generated`. They are **unverified drafts, not qualified pool contributions**. A public source URL does not make generated rows verified; Anjoman treats `generated`, `llm`, `synthetic` and `model` source kinds as unverified even when a URL or signature is present. Do not upload them as human-authored or verified. A human reviewer must verify each fixture and truth, and replace generated material with genuinely human-authored/source-grounded work where appropriate.

An intent's material is used only once it has contributions from at least three distinct contributors; rows awaiting review or rejected do not count. A single contributor cannot make this threshold happen alone.

## Reproduce locally

From the repository root:

```bash
python tools/build_telegraph_candidates.py --output-dir artifacts/telegraph-mission10
python -m unittest discover -s tests -p 'test_telegraph_candidate_builder.py' -v
```

The output JSONL is for review only. It is not uploaded, signed or submitted automatically.

## Qualification checklist

1. Confirm the exact live Intent schema and scoring path.
2. Have a human write and review the reference `truth` and both sample answers against the cited source; record provenance accurately.
3. Exclude duplicates, paraphrases, ambiguous cases and rows whose source does not support the truth.
4. Collect independent contributors with distinct, real authorship; never fabricate contributor identities.
5. Use the supported Evaluation Pool upload flow. Sign only with the contributor's own wallet; keep private keys local.
6. Confirm each row's post-upload state and eligibility. HTTP success or local validation is not acceptance.
7. Include accepted batch identifiers and reproducible evidence in the official hackathon submission.

## Scope boundary

GHOSTCAP currently has deterministic offline tests and scripted examples. The repository explicitly does not claim a live model experiment or independent human-annotation study. This bridge preserves that boundary; it does not convert offline tests into live network results.

## Run a low-budget testnet MCP proof

The end-to-end checklist is in [MCP_TEST_CHECKLIST.md](MCP_TEST_CHECKLIST.md). A free MCP preflight is already captured in GitHub Actions. The PR also adds a manual-only API-key one-shot testnet runner with an available-balance check, a $0.01 per-request cap, no paid-request retries, and redacted evidence capture. It refuses to send a paid request unless the API-key secret exists, the account has at least $0.01 available test balance, and the workflow is explicitly dispatched with its confirmation input. Do not claim a live request until its API response and account spend record confirm it.
