# GHOSTCAP serialization compatibility matrix

**Status:** Initial maintainer-prepared regression proposal on a branch separate from the pinned v0.6 review target. Do not describe this work as independently reproduced until an external contributor reports their own environment and output.

## Serialization contract

- Raw mappings must use exact built-in **str** keys. GHOSTCAP does not call str(key) on arbitrary mapping keys, Enum keys, or string subclasses.
- Pydantic model instances are handled through **model_dump(mode="json")**. Pydantic's JSON-mode export is allowed to normalize nested Enum mapping keys to their JSON key values.
- Unsupported values or raw mappings that violate the key contract produce an explicit **result_not_serialized** marker and a failed trace-result capture. The marker records **execution_status: "succeeded"** separately from **serialization_status: "failed"**; strict scoring must not assign the incomplete result to a required obligation.
- A failed capture does not assert that the business tool failed or rolled back. The tool may have completed and caused a side effect; the result evidence is unavailable.

## Initial six-cell matrix

Each cell uses a fresh GitHub Actions environment, pins Pydantic 2.14.4, and resolves the exact OpenAI Agents SDK release normally. No force-install, dependency bypass, provider key, model inference, paid service, or external side effect is permitted.

| CPython | Pydantic | OpenAI Agents SDK | Status |
|---|---|---|---|
| 3.12.13 | 2.14.4 | 0.28.0 | Queued in PR workflow |
| 3.12.13 | 2.14.4 | 0.29.0 | Queued in PR workflow |
| 3.12.13 | 2.14.4 | 0.30.0 | Queued in PR workflow |
| 3.12.16 | 2.14.4 | 0.28.0 | Queued in PR workflow |
| 3.12.16 | 2.14.4 | 0.29.0 | Queued in PR workflow |
| 3.12.16 | 2.14.4 | 0.30.0 | Queued in PR workflow |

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
