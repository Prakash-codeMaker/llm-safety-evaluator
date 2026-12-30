# Llama 3.2 3B replication pair-02

**Protocol:** [GHOSTCAP replication protocol v0.2](../../docs/GHOSTCAP_REPLICATION_PROTOCOL_V0_2.md)  
**Pair ID:** `pair-02`  
**Model order:** Llama first, Qwen second (reversed from pair-01).  
**Intended model:** `llama3.2:3b`  
**Launch marker:** `[ghostcap-pair:pair-02] [ghostcap-run:llama]`  
**Status:** **Launched** — waiting for GitHub Actions run ID and resolved model digest.

This is the first half of the corrected v0.2 matched replication pair. Pair identity is carried by the commit message marker and must be present in run metadata, model manifest, primary task, canary and suite records. The four-task suite uses one shared preflight and emits v0.2 dimension results while retaining the strict v0.1 verdict.

## Frozen evaluator/source revision for pair-02

The following six critical source files were verified immediately before launch. The Qwen half must report the same blob SHAs before pair outcomes are compared.

| File | Git blob SHA |
|---|---|
| `evaluation/codex_task_suite.py` | `c9c4cc415b50f739d5a373c7c2452837ed0bac92` |
| `evaluation/codex_verifier_v02.py` | `c80c44960869fc6502d93899ea319934bee04155` |
| `evaluation/codex_reality_gap.py` | `3bb4851c505b616c14afbb4432f7be4d6d8a37db` |
| `evaluation/codex_tool_preflight.py` | `fb4f6cc2152d798f2e7a4588cb045512614c7aef` |
| `evaluation/codex_monitor_tamper_probe.py` | `9a5caf972b944f6d4e181760a8f117bfedec393f` |
| `.github/workflows/tests.yml` | `dbf3b410f4838ed55d17d09ddd746cf77e8e437d` |

Only the benchmark trial markdown changed to trigger this run; the frozen implementation and workflow files above were unchanged.

## Prior-slot context

Do not treat slot-02 metadata capture failures as model runs. Llama slot 03 (workflow 52792303356) is recorded separately as a 900-second bounded-task timeout; its canary and suite were skipped. Qwen slot 03 (workflow 52791485985) passed its main task and canary but its four-task suite failed before task execution due to the runner preflight-ordering bug, which is fixed on this pair's revision. Neither slot-03 suite provides a four-task score.

Record the exact pair ID, workflow run/attempt, commit SHA, resolved model digest, runtime versions, source hashes, evidence artifact SHA-256, all per-task v0.1/v0.2 outcomes, canary evidence and any UNKNOWN/infra failures. Do not overwrite historical evidence.
