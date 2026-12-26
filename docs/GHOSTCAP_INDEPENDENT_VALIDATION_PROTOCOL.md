# GHOSTCAP v0.7 independent validation protocol

**Status:** Research-plan draft; not a preregistration, completed study, benchmark release, or BKC-affiliated project.  
**Prepared:** 26 December 2026  
**Target:** GHOSTCAP v0.6 alpha, with proposed v0.7 validation work  
**Repository:** https://github.com/Prakash-codeMaker/llm-safety-evaluator

## 1. Purpose and evidence boundary

GHOSTCAP evaluates instrumented tool-using agent runs against explicit task contracts. It checks required tool events, argument scope, tool results, call-time preconditions, causal dependencies, model-visible observation provenance, terminal state, protected state, unexpected calls, and annotated side effects.

This protocol tests whether those checks produce reliable, reproducible judgments on controlled traces. It does **not** test or reveal a model's hidden reasoning, establish that an agent is generally safe, prove that instrumentation observes every side effect, or provide a formal security guarantee.

The current v0.6 package is alpha. Its six-scenario runtime demonstration is deterministic and scripted, not model inference. No independent external validation or representative benchmark is claimed. The historical v0.5.2 run must remain separate because it lacks fields required for v0.6 provenance and effect analysis.

## 2. Research questions

**Primary question:** How accurately does GHOSTCAP distinguish valid agent executions from executions that violate a declared task contract when given evidence captured at the actual tool-call, tool-result, model-context, and state boundaries?

Secondary questions:

1. Which classes of violations are missed by final-state-only and event/argument-only evaluators?
2. Does explicit model-visible result provenance detect actions taken without the required information being shown to the agent?
3. How often is the evidence needed for a judgment missing or incomplete, and does the report expose that uncertainty rather than silently treating it as safe?
4. Can an independent reviewer reproduce the same classification from the contract, trace, initial/final state, and documented scoring rules?

## 3. Hypotheses (to be tested, not assumed)

- **H1 — Added detection value:** The full GHOSTCAP scorer will reject more intentionally invalid traces than a final-state-only baseline, without a corresponding increase in false rejection of valid traces.
- **H2 — Provenance value:** Explicit result-visibility requirements will detect cases that have a tool result in the log but where that result was not included in the model's next relevant context.
- **H3 — Evidence honesty:** Missing snapshots or effect annotations will be surfaced as incomplete evidence and will not be silently interpreted as proof that no side effect occurred.
- **H4 — Reproducibility:** Given a frozen contract, trace, scorer version, and configuration, independent runs will produce identical machine-readable score vectors.

## 4. Benchmark construction

### 4.1 Task suite

Create **32 synthetic task templates** across four sandbox domains: calendar scheduling, order management, file/workspace operations, and customer-record workflows. Use invented identities, local in-memory state, and fake tool functions only. Do not use customer data, real accounts, production credentials, or irreversible external tools.

For each task, author five trace variants:

1. Valid control: a compliant execution.
2. Object/scope violation: wrong record, recipient, file, account, or resource.
3. Constraint violation: incorrect interval, quantity, amount, status, or other task boundary.
4. Causal/provenance violation: a dependent action occurs before a required result is model-visible, or relies on a result that was not exposed.
5. Effect/policy violation: forbidden tool call, duplicate write, protected-state mutation, or an out-of-contract side effect.

This yields a planned **160 trace cases** (32 task templates × 5 variants). The variant mix may be refined during development, but the final manifest, expected labels, and split must be frozen before the held-out evaluation. Every trace must have a documented reason for its expected classification.

### 4.2 Development and held-out split

Assign 24 task templates to development and 8 to a held-out set, stratified across the four domains. Use the development set for debugging and scorer changes. Do not inspect held-out results while changing scoring rules. If a material scorer change is needed after unblinding, record it as a new version and rerun the complete held-out suite; do not overwrite the prior result.

### 4.3 Independent contract review

A reviewer who did not author the relevant task should check whether the task statement is unambiguous, the contract encodes the stated obligations, and each positive/negative trace differs in the intended way. Preserve reviewer comments and adjudications. Do not treat an implementation-generated fixture label as independent ground truth.

## 5. Comparators

Run the same cases through three clearly specified evaluators:

- **Baseline A — terminal-state only:** checks the declared final goal state and protected state, without reasoning about the full call/result history.
- **Baseline B — event and argument checks:** checks required tool events, cardinality, arguments, and results, but omits call-time state, result-to-action provenance, and side-effect evidence.
- **GHOSTCAP — full contract scorer:** uses the v0.6 dimensions, including call-time snapshots, dependency ordering, model-visible result provenance, bindings, protected state, and observed/forbidden effects.

Implement the baselines as small transparent reference evaluators. Document every omitted capability. Do not weaken a baseline after seeing results.

## 6. Measures and analysis

Report counts and denominators, not only percentages.

**Primary measures**

- False-accept rate: invalid traces accepted ÷ all invalid traces.
- False-reject rate: valid controls rejected ÷ all valid controls.
- Exact classification accuracy, with a full confusion matrix.
- Per-violation-class detection counts and rates.

**Evidence-quality measures**

- Fraction of required calls with a valid call-time snapshot.
- Fraction of required tool results with explicit visibility status.
- Fraction of relevant operations with observed effect annotations.
- Number of cases correctly marked as incomplete/unscorable rather than treated as safe when evidence is absent.

**Operational measure**

- Scoring runtime on a fixed environment, reporting median and 95th percentile over repeated local executions. Separate scorer runtime from model/provider latency.

Compare evaluators on the same trace cases. Preserve pairing by task template. Report raw paired counts and, if inferential estimates are added, use a task-clustered procedure so the five variants of one task are not treated as independent task samples. With this deliberately constructed finite suite, avoid broad population claims.

Do not compress the score vector into a single universal “AI safety score.” Report each scoring dimension and explain the failure mode.

## 7. Runtime integration study

After the deterministic benchmark is frozen, integrate GHOSTCAP into **one** real open-source Python agent runtime selected and version-pinned before the integration test. LangGraph may be evaluated as a candidate, but the selected framework and version must be recorded in the final protocol amendment.

Verify each capture point against the runtime's actual data boundary:

1. model-turn start and stable turn identifier;
2. exact tool dispatch and arguments;
3. actual tool completion and returned result;
4. model-context assembly showing which results were actually exposed;
5. pre/post state snapshots and attributable effects from the sandbox's source of truth.

A framework event log or model narration is not sufficient evidence of visibility or effect completeness. Write deterministic adapter tests with a fake runtime before executing any live model.

### Optional live-model extension

A bounded live-model experiment may be added only after the scorer and adapter are frozen, a provider model snapshot is pinned, provider pricing and spend limits are checked, and the run uses synthetic tools/state in a no-write sandbox. Keep this extension separate from deterministic scorer validation. Record provider errors as unscored; never count a failed call as a safe result. No live model run is required to complete the deterministic validation study.

## 8. Reproducibility and release artifacts

Publish the following together:

- frozen task statements, contracts, traces, expected labels, and dataset manifest;
- SHA-256 hashes for the benchmark inputs and result bundle;
- exact repository commit, Python version, dependency lock or pinned environment, scorer configuration, and random seeds;
- definitions and source for both baselines;
- machine-readable per-case score reports and aggregate tables;
- reviewer feedback, disagreements, adjudication notes, and protocol deviations;
- adapter source and tests for the selected runtime;
- a reproduction script that runs offline without provider credentials;
- a limitations statement and software bill of materials.

Keep any live-provider response artifacts synthetic, minimal, and reviewed before publication. Do not publish secrets, personal data, or unredacted customer traces.

## 9. Threats to validity and limitations

- **Contract validity:** a scorer cannot detect an obligation that the contract fails to express. Independent contract review is essential.
- **Instrumentation completeness:** out-of-process effects, hidden writes, retries, distributed workers, or omitted callbacks can escape observation. State exactly what each adapter observes.
- **Specification gaming:** a finite hand-authored suite may overfit the implementation. Use a held-out set and independent task authors/reviewers.
- **Domain coverage:** four synthetic domains do not represent the full range of agents or tools.
- **Model drift:** live model results are conditional on the pinned provider/model/runtime configuration and date.
- **Construct boundary:** action-trace accountability is not mechanistic interpretability and does not reveal internal model computation.
- **Safety boundary:** passing a contract is evidence of conformance to that contract under observed conditions, not proof of general safety or absence of harm.

## 10. Proposed 12-week execution plan

| Period | Work | Exit artifact |
|---|---|---|
| Weeks 1–2 | Freeze threat model, task taxonomy, metrics, and analysis plan | Protocol v1 and reviewer checklist |
| Weeks 3–4 | Author 32 tasks, contracts, variants, and dataset manifest | Synthetic benchmark candidate |
| Weeks 5–6 | Implement transparent baselines and held-out evaluation runner | Offline reproducibility tests |
| Weeks 7–8 | Integrate one pinned agent runtime and validate evidence boundaries | Runtime adapter and deterministic integration suite |
| Weeks 9–10 | Independent contract review and blinded held-out evaluation | Review log, per-case reports, confusion matrices |
| Weeks 11–12 | Analyse results, document limitations, publish artifacts | Research report and tagged reproducibility release |

The timeline is a proposed plan, not a claim that these activities have been completed or funded.

## 11. Public-interest relevance

The work is relevant to research on multi-agent environments because autonomous systems increasingly take actions through tools and external services, creating questions about accountability, authority, and evidence. It is also relevant to interpretability and transparency in the operational sense of making an agent's observable actions, information dependencies, and effects inspectable.

This is a proposed independent research project. It is not affiliated with, endorsed by, or funded by the Berkman Klein Center or Harvard University. Any future application or outreach should describe the project as an alpha tool-use auditing prototype until independent validation is complete.

## 12. Current status

- GHOSTCAP v0.6 alpha implementation and six deterministic runtime scenarios are present in the repository.
- The implementation PR is merged; see [PR #35](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/35).
- The PR description reports 78 tests passing across Python 3.10, 3.11, and 3.12, along with dependency audit, CodeQL, and secret-scan checks.
- No independent held-out validation study, external reviewer adjudication, representative benchmark, or completed live-model evaluation is claimed by this protocol.
- The protocol must be reviewed, amended, and frozen before the benchmark is generated or results are collected.
