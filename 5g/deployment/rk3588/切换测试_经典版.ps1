# Classic edition alias. Preserve the existing staged controller and its defaults.
param([ValidateSet('verify','prepare','arm','start','status','cancel','collect')][string]$Action,
      [Parameter(Mandatory=$true)][string]$RunId,
      [ValidateSet('radio','5g')][string]$Preferred,
      [ValidateRange(30,3600)][int]$WaitSeconds,
      [ValidateSet('software','natural')][string]$Mode,
      [ValidateRange(8,1200)][int]$ObserveSeconds,
      [ValidateRange(23,1200)][int]$SoftwareSeconds,
      [ValidateSet('5g','radio')][string]$InitialPath,
      [ValidateSet('206','213')][string]$SenderDevice)
& (Join-Path $PSScriptRoot 'tc04_air_v1/run_local.ps1') @PSBoundParameters
exit $LASTEXITCODE
