# GHOSTCAP ↔ OWASP Agentic Evidence: interoperability note

> **Implementation update (27 December 2026):** A conservative GHOSTCAP-to-OWASP Agentic Evidence v0.1 exporter is now included in [`GHOSTCAP_OWASP_EXPORT.md`](GHOSTCAP_OWASP_EXPORT.md). It emits only a supported subset, keeps trust at `asserted` / `self-report`, and lists omissions explicitly. This RFC remains the design rationale and interoperability boundary; it does not describe a competing canonical schema.

**Status:** Internal compatibility proposal for maintainer review. Not a new public evidence standard.
**Purpose:** Keep GHOSTCAP's runtime adapters and scorer interoperable with the OWASP Agentic Evidence record, trust, gap, and claim model.

## Decision for the current sprint

Do not create or publish a competing canonical GHOSTCAP evidence schema. OWASP Agentic Evidence already has a proposed v0.1 JSON Schema for EvidenceRecord, trust labels (asserted/observed/verified), gaps, claims, and bundle manifests. Its contribution rules require maintainers to approve schema and architecture changes before code. Its current roadmap also sequences the evidence core and deterministic scenarios before broader live framework adapters.

Therefore:

1. Keep GHOSTCAP's current internal trace/scoring format as an implementation detail for now.
2. Build an explicit, versioned exporter/adapter that maps supported GHOSTCAP evidence into OWASP Agentic Evidence v0.1 records without changing their canonical schema.
3. Preserve OWASP's trust model: a framework hook logging what it saw is not automatically observed or verified evidence. Trust must be assigned by the OWASP recorder according to its source channel and accepted rules.
4. Treat unsupported facts as gaps or unrepresented evidence, not as invented records or fields.
5. Ask OWASP maintainers which contribution track and milestone they want before opening a schema, scenario, or adapter PR.

## What we verified in the OWASP repository

- The canonical record schema is schemas/evidence/v0.1/record.schema.json (JSON Schema draft 2020-12).
- Record kinds include run.start, run.end, input.received, retrieval.result, tool.descriptor.observed, agent.decision, authz.decision, tool.invocation, tool.result, data.flow, and reference.pin.
- Evidence records carry schema_version, record_id, run_id, kind, source, trust, event_time, collected_at, trace, correlation, identity, payload, payload_digest, record_digest, and optional taxonomy_refs.
- Source channels are self-report, interception, and reference-check. Trust values are asserted, observed, and verified.
- tool.invocation requires invocation_id, tool_name, args_digest, and side_effect (none/internal/external). tool.result requires invocation_id, status, and output_digest.
- correlation has invocation_id, caused_by, and descriptor_digest. data.flow links from_ref to to_ref with a classification.
- Gaps are analyzer output, not evidence records. A gap names the missing evidence and the conclusion it blocks.
- The README/HANDOFF state that the project is incubating: record schema and ae inspect exist; recorder, scenario runner, gap rules, and claim evaluator are not yet implemented. M0-M4 are sequenced before broader live framework adapters.
- CONTRIBUTING.md says substantial work must start with an issue; schema changes need a proposed ADR before code and maintainer approval before implementation. Synthetic data only; no production traces or secrets.

Primary references:

- https://github.com/OWASP/Agentic-Evidence
- https://github.com/OWASP/Agentic-Evidence/blob/main/ARCHITECTURE.md
- https://github.com/OWASP/Agentic-Evidence/blob/main/CONTRIBUTING.md
- https://github.com/OWASP/Agentic-Evidence/blob/main/HANDOFF.md
- https://github.com/OWASP/Agentic-Evidence/tree/main/schemas/evidence/v0.1

## Candidate mapping from GHOSTCAP evidence

| GHOSTCAP evidence | OWASP Agentic Evidence mapping | Constraint |
|---|---|---|
| Run identifier | record.run_id | Use one stable identifier per actual run; do not conflate retries with separate runs. |
| Framework/tool call identity | correlation.invocation_id | Preserve the exact framework call ID where stable; use a documented deterministic mapping only when the runtime has no stable ID. |
| Tool name and argument digest | kind=tool.invocation; payload.tool_name, payload.args_digest | Digest canonical validated arguments. Raw arguments stay out of the evidence bundle by default. |
| Tool side-effect scope | payload.side_effect | Emit none/internal/external only when the application can justify it. Current schema has no unknown value; do not guess to fill a required field—ask maintainers how to handle unknown coverage. |
| Tool result | kind=tool.result; payload.invocation_id, status, output_digest | A tool's self-report remains asserted unless the recorder has an accepted independent interception mechanism. |
| Exact result inclusion in next model request | candidate kind=data.flow, from_ref=result record, to_ref=model-request/decision reference, classification=model-input-inclusion | Means the result was present in the observed request boundary; it does not prove the model relied on it or that it caused the decision. Confirm vocabulary with maintainers. |
| Explicit decision dependency | kind=agent.decision; payload.caused_by | A causal assertion must be labelled with its source trust. Temporal order or a shared trace alone is not causation. |
| Actual policy/approval decision | kind=authz.decision | Emit only from the real policy decision point or approval system. GHOSTCAP's score is not an authorization receipt. |
| Evidence absence or incomplete coverage | analyzer Gap | Do not emit a gap from the adapter or set trust=unknown. The analyzer owns gaps and the conclusion each missing record blocks. |
| Final state or provider outcome | only a source-backed record kind/receipt accepted by maintainers | A local snapshot does not prove an external payment, email, or provider action. Do not overload tool.result to imply external settlement. |

## Candidate Pydantic AI adapter flow (prototype target)

Current Pydantic AI documentation exposes:

- before_tool_execute: receives the validated argument dictionary and runs before the tool function; SkipToolExecution can prevent the function from running, and ApprovalRequired/CallDeferred can defer before the side effect.
- after_tool_execute: observes a successfully returned result, but runs after the tool function and its side effects.
- before_model_request: receives the actual model request context and messages, which is the candidate hook for observing which tool-return parts are included in the request.

Prototype sequence:

1. Use before_tool_execute to capture the actual call ID, tool name, validated argument digest, and trusted task context supplied by the application.
2. If a future policy gate is explicitly enabled, make its decision before invoking the tool. Keep that gate separate from the current retrospective scorer; prove denial with a side-effect counter that remains unchanged.
3. Use after_tool_execute and the tool error hook to capture actual result/failure evidence. A failure may still have caused a partial side effect; do not infer none.
4. Use before_model_request to correlate tool-return message references with the prior invocation/result IDs. Emit only the inclusion evidence the hook can actually support.
5. Export candidate records into the OWASP v0.1 schema and validate against the pinned canonical JSON Schema. Preserve the raw GHOSTCAP report separately if the OWASP schema cannot express a needed field.
6. Pin the exact Pydantic AI version and test retries, parallel tool calls, approval/defer, exceptions, and actual message content before advertising support.

Official API references:

- https://pydantic.dev/docs/ai/core-concepts/hooks/
- https://pydantic.dev/docs/ai/capabilities/custom/

## Second and third adapters

### OpenAI Agents SDK

FunctionTool input guardrails run before the tool function and can skip the call or trigger a tripwire; output guardrails run after the function. Build the pre-execution policy proof first. Do not claim model-context visibility from tool guardrails alone; identify and test the exact runner/request boundary separately.

Reference: https://openai.github.io/openai-agents-python/guardrails/

### Google ADK

before_tool_callback runs before the tool method and can inspect/modify arguments or skip execution by returning a dictionary. after_tool_callback runs after successful execution and before the result is sent back to the model. Test callback chain semantics and request-context visibility separately.

Reference: https://github.com/google/adk-docs/blob/main/docs/callbacks/types-of-callbacks.md

## What GHOSTCAP must not claim

- It does not currently block a tool call. The generic scorer is retrospective.
- It does not prove that an agent is safe or that the tool was authorized.
- A tool result being returned is not proof that the model saw it.
- A tool result being present in a model request is not proof that the model relied on it.
- A final application snapshot is not proof of all database, payment, email, or external effects.
- DBOS and Temporal durability/replay guarantees are not replaced by GHOSTCAP.
- An adapter is not supported until real framework versions, failure paths, concurrency, and retry semantics pass CI.

## Immediate engineering tasks

1. Ask OWASP maintainers whether an export adapter/crosswalk or a deterministic evidence-gap scenario is the right first contribution and which existing issue/milestone it should attach to.
2. Do not modify OWASP schema, trust rules, milestone order, or constraints without maintainer approval.
3. Add an OWASP v0.1 JSON Schema fixture to GHOSTCAP tests and write a converter for only those record kinds whose semantics are actually supported.
4. Create a synthetic tool-context omission scenario: same action sequence, one variant with the tool result present in the actual model request and one with it absent. The report must state what can and cannot be concluded, not assert the model's hidden reasoning.
5. Keep the DBOS + LangGraph proof as the GHOSTCAP integration case study; add more framework adapters only after the common export contract is stable.
6. Resolve the existing Pillow dependency audit finding separately; the current GitHub advisory says Pillow <=13.0.0 is affected and lists no patched version yet. Do not blindly pin 13.1.0 unless PyPI/advisory status is rechecked.

## Open questions for maintainers

1. Should model-request inclusion be represented as data.flow, agent.decision.caused_by, or a new record kind in a later ADR?
2. How should the current tool.invocation side_effect requirement represent an adapter that cannot determine side-effect scope?
3. Is the best first contribution an offline exporter fixture, an evidence-gap scenario after M2/M3, or a later M6/M7 runtime adapter?
4. Which call ID/retry identity contract should an adapter use when the framework regenerates IDs on approval or retry?