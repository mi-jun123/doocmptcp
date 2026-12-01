param(
    [Parameter(Mandatory=$true)][string]$RunId,
    [ValidateSet('aux_break_main_5g_p20_r1','aux_break_main_radio_p20_r1')][string]$Case = 'aux_break_main_5g_p20_r1'
)
$ErrorActionPreference = 'Stop'
$traceRoot = Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
$traceCipher = (Select-String -LiteralPath (Join-Path $traceRoot '.local/rk3588_credentials.md') -Pattern '^DPAPI: ').Line
if (-not $traceCipher) { throw 'Credential missing; use run_short.py with interactive input.' }
$tracePreviousPassword = $env:RK3588_SSH_PASSWORD
try {
    $traceSecure = ConvertTo-SecureString $traceCipher.Substring(7)
    $env:RK3588_SSH_PASSWORD = [System.Net.NetworkCredential]::new('firefly',$traceSecure).Password
    & python -B (Join-Path $PSScriptRoot 'run_short.py') --run-id $RunId --case $Case
    $traceExit = $LASTEXITCODE
} finally {
    if ($null -eq $tracePreviousPassword) { Remove-Item Env:RK3588_SSH_PASSWORD -ErrorAction SilentlyContinue }
    else { $env:RK3588_SSH_PASSWORD = $tracePreviousPassword }
    Remove-Variable traceCipher,traceSecure,tracePreviousPassword -ErrorAction SilentlyContinue
}
exit $traceExit
