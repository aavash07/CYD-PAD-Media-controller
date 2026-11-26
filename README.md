# CYD Pad — WiFi soundboard & macro pad

A touch soundboard for Windows built on the **ESP32-2432S028R** ("Cheap Yellow Display",
sold as *Tenstar ESP32 LVGL 2.8" 240×320 WiFi/Bluetooth dev board*).

Tap a pad on the device → the Windows agent plays a sound, toggles your mic, or launches an
app. The device shows link state, mic state, now-playing title, progress and album art.

```
  ┌──────────────┐   WebSocket :81    ┌───────────────┐   pycaw / SendInput   ┌─────────┐
  │  CYD (ESP32) │ ─────────────────► │  agent.py     │ ────────────────────► │ Windows │
  │  LVGL touch  │ ◄───────────────── │  (tray app)   │ ◄──────────────────── │  APIs   │
  └──────────────┘   state / toast    └───────────────┘                       └─────────┘
```

The ESP32 has **no USB device peripheral** (the USB port is a CH340 serial chip), so it can
never act as a USB keyboard. WiFi + a small agent is what makes a real soundboard possible.

**Verified on this board:** `ESP32-D0WD-V3 rev 3.1`, 4 MB flash, MAC `c8:85:41:dc:99:58`,
**two USB sockets → ST7789 panel**, CH340 on a COM port, auto-reset half-wired
(`RTS→EN` yes, `DTR→GPIO0` no). Firmware 0.1, 32.5% RAM / 40.3% flash of a 3 MB app slot.

## Layout

```
firmware/            PlatformIO project (ESP32)
  platformio.ini     CYD pins as build flags - never edit User_Setup.h
  lv_conf.h          trimmed LVGL config (40KB heap, 16-bit colour)
                     force-included via `-include`, see note in the file
  flash.ps1          flash without PlatformIO's uploader (see "Flashing")
  bootmode.ps1       report which boot mode the chip came up in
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

Needs [PlatformIO](https://platformio.org/) (`pip install platformio`) to **build**.

```powershell
cd firmware
python -m platformio run        # build
.\flash.ps1                     # flash
```

**Do not use `pio run -t upload` on this board.** It fails with
`Wrong boot mode detected (0x13)`, and it cannot be fixed with
`upload_flags = --before=no_reset` because PlatformIO appends its own
`--before default_reset` *after* your flags — last one wins.

Why: the CYD's auto-reset circuit is only half populated. `RTS -> EN` is wired,
so esptool can reset the chip; `DTR -> GPIO0` is not, so it cannot select
download mode. You supply the missing half with the button:

> **Hold BOOT → tap RST → release RST → release BOOT**

`flash.ps1` just calls esptool directly with `--before=no_reset`, which expects
the chip to already be in the loader. Run it after the sequence above; it retries
so you can do the sequence while it waits. `bootmode.ps1` prints the boot line
(`boot:0x3` = loader, `boot:0x13` = normal boot) if you want to confirm.

First boot:

1. **Touch calibration wizard** — tap the four crosses firmly, in order. The hint
   line shows `Recorded 1 of 4`, and a tap that lands on an already-recorded
   corner is rejected with `Same spot as before`. The result is stored in NVS;
   you only do this once. Erase with `python -m platformio run -t erase`.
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

**Sounds** — `config.json` → `sfx`. Keys are `1`–`9`. WAV works everywhere; MP3/OGG need
`pygame` installed. There is no SFX tab on the pad any more; these fire from `{"t":"cmd","id":"sfx.1"}`
or from a scene action.

**Scenes** — `config.json` → `scenes`. There is no Scene tab on the pad right now; these are
agent-side only and can be triggered by sending `{"t":"cmd","id":"scene.1"}`. Each entry has a
name and a list of actions:

| action | fields | does |
|---|---|---|
| `run` | `cmd` | launches a program or script |
| `combo` | `keys` | sends a key combo, e.g. `["ctrl","shift","m"]` |
| `mute_mic` | `value` | sets mic mute |
| `key` | `key` | one media key: `playpause`, `next`, `prev`, `volup`, `voldown`, `volmute` |

**Apps** — configure the four app buttons on the pad's APPS tab through
**http://127.0.0.1:8777** (or right-click the tray icon → *App buttons…*). Fill in a name and an
`.exe` path or command per slot, then hit **Save apps**. Empty slots stay disabled. The APPS tab
also has **Task Mgr** and **Kill Task** controls: Task Mgr opens Windows Task Manager, and Kill
Task closes the window in focus (WM_CLOSE, force-ended after two seconds if it stays open), falling back to the last app launched from the pad. It closes whatever window is focused on the PC, so click the app you want closed first, or just after launching it from the pad. The agent
writes `config.json` and pushes app names to the device, so no reflash or restart is needed.

## Command reference

| Pad | id sent |
|---|---|
| Media prev / play / next | `media.prev`, `media.playpause`, `media.next` |
| Volume − / mute / + | `vol.down`, `vol.mute`, `vol.up` |
| Big mic button | `mic.toggle` |
| Hold to talk | `mic.ptt_on` / `mic.ptt_off` (press / release) |
| Deafen | `out.toggle` |
| SFX 1–9 | `sfx.1` … `sfx.9` |
| Apps 1–4 | `app.1` … `app.4` |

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
| Garbage / random pixels / diagonal stripes | **Wrong display driver.** Two USB sockets (micro-USB + USB-C) = `-DST7789_DRIVER=1`; one micro-USB only = `-DILI9341_DRIVER=1`. This board is ST7789. |
| Colours wrong / inverted | Toggle `-DCYD_INVERT_COLORS=1` in `platformio.ini`. |
| Red and blue swapped, rest correct | Add `-DTFT_RGB_ORDER=TFT_BGR`. |
| Still garbled after fixing the driver | Drop `-DSPI_FREQUENCY=40000000` to `27000000`. |
| Touch offset or mirrored | Re-run calibration: erase NVS (`python -m platformio run -t erase`) and reboot. |
| Touch completely dead | Check the XPT2046 read: it returns BUSY + 12 data bits, so clock **16** bits and shift off 3, and do a settle read after every channel switch. Set `-DTOUCH_DEBUG=1` to print raw samples. |
| `Wrong boot mode detected (0x13)` | Use `.\flash.ps1`, not `pio run -t upload`. See *Flashing*. |
| `Access to the port 'COM7' is denied` | Another process holds it — often a hidden Copilot PowerShell session with a leaked `SerialPort`. Find it: `& "$env:TEMP\handle64.exe" -accepteula -a Serial`, then kill that PID. Never Ctrl+C a script that owns the port; it skips `$sp.Close()`. |
| `nvs_open failed: NOT_FOUND` / `nvs_get_str len fail` | Benign on first boot — the namespace or key doesn't exist yet. Already avoided by opening readwrite and checking `isKey()`. |
| `cyd-pad.local` not found | Put the IP in `config.json` → `host`, or install `zeroconf`. Windows mDNS is unreliable; check `arp -a` for the ESP32 MAC instead. |
| Agent says mic mute disabled | `py -m pip install pycaw comtypes`. |
| `PC agent offline` toast | Agent not running, or Windows firewall blocking inbound on 81. |
| Agent can't reach the board | Disconnect the VPN (Surfshark/OpenVPN can block LAN traffic). |
| Flash overflow | Already using `huge_app.csv` (3 MB). Bigger fonts/JPEGs will need a custom partition. |
| `undefined reference to lv_font_montserrat_NN` + `dram0_0_seg overflow` | LVGL is not seeing `lv_conf.h`. It must stay in `firmware/` (next to `platformio.ini`) because it is force-included with `-include lv_conf.h`; moving it into `include/` breaks library builds. |

## Notes / limits

- **No PSRAM** → LVGL uses a 24-line partial buffer (15.4 KB). Don't try a full framebuffer.
- **No OTA** with `huge_app.csv`. For OTA, switch to a custom partition table with two app
  slots (2×1.4 MB) and drop some LVGL fonts.
- **2.4 GHz WiFi only.**
- Still needs USB power; "wireless" means no data cable.
- The SD slot is on its own SPI bus (VCS 5 / SCK 18 / MISO 19 / MOSI 23) if you want to load
  sounds or images locally later.
- `-DTOUCH_DEBUG=1` in `platformio.ini` prints raw touch samples every 400 ms. Remove it once
  calibration is done — it's noisy and costs a little CPU.

## Next steps

1. Flashing the agent as a startup shortcut (`shell:startup`).
2. Pushing real now-playing text via Windows SMTC (`winsdk`) instead of the empty string.
3. A long-press on the mic button for a hardware-level "panic" that also closes the mic app.
4. 3D-printed case — plenty of CYD designs exist.
