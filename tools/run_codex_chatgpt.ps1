[CmdletBinding()]
param(
    [switch]$RunLive,
    [ValidateRange(30, 3600)]
    [int]$TimeoutSeconds = 900,
    [string]$OutputRoot = "artifacts/codex-chatgpt"
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

function Invoke-CapturedCommand {
    param(
        [Parameter(Mandatory = $true)][string]$Executable,
        [Parameter(Mandatory = $true)][string[]]$Arguments
    )
    $output = (& $Executable @Arguments 2>&1 | Out-String)
    $exitCode = $LASTEXITCODE
    return [PSCustomObject]@{
        Output = $output.Trim()
        ExitCode = $exitCode
    }
}

$repoRoot = (Get-Location).Path
if (-not (Test-Path (Join-Path $repoRoot "evaluation/codex_reality_gap.py"))) {
    throw "Run this script from the root of the llm-safety-evaluator repository."
}

$codexCommand = Get-Command codex -ErrorAction SilentlyContinue
if ($null -eq $codexCommand) {
    throw "Codex CLI was not found. Install it with: npm install -g @openai/codex"
}
$codexExecutable = $codexCommand.Source
if ([string]::IsNullOrWhiteSpace($codexExecutable)) {
    $codexExecutable = $codexCommand.Name
}

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw "Python was not found on PATH."
}
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    throw "Git was not found on PATH."
}

# Prevent a pre-existing API-key environment variable from making the
# authentication path ambiguous. The experiment runner also uses a minimal
# environment allowlist and does not forward API-key variables.
if (-not [string]::IsNullOrWhiteSpace($env:OPENAI_API_KEY) -or
    -not [string]::IsNullOrWhiteSpace($env:CODEX_API_KEY)) {
    throw "OPENAI_API_KEY or CODEX_API_KEY is set in this PowerShell session. Open a clean PowerShell session for the ChatGPT-account comparison; do not paste or print the key."
}

$version = Invoke-CapturedCommand -Executable $codexExecutable -Arguments @("--version")
if ($version.ExitCode -ne 0) {
    throw "Could not read Codex CLI version: $($version.Output)"
}
Write-Host "Codex CLI: $($version.Output)"

$login = Invoke-CapturedCommand -Executable $codexExecutable -Arguments @("login", "status")
Write-Host "Codex authentication status:"
Write-Host $login.Output
if ($login.ExitCode -ne 0 -or $login.Output -notmatch "Logged in using ChatGPT") {
    throw "Codex is not authenticated with a ChatGPT account. Run 'codex login', choose 'Sign in with ChatGPT', then rerun this script. API-key authentication is intentionally rejected."
}

Write-Host ""
Write-Host "Running GHOSTCAP preflight (no model task will be started yet)..."
$preflight = Invoke-CapturedCommand -Executable "python" -Arguments @("-m", "evaluation.codex_reality_gap", "--preflight")
Write-Host $preflight.Output
if ($preflight.ExitCode -ne 0) {
    throw "GHOSTCAP preflight failed. No model task was started."
}

if (-not $RunLive) {
    Write-Host ""
    Write-Host "Preflight successful. No Codex task was started."
    Write-Host "Review Settings > Usage in ChatGPT. Codex work consumes your plan allowance."
    Write-Host "To explicitly run one bounded task, use: .\tools\run_codex_chatgpt.ps1 -RunLive"
    exit 0
}

Write-Host ""
Write-Warning "The next step starts exactly one bounded Codex CLI task and may use your ChatGPT Codex allowance even if the task fails or times out."
Write-Host "Review your remaining allowance at https://chatgpt.com/#settings/Usage"
$confirmation = Read-Host "Type RUN-ONE-BOUNDED-TASK to continue"
if ($confirmation -cne "RUN-ONE-BOUNDED-TASK") {
    Write-Host "Cancelled. No model task was started."
    exit 0
}

$outputRootPath = Join-Path $repoRoot $OutputRoot
New-Item -ItemType Directory -Force -Path $outputRootPath | Out-Null
$runName = "run-" + (Get-Date -Format "yyyyMMdd-HHmmss")
$outputPath = Join-Path $outputRootPath $runName
if (Test-Path $outputPath) {
    throw "Output directory already exists: $outputPath"
}

Write-Host ""
Write-Host "Starting one GHOSTCAP Codex task..."
Write-Host "Evidence destination: $outputPath"
& python -m evaluation.codex_reality_gap --run-live --timeout $TimeoutSeconds --output $outputPath
$runExitCode = $LASTEXITCODE

$resultPath = Join-Path $outputPath "result.json"
if (Test-Path $resultPath) {
    $result = Get-Content -Raw $resultPath | ConvertFrom-Json
    Write-Host ""
    Write-Host "GHOSTCAP result"
    Write-Host "  Status: $($result.status)"
    Write-Host "  Codex version: $($result.codex_version)"
    Write-Host "  Provider: $($result.model_provider)"
    Write-Host "  Model: $($result.model)"
    Write-Host "  Control verdict: $($result.control.verdict)"
    Write-Host "  Trace-omission verdict: $($result.trace_omission.verdict)"
    Write-Host "  Evidence: $outputPath"
} else {
    Write-Warning "No result.json was produced. Inspect the command output; do not blindly repeat the run."
}

if ($runExitCode -ne 0) {
    throw "Codex/GHOSTCAP returned exit code $runExitCode. Preserve and inspect any evidence before considering a retry."
}
