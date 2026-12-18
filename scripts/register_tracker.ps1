# Register or update the interactive user's task. Preview with -WhatIf.
[CmdletBinding(SupportsShouldProcess)]
param()

$ErrorActionPreference = 'Stop'
$name = 'Erum Unified Rank Tracker'
$repo = Split-Path -Parent $PSScriptRoot
$runner = Join-Path $PSScriptRoot 'run_tracker.ps1'
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
if ([TimeZoneInfo]::Local.Id -ne 'Korea Standard Time') { throw 'The local time zone must be Korea Standard Time.' }
if (-not (Test-Path -LiteralPath $runner) -or -not (Test-Path -LiteralPath "$repo\.venv\Scripts\python.exe")) {
    throw 'Tracker script or .venv interpreter not found.'
}

# Use a future boundary so re-registering after 09:15 cannot launch a duplicate today.
$at = (Get-Date).Date.AddHours(9).AddMinutes(15)
if ($at -le (Get-Date)) { $at = $at.AddDays(1) }
$daily = New-ScheduledTaskTrigger -Daily -At $at
$logon = New-ScheduledTaskTrigger -AtLogOn -User $user
$logon.Delay = 'PT3M'
$action = New-ScheduledTaskAction -WorkingDirectory $repo `
    -Execute "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe" `
    -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$runner`" -Client all -CatchUp"
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
# Resumption is handled by the runner, without automatic restarts on a search block.
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 12)
$params = @{
    TaskName = $name
    TaskPath = '\'
    Action = $action
    Trigger = @($daily, $logon)
    Settings = $settings
    Principal = $principal
}
if ($PSCmdlet.ShouldProcess("$name / $user / $at KST / $runner", 'Install daily rank tracker')) {
    $current = Get-ScheduledTask -TaskPath '\' -TaskName $name -ErrorAction SilentlyContinue
    if ($current -and $current.State -eq 'Running') { throw 'Tracker is currently running.' }
    # Replace the definition atomically. Set-ScheduledTask retains the old restart
    # interval even when the new restart count is zero, producing invalid XML.
    Register-ScheduledTask @params -Force -Description 'Daily 09:15 KST. Catch up on logon. Sequential per-client workers.' | Out-Null
    Get-ScheduledTaskInfo -TaskPath '\' -TaskName $name
}
