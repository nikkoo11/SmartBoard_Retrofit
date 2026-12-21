# Windows physical testing

Run PowerShell from the repository root. These launchers are for a trusted test LAN, not production deployment. Only the Physical profile is supported.

## Before launch

- Use the existing backend virtual environment, PostgreSQL, Node.js and installed frontend packages. Vite runs directly through Node, equivalent to the project's npm dev script with a fixed port. No launcher installs packages or runs migrations.
- Keep the external settings module at `%LOCALAPPDATA%\SmartBoardPhysical\smartboard_physical_settings.py`. The scripts set that directory as PYTHONPATH, set DJANGO_SETTINGS_MODULE to smartboard_physical_settings, and use the backend venv with -B and PYTHONDONTWRITEBYTECODE=1. Caller environment values are restored afterwards.
- The settings must select PostgreSQL database smartboard_physical_db, enable OCR_UPLOAD_TRIGGER_ENABLED, disable GOOGLE_AUTH_ENABLED and allow localhost, 127.0.0.1 and the current Wi-Fi IPv4. The launch guard checks local hosts; use the connectivity report for the Wi-Fi address.
- Backend settings load the private backend .env. Existing process environment variables take precedence. A device token and Gemini API key must be present. A presence check does not verify authentication, model access or quota. Do not put secrets in scripts, arguments, Vite variables or screenshots.
- Preflight checks settings and module discovery, not database connectivity, migrations, model availability or webcam functionality. The camera imports httpx and cv2. Close browser camera previews, Teams and other webcam users. Windows per-user camera activity metadata cannot guarantee exclusive hardware access.
- Check the frontend VITE_API_BASE_URL points to the intended API. The default localhost address works on the laptop, not on another device.

## Read-only checks

```powershell
.\scripts\Test-Connectivity.ps1
.\scripts\Test-System.ps1
.\scripts\Start-Whiteboard.ps1 -Environment Physical -DryRun
```

Test-System is the combined cold-start preflight, not a monitor. A running stack should block it. If a process is ambiguous, use Task Manager and its original launch console to verify ownership and settings privately. A venv launcher and its child can represent one service. Do not kill processes by name or assume the first listener is correct. Resolve conflicts before retrying.

## Start only when authorized

```powershell
.\scripts\Start-Whiteboard.ps1 -Environment Physical
```

The launcher serializes startup attempts and checks for existing listeners and processes before starting anything. It does not adopt a running stack. It starts hidden background processes, prints launcher PIDs and waits for backend health before starting dependents. A startup failure leaves earlier processes running. Record PIDs and verify process trees before any manual shutdown. The worker can process pending jobs and the camera can claim real commands as soon as they start.

Manual fallback: run these individually in order, not alongside the combined launcher. Each accepts -DryRun. Dependent scripts require a single healthy physical backend with the explicit settings argument and absolute manage.py path used by Start-Backend.

```powershell
.\scripts\Start-Backend.ps1 -Environment Physical
.\scripts\Start-OcrWorker.ps1 -Environment Physical
.\scripts\Start-CameraService.ps1 -Environment Physical
.\scripts\Start-Frontend.ps1 -Environment Physical
```

| Component | Effective invocation (paths abbreviated) |
|---|---|
| Backend | backend venv Python -B manage.py runserver 0.0.0.0:8000 --noreload --settings=smartboard_physical_settings |
| Worker | backend venv Python -B manage.py process_tasks --settings=smartboard_physical_settings (continuous; default 5-second poll) |
| Camera | backend venv Python -B, private settings bootstrap, then camera_service.py with no flags |
| Frontend | node node_modules/vite/bin/vite.js --host localhost --port 5173 --strictPort from frontend |

The [camera daemon](../backend/camera_service.py) does not load an environment file itself. Its launcher sets SERVER_BASE_URL to http://127.0.0.1:8000 (the daemon appends /api/device/) and supplies DEVICE_TOKEN from physical settings in the child only. Optional defaults: CAMERA_INDEX=0, CAMERA_WIDTH=1280, CAMERA_HEIGHT=720, JPEG_QUALITY=92, BURST_FRAMES=5, POLL_INTERVAL_SECONDS=1.0. The [example](../backend/camera_service.env.example) is not loaded automatically. The daemon's own --dry-run **opens the camera and writes a JPEG**; the PowerShell -DryRun does neither.

Open http://localhost:5173 on the laptop. A living worker or camera process does not prove a successful capture. After connectivity is independently verified, test one physical request with browser preview closed, confirm one linked capture, Gemini output, teacher corrections and the final PDF. See [network troubleshooting](network-troubleshooting.md).
