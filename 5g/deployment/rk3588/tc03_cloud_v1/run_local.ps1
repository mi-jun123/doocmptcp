param([ValidateSet('inspect','deploy','cc-check','preflight','start','status','stop','collect','native-smoke','watchdog-check','path-prepare','path-release','flight-start','flight-pause','flight-resume','flight-status','flight-collect')][string]$Action='inspect',
      [Parameter(Mandatory=$true)][string]$RunId,[string]$ConfigPath,
      [ValidateSet('A','B','C')][string]$Mode)
$ErrorActionPreference='Stop'
if($RunId -notmatch '^[A-Za-z0-9_-]{1,60}$'){throw 'Invalid run id'}
if($Mode -and $Action -notin @('start','preflight','flight-start','flight-resume')){throw '-Mode only applies to start, preflight, flight-start and flight-resume'}
$tc03Root=Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
$tc03Previous=$env:RK3588_SSH_PASSWORD
$tc03PreviousConsoleEncoding=[Console]::OutputEncoding
$tc03PreviousPipeEncoding=$OutputEncoding
try {
    $tc03Utf8=[System.Text.UTF8Encoding]::new($false)
    [Console]::OutputEncoding=$tc03Utf8
    $OutputEncoding=$tc03Utf8
    if(-not $env:RK3588_SSH_PASSWORD){
        try {
            $credentialPath=& (Join-Path $tc03Root 'deployment/rk3588/board_credential_path.ps1') $tc03Root
            $tc03Cipher=(Select-String -LiteralPath $credentialPath -Pattern '^DPAPI: ').Line
            if(-not $tc03Cipher){throw 'Board credential missing; set RK3588_SSH_PASSWORD locally.'}
            $tc03Secure=ConvertTo-SecureString $tc03Cipher.Substring(7)
            $env:RK3588_SSH_PASSWORD=[System.Net.NetworkCredential]::new('firefly',$tc03Secure).Password
        } catch {
            if($Action -notin @('status','stop','path-release','collect','flight-status','flight-pause','flight-collect')){throw}
            Write-Warning 'Board credential unavailable; independent cloud recovery will still be attempted.'
        }
    }
    if($Action -eq 'inspect'){
        & python -X utf8 -B (Join-Path $PSScriptRoot 'inspect_boards.py') --output (Join-Path $tc03Root "experiments/new_runs/rk3588/$RunId")
    } else {
        $tc03Entry='manage.py'
        $tc03Command=$Action
        if($Action.StartsWith('flight-', [System.StringComparison]::OrdinalIgnoreCase)){
            $tc03Entry='flight_control.py'
            $tc03Command=$Action.Substring(7).ToLowerInvariant()
        }
        $tc03Args=@($tc03Command,'--run-id',$RunId)
        if($ConfigPath){$tc03Args+=@('--config',$ConfigPath)}
        if($Mode){$tc03Args+=@('--mode',$Mode)}
        & python -X utf8 -B (Join-Path $PSScriptRoot $tc03Entry) @tc03Args
    }
    $tc03Exit=$LASTEXITCODE
} finally {
    [Console]::OutputEncoding=$tc03PreviousConsoleEncoding
    $OutputEncoding=$tc03PreviousPipeEncoding
    if($null -eq $tc03Previous){Remove-Item Env:RK3588_SSH_PASSWORD -ErrorAction SilentlyContinue}
    else{$env:RK3588_SSH_PASSWORD=$tc03Previous}
    Remove-Variable tc03Cipher,tc03Secure,tc03Previous -ErrorAction SilentlyContinue
}
exit $tc03Exit
