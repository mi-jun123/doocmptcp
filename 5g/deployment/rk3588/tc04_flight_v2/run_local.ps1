param([ValidateSet('verify','prepare','arm','start','status','cancel','collect')][string]$Action='status',
      [Parameter(Mandatory=$true)][string]$RunId,[ValidateSet('radio','5g')][string]$Preferred='radio',
      [ValidateRange(30,3600)][int]$WaitSeconds=600,
      [ValidateSet('natural','software')][string]$Mode='natural',
      [string]$PolicyConfig,
      [ValidateRange(8,1200)][int]$ObserveSeconds=60,
      [ValidateSet('5g','radio')][string]$InitialPath='5g',
      [ValidateRange(23,1200)][int]$SoftwareSeconds=26,
      [ValidateSet('206','213')][string]$SenderDevice)
$ErrorActionPreference='Stop'
if (-not $PolicyConfig) { $PolicyConfig=Join-Path $PSScriptRoot 'profiles/rolling_20ms.json' }
$airRoot=Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
$airPrevious=$env:RK3588_SSH_PASSWORD
$airPreviousConsoleEncoding=[Console]::OutputEncoding
$airPreviousPipeEncoding=$OutputEncoding
try {
    $airUtf8=[System.Text.UTF8Encoding]::new($false)
    [Console]::OutputEncoding=$airUtf8
    $OutputEncoding=$airUtf8
    if (-not $env:RK3588_SSH_PASSWORD) {
        $credentialPath=& (Join-Path $airRoot 'deployment/rk3588/board_credential_path.ps1') $airRoot
        $airCipher=(Select-String -LiteralPath $credentialPath -Pattern '^DPAPI: ').Line
        if (-not $airCipher) {throw 'Set credentials via environment or existing local credential mechanism.'}
        $airSecure=ConvertTo-SecureString $airCipher.Substring(7)
        $env:RK3588_SSH_PASSWORD=[System.Net.NetworkCredential]::new('firefly',$airSecure).Password
    }
    $airPython = if($env:RK3588_PYTHON){$env:RK3588_PYTHON}else{'python'}
    $senderArgs=@()
    if ($SenderDevice) { $senderArgs=@('--sender-device',$SenderDevice) }
    & $airPython -X utf8 -B (Join-Path $PSScriptRoot 'air.py') $Action --run-id $RunId --preferred $Preferred --wait-seconds $WaitSeconds --mode ($Mode.ToLowerInvariant()) --observe-seconds $ObserveSeconds --initial-path ($InitialPath.ToLowerInvariant()) --policy-config $PolicyConfig --software-seconds $SoftwareSeconds @senderArgs
    $airExit=$LASTEXITCODE
} finally {
    [Console]::OutputEncoding=$airPreviousConsoleEncoding
    $OutputEncoding=$airPreviousPipeEncoding
    if ($null -eq $airPrevious) {Remove-Item Env:RK3588_SSH_PASSWORD -ErrorAction SilentlyContinue}
    else {$env:RK3588_SSH_PASSWORD=$airPrevious}
    Remove-Variable airCipher,airSecure,airPrevious -ErrorAction SilentlyContinue
}
exit $airExit
