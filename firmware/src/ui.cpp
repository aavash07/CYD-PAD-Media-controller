#include "ui.h"
#include "net.h"
#include "cyd.h"
#include "touch.h"

#include <lvgl.h>
#include <math.h>

/* ---------------------------------------------------------------- palette */
#define C_BG      0x101418
#define C_BAR     0x171D24
#define C_PANEL   0x1E252E
#define C_TEXT    0xE8EDF2
#define C_DIM     0x8A97A5
#define C_BLUE    0x2E7DFF
#define C_GREEN   0x1FA85C
#define C_RED     0xD93B3B
#define C_AMBER   0xC98A1E
#define C_PURPLE  0x7A4FD1
#define C_TEAL    0x1C8C8C

static lv_obj_t* pages[4];
static lv_obj_t* tabs[4];
static lv_obj_t* lbl_link;
static lv_obj_t* lbl_toast;
static lv_obj_t* btn_mic;
static lv_obj_t* lbl_mic;
static lv_obj_t* lbl_now;
static lv_obj_t* lbl_cal_hint;

static int  curTab   = 0;
static bool micMuted = false;
static uint32_t toastUntil = 0;

/* ---------------------------------------------------------------- helpers */

/* Short click through the FM8002A amp. Uses LEDC channel 1 so it never
 * fights the backlight on channel 0. Silent if no speaker is attached. */
static void beep() {
#if CYD_BEEP
  ledcSetup(1, 1800, 8);
  ledcAttachPin(SPK_PIN, 1);
  ledcWriteTone(1, 1800);
  delay(15);
  ledcWriteTone(1, 0);
  ledcDetachPin(SPK_PIN);
#endif
}

static void cmd_cb(lv_event_t* e) {
  const char* id = (const char*)lv_event_get_user_data(e);
  if (id) net_send_cmd(id);
  beep();
}

static lv_obj_t* mk_label(lv_obj_t* parent, const char* txt, const lv_font_t* f,
                          uint32_t col) {
  lv_obj_t* l = lv_label_create(parent);
  lv_label_set_text(l, txt);
  lv_obj_set_style_text_font(l, f, 0);
  lv_obj_set_style_text_color(l, lv_color_hex(col), 0);
  return l;
}

static lv_obj_t* mk_btn(lv_obj_t* parent, int x, int y, int w, int h,
                        const char* txt, const char* id, uint32_t col,
                        const lv_font_t* font) {
  lv_obj_t* b = lv_button_create(parent);
  lv_obj_set_pos(b, x, y);
  lv_obj_set_size(b, w, h);
  lv_obj_set_style_bg_color(b, lv_color_hex(col), 0);
  lv_obj_set_style_bg_opa(b, LV_OPA_COVER, 0);
  lv_obj_set_style_bg_color(b, lv_color_lighten(lv_color_hex(col), 45),
                            LV_STATE_PRESSED);
  lv_obj_set_style_radius(b, 10, 0);
  lv_obj_set_style_border_width(b, 0, 0);
  lv_obj_set_style_shadow_width(b, 0, 0);

  lv_obj_t* l = lv_label_create(b);
  lv_label_set_text(l, txt);
  lv_obj_set_style_text_font(l, font, 0);
  lv_obj_set_style_text_color(l, lv_color_hex(C_TEXT), 0);
  lv_obj_center(l);

  if (id) lv_obj_add_event_cb(b, cmd_cb, LV_EVENT_CLICKED, (void*)id);
  return b;
}

static void tab_cb(lv_event_t* e) {
  int i = (int)(intptr_t)lv_event_get_user_data(e);
  curTab = i;
  for (int k = 0; k < 4; k++) {
    if (k == i) lv_obj_remove_flag(pages[k], LV_OBJ_FLAG_HIDDEN);
    else        lv_obj_add_flag(pages[k], LV_OBJ_FLAG_HIDDEN);

    lv_obj_set_style_bg_color(tabs[k],
        lv_color_hex(k == i ? C_BLUE : C_BAR), 0);
  }
  beep();
}

/* ------------------------------------------------------------------ pages */

static lv_obj_t* new_page(lv_obj_t* scr) {
  lv_obj_t* p = lv_obj_create(scr);
  lv_obj_set_pos(p, 0, 24);
  lv_obj_set_size(p, CYD_W, CYD_H - 24 - 44);
  lv_obj_set_style_bg_color(p, lv_color_hex(C_BG), 0);
  lv_obj_set_style_border_width(p, 0, 0);
  lv_obj_set_style_radius(p, 0, 0);
  lv_obj_set_style_pad_all(p, 0, 0);
  lv_obj_clear_flag(p, LV_OBJ_FLAG_SCROLLABLE);
  return p;
}

static void build_media(lv_obj_t* p) {
  mk_btn(p,  10, 16,  92, 64, "PREV",  "media.prev",      C_PANEL, &lv_font_montserrat_16);
  mk_btn(p, 114, 16,  92, 64, "PLAY",  "media.playpause", C_BLUE,  &lv_font_montserrat_16);
  mk_btn(p, 218, 16,  92, 64, "NEXT",  "media.next",      C_PANEL, &lv_font_montserrat_16);

  mk_btn(p,  10, 92,  92, 48, "VOL -", "vol.down",        C_PANEL, &lv_font_montserrat_16);
  mk_btn(p, 114, 92,  92, 48, "MUTE",  "vol.mute",        C_PANEL, &lv_font_montserrat_16);
  mk_btn(p, 218, 92,  92, 48, "VOL +", "vol.up",          C_PANEL, &lv_font_montserrat_16);

  lbl_now = mk_label(p, "not connected", &lv_font_montserrat_12, C_DIM);
  lv_obj_set_pos(lbl_now, 10, 148);
  lv_obj_set_width(lbl_now, 300);
  lv_label_set_long_mode(lbl_now, LV_LABEL_LONG_DOT);
}

static void build_mic(lv_obj_t* p) {
  btn_mic = mk_btn(p, 10, 10, 300, 86, "MIC  LIVE", "mic.toggle",
                   C_GREEN, &lv_font_montserrat_28);
  lbl_mic = lv_obj_get_child(btn_mic, 0);

  lv_obj_t* ptt = mk_btn(p, 10, 106, 145, 46, "HOLD TO TALK", nullptr,
                         C_TEAL, &lv_font_montserrat_12);
  lv_obj_add_event_cb(ptt, [](lv_event_t* e) {
    net_send_cmd("mic.ptt_on");
  }, LV_EVENT_PRESSED, nullptr);
  lv_obj_add_event_cb(ptt, [](lv_event_t* e) {
    net_send_cmd("mic.ptt_off");
  }, LV_EVENT_RELEASED, nullptr);

  mk_btn(p, 165, 106, 145, 46, "DEAFEN", "out.toggle", C_PANEL,
         &lv_font_montserrat_12);
}

static void build_sfx(lv_obj_t* p) {
  static const char* ids[9] = {
    "sfx.1","sfx.2","sfx.3","sfx.4","sfx.5","sfx.6","sfx.7","sfx.8","sfx.9"
  };
  for (int i = 0; i < 9; i++) {
    int x = 5 + (i % 3) * 105;
    int y = 6 + (i / 3) * 56;
    char txt[8];
    snprintf(txt, sizeof(txt), "SFX %d", i + 1);
    mk_btn(p, x, y, 100, 50, txt, ids[i], C_PANEL, &lv_font_montserrat_16);
  }
}

static void build_scenes(lv_obj_t* p) {
  static const char* ids[4] = {"scene.1","scene.2","scene.3","scene.4"};
  for (int i = 0; i < 4; i++) {
    int x = 5 + (i % 2) * 155;
    int y = 6 + (i / 2) * 80;
    char txt[10];
    snprintf(txt, sizeof(txt), "SCENE %d", i + 1);
    mk_btn(p, x, y, 150, 74, txt, ids[i], C_PURPLE, &lv_font_montserrat_16);
  }
}

/* ------------------------------------------------------------------- toast */

static void toast_tick(lv_timer_t*) {
  if (toastUntil && millis() > toastUntil) {
    toastUntil = 0;
    lv_label_set_text(lbl_toast, "");
  }
}

void ui_toast(const char* text) {
  if (!lbl_toast) return;
  lv_label_set_text(lbl_toast, text);
  toastUntil = millis() + 1600;
}

/* -------------------------------------------------------------------- api */

void ui_set_link(bool up, int rssi) {
  if (!lbl_link) return;
  if (!up) {
    lv_label_set_text(lbl_link, "OFFLINE");
    lv_obj_set_style_text_color(lbl_link, lv_color_hex(C_RED), 0);
  } else {
    char b[24];
    snprintf(b, sizeof(b), "LINK %d", rssi);
    lv_label_set_text(lbl_link, b);
    lv_obj_set_style_text_color(lbl_link, lv_color_hex(C_GREEN), 0);
  }
}

void ui_set_mic(bool muted) {
  micMuted = muted;
  if (!btn_mic || !lbl_mic) return;
  lv_label_set_text(lbl_mic, muted ? "MIC  MUTED" : "MIC  LIVE");
  lv_obj_set_style_bg_color(btn_mic,
      lv_color_hex(muted ? C_RED : C_GREEN), 0);
}

void ui_set_now(const char* text) {
  if (lbl_now) lv_label_set_text(lbl_now, (text && *text) ? text : "-");
}

void ui_begin() {
  lv_obj_t* scr = lv_screen_active();
  lv_obj_clean(scr);
  lv_obj_set_style_bg_color(scr, lv_color_hex(C_BG), 0);

  /* top bar */
  lv_obj_t* bar = lv_obj_create(scr);
  lv_obj_set_pos(bar, 0, 0);
  lv_obj_set_size(bar, CYD_W, 24);
  lv_obj_set_style_bg_color(bar, lv_color_hex(C_BAR), 0);
  lv_obj_set_style_border_width(bar, 0, 0);
  lv_obj_set_style_radius(bar, 0, 0);
  lv_obj_set_style_pad_all(bar, 0, 0);
  lv_obj_clear_flag(bar, LV_OBJ_FLAG_SCROLLABLE);

  lv_obj_t* title = mk_label(bar, "CYD PAD", &lv_font_montserrat_14, C_TEXT);
  lv_obj_set_pos(title, 8, 4);

  lbl_link = mk_label(bar, "LINK ...", &lv_font_montserrat_12, C_DIM);
  lv_obj_set_pos(lbl_link, 250, 6);

  /* pages */
  pages[0] = new_page(scr); build_media(pages[0]);
  pages[1] = new_page(scr); build_mic(pages[1]);
  pages[2] = new_page(scr); build_sfx(pages[2]);
  pages[3] = new_page(scr); build_scenes(pages[3]);

  /* tab bar */
  static const char* names[4] = {"MEDIA", "MIC", "SFX", "SCENE"};
  for (int i = 0; i < 4; i++) {
    lv_obj_t* b = lv_button_create(scr);
    lv_obj_set_pos(b, i * 80, CYD_H - 44);
    lv_obj_set_size(b, 80, 44);
    lv_obj_set_style_bg_color(b, lv_color_hex(C_BAR), 0);
    lv_obj_set_style_radius(b, 0, 0);
    lv_obj_set_style_border_width(b, 0, 0);
    lv_obj_set_style_shadow_width(b, 0, 0);
    lv_obj_t* l = mk_label(b, names[i], &lv_font_montserrat_12, C_TEXT);
    lv_obj_center(l);
    lv_obj_add_event_cb(b, tab_cb, LV_EVENT_CLICKED, (void*)(intptr_t)i);
    tabs[i] = b;
  }

  /* toast overlay */
  lbl_toast = mk_label(scr, "", &lv_font_montserrat_14, C_AMBER);
  lv_obj_set_pos(lbl_toast, 8, 26);
  lv_obj_set_style_bg_opa(lbl_toast, LV_OPA_TRANSP, 0);

  static bool timerMade = false;
  if (!timerMade) {
    lv_timer_create(toast_tick, 200, nullptr);
    timerMade = true;
  }

  curTab = 0;
  for (int k = 0; k < 4; k++) {
    if (k == 0) lv_obj_remove_flag(pages[k], LV_OBJ_FLAG_HIDDEN);
    else        lv_obj_add_flag(pages[k], LV_OBJ_FLAG_HIDDEN);
    lv_obj_set_style_bg_color(tabs[k], lv_color_hex(k == 0 ? C_BLUE : C_BAR), 0);
  }

  ui_set_mic(micMuted);
}

/* ------------------------------------------------------- touch calibration */

/* Screen targets, tapped in order. Wide spread = better conditioning. */
static const int CAL_PT[4][2] = {{40, 40}, {280, 40}, {40, 200}, {280, 200}};

static lv_obj_t* calH;
static lv_obj_t* calV;
static lv_timer_t* calTimer = nullptr;
static int   calStep = 0;
static bool  calArmed = false;
static float calRaw[4][2];

static double det3(double m[3][3]) {
  return m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
       - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
       + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]);
}

static bool cramer(double M[3][3], double b[3], double x[3]) {
  double d = det3(M);
  if (fabs(d) < 1e-9) return false;
  for (int k = 0; k < 3; k++) {
    double T[3][3];
    for (int r = 0; r < 3; r++)
      for (int c = 0; c < 3; c++)
        T[r][c] = (c == k) ? b[r] : M[r][c];
    x[k] = det3(T) / d;
  }
  return true;
}

/* Fit screen = A*rawX + B*rawY + C for both axes (least squares over 4
 * points). This absorbs rotation, mirroring and axis swap automatically -
 * no per-revision guesswork. */
static bool solve_cal(const float raw[4][2], const float scr[4][2], float out[6]) {
  double M[3][3] = {{0, 0, 0}, {0, 0, 0}, {0, 0, 0}};
  double bx[3] = {0, 0, 0}, by[3] = {0, 0, 0};

  for (int i = 0; i < 4; i++) {
    double a[3] = {(double)raw[i][0], (double)raw[i][1], 1.0};
    for (int r = 0; r < 3; r++) {
      for (int c = 0; c < 3; c++) M[r][c] += a[r] * a[c];
      bx[r] += a[r] * scr[i][0];
      by[r] += a[r] * scr[i][1];
    }
  }

  double cx[3], cy[3];
  if (!cramer(M, bx, cx) || !cramer(M, by, cy)) return false;

  float maxErr = 0;
  for (int i = 0; i < 4; i++) {
    float px = cx[0] * raw[i][0] + cx[1] * raw[i][1] + cx[2];
    float py = cy[0] * raw[i][0] + cy[1] * raw[i][1] + cy[2];
    maxErr = fmaxf(maxErr, fabsf(px - scr[i][0]));
    maxErr = fmaxf(maxErr, fabsf(py - scr[i][1]));
  }
  if (maxErr > 60.0f) return false;

  out[0] = cx[0]; out[1] = cx[1]; out[2] = cx[2];
  out[3] = cy[0]; out[4] = cy[1]; out[5] = cy[2];
  return true;
}

static void cal_place(int step) {
  int x = CAL_PT[step][0], y = CAL_PT[step][1];
  lv_obj_set_pos(calH, x - 14, y - 2);
  lv_obj_set_pos(calV, x - 2, y - 14);
}

static void cal_rebuild(lv_timer_t*) {
  ui_begin();
}

static void cal_poll(lv_timer_t*) {
  uint16_t rx, ry;
  bool down = touch_raw(&rx, &ry);

  if (!down) { calArmed = true; return; }
  if (!calArmed) return;

  uint32_t ax = 0, ay = 0;
  int n = 0;
  for (int i = 0; i < 5; i++) {
    if (touch_raw(&rx, &ry)) { ax += rx; ay += ry; n++; }
  }
  if (!n) return;

  calRaw[calStep][0] = (float)ax / n;
  calRaw[calStep][1] = (float)ay / n;
  calStep++;
  calArmed = false;

  if (calStep < 4) { cal_place(calStep); return; }

  float scr[4][2];
  for (int i = 0; i < 4; i++) {
    scr[i][0] = CAL_PT[i][0];
    scr[i][1] = CAL_PT[i][1];
  }

  float out[6];
  if (solve_cal(calRaw, scr, out)) {
    touch_set_cal(out);
    lv_label_set_text(lbl_cal_hint, "Calibrated");
    lv_obj_add_flag(calH, LV_OBJ_FLAG_HIDDEN);
    lv_obj_add_flag(calV, LV_OBJ_FLAG_HIDDEN);
    if (calTimer) { lv_timer_del(calTimer); calTimer = nullptr; }
    lv_timer_t* rt = lv_timer_create(cal_rebuild, 700, nullptr);
    lv_timer_set_repeat_count(rt, 1);   /* one-shot, or it rebuilds forever */
    Serial.println("touch calibrated");
  } else {
    calStep = 0;
    calArmed = true;
    lv_label_set_text(lbl_cal_hint, "Calibration failed - tap again");
    cal_place(0);
    Serial.println("touch calibration failed");
  }
}

void ui_show_calibration() {
  lv_obj_t* scr = lv_screen_active();
  lv_obj_clean(scr);
  lv_obj_set_style_bg_color(scr, lv_color_hex(C_BG), 0);

  lv_obj_t* t = mk_label(scr, "Touch calibration", &lv_font_montserrat_20, C_TEXT);
  lv_obj_align(t, LV_ALIGN_TOP_MID, 0, 12);

  lv_obj_t* s = mk_label(scr, "Tap each cross firmly, in order", &lv_font_montserrat_12, C_DIM);
  lv_obj_align(s, LV_ALIGN_TOP_MID, 0, 44);

  lbl_cal_hint = mk_label(scr, "", &lv_font_montserrat_12, C_AMBER);
  lv_obj_align(lbl_cal_hint, LV_ALIGN_BOTTOM_MID, 0, -12);

  calH = lv_obj_create(scr);
  lv_obj_set_size(calH, 28, 4);
  lv_obj_set_style_bg_color(calH, lv_color_hex(C_BLUE), 0);
  lv_obj_set_style_border_width(calH, 0, 0);
  lv_obj_set_style_radius(calH, 2, 0);

  calV = lv_obj_create(scr);
  lv_obj_set_size(calV, 4, 28);
  lv_obj_set_style_bg_color(calV, lv_color_hex(C_BLUE), 0);
  lv_obj_set_style_border_width(calV, 0, 0);
  lv_obj_set_style_radius(calV, 2, 0);

  calStep = 0;
  calArmed = true;
  cal_place(0);

  if (calTimer) lv_timer_del(calTimer);
  calTimer = lv_timer_create(cal_poll, 30, nullptr);
}
