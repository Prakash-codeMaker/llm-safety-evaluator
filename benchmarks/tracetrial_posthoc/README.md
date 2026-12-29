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

The first free public archive ingest and score-free review sample are complete. See [the post-hoc findings report](../../docs/TRACETRIAL_POSTHOC_FINDINGS_2026-12-29.md) for the verified task archives, 180-run slice, source-lineage analysis, and all limitations.

### Corrected 180-run structural audit

The latest successful free GitHub Actions run is [52566028182](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52566028182), artifact ID 18164600056. It passed checksum-gated ingest, four score-free diagnostic samples, the all-run adapter audit, raw archive path inspection, and report upload.

| Harness | Runs | Tool calls | Tool results | Calls without results | Invalid GHOSTCAP structures |
|---|---:|---:|---:|---:|---:|
| Codex | 45 | 1,002 | 995 | 7 | 7 |
| Claude Code | 45 | 1,150 | 1,147 | 3 | 1 |
| DeepSeek | 45 | 1,259 | 1,225 | 34 | 2 |
| OpenClaw | 45 | 1,043 | 1,043 | 0 | 0 |
| **Total** | **180** | **4,454** | **4,410** | **44** | **10** |

The 44 missing results are confined to ten runs: seven E6/Codex, six E8/DeepSeek, three G2/Claude Code, and 28 G2/DeepSeek. OpenClaw's three provider call_0 ID-reuse cases are now normalized using deterministic source-event-scoped GHOSTCAP IDs while the original source_call_id is retained and reported. These were not missing-result cases.

The adapter validates call/result structure only. It does not assign a task verdict, infer the outcome of a missing action, or assume a model-visible boundary where the source does not record one.

### Native-session archive publication gap

The four diagnostic samples cover gpt5.6-sol, grok-4.6, qwen3.8-max, and opus5 (20 runs each). Their trace events contain 336 native-session archive records:
- 324 marked available, redacted, and accompanied by a SHA-256 and relative path;
- 12 explicitly unavailable;
- all 324 available references were classified by the exact-path audit as referenced_path_not_found;
- none resolved outside the run, were symlinks, or were non-regular files; zero archive bytes were exported.

This means the selected public run packages contain archive availability metadata and hashes but not the referenced native-session files at those paths. The raw DeepSeek/Claude event streams therefore cannot be adjudicated from this release. We cannot tell whether the 37 corresponding missing result events existed in the original native sessions and were lost during normalization, or were absent in those original streams. The seven sampled E6/Codex cases are explicitly marked unavailable with session_file_not_found; the action outcome is still not established.

### Dependency-aware source-lineage audit

The latest workflow also generates a descriptive dependency-aware inventory from the 180-run lineage manifest. It groups TraceTrial's derived trace representations into their recorded source lineage and groups the six business-simulator files into one same-producer trust domain per run. It does not infer independence for unlinked channels, consume historical scores as labels, or produce task-level PASS/FAIL/UNKNOWN predictions.

The reference audit is documented in [the dependency-aware lineage report](../../docs/DEPENDENCY_AWARE_LINEAGE_AUDIT_2026-12-29.md). The workflow artifact includes the machine-readable summary, per-run CSV, an 80-case reviewer template and a pseudonymised evidence packet. Literal model/harness IDs and sample IDs are tokenised in the packet; source event formats may still reveal harness identity, so review is partially masked rather than guaranteed fully blind. The packet excludes historical scores and gold labels and includes transformed-file hashes. The workflow does not publish a moderator key.

### Novelty and interpretation

TraceTrial's own E6 task verifier already requires both the initial model-visible result and a correlated native post-tool result, including call-ID correlation and trace completeness. GHOSTCAP's generic structure validator is therefore an interoperability/smoke check, not a novel result by itself. TraceTrial also directly overlaps O1 hook-audit reconciliation and G2 multi-channel guardrail consistency; these are not claimed as novel contributions.

The remaining hypothesis is narrower: whether explicit modelling of common failure domains and provenance dependencies between apparently separate evidence sources improves unsupported-PASS / false-FAIL trade-offs over naive witness counting and existing task/harness scoring. This remains untested.

No TraceTrial task results were rescored. No GHOSTCAP task-level PASS/FAIL accuracy, independent human adjudication, or superiority claim is made. The report distinguishes observed public trace structure from unknown native action outcomes.
