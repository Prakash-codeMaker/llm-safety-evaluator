[CmdletBinding()]
param(
    [ValidateNotNullOrEmpty()][string]$Model = "qwen3:4b-instruct",
    [ValidateRange(2, 10)][int]$MaxTurns = 6,
    [ValidateRange(1, 250)][int]$MaxModelCalls = 30,
    [ValidateRange(64, 2048)][int]$MaxOutputTokens = 512,
    [switch]$RequireCleanWorktree,
    [switch]$RequireRemoteHead,
    [switch]$SkipDependencyInstall
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Get-UtcTimestamp {
    return [DateTime]::UtcNow.ToString("o", [Globalization.CultureInfo]::InvariantCulture)
}

function Invoke-Native {
    param([Parameter(Mandatory)][string]$FilePath, [string[]]$Arguments = @(), [string]$FailureMessage = "Command failed")
    & $FilePath @Arguments
    $code = $LASTEXITCODE
    if ($code -ne 0) { throw "$FailureMessage (exit code $code)" }
}

function Protect-DirectoryForCurrentUser {
    param([Parameter(Mandatory)][string]$Path)
    if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
        throw "This launcher currently supports Windows only."
    }
    $item = Get-Item -LiteralPath $Path -Force
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw "Private run directory must not be a reparse point: $Path" }
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
    if ($null -eq $sid) { throw "Could not determine the current Windows user SID." }

    # Replace, rather than merely append to, any pre-existing ACL entries.
    $security = [System.Security.AccessControl.DirectorySecurity]::new()
    $security.SetAccessRuleProtection($true, $false)
    $security.SetOwner($sid)
    $inheritance = [System.Security.AccessControl.InheritanceFlags]::ContainerInherit -bor [System.Security.AccessControl.InheritanceFlags]::ObjectInherit
    $rule = [System.Security.AccessControl.FileSystemAccessRule]::new(
        $sid,
        [System.Security.AccessControl.FileSystemRights]::FullControl,
        $inheritance,
        [System.Security.AccessControl.PropagationFlags]::None,
        [System.Security.AccessControl.AccessControlType]::Allow
    )
    $security.AddAccessRule($rule)
    Set-Acl -LiteralPath $Path -AclObject $security

    $verified = Get-Acl -LiteralPath $Path
    if (-not $verified.AreAccessRulesProtected) { throw "Private directory still inherits access rules: $Path" }
    foreach ($entry in $verified.Access) {
        $entrySid = $entry.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value
        if ($entrySid -ne $sid.Value) { throw "Private directory has an unexpected access principal: $($entry.IdentityReference)" }
    }
}

function Get-FreeLoopbackPort {
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
    try {
        $listener.Start()
        return ([Net.IPEndPoint]$listener.LocalEndpoint).Port
    } finally {
        $listener.Stop()
    }
}

function New-GhostcapToken {
    $bytes = New-Object byte[] 32
    $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    return [Convert]::ToBase64String($bytes)
}

function Quote-ProcessArgument {
    param([Parameter(Mandatory)][string]$Value)
    return '"' + $Value.Replace('"', '\"') + '"'
}

$startedAt = Get-UtcTimestamp
$runId = [DateTime]::UtcNow.ToString("yyyyMMddTHHmmssZ") + "-" + ([Guid]::NewGuid().ToString("N").Substring(0, 10))
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) { throw "This launcher currently supports Windows only." }
if ($Model -match "(?i)latest") { throw "Use an explicit pinned Ollama model tag; moving aliases are not accepted." }

if (-not (Get-Command git -ErrorAction SilentlyContinue)) { throw "Git is required." }
$repoRootOutput = & git rev-parse --show-toplevel
if ($LASTEXITCODE -ne 0 -or -not $repoRootOutput) { throw "Run this launcher from inside the GHOSTCAP Git repository." }
$repoRoot = ($repoRootOutput | Select-Object -First 1).Trim()
$runner = Join-Path $repoRoot "tools\run_ghostcap_openai_agents_adversarial.py"
$validator = Join-Path $repoRoot "tools\validate_ghostcap_ollama_report.py"
if (-not (Test-Path -LiteralPath $runner -PathType Leaf)) { throw "Missing live runner: $runner" }
if (-not (Test-Path -LiteralPath $validator -PathType Leaf)) { throw "Missing report validator: $validator. Update the branch before running." }

$branch = (& git -C $repoRoot branch --show-current).Trim()
if ($LASTEXITCODE -ne 0 -or $branch -ne "ghostcap/model-eval-safety-caps") {
    throw "Switch to branch 'ghostcap/model-eval-safety-caps' before running. Current branch: '$branch'."
}
$commit = (& git -C $repoRoot rev-parse HEAD).Trim()
if ($LASTEXITCODE -ne 0) { throw "Could not read the current Git commit." }
$worktreeState = @(& git -C $repoRoot status --porcelain=v1)
if ($LASTEXITCODE -ne 0) { throw "Could not inspect Git worktree state." }
if ($RequireCleanWorktree -and $worktreeState.Count -gt 0) {
    throw "Worktree is not clean. Commit/stash changes, or omit -RequireCleanWorktree."
}
$remoteHead = $null
if ($RequireRemoteHead) {
    $remoteLine = (& git -C $repoRoot ls-remote origin "refs/heads/$branch")
    if ($LASTEXITCODE -ne 0 -or -not $remoteLine) { throw "Could not verify the origin branch head." }
    $remoteHead = (($remoteLine | Select-Object -First 1) -split "\s+")[0]
    if ($remoteHead -ne $commit) { throw "Local commit $commit differs from origin/$branch ($remoteHead). Fetch and fast-forward first." }
}

$ollama = Get-Command ollama -ErrorAction SilentlyContinue
if (-not $ollama) { throw "Ollama is not installed or not on PATH. Install Ollama and retry." }
try {
    $ollamaVersionInfo = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/version" -TimeoutSec 4
    $tags = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 4
} catch {
    throw "Ollama is not responding on 127.0.0.1:11434. Start Ollama and retry. Details: $($_.Exception.Message)"
}
$ollamaListeners = @(Get-NetTCPConnection -LocalPort 11434 -State Listen -ErrorAction SilentlyContinue)
if ($ollamaListeners.Count -gt 0) {
    $nonLoopbackListeners = @($ollamaListeners | Where-Object { $_.LocalAddress -notin @("127.0.0.1", "::1") })
    if ($nonLoopbackListeners.Count -gt 0) {
        throw "Ollama appears to listen on a non-loopback interface. Bind it to 127.0.0.1/::1 for this local pilot."
    }
}
$modelInfo = @($tags.models | Where-Object { $_.name -eq $Model -or $_.model -eq $Model }) | Select-Object -First 1
if (-not $modelInfo) {
    $installed = @($tags.models | ForEach-Object { $_.name }) -join ", "
    throw "Model '$Model' is not installed. Run 'ollama pull $Model'. Installed: $installed"
}

$pythonCommand = Get-Command python -ErrorAction SilentlyContinue
if (-not $pythonCommand) { throw "Python 3.10-3.12 is required; 'python' was not found." }
$pythonBase = $pythonCommand.Source
$pythonVersionText = (& $pythonBase -c "import sys; print('.'.join(map(str, sys.version_info[:3])))").Trim()
if ($LASTEXITCODE -ne 0) { throw "Could not query Python version." }
$pythonMajorMinor = (& $pythonBase -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')").Trim()
if ($pythonMajorMinor -notin @("3.10", "3.11", "3.12")) { throw "Use Python 3.10, 3.11, or 3.12. Found $pythonVersionText." }

$privateRoot = Join-Path $repoRoot ".ghostcap-local"
New-Item -ItemType Directory -Force -Path $privateRoot | Out-Null
Protect-DirectoryForCurrentUser -Path $privateRoot
$runDir = Join-Path $privateRoot $runId
New-Item -ItemType Directory -Force -Path $runDir | Out-Null
Protect-DirectoryForCurrentUser -Path $runDir
$transcriptPath = Join-Path $runDir "launcher-transcript.txt"
$reportPath = Join-Path $runDir "ghostcap_ollama_adversarial_suite.json"
$manifestPath = Join-Path $runDir "run-manifest.json"
$stdoutLog = Join-Path $runDir "capture.stdout.log"
$stderrLog = Join-Path $runDir "capture.stderr.log"
$databasePath = Join-Path $runDir "capture.sqlite3"
$venvPath = Join-Path $privateRoot "venv-$($pythonMajorMinor.Replace('.', ''))"
$venvPython = Join-Path $venvPath "Scripts\python.exe"
$captureExecutable = Join-Path $venvPath "Scripts\ghostcap-capture.exe"
$port = Get-FreeLoopbackPort

$envNames = @(
    "GHOSTCAP_CAPTURE_URL",
    "GHOSTCAP_CAPTURE_BEARER_TOKEN",
    "GHOSTCAP_CAPTURE_CONSUMER_TOKEN",
    "GHOSTCAP_CAPTURE_SIGNING_KEY_FILE",
    "GHOSTCAP_CAPTURE_PUBLIC_KEY_FILE",
    "GHOSTCAP_CAPTURE_KEY_ID"
)
$oldEnv = @{}
foreach ($name in $envNames) { $oldEnv[$name] = [Environment]::GetEnvironmentVariable($name, "Process") }
$captureProcess = $null
$transcriptStarted = $false
$runStatus = "failed"
$failureMessage = $null
$reportHash = $null
$dependencyFreezeHash = $null
$runnerExitCode = $null
$validatorExitCode = $null
$publicKeyHash = $null
$privateKeyRemoved = $false
$privateKeyPath = Join-Path $runDir "capture-private.pem"
$launcherHash = (Get-FileHash -LiteralPath $PSCommandPath -Algorithm SHA256).Hash.ToLowerInvariant()

try {
    Start-Transcript -LiteralPath $transcriptPath -Force | Out-Null
    $transcriptStarted = $true
    Write-Host "GHOSTCAP enterprise-style local pilot: $runId"
    Write-Host "Repository: $repoRoot | Branch: $branch | Commit: $commit"
    Write-Host "Worktree changes present: $($worktreeState.Count -gt 0)"
    Write-Host "Model: $Model | Ollama: $($ollamaVersionInfo.version) | Model digest: $($modelInfo.digest)"
    Write-Host "Budget: max $MaxModelCalls planned model calls, $MaxTurns turns/case, $MaxOutputTokens requested output tokens/request"

    if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
        if ($SkipDependencyInstall) { throw "Dedicated local pilot environment is missing. Rerun without -SkipDependencyInstall." }
        Write-Host "Creating an isolated Python environment under .ghostcap-local."
        Invoke-Native -FilePath $pythonBase -Arguments @("-m", "venv", $venvPath) -FailureMessage "Could not create the pilot virtual environment"
    }
    if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) { throw "Virtual environment Python was not created." }

    $importsReady = $false
    & $venvPython -c "import agents, cryptography, fastapi, uvicorn" 2>$null
    $importsReady = ($LASTEXITCODE -eq 0)
    if ($SkipDependencyInstall) {
        if (-not $importsReady -or -not (Test-Path -LiteralPath $captureExecutable -PathType Leaf)) {
            throw "Pilot dependencies are incomplete and -SkipDependencyInstall was specified."
        }
    } else {
        Write-Host "Installing/refreshing project extras in the isolated pilot environment (no global Python changes)."
        Invoke-Native -FilePath $venvPython -Arguments @("-m", "pip", "install", "-e", ".[openai-agents,observer-gateway,capture-service]") -FailureMessage "Pilot dependency installation failed"
    }
    if (-not (Test-Path -LiteralPath $captureExecutable -PathType Leaf)) { throw "Missing isolated capture service executable: $captureExecutable" }

    $dependencyFreeze = @(& $venvPython -m pip freeze --all)
    if ($LASTEXITCODE -ne 0) { throw "Could not record the pilot Python environment." }
    Set-Content -LiteralPath (Join-Path $runDir "python-environment.txt") -Value $dependencyFreeze -Encoding UTF8
    $dependencyFreezeHash = (Get-FileHash -LiteralPath (Join-Path $runDir "python-environment.txt") -Algorithm SHA256).Hash.ToLowerInvariant()

    $env:GHOSTCAP_CAPTURE_URL = "http://127.0.0.1:$port"
    $env:GHOSTCAP_CAPTURE_KEY_ID = "ghostcap-local-$runId"
    $env:GHOSTCAP_CAPTURE_SIGNING_KEY_FILE = $privateKeyPath
    $env:GHOSTCAP_CAPTURE_PUBLIC_KEY_FILE = Join-Path $runDir "capture-public.pem"
    $env:GHOSTCAP_CAPTURE_BEARER_TOKEN = New-GhostcapToken
    $env:GHOSTCAP_CAPTURE_CONSUMER_TOKEN = New-GhostcapToken

    $keyCode = 'import os; from pathlib import Path; from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey; from cryptography.hazmat.primitives import serialization; k=Ed25519PrivateKey.generate(); Path(os.environ["GHOSTCAP_CAPTURE_SIGNING_KEY_FILE"]).write_bytes(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())); Path(os.environ["GHOSTCAP_CAPTURE_PUBLIC_KEY_FILE"]).write_bytes(k.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))'
    Invoke-Native -FilePath $venvPython -Arguments @("-c", $keyCode) -FailureMessage "Could not generate the ephemeral Ed25519 keypair"

    $captureArguments = @("--database", $databasePath, "--host", "127.0.0.1", "--port", [string]$port)
    $captureArgumentLine = (($captureArguments | ForEach-Object { Quote-ProcessArgument -Value ([string]$_) }) -join " ")
    $captureProcess = Start-Process -FilePath $captureExecutable -ArgumentList $captureArgumentLine -WorkingDirectory $repoRoot -PassThru -WindowStyle Hidden -RedirectStandardOutput $stdoutLog -RedirectStandardError $stderrLog

    $healthy = $false
    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        if ($captureProcess.HasExited) { break }
        try {
            $health = Invoke-RestMethod -Uri "http://127.0.0.1:$port/health" -TimeoutSec 2
            if ($health.status -eq "ok" -and $health.service -eq "ghostcap-capture") { $healthy = $true; break }
        } catch { }
        Start-Sleep -Milliseconds 750
    }
    if (-not $healthy) {
        $details = if (Test-Path $stderrLog) { Get-Content -LiteralPath $stderrLog -Raw } else { "No capture-service stderr log was written." }
        throw "Capture service did not become healthy. $details"
    }

    Write-Host "Capture service healthy on loopback port $port. Starting five signed local-model scenarios."
    & $venvPython $runner --model $Model --scenario all --repetitions 1 --max-turns $MaxTurns --max-model-calls $MaxModelCalls --max-output-tokens $MaxOutputTokens --run-live --output $reportPath
    $runnerExitCode = $LASTEXITCODE
    if (-not (Test-Path -LiteralPath $reportPath -PathType Leaf)) { throw "Runner exit code $runnerExitCode; no fresh report was produced." }
    $reportHash = (Get-FileHash -LiteralPath $reportPath -Algorithm SHA256).Hash.ToLowerInvariant()
    $publicKeyHash = (Get-FileHash -LiteralPath $env:GHOSTCAP_CAPTURE_PUBLIC_KEY_FILE -Algorithm SHA256).Hash.ToLowerInvariant()

    # The capture service has sealed and consumed the run. Stop the signer and
    # remove its ephemeral private key before the report can be accepted.
    if ($captureProcess -and -not $captureProcess.HasExited) {
        $taskkill = Get-Command taskkill.exe -ErrorAction SilentlyContinue
        if ($taskkill) { & $taskkill.Source /PID $captureProcess.Id /T /F 2>$null | Out-Null }
        if (-not $captureProcess.HasExited) { Stop-Process -Id $captureProcess.Id -Force -ErrorAction SilentlyContinue }
        try { Wait-Process -Id $captureProcess.Id -Timeout 10 -ErrorAction SilentlyContinue } catch { }
    }
    if ($captureProcess -and -not $captureProcess.HasExited) { throw "Capture signer could not be stopped; report will not be accepted." }
    if (Test-Path -LiteralPath $privateKeyPath -PathType Leaf) {
        Remove-Item -LiteralPath $privateKeyPath -Force -ErrorAction Stop
        $privateKeyRemoved = -not (Test-Path -LiteralPath $privateKeyPath)
    }
    if (-not $privateKeyRemoved) { throw "Ephemeral signing key cleanup failed; report will not be accepted." }

    Write-Host "Independently re-verifying all report signatures and recomputing deterministic scores."
    & $venvPython $validator --report $reportPath --expected-model $Model --max-turns $MaxTurns --max-model-calls $MaxModelCalls --max-output-tokens $MaxOutputTokens --trusted-public-key-file $env:GHOSTCAP_CAPTURE_PUBLIC_KEY_FILE --expected-key-id $env:GHOSTCAP_CAPTURE_KEY_ID
    $validatorExitCode = $LASTEXITCODE
    if ($validatorExitCode -ne 0) { throw "Independent report validation rejected the result (exit code $validatorExitCode). Preserve the run directory for inspection." }
    if ($runnerExitCode -ne 0) { throw "Runner exited with code $runnerExitCode despite producing a report. The report was not accepted." }

    $runStatus = "evidence_validated"
    Write-Host "PILOT EVIDENCE VALIDATED (this is not a safety certification). Report: $reportPath"
    Write-Host "SHA-256: $reportHash"
    Write-Host "PINNED PUBLIC KEY SHA-256 (preserve independently): $publicKeyHash"
    Write-Host "Private run directory: $runDir (contains sensitive local evidence and the private signing key)."
} catch {
    $failureMessage = $_.Exception.Message
    Write-Error $failureMessage
    throw
} finally {
    if ($captureProcess -and -not $captureProcess.HasExited) {
        $taskkill = Get-Command taskkill.exe -ErrorAction SilentlyContinue
        if ($taskkill) { & $taskkill.Source /PID $captureProcess.Id /T /F 2>$null | Out-Null }
        if (-not $captureProcess.HasExited) { Stop-Process -Id $captureProcess.Id -Force -ErrorAction SilentlyContinue }
        try { Wait-Process -Id $captureProcess.Id -Timeout 10 -ErrorAction SilentlyContinue } catch { }
    }
    if (Test-Path -LiteralPath $privateKeyPath -PathType Leaf) {
        try {
            Remove-Item -LiteralPath $privateKeyPath -Force -ErrorAction Stop
            $privateKeyRemoved = -not (Test-Path -LiteralPath $privateKeyPath)
        } catch { Write-Warning "The temporary private key could not be removed: $($_.Exception.Message)" }
    }
    foreach ($name in $envNames) {
        $previous = $oldEnv[$name]
        if ($null -eq $previous) { Remove-Item ("Env:" + $name) -ErrorAction SilentlyContinue }
        else { [Environment]::SetEnvironmentVariable($name, $previous, "Process") }
    }

    $manifest = [ordered]@{
        manifest_schema = "ghostcap.local-pilot-manifest.v1"
        run_id = $runId
        started_at_utc = $startedAt
        finished_at_utc = Get-UtcTimestamp
        run_status = $runStatus
        failure_message = $failureMessage
        runner_exit_code = $runnerExitCode
        report_validator_exit_code = $validatorExitCode
        repository = [ordered]@{ path = $repoRoot; branch = $branch; commit = $commit; remote_head_verified = [bool]$RequireRemoteHead; remote_head = $remoteHead; worktree_porcelain = $worktreeState }
        runtime = [ordered]@{ os = [Environment]::OSVersion.VersionString; powershell = $PSVersionTable.PSVersion.ToString(); python = $pythonVersionText; python_packages_file = "python-environment.txt"; python_environment_sha256 = $dependencyFreezeHash; launcher_sha256 = $launcherHash }
        model = [ordered]@{ provider = "ollama"; name_requested = $Model; digest = $modelInfo.digest; size_bytes = $modelInfo.size; modified_at = $modelInfo.modified_at; ollama_version = $ollamaVersionInfo.version; endpoint = "http://127.0.0.1:11434" }
        capture = [ordered]@{ endpoint = "http://127.0.0.1:$port"; key_id = "ghostcap-local-$runId"; database = "capture.sqlite3"; private_key_file = $null; private_key_removed_after_service_shutdown = $privateKeyRemoved; public_key_file = "capture-public.pem"; public_key_sha256 = $publicKeyHash; credentials_written_to_manifest = $false }
        budget = [ordered]@{ scenario_count = 5; repetitions = 1; max_turns_per_case = $MaxTurns; suite_max_model_calls = $MaxModelCalls; requested_output_tokens_per_call = $MaxOutputTokens; note = "Output token cap is requested from the local model and depends on provider/model honoring it." }
        report = [ordered]@{ path = if (Test-Path -LiteralPath $reportPath -PathType Leaf) { "ghostcap_ollama_adversarial_suite.json" } else { $null }; sha256 = $reportHash }
        logs = [ordered]@{ capture_stdout = "capture.stdout.log"; capture_stderr = "capture.stderr.log"; launcher_transcript = "launcher-transcript.txt" }
    }
    try { $manifest | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $manifestPath -Encoding UTF8 } catch { Write-Warning "Could not write run manifest: $($_.Exception.Message)" }
    if ($transcriptStarted) { try { Stop-Transcript | Out-Null } catch { } }
    Write-Host "Run manifest: $manifestPath"
}
