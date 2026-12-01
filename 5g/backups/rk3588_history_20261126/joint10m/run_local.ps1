param([string]$RunId = ('joint10m_' + (Get-Date -Format 'yyyyMMdd_HHmmss')),[switch]$StatusOnly,[switch]$HttpsSupplement)
$ErrorActionPreference='Stop'
$jointRoot=Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
$jointPrevious=$env:RK3588_SSH_PASSWORD
try {
    if (-not $env:RK3588_SSH_PASSWORD) {
        $jointCipher=(Select-String -LiteralPath (Join-Path $jointRoot '.local/rk3588_credentials.md') -Pattern '^DPAPI: ').Line
        $jointSecure=ConvertTo-SecureString $jointCipher.Substring(7)
        $env:RK3588_SSH_PASSWORD=[System.Net.NetworkCredential]::new('firefly',$jointSecure).Password
    }
    $jointEntry=if ($HttpsSupplement) {'https_supplement.py'} elseif ($StatusOnly) {'live_status.py'} else {'run_joint.py'}
    & python -B (Join-Path $PSScriptRoot $jointEntry) --run-id $RunId
    $jointExit=$LASTEXITCODE
} finally {
    if ($null -eq $jointPrevious) {Remove-Item Env:RK3588_SSH_PASSWORD -ErrorAction SilentlyContinue}
    else {$env:RK3588_SSH_PASSWORD=$jointPrevious}
    Remove-Variable jointCipher,jointSecure,jointPrevious -ErrorAction SilentlyContinue
}
exit $jointExit
