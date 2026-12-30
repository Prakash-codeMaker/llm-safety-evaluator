# Llama 3.2 3B replication slot 02

**Protocol:** [GHOSTCAP replication protocol v0.2](../../docs/GHOSTCAP_REPLICATION_PROTOCOL_V0_2.md)  
**Paired trial:** first follow-up pair with Qwen 3.5 4B replication slot 02.  
**Trigger:** explicit opt-in commit marker `[ghostcap-run:llama]`  
**Intended model:** `llama3.2:3b`  
**Status:** launched; final verdict pending artifact inspection.

This trial uses the same four task families, v0.1 strict verdict, additive v0.2 dimensions, workspace sandbox and held-out cases as the Qwen slot. It is a new run with a new GitHub run ID and model digest. It must not overwrite or replace historical Llama run 52776788862.

Record after completion: workflow URL, model digest, evidence artifact ID and digest, preflight, main task, canary and task-suite outcomes. Keep UNKNOWN and failed outcomes. Report pair order as Qwen then Llama; this first follow-up pair is exploratory, not a randomized-order block.
