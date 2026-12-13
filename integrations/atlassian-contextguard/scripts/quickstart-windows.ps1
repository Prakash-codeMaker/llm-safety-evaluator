param(
  [string]$Site = 'context-king.atlassian.net'
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

function Assert-LastExit([string]$Message) {
  if ($LASTEXITCODE -ne 0) { throw $Message }
}

Write-Host ''
Write-Host 'ContextGuard — Forge development deployment' -ForegroundColor Cyan
Write-Host "Target Jira site: $Site"
Write-Host 'This script uses your own Atlassian account through Forge CLI.'
Write-Host 'No browser sign-in card is needed. Never paste your API token into chat.'
Write-Host ''

if (-not ($Site -match '^[a-zA-Z0-9-]+\.atlassian\.net$')) {
  throw 'Site must look like context-king.atlassian.net (do not include https:// or a path).'
}

if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
  throw 'The local Forge CLI requires Node.js 24.22.1 or newer in the 24.x line. Install Node.js 24 LTS from https://nodejs.org/en/download, reopen PowerShell, then rerun this script.'
}
$nodeVersion = [version](node -p "process.versions.node")
if ($nodeVersion.Major -ne 24 -or $nodeVersion -lt [version]'24.22.1') {
  throw "Forge CLI requires a supported local Node.js LTS. Use Node.js 24.22.1 or newer in the 24.x line. The deployed Forge function still targets Node.js 26.x. You have $(node --version). Install Node.js 24.22.1, reopen PowerShell, then rerun."
}

if (-not (Get-Command npm -ErrorAction SilentlyContinue)) {
  throw 'npm was not found. Repair or reinstall Node.js 24 LTS (24.22.1 or newer), ensure npm is selected, and reopen PowerShell.'
}

Write-Host '[1/8] Installing app dependencies...' -ForegroundColor Yellow
npm install --no-audit --no-fund
Assert-LastExit 'npm install failed. Check internet access and rerun.'

Write-Host '[2/8] Running offline tests and checks...' -ForegroundColor Yellow
npm test
Assert-LastExit 'Tests failed. Stop here and share the error output.'
npm run lint
Assert-LastExit 'JavaScript syntax check failed. Stop here and share the error output.'
npm run benchmark
Assert-LastExit 'Synthetic benchmark failed. Stop here and share the error output.'
npm run demo
Assert-LastExit 'Synthetic demo failed. Stop here and share the error output.'

if (-not (Get-Command forge -ErrorAction SilentlyContinue)) {
  Write-Host '[3/8] Installing Forge CLI...' -ForegroundColor Yellow
  npm install -g @forge/cli@latest
  Assert-LastExit 'Forge CLI install failed.'
}

# Suppress the first-run usage-analytics prompt so the rest of the script can
# run predictably. This affects the local Forge CLI preference only.
forge settings set usage-analytics false
Assert-LastExit 'Could not set Forge CLI usage-analytics preference.'

Write-Host '[4/8] Sign in to Forge using a Forge-scoped API token.' -ForegroundColor Yellow
Write-Host 'Create it at: https://id.atlassian.com/manage-profile/security/api-tokens'
Write-Host 'Choose Create API token with scopes, select Forge, and use the recommended scopes.'
$email = Read-Host 'Enter the Atlassian account email used for context-king.atlassian.net'
if ([string]::IsNullOrWhiteSpace($email)) { throw 'Atlassian email is required.' }
Write-Host 'Forge will prompt for your API token. Enter it in the terminal only; do not paste it into chat.'
forge login --email $email
Assert-LastExit 'Forge login failed. Verify the Atlassian email and Forge-scoped API token.'

Write-Host '[5/8] Registering app identity if this folder has not been registered yet...' -ForegroundColor Yellow
$manifest = Get-Content -Raw .\manifest.yml
if ($manifest -match 'ari:cloud:ecosystem::app/00000000-0000-0000-0000-000000000000') {
  forge register contextguard-codegeist
  Assert-LastExit 'Forge registration failed. Do not run forge register repeatedly; share the error first.'
} else {
  Write-Host 'An app ID is already present in manifest.yml; skipping registration.' -ForegroundColor Green
}

Write-Host '[6/8] Validating Forge manifest and UI bundle...' -ForegroundColor Yellow
forge lint
Assert-LastExit 'Forge lint failed. Share the full linter output before deploying.'

Write-Host ''
Write-Host 'Ready to deploy to your Forge development environment.' -ForegroundColor Cyan
$deploy = Read-Host 'Type DEPLOY to upload ContextGuard to your Forge development environment'
if ($deploy -cne 'DEPLOY') { throw 'Stopped before deployment; no app was deployed.' }
Write-Host '[7/8] Deploying development version...' -ForegroundColor Yellow
forge deploy --environment development
Assert-LastExit 'Forge deployment failed.'

Write-Host ''
$install = Read-Host "Type INSTALL to install the app on $Site (Jira)"
if ($install -cne 'INSTALL') { throw 'Deployment completed, but installation was skipped.' }
Write-Host '[8/8] Installing Jira app...' -ForegroundColor Yellow
forge install --site $Site --product Jira --environment development
Assert-LastExit 'Forge installation failed. If already installed, use forge install --upgrade with the same site/product/environment.'

Write-Host ''
Write-Host 'ContextGuard has been deployed and installed. Open a Jira issue and find the ContextGuard issue panel.' -ForegroundColor Green
Write-Host "Jira project: https://$Site/jira/software/projects/KAN/list"
Write-Host 'Test with synthetic sample content first. Never paste real credentials or customer secrets.'
