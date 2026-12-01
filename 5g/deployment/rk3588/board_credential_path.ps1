param([Parameter(Mandatory=$true)][string]$Workspace)

if ($env:LOCALAPPDATA) {
    $accountFile=Join-Path $env:LOCALAPPDATA 'RK3588-Lab/board_credentials.md'
    if (Test-Path -LiteralPath $accountFile -PathType Leaf) { return $accountFile }
}
Join-Path $Workspace '.local/rk3588_credentials.md'
