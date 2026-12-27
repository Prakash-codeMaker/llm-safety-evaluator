# SPDX-License-Identifier: Apache-2.0
# GHOSTCAP ↔ OWASP Agentic Evidence v0.1 export

**Status:** Experimental interoperability adapter; not an OWASP-maintained integration, endorsement, or approved contribution.

## Purpose

GHOSTCAP already records tool calls, tool results, exact call IDs, result inclusion at a model-request boundary, and application-supplied effect annotations. OWASP Agentic Evidence v0.1 defines a more general record envelope with explicit provenance and trust.

This adapter emits only the subset with an exact v0.1 representation. It deliberately keeps the exported trust at `asserted` and the source channel at `self-report`. A signature, digest, framework hook, or GHOSTCAP score does not independently verify the truth of an action.

## Schema provenance

The fixture at `tests/fixtures/owasp_agentic_evidence/record-v0.1.0.schema.json` is copied from:

`OWASP/Agentic-Evidence/schemas/evidence/v0.1/record.schema.json`

Upstream Git blob SHA at the time of copying: `9834d9a98ebf35ad197af2c810d6c878a52d5b2a`.

The fixture is pinned so tests do not silently follow future upstream schema changes. Refresh it only through a reviewed update that records the new upstream blob SHA and reruns the compatibility tests. OWASP's repository and contribution rules remain authoritative for its schema and trust model.

## Supported mapping

| GHOSTCAP input | OWASP record | Export rule |
|---|---|---|
| Explicit host run context | `run.start` / `run.end` | Requires run ID, scenario, variant, seed, principal, agent, trace ID and explicit timestamps. A missing completion time produces no `run.end`. |
| `tool_call` | `tool.invocation` | Exports invocation ID, tool name, SHA-256 digest of canonical arguments and explicit side-effect class. |
| `tool_result` | `tool.result` | Exports invocation ID, success/error status and SHA-256 digest of canonical result. Raw arguments and results are not copied. |
| GHOSTCAP trace source | `source` / `trust` | Always `agent-runtime` / `self-report` / `asserted`. The adapter never allows a caller to claim higher trust. |
| GHOSTCAP sequence | `record_id` / `trace.span_id` | Stable within the supplied run; `correlation.invocation_id` preserves the exact framework call ID. |

The exporter requires an explicit `side_effects` mapping for every exact framework call ID. Values must be `none`, `internal`, or `external`. This is a declaration supplied by the integrating application for that invocation; the exporter does not infer it from tool names or return values. Call-ID mapping matters because one tool may take different side-effect paths. Missing classification fails export rather than choosing a default.

The recorder now stamps tool-call and tool-result events at its local hook. Because the current recorder is in-process, `event_time` and `collected_at` use the same timestamp. This does not represent two independent clocks or an independent evidence collector.

## Deliberately not exported

- `visible_before_turn`: v0.1 has no agreed record for exact model-request inclusion. The exporter reports this as an omission; it does not invent a `data.flow` destination or claim causal influence.
- Field-level state `effects`: v0.1 has no effect-observation record kind. These are not relabelled as `tool.result`.
- GHOSTCAP scoring verdicts: not an authorization decision, provider receipt or independent proof of an external effect.
- Missing tool results: an invocation may be emitted, but a missing result is surfaced in `omissions`; no result is fabricated.
- Unfinished run status: v0.1 `run.end` currently represents only `completed`. If no completion timestamp is supplied, no terminal record is emitted.

The GHOSTCAP trace and the export omissions must be retained together by the calling application. Do not treat the OWASP records alone as a complete representation of the original GHOSTCAP report.

## Usage

```python
from ghostcap_v06.owasp_agentic_evidence import ExportContext, export_trace

exported = export_trace(
    bridge.to_trace(),
    ExportContext(
        run_id="run_refund_demo_001",
        scenario_id="s1-refund",
        variant="valid-low-value",
        seed=42,
        principal="user:alice@example.test",
        agent="agent:refund-assistant",
        trace_id="trace_refund_demo_001",
        started_at="2026-12-27T09:59:59Z",
        completed_at="2026-12-27T10:00:01Z",
        side_effects={
            "call-lookup-1": "none",
            "call-refund-1": "internal",
        },
    ),
)

# Persist both artifacts under the application's own access/retention controls.
records_jsonl = exported.to_jsonl()
omissions = exported.omissions
```

All identity, run metadata, timestamps and side-effect classifications must be supplied from trusted application/test-run context, never inferred from model arguments. The example identities above are synthetic placeholders.

## Tests

The test suite validates every emitted record against the pinned OWASP JSON Schema with JSON Schema Draft 2020-12, verifies payload and record digests, confirms that raw tool arguments/results are omitted, checks trust ceilings and proves that unsupported facts are reported rather than fabricated.

Install test dependencies with `pip install -r requirements-test.txt`, then run:

```bash
python -m unittest tests.test_ghostcap_owasp_export -v
```

## Open questions for OWASP maintainers

1. What record kind/reference should represent an observed model-request inclusion boundary, if any?
2. What should an adapter do when side-effect scope cannot be determined?
3. Is a minimal exporter and mapping note appropriate before the upstream recorder/scenario milestones are complete?

No OWASP issue or pull request is implied by this GHOSTCAP-side implementation. Seek maintainer agreement before upstreaming.
