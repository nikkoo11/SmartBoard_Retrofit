# Unified physical startup. Common.ps1 supplies the same launch arguments as the manual scripts.
function Invoke-PhysicalProbe($Kind, $Address) {
    Push-Location -LiteralPath $Backend
    try {
        $result = Get-Content "$PSScriptRoot\physical_probe.py" -Raw | & $Python -B - $Kind $Address 2>$null
        if ($LASTEXITCODE -or !$result) { throw "$Kind probe could not run." }
        return $result
    } finally { Pop-Location }
}

function Resolve-PhysicalProcess($Name, $Launch, $Processes, $Listeners) {
    $pattern = @{
        Backend='\brunserver\b'; OcrWorker='\bprocess_tasks\b'
        CameraService='\bcamera_service\b'; Frontend='[\\/]vite[\\/]bin[\\/]vite\.js'
        Mobile='\brun_mobile_https\b'
    }[$Name]
    $port = @{ Backend=8000; Frontend=5173; Mobile=8443 }[$Name]
    $bound = @($Listeners | Where-Object Port -eq $port)
    $candidates = @($Processes | Where-Object { $_.CommandLine -match $pattern })
    $exe = $Launch.FilePath
    $expected = @(('"' + $exe + '" ' + $Launch.ArgumentList), ($exe + ' ' + $Launch.ArgumentList))
    foreach ($listener in $bound) {
        if ($listener.Owner -notin $candidates.ProcessId) { throw "Port $port occupied by unverified PID $($listener.Owner)." }
        $allowed = @{Backend='0.0.0.0';Frontend='127.0.0.1','[::1]';Mobile='192.168.137.1'}[$Name]
        if ($listener.Address -notin $allowed) { throw "Unexpected bind $($listener.Address):$port PID $($listener.Owner)." }
    }
    if (!$candidates.Count) { return }
    foreach ($proc in $candidates) {
        if ($proc.CommandLine.Trim() -cnotin $expected) {
            throw "PID $($proc.ProcessId): command, project path or physical settings differ from the launcher."
        }
    }
    $roots = @($candidates | Where-Object ExecutablePath -eq $exe)
    if ($roots.Count -ne 1) { throw "Expected one project launcher; found $($roots.Count). PIDs: $($candidates.ProcessId -join ', ')." }
    $owner = $roots[0]
    if ($candidates.Count -gt 1) {
        $base = (Get-Content "$Backend\venv\pyvenv.cfg" | Where-Object { $_ -match '^executable = ' }) -replace '^executable = ',''
        $children = @($candidates | Where-Object { $_.ParentProcessId -eq $owner.ProcessId -and $_.ExecutablePath -eq $base -and $_.CreationDate -ge $owner.CreationDate })
        if ($exe -ne $Python -or $candidates.Count -ne 2 -or $children.Count -ne 1) {
            throw "Duplicate or unrelated processes: $($candidates.ProcessId -join ', ')."
        }
        $owner = $children[0]
    }
    if ($bound | Where-Object Owner -ne $owner.ProcessId) { throw "Port $port is not owned by expected PID $($owner.ProcessId)." }
    [pscustomobject]@{ Root=$roots[0].ProcessId; Id=$owner.ProcessId; Created=$owner.CreationDate; Listening=($bound.Count -gt 0) }
}

function Get-PhysicalProcess($Name,$Launch) {
    $processes = @(Get-CimInstance Win32_Process -Filter "Name LIKE 'python%' OR Name='py.exe' OR Name='node.exe'" -ErrorAction Stop)
    foreach ($proc in $processes) {
        if (!$proc.CommandLine) { throw "Cannot inspect $($proc.Name) PID $($proc.ProcessId)." }
    }
    Resolve-PhysicalProcess $Name $Launch $processes @(Get-WhiteboardListeners)
}

function Get-ViteContent($Path) {
    $request = [Net.HttpWebRequest]::Create("http://localhost:5173/$Path")
    $request.Proxy = $null
    $request.Timeout = $request.ReadWriteTimeout = 2500
    $request.AllowAutoRedirect = $false
    $response = $request.GetResponse()
    try {
        if ($response.StatusCode -eq 200) { return [IO.StreamReader]::new($response.GetResponseStream()).ReadToEnd() }
    } finally { $response.Dispose() }
}

function Get-FrontendEvidence {
    try {
        $body = Get-ViteContent ''
        if (!$body.Contains('/@vite/client') -or !$body.Contains('<title>Whiteboard Retrofit</title>')) {
            return 'Expected Vue/Vite page not served.'
        }
        $api = Get-ViteContent 'src/services/api.js'
        if ($api -notmatch '^import\.meta\.env\s*=\s*(\{[^\r\n]*?\});') { return 'Vite environment unavailable.' }
        $base = ($Matches[1] | ConvertFrom-Json).VITE_API_BASE_URL
        if (!$base -and $api.Contains("|| 'http://localhost:8000/api'")) { return 'OK' }
        if ($base -in 'http://localhost:8000/api','http://127.0.0.1:8000/api') { return 'OK' }
        return 'VITE_API_BASE_URL does not target the local physical backend.'
    } catch { return 'Cannot verify Vite page and API configuration.' }
}

function Get-ComponentEvidence($Name,$Instance) {
    if ($Name -in 'OcrWorker','CameraService') {
        $file = Join-Path $Physical "poll-$($Instance.Id).txt"
        if (Test-Path -LiteralPath $file) {
            $updated = (Get-Item -LiteralPath $file).LastWriteTime
            if ($updated -ge $Instance.Created -and $updated -gt (Get-Date).AddSeconds(-15)) {
                $poll = Get-Content -LiteralPath $file -ErrorAction SilentlyContinue
                if ($poll -in 'ok','idle') { return 'OK' }
                if ($poll -match '^(HTTP [0-9]{3}|[a-zA-Z]+Error|[a-zA-Z]+Exception)$') { return "Poll failed: $poll" }
            }
        }
        return 'No fresh successful poll; busy or uninstrumented process.'
    }
    if (!$Instance.Listening) { return 'Expected listener absent.' }
    switch ($Name) {
        Backend { if (Test-WhiteboardHealth '127.0.0.1') { return 'OK' }; return 'Backend health failed.' }
        Frontend { return Get-FrontendEvidence }
        Mobile { return Invoke-PhysicalProbe mobile }
    }
}

function Assert-CameraAvailable {
    $devices = @(Get-CimInstance Win32_PnPEntity -Filter "PNPClass='Camera' OR PNPClass='Image'" |
        Where-Object { $_.Status -eq 'OK' -and $_.PNPDeviceID -like 'USB\*' })
    if (!$devices.Count) { throw 'No healthy USB webcam enumerated by Windows.' }
    $registry = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\webcam'
    $active = Get-ChildItem -LiteralPath $registry -Recurse -ErrorAction Stop | Get-ItemProperty -ErrorAction Stop |
        Where-Object { $_.LastUsedTimeStart -gt 0 -and $_.LastUsedTimeStop -eq 0 }
    if ($active) { throw 'Windows reports active webcam use; check other camera clients.' }
}

function Start-OrReuseComponent($Name) {
    $launch = Get-PhysicalLaunch $Name
    $instance = Get-PhysicalProcess $Name $launch
    $child = $null
    if ($Name -eq 'CameraService') {
        Assert-CameraAvailable
        if (!$instance -and (Get-DatabaseEvidence).pending) { throw 'Outstanding capture commands; camera not started.' }
    }
    if ($Name -eq 'Mobile') {
        foreach ($file in 'BT33C\verified-deployment','BT33B\server.key','BT33B\server.pem','BT33B\Whiteboard Retrofit Local CA.pem') {
            if (!(Test-Path -LiteralPath "$Physical\$file" -PathType Leaf)) { throw "Missing $file." }
        }
    }
    if (!$instance) {
        if ($DryRun) { return 'UNVERIFIED | Stopped; would start.' }
        $instance = Get-PhysicalProcess $Name $launch
        if (!$instance) { $child = Start-Process @launch }
    }
    $rootId = if ($child) { $child.Id } else { $instance.Root }
    $timer = [Diagnostics.Stopwatch]::StartNew()
    do {
        if ($child -and $child.HasExited) { throw "Launcher PID $rootId exited ($($child.ExitCode))." }
        $instance = Get-PhysicalProcess $Name $launch
        if (!$instance -or $instance.Root -ne $rootId) { throw "Launcher PID $rootId disappeared or changed." }
        $reason = Get-ComponentEvidence $Name $instance
        if ($reason -eq 'OK') {
            $status = if ($child) { 'STARTED' } else { 'ALREADY RUNNING' }
            $detail = switch ($Name) {
                OcrWorker { 'queue poll OK; Gemini not exercised' }
                CameraService { 'idle poll OK; camera not opened' }
                Mobile { 'trusted HTTPS health OK' }
                default { 'HTTP check OK' }
            }
            return "$status | PID $($instance.Id); $detail"
        }
        Start-Sleep -Milliseconds 700
    } while ($timer.Elapsed.TotalSeconds -lt 20)
    if ($reason -like 'No fresh*') { return "UNVERIFIED | PID $($instance.Id): $reason" }
    throw "PID $($instance.Id): $reason"
}

function Get-DatabaseEvidence {
    $result = Invoke-PhysicalProbe database
    if ($result -notlike '{*') { throw $result }
    $result | ConvertFrom-Json
}

function Start-ExistingService($Service) {
    if ($Service.Status -eq 'Stopped') {
        if ($DryRun) { throw "$($Service.Name) stopped; dry run will not start it." }
        $Service.Start()
    }
    $Service.WaitForStatus('Running',[TimeSpan]::FromSeconds(12))
}

function Test-PhysicalHotspot {
    $ip = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction Stop | Where-Object {
        $_.IPAddress -eq '192.168.137.1' -and $_.PrefixLength -eq 24 -and $_.AddressState -eq 'Preferred'
    }
    if (!$ip) { return $false }
    $adapter = Get-NetAdapter -IncludeHidden -InterfaceIndex $ip.InterfaceIndex
    return ($adapter.Status -eq 'Up' -and $adapter.InterfaceDescription -like '*Wi-Fi Direct*')
}

function Start-PhysicalTime($Hotspot) {
    $key = 'HKLM:\SYSTEM\CurrentControlSet\Services\W32Time\TimeProviders\NtpServer'
    if ((Get-ItemProperty -LiteralPath $key).Enabled -ne 1) { throw 'W32Time NtpServer provider disabled; configuration unchanged.' }
    $service = Get-Service W32Time
    $started = $service.Status -eq 'Stopped'
    if ($started -and (Get-NetUDPEndpoint -LocalPort 123 -ErrorAction SilentlyContinue)) { throw 'UDP 123 occupied while W32Time is stopped.' }
    Start-ExistingService $service
    $owner = (Get-CimInstance Win32_Service -Filter "Name='W32Time'").ProcessId
    $address = if ($Hotspot) { '192.168.137.1' } else { '127.0.0.1' }
    for ($i=0; $i -lt 5; $i++) {
        $udp = @(Get-NetUDPEndpoint -LocalPort 123 -ErrorAction SilentlyContinue)
        $other = $udp | Where-Object OwningProcess -ne $owner
        if ($other) { throw "UDP 123 conflict: PID $($other.OwningProcess)." }
        $reason = 'W32Time not listening on UDP 123.'
        if ($udp | Where-Object LocalAddress -in '0.0.0.0',$address) {
            $reason = Invoke-PhysicalProbe ntp $address
            if ($reason -eq 'OK') {
                $status = if ($started) { 'STARTED' } else { 'READY' }
                return "$status | W32Time PID $owner; valid local reply from $address (not a board test)"
            }
        }
        Start-Sleep -Seconds 1
    }
    throw $reason
}

function Invoke-UnifiedStartup([switch]$DryRun) {
    $labels = [ordered]@{ Database='PostgreSQL'; Backend='Django backend'; OcrWorker='Gemini OCR worker'
        Frontend='Vue frontend'; CameraService='Camera service'; Mobile='Mobile HTTPS'
        Time='Local NTP'; Hotspot='Hotspot'; Controller='ESP32 controller' }
    $results = @{}
    $savedPoll = $env:SMARTBOARD_POLL_DIRECTORY
    try {
        $env:SMARTBOARD_POLL_DIRECTORY = $Physical
        $config = Get-PhysicalConfiguration
        if (!$config.database) { throw 'Not configured for smartboard_physical_db on PostgreSQL.' }
        if (!$config.googleOff) { throw 'Physical Google login policy mismatch.' }
        if (!$config.token) { throw 'Physical device token missing or malformed.' }
        if (!$config.modules) { throw 'Required backend module missing from the project venv.' }
        if ('127.0.0.1' -notin $config.hosts -or 'localhost' -notin $config.hosts) { throw 'Local hosts missing from physical ALLOWED_HOSTS.' }
        $started = $false
        if ($config.localDB) {
            $services = @(Get-Service -Name 'postgresql-*')
            if (!(Get-NetTCPConnection -LocalPort 5432 -State Listen -ErrorAction SilentlyContinue)) {
                if ($services.Count -ne 1) { throw "No listener on 5432; found $($services.Count) PostgreSQL services. Cannot select one safely." }
                $started = $services[0].Status -eq 'Stopped'
                Start-ExistingService $services[0]
            }
        }
        for ($attempt=0; $attempt -lt 3; $attempt++) {
            try { Get-DatabaseEvidence | Out-Null; break }
            catch { if ($attempt -eq 2) { throw }; Start-Sleep -Seconds 1 }
        }
        $results.Database = if ($started) { 'STARTED | smartboard_physical_db' } else { 'READY | smartboard_physical_db read OK' }
        $hotspot = $false
        try {
            $hotspot = Test-PhysicalHotspot
            $results.Hotspot = if ($hotspot) { 'READY | Wi-Fi Direct up, 192.168.137.1/24' } else { 'WARNING | Expected hotspot adapter/address missing.' }
        } catch { $results.Hotspot = "UNVERIFIED | $($_.Exception.Message)" }
        try { $results.Time = Start-PhysicalTime $hotspot }
        catch { $results.Time = "BLOCKED | $($_.Exception.Message)" }

        foreach ($name in 'Backend','OcrWorker','Frontend','CameraService','Mobile') {
            try {
                if ($name -ne 'Backend' -and $results.Backend -like 'BLOCKED*') { throw 'Requires verified Django backend.' }
                if ($name -eq 'Mobile' -and !$hotspot) { throw 'Requires hotspot 192.168.137.1/24.' }
                if ($name -eq 'CameraService' -and !$config.camera) { throw 'Invalid camera settings.' }
                if ($name -eq 'OcrWorker' -and (!$config.ocr -or !$config.gemini)) { throw 'Check automatic OCR setting and Gemini key presence.' }
                if ($name -eq 'Frontend' -and !(Test-Path -LiteralPath $Vite)) { throw 'Project Vite installation missing.' }
                Write-Host "Checking $($labels[$name])..."
                $results[$name] = Start-OrReuseComponent $name
            } catch { $results[$name] = "BLOCKED | $($_.Exception.Message)" }
        }
        $recent = (Get-DatabaseEvidence).recent
        if (!$recent -and $hotspot -and $results.Backend -notlike 'BLOCKED*') {
            Start-Sleep -Seconds 3
            $recent = (Get-DatabaseEvidence).recent
        }
        $results.Controller = if ($recent) {
            'READY | Device status poll within 10s; board identity not verified'
        } else { 'UNVERIFIED | No device status poll within 10s; check board power and Wi-Fi.' }
    } catch {
        if (!$results.Database) { $results.Database = "BLOCKED | $($_.Exception.Message)" }
        else { $results.Controller = "UNVERIFIED | $($_.Exception.Message)" }
    } finally {
        $env:SMARTBOARD_POLL_DIRECTORY = $savedPoll
        Write-Host "`nWhiteboard Retrofit - Physical (dry run: $DryRun)"
        foreach ($key in $labels.Keys) {
            if (!$results[$key]) { $results[$key] = 'UNVERIFIED | Preflight incomplete.' }
            Write-Host ('{0,-19} {1}' -f $labels[$key],$results[$key])
        }
        Write-Host 'Website: http://localhost:5173/    Mobile: https://192.168.137.1:8443/'
    }
    if ($results.Values -like 'BLOCKED*') { throw 'Startup incomplete. See BLOCKED above. No services stopped.' }
}
