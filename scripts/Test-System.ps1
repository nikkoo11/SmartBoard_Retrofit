param(
    [ValidateSet('Physical')][string]$Environment = 'Physical'
)
. "$PSScriptRoot\Common.ps1"
Invoke-PhysicalOperation -Components @('Backend','OcrWorker','CameraService','Frontend') -DryRun
