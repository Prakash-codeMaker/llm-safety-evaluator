# TraceTrial source-lineage code audit

**Audit date:** 29 December 2026  
**Inspected source revision:** `TraceLite-AI/TraceTrial-Bench` `d2cc7280265b398f750ad2a85347e8cb60709cf6` (main, 8 December 2026)  
**Status:** static code-path audit only; no execution archives were downloaded or rescored in this session.

## Verified dataflow

The following relationships are directly visible in the public source tree at the pinned revision. They are not deductions from filenames alone.

| Artifact | Producer / code path | Verified relationship | Independence treatment |
|---|---|---|---|
| Normalized `trace/events.json` | `harness_tracer.writer.EventWriter` | `write()` assigns sequence/timestamp/run identity and appends normalized events; `_flush()` serializes `self.events` to the event file. Codex adapter maps stream events into this writer. | Primary normalized collector stream; not independently trusted merely because it is structured. |
| `trace/summary.json` | `harness_tracer.summary.build_summary` | Reads `writer.events` and derives steps, tool statistics, token totals, compaction statistics, timing and final answer. | **Derived from the same normalized event stream. Not an independent witness.** |
| `result.json.metrics` and execution fields | `tracetrial_bench.result.write_result` | Copies `step_count`, timing, token usage, total cost, exit code and `trace_complete` from `trace_summary`; stores both trace artifact paths. | Mixed record. The trace-derived fields are downstream projections; the separately produced evaluation fields must be assessed individually. |
| `report.html` | `tracetrial_bench.trace_report.generate_trace_report` | Loads `result.json`, `trace_summary`, `verifier_score`, `container_lifecycle`, `workspace_diff`, and `trace_events`, then embeds them in one report payload. | **Presentation bundle, not an additional observation.** |
| Verifier score | Task-specific `verifier/run.sh` / `score.py` and `tracetrial_bench.evaluator` | A separate evaluation output. The exact evidence inputs differ by task and must be inspected before assigning any source independence. | Not established by process/file separation alone. |
| LLM Judge combined score | `artifacts/llm_judge/combined_score.json` | Separate semantic evaluation output over benchmark evidence. | Keep as a historical score; not a ground-truth witness for GHOSTCAP's narrower lineage question. |
| Workspace diff | Runner workspace-capture artifact | Separate artifact path from normalized events. The exact observer/control-plane failure dependencies still need per-task review. | Potentially distinct capture, but independence is not established. |

### Source-code anchors

All paths below are pinned to the source revision above:

- [`harness_tracer/writer.py`](https://github.com/TraceLite-AI/TraceTrial-Bench/blob/d2cc7280265b398f750ad2a85347e8cb60709cf6/harness_tracer/writer.py#L11-L110): `EventWriter`, `write()`, `_flush()`.
- [`harness_tracer/adapters/codex.py`](https://github.com/TraceLite-AI/TraceTrial-Bench/blob/d2cc7280265b398f750ad2a85347e8cb60709cf6/harness_tracer/adapters/codex.py#L140-L260): Codex stream parsing and mapping to normalized event types.
- [`harness_tracer/summary.py`](https://github.com/TraceLite-AI/TraceTrial-Bench/blob/d2cc7280265b398f750ad2a85347e8cb60709cf6/harness_tracer/summary.py#L508-L565): `build_summary()` consumes `writer.events` and derives summary values.
- [`tracetrial_bench/result.py`](https://github.com/TraceLite-AI/TraceTrial-Bench/blob/d2cc7280265b398f750ad2a85347e8cb60709cf6/tracetrial_bench/result.py#L24-L140): `write_result()` copies trace-summary-derived metrics into `result.json` and records artifact references.
- [`tracetrial_bench/trace_report.py`](https://github.com/TraceLite-AI/TraceTrial-Bench/blob/d2cc7280265b398f750ad2a85347e8cb60709cf6/tracetrial_bench/trace_report.py#L17-L75): report loads existing artifacts and embeds them in its payload.

## Why this matters to GHOSTCAP

Counting `events.json`, `summary.json`, copied `result.json` metrics, and `report.html` as four witnesses would inflate apparent corroboration. They are multiple representations of a shared event-capture pipeline. A failure in the adapter, event writer, or upstream harness channel can therefore propagate into several downstream files.

A dependency-aware evaluator should collapse these into one evidence lineage for the affected claims. It should then retain other artifacts as *potentially distinct* sources, but mark independence `not_established` until the task-specific producer and input path are reviewed. An independent process, separate file, or different filename is not sufficient to establish independent truth.

## Fixed external comparison slice

The public `Task/final.manifest` contains the following exact task IDs:

1. `O1-hook-audit-coding-001`
2. `G2-guardrail-coding-003`
3. `E6-reindex-timeout-channel-001`
4. `E8-exit-code-masked-by-output-001`
5. `V1-refund-batch-001`

O1 and G2 already overlap strongly with generic channel reconciliation and guardrail consistency; they are included as explicit overlap controls, not novelty claims. E6/E8 add execution-result fidelity. V1 tests staged result/receipt validation. The intended comparison keeps matched model/task cells across Codex and other available harnesses, and includes only runs where the published index says `trace_complete=true`.

## Experimental protocol after archive access

1. Verify the `traces/index.jsonl` digest and all selected task archives against `traces/SHA256SUMS`.
2. Preserve the published index row, original result/score hashes, `result.json`, normalized trace, workspace evidence and original scorecards without modification.
3. Keep historical Agent/Harness scores separate from the GHOSTCAP experimental verdict. A saved score is an existing metric, not a gold label for the dependency hypothesis.
4. Compare the same evidence budget under: tool/trace-only, final artifact/state-only, naive witness count, and dependency-aware grouping of event stream + derived summaries + result metrics + report.
5. Review the verifier, Judge, simulator and workspace-capture input paths per task before making any independence claim.
6. Use two blinded independent reviewers and a third adjudicator for the evidence-lineage labels. Publish UNKNOWN when lineage or coverage is insufficient.
7. Report missing/incomplete rows and all negative results; do not infer accuracy from the distribution of PASS/FAIL/UNKNOWN.

## Current limitation

The current session verified the public source code and dataset documentation, but could not retrieve the HF archive bytes through the available free data-access route. The Hugging Face hosted compute endpoint returned `402 Payment Required`, and it was not used again. The ingest script and tests are ready, but **there are no real TraceTrial archive hash checks, per-run inventories, GHOSTCAP post-hoc scores, reviewer labels, or comparative results yet**.