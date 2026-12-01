param([Parameter(Mandatory=$true)][string]$DeploymentId)
$ErrorActionPreference = 'Stop'
$traceRoot = Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
$traceCipher = (Select-String -LiteralPath (Join-Path $traceRoot '.local/rk3588_credentials.md') -Pattern '^DPAPI: ').Line
if (-not $traceCipher) { throw 'Credential missing. Use deploy_only.py and interactive input.' }
$tracePreviousPassword = $env:RK3588_SSH_PASSWORD
try {
    $traceSecure = ConvertTo-SecureString $traceCipher.Substring(7)
    $env:RK3588_SSH_PASSWORD = [System.Net.NetworkCredential]::new('firefly',$traceSecure).Password
    & python -B (Join-Path $PSScriptRoot 'deploy_only.py') --deployment-id $DeploymentId
    $traceExit = $LASTEXITCODE
} finally {
    if ($null -eq $tracePreviousPassword) { Remove-Item Env:RK3588_SSH_PASSWORD -ErrorAction SilentlyContinue }
    else { $env:RK3588_SSH_PASSWORD = $tracePreviousPassword }
    Remove-Variable traceCipher,traceSecure,tracePreviousPassword -ErrorAction SilentlyContinue
}
exit $traceExit
