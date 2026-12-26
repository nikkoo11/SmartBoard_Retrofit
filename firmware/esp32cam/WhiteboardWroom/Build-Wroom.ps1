# Compile only: no serial access, upload, erasure or provisioning.
[CmdletBinding()]
param(
    [string]$Cli = "$env:LOCALAPPDATA\Programs\Arduino IDE\resources\app\lib\backend\resources\arduino-cli.exe",
    [string]$Config = "$env:USERPROFILE\.arduinoIDE\arduino-cli.yaml",
    [switch]$IdentityDiagnostics,
    [ValidateSet('NoBluetooth','BleFallback')]
    [string]$Qr2Variant
)
$ErrorActionPreference = 'Stop'
$shared = (Resolve-Path "$PSScriptRoot\..\WhiteboardButton").Path
$root = "$env:LOCALAPPDATA\SmartBoardPhysical\BT33C"
$out = Join-Path $root 'Wroom-compile-01'
if ($IdentityDiagnostics) { $out = Join-Path $root 'Wroom-identity-diagnostics' }
if ($Qr2Variant) {
    # Both comparisons use B.1 diagnostics. Never reuse a previous build tree.
    $IdentityDiagnostics = $true
    $out = Join-Path $root ("Wroom-QR2-$Qr2Variant-" + [guid]::NewGuid().ToString('N'))
    if (Test-Path -LiteralPath $out) { throw 'QR.2 output already exists' }
    Write-Output "QR.2 output: $out"
}
$allowed = @([Security.Principal.WindowsIdentity]::GetCurrent().User.Value, 'S-1-5-18')
foreach ($folder in $root,$out) {
    if ($folder -eq $out -and !(Test-Path -LiteralPath $out)) {
        New-Item -Path $out -ItemType Directory | Out-Null
    }
    $acl = Get-Acl -LiteralPath $folder
    if (((Get-Item -LiteralPath $folder).Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin $allowed) { throw 'Unsafe build directory' }
    foreach ($entry in $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
        if ($entry.IdentityReference.Value -notin $allowed) { throw 'Unexpected build access' }
    }
}
$target = 'esp32:esp32:esp32:CPUFreq=240,FlashMode=dio,FlashFreq=40,FlashSize=4M,PartitionScheme=min_spiffs,PSRAM=disabled,DebugLevel=none,EraseFlash=none'
$oldTemp,$oldTmp = $env:TEMP,$env:TMP
try {
    $env:TEMP = $env:TMP = $out
    # Keep the existing Arduino core compiler flags. No copies of secrets in the variant.
    $flags = 'compiler.cpp.extra_flags=-MMD -c "-I' + $shared + '"'
    if ($IdentityDiagnostics) { $flags += ' -DWB_IDENTITY_DIAGNOSTICS=1' }
    if ($Qr2Variant -eq 'NoBluetooth') { $flags += ' -DWB_QR2_DIAGNOSTICS=1' }
    $ErrorActionPreference = 'Continue'
    $lines = & $Cli compile --config-file $Config --fqbn $target --jobs 4 --build-path "$out\build" --build-property $flags $PSScriptRoot 2>&1
    $status = $LASTEXITCODE
    $ErrorActionPreference = 'Stop'
    if ($Qr2Variant) { Write-Output ("Compiler warnings reported: " + @($lines -match 'warning:').Count) }
    $lines | ForEach-Object { "$_" } | Where-Object {
        $_ -match 'error:|Error during|undefined reference|Sketch uses|Global variables|not found|invalid fqbn|No such file|cannot find|failed to|overflowed|too big' -and
        $_ -notmatch 'secrets.h|password|token|credential|SSID'
    } | Select-Object -First 25
    if ($status -ne 0) { throw "Arduino CLI compile failed ($status)" }
    Get-FileHash "$out\build\WhiteboardWroom.ino*.bin" | ForEach-Object { "$(Split-Path $_.Path -Leaf) $($_.Hash)" }
} finally {
    $env:TEMP,$env:TMP = $oldTemp,$oldTmp
}
