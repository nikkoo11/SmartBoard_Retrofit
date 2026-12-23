# Shared Windows PowerShell 5.1 helpers. Dot-sourcing this file launches nothing.
$RepoRoot = Split-Path $PSScriptRoot -Parent
$Backend = Join-Path $RepoRoot 'backend'
$Frontend = Join-Path $RepoRoot 'frontend'
$Python = Join-Path $Backend 'venv\Scripts\python.exe'
$Physical = Join-Path $env:LOCALAPPDATA 'SmartBoardPhysical'
$SettingsName = 'smartboard_physical_settings'
$Manage = Join-Path $Backend 'manage.py'
$Camera = Join-Path $Backend 'camera_service.py'
$Vite = Join-Path $Frontend 'node_modules\vite\bin\vite.js'

function Get-PhysicalConfiguration {
    foreach ($file in @($Python,$Manage,$Camera,(Join-Path $Physical "$SettingsName.py"),(Join-Path $Backend '.env'))) {
        if (!(Test-Path -LiteralPath $file -PathType Leaf)) { throw "Required file missing: $file" }
    }
    # Import only settings, not django.setup(), models or management commands.
    $check = @'
import importlib.util, json, math, os, sys
from pathlib import Path
try:
    import smartboard_physical_settings as s
    if Path(s.__file__).resolve() != (Path(os.environ['PYTHONPATH']) / 'smartboard_physical_settings.py').resolve():
        sys.exit(1)
    db = s.DATABASES['default']
    nums = [int(os.getenv(k, d)) for k,d in [('CAMERA_INDEX','0'),('CAMERA_WIDTH','1280'),('CAMERA_HEIGHT','720'),('BURST_FRAMES','5'),('JPEG_QUALITY','92')]]
    poll = float(os.getenv('POLL_INTERVAL_SECONDS','1.0'))
    print(json.dumps(dict(database=db['NAME']=='smartboard_physical_db' and db['ENGINE']=='django.db.backends.postgresql',
        ocr=s.OCR_UPLOAD_TRIGGER_ENABLED is True, googleOff=s.GOOGLE_AUTH_ENABLED is False,
        token=bool(s.DEVICE_TOKEN.strip()) and s.DEVICE_TOKEN==s.DEVICE_TOKEN.strip(),
        gemini=bool(os.getenv('GEMINI_API_KEY','').strip()),
        camera=nums[0]>=0 and min(nums[1:])>0 and nums[-1]<=100 and math.isfinite(poll) and poll>0,
        localDB=db.get("HOST") in ("localhost","127.0.0.1","::1") and str(db.get("PORT"))=="5432",
        hosts=s.ALLOWED_HOSTS, modules=all(importlib.util.find_spec(m) for m in
        ['django','rest_framework','cv2','httpx','google.genai','pytesseract']))))
except Exception:
    sys.exit(1)
'@
    Push-Location -LiteralPath $Backend
    try {
        $json = $check | & $Python -B - 2>$null
        if ($LASTEXITCODE -ne 0) { throw 'Physical settings check failed. Check settings path, environment, camera numbers and backend venv.' }
        $json | ConvertFrom-Json
    } finally { Pop-Location }
}

function Get-WhiteboardListeners {
    $lines = & netstat.exe -ano
    if ($LASTEXITCODE -ne 0) { throw 'Cannot inspect TCP listeners.' }
    foreach ($line in $lines) {
        if ($line -match '^\s*TCP\s+(\S+):(8000|5173|8443)\s+\S+:0\s+\S+\s+(\d+)\s*$') {
            [pscustomobject]@{ Address=$Matches[1]; Port=[int]$Matches[2]; Owner=[int]$Matches[3] }
        }
    }
}

function Test-WhiteboardHealth([string]$Address) {
    try {
        $request = [Net.HttpWebRequest]::Create("http://$Address" + ':8000/api/health/')
        $request.Proxy = $null
        $request.Timeout = 3000
        $request.ReadWriteTimeout = 3000
        $request.AllowAutoRedirect = $false
        $response = $request.GetResponse()
        try {
            $reader = New-Object IO.StreamReader($response.GetResponseStream())
            $body = $reader.ReadToEnd() | ConvertFrom-Json
            return ($response.StatusCode -eq 200 -and $body.status -eq 'ok' -and $body.service -eq 'SmartBoard Retrofit backend')
        } finally { $response.Dispose() }
    } catch { return $false }
}

function Get-StartupBlockers($Components) {
    $listeners = @(Get-WhiteboardListeners)
    $processes = @(Get-CimInstance Win32_Process -Filter "Name LIKE 'python%' OR Name='node.exe' OR Name='py.exe'" -ErrorAction Stop)
    $web = @($listeners | Where-Object Port -eq 8000)
    $ui = @($listeners | Where-Object Port -eq 5173)
    if ('CameraService' -in $Components) {
        $registry = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\webcam'
        try {
            $active = @(Get-ChildItem -LiteralPath $registry -Recurse -ErrorAction Stop |
                Get-ItemProperty -ErrorAction Stop | Where-Object {
                    $_.LastUsedTimeStart -gt 0 -and $_.LastUsedTimeStop -eq 0
                })
            if ($active.Count) { 'Windows reports active camera use. Close browser preview or other camera clients first.' }
        } catch { 'Cannot check Windows camera-use metadata. Verify user permissions.' }
    }
    foreach ($proc in $processes) {
        $cmd = $proc.CommandLine
        if (!$cmd) { "Cannot identify $($proc.Name) PID $($proc.ProcessId). Check process visibility."; continue }
        if ($cmd -match '\brunserver\b' -and ($cmd -match ':8000\b|\b8000\b|manage\.py')) {
            if ('Backend' -in $Components -or $cmd -notlike "*$Manage*" -or
                $cmd -notmatch '--settings=smartboard_physical_settings\b' -or $cmd -notmatch '0\.0\.0\.0:8000\b') {
                "Django PID $($proc.ProcessId) already present or physical settings unverified."
            }
        }
        if ('OcrWorker' -in $Components -and $cmd -match '\bprocess_tasks\b') { "OCR worker already present: PID $($proc.ProcessId)." }
        if ('CameraService' -in $Components -and $cmd -match '\bcamera_service\b') { "Camera service already present: PID $($proc.ProcessId)." }
        if ('Frontend' -in $Components -and $cmd -match '[\\/]vite[\\/]bin[\\/]vite\.js') { "Vite already present: PID $($proc.ProcessId)." }
    }
    if ('Frontend' -in $Components -and $ui.Count) { "Port 5173 occupied: PID $($ui.Owner -join ', ')." }
    if ('Backend' -in $Components) {
        if ($web.Count) { "Port 8000 occupied: PID $($web.Owner -join ', ')." }
    } else {
        $owner = @($processes | Where-Object { $_.ProcessId -in $web.Owner -and $_.CommandLine -like "*$Manage*" -and
            $_.CommandLine -match '\brunserver\b' -and $_.CommandLine -match '--settings=smartboard_physical_settings\b' })
        if ($web.Count -ne 1 -or $web[0].Address -ne '0.0.0.0' -or $owner.Count -ne 1 -or !(Test-WhiteboardHealth '127.0.0.1')) {
            'Need one healthy physical backend launched with Start-Backend.ps1 on 0.0.0.0:8000.'
        }
    }
}

function Get-PhysicalLaunch([string]$Name) {
    $exe = $Python
    $dir = $Backend
    switch ($Name) {
        Backend { $arguments = "-B ""$Manage"" runserver 0.0.0.0:8000 --noreload --settings=$SettingsName" }
        OcrWorker { $arguments = "-B ""$Manage"" process_tasks --settings=$SettingsName" }
        CameraService {
            # Load the token only in the camera child, never on the command line or in Vite.
            $code = "import os,runpy,sys,smartboard_physical_settings as s; os.environ['DEVICE_TOKEN']=s.DEVICE_TOKEN; os.environ['SERVER_BASE_URL']='http://127.0.0.1:8000'; sys.argv=sys.argv[1:]; runpy.run_path(sys.argv[0],run_name='__main__')"
            $arguments = "-B -c ""$code"" ""$Camera"""
        }
        Frontend {
            $exe = (Get-Command node.exe -ErrorAction Stop).Source
            $dir = $Frontend
            $arguments = """$Vite"" --host localhost --port 5173 --strictPort"
        }
        Mobile { $arguments = "-B ""$Backend\run_mobile_https.py""" }
        default { throw 'Unknown component.' }
    }
    @{ FilePath=$exe; WorkingDirectory=$dir; ArgumentList=$arguments; WindowStyle="Hidden"; PassThru=$true }
}

function Start-PhysicalComponent([string]$Name) {
    $launch = Get-PhysicalLaunch $Name
    $child = Start-Process @launch
    Write-Host "$Name started (launcher PID $($child.Id))."
    for ($i=0; $i -lt 30; $i++) {
        Start-Sleep -Seconds 1
        if ($child.HasExited) { throw "$Name exited ($($child.ExitCode)). Check configuration and prerequisites." }
        if ($Name -eq 'Backend') {
            if (Test-WhiteboardHealth '127.0.0.1') {
                $issues = @(Get-StartupBlockers @('VerifyBackend'))
                if ($issues.Count) { throw ($issues -join ' ') }
                Write-Host 'Backend health HTTP 200.'
                return
            }
        } elseif ($Name -eq 'Frontend') {
            if (Get-WhiteboardListeners | Where-Object { $_.Port -eq 5173 -and $_.Owner -eq $child.Id }) { Write-Host 'Vite listening on 5173.'; return }
        } elseif ($i -ge 2) { Write-Host "$Name process alive; functionality not probed."; return }
    }
    throw "$Name readiness timed out; inspect PID $($child.Id) before retrying."
}

function Invoke-PhysicalOperation([string[]]$Components,[switch]$DryRun,[switch]$Connectivity,[switch]$Unified) {
    $ErrorActionPreference = 'Stop'
    $saved = @($env:PYTHONPATH,$env:DJANGO_SETTINGS_MODULE,$env:PYTHONDONTWRITEBYTECODE)
    $mutex = $null
    $held = $false
    try {
        $env:PYTHONPATH = $Physical
        $env:DJANGO_SETTINGS_MODULE = $SettingsName
        $env:PYTHONDONTWRITEBYTECODE = '1'
        if ($Connectivity) { Show-Connectivity; return }
        if (!$DryRun) {
            $mutex = [Threading.Mutex]::new($false,'Global\SmartBoardPhysicalStartup')
            try { $held = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $held = $true }
            if (!$held) { throw 'Another physical launcher is active.' }
        }
        if ($Unified) { Invoke-UnifiedStartup -DryRun:$DryRun; return }
        $config = Get-PhysicalConfiguration
        foreach ($key in 'database','ocr','googleOff','token','gemini','camera','modules') {
            if (!$config.$key) { throw "Physical preflight failed: $key. See docs/setup-windows.md." }
        }
        if ('127.0.0.1' -notin $config.hosts -or 'localhost' -notin $config.hosts) { throw 'Local hosts missing from physical ALLOWED_HOSTS.' }
        Write-Host 'Physical configuration OK: smartboard_physical_db, upload OCR on, Google login off, credentials present.'
        if ('Frontend' -in $Components) {
            Get-Command node.exe -ErrorAction Stop | Out-Null
            if (!(Test-Path -LiteralPath $Vite -PathType Leaf)) { throw 'Local Vite executable missing. Check frontend dependencies.' }
        }
        Write-Host "Plan: $($Components -join ' -> ')"
        $issues = @(Get-StartupBlockers $Components)
        if ($issues.Count) { throw ("Startup blocked; inspect existing processes. Nothing stopped. " + ($issues -join ' ')) }
        if ($DryRun) { Write-Host 'Dry run OK. No components launched.'; return }
        foreach ($name in $Components) {
            $issues = @(Get-StartupBlockers @($name))
            if ($issues.Count) { throw ($issues -join ' ') }
            Start-PhysicalComponent $name
        }
    } finally {
        if ($held) { $mutex.ReleaseMutex() }
        if ($mutex) { $mutex.Dispose() }
        $env:PYTHONPATH,$env:DJANGO_SETTINGS_MODULE,$env:PYTHONDONTWRITEBYTECODE = $saved
    }
}
