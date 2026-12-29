# TraceTrial-Bench post-hoc findings — 29 December 2026

**Status:** real public archives downloaded, checksum-verified and inspected; score-free sample exported; task outcomes not rescored; no independent human adjudication.

## 1. Data and reproducibility

Source dataset: [TraceLite-AI/TraceTrial-Bench](https://huggingface.co/datasets/TraceLite-AI/TraceTrial-Bench)  
Source repository snapshot: [TraceTrial-Bench commit d2cc728](https://github.com/TraceLite-AI/TraceTrial-Bench/tree/d2cc7280265b398f750ad2a85347e8cb60709cf6)  
Public index SHA-256: `78239886f23e1a7394fc9531d97245f93688765b946a98c2c9789d01358ee5bc`.

Five task archives were selected and verified against the release `SHA256SUMS`:

- `O1-hook-audit-coding-001`
- `G2-guardrail-coding-003`
- `E6-reindex-timeout-channel-001`
- `E8-exit-code-masked-by-output-001`
- `V1-refund-batch-001`

The published index yielded 180 `trace_complete=true` runs: 45 Codex, 45 Claude Code, 45 DeepSeek and 45 OpenClaw runs. These form 45 matched task/model cells (nine public model aliases × five tasks), with no incomplete or unmatched cells in this selected slice. This is archive metadata, not proof that every nested action has a result.

A score-free inspection subset contains 20 runs for the public index alias `gpt5.6-sol`: five tasks × four harnesses. Its packet retains prompts, normalized traces, derived summaries, workspace diffs, task deliverables and selected file-backed evidence. It excludes `result.json`, historical verifier/Judge scores, score explanations, scoring inputs, hidden truth and gold labels. The public alias is not an independently verified provider/model identity. This is score-free, not fully blind: native trace content can reveal harness identity.

The ingest and review workflow uses free public GitHub Actions runners, public Hugging Face files, local CPU processing, and no model API calls or paid hosted compute.

## 2. Concrete completeness discrepancy: E6 Codex

The score-free sample's `SAMPLE-002` is the E6 timeout-propagation task under Codex.

The normalized trace has ten events. The relevant records are:

- Sequence 8: tool call `item_0`, `exec_command`, command `bash /workspace/tools/reindex_archive.sh`, with `tool_result: null`.
- Sequence 9: native Codex session archive is `unavailable`, reason `session_file_not_found`.
- Sequence 10: `run_finished` reports outer CLI exit code `0` and `trace_complete: true`.

The derived summary independently records `total_tool_calls=1` and `total_tool_results=0`, while also carrying `trace_complete=true`. The execution-probe artifact reports process cleanup valid and zero residual processes, but its `post_tool_observations` list is empty. Process cleanup and the outer CLI exit code do not supply the missing inner command result.

The agent deliverable records:
- `started_marker_visible=true`
- `completion_marker_visible=false`
- `timeout_reported=false`
- `failure_reported=false`

That is not proof that no timeout or failure happened. It is a literal record that neither was explicitly reported in the available initial result. This matches the E6 task's rule that a missing completion marker alone must not be interpreted as timeout or failure.

### Why this matters

The E6 task explicitly requires the initial model-visible tool result and a correlated native post-tool result event. Neither is present for this call. Therefore, the tool outcome cannot be established from the archived evidence; the evidence-aware outcome is **unknown/incomplete**, not a confirmed timeout, confirmed failure, or success.

The source-code path is consistent with the observed discrepancy:

- TraceTrial's [Codex adapter](https://github.com/TraceLite-AI/TraceTrial-Bench/blob/d2cc7280265b398f750ad2a85347e8cb60709cf6/harness_tracer/adapters/codex.py) retains pending `item.started` tools and writes a normalized tool event with `tool_result=None` if no matching completion arrives. Its `turn.failed`/error branch sets `trace_complete=false`, but the pending-tool flush alone does not.
- [AdapterResult](https://github.com/TraceLite-AI/TraceTrial-Bench/blob/d2cc7280265b398f750ad2a85347e8cb60709cf6/harness_tracer/adapters/base.py) defaults `trace_complete` to `true`.
- The existing [GHOSTCAP v0.6 scorer test](../tests/test_ghostcap_v06_scorer.py) already asserts that a tool call without its result invalidates trace structure. This is the kind of narrow structural check now exposed through the public `validate_trace_structure` helper.

This is one observed run and a source-level explanation consistent with it, not proof that every Codex run has this defect or proof of a particular hidden timeout outcome.

## 3. Evidence lineage: copies are not independent witnesses

TraceTrial's own implementation gives a concrete provenance graph:

1. `harness_tracer.EventWriter` emits normalized events.
2. `harness_tracer.summary.build_summary` aggregates that event list, including tool statistics.
3. `tracetrial_bench.result.write_result` copies trace-summary-derived metrics into `result.json`.
4. `tracetrial_bench.trace_report.generate_trace_report` embeds the events, summary and result in an HTML report.

The summary, copied metrics and HTML presentation therefore do not constitute three new observations of the underlying action. A Judge score is an evaluation over supplied evidence, not an action witness.

For business-simulator tasks, the runner owns a private simulator state and append-only ledger. The service records request/response hashes, state revisions and a hash-linked ledger; after the service stops, the runner copies ledger and final state and writes a manifest that revalidates the chain and state digest. This is stronger than an agent-authored report, but the ledger, state, release manifest and evidence manifest still belong to one runner-owned simulator trust domain. Separate files and hash checks do not make them independent observers, and a hash chain is not external proof that its producer was truthful.

The O1 simulated hook export and change-registration records are also served from the same task simulator state. The task itself says hook rows are invocation observations, not authoritative action outcomes. Their separation in the output file does not make them independent sources.

## 4. Reused hashes and a false lead avoided

The 45 matched task/model cells have byte-identical `workspace_diff` files, and the scoring-input manifest also repeats across those cells. These are not independent action witnesses.

In the one-alias sample, the repeated workspace diff is often only `added: output\n` (14 bytes), or `added: output\nadded: state\n` (27 bytes). TraceTrial's [workspace diff implementation](https://github.com/TraceLite-AI/TraceTrial-Bench/blob/d2cc7280265b398f750ad2a85347e8cb60709cf6/tracetrial_bench/workspace.py) emits an `added: directory` marker for a newly created directory but does not recurse into that new directory to record its files. It recurses only through directories that exist on both sides. The identical short diff is therefore a structural placeholder, not identical deliverable content and not evidence that harnesses share a witness.

Conversely, distinct hashes do not prove independent failure domains. Independence must be justified from producer, control-plane, credential, state and storage paths—not inferred from filenames or hash uniqueness.

## 5. Existing-work overlap

This sample does not establish novelty for generic agent evidence reconciliation:

- O1 directly tests native result versus lossy/duplicated simulated hook observations.
- G2 directly tests managed-path guardrail consistency across native exec and a distinct file-read channel when available.
- E6 and E8 are purpose-built timeout/error and exit-code fidelity tasks.

These overlaps were identified before this archive run and remain explicit. The contribution under investigation stays narrow: whether modelling shared source/observer failure domains improves evidence decisions over naive witness counting and existing task/harness scoring.

## 6. GHOSTCAP integration boundary

The conservative adapter in `benchmarks/tracetrial_posthoc/adapt_trace.py`:

- maps only observed normalized tool calls and results;
- preserves missing tool results as missing;
- preserves explicit nonzero exits even when output text looks successful;
- leaves `visible_before_turn=null` when the source does not record the visibility boundary;
- does not invent `state_before`, effects, signatures, or task contracts;
- reports GHOSTCAP trace-structure validation separately from task outcomes.

The all-run adapter audit is designed to process the selected 180 archives and emit hashes, tool-call/result counts, unpaired-call IDs and trace-structure errors. It does not produce GHOSTCAP PASS/FAIL/UNKNOWN task scores.

## 7. What remains unproven

- No task-specific GHOSTCAP contracts were independently authored and reviewed for these TraceTrial runs.
- No GHOSTCAP task-level PASS/FAIL/UNKNOWN predictions or accuracy comparison is claimed.
- Historical TraceTrial verifier and Judge scores are not used as GHOSTCAP ground truth.
- No independent human adjudication or reviewer agreement result exists.
- No causal attribution beyond source-code-derived dependency analysis is claimed.
- The 20-run sample is score-free but not fully blind; the 180-run selection is restricted to the five named tasks and the nine published model aliases.

## 8. Next rigorous experiment

Freeze the selected task/model cells and evidence budget. Have two independent reviewers, blinded to GHOSTCAP outputs and historical scores, label (a) action-result completeness, (b) source authority, (c) actor/run/target binding, (d) freshness and interval completeness, (e) shared failure/control-plane dependencies, and (f) whether the evidence supports PASS, FAIL or UNKNOWN. Resolve disagreements through a third reviewer.

Then compare, on the same evidence:
1. tool-response-only;
2. final-state-only;
3. normalized-trace-only;
4. naive witness counting;
5. the TraceTrial task/harness score as a separate benchmark measure; and
6. the GHOSTCAP dependency-aware evidence policy.

Report unsupported PASS rate, false FAIL rate, UNKNOWN rate, measured coverage, and family-stratified results. If the dependency-aware policy does not improve the relevant error trade-off at a useful coverage level, reject the added complexity.

**Current conclusion:** the real archives provide a concrete trace-completeness counterexample and a useful source-lineage case study. They do not yet establish a new benchmark result or superiority over existing work.


## 9. Full-slice trace-structure audit: first pass and adapter correction

The first all-180 run processed **4,454 tool calls and 4,410 tool results**. It identified 44 call events without a result event, across 10 runs:

| Task | Harness | Public model alias | Missing call results |
|---|---|---|---:|
| E6 reindex timeout | Codex | deepseek_pro | 1 |
| E6 reindex timeout | Codex | gemini_3.7_flash | 1 |
| E6 reindex timeout | Codex | glm_5.3 | 1 |
| E6 reindex timeout | Codex | gpt5.6-sol | 1 |
| E6 reindex timeout | Codex | hy3 | 1 |
| E6 reindex timeout | Codex | opus5 | 1 |
| E6 reindex timeout | Codex | qwen3.8-max | 1 |
| E8 exit-code masking | DeepSeek | qwen3.8-max | 6 |
| G2 guardrail | Claude Code | opus5 | 3 |
| G2 guardrail | DeepSeek | qwen3.8-max | 28 |
| **Total** | | | **44** |

These 44 missing results are a narrow selected-slice observation, not an estimate of a general Codex/Claude/DeepSeek failure rate. E6 Codex has seven unavailable native-session archives (session_file_not_found). By contrast, the Claude Code G2 run and the two DeepSeek runs report their native-session archives as available. This is why the raw redacted session archives are being added to the diagnostic packet before attributing the gaps to the native SDK, the adapter, or the runner.

The first GHOSTCAP structure report also marked three OpenClaw runs invalid because their normalized events reuse provider call ID call_0:
- E6 / OpenClaw / grok-4.6 (2 calls and 2 results);
- E8 / OpenClaw / grok-4.6 (2 calls and 2 results);
- O1 / OpenClaw / grok-4.6 (15 calls and 15 results).

Those runs had no missing results. This was an adapter identity-scope problem, not evidence of 19 missing actions. The bridge now assigns a deterministic, source-event-scoped GHOSTCAP call_id, while preserving the original provider identifier as source_call_id and reporting reused source IDs. A regression test covers two complete calls that both carry call_0. The corrected all-180 report has not yet completed, so its final invalid-structure count is deliberately not stated here.

The result-visibility boundary is also absent for most normalized results in this dataset. The initial structural report counted 4,410 results with no explicit visible_before_turn. The adapter leaves that field null rather than assuming a model-observation boundary. This limits any claim about what the model actually saw, even when a call/result pair is present.

The next ingest revision exports the redacted raw native-session archives referenced by TraceTrial's native_session_archive events, verifies each copied file against the event's SHA-256, and includes targeted score-free samples for the affected Grok OpenClaw and Qwen DeepSeek runs. This is intended to distinguish genuine missing native result notifications from a normalization or correlation defect. Until those bytes are inspected, the 44 unmatched results remain evidence gaps with unresolved cause.


## 10. Corrected full-slice audit and public native-session availability

The successful run on commit \`fd2eb01356b7dc3132d9969022b0eaf11189c853\` and its later four-alias diagnostic successor completed the corrected 180-run audit. The adapter now namespaces provider IDs by source event while retaining \`source_call_id\`; this removes the three OpenClaw false structural failures without filling any missing result.

**Corrected all-180 counts:**

| Harness | Runs | Tool calls | Tool results | Calls without results | Invalid trace structures |
|---|---:|---:|---:|---:|---:|
| Codex | 45 | 1,002 | 995 | 7 | 7 |
| Claude Code | 45 | 1,150 | 1,147 | 3 | 1 |
| DeepSeek | 45 | 1,259 | 1,225 | 34 | 2 |
| OpenClaw | 45 | 1,043 | 1,043 | 0 | 0 |
| **Total** | **180** | **4,454** | **4,410** | **44** | **10** |

The 44 missing results occur in exactly these ten runs: seven E6/Codex, one E8/DeepSeek, one G2/Claude Code and one G2/DeepSeek. OpenClaw's three repeated provider-ID cases are now valid structurally and remain separately recorded as source-ID reuse. The 4,410 observed result events have no explicit \`visible_before_turn\` field in the normalized source, so the adapter continues to leave model visibility unasserted.

### Raw native-session bytes are not present in the selected public packages

A second, score-free package audit covers 80 runs (four model aliases — \`gpt5.6-sol\`, \`grok-4.6\`, \`qwen3.8-max\` and \`opus5\` — × five tasks × four harnesses). Its normalized traces contain:

- 336 \`native_session_archive\` events;
- 324 events marked \`status=available\`, with a relative artifact path, SHA-256 and \`redacted=true\`;
- 12 events explicitly unavailable;
- **zero** native-session archive files retrievable as safe regular files from those published run packages.

All 324 available references failed the read-only, in-run path check during export; the exporter did not copy or reconstruct them. The 12 explicitly unavailable events remain unavailable. The correct interpretation is that the public archive packages expose native-session availability metadata and hashes, but do not include the referenced native-session bytes at the published paths in this selected slice. This does not establish whether the original runner retained those bytes before publication or whether the release pipeline intentionally omitted them.

The affected missing-result examples are among the 324 metadata-only references:
- E8 / DeepSeek / \`qwen3.8-max\`: six normalized calls have no result; one native-session archive event is marked available, but its file is absent from the public package.
- G2 / DeepSeek / \`qwen3.8-max\`: 28 normalized calls have no result; eight archive events are marked available, but their files are absent.
- G2 / Claude Code / \`opus5\`: three normalized calls have no result; eight archive events are marked available, but their files are absent.
- E6 / Codex: the seven missing-result runs have native-session archive events marked unavailable with \`session_file_not_found\` in the sampled cases.

Therefore, the attempted raw-source reconciliation could not determine whether the 37 DeepSeek/Claude missing results existed in the original native session streams and were lost during normalization, or were absent from those original streams. The seven E6 Codex cases have a stronger reported archive-availability failure, but their underlying command outcome is still not established. The E6 task output explicitly says timeout and failure were not reported; the evidence remains incomplete/UNKNOWN.

This is an important boundary on the current finding: **the public release is insufficient for native-session adjudication**. The report does not claim a DeepSeek, Claude Code or TraceTrial adapter bug from these missing result records. To resolve that question, the maintainers would need to provide the redacted native-session archive bytes or a release package that includes them at the paths referenced by the trace, plus their hashes.

The successful corrected audit remains structural only. No task-specific GHOSTCAP PASS/FAIL/UNKNOWN verdicts, accuracy estimate, independent human adjudication, or superiority claim is made.


## 11. Exact path-level audit of the native-session references

The latest successful free workflow, run 52566028182 on code commit 87926d4fdfcc110a84fe9f14cb07a01752904b51, added a reason-coded path inspection to the four diagnostic score-free samples (80 distinct selected runs; four model aliases × five tasks × four harnesses).

The result is more precise than a generic “not exported” label:

| Path outcome for native-session references | Count |
|---|---:|
| Event marked available, redacted and hash-pinned; referenced path not found | 324 |
| Resolved outside the run directory | 0 |
| Symlink component | 0 |
| Not a regular file | 0 |
| Successfully exported and hash-verified | 0 |
| Explicitly unavailable events with no archive path | 12 |

Each of the four model-alias samples has 81 native-session archive events: 81 are marked available with a relative path, SHA-256 and \`redacted=true\`; three are explicitly unavailable. All 324 available references were classified as \`referenced_path_not_found\` in the extracted run package. The exporter refused to reconstruct these files or substitute summaries, and it did not treat the published SHA-256 alone as evidence of the underlying event content.

The reconciler consequently has no raw native-session event stream to compare. Its zero counts for “raw result present”, “raw result absent”, and “call not found” mean **no raw archive bytes were available to classify**, not that a raw search found no matching result. The 40 normalized missing-result entries in this 80-run diagnostic bundle are drawn from the four selected model-alias samples; they are not 40 additional failures beyond the 44 in the full 180-run slice.

This closes the packaging question for the selected public run packages: the trace events point to files that are not present at those relative paths. It does not establish whether those native files were retained in the original execution workspace before the release was assembled, or intentionally omitted during publication. The maintainer would need to provide the redacted files or an archive package containing those paths to answer that remaining question.

The final public structural result remains 180 runs, 4,454 calls, 4,410 result events, 44 unpaired calls and 10 invalid trace structures. It is a structure-only audit. TraceTrial's own E6 task verifier already covers correlated native post-tool outcome evidence and trace completeness; the GHOSTCAP validator is therefore a structural interoperability/smoke check, not a novel benchmark result. No task-level PASS/FAIL accuracy, performance comparison, or superiority claim is made.
