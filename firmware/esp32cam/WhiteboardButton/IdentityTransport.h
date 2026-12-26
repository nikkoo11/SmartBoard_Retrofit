#pragma once
#include <NetworkClientSecure.h>
#include <esp_sntp.h>
#include <esp_timer.h>
#include <esp_secure_boot.h>
#include <esp_flash_encrypt.h>
#include <esp_partition.h>
#include <atomic>
#include "IdentityProtocol.h"
#if WB_PROTOTYPE_NVS
#include "PrototypeStorage.h"
#endif

#if WB_QR2_DIAGNOSTICS && (!WB_IDENTITY_DIAGNOSTICS || WB_PROTOTYPE_NVS || !defined(CONFIG_IDF_TARGET_ESP32))
#error QR.2 is restricted to the WROOM health-only target.
#endif
namespace Identity {
static_assert(!MOBILE_EXECUTION_ENABLED, "Identity never enables commands");
constexpr char health[] = "{\"status\":\"ok\",\"service\":\"SmartBoard Retrofit backend\"}";

static std::atomic<uint32_t> syncedAt{0};
static std::atomic<bool> networkChanged{false};
static std::atomic<bool> cancelled{false};
static uint32_t uptimeSeconds() {
  // Reserve 0 for "not synchronized"; avoid millis() wrapping after 49 days.
  return 1 + uint32_t(esp_timer_get_time() / 1000000);
}

static bool onHotspot() {
  return WiFi.status() == WL_CONNECTED && WiFi.gatewayIP() == IPAddress(hotspotIp);
}

static void clockUpdated(struct timeval *) {
  syncedAt.store(uptimeSeconds());
}

static bool clockReady() {
  return !networkChanged.load() && freshSync(uptimeSeconds(), syncedAt.load()) && inWindow(time(nullptr));
}

static bool alive(const Request &r) {
#if WB_QR2_DIAGNOSTICS
  return !cancelled.load() && onHotspot() && clockReady() &&
         uint32_t(millis() - r.started) < exchangeMs;
#else
  return !cancelled.load() && onHotspot() && clockReady() &&
         fresh(millis(), r.started, exchangeMs, r.generation,
               isCurrentBleGen(r.generation) ? r.generation : 0);
#endif
}

#if !WB_QR2_DIAGNOSTICS
// Mutually exclusive storage policies; never downgrade on read failure.
struct Credentials {
  char magic[4], board[37], secret[44];
  ~Credentials() { secureZero(this, sizeof(*this)); }

  bool load(const Request &r) {
#if WB_PROTOTYPE_NVS
    PrototypeStore store(NVS_READONLY);
    return readPrototype(store, checksum, r.board, secret);
#else
    if (!esp_secure_boot_enabled() || esp_get_flash_encryption_mode() != ESP_FLASH_ENC_MODE_RELEASE)
      return false;
    const esp_partition_t *p = esp_partition_find_first(
        ESP_PARTITION_TYPE_DATA, ESP_PARTITION_SUBTYPE_ANY, "wb_identity");
    return p && p->encrypted && p->subtype == 0x40 &&
           esp_partition_read(p, 0, this, sizeof(*this)) == ESP_OK &&
           !memcmp(magic, "WBI1", 4) && !memcmp(board, r.board, sizeof(board)) &&
           secret[43] == 0 && token(secret);
#endif
  }
};

#endif  // !WB_QR2_DIAGNOSTICS

#if WB_IDENTITY_DIAGNOSTICS
// Single-flight worker publishes these fields via phase, after resource sampling.
static struct {
  const char *stage;
  uint32_t elapsedMs;
  int error;
} trustFailure;
#define WB_TRUST_FAIL(stageName) do {               \
  trustFailure.stage = stageName;                   \
  trustFailure.elapsedMs = millis() - r.started;     \
  return false;                                     \
} while (0)
#else
#define WB_TRUST_FAIL(stageName) return false
#endif
static bool connectTrusted(NetworkClientSecure &client, const Request &r) {
  if (!alive(r)) WB_TRUST_FAIL("precheck");
  client.setCACert(ca);
  client.setHandshakeTimeout(4);
  if (!client.connect(host, 8443, 2500)) {
#if WB_IDENTITY_DIAGNOSTICS
    char ignored[1];  // lastError requires a text buffer; retain only the number.
    trustFailure.error = client.lastError(ignored, sizeof(ignored));
#endif
    WB_TRUST_FAIL("connect");
  }
  if (!alive(r)) WB_TRUST_FAIL("postcheck");
  uint8_t fingerprint[32];
  const auto *cert = client.getPeerCertificate();
  // The pinned DER fixes both validity endpoints. The bundled core does not
  // check the dates itself. CA validation and explicit IP SAN are also required.
  if (!cert) WB_TRUST_FAIL("peer-cert");
  if (!client.getFingerprintSHA256(fingerprint)) WB_TRUST_FAIL("fingerprint-read");
  if (memcmp(fingerprint, leafHash, sizeof(leafHash))) WB_TRUST_FAIL("pin-mismatch");
  for (auto *san = &cert->subject_alt_names; san; san = san->next) {
    if (san->buf.tag == 0x87 && san->buf.len == sizeof(hotspotIp) &&
        !memcmp(san->buf.p, hotspotIp, sizeof(hotspotIp))) return true;
  }
  WB_TRUST_FAIL("ip-san");
}
#undef WB_TRUST_FAIL

static bool sendText(NetworkClientSecure &c, const char *s) {
  size_t len = strlen(s);
  return c.write(reinterpret_cast<const uint8_t *>(s), len) == len;
}

static bool receive(NetworkClientSecure &c, const Request &r, char (&body)[193]) {
  return readJson(c, [&]() { return alive(r); }, []() { delay(5); }, time(nullptr), body);
}

#if WB_IDENTITY_DIAGNOSTICS
static void sampleResources(const char *stage) {
  constexpr uint32_t caps = MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT;
  const uint32_t last = syncedAt.load(), now = uptimeSeconds();
  Serial.printf("[WB-DIAG] %s free=%u largest=%u min=%u stack=%u utc=%lld syncAge=%ld clock=%d\n",
                stage, unsigned(heap_caps_get_free_size(caps)),
                unsigned(heap_caps_get_largest_free_block(caps)),
                unsigned(heap_caps_get_minimum_free_size(caps)),
                unsigned(uxTaskGetStackHighWaterMark(nullptr)), (long long)time(nullptr),
                last && now >= last ? long(now - last) : -1L, int(clockReady()));
}
#endif

static bool trustedHealth(const Request &r) {
  char body[193] = {};
  NetworkClientSecure probe;
  if (!connectTrusted(probe, r)) return false;
#if WB_IDENTITY_DIAGNOSTICS
  sampleResources("connected");
#endif
  return sendText(probe, "GET /api/health/ HTTP/1.1\r\n") &&
         sendText(probe, hostHeader) && sendText(probe, "Connection: close\r\n\r\n") &&
         receive(probe, r, body) && !strcmp(body, health);
}

#if !WB_QR2_DIAGNOSTICS
static bool exchange(const Request &r, Result &result) {
  if (!trustedHealth(r)) return false;
  char body[193] = {};
  Credentials credentials = {};
  if (!credentials.load(r)) return false;
  NetworkClientSecure client;
  if (!connectTrusted(client, r)) return false;
  char payload[128], tail[96];
  int n = snprintf(payload, sizeof(payload), "{\"board_id\":\"%s\",\"challenge\":\"%s\"}", r.board, r.challenge);
  if (n <= 0 || n >= int(sizeof(payload))) return false;
  snprintf(tail, sizeof(tail), "\r\nContent-Length: %d\r\nConnection: close\r\n\r\n", n);
  bool sent = sendText(client, "POST /api/controller/association/prove/ HTTP/1.1\r\n") &&
      sendText(client, hostHeader) && sendText(client, "Content-Type: application/json\r\nAuthorization: Board ") &&
      alive(r) && sendText(client, credentials.secret) && sendText(client, tail) &&
      alive(r) && sendText(client, payload);
  secureZero(credentials.secret, sizeof(credentials.secret));
  secureZero(payload, sizeof(payload));
  bool ok = sent && receive(client, r, body) && parseResult(body, strlen(body), result);
  secureZero(body, sizeof(body));
  return ok;
}
#endif
}  // namespace Identity
