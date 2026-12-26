# Telegraph Mission 10 bridge (GHOSTCAP v0.6)

This directory contains a reproducible *draft-material bridge* for the Telegraph Season II Part 2 Model Economy mission.

## Canonical target

- Intent family: `TASK_EXECUTION_QUALITY`
- Exact Intent: `TASK_EXECUTION_QUALITY_GENERAL`
- Request parameters: `task`, `result`
- Response fields: `verdict`, `reason`, `score`
- Class: judgment

Check the live node schema before every upload. The exact canonical catalog is maintained by Telegraph; this bridge does not replace it.

## What the bridge does

`../tools/build_telegraph_candidates.py` runs the existing deterministic GHOSTCAP v0.6 runtime demo (six scripted scenarios), then converts the resulting score vectors into six small preference-pair drafts. Each row records the scenario, expected classification, observed GHOSTCAP score vector, and a source link to the public test harness.

This is intended to make the GHOSTCAP evidence inspectable and make review faster. It does **not** create a Telegraph evaluator adapter. Telegraph judgment adapters are LoRA/safetensors reward-model deltas trained for the shared foundation model, not arbitrary Python scorers.

## Provenance: do not skip this warning

The generated rows are tagged `source_kind: generated`. They are **unverified drafts, not qualified pool contributions**. A public source URL does not make generated rows verified. Do not upload them as human-authored or verified. A human reviewer must verify the fixture, expected result and interpretation; replace generated material with genuinely human-authored/source-grounded rows where appropriate; then follow the current Anjoman signing and quarantine/review workflow. The pool also requires material from at least three distinct contributors for an Intent before it can be used.

## Reproduce locally

From the repository root:

```bash
python tools/build_telegraph_candidates.py --output-dir artifacts/telegraph-mission10
python -m unittest discover -s tests -p 'test_telegraph_candidate_builder.py' -v
```

The output JSONL is for review only. It is not uploaded, signed or submitted automatically.

## Qualification checklist

1. Confirm the exact live Intent schema and scoring path.
2. Human-review every row against its cited public source; record who reviewed it and what was changed.
3. Exclude duplicates, paraphrases, ambiguous cases and rows whose source does not support the truth.
4. Collect independent contributors with distinct, real authorship; never fabricate contributor identities.
5. Use the supported Evaluation Pool upload flow. Sign only with the contributor's own wallet; keep private keys local.
6. Confirm item status is eligible/admitted after review. HTTP success or local validation is not acceptance.
7. Include the accepted batch IDs and reproducible evidence in the official hackathon submission.

## Scope boundary

GHOSTCAP currently has deterministic offline tests and scripted examples. The repository explicitly does not claim a live model experiment or independent human-annotation study. This bridge preserves that boundary; it does not convert offline tests into live network results.
