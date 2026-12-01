param([string]$RunId=('tc04_roll_'+(Get-Date -Format 'yyyyMMdd_HHmmss')),
      [ValidateSet('software','natural')][string]$Mode='software',
      [ValidateRange(8,1200)][int]$ObserveSeconds=60,
      [string]$PolicyConfig,
      [ValidateSet('5g','radio')][string]$Preferred='5g',
      [ValidateSet('5g','radio')][string]$InitialPath='5g',
      [ValidateRange(23,1200)][int]$SoftwareSeconds=26,
      [ValidateSet('206','213')][string]$SenderDevice)
$ErrorActionPreference='Stop'
if (-not $PolicyConfig) { $PolicyConfig=Join-Path $PSScriptRoot 'profiles/rolling_20ms.json' }
$labRoot=Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
$priorCredential=$env:RK3588_SSH_PASSWORD
try {
    if (-not $env:RK3588_SSH_PASSWORD) {
        $credentialPath=& (Join-Path $labRoot 'deployment/rk3588/board_credential_path.ps1') $labRoot
        $cipher=(Select-String -LiteralPath $credentialPath -Pattern '^DPAPI: ').Line
        if (-not $cipher) {throw 'Set credentials using the existing environment or local credential mechanism.'}
        $secure=ConvertTo-SecureString $cipher.Substring(7)
        $env:RK3588_SSH_PASSWORD=[System.Net.NetworkCredential]::new('firefly',$secure).Password
    }
    $senderArgs=@()
    if ($SenderDevice) { $senderArgs=@('--sender-device',$SenderDevice) }
    & python -X utf8 -B (Join-Path $PSScriptRoot 'run_trial.py') --run-id $RunId --mode ($Mode.ToLowerInvariant()) --observe-seconds $ObserveSeconds --policy-config $PolicyConfig --preferred $Preferred --initial-path $InitialPath --software-seconds $SoftwareSeconds @senderArgs
    $trialExit=$LASTEXITCODE
} finally {
    if ($null -eq $priorCredential) {Remove-Item Env:RK3588_SSH_PASSWORD -ErrorAction SilentlyContinue}
    else {$env:RK3588_SSH_PASSWORD=$priorCredential}
    Remove-Variable cipher,secure,priorCredential -ErrorAction SilentlyContinue
}
exit $trialExit
