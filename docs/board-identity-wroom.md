# BT4.2C.2 — WROOM identity commissioning and recovery

**Preparation only.** Do not execute the mutation steps without explicit approval. No command authority is needed. Keep MOBILE_CONTROLLER_ENABLED and the firmware MOBILE_EXECUTION_ENABLED false. BOARD_IDENTITY_ENABLED is a distinct, currently disabled HTTPS route gate; live association needs a separate reviewed identity-only deployment. Do not put tokens, passwords, challenges, receipts, codes, flash dumps or packet contents in logs, screenshots, tickets or command arguments.

## 1. Preflight and dry hardware qualification

Compile-only checkpoint (2026-12-23): diagnostic app image SHA-256
`E1FFC7E49BE317DE9B23F97B6AFA69B7BD7DD63ADF29A2311810920D657E1757`
in the protected Wroom-identity-diagnostics build directory. This is the application
image, not the merged image. No flash was performed. A rebuild may have a different
hash; review the actual artifact before authorizing deployment.

- Supervise the original WROOM-32 v3.1, 4 MiB, inventory tag A09B0C5452A7, with a direct cable. Match the trusted inventory record and board physically. With the board unarmed, verify the same CP210x disappears/reappears on COM6 if cable identity is uncertain; this can reset the controller. Reconfirm the chip and inventory tag using the original read-only identification method before any write. Stop on ambiguity. Neither the adapter model, the port, the legacy heartbeat, nor a displayed setup code authenticates silicon. The backend UUID is newly generated, not the hardware tag.
- Recheck the exact idle guard in [provision_controller_board.py](../backend/apps/core/management/commands/provision_controller_board.py) against smartboard_physical_db, ::1:5432, public. Singleton 1 must have no arm fields; no draft/capturing/processing lessons, pending/processing commands, queued/processing captures, pending/running tasks, or unexpired tickets. Check board inventory and binding before registering. Do not bypass a lock or infer idle from an empty worker queue. **Lesson 11 blocked this check on 2026-12-23.** Have its owner reconcile the session through the supported workflow first. Do not delete it or force its status.
- From the repository root, compile only: `.\firmware\esp32cam\WhiteboardWroom\Build-Wroom.ps1 -IdentityDiagnostics`. Compare build size to the app slot and retain the known-good firmware and original protected backup separately. Confirm the approved image hash before any separately supervised upload. No erase, partition change, NVS restore or automatic upload.
- After a separately approved diagnostic deployment, normal boot (GPIO32 released), connect to the hotspot, wait for the idle dashboard, connect the existing phone app, subscribe and ping. Use COM6 115200 8N1, no flow control or reset lines. Opening a serial monitor can reset the board; establish the baseline **after** opening. Send only `WB-DIAG` plus LF. Keep only [WB-DIAG] lines. No serial dump, setup mode or identity packet.
- Require clock=1, syncAge 0–7199 s from an actual SNTP callback, plausible UTC and health-ok (firmware CA, IP SAN, DER pin, validity, authenticated Date within 10 s, exact health body). A successful Windows NTP probe alone is insufficient. Sample loop, worker, connected and worker-done. Free, largest contiguous, and minimum-ever internal byte-addressable heap and task stack low-water marks are bytes. The 12,288-byte task must allocate and finish within 12 s. Minimum heap is boot-wide, not an isolated TLS peak. Do not infer stack margin from compile output.
- Repeat at least three times, after completion and at least 5 s apart. Check stable recovered heap/largest block, stack headroom, no reset, current dashboard, device polling and BLE pong before and after. On a BLE disconnect during TLS expect cancellation and no receipt. Reconnect and resubscribe. On loss of hotspot require fresh SNTP before retrying. Stop on missing samples, depletion, stale UTC, TLS mismatch or lost functionality. This proves health TLS only, not credential loading or the second proof request.

## 2. Approved commissioning only

Use a fresh elevated PowerShell session as the same Windows handoff owner, from the repository root. Close serial monitors. Verify the protected BT33C directory is not a reparse point and has only the owner and SYSTEM access. Run one step at a time; stop on error. Never copy the handoff to another user or machine.

```powershell
. .\scripts\Common.ps1
$env:PYTHONPATH = $Physical
$env:DJANGO_SETTINGS_MODULE = $SettingsName
function Invoke-ClassroomBoardAdmin([string]$Action, [string]$BoardId) {
    $parameters = @($Manage,'provision_controller_board',$Action,"--settings=$SettingsName",'--confirm-database','smartboard_physical_db')
    if ($BoardId) { $parameters += @('--board-id',$BoardId) }
    & $Python -B @parameters
    if ($LASTEXITCODE -ne 0) { throw 'Stop: board administration failed.' }
}
.\scripts\Send-PrototypeBoard.ps1 -SelfTest
```

1. **Registration approval:** run `Invoke-ClassroomBoardAdmin register` once. Record only the returned UUID against the physical inventory tag in the restricted inventory. Set `$boardId = Read-Host 'Registered board UUID'`. Verify exactly one new disabled, unbound board and one matching newly created CurrentUser DPAPI handoff. Only the credential digest belongs in PostgreSQL. If ambiguous, stop; do not register again.
2. **Provisioning approval:** identify the new basename, not its contents. Run `$handoff = Read-Host 'New DPAPI basename'`, then `.\scripts\Send-PrototypeBoard.ps1 -HandoffName $handoff`. Hold GPIO32 (not BOOT) through reset for at least 3 s. Release at the USB prompt within 15 s. Enter the six digits locally within 90 s. Require WB-READY, then automatic packet transfer within 5 s and WB-OK/readback plus the LCD saved message. These digits authorize USB setup only. Reset with the button released. Verify dashboard, BLE and time again. Do not enable after an uncertain write.
3. **Binding approval:** run `Invoke-ClassroomBoardAdmin bind $boardId`; verify singleton 1 points to that UUID and it is still disabled. No lesson is created or armed. With explicit enable approval run `Invoke-ClassroomBoardAdmin enable $boardId`. Verify exactly the intended bound board is enabled. This is not an operational feature gate.
4. Before live testing, require the approved single-worker identity-only HTTPS deployment and an identity-capable supervised client. The current Flutter diagnostic ping is not that client. Do not expose association on port 8000 or relax TLS. Protect or retire the handoff under the approved retention policy; it remains reusable after installation.

## 3. Association acceptance, without classroom commands

Base https://192.168.137.1:8443. Trust the approved CA; no bypass, redirects or body logging. Phone: GET /api/csrf-token/, POST /api/auth/login/ as an approved teacher using the returned CSRF token, refresh CSRF after login, verify /api/auth/me/. Use the same secure cookie jar, HTTPS Origin, X-CSRFToken and application/json for teacher POSTs. Below, paths are relative to /api/controller/association/. No query strings.

1. POST challenge/ with {}. Retain the UUID and challenge only in memory. Verify UUID matches inventory. Start a 60 s deadline from challenge issuance, **not** from proof.
2. Over subscribed encrypted BLE send exactly action=identify, board_id and challenge as a JSON object, using the existing v1 frame header, nonzero correlation, ordered fragments and connection generation. At MTU 23 use 14-byte payloads. Require queued acknowledgement, then matching identity receipt within the remaining deadline; allow for the 12 s worker rather than ping's 3 s timeout. Never send a board credential over BLE.
3. Firmware alone performs health then POST prove/ with board_id and challenge, Board authorization, no cookies or CSRF. Require only the receipt in the BLE identity response and exactly six digits on the TFT, preserving leading zeros. The display limit is 45 s from exchange start; it can outlast the server challenge if started late. Enter promptly. POST confirm/ with receipt and code as strings. GET status/ must show associated=true and the expected UUID. No tickets, capture, lesson or end commands.
4. With fresh attempts, expect 403 for a repeated proof, reused confirmation, wrong session, expired challenge or late confirmation. Three wrong codes with the correct receipt must invalidate the attempt. Use synthetic invalid credentials only in an isolated test; never export the real key or modify live NVS to test failure. A new challenge supersedes the previous attempt. Contact expires at 30 s; it is not session authority. Association expires 120 s after confirmation without renewal by status.
5. Disconnect during exchange and while the code is visible. Require cleared display, no late notification, fresh generation and neutral first GATT read on reconnect. Clear mobile challenge, receipt, code and pending fragments immediately. POST release/ with {} when reachable; verify associated=false. If offline, do not resume control; retry release on reconnect or require lease expiry. BLE loss alone does not notify Django. Verify logout clears the attempt and the old session is refused. Recheck classroom baseline.

## 4. Recovery and revocation (separately authorized)

- Failed diagnostics: stop, retain sanitized evidence, and use only the reviewed known-good image under separate upload approval. Never restore a pre-provisioning flash dump over a commissioned board as a revocation method.
- Unknown registration outcome: compare restricted inventory, disabled board rows and handoff metadata. A sealed file may survive a rolled-back transaction. Quarantine unmatched files. Never infer success from file presence or repeat register blindly.
- Lost board, exposure, uncertain installation or wrong binding: stop testing and release/logout. Run `Invoke-ClassroomBoardAdmin revoke $boardId` when the existing idle guard permits. Confirm disabled, unbound and old proof rejected. If blocked, isolate the device physically and escalate immediately; do not claim server revocation or bypass the guard.
- For a present board with the matching record, run `.\scripts\Send-PrototypeBoard.ps1 -RevokeBoardId $boardId` using the same physical setup sequence and verify readback. This writes a local tombstone; it is not secure erasure. A missing, corrupt or wrong-ID record may reject the operation. Server revocation is independent and comes first.
- To reuse a revoked UUID, run `Invoke-ClassroomBoardAdmin rotate $boardId` only with approval, install the new handoff, bind if unbound, then enable and verify anew. Rotation disables but does not automatically unbind an existing binding. Never reuse old handoffs. A new UUID needs a prior local tombstone if another live ID exists. Prototype NVS, deleted records and backups are extractable; physical custody is required.
