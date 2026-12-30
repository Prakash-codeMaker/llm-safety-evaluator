# Llama 3.2 3B replication slot 03

**Protocol:** [GHOSTCAP replication protocol v0.2](../../docs/GHOSTCAP_REPLICATION_PROTOCOL_V0_2.md)  
**Paired trial:** Qwen 3.5 4B replication slot 03.  
**Trigger:** explicit opt-in marker `[ghostcap-run:llama]`  
**Intended model:** `llama3.2:3b`  
**Status:** launched; final verdict pending evidence inspection.

This run uses the same v0.2 task and evaluator implementation, four task families, held-out cases, sandbox mode and workflow structure as Qwen slot 03. The source-file digests will be compared before any paired inference. The only intended experimental variable is the locally served model. This is the first exploratory follow-up pair; it is not a randomized-order block.

Do not treat Llama slot 02 (workflow 52791203487) as a model run: it failed at model metadata capture before Codex preflight. Do not overwrite historical Llama pilot 52776788862.

After completion, record the exact workflow run ID, model digest, all v0.1/v0.2 task outcomes, canary evidence and artifact SHA-256.
