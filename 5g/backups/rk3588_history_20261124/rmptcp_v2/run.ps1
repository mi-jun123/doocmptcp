param([string]$Script='inventory.py')
$ErrorActionPreference='Stop'
$v2Root=Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
$v2Prior=$env:RK3588_SSH_PASSWORD
try {
 if(-not $env:RK3588_SSH_PASSWORD){
  $v2Cipher=(Select-String -LiteralPath (Join-Path $v2Root '.local/rk3588_credentials.md') -Pattern '^DPAPI: ').Line
  if(-not $v2Cipher){throw 'Board credential unavailable'}
  $v2Secure=ConvertTo-SecureString $v2Cipher.Substring(7)
  $env:RK3588_SSH_PASSWORD=[System.Net.NetworkCredential]::new('firefly',$v2Secure).Password
 }
 & python -X utf8 -B (Join-Path $PSScriptRoot $Script)
 $v2Exit=$LASTEXITCODE
} finally {
 if($null -eq $v2Prior){Remove-Item Env:RK3588_SSH_PASSWORD -ErrorAction SilentlyContinue}else{$env:RK3588_SSH_PASSWORD=$v2Prior}
 Remove-Variable v2Cipher,v2Secure,v2Prior -ErrorAction SilentlyContinue
}
exit $v2Exit
