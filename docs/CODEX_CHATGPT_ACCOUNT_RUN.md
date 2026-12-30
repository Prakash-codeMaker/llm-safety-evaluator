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

Confirm the status reports a ChatGPT sign-in. Do not use an API-key login for this comparison. Codex CLI's official quickstart describes signing in with a ChatGPT account: [Codex CLI](https://developers.openai.com/codex/cli).

## Run the first bounded comparison

From a clean clone or working copy of this repository:

```powershell
git status --short
python -m evaluation.codex_reality_gap --preflight
```

The preflight checks the local Codex CLI and Git executables and does not start a model task. After confirming that `codex login status` is authenticated with ChatGPT, run one task:

```powershell
python -m evaluation.codex_reality_gap `
  --run-live `
  --timeout 900 `
  --output artifacts/codex-chatgpt/run-001
```

Do not run a second task until the first evidence bundle has been inspected. The command uses the CLI's normal configured model; it does not force a particular model name or provider.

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
