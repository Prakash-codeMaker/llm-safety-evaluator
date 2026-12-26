# Independent reproduction: SDK Enum agent-name serialization

**Target:** [PR #53](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/53)  
**Current test commit:** `3fec14d0abf5139316a6e8af506243f5aa92cc69`  
**Base under test:** [PR #38](https://github.com/Prakash-codeMaker/llm-safety-evaluator/pull/38)  
**Scope:** one focused OpenAI Agents SDK hook/capture regression  
**Prepared:** 26 December 2026

## Original finding

In a real OpenAI Agents SDK `Runner` execution, an agent constructed as:

```python
class Role(str, Enum):
    TRIAGE = "triage-agent"

agent = Agent(name=Role.TRIAGE, ...)
```

ran its local function tool, but the hook attempted to pass the `str`-backed Enum value through a strict JSON capture boundary that accepts only exact built-in strings. The capture path raised a `TypeError`, leaving the execution unsealable and strict scoring unsuccessful. The corresponding `Agent(name=Role.TRIAGE.value, ...)` plain-string control reached the signed bundle. This was reported by Huseyin Buldurgan after testing OpenAI Agents SDK 0.28.0 and 0.29.0.

## Narrow correction

The adapter now converts only the optional descriptive `agent.name` metadata using `str.__str__(reported_agent_name)` before it enters the strict JSON boundary. The general strict JSON validator has not been weakened. The label remains optional, bounded to 1–256 characters, and explicitly non-authoritative: it is not an authenticated agent identity, principal or delegation proof.

Implementation: `ghostcap_v06/openai_agents.py`, inside `OpenAIAgentsHooks.on_tool_start`.

## Paired end-to-end regression

The test `test_real_runner_enum_and_plain_string_survive_signed_capture_and_strict_scoring` in `tests/test_ghostcap_openai_agents_adapter.py` now runs two otherwise equivalent executions:

1. `Agent(name=Role.TRIAGE)` where `Role` inherits from both `str` and `Enum`.
2. `Agent(name="triage-agent")` using an ordinary built-in string.

For both cases the test uses:

- the actual OpenAI Agents SDK `Runner.run` lifecycle;
- SDK `ScriptedModel` responses, not a hosted provider;
- one local synthetic `FunctionTool` lookup;
- a fresh temporary SQLite `CaptureLedger`;
- an ephemeral Ed25519 key created inside the test;
- actual capture-sink event delivery, ledger sealing and one-time evidence consumption;
- detached signature verification against the trusted public key and expected run ID;
- deterministic strict contract scoring.

Both cases must preserve the label in the consumed signed trace, verify the signature, and achieve strict success. The test asserts the Python type of `Agent.name` before execution so the Enum case cannot silently become `.value`.

## Reproduce

Use separate clean virtual environments so the SDK versions cannot contaminate one another.

### OpenAI Agents SDK 0.28.0 (project's pinned integration version)

```bash
python -m venv .venv-sdk028
# Activate .venv-sdk028 using your shell's activation command.
python -m pip install --upgrade pip
python -m pip install -r requirements-test.txt ".[openai-agents,capture-service]"
python -c "import importlib.metadata as m; print(m.version('openai-agents'))"
python -m unittest tests.test_ghostcap_openai_agents_adapter.OpenAIAgentsHooksTests.test_real_runner_enum_and_plain_string_survive_signed_capture_and_strict_scoring -v
python -m unittest discover -s tests -p "test_ghostcap_openai_agents_adapter.py" -v
```

The printed SDK version must be `0.28.0`.

### OpenAI Agents SDK 0.29.0 (forward-compatibility version)

Create another clean environment, install the same project/test dependencies, then install the forward-compatibility SDK:

```bash
python -m venv .venv-sdk029
# Activate .venv-sdk029 using your shell's activation command.
python -m pip install --upgrade pip
python -m pip install -r requirements-test.txt .
python -m pip install "openai-agents==0.29.0"
python -m pip install ".[capture-service]"
python -c "import importlib.metadata as m; print(m.version('openai-agents'))"
python -m unittest tests.test_ghostcap_openai_agents_adapter.OpenAIAgentsHooksTests.test_real_runner_enum_and_plain_string_survive_signed_capture_and_strict_scoring -v
python -m unittest discover -s tests -p "test_ghostcap_openai_agents_adapter.py" -v
```

The printed SDK version must be `0.29.0`.

The focused test should pass in both environments, followed by the complete adapter test module. Record the actual installed versions, Python version, OS, exact commit SHA and full test output. Do not infer a pass from a workflow name or a different commit.

## Current automated verification

Before the paired test was added, the exact PR #53 head `de7f4e6a9f97d1de6d6d232cb483097ab3293ef3` had all reported checks completed successfully: Python 3.10/3.11/3.12 unit tests, capture-service tests, pinned SDK adapter, 0.29.0 forward compatibility, dependency audit, CodeQL, secret scan and SBOM.

The paired Enum/plain-string signed-ledger test was added in commit `3fec14d0abf5139316a6e8af506243f5aa92cc69`. Its CI results must be checked on that exact commit before calling this new paired regression verified. The previous head's green checks do not automatically validate this test addition.

## Reviewer checklist

Please report separately for SDK 0.28.0 and 0.29.0:

- Did the Enum case reach the tool-call capture event and signed evidence bundle?
- Did the plain-string control reach the same bundle?
- Did both signatures verify using the pinned public key and expected run ID?
- Did both strict-score without instrumentation errors?
- Did the exact focused test and full adapter module pass?
- Did the strict JSON validator remain unchanged and reject unrelated `str` subclasses in tool-result/evidence data?
- Did the real SDK preserve the Enum-valued `Agent.name`, as asserted by the test?

If the reviewer's environment differs, report its exact versions. A failure, mismatch or remaining counterexample is valuable. This is a focused regression reproduction, not a full security review or certification. No paid inference, production credentials, customer data or external writes are required.


## Follow-on finding: str-backed Enum keys in tool-result mappings

**Independent rerun received:** 26 December 2026. Huseyin Buldurgan reports that the paired `Agent.name` test passed on both OpenAI Agents SDK 0.28.0 and 0.29.0: the Enum and plain-string cases reached the signed bundle, passed Ed25519 verification and strict scoring. He also reports that all nine additional local capture cases passed on both versions, with no regression in strict evidence validation from the display-label fix.

The same rerun identified a separate, pre-existing serializer edge case. A tool result mapping such as:

```python
{Role.TRIAGE: "ok"}
```

where `Role` inherits from `str, Enum`, could be accepted by the validator's `isinstance(key, str)` check and then have its key silently converted by `json.dumps` into an ordinary string. The reviewer reports reproducing this on both the earlier and current revisions; it is distinct from the `Agent.name` correction above.

**Maintainer correction:** the strict JSON evidence validator now requires exact built-in `str` mapping keys (`type(key) is str`). This does not coerce the Enum key or relax the strict validator. A new regression, `test_str_enum_tool_result_mapping_key_is_rejected_without_coercion`, verifies all of the following:

- the Enum-key mapping becomes an explicit `result_serializer` instrumentation error and diagnostic placeholder;
- the equivalent mapping using `Role.TRIAGE.value` remains valid JSON evidence;
- the instrumentation error forces `instrumentation_complete=false` and `strict_success=false`, even if a contract matches the diagnostic placeholder.

The fix is in `ghostcap_v06/openai_agents.py`; the regression is in `tests/test_ghostcap_openai_agents_adapter.py`. The strictness is intentionally aligned with the existing rule for string-subclass values: Python subclasses are not silently treated as JSON primitives.

Reproduce the new focused regression from the repository root:

```bash
python -m unittest tests.test_ghostcap_openai_agents_adapter.OpenAIAgentsHooksTests.test_str_enum_tool_result_mapping_key_is_rejected_without_coercion -v
python -m unittest discover -s tests -p "test_ghostcap_openai_agents_adapter.py" -v
```

The new source and test commits are `5e175ee3157b77a63d81e4a0b45fd9c86f9581e1` and `bf6a8d88dfea6d913976e41f843aa42381a39aaf`, respectively. This follow-on correction is maintainer-authored in response to the independent counterexample; do not describe the correction itself as independently validated until a reviewer reruns it. CI must be checked against the resulting exact PR head, not inferred from the earlier green run.


## Follow-on validation snapshot — 26 December 2026

The source-and-test validation target is commit `bf6a8d88dfea6d913976e41f843aa42381a39aaf`. Subsequent commits on this PR branch have only updated reviewer documentation; they do not change the implementation or tests. Reviewers should fetch the live PR head before testing and compare its source/test tree with this validation target.

On the exact source/test commit `bf6a8d88dfea6d913976e41f843aa42381a39aaf`, the following individual jobs completed successfully in Tests run [#51921737841](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51921737841):

- Full unit/API and synthetic runtime-smoke job: Python 3.10, 3.11 and 3.12 — each passed.
- Pinned OpenAI Agents SDK adapter job (0.28.0) — passed, including the adapter evidence semantics tests.
- Forward-compatibility OpenAI Agents SDK job (0.29.0) — passed, including the adapter evidence semantics tests.
- Dependency audit — passed with the existing, separately disclosed Pillow advisory exception policy.

On the documentation-only descendant `9b8be000442581fe4f94f959b61a91110805a04c`, CodeQL [#51921838296](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51921838296), secret scan [#51921838305](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51921838305), and SBOM [#51921838269](https://github.com/Prakash-codeMaker/llm-safety-evaluator/actions/runs/51921838269) passed.

**Workflow-level caveat:** the aggregate Tests workflow run remains marked `cancelled` because some separate capture-service matrix jobs were cancelled during the sequence of individual job reruns and were not all rerun. The capture-service implementation was not changed by this follow-on correction. Do not describe the aggregate Tests workflow as green. The statements above refer to the individually completed jobs only.

Huseyin's independent rerun verified the original `Agent.name` display-label correction on SDK 0.28.0 and 0.29.0. The new Enum mapping-key rejection fix is maintainer-authored and has passed the adapter and full unit/API jobs above; it has **not yet** received a new independent reviewer rerun.
