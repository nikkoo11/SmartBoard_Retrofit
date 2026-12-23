param(
    [ValidateSet('Physical')][string]$Environment = 'Physical',
    [switch]$DryRun
)
. "$PSScriptRoot\Common.ps1"
. "$PSScriptRoot\PhysicalStartup.ps1"
try { Invoke-PhysicalOperation -Unified -DryRun:$DryRun }
catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    exit 1
}
