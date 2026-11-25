#include "touch.h"
#include "cyd.h"
#include <Preferences.h>

/* XPT2046 over bit-banged SPI.
 * The CYD routes touch to its own pins (25/32/33/39), which the classic
 * ESP32 cannot host as a third hardware SPI bus. Touch traffic is tiny,
 * so software SPI at ~2MHz is the least painful option. */

static float   cal[6]    = {0};
static bool    haveCal   = false;
static bool    lastDown  = false;
static uint16_t lastRx   = 0;
static uint16_t lastRy   = 0;

static inline void tpDelay() { delayMicroseconds(1); }

static uint16_t xptRead(uint8_t cmd) {
  digitalWrite(TP_CS, LOW);
  tpDelay();

  for (int8_t i = 7; i >= 0; i--) {
    digitalWrite(TP_CLK, LOW);
    digitalWrite(TP_MOSI, (cmd >> i) & 1);
    tpDelay();
    digitalWrite(TP_CLK, HIGH);
    tpDelay();
  }

  uint16_t v = 0;
  for (uint8_t i = 0; i < 12; i++) {
    digitalWrite(TP_CLK, LOW);
    tpDelay();
    digitalWrite(TP_CLK, HIGH);
    v = (uint16_t)((v << 1) | (digitalRead(TP_MISO) ? 1 : 0));
    tpDelay();
  }

  digitalWrite(TP_CS, HIGH);
  tpDelay();
  return v & 0x0FFF;
}

void touch_begin() {
  pinMode(TP_CS, OUTPUT);   digitalWrite(TP_CS, HIGH);
  pinMode(TP_CLK, OUTPUT);  digitalWrite(TP_CLK, LOW);
  pinMode(TP_MOSI, OUTPUT); digitalWrite(TP_MOSI, LOW);
  pinMode(TP_MISO, INPUT);
  pinMode(TP_IRQ, INPUT);

  Preferences p;
  p.begin("touch", true);
  haveCal = p.getBool("ok", false);
  if (haveCal) {
    cal[0] = p.getFloat("c0", 0);
    cal[1] = p.getFloat("c1", 0);
    cal[2] = p.getFloat("c2", 0);
    cal[3] = p.getFloat("c3", 0);
    cal[4] = p.getFloat("c4", 0);
    cal[5] = p.getFloat("c5", 0);
  }
  p.end();
}

bool touch_raw(uint16_t* rx, uint16_t* ry) {
  /* Two samples, keep the second: the first one after a pen-down is noisy. */
  xptRead(0x90);
  uint16_t x = xptRead(0x90);
  uint16_t y = xptRead(0xD0);

  /* 12-bit panel; anything pinned at the rails means "no touch". */
  bool down = (x > 120 && x < 3980 && y > 120 && y < 3980);

  if (down) {
    lastRx = x;
    lastRy = y;
    lastDown = true;
  } else {
    lastDown = false;
  }

  if (rx) *rx = x;
  if (ry) *ry = y;
  return down;
}

bool touch_read(int* x, int* y) {
  if (!haveCal) return false;

  uint16_t rx, ry;
  if (!touch_raw(&rx, &ry)) return false;

  float sx = cal[0] * rx + cal[1] * ry + cal[2];
  float sy = cal[3] * rx + cal[4] * ry + cal[5];

  *x = constrain((int)sx, 0, CYD_W - 1);
  *y = constrain((int)sy, 0, CYD_H - 1);
  return true;
}

bool touch_calibrated() { return haveCal; }

void touch_get_cal(float out[6]) {
  for (int i = 0; i < 6; i++) out[i] = cal[i];
}

void touch_set_cal(const float in[6]) {
  for (int i = 0; i < 6; i++) cal[i] = in[i];
  haveCal = true;

  Preferences p;
  p.begin("touch", false);
  p.putBool("ok", true);
  p.putFloat("c0", cal[0]);
  p.putFloat("c1", cal[1]);
  p.putFloat("c2", cal[2]);
  p.putFloat("c3", cal[3]);
  p.putFloat("c4", cal[4]);
  p.putFloat("c5", cal[5]);
  p.end();
}

void touch_clear_cal() {
  haveCal = false;
  Preferences p;
  p.begin("touch", false);
  p.clear();
  p.end();
}
