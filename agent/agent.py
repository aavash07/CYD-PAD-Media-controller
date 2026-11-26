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
import concurrent.futures
import ctypes
import json
import logging
import os
import shlex
import socket
import subprocess
import sys
import threading
import time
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
    # Pointer-sized handles and wide strings: the ctypes defaults truncate HWNDs.
    _user32.GetForegroundWindow.restype = ctypes.c_void_p
    _user32.GetWindowThreadProcessId.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    _user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    _user32.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    _user32.PostMessageW.argtypes = [
        ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_size_t]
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


# --------------------------------------------------------------- foreground

WM_CLOSE = 0x0010
# Focus the desktop, taskbar, or a console and there is no app window to close.
_SKIP_WINDOW_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "ConsoleWindowClass"}


def foreground_app() -> tuple[int, int, str, str]:
    """(hwnd, pid, title, class) of the window in focus, zeros when there is none."""
    if not _user32:
        return 0, 0, "", ""
    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return 0, 0, "", ""
    pid = ctypes.c_ulong()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    title = ctypes.create_unicode_buffer(256)
    _user32.GetWindowTextW(hwnd, title, len(title))
    cls = ctypes.create_unicode_buffer(128)
    _user32.GetClassNameW(hwnd, cls, len(cls))
    return int(hwnd), int(pid.value), title.value, cls.value


def pid_alive(pid: int) -> bool:
    """True while the process exists; False once it exits or is unreachable."""
    if not pid:
        return False
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.restype = ctypes.c_void_p
    handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return False
    try:
        return kernel32.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0x102
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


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
        # Recent pycaw returns an AudioDevice wrapper exposing EndpointVolume;
        # older releases return the raw device and require Activate + cast.
        endpoint = getattr(dev, "EndpointVolume", None)
        if endpoint is not None:
            return endpoint
        activate = getattr(dev, "Activate", None)
        if activate is None:
            raise RuntimeError("audio endpoint has no EndpointVolume or Activate interface")
        itf = activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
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

    def set_muted(self, mic: bool, value: bool) -> bool:
        label = "microphone" if mic else "speakers"
        try:
            ep = self.endpoint(mic)
            if not ep:
                LOG.warning("cannot mute %s: no audio endpoint", label)
                return False
            ep.SetMute(1 if value else 0, None)
            actual = bool(ep.GetMute())
            if actual != bool(value):
                LOG.warning("%s mute did not take effect (requested %s)", label, value)
                return False
            LOG.info("%s %s", label, "muted" if actual else "unmuted")
            return True
        except Exception as e:
            LOG.warning("%s mute write failed: %s", label, e)
            return False

    def set_volume(self, delta: float) -> bool:
        try:
            ep = self.endpoint(False)
            if not ep:
                LOG.warning("cannot change volume: no speaker endpoint")
                return False
            value = max(0.0, min(1.0, float(ep.GetMasterVolumeLevelScalar()) + delta))
            ep.SetMasterVolumeLevelScalar(value, None)
            actual = float(ep.GetMasterVolumeLevelScalar())
            if abs(actual - value) > 0.01:
                LOG.warning("speaker volume write did not take effect (requested %.2f, got %.2f)", value, actual)
                return False
            LOG.info("speaker volume set to %.0f%%", actual * 100)
            return True
        except Exception as e:
            LOG.warning("volume write failed: %s", e)
            return False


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

            from winrt.windows.media import MediaPlaybackStatus
            playback_status = session.get_playback_info().playback_status
            if playback_status in (MediaPlaybackStatus.STOPPED, MediaPlaybackStatus.CLOSED):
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

            from PIL import ImageEnhance, ImageFilter, ImageOps
            source = Image.open(io.BytesIO(bytes(buffer))).convert("RGB")
            source = ImageEnhance.Color(source).enhance(1.12)
            source = ImageEnhance.Contrast(source).enhance(1.04)
            target_size = (ART_W, ART_H)

            # Fill the display with a softened, darkened cover backdrop, then
            # fit the complete cover on top. This keeps square covers visible
            # without adding black bars or cropping their edges.
            background = ImageOps.fit(source, target_size, method=Image.Resampling.LANCZOS)
            background = background.filter(ImageFilter.GaussianBlur(radius=7))
            background = ImageEnhance.Brightness(background).enhance(0.48)
            image = ImageOps.contain(source, target_size, method=Image.Resampling.LANCZOS)
            background.paste(image, ((ART_W - image.width) // 2,
                                     (ART_H - image.height) // 2))
            image = background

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
        best_active = None
        best_active_updated = None
        from winrt.windows.media import MediaPlaybackStatus
        for session in sessions:
            try:
                updated = session.get_timeline_properties().last_updated_time
                if best is None or updated > best_updated:
                    best = session
                    best_updated = updated
                status = session.get_playback_info().playback_status
                if status in (MediaPlaybackStatus.PLAYING, MediaPlaybackStatus.PAUSED):
                    if best_active is None or updated > best_active_updated:
                        best_active = session
                        best_active_updated = updated
            except Exception:
                continue
        return best_active or best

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
        self.app_processes: list[tuple[subprocess.Popen | None, str, str | None]] = []
        self.smtc_worker_lock = threading.Lock()
        self.smtc_poll_warned = False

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
            ok = self.audio.set_muted(True, not self.audio.muted(True))
            if not ok:
                await self.send({"t": "toast", "text": "Microphone mute failed"})
        elif cid == "mic.ptt_on":
            if not self.audio.set_muted(True, False):
                await self.send({"t": "toast", "text": "Could not unmute mic"})
        elif cid == "mic.ptt_off":
            if not self.audio.set_muted(True, True):
                await self.send({"t": "toast", "text": "Could not mute mic"})
        elif cid == "out.toggle":
            if not self.audio.set_muted(False, not self.audio.muted(False)):
                await self.send({"t": "toast", "text": "Speaker mute failed"})
        elif cid == "vol.mute":
            if self.cfg.get("volume_mode") == "endpoint":
                if not self.audio.set_muted(False, not self.audio.muted(False)):
                    await self.send({"t": "toast", "text": "Speaker mute failed"})
            else:
                tap_vk(VK_MEDIA["volmute"])
                LOG.info("sent Windows volume key for volmute")
        elif cid.startswith("media."):
            action = cid.split(".", 1)[1]
            if action in VK_MEDIA:
                # Use the OS media keys directly. WinRT SMTC calls can block
                # before yielding to asyncio, which would stall this WebSocket
                # command loop even when wrapped in asyncio.wait_for().
                tap_vk(VK_MEDIA[action])
                LOG.info("sent Windows media key for %s", action)
            elif action in ("seek_back", "seek_forward"):
                try:
                    handled = await self._run_smtc(
                        self.now_playing.control, action, timeout=3.0
                    )
                    if not handled:
                        await self.send({"t": "toast", "text": "Seek unavailable"})
                except asyncio.TimeoutError:
                    LOG.warning("SMTC %s timed out; agent remains responsive", action)
                    await self.send({"t": "toast", "text": "Seek timed out"})
                except Exception as e:
                    LOG.warning("SMTC %s failed: %s", action, e)
                    await self.send({"t": "toast", "text": "Seek unavailable"})
            else:
                LOG.warning("unsupported media command %s", action)
        elif cid.startswith("vol."):
            key = cid.split(".", 1)[1]
            if self.cfg.get("volume_mode") == "endpoint":
                if key == "up":
                    if not self.audio.set_volume(0.05):
                        await self.send({"t": "toast", "text": "Volume change failed"})
                elif key == "down":
                    if not self.audio.set_volume(-0.05):
                        await self.send({"t": "toast", "text": "Volume change failed"})
            else:
                key = {"up": "volup", "down": "voldown"}.get(key, key)
                if key in VK_MEDIA:
                    tap_vk(VK_MEDIA[key])
                    LOG.info("sent Windows volume key for %s", key)
        elif cid.startswith("sfx."):
            path = self.cfg.get("sfx", {}).get(cid.split(".", 1)[1], "")
            if not path or not os.path.isfile(path):
                LOG.warning("SFX %s is not configured or file is missing: %s", cid, path)
                await self.send({"t": "toast", "text": "Sound file unavailable"})
            else:
                self.sfx.play(path)
        elif cid.startswith("scene."):
            self.run_scene(cid.split(".", 1)[1])
        elif cid == "app.task_manager":
            try:
                subprocess.Popen(["taskmgr.exe"])
                LOG.info("opened Task Manager")
                await self.send({"t": "toast", "text": "Task Manager opened"})
            except OSError as e:
                LOG.warning("could not open Task Manager: %s", e)
                await self.send({"t": "toast", "text": "Task Manager unavailable"})
        elif cid == "app.kill_task":
            outcome, name = self._close_foreground_app()
            if outcome == "none":
                outcome, name = self._kill_last_app()
            if outcome == "closed":
                await self.send({"t": "toast", "text": f"Closed {name}"})
            elif outcome == "stopped":
                await self.send({"t": "toast", "text": f"Ended {name}"})
            elif outcome == "failed":
                await self.send({"t": "toast", "text": f"Could not close {name}"})
            else:
                await self.send({"t": "toast", "text": "No app task to stop"})
        elif cid.startswith("app."):
            key = cid.split(".", 1)[1]
            entry = self.cfg.get("apps", {}).get(key)
            cmd = entry.get("cmd") if isinstance(entry, dict) else entry
            if cmd:
                name = (entry.get("name") if isinstance(entry, dict) else "") or Path(str(cmd)).stem
                try:
                    image = self._app_image(cmd)
                    proc = self._launch_app(cmd)
                    self.app_processes.append((proc, str(name), image))
                    LOG.info("launched app %s", name)
                    await self.send({"t": "toast", "text": f"Opened {name}"})
                except (OSError, ValueError, subprocess.SubprocessError) as e:
                    LOG.warning("could not launch app %s (%s): %s", name, cmd, e)
                    await self.send({"t": "toast", "text": f"Could not open {name}"})
            else:
                LOG.warning("app %s is not configured", key)
                await self.send({"t": "toast", "text": f"App {key} not configured"})
        else:
            LOG.warning("unknown command %s", cid)

    _KILL_PROTECTED = {
        "system", "registry", "smss.exe", "csrss.exe", "wininit.exe",
        "winlogon.exe", "services.exe", "lsass.exe", "svchost.exe", "dwm.exe",
    }

    def _close_foreground_app(self) -> tuple[str, str]:
        """Close the window in focus, force-ending it only if it does not exit."""
        hwnd, pid, title, cls = foreground_app()
        if not hwnd or not pid or pid == os.getpid():
            return "none", ""
        if cls in _SKIP_WINDOW_CLASSES:
            return "none", ""
        label = (title or "window").strip()
        if len(label) > 28:
            label = label[:27] + "..."
        if _user32:
            _user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if not pid_alive(pid):
                return "closed", label
            time.sleep(0.1)
        if self._taskkill(["/PID", str(pid), "/T"]):
            return "stopped", label
        return "failed", label

    def _kill_last_app(self) -> tuple[str, str]:
        """Stop the newest app launched from the pad.

        The launcher often exits immediately (explorer and steam hand the work
        to an already-running instance), so fall back to the executable name.
        """
        while self.app_processes:
            proc, name, image = self.app_processes.pop()
            if proc is not None and proc.poll() is None:
                if self._taskkill(["/PID", str(proc.pid), "/T"]):
                    LOG.info("stopped app task %s (pid %d)", name, proc.pid)
                    return "stopped", name
                self.app_processes.append((proc, name, image))
                return "failed", name
            if image and self._killable_image(image) \
                    and self._taskkill(["/IM", image, "/T"]):
                LOG.info("stopped app task %s (image %s)", name, image)
                return "stopped", name
        return "none", ""

    @staticmethod
    def _killable_image(image: str) -> bool:
        low = image.lower()
        if low in Agent._KILL_PROTECTED or low == Path(sys.executable).name.lower():
            LOG.warning("refusing to kill protected image %s", image)
            return False
        return True

    @staticmethod
    def _taskkill(args: list[str]) -> bool:
        try:
            result = subprocess.run(["taskkill", *args, "/F"], capture_output=True,
                                    text=True, timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired) as e:
            LOG.warning("taskkill %s failed: %s", " ".join(args), e)
            return False
        if result.returncode != 0:
            LOG.warning("taskkill %s: %s", " ".join(args),
                        (result.stderr or result.stdout).strip())
        return result.returncode == 0

    @staticmethod
    def _app_image(command: str) -> str | None:
        """Executable name the configured command starts, when it is obvious."""
        cmd = str(command).strip()
        if not cmd:
            return None
        direct = Path(cmd)
        if direct.suffix.lower() == ".exe":
            return direct.name
        try:
            parts = shlex.split(cmd, posix=False)
        except ValueError:
            return None
        if parts:
            candidate = Path(parts[0].strip('"'))
            if candidate.suffix.lower() == ".exe":
                return candidate.name
        return None

    @staticmethod
    def _launch_app(command: str):
        """Launch configured paths without breaking executable paths with spaces."""
        command = str(command).strip()
        if not command:
            raise ValueError("empty app command")

        # The app picker stores a bare path. Try it as one path before splitting
        # so e.g. `C:/Program Files (x86)/Steam/steam.exe` stays intact.
        if Path(command).is_file():
            if Path(command).suffix.lower() == ".lnk":
                os.startfile(command)
                return None
            return subprocess.Popen([command], shell=False)

        # Parse quoted executable paths and their arguments. Keep shell execution
        # only for shell built-ins, scripts, and command expressions.
        try:
            parts = [part.strip('"') for part in shlex.split(command, posix=False)]
        except ValueError as e:
            raise ValueError(f"invalid command quoting: {e}") from e
        if not parts:
            raise ValueError("empty app command")

        executable = Path(parts[0])
        if executable.suffix.lower() == ".exe":
            return subprocess.Popen(parts, shell=False)
        if executable.suffix.lower() in (".bat", ".cmd"):
            return subprocess.Popen(command, shell=True)
        return subprocess.Popen(command, shell=True)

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
                    self._launch_app(action["cmd"])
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

    async def _run_smtc(self, operation, *args, timeout: float):
        """Run a WinRT SMTC coroutine on a daemon thread, never the WS loop."""
        if not self.smtc_worker_lock.acquire(blocking=False):
            raise asyncio.TimeoutError("another SMTC operation is still running")

        result = concurrent.futures.Future()

        def worker():
            try:
                value = asyncio.run(operation(*args))
            except BaseException as exc:
                try:
                    result.set_exception(exc)
                except concurrent.futures.InvalidStateError:
                    pass
            else:
                try:
                    result.set_result(value)
                except concurrent.futures.InvalidStateError:
                    pass
            finally:
                self.smtc_worker_lock.release()

        try:
            threading.Thread(target=worker, name="cyd-smtc", daemon=True).start()
        except Exception:
            self.smtc_worker_lock.release()
            raise
        return await asyncio.wait_for(asyncio.wrap_future(result), timeout=timeout)

    async def poll_now_playing(self) -> None:
        LOG.info("now-playing poller started")
        last_text = None
        while True:
            try:
                info = await self._run_smtc(self.now_playing.get_info, timeout=3.0)
                self.smtc_poll_warned = False
            except asyncio.TimeoutError:
                if not self.smtc_poll_warned:
                    LOG.warning("SMTC poll timed out or is blocked; keeping last media state")
                    self.smtc_poll_warned = True
                await asyncio.sleep(1)
                continue
            except Exception:
                LOG.exception("SMTC poll failed; keeping last media state")
                await asyncio.sleep(1)
                continue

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

            # Publish the new track state before its artwork chunks so the
            # device cannot clear a just-arrived image as part of track reset.
            await self.send(self.state())

            loop = asyncio.get_running_loop()
            task_done = self.art_task is None or self.art_task.done()
            if (identity.strip("|") and identity != self.sent_art_identity
                    and task_done and loop.time() >= self.art_retry_after):
                LOG.info("requesting album art for %s", info["title"])
                self.art_task = asyncio.create_task(
                    self.send_art_for_identity(identity, info["title"], info["_props"])
                )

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
                if identity != self.art_identity or not self.ws:
                    return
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
                    try:
                        await agent.handle(msg)
                    except Exception:
                        LOG.exception("command handler failed for %s", msg.get("id", "?"))
                    try:
                        await ws.send(json.dumps(agent.state()))
                    except Exception:
                        LOG.exception("could not publish state after command %s", msg.get("id", "?"))
                        raise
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

        ws = agent.ws
        is_open = False
        if ws is not None:
            try:
                from websockets.protocol import State
                is_open = ws.state is State.OPEN
            except (ImportError, AttributeError):
                # Older websockets releases expose `closed` instead of `state`.
                is_open = not getattr(ws, "closed", True)
        if is_open:
            status = "connected to " + html_mod.escape(str(agent.cfg.get("host", "")))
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
