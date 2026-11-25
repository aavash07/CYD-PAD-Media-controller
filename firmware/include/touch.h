#pragma once
#include <Arduino.h>

void touch_begin();

/* Raw sample. Returns true while the panel is pressed. No calibration
 * applied - the calibration wizard works on these values. */
bool touch_raw(uint16_t* rx, uint16_t* ry);

/* Calibrated screen coordinates (0..319, 0..239). Returns false if not
 * pressed or if the panel has never been calibrated. */
bool touch_read(int* x, int* y);

bool touch_calibrated();
void touch_get_cal(float out[6]);
void touch_set_cal(const float in[6]);
void touch_clear_cal();
