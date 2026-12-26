# Windows quick start

## Requirements
- Node.js 24.22.1 or newer in the 24.x line for the Forge CLI (the deployed Forge function targets Node.js 24.22.1 or newer (24.x line).x)
- PowerShell
- An Atlassian account and Jira Cloud development site
- Forge CLI 16.1.0 or later

## Install and test
Open PowerShell in this directory:

```powershell
npm install
npm test
npm run lint
npm run benchmark
```

## Authenticate and register
Create a Forge-scoped API token from your Atlassian account security settings. Keep it private and enter it only in the Forge CLI flow:

```powershell
npm install -g @forge/cli@latest
forge login
forge register contextguard-codegeist
```

Run `forge register` once only. It writes the generated app ID into `manifest.yml`.

## Deploy and install
For the existing site `context-king.atlassian.net`:

```powershell
forge lint
forge deploy --environment development
forge install --site context-king.atlassian.net --product Jira --environment development
```

Then open an issue in project `KAN` and open the ContextGuard issue panel.

Do not commit API tokens. If scopes change, follow Forge's upgrade/install guidance. Do not claim deployment or installation until Forge confirms success and the panel is visible in Jira.

## One-command Windows path

From this directory, run:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\scripts\quickstart-windows.ps1
```

It prompts for your Atlassian email, then lets Forge CLI request the Forge-scoped API token in the terminal. It asks for explicit `DEPLOY` and `INSTALL` confirmations. Keep the API token private and never paste it into chat.
