<#
.SYNOPSIS
  Daily automatic sync and a desktop shortcut for the Garmin dashboard.

.DESCRIPTION
  Creates (or updates):
    * A scheduled task, "Garmin dashboard daily sync", that runs
      `python -m gdash sync --analyze --log` once a day without a window.
      If the PC was off or asleep at that time it runs at the next chance,
      and it only runs when a network is available. Progress goes to
      autosync.log in the data folder (%LOCALAPPDATA%\GarminDash).
    * A desktop shortcut, "Garmin Dashboard", that opens the dashboard,
      starting the server in a minimised window if it is not already running.
      Close that window to stop the server.

  Runs as you, only while you are signed in; no administrator rights or
  stored password needed. Safe to run again (it replaces both).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\setup-windows.ps1
  powershell -ExecutionPolicy Bypass -File scripts\setup-windows.ps1 -SyncTime 07:30
  powershell -ExecutionPolicy Bypass -File scripts\setup-windows.ps1 -Uninstall
#>
param(
  [string]$SyncTime = "09:00",
  [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
$TaskName = "Garmin dashboard daily sync"
$ServerTask = "Garmin dashboard server"
$Project = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Project ".venv\Scripts\python.exe"
$PythonW = Join-Path $Project ".venv\Scripts\pythonw.exe"
$Shortcut = Join-Path ([Environment]::GetFolderPath("Desktop")) "Garmin Dashboard.lnk"

if ($Uninstall) {
  foreach ($t in $TaskName, $ServerTask) {
    if (Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue) {
      Unregister-ScheduledTask -TaskName $t -Confirm:$false
      Write-Host "Removed scheduled task '$t'."
    }
  }
  if (Test-Path $Shortcut) { Remove-Item $Shortcut; Write-Host "Removed $Shortcut." }
  return
}

foreach ($exe in $Python, $PythonW) {
  if (-not (Test-Path $exe)) { throw "Not found: $exe. Create the virtual environment first (see README)." }
}
$at = [datetime]::ParseExact($SyncTime, "HH:mm", $null)

# ---- scheduled task ----
$action = New-ScheduledTaskAction -Execute $PythonW -Argument "-m gdash sync --analyze --log" -WorkingDirectory $Project
$trigger = New-ScheduledTaskTrigger -Daily -At $at
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -RunOnlyIfNetworkAvailable `
  -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 2) `
  -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal `
  -Description "Pulls new Garmin data and refreshes the dashboard analysis. Log: %LOCALAPPDATA%\GarminDash\autosync.log" -Force | Out-Null
Write-Host "Scheduled task '$TaskName' set for $SyncTime daily (runs at next chance if the PC was off)."

# ---- dashboard server at sign-in (also runs the phone-sync service) ----
$action = New-ScheduledTaskAction -Execute $PythonW -Argument "-m gdash serve --no-browser" -WorkingDirectory $Project
$trigger = New-ScheduledTaskTrigger -AtLogOn -User ([Security.Principal.WindowsIdentity]::GetCurrent().Name)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) `
  -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName $ServerTask -Action $action -Trigger $trigger -Settings $settings -Principal $principal `
  -Description "Runs the Garmin dashboard (http://127.0.0.1:8765) and the Lift Log phone-sync service in the background." -Force | Out-Null
Write-Host "Scheduled task '$ServerTask' starts the dashboard in the background when you sign in."

# ---- desktop shortcut ----
$shell = New-Object -ComObject WScript.Shell
$lnk = $shell.CreateShortcut($Shortcut)
$lnk.TargetPath = $Python
$lnk.Arguments = "-m gdash open"
$lnk.WorkingDirectory = $Project
$lnk.WindowStyle = 7   # minimised
$lnk.Description = "Open the Garmin dashboard (starts it first if the background task is not running)"
$lnk.IconLocation = "$env:SystemRoot\System32\imageres.dll,144"
$lnk.Save()
Write-Host "Desktop shortcut created: $Shortcut"
