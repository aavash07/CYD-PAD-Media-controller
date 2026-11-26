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

  /* 16 clocks, not 12. The XPT2046 puts out a BUSY bit first, then the 12
   * data bits, then zeros. Reading only 12 clocks yields busy+11 bits, i.e.
   * every sample is shifted and halved. Shift the 3 trailing zeros off. */
  uint16_t v = 0;
  for (uint8_t i = 0; i < 16; i++) {
    digitalWrite(TP_CLK, LOW);
    tpDelay();
    digitalWrite(TP_CLK, HIGH);
    v = (uint16_t)((v << 1) | (digitalRead(TP_MISO) ? 1 : 0));
    tpDelay();
  }

  digitalWrite(TP_CS, HIGH);
  tpDelay();
  return (uint16_t)((v >> 3) & 0x0FFF);
}

void touch_begin() {
  pinMode(TP_CS, OUTPUT);   digitalWrite(TP_CS, HIGH);
  pinMode(TP_CLK, OUTPUT);  digitalWrite(TP_CLK, LOW);
  pinMode(TP_MOSI, OUTPUT); digitalWrite(TP_MOSI, LOW);
  pinMode(TP_MISO, INPUT);
  pinMode(TP_IRQ, INPUT);

  Preferences p;
  /* readwrite (false) rather than readonly: a readonly begin() logs
   * "nvs_open failed: NOT_FOUND" on first boot, which looks like a fault
   * but is just an absent namespace. Readwrite creates it silently. */
  p.begin("touch", false);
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
  /* Each channel needs a settle read: the ADC is still finishing the previous
   * conversion when you switch, so the first sample after a channel change
   * belongs to the old channel. Read twice, keep the second. */
  xptRead(0x90);
  uint16_t x = xptRead(0x90);
  xptRead(0xD0);
  uint16_t y = xptRead(0xD0);

  /* The XPT2046 drives IRQ low while the panel is pressed. That is far more
   * reliable than guessing from the sample range, which can look plausible
   * from floating noise when nothing is being touched. */
  bool irqDown = (digitalRead(TP_IRQ) == LOW);
  bool inRange = (x > 120 && x < 3980 && y > 120 && y < 3980);
  bool down = irqDown || inRange;

  if (down) {
    lastRx = x;
    lastRy = y;
    lastDown = true;
  } else {
    lastDown = false;
  }

#ifdef TOUCH_DEBUG
  static uint32_t lastDbg = 0;
  if (millis() - lastDbg > 400) {
    lastDbg = millis();
    Serial.printf("touch raw x=%u y=%u irq=%d down=%d\n", x, y, irqDown ? 1 : 0, down ? 1 : 0);
  }
#endif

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
