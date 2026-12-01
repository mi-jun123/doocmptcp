# Advanced candidate edition alias. Calling this deploys and starts a real trial.
param([string]$RunId,
      [ValidateSet('software','natural')][string]$Mode,
      [ValidateRange(8,1200)][int]$ObserveSeconds,
      [ValidateRange(23,1200)][int]$SoftwareSeconds,
      [string]$PolicyConfig,
      [ValidateSet('5g','radio')][string]$Preferred,
      [ValidateSet('5g','radio')][string]$InitialPath,
      [ValidateSet('206','213')][string]$SenderDevice)
& (Join-Path $PSScriptRoot 'tc04_flight_v2/run_trial.ps1') @PSBoundParameters
exit $LASTEXITCODE
