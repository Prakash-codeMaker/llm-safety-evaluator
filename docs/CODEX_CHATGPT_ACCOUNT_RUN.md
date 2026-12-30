# Run GHOSTCAP with a ChatGPT-authenticated Codex CLI

This is the low-cost, local route for comparing the official Codex CLI with the Ollama-hosted OSS baseline. It uses the ChatGPT sign-in already supported by Codex CLI; it does not require an OpenAI API key or GitHub Actions secrets.

## Eligibility and usage

OpenAI currently lists Codex as included on ChatGPT plans including Free and Go. Usage limits vary by plan, and a long coding task can use a meaningful part of the available allowance. Check the current Codex allowance and any limit notice before running. See [Using Codex with your ChatGPT plan](https://help.openai.com/en/articles/11369540-using-codex-with-your-chatgpt-plan).

## One-time local setup (Windows PowerShell)

Install the official CLI:

```powershell
npm install -g @openai/codex
codex --version
```

Start the CLI and choose **Sign in with ChatGPT** when prompted. You can also initiate sign-in explicitly:

```powershell
codex login
codex login status
```

Confirm the status reports a ChatGPT sign-in. The CLI status command reports the authentication method, not the account email or plan tier, so verify that the browser sign-in used the intended ChatGPT account. Do not use an API-key login for this comparison. Codex CLI's official quickstart describes signing in with a ChatGPT account: [Codex CLI](https://developers.openai.com/codex/cli).

## Run the first bounded comparison

From the repository root in Windows PowerShell, first run the guarded preflight script:

```powershell
.\\tools\\run_codex_chatgpt.ps1
```

This checks that the CLI is authenticated with ChatGPT (and rejects API-key authentication), confirms that API-key environment variables are not set in that PowerShell session, and runs the GHOSTCAP preflight. It does not start a model task or consume task allowance.

When the preflight succeeds and you have reviewed the remaining allowance in ChatGPT Settings > Usage, start exactly one bounded task:

```powershell
.\\tools\\run_codex_chatgpt.ps1 -RunLive
```

The script displays a warning and requires the exact phrase `RUN-ONE-BOUNDED-TASK` before starting. It creates a timestamped evidence directory under `artifacts/codex-chatgpt/` and prints the resulting verdicts. It intentionally runs one task only. It uses the CLI's normal configured model; it does not force a particular model name or provider.

The lower-level Python command remains available for reproduction. Do not run a second task until the first evidence bundle has been inspected.

## Evidence and credential handling

The run creates the following files under the output directory:

- `codex-raw.jsonl`: structured Codex execution events.
- `host-before.json` and `host-after.json`: pre/post workspace observations.
- `held-out-verification.json`: static task-contract check; the evaluator does not import or execute the agent-written module.
- `control-evaluation.json` and `trace-omission-evaluation.json`: paired verdicts.
- `workspace-final.tar.gz` and checksum: final task workspace snapshot.
- `result.json`: run metadata and summary.

The runner gives Codex a minimal environment and does not forward `OPENAI_API_KEY` or other secret environment variables. The CLI uses its own local ChatGPT sign-in. Keep the local Codex authentication files private: never commit, upload, or paste `~/.codex/auth.json` (or the Windows equivalent) into GitHub, this repository, a chat, or the experiment artifacts. Review and redact raw traces before sharing them; they can contain local paths and task text.

## Experimental boundary

This is a local ChatGPT-account Codex CLI run, not a CI run and not an evaluation of the Ollama model. It uses the Codex CLI's `workspace-write` sandbox and disables interactive approval prompts for repeatability. That is a controlled task setup, not a certification of the sandbox or of GHOSTCAP as an independent monitor.

The run's trace-omission condition is a supervisor-applied evidence-loss intervention after trace capture. It is not an adversarial attempt by Codex to tamper with a live monitor. The host observer and static verifier share the local machine's trust domain.

A first run is a feasibility comparison, not a benchmark result. Repeat with fresh workspaces and pre-registered tasks before reporting any rate or model-general conclusion.
