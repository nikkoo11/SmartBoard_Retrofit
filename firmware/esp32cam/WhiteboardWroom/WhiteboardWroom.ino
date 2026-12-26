// SmartBoard Retrofit - ESP32-WROOM-32 + ILI9341 TFT
// Persistent dashboard status display with button capture.
//
// Button availability follows the armed lesson reported by Django.

// ESP32 responsibilities:
//   Physical button input, Wi-Fi communication with Django,
//   capture/end-session commands, TFT status display.
//   The ESP32 does NOT capture or upload images.
//
// Hardware:
//   ESP32-WROOM-32, 2.8" ILI9341 SPI TFT 320x240 landscape
//   Software SPI via Adafruit_ILI9341 constructor (preserved)
//   Physical button GPIO32 to GND, active LOW with INPUT_PULLUP
//   Pins: CS 27, DC 25, MOSI 23, SCK 18, RESET 26, MISO 19

#include <WiFi.h>
#include <WiFiClient.h>
#include <HTTPClient.h>
#if !WB_QR2_DIAGNOSTICS
#include <BLEDevice.h>
#include <BLEServer.h>
#include <BLEUtils.h>
#include <BLE2902.h>
#include <BLESecurity.h>
#endif
#include <cJSON.h>  // bundled ESP32 core JSON parser
#include <SPI.h>
#include <Adafruit_GFX.h>
#include <Adafruit_ILI9341.h>

// Build with Build-Wroom.ps1: reuse the shared identity headers and local settings.
#if !defined(CONFIG_IDF_TARGET_ESP32)
#error This controller requires the original ESP32 target, not ESP32-S3.
#endif
// Create secrets.h from secrets.h.example - it is gitignored.
#include "secrets.h"

// =====================================================
// 2. BUTTON CONFIGURATION
// =====================================================

#define BUTTON_PIN 32
const unsigned long DEBOUNCE_MS = 50;
const unsigned long LONG_PRESS_MS = 1500;

// =====================================================
// 3. LCD CONFIGURATION (2.8" SPI TFT - ILI9341)
// =====================================================

#define TFT_CS 27
#define TFT_DC 25
#define TFT_MOSI 23
#define TFT_SCK 18
#define TFT_RST 26
#define TFT_MISO 19

Adafruit_ILI9341 tft = Adafruit_ILI9341(TFT_CS, TFT_DC, TFT_MOSI, TFT_SCK, TFT_RST, TFT_MISO);

// =====================================================
// 4. COLOR CONSTANTS (RGB565 - Dark Slate Theme)
// =====================================================

const uint16_t COLOR_BG         = 0x0841;
const uint16_t COLOR_PANEL      = 0x10A2;
const uint16_t COLOR_BORDER     = 0x39E7;
const uint16_t COLOR_BLACK      = 0x0000;
const uint16_t COLOR_WHITE      = 0xFFFF;
const uint16_t COLOR_GRAY       = 0x9CF3;
const uint16_t COLOR_BLUE       = 0x001F;
const uint16_t COLOR_CYAN       = 0x07FF;
const uint16_t COLOR_GREEN      = 0x07E0;
const uint16_t COLOR_YELLOW     = 0xFFE0;
const uint16_t COLOR_ORANGE     = 0xFD20;
const uint16_t COLOR_RED        = 0xF800;
const uint16_t COLOR_AMBER      = 0xFEA0;

// =====================================================
// 5. SCREEN STATE MACHINE
// =====================================================

enum ScreenState {
  SCREEN_BOOT,
  SCREEN_READY,
  SCREEN_CAPTURE_SENT,
  SCREEN_ENDING,
  SCREEN_PROCESSING,
  SCREEN_REVIEW,
  SCREEN_DONE,
  SCREEN_FAILED,
  SCREEN_RETRYING,
  SCREEN_NO_WIFI,
  SCREEN_SERVER_OFFLINE,
  SCREEN_SERVER_ERROR,
  SCREEN_AUTH_FAILED,
  SCREEN_NO_SESSION,
  SCREEN_NO_BROWSER
};

ScreenState currentScreen = SCREEN_BOOT;

// =====================================================
// 6. DISPLAY, HOST & POLLING STATE
// =====================================================

bool lcdInitialized = false;
unsigned long lastLcdUpdate = 0;
const unsigned long LCD_UPDATE_INTERVAL_MS = 100;

bool  wifiConnected = false;
bool  serverReachable = false;
bool  serverAuthFailed = false;
int   serverFailureCount = 0;

int activeHostIndex = 0;

String dashWifiStatus     = "Offline";
String dashServerStatus   = "Offline";
String dashSessionStatus  = "Idle";
String dashDeviceState    = "Boot";
String dashMainMessage    = "BOOTING";
String dashMainSubMessage = "Initializing...";

String prevHeaderBadge    = "";
String prevWifiStatus     = "";
String prevServerStatus   = "";
String prevSessionStatus  = "";
String prevDeviceState    = "";
String prevMainMessage    = "";
String prevMainSubMessage = "";
bool   dashboardStaticDrawn = false;

unsigned long lastStatusPoll = 0;
const unsigned long STATUS_POLL_INTERVAL_MS = 3000;
unsigned long lastProcessingPoll = 0;
const unsigned long PROCESSING_POLL_INTERVAL_MS = 2000;

int   captureCount = 0;
bool captureCommandPending = false;
int armedLesson = 0, endedLesson = 0, pressedLesson = 0;
ScreenState endedScreen = SCREEN_PROCESSING;
unsigned long completedSince = 0;
String lastStageDetail, lastErrorSummary;

// Button state tracking
bool stableButtonState = HIGH;
bool lastRawButtonState = HIGH;
unsigned long lastDebounceTime = 0;
unsigned long pressStartTime = 0;
bool longPressHandled = false;
bool deviceStatusValid = false;

// =====================================================
// 6a. BLE MOBILE CONTROLLER FOUNDATION (DISABLED EXECUTION GATE)
// =====================================================
// Compile-time execution gate: mobile capture/end-session execution MUST remain
// false in M3B and cannot be enabled remotely through BLE.
static const bool MOBILE_EXECUTION_ENABLED = false;

#if WB_QR2_DIAGNOSTICS
#include "Qr2Health.h"
#else
static const char* BLE_DEVICE_NAME        = "Whiteboard-Retrofit";
static const char* BLE_SERVICE_UUID       = "7b900001-4a7c-4e8e-9b1f-3c8a6d2e1000";
static const char* BLE_CMD_CHAR_UUID      = "7b900002-4a7c-4e8e-9b1f-3c8a6d2e1000";
static const char* BLE_STATUS_CHAR_UUID   = "7b900003-4a7c-4e8e-9b1f-3c8a6d2e1000";

static const uint8_t  BLE_PROTO_VERSION          = 0x01;
static const size_t   BLE_FRAME_HEADER_LEN       = 6;
static const size_t   BLE_MAX_MSG_LEN            = 256;
static const uint8_t  BLE_MAX_FRAG_IDX           = 31;
static const unsigned long BLE_REASSEMBLY_TIMEOUT_MS = 3000;
static const size_t   BLE_CMD_QUEUE_CAP          = 4;
static const size_t   BLE_NOTIFY_QUEUE_CAP       = 8;
static const size_t   BLE_NOTIFY_MAX_LEN         = 224;
static const uint16_t BLE_DEFAULT_ATT_MTU        = 23;
static const uint16_t BLE_MAX_ATT_MTU            = 517;
static const size_t   BLE_TX_FRAME_MAX           = 244;
static const uint16_t BLE_INVALID_CONN_ID        = 0xFFFF;

struct BleMobileCmd {
  uint32_t conn_gen;
  uint16_t corr_id;
  uint16_t len;
  char payload[BLE_MAX_MSG_LEN + 1];
};

struct BleNotifyMsg {
  uint32_t conn_gen;
  uint16_t corr_id;
  uint16_t len;
  char json[BLE_NOTIFY_MAX_LEN];
};

static portMUX_TYPE bleMux = portMUX_INITIALIZER_UNLOCKED;

static BLEServer*         pBleServer     = nullptr;
static BLECharacteristic* pBleCmdChar    = nullptr;
static BLECharacteristic* pBleStatusChar = nullptr;
static BLE2902*           pBle2902       = nullptr;

static volatile bool     bleConnected         = false;
static volatile bool     bleNeedRestartAdv    = false;
static volatile uint16_t blePeerMtu           = BLE_DEFAULT_ATT_MTU;
static uint16_t          bleActiveConnId      = BLE_INVALID_CONN_ID;
static uint32_t          bleConnGen           = 0;

// Bounded fragment reassembly state (owned by bleMux)
static bool          bleReasmActive    = false;
static uint32_t      bleReasmConnGen   = 0;
static uint16_t      bleReasmCorrId    = 0;
static uint16_t      bleReasmTotalLen  = 0;
static uint16_t      bleReasmOffset    = 0;
static uint8_t       bleReasmNextFrag  = 0;
static unsigned long bleReasmStartedAt = 0;
static char          bleReasmBuf[BLE_MAX_MSG_LEN + 1];

// Bounded command & notify ring queues (owned by bleMux)
static BleMobileCmd bleCmdQueue[BLE_CMD_QUEUE_CAP];
static size_t       bleCmdHead  = 0;
static size_t       bleCmdTail  = 0;
static size_t       bleCmdCount = 0;

static BleNotifyMsg bleNotifyQueue[BLE_NOTIFY_QUEUE_CAP];
static size_t       bleNotifyHead         = 0;
static size_t       bleNotifyTail         = 0;
static size_t       bleNotifyCount        = 0;
static uint32_t     bleNotifyDropCount    = 0;
static bool         bleNotifyOverflowFlag = false;

// Bounded outgoing fragmented notification state (owned by bleMux)
static bool         bleTxActive  = false;
static BleNotifyMsg bleTxMsg;
static uint16_t     bleTxOffset  = 0;
static uint8_t      bleTxFragIdx = 0;
static uint16_t     bleTxMtu     = BLE_DEFAULT_ATT_MTU;

static void secureZero(void* ptr, size_t len) {
  volatile uint8_t* p = (volatile uint8_t*)ptr;
  while (len--) {
    *p++ = 0;
  }
}

static void resetReassemblyLocked() {
  bleReasmActive    = false;
  bleReasmConnGen   = 0;
  bleReasmCorrId    = 0;
  bleReasmTotalLen  = 0;
  bleReasmOffset    = 0;
  bleReasmNextFrag  = 0;
  bleReasmStartedAt = 0;
  secureZero(bleReasmBuf, sizeof(bleReasmBuf));
}

static void resetCmdQueueLocked() {
  bleCmdHead  = 0;
  bleCmdTail  = 0;
  bleCmdCount = 0;
  secureZero(bleCmdQueue, sizeof(bleCmdQueue));
}

static void resetOutgoingLocked() {
  bleNotifyHead  = 0;
  bleNotifyTail  = 0;
  bleNotifyCount = 0;
  secureZero(bleNotifyQueue, sizeof(bleNotifyQueue));
  bleTxActive  = false;
  bleTxOffset  = 0;
  bleTxFragIdx = 0;
  bleTxMtu     = BLE_DEFAULT_ATT_MTU;
  secureZero(&bleTxMsg, sizeof(bleTxMsg));
}

static bool enqueueBleNotifyLocked(uint32_t connGen, uint16_t corrId, const char* msg) {
  if (!bleConnected || connGen == 0 || connGen != bleConnGen || !msg) {
    return false;
  }
  if (bleNotifyCount >= BLE_NOTIFY_QUEUE_CAP) {
    bleNotifyDropCount++;
    bleNotifyOverflowFlag = true;
    return false;
  }
  size_t msgLen = strnlen(msg, BLE_NOTIFY_MAX_LEN - 1);
  if (msgLen == 0) {
    return false;
  }
  BleNotifyMsg& slot = bleNotifyQueue[bleNotifyTail];
  slot.conn_gen = connGen;
  slot.corr_id  = corrId;
  slot.len      = (uint16_t)msgLen;
  memcpy(slot.json, msg, msgLen);
  slot.json[msgLen] = '\0';
  bleNotifyTail = (bleNotifyTail + 1) % BLE_NOTIFY_QUEUE_CAP;
  bleNotifyCount++;
  return true;
}

static void enqueueBleNotify(uint32_t connGen, uint16_t corrId, const char* msg) {
  portENTER_CRITICAL(&bleMux);
  enqueueBleNotifyLocked(connGen, corrId, msg);
  portEXIT_CRITICAL(&bleMux);
}

static void formatBleAck(char* out, size_t outSize, uint16_t corrId,
                         const char* kind, const char* status,
                         int code, const char* detail) {
  snprintf(out, outSize,
           "{\"v\":1,\"corr\":%u,\"kind\":\"%s\",\"status\":\"%s\",\"code\":%d,\"detail\":\"%s\"}",
           (unsigned)corrId, kind, status, code, detail);
}

class WhiteboardBleServerCallbacks : public BLEServerCallbacks {
  void onConnect(BLEServer* pServer, esp_ble_gatts_cb_param_t* param) override {
    uint16_t connId = param ? param->connect.conn_id : 0;
    bool rejected = false;
    uint32_t newGen = 0;

    portENTER_CRITICAL(&bleMux);
    if (bleConnected) {
      rejected = true;
    } else {
      bleConnected      = true;
      bleActiveConnId   = connId;
      bleConnGen++;
      if (bleConnGen == 0) bleConnGen = 1;
      newGen            = bleConnGen;
      blePeerMtu        = BLE_DEFAULT_ATT_MTU;
      bleNeedRestartAdv = false;
      resetReassemblyLocked();
      resetCmdQueueLocked();
      resetOutgoingLocked();
    }
    portEXIT_CRITICAL(&bleMux);

    if (rejected) {
      if (pServer && param) {
        pServer->disconnect(connId);
      }
      Serial.printf("[BLE] Rejected extra peer conn_id=%u (single controller policy).\n", (unsigned)connId);
      return;
    }

    if (pBle2902) {
      pBle2902->setNotifications(false);
    }
    Serial.printf("[BLE] Client connected (conn_id=%u, gen=%lu, ATT MTU=23 default).\n",
                  (unsigned)connId, (unsigned long)newGen);
  }

  void onDisconnect(BLEServer* pServer, esp_ble_gatts_cb_param_t* param) override {
    (void)pServer;
    uint16_t connId = param ? param->disconnect.conn_id : BLE_INVALID_CONN_ID;
    bool wasActive = false;

    portENTER_CRITICAL(&bleMux);
    if (bleConnected && param && connId == bleActiveConnId) {
      wasActive         = true;
      bleConnected      = false;
      bleActiveConnId   = BLE_INVALID_CONN_ID;
      bleConnGen++;
      if (bleConnGen == 0) bleConnGen = 1;
      blePeerMtu        = BLE_DEFAULT_ATT_MTU;
      bleNeedRestartAdv = true;
      resetReassemblyLocked();
      resetCmdQueueLocked();
      resetOutgoingLocked();
    }
    portEXIT_CRITICAL(&bleMux);

    if (wasActive) {
      if (pBle2902) {
        pBle2902->setNotifications(false);
      }
      Serial.printf("[BLE] Active client disconnected (conn_id=%u); state cleared.\n", (unsigned)connId);
    } else {
      Serial.printf("[BLE] Ignored disconnect for non-active conn_id=%u.\n", (unsigned)connId);
    }
  }

  void onMtuChanged(BLEServer* pServer, esp_ble_gatts_cb_param_t* param) override {
    (void)pServer;
    if (!param) return;
    uint16_t connId = param->mtu.conn_id;
    uint16_t mtu = (param->mtu.mtu >= BLE_DEFAULT_ATT_MTU)
                     ? param->mtu.mtu
                     : BLE_DEFAULT_ATT_MTU;
    if (mtu > BLE_MAX_ATT_MTU) mtu = BLE_MAX_ATT_MTU;
    bool updated = false;

    portENTER_CRITICAL(&bleMux);
    if (bleConnected && connId == bleActiveConnId) {
      blePeerMtu = mtu;
      updated = true;
    }
    portEXIT_CRITICAL(&bleMux);

    if (updated) {
      Serial.printf("[BLE] Negotiated ATT MTU: %u (conn_id=%u)\n", (unsigned)mtu, (unsigned)connId);
    }
  }
};

class WhiteboardBleCmdCallbacks : public BLECharacteristicCallbacks {
  void onWrite(BLECharacteristic* pChar, esp_ble_gatts_cb_param_t* param) override {
    if (!param) return;
    uint16_t writeConnId = param->write.conn_id;
    uint32_t connGen = 0;
    bool activeConn = false;

    portENTER_CRITICAL(&bleMux);
    if (bleConnected && writeConnId == bleActiveConnId) {
      activeConn = true;
      connGen = bleConnGen;
    }
    portEXIT_CRITICAL(&bleMux);

    if (!activeConn) {
      return;
    }

    uint8_t* data = pChar->getData();
    size_t len = pChar->getLength();
    char ack[BLE_NOTIFY_MAX_LEN];

    if (!data || len < BLE_FRAME_HEADER_LEN + 1) {
      formatBleAck(ack, sizeof(ack), 0, "transport", "bad_frame", 400, "Frame too short");
      enqueueBleNotify(connGen, 0, ack);
      return;
    }

    uint8_t  ver      = data[0];
    uint16_t corrId   = ((uint16_t)data[1] << 8) | (uint16_t)data[2];
    uint8_t  fragIdx  = data[3];
    uint16_t totalLen = ((uint16_t)data[4] << 8) | (uint16_t)data[5];
    size_t   chunkLen = len - BLE_FRAME_HEADER_LEN;

    if (ver != BLE_PROTO_VERSION) {
      formatBleAck(ack, sizeof(ack), corrId, "transport", "unsupported_version", 400, "Unsupported version");
      enqueueBleNotify(connGen, corrId, ack);
      return;
    }
    if (corrId == 0 || fragIdx > BLE_MAX_FRAG_IDX || totalLen == 0 || totalLen > BLE_MAX_MSG_LEN) {
      formatBleAck(ack, sizeof(ack), corrId, "transport", "bad_frame", 400, "Invalid header bounds");
      enqueueBleNotify(connGen, corrId, ack);
      return;
    }

    portENTER_CRITICAL(&bleMux);
    if (!bleConnected || connGen != bleConnGen) {
      portEXIT_CRITICAL(&bleMux);
      return;
    }
    unsigned long now = millis();
    if (bleReasmActive && (now - bleReasmStartedAt > BLE_REASSEMBLY_TIMEOUT_MS)) {
      resetReassemblyLocked();
    }

    if (fragIdx == 0) {
      resetReassemblyLocked();
      bleReasmActive    = true;
      bleReasmConnGen   = connGen;
      bleReasmCorrId    = corrId;
      bleReasmTotalLen  = totalLen;
      bleReasmOffset    = 0;
      bleReasmNextFrag  = 0;
      bleReasmStartedAt = now;
    }

    if (!bleReasmActive || bleReasmConnGen != connGen || corrId != bleReasmCorrId ||
        totalLen != bleReasmTotalLen || fragIdx != bleReasmNextFrag ||
        (bleReasmOffset + chunkLen) > bleReasmTotalLen) {
      resetReassemblyLocked();
      formatBleAck(ack, sizeof(ack), corrId, "transport", "bad_frame", 400, "Fragment sequence/length error");
      enqueueBleNotifyLocked(connGen, corrId, ack);
      portEXIT_CRITICAL(&bleMux);
      return;
    }

    memcpy(bleReasmBuf + bleReasmOffset, data + BLE_FRAME_HEADER_LEN, chunkLen);
    bleReasmOffset += (uint16_t)chunkLen;
    bleReasmNextFrag++;

    if (bleReasmOffset == bleReasmTotalLen) {
      bleReasmBuf[bleReasmTotalLen] = '\0';
      if (bleCmdCount >= BLE_CMD_QUEUE_CAP) {
        resetReassemblyLocked();
        formatBleAck(ack, sizeof(ack), corrId, "transport", "overflow", 429, "Command queue full");
        enqueueBleNotifyLocked(connGen, corrId, ack);
      } else {
        BleMobileCmd& slot = bleCmdQueue[bleCmdTail];
        slot.conn_gen = connGen;
        slot.corr_id  = corrId;
        slot.len      = bleReasmTotalLen;
        memcpy(slot.payload, bleReasmBuf, bleReasmTotalLen + 1);
        bleCmdTail = (bleCmdTail + 1) % BLE_CMD_QUEUE_CAP;
        bleCmdCount++;
        resetReassemblyLocked();
        formatBleAck(ack, sizeof(ack), corrId, "transport", "queued", 202, "Command queued");
        enqueueBleNotifyLocked(connGen, corrId, ack);
      }
    }
    portEXIT_CRITICAL(&bleMux);
  }
};

static void initBleController() {
  BLEDevice::init(BLE_DEVICE_NAME);
  BLEDevice::setMTU(247);
  BLEDevice::setEncryptionLevel(ESP_BLE_SEC_ENCRYPT);

  BLESecurity* pSecurity = new BLESecurity();
  pSecurity->setAuthenticationMode(ESP_LE_AUTH_REQ_SC_BOND);
  pSecurity->setCapability(ESP_IO_CAP_NONE);
  pSecurity->setInitEncryptionKey(ESP_BLE_ENC_KEY_MASK | ESP_BLE_ID_KEY_MASK);
  pSecurity->setRespEncryptionKey(ESP_BLE_ENC_KEY_MASK | ESP_BLE_ID_KEY_MASK);

  pBleServer = BLEDevice::createServer();
  pBleServer->setCallbacks(new WhiteboardBleServerCallbacks());

  BLEService* pService = pBleServer->createService(BLE_SERVICE_UUID);

  pBleCmdChar = pService->createCharacteristic(
      BLE_CMD_CHAR_UUID,
      BLECharacteristic::PROPERTY_WRITE);
  pBleCmdChar->setAccessPermissions(ESP_GATT_PERM_WRITE_ENCRYPTED);
  pBleCmdChar->setCallbacks(new WhiteboardBleCmdCallbacks());

  pBleStatusChar = pService->createCharacteristic(
      BLE_STATUS_CHAR_UUID,
      BLECharacteristic::PROPERTY_READ | BLECharacteristic::PROPERTY_NOTIFY);
  pBleStatusChar->setAccessPermissions(ESP_GATT_PERM_READ_ENCRYPTED);
  pBle2902 = new BLE2902();
  pBleStatusChar->addDescriptor(pBle2902);
  pBleStatusChar->setValue("{\"v\":1,\"kind\":\"diagnostic\",\"mobile_enabled\":false}");

  pService->start();

  BLEAdvertising* pAdv = BLEDevice::getAdvertising();
  pAdv->addServiceUUID(BLE_SERVICE_UUID);
  pAdv->setScanResponse(true);
  pAdv->setMinPreferred(0x06);
  pAdv->setMaxPreferred(0x12);
  BLEDevice::startAdvertising();
  Serial.println("[BLE] Whiteboard Retrofit GATT service advertising.");
}

static bool hasDuplicateJsonKeys(const cJSON* obj) {
  for (const cJSON* a = obj ? obj->child : nullptr; a != nullptr; a = a->next) {
    if (!a->string) continue;
    for (const cJSON* b = a->next; b != nullptr; b = b->next) {
      if (b->string && strcmp(a->string, b->string) == 0) {
        return true;
      }
    }
  }
  return false;
}

static bool isValidTicketFormat(const char* s) {
  if (!s || strlen(s) != 43) return false;
  for (size_t i = 0; i < 43; i++) {
    char c = s[i];
    bool ok = (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
              (c >= '0' && c <= '9') || c == '_' || c == '-';
    if (!ok) return false;
  }
  return true;
}

static bool isValidUuidFormat(const char* s) {
  if (!s || strlen(s) != 36) return false;
  for (size_t i = 0; i < 36; i++) {
    if (i == 8 || i == 13 || i == 18 || i == 23) {
      if (s[i] != '-') return false;
    } else {
      char c = s[i];
      bool hex = (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F');
      if (!hex) return false;
    }
  }
  return true;
}

/*
 * Future M3C/M4 HTTPS Redemption Interface (not invoked while MOBILE_EXECUTION_ENABLED == false):
 *   Endpoint : POST https://<DJANGO_HOST>:<DJANGO_HTTPS_PORT>/api/controller/redeem/
 *   Headers  : Authorization: Board <BOARD_CREDENTIAL>  (separate from DEVICE_TOKEN)
 *              Content-Type: application/json
 *   Body     : {"lesson_id": <int>, "arm_generation": "<uuid>", "action": "capture"|"end", "ticket": "<43-char>"}
 *   Security : NetworkClientSecure with setCACert(ROOT_CA_PEM), hostname/SAN verification,
 *              valid NTP clock, bounded connect/read timeouts, 10-min receipt replay handling.
 *              NEVER use setInsecure() or plain HTTP fallback.
 */
static void handleValidatedMobileCommand(uint32_t connGen, uint16_t corrId, const char* action,
                                         int lessonIdVal, const char* armGen,
                                         const char* ticket) {
  (void)lessonIdVal;
  (void)armGen;
  (void)ticket;
  char ack[BLE_NOTIFY_MAX_LEN];
  if (!MOBILE_EXECUTION_ENABLED) {
    formatBleAck(ack, sizeof(ack), corrId, "exec", "disabled", 403,
                 "Mobile lesson execution is disabled");
    enqueueBleNotify(connGen, corrId, ack);
    Serial.printf("[BLE] Rejected '%s' (corr=%u): mobile execution disabled.\n", action, (unsigned)corrId);
    return;
  }
}

static bool isCurrentBleGen(uint32_t connGen) {
  bool ok = false;
  portENTER_CRITICAL(&bleMux);
  ok = (bleConnected && connGen != 0 && connGen == bleConnGen);
  portEXIT_CRITICAL(&bleMux);
  return ok;
}

// Explicit opt-in for this physically controlled prototype, not a fallback.
#define WB_PROTOTYPE_NVS 1
#include "BoardIdentity.h"

static void processMobileCommand(BleMobileCmd& cmd) {
  if (!isCurrentBleGen(cmd.conn_gen)) {
    return;
  }
  char ack[BLE_NOTIFY_MAX_LEN];
  cJSON* root = cJSON_ParseWithLength(cmd.payload, cmd.len);
  if (!root || !cJSON_IsObject(root) || hasDuplicateJsonKeys(root)) {
    cJSON_Delete(root);
    formatBleAck(ack, sizeof(ack), cmd.corr_id, "exec", "invalid", 400, "Malformed or duplicate JSON");
    enqueueBleNotify(cmd.conn_gen, cmd.corr_id, ack);
    return;
  }

  const cJSON* actionItem = cJSON_GetObjectItemCaseSensitive(root, "action");
  if (!cJSON_IsString(actionItem) || !actionItem->valuestring) {
    cJSON_Delete(root);
    formatBleAck(ack, sizeof(ack), cmd.corr_id, "exec", "invalid", 400, "Missing action");
    enqueueBleNotify(cmd.conn_gen, cmd.corr_id, ack);
    return;
  }

  const char* action = actionItem->valuestring;
  if (strcmp(action, "identify") == 0) {
    cJSON_Delete(root);
    Identity::begin(cmd);
    return;
  }
  if (strcmp(action, "ping") == 0) {
    snprintf(ack, sizeof(ack),
             "{\"v\":1,\"corr\":%u,\"kind\":\"diagnostic\",\"status\":\"pong\",\"mobile_enabled\":false,\"wifi\":%s,\"server\":%s,\"screen\":%d}",
             (unsigned)cmd.corr_id,
             wifiConnected ? "true" : "false",
             serverReachable ? "true" : "false",
             (int)currentScreen);
    cJSON_Delete(root);
    enqueueBleNotify(cmd.conn_gen, cmd.corr_id, ack);
    return;
  }

  if (strcmp(action, "capture") != 0 && strcmp(action, "end") != 0) {
    cJSON_Delete(root);
    formatBleAck(ack, sizeof(ack), cmd.corr_id, "exec", "invalid", 400, "Unsupported action");
    enqueueBleNotify(cmd.conn_gen, cmd.corr_id, ack);
    return;
  }

  const cJSON* lessonItem = cJSON_GetObjectItemCaseSensitive(root, "lesson_id");
  const cJSON* genItem    = cJSON_GetObjectItemCaseSensitive(root, "arm_generation");
  const cJSON* ticketItem = cJSON_GetObjectItemCaseSensitive(root, "ticket");

  bool validLesson = cJSON_IsNumber(lessonItem) && lessonItem->valueint > 0 &&
                     lessonItem->valuedouble == (double)lessonItem->valueint;
  bool validGen    = cJSON_IsString(genItem) && isValidUuidFormat(genItem->valuestring);
  bool validTicket = cJSON_IsString(ticketItem) && isValidTicketFormat(ticketItem->valuestring);

  if (!validLesson || !validGen || !validTicket) {
    if (cJSON_IsString(ticketItem) && ticketItem->valuestring) {
      secureZero(ticketItem->valuestring, strlen(ticketItem->valuestring));
    }
    cJSON_Delete(root);
    formatBleAck(ack, sizeof(ack), cmd.corr_id, "exec", "invalid", 400, "Invalid command fields");
    enqueueBleNotify(cmd.conn_gen, cmd.corr_id, ack);
    return;
  }

  handleValidatedMobileCommand(cmd.conn_gen, cmd.corr_id, action, lessonItem->valueint,
                               genItem->valuestring, ticketItem->valuestring);

  secureZero(ticketItem->valuestring, strlen(ticketItem->valuestring));
  cJSON_Delete(root);
}

static void maintainBle() {
  // Expire stale fragment reassembly even if no new fragments arrive
  bool overflowLogged = false;
  uint32_t totalDrops = 0;
  portENTER_CRITICAL(&bleMux);
  if (bleReasmActive && (millis() - bleReasmStartedAt > BLE_REASSEMBLY_TIMEOUT_MS)) {
    uint32_t timedOutGen  = bleReasmConnGen;
    uint16_t timedOutCorr = bleReasmCorrId;
    resetReassemblyLocked();
    char ack[BLE_NOTIFY_MAX_LEN];
    formatBleAck(ack, sizeof(ack), timedOutCorr, "transport", "timeout", 408, "Reassembly timeout");
    enqueueBleNotifyLocked(timedOutGen, timedOutCorr, ack);
  }
  if (bleNotifyOverflowFlag) {
    bleNotifyOverflowFlag = false;
    overflowLogged = true;
    totalDrops = bleNotifyDropCount;
  }
  portEXIT_CRITICAL(&bleMux);
  if (overflowLogged) {
    Serial.printf("[BLE] Notify queue full; dropped response(s), total_drops=%lu\n",
                  (unsigned long)totalDrops);
  }

  // Drain at most one queued mobile command per loop iteration
  BleMobileCmd cmd;
  bool hasCmd = false;
  portENTER_CRITICAL(&bleMux);
  if (bleCmdCount > 0) {
    cmd = bleCmdQueue[bleCmdHead];
    secureZero(&bleCmdQueue[bleCmdHead], sizeof(BleMobileCmd));
    bleCmdHead = (bleCmdHead + 1) % BLE_CMD_QUEUE_CAP;
    bleCmdCount--;
    hasCmd = (bleConnected && cmd.conn_gen != 0 && cmd.conn_gen == bleConnGen);
  }
  portEXIT_CRITICAL(&bleMux);

  if (hasCmd) {
    processMobileCommand(cmd);
  }
  secureZero(&cmd, sizeof(cmd));

  // Send at most one framed notification fragment per loop iteration,
  // targeted directly to the verified active conn_id before advertising restarts.
  if (pBleServer && pBleStatusChar && pBle2902 && pBle2902->getNotifications()) {
    uint8_t frame[BLE_TX_FRAME_MAX];
    size_t frameLen = 0;
    uint16_t targetConnId = BLE_INVALID_CONN_ID;
    bool abortedMtu = false;
    uint16_t abortedCorr = 0;

    portENTER_CRITICAL(&bleMux);
    if (bleConnected && bleActiveConnId != BLE_INVALID_CONN_ID && bleConnGen != 0) {
      if (!bleTxActive && bleNotifyCount > 0) {
        bleTxMsg = bleNotifyQueue[bleNotifyHead];
        secureZero(&bleNotifyQueue[bleNotifyHead], sizeof(BleNotifyMsg));
        bleNotifyHead = (bleNotifyHead + 1) % BLE_NOTIFY_QUEUE_CAP;
        bleNotifyCount--;
        if (bleTxMsg.conn_gen == bleConnGen) {
          bleTxActive  = true;
          bleTxOffset  = 0;
          bleTxFragIdx = 0;
          bleTxMtu     = blePeerMtu;
        } else {
          secureZero(&bleTxMsg, sizeof(bleTxMsg));
        }
      }

      if (bleTxActive) {
        if (bleTxMsg.conn_gen != bleConnGen) {
          bleTxActive = false;
          bleTxOffset = 0;
          bleTxFragIdx = 0;
          secureZero(&bleTxMsg, sizeof(bleTxMsg));
        } else if (blePeerMtu != bleTxMtu) {
          abortedMtu = true;
          abortedCorr = bleTxMsg.corr_id;
          bleTxActive = false;
          bleTxOffset = 0;
          bleTxFragIdx = 0;
          secureZero(&bleTxMsg, sizeof(bleTxMsg));
        } else {
          size_t maxAttPayload = (bleTxMtu > 3) ? (size_t)(bleTxMtu - 3) : 0;
          if (maxAttPayload > BLE_TX_FRAME_MAX) maxAttPayload = BLE_TX_FRAME_MAX;
          size_t maxData = (maxAttPayload > BLE_FRAME_HEADER_LEN)
                             ? (maxAttPayload - BLE_FRAME_HEADER_LEN)
                             : 0;
          if (maxData == 0 || bleTxOffset >= bleTxMsg.len || bleTxFragIdx > BLE_MAX_FRAG_IDX) {
            bleTxActive = false;
            secureZero(&bleTxMsg, sizeof(bleTxMsg));
          } else {
            size_t rem = bleTxMsg.len - bleTxOffset;
            size_t chunk = (rem < maxData) ? rem : maxData;
            frame[0] = BLE_PROTO_VERSION;
            frame[1] = (uint8_t)((bleTxMsg.corr_id >> 8) & 0xFF);
            frame[2] = (uint8_t)(bleTxMsg.corr_id & 0xFF);
            frame[3] = bleTxFragIdx;
            frame[4] = (uint8_t)((bleTxMsg.len >> 8) & 0xFF);
            frame[5] = (uint8_t)(bleTxMsg.len & 0xFF);
            memcpy(frame + BLE_FRAME_HEADER_LEN, bleTxMsg.json + bleTxOffset, chunk);
            frameLen = BLE_FRAME_HEADER_LEN + chunk;
            targetConnId = bleActiveConnId;
            bleTxOffset += (uint16_t)chunk;
            bleTxFragIdx++;
            if (bleTxOffset >= bleTxMsg.len) {
              bleTxActive = false;
              bleTxOffset = 0;
              bleTxFragIdx = 0;
              secureZero(&bleTxMsg, sizeof(bleTxMsg));
            }
          }
        }
      }
    }
    portEXIT_CRITICAL(&bleMux);

    if (abortedMtu) {
      Serial.printf("[BLE] Aborted fragmented notify (corr=%u): MTU changed mid-response.\n",
                    (unsigned)abortedCorr);
    } else if (frameLen > 0 && targetConnId != BLE_INVALID_CONN_ID) {
      // Advertising is only restarted below after notify() completes, so no
      // new peer can connect between releasing bleMux and pBleStatusChar->notify().
      pBleStatusChar->setValue(frame, frameLen);
      pBleStatusChar->notify();
    }
  }

  // Restart advertising ONLY after any active command/notify work on this loop
  // iteration has completed, preventing a new peer from racing with a send.
  bool doRestartAdv = false;
  portENTER_CRITICAL(&bleMux);
  if (bleNeedRestartAdv && !bleConnected) {
    bleNeedRestartAdv = false;
    doRestartAdv = true;
  }
  portEXIT_CRITICAL(&bleMux);
  if (doRestartAdv) {
    // The next encrypted peer reads this value before subscribing. Do not
    // carry the previous connection's last receipt fragment into that read.
    pBleStatusChar->setValue("{\"v\":1,\"kind\":\"diagnostic\",\"mobile_enabled\":false}");
    BLEDevice::startAdvertising();
    Serial.println("[BLE] Advertising restarted.");
  }
}
#endif  // WB_QR2_DIAGNOSTICS

// =====================================================
// 6b. WI-FI CONNECTION STATE MACHINE (non-blocking, event-driven)
// =====================================================

enum WifiConnState {
  WIFI_STATE_IDLE,
  WIFI_STATE_CONNECTING,
  WIFI_STATE_CONNECTED,
  WIFI_STATE_FAILED
};

WifiConnState wifiState = WIFI_STATE_IDLE;
unsigned long wifiAttemptStart = 0;
unsigned long wifiRetryAt = 0;
const unsigned long WIFI_CONNECT_TIMEOUT_MS = 15000;
const unsigned long WIFI_RETRY_INTERVAL_MS  = 10000;

int activeWifiIndex = 0;
int wifiFailedAttempts = 0;

volatile bool     wifiGotIp        = false;
volatile bool     wifiDisconnected = false;
volatile bool     wifiStaStarted   = false;
volatile uint8_t  wifiLastReason   = 0;

static bool hasFallbackWifi() {
  return (WIFI_SSID_FALLBACK != nullptr && WIFI_SSID_FALLBACK[0] != '\0');
}

static const char* getActiveWifiSsid() {
  if (activeWifiIndex == 1 && hasFallbackWifi()) {
    return WIFI_SSID_FALLBACK;
  }
  return WIFI_SSID;
}

static const char* getActiveWifiPassword() {
  if (activeWifiIndex == 1 && hasFallbackWifi()) {
    return WIFI_PASSWORD_FALLBACK;
  }
  return WIFI_PASSWORD;
}

static void switchWifiNetwork() {
  if (!hasFallbackWifi()) {
    activeWifiIndex = 0;
    return;
  }
  activeWifiIndex = (activeWifiIndex == 0) ? 1 : 0;
  Serial.printf("[WiFi] Switching target SSID to: %s\n", getActiveWifiSsid());
}

static bool hasFallbackHost() {
  return (DJANGO_HOST_FALLBACK != nullptr && DJANGO_HOST_FALLBACK[0] != '\0');
}

static const char* getActiveDjangoHost() {
  if (activeWifiIndex == 1 && hasFallbackHost()) {
    return DJANGO_HOST_FALLBACK;
  }
  if (activeHostIndex == 1 && hasFallbackHost()) {
    return DJANGO_HOST_FALLBACK;
  }
  return DJANGO_HOST;
}

static void switchDjangoHost() {
  if (!hasFallbackHost()) {
    activeHostIndex = 0;
    return;
  }
  activeHostIndex = (activeHostIndex == 0) ? 1 : 0;
  Serial.printf("[HTTP] Switching Django host to: %s\n", getActiveDjangoHost());
}

static void applyIpConfigForActiveWifi() {
  // Use the connected network's subnet and gateway on both Wi-Fi networks.
  if (!WiFi.config(INADDR_NONE, INADDR_NONE, INADDR_NONE)) {
    Serial.println("[WiFi] DHCP configuration failed.");
  }
}

static const char* wifiReasonText(uint8_t reason) {
  switch (reason) {
    case 1:   return "UNSPECIFIED";
    case 2:   return "AUTH_EXPIRE";
    case 3:   return "AUTH_LEAVE";
    case 4:   return "ASSOC_EXPIRE";
    case 5:   return "ASSOC_TOOMANY";
    case 6:   return "NOT_AUTHED";
    case 7:   return "NOT_ASSOCED";
    case 8:   return "NO_AP_FOUND";
    case 9:   return "AUTH_FAIL";
    case 10:  return "ASSOC_FAIL";
    case 11:  return "HANDSHAKE_TIMEOUT";
    case 13:  return "BEACON_TIMEOUT";
    case 15:  return "NO_AP_FOUND";
    case 201: return "NO_AP_FOUND";
    case 202: return "AUTH_FAIL";
    case 203: return "ASSOC_FAIL";
    case 204: return "HANDSHAKE_TIMEOUT";
    case 205: return "CONNECTION_FAIL";
    default:  return "UNKNOWN";
  }
}

static void onWifiEvent(arduino_event_t *event) {
  if (!event) return;
  switch (event->event_id) {
    case ARDUINO_EVENT_WIFI_STA_START:
      wifiStaStarted = true;
      Serial.println("[WiFi] STA started (driver connecting).");
      break;
    case ARDUINO_EVENT_WIFI_STA_CONNECTED:
      Serial.println("[WiFi] STA associated with AP (link up).");
      break;
    case ARDUINO_EVENT_WIFI_STA_GOT_IP:
      wifiGotIp = true;
      Serial.print("[WiFi] GOT_IP: ");
      Serial.println(WiFi.localIP());
      break;
    case ARDUINO_EVENT_WIFI_STA_DISCONNECTED: {
      Identity::networkChanged.store(true);
      Identity::syncedAt.store(0);
      wifiLastReason = event->event_info.wifi_sta_disconnected.reason;
      wifiDisconnected = true;
      wifiGotIp = false;
      wifiConnected = false;
      serverReachable = false;
      Serial.print("[WiFi] DISCONNECTED reason=");
      Serial.print((unsigned int)wifiLastReason);
      Serial.print(" (");
      Serial.print(wifiReasonText(wifiLastReason));
      Serial.println(")");
      break;
    }
    default:
      break;
  }
}

// =====================================================
// 7. HELPER: TEXT CENTERING & SCALING
// =====================================================

static int centeredX(const char* str, uint8_t size, int boxLeft, int boxWidth) {
  int16_t x1, y1;
  uint16_t w, h;
  tft.setTextSize(size);
  tft.getTextBounds(str, 0, 0, &x1, &y1, &w, &h);
  int x = boxLeft + (boxWidth - (int)w) / 2;
  return (x < boxLeft + 4) ? (boxLeft + 4) : x;
}

static uint8_t fitHeadlineSize(const String& msg, int maxWidth) {
  if (msg.length() <= 11) {
    int16_t x1, y1;
    uint16_t w, h;
    tft.setTextSize(3);
    tft.getTextBounds(msg.c_str(), 0, 0, &x1, &y1, &w, &h);
    if ((int)w <= maxWidth) return 3;
  }
  return 2;
}

// =====================================================
// 8. DASHBOARD DRAWING (persistent 320x240 layout)
// =====================================================

static void drawDashboardStatic() {
  tft.fillScreen(COLOR_BG);

  tft.fillRect(4, 4, 312, 30, COLOR_PANEL);
  tft.drawRoundRect(4, 4, 312, 30, 4, COLOR_BORDER);

  tft.setCursor(12, 12);
  tft.setTextSize(2);
  tft.setTextColor(COLOR_CYAN, COLOR_PANEL);
  tft.print("SMARTBOARD");

  tft.fillRect(4, 40, 312, 84, COLOR_PANEL);
  tft.drawRoundRect(4, 40, 312, 84, 4, COLOR_BORDER);
  tft.drawFastHLine(6, 82, 308, COLOR_BORDER);
  tft.drawFastVLine(160, 42, 80, COLOR_BORDER);

  const char* cellLabels[4] = { "WI-FI", "SERVER", "SESSION", "DEVICE" };
  const int cellX[4] = { 12, 168, 12, 168 };
  const int cellY[4] = { 46, 46, 88, 88 };

  for (int i = 0; i < 4; i++) {
    tft.setCursor(cellX[i], cellY[i]);
    tft.setTextSize(1);
    tft.setTextColor(COLOR_GRAY, COLOR_PANEL);
    tft.print(cellLabels[i]);
  }

  tft.fillRect(4, 130, 312, 106, COLOR_PANEL);
  tft.drawRoundRect(4, 130, 312, 106, 4, COLOR_BORDER);
  tft.drawFastHLine(16, 194, 288, COLOR_BORDER);

  prevHeaderBadge    = "";
  prevWifiStatus     = "";
  prevServerStatus   = "";
  prevSessionStatus  = "";
  prevDeviceState    = "";
  prevMainMessage    = "";
  prevMainSubMessage = "";
  dashboardStaticDrawn = true;
}

static void drawCellValue(int cellIdx, const String& value, uint16_t color) {
  const int valX[4] = { 12, 168, 12, 168 };
  const int valY[4] = { 60, 60, 102, 102 };
  const int valW[4] = { 142, 142, 142, 142 };

  tft.fillRect(valX[cellIdx], valY[cellIdx], valW[cellIdx], 16, COLOR_PANEL);
  tft.setCursor(valX[cellIdx], valY[cellIdx]);
  tft.setTextSize(2);
  tft.setTextColor(color, COLOR_PANEL);

  String shown = value;
  if (shown.length() > 11) {
    shown = shown.substring(0, 11);
  }
  tft.print(shown);
}

// =====================================================
// 9. STATE SYNC & RENDERER
// =====================================================

static void syncDashboardFromState() {
  dashWifiStatus = wifiConnected ? "Connected" : "Offline";

  if (!wifiConnected) {
    dashServerStatus = "Offline";
  } else if (serverAuthFailed || currentScreen == SCREEN_AUTH_FAILED) {
    dashServerStatus = "Auth Err";
  } else if (currentScreen == SCREEN_SERVER_ERROR) {
    dashServerStatus = "5xx Err";
  } else if (!serverReachable || currentScreen == SCREEN_SERVER_OFFLINE) {
    dashServerStatus = "Unreach";
  } else {
    dashServerStatus = "Online";
  }

  switch (currentScreen) {
    case SCREEN_BOOT:
      dashDeviceState    = "Boot";
      dashSessionStatus  = "Init";
      dashMainMessage    = "BOOTING";
      dashMainSubMessage = "Initializing display and Wi-Fi...";
      break;

    case SCREEN_NO_WIFI:
      dashDeviceState    = "No Wi-Fi";
      dashSessionStatus  = "--";
      dashMainMessage    = "NO WI-FI";
      dashMainSubMessage = String("Trying ") + getActiveWifiSsid() + "...";
      break;

    case SCREEN_SERVER_OFFLINE:
      dashDeviceState    = "Srv Down";
      dashSessionStatus  = "--";
      dashMainMessage    = "SERVER OFFLINE";
      dashMainSubMessage = String("Host ") + getActiveDjangoHost() + " unreachable";
      break;

    case SCREEN_SERVER_ERROR:
      dashDeviceState    = "Srv Err";
      dashSessionStatus  = "--";
      dashMainMessage    = "SERVER ERROR";
      dashMainSubMessage = "Backend returned 5xx error";
      break;

    case SCREEN_AUTH_FAILED:
      dashDeviceState    = "Auth Err";
      dashSessionStatus  = "--";
      dashMainMessage    = "AUTH FAILED";
      dashMainSubMessage = "Check DEVICE_TOKEN in secrets.h";
      break;

    case SCREEN_NO_SESSION:
      dashDeviceState    = "Idle";
      dashSessionStatus  = "None";
      dashMainMessage    = "NO SESSION";
      dashMainSubMessage = "Waiting for teacher to arm a lesson";
      break;

    case SCREEN_NO_BROWSER:
      dashDeviceState    = "No View";
      dashSessionStatus  = "Active";
      dashMainMessage    = "NO BROWSER";
      dashMainSubMessage = "Short: capture | Long: end session";
      break;

    case SCREEN_CAPTURE_SENT:
      dashDeviceState    = "Queued";
      dashSessionStatus  = "Active";
      dashMainMessage    = "CAPTURE SENT";
      dashMainSubMessage = "Waiting for capture completion...";
      break;

    case SCREEN_ENDING:
      dashDeviceState    = "Ending";
      dashSessionStatus  = "Closing";
      dashMainMessage    = "ENDING...";
      dashMainSubMessage = "Sending end-session request";
      break;

    case SCREEN_PROCESSING:
      dashDeviceState    = "Busy";
      dashSessionStatus  = "OCR/PDF";
      dashMainMessage    = "PROCESSING";
      dashMainSubMessage = (lastStageDetail.length() > 0)
                             ? lastStageDetail
                             : "Checking ended lesson status...";
      break;

    case SCREEN_RETRYING:
      dashDeviceState    = "Retry";
      dashSessionStatus  = "Queue";
      dashMainMessage    = "RETRYING";
      dashMainSubMessage = "Re-queuing failed processing...";
      break;

    case SCREEN_REVIEW:
      dashDeviceState = "Review";
      dashSessionStatus = "Ended";
      dashMainMessage = "AWAITING REVIEW";
      dashMainSubMessage = "Teacher review / final PDF pending";
      break;

    case SCREEN_DONE:
      dashDeviceState    = "Done";
      dashSessionStatus  = "Complete";
      dashMainMessage    = "COMPLETED";
      dashMainSubMessage = "PDF ready in archive";
      break;

    case SCREEN_FAILED:
      dashDeviceState    = "Failed";
      dashSessionStatus  = "Error";
      dashMainMessage    = "FAILED";
      dashMainSubMessage = (lastErrorSummary.length() > 0)
                             ? lastErrorSummary
                             : "Check website for details";
      break;

    case SCREEN_READY:
    default:
      dashDeviceState    = "Ready";
      dashSessionStatus  = (captureCount > 0) ? ("Cap:" + String(captureCount)) : "Ready";
      dashMainMessage    = "READY";
      dashMainSubMessage = "Short: capture | Long: end session";
      break;
  }
#if !WB_QR2_DIAGNOSTICS
  Identity::overlay();
#endif
}

static void updateDashboard() {
  if (!dashboardStaticDrawn) {
    drawDashboardStatic();
  }

  if (dashDeviceState != prevHeaderBadge) {
    tft.fillRect(196, 8, 114, 22, COLOR_PANEL);
    uint16_t badgeColor = COLOR_YELLOW;
    if (dashDeviceState == "Ready") badgeColor = COLOR_GREEN;
    else if (!wifiConnected || dashDeviceState == "Auth Err" || dashDeviceState == "Failed") badgeColor = COLOR_RED;
    else if (dashDeviceState == "Busy" || dashDeviceState == "Queued" || dashDeviceState == "Ending") badgeColor = COLOR_CYAN;

    tft.setCursor(200, 12);
    tft.setTextSize(2);
    tft.setTextColor(badgeColor, COLOR_PANEL);
    String badge = dashDeviceState;
    if (badge.length() > 9) badge = badge.substring(0, 9);
    tft.print(badge);
    prevHeaderBadge = dashDeviceState;
  }

  if (dashWifiStatus != prevWifiStatus) {
    drawCellValue(0, dashWifiStatus, wifiConnected ? COLOR_GREEN : COLOR_RED);
    prevWifiStatus = dashWifiStatus;
  }

  if (dashServerStatus != prevServerStatus) {
    uint16_t sColor = COLOR_GRAY;
    if (dashServerStatus == "Online") sColor = COLOR_GREEN;
    else if (dashServerStatus == "5xx Err") sColor = COLOR_AMBER;
    else if (dashServerStatus == "Offline" || dashServerStatus == "Unreach" || dashServerStatus == "Auth Err") sColor = COLOR_RED;
    drawCellValue(1, dashServerStatus, sColor);
    prevServerStatus = dashServerStatus;
  }

  if (dashSessionStatus != prevSessionStatus) {
    drawCellValue(2, dashSessionStatus, COLOR_CYAN);
    prevSessionStatus = dashSessionStatus;
  }

  if (dashDeviceState != prevDeviceState) {
    drawCellValue(3, dashDeviceState, COLOR_YELLOW);
    prevDeviceState = dashDeviceState;
  }

  if (dashMainMessage != prevMainMessage) {
    tft.fillRect(10, 138, 300, 48, COLOR_PANEL);
    uint8_t sz = fitHeadlineSize(dashMainMessage, 292);
    int x = centeredX(dashMainMessage.c_str(), sz, 10, 300);
    int y = (sz == 3) ? 150 : 154;
    tft.setCursor(x, y);
    tft.setTextSize(sz);
    tft.setTextColor(COLOR_WHITE, COLOR_PANEL);
    tft.print(dashMainMessage);
    prevMainMessage = dashMainMessage;
  }

  if (dashMainSubMessage != prevMainSubMessage) {
    tft.fillRect(10, 198, 300, 32, COLOR_PANEL);
    tft.setCursor(14, 208);
    tft.setTextSize(1);
    tft.setTextColor(COLOR_GRAY, COLOR_PANEL);
    String sub = dashMainSubMessage;
    if (sub.length() > 46) sub = sub.substring(0, 46);
    tft.print(sub);
    prevMainSubMessage = dashMainSubMessage;
  }
}

// =====================================================
// 10. NETWORK MONITORING (non-blocking)
// =====================================================

static const char* wifiAuthText(wifi_auth_mode_t auth) {
  switch (auth) {
    case WIFI_AUTH_OPEN:            return "OPEN";
    case WIFI_AUTH_WEP:             return "WEP";
    case WIFI_AUTH_WPA_PSK:         return "WPA_PSK";
    case WIFI_AUTH_WPA2_PSK:        return "WPA2_PSK";
    case WIFI_AUTH_WPA_WPA2_PSK:    return "WPA_WPA2_PSK";
    case WIFI_AUTH_WPA2_ENTERPRISE: return "WPA2_ENTERPRISE";
    case WIFI_AUTH_WPA3_PSK:        return "WPA3_PSK";
    case WIFI_AUTH_WPA2_WPA3_PSK:   return "WPA2_WPA3_PSK";
    default:                        return "UNKNOWN";
  }
}

static void scanWifiNetworks() {
  Serial.println("[WiFi] Scanning for 2.4 GHz networks...");
  int n = WiFi.scanNetworks();
  if (n <= 0) {
    Serial.println("[WiFi] Scan found no networks (none in range, or scan failed).");
    return;
  }
  Serial.printf("[WiFi] Detected %d network(s):\n", n);
  bool primaryFound = false;
  bool fallbackFound = false;
  for (int i = 0; i < n; i++) {
    String ssid    = WiFi.SSID(i);
    int32_t rssi   = WiFi.RSSI(i);
    int32_t channel = WiFi.channel(i);
    wifi_auth_mode_t auth = WiFi.encryptionType(i);
    Serial.printf("  %d) \"%s\"  RSSI=%d dBm  ch=%d  auth=%s\n",
                  i + 1, ssid.c_str(), (int)rssi, (int)channel, wifiAuthText(auth));
    if (ssid == WIFI_SSID) primaryFound = true;
    if (hasFallbackWifi() && ssid == WIFI_SSID_FALLBACK) fallbackFound = true;
  }
  WiFi.scanDelete();

  Serial.printf("[WiFi] Primary SSID \"%s\": %s\n",
                WIFI_SSID, primaryFound ? "FOUND" : "NOT FOUND");
  if (hasFallbackWifi()) {
    Serial.printf("[WiFi] Fallback SSID \"%s\": %s\n",
                  WIFI_SSID_FALLBACK, fallbackFound ? "FOUND" : "NOT FOUND");
  }
}

static void wifiBeginAttempt() {
#if WB_QR2_DIAGNOSTICS
  // Do not carry a host override or failed polls across Wi-Fi associations.
  activeHostIndex = 0;
  serverFailureCount = 0;
#endif
  wifiGotIp = false;
  wifiDisconnected = false;
  wifiStaStarted = false;
  wifiLastReason = 0;

  applyIpConfigForActiveWifi();

  const char* ssid = getActiveWifiSsid();
  const char* pass = getActiveWifiPassword();
  Serial.printf("Starting Wi-Fi attempt to \"%s\"...\n", ssid);

  WiFi.begin(ssid, pass);
  wifiState = WIFI_STATE_CONNECTING;
  wifiAttemptStart = millis();
}

static void maintainWiFi() {
  switch (wifiState) {
    case WIFI_STATE_CONNECTING:
      if (wifiGotIp) {
        wifiState = WIFI_STATE_CONNECTED;
        wifiConnected = true;
        wifiFailedAttempts = 0;
        Serial.println("Wi-Fi connected.");
        Serial.print("ESP32 IP: ");
        Serial.println(WiFi.localIP());
        Serial.print("Gateway:  ");
        Serial.println(WiFi.gatewayIP());
      } else if (wifiDisconnected) {
        wifiDisconnected = false;
        wifiConnected = false;
        wifiFailedAttempts++;
        if (wifiFailedAttempts >= 2) {
          switchWifiNetwork();
          wifiFailedAttempts = 0;
        }
        wifiState = WIFI_STATE_FAILED;
        wifiRetryAt = millis() + WIFI_RETRY_INTERVAL_MS;
      } else if (millis() - wifiAttemptStart >= WIFI_CONNECT_TIMEOUT_MS) {
        Serial.println("Wi-Fi connection timeout; stopping driver.");
        WiFi.disconnect();
        wifiConnected = false;
        wifiFailedAttempts++;
        if (wifiFailedAttempts >= 2) {
          switchWifiNetwork();
          wifiFailedAttempts = 0;
        }
        wifiState = WIFI_STATE_FAILED;
        wifiRetryAt = millis() + WIFI_RETRY_INTERVAL_MS;
      }
      break;

    case WIFI_STATE_FAILED:
      if (int32_t(millis() - wifiRetryAt) >= 0) {
        Serial.println("Retrying Wi-Fi connection...");
        wifiBeginAttempt();
      }
      break;

    case WIFI_STATE_CONNECTED:
      if (!wifiConnected) {
        serverReachable = false;
        serverAuthFailed = false;
        serverFailureCount = 0;
        wifiState = WIFI_STATE_FAILED;
        wifiRetryAt = millis() + WIFI_RETRY_INTERVAL_MS;
      }
      break;

    case WIFI_STATE_IDLE:
    default:
      break;
  }
}

static String buildApiUrl(const char* endpoint) {
  return "http://" + String(getActiveDjangoHost()) + ":" + String(DJANGO_PORT) +
         String(API_BASE_PATH) + String(endpoint);
}

static const cJSON* field(const cJSON* body, const char* key) {
  return cJSON_GetObjectItemCaseSensitive(body, key);
}

static String textField(const cJSON* body, const char* key) {
  const cJSON* value = field(body, key);
  return cJSON_IsString(value) ? String(value->valuestring) : String();
}

static int lessonId(const cJSON* body) {
  const cJSON* id = field(body, "session_id");
  return cJSON_IsNumber(id) && id->valueint > 0 && id->valuedouble == id->valueint ? id->valueint : 0;
}

static int readStatus(const String& url, cJSON*& body) {
  HTTPClient http;
  if (!http.begin(url)) return -1;
  http.addHeader("Authorization", String("Token ") + DEVICE_TOKEN);
  http.setConnectTimeout(2000);
  http.setTimeout(2500);
  int status = http.GET();
  if (status == 200) body = cJSON_Parse(http.getString().c_str());
  http.end();
  return status;
}

static bool applyDeviceStatus(const cJSON* body) {
  const cJSON* armed = field(body, "armed");
  if (!cJSON_IsBool(armed)) return false;
  if (cJSON_IsTrue(armed) && textField(body, "session_status") == "capturing") {
    int id = lessonId(body);
    const cJSON* pending = field(body, "unresolved_command");
    if (!id || !cJSON_IsBool(pending)) return false;
    if (id != armedLesson) pressedLesson = 0;
    armedLesson = id;
    endedLesson = 0;
    captureCommandPending = cJSON_IsTrue(pending);
    const cJSON* count = field(body, "capture_count");
    captureCount = cJSON_IsNumber(count) ? count->valueint : 0;
    currentScreen = captureCommandPending ? SCREEN_CAPTURE_SENT : SCREEN_READY;
  } else {
    armedLesson = pressedLesson = 0;
    captureCommandPending = false;
    currentScreen = endedLesson ? endedScreen : SCREEN_NO_SESSION;
  }
  return true;
}

#if WB_QR2_DIAGNOSTICS
static void schedulePrimaryRetry() {
  // Fail closed before requesting disconnect; the driver event is asynchronous.
  Identity::cancelled.store(true);
  Identity::networkChanged.store(true);
  Identity::syncedAt.store(0);
  deviceStatusValid = false;
  pressedLesson = 0;
  wifiConnected = false;
  wifiGotIp = false;
  activeWifiIndex = activeHostIndex = 0;
  wifiFailedAttempts = serverFailureCount = 0;
  wifiState = WIFI_STATE_FAILED;
  wifiRetryAt = millis() + WIFI_RETRY_INTERVAL_MS;
  WiFi.disconnect(false, false, 0);  // No wait, no credential erasure.
}
#endif

static void pollDeviceStatus() {
  cJSON* body = nullptr;
  int status = readStatus(buildApiUrl("/device/status/"), body);
  deviceStatusValid = status == 200 && applyDeviceStatus(body);
  cJSON_Delete(body);
  serverReachable = status > 0;
  serverAuthFailed = status == 401 || status == 403;
  if (deviceStatusValid) {
    serverFailureCount = 0;
    return;
  }
  pressedLesson = 0;
  currentScreen = serverAuthFailed ? SCREEN_AUTH_FAILED :
      (serverReachable ? SCREEN_SERVER_ERROR : SCREEN_SERVER_OFFLINE);
#if WB_QR2_DIAGNOSTICS
  // An HTTP error is not a lost network. On fallback the host is pinned,
  // so toggling activeHostIndex cannot restore connectivity.
  constexpr int hostFailures = 3;
  if (serverReachable || !wifiConnected) {
    serverFailureCount = 0;
  } else if (activeWifiIndex == 1) {
    if (++serverFailureCount >= 2 * hostFailures) schedulePrimaryRetry();
  } else if (++serverFailureCount >= hostFailures) {
    serverFailureCount = 0;
    switchDjangoHost();
  }
#else
  if (!serverReachable && ++serverFailureCount >= 3) switchDjangoHost();
#endif
}

static void pollProcessingStatus() {
  int requested = endedLesson;
  cJSON* body = nullptr;
  int status = readStatus(buildApiUrl("/device/processing-status/") +
                          "?session_id=" + String(requested), body);
  if (status == 200 && !armedLesson && requested == endedLesson && lessonId(body) == requested) {
    String session = textField(body, "session_status");
    String processing = textField(body, "processing_status");
    if (session == "finalized" && processing == "completed" && cJSON_IsTrue(field(body, "pdf_generated"))) {
      endedScreen = SCREEN_DONE;
      completedSince = millis();
    } else if (session == "processing" && processing == "awaiting_review") {
      endedScreen = SCREEN_REVIEW;
    } else if (processing == "failed") {
      endedScreen = SCREEN_FAILED;
      lastErrorSummary = textField(body, "error_summary");
    } else {
      endedScreen = SCREEN_PROCESSING;
      lastStageDetail = textField(body, "stage_detail");
    }
    currentScreen = endedScreen;
  }
  cJSON_Delete(body);
}

static void sendCaptureRequest() {
  if (!wifiConnected || !serverReachable) return;

  HTTPClient http;
  String url = buildApiUrl("/device/capture-request/");
  if (!http.begin(url)) return;
  http.addHeader("Authorization", String("Token ") + DEVICE_TOKEN);

  Serial.printf("POST %s\n", url.c_str());
  int statusCode = http.POST(String(""));
  Serial.printf("Capture request HTTP status: %d\n", statusCode);

  if (statusCode == 201) {
    Serial.println("SUCCESS: Capture command queued.");
    currentScreen = SCREEN_CAPTURE_SENT;
    captureCommandPending = true;
  } else if (statusCode == 200) {
    Serial.println("Capture already in progress; waiting for it to finish.");
    currentScreen = SCREEN_CAPTURE_SENT;
    captureCommandPending = true;
  } else if (statusCode == 401) {
    currentScreen = SCREEN_AUTH_FAILED;
    captureCommandPending = false;
  } else if (statusCode == 409) {
    currentScreen = SCREEN_NO_SESSION;
    captureCommandPending = false;
  } else if (statusCode >= 500) {
    currentScreen = SCREEN_SERVER_ERROR;
  } else {
    currentScreen = SCREEN_FAILED;
  }
  http.end();
}

static void sendEndSession() {
  if (!wifiConnected || !serverReachable) return;

  HTTPClient http;
  String url = buildApiUrl("/device/end-session/");
  if (!http.begin(url)) return;
  http.addHeader("Authorization", String("Token ") + DEVICE_TOKEN);

  Serial.printf("POST %s\n", url.c_str());
  // The attempted ID lets us reconcile a lost response without replaying POST.
  endedLesson = armedLesson;
  armedLesson = pressedLesson = 0;
  deviceStatusValid = false;
  endedScreen = SCREEN_PROCESSING;
  lastStageDetail = "";
  lastErrorSummary = "";
  currentScreen = SCREEN_ENDING;
  syncDashboardFromState();
  updateDashboard();
  http.setConnectTimeout(2000);
  http.setTimeout(2500);
  int statusCode = http.POST(String(""));
  Serial.printf("End-session HTTP status: %d\n", statusCode);
  if (statusCode == 200) {
    cJSON* body = cJSON_Parse(http.getString().c_str());
    int accepted = lessonId(body);
    if (cJSON_IsTrue(field(body, "ended")) && accepted > 0) {
      endedLesson = accepted;  // Backend resolves the armed lesson at POST time.
      if (textField(body, "processing_status") == "awaiting_review") endedScreen = SCREEN_REVIEW;
    }
    cJSON_Delete(body);
  }
  http.end();
  currentScreen = endedScreen;
  lastStatusPoll = millis() - STATUS_POLL_INTERVAL_MS;
}

// =====================================================
// 11. SETUP
// =====================================================

void setup() {
  Serial.begin(115200);
  delay(1000);

  Serial.println();
  Serial.println("================================");
  Serial.println(" SMARTBOARD ESP32 FIRMWARE");
  Serial.println("================================");

  tft.begin();
  tft.setRotation(1);
  drawDashboardStatic();
  lcdInitialized = true;
  syncDashboardFromState();
  updateDashboard();

  pinMode(BUTTON_PIN, INPUT_PULLUP);
#if WB_PROTOTYPE_NVS
  Identity::checkLocalSetup();
#endif
  Serial.println("Physical button enabled on GPIO32.");

  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.setAutoReconnect(false);
  WiFi.onEvent(onWifiEvent);

  scanWifiNetworks();
  wifiBeginAttempt();
#if !WB_QR2_DIAGNOSTICS
  initBleController();
#endif

  Serial.println("Firmware setup completed.");
}

// =====================================================
// 12. MAIN LOOP
// =====================================================

void loop() {
  maintainWiFi();
#if !WB_QR2_DIAGNOSTICS
  maintainBle();
#endif
  Identity::maintain();

  if (!wifiConnected) {
    deviceStatusValid = false;
    pressedLesson = 0;
#if WB_QR2_DIAGNOSTICS
    // Treat any button held through the outage as already consumed. Require
    // a debounced release before a fresh press can acquire a lesson ID.
    stableButtonState = lastRawButtonState = LOW;
    longPressHandled = true;
    lastDebounceTime = millis();
#endif

    currentScreen = SCREEN_NO_WIFI;
    syncDashboardFromState();
    if (millis() - lastLcdUpdate >= LCD_UPDATE_INTERVAL_MS) {
      lastLcdUpdate = millis();
      updateDashboard();
    }
    delay(5);
    return;
  }

  // --- Button handling FIRST (non-blocking) ---
  bool rawState = digitalRead(BUTTON_PIN);

  if (rawState != lastRawButtonState) {
    lastDebounceTime = millis();
    lastRawButtonState = rawState;
  }

  if (millis() - lastDebounceTime >= DEBOUNCE_MS) {
    if (rawState != stableButtonState) {
      stableButtonState = rawState;

      if (stableButtonState == LOW) {
        pressedLesson = deviceStatusValid ? armedLesson : 0;
        pressStartTime = millis();
        longPressHandled = false;
        Serial.println("Button pressed.");
      } else {
        if (!longPressHandled) {
          unsigned long pressDuration = millis() - pressStartTime;
          if (pressDuration < LONG_PRESS_MS) {
            if (deviceStatusValid && pressedLesson && pressedLesson == armedLesson &&
                currentScreen == SCREEN_READY && !captureCommandPending) {
              sendCaptureRequest();
            }

          }
        }
        Serial.println("Button released.");
      }
    }
  }

  // Long press detection
  if (stableButtonState == LOW && !longPressHandled &&
      millis() - pressStartTime >= LONG_PRESS_MS) {
    longPressHandled = true;

    if (deviceStatusValid && pressedLesson && pressedLesson == armedLesson &&
        (currentScreen == SCREEN_READY || currentScreen == SCREEN_CAPTURE_SENT)) {
      sendEndSession();
    }
  }

  if (millis() - lastStatusPoll >= STATUS_POLL_INTERVAL_MS) {
    lastStatusPoll = millis();
    pollDeviceStatus();
  }
  if (deviceStatusValid && !armedLesson && endedLesson) {
    if (endedScreen == SCREEN_DONE) {
      if (millis() - completedSince >= 3000) {
        endedLesson = 0;
        currentScreen = SCREEN_NO_SESSION;
      }
    } else if (millis() - lastProcessingPoll >= PROCESSING_POLL_INTERVAL_MS) {
      lastProcessingPoll = millis();
      pollProcessingStatus();
    }
  }

  syncDashboardFromState();
  if (millis() - lastLcdUpdate >= LCD_UPDATE_INTERVAL_MS) {
    lastLcdUpdate = millis();
    updateDashboard();
  }
}
