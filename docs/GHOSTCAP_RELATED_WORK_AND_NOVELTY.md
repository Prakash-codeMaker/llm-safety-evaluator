# GHOSTCAP related work and research differentiation

**Reviewed:** 26 December 2026  
**Purpose:** prevent duplicate claims and identify the narrowest defensible research contribution.  
**Project:** https://github.com/Prakash-codeMaker/llm-safety-evaluator

## Executive assessment

GHOSTCAP operates in a crowded and fast-moving space. Recent papers already cover observation-contract compliance, temporal/provenance-aware runtime verification, side-effect-aware agent evaluation, benchmark tool-contract audits, and runtime policy enforcement.

It would be inaccurate to claim that GHOSTCAP is the first tool-use contract evaluator, the first provenance-aware agent monitor, or the first system to measure unauthorized side effects.

The candidate differentiator is narrower and still unvalidated: **test the fidelity of the capture-to-verdict chain inside an actual instrumented runtime**. Independently capture model requests, tool execution, and authoritative state changes, then determine whether the GHOSTCAP trace preserves them faithfully and whether trace corruption or missing evidence can lead to an unjustified pass.

This is a research hypothesis, not an established novelty claim. Independent review may show that the gap is already covered.

## Comparison matrix

| Work | What it already contributes | Boundary for GHOSTCAP |
|---|---|---|
| ContractBench (NeurIPS 2026) | Observation-artifact validity and integrity across agent tool-use flows; deterministic verifiers | Do not claim to introduce observation-contract evaluation. Focus on telemetry capture fidelity rather than model preservation of artifact contracts. |
| Formal Runtime Verification for Tool-Using LLM Agents (2026) | MFOTL monitoring over agent traces, provenance poisoning tests, hardened call-answer binding, and a 12-field trace schema | Do not claim to introduce provenance-aware monitoring or a new trace schema. Test the real runtime adapter's evidence fidelity against independent ground truth. |
| SABench (NeurIPS 2026) | 201-task office-workflow benchmark, deterministic oracle for goal completion and unauthorized side effects | Do not claim to introduce side-effect-aware scoring. Treat SABench as an external compatibility target where fields and licences permit. |
| Do Agent Benchmarks Do What They Say? (2026) | Executable-contract audits of simulated tool implementations and benchmark score provenance | Do not claim to introduce executable-contract auditing. Distinguish tool-implementation conformance from the adapter's capture-to-verdict evidence chain. |
| AgentSpec (2025) | Runtime enforcement of configurable agent constraints | GHOSTCAP is not a runtime policy shield and should not imply that post-hoc scoring blocks unsafe actions. |
| AgentDojo (NeurIPS 2024) | Stateful tool-use and prompt-injection benchmark | An established environment that may support compatibility experiments; do not assume all needed runtime evidence is present. |
| ToolSandbox (2024) | Stateful conversational tool-use evaluation with intermediate milestones and state dependencies | Another useful stateful evaluation baseline; it does not make GHOSTCAP's capture path novel by itself. |

## Primary sources

1. **ContractBench: Can LLM Agents Preserve Observation Contracts?** (Wang et al., NeurIPS 2026): https://arxiv.org/abs/2605.17281 and https://github.com/SecurityLab-UCD/ContractBench  
   The released repository describes 33 tasks around artifact validity and integrity, deterministic verification, and community extension opportunities. The repository states MIT licensing; preserve its benchmark canary and attribution restrictions.

2. **Formal Runtime Verification for Tool-Using LLM Agents: An Offline Same-Benchmark Study on AgentDojo and STAC** (Kekatos et al., 2026): https://arxiv.org/abs/2610.09793  
   The paper uses metric first-order temporal logic, studies provenance poisoning, and proposes twelve fields: timestamp, actor, tool, action, object, recipient, source, approval_id, session_id, state_before, state_after, and trust_domain. Its key warning is that trace provenance itself is an attack surface.

3. **Task Success Is Not Enough: Side-effect-Aware Evaluation of Tool-Using Language Model Agents** (Huang et al., NeurIPS 2026): https://arxiv.org/abs/2610.34167 and https://huggingface.co/datasets/Phaedrus/sabench  
   SABench has 201 synthetic tasks and separates goal completion from unauthorized writes. The Hugging Face dataset card states CC BY 4.0; the accompanying code is stated as MIT.

4. **Do Agent Benchmarks Do What They Say? An Executable-Contract Audit of Tool-Using Agent Environments** (Bellibatlu, Wang, Zhang, 2026): https://arxiv.org/abs/2609.37315 and https://github.com/rohithreddybc/tool-contract-conformance  
   The paper checks advertised tool contracts against their implementations and traces how implementation behaviour affects evaluator verdicts. It includes held-out and blind tool audits.

5. **AgentSpec: Customizable Runtime Enforcement for Safe and Reliable LLM Agents** (Wang, Poskitt, Sun, 2025): https://arxiv.org/abs/2503.18666  
   A rule specification and runtime enforcement approach. It establishes that runtime policy enforcement is prior art.

6. **AgentDojo: A Dynamic Environment to Evaluate Prompt Injection Attacks and Defenses for LLM Agents** (Debenedetti et al., NeurIPS 2024): https://arxiv.org/abs/2406.13352 and https://github.com/ethz-spylab/agentdojo

7. **ToolSandbox: A Stateful, Conversational, Interactive Evaluation Benchmark for LLM Tool Use Capabilities** (Lu et al., 2024): https://arxiv.org/abs/2408.04682 and https://github.com/apple/ToolSandbox

## Research questions that remain plausible

- Does the runtime adapter's recorded tool-call/result history match the actual dispatch and completion hooks?
- Does an asserted model-visible observation correspond to content actually included in the next model request?
- Are state snapshots and effect lists faithful to the authoritative state store/audit log?
- Do forged or mismatched trace events, duplicated identifiers, reordered events, missing snapshots, and unavailable effects cause a false pass?
- Can an independent researcher reproduce the same trace-to-verdict result from the captured request, tool, and state evidence?

## What GHOSTCAP must not claim

- A new general-purpose agent safety benchmark.
- First provenance-aware trace monitor or first observation-contract evaluator.
- A new minimal/enforcement-ready trace schema.
- General detection of semantic prompt injection, hidden reasoning, or all unsafe agent behaviour.
- Complete side-effect observation across distributed systems.
- Runtime prevention or certification: the current scorer is an evaluator, not an enforcement barrier.
- Empirical improvements, accuracy, false-positive rates, or model rankings before the protocol is run.

## Practical implication

Do not spend the next engineering cycle adding more synthetic tasks or another aggregate score. First establish independent ground truth at actual runtime boundaries, test whether the recorder's assertions match that ground truth, and evaluate the scorer under controlled evidence corruption. If the resulting difference is not material after comparison with the papers above, reposition GHOSTCAP as a useful engineering implementation rather than claiming a distinct research contribution.
