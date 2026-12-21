param(
    [ValidateSet('Physical')][string]$Environment = 'Physical',
    [switch]$DryRun
)
. "$PSScriptRoot\Common.ps1"
Invoke-PhysicalOperation -Components @('Backend','OcrWorker','CameraService','Frontend') -DryRun:$DryRun
