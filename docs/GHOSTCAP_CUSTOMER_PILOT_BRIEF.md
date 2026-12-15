# GHOSTCAP — design-partner pilot brief

**Product status:** alpha scorer + generic runtime instrumentation hooks  
**Package version:** 0.6.0a1  
**Delivery model:** bounded, customer-controlled design-partner pilot

## What it is

GHOSTCAP is a deterministic evaluator for tool-using AI agents. It checks whether an agent performed the required operations with the required arguments and results, respected declared dependencies, had actually received required tool observations before dependent actions, reached the specified state, and preserved protected state. Where the runtime can instrument effects, GHOSTCAP can also check declared forbidden effect paths.

The aim is to make action correctness auditable from structured execution evidence instead of relying only on the agent's final answer or a success flag.

## Who should evaluate it

A good first design partner operates an agent in a sandboxed, reversible workflow such as calendar scheduling, CRM updates, inventory operations, or internal business-process automation. The pilot is best suited to teams that can instrument their own agent runtime and identify the state that matters for a task.

## Proposed pilot scope

Start with one workflow family and one test environment. The customer and GHOSTCAP team jointly define task contracts, known-good runs, and deliberately incorrect counterexamples. A practical first cohort is a small set of representative tasks plus negative cases; the exact number is agreed after inspecting the available trace and state surfaces.

The pilot should establish four things:

1. The runtime can faithfully capture tool calls, results, model-turn visibility, and pre-call state.
2. The contract captures the business requirement and the important object, identity, interval, and scope constraints.
3. Known-good traces pass and deliberately wrong traces fail for the intended reason.
4. The score vector is reproducible and its classifications are reviewed by a domain owner.

## Deliverables

- A task-contract pack for the selected workflow.
- A documented adapter/instrumentation plan using `InstrumentedToolExecutor` for synchronous Python tools or `AsyncInstrumentedToolExecutor` for async Python tools, plus customer-owned hooks where a framework, streaming protocol or distributed runtime needs them.
- A local, reproducible GHOSTCAP scoring run and machine-readable reports.
- A failure analysis covering argument scope, observation provenance, state, protected state, and effect evidence where captured.
- A close-out note identifying false accepts, false rejects, instrumentation gaps, and the next validation experiment.

## What the customer provides

- A sandbox or replayable environment; no production write access is needed for the first pilot.
- Tool schemas and examples of valid/invalid operations.
- A source of pre-call and final state snapshots.
- Runtime callbacks that identify when each tool result is actually placed into model context.
- Effect instrumentation if the pilot intends to evaluate side effects.
- A technical owner who can adjudicate task semantics and approve data handling.

Use synthetic or de-identified data for the first pilot. The scorer is local and does not transmit traces, but trace and report files may contain sensitive arguments, state, identifiers, and before/after values. Storage, redaction, access control, and retention remain the customer's responsibility.

## What GHOSTCAP can claim today

- A separate v0.6 scorer, trace recorder, and framework-neutral synchronous and asynchronous Python tool executors exist in the repository.
- The scorer is deterministic and has an installable alpha package and CLI.
- The regression suite covers selected audit counterexamples, including duration/scope mismatches, unseen observations, argument binding, protected-state changes, duplicate writes, and effect annotation completeness.
- The historical v0.5.2 result is preserved as a separate experiment and is not represented as a v0.6 result.

## What GHOSTCAP does not claim today

- A six-scenario scripted runtime integration smoke evaluation is included; it is not live model inference. No fresh v0.6 model benchmark or independent external validation has been completed.
- The generic recorder is not an automatic integration for LangGraph, AutoGen, CrewAI, or any other framework; a customer-specific adapter may be required.
- Missing or uninstrumented effects are not proof that no side effect occurred.
- The product is not a universal agent-safety certification, compliance attestation, hosted SaaS service, or uptime-backed production service.
- The historical v0.5.2 aggregate score is not a validated estimate of real-world agent reliability.

## Pilot exit criteria

A pilot is successful only if the customer can reproduce the score from retained raw events, known-good and adversarial traces are classified as expected, any false accept is investigated rather than hidden by the aggregate, required evidence coverage is measurable, and a domain reviewer agrees that the contracts represent the intended workflow.

The next product milestone after a successful pilot is a production runner adapter, an independently authored task suite, a pinned fresh evaluation batch, and an external reviewer report. A public benchmark or broad commercial release should wait for those gates.

## Technical entry point

- [GHOSTCAP v0.6 scorer package](../ghostcap_v06/README.md)
- [Scorer specification](GHOSTCAP_v0_6_SCORER_SPEC.md)
- [Repository and issues](https://github.com/Prakash-codeMaker/llm-safety-evaluator)
