#pragma once

#if !WB_QR2_DIAGNOSTICS || !WB_IDENTITY_DIAGNOSTICS || WB_PROTOTYPE_NVS
#error QR.2 requires the isolated health-only diagnostic build.
#endif
#include "IdentityTransport.h"

// Local, supervised serial health probe only. No credentials or command dispatch.
namespace Identity {
enum Phase { Idle, Running, Failed, Ready };
static std::atomic<int> phase{Idle};
static Request pending = {};
static uint32_t completedAt;
static bool coolingDown;

// The loop owns the dashboard state. The worker sees cancellation via alive().
static bool eligible() {
  return lcdInitialized && wifiConnected && serverReachable && !serverAuthFailed &&
         deviceStatusValid && !armedLesson && !endedLesson && !captureCommandPending &&
         currentScreen == SCREEN_NO_SESSION && onHotspot() && clockReady();
}

static void worker(void *) {
  sampleResources("worker");
  bool ok = trustedHealth(pending);
  sampleResources("worker-done");
  phase.store(ok ? Ready : Failed);
  vTaskDelete(nullptr);
}

static void diagnosticInput() {
  static constexpr char command[] = "WB-DIAG\n";
  static size_t offset = 0;
  if (!Serial.available()) return;
  int c = Serial.read();
  if (c == '\r') return;
  if (c != command[offset]) { offset = 0; return; }
  if (++offset != sizeof(command) - 1) return;
  offset = 0;
  sampleResources("loop");
  if (!eligible() || coolingDown) {
    Serial.println("[WB-DIAG] not-ready");
    return;
  }
  trustFailure = {};
  pending.started = millis();
  cancelled = false;
  phase.store(Running);
  if (xTaskCreate(worker, "wb-identity", 12288, nullptr, 1, nullptr) != pdPASS) {
    phase.store(Failed);
  }
}

static void maintain() {
  static bool clockStarted = false;
  const bool local = wifiConnected && onHotspot();
  if (resetClock(clockStarted, local, networkChanged.exchange(false))) {
    cancelled = true;
    esp_sntp_stop();
    esp_sntp_set_time_sync_notification_cb(nullptr);
    syncedAt.store(0);
    clockStarted = false;
  }
  if (local && !clockStarted) {
    syncedAt.store(0);
    esp_sntp_set_time_sync_notification_cb(clockUpdated);
    configTime(0, 0, host, nullptr, nullptr);
    clockStarted = true;
  }

  const int state = phase.load();
  if (state == Idle) {
    if (coolingDown && uint32_t(millis() - completedAt) >= 5000) coolingDown = false;
    diagnosticInput();
    return;
  }
  if (!eligible() || !alive(pending)) cancelled = true;
  if (state == Running) return;
  if (trustFailure.stage) {
    Serial.printf("[WB-DIAG] failure stage=%s error=%d elapsedMs=%lu\n",
                  trustFailure.stage, trustFailure.error, (unsigned long)trustFailure.elapsedMs);
  }
  if (cancelled) {
    Serial.printf("[WB-DIAG] failure stage=cancelled elapsedMs=%lu\n",
                  (unsigned long)(millis() - pending.started));
  }
  Serial.println(!cancelled && state == Ready ? "[WB-DIAG] health-ok" : "[WB-DIAG] health-failed");
  completedAt = millis();
  coolingDown = true;
  phase.store(Idle);
}
}  // namespace Identity
