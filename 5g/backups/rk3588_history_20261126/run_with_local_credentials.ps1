param(
    [Parameter(Mandatory=$true)][string]$RunId,
    [switch]$Handover200ms,
    [switch]$CollectOnly
)
$ErrorActionPreference = 'Stop'
$rk3588Root = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
$rk3588CredentialFile = Join-Path $rk3588Root '.local/rk3588_credentials.md'
$rk3588CipherLine = (Select-String -LiteralPath $rk3588CredentialFile -Pattern '^DPAPI: ').Line
if (-not $rk3588CipherLine) { throw 'Local DPAPI credential is missing. Use run_experiment.py for interactive entry.' }
$rk3588PreviousPassword = $env:RK3588_SSH_PASSWORD
try {
    $rk3588Secure = ConvertTo-SecureString $rk3588CipherLine.Substring(7)
    $env:RK3588_SSH_PASSWORD = [System.Net.NetworkCredential]::new('firefly', $rk3588Secure).Password
    $rk3588Arguments = @('-B', (Join-Path $PSScriptRoot 'run_experiment.py'), '--run-id', $RunId)
    if ($Handover200ms) { $rk3588Arguments += '--handover-200ms' }
    if ($CollectOnly) { $rk3588Arguments += '--collect-only' }
    & python @rk3588Arguments
    $rk3588ExitCode = $LASTEXITCODE
} finally {
    if ($null -eq $rk3588PreviousPassword) { Remove-Item Env:RK3588_SSH_PASSWORD -ErrorAction SilentlyContinue }
    else { $env:RK3588_SSH_PASSWORD = $rk3588PreviousPassword }
    Remove-Variable rk3588Secure,rk3588CipherLine,rk3588PreviousPassword -ErrorAction SilentlyContinue
}
exit $rk3588ExitCode
