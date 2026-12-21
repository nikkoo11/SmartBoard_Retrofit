# Whiteboard Retrofit

An ESP32 button requests a whiteboard capture. A Windows camera service uploads a webcam image to Django. The worker preprocesses it with OpenCV and runs Gemini OCR. Teachers review the text before publishing a PDF for students.

## Repository

- [backend](backend/) - Django API, PostgreSQL models, task worker, camera daemon and OCR evaluation tools.
- [frontend](frontend/) - Vue/Vite teacher, administrator and student interfaces.
- [firmware](firmware/) - ESP32-S3 controller, TFT and BLE code.
- [scripts](scripts/) - Windows physical-test launchers and read-only checks.
- [docs](docs/) - [Windows setup](docs/setup-windows.md) and [network troubleshooting](docs/network-troubleshooting.md).

## Physical testing on Windows

Use the existing backend virtual environment, physical settings, PostgreSQL, Node/Vite dependencies and local webcam. The scripts do not install dependencies or start PostgreSQL.

From the repository root, check first:

```powershell
.\scripts\Test-Connectivity.ps1
.\scripts\Test-System.ps1
.\scripts\Start-Whiteboard.ps1 -Environment Physical -DryRun
```

Only after resolving conflicts and authorizing live processing, start the stack with:

```powershell
.\scripts\Start-Whiteboard.ps1 -Environment Physical
```

Manual alternative: run the individual launchers in order instead of the combined command.

```powershell
.\scripts\Start-Backend.ps1
.\scripts\Start-OcrWorker.ps1
.\scripts\Start-CameraService.ps1
.\scripts\Start-Frontend.ps1
```

Django listens on port 8000; open http://localhost:5173 on the laptop. Close other webcam clients before using the daemon. Startup checks stop on occupied ports or ambiguous processes; they do not terminate existing services.

**Physical verification pending:** SERVER OFFLINE remains unresolved. Local health checks do not establish ESP32 connectivity or prove browser-independent capture through teacher review and PDF generation.
