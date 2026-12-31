param(
    [ValidateSet("private", "unlisted", "public")]
    [string]$Privacy = "public",

    [ValidateSet("shorts", "long")]
    [string]$Format = "shorts",

    [ValidateSet("flow_continuous", "25d_stills")]
    [string]$VideoMode = "flow_continuous",

    [ValidateSet("auto", "batch_drop", "gemini_api")]
    [string]$ImageProvider = "auto",

    [string]$ResumeRunId = "",

    [string]$PublishAtIST = "",

    [string]$TopicHint = "",

    [switch]$WatchInbox,

    [switch]$PostComment,

    [switch]$NoPostComment,

    [switch]$DryRun,

    [switch]$SkipUpload,

    [switch]$Scheduled
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
$Python = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$LogDir = Join-Path $RepoRoot "logs"
$LockFile = Join-Path $LogDir "daily_iciv.lock"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

if (-not (Test-Path $Python)) {
    throw "Virtualenv python not found at $Python"
}

if ($Scheduled) {
    $LogFile = Join-Path $LogDir "daily_iciv.log"
    if (Test-Path $LockFile) {
        $ageHours = ((Get-Date) - (Get-Item $LockFile).LastWriteTime).TotalHours
        if ($ageHours -lt 6) {
            "$(Get-Date -Format o) [SKIP] Lockfile active ($LockFile, age=$([math]::Round($ageHours, 2))h)" | Add-Content $LogFile
            exit 0
        }
    }
    Set-Content -Path $LockFile -Value $PID
    Start-Transcript -Path $LogFile -Append | Out-Null
}

Push-Location $RepoRoot
try {
    if (-not $env:TEMP_WORK_DIR) {
        $env:TEMP_WORK_DIR = Join-Path $RepoRoot ".temp_work"
    }
    $CommentFlag = if ($NoPostComment) { "--no-post-comment" } else { "--post-comment" }

    if ($ResumeRunId) {
        Write-Host "[ICIV Autopilot] Resuming run_id=$ResumeRunId (mode=$VideoMode, format=$Format, privacy=$Privacy)" -ForegroundColor Cyan

        if ($VideoMode -eq "flow_continuous") {
            $argsList = @(
                "-m", "iciv.pipeline",
                "--run-id", $ResumeRunId,
                "--video-mode", "flow_continuous",
                "--format", $Format,
                "--watch-flow-inbox"
            )
        } else {
            $argsList = @(
                "-m", "iciv.pipeline",
                "--stage", "all",
                "--run-id", $ResumeRunId,
                "--video-mode", "25d_stills",
                "--format", $Format,
                "--image-provider", $ImageProvider
            )
            if ($WatchInbox -or $ImageProvider -eq "batch_drop") {
                $argsList += "--watch-inbox"
            }
        }
        if ($DryRun) {
            $argsList += "--dry-run"
        } elseif (-not $SkipUpload) {
            $argsList += @("--upload", "--privacy", $Privacy, $CommentFlag)
            if ($PublishAtIST) {
                $argsList += @("--publish-at-ist", $PublishAtIST)
            }
        }

        & $Python @argsList
        if ($LASTEXITCODE -ne 0) {
            throw "ICIV resume failed with exit code $LASTEXITCODE"
        }

        $ReceiptPath = Join-Path $RepoRoot "runs\$ResumeRunId\upload_receipt.json"
        if (Test-Path $ReceiptPath) {
            Write-Host "[ICIV Autopilot] Upload receipt:" -ForegroundColor Green
            Get-Content $ReceiptPath
        }
        exit 0
    }

    $RunId = "iciv_" + (Get-Date).ToUniversalTime().ToString("yyyyMMdd_HHmmss") + "_" + ([guid]::NewGuid().ToString("N").Substring(0, 6))
    Write-Host "[ICIV Autopilot] Preparing fresh run_id=$RunId (mode=$VideoMode, format=$Format, privacy=$Privacy)" -ForegroundColor Cyan

    $prepArgs = @(
        "-m", "iciv.pipeline",
        "--sync-analytics",
        "--prepare-autopilot",
        "--run-id", $RunId,
        "--video-mode", $VideoMode,
        "--format", $Format,
        "--image-provider", $ImageProvider,
        "--privacy", $Privacy
    )
    if ($TopicHint) {
        $prepArgs += @("--topic-hint", $TopicHint)
    }
    if ($DryRun) {
        $prepArgs += "--dry-run"
    }

    & $Python @prepArgs
    if ($LASTEXITCODE -ne 0) {
        throw "ICIV prepare-autopilot failed with exit code $LASTEXITCODE"
    }

    $HandoverPath = Join-Path $RepoRoot "runs\$RunId\autopilot_handover.json"
    if (Test-Path $HandoverPath) {
        Write-Host "[ICIV Autopilot] Handover manifest ready: $HandoverPath" -ForegroundColor Green
        Get-Content $HandoverPath
    } else {
        throw "Expected handover manifest was not written: $HandoverPath"
    }

    # In scheduled mode for flow_continuous, start the background watcher automatically.
    if ($Scheduled -and -not $DryRun -and $VideoMode -eq "flow_continuous") {
        $watchArgs = @(
            "-m", "iciv.pipeline",
            "--run-id", $RunId,
            "--video-mode", "flow_continuous",
            "--format", $Format,
            "--watch-flow-inbox",
            "--upload",
            "--privacy", $Privacy,
            $CommentFlag
        )
        if ($PublishAtIST) {
            $watchArgs += @("--publish-at-ist", $PublishAtIST)
        }
        Start-Process -FilePath $Python -ArgumentList $watchArgs -WorkingDirectory $RepoRoot -WindowStyle Hidden `
            -RedirectStandardOutput (Join-Path $LogDir "watch_$RunId.out.log") `
            -RedirectStandardError (Join-Path $LogDir "watch_$RunId.err.log") | Out-Null
        Write-Host "[ICIV Autopilot] Started background Flow watcher for run_id=$RunId" -ForegroundColor Cyan
    }
}
finally {
    Pop-Location
    if ($Scheduled) {
        Stop-Transcript | Out-Null
        Remove-Item $LockFile -Force -ErrorAction SilentlyContinue
    }
}
