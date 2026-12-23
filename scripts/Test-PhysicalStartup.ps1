# Standalone simulations: no network, process creation, database, or camera access.
$ErrorActionPreference = 'Stop'
. "$PSScriptRoot\Common.ps1"
. "$PSScriptRoot\PhysicalStartup.ps1"

function Assert-StartupTest($Condition, $Label) {
    if (!$Condition) { throw "FAILED: $Label" }
    Write-Host "PASS: $Label"
}
function Assert-Rejected($Action, $Pattern) {
    try { & $Action | Out-Null } catch {
        Assert-StartupTest ($_.Exception.Message -like $Pattern) $Pattern
        return
    }
    throw "Expected rejection: $Pattern"
}

$spec = Get-PhysicalLaunch Backend
$cmd = '"' + $Python + '" ' + $spec.ArgumentList
$base = (Get-Content "$Backend\venv\pyvenv.cfg" | Where-Object { $_ -match '^executable = ' }) -replace '^executable = ',''
$parent = [pscustomobject]@{ ProcessId=11; ExecutablePath=$Python; CommandLine=$cmd; CreationDate=1 }
$child = [pscustomobject]@{ ProcessId=12; ParentProcessId=11; ExecutablePath=$base; CommandLine=$cmd; CreationDate=2 }
$listener = [pscustomobject]@{ Port=8000; Address='0.0.0.0'; Owner=12 }
$chain = @($parent,$child)
Assert-StartupTest ((Resolve-PhysicalProcess Backend $spec $chain @($listener)).Id -eq 12) 'venv parent and child are one server'
$listener.Owner = 99
Assert-Rejected { Resolve-PhysicalProcess Backend $spec $chain @($listener) } '*8000*99*'
$child.CommandLine = $cmd.Replace($SettingsName,'config.settings')
Assert-Rejected { Resolve-PhysicalProcess Backend $spec $chain @() } '*settings differ*'
$child.CommandLine = $cmd
$child.ParentProcessId = 88
Assert-Rejected { Resolve-PhysicalProcess Backend $spec $chain @() } '*unrelated*'
function Get-CimInstance { return @() }
Assert-Rejected { Assert-CameraAvailable } '*No healthy USB webcam*'
function Get-NetIPAddress { return @() }
Assert-StartupTest (!(Test-PhysicalHotspot)) 'hotspot absent'
function Get-ViteContent($Path) {
    if (!$Path) { return '/@vite/client <title>Whiteboard Retrofit</title>' }
    return 'import.meta.env = {"VITE_API_BASE_URL":"http://wrong/api"};'
}
Assert-StartupTest ((Get-FrontendEvidence) -like 'VITE_API*') 'wrong frontend environment'
function Invoke-PhysicalProbe { return 'TLS verification failed' }
Assert-StartupTest ((Get-ComponentEvidence Mobile @{Listening=$true}) -like 'TLS*') 'TLS failure not ready'

# Simulate all dependencies and process creation, exercising the real orchestration.
function Get-PhysicalConfiguration {
    @{ database=$true; googleOff=$true; token=$true; modules=$true; hosts='127.0.0.1','localhost'
       ocr=$true; gemini=$true; camera=$true }
}
function Get-DatabaseEvidence { @{pending=$false; recent=$false} }
function Test-PhysicalHotspot { $script:online }
function Start-PhysicalTime { 'READY | simulated NTP' }
function Test-Path { $true }
function Assert-CameraAvailable { if (!$script:webcam) { throw 'No healthy USB webcam' } }
function Get-PhysicalProcess($Name,$Launch) { $script:running[$Name] }
function Start-Process {
    $script:starts++
    $script:running[$Name] = @{ Root=$script:starts; Id=$script:starts; HasExited=$false }
    $script:running[$Name]
}
function Get-ComponentEvidence { 'OK' }
$script:online = $script:webcam = $true
$script:running = @{}
$script:starts = 0
$summary = Invoke-UnifiedStartup -DryRun 6>&1 | Out-String
Assert-StartupTest ($script:starts -eq 0) 'dry run launches nothing'
$summary = Invoke-UnifiedStartup 6>&1 | Out-String
Assert-StartupTest ($script:starts -eq 5 -and $script:running.Count -eq 5) 'cold start'
Assert-StartupTest ($summary -match 'ESP32 controller\s+UNVERIFIED') 'missing ESP32'
$summary = Invoke-UnifiedStartup 6>&1 | Out-String
Assert-StartupTest ($script:starts -eq 5 -and ([regex]::Matches($summary,'ALREADY RUNNING')).Count -eq 5) 'repeat no duplicates'
$script:running.Remove('Frontend')
$script:running.Remove('Mobile')
$summary = Invoke-UnifiedStartup 6>&1 | Out-String
Assert-StartupTest ($script:starts -eq 7 -and $script:running.Count -eq 5) 'partial start'
$script:running.Clear()
$script:online = $script:webcam = $false
Assert-Rejected { Invoke-UnifiedStartup } '*Startup incomplete*'
Assert-StartupTest ($script:starts -eq 10 -and !$script:running.Mobile -and !$script:running.CameraService) 'missing hardware blocks only affected services'
