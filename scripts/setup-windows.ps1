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

  -AtBoot (needs an admin PowerShell): the server starts when the PC boots
  and both tasks run whether or not you are signed in, so the dashboard,
  phone sync and daily Garmin sync keep working after a restart while you are
  away (e.g. a Windows update). They still run as your account; Windows does
  not store your password for this.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\setup-windows.ps1
  powershell -ExecutionPolicy Bypass -File scripts\setup-windows.ps1 -SyncTime 07:30
  powershell -ExecutionPolicy Bypass -File scripts\setup-windows.ps1 -Uninstall
  powershell -ExecutionPolicy Bypass -File scripts\setup-windows.ps1 -AtBoot     # admin
#>
param(
  [string]$SyncTime = "09:00",
  [switch]$Uninstall,
  [switch]$AtBoot,
  [string]$Log
)
if ($Log) { Start-Transcript -Path $Log -Force | Out-Null }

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
$me = [Security.Principal.WindowsIdentity]::GetCurrent().Name
if ($AtBoot) {
  $admin = (New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
  if (-not $admin) { throw "-AtBoot needs an administrator PowerShell." }
  # S4U: runs as you without you being signed in, and without storing your password
  $principal = New-ScheduledTaskPrincipal -UserId $me -LogonType S4U -RunLevel Limited
} else {
  $principal = New-ScheduledTaskPrincipal -UserId $me -LogonType Interactive -RunLevel Limited
}
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Principal $principal `
  -Description "Pulls new Garmin data and refreshes the dashboard analysis. Log: %LOCALAPPDATA%\GarminDash\autosync.log" -Force | Out-Null
Write-Host "Scheduled task '$TaskName' set for $SyncTime daily (runs at next chance if the PC was off)."

# ---- dashboard server at sign-in (also runs the phone-sync service) ----
$action = New-ScheduledTaskAction -Execute $PythonW -Argument "-m gdash serve --no-browser" -WorkingDirectory $Project
if ($AtBoot) {
  $trigger = New-ScheduledTaskTrigger -AtStartup
  $trigger.Delay = "PT1M"     # give the network and Tailscale a minute to come up
} else {
  $trigger = New-ScheduledTaskTrigger -AtLogOn -User $me
}
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero) `
  -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName $ServerTask -Action $action -Trigger $trigger -Settings $settings -Principal $principal `
  -Description "Runs the Garmin dashboard (http://127.0.0.1:8765) and the Lift Log phone-sync service in the background." -Force | Out-Null
Write-Host ("Scheduled task '$ServerTask' starts the dashboard in the background " + $(if ($AtBoot) { "when the PC boots." } else { "when you sign in." }))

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
if ($Log) { Stop-Transcript | Out-Null }
