# ContextGuard — Jira and Rovo integration

ContextGuard is a read-only Forge app that screens Jira issue summaries, descriptions, and recent comments for selected prompt-injection and unsafe-instruction indicators. It provides explainable findings and recommended handling.

## Project structure

- `manifest.yml` — Jira issue panel, Rovo Agent, Rovo action, and Preview Rovo MCP module.
- `src/index.js` — Forge resolver, Jira read operations, and Rovo action handler.
- `src/issue-context.js` — validated Jira issue-key resolution and Atlassian Document Format text extraction.
- `src/risk-engine.js` — bounded deterministic screening, selected Unicode normalization, risk factors, and best-effort evidence redaction.
- `src/frontend/index.jsx` — Forge issue-panel UI.
- `test/` and `examples/` — offline tests and hand-authored synthetic fixtures.
- `docs/` — security model, judge setup, demo, and release notes.

## Local validation

Use Node.js 24.22.1 or newer in the 24.x line for the local Forge CLI. The deployed Forge function runtime is configured separately as Node.js 26.x.

```bash
npm install
npm test
npm run lint
npm run benchmark
```

The benchmark is evaluated only against the hand-authored synthetic corpus. Its agreement is **not** a real-world accuracy, safety, or security claim.

## Windows deployment helper

After cloning the branch and opening PowerShell in this directory, run:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\quickstart-windows.ps1
```

The script installs dependencies, runs local checks, prompts for Forge CLI login in the terminal, registers the app ID only if the placeholder remains, validates the manifest, and asks for explicit `DEPLOY` and `INSTALL` confirmations before deploying/installing to the test site. It never asks you to put an API token in chat.

## Deploy to the existing Jira test site

This project was prepared for the existing site `context-king.atlassian.net` and Jira project `KAN`. It has not yet been registered, deployed, or installed in that tenant.

1. Create a Forge-scoped Atlassian API token in your Atlassian account.
2. Run `forge login` locally.
3. Run `forge register contextguard-codegeist` once; Forge will replace the placeholder app ID in `manifest.yml`.
4. Run `forge lint` and `forge deploy --environment development`.
5. Install with:

```bash
forge install --site context-king.atlassian.net --product Jira --environment development
```

6. Open an issue in project `KAN` and open the ContextGuard issue panel.

Never commit the API token. Keep it in the local Forge CLI authentication flow.

## Limits and security notes

ContextGuard is a heuristic screening aid, not a security certification or complete prompt-injection detector. False positives and false negatives are possible. A zero score does not prove an issue is safe. The app does not modify Jira issues or execute commands. Credential redaction is best effort; do not put real secrets into test issues.

The scanner calls no external LLM or third-party endpoint and does not persist issue content. It uses Jira's as-user permission context and requests the `read:jira-work` scope.

Rovo MCP is currently in Preview and fully supported by Atlassian, but remains under active development and may be subject to shorter deprecation windows. A site or org admin must enable the tools for the installed app before external MCP clients can connect. Test the tool invocation in the target tenant before claiming the Codegeist MCP bonus. The manifest already includes `app.rovo` metadata for the requirement taking effect January 5, 2027.

## Standalone demo

A separate browser-only demonstration is available at https://contextguard-demo.vercel.app/. It is not the Forge app and is not connected to Jira.
