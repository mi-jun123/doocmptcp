param([Parameter(Mandatory=$true)][string]$RunId,
      [string]$ConfigPath,
      [ValidateSet('A','B','C')][string]$Mode)
$ErrorActionPreference='Stop'
$tc03Control=Join-Path $PSScriptRoot 'run_local.ps1'
$tc03Root=Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
if(-not $ConfigPath){
 $tc03Profile=if($Mode){'profiles/04_split.json'}else{'profiles/01_auto_buffer.json'}
 $ConfigPath=Join-Path $PSScriptRoot $tc03Profile
}
$tc03RunPath=Join-Path $tc03Root "experiments/new_runs/rk3588/$RunId"
$tc03Paths=$false
$tc03Started=$false
function Invoke-Tc03([string]$Action) {
 Write-Host ("[{0}] Windows PC: run_local.ps1 -Action {1} -RunId {2}" -f (Get-Date -Format o),$Action,$RunId)
 $tc03Args=@('-NoProfile','-File',$tc03Control,'-Action',$Action,'-RunId',$RunId)
 if($Action -eq 'deploy'){$tc03Args+=@('-ConfigPath',$ConfigPath)}
 if($Action -eq 'start' -and $Mode){$tc03Args+=@('-Mode',$Mode)}
 $tc03StageTimer=[Diagnostics.Stopwatch]::StartNew()
 & powershell @tc03Args
 $tc03StageCode=$LASTEXITCODE
 Write-Host ("[{0}] {1} finished in {2:F3} s (exit {3})" -f (Get-Date -Format o),$Action,$tc03StageTimer.Elapsed.TotalSeconds,$tc03StageCode)
 if($tc03StageCode -ne 0){throw "TC03 $Action failed: exit $tc03StageCode"}
}
function Wait-Tc03Sender([int]$Seconds,[string]$NextMode) {
 $script:tc03SenderFinished=$false
 $tc03Deadline=(Get-Date).AddSeconds($Seconds)
 do {
  Start-Sleep -Seconds 15
  try {Invoke-Tc03 'status'}
  catch {Write-Warning "TC03 status incomplete. Checking the recorded sender state. $_"}
  $tc03StatusFile=Get-ChildItem (Join-Path $tc03RunPath 'status_*/status.json') -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
  if($tc03StatusFile){
   $tc03Status=Get-Content -LiteralPath $tc03StatusFile.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
   if($tc03Status.client.alive -eq $false){$script:tc03SenderFinished=$true;break}
   $tc03StageFile=Join-Path $tc03StatusFile.DirectoryName 'stages.json'
   if($NextMode -and $tc03Status.client.alive -eq $true -and (Test-Path -LiteralPath $tc03StageFile)){
    $tc03Stages=Get-Content -LiteralPath $tc03StageFile -Raw -Encoding UTF8 | ConvertFrom-Json
    if($tc03Stages.$NextMode.state -in @('READY','QUEUED','ACCEPTED')){break}
   }
  }
  if((Get-Date) -ge $tc03Deadline){throw 'Timed out waiting for the sender to finish.'}
 } while($true)
}
if($Mode){
 if($RunId -notmatch '^[A-Za-z0-9_-]{1,60}$'){throw 'Invalid run id'}
 if($Mode -eq 'A' -and -not (Test-Path -LiteralPath (Join-Path $tc03RunPath 'prepared.json'))){
  $tc03Selected=Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8 | ConvertFrom-Json
  if($tc03Selected.profile -ne 'split'){throw '-Mode A needs a split profile'}
  Invoke-Tc03 'deploy'
 }
 Invoke-Tc03 'start'
 $tc03NextMode=switch($Mode){'A'{'B'} 'B'{'C'}}
 # Wait for the next stage or a confirmed exit without interrupting the sender.
 Wait-Tc03Sender 150 $tc03NextMode
 if(-not $tc03SenderFinished){return}
 try{Invoke-Tc03 'stop'}
 finally{try{Invoke-Tc03 'path-release'}finally{Invoke-Tc03 'collect'}}
}else{
 try {
  Invoke-Tc03 'deploy'
  Invoke-Tc03 'cc-check'
  Invoke-Tc03 'path-prepare';$tc03Paths=$true
  Invoke-Tc03 'preflight'
  Invoke-Tc03 'start';$tc03Started=$true
  Wait-Tc03Sender 390
 } finally {
  try {if($tc03Started){Invoke-Tc03 'stop'}}
  finally {
   try {if($tc03Paths){Invoke-Tc03 'path-release'}}
   finally {if($tc03Started){Invoke-Tc03 'collect'}}
  }
 }
}
$tc03PairFile=Get-ChildItem (Join-Path $tc03Root "experiments/new_runs/rk3588/$RunId/collect_*/sender206/pair_result.json") -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
if($tc03PairFile){
 $tc03Pair=Get-Content -LiteralPath $tc03PairFile.FullName -Raw -Encoding UTF8 | ConvertFrom-Json
 if($tc03Pair.paused){Write-Host ('PAUSED: '+$tc03Pair.pause_reason.message);exit 2}
}
