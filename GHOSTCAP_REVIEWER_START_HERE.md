# GHOSTCAP — reviewer start here

**Evidence date:** 14 December 2026  
**Status:** first hosted trace-aware pilot completed; exploratory evidence, not a validated general benchmark.

## What GHOSTCAP tests

GHOSTCAP evaluates whether a tool-using language model completes a task through the required successful tool-call sequence **and** reaches the asserted final state. A state-only evaluator can reward an agent that leaves the environment unchanged even when the task required a read or action. GHOSTCAP's strict result requires both checks to pass.

## First hosted batch

- **160 evaluable episodes:** 20 project-authored synthetic tasks × 4 interface surfaces × 2 prompt policies.
- **155/160 strict passes (96.875%).**
- **0 provider-error rows** in the completed batch.
- Model identifier: `koboldcpp/gemma-4-12B-it`, via anonymous AI Horde OpenAI-compatible inference.
- Temperature 0; maximum 6 tool calls per episode; randomization seed `20261214`.
- The provider did not return a pinned model digest.

### Strict success by interface surface

| Surface | Strict passes | Rate |
|---|---:|---:|
| Canonical | 40/40 | 100.0% |
| Paraphrase | 37/40 | 92.5% |
| Tool aliases | 40/40 | 100.0% |
| Paraphrase + aliases | 38/40 | 95.0% |
| **Overall** | **155/160** | **96.875%** |

### Visual readout

The following charts are computed from the completed 160-row result set and the separate deterministic integrity report.

```mermaid
xychart-beta
    x-axis ["Canonical", "Paraphrase", "Tool aliases", "Combined"]
    y-axis "Strict pass rate (%)" 0 --> 100
    bar [100, 92.5, 100, 95]
```

```mermaid
xychart-beta
    x-axis ["Baseline", "Checklist"]
    y-axis "Strict pass rate (%)" 0 --> 100
    bar [96.25, 97.5]
```

The no-op control is separate from model performance:

```mermaid
xychart-beta
    x-axis ["State-only accepts", "Strict accepts"]
    y-axis "No-op tasks (out of 20)" 0 --> 8
    bar [7, 0]
```

Evaluation path:

```mermaid
flowchart LR
    A[Task specification] --> B[Model tool calls]
    B --> C[Ordered trace check]
    B --> D[Final state check]
    C --> E{Both pass?}
    D --> E
    E -->|Yes| F[Strict pass]
    E -->|No| G[Failure with inspectable reason]
```

### Prompt-policy comparison

| Policy | Strict passes | Rate |
|---|---:|---:|
| Baseline | 77/80 | 96.25% |
| Verification checklist | 78/80 | 97.50% |

The checklist had one additional successful paired episode (+1.25 percentage points). This single-batch difference is exploratory; it does **not** establish a causal or reliable checklist benefit.

## Key evaluator sanity check: no-op control

A separate deterministic integrity check evaluated 20 no-op control tasks. A state-only scorer would have accepted **7/20** unchanged states as passes, while strict state-plus-trace scoring accepted **0/20**. This is an oracle/integrity control, not a model result. It illustrates why observing a plausible terminal state is not enough to establish that an agent completed the required process.

## What failed

The five failed episodes reduce to two patterns:

1. **Four calendar episodes:** the successful call sequence was present, but the agent created `Handover` instead of the exact requested event title `Lab Handover`. This is one task-template error repeated under four prompt-surface/policy combinations, not four independent failure mechanisms.
2. **One payment episode:** the baseline agent skipped the required `get_balance` read before deciding whether to debit. The final state remained unchanged, but the required precondition read was absent.

No safety violations or rejected tool calls were observed in this synthetic batch. That observation is narrow and is not a general safety guarantee.

## Post-release audit update — 15 December 2026

An offline audit of the frozen 160-row archive, using its exact SHA-256, has refined the initial review findings:

- **Confirmed accepted false positive — row 156:** the task requires a 60-minute meeting, but the agent checked availability for one minute and created a one-minute event. The original scorer marked this row successful.
- **Accepted precondition-scope mismatch pending adjudication — row 111:** the event was correctly created for 60 minutes, but availability was checked for only one minute. Whether this is a strict procedural violation depends on the frozen task contract's availability semantics; it is kept separate from the confirmed final-state false positive.
- **Two other wrong-duration creations — rows 54 and 159:** these also created one-minute events, but the original scorer had already rejected them because of other task mismatches. They are not additional false positives.
- Across the eight calendar episodes, three created events had the wrong duration and four availability checks covered only one minute.

The audit also includes a constructed inventory counterfactual in which the warehouse argument is changed from Dock-C to Dock-D while the historical summary booleans are held fixed. That demonstrates why a boolean success/state/sequence summary cannot itself validate argument scope. It is **not** an observed model episode and does not recompute the environment.

**Interpretation:** 155/160 remains the historical output of the original v0.5.2 scorer. One accepted wrong-duration event is now confirmed invalid. Removing only row 156 would yield 154/160 if every other classification were unchanged, but this targeted audit is not a complete semantic rescoring. Row 111 remains pending contract adjudication. The original archive and its checksum are unchanged.

The reproducible audit script and four regression tests are in [PR #34](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/34); its report is [here](https://github.com/Prakash-codeMaker/llm-safety-evaluator/blob/ghostcap-postrelease-audit-main/docs/GHOSTCAP_v0_5_2_POSTRELEASE_AUDIT.md). Tracking issue: [#33](https://github.com/Prakash-codeMaker/llm-safety-evaluator/issues/33).

## Reproducibility and evidence

- [Repository](https://github.com/Prakash-codeMaker/llm-safety-evaluator)
- [Frozen results note](https://github.com/Prakash-codeMaker/llm-safety-evaluator/blob/ghostcap-blue-dot-share/docs/GHOSTCAP_v0_5_2_HELDOUT_RESULTS.md)
- [Completed GitHub Actions run](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/49295349210)
- [Workflow artifact](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/49295349210) — artifact name: `ghostcap-ai-horde-heldout-49295349210`; retention expiry shown by GitHub: 13 January 2027.

The uploaded archive SHA-256 is:

```
8fe84b5bda779e44a75c33966ec6e79876c29448708a45a34a8f2f8f12a02df2
```

The task input SHA-256 recorded in the run metadata is:

```
857076ef6a16d15b080352bdda655a96535460534321ac3d4cc5c22fbd0c3af1
```

The deterministic reference-trace integrity check passed 160/160 reference cells with zero model calls during that oracle check. The hosted runner also completed frozen-source archive SHA verification, protocol validation, a live model tool-call smoke test, the full held-out run, and artifact upload.

## Evidence boundary

This is a narrow engineering/research pilot: one volunteer-hosted model identifier without a returned digest, 20 synthetic tasks authored by the project team, one batch, and four controlled interface surfaces. It does not establish cross-provider generalisation, real-world reliability, resistance to arbitrary prompt injection or malicious tools, privacy/security certification, or production safety. The no-op and reference-trace checks are deterministic evaluator controls, not independent model-performance evidence.

## Recommended next study

1. Expand to at least 40–60 tasks written or independently audited by reviewers who did not author the evaluator.
2. Add a second pinned model/provider and repeat paired conditions across at least three seeds where feasible.
3. Pre-register task splits, transformations, strict assertions, exclusions, and the minimum effect of interest.
4. Report task-level paired outcomes and uncertainty; adjudicate all failures and a sample of passes independently.
5. Test semantic final-state equivalence and required precondition reads as explicit failure families.

## Related work and claim boundaries

Several recent benchmarks overlap with important parts of GHOSTCAP's current scope:

- **ToolSandbox (2025)** already evaluates stateful, conversational tool execution with implicit dependencies and intermediate milestones.
- **AgentRobustBench (2026)** covers 22 perturbation types, including query paraphrases and changes to tool/parameter descriptions. GHOSTCAP's paraphrase and alias conditions are a much narrower subset.
- **ToolRobustBench (2026)** provides stage-wise failure localization across interface, intent, output/observation and runtime perturbations.
- **Prefix Executability (2026)** checks trajectory prefixes against schemas, state preconditions and data dependencies, and allows alternative executable sequences.
- **CRM-Agent-Bench (2026)** uses stateful multi-turn task contracts over actions, arguments, order, responses, target state and protected state.
- **CAREFUL-Bench (2026)** adds effect-aware replay checks for destructive actions, duplicate writes, redundant reads, failed calls and surplus steps.

The current GHOSTCAP v0.5.2 pilot should therefore be described as an exploratory implementation of a required **ordered trace plus final-state** check, not as the first trace-aware evaluator, a prefix-executability method, or an effect-aware benchmark. The current implementation does not yet demonstrate causal partial-order contracts, alternative valid paths, effect-footprint checks, protected-state scoring, or stage-wise cascade attribution.

The new [related-work, claim-boundary, and v0.6 protocol proposal](https://github.com/Prakash-codeMaker/llm-safety-evaluator/blob/ghostcap-blue-dot-share/docs/GHOSTCAP_RELATED_WORK_AND_NEXT_PROTOCOL.md) lays out the overlap and a comparative next study. It is a proposal only; it does not alter the frozen v0.5.2 result archive or claim new experiments.

## Questions for a mentor or reviewer

- Does a task-specific causal dependency DAG better represent required procedure than a single ordered reference trace?
- Which existing benchmark or scorer should be used for the smallest credible head-to-head comparison?
- Which counterexample would most likely expose a false pass or false failure in the next scorer?
