param(
    [Parameter(Mandatory=$true)][ValidateSet('Inspect','Apply','Sessions','Release')][string]$Action,
    [Parameter(Mandatory=$true)][string]$Folder,
    [Parameter(Mandatory=$true)][ValidatePattern('^[A-Za-z0-9_-]{1,60}$')][string]$RunId
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$statePath = Join-Path $Folder 'windows_nat.json'
$restoredPath = Join-Path $Folder 'windows_restored'
$natName = 'TC03WIN_' + $RunId
$inside = '192.168.50.201/32'
$server = '49.235.168.27'

function Get-InterfaceState([int]$Index) {
    $adapter = Get-NetAdapter -InterfaceIndex $Index
    $ipv4 = Get-NetIPInterface -InterfaceIndex $Index -AddressFamily IPv4 -PolicyStore ActiveStore
    @{
        index = $Index
        alias = $adapter.Name
        guid = [string]$adapter.InterfaceGuid
        forwarding = [string]$ipv4.Forwarding
    }
}

function Get-Inventory {
    $lan = @(Get-NetIPAddress -IPAddress '192.168.50.1' -AddressFamily IPv4 -PolicyStore ActiveStore |
        Where-Object { $_.PrefixLength -eq 24 -and $_.AddressState -eq 'Preferred' })
    if ($lan.Count -ne 1) { throw 'WINDOWS_ETHERNET_ADDRESS_REQUIRED: 192.168.50.1/24' }
    $toBoard = @(Find-NetRoute -RemoteIPAddress '192.168.50.201' | Where-Object { $_.PSObject.Properties['DestinationPrefix'] })
    if ($toBoard.Count -ne 1 -or $toBoard[0].InterfaceIndex -ne $lan[0].InterfaceIndex -or $toBoard[0].NextHop -ne '0.0.0.0') {
        throw 'WINDOWS_BOARD_NOT_ON_DIRECT_ETHERNET'
    }
    $toCloud = @(Find-NetRoute -RemoteIPAddress $server)
    $wan = @($toCloud | Where-Object { $_.PSObject.Properties['DestinationPrefix'] })
    $wanAddress = @($toCloud | Where-Object { $_.PSObject.Properties['IPAddress'] -and -not $_.PSObject.Properties['DestinationPrefix'] })
    if ($wan.Count -ne 1 -or $wanAddress.Count -ne 1 -or $wan[0].InterfaceIndex -eq $lan[0].InterfaceIndex) {
        throw 'WINDOWS_SEPARATE_PUBLIC_EGRESS_REQUIRED'
    }
    @{
        name = $natName
        inside = $inside
        outside = $wanAddress[0].IPAddress + '/32'
        interfaces = @((Get-InterfaceState $lan[0].InterfaceIndex), (Get-InterfaceState $wan[0].InterfaceIndex))
        cloud_next_hop = $wan[0].NextHop
        existing_nat = @(Get-NetNat | Select-Object Name,InternalIPInterfaceAddressPrefix,ExternalIPInterfaceAddressPrefix)
        ics_status = [string](Get-Service -Name SharedAccess).Status
    }
}

$admin = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $admin.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    if ($Action -eq 'Inspect') {
        @{ready=$false; reason='WINDOWS_ADMIN_REQUIRED'} | ConvertTo-Json -Compress
        exit 0
    }
    throw 'WINDOWS_ADMIN_REQUIRED'
}

$mutex = [Threading.Mutex]::new($false, 'Local\TC03_WIN_UPLINK_NAT')
$locked = $false
try {
    try { $locked = $mutex.WaitOne(15000) }
    catch [Threading.AbandonedMutexException] { $locked = $true }
    if (-not $locked) { throw 'WINDOWS_NAT_LOCK_TIMEOUT' }
    switch ($Action) {
        Inspect {
            $inventory = Get-Inventory
            $inventory.ready = $inventory.existing_nat.Count -eq 0 -and $inventory.ics_status -ne 'Running'
            $inventory | ConvertTo-Json -Depth 6 -Compress
        }
        Apply {
            $expiry = [DateTimeOffset]::Parse((Get-Content -LiteralPath (Join-Path $Folder 'windows_watch_ready') -Raw))
            if ([DateTimeOffset]::UtcNow -ge $expiry -or (Test-Path -LiteralPath (Join-Path $Folder 'windows_release'))) {
                throw 'WINDOWS_LEASE_EXPIRED'
            }
            $state = Get-Inventory
            if ($state.existing_nat.Count -ne 0 -or $state.ics_status -eq 'Running') {
                throw 'WINDOWS_NAT_OR_ICS_ALREADY_IN_USE'
            }
            New-Item -ItemType File -Path $statePath -ErrorAction Stop | Out-Null
            $state | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $statePath -Encoding UTF8
            New-NetNat -Name $natName -InternalIPInterfaceAddressPrefix $inside `
                -ExternalIPInterfaceAddressPrefix $state.outside -Confirm:$false | Out-Null
            foreach ($interface in $state.interfaces) {
                if ($interface.forwarding -ne 'Enabled') {
                    Set-NetIPInterface -InterfaceIndex $interface.index -AddressFamily IPv4 -PolicyStore ActiveStore -Forwarding Enabled
                }
                if ((Get-InterfaceState $interface.index).forwarding -ne 'Enabled') { throw 'WINDOWS_FORWARDING_NOT_ENABLED' }
            }
            $nat = @(Get-NetNat | Where-Object Name -eq $natName)
            if ($nat.Count -ne 1 -or $nat[0].InternalIPInterfaceAddressPrefix -ne $inside -or
                $nat[0].ExternalIPInterfaceAddressPrefix -ne $state.outside) { throw 'WINDOWS_NAT_READBACK_FAILED' }
            @{active=$true; name=$natName; inside=$inside; outside=$state.outside; interfaces=$state.interfaces} | ConvertTo-Json -Depth 6 -Compress
        }
        Sessions {
            $sessions = @(Get-NetNatSession | Where-Object {
                $_.NatName -eq $natName -and $_.InternalSourceAddress -eq '192.168.50.201' -and
                $_.ExternalDestinationAddress -eq $server -and $_.ExternalDestinationPort -eq 35943
            } | Select-Object InternalSourceAddress,InternalSourcePort,ExternalSourceAddress,ExternalSourcePort,ExternalDestinationAddress,ExternalDestinationPort)
            @{sessions=$sessions} | ConvertTo-Json -Depth 6 -Compress
        }
        Release {
            if ((Test-Path -LiteralPath $restoredPath) -or -not (Test-Path -LiteralPath $statePath)) {
                @{restored=$true; applied=$false} | ConvertTo-Json -Compress
                break
            }
            $state = Get-Content -LiteralPath $statePath -Raw | ConvertFrom-Json
            if ($state.name -ne $natName -or $state.inside -ne $inside) { throw 'WINDOWS_NAT_STATE_OWNER_MISMATCH' }
            $errors = @()
            try {
                $nat = @(Get-NetNat | Where-Object Name -eq $natName)
                if ($nat.Count -gt 1 -or ($nat.Count -eq 1 -and $nat[0].InternalIPInterfaceAddressPrefix -ne $inside)) {
                    throw 'WINDOWS_NAT_OWNER_MISMATCH'
                }
                if ($nat.Count -eq 1) { Remove-NetNat -InputObject $nat[0] -Confirm:$false }
                if (@(Get-NetNat | Where-Object Name -eq $natName).Count) { throw 'WINDOWS_NAT_REMAINS' }
            } catch { $errors += $_.Exception.Message }
            foreach ($interface in $state.interfaces) {
                if ($interface.forwarding -eq 'Enabled') { continue }
                try {
                    $live = Get-InterfaceState $interface.index
                    if ($live.guid -ne $interface.guid) { throw 'WINDOWS_INTERFACE_IDENTITY_CHANGED' }
                    if ($live.forwarding -ne $interface.forwarding) {
                        Set-NetIPInterface -InterfaceIndex $interface.index -AddressFamily IPv4 -PolicyStore ActiveStore -Forwarding $interface.forwarding
                    }
                    if ((Get-InterfaceState $interface.index).forwarding -ne $interface.forwarding) { throw 'WINDOWS_FORWARDING_RESTORE_FAILED' }
                } catch { $errors += $_.Exception.Message }
            }
            if ($errors.Count -eq 0) { New-Item -ItemType File -Path $restoredPath | Out-Null }
            @{restored=($errors.Count -eq 0); errors=$errors} | ConvertTo-Json -Compress
        }
    }
} finally {
    if ($locked) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
