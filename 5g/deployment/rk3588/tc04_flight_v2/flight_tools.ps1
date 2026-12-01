param([ValidateSet('watch','collect','monitor','flush')][string]$Action='watch',[Parameter(Mandatory=$true)][string]$RunId,
      [ValidateRange(30,1500)][int]$Seconds=1300)
$ErrorActionPreference='Stop'
$flightRoot=Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
$priorPassword=$env:RK3588_SSH_PASSWORD
try {
    if (-not $env:RK3588_SSH_PASSWORD) {
        $credentialPath=& (Join-Path $flightRoot 'deployment/rk3588/board_credential_path.ps1') $flightRoot
        $cipherLine=(Select-String -LiteralPath $credentialPath -Pattern '^DPAPI: ').Line
        if (-not $cipherLine) {throw 'Existing local credential is unavailable'}
        $secureCredential=ConvertTo-SecureString $cipherLine.Substring(7)
        $env:RK3588_SSH_PASSWORD=[System.Net.NetworkCredential]::new('firefly',$secureCredential).Password
    }
    $flightPython = if($env:RK3588_PYTHON){$env:RK3588_PYTHON}else{'python'}
    & $flightPython -X utf8 -B (Join-Path $PSScriptRoot 'flight_tools.py') $Action --run-id $RunId --seconds $Seconds
    $flightExit=$LASTEXITCODE
} finally {
    if ($null -eq $priorPassword) {Remove-Item Env:RK3588_SSH_PASSWORD -ErrorAction SilentlyContinue}
    else {$env:RK3588_SSH_PASSWORD=$priorPassword}
    Remove-Variable cipherLine,secureCredential,priorPassword -ErrorAction SilentlyContinue
}
exit $flightExit
