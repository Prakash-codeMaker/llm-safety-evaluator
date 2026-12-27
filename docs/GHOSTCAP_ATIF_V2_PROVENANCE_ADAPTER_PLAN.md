# GHOSTCAP × Harbor ATIF v2.0 — Provenance Adapter Design

**Status:** First-pass implementation completed; synthetic CI validation passed (15 scenarios). Native Harbor ATIF validation and independent provider-boundary review remain outstanding.  
**Target:** Convert Harbor ATIF v2.0 action evidence into GHOSTCAP v0.6-compatible traces without inventing model-visible observation, state snapshots, or side effects.

## 1. Why this adapter is needed

GHOSTCAP's recorder has an explicit visibility field, `visible_before_turn`. A tool result starts as unknown (`null)) and can only be marked visible when the host runtime confirms that the result was actually included in a later model-visible context. This is a deliberate evidence rule, not a missing convenience feature.

Harbor's ATIF v2.0 gives GHOSTCAP a useful portable trajectory layer:
- `.atif-e.jsonl` is an append-only event stream.
- `.atif.jsonl` is a consolidated trajectory document.
- ATIF v2 action records can colocate action ID, name, arguments, output, timestamps, error status, approvals, and event lineage.
- ATIF can also record context-compaction events such as replace, truncate, or append.

However, an ATIF action output being present in a trajectory is not sufficient by itself to establish that the same output was included in the next model request. A host may redact, summarize, truncate, omit, or compact the result before dispatching that request.

## 2. Evidence model

The adapter will emit two separate classes of evidence:

### A. ATIF action evidence

This class is parsed from the ATIF document:
- trajectory ID and action ID;
- tool/action name and arguments;
- action output and explicit error status;
- event IDs and timestamps;
- step ID and trajectory order;
- action approval data, where present;
- recorded compaction/redaction/truncation metadata.

It can support action-sequence and argument-scope checks, subject to completeness of the source record.

### B. Model-context inclusion evidence

This class must be captured by the agent harness at the point where the final request/context is assembled, after any tool-output filtering, redaction, truncation, summarization, and compaction, and immediately before the request is dispatched to the model provider.

The implemented first-pass manifest is a JSONL record per model request:

```json
{
  "schema_version": "ghostcap-context-evidence-0.1",
  "trajectory_id": "traj-1",
  "model_turn": 3,
  "request_id": "request-3",
  "capture_stage": "immediately_before_provider_dispatch",
  "request_payload_file": "turn-3.request.bin",
  "request_payload_sha256": "<sha256-of-exact-request-body>",
  "included_actions": [
    {
      "action_id": "call_17",
      "action_step_id": 2,
      "output_fragment_file": "call_17.output.json",
      "output_fragment_sha256": "<sha256-of-canonical-ATIF-output>",
      "representation": "exact",
      "start_byte": 1280,
      "end_byte": 1424
    }
  ]
}
```

The request body and fragment files are captured by the actual harness hook. The converter verifies the request-body hash, canonical ATIF output fragment, its SHA-256, and the exact byte range in the final request. This is a stronger consistency check than a digest-only assertion. The manifest is still a harness attestation: the converter cannot independently prove that a remote provider received the request, so the hook must run immediately before dispatch and be independently reviewed.

Relative paths are resolved under the manifest directory and path traversal is rejected.

### Visibility assignment rules

An ATIF action result may be marked visible before a GHOSTCAP model turn only when all of the following hold:
1. The action ID is unique within its trajectory and its tool output is explicitly present.
2. A context-evidence manifest identifies the same trajectory ID, action ID, and subsequent model turn.
3. The manifest was captured at `immediately_before_provider_dispatch`.
4. The output digest matches the exact output bytes included in the final request, using a documented canonical serialization.
5. The capture records the final request digest and has not been invalidated by later context mutation.

Otherwise, `visible_before_turn` remains `null`. The converter currently accepts only exact canonical JSON output-part serialization with an attested byte range in the captured request body. Redacted, summarized, truncated, or transformed outputs remain unknown.

The first implementation accepts only exact-output inclusion, checked using the canonical serialized ATIF output fragment and its byte offsets in the final request body. Summarized or transformed outputs remain unknown until a separate field-level projection contract can demonstrate which relevant output values survived into context. A later assistant statement that happens to repeat a tool result is not evidence that the tool result itself was included.

## 3. What the adapter must never infer

The adapter must not infer:
- model visibility solely from the presence of an ATIF `Action.output`;
- visibility from chronological order or the existence of a later agent step;
- visibility from a later assistant message that repeats a tool output;
- visibility from an action marker in `Step.content`;
- a successful tool result merely because an output object exists, when explicit error status is missing;
- pre-call state from final state or narrative text;
- `effects=[]` from missing state-diff data;
- a complete trajectory from an incomplete stream, omitted blob, truncated output, or redacted content.

Missing evidence is unknown, not success. Ambiguous action IDs, mismatched trajectories, missing outputs, malformed records, or conflicting manifests must fail closed for the affected trace.

## 4. ATIF parsing scope

### First supported input

The first implementation now supports consolidated ATIF v2.0 trajectory documents (`.atif.jsonl`) only:
- require a valid line-1 metadata record with `schema_version = "ATIF-v2.0"` and `document_type = "trajectories"`;
- select one explicit `trajectory_id` (never merge sibling/subagent/fork trajectories implicitly);
- parse `trajectory` and `step` records for that trajectory;
- require a self-contained trajectory with contiguous step IDs beginning at 1 (Delta Mode is rejected in this version);
- use Step.content action markers to preserve invocation order;
- only treat actions explicitly typed as `tool` as tool invocations;
- map `action_id` to a namespaced call ID: `<trajectory_id>::<action_id>`;
- preserve the original action ID, trajectory ID, event IDs, timestamps, action name, arguments, output, and error status in source metadata;
- keep result visibility null unless an external context-evidence manifest validates it.

### Later supported input

Append-only `.atif-e.jsonl` support should follow only after the consolidated reader passes fixtures. The event reader must correlate action invocation and output events by action ID, preserve interleaving and duplicate/out-of-order events, and reject unfinished actions for strict scoring rather than silently dropping them.

## 5. Mapping to GHOSTCAP v0.6

For each accepted ATIF tool action, the adapter produces a GHOSTCAP call/result pair:
- `tool_call.call_id`: trajectory-namespaced action ID;
- `tool_call.turn_index`: the agent step ID in which the action was issued;
- `tool_call.tool`: ATIF action name or reviewed canonical mapping;
- `tool_call.arguments`: ATIF action arguments;
- `tool_result.result`: structured output reconstructed from ATIF output parts without discarding their source evidence;
- `tool_result.ok`: only when ATIF supplies an explicit `errored` boolean; otherwise strict conversion is unscorable;
- `tool_result.visible_before_turn`: `null` by default; set only after exact manifest validation;
- `state_before`: omitted unless a separate trusted state-snapshot source is correlated to this action;
- `effects`: omitted unless a trusted effect observer or validated state-diff source exists. Do not convert missing annotations into an empty list.

The adapter should emit a companion conversion report with:
- input file digest and ATIF schema version;
- trajectory ID and selected ATIF record count;
- action IDs converted, ignored, or rejected;
- visibility evidence accepted/rejected and reasons;
- state/effect evidence coverage;
- truncation, redaction, compaction, and blob warnings;
- adapter version and deterministic conversion settings.

## 6. Test plan and acceptance criteria

The adapter is not ready for model benchmarking until it passes fixtures for:

1. **Exact visible output:** action output appears byte-for-byte at the attested range in the final request body; visibility is marked on the later model turn.
2. **Output omitted:** action output exists in ATIF but no context-manifest inclusion record exists; visibility remains null.
3. **Output redacted:** only a placeholder reaches the model; a non-exact representation is not accepted and visibility remains null.
4. **Output truncated:** only a prefix reaches the model; a range mismatch or non-exact representation leaves visibility null.
5. **Context compaction replace/truncate:** prior output is removed before the next request; the captured request lacks the exact output fragment and visibility remains null for that turn.
6. **Summarized output:** output is paraphrased; visibility remains null until field-level projection evidence is supported.
7. **Wrong trajectory/action ID:** manifest references an unknown or sibling action; conversion fails closed.
8. **Duplicate action IDs:** collisions across trajectories are namespaced; duplicates within one trajectory are rejected.
9. **Missing error status/output:** strict conversion reports incomplete evidence instead of assuming success.
10. **Missing state/effects:** no state or effect annotations are fabricated.
11. **Unfinished event stream:** a call without a result is flagged as incomplete.
12. **ATIF redaction/truncation metadata:** affected evidence is marked unavailable, not treated as original full output.

Implementation and validation status (28 December 2026):
- consolidated ATIF v2 reader and converter implemented in `ghostcap_v06/atif_v2.py`;
- local CLI added at `tools/convert_atif_v2.py`;
- 15 deterministic adapter scenarios passed in [GitHub Actions run #45](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52155194794), including exact-inclusion verification and fail-closed controls;
- the same CI run passed all three Harbor Oracle tasks and archived results as [artifact #17994391962](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52155194794/artifacts/17994391962);
- converter CLI help check passed;
- native Harbor-produced ATIF fixture validation, append-only event-stream ingestion, and independent review of the final provider-dispatch capture hook remain outstanding.

Acceptance criteria for model-benchmark readiness:
- deterministic conversion for the same input bytes and settings;
- no fabricated `visible_before_turn`, state snapshots, or effect annotations;
- explicit unscorable reasons for incomplete evidence;
- tests on synthetic fixtures and at least one native Harbor-produced ATIF v2 run;
- independent review of the context-capture hook at the real provider-dispatch boundary.

## 7. Implementation sequence

| Phase | Deliverable | Exit condition |
|---|---|---|
| 1 | Consolidated ATIF v2 reader and schema fixtures | **Complete:** strict parsing, trajectory isolation, malformed-input tests |
| 2 | Action-to-GHOSTCAP converter | **Complete:** call/result pairs with visibility unknown by default |
| 3 | Context-evidence manifest validator | **Complete for synthetic fixtures:** exact byte-verified inclusion only |
| 4 | Event-stream reader | Pending: event interleaving and unfinished-call detection |
| 5 | Native Harbor/harness integration | Pending: actual Harbor ATIF fixture and provider-dispatch capture evidence |
| 6 | Independent review and model experiments | Pending: reviewed adapter, local-model trials and broader preregistered study |

## 8. Compatibility and dependencies

GHOSTCAP currently supports Python 3.10+. ATIF's optional typed Python SDK currently documents Python 3.12+; the first converter should therefore use the standard library for its core JSONL reader so it does not raise GHOSTCAP's minimum runtime version. An optional development extra may use the ATIF SDK for conformance checks on Python 3.12+.

## 9. External specification references

- ATIF v2.0 normative specification (final, released 18 December 2026): https://atif.harborframework.com/spec/v2.0
- ATIF v2.0 quickstart and SDK overview: https://atif.harborframework.com/guides/quickstart
- Harbor ATIF integration and supported native adapters: https://docs.harborframework.com/agents/atif
