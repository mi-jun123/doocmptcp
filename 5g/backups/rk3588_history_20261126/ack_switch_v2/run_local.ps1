param(
    [Parameter(Mandatory=$true)][string]$RunId,
    [ValidateSet('inspect','compare','diagnose')][string]$Mode = 'compare',
    [int]$Repeats = 3,
    [int]$TimeoutMs = 120,
    [int]$Bitrate = 1000000
)
$ErrorActionPreference = 'Stop'
$ackRoot = Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
$ackCipher = (Select-String -LiteralPath (Join-Path $ackRoot '.local/rk3588_credentials.md') -Pattern '^DPAPI: ').Line
if (-not $ackCipher) { throw 'Credential missing; use the Python entry with an environment-provided credential.' }
$ackPrevious = $env:RK3588_SSH_PASSWORD
try {
    $ackSecure = ConvertTo-SecureString $ackCipher.Substring(7)
    $env:RK3588_SSH_PASSWORD = [System.Net.NetworkCredential]::new('firefly',$ackSecure).Password
    if ($Mode -eq 'diagnose') {
        & python -B (Join-Path $PSScriptRoot 'diagnose.py') --output (Join-Path $ackRoot "experiments/new_runs/rk3588/$RunId")
    } elseif ($Mode -eq 'inspect') {
        & python -B (Join-Path $PSScriptRoot 'remote.py') --output (Join-Path $ackRoot "experiments/new_runs/rk3588/$RunId")
    } else {
        & python -B (Join-Path $PSScriptRoot 'compare.py') --run-id $RunId --repeats $Repeats --timeout-ms $TimeoutMs --bitrate $Bitrate
    }
    $ackExit = $LASTEXITCODE
} finally {
    if ($null -eq $ackPrevious) { Remove-Item Env:RK3588_SSH_PASSWORD -ErrorAction SilentlyContinue }
    else { $env:RK3588_SSH_PASSWORD = $ackPrevious }
    Remove-Variable ackSecure,ackCipher,ackPrevious -ErrorAction SilentlyContinue
}
exit $ackExit
