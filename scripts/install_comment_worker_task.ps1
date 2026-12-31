param(
    [string]$TaskName = "CurioAxiom-Post-Scheduled-Comment"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
$Python = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$LogDir = Join-Path $RepoRoot "logs"
$LogFile = Join-Path $LogDir "comment_worker.log"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

if (-not (Test-Path $Python)) {
    throw "Virtualenv python not found at $Python"
}

$RunnerScript = Join-Path $RepoRoot "scripts\run_comment_worker.ps1"
@"
`$ErrorActionPreference = 'Continue'
Set-Location '$RepoRoot'
"`$(Get-Date -Format o) [START] iciv.comment_worker" | Add-Content '$LogFile'
& '$Python' -m iciv.comment_worker *>> '$LogFile'
"`$(Get-Date -Format o) [DONE] exit=`$LASTEXITCODE" | Add-Content '$LogFile'
"@ | Set-Content -Path $RunnerScript -Encoding UTF8

$Action = New-ScheduledTaskAction `
    -Execute "powershell.exe" `
    -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$RunnerScript`"" `
    -WorkingDirectory $RepoRoot

$Triggers = @(
    (New-ScheduledTaskTrigger -Daily -At "10:05"),
    (New-ScheduledTaskTrigger -Daily -At "10:15")
)

$Settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -DontStopIfGoingOnBatteries `
    -AllowStartIfOnBatteries `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 10)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Triggers `
    -Settings $Settings `
    -Description "Posts deferred CurioAxiom first comments from state/curioaxiom/pending_comments.json at 10:05 AM and 10:15 AM daily." `
    -Force | Out-Null

Write-Host "[OK] Registered Windows Scheduled Task: $TaskName (daily at 10:05 AM + 10:15 AM retry)" -ForegroundColor Green
Get-ScheduledTask -TaskName $TaskName | Select-Object TaskName, State, @{N="NextRunTime";E={(Get-ScheduledTaskInfo -TaskName $_.TaskName).NextRunTime}} | Format-Table -AutoSize
