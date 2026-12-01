param(
    [Parameter(Mandatory=$true)][string]$Source,
    [Parameter(Mandatory=$true)][string]$Output,
    [int]$TimeoutSeconds = 90,
    [switch]$Sudo
)
$ErrorActionPreference = 'Stop'
$repairRoot = Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
$repairOld = $env:RK3588_SSH_PASSWORD
try {
    if (-not $env:RK3588_SSH_PASSWORD) {
        $repairCipher = (Select-String -LiteralPath (Join-Path $repairRoot '.local/rk3588_credentials.md') -Pattern '^DPAPI: ').Line
        $repairSecure = ConvertTo-SecureString $repairCipher.Substring(7)
        $env:RK3588_SSH_PASSWORD = [System.Net.NetworkCredential]::new('firefly',$repairSecure).Password
    }
    $repairArgs = @('-B', (Join-Path $repairRoot 'deployment/rk3588/cellular_diagnostics/ssh_readonly.py'), '--source', $Source, '--output', $Output, '--timeout', "$TimeoutSeconds", '--fingerprint', 'SHA256:YGej878YoTOys8JiIjWoY1BlI4UeWVoPvzXsbjuObUc')
    if ($Sudo) { $repairArgs += '--sudo' }
    & python @repairArgs
    $repairExit = $LASTEXITCODE
} finally {
    $env:RK3588_SSH_PASSWORD = $repairOld
    Remove-Variable repairCipher,repairSecure,repairOld -ErrorAction SilentlyContinue
}
exit $repairExit
