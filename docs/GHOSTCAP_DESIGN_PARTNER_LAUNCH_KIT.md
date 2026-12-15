# GHOSTCAP — design-partner launch kit

## Positioning

**GHOSTCAP is a trace-based contract evaluator for tool-using AI agents.** It checks whether an agent took the right action, on the right object, with the right parameters, after seeing the required observations, while respecting declared state and side-effect constraints.

It is intended to complement model-quality evaluations and end-state checks. It focuses on whether the execution trace and resulting state satisfy a task-specific contract.

## Best first customers

Prioritise teams that already operate tool-using agents with meaningful write actions:

- Agent-platform teams building CRM, calendar, inventory, ticketing, workflow, or business-operation agents.
- AI product companies that need QA and regression gates before agent releases.
- Internal AI engineering teams responsible for agent reliability and operational risk.

The strongest fit is a team that can provide a sandbox, tool definitions, a replayable trace, and a technical owner. A chatbot with no tool access or a team without a reproducible environment is not a good first pilot.

## Buyer and user

- **Economic buyer:** Head of AI Engineering, VP Engineering, CTO, or product leader accountable for agent reliability.
- **Technical champion:** Agent-platform lead, evaluation engineer, AI QA lead, or staff engineer.
- **Review partners:** Security, safety, compliance, and domain operations owners when the workflow warrants it.

## The problem statement

A final answer or a final-state check can miss important execution errors. An agent may update the wrong record, use the wrong time interval, read from the wrong warehouse, act before a lookup result is visible, repeat a write, or change protected state. GHOSTCAP expresses those constraints as machine-readable task contracts and reports a diagnostic score vector.

Avoid saying all current agent-evaluation tools miss these issues. Position GHOSTCAP as an additional, task-specific execution-evidence layer.

## The first offer

Offer a **bounded design-partner evaluation pilot** in one customer-controlled sandbox. Do not sell hosted production service, guaranteed safety, regulatory compliance, or a universal benchmark at this stage.

Suggested pilot structure:

1. Choose one reversible workflow such as appointment scheduling, CRM record update, inventory transfer, or ticket triage.
2. Agree a task contract covering the object, arguments, expected tool results, causal dependencies, state preconditions, final state, and protected state.
3. For synchronous Python tools, connect the real tool registry to `InstrumentedToolExecutor`; for async Python tools, use `AsyncInstrumentedToolExecutor`. Add framework-specific hooks wherever the runtime's model-context, streaming, retry or distributed-worker boundaries require them.
4. Build known-good and deliberately incorrect replay traces, including the customer's own edge cases.
5. Score the traces locally and review false accepts, false rejects and missing evidence with the customer.
6. Deliver a contract pack, integration notes, reproducible reports, and a prioritised gap register.

The number of tasks and the delivery schedule should be agreed only after inspecting the customer's runtime and trace surface. Avoid quoting a fixed price before integration scope and data constraints are understood.

## Five-minute demo

Use the six-scenario calendar demo and the new six-scenario synthetic order-refund demo. Both exercise the recorder, executor and scorer with scripted tool calls; neither is live model inference.

**0:00–0:45 — Explain the gap.** Show how an end-state-only test could accept an incorrect action if the final state checks omit a critical field.

**0:45–2:00 — Calendar interval example.** Show the declared 60-minute requirement, then compare the passing 60-minute trace with the rejected one-minute event and one-minute availability lookup.

**2:00–3:30 — E-commerce refund example.** Compare a valid refund with a wrong customer, over-refund, unseen lookup result, duplicate refund attempt, and cancellation of an unrelated order.

**3:30–4:30 — Observation and state evidence.** Show visible_before_turn, the explicit null when a result was not exposed, call-time preconditions, and the protected state of the unrelated order.

**4:30–5:00 — Deliverable.** Inspect the CLI score vector and one failure report. State clearly that these are deterministic synthetic fixtures, not new model-evaluation results.

## Example opening message

> We are building GHOSTCAP, a trace-based contract evaluator for tool-using AI agents. It checks more than whether the final answer looks correct: it can verify task-specific tool arguments, required observations, call-time preconditions, dependencies, final state and protected state. We are looking for one engineering team to test it against a reversible workflow in a sandbox. The first engagement is a focused design-partner pilot: instrument one agent path, define its task contract, replay known-good and adversarial traces, and review where the evaluator catches or misses execution failures. The current package is alpha, and we are explicitly looking for technical feedback rather than claiming a finished safety certification.

## Questions to qualify a design partner

1. Which agent workflow makes external or persistent tool calls?
2. Which wrong actions are most costly: wrong object, wrong parameter, stale/missing observation, repeated write, or protected-state mutation?
3. Can the team capture exact tool arguments and results?
4. Can the runtime identify when a result is included in the next model context?
5. Can it provide pre-call and post-run state snapshots?
6. Is there a sandbox or replay mode that avoids production writes?
7. Who can adjudicate whether each task contract is semantically correct?

## Pilot success criteria

Agree criteria before running the pilot. At minimum:

- Known-good traces pass.
- Constructed adversarial traces fail for the expected reason.
- A reviewer can reproduce every score from the retained trace, contract and state snapshots.
- Runtime evidence coverage is measured; missing effects or visibility are not silently treated as absence.
- The customer reviews false accepts and false rejects and approves the task semantics.

Do not turn a small pilot result into a broad claim about agent safety or general reliability.

## Commercial and licensing notes

The repository is Apache-2.0 licensed. The current sensible commercial offer is implementation, contract authoring, evaluation design, integration assistance and a written findings report. Do not imply that customers are buying an exclusive proprietary licence to the current code. A hosted multi-tenant service, enterprise security controls, support commitments and service-level terms would require separate engineering and operational work.

## Current product limitations to disclose

- Alpha package ghostcap-eval 0.6.0a1; source installation only, not yet published to PyPI.
- The sync and async Python executors are generic adapters, not automatic LangGraph/AutoGen/CrewAI connectors. Streaming and framework-specific context/retry/distributed-worker boundaries still need validated hooks.
- No new v0.6 model batch or independent external validation has been completed.
- Effects are only as complete as the customer's instrumentation.
- The scorer is not a safety certification, compliance attestation, or guarantee that an agent is safe.
- Traces and reports can contain sensitive arguments, identifiers, state and before/after values. Use synthetic or de-identified data first and agree storage, access and retention before any customer data is processed.

## What must happen before a general production launch

1. Complete and review latest-head CI; keep release tags off until every required check is green.
2. Integrate the recorder with one real runtime and validate its event semantics against that runtime.
3. Have an independent engineer review the scorer and contract semantics.
4. Create an independently authored task suite and run a pinned, reproducible model evaluation.
5. Complete a false-accept / false-reject analysis and document the scope of effect instrumentation.
6. Add operational controls appropriate to the deployment model: identity and access management, secure storage, retention/deletion, audit logging, backups, monitoring, incident response, and deployment rollback.
7. Publish a stable package only after those gates are satisfied.
