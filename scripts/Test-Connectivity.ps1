param([ValidateSet('Physical')][string]$Environment = 'Physical')
. "$PSScriptRoot\Common.ps1"

function Show-Connectivity {
    $addresses = @()
    try {
        $adapters = @(Get-NetAdapter -Physical -ErrorAction Stop | Where-Object {
            $_.Status -eq 'Up' -and ($_.NdisPhysicalMedium -match '802\.11|Wireless' -or $_.Name -match 'Wi-Fi|WLAN')
        })
        foreach ($adapter in $adapters) {
            $net = Get-NetIPConfiguration -InterfaceIndex $adapter.ifIndex -ErrorAction Stop
            $addresses += @($net.IPv4Address.IPAddress)
            Write-Host "Adapter: $($adapter.Name); IPv4: $($net.IPv4Address.IPAddress); gateway: $($net.IPv4DefaultGateway.NextHop); profile: $($net.NetProfile.NetworkCategory)"
        }
    } catch { Write-Warning 'Cannot query Wi-Fi metadata. Check Windows network permissions.' }
    if (!$addresses.Count) { Write-Warning 'No active Wi-Fi IPv4 identified; LAN and host checks UNKNOWN.' }
    $web = @(Get-WhiteboardListeners | Where-Object Port -eq 8000)
    foreach ($item in $web) { Write-Host "Listener $($item.Address):8000 PID $($item.Owner)" }
    if (!$web.Count) { Write-Warning 'No TCP listener on 8000.' }
    if ($web.Count -gt 1) { Write-Warning 'Multiple listeners: verify ownership before startup.' }
    foreach ($address in @('localhost') + $addresses) {
        if (Test-WhiteboardHealth $address) { Write-Host "$address health: HTTP 200 OK" }
        else { Write-Warning "$address health: failed or unexpected service; check listener and allowed hosts." }
    }
    $hostsAllowed = $null
    try { $hostsAllowed = (Get-PhysicalConfiguration).hosts }
    catch { Write-Warning 'Physical settings unavailable; ALLOWED_HOSTS UNKNOWN.' }
    $header = Join-Path $RepoRoot 'firmware\esp32cam\WhiteboardButton\secrets.h'
    foreach ($ip in $addresses) {
        if ($null -ne $hostsAllowed) { Write-Host "$ip explicitly in physical ALLOWED_HOSTS: $($ip -in $hostsAllowed)" }
        foreach ($field in 'DJANGO_HOST','DJANGO_HOST_FALLBACK') {
            $result = 'UNKNOWN'
            if (Test-Path -LiteralPath $header) {
                $pattern = '^\s*const\s+char\s*\*\s*' + $field + '\s*=\s*"([0-9.]+)"'
                $match = Select-String -LiteralPath $header -Pattern $pattern | Select-Object -First 1
                if ($match) {
                    $result = if ($match.Matches[0].Groups[1].Value -eq $ip) { 'MATCH' } else { 'MISMATCH' }
                }
            }
            Write-Host "$field vs $ip : $result (local source only)"
        }
    }
    try {
        Get-NetFirewallProfile -ErrorAction Stop | ForEach-Object {
            Write-Host "Firewall $($_.Name): enabled=$($_.Enabled), inbound=$($_.DefaultInboundAction)"
        }
        $rules = @(Get-NetFirewallRule -PolicyStore ActiveStore -Enabled True -Direction Inbound -ErrorAction Stop |
            Where-Object DisplayName -Match 'python|django|smartboard|8000')
        foreach ($rule in $rules) {
            $port = $rule | Get-NetFirewallPortFilter -ErrorAction Stop
            if ($port.Protocol -in 'TCP','Any') {
                Write-Host "Candidate rule: $($rule.Action) profile=$($rule.Profile) protocol=$($port.Protocol) localPort=$($port.LocalPort)"
            }
        }
        Write-Host 'Rule-name scan only; not proof of inbound access.'
    } catch { Write-Warning 'Firewall visibility incomplete; verify inbound TCP 8000 manually.' }
    Write-Host 'Independent LAN health check and physical ESP32 test still required. No heartbeat requested.'
}

Invoke-PhysicalOperation -Connectivity
