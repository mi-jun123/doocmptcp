param([Parameter(Mandatory=$true)][string]$RunId,
      [Parameter(Mandatory=$true)][string]$ConfigPath)
$ErrorActionPreference='Stop'
$tc03Control=Join-Path $PSScriptRoot 'run_local.ps1'
$tc03Root=Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
$tc03Paths=$false
$tc03Started=$false
function Invoke-Tc03([string]$Action) {
 Write-Host ("[{0}] Windows PC: run_local.ps1 -Action {1} -RunId {2}" -f (Get-Date -Format o),$Action,$RunId)
 $tc03Args=@('-NoProfile','-File',$tc03Control,'-Action',$Action,'-RunId',$RunId)
 if($Action -eq 'deploy'){$tc03Args+=@('-ConfigPath',$ConfigPath)}
 & powershell @tc03Args
 if($LASTEXITCODE -ne 0){throw "TC03 $Action failed: exit $LASTEXITCODE"}
}
try {
 Invoke-Tc03 'deploy'
 Invoke-Tc03 'cc-check'
 Invoke-Tc03 'path-prepare';$tc03Paths=$true
 Invoke-Tc03 'preflight'
 Invoke-Tc03 'start';$tc03Started=$true
 $tc03Deadline=(Get-Date).AddSeconds(390)
 do {
  Start-Sleep -Seconds 15
  Invoke-Tc03 'status'
  $tc03StatusFile=Get-ChildItem (Join-Path $tc03Root "experiments/new_runs/rk3588/$RunId/status_*/status.json") | Sort-Object LastWriteTime -Descending | Select-Object -First 1
  $tc03Status=Get-Content -LiteralPath $tc03StatusFile.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
  if($null -eq $tc03Status.client.alive){throw 'Sender state unavailable; recovering reachable nodes. Inspect recovery.json for pending leases.'}
  if(-not $tc03Status.client.alive){break}
  if((Get-Date) -ge $tc03Deadline){throw 'Sender exceeded bounded wait; cleaning up.'}
 } while($true)
} finally {
 try {if($tc03Started){Invoke-Tc03 'stop'}}
 finally {
  try {if($tc03Paths){Invoke-Tc03 'path-release'}}
  finally {if($tc03Started){Invoke-Tc03 'collect'}}
 }
}
$tc03PairFile=Get-ChildItem (Join-Path $tc03Root "experiments/new_runs/rk3588/$RunId/collect_*/sender206/pair_result.json") -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
if($tc03PairFile){
 $tc03Pair=Get-Content -LiteralPath $tc03PairFile.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
 if($tc03Pair.paused){Write-Host ('PAUSED: '+$tc03Pair.pause_reason.message);exit 2}
}
