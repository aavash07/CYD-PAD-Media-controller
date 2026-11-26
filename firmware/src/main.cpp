#include <Arduino.h>
#include <TFT_eSPI.h>
#include <lvgl.h>

#include "cyd.h"
#include "touch.h"
#include "ui.h"
#include "net.h"

static TFT_eSPI tft;

/* 24 lines of RGB565 = 15.4KB. Two of these would be nicer but SRAM is
 * tight with WiFi running, so single partial buffer + full refresh. */
static uint8_t drawBuf[CYD_W * 24 * 2] __attribute__((aligned(4)));

static lv_display_t* disp;

static uint32_t tickCb() { return millis(); }

static void flushCb(lv_display_t* d, const lv_area_t* area, uint8_t* px) {
  uint32_t w = area->x2 - area->x1 + 1;
  uint32_t h = area->y2 - area->y1 + 1;

  lv_draw_sw_rgb565_swap(px, w * h);

  tft.startWrite();
  tft.setAddrWindow(area->x1, area->y1, w, h);
  tft.pushColors((uint16_t*)px, w * h, false);
  tft.endWrite();

  lv_display_flush_ready(d);
}

static void indevCb(lv_indev_t* indev, lv_indev_data_t* data) {
  int x, y;
  if (touch_read(&x, &y)) {
    data->point.x = x;
    data->point.y = y;
    data->state = LV_INDEV_STATE_PRESSED;
  } else {
    data->state = LV_INDEV_STATE_RELEASED;
  }
}

static void backlightInit() {
  ledcSetup(0, 5000, 8);
  ledcAttachPin(CYD_TFT_BL, 0);
  ledcWrite(0, 255);
}

void setup() {
  Serial.begin(115200);
  Serial.println("\nCYD soundboard booting");

  pinMode(CYD_TFT_BL, OUTPUT);
  digitalWrite(CYD_TFT_BL, HIGH);

  tft.init();
  tft.setRotation(1);              /* landscape 320x240 */
  tft.fillScreen(TFT_BLACK);
#if CYD_INVERT_COLORS
  tft.invertDisplay(true);         /* only boards whose panel really inverts */
#else
  tft.invertDisplay(false);        /* this unit's panel powers up inverted */
#endif
  backlightInit();

  lv_init();
  lv_tick_set_cb(tickCb);

  disp = lv_display_create(CYD_W, CYD_H);
  lv_display_set_flush_cb(disp, flushCb);
  lv_display_set_buffers(disp, drawBuf, nullptr, sizeof(drawBuf),
                         LV_DISPLAY_RENDER_MODE_PARTIAL);

  touch_begin();

  lv_indev_t* indev = lv_indev_create();
  lv_indev_set_type(indev, LV_INDEV_TYPE_POINTER);
  lv_indev_set_read_cb(indev, indevCb);

  if (!touch_calibrated()) {
    Serial.println("no touch calibration, running wizard");
    ui_show_calibration();
  } else {
    ui_begin();
  }

  net_begin();
}

void loop() {
  lv_timer_handler();
  net_loop();
  delay(5);
}
