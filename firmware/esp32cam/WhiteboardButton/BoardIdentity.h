#pragma once
#include "IdentityTransport.h"

namespace Identity {
// Single flight. Only the worker touches TLS; only loop() touches the TFT.
enum Phase { Idle, Running, Failed, Ready };
static std::atomic<int> phase{Idle};
static Request pending = {};
static Result response = {};
static uint32_t displayGeneration, displayStarted, lastAttempt;
static char displayCode[7];

#if WB_IDENTITY_DIAGNOSTICS
static bool healthOnly = false;
#endif
static void worker(void *) {
#if WB_IDENTITY_DIAGNOSTICS
  sampleResources("worker");
  bool ok = healthOnly ? trustedHealth(pending) : exchange(pending, response);
  sampleResources("worker-done");
#else
  bool ok = exchange(pending, response);
#endif
  phase.store(ok ? Ready : Failed);
  vTaskDelete(nullptr);
}

static void reject(uint32_t generation, uint16_t correlation) {
  char ack[BLE_NOTIFY_MAX_LEN];
  formatBleAck(ack, sizeof(ack), correlation, "identity", "unavailable", 409, "Identity unavailable");
  enqueueBleNotify(generation, correlation, ack);
}

static bool idleScreen() {
  return wifiConnected && deviceStatusValid && !armedLesson && !captureCommandPending &&
         currentScreen == SCREEN_NO_SESSION;
}

static void launchWorker(Request &r) {
  lastAttempt = r.started = millis();
  pending = r;
  secureZero(&r, sizeof(r));
  cancelled = false;
  phase.store(Running);
  if (xTaskCreate(worker, "wb-identity", 12288, nullptr, 1, nullptr) != pdPASS) phase.store(Failed);
}

static void begin(const BleMobileCmd &cmd) {
  Request r = {};
  uint32_t now = millis();
  if (phase.load() != Idle || !idleScreen() || !clockReady() ||
      !pBle2902 || !pBle2902->getNotifications() ||
      (lastAttempt && uint32_t(now - lastAttempt) < 5000) ||
      !parseRequest(cmd.payload, cmd.len, r)) {
    reject(cmd.conn_gen, cmd.corr_id);
    return;
  }
  secureZero(displayCode, sizeof(displayCode));
  r.generation = cmd.conn_gen;
  r.correlation = cmd.corr_id;
  launchWorker(r);
}

#if WB_IDENTITY_DIAGNOSTICS
// Normal boot only. No board secret, challenge, proof, BLE reply or LCD code.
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
  Request r = {};
  portENTER_CRITICAL(&bleMux);
  r.generation = bleConnected ? bleConnGen : 0;
  portEXIT_CRITICAL(&bleMux);
  if (!r.generation || !pBle2902 || !pBle2902->getNotifications() ||
      !idleScreen() || !onHotspot() || !clockReady() || displayCode[0] ||
      (lastAttempt && uint32_t(millis() - lastAttempt) < 5000)) {
    Serial.println("[WB-DIAG] not-ready");
    return;
  }
  trustFailure = {};
  healthOnly = true;
  launchWorker(r);
}
#endif

static void maintain() {
  static bool clockStarted = false;
  const bool local = wifiConnected && onHotspot();
  if (resetClock(clockStarted, local, networkChanged.exchange(false))) {
    esp_sntp_stop();
    esp_sntp_set_time_sync_notification_cb(nullptr);
    syncedAt.store(0);
    clockStarted = false;
    secureZero(displayCode, sizeof(displayCode));
  }
  if (local && !clockStarted) {
    syncedAt.store(0);
    esp_sntp_set_time_sync_notification_cb(clockUpdated);
    // Local SNTP supplies provisional UTC only. The CA, IP, pin, validity
    // window and authenticated health Date must all agree before board proof.
    configTime(0, 0, host, nullptr, nullptr);
    clockStarted = true;
  }
  if (displayCode[0] && (!idleScreen() || !isCurrentBleGen(displayGeneration) ||
                         uint32_t(millis() - displayStarted) >= displayMs)) {
    secureZero(displayCode, sizeof(displayCode));
  }
  int state = phase.load();
#if WB_IDENTITY_DIAGNOSTICS
  if (state == Idle) { diagnosticInput(); return; }
  if (healthOnly) {
    if (!idleScreen() || !alive(pending) || !pBle2902->getNotifications()) cancelled = true;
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
    secureZero(&pending, sizeof(pending));
    healthOnly = false;
    phase.store(Idle);
    return;
  }
#endif
  if (state == Idle) return;
  const Request &r = pending;
  if (!cancelled && (!idleScreen() || !alive(r) || !pBle2902->getNotifications())) {
    cancelled = true;
    if (isCurrentBleGen(r.generation)) reject(r.generation, r.correlation);
  }
  if (state == Running) return;  // Worker owns both buffers until publication.
  if (!cancelled && state == Ready) {
    char msg[BLE_NOTIFY_MAX_LEN];
    int len = notification(msg, sizeof(msg), r.correlation, response);
    portENTER_CRITICAL(&bleMux);
    bool queued = len > 0 && len < int(sizeof(msg)) &&
                  enqueueBleNotifyLocked(r.generation, r.correlation, msg);
    portEXIT_CRITICAL(&bleMux);
    secureZero(msg, sizeof(msg));
    if (queued) {
      displayGeneration = r.generation;
      displayStarted = r.started;
      memcpy(displayCode, response.digits, sizeof(displayCode));
    }
  } else if (!cancelled) {
    reject(r.generation, r.correlation);
  }
  secureZero(&pending, sizeof(pending));
  secureZero(&response, sizeof(response));
  phase.store(Idle);
}

static void overlay() {
  if (displayCode[0] && idleScreen() && isCurrentBleGen(displayGeneration) &&
      uint32_t(millis() - displayStarted) < displayMs) {
    dashMainMessage = String("CODE ") + displayCode;
    dashMainSubMessage = "Enter on phone to verify this board";
  }
}
}  // namespace Identity
