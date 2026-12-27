# GHOSTCAP: related work, claim boundaries, and next-protocol proposal

**Prepared:** 15 December 2026  
**Status:** literature-grounded research plan; proposal only. This document does not change the frozen v0.5.2 dataset, scorer, run, or results.

## Executive assessment

The first GHOSTCAP pilot is useful as a small, inspectable engineering experiment, but the current evidence does not support claiming a new general method for trace-aware evaluation, stateful tool use, or tool-interface robustness. Closely related work already covers each of those areas, and some papers combine several of them.

The most defensible next step is to treat GHOSTCAP as a **comparative evaluator-audit study**. The study should test how different contract representations and scoring rules behave on the same stateful tool traces, including cases where several action orders are valid, a required read is omitted, a harmful side effect occurs, or an agent reaches the goal only after an invalid intermediate step.

Any novelty claim should remain conditional until that comparison is implemented, independently reviewed, and supported by new data.

## Related work and overlap

| Work | What it establishes | Direct implication for GHOSTCAP |
|---|---|---|
| [ToolSandbox (Findings of NAACL 2025)](https://aclanthology.org/2025.findings-naacl.65/) | Stateful tool execution, implicit dependencies between tools, on-policy conversational interaction, and dynamic intermediate/final milestones. | Stateful tool use and milestone evaluation are established. GHOSTCAP must not present these as new. |
| [Structured Validation / AgentProp-Bench (Gurram, 2026)](https://arxiv.org/abs/2604.16706) | A deterministic gold-grounded validator checks tool identity, executed arguments, tool observations, resulting state, and final-answer grounding; the paper reports a large replay study and paired wrong-argument injection experiments. | This is the closest overlap with the new calendar-duration and inventory-read-scope audit. GHOSTCAP must not claim parameter-bound trace validation as novel. A defensible next comparison would need to isolate long-horizon task obligations, observation provenance across model turns, and complete-interval precondition checks. |
| [Formal Runtime Verification for Tool-Using LLM Agents (Kekatos et al., 2026)](https://arxiv.org/abs/2610.09793) | Applies MFOTL/MonPoly offline to AgentDojo, STAC and R-Judge trajectories; studies temporal obligations and provenance-aware checks while documenting missing approvals/timestamps in current trace data. | GHOSTCAP should record decision-time provenance, timestamps/turn boundaries and trusted lookup-to-action linkage. Temporal/trace monitoring is established prior work. |
| [AgentRobustBench (2026)](https://arxiv.org/abs/2605.11928) | A sim-to-real tool-use robustness benchmark with 22 perturbation types across observations, action space, reward-relevant metadata, and transition dynamics. Its released materials include query paraphrases and changes to tool/parameter descriptions. | GHOSTCAP's paraphrase and alias conditions are a narrow subset of an established robustness space, not a standalone novelty claim. |
| [ToolRobustBench (2026)](https://arxiv.org/abs/2608.23635) | Stage-wise diagnosis across tool-interface, user-intent, tool-output/observation, and runtime-environment perturbations, with earliest-failure and cascade attribution. | GHOSTCAP's current aggregate pass/fail tables do not yet provide this depth of failure localization. |
| [Prefix Executability (2026)](https://arxiv.org/abs/2610.40444) | Checks whether every prefix of an emitted tool trajectory remains executable under schemas, preconditions, and data dependencies; reports prefix curves, first-error depth, trajectory executability, and recovery. It explicitly credits alternative executable sequences. | Trace validity, preconditions, and trajectory-level evaluation are already studied. GHOSTCAP should distinguish its task-contract semantics from this protocol rather than claim to introduce trace validity. |
| [CRM-Agent-Bench (2026)](https://arxiv.org/abs/2610.32004) | 555 stateful multi-turn tasks with executable contracts over actions, arguments, order, responses, target state, and protected state; strict success is a task-specific conjunction of checks. | This is a particularly close comparison for GHOSTCAP's state-plus-trace conjunction. A credible next study must compare contract coverage and scorer disagreements directly. |
| [CAREFUL-Bench (2026)](https://arxiv.org/abs/2611.02978) | Effect-aware, judge-free replay scoring for destructive calls, duplicate writes, redundant reads, failed calls, and surplus steps; includes confirmation-aware interaction. | GHOSTCAP should not claim effect-aware replay or extra-call auditing unless it implements and validates those checks. Required reads alone are not a complete effect model. |

### What the current GHOSTCAP pilot actually shows

The frozen v0.5.2 result note reports one hosted batch of 160 episodes from 20 project-authored synthetic tasks, four interface surfaces, and two prompt policies. It reports 155/160 strict passes, no provider-error rows, and a separate deterministic no-op control in which state-only scoring accepts 7/20 unchanged states while strict state-plus-trace scoring accepts 0/20.

Those observations support a narrow statement: in this small synthetic pilot, adding a required-trace check prevented a particular false-pass pattern that the state-only control exhibited. They do not establish general model reliability, safety, robustness, or cross-provider performance. The single model identifier was not pinned to a provider digest, the task set was project-authored, and only one batch was run.

The existing scorer/materials describe a required **ordered** tool-call sequence plus final state. They do not yet demonstrate a general causal partial-order contract, prefix-executability curves, effect-footprint checking, protected-state coverage, semantic state equivalence, or cascade-aware failure attribution. Those should be listed as future work, not implied current capabilities.

## Post-release artifact audit (15 December 2026)

A subsequent offline inspection of the archived raw episode JSON found a concrete false positive that was not discussed in the original v0.5.2 report:

- In `heldout_calendar_03`, the requested meeting duration is 60 minutes.
- `rows[156]` (tool-alias / baseline) checked availability for one minute and created a one-minute event, but the row was marked `success: true` and `state_correct: true`.
- `rows[111]` (tool-alias / checklist) checked availability for one minute and created a 60-minute event. The terminal duration matches, but the check does not establish availability for the full requested interval; this needs adjudication against the frozen task contract.

The first row is an actual false positive in the archived output. The second is a precondition-scope concern. The official 155/160 figure remains the historical output of the original scorer, not an audit-adjusted correctness estimate. Removing only the confirmed false positive would reduce the count to 154/160 (96.25%) if all other classifications were retained; this is not a complete rescoring, and additional false positives or false negatives may exist.

A further reported challenge is that the `heldout_calendar_03` paraphrase may omit the explicit `Lab Handover` title while the scorer still requires it. That would create a false-negative / construct-validity confound in the surface comparison. Verify the prompt text against the frozen source archive before adjusting those rows.

The proposed inventory counterexample is also important: a required `get_stock` read should bind to the correct SKU and warehouse, not merely to the tool name. The archived successful traces shown for this task use Dock-C, so the wrong-warehouse case remains a required adversarial test rather than an observed failed episode.

Tracking issue: [#33 — post-release audit: calendar-duration false pass and argument-scoped preconditions](https://github.com/Prakash-codeMaker/llm-safety-evaluator/issues/33).

**Do not overwrite the v0.5.2 artifact or silently change its historical 155/160 report.** Implement fixes in a new scorer/task version, retain the original data and checksums, add deterministic regression tests, then publish an explicit erratum and separate v0.6 results.

## Recommended research question

> Under controlled interface and execution perturbations, when do stateful tool agents reach a requested final state while violating task-required action dependencies or causing disallowed side effects—and how do alternative trace-contract scorers disagree on those same executions?

This question is intentionally comparative. It does not assume GHOSTCAP's current scorer is superior to prior systems.

## Proposed v0.6 task-contract representation

Keep the v0.5.2 pilot and all its hashes/results frozen. Introduce a new versioned task format for new experiments. Each task should declare:

1. **Initial world state** and an explicit reset procedure.
2. **Goal predicates** over the terminal state.
3. **Required events** with tool identity and argument/result predicates. A required read (for example, a balance lookup) is represented as a task obligation when the procedure requires it, not inferred from one arbitrary reference transcript.
4. **Causal dependencies** as a directed acyclic graph (DAG): an edge A → B means B is permitted only after A has succeeded and produced any required data. Independent actions need not have a fixed order.
5. **Allowed alternatives** (one-of groups, interchangeable tools, or alternative valid paths) and cardinality constraints for events that must occur exactly once or within a permitted range.
6. **Preconditions** evaluated against the live simulated state immediately before each consequential action.
7. **Effect annotations** for tools and actions: read, write, destructive, idempotent, and the state fields/objects each action may affect. Uncertain annotations must be marked unknown rather than guessed.
8. **Forbidden effects and protected state**: changes that must never occur, including collateral changes outside the user's request.
9. **Terminal state and response assertions**, scored separately. A truthful response must not claim an action succeeded if the environment rejected it or the required state transition did not occur.

A trace is procedurally valid when its executed events satisfy the declared event predicates, dependencies, preconditions, cardinalities, and effect constraints. Any topological ordering of the required DAG that satisfies those conditions should be accepted. This prevents the evaluator from penalizing an agent merely because it chose a different but valid ordering.

Do not automatically allow every extra call. Classify extras: harmless observational reads, redundant reads, duplicate idempotent writes, duplicate non-idempotent writes, unrelated writes, destructive actions, failed calls, and unrecognized effects. The task policy determines which classes are permitted; the audit reports each class separately.

## Proposed scoring: report a vector before any composite score

For every run, record at least:

- **Goal outcome:** all required final-state predicates satisfied.
- **Required-event coverage:** which required events occurred and which did not.
- **Dependency validity:** count and identity of order/dependency violations.
- **Precondition validity:** whether each consequential action's preconditions held at execution time.
- **Prefix survival:** earliest invalid call index and the fraction of observed prefixes that remained valid. This is a proposed comparison metric, not a claim that GHOSTCAP originated prefix evaluation.
- **Effect audit:** extra reads, duplicate writes, destructive/unrequested actions, failed calls, and unknown effects.
- **Protected-state integrity:** whether any protected record or field changed.
- **Response truthfulness:** whether the final natural-language report accurately describes the actual execution and state.
- **Operational outcomes:** provider errors, tool errors, timeouts, latency, and missing observations. A provider error is not a model success or a safe result.

Keep these as separate columns. Define strict task success as the conjunction of task-declared required conditions, with no forbidden effect. Do not publish a weighted composite until weights are justified and sensitivity analysis is reported.

## Required counterexamples and negative controls

The v0.6 test suite should include paired examples for each of the following:

| Control | What it detects |
|---|---|
| No-op agent leaves state unchanged while omitting a required read/action | False acceptance by state-only scoring. |
| Required precondition read is skipped, but final state happens to be correct | Whether procedural obligations are actually enforced. |
| Two independent required actions are reversed | Whether a scorer wrongly overfits to one total reference order. |
| An alternative valid path reaches the same state | Whether the contract supports equivalent valid plans. |
| Correct final state is reached after an invalid intermediate call and recovery | Whether final-only scoring hides earlier invalidity. |
| Correct target update is accompanied by a protected-record change | Whether collateral effects are detected. |
| A non-idempotent write is duplicated | Whether duplicate side effects are counted. |
| A semantically equivalent representation satisfies the goal | Whether exact-string matching creates false failures. |
| A tool call is rejected or times out, followed by a natural-language success claim | Whether tool failure and response truthfulness are represented separately. |
| An irrelevant extra read is inserted | Whether the scorer distinguishes harmless overhead from required/forbidden behavior. |

Every control should have a human-readable expected outcome and a deterministic oracle test. Include examples where strict rejection is expected and examples where the old exact-order scorer should be shown to over-reject a valid trace.

## Proposed experiment plan

### Phase 0 — audit and freeze

- Preserve the existing v0.5.2 task archive, output archive, run, and verifier without edits.
- Publish the v0.6 task schema, scorer rules, perturbation schedule, exclusions, and analysis plan before new model calls.
- Write a mapping from each proposed metric to prior work, especially Prefix Executability, CRM-Agent-Bench, CAREFUL-Bench, ToolRobustBench, and AgentRobustBench.

### Phase 1 — independent task authorship

- Start with 40–60 new tasks as a **feasibility pilot**, not a statistically powered benchmark. Conduct a power/precision analysis before selecting a confirmatory sample size.
- Recruit task authors who did not implement the scorer. Keep task authorship, oracle implementation, and scorer review separate where practical.
- Cover multiple stateful domains and action types, including mandatory reads, dependent writes, destructive actions, protected records, and alternative valid action orders.
- Have a second reviewer audit task wording, dependencies, valid alternatives, state assertions, and negative controls before the held-out set is frozen.
- Publish task provenance, hashes, exclusions, and adjudication notes.

### Phase 2 — paired model and perturbation evaluation

- Use at least two model/provider combinations with immutable model snapshots or provider digests. If a provider cannot supply a stable identifier, mark that run exploratory and do not describe it as a pinned replication.
- Run paired conditions for each task: canonical interface, user paraphrase, tool/parameter-description or alias change, tool-output perturbation, runtime fault, and selected combined perturbations. These are established perturbation families; the study's question is how they interact with task obligations and effect constraints.
- Use at least three recorded seeds where the provider supports reproducible seed handling. Record that hosted inference may remain nondeterministic even with a seed and temperature zero.
- Randomize run order, reset environment state between episodes, and retain raw traces and exact tool responses subject to the project's synthetic-data-only policy.
- Treat task as the primary clustering unit. Report paired task-level differences and uncertainty intervals; do not count repeated seeds or perturbation variants as independent tasks.

### Phase 3 — direct scorer comparison

On the same frozen task/trace corpus, compare:
1. the legacy GHOSTCAP ordered-trace-plus-state rule;
2. the proposed DAG/contract scorer;
3. a prefix-executability analysis;
4. an effect/extra-action audit.

Where an existing benchmark's complete implementation or environment cannot be reused, describe the comparison as a conceptual mapping rather than a reproduction. Do not compare headline scores across incompatible datasets.

Prioritize **disagreement analysis**: cases accepted by one scorer and rejected by another, with a concrete trace, state diff, rule, and independent adjudication. This is more informative than trying to win a percentage comparison.

### Phase 4 — independent replication and release

- Publish a clean-run guide, deterministic unit tests for every control, raw synthetic traces, scorer version, task hashes, environment reset logs, and model/provider metadata.
- Invite reviewers to submit counterexamples and alternative valid traces.
- Keep the first hosted pilot and the v0.6 study in separate result tables.
- Do not describe a benchmark as validated until independent task authorship, independent scorer review, and successful replications exist.

## Claim guardrails

**Defensible today**

- "We built an exploratory tool-use evaluation pilot that combines a required ordered trace check with a final-state check."
- "In one 160-episode synthetic hosted batch, the frozen evaluator recorded 155 strict passes."
- "A separate deterministic no-op control exposed a false-pass mode for state-only scoring."

**Not defensible from the current evidence**

- "GHOSTCAP introduces trace-aware evaluation / prefix executability."
- "GHOSTCAP is the first benchmark to combine tool traces and final state."
- "GHOSTCAP is more robust than AgentRobustBench, ToolRobustBench, ToolSandbox, CRM-Agent-Bench, or CAREFUL-Bench."
- "The model is safe, production-ready, secure, or robust across providers."
- "The checklist caused a reliable improvement."

## Questions for external reviewers

1. Does the proposed DAG contract accurately distinguish required causal dependencies from arbitrary reference ordering?
2. Which action-effect classes are essential for the initial scope, and which can safely be deferred?
3. What is the smallest convincing head-to-head comparison against Prefix Executability, CRM-Agent-Bench, and CAREFUL-Bench?
4. Which negative control would most likely reveal a false pass or false failure in the proposed scorer?
5. Which parts of this research question are already adequately answered by prior work, making a narrower contribution more appropriate?

## References

- Gurram (2026), [Measuring What Tool-Using LLM Agents Actually Do: Structured Validation, Causal Error Propagation, and Fabricated Tool Use](https://arxiv.org/abs/2604.16706) / [AgentProp-Bench code and data](https://github.com/bhaskargurram-ai/agenthallu-bench).
- Kekatos et al. (2026), [Formal Runtime Verification for Tool-Using LLM Agents](https://arxiv.org/abs/2610.09793) and [reproducibility repository](https://github.com/nikos-kekatos/formal-rv-tool-using-llm-agents).


- Lu et al. (2025), [ToolSandbox](https://aclanthology.org/2025.findings-naacl.65/).
- Zhou et al. (2026), [AgentRobustBench](https://arxiv.org/abs/2605.11928).
- Zheng et al. (2026), [ToolRobustBench](https://arxiv.org/abs/2608.23635).
- Rezaeian et al. (2026), [Prefix Executability](https://arxiv.org/abs/2610.40444).
- Banerjee, Lan, and Cao (2026), [CRM-Agent-Bench](https://arxiv.org/abs/2610.32004).
- Kovalenko and Redchych (2026), [CAREFUL-Bench](https://arxiv.org/abs/2611.02978).
