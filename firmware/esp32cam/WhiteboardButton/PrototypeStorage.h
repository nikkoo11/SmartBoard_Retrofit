#pragma once
#include <nvs.h>
#include <mbedtls/sha256.h>
#include "PrototypeRecord.h"

namespace Identity {
// Classroom prototype only. Flash, deleted records and backups are extractable.
static bool checksum(const uint8_t *data, size_t n, uint8_t *sum) {
  return mbedtls_sha256(data, n, sum, 0) == 0;
}
struct PrototypeStore {
  nvs_handle_t handle = 0;
  explicit PrototypeStore(nvs_open_mode_t mode) {
    if (nvs_open(prototypeNamespace, mode, &handle) != ESP_OK) handle = 0;
  }
  ~PrototypeStore() { if (handle) nvs_close(handle); }
  bool exists() {
    size_t n = 0;
    // All errors except explicit absence force a successful read before write.
    return !handle || nvs_get_blob(handle, prototypeKey, nullptr, &n) != ESP_ERR_NVS_NOT_FOUND;
  }
  bool read(PrototypeRecord &record) {
    size_t n = sizeof(record.bytes);
    return handle && nvs_get_blob(handle, prototypeKey, record.bytes, &n) == ESP_OK &&
           n == sizeof(record.bytes);
  }
  bool write(const PrototypeRecord &record) {
    return handle && nvs_set_blob(handle, prototypeKey, record.bytes, sizeof(record.bytes)) == ESP_OK &&
           nvs_commit(handle) == ESP_OK;
  }
};

static void setupMessage(const char *text) {
  tft.fillScreen(COLOR_BG);
  tft.setCursor(10, 60);
  tft.setTextSize(2);
  tft.setTextColor(COLOR_CYAN);
  tft.print(text);
}
static bool receiveLocal(uint8_t *buf, size_t size, uint32_t timeout) {
  uint32_t start = millis();
  while (size && uint32_t(millis() - start) < timeout) {
    int c = Serial.read();
    if (c < 0) { delay(5); continue; }
    *buf++ = uint8_t(c);
    --size;
  }
  return !size;
}
static bool commissionOnce() {
  setupMessage("USB only: release key");
  uint32_t start = millis();
  while (digitalRead(BUTTON_PIN) == LOW) {
    if (uint32_t(millis() - start) >= 15000) return false;
    delay(10);
  }
  // Physical presence check, NOT cryptographic authentication of the USB peer.
  char expected[10], input[9];
  snprintf(expected, sizeof(expected), "WB?%06u", unsigned(esp_random() % 1000000));
  setupMessage("USB setup: ");
  tft.print(expected + 3);
  if (!receiveLocal(reinterpret_cast<uint8_t *>(input), sizeof(input), 90000) ||
      memcmp(input, expected, sizeof(input))) return false;
  setupMessage("USB receiving");
  Serial.println("WB-READY");
  PrototypeRecord incoming;
  if (!receiveLocal(incoming.bytes, sizeof(incoming.bytes), 5000) || !incoming.valid(checksum))
    return false;
  PrototypeStore store(NVS_READWRITE);
  return savePrototype(store, checksum, incoming);
}
static void checkLocalSetup() {
  uint32_t start = millis();
  while (digitalRead(BUTTON_PIN) == LOW) {
    if (uint32_t(millis() - start) >= 3000) {
      bool ok = commissionOnce();
      Serial.println(ok ? "WB-OK" : "WB-FAIL");
      setupMessage(ok ? "USB saved: reset" : "USB failed: reset");
      for (;;) delay(1000); // Never enter normal capture/BLE mode in this boot.
    }
    delay(10);
  }
}
}  // namespace Identity
