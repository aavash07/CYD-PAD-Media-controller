#pragma once
#include <Arduino.h>

void ui_begin();              /* build the normal UI */
void ui_show_calibration();   /* first-boot / manual touch calibration */
void ui_set_link(bool up, int rssi);
void ui_set_mic(bool muted);
void ui_set_now(const char* text);
void ui_set_artist(const char* text);
void ui_set_progress(float position, float duration);
void ui_clear_art();
void ui_toast(const char* text);
void ui_art_chunk(uint8_t idx, uint8_t total, const uint8_t* data, size_t len);
void ui_set_app(int idx, const char* name);
