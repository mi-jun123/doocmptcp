param([ValidateSet('run','progress','preflight')][string]$Action='run')
$ErrorActionPreference='Stop'
$parallelRoot=Split-Path (Split-Path (Split-Path $PSScriptRoot -Parent) -Parent) -Parent
$parallelPrior=$env:RK3588_SSH_PASSWORD
$parallelConsole=[Console]::OutputEncoding
$parallelPipe=$OutputEncoding
try {
 [Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false)
 $OutputEncoding=[Console]::OutputEncoding
 if(-not $env:RK3588_SSH_PASSWORD){
  $parallelCipher=(Select-String -LiteralPath (Join-Path $parallelRoot '.local/rk3588_credentials.md') -Pattern '^DPAPI: ').Line
  if(-not $parallelCipher){throw 'Board credential unavailable'}
  $parallelSecure=ConvertTo-SecureString $parallelCipher.Substring(7)
  $env:RK3588_SSH_PASSWORD=[System.Net.NetworkCredential]::new('firefly',$parallelSecure).Password
 }
 $parallelScript=if($Action -eq 'progress'){'progress.py'}elseif($Action -eq 'preflight'){'preflight.py'}else{'control.py'}
 & python -X utf8 -B (Join-Path $PSScriptRoot $parallelScript)
 $parallelExit=$LASTEXITCODE
} finally {
 [Console]::OutputEncoding=$parallelConsole;$OutputEncoding=$parallelPipe
 if($null -eq $parallelPrior){Remove-Item Env:RK3588_SSH_PASSWORD -ErrorAction SilentlyContinue}else{$env:RK3588_SSH_PASSWORD=$parallelPrior}
 Remove-Variable parallelCipher,parallelSecure,parallelPrior -ErrorAction SilentlyContinue
}
exit $parallelExit
