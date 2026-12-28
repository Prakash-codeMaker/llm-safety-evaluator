# GHOSTCAP effect-observation and evidence-integrity review

**Reviewed:** 28 December 2026  
**Review type:** maintainer-assisted code review and regression hardening  
**Status:** concurrency attribution issue remediated in the release candidate; residual trust boundaries remain  
**Not:** an independent third-party audit, certification, or proof of production security.

## Scope

Reviewed the GHOSTCAP v0.6 effect-observation and evidence path:

- OpenAI Agents SDK adapter
- Pydantic AI adapter
- Google ADK adapter
- Shared trace recorder and scorer
- Effect-evidence scenario and OWASP Agentic Evidence exporter documentation

The review focused on whether a successful or blocked tool call could receive an inaccurate per-call effect annotation, especially when the application executes tools concurrently.

## Finding EVID-01 — overlapping tool windows could misattribute state deltas

**Severity:** High for evidence correctness when callers enable a global before/after state snapshot and execute multiple state-mutating tools concurrently. This is a measurement-integrity flaw; it does not itself execute or authorize a business action.

### Before

Each adapter independently captured a before snapshot and a later after snapshot. If two tools overlapped, both observers could see a state delta produced by both calls, or one call could observe changes made by the other call. The returned paths could then be attached to the wrong call ID.

A valid snapshot is not sufficient to establish per-call attribution when invocation windows overlap.

### Remediation

Added `ghostcap_v06/effect_observation.py` with a shared `EffectObservationCoordinator` used by all three adapters.

- Starts are tracked per adapter instance.
- If a second tool starts while another observed tool window is active, every overlapping call is marked ambiguous.
- The final observation read is serialized against new starts.
- Ambiguous calls do **not** invoke the per-call effect observer and receive no top-level `effects` annotation.
- The omission is surfaced through adapter diagnostics/omissions.
- The scorer consequently treats required effect coverage as unknown and cannot convert it to `effects: []`.

This is intentionally conservative: an unknown observation is preferable to a precise-looking but incorrectly attributed delta.

### Regression coverage

- Unit coverage for overlapping and non-overlapping coordinator behavior.
- Pydantic AI trace-context coverage confirms overlapping calls omit effects.
- Google ADK callback coverage confirms overlapping calls omit effects.
- OpenAI Agents SDK concurrency test now exercises two parallel state-changing functions and asserts both effect annotations remain absent and both calls are diagnosed.

## Residual boundaries — not solved by this change

### EVID-02 — uninstrumented writers and cross-process concurrency

The coordinator only sees calls routed through the same adapter instance. It cannot detect a background worker, another process, an external service, or a direct database writer that mutates the same state during the snapshot interval.

**Required integration control:** use a transaction log, CDC stream, audit table, per-invocation correlation key, or a state source whose consistency/isolation semantics exclude unrelated concurrent writes. Otherwise, describe the result as a state delta observed during a bounded interval, not proof that the agent invocation caused every change.

### EVID-03 — the observer is application-supplied, not cryptographically independent

The adapter calls a host-supplied `state_snapshot` and `effect_observer` in the application runtime. That can be independent of the tool's returned self-report, but the package does not prove that the callback, state store, or process is outside the tool/operator's trust domain.

A compromised or incorrectly implemented host callback can still omit or misstate effects.

**Required integration control:** for higher-assurance use, place observation at the source system's transaction/audit boundary, independently control the collector, and record the collector's provenance and exact coverage.

### EVID-04 — effect annotations are assertions supplied to the scorer

The scorer evaluates the trace it is given. `TraceRecorder.record_tool_result(..., effects=[])` is a low-level integration API and accepts a caller-supplied explicit empty list. A hand-authored or modified JSON trace can also be forged. The scorer does not cryptographically validate that an effect observer actually ran.

Therefore, a passing effect-coverage check means the submitted trace contains syntactically valid annotations under the integration's declared contract; it is not a tamper-proof receipt.

**Required integration control:** preserve raw trace and observer outputs under controlled retention, bind them to run/call IDs, and use an independently controlled signing/anchoring service where tamper evidence is required. Do not equate a GHOSTCAP score or self-contained JSON trace with an authorization decision or external provider receipt.

### EVID-05 — state diffs do not prove causation or external completeness

A before/after change is evidence of a change within the observed source and interval. It does not, by itself, prove which code caused it. An empty diff means no change was observed in the configured scope, not that no email, payment, queue, webhook, filesystem, or other external effect occurred.

**Required integration control:** state the exact stores, tables, fields, event sources, transaction boundaries, and observation windows in each deployment's coverage manifest. Unknown surfaces must remain unknown.

### EVID-06 — in-memory recorder is not durable or tamper resistant

The current `TraceRecorder` is an in-memory per-run helper. It does not provide a durable event journal, independent clock, signature, remote checkpoint, or protection against an operator who can alter both trace and application state.

Use an independently operated persistence/attestation layer if those properties are required.

## Interrupted-run closure

The Pydantic AI lifecycle now records tool outcomes when an execution is interrupted by a `BaseException` (including cancellation), then re-raises the original interruption. The Google ADK adapter now provides `finalize()`, which should be called in a runner `finally` block to close pending calls as unknown and attempt a final state observation. The OpenAI Agents adapter already provides `finalize()` for the same run-end boundary. These mechanisms improve trace closure; they do not guarantee a callback will run after process termination, machine failure, or forced kill.

## Release interpretation

This remediation improves the correctness of per-call effect attribution for overlapping tool calls routed through one adapter instance. It does not convert GHOSTCAP into a universal side-effect monitor, independent observer, production enforcement boundary, tamper-proof ledger, or AI safety certification.

The deterministic benchmark remains provider-free synthetic integration evidence. No live provider inference is needed for these tests.

## Verification

The code change is covered by:

- `tests/test_ghostcap_effect_observation_concurrency.py`
- `tests/test_ghostcap_openai_agents_hardening.py` (parallel-call observer case)
- Existing adapter, scorer, effect-evidence and cross-framework tests

The PR-head GitHub Actions runs are the authoritative verification. Do not claim the new regression suite passed until the runs for the latest head have completed successfully.
