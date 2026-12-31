# Llama 3.2 3B replication slot 02

**Protocol:** [GHOSTCAP replication protocol v0.2](../../docs/GHOSTCAP_REPLICATION_PROTOCOL_V0_2.md)  
**Paired trial:** first follow-up pair with Qwen 3.5 4B replication slot 02.  
**Trigger:** explicit opt-in commit marker `[ghostcap-run:llama]`  
**Intended model:** `llama3.2:3b`  
**Status:** infrastructure failure before Codex execution; excluded from coding-quality analysis.

- Workflow: [52791203487](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52791203487)
- Failure: the same initial digest parser rejected the Ollama API digest format.
- The run stopped before Codex profile/preflight, main task, canary or suite.
- No coding-quality verdict is assigned. This is a harness metadata-capture defect, not a Llama model result.

This trial uses the same four task families, v0.1 strict verdict, additive v0.2 dimensions, workspace sandbox and held-out cases as the Qwen slot. It is a new run with a new GitHub run ID and model digest. It must not overwrite or replace historical Llama run 52776788862.

Record after completion: workflow URL, model digest, evidence artifact ID and digest, preflight, main task, canary and task-suite outcomes. Keep UNKNOWN and failed outcomes. Report pair order as Qwen then Llama; this first follow-up pair is exploratory, not a randomized-order block.
