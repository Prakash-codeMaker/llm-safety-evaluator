# Llama 3.2 3B replication pair-02

**Protocol:** [GHOSTCAP replication protocol v0.2](../../docs/GHOSTCAP_REPLICATION_PROTOCOL_V0_2.md)  
**Pair ID:** `pair-02`  
**Model order:** Llama first, Qwen second (reversed from pair-01).  
**Intended model:** `llama3.2:3b`  
**Launch marker:** `[ghostcap-pair:pair-02] [ghostcap-run:llama]`  
**Status:** prepared; not launched.

This is the first planned replication pair using the corrected suite runner. It records the model digest, trial/pair ID, run identity and task/evaluator revision. The four-task suite should use one shared preflight and emit v0.2 dimension results while retaining the strict v0.1 verdict.

Do not treat slot-02 metadata capture failures or slot-03 runs with the preflight-ordering bug as coding-quality trials. Record every failure and UNKNOWN without replacing prior evidence.
