# Offline, supervised USB only. Neither the checksum nor the TFT prompt authenticates
# a malicious serial device. Verify physical custody and cable before use.
[CmdletBinding(DefaultParameterSetName='Install')]
param(
    [Parameter(Mandatory,ParameterSetName='Install')][string]$HandoffName,
    [Parameter(Mandatory,ParameterSetName='Revoke')][string]$RevokeBoardId,
    [Parameter(Mandatory,ParameterSetName='Test')][switch]$SelfTest
)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
$controllerPort='COM6'
function Test-WroomAdapter($Device) {
    return $Device.Status -eq 'OK' -and
        $Device.Name -match ('\(' + $controllerPort + '\)$') -and
        $Device.PNPDeviceID -match '^USB\\VID_10C4&PID_EA60\\[^\\]+$'
}
$uuidPattern='[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}'
function Set-PrototypePacket([byte[]]$Packet,[string]$Board,[byte[]]$Key,[bool]$Revoke) {
    if ($Board -cnotmatch ('\A'+$uuidPattern+'\z') -or $Packet.Length -ne 115) { throw 'Invalid board record' }
    [Array]::Clear($Packet,0,115)
    $tag=if ($Revoke) {'WBR1'} else {'WBP1'}
    [Text.Encoding]::ASCII.GetBytes($tag+$Board).CopyTo($Packet,0)
    if (!$Revoke) {
        if ($Key.Length -ne 43) { throw 'Invalid handoff' }
        foreach ($b in $Key) {
            if ([char]$b -cnotmatch '\A[A-Za-z0-9_-]\z') { throw 'Invalid handoff' }
        }
        if ([char]$Key[42] -cnotmatch '[AEIMQUYcgkosw048]') { throw 'Invalid handoff' }
        $Key.CopyTo($Packet,40)
    }
    $sha=[Security.Cryptography.SHA256]::Create()
    try { $sha.ComputeHash($Packet,0,83).CopyTo($Packet,83) } finally { $sha.Dispose() }
}
function Assert-RestrictedItem([string]$Path) {
    $acl=Get-Acl -LiteralPath $Path
    if ((Get-Item -LiteralPath $Path).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Unsafe handoff path' }
    if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin $allowed) { throw 'Unsafe owner' }
    foreach ($rule in $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
        if ($rule.IdentityReference.Value -notin $allowed) { throw 'Unsafe permissions' }
    }
}
$packet=[byte[]]::new(115)
$key=$null
$port=$null
try {
    if ($SelfTest) {
        $fixture=[pscustomobject]@{Name='CP210x (COM6)';Status='OK';PNPDeviceID='USB\VID_10C4&PID_EA60\fixture'}
        if (!(Test-WroomAdapter $fixture)) { throw 'Expected adapter rejected' }
        $fixture.Name='CP210x (COM5)'
        if (Test-WroomAdapter $fixture) { throw 'Wrong port accepted' }
        $fixture.Name='CP210x (COM6)'
        $fixture.Status='Error'
        if (Test-WroomAdapter $fixture) { throw 'Unhealthy adapter accepted' }
        $fixture.Status='OK'
        $fixture.PNPDeviceID='USB\VID_1A86&PID_55D3\fixture'
        if (Test-WroomAdapter $fixture) { throw 'Unexpected adapter accepted' }
        'PASS WROOM USB adapter and port checks'
        $board='12345678-1234-4234-9234-123456789abc'
        $key=[Text.Encoding]::ASCII.GetBytes(('A'*43))
        Set-PrototypePacket $packet $board $key $false
        if ([BitConverter]::ToString($packet,83) -ne 'C4-8B-EC-F9-F3-EC-5C-BD-8D-63-EE-EE-C7-72-F6-4B-63-3B-83-40-03-CB-91-64-62-40-83-B5-D7-5A-7A-4B') { throw 'Synthetic packet mismatch' }
        $key[42]=66
        $denied=$false
        try { Set-PrototypePacket $packet $board $key $false } catch { $denied=$true }
        if (!$denied) { throw 'Malformed key accepted' }
        Set-PrototypePacket $packet $board $null $true
        if ($packet[2] -ne 82 -or ($packet[40..82] -ne 0)) { throw 'Invalid tombstone' }
        'PASS synthetic packet, malformed key rejection and revoke; no device access'
        return
    }
    $id=[Security.Principal.WindowsIdentity]::GetCurrent()
    if (!([Security.Principal.WindowsPrincipal]$id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Requires the elevated handoff owner'
    }
    $allowed=@($id.User.Value,'S-1-5-18')
    $root=Join-Path $env:LOCALAPPDATA 'SmartBoardPhysical\BT33C'
    Assert-RestrictedItem $root
    $revoke=$PSCmdlet.ParameterSetName -eq 'Revoke'
    if ($revoke) {
        $board=$RevokeBoardId
        if ($board -cnotmatch ('\A'+$uuidPattern+'\z')) { throw 'Invalid board' }
    } else {
        if ($HandoffName -cnotmatch ('\Aboard-('+$uuidPattern+')-[0-9a-f]{16}\.dpapi\z')) { throw 'Invalid filename' }
        $board=$Matches[1]
        $path=Join-Path $root $HandoffName
        Assert-RestrictedItem $path
        Add-Type -AssemblyName System.Security
    }
    $device=@(Get-CimInstance Win32_PnPEntity | Where-Object { Test-WroomAdapter $_ })
    if ($device.Count -ne 1) { throw 'Expected classroom CP210x adapter on COM6' }
    $port=[IO.Ports.SerialPort]::new($controllerPort,115200,'None',8,'One')
    $port.DtrEnable=$false
    $port.RtsEnable=$false
    $port.ReadTimeout=4000
    $port.WriteTimeout=2000
    $port.Open()
    Write-Host "Board: $board; local revoke: $revoke. Hold the GPIO32 controller button (not BOOT) through reset and release at the USB prompt."
    $code=Read-Host 'Enter only the six digits on the USB setup screen'
    if ($code -cnotmatch '\A[0-9]{6}\z') { throw 'Invalid setup code' }
    $port.DiscardInBuffer()
    $port.Write('WB?'+$code)
    if ($port.ReadLine().TrimEnd() -cne 'WB-READY') { throw 'Not in USB setup mode' }
    if (!$revoke) {
        $key=[Security.Cryptography.ProtectedData]::Unprotect([IO.File]::ReadAllBytes($path),$null,'CurrentUser')
    }
    Set-PrototypePacket $packet $board $key $revoke
    $port.Write($packet,0,$packet.Length)
    if ($port.ReadLine().TrimEnd() -cne 'WB-OK') { throw 'Write not confirmed' }
    'Record readback confirmed. Release button and reset manually. Backend status is independent.'
} catch {
    throw 'USB operation not confirmed. Verify board, handoff and TFT; do not enable the board.'
} finally {
    if ($null -ne $key) { [Array]::Clear($key,0,$key.Length) }
    [Array]::Clear($packet,0,$packet.Length)
    if ($null -ne $port) { $port.Dispose() }
}
