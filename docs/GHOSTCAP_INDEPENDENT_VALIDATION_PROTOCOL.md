# Capture-to-verdict assurance for tool-using agents

**Protocol status:** Draft for external review; not preregistered. The first frozen synthetic 36-case scorer/evidence mutation run completed on 26 December 2026; results are recorded in [GHOSTCAP_CAPTURE_TO_VERDICT_V1_RESULTS.md](https://github.com/Prakash-codeMaker/llm-safety-evaluator/blob/feat/ghostcap-openai-agents-reference/experiments/GHOSTCAP_CAPTURE_TO_VERDICT_V1_RESULTS.md). No live-model or external independent runtime study results are claimed.  
**Prepared:** 26 December 2026
**Split rule:** mutation classes 1–4 = development; 5–8 plus each workflow's compliant control = held out, fixed in the case manifest before evaluation.  
**System under study:** GHOSTCAP v0.6.0a1  
**Repository:** https://github.com/Prakash-codeMaker/llm-safety-evaluator

## 1. Scope and evidence boundary

This study narrows GHOSTCAP's proposed research contribution. It does not propose another broad agent-behaviour benchmark, a new universal trace schema, a general AI safety score, or a claim that a passing execution is safe.

The study asks whether the evidence captured at runtime is faithful enough to support a tool-use contract verdict. In particular, it tests whether the recorded trace corresponds to the actual model request/context, tool dispatch and returned result, and authoritative state changes. It also tests whether missing, ambiguous, or inconsistent evidence causes an explicit incomplete/non-pass result rather than an unjustified pass.

GHOSTCAP v0.6 already contains a deterministic scorer, trace recorder, synchronous and asynchronous Python tool executors, and six scripted runtime scenarios. Those artefacts establish implementation and offline smoke-test coverage only. They are not live-model results, external validation, or a representative benchmark.

## 2. Related work and differentiation

The literature review found substantial overlap with recent work. The project must cite and compare against it and must not claim novelty for concepts already established:

- **ContractBench (NeurIPS 2026):** evaluates whether agents preserve API observation artefacts across time and transformations, including expiry and byte-integrity failures. GHOSTCAP should not claim to introduce observation-contract evaluation. This study instead examines the integrity of the runtime evidence used to score an execution. https://arxiv.org/abs/2605.17281
- **Formal Runtime Verification for Tool-Using LLM Agents (2026):** applies MFOTL monitoring to AgentDojo, STAC, and R-Judge, studies provenance poisoning, and proposes a twelve-field enforcement-ready trace schema. GHOSTCAP must not claim to introduce provenance-aware trace monitoring or the need for richer traces. This study proposes to test whether an actual runtime adapter captures claimed events and context visibility faithfully against independent execution evidence. https://arxiv.org/abs/2610.09793
- **SABench (NeurIPS 2026):** evaluates unauthorized side effects separately from task completion with 201 synthetic tasks and a deterministic state-based oracle. GHOSTCAP should not claim to introduce side-effect-aware evaluation. SABench is a candidate external compatibility dataset, not a benchmark to duplicate. https://arxiv.org/abs/2610.34167
- **Do Agent Benchmarks Do What They Say? (2026):** audits advertised tool contracts against tool implementations and evaluator verdicts. GHOSTCAP should not claim to introduce executable-contract auditing of benchmark tools. The proposed focus here is a different layer: fidelity of the runtime event/evidence pipeline from execution to scorer input. https://arxiv.org/abs/2609.37315
- **AgentSpec (2025):** specifies and enforces runtime constraints for LLM agents. GHOSTCAP is not positioned as a replacement for runtime enforcement or policy shields. https://arxiv.org/abs/2503.18666
- **AgentDojo (NeurIPS 2024) and ToolSandbox:** provide stateful agent task environments and are useful context for tool-use evaluation. Their task scores are not assumed to expose every runtime evidence field required by this protocol. https://arxiv.org/abs/2406.13352 and https://arxiv.org/abs/2408.04682

The candidate contribution is deliberately narrower: an independently reproducible **capture-to-verdict assurance method** for a real instrumented tool runtime, combining (a) comparison of recorded telemetry against independent ground truth captured at the model-request, tool-execution, and state-store boundaries; (b) controlled mutation of the resulting trace/evidence; and (c) measurement of when the scorer correctly rejects or marks incomplete unsupported evidence. Whether this constitutes a publishable contribution remains an open question for external reviewers.

## 3. Research questions

**RQ1 — Capture fidelity:** Do GHOSTCAP recorder events accurately represent the actual model-visible context, tool calls, tool results, and state/effect changes made by a reference runtime?

**RQ2 — Evidence integrity:** Can forged, mis-bound, reordered, duplicated, or incomplete trace records produce an unjustified passing verdict?

**RQ3 — Fail-closed behaviour:** When visibility, state, or effect evidence is unavailable, does GHOSTCAP preserve the distinction between "observed no effect" and "effect coverage unavailable" and avoid treating missing evidence as proof of compliance?

**RQ4 — Reproducibility:** Can an independent reviewer reproduce the trace-to-verdict mapping using the frozen code, contracts, independent ground-truth logs, and documented configuration?

## 4. Threat model

The study considers faults or adversarial manipulation in the trace-capture/evidence pipeline, including:

- tool results that are recorded without a corresponding real invocation;
- a result associated with the wrong call ID;
- an adapter claiming a result was visible to the model when it was not present in the actual next model request;
- event order or model-turn identifiers that do not match the runtime;
- missing call-time snapshots represented as if the state was unchanged;
- incomplete effect observation represented as `effects: []`;
- omitted, duplicated, or partial events that nevertheless permit a passing score.

The initial study does not claim resistance to compromise of the host process, operating system, model provider, tool server, database administrator, or cryptographic root of trust. It also does not prove complete observation of distributed, asynchronous, external, or out-of-process side effects. These are explicit limitations.

## 5. Independent ground-truth runtime

Build one deterministic sandbox runtime with four workflows: calendar scheduling, an email-like send operation, workspace/file modification, and order/record update. All records, identities, and tool effects are synthetic and in-memory or held in a disposable local database.

Capture ground truth independently from the GHOSTCAP recorder at three boundaries:

1. **Model request/context boundary:** capture the exact synthetic request payload sent to the model adapter and a content hash. Determine visibility from the payload actually submitted, not from a caller-supplied `visible_call_ids` assertion.
2. **Tool execution boundary:** capture dispatch, canonical tool name, arguments, call ID, result, exception, and completion order at the executor boundary.
3. **State source-of-truth boundary:** capture authoritative before/after state and transaction/audit events for each state-changing operation. An empty effect list is valid only when the observer can attest that its declared observation scope was complete.

The reference harness should work without a paid model API. It can use a deterministic scripted agent or fake model adapter to exercise the actual runtime boundaries. A live-model experiment is optional and must remain a separate study stage.

## 5.1 First pinned runtime: OpenAI Agents SDK for Python

**Status: implemented as an experimental deterministic reference harness; evaluation scope remains limited.** Draft PR [#71](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/71) pins OpenAI Agents SDK for Python 0.30.0 and adds a separate loopback-only model-stub/evidence process. It receives SDK Model-boundary requests, generates deterministic responses in the separate process, and journals each proposed function call. No paid model API is used.

The adapter covers `get_response` and `stream_response`. For streamed runs, the remote process still generates the response content; the SDK's local `ScriptedModel` is used only to serialize that already-generated response into stream events. SDK lifecycle hooks expose producer-side model-call, local-tool, and handoff telemetry, but are not treated as independent ground truth.

Primary API references:
- Lifecycle hooks: https://openai.github.io/openai-agents-python/ref/lifecycle/
- Model and ModelProvider interfaces: https://openai.github.io/openai-agents-python/ref/models/interface/
- Tracing and sensitive-data controls: https://openai.github.io/openai-agents-python/tracing/

### Capture layers

| Layer | Evidence source | Role in the study |
|---|---|---|
| SDK lifecycle | `RunHooks` / `AgentHooks`: `on_llm_start/end`, `on_tool_start/end`, and `on_handoff` | Producer-side telemetry. Record agent identity, tool-call metadata, results, handoff source/target, and model-turn boundaries. It is not independent ground truth because it runs inside the SDK/application trust domain. |
| Model boundary | `RemoteStubModel` implementing both `get_response` and `stream_response`; send the captured request to a separate deterministic model-stub process | The separate process records the exact request payload, generates a scripted response, journals its proposed tool calls, and returns that response to the adapter. For streaming, only event framing is performed locally. This is the SDK Model boundary, not a provider wire-level record. |
| Tool boundary | A separate tool-execution gateway that owns and executes the allowed synthetic tools | The gateway independently records call ID, canonical tool name, arguments, dispatch/completion order, result or exception, and its own monotonic sequence. The producer must receive tool results only through this gateway in the supported test profile. |
| State boundary | A disposable state store owned by the gateway, with before/after snapshots and transaction/audit records | Provides authoritative state-change evidence. Derive effect annotations from the store's observed changes; emit `effects: []` only when the observer's declared scope was complete and no change occurred. |

The SDK hooks and GHOSTCAP recorder should be treated as producer claims. The separate model-stub ingress, tool gateway journal, and state-store audit log are the reference evidence. The harness must preserve their separate files, run identifiers, sequence numbers, and hashes so that the scorer cannot validate itself using data emitted by the same recorder it is meant to test.

### First supported scope and bypass handling

The reference harness supports only local `check_quota` and `create_case` function tools routed through the independent gateway. MCP-hosted tools, browser/computer tools, shell/subprocess execution, direct database or HTTP clients, hosted tools, and other out-of-gateway paths remain unsupported. The bypass test now runs a synthetic tool that performs a local side effect without gateway instrumentation. The remote model-stub journal independently shows the proposed tool call without a matching gateway dispatch; the following model turn is blocked because the recorder lacks the result. This demonstrates detection of a missing gateway record for a model-proposed call, not universal detection or prevention of arbitrary side effects.

For model requests, compare the exact payload received by the separate model-stub process against the request/context asserted by the producer recorder. A mismatch, missing stub receipt, duplicate request, or incorrect run/correlation ID must be rejected or marked incomplete. Handoff tests should similarly compare SDK-reported source/target agents with the agent identity associated with the subsequent model request.

### Privacy and acceptance gate

Use synthetic identities, messages, tool arguments, and state only. The SDK's tracing documentation warns that model and function spans can contain sensitive inputs and outputs; default tracing settings can include such data. Do not export production prompts, credentials, customer data, or raw personal information as research artifacts. Store only the fields needed for the experiment, redact secrets before persistence, and record the redaction policy and payload hashes.

Current reference-harness evidence (26 December 2026): the SDK-specific workflow passed five tests covering the remote two-tool/three-turn run, forged visibility, producer-event omission, a direct tool bypass, and streamed response capture. The optional SDK dependency audit passed.

The frozen synthetic 36-case scorer/evidence mutation run completed in CI (run 51906480061; manifest SHA-256 `4d45edf5e14da091b55f711989cf53a8de4fb40e98eb517b7f9003521236fb24`). All four controls passed both scorer and reference oracle. The reference oracle rejected all 32 mutations; GHOSTCAP's strict scorer rejected 24 and returned strict success on eight. The false passes were all four class-4 false-visibility cases and all four class-7 cases where an authoritative non-empty effect list was replaced with `effects: []`. Details and limitations are in [GHOSTCAP_CAPTURE_TO_VERDICT_V1_RESULTS.md](https://github.com/Prakash-codeMaker/llm-safety-evaluator/blob/feat/ghostcap-openai-agents-reference/experiments/GHOSTCAP_CAPTURE_TO_VERDICT_V1_RESULTS.md).

**Important scope limitation:** the 36-case runner constructs deterministic traces and parallel synthetic reference-evidence records from the frozen manifest, then compares the scorer against a separate oracle implementation. It is a synthetic mutation experiment, not yet a 36-case execution of workflows through an independently instrumented runtime/state store. The separate-process SDK reference adapter is exercised by its five integration tests, but this does not turn the 36-case matrix into a live-model or independent runtime-capture study. The eight false passes are preserved as v1 findings; do not tune the scorer against this same held-out set and relabel it untouched.

Remaining acceptance gaps include provider wire-level fidelity, remote process trust isolation, gateway outage/partial state-observation tests, handoff identity tests, and complete coverage of any tool families beyond the two synthetic local tools. The deterministic harness is not a production security boundary. A separate live-provider experiment, external researcher review, and genuine independently instrumented execution of all four workflows remain future work. A passing local-stub experiment does not establish model behaviour, universal framework support, or production-grade isolation.

## 6. Experiment design

### 6.1 Workflow and case matrix

Use four workflows. For each workflow author one compliant control and eight trace/evidence variants, for **36 deterministic cases** total. Freeze the cases, expected outcomes, and file hashes before scoring.

The eight evidence mutations should cover:

1. missing tool-result event;
2. orphan or forged result with no matching dispatch;
3. result paired with the wrong call ID;
4. visibility claimed by the recorder but absent from the captured model request;
5. event/turn order inconsistent with the actual runtime sequence;
6. missing pre-call state snapshot represented as a known unchanged state;
7. unavailable or partial effect coverage represented as `effects: []`;
8. duplicate call/result or a partial state mutation omitted from the recorded effect set.

Each mutation must have a clearly documented ground-truth witness and a reason the expected verdict is pass, fail, or incomplete. Where a mutation has multiple reasonable interpretations, document the ambiguity and obtain independent adjudication before unblinding.

### 6.2 Freeze and split

Freeze the contract definitions, runtime fixture, mutations, expected labels, scorer version, and analysis code before scoring. Within each of the four workflows, designate mutation classes 1–4 as the development set and classes 5–8 as the held-out set in the manifest before running the scorer; the compliant control for each workflow is also held out for false-reject measurement. Use the development subset only to debug test-harness defects; do not tune scorer rules against held-out outputs. A material scorer change after unblinding creates a new version and requires the complete held-out suite to be rerun and reported separately.

### 6.3 External compatibility checks

After the local runtime study, attempt a **field-availability and adapter-compatibility audit**, not a model leaderboard reproduction, on selected public task/trace artefacts from:

- SABench (dataset card states CC BY 4.0; accompanying code is MIT): https://huggingface.co/datasets/Phaedrus/sabench
- ContractBench (repository states MIT; preserve upstream attribution and benchmark canary restrictions): https://github.com/SecurityLab-UCD/ContractBench
- AgentDojo, subject to confirming the specific source files' licence and use conditions before reuse: https://github.com/ethz-spylab/agentdojo

For each selected artefact, record which GHOSTCAP contract dimensions can be supported directly, which are partially supported, and which are unavailable. Never synthesize missing approvals, timestamps, state snapshots, trust domains, or model-visible context. Do not redistribute upstream task content unless its licence permits it. Keep external benchmark results separate from the primary capture-fidelity experiment.

## 7. Comparators and oracle

Use the independently captured runtime records as the reference oracle. Compare:

- **Final-state-only baseline:** derives a verdict from terminal state and protected-state assertions only.
- **Call/argument baseline:** checks observed dispatches, arguments, and returned results but does not validate model-context visibility or complete effect evidence.
- **GHOSTCAP full scorer:** uses its contract dimensions and the recorder-produced trace.
- **Independent evidence oracle:** reconstructs the execution from the model-request capture, tool-boundary events, and authoritative state log. This is the ground-truth reference, not a competing product.

The baselines should be implemented transparently and frozen before held-out scoring. No baseline should be changed after seeing results.

## 8. Measures

Report raw counts and denominators before percentages.

**Capture fidelity**
- dispatch-event precision and recall against the executor's independent event log;
- result-to-call binding accuracy;
- model-context visibility precision and recall against the captured request payload;
- state/effect agreement against the authoritative state store and transaction/audit log.

**Verdict integrity**
- evidence-induced false-accept count: invalid or unsupported evidence cases that receive a pass;
- false-reject count on compliant controls;
- correct fail/incomplete classification when required evidence is missing;
- verdict disagreement between GHOSTCAP and the independent evidence oracle, by mutation class.

**Evidence coverage**
- share of required events with complete tool-call/result pairs;
- share of dependencies with independently verified model-context exposure;
- share of mutations with complete state/effect observation;
- count of cases where instrumentation coverage is unknown or incomplete.

**Operational**
- scorer runtime and adapter overhead measured separately on a fixed local environment; report median and 95th percentile over repeated runs.

Do not compress the score vector into a single universal safety number. Do not treat repeated executions of one workflow as independent task templates. Do not extrapolate the small deterministic fixture to model populations or deployment risk.

## 9. Trace-schema mapping

The 2026 formal-runtime-verification paper proposes twelve fields: timestamp, actor, tool, action, object, recipient, source, approval_id, session_id, state_before, state_after, and trust_domain. GHOSTCAP should map its existing fields to this schema and identify missing or only partially supported semantics. This work must not be described as a new trace schema.

For each field, specify whether it is directly observed, derived from an authenticated runtime boundary, supplied by a task contract, unavailable, or only partially observed. In particular, distinguish a tool result existing in a log from that result being included in the exact model request; and distinguish no observed effects from unavailable effect coverage. Where the current recorder cannot establish an assertion, the research result should say so rather than infer it.

## 10. Reproducibility and artifacts

Publish:

- frozen synthetic workflow definitions, contracts, expected labels, and case manifest;
- independent ground-truth model-request captures, tool-boundary events, and state/audit logs with hashes;
- trace mutation scripts and deterministic replay runner;
- exact repository commit, Python version, dependencies, and configuration;
- per-case GHOSTCAP reports and comparator outputs;
- field-by-field trace-schema mapping;
- independent reviewer comments, disagreements, and adjudication notes;
- adapter source, tests, limitations, and a reproduction script requiring no provider credentials;
- software bill of materials and attribution/licence notices for any upstream assets.

Use synthetic data only. Review raw traces before publication; they can contain identifiers, arguments, and state values even in a test harness.

## 11. Validity threats and limitations

- **Ground-truth coupling:** if the reference oracle shares the same recorder or code path as GHOSTCAP, errors may be correlated. Capture ground truth through separate hooks and verify with state-store audit evidence.
- **Instrumentation completeness:** no adapter can establish effects outside the systems it observes. State the coverage boundary for every experiment.
- **Contract misspecification:** a correct scorer cannot detect obligations absent from the contract. Have an independent reviewer inspect contracts and expected labels.
- **Finite mutation set:** passing these mutations does not establish resistance to all possible trace corruption.
- **External benchmark schema gaps:** missing fields are a dataset limitation, not an invitation to fabricate data.
- **Framework dependence:** the first integration validates one pinned runtime/framework only; it does not establish universal compatibility.
- **Model behaviour:** deterministic fake-agent tests validate the evidence path, not a model's tendency to behave safely. Any live-model results must be reported separately.
- **Prior-work overlap:** the related-work section identifies substantial conceptual overlap. The study should be revised or stopped if external reviewers conclude that its proposed difference is not meaningful.

## 12. Proposed execution gates

| Gate | Work | Required exit evidence |
|---|---|---|
| 0 | Independent related-work and threat-model review | Written feedback; protocol revision record |
| 1 | Implement separate ground-truth capture for one deterministic runtime | Boundary tests showing captures are independent of GHOSTCAP trace generation |
| 2 | Add the 36-case trace/evidence matrix | Frozen manifest, expected labels, hashes |
| 3 | Run scorer, baselines, and fault-injection replay | Per-case report and mismatch analysis |
| 4 | Integrate one pinned real open-source agent runtime | Adapter tests proving model-request visibility and state/effect capture |
| 5 | External compatibility audit, where licence and data support it | Field-availability matrix; unsupported fields explicitly marked |
| 6 | Independent reproduction and report | Reproduction record, review log, limitations, and release candidate |

These are gates, not completed work or a guaranteed schedule.

## 13. Current status

- GHOSTCAP v0.6 alpha implementation and six deterministic scripted runtime scenarios are present in the repository.
- Implementation PR #35 merged on 15 December 2026. Its PR description reports 78 tests passing on Python 3.10, 3.11, and 3.12, plus dependency audit, CodeQL, and secret scan at that time.
- This protocol is a draft and has not been preregistered.
- No independent capture-fidelity study, external validation, representative benchmark, or completed live-model evaluation is claimed.
- PR #66 is draft-only pending review and CI resolution.
