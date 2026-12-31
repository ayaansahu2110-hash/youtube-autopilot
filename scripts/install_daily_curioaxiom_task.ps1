param(
    [string]$Time = "10:00",
    [string]$TaskName = "CurioAxiom-Daily-ICIV-Short",
    [ValidateSet("public", "unlisted", "private")]
    [string]$Privacy = "public",
    [ValidateSet("shorts", "long")]
    [string]$Format = "shorts"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
$Launcher = Join-Path $RepoRoot "scripts\run_curioaxiom_iciv.ps1"
$LogDir = Join-Path $RepoRoot "logs"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

if (-not (Test-Path $Launcher)) {
    throw "Launcher not found: $Launcher"
}

$Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$Launcher`" -VideoMode flow_continuous -Format $Format -Privacy $Privacy -Scheduled"
$Action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $Arguments -WorkingDirectory $RepoRoot
$Trigger = New-ScheduledTaskTrigger -Daily -At $Time
$Settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -DontStopIfGoingOnBatteries `
    -AllowStartIfOnBatteries `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Hours 4)

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Description "CurioAxiom daily ICIV Flow continuous lip-synced Short prep + watcher (default $Privacy, logs in logs/daily_iciv.log)." `
    -Force | Out-Null

Write-Host "[OK] Registered Windows Scheduled Task: $TaskName (daily at $Time, privacy=$Privacy)" -ForegroundColor Green
Get-ScheduledTask -TaskName $TaskName | Select-Object TaskName, State, @{N="NextRunTime";E={(Get-ScheduledTaskInfo -TaskName $_.TaskName).NextRunTime}} | Format-Table -AutoSize
