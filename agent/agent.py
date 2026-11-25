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
from pathlib import Path

LOG = logging.getLogger("cyd")
HERE = Path(__file__).resolve().parent
CFG_PATH = HERE / "config.json"

DEFAULT_CFG = {
    "host": "cyd-pad.local",
    "port": 81,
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

    def set_scene(self, scene: str) -> None:
        if self.failed:
            return
        try:
            if self.client is None:
                import obsws_python as obs
                self.client = obs.ReqClient(
                    host=self.cfg.get("host", "127.0.0.1"),
                    port=self.cfg.get("port", 4455),
                    password=self.cfg.get("password", ""),
                    timeout=3,
                )
            self.client.set_current_program_scene(scene)
            LOG.info("OBS scene -> %s", scene)
        except Exception as e:
            self.failed = True
            LOG.warning("OBS unavailable (%s) - is OBS running with WebSocket enabled?", e)


# --------------------------------------------------------------------- agent

class Agent:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self.audio = Audio()
        self.sfx = Sfx()
        self.obs = Obs(cfg.get("obs", {}))
        self.ws = None
        self.now = ""

    def state(self) -> dict:
        return {"t": "state", "mic": self.audio.muted(True), "now": self.now}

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
            tap_vk(VK_MEDIA["volmute"])
        elif cid.startswith("media."):
            key = cid.split(".", 1)[1]
            if key in VK_MEDIA:
                tap_vk(VK_MEDIA[key])
        elif cid.startswith("vol."):
            key = cid.split(".", 1)[1]
            key = {"up": "volup", "down": "voldown"}.get(key, key)
            if key in VK_MEDIA:
                tap_vk(VK_MEDIA[key])
        elif cid.startswith("sfx."):
            self.sfx.play(self.cfg.get("sfx", {}).get(cid.split(".", 1)[1], ""))
        elif cid.startswith("scene."):
            self.run_scene(cid.split(".", 1)[1])
        elif cid.startswith("app."):
            cmd = self.cfg.get("apps", {}).get(cid.split(".", 1)[1])
            if cmd:
                subprocess.Popen(cmd, shell=True)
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
                if kind == "obs_scene":
                    self.obs.set_scene(action["scene"])
                elif kind == "run":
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

    import websockets

    while True:
        try:
            async with websockets.connect(uri, ping_interval=20, ping_timeout=20,
                                          max_size=1 << 16) as ws:
                agent.ws = ws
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
            agent.ws = None
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 10)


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

    menu = pystray.Menu(
        pystray.MenuItem("Mic muted", lambda i, it: None,
                         checked=lambda it: agent.audio.muted(True)),
        pystray.MenuItem("Quit", quit_),
    )
    icon = pystray.Icon("cyd", img, "CYD Pad agent", menu)
    threading.Thread(target=icon.run, daemon=True).start()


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
        asyncio.run(run(agent, cfg))
    except KeyboardInterrupt:
        LOG.info("bye")


if __name__ == "__main__":
    main()
