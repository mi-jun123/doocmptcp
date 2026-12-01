param([Parameter(Mandatory=$true)][ValidateSet('flight-prepare','flight-start','flight-resume','flight-status','flight-pause','flight-collect')][string]$Action,
      [Parameter(Mandatory=$true)][string]$RunId, [ValidateSet('A','B','C')][string]$Mode, [string]$ConfigPath,
      [ValidateSet('wwan0','eth0')][string]$GatewayUplink, [switch]$DeferReport, [switch]$ReportOnly,
      [ValidateSet('206','213')][string]$SenderDevice)
$ErrorActionPreference='Stop'
$batchRoot=(Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$batchPrevious=$env:RK3588_SSH_PASSWORD
$batchEncoding=[Console]::OutputEncoding
try {
    [Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false)
    if(-not $env:RK3588_SSH_PASSWORD){
        try {
            $credentialPath=& (Join-Path $batchRoot 'deployment/rk3588/board_credential_path.ps1') $batchRoot
            $batchCipher=(Select-String -LiteralPath $credentialPath -Pattern '^DPAPI: ').Line
            if(-not $batchCipher){throw 'Board credential missing; set RK3588_SSH_PASSWORD locally.'}
            $batchSecure=ConvertTo-SecureString $batchCipher.Substring(7)
            $env:RK3588_SSH_PASSWORD=[System.Net.NetworkCredential]::new('firefly',$batchSecure).Password
        } catch {
            if($Action -notin @('flight-status','flight-pause','flight-collect')){throw}
            Write-Warning 'Board credential unavailable; independent cloud recovery can still be attempted.'
        }
    }
    $batchArgs=@($Action.Substring(7).ToLowerInvariant(),'--run-id',$RunId)
    if($Mode){$batchArgs+=@('--mode',$Mode)}
    if($ConfigPath){$batchArgs+=@('--config',$ConfigPath)}
    if($GatewayUplink){$batchArgs+=@('--gateway-uplink',$GatewayUplink)}
    if($DeferReport){$batchArgs+='--defer-report'}
    if($ReportOnly){$batchArgs+='--report-only'}
    if($SenderDevice){$batchArgs+=@('--sender-device',$SenderDevice)}
    $batchPython = if($env:RK3588_PYTHON){$env:RK3588_PYTHON}else{'python'}
    & $batchPython -X utf8 -B (Join-Path $PSScriptRoot 'tc03_flight_batch.py') @batchArgs
    $batchExit=$LASTEXITCODE
} finally {
    [Console]::OutputEncoding=$batchEncoding
    if($null -eq $batchPrevious){Remove-Item Env:RK3588_SSH_PASSWORD -ErrorAction SilentlyContinue}
    else{$env:RK3588_SSH_PASSWORD=$batchPrevious}
    Remove-Variable batchCipher,batchSecure,batchPrevious -ErrorAction SilentlyContinue
}
exit $batchExit
