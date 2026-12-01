param(
    [string]$RunId = ('tx206_rx201_' + (Get-Date -Format 'yyyyMMdd_HHmmss')),
    [ValidateSet('Preflight','Diagnose','CompareExit','CellularDataReadOnly','DialerLogsReadOnly','ModemReadOnly','Run','RadioSmoke','VerifyOnly')][string]$Mode = 'Run',
    [ValidateRange(0.1,6)][double]$FaultAtSeconds = 0.2
)
$ErrorActionPreference = 'Stop'
if ($RunId -notmatch '^[A-Za-z0-9_-]{1,60}$') { throw 'Invalid run ID' }
$pairRoot = Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
$pairPrevious = $env:RK3588_SSH_PASSWORD
try {
    if (-not $env:RK3588_SSH_PASSWORD) {
        $pairCipher = (Select-String -LiteralPath (Join-Path $pairRoot '.local/rk3588_credentials.md') -Pattern '^DPAPI: ').Line
        if (-not $pairCipher) { throw 'Credential unavailable; use Python interactive input.' }
        $pairSecure = ConvertTo-SecureString $pairCipher.Substring(7)
        $env:RK3588_SSH_PASSWORD = [System.Net.NetworkCredential]::new('firefly',$pairSecure).Password
    }
    if ($Mode -eq 'Preflight') {
        & python -B (Join-Path $PSScriptRoot 'preflight.py') --run-id $RunId
    } elseif ($Mode -eq 'Diagnose') {
        & python -B (Join-Path $PSScriptRoot 'diagnose.py') --run-id $RunId
    } elseif ($Mode -eq 'RadioSmoke') {
        & python -B (Join-Path $PSScriptRoot 'run_radio_smoke.py') --run-id $RunId
    } elseif ($Mode -eq 'ModemReadOnly') {
        & python -B (Join-Path $PSScriptRoot 'modem_readonly.py') --run-id $RunId
    } elseif ($Mode -eq 'CompareExit') {
        & python -B (Join-Path $PSScriptRoot 'compare_201_exit.py') --run-id $RunId
    } elseif ($Mode -eq 'CellularDataReadOnly') {
        & python -B (Join-Path $PSScriptRoot 'cellular_data_check.py') --run-id $RunId
    } elseif ($Mode -eq 'DialerLogsReadOnly') {
        & python -B (Join-Path $PSScriptRoot 'inspect_cellular_logs.py') --run-id $RunId
    } else {
        $pairArgs = @('-B', (Join-Path $PSScriptRoot 'run_handover.py'), '--run-id', $RunId, '--fault-at-s', $FaultAtSeconds.ToString([System.Globalization.CultureInfo]::InvariantCulture))
        if ($Mode -eq 'VerifyOnly') { $pairArgs += '--verify-only' }
        & python @pairArgs
    }
    $pairExit = $LASTEXITCODE
} finally {
    if ($null -eq $pairPrevious) { Remove-Item Env:RK3588_SSH_PASSWORD -ErrorAction SilentlyContinue }
    else { $env:RK3588_SSH_PASSWORD = $pairPrevious }
    Remove-Variable pairCipher,pairSecure,pairPrevious -ErrorAction SilentlyContinue
}
exit $pairExit
