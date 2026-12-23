# Whiteboard Retrofit — agent handover

**Updated:** 2026-12-23 (Singapore) · **Branch:** `develop` · **HEAD:** `94e1d1a7490a5e827f29573a237894bfb9c76da7`

Update this reference after every checkpoint. Refresh branch, HEAD and changed files; distinguish live observations, offline tests, proposals and unknowns. Never record credentials, private material, recovery data or raw logs. Give a short chat summary.

## Objective and current checkpoint

Enable reliable mobile classroom control through secure, individually verified board identity. **Guarded cancellation deployed; lesson 11 reconciled. Next: BT4.2C.2 physical WROOM runtime qualification.** Stop before diagnostic deployment in this checkpoint.

## Confirmed findings and completed work

- 2026-12-23 physical deployment: verified smartboard_physical_db (::1:5432, public), only core 0026 pending, disarmed with no active work or tickets. Protected PostgreSQL backup verified by inventory, full offline decode and SHA-256 reread. Only core 0026 applied; columns, FK and audit constraint verified, no pending migrations.
- User-confirmed discarded test: authenticated teacher owner ID 5 confirmed Cancel lesson on lesson 11 (course 3) in the actual Vue interface at 16:15:44 Singapore time. HTTP 200, cancelled / idle, timestamp and actor persisted. Empty, no new PDF. OCR tasks 20 (completed), 21 (failed) and both completed commands preserved. No edit/arm controls; excluded from resume. The unchanged [registration guard](../backend/apps/core/management/commands/provision_controller_board.py) passed under lock, stopped before any board action.
- Lesson Sessions → Cancel lesson → confirm. POST /api/sessions/{id}/cancel/ requires JSON boolean confirm=true and an active approved owner or admin. Locks camera state then lesson; checks disarmed draft/processing, no content, publication, active work or unexpired ticket. Repeats retain the original actor/time. Generic edits cannot cancel, reactivate or substitute manual finalization. Cancelled lessons retain history and cannot resume, arm, accept uploads, process or finalize.
- Earlier checkpoints: unified physical startup reuses verified process trees; original WROOM-32 v3.1 controller restored. Keep USB webcam acquisition on the laptop, Gemini OCR in the Django worker and the board responsible for the physical button, dashboard and BLE. Identity association is separate from command authority. The current Flutter client supports diagnostic ping, not association.

## Actual verification and limits

- Physical comparison: 10 lessons (9 finalized), 13 captures, 9 PDFs, 20 tasks, 17 commands, 0 boards/tickets. Row hashes matched outside expected cancellation fields. All 68 media files unchanged. All nine finalized archives passed access-policy and PDF header checks. Only verified camera, worker, mobile HTTPS and backend restarted; Vue retained. Unified startup 9/9 twice, final exit 0, same application PIDs on repeat. These are checkpoint observations, not permanent guarantees.
- **135/135 Django tests passed** (14 new) in a fresh isolated schema of smartboard_c1_test_db with temporary media. Migration 0025 → 0026 preserved test data; no model drift. Covered authorization, confirmation, audit, rejection, replay, history, arm/upload/enqueue races, unchanged registration guard without registration, capture/review/finalization and class/mobile regressions. Vue build and mocked confirmation/dismissal, request and refresh passed. Rearm rejection was tested in isolation, not by attempting to arm live hardware.
- Earlier offline: 15 startup assertions, USB utility self-test, host firmware checks and 8 backend association tests passed.
- Diagnostic build compiled; hash, protected backup integrity and saved partition layout checked against the [WROOM runbook](board-identity-wroom.md). **Not flashed; 0/3 exchanges.** COM6 CP210x alone does not prove board identity. Live chip/tag, active slot, ESP32 SNTP, heap/stack margins, TLS, disconnect cleanup and post-deployment LCD/BLE/heartbeat remain unverified. Health-only TLS cannot prove identity.

## Files and working tree

Deployment changed only this handover in the repository. Preserve uncommitted work not captured by HEAD. Inspect `git status --short` before editing.

- Cancellation backend in `backend/apps/core/`: `models.py`, [0026](../backend/apps/core/migrations/0026_lesson_cancellation.py), `admin.py`, `serializers.py`, `views.py`, `tasks.py`, `processing_service.py`, `pdf_service.py`, [cancellation tests](../backend/apps/core/test_lesson_cancellation.py), `tests.py`, `test_class_management.py`. Regression fixtures use a pre-existing finalized state and historical migration models.
- UI: `frontend/src/services/api.js`, `frontend/src/views/{LessonSessions,SessionDetail,WhiteboardCapture}.vue`. Reference: `docs/AGENT_HANDOVER.md`.

- Startup: `scripts/{Common,Start-Whiteboard,PhysicalStartup,Test-PhysicalStartup}.ps1`, `scripts/physical_probe.py`, `backend/{camera_service,startup_status}.py`, `backend/apps/core/management/commands/process_tasks.py`, [Windows setup](setup-windows.md).
- Identity/hardware: [runbook](board-identity-wroom.md), [USB utility](../scripts/Send-PrototypeBoard.ps1), [offline tests](../backend/apps/core/test_board_association_offline.py), [WROOM sketch/build](../firmware/esp32cam/WhiteboardWroom/), [shared sketch and identity/storage headers](../firmware/esp32cam/WhiteboardButton/), [host tests](../firmware/esp32cam/tests/identity_test.cpp) and prior LCD diagnostic sketch.

## Approval and next action

1. Lesson 11 no longer blocks eligibility. Do not repeat migration or cancellation. No outstanding cancellation approvals or changes. No commit/push.
2. At the next checkpoint recheck classroom idle, exact hardware tag, current app/partition, protected recovery and diagnostic hash per the [runbook](board-identity-wroom.md). Its lesson 11 blocking note describes the pre-deployment snapshot only.
3. This deployment did not authorize flashing. Follow the next checkpoint's authorization and preconditions; no firmware or device credentials changed here.
4. Preserve bootloader, partitions, NVS and OTA metadata; verify any approved app-only write independently. No erase or automatic rollback. Run three credential-free diagnostics with ping before/after. Keep TLS checks and all feature gates intact. Separate approval required for registration, provisioning, binding, enablement or gate changes. No unrelated startup, camera, OCR, PDF, network or UI changes.
