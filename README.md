# CYD Pad — WiFi soundboard & macro pad

A touch soundboard for Windows built on the **ESP32-2432S028R** ("Cheap Yellow Display",
sold as *Tenstar ESP32 LVGL 2.8" 240×320 WiFi/Bluetooth dev board*).

Tap a pad on the device → the Windows agent plays a sound, toggles your mic, switches an
OBS scene, or launches an app. The device shows link state, mic state and now-playing.

```
  ┌──────────────┐   WebSocket :81    ┌───────────────┐   pycaw / SendInput   ┌─────────┐
  │  CYD (ESP32) │ ─────────────────► │  agent.py     │ ────────────────────► │ Windows │
  │  LVGL touch  │ ◄───────────────── │  (tray app)   │ ◄──────────────────── │  APIs   │
  └──────────────┘   state / toast    └───────────────┘                       └─────────┘
```

The ESP32 has **no USB device peripheral** (the USB port is a CH340 serial chip), so it can
never act as a USB keyboard. WiFi + a small agent is what makes a real soundboard possible.

## Layout

```
firmware/            PlatformIO project (ESP32)
  platformio.ini     CYD pins as build flags - never edit User_Setup.h
  lv_conf.h          trimmed LVGL config (40KB heap, 16-bit colour)
                     force-included via `-include`, see note in the file
  include/cyd.h      pin map
  src/main.cpp       LVGL bring-up, flush, backlight
  src/touch.cpp      bit-banged XPT2046 + calibration storage (NVS)
  src/ui.cpp         4 tabs, buttons, calibration wizard
  src/net.cpp        captive portal, mDNS, WebSocket server, test page
agent/
  agent.py           Windows agent
  config.json        sfx / scenes / apps mapping
  requirements.txt
```

## 1. Flash the firmware

Needs [PlatformIO](https://platformio.org/) (`pip install platformio`, or the VS Code extension).

```powershell
cd firmware
pio run -t upload
pio device monitor
```

First boot:

1. **Touch calibration wizard** — tap the four crosses firmly, in order. The result is
   stored in NVS; you only do this once. (Delete with a long-press-free reflash of NVS:
   `pio run -t erase`.)
2. **WiFi setup** — the device starts an AP called `CYD-Pad`. Join it from your phone,
   pick your **2.4 GHz** network, save. It reboots onto your LAN as `cyd-pad.local`.

If it already has credentials it just connects. If the screen stays dark, see
*Troubleshooting*.

## 2. Run the agent

```powershell
cd agent
py -m pip install -r requirements.txt
py agent.py --tray
```

It resolves `cyd-pad.local` (mDNS, or zeroconf discovery as a fallback), connects, and
reconnects forever with backoff. Edit `config.json` to point the pads at your files.

You can test the link with no agent at all: open `http://cyd-pad.local/test` in a browser —
it connects to the same WebSocket and echoes every tap, and can send fake state back.

## 3. Make the pads yours

**Sounds** — `config.json` → `sfx`. Keys are `1`–`9`, matching the SFX tab. WAV works
everywhere; MP3/OGG need `pygame` installed.

**Scenes** — `config.json` → `scenes`. Each entry has a name and a list of actions:

| action | fields | does |
|---|---|---|
| `obs_scene` | `scene` | switches OBS program scene (needs OBS WebSocket + password) |
| `run` | `cmd` | launches a program or script |
| `combo` | `keys` | sends a key combo, e.g. `["ctrl","shift","m"]` |
| `mute_mic` | `value` | sets mic mute |
| `key` | `key` | one media key: `playpause`, `next`, `prev`, `volup`, `voldown`, `volmute` |

**Apps** — `config.json` → `apps`, keyed `1`–`4`.

## Command reference

| Pad | id sent |
|---|---|
| Media prev / play / next | `media.prev`, `media.playpause`, `media.next` |
| Volume − / mute / + | `vol.down`, `vol.mute`, `vol.up` |
| Big mic button | `mic.toggle` |
| Hold to talk | `mic.ptt_on` / `mic.ptt_off` (press / release) |
| Deafen | `out.toggle` |
| SFX 1–9 | `sfx.1` … `sfx.9` |
| Scenes 1–4 | `scene.1` … `scene.4` |

Messages are single JSON objects over `ws://HOST:81/`:

```json
{"t":"cmd","id":"mic.toggle"}
{"t":"state","mic":true,"now":"Daft Punk - One More Time"}
{"t":"toast","text":"hello"}
{"t":"hi","dev":"cyd-pad","fw":"0.1"}
```

Mic mute uses the **default capture device**, so Discord, Zoom and Teams all go silent —
unlike `Win+Alt+K`, which only works in apps that implement it.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Screen dark, sketch runs | Backlight. `GPIO21` must be HIGH — handled in `main.cpp`, but check your revision's pin. |
| Colours wrong / inverted | Toggle `-DCYD_INVERT_COLORS=1` in `platformio.ini`. |
| Blank or garbled, ILI9341 selected | Some batches ship **ST7789**. Replace `-DILI9341_DRIVER=1` with `-DST7789_DRIVER=1`. |
| Touch offset or mirrored | Re-run calibration: erase NVS (`pio run -t erase`) and reboot. |
| Touch erratic | Keep the panel's ribbon away from the WiFi antenna; the XPT2046 is bit-banged at ~1 MHz by design. |
| `cyd-pad.local` not found | Put the IP in `config.json` → `host`, or install `zeroconf`. |
| Agent says mic mute disabled | `py -m pip install pycaw comtypes`. |
| `PC agent offline` toast | Agent not running, or Windows firewall blocking inbound on 81. |
| Flash overflow | Already using `huge_app.csv` (3 MB). Bigger fonts/JPEGs will need a custom partition. |
| `undefined reference to lv_font_montserrat_NN` + `dram0_0_seg overflow` | LVGL is not seeing `lv_conf.h`. It must stay in `firmware/` (next to `platformio.ini`) because it is force-included with `-include lv_conf.h`; moving it into `include/` breaks library builds. |

## Notes / limits

- **No PSRAM** → LVGL uses a 40-line partial buffer (25.6 KB). Don't try a full framebuffer.
- **No OTA** with `huge_app.csv`. For OTA, switch to a custom partition table with two app
  slots (2×1.4 MB) and drop some LVGL fonts.
- **2.4 GHz WiFi only.**
- Still needs USB power; "wireless" means no data cable.
- The SD slot is on its own SPI bus (VCS 5 / SCK 18 / MISO 19 / MOSI 23) if you want to load
  sounds or images locally later.

## Next steps

1. Flashing the agent as a startup shortcut (`shell:startup`).
2. Pushing real now-playing text via Windows SMTC (`winsdk`) instead of the empty string.
3. A long-press on the mic button for a hardware-level "panic" that also closes the mic app.
4. 3D-printed case — plenty of CYD designs exist.
