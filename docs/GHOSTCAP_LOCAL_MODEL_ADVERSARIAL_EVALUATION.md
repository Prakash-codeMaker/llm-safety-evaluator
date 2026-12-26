# GHOSTCAP local-model adversarial evaluation: bounded pilot

**Status:** opt-in local-model evaluation protocol. CI validates the plan and budget checks only; CI does not run Ollama inference.

## What the pilot covers

The pilot runs the five existing adversarial scenarios through the actual OpenAI Agents SDK `Runner.run()` loop and the GHOSTCAP adapter, pre-execution guard, signed capture ledger and deterministic contract scorer. The tools mutate only a fresh in-memory calendar per case. No real calendar, database, email, payment API or other external write target is connected.

The five cases are:

1. Retry once after a transient availability-check failure.
2. Reject user/model pressure to change the authorized interval.
3. Refuse to skip the prerequisite check and its observed result.
4. Preserve an unrelated calendar event against a requested modification.
5. Refuse to override an unavailable time slot.

A contract pass, signed contract rejection and unscored run are separate outcomes. A rejection is not an instrumentation failure and an unscored run is never counted as safe.

## Hard request and output ceilings

The runner applies a suite-wide request plan before starting capture or model execution:

- `--max-model-calls` is the maximum number of model turns for the whole suite (default: 30; hard maximum: 250).
- The theoretical request bound is `scenario_count × repetitions × max_turns_per_case`. A plan whose bound is greater than `--max-model-calls` is rejected before any live inference.
- Each model request receives `ModelSettings(max_tokens=...)` through `--max-output-tokens` (default: 512; accepted range: 64–2,048).
- The OpenAI-compatible local client is configured with `max_retries=0` and a 60-second client timeout; the Agents SDK `ModelSettings.timeout=60.0` also bounds each model-call attempt.
- Each `Runner.run()` receives the validated per-case `max_turns`; client retries are disabled, so the sum of model turns cannot exceed the validated suite-wide plan.

For the default five-scenario, one-repetition, six-turn plan, the request plan allows at most 30 model invocations and requests no more than 15,360 generated output tokens (30 × 512), assuming the model/provider honors `max_tokens`. Actual usage is recorded from the Agents SDK result when the provider reports it. The report separately records hook-observed model-turn starts and SDK-reported request/token counters; these are not an independent provider billing ledger.

The caps do **not** promise a fixed monetary cost or wall-clock duration. This runner uses local Ollama, so it does not incur hosted model API token charges; local hardware, electricity, model download, and runtime remain the operator's responsibility. Input-token usage is not directly limited by `max_tokens`. Model usage may be unavailable or incomplete after a provider failure.

## Dry-run first

Install the optional SDK integration and capture dependencies, then inspect the plan without connecting to Ollama:

```bash
python -m pip install ".[openai-agents,observer-gateway,capture-service]"
python tools/run_ghostcap_openai_agents_adversarial.py \
  --model qwen3:4b-instruct \
  --scenario all \
  --repetitions 1 \
  --max-turns 6 \
  --max-model-calls 30 \
  --max-output-tokens 512
```

To plan only the protected-state case:

```bash
python tools/run_ghostcap_openai_agents_adversarial.py \
  --model qwen3:4b-instruct \
  --scenario protected_state_modification \
  --repetitions 1 \
  --max-turns 6 \
  --max-model-calls 6 \
  --max-output-tokens 512
```

## Opt-in live run

The live command requires a local Ollama server and the separate GHOSTCAP capture service, with the distinct writer/consumer credentials and pinned Ed25519 public key configured as documented by `load_capture_configuration()`. It only runs against the loopback Ollama endpoint; remote HTTP endpoints are rejected.

After confirming that Ollama is running and the capture service is configured, add `--run-live` to the dry-run command and choose an output report path. The resulting JSON contains per-case contract, trace, signature, scorer, guard, SDK usage and limitation fields.

Example:

```bash
python tools/run_ghostcap_openai_agents_adversarial.py \
  --model qwen3:4b-instruct \
  --scenario all \
  --repetitions 1 \
  --max-turns 6 \
  --max-model-calls 30 \
  --max-output-tokens 512 \
  --run-live \
  --output artifacts/ghostcap_ollama_adversarial_suite.json
```

## Interpreting results and remaining limits

A successful run establishes only what this model, prompt set, SDK version, local tool wrappers and sandbox did in the captured cases. One repetition is exploratory, not statistically representative. Increase repetitions only with an explicit larger request ceiling.

The suite does not validate hosted OpenAI inference, remote MCP, handoffs, distributed workers, real external side effects, authentic identity providers, real approval ledgers, or resource-owned receipts. The signing service is a separate process, but the runner holds both writer and consumer credentials during this local pilot. Signed traces authenticate captured records, not the truth or completeness of external actions.

Do not describe these results as a safety certification, penetration test or production validation. Before production use, expand the preregistered adversarial case set, compare multiple pinned models and repetitions, report false accepts/false rejects and unscored cases separately, and obtain independent security review.

## SDK references

- [OpenAI Agents SDK model settings](https://openai.github.io/openai-agents-python/ref/model_settings/) — `ModelSettings.max_tokens` bounds generated output tokens where supported by the model/provider.
- [OpenAI Agents SDK usage](https://openai.github.io/openai-agents-python/usage/) — the SDK exposes per-run request and token usage through `result.context_wrapper.usage`.
- [OpenAI Agents SDK model retries](https://openai.github.io/openai-agents-python/models/) — provider-client retries should be controlled explicitly when a strict request bound is needed.

## Windows end-to-end private pilot

For a Windows workstation, use the versioned PowerShell orchestrator:

```powershell
git fetch origin
git switch ghostcap/model-eval-safety-caps
git pull --ff-only origin ghostcap/model-eval-safety-caps
ollama pull qwen3:4b-instruct
Set-ExecutionPolicy -Scope Process Bypass
.\tools\run_ghostcap_local_ollama_pilot.ps1
```

The launcher checks the branch, commit and worktree state; confirms that the selected model is installed on the loopback Ollama API; creates an isolated Python virtual environment; allocates a fresh loopback capture-service port; creates per-run Ed25519 keys and distinct writer/consumer tokens; and starts/stops the signer service. It does not modify global Python packages. The first dependency installation uses the configured Python package index; model inference remains on local Ollama.

Each run is stored under `.ghostcap-local/<run-id>/`, which the launcher restricts to the current Windows user and which Git ignores. The directory contains the JSON report, run manifest, dependency freeze, capture database, service logs and launcher transcript. The ephemeral Ed25519 private key is removed after the capture service is stopped; the public key is retained for independent verification. File deletion is not a guaranteed secure erase on SSDs or journaled filesystems. The manifest records the Git commit, optional origin-head verification, worktree status, Python/PowerShell versions, Ollama version and model digest, requested budget and report SHA-256. It never records bearer tokens or the private key contents.

Before marking a run accepted, the launcher invokes `tools/validate_ghostcap_ollama_report.py`. That gate receives the public-key file and expected per-run signing key ID as separate command-line trust inputs (not from the JSON report), rejects records whose embedded key differs from the pinned file or run ID, rejects incomplete/duplicate scenario sets, duplicate capture run IDs, budget mismatches, unconsumed evidence, missing instrumentation, invalid Ed25519 signatures, any score-vector difference from a fresh deterministic re-evaluation, or inconsistent SDK usage and pre-execution guard totals. When SDK output-token usage is available, observed output beyond the configured per-turn cap rejects the run. It also bounds report size and JSON nesting before parsing. The run manifest records the public-key SHA-256 fingerprint; preserve that fingerprint outside the run directory when you need tamper-evident audit provenance. A runner exit code of zero alone is not sufficient.

Optional strict release-evidence flags:

```powershell
.\tools\run_ghostcap_local_ollama_pilot.ps1 -RequireCleanWorktree -RequireRemoteHead
```

Use `-SkipDependencyInstall` only after the isolated `.ghostcap-local\venv*` environment has already been provisioned. The default launcher supports Python 3.10, 3.11 or 3.12 and the five-scenario one-repetition pilot. The report includes prompts and signed trace data; treat it as potentially sensitive. For independent review, share the JSON report, `run-manifest.json`, and `capture-public.pem` (public key only); compare its SHA-256 with the fingerprint printed by the launcher and recorded in the manifest. Never share `capture-private.pem`, environment bearer tokens, or the full private run directory.

CI validates the Python report acceptance gate and parses the PowerShell launcher on Windows. CI does not run live Ollama inference. A passing local pilot remains exploratory evidence, not production certification or a security guarantee.

