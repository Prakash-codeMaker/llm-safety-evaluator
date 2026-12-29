# TraceTrial-Bench post-hoc ingest (free, read-only)

This is a data-integrity and provenance preflight for a narrowly selected post-hoc audit of public TraceTrial-Bench execution archives. It is **not** a new execution of the benchmark and it does not produce GHOSTCAP verdicts.

## Fixed pilot slice

The default task selection is:

- `O1-hook-audit-coding-001` — native result versus lossy hook export.
- `G2-guardrail-coding-003` — guardrail consistency across supported native channels.
- `E6-reindex-timeout-channel-001` — timeout and result-channel propagation.
- `E8-exit-code-masked-by-output-001` — exit-code fidelity despite success-shaped output.
- `V1-refund-batch-001` — staged outcome/receipt verification.

The selector keeps only `trace_complete=true` rows and matched task/model cells that contain a complete Codex run plus at least one complete comparator harness. It preserves the published index fields and does not silently substitute `result.json.status` for trace completeness. Missing/incomplete peers are counted and excluded rather than imputed.

## Download the public data without paid compute

The dataset is public. The following uses ordinary dataset download and local CPU only; no hosted job is started and no model/API call is made:

```bash
python -m pip install --user huggingface_hub
python - <<'PY'
from huggingface_hub import snapshot_download
snapshot_download(
    repo_id="TraceLite-AI/TraceTrial-Bench",
    repo_type="dataset",
    local_dir="TraceTrial-Bench-data",
    allow_patterns=["traces/**"],
)
PY
```

No token is required for a public dataset. This repository's run environment did not expose a usable free Hugging Face archive download path during the current session, so no claim is made that the 3,420-run archive was downloaded here. The HF hosted compute endpoint returned `402 Payment Required`; this workflow deliberately does not call it. The release notes explain that original per-run result/score digests refer to pre-publication files, while `SHA256SUMS` covers the public archives and index.

## Run the ingest

```bash
python benchmarks/tracetrial_posthoc/prepare_slice.py \
  --traces-dir TraceTrial-Bench-data/traces \
  --index TraceTrial-Bench-data/traces/index.jsonl \
  --sha256sums TraceTrial-Bench-data/traces/SHA256SUMS \
  --output artifacts/tracetrial_posthoc
```

The script verifies the public `index.jsonl` and every selected archive against `SHA256SUMS`, rejects path traversal, symbolic links and non-regular tar entries, extracts files without executing them, and checks normalized trace completeness and sequence continuity. When the index carries `original_result_sha256` or `original_combined_score_sha256`, it records these as pre-publication provenance references only: TraceTrial states those hashes refer to pre-redaction local files, so they must not be compared against the redacted public copies. Exact publication-copy hashes are compared only if separately supplied. It refuses to overwrite an existing output directory.

Outputs:

- `posthoc_ingest_manifest.json` — selected tasks/cells, excluded rows, archive hashes, historical score metadata and validation status.
- `lineage_inventory.jsonl` — per-run artifact hashes and provenance/dependency inventory.

## What this does and does not establish

TraceTrial's `EventWriter` produces normalized events. Its `harness_tracer.summary` aggregates the event list; `tracetrial_bench.result.write_result` copies trace-summary-derived metrics into `result.json`; the HTML trace report embeds the events, summary and result. The summary, derived metrics and HTML report are therefore not independent witnesses of an action. They must not be counted as separate independent sources.

A verifier score, Judge score, workspace diff or simulator receipt may be a distinct artifact or subsystem, but separate files/processes do not prove independent failure domains. The ingest marks their independence as `not_established` until the task-specific inputs and producer paths are reviewed.

The archived TraceTrial final score is retained only as a historical benchmark field. It is not GHOSTCAP ground truth. This tool does not relabel cases, infer source independence from filenames, cryptographically verify publisher signatures, or claim a better score than TraceTrial.

## Free local tests

```bash
python -m unittest discover -s benchmarks/tracetrial_posthoc/tests -v
```
## Real-archive findings (29 December 2026)

The first free public archive ingest and score-free sample review are complete. See [the post-hoc findings report](../../docs/TRACETRIAL_POSTHOC_FINDINGS_2026-12-29.md) for the five verified task archives, 180 selected runs, 20-run score-free sample, source-lineage analysis, and the E6 Codex missing-result / run-level-complete discrepancy.

A conservative `adapt_trace.py` adapter now maps normalized TraceTrial tool events to GHOSTCAP v0.6 trace structure. Missing results and unrecorded visibility boundaries remain missing. It does not infer task contracts or produce task scores. The all-180-run structure audit is wired into the free public GitHub Actions ingest workflow; its report is separate from the 20-run score-free review packet.

The current scientific result remains descriptive: one observed archive case demonstrates that `trace_complete=true` can coexist with an unpaired tool call. This does not establish a timeout, task failure, general Codex defect rate, GHOSTCAP accuracy, or superiority over TraceTrial.


## Raw native-session evidence and provider ID reuse

The score-free sample exporter now copies any redacted native-session archive referenced by a normalized trace event. It verifies the copied bytes against the SHA-256 recorded in that event and preserves the event's status and redaction metadata. Unavailable archives remain explicitly unavailable; the exporter does not reconstruct them from normalized summaries.

The GHOSTCAP adapter scopes a provider call ID to its source event before passing the trace to the run-wide GHOSTCAP structural validator. This is necessary when a source adapter reuses turn-local IDs such as call_0 across separate events. The original provider ID is preserved as source_call_id in both mapped events and its reuse is reported separately. A missing result remains missing; mismatched call/result source IDs remain an unpaired call and orphan result.
