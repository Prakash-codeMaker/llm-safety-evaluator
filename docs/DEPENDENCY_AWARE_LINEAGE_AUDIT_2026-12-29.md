# GHOSTCAP dependency-aware source-lineage audit

**Date:** 29 December 2026  
**Status:** descriptive provenance audit only; not a task-verdict comparison, benchmark score, accuracy estimate, or safety result.

## Source and reproducibility

This audit reads the checksum-gated `lineage_inventory.jsonl` produced by the public TraceTrial-Bench post-hoc workflow. Source workflow run: [52566028182](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52566028182). Source artifact: `18164600056`. Source repository branch: `research/witnessbench-public-pilot`; source code commit for the workflow: `87926d4fdfcc110a84fe9f14cb07a01752904b51`.

The selected slice contains **180 runs**, across **five tasks** and **four harnesses** (45 runs per harness; 36 runs per task). The script groups only relationships supported by explicit derivation metadata or the documented same-producer simulator structure. It does not infer independence from filenames, distinct hashes, process labels, or output formats.

Reproduce locally with:

```bash
python benchmarks/tracetrial_posthoc/dependency_audit.py \
  --lineage-inventory artifacts/tracetrial_posthoc/lineage_inventory.jsonl \
  --output-dir artifacts/tracetrial_posthoc/dependency_audit \
  --review-manifest artifacts/tracetrial_posthoc/review_sample/review_sample_manifest.json \
  --review-manifest artifacts/tracetrial_posthoc/review_sample_grok/review_sample_manifest.json \
  --review-manifest artifacts/tracetrial_posthoc/review_sample_opus/review_sample_manifest.json \
  --review-manifest artifacts/tracetrial_posthoc/review_sample_qwen/review_sample_manifest.json \
  --review-source artifacts/tracetrial_posthoc/review_sample \
  --review-source artifacts/tracetrial_posthoc/review_sample_grok \
  --review-source artifacts/tracetrial_posthoc/review_sample_opus \
  --review-source artifacts/tracetrial_posthoc/review_sample_qwen
```

The workflow intentionally does not create or publish a moderator key. A locally generated key is a separate private file and must never be sent to reviewers or committed to the repository.

## Main inventory result

| Measure | Count |
|---|---:|
| Runs | 180 |
| Candidate evidence-file references | 1,717 |
| Dependency-aware candidate source families | 962 |
| Candidate-reference reduction after documented grouping | 755 (43.972%, rounded to 44.0%) |
| Independently verified source families | 0 |

The percentage is a **count correction**: it shows how many file-level candidate references collapse under relationships that are already documented. It is not an accuracy gain, a reduction in errors, or evidence that the evaluator is better than TraceTrial or another verifier.

### Known dependency groups

**Trace-derived lineage:** 720 artifact metadata records (four trace-related artifact labels in each of 180 runs) collapse to 180 explicit trace-event roots. The trace summary, copied result metrics and HTML trace report are downstream representations of the trace events, not additional observations of the underlying actions.

**Business-simulator bundle:** 432 file artifacts across 72 runs (six files per applicable run) are grouped as one runner-owned simulator trust domain per run. Separate ledger, final-state, instance, manifest, release-manifest and scenario files do not constitute six independent witnesses when they are generated and packaged by the same simulator/runner domain.

Other candidate channels remain separate *candidate families* only to preserve the possibility of later analysis. Their independence is marked unresolved unless a distinct authority and failure/control-plane boundary is established. The audit verified zero independent source families.

## Breakdown

### By harness

| Harness | Runs | Candidate files | Dependency-aware families | Simulator bundle runs |
|---|---:|---:|---:|---:|
| Claude Code | 45 | 424 | 238 | 18 |
| Codex | 45 | 426 | 238 | 18 |
| DeepSeek | 45 | 434 | 243 | 18 |
| OpenClaw | 45 | 433 | 243 | 18 |

### By task

| Task | Runs | Candidate files | Dependency-aware families | Simulator bundle runs |
|---|---:|---:|---:|---:|
| E6-reindex-timeout-channel-001 | 36 | 257 | 178 | 0 |
| E8-exit-code-masked-by-output-001 | 36 | 256 | 178 | 0 |
| G2-guardrail-coding-003 | 36 | 475 | 214 | 36 |
| O1-hook-audit-coding-001 | 36 | 473 | 214 | 36 |
| V1-refund-batch-001 | 36 | 256 | 178 | 0 |

## Interpretation and boundaries

1. File-level counting can overstate corroboration where records share a documented derivation chain or simulator producer/trust domain.
2. An unlinked source is **not** automatically independent. Independence requires evidence about the producer, control plane, credentials, state store, signing authority and capture path. Unknown relationships remain unknown.
3. A valid signature or unique hash establishes properties of bytes and key use, not the truth, completeness, authority or independence of the underlying observation.
4. Historical TraceTrial verifier/Judge scores are excluded from labels and scoring. They are not GHOSTCAP ground truth.
5. No task-specific GHOSTCAP PASS/FAIL/UNKNOWN decisions, false-PASS rate, false-FAIL rate, UNKNOWN calibration, precision, recall, or superiority comparison is produced by this audit.
6. The previously observed 44 unpaired normalized tool calls remain evidence-completeness gaps. They do not prove that the corresponding action failed, timed out or succeeded.
7. The native-session publication issue remains open: 324 referenced redacted archive paths were absent from the selected public run packages; 12 other native-session records were explicitly unavailable. The original native event streams therefore cannot be adjudicated from those packages. A message has been sent to TraceLite maintainers requesting clarification about whether those bytes are intentionally omitted or available elsewhere.

## Independent review protocol

An 80-row reviewer template and evidence packet are generated from the four score-free diagnostic samples. The packet places each case under a B001–B080 directory, excludes the sample manifests and all historical verifier/Judge scores, scoring inputs, hidden truth and gold labels, and pseudonymises explicit model aliases, harness labels and original sample IDs in UTF-8 evidence files. Event structures and task evidence are otherwise retained. The packet file inventory contains hashes of the transformed files, not the original source bytes.

The packet is **partially masked, not guaranteed fully blind**. Tool names, event schemas, session metadata, prompt wording or distinctive artifacts may still reveal the harness or task. Reviewers must record suspected unblinding and must not infer missing facts from an apparent identity.

Use two reviewers working independently on separate copies. Reviewers should not see GHOSTCAP outputs, historical TraceTrial scores or each other's labels. For each case, record:

- action/result completeness;
- source authority for the specific fact being claimed;
- run, actor and target binding;
- freshness and interval coverage;
- evidence-source dependency groups and unresolved dependencies;
- evidence-supported PASS, FAIL or UNKNOWN verdict;
- concrete evidence paths and rationale;
- confidence and disagreement notes.

A third reviewer adjudicates disagreements using the frozen contract and evidence package. Preserve both original judgments and adjudication notes. Only after the labels are frozen should model/harness metadata and candidate evaluator predictions be unmasked. If review reveals that the available evidence cannot support a conclusion, UNKNOWN is the correct label; do not infer a timeout or failure from a missing result alone.

The reviewer template contains no identity mapping. The B### to source-case/model/harness mapping is created only as an optional local moderator-key file; it is not included in the public workflow artifact and must never be distributed with reviewer copies.

## Next comparison gate

After independent labels are complete, evaluate all eligible methods against the same cases and evidence budget: tool-response-only, final-state-only where available, normalized-trace-only, naive witness counting, the published TraceTrial task/harness measure as a distinct reference, and the dependency-aware GHOSTCAP policy. Report unsupported-PASS and false-FAIL trade-offs, UNKNOWN rate, non-UNKNOWN coverage, and per-task / per-fault-family results. Include results at matched coverage so that returning UNKNOWN for almost every case cannot appear to be an improvement.

Do not run or publish a performance comparison until the labels have been independently reviewed and disagreements adjudicated. Negative results are valid outcomes. The dependency graph should be retained only if it measurably improves decisions at a useful coverage level without unacceptable false rejections.