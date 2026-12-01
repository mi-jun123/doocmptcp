param([string]$RunId=('tc04_'+(Get-Date -Format 'yyyyMMdd_HHmmss')),[switch]$Local,[switch]$Diagnose,[switch]$VerifyFinal,
      [ValidateSet('management','radio')][string]$ClockControl='radio',[ValidateSet(180,300,450)][int]$TimeoutMs=450)
$ErrorActionPreference='Stop'
$tcRoot=Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
$tcPrevious=$env:RK3588_SSH_PASSWORD
try {
    if ((-not $Local) -and (-not $env:RK3588_SSH_PASSWORD)) {
        $tcCipher=(Select-String -LiteralPath (Join-Path $tcRoot '.local/rk3588_credentials.md') -Pattern '^DPAPI: ').Line
        if (-not $tcCipher) {throw 'Use environment-provided board credentials.'}
        $tcSecure=ConvertTo-SecureString $tcCipher.Substring(7)
        $env:RK3588_SSH_PASSWORD=[System.Net.NetworkCredential]::new('firefly',$tcSecure).Password
    }
    $tcArgs=@('-B',(Join-Path $PSScriptRoot 'run_suite.py'),'--run-id',$RunId,'--clock-control',$ClockControl,'--timeout-ms',"$TimeoutMs")
    if ($Diagnose) {$tcArgs=@('-B',(Join-Path $PSScriptRoot 'diagnose.py'))}
    if ($VerifyFinal) {$tcArgs=@('-B',(Join-Path $PSScriptRoot 'verify_final.py'))}
    if ($Local) {$tcArgs+='--local'}
    & python @tcArgs
    $tcExit=$LASTEXITCODE
} finally {
    if ($null -eq $tcPrevious) {Remove-Item Env:RK3588_SSH_PASSWORD -ErrorAction SilentlyContinue}
    else {$env:RK3588_SSH_PASSWORD=$tcPrevious}
    Remove-Variable tcCipher,tcSecure,tcPrevious -ErrorAction SilentlyContinue
}
exit $tcExit
