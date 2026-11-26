#!/usr/bin/env python3
"""
CYD Pad - Windows agent
=======================

Connects to the ESP32 soundboard over WiFi (WebSocket) and executes the
commands it sends. Runs in the tray, reconnects forever, no cloud.

  python agent.py                 # connect using config.json
  python agent.py --host 192.168.1.42
  python agent.py --tray          # also show a tray icon

Protocol (newline-free JSON over ws://HOST:81/):
  device -> agent   {"t":"cmd","id":"media.playpause"}
  agent  -> device  {"t":"state","mic":true,"now":"Artist - Title"}
                    {"t":"toast","text":"..."}
"""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import webbrowser
from pathlib import Path

LOG = logging.getLogger("cyd")
HERE = Path(__file__).resolve().parent
CFG_PATH = HERE / "config.json"

# Album art: must match firmware/src/ui.cpp (ART_W/ART_H/ART_CHUNK).
ART_W, ART_H = 160, 120
ART_CHUNK = 8192          # WebSocket frames are capped at 15 KB by the device
WEBUI_PORT = 8777

DEFAULT_CFG = {
    "host": "cyd-pad.local",
    "port": 81,
    "volume_mode": "hid",
    "obs": {"host": "127.0.0.1", "port": 4455, "password": ""},
    "sfx": {
        "1": "C:/sfx/applause.wav",
        "2": "C:/sfx/bruh.wav",
        "3": "C:/sfx/airhorn.wav",
    },
    "scenes": {
        "1": {"name": "OBS: Game", "actions": [{"type": "obs_scene", "scene": "Game"}]},
        "2": {"name": "OBS: BRB", "actions": [{"type": "obs_scene", "scene": "BRB"}]},
        "3": {"name": "Focus", "actions": [
            {"type": "mute_mic", "value": True},
            {"type": "run", "cmd": "notepad.exe"},
        ]},
        "4": {"name": "Discord mute", "actions": [{"type": "combo", "keys": ["ctrl", "shift", "m"]}]},
    },
    "apps": {},
}


# --------------------------------------------------------------------- config

def load_cfg() -> dict:
    if CFG_PATH.exists():
        try:
            cfg = json.loads(CFG_PATH.read_text(encoding="utf-8"))
        except Exception as e:
            LOG.error("config.json is not valid JSON: %s", e)
            sys.exit(1)
        for k, v in DEFAULT_CFG.items():
            cfg.setdefault(k, v)
        return cfg
    CFG_PATH.write_text(json.dumps(DEFAULT_CFG, indent=2), encoding="utf-8")
    LOG.info("wrote default %s - edit it to add your sounds", CFG_PATH.name)
    return dict(DEFAULT_CFG)


# ------------------------------------------------------------------ keyboard

if sys.platform == "win32":
    _user32 = ctypes.windll.user32
else:  # allows importing the file for a syntax check on other OSes
    _user32 = None

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002

VK_MEDIA = {
    "playpause": 0xB3,
    "next": 0xB0,
    "prev": 0xB1,
    "volup": 0xAF,
    "voldown": 0xAE,
    "volmute": 0xAD,
}

VK_NAMED = {
    "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B,
    "a": 0x41, "b": 0x42, "c": 0x43, "d": 0x44, "e": 0x45, "f": 0x46,
    "g": 0x47, "h": 0x48, "i": 0x49, "j": 0x4A, "k": 0x4B, "l": 0x4C,
    "m": 0x4D, "n": 0x4E, "o": 0x4F, "p": 0x50, "q": 0x51, "r": 0x52,
    "s": 0x53, "t": 0x54, "u": 0x55, "v": 0x56, "w": 0x57, "x": 0x58,
    "y": 0x59, "z": 0x5A, "space": 0x20, "enter": 0x0D, "esc": 0x1B,
    "tab": 0x09, "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73,
    "f5": 0x74, "f6": 0x75, "f7": 0x76, "f8": 0x77, "f9": 0x78,
}


def tap_vk(vk: int, extended: bool = True) -> None:
    if not _user32:
        return
    flags = KEYEVENTF_EXTENDEDKEY if extended else 0
    _user32.keybd_event(vk, 0, flags, 0)
    _user32.keybd_event(vk, 0, flags | KEYEVENTF_KEYUP, 0)


def send_combo(keys: list[str]) -> None:
    codes = [VK_NAMED[k.lower()] for k in keys if k.lower() in VK_NAMED]
    for c in codes:
        if _user32:
            _user32.keybd_event(c, 0, 0, 0)
    for c in reversed(codes):
        if _user32:
            _user32.keybd_event(c, 0, KEYEVENTF_KEYUP, 0)


# --------------------------------------------------------------------- audio

class Audio:
    """Endpoint mute for the default mic and speakers, via pycaw."""

    def __init__(self) -> None:
        self._mic = None
        self._spk = None
        self.ok = False
        try:
            import pycaw.pycaw  # noqa: F401
            self.ok = True
        except Exception as e:
            LOG.warning("pycaw unavailable (%s) - mic mute disabled", e)

    def _device(self, mic: bool):
        from pycaw.pycaw import AudioUtilities
        if mic:
            if hasattr(AudioUtilities, "GetMicrophone"):
                return AudioUtilities.GetMicrophone()
            for d in AudioUtilities.GetAllDevices():
                if "micro" in (d.FriendlyName or "").lower():
                    return d
            raise RuntimeError("no capture device found")
        return AudioUtilities.GetSpeakers()

    def _ep(self, mic: bool):
        from comtypes import CLSCTX_ALL, POINTER, cast
        from pycaw.pycaw import IAudioEndpointVolume
        dev = self._device(mic)
        itf = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        return cast(itf, POINTER(IAudioEndpointVolume))

    def endpoint(self, mic: bool):
        if not self.ok:
            return None
        if mic and self._mic is None:
            self._mic = self._ep(True)
        if not mic and self._spk is None:
            self._spk = self._ep(False)
        return self._mic if mic else self._spk

    def muted(self, mic: bool = True) -> bool:
        try:
            ep = self.endpoint(mic)
            return bool(ep.GetMute()) if ep else False
        except Exception as e:
            LOG.debug("mute read failed: %s", e)
            return False

    def set_muted(self, mic: bool, value: bool) -> None:
        try:
            ep = self.endpoint(mic)
            if ep:
                ep.SetMute(1 if value else 0, None)
        except Exception as e:
            LOG.warning("mute write failed: %s", e)

    def set_volume(self, delta: float) -> None:
        try:
            ep = self.endpoint(False)
            if not ep:
                return
            value = max(0.0, min(1.0, float(ep.GetMasterVolumeLevelScalar()) + delta))
            ep.SetMasterVolumeLevelScalar(value, None)
        except Exception as e:
            LOG.warning("volume write failed: %s", e)


class Sfx:
    """pygame.mixer if present (overlapping sounds), else winsound."""

    def __init__(self) -> None:
        self.pg = None
        try:
            import pygame
            pygame.mixer.init()
            self.pg = pygame
            LOG.info("sfx backend: pygame.mixer")
        except Exception:
            LOG.info("sfx backend: winsound (one sound at a time)")

    def play(self, path: str) -> None:
        if not path or not os.path.isfile(path):
            LOG.warning("sfx file not found: %s", path)
            return
        if self.pg:
            try:
                self.pg.mixer.Sound(path).play()
                return
            except Exception as e:
                LOG.warning("pygame failed (%s), falling back", e)
        import winsound
        winsound.PlaySound(path, winsound.SND_FILENAME | winsound.SND_ASYNC)


class Obs:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self.client = None
        self.failed = False
        self.next_retry = 0

    def set_scene(self, scene: str) -> None:
        import time
        now = time.monotonic()
        if self.failed and now < self.next_retry:
            return
        try:
            if not self.client:
                import obsws_python as obs
                self.client = obs.ReqClient(
                    host=self.cfg.get("host", "127.0.0.1"),
                    port=self.cfg.get("port", 4455),
                    password=self.cfg.get("password", ""),
                    timeout=3,
                )
            self.client.set_current_program_scene(scene)
            self.failed = False
            LOG.info("OBS scene -> %s", scene)
        except Exception as e:
            self.failed = True
            self.next_retry = now + 15
            LOG.warning("OBS unavailable (%s) - retrying in 15s", e)


class NowPlaying:
    """Best-effort Windows SMTC title polling."""

    def __init__(self) -> None:
        self.available = False
        try:
            from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager
            self.manager_class = GlobalSystemMediaTransportControlsSessionManager
            self.available = True
        except Exception:
            LOG.info("SMTC unavailable - now-playing will remain empty")

    async def get_text(self) -> str:
        if not self.available:
            return ""
        try:
            session = await self.get_session()
            if not session:
                return ""
            props = await session.try_get_media_properties_async()
            title = props.title or ""
            artist = props.artist or ""
            return f"{artist} - {title}" if artist and title else title
        except Exception:
            return ""

    async def get_info(self) -> dict:
        info = {"title": "", "artist": "", "album": "", "position": 0, "duration": 0, "art": ""}
        if not self.available:
            return info
        try:
            session = await self.get_session()
            if not session:
                return info

            props = await session.try_get_media_properties_async()
            timeline = session.get_timeline_properties()

            info["title"] = props.title or ""
            info["artist"] = props.artist or ""
            info["album"] = props.album_title or ""
            info["position"] = timeline.position.total_seconds()
            info["duration"] = max(timeline.end_time.total_seconds(), timeline.max_seek_time.total_seconds())
            info["_props"] = props
            return info
        except Exception:
            return info

    async def control(self, action: str) -> bool:
        """Control the active SMTC session. Returns True if a session handled it."""
        if not self.available:
            return False
        try:
            session = await self.get_session()
            if not session:
                return False

            if action in ("seek_back", "seek_forward"):
                timeline = session.get_timeline_properties()
                current_ticks = int(timeline.position.total_seconds() * 10_000_000)
                target_ticks = current_ticks + (-50_000_000 if action == "seek_back" else 50_000_000)
                target_ticks = max(0, target_ticks)
                return await session.try_change_playback_position_async(target_ticks)

            method = {
                "playpause": "try_toggle_play_pause_async",
                "next": "try_skip_next_async",
                "prev": "try_skip_previous_async",
            }.get(action)
            if not method:
                return False

            result = await getattr(session, method)()
            return bool(getattr(result, "value", True))
        except Exception as e:
            LOG.debug("SMTC control %s failed: %s", action, e)
            return False

    async def get_art(self, props) -> bytes:
        """Return 80x60 RGB565 cover-cropped artwork for the 320x240 display."""
        if not props.thumbnail:
            return b""
        try:
            import io
            from PIL import Image
            stream = await props.thumbnail.open_read_async()
            size = stream.size
            from winrt.windows.storage.streams import Buffer, InputStreamOptions
            buffer = Buffer(size)
            await stream.read_async(buffer, size, InputStreamOptions.NONE)

            image = Image.open(io.BytesIO(bytes(buffer))).convert("RGB")
            target_w, target_h = ART_W, ART_H
            scale = max(target_w / image.width, target_h / image.height)
            resized_w = max(target_w, int(image.width * scale))
            resized_h = max(target_h, int(image.height * scale))
            image = image.resize((resized_w, resized_h), Image.Resampling.LANCZOS)
            left = (resized_w - target_w) // 2
            top = (resized_h - target_h) // 2
            image = image.crop((left, top, left + target_w, top + target_h))

            raw = image.tobytes()          # RGB, 3 bytes per pixel
            pixels = bytearray(ART_W * ART_H * 2)
            offset = 0
            for i in range(0, len(raw), 3):
                r, g, b = raw[i], raw[i + 1], raw[i + 2]
                color = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
                pixels[offset] = color & 0xFF
                pixels[offset + 1] = (color >> 8) & 0xFF
                offset += 2
            return bytes(pixels)
        except Exception as e:
            LOG.debug("album art unavailable: %s", e)
            return b""

    async def get_session(self):
        manager = await self.manager_class.request_async()
        sessions = list(manager.get_sessions())
        if not sessions:
            return None

        best = None
        best_updated = None
        for session in sessions:
            try:
                updated = session.get_timeline_properties().last_updated_time
                if best is None or updated > best_updated:
                    best = session
                    best_updated = updated
            except Exception:
                continue
        return best

    def fetch_art_sync(self) -> bytes:
        async def fetch() -> bytes:
            session = await self.get_session()
            if not session:
                return b""
            props = await session.try_get_media_properties_async()
            return await self.get_art(props)

        return asyncio.run(fetch())


# --------------------------------------------------------------------- agent

class Agent:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self.audio = Audio()
        self.sfx = Sfx()
        self.obs = Obs(cfg.get("obs", {}))
        self.now_playing = NowPlaying()
        self.ws = None
        self.now = ""
        self.title = ""
        self.artist = ""
        self.album = ""
        self.position = 0.0
        self.duration = 0.0
        self.art = ""
        self.art_identity = ""
        self.sent_art_identity = ""
        self.art_task = None
        self.art_retry_after = 0.0

    def app_names(self) -> list:
        """Names for the four APPS slots, in order."""
        apps = self.cfg.get("apps", {})
        out = []
        for i in range(1, 5):
            e = apps.get(str(i))
            if isinstance(e, dict):
                out.append(str(e.get("name") or ""))
            elif e:
                out.append(Path(str(e)).stem)
            else:
                out.append("")
        return out

    def state(self) -> dict:
        return {"t": "state", "mic": self.audio.muted(True), "now": self.now,
                "title": getattr(self, "title", ""), "artist": getattr(self, "artist", ""),
                "album": getattr(self, "album", ""), "position": getattr(self, "position", 0),
                "duration": getattr(self, "duration", 0), "apps": self.app_names()}

    async def send(self, obj: dict) -> None:
        if self.ws:
            try:
                await self.ws.send(json.dumps(obj))
            except Exception:
                pass

    async def handle(self, msg: dict) -> None:
        if msg.get("t") != "cmd":
            return
        cid = str(msg.get("id", ""))
        LOG.info("cmd %s", cid)

        if cid == "mic.toggle":
            self.audio.set_muted(True, not self.audio.muted(True))
        elif cid == "mic.ptt_on":
            self.audio.set_muted(True, False)
        elif cid == "mic.ptt_off":
            self.audio.set_muted(True, True)
        elif cid == "out.toggle":
            self.audio.set_muted(False, not self.audio.muted(False))
        elif cid == "vol.mute":
            if self.cfg.get("volume_mode") == "endpoint":
                self.audio.set_muted(False, not self.audio.muted(False))
            else:
                tap_vk(VK_MEDIA["volmute"])
        elif cid.startswith("media."):
            action = cid.split(".", 1)[1]
            if not await self.now_playing.control(action):
                if action in VK_MEDIA:
                    tap_vk(VK_MEDIA[action])
        elif cid.startswith("vol."):
            key = cid.split(".", 1)[1]
            if self.cfg.get("volume_mode") == "endpoint":
                if key == "up":
                    self.audio.set_volume(0.05)
                elif key == "down":
                    self.audio.set_volume(-0.05)
            else:
                key = {"up": "volup", "down": "voldown"}.get(key, key)
                if key in VK_MEDIA:
                    tap_vk(VK_MEDIA[key])
        elif cid.startswith("sfx."):
            self.sfx.play(self.cfg.get("sfx", {}).get(cid.split(".", 1)[1], ""))
        elif cid.startswith("scene."):
            self.run_scene(cid.split(".", 1)[1])
        elif cid.startswith("app."):
            key = cid.split(".", 1)[1]
            entry = self.cfg.get("apps", {}).get(key)
            cmd = entry.get("cmd") if isinstance(entry, dict) else entry
            if cmd:
                subprocess.Popen(cmd, shell=True)
            else:
                LOG.warning("app %s is not configured", key)
        else:
            LOG.warning("unknown command %s", cid)

    def run_scene(self, idx: str) -> None:
        scene = self.cfg.get("scenes", {}).get(idx)
        if not scene:
            LOG.warning("no scene %s in config", idx)
            return
        LOG.info("scene %s (%s)", idx, scene.get("name", ""))
        for action in scene.get("actions", []):
            kind = action.get("type")
            try:
                # OBS support is disabled for now.
                # if kind == "obs_scene":
                #     self.obs.set_scene(action["scene"])
                #     continue
                if kind == "run":
                    subprocess.Popen(action["cmd"], shell=True)
                elif kind == "combo":
                    send_combo(action["keys"])
                elif kind == "mute_mic":
                    self.audio.set_muted(True, bool(action.get("value", True)))
                elif kind == "key":
                    tap_vk(VK_MEDIA[action["key"]])
                else:
                    LOG.warning("unknown action %s", kind)
            except Exception as e:
                LOG.error("action %s failed: %s", kind, e)

    async def poll_now_playing(self) -> None:
        LOG.info("now-playing poller started")
        last_text = None
        while True:
            info = await self.now_playing.get_info()
            LOG.debug("media poll: %s", info["title"] or "(no title)")

            text = info["artist"] + " - " + info["title"] if info["artist"] and info["title"] else info["title"]
            if text != last_text:
                LOG.info("now playing: %s", text or "(nothing)")
                last_text = text

            self.title = info["title"]
            self.artist = info["artist"]
            self.album = info["album"]
            self.position = info["position"]
            self.duration = info["duration"]
            self.now = text

            identity = f'{info["artist"]}|{info["title"]}|{info["album"]}'
            if identity != self.art_identity:
                self.art_identity = identity
                self.sent_art_identity = ""
                self.art_retry_after = 0.0

            loop = asyncio.get_running_loop()
            task_done = self.art_task is None or self.art_task.done()
            if (identity.strip("|") and identity != self.sent_art_identity
                    and task_done and loop.time() >= self.art_retry_after):
                LOG.info("requesting album art for %s", info["title"])
                self.art_task = asyncio.create_task(
                    self.send_art_for_identity(identity, info["title"], info["_props"])
                )

            await self.send(self.state())
            await asyncio.sleep(1)

    async def send_art_for_identity(self, identity: str, title: str, props) -> None:
        try:
            art = await asyncio.wait_for(
                asyncio.to_thread(lambda: asyncio.run(self.now_playing.get_art(props))),
                timeout=15,
            )
            if not art:
                raise RuntimeError("SMTC session has no readable thumbnail")
            if identity != self.art_identity or not self.ws:
                return
            total = (len(art) + ART_CHUNK - 1) // ART_CHUNK
            for i in range(total):
                part = art[i * ART_CHUNK:(i + 1) * ART_CHUNK]
                await self.ws.send(bytes((0xA7, i, total))
                                   + len(part).to_bytes(2, "little") + part)
            self.sent_art_identity = identity
            LOG.info("album art sent: %s (%d bytes in %d chunks)",
                     title, len(art), total)
        except Exception as e:
            self.art_retry_after = asyncio.get_running_loop().time() + 10
            LOG.warning("album art fetch/send failed for %s: %s", title, e)


# ----------------------------------------------------------------- discovery

def resolve_host(cfg: dict) -> str:
    host = cfg.get("host", "cyd-pad.local")
    try:
        socket.getaddrinfo(host, cfg.get("port", 81))
        return host
    except OSError:
        pass

    try:
        from zeroconf import ServiceBrowser, ServiceListener, Zeroconf
    except ImportError:
        LOG.warning("cannot resolve %s - put the device IP in config.json", host)
        return host

    found: dict = {}
    done = threading.Event()

    class Listener(ServiceListener):
        def add_service(self, zc, stype, name):
            info = zc.get_service_info(stype, name)
            if info and info.parsed_addresses():
                found["ip"] = info.parsed_addresses()[0]
                done.set()

        def update_service(self, *a):
            pass

        def remove_service(self, *a):
            pass

    zc = Zeroconf()
    try:
        ServiceBrowser(zc, "_cyd._tcp.local.", Listener())
        done.wait(4)
    finally:
        zc.close()

    if "ip" in found:
        LOG.info("discovered device at %s", found["ip"])
        return found["ip"]
    return host


# ---------------------------------------------------------------------- loop

async def run(agent: Agent, cfg: dict) -> None:
    host = cfg.get("host")
    port = cfg.get("port", 81)
    uri = f"ws://{host}:{port}/"
    backoff = 1
    poll_task = None

    import websockets

    while True:
        try:
            async with websockets.connect(uri, ping_interval=20, ping_timeout=20,
                                          max_size=1 << 16) as ws:
                agent.ws = ws
                agent.sent_art_identity = ""   # force art resend after reconnect
                poll_task = asyncio.create_task(agent.poll_now_playing())
                backoff = 1
                LOG.info("connected to %s", uri)
                await ws.send(json.dumps(agent.state()))

                async for raw in ws:
                    try:
                        msg = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    if msg.get("t") == "hi":
                        LOG.info("device says hi (%s)", msg.get("fw", "?"))
                        await ws.send(json.dumps(agent.state()))
                        continue
                    await agent.handle(msg)
                    await ws.send(json.dumps(agent.state()))
        except asyncio.CancelledError:
            raise
        except Exception as e:
            LOG.warning("link down: %s (retry in %ss)", e, backoff)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 10)
        finally:
            if poll_task:
                poll_task.cancel()
                poll_task = None
            agent.ws = None


# ---------------------------------------------------------------------- tray

def start_tray(agent: Agent) -> None:
    try:
        import pystray
        from PIL import Image, ImageDraw
    except ImportError:
        LOG.info("pystray/Pillow not installed - running headless")
        return

    img = Image.new("RGB", (64, 64), "#101418")
    ImageDraw.Draw(img).rectangle([16, 16, 48, 48], fill="#2e7dff")

    def quit_(icon, item):
        icon.stop()
        os._exit(0)

    def open_apps(icon, item):
        port = int(agent.cfg.get("webui_port", WEBUI_PORT))
        webbrowser.open(f"http://127.0.0.1:{port}/")

    menu = pystray.Menu(
        pystray.MenuItem("Mic muted", lambda i, it: None,
                         checked=lambda it: agent.audio.muted(True)),
        pystray.MenuItem("App buttons...", open_apps, default=True),
        pystray.MenuItem("Quit", quit_),
    )
    icon = pystray.Icon("cyd", img, "CYD Pad agent", menu)
    threading.Thread(target=icon.run, daemon=True).start()


# --------------------------------------------------------------------- web ui

_WEB_HEAD = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CYD Pad - Apps</title>
<style>
  :root { color-scheme: dark; }
  * { box-sizing: border-box; }
  body { margin: 0; background: #0d1117; color: #e8edf2;
         font: 15px/1.4 system-ui, "Segoe UI", sans-serif; }
  main { max-width: 780px; margin: 0 auto; padding: 28px 18px 60px; }
  h1 { font-size: 22px; margin: 0 0 4px; }
  p.sub { color: #8a97a5; margin: 0 0 20px; }
  .status { display: inline-flex; align-items: center; gap: 8px;
            font-size: 13px; color: #8a97a5; margin-bottom: 22px; }
  .dot { width: 8px; height: 8px; border-radius: 50%; background: #d93b3b; }
  .dot.on { background: #1fa85c; }
  .card { position: relative; display: grid;
          grid-template-columns: 1fr 1.4fr auto; gap: 12px; align-items: end;
          background: #161c24; border: 1px solid #26303b; border-radius: 14px;
          padding: 18px 16px 16px; margin-bottom: 14px; }
  .badge { position: absolute; top: -9px; left: 16px; background: #2e7dff;
           color: #fff; font-size: 11px; font-weight: 700; border-radius: 8px;
           padding: 2px 8px; }
  label { display: flex; flex-direction: column; gap: 5px; font-size: 12px;
          color: #8a97a5; }
  input { background: #0d1117; border: 1px solid #2b3642; color: #e8edf2;
          border-radius: 9px; padding: 9px 11px; font: 14px inherit; min-width: 0; }
  input:focus { outline: none; border-color: #2e7dff; }
  .ghost { background: #1e2731; border: 1px solid #2b3642; color: #cfd8e3;
           border-radius: 9px; padding: 9px 14px; cursor: pointer;
           font: 14px inherit; }
  .ghost:hover { background: #26313d; }
  .save { width: 100%; margin-top: 8px; background: #2e7dff; border: 0;
          color: #fff; font: 600 16px inherit; border-radius: 12px;
          padding: 13px; cursor: pointer; }
  .save:hover { background: #4a90ff; }
  .note { color: #6f7c8a; font-size: 12px; margin-top: 16px; }
  code { background: #1e2731; border-radius: 5px; padding: 1px 5px; }
  @media (max-width: 640px) { .card { grid-template-columns: 1fr; } }
</style></head><body><main>
<h1>CYD Pad - Apps</h1>
<p class="sub">These are the four buttons on the pad's APPS tab.</p>
<div class="status"><span class="dot __DOT__"></span>__STATUS__</div>
<form method="post" action="/save">
"""

_WEB_TAIL = """<button class="save" type="submit">Save apps</button>
</form>
<p class="note">Leave a slot empty to disable it. The pad relabels within a second.
Use Browse&hellip; to pick an .exe, or paste a path / command like <code>code</code>.</p>
</main>
<script>
async function browse(i) {
  const r = await fetch('/browse');
  const j = await r.json();
  if (!j.path) return;
  document.querySelector('[name=cmd' + i + ']').value = j.path;
  const n = document.querySelector('[name=name' + i + ']');
  if (!n.value) n.value = j.name;
}
</script></body></html>"""


def _app_slots(cfg: dict) -> list:
    """Normalise config apps into 4 slots of {name, cmd}."""
    apps = cfg.get("apps", {})
    slots = []
    for i in range(1, 5):
        e = apps.get(str(i))
        if isinstance(e, dict):
            slots.append({"name": str(e.get("name") or ""),
                          "cmd": str(e.get("cmd") or "")})
        elif e:
            slots.append({"name": Path(str(e)).stem, "cmd": str(e)})
        else:
            slots.append({"name": "", "cmd": ""})
    return slots


def _pick_exe() -> str:
    """Native file picker on this PC. Empty string on cancel/failure."""
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askopenfilename(
            title="Choose an app",
            filetypes=[("Programs", "*.exe *.bat *.cmd *.lnk"),
                       ("All files", "*.*")],
        )
        root.destroy()
        return path or ""
    except Exception as e:
        LOG.debug("file picker unavailable: %s", e)
        return ""


def start_webui(agent) -> None:
    from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
    from urllib.parse import parse_qs
    import html as html_mod

    def page() -> str:
        rows = []
        for i, s in enumerate(_app_slots(agent.cfg), 1):
            name = html_mod.escape(s["name"], quote=True)
            cmd = html_mod.escape(s["cmd"], quote=True)
            rows.append(f"""
<section class="card">
  <div class="badge">{i}</div>
  <label>Name<input name="name{i}" value="{name}" placeholder="Chrome"></label>
  <label>Command or .exe path<input name="cmd{i}" value="{cmd}" placeholder="C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe"></label>
  <button type="button" class="ghost" onclick="browse({i})">Browse&hellip;</button>
</section>""")

        if agent.ws:
            status = "linked to " + html_mod.escape(str(agent.cfg.get("host", "")))
            dot = "on"
        else:
            status = "not connected to the pad"
            dot = ""
        head = _WEB_HEAD.replace("__DOT__", dot).replace("__STATUS__", status)
        return head + "".join(rows) + _WEB_TAIL

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            LOG.debug("webui " + fmt, *args)

        def _send(self, code, body, ctype="text/html; charset=utf-8"):
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path.startswith("/browse"):
                path = _pick_exe()
                name = Path(path).stem if path else ""
                self._send(200, json.dumps({"path": path, "name": name}),
                           "application/json")
                return
            self._send(200, page())

        def do_POST(self):
            if not self.path.startswith("/save"):
                self._send(404, "not found")
                return
            n = int(self.headers.get("Content-Length") or 0)
            form = parse_qs(self.rfile.read(n).decode("utf-8"))
            apps = {}
            for i in range(1, 5):
                name = (form.get(f"name{i}", [""])[0] or "").strip()
                cmd = (form.get(f"cmd{i}", [""])[0] or "").strip()
                if cmd:
                    apps[str(i)] = {"name": name or Path(cmd).stem, "cmd": cmd}

            try:
                raw = json.loads(CFG_PATH.read_text(encoding="utf-8"))
            except Exception:
                raw = {}
            raw["apps"] = apps
            tmp = CFG_PATH.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(raw, indent=2), encoding="utf-8")
            os.replace(tmp, CFG_PATH)
            agent.cfg["apps"] = apps
            LOG.info("apps saved: %s",
                     ", ".join(v["name"] for v in apps.values()) or "(none)")
            self.send_response(303)
            self.send_header("Location", "/")
            self.end_headers()

    port = int(agent.cfg.get("webui_port", WEBUI_PORT))
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError as e:
        LOG.warning("web UI could not start on 127.0.0.1:%s (%s)", port, e)
        return
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    LOG.info("apps web UI: http://127.0.0.1:%s", port)


# ---------------------------------------------------------------------- main

def main() -> None:
    ap = argparse.ArgumentParser(description="CYD Pad Windows agent")
    ap.add_argument("--host", help="device host or IP (overrides config.json)")
    ap.add_argument("--port", type=int, help="WebSocket port (default 81)")
    ap.add_argument("--tray", action="store_true", help="show a tray icon")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )

    if sys.platform != "win32":
        LOG.error("this agent targets Windows (media keys and pycaw are Windows-only)")
        sys.exit(2)

    cfg = load_cfg()
    if args.host:
        cfg["host"] = args.host
    if args.port:
        cfg["port"] = args.port

    agent = Agent(cfg)
    cfg["host"] = resolve_host(cfg)

    if args.tray:
        start_tray(agent)

    try:
        if sys.platform == "win32":
            global _agent_mutex
            _agent_mutex = ctypes.windll.kernel32.CreateMutexW(None, True, "Local\\CYDPadAgent")
            if ctypes.windll.kernel32.GetLastError() == 183:
                LOG.info("another CYD Pad agent is already running")
                return

        start_webui(agent)
        asyncio.run(run(agent, cfg))
    except KeyboardInterrupt:
        LOG.info("bye")


if __name__ == "__main__":
    main()
