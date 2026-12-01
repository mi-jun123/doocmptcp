param(
    [string]$RunId = ('trace_main_' + (Get-Date -Format 'yyyyMMdd_HHmmss')),
    [ValidateRange(0.1,6)][double]$FaultAtSeconds = 0.2,
    [switch]$VerifyOnly
)
$ErrorActionPreference = 'Stop'
if ($RunId -notmatch '^[A-Za-z0-9_-]{1,60}$') { throw 'Invalid run ID' }
$traceRoot = Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
$tracePreviousPassword = $env:RK3588_SSH_PASSWORD
try {
    if (-not $env:RK3588_SSH_PASSWORD) {
        $traceCipher = (Select-String -LiteralPath (Join-Path $traceRoot '.local/rk3588_credentials.md') -Pattern '^DPAPI: ').Line
        if (-not $traceCipher) { throw 'Credential missing; use run_handover.py for interactive password input.' }
        $traceSecure = ConvertTo-SecureString $traceCipher.Substring(7)
        $env:RK3588_SSH_PASSWORD = [System.Net.NetworkCredential]::new('firefly',$traceSecure).Password
    }
    $traceArgs = @('-B', (Join-Path $PSScriptRoot 'run_handover.py'), '--run-id', $RunId, '--fault-at-s', $FaultAtSeconds.ToString([System.Globalization.CultureInfo]::InvariantCulture))
    if ($VerifyOnly) { $traceArgs += '--verify-only' }
    & python @traceArgs
    $traceExit = $LASTEXITCODE
} finally {
    if ($null -eq $tracePreviousPassword) { Remove-Item Env:RK3588_SSH_PASSWORD -ErrorAction SilentlyContinue }
    else { $env:RK3588_SSH_PASSWORD = $tracePreviousPassword }
    Remove-Variable traceCipher,traceSecure,tracePreviousPassword -ErrorAction SilentlyContinue
}
exit $traceExit
