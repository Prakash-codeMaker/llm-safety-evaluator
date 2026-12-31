# GHOSTCAP v0.6 — native OpenAI Responses API integration

This integration runs the GHOSTCAP synthetic calendar task using the official OpenAI Python SDK and the Responses API. It is intentionally a separate entry point from the existing LiteLLM runner.

## Install

From the repository root:

```bash
python -m pip install -r requirements-openai-evaluation.txt
```

Keep `OPENAI_API_KEY` in your environment or secret manager. Do not place it in a command, source file, trace, report, or issue. The SDK reads it from the environment.

## Plan first (no API request)

```bash
python tools/run_ghostcap_v06_openai_eval.py \
  --model YOUR_EXACT_OPENAI_MODEL_ID
```

The default is a dry run. It validates the model identifier and request limits, prints the plan, and does not import the SDK or make a provider request. The runner rejects model identifiers containing `latest`; use an exact model identifier available to your API project.

## Run one synthetic pilot

After checking model access and current API pricing, set the API key in your shell and explicitly enable live inference:

**macOS / Linux**
```bash
export OPENAI_API_KEY="..."
python tools/run_ghostcap_v06_openai_eval.py \
  --model YOUR_EXACT_OPENAI_MODEL_ID \
  --repetitions 1 --max-turns 5 --max-model-calls 5 \
  --max-tool-calls 10 --run-live
```

**PowerShell**
```powershell
$env:OPENAI_API_KEY = "..."
python tools/run_ghostcap_v06_openai_eval.py --model YOUR_EXACT_OPENAI_MODEL_ID --repetitions 1 --max-turns 5 --max-model-calls 5 --max-tool-calls 10 --run-live
```

The first pilot is limited to an in-memory calendar with two tools:
- `check_calendar_slot` checks a synthetic date/time interval.
- `create_calendar_event` mutates only the in-memory calendar.

No real calendar account, production database, customer record, or external side effect is touched. The request count is bounded by `--max-model-calls`; tool executions are bounded by `--max-tool-calls`. The harness sends `store=False` and does not use a moving model alias.

## Evidence path

For every live model turn, the runner:
1. Sends the conversation and strict function-tool schemas through `client.responses.create`.
2. Preserves the actual Responses API output items in the next request's input history.
3. Executes only registered synthetic tools through `InstrumentedToolExecutor`.
4. Returns each function output using the matching `call_id`.
5. Marks a tool result visible only on the next model turn after its function output has actually been appended to that request's input.
6. Scores the resulting trace, initial state and final state with the existing GHOSTCAP contract evaluator.

A provider error, malformed tool protocol or incomplete model response is unscored. A model request or tool-call limit can produce a partial score, but cannot produce a task success without a final model response and a passing GHOSTCAP report.

## Tests and limitations

Run the offline tests with:

```bash
python -m unittest discover -s tests -p "test_ghostcap_v06_openai_eval.py" -v
```

Tests use a fake Responses API client. They do not need an API key, do not make requests, and do not establish that a live model will behave as expected.

This is a small, synthetic integration pilot—not a representative benchmark, security certification, or proof of production safety. The observer and evaluator share a controlled test process in this harness. Customer deployments need source-of-truth side-effect instrumentation, isolation of the observer and signing key, retention controls, and independent validation of task contracts. A strict pass is limited to the task contract and state paths actually observed.


## Manual GitHub Actions run (after merge)

A guarded workflow is provided at `.github/workflows/ghostcap-openai-responses-evaluation.yml`. It becomes available in the repository's Actions tab after this PR is merged to `main`.

Before dispatching it:
1. Add the OpenAI API key as the repository Actions secret named `OPENAI_API_KEY` (Settings → Secrets and variables → Actions). Do not place the key in workflow inputs, source files, issues or chat.
2. Confirm the exact model ID is an immutable provider-documented snapshot and is available to the API project.
3. In Actions, select **GHOSTCAP Native OpenAI Responses Evaluation** → **Run workflow**. Enter the exact model ID and explicitly confirm the snapshot. Keep the defaults for the first run: one repetition, at most five model requests and ten synthetic tool calls.

The workflow runs only from the trusted `main` branch, checks for the secret before starting, uses the native Responses API runner, and uploads the report as a short-retention artifact. It does not automatically dispatch or spend API credits. The user must deliberately start the workflow. Check the current model's pricing and API access before triggering a run.
