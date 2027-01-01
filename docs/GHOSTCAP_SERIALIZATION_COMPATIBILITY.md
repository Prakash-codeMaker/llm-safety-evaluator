# GHOSTCAP serialization compatibility matrix

**Status:** Initial maintainer-prepared regression proposal on a branch separate from the pinned v0.6 review target. Do not describe this work as independently reproduced until an external contributor reports their own environment and output.

## Serialization contract

- Raw mappings must use exact built-in **str** keys. GHOSTCAP does not call str(key) on arbitrary mapping keys, Enum keys, or string subclasses.
- Pydantic model instances are handled through **model_dump(mode="json")**. Pydantic's JSON-mode export is allowed to normalize nested Enum mapping keys to their JSON key values.
- Unsupported values or raw mappings that violate the key contract produce an explicit **result_not_serialized** marker and a failed trace-result capture. The marker records **execution_status: "succeeded"** separately from **serialization_status: "failed"**; strict scoring must not assign the incomplete result to a required obligation.
- A failed capture does not assert that the business tool failed or rolled back. The tool may have completed and caused a side effect; the result evidence is unavailable.

### Result capture status

OpenAI Agents, Pydantic AI and Google ADK write `capture_status` on the
`tool_result` event, alongside `ok` and `result`. The tool owns the fields
inside `result`. For example, this successful lookup reports an earlier
export failure (selected fields shown).

```json
{
  "ok": true,
  "capture_status": "complete",
  "result": {"job_id": "A-17", "serialization_status": "failed"}
}
```

| Event metadata | Scoring rule |
|---|---|
| `"complete"` | Check the usual success flag, result predicates and other obligations. A recorded refusal can be complete even when `ok` is false. |
| `"failed"` | Exclude this result even for an empty result assertion with `require_success: false`. This covers failed sanitization or serialization and missing tool-result observations. |
| Absent | Recognize only the historical four-field failure marker below. |
| Any other value, including JSON null | Reject the trace as malformed. |

The legacy marker contains exactly `outcome="result_not_serialized"`,
`execution_status="succeeded"`, `serialization_status="failed"` and a string
`result_type`. A historical business response identical to this marker is
ambiguous and still fails closed. Explicit event metadata takes precedence.
A field inside `result` cannot set the event status. The scorer relies on the
event producer for this metadata and does not authenticate its source.

## Initial six-cell matrix

Each cell uses a fresh GitHub Actions environment, pins Pydantic 2.14.4, and resolves the exact OpenAI Agents SDK release normally. No force-install, dependency bypass, provider key, model inference, paid service, or external side effect is permitted.

| CPython | Pydantic | OpenAI Agents SDK | Status |
|---|---|---|---|
| 3.12.13 | 2.14.4 | 0.28.0 | Passed in PR workflow run #18 |
| 3.12.13 | 2.14.4 | 0.29.0 | Passed in PR workflow run #18 |
| 3.12.13 | 2.14.4 | 0.30.0 | Passed in PR workflow run #18 |
| 3.12.16 | 2.14.4 | 0.28.0 | Passed in PR workflow run #18 |
| 3.12.16 | 2.14.4 | 0.29.0 | Passed in PR workflow run #18 |
| 3.12.16 | 2.14.4 | 0.30.0 | Passed in PR workflow run #18 |

A dependency resolver rejection is a dependency-compatibility result, not a test failure. Record the full resolver output and do not bypass declared package constraints. pip check must pass before tests execute.

Python 3.12.13 is retained as the requested historical reproduction baseline. Python 3.12.16 is the newer patch-level comparison. Python.org lists 3.12.16 as the 3.12 release dated 25 October 2026 and lists 3.12.13 as an earlier March 2026 release. See [Python 3.12.16 release notes](https://www.python.org/downloads/release/python-31216/) and [Python version history](https://www.python.org/doc/versions/).

## Required test cases

1. Confirm that model_dump(mode="python") retains Enum keys in the structured payload.
2. Confirm that model_dump(mode="json") converts those nested Enum keys into JSON string keys.
3. Confirm all three adapter normalizers accept a Pydantic model through JSON-mode export.
4. Reject raw Enum mapping keys, including nested Enum keys.
5. Reject str subclasses as raw mapping keys; only exact built-in strings are accepted.
6. Confirm result-capture failures cannot satisfy a required scorer obligation even when the business tool completed and final state changed.

## Reproduction

The workflow is .github/workflows/ghostcap-serialization-compat.yml. The exact focused local command after installing the requested cell is:

~~~bash
python -m pip check
python -m unittest discover -s tests -p "test_ghostcap_serialization_compat.py" -v
~~~

The workflow uploads the resolved package freeze for each matrix cell. GitHub Actions logs contain the complete test output. Save the exact Python version, package freeze, test result and checked-out commit together when reporting an external reproduction.

## Later matrix expansion

After these six cells are stable, add Pydantic AI 2.84.0 and Google ADK 2.17.1 in separate clean environments. Keep their dependency-resolution outcomes distinct. Broader adapter lifecycle/cancellation review remains a later milestone.

## Assurance boundary

These are deterministic serialization and scorer regressions. They do not constitute a formal security audit, validate arbitrary tool ecosystems, establish truth of host-supplied observations, or prove production safety. Maintainer-run CI is not independent reproduction.


## Pydantic AI adapter matrix

The follow-up Pydantic AI workflow runs the actual deterministic adapter tests with:

| CPython | Pydantic | Pydantic AI slim | Scope |
|---|---|---|---|
| 3.11 | 2.14.4 | 2.84.0 | Full provider-free Pydantic AI adapter suite + serialization regressions |
| 3.12 | 2.14.4 | 2.84.0 | Full provider-free Pydantic AI adapter suite + serialization regressions |

The optional extra in `pyproject.toml` pins Pydantic AI slim to 2.84.0. The workflow pins Pydantic 2.14.4 directly as well, uses normal dependency resolution, runs `pip check`, and uploads the complete resolved package freeze for each Python cell. If the published constraints cannot resolve together, preserve that as a dependency-compatibility outcome rather than bypassing constraints.

The Pydantic AI integration suite now includes an actual `FunctionModel` tool run whose return value is a Pydantic model with nested Enum mapping keys. It verifies that GHOSTCAP captures the JSON-mode form in the tool-result trace. Existing cases also exercise tool result visibility, preflight denial before function entry, callback exceptions, tool exceptions, partial-write interruption, and observer evidence.

The standalone serialization regression module continues to test raw Enum-key and string-subclass rejection plus fail-closed scoring. The optional Pydantic AI workflow installs the extra and runs both test modules, so the Pydantic AI helper tests are no longer the only coverage for that adapter.

The workflow is `.github/workflows/ghostcap-pydantic-ai.yml`. The exact focused local commands after installing `.[pydantic-ai]` and Pydantic 2.14.4 are:

```bash
python -m pip check
python -m unittest discover -s tests -p "test_ghostcap_v06_pydantic_ai_adapter.py" -v
python -m unittest discover -s tests -p "test_ghostcap_serialization_compat.py" -v
```

These remain maintainer-generated deterministic integration tests, not an external independent reproduction or security audit.


## Completed maintainer CI — 28 December 2026

On PR #118 head `3735b23233082b387726d57f8eef549653613ca5`, the following provider-free maintainer CI gates completed successfully:

| Validation | Result | Evidence |
|---|---|---|
| OpenAI Agents SDK compatibility | 6/6 cells passed | [Workflow run #18](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52344891806) |
| Pydantic AI adapter + shared serialization tests | Python 3.11 and 3.12 passed | [Workflow run #65](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52344891787) |
| Google ADK adapter tests | Python 3.11 and 3.12 passed | [Workflow run #44](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52344891815) |
| Core unit tests | Python 3.10, 3.11 and 3.12 passed | [Workflow run #2093](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52344891794) |
| Dependency audit | Passed under documented policy | [Workflow run #2093](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52344891794) |
| DBOS + LangGraph integration | Passed | [Workflow run #61](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52344891861) |
| Pinned v0.6 effect-evidence / EVID-04 reproduction | Passed at exact SHA `cc5efb1ce4df40373c410211a8bda3a697db1d4c` | Included in [workflow run #18](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52344891806) |

The pinned reproduction executes the same mock `read_record` write in four variants. Missing evidence and tool self-report remain unknown; an observer-produced effect detects the write; a forged top-level `effects: []` annotation produces `forbidden_effects_absent: true` and `strict_success: true`. This confirms the known EVID-04 trust-boundary limitation in the pinned scorer. The reproducer is maintainer-run characterization, not independent review or a fix.

Pinned reproduction reports are retained as [GitHub Actions artifact](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/52344891806/artifacts/18069874567), SHA-256 `21a1ecd11999d7c1c54bd9397d1c8fc658854f5d345496911d0de3fd68280a51`.

**Audit qualification:** the dependency-audit job passed with the repository's single documented Pillow 13.0.0 / CVE-2026-137940 exception. The advisory is not resolved, and a passing job under that exception is not a claim of zero known vulnerabilities.

These are maintainer-generated deterministic CI results. No independent human review or external reproduction of PR #105 has been received. GHOSTCAP remains alpha/research software, not production safety assurance or certification.
