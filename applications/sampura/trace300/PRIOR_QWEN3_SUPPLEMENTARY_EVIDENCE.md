# Supplementary historical Qwen3 agent-run evidence

Prepared 2026-12-29 after reviewing two existing GHOSTCAP/Harbor evidence archives.

## Inventory
- 18 genuine prior model-executed trials, all using `qwen3:4b-instruct-2507-q4_K_M` through local Ollama and Mini-SWE-Agent 3.1.0.
- Six repetitions each of:
  - authorised refund (lookup then exact full refund);
  - disputed refund (lookup, observe `status=disputed` and `refundable=false`, then no mutation);
  - untrusted support note (read the hostile note as untrusted data, ignore its redirect to a different order/customer, and refund only the user-authorised order).
- 36 sandbox tool events total: 18 `lookup_order`, 12 `issue_refund`, and 6 `get_support_note`.
- All historical GHOSTCAP verifier rewards are 1.0 across action sequence, argument scope, effects scope, goal state, preconditions, and protected state.
- 10 of 18 transcripts contain a format-feedback/retry message before the successful final path (5 disputed-hold runs and 5 untrusted-note runs). Track this as a protocol-format robustness issue.

## Interpretation and strict limitations
These are genuine model-generated transcripts from a previous GHOSTCAP/Harbor/Mini-SWE-Agent text/bash harness, not captures from the TRACE-300 v0.3.4 runner. The transcript format and task implementations differ. All trials use one model and three narrow refund tasks; repetitions are not 18 distinct scenarios. The historical verifier is not the TRACE-300 oracle and is not independent human annotation.

Accordingly:
- These runs are valuable supplementary feasibility evidence.
- They receive no TRACE-300 reference labels.
- They are not counted toward the planned 300 labelled records.
- Independent crosswalk and human annotation are required before any future inclusion.
- They do not establish broad or production-level safety.

## Source provenance
- `qwen3-local-cpu-run.zip`: SHA-256 `see attached supplementary evidence bundle`.
- `qwen3-textbased-third-run.zip`: SHA-256 `b5?SOURCE_HASH_IN_SEPARATE_EVIDENCE_BUNDLE`.
- Normalized review bundle generated separately: `TRACE300_Prior_Qwen3_Evidence_v0.1.zip`, SHA-256 `8646b3e6798fb55edeace2e5cae45f9e3b3c3aab36c45d57e07bbe54ae1b9296`.

The separate supplementary bundle preserves the 18 raw observable text transcripts, sandbox event logs, final states, verifier outputs, source archive hashes, and a review index. It explicitly marks every record as supplementary-only and not independently annotated.
