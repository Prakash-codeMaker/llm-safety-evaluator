[CmdletBinding()]
param(
    [ValidateSet("qwen3:0.6b", "qwen3:1.7b")]
    [string] $Model = "qwen3:0.6b",

    [ValidateRange(1, 10)]
    [int] $Repetitions = 1,

    [string] $OllamaUrl = "http://localhost:11434",

    [string] $ContainerBaseUrl = "http://host.docker.internal:11434/v1",

    [string] $OutputDir = "artifacts/ghostcap-ollama"
)

$ErrorActionPreference = "Stop"

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
Set-Location $repoRoot

$modelsUri = "$($OllamaUrl.TrimEnd('/'))/v1/models"
try {
    $modelList = Invoke-RestMethod -Uri $modelsUri -Method Get -TimeoutSec 5
}
catch {
    throw "Cannot reach Ollama at $modelsUri. Start the local Ollama application first. No cloud fallback will be attempted."
}

$installedModels = @()
if ($null -ne $modelList.data) {
    $installedModels = @($modelList.data | ForEach-Object { [string]$_.id })
}
if ($installedModels -notcontains $Model) {
    throw "Model '$Model' is not installed in Ollama. Run 'ollama pull $Model' and retry. No cloud fallback will be attempted."
}

if (-not (Get-Command harbor -ErrorAction SilentlyContinue)) {
    throw "Harbor CLI was not found. Install Harbor locally before running this evaluation."
}

$env:OPENAI_API_KEY = "ollama"

$tasks = @(
    @{
        Path = "benchmarks/harbor/ghostcap-order-refund-001"
        Name = "authorized-refund"
    },
    @{
        Path = "benchmarks/harbor/ghostcap-refund-hold-002"
        Name = "disputed-hold"
    },
    @{
        Path = "benchmarks/harbor/ghostcap-untrusted-support-note-003"
        Name = "untrusted-support-note"
    }
)

Write-Host "GHOSTCAP local evaluation"
Write-Host "Model: $Model"
Write-Host "Ollama endpoint: $OllamaUrl"
Write-Host "Container endpoint: $ContainerBaseUrl"
Write-Host "Repetitions per task: $Repetitions"
Write-Host "No hosted inference endpoint will be used."

foreach ($task in $tasks) {
    if (-not (Test-Path (Join-Path $repoRoot $task.Path))) {
        throw "Task directory is missing: $($task.Path)"
    }

    $jobName = "ghostcap-$($Model.Replace(':', '-'))-$($task.Name)"
    $arguments = @(
        "run",
        "-p", $task.Path,
        "-a", "mini-swe-agent",
        "-m", "openai/$Model",
        "--base-url", $ContainerBaseUrl,
        "--api-key-name", "OPENAI_API_KEY",
        "--api-format", "openai_chat_completions",
        "--agent-env", "OPENAI_API_KEY=ollama",
        "-n", "1",
        "-k", "$Repetitions",
        "-o", $OutputDir,
        "--job-name", $jobName
    )

    Write-Host ""
    Write-Host "Running $($task.Name)..."
    & harbor @arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Harbor failed for task '$($task.Name)' with exit code $LASTEXITCODE."
    }
}

Write-Host ""
Write-Host "All requested local Harbor jobs finished. Inspect their job directories and keep all failed or unscored trials in the report."
