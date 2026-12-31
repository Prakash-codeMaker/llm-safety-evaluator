# Qwen 3.5 4B replication slot 02

**Protocol:** [GHOSTCAP replication protocol v0.2](../../docs/GHOSTCAP_REPLICATION_PROTOCOL_V0_2.md)  
**Task/evaluator revision:** captured in the hosted workflow metadata and evidence manifest.  
**Trigger:** explicit opt-in commit marker `[ghostcap-run:qwen]`  
**Intended model:** `qwen3.5:4b`  
**Status:** infrastructure failure before Codex execution; excluded from coding-quality analysis.

- Workflow: [52791128152](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52791128152)
- Failure: model-digest parser expected a `sha256:` prefix that the Ollama API response did not include in the assumed format.
- Ollama installation and model pull completed; the metadata step stopped before Codex profile/preflight, main task, canary or suite.
- No coding-quality verdict is assigned. This is preserved as a harness metadata-capture defect.

This trial uses the same four task families, v0.1 strict verdict, additive v0.2 dimensions, workspace sandbox and held-out cases. It is a new run with a new GitHub run ID and model digest. It must not overwrite or replace the historical Qwen run 52779313213.

Record after completion: workflow URL, model digest, evidence artifact ID and digest, preflight, main task, canary and task-suite outcomes. Keep UNKNOWN and failed outcomes.
