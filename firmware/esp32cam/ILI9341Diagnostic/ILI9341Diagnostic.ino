// Standalone panel test. Match the controller's software SPI and initialization.
#include <Adafruit_GFX.h>
#include <Adafruit_ILI9341.h>

#if !defined(CONFIG_IDF_TARGET_ESP32)
#error Select ESP32 Dev Module (classic ESP32).
#endif

constexpr int8_t TFT_CS = 27, TFT_RST = 26, TFT_DC = 25;
constexpr int8_t TFT_MOSI = 23, TFT_SCK = 18, TFT_MISO = 19;
Adafruit_ILI9341 tft(TFT_CS, TFT_DC, TFT_MOSI, TFT_SCK, TFT_RST, TFT_MISO);

void setup() {
  Serial.begin(115200);
  delay(1000);
  Serial.println("LCD test: initializing ILI9341");
  tft.begin();
  tft.setRotation(1);
  tft.setTextWrap(false);
}

void loop() {
  // Serial output describes requested draws, not confirmation from the panel.
  Serial.println("Draw RED");
  tft.fillScreen(ILI9341_RED);
  delay(2000);
  Serial.println("Draw GREEN");
  tft.fillScreen(ILI9341_GREEN);
  delay(2000);
  Serial.println("Draw BLUE");
  tft.fillScreen(ILI9341_BLUE);
  delay(2000);

  Serial.println("Draw landscape text and border");
  tft.fillScreen(ILI9341_BLACK);
  tft.drawRect(0, 0, tft.width(), tft.height(), ILI9341_WHITE);
  tft.setTextColor(ILI9341_WHITE);
  tft.setTextSize(2);
  tft.setCursor(10, 10);
  tft.print("TOP LEFT");
  tft.setTextSize(3);
  tft.setCursor(16, 58);
  tft.print("ILI9341 LCD TEST");
  tft.setTextSize(2);
  tft.setCursor(16, 100);
  tft.print("ESP32  320 x 240");
  tft.fillRect(16, 144, 96, 42, ILI9341_RED);
  tft.fillRect(112, 144, 96, 42, ILI9341_GREEN);
  tft.fillRect(208, 144, 96, 42, ILI9341_BLUE);
  tft.setCursor(166, 214);
  tft.print("BOTTOM RIGHT");
  delay(6000);
}
