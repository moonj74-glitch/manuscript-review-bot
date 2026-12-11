# Registers a Windows Task Scheduler job that runs Manuscript Review Bot
# every night with no window (pythonw.exe). Run it yourself in PowerShell:
#   powershell -ExecutionPolicy Bypass -File .\windows\schedule-nightly.ps1
# Options: -Time "2:30AM"   -WakeToRun (wake a sleeping PC for the run)
param(
  [string]$Time = "1:00AM",
  [switch]$WakeToRun
)

$key = [Environment]::GetEnvironmentVariable("BACKGROUND_ANTHROPIC_API_KEY", "User")
if (-not $key) {
  Write-Warning "BACKGROUND_ANTHROPIC_API_KEY is not set. Run: setx BACKGROUND_ANTHROPIC_API_KEY `"sk-ant-...`" and sign out and back in. The nightly run will stop until it is set."
}
if ([Environment]::GetEnvironmentVariable("ANTHROPIC_API_KEY", "User")) {
  Write-Warning "ANTHROPIC_API_KEY is set for your account. Claude Code may bill API credits instead of your plan. The bot does not need it."
}

$python = (& py -3 -c "import sys; print(sys.executable)").Trim()
$pythonw = Join-Path (Split-Path $python) "pythonw.exe"
if (-not (Test-Path $pythonw)) { throw "Could not find pythonw.exe next to $python" }

$action = New-ScheduledTaskAction -Execute $pythonw -Argument "-m manuscript_review_bot run"
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
  -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 8)
if ($WakeToRun) { $settings.WakeToRun = $true }

Register-ScheduledTask -TaskName "Manuscript Review Bot" -Action $action -Trigger $trigger `
  -Settings $settings -Description "Overnight manuscript reviews on the Claude API" -Force | Out-Null

Write-Host "Scheduled 'Manuscript Review Bot' daily at $Time using $pythonw"
Write-Host "To remove it later: Unregister-ScheduledTask -TaskName 'Manuscript Review Bot'"
