# Qwen 3.5 4B replication slot 03

**Protocol:** [GHOSTCAP replication protocol v0.2](../../docs/GHOSTCAP_REPLICATION_PROTOCOL_V0_2.md)  
**Intended model:** `qwen3.5:4b`  
**Trigger:** explicit opt-in marker `[ghostcap-run:qwen]`  
**Status:** In progress; model digest, Codex profile preflight and tool-execution preflight passed; bounded task workflow step completed; canary probe currently executing; held-out four-task suite pending.

**Workflow:** [52791485985](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52791485985)

This run follows the digest-parser correction from Qwen slot 02. Slot 02 remains preserved as a metadata-capture infrastructure failure before Codex preflight; it is not a coding-quality result. This slot does not overwrite the historical Qwen 4-task pilot.

After completion, record the exact workflow run ID, normalized model digest, preflight result, task-level v0.1/v0.2 outcomes, canary evidence and artifact SHA-256.
