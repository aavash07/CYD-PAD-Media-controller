#pragma once
#include <Arduino.h>

void ui_begin();              /* build the normal UI */
void ui_show_calibration();   /* first-boot / manual touch calibration */
void ui_set_link(bool up, int rssi);
void ui_set_mic(bool muted);
void ui_set_now(const char* text);
void ui_toast(const char* text);
