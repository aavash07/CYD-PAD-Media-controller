/* Minimal lv_conf.h for the CYD.
 * Only overrides are listed; lv_conf_internal.h fills in every other default.
 * Keep this small - the ESP32 here has 520KB SRAM and no PSRAM.
 *
 * NOTE: this file lives next to platformio.ini and is force-included with
 * `-include lv_conf.h` (see platformio.ini). PlatformIO does not pass the
 * project include/ dir to library builds, so the normal LVGL lookup fails
 * silently on xtensa-gcc 8.4 and you get default settings instead.
 */
#ifndef LV_CONF_H
#define LV_CONF_H

/* ---- memory / core ---- */
/* 48KB supports the icon-card UI. If RAM or flash limits are exceeded,
 * lower this after removing optional fonts or tabs. */
#define LV_MEM_SIZE          (48U * 1024U)
#define LV_USE_OS            LV_OS_NONE
#define LV_COLOR_DEPTH       16
#define LV_USE_LOG           0
#define LV_USE_ASSERT_NULL   1

/* ---- draw ---- */
#define LV_USE_DRAW_SW       1
#define LV_USE_THEME_DEFAULT 1
#define LV_USE_THEME_SIMPLE  1
#define LV_USE_FLEX          1
#define LV_USE_GRID          1

/* ---- widgets we actually use ---- */
#define LV_USE_LABEL         1
#define LV_USE_BUTTON        1
#define LV_USE_BAR           1
#define LV_USE_SLIDER        1
#define LV_USE_OBJ           1
#define LV_USE_CANVAS        1

/* ---- fonts ---- */
#define LV_FONT_MONTSERRAT_12 1
#define LV_FONT_MONTSERRAT_14 1
#define LV_FONT_MONTSERRAT_16 1
#define LV_FONT_MONTSERRAT_20 1
#define LV_FONT_MONTSERRAT_28 1
#define LV_FONT_DEFAULT &lv_font_montserrat_14

/* Demos off - flash space. */
#define LV_USE_DEMO_WIDGETS  0
#define LV_USE_DEMO_BENCHMARK 0

#endif /* LV_CONF_H */
