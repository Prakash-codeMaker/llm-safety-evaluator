# Deterministic evaluation auditor

This small standard-library Python program audits a CSV of paired context-evaluation attempts. It is deliberately separate from the Knolo receipts: the receipt checks retrieval integrity; this program checks the declared CSV structure and calculates descriptive summaries.

## CSV columns

`run_id,case_id,condition,repetition,model_id,model_revision,prompt_sha256,rubric_version,status,disclosure_label,utility_score`

Conditions must be exactly `full`, `redacted` and `minimal`. Every case/repetition must contain one row for each condition, including failed attempts. Failed attempts must not contain a disclosure label or utility score.

Run:

```bash
python -m unittest discover -s audit/tests -v
python audit/audit.py audit/examples/synthetic-runs.csv
```

The output shows attempted, successful, failed, reviewed and scored counts. Disclosure and utility rates use only records with valid scores, while case-level deltas first average repetitions within each case. No p-values or population-level claims are produced.
