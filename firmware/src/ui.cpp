#include "ui.h"
#include "net.h"
#include "cyd.h"
#include "touch.h"
#include "mic_icon.h"

#include <lvgl.h>
#include <math.h>
#include <esp_heap_caps.h>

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

#define NTABS 3
#define TABBAR_H 30
#define TOP_PAD  18   /* clears the floating link icon */

/* Album art: 160x120 RGB565 = 38,400 B, drawn at 2x. Sent in chunks because
 * the WebSocket library caps a frame at 15 KB. Keep ART_CHUNK in sync with
 * agent.py. */
#define ART_W 160
#define ART_H 120
#define ART_CHUNK 8192

static lv_obj_t* pages[NTABS];
static lv_obj_t* tabs[NTABS];
static lv_obj_t* lbl_link;
static lv_obj_t* lbl_toast;
static lv_obj_t* btn_mic;
static lv_obj_t* lbl_mic;
static lv_obj_t* lbl_now;
static lv_obj_t* lbl_artist;
static lv_obj_t* lbl_cal_hint;
static lv_obj_t* bar_progress;
static lv_obj_t* full_art;
static lv_obj_t* lbl_app[4];
/* Allocated from the heap at boot: 38.4 KB in .bss overflows dram0_0_seg. */
static uint16_t* art_buffer = nullptr;
static lv_image_dsc_t art_dsc;
static lv_image_dsc_t mic_big_dsc;
static lv_image_dsc_t mic_small_dsc;
static uint32_t art_mask = 0;

static int  curTab   = 0;
static bool micMuted = false;
static uint32_t toastUntil = 0;
static bool art_ready = false;
static bool media_active = false;
static bool current_now_set = false;
static uint32_t current_now_hash = 0;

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

/* Frosted-glass button: translucent tint, hairline highlight, soft shadow. */
static lv_obj_t* glass_btn(lv_obj_t* parent, int x, int y, int w, int h,
                           uint32_t tint) {
  lv_obj_t* b = lv_button_create(parent);
  lv_obj_set_pos(b, x, y);
  lv_obj_set_size(b, w, h);
  lv_obj_set_style_bg_color(b, lv_color_hex(tint), 0);
  lv_obj_set_style_bg_opa(b, LV_OPA_50, 0);
  lv_obj_set_style_bg_color(b, lv_color_lighten(lv_color_hex(tint), 40),
                            LV_STATE_PRESSED);
  lv_obj_set_style_bg_opa(b, LV_OPA_80, LV_STATE_PRESSED);
  lv_obj_set_style_radius(b, 14, 0);
  lv_obj_set_style_border_width(b, 1, 0);
  lv_obj_set_style_border_color(b, lv_color_hex(0xFFFFFF), 0);
  lv_obj_set_style_border_opa(b, LV_OPA_20, 0);
  lv_obj_set_style_shadow_width(b, 10, 0);
  lv_obj_set_style_shadow_color(b, lv_color_hex(0x000000), 0);
  lv_obj_set_style_shadow_opa(b, LV_OPA_30, 0);
  lv_obj_set_style_shadow_ofs_y(b, 3, 0);
  lv_obj_set_style_pad_all(b, 0, 0);
  return b;
}

static lv_obj_t* mk_icon_btn(lv_obj_t* parent, int x, int y, int w, int h,
                             const char* icon, const char* txt,
                             const char* id, uint32_t col) {
  lv_obj_t* b = glass_btn(parent, x, y, w, h, col);

  bool hasText = txt && *txt;
  const lv_font_t* iconFont;
  if (h >= 76)                          iconFont = &lv_font_montserrat_28;
  else if (h >= 54 && !hasText)         iconFont = &lv_font_montserrat_28;
  else if (h >= 50)                     iconFont = &lv_font_montserrat_20;
  else                                  iconFont = &lv_font_montserrat_16;

  lv_obj_t* iconLabel = lv_label_create(b);
  lv_label_set_text(iconLabel, icon);
  lv_obj_set_style_text_font(iconLabel, iconFont, 0);
  lv_obj_set_style_text_color(iconLabel, lv_color_hex(C_TEXT), 0);
  lv_obj_set_style_text_align(iconLabel, LV_TEXT_ALIGN_CENTER, 0);
  lv_obj_set_width(iconLabel, w);

  if (hasText) {
    lv_obj_align(iconLabel, LV_ALIGN_TOP_MID, 0, (h >= 76) ? 10 : 3);

    lv_obj_t* textLabel = lv_label_create(b);
    lv_label_set_text(textLabel, txt);
    lv_obj_set_style_text_font(textLabel, &lv_font_montserrat_12, 0);
    lv_obj_set_style_text_color(textLabel, lv_color_hex(C_TEXT), 0);
    lv_obj_align(textLabel, LV_ALIGN_BOTTOM_MID, 0, -4);
    lv_obj_set_style_text_align(textLabel, LV_TEXT_ALIGN_CENTER, 0);
    lv_obj_set_width(textLabel, w - 6);
    lv_label_set_long_mode(textLabel, LV_LABEL_LONG_DOT);
  } else {
    lv_obj_center(iconLabel);
  }

  if (id) lv_obj_add_event_cb(b, cmd_cb, LV_EVENT_CLICKED, (void*)id);
  return b;
}

/* Big mic button: real bitmap (the built-in font has no mic glyph). */
static lv_obj_t* mk_mic_btn(lv_obj_t* parent, int x, int y, int w, int h) {
  lv_obj_t* b = glass_btn(parent, x, y, w, h, C_GREEN);

  lv_obj_t* img = lv_image_create(b);
  lv_image_set_src(img, &mic_big_dsc);
  lv_obj_set_style_image_recolor(img, lv_color_white(), 0);
  lv_obj_set_style_image_recolor_opa(img, LV_OPA_COVER, 0);
  lv_obj_align(img, LV_ALIGN_LEFT_MID, 26, 0);

  lv_obj_t* l = mk_label(b, "MIC LIVE", &lv_font_montserrat_20, C_TEXT);
  lv_obj_align(l, LV_ALIGN_LEFT_MID, 88, 0);

  lv_obj_add_event_cb(b, cmd_cb, LV_EVENT_CLICKED, (void*)"mic.toggle");
  return b;
}

static void tab_cb(lv_event_t* e) {
  int i = (int)(intptr_t)lv_event_get_user_data(e);
  curTab = i;
  for (int k = 0; k < NTABS; k++) {
    if (k == i) lv_obj_remove_flag(pages[k], LV_OBJ_FLAG_HIDDEN);
    else        lv_obj_add_flag(pages[k], LV_OBJ_FLAG_HIDDEN);

    lv_obj_set_style_bg_color(tabs[k],
        lv_color_hex(k == i ? C_BLUE : C_BAR), 0);
    lv_obj_set_style_bg_opa(tabs[k], k == i ? LV_OPA_90 : LV_OPA_0, 0);
  }
  beep();
}

/* ------------------------------------------------------------------ pages */

static lv_obj_t* new_page(lv_obj_t* scr) {
  lv_obj_t* p = lv_obj_create(scr);
  lv_obj_set_pos(p, 0, 0);
  lv_obj_set_size(p, CYD_W, CYD_H - TABBAR_H);
  lv_obj_set_style_bg_color(p, lv_color_hex(C_BG), 0);
  lv_obj_set_style_bg_opa(p, LV_OPA_20, 0);
  lv_obj_set_style_border_width(p, 0, 0);
  lv_obj_set_style_radius(p, 0, 0);
  lv_obj_set_style_pad_all(p, 0, 0);
  lv_obj_clear_flag(p, LV_OBJ_FLAG_SCROLLABLE);
  return p;
}

static void build_media(lv_obj_t* p) {
  mk_icon_btn(p, 10, TOP_PAD + 2, 92, 60, LV_SYMBOL_PREV, "", "media.prev", C_PANEL);
  mk_icon_btn(p, 114, TOP_PAD + 2, 92, 60, LV_SYMBOL_PLAY, "", "media.playpause", C_BLUE);
  mk_icon_btn(p, 218, TOP_PAD + 2, 92, 60, LV_SYMBOL_NEXT, "", "media.next", C_PANEL);

  lv_obj_t* nowCard = lv_obj_create(p);
  lv_obj_set_pos(nowCard, 10, 84);
  lv_obj_set_size(nowCard, 300, 56);
  lv_obj_set_style_bg_color(nowCard, lv_color_hex(C_BG), 0);
  lv_obj_set_style_bg_opa(nowCard, LV_OPA_60, 0);
  lv_obj_set_style_radius(nowCard, 12, 0);
  lv_obj_set_style_border_width(nowCard, 1, 0);
  lv_obj_set_style_border_color(nowCard, lv_color_hex(0xFFFFFF), 0);
  lv_obj_set_style_border_opa(nowCard, LV_OPA_20, 0);
  lv_obj_set_style_pad_all(nowCard, 0, 0);

  lbl_now = mk_label(nowCard, "No media playing", &lv_font_montserrat_12, C_TEXT);
  lv_obj_set_width(lbl_now, 288);
  lv_obj_set_height(lbl_now, 16);
  lv_obj_align(lbl_now, LV_ALIGN_TOP_LEFT, 6, 5);
  lv_label_set_long_mode(lbl_now, LV_LABEL_LONG_DOT);

  lbl_artist = mk_label(nowCard, "", &lv_font_montserrat_12, C_DIM);
  lv_obj_set_width(lbl_artist, 288);
  lv_obj_set_height(lbl_artist, 16);
  lv_obj_align(lbl_artist, LV_ALIGN_TOP_LEFT, 6, 21);
  lv_label_set_long_mode(lbl_artist, LV_LABEL_LONG_DOT);

  bar_progress = lv_bar_create(nowCard);
  lv_obj_set_pos(bar_progress, 6, 44);
  lv_obj_set_size(bar_progress, 288, 5);
  lv_bar_set_range(bar_progress, 0, 1000);
  lv_bar_set_value(bar_progress, 0, LV_ANIM_OFF);
  lv_obj_set_style_bg_color(bar_progress, lv_color_hex(0x2A323C), LV_PART_MAIN);
  lv_obj_set_style_bg_color(bar_progress, lv_color_hex(C_BLUE), LV_PART_INDICATOR);

  mk_icon_btn(p, 10, 146, 92, 56, LV_SYMBOL_MINUS, "- 5 SEC", "media.seek_back", C_PANEL);
  mk_icon_btn(p, 114, 146, 92, 56, LV_SYMBOL_MUTE, "", "vol.mute", C_PANEL);
  mk_icon_btn(p, 218, 146, 92, 56, LV_SYMBOL_PLUS, "+ 5 SEC", "media.seek_forward", C_PANEL);
}

static void build_mic(lv_obj_t* p) {
  btn_mic = mk_mic_btn(p, 10, TOP_PAD + 2, 300, 104);
  lbl_mic = lv_obj_get_child(btn_mic, 1);

  lv_obj_t* ptt = mk_icon_btn(p, 10, 128, 145, 56, "", "HOLD",
                              nullptr, C_TEAL);
  lv_obj_t* pttIcon = lv_image_create(ptt);
  lv_image_set_src(pttIcon, &mic_small_dsc);
  lv_obj_set_style_image_recolor(pttIcon, lv_color_white(), 0);
  lv_obj_set_style_image_recolor_opa(pttIcon, LV_OPA_COVER, 0);
  lv_obj_align(pttIcon, LV_ALIGN_LEFT_MID, 14, 0);
  lv_obj_t* pttLbl = lv_obj_get_child(ptt, 1);
  lv_obj_align(pttLbl, LV_ALIGN_LEFT_MID, 56, 0);
  lv_obj_add_event_cb(ptt, [](lv_event_t* e) { net_send_cmd("mic.ptt_on"); }, LV_EVENT_PRESSED, nullptr);
  lv_obj_add_event_cb(ptt, [](lv_event_t* e) { net_send_cmd("mic.ptt_off"); }, LV_EVENT_RELEASED, nullptr);

  mk_icon_btn(p, 165, 128, 145, 56, LV_SYMBOL_MUTE, "DEAFEN", "out.toggle", C_PANEL);
}

static void build_apps(lv_obj_t* p) {
  static const char* icons[4] = {
    LV_SYMBOL_SETTINGS, LV_SYMBOL_HOME, LV_SYMBOL_LIST, LV_SYMBOL_FILE
  };
  static const char* ids[4] = {"app.1","app.2","app.3","app.4"};
  for (int i = 0; i < 4; i++) {
    int x = 10 + (i % 2) * 150;
    int y = TOP_PAD + 2 + (i / 2) * 68;
    char txt[10];
    snprintf(txt, sizeof(txt), "APP %d", i + 1);
    lv_obj_t* b = mk_icon_btn(p, x, y, 140, 62, icons[i], txt, ids[i], C_TEAL);
    lbl_app[i] = lv_obj_get_child(b, 1);
  }
  mk_icon_btn(p, 10, 160, 145, 42, LV_SYMBOL_LIST, "TASK MGR",
              "app.task_manager", C_BLUE);
  mk_icon_btn(p, 165, 160, 145, 42, LV_SYMBOL_CLOSE, "KILL TASK",
              "app.kill_task", C_RED);
}

/* ------------------------------------------------------------------- toast */

static void toast_tick(lv_timer_t*) {
  if (toastUntil && millis() > toastUntil) {
    toastUntil = 0;
    lv_label_set_text(lbl_toast, "");
    lv_obj_set_style_bg_opa(lbl_toast, LV_OPA_TRANSP, 0);
  }
}

void ui_toast(const char* text) {
  if (!lbl_toast) return;
  lv_label_set_text(lbl_toast, text);
  lv_obj_set_style_bg_opa(lbl_toast, LV_OPA_60, 0);
  toastUntil = millis() + 1600;
}

/* -------------------------------------------------------------------- api */

void ui_set_link(bool up, int rssi) {
  (void)rssi;
  if (!lbl_link) return;
  lv_label_set_text(lbl_link, LV_SYMBOL_WIFI);
  lv_obj_set_style_text_color(lbl_link, lv_color_hex(up ? C_GREEN : C_RED), 0);
  lv_obj_align(lbl_link, LV_ALIGN_TOP_RIGHT, -6, 1);
}

void ui_set_mic(bool muted) {
  micMuted = muted;
  if (!btn_mic) return;
  lv_obj_set_style_bg_color(btn_mic,
      lv_color_hex(muted ? C_RED : C_GREEN), 0);
  if (lbl_mic) lv_label_set_text(lbl_mic, muted ? "MIC MUTED" : "MIC LIVE");
}

void ui_set_app(int idx, const char* name) {
  if (idx < 0 || idx >= 4 || !lbl_app[idx]) return;
  if (name && *name) {
    lv_label_set_text(lbl_app[idx], name);
  } else {
    char b[8];
    snprintf(b, sizeof(b), "APP %d", idx + 1);
    lv_label_set_text(lbl_app[idx], b);
  }
}

void ui_clear_art() {
  art_ready = false;
  art_mask = 0;
  if (art_buffer) memset(art_buffer, 0, (size_t)ART_W * ART_H * 2);
  if (full_art) {
    lv_obj_add_flag(full_art, LV_OBJ_FLAG_HIDDEN);
    lv_obj_invalidate(full_art);
  }
}

void ui_set_now(const char* text) {
  const char* next = (text && *text) ? text : "";
  uint32_t hash = 2166136261u;
  for (const uint8_t* c = (const uint8_t*)next; *c; c++) {
    hash = (hash ^ *c) * 16777619u;
  }
  if (!current_now_set || hash != current_now_hash) {
    current_now_set = true;
    current_now_hash = hash;
    ui_clear_art();
  }
  media_active = *next != '\0';
  if (lbl_now) lv_label_set_text(lbl_now, media_active ? next : "No media playing");
  if (full_art) {
    if (media_active && art_ready) lv_obj_remove_flag(full_art, LV_OBJ_FLAG_HIDDEN);
    else                            lv_obj_add_flag(full_art, LV_OBJ_FLAG_HIDDEN);
  }
}

void ui_set_artist(const char* text) {
  if (lbl_artist) lv_label_set_text(lbl_artist, (text && *text) ? text : "");
}

void ui_set_progress(float position, float duration) {
  if (!bar_progress || duration <= 0.0f) {
    if (bar_progress) lv_bar_set_value(bar_progress, 0, LV_ANIM_OFF);
    return;
  }
  int value = (int)((position / duration) * 1000.0f);
  lv_bar_set_value(bar_progress, constrain(value, 0, 1000), LV_ANIM_OFF);
}

void ui_begin() {
  lv_obj_t* scr = lv_screen_active();
  lv_obj_clean(scr);
  lv_obj_set_style_bg_color(scr, lv_color_hex(C_BG), 0);

  /* Full-screen album art sits at the bottom of the z-order. Pages are
   * translucent, so the art reads as a dimmed backdrop behind the controls. */
  if (!art_buffer)
    art_buffer = (uint16_t*)heap_caps_malloc((size_t)ART_W * ART_H * 2,
                                             MALLOC_CAP_8BIT);

  art_dsc.header.magic = LV_IMAGE_HEADER_MAGIC;
  art_dsc.header.cf = LV_COLOR_FORMAT_RGB565;
  art_dsc.header.w = ART_W;
  art_dsc.header.h = ART_H;
  art_dsc.data_size = (size_t)ART_W * ART_H * 2;
  art_dsc.data = (const uint8_t*)art_buffer;

  mic_big_dsc.header.magic = LV_IMAGE_HEADER_MAGIC;
  mic_big_dsc.header.cf = LV_COLOR_FORMAT_A8;
  mic_big_dsc.header.w = MIC_ICON_48_W;
  mic_big_dsc.header.h = MIC_ICON_48_H;
  mic_big_dsc.data_size = sizeof(mic_icon_48);
  mic_big_dsc.data = mic_icon_48;

  mic_small_dsc.header.magic = LV_IMAGE_HEADER_MAGIC;
  mic_small_dsc.header.cf = LV_COLOR_FORMAT_A8;
  mic_small_dsc.header.w = MIC_ICON_32_W;
  mic_small_dsc.header.h = MIC_ICON_32_H;
  mic_small_dsc.data_size = sizeof(mic_icon_32);
  mic_small_dsc.data = mic_icon_32;

  full_art = nullptr;
  if (art_buffer) {
    full_art = lv_image_create(scr);
    lv_image_set_src(full_art, &art_dsc);
    lv_obj_set_pos(full_art, 0, 0);
    lv_obj_set_size(full_art, CYD_W, CYD_H);
    lv_image_set_inner_align(full_art, LV_IMAGE_ALIGN_CENTER);
    lv_image_set_scale(full_art, 512);  /* 160x120 -> 320x240 (256 = 1x) */
    if (art_ready) lv_obj_remove_flag(full_art, LV_OBJ_FLAG_HIDDEN);
    else           lv_obj_add_flag(full_art, LV_OBJ_FLAG_HIDDEN);
  }

  /* No status bar: a single floating link icon in the top-right corner. */
  lbl_link = mk_label(scr, LV_SYMBOL_WIFI, &lv_font_montserrat_12, C_GREEN);
  lv_obj_align(lbl_link, LV_ALIGN_TOP_RIGHT, -6, 1);

  /* pages */
  pages[0] = new_page(scr); build_media(pages[0]);
  pages[1] = new_page(scr); build_mic(pages[1]);
  pages[2] = new_page(scr); build_apps(pages[2]);

  /* tab bar - icon only, active tab is a solid accent pill */
  static const char* tab_icons[NTABS] = {
    LV_SYMBOL_AUDIO, "", LV_SYMBOL_LIST
  };
  const int tw = CYD_W / NTABS;
  for (int i = 0; i < NTABS; i++) {
    lv_obj_t* b = lv_button_create(scr);
    lv_obj_set_pos(b, i * tw, CYD_H - TABBAR_H);
    lv_obj_set_size(b, tw, TABBAR_H);
    lv_obj_set_style_bg_color(b, lv_color_hex(C_BLUE), 0);
    lv_obj_set_style_bg_opa(b, LV_OPA_0, 0);
    lv_obj_set_style_radius(b, 0, 0);
    lv_obj_set_style_border_width(b, 0, 0);
    lv_obj_set_style_shadow_width(b, 0, 0);
    lv_obj_set_style_pad_all(b, 0, 0);

    if (i == 1) {
      lv_obj_t* img = lv_image_create(b);
      lv_image_set_src(img, &mic_small_dsc);
      lv_obj_set_style_image_recolor(img, lv_color_white(), 0);
      lv_obj_set_style_image_recolor_opa(img, LV_OPA_COVER, 0);
      lv_image_set_scale(img, 192);          /* 32px bitmap -> 24px */
      lv_obj_center(img);
    } else {
      lv_obj_t* ic = lv_label_create(b);
      lv_label_set_text(ic, tab_icons[i]);
      lv_obj_set_style_text_font(ic, &lv_font_montserrat_20, 0);
      lv_obj_set_style_text_color(ic, lv_color_hex(C_TEXT), 0);
      lv_obj_center(ic);
    }

    lv_obj_add_event_cb(b, tab_cb, LV_EVENT_CLICKED, (void*)(intptr_t)i);
    tabs[i] = b;
  }

  /* toast overlay - dark pill so it stays readable over bright art */
  lbl_toast = mk_label(scr, "", &lv_font_montserrat_12, C_AMBER);
  lv_obj_set_pos(lbl_toast, 6, 1);
  lv_obj_set_style_bg_color(lbl_toast, lv_color_hex(0x000000), 0);
  lv_obj_set_style_bg_opa(lbl_toast, LV_OPA_TRANSP, 0);
  lv_obj_set_style_pad_all(lbl_toast, 3, 0);
  lv_obj_set_style_radius(lbl_toast, 6, 0);

  static bool timerMade = false;
  if (!timerMade) {
    lv_timer_create(toast_tick, 200, nullptr);
    timerMade = true;
  }

  curTab = 0;
  for (int k = 0; k < NTABS; k++) {
    if (k == 0) lv_obj_remove_flag(pages[k], LV_OBJ_FLAG_HIDDEN);
    else        lv_obj_add_flag(pages[k], LV_OBJ_FLAG_HIDDEN);
    lv_obj_set_style_bg_color(tabs[k], lv_color_hex(C_BLUE), 0);
    lv_obj_set_style_bg_opa(tabs[k], k == 0 ? LV_OPA_90 : LV_OPA_0, 0);
  }

  ui_set_mic(micMuted);

}

/* ------------------------------------------------------- touch calibration */

/* Screen targets, tapped in order. Wide spread = better conditioning. */
static const int CAL_PT[4][2] = {{40, 40}, {280, 40}, {40, 200}, {280, 200}};

static lv_obj_t* calH;
static lv_obj_t* calV;
static lv_obj_t* calDot;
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
    lv_obj_set_pos(calH, x - 18, y - 2);
    lv_obj_set_pos(calV, x - 2, y - 18);
    if (calDot) lv_obj_set_pos(calDot, x - 6, y - 6);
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

    float px = (float)ax / n;
    float py = (float)ay / n;

    /* The least-squares fit needs four DISTINCT corners. A duplicate tap makes
     * it fail with a vague message that looks exactly like a dead touch panel,
     * so reject the duplicate here and say why. */
    for (int i = 0; i < calStep; i++) {
      float dx = px - calRaw[i][0];
      float dy = py - calRaw[i][1];
      if (dx * dx + dy * dy < 40000.0f) {          /* < 200 raw units apart */
        calArmed = false;
        lv_label_set_text(lbl_cal_hint, "Same spot as before - aim for the cross");
        Serial.printf("cal reject: duplicate of point %d (x=%.0f y=%.0f)\n", i, px, py);
        return;
      }
    }

    calRaw[calStep][0] = px;
    calRaw[calStep][1] = py;
    Serial.printf("cal point %d: x=%.0f y=%.0f\n", calStep, px, py);
    calStep++;
    calArmed = false;

    if (calStep < 4) {
      cal_place(calStep);
      char b[40];
      snprintf(b, sizeof(b), "Recorded %d of 4 - tap cross %d", calStep, calStep + 1);
      lv_label_set_text(lbl_cal_hint, b);
      return;
    }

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
      if (calDot) lv_obj_add_flag(calDot, LV_OBJ_FLAG_HIDDEN);
      if (calTimer) { lv_timer_del(calTimer); calTimer = nullptr; }
      lv_timer_t* rt = lv_timer_create(cal_rebuild, 700, nullptr);
      lv_timer_set_repeat_count(rt, 1);   /* one-shot, or it rebuilds forever */
      Serial.println("touch calibrated");
    } else {
      calStep = 0;
      calArmed = true;
      cal_place(0);
      lv_label_set_text(lbl_cal_hint, "Fit failed - start again, tap each cross");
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

    calDot = lv_obj_create(scr);
    lv_obj_set_size(calDot, 12, 12);
    lv_obj_set_style_bg_color(calDot, lv_color_hex(C_TEXT), 0);
    lv_obj_set_style_border_width(calDot, 0, 0);
    lv_obj_set_style_radius(calDot, 6, 0);

    calStep = 0;
    calArmed = true;
    cal_place(0);

    if (calTimer) lv_timer_del(calTimer);
    calTimer = lv_timer_create(cal_poll, 30, nullptr);
  }

void ui_art_chunk(uint8_t idx, uint8_t total, const uint8_t* data, size_t len) {
  if (!art_buffer || !data || total == 0 || total > 32 || idx >= total) return;

  size_t off = (size_t)idx * ART_CHUNK;
  if (off + len > (size_t)ART_W * ART_H * 2) return;

  if (idx == 0) art_mask = 0;
  memcpy((uint8_t*)art_buffer + off, data, len);
  art_mask |= (uint32_t)1 << idx;

  uint32_t want = (total >= 32) ? 0xFFFFFFFFu : (((uint32_t)1 << total) - 1);
  if (art_mask == want) {
    art_ready = true;
    if (full_art && media_active) {
      lv_obj_remove_flag(full_art, LV_OBJ_FLAG_HIDDEN);
      lv_obj_invalidate(full_art);
    }
  }
}
