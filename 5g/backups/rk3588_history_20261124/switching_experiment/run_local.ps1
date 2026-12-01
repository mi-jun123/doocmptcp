param(
    [Parameter(Mandatory=$true)][string]$RunId,
    [int]$Switches = 4,
    [double]$Dwell = 3,
    [double]$Hz = 100,
    [switch]$DeployOnly
)
$ErrorActionPreference = 'Stop'
$rk3588Root = Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
$rk3588CredentialFile = Join-Path $rk3588Root '.local/rk3588_credentials.md'
$rk3588CipherLine = (Select-String -LiteralPath $rk3588CredentialFile -Pattern '^DPAPI: ').Line
if (-not $rk3588CipherLine) { throw 'Local credential is missing. Run run_switch_test.py and enter the password interactively.' }
$rk3588PreviousPassword = $env:RK3588_SSH_PASSWORD
try {
    $rk3588Secure = ConvertTo-SecureString $rk3588CipherLine.Substring(7)
    $env:RK3588_SSH_PASSWORD = [System.Net.NetworkCredential]::new('firefly', $rk3588Secure).Password
    $rk3588Arguments = @('-B', (Join-Path $PSScriptRoot 'run_switch_test.py'), '--run-id', $RunId,
        '--switches', $Switches.ToString(), '--dwell', $Dwell.ToString([System.Globalization.CultureInfo]::InvariantCulture),
        '--hz', $Hz.ToString([System.Globalization.CultureInfo]::InvariantCulture))
    if ($DeployOnly) { $rk3588Arguments += '--deploy-only' }
    & python @rk3588Arguments
    $rk3588ExitCode = $LASTEXITCODE
} finally {
    if ($null -eq $rk3588PreviousPassword) { Remove-Item Env:RK3588_SSH_PASSWORD -ErrorAction SilentlyContinue }
    else { $env:RK3588_SSH_PASSWORD = $rk3588PreviousPassword }
    Remove-Variable rk3588Secure,rk3588CipherLine,rk3588PreviousPassword -ErrorAction SilentlyContinue
}
exit $rk3588ExitCode
