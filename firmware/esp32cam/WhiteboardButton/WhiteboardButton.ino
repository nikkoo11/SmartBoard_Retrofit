// SmartBoard Retrofit - ESP32-S3 + ILI9341 TFT
// Persistent dashboard status display with button capture.
//
// Button availability follows the armed lesson reported by Django.

// ESP32 responsibilities:
//   Physical button input, Wi-Fi communication with Django,
//   capture/end-session commands, TFT status display.
//   The ESP32 does NOT capture or upload images.
//
// Hardware:
//   ESP32-S3-WROOM-1 N16R8, 2.8" ILI9341 SPI TFT 320x240 landscape
//   Software SPI via Adafruit_ILI9341 constructor (preserved)
//   Physical button GPIO2 with INPUT_PULLUP (preserved)
//   Pins: CS 10, DC 14, MOSI 11, SCK 12, RESET 9, MISO 13 (preserved)

#include <WiFi.h>
#include <WiFiClient.h>
#include <HTTPClient.h>
#include <cJSON.h>  // bundled ESP32 core JSON parser
#include <SPI.h>
#include <Adafruit_GFX.h>
#include <Adafruit_ILI9341.h>

// Include secrets (Wi-Fi credentials, Django hosts, device token).
// Create secrets.h from secrets.h.example - it is gitignored.
#include "secrets.h"

// =====================================================
// 2. BUTTON CONFIGURATION
// =====================================================

#define BUTTON_PIN 2
const unsigned long DEBOUNCE_MS = 50;
const unsigned long LONG_PRESS_MS = 1500;

// =====================================================
// 3. LCD CONFIGURATION (2.8" SPI TFT - ILI9341)
// =====================================================

#define TFT_CS     10
#define TFT_DC     14
#define TFT_MOSI   11
#define TFT_SCK    12
#define TFT_RST    9
#define TFT_MISO   13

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
  if (activeWifiIndex == 1 && hasFallbackWifi()) {
    // Fallback network (e.g., 192.168.68.x subnet): use DHCP so IP and gateway match.
    WiFi.config(INADDR_NONE, INADDR_NONE, INADDR_NONE);
    Serial.println("[WiFi] Using DHCP for fallback network.");
  } else {
    // Primary network (192.168.0.x subnet): static IP for ESP32.
    IPAddress local_IP(192, 168, 0, 103);
    IPAddress gateway(192, 168, 0, 1);
    IPAddress subnet(255, 255, 255, 0);
    IPAddress primaryDNS(192, 168, 0, 1);
    if (WiFi.config(local_IP, gateway, subnet, primaryDNS)) {
      Serial.println("[WiFi] Static IP configured: 192.168.0.103 (gateway 192.168.0.1).");
    } else {
      Serial.println("[WiFi] ERROR: Static IP configuration failed.");
    }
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
      if (millis() >= wifiRetryAt) {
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
  if (!serverReachable && ++serverFailureCount >= 3) switchDjangoHost();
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
  Serial.println("Physical button enabled on GPIO2.");

  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.setAutoReconnect(false);
  WiFi.onEvent(onWifiEvent);

  scanWifiNetworks();
  wifiBeginAttempt();

  Serial.println("Firmware setup completed.");
}

// =====================================================
// 12. MAIN LOOP
// =====================================================

void loop() {
  maintainWiFi();

  if (!wifiConnected) {
    deviceStatusValid = false;
    pressedLesson = 0;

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
