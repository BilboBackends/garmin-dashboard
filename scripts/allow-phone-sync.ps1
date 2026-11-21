<#
.SYNOPSIS
  Let the Lift Log phone app reach this PC on the home network. Needs an admin PowerShell.

.DESCRIPTION
  * Marks the network this PC is connected to as Private (Windows treats Public networks like
    cafe Wi-Fi and blocks all incoming connections). Only run this on your own home network.
  * Adds two inbound firewall rules, for Private networks only:
      - TCP 8766: the dashboard's phone-sync service (needs the phone's key for anything useful)
      - UDP 5353: mDNS, so the app can find the PC by itself
  and one for Tailscale addresses only (100.64.0.0/10), on any network type:
      - TCP 8765: the full dashboard, for your own devices signed in to your Tailscale account
  Safe to run again. -Undo removes the rules (the network stays Private).

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File scripts\allow-phone-sync.ps1
  powershell -ExecutionPolicy Bypass -File scripts\allow-phone-sync.ps1 -Undo
#>
param([switch]$Undo, [string]$Log)

$ErrorActionPreference = "Stop"
function Say($text) { Write-Host $text; if ($Log) { Add-Content -Path $Log -Value $text } }
$rules = @(
  @{ Name = "Garmin dashboard phone sync (TCP 8766)"; Protocol = "TCP"; Port = 8766 },
  @{ Name = "Garmin dashboard phone discovery (mDNS UDP 5353)"; Protocol = "UDP"; Port = 5353 }
)
try {
  $tsRule = "Garmin dashboard over Tailscale (TCP 8765)"
  Get-NetFirewallRule -DisplayName $tsRule -ErrorAction SilentlyContinue | Remove-NetFirewallRule
  foreach ($r in $rules) { Get-NetFirewallRule -DisplayName $r.Name -ErrorAction SilentlyContinue | Remove-NetFirewallRule }
  if ($Undo) { Say "Removed the phone-sync firewall rules."; return }

  $profiles = Get-NetConnectionProfile | Where-Object { $_.IPv4Connectivity -in "Internet", "LocalNetwork" }
  foreach ($p in $profiles) {
    if ($p.NetworkCategory -ne "Private") {
      Set-NetConnectionProfile -InterfaceIndex $p.InterfaceIndex -NetworkCategory Private
      Say "Network '$($p.Name)' on $($p.InterfaceAlias) is now Private."
    } else {
      Say "Network '$($p.Name)' on $($p.InterfaceAlias) was already Private."
    }
  }
  foreach ($r in $rules) {
    New-NetFirewallRule -DisplayName $r.Name -Direction Inbound -Action Allow -Protocol $r.Protocol -LocalPort $r.Port `
      -Profile Private -Description "Lets the Lift Log phone app sync with the Garmin dashboard on this PC." | Out-Null
    Say "Allowed inbound $($r.Protocol) $($r.Port) on Private networks."
  }
  New-NetFirewallRule -DisplayName $tsRule -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8765 `
    -RemoteAddress 100.64.0.0/10 -Profile Any -Description "Lets your own Tailscale devices open the Garmin dashboard on this PC." | Out-Null
  Say "Allowed inbound TCP 8765 from Tailscale addresses only."
  Say "OK"
} catch {
  Say "FAILED: $($_.Exception.Message)"
  exit 1
}
