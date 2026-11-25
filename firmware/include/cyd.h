#pragma once
#include <Arduino.h>

/* Pin map for ESP32-2432S028R (CYD).
 * The display pins live in platformio.ini because TFT_eSPI needs them as
 * build flags. Everything else is here. */

/* ---- Display ---- */
#define CYD_TFT_BL   21   /* backlight, active HIGH. #1 cause of a dark screen. */
#define CYD_W        320  /* landscape */
#define CYD_H        240

/* ---- Touch (XPT2046, bit-banged: separate pins from the display) ---- */
#define TP_CLK   25
#define TP_MOSI  32
#define TP_MISO  39   /* input only */
#define TP_CS    33
#define TP_IRQ   36   /* input only, no pull-up */

/* ---- Onboard extras ---- */
#define SPK_PIN  26   /* FM8002A amp input (DAC / LEDC) */
#define LED_R    4    /* RGB LED, ACTIVE LOW */
#define LED_G    16
#define LED_B    17
#define LDR_PIN  34

/* ---- Free pins, if you need them ---- */
/* IO22 (CN1 + P3), IO27 (CN1, 3.3V present) -> good I2C pair
 * IO35 input only (P3)
 * SD card: CS 5, SCK 18, MISO 19, MOSI 23 (separate VSPI bus) */
