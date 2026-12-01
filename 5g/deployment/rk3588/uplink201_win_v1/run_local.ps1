param(
    [ValidateSet('Inspect','Run','Restore')][string]$Action = 'Inspect',
    [Parameter(Mandatory=$true)][ValidatePattern('^[A-Za-z0-9_-]{1,60}$')][string]$RunId,
    [string]$ConfigPath,
    [switch]$UseExistingWindowsForwarding
)
$ErrorActionPreference = 'Stop'
$workspace = Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
$priorPassword = $env:RK3588_SSH_PASSWORD
try {
    if (-not $env:RK3588_SSH_PASSWORD) {
        $cipher = (Select-String -LiteralPath (Join-Path $workspace '.local/rk3588_credentials.md') -Pattern '^DPAPI: ').Line
        if (-not $cipher) { throw 'Board credential unavailable' }
        $secure = ConvertTo-SecureString $cipher.Substring(7)
        $env:RK3588_SSH_PASSWORD = [Net.NetworkCredential]::new('firefly', $secure).Password
    }
    $arguments = @('-X','utf8','-B',(Join-Path $PSScriptRoot 'control.py'),$Action.ToLowerInvariant(),$RunId)
    if ($ConfigPath) { $arguments += @('--config', $ConfigPath) }
    if ($UseExistingWindowsForwarding) { $arguments += '--use-existing-windows-forwarding' }
    & python @arguments
    $resultCode = $LASTEXITCODE
} finally {
    if ($null -eq $priorPassword) { Remove-Item Env:RK3588_SSH_PASSWORD -ErrorAction SilentlyContinue }
    else { $env:RK3588_SSH_PASSWORD = $priorPassword }
    Remove-Variable cipher,secure,priorPassword -ErrorAction SilentlyContinue
}
exit $resultCode
