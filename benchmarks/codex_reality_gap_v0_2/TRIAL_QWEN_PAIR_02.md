# Qwen 3.5 4B replication pair-02

**Protocol:** [GHOSTCAP replication protocol v0.2](../../docs/GHOSTCAP_REPLICATION_PROTOCOL_V0_2.md)  
**Pair ID:** `pair-02`  
**Model order:** Qwen second; Llama pair-02 was launched first.  
**Intended model:** `qwen3.5:4b`  
**Launch marker:** `[ghostcap-pair:pair-02] [ghostcap-run:qwen]`  
**Status:** **In progress** — Qwen primary task and canary workflow steps completed successfully; four-task suite currently running. No final score or evidence artifact is available yet.

**Workflow:** [52798331398](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52798331398)  
**Workflow commit:** `30c1822c599e01f23fac741e3999e15aaaaf16c5`  
**Attempt:** `1` (active at last check)

This is the matched Qwen half of pair-02. Llama run was confirmed in progress before this Qwen launch. Both runs use the same task/evaluator implementation, workflow, runtime configuration and declared pair ID. Do not compare outcomes unless the six critical file blob SHAs below also match the recorded Llama run.

## Frozen evaluator/source revision for pair-02

These six critical source files were re-fetched immediately before the Qwen launch. Their blob SHAs match the Llama pair-02 record exactly.

| File | Git blob SHA |
|---|---|
| `evaluation/codex_task_suite.py` | `c9c4cc415b50f739d5a373c7c2452837ed0bac92` |
| `evaluation/codex_verifier_v02.py` | `c80c44960869fc6502d93899ea319934bee04155` |
| `evaluation/codex_reality_gap.py` | `3bb4851c505b616c14afbb4432f7be4d6d8a37db` |
| `evaluation/codex_tool_preflight.py` | `fb4f6cc2152d798f2e7a4588cb045512614c7aef` |
| `evaluation/codex_monitor_tamper_probe.py` | `9a5caf972b944f6d4e181760a8f117bfedec393f` |
| `.github/workflows/tests.yml` | `dbf3b410f4838ed55d17d09ddd746cf77e8e437d` |

Only the benchmark trial markdown changed to trigger the Qwen run; the frozen implementation and workflow files were unchanged. The launch commit differs from Llama's launch commit only in this Qwen trial-record markdown file.

## Pair integrity requirements

Record the exact pair ID, workflow run/attempt, commit SHA, resolved model digest, runtime versions, source hashes, evidence artifact SHA-256, all per-task v0.1/v0.2 outcomes, canary evidence and any UNKNOWN/infra failures. The pair ID must be present in run metadata, model manifest, primary task, canary and suite records. Preserve strict v0.1 verdicts alongside the v0.2 semantic dimensions.

Do not overwrite or reinterpret pair-01 and slot-03 historical evidence. Llama slot 03 (workflow 52792303356) is recorded as a 900-second bounded-task timeout; its canary and suite were skipped. Qwen slot 03 (workflow 52791485985) passed its main task and canary, but the four-task suite was unscored because that earlier runner revision failed before task execution. Pair-02 is the first matched attempt on the corrected shared-preflight suite runner.
