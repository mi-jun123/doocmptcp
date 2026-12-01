param([switch]$FromStdin,[switch]$Check,[string]$CredentialPath)

$ErrorActionPreference='Stop'
$root=(Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$folder=Join-Path $root '.local'
$file=Join-Path $folder 'rk3588_credentials.md'
if ($Check) {
    $file=if($CredentialPath){$CredentialPath}else{& (Join-Path $PSScriptRoot 'board_credential_path.ps1') $root}
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) { exit 10 }
    $stored=$null
    try {
        $line=(Select-String -LiteralPath $file -Pattern '^DPAPI: ' | Select-Object -First 1).Line
        if (-not $line) { exit 11 }
        $stored=ConvertTo-SecureString $line.Substring(7)
        if ($stored.Length -eq 0) { exit 11 }
    } catch { exit 11 }
    finally { if ($stored) { $stored.Dispose() } }
    exit 0
}
if (-not $FromStdin -and (Test-Path -LiteralPath $file)) { throw 'A credential record already exists for this workspace.' }
$secret=$null
try {
    if ($FromStdin) {
        [Console]::InputEncoding=[Text.UTF8Encoding]::new($false)
        $inputPassword=[Console]::ReadLine()
        if ([string]::IsNullOrEmpty($inputPassword)) { throw 'Password cannot be empty.' }
        $secret=ConvertTo-SecureString -String $inputPassword -AsPlainText -Force
        Remove-Variable inputPassword
    } else {
        $secret=Read-Host 'Enter the SSH password for the firefly account' -AsSecureString
    }
    if($secret.Length -eq 0){throw 'Password cannot be empty.'}
    $encrypted=ConvertFrom-SecureString -SecureString $secret
    if ($FromStdin) {
        Write-Output ('DPAPI: '+$encrypted)
        exit 0
    }
    New-Item -ItemType Directory -Path $folder -Force | Out-Null
    $stream=[IO.File]::Open($file,[IO.FileMode]::CreateNew)
    try {
        $writer=[IO.StreamWriter]::new($stream)
        try { $writer.WriteLine('DPAPI: '+$encrypted) } finally { $writer.Dispose() }
    } finally { $stream.Dispose() }
    Write-Host 'Saved credentials for the current Windows account and computer.'
} finally {
    if ($secret) { $secret.Dispose() }
    Remove-Variable inputPassword,encrypted -ErrorAction SilentlyContinue
}
