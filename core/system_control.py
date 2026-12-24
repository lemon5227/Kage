"""core.system_control

System control backend for Kage.

Goal: provide a unified, structured API for common system actions while keeping
the implementation pragmatic on macOS.

Notes:
- This module does not implement any confirmation logic. The caller (ToolExecutor)
  owns safety gating.
- Best-effort: on failure, return actionable guidance instead of crashing.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import shutil
import time
from dataclasses import dataclass


def _env_truthy(name: str) -> bool:
    v = str(os.environ.get(name, "")).strip().lower()
    return v in ("1", "true", "yes", "on")


def _run(cmd: list[str], timeout: int = 15) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=max(1, min(120, int(timeout))),
        )
        return int(proc.returncode), proc.stdout or "", proc.stderr or ""
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except Exception as exc:
        return 1, "", str(exc)


def _osascript(script: str, timeout: int = 15) -> tuple[int, str, str]:
    return _run(["osascript", "-e", script], timeout=timeout)


def _shortcuts_run(name: str, timeout: int = 30) -> tuple[int, str, str]:
    n = str(name or "").strip()
    if not n:
        return 2, "", "empty shortcut name"
    return _run(["shortcuts", "run", n], timeout=timeout)


_SHORTCUTS_CACHE: dict[str, object] = {
    "ts": 0.0,
    "names": set(),
    "available": None,  # None|bool
}


def _shortcuts_list(timeout: int = 10) -> tuple[int, str, str]:
    return _run(["shortcuts", "list"], timeout=timeout)


def _has_shortcut(name: str) -> bool:
    n = str(name or "").strip()
    if not n:
        return False

    now = time.monotonic()
    ts = float(_SHORTCUTS_CACHE.get("ts") or 0.0)
    available = _SHORTCUTS_CACHE.get("available")
    names = _SHORTCUTS_CACHE.get("names")
    if not isinstance(names, set):
        names = set()
        _SHORTCUTS_CACHE["names"] = names

    # Refresh every 60 seconds.
    if available is None or (now - ts) > 60:
        code, out, _err = _shortcuts_list(timeout=10)
        if code != 0:
            _SHORTCUTS_CACHE["available"] = False
            _SHORTCUTS_CACHE["names"] = set()
            _SHORTCUTS_CACHE["ts"] = now
            return False
        listed = {line.strip() for line in (out or "").splitlines() if line.strip()}
        _SHORTCUTS_CACHE["available"] = True
        _SHORTCUTS_CACHE["names"] = listed
        _SHORTCUTS_CACHE["ts"] = now
        names = listed

    if available is False:
        return False
    return n in names


def _detect_wifi_device() -> str | None:
    # Parse: networksetup -listallhardwareports
    code, out, _err = _run(["networksetup", "-listallhardwareports"], timeout=10)
    if code != 0:
        return None
    lines = (out or "").splitlines()
    # Match block:
    # Hardware Port: Wi-Fi
    # Device: en0
    current_port = ""
    for line in lines:
        line = line.strip()
        m = re.match(r"^Hardware Port:\s*(.+)$", line)
        if m:
            current_port = m.group(1).strip().lower()
            continue
        m = re.match(r"^Device:\s*(\S+)$", line)
        if m and current_port in ("wi-fi", "wifi"):
            return m.group(1).strip()
    return None


@dataclass
class SystemControlResult:
    success: bool
    message: str
    data: dict | None = None

    def to_json(self) -> str:
        return json.dumps(
            {"success": self.success, "message": self.message, "data": self.data or {}},
            ensure_ascii=False,
        )


def permission_name(kind: str) -> str:
    """What this macOS calls the switch in 系统设置 › 隐私与安全性 for 'control' (other apps) and 'screen'."""
    import platform
    new = int((platform.mac_ver()[0] or '0').split('.')[0]) >= 27
    return {'control': '系统与 App 保护覆盖' if new else '辅助功能',
            'screen': '录屏与系统录音' if new else '屏幕录制'}[kind]


MEDIA_KEYS = {"playpause": 16, "next": 17, "previous": 18}          # NX_KEYTYPE_PLAY / NEXT / PREVIOUS


def _press_media_key(key: int) -> tuple[bool, str]:
    """The keyboard's own playback keys: they reach whichever app is playing."""
    try:
        from AppKit import NSEvent
        from ApplicationServices import AXIsProcessTrusted
        from Quartz import CGEventPost, kCGHIDEventTap
    except ImportError:
        return False, "播放键需要 pyobjc"
    if not AXIsProcessTrusted():
        return False, f"需要在“系统设置 › 隐私与安全性 › {permission_name('control')}”里允许 Kage"
    for state in (0xA, 0xB):                                            # down, up
        event = NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
            14, (0, 0), state << 8, 0, 0, None, 8, (key << 16) | (state << 8), -1)
        CGEventPost(kCGHIDEventTap, event.CGEvent())
    return True, "pressed"


VOLUME_STEP = 10
PATIENCE_S = 3.0                    # how long a change may take before it counts as not done
UNCONFIRMED = "我按了，但没能确认它真的变了"


def _until(true_now) -> bool:
    end = time.monotonic() + PATIENCE_S
    while not true_now():
        if time.monotonic() > end:
            return False
        time.sleep(0.05)
    return True


def app_is_running(name: str) -> bool:
    return bool(_run(["pgrep", "-f", f"/{re.escape(name)}\\.app/"], timeout=5)[1].strip())


class _Screen:
    """The main screen's brightness, 0-1, set directly (no brightness keys, no permission needed)."""

    def __init__(self):
        root = "/System/Library/"
        self.lib = ctypes.CDLL(f"{root}PrivateFrameworks/DisplayServices.framework/DisplayServices")
        self.id = ctypes.CDLL(f"{root}Frameworks/CoreGraphics.framework/CoreGraphics").CGMainDisplayID()

    def get(self) -> float | None:
        level = ctypes.c_float()
        return level.value if self.lib.DisplayServicesGetBrightness(self.id, ctypes.byref(level)) == 0 else None

    def set(self, level: float) -> None:
        self.lib.DisplayServicesSetBrightness(self.id, ctypes.c_float(level))


def _screen() -> _Screen | None:
    try:
        return _Screen()
    except (OSError, AttributeError):
        return None


def system_capabilities() -> str:
    caps = {
        "targets": {
            "volume": ["up", "down", "mute", "unmute", "set"],
            "brightness": ["up", "down", "set"],
            "media": ["playpause", "next", "previous"],
            "wifi": ["on", "off"],
            "bluetooth": ["on", "off"],
            "app": ["open", "close"],
        },
        "notes": {
            "shortcuts": "Shortcuts are optional. If shortcuts exist (e.g. kage_wifi_on/off), Kage will use them; otherwise it falls back automatically.",
            "fallback": "Wi-Fi uses networksetup; Bluetooth needs blueutil; without it the settings page opens for the user.",
        },
    }
    return SystemControlResult(True, "capabilities", caps).to_json()


def system_control(target: str, action: str, value: str | None = None) -> str:
    t = str(target or "").strip().lower()
    a = str(action or "").strip().lower()
    v = str(value or "").strip() if value is not None else ""

    # Benchmark mode: avoid OS-level side effects and variable command latency.
    # This keeps E2E measurements focused on routing/model/tool orchestration.
    if _env_truthy("KAGE_BENCH_TEXT_ONLY"):
        return SystemControlResult(True, f"{t} {a} (bench)").to_json()

    # --- Volume: every script ends by reading the level back ---
    if t in ("volume", "sound"):
        change = {"mute": "set volume with output muted", "unmute": "set volume without output muted",
                  "up": f"set volume output volume (cur + {VOLUME_STEP})", "down": f"set volume output volume (cur - {VOLUME_STEP})"}.get(a)
        want = None
        if a == "set":
            try:
                want = max(0, min(100, int(float(v))))
            except ValueError:
                return SystemControlResult(False, "没听清要调到多少").to_json()
            change = f"set volume output volume {want}"
        if change is None:
            return SystemControlResult(False, "unsupported volume action").to_json()
        code, out, err = _osascript(
            "set cur to output volume of (get volume settings)\n"
            'if cur is missing value then return "missing value,"\n'
            f"{change}\nset s to (get volume settings)\n"
            'return ((output volume of s) as text) & "," & ((output muted of s) as text)')
        if code != 0:
            return SystemControlResult(False, "系统没有执行这个调整", {"error": err.strip()[:120]}).to_json()
        level, _, muted = out.strip().partition(",")
        if not level.isdigit():
            return SystemControlResult(False, "现在用的音箱或耳机不能由电脑调音量").to_json()
        done = muted == ("true" if a == "mute" else "false") if a in ("mute", "unmute") else want is None or abs(int(level) - want) <= 1
        return SystemControlResult(done, f"volume {a}" if done else UNCONFIRMED, {"value": level}).to_json()

    # --- Music and video playback ---
    if t in ("media", "music"):
        if a not in MEDIA_KEYS:
            return SystemControlResult(False, "unsupported media action").to_json()
        ok, message = _press_media_key(MEDIA_KEYS[a])
        return SystemControlResult(ok, message).to_json()

    # --- Brightness of the built-in screen ---
    if t in ("brightness", "screen"):
        screen = _screen()
        level = screen.get() if screen else None
        if level is None:
            return SystemControlResult(False, "这块屏幕不能由电脑调亮度").to_json()
        try:
            want = {"up": level + 0.1, "down": level - 0.1}[a] if a != "set" else float(v) / 100
        except (KeyError, ValueError):
            return SystemControlResult(False, "没听清要调到多亮").to_json()
        want = min(1.0, max(0.01, want))                                # dark, never black
        screen.set(want)
        done = _until(lambda: abs((screen.get() or 0) - want) < 0.03)
        return SystemControlResult(done, f"brightness {a}" if done else UNCONFIRMED,
                                   {"value": str(round((screen.get() or 0) * 100))}).to_json()

    # --- Wi-Fi ---
    if t in ("wifi", "wi-fi", "network"):
        if a not in ("on", "off"):
            return SystemControlResult(False, "unsupported wifi action").to_json()

        # Prefer Shortcuts if present
        sc_name = f"kage_wifi_{a}"
        if _has_shortcut(sc_name):
            code, out, _err = _shortcuts_run(sc_name)
            if code == 0:
                return SystemControlResult(True, f"wifi {a} (shortcuts)", {"output": out.strip()}).to_json()

        dev = _detect_wifi_device() or "en0"
        code, _out, err2 = _run(["networksetup", "-setairportpower", dev, a], timeout=10)
        if code != 0:
            return SystemControlResult(False, err2.strip()[:120] or "系统没有响应").to_json()
        ok = _until(lambda: _run(["networksetup", "-getairportpower", dev], timeout=5)[1].strip().lower().endswith(f": {a}"))
        return SystemControlResult(ok, f"wifi {a}" if ok else UNCONFIRMED).to_json()

    # --- Bluetooth ---
    if t in ("bluetooth", "bt"):
        if a not in ("on", "off"):
            return SystemControlResult(False, "unsupported bluetooth action").to_json()

        sc_name = f"kage_bluetooth_{a}"
        if _has_shortcut(sc_name):
            code, out, _err = _shortcuts_run(sc_name)
            if code == 0:
                return SystemControlResult(True, f"bluetooth {a} (shortcuts)", {"output": out.strip()}).to_json()

        # Try blueutil if installed
        if shutil.which("blueutil") is not None:
            val = "1" if a == "on" else "0"
            code, _out, err2 = _run(["blueutil", "--power", val], timeout=10)
            if code != 0:
                return SystemControlResult(False, err2.strip()[:120] or "系统没有响应").to_json()
            ok = _until(lambda: _run(["blueutil", "--power"], timeout=5)[1].strip() == val)
            return SystemControlResult(ok, f"bluetooth {a}" if ok else UNCONFIRMED).to_json()

        # Fallback: open Settings page
        _ = _run(["open", "x-apple.systempreferences:com.apple.Bluetooth"], timeout=5)
        return SystemControlResult(False, "这台电脑没装 blueutil，我打开了蓝牙设置，要你自己点一下").to_json()

    # --- App ---
    if t in ("app", "application"):
        if not v:
            return SystemControlResult(False, "missing app name").to_json()
        if a in ("open", "start"):
            code, _out, err = _run(["open", "-a", v], timeout=10)
            ok = code == 0
            return SystemControlResult(ok, f"opened {v}" if ok else f"open failed: {err}").to_json()
        if a in ("close", "quit"):
            from core.tools.app_index import resolve
            status, apps = resolve(v)
            name = os.path.basename(apps[0]["path"]).removesuffix(".app") if status == "ok" else v
            code, _out, err = _run(["osascript", "-e", "on run argv", "-e", "tell application (item 1 of argv) to quit",
                                    "-e", "end run", name], timeout=10)
            if code != 0:
                return SystemControlResult(False, f"没能退出 {v}：{err.strip()[:120]}").to_json()
            ok = _until(lambda: not app_is_running(name))
            return SystemControlResult(ok, f"quit {v}" if ok else f"{v} 还开着，可能在等你保存或确认").to_json()
        return SystemControlResult(False, "unsupported app action").to_json()

    return SystemControlResult(False, "unsupported target").to_json()
