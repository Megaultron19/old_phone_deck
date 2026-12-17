import ctypes
import hmac
import html
import ipaddress
import json
import os
import re
import shutil
import socket
import string
import subprocess
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
CREATE_NO_WINDOW = 0x08000000

DEFAULT_COLORS = {"pink": "#ec4899", "blue": "#3b82f6", "orange": "#f59e0b", "purple": "#8b5cf6",
                  "sky": "#0ea5e9", "red": "#ef4444", "green": "#22c55e"}


def load_config():
    path = os.path.join(HERE, "config.json")
    if not os.path.exists(path):
        print("config.json not found, using built-in defaults")
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except json.JSONDecodeError as e:
        sys.exit("config.json has a mistake on line %d, column %d: %s" % (e.lineno, e.colno, e.msg))


CONFIG = load_config()
PORT = int(os.environ.get("DECK_PORT") or CONFIG.get("port", 8765))
TOKEN = os.environ.get("DECK_TOKEN", "")  # optional, letters/digits; open http://<pc-ip>:<port>/?key=<token> once
COLORS = dict(DEFAULT_COLORS)
for _name, _hex in CONFIG.get("colors", {}).items():
    if re.fullmatch(r"#[0-9a-fA-F]{6}", str(_hex)):
        COLORS[_name] = _hex
    else:
        print('config.json: color "%s" must look like "#3b82f6", ignoring "%s"' % (_name, _hex))
ACCENT = CONFIG.get("accent", "#3b82f6")
if not re.fullmatch(r"#[0-9a-fA-F]{6}", str(ACCENT)):
    print('config.json: "accent" must look like "#3b82f6", using the default')
    ACCENT = "#3b82f6"

MISSING = {}
sys.coinit_flags = 0  # MTA, must be set before importing comtypes
try:
    import comtypes
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume
except Exception as e:
    AudioUtilities, MISSING["audio"] = None, e
try:
    import asyncio
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as MediaManager
    from winrt.windows.storage.streams import Buffer, InputStreamOptions
except Exception as e:
    MediaManager, MISSING["media"] = None, e


# ---------- actions ----------

def keys(*vks):
    def press():
        for vk in vks:
            ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
        for vk in reversed(vks):
            ctypes.windll.user32.keybd_event(vk, 0, 2, 0)  # KEYEVENTF_KEYUP
    return press


class Hold:
    def __init__(self, on, off):
        self.on, self.off, self.active, self.timer = on, off, False, None

    def down(self):
        if self.active:
            return
        self.on()
        self.active = True
        self.timer = threading.Timer(30, self.up)
        self.timer.start()

    def up(self):
        if not self.active:
            return
        self.active = False
        self.timer.cancel()
        self.off()


def run(cmd):
    return lambda: subprocess.Popen(cmd, shell=True, creationflags=CREATE_NO_WINDOW)


def audio(mic=False):
    comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
    dev = AudioUtilities.GetMicrophone() if mic else AudioUtilities.GetSpeakers()
    ev = getattr(dev, "EndpointVolume", None)
    if ev is None:
        ev = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None).QueryInterface(IAudioEndpointVolume)
    return ev


AUMID_ALIASES = {"308046b0af4a39cb": "firefox", "6f193ccc56814779": "firefox"}  # Firefox reports a hash, not its name


def stem(name):
    s = name.split("!")[-1].split("\\")[-1].lower().replace(".exe", "")
    return AUMID_ALIASES.get(s, s)


def player_sessions():
    """Audio sessions of the app behind the current media session (falls back to config "media_app")."""
    comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
    aumid = MEDIA.get("aumid", "")
    target = stem(aumid) if aumid else stem(CONFIG.get("media_app", "spotify.exe"))
    for s in AudioUtilities.GetAllSessions():
        if s.Process:
            p = stem(s.Process.name())
            if target and (p == target or target in p or p in target):
                yield s.SimpleAudioVolume


def player_volume():
    """(percent, muted, follows_app) for the player; whole-PC volume when the app has no audio session."""
    vols = list(player_sessions())
    if vols:
        return round(vols[0].GetMasterVolume() * 100), bool(vols[0].GetMute()), True
    ev = audio()
    return round(ev.GetMasterVolumeLevelScalar() * 100), bool(ev.GetMute()), False


def set_player_volume(pct):
    pct = max(0, min(100, pct)) / 100
    vols = list(player_sessions())
    for v in vols:
        v.SetMasterVolume(pct, None)
    if not vols:
        audio().SetMasterVolumeLevelScalar(pct, None)


def player_step(delta):
    set_player_volume(player_volume()[0] + delta)


def player_mute():
    vols = list(player_sessions())
    if not vols:
        return keys(0xAD)()
    muted = not vols[0].GetMute()
    for v in vols:
        v.SetMute(muted, None)


def toggle_mic():
    ev = audio(mic=True)
    ev.SetMute(not ev.GetMute(), None)


VK = dict({"ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "enter": 0x0D, "esc": 0x1B, "tab": 0x09,
           "space": 0x20, "backspace": 0x08, "delete": 0x2E, "left": 0x25, "up": 0x26, "right": 0x27,
           "down": 0x28, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22, "printscreen": 0x2C,
           "volup": 0xAF, "voldown": 0xAE, "volmute": 0xAD, "next": 0xB0, "prev": 0xB1, "playpause": 0xB3},
          **{c: ord(c.upper()) for c in string.ascii_lowercase + string.digits},
          **{"f%d" % n: 0x6F + n for n in range(1, 25)})


def open_first(targets):
    """Open the first existing file path, or the first URL / protocol / program name."""
    def go():
        for t in targets:
            t = os.path.expandvars(t)
            is_path = ("\\" in t or "/" in t) and "://" not in t
            if not is_path or os.path.exists(t):
                return os.startfile(t)
        raise FileNotFoundError(targets)
    return go


def app_action(app):
    if "open" in app:
        t = app["open"]
        return open_first(t if isinstance(t, list) else [t])
    if "run" in app:
        return run(app["run"])
    if "keys" in app:
        names = [k.lower() for k in app["keys"]]
        bad = [k for k in names if k not in VK]
        if bad:
            raise ValueError("unknown key name(s): %s" % ", ".join(bad))
        return keys(*[VK[k] for k in names])
    raise ValueError('needs one of "open", "run" or "keys"')


DEFAULT_APPS = [
    {"label": "Chrome", "icon": "globe", "color": "blue", "run": "start chrome"},
    {"label": "Explorer", "icon": "folder", "color": "blue", "run": "explorer"},
    {"label": "Task Mgr", "icon": "pulse", "color": "orange", "run": "taskmgr"},
    {"label": "Settings", "icon": "sliders", "color": "orange", "open": "ms-settings:"},
]


def load_apps():
    apps = []
    for n, app in enumerate(CONFIG.get("apps", DEFAULT_APPS)):
        try:
            label = str(app["label"])
            icon = app.get("icon", "grid")
            if icon not in ICONS:
                print('config.json: apps[%d] "%s": unknown icon "%s", using "grid"' % (n, label, icon))
                icon = "grid"
            color = app.get("color", "blue")
            if color not in COLORS:
                print('config.json: apps[%d] "%s": unknown color "%s", using "blue"' % (n, label, color))
                color = "blue"
            apps.append((label, icon, color, app_action(app)))
        except KeyError as e:
            print('config.json: skipping apps[%d]: missing "%s"' % (n, e.args[0]))
        except (ValueError, TypeError) as e:
            print("config.json: skipping apps[%d]: %s" % (n, e))
    if len(apps) > 12:
        print("config.json: %d apps, only the first 12 fit on the page" % len(apps))
    return apps[:12]


# (label, icon, color, action, flags)  flags: c = confirm, b:<key> = badge
# Virtual-key codes: learn.microsoft.com/windows/win32/inputdev/virtual-key-codes
MEDIA_BTNS = [
    ("Shuffle", "shuffle", "purple", lambda: toggle_shuffle()),
    ("Prev", "prev", "purple", keys(0xB1)),
    ("Play / Pause", "play", "purple", keys(0xB3)),
    ("Next", "next", "purple", keys(0xB0)),
    ("Repeat", "repeat", "purple", lambda: cycle_repeat()),
    ("Player Mute", "mute", "sky", lambda: player_mute()),
    ("Player Vol -", "vol-", "sky", lambda: player_step(-5)),
    ("Player Vol +", "vol+", "sky", lambda: player_step(5)),
]


def restore_all():
    def cb(hwnd, _):
        if u32.IsIconic(hwnd) and u32.IsWindowVisible(hwnd) and u32.GetWindowTextLengthW(hwnd):
            u32.ShowWindow(hwnd, 9)  # SW_RESTORE
        return True
    u32.EnumWindows(ENUM_PROC(cb), 0)


CONTROLS = [
    ("Mic", "mic", "red", toggle_mic, "b:mic"),
    ("Call Mute", "micoff", "red", lambda: call_action("mute")),
    ("Camera", "camera", "red", lambda: call_action("camera")),
    ("Deafen", "deafen", "red", lambda: call_action("deafen")),
    ("Push to Talk", "radio", "red", Hold(lambda: call_action("mute"), lambda: call_action("mute"))),
    ("Vol -", "vol-", "sky", keys(0xAE), "b:vol"),
    ("Mute", "mute", "sky", keys(0xAD), "b:mute"),
    ("Vol +", "vol+", "sky", keys(0xAF), "b:vol"),
    ("Restore All", "restore", "orange", lambda: restore_all()),
    ("Desktop", "monitor", "orange", keys(0x5B, 0x44)),
    ("Lock", "lock", "orange", run("rundll32.exe user32.dll,LockWorkStation")),
]


# ---------- PC stats (Windows API via ctypes) ----------

if sys.platform == "win32":
    from ctypes import wintypes

    k32, u32 = ctypes.windll.kernel32, ctypes.windll.user32
    k32.GetTickCount64.restype = ctypes.c_ulonglong
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                               ctypes.POINTER(wintypes.DWORD)]
    u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    u32.IsIconic.argtypes = u32.IsWindowVisible.argtypes = [wintypes.HWND]
    u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    u32.GetForegroundWindow.restype = wintypes.HWND
    u32.SetForegroundWindow.argtypes = u32.BringWindowToTop.argtypes = [wintypes.HWND]
    u32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    ENUM_PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    class MEMSTAT(ctypes.Structure):
        _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD)] + \
                   [(n, ctypes.c_ulonglong) for n in ("total", "avail", "tpf", "apf", "tv", "av", "aev")]

class PDH_VALUE(ctypes.Structure):
    _fields_ = [("status", ctypes.c_uint32), ("value", ctypes.c_double)]


class PDH_ITEM(ctypes.Structure):
    _fields_ = [("name", ctypes.c_wchar_p), ("v", PDH_VALUE)]


class Counter:
    if sys.platform == "win32":
        pdh = ctypes.windll.pdh
        pdh.PdhOpenQueryW.argtypes = [wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(wintypes.HANDLE)]
        pdh.PdhAddEnglishCounterW.argtypes = [wintypes.HANDLE, wintypes.LPCWSTR, ctypes.c_size_t,
                                              ctypes.POINTER(wintypes.HANDLE)]
        pdh.PdhCollectQueryData.argtypes = [wintypes.HANDLE]
        pdh.PdhGetFormattedCounterArrayW.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                                     ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        for f in ("PdhOpenQueryW", "PdhAddEnglishCounterW", "PdhCollectQueryData", "PdhGetFormattedCounterArrayW"):
            getattr(pdh, f).restype = wintypes.DWORD

    lock = threading.Lock()

    def __init__(self, path):
        self.q, self.c = wintypes.HANDLE(), wintypes.HANDLE()
        self.ok = self.pdh.PdhOpenQueryW(None, 0, ctypes.byref(self.q)) == 0 and \
            self.pdh.PdhAddEnglishCounterW(self.q, path, 0, ctypes.byref(self.c)) == 0
        if self.ok:
            self.pdh.PdhCollectQueryData(self.q)

    def total(self):
        if not self.ok:
            return None
        with self.lock:
            self.pdh.PdhCollectQueryData(self.q)
            size, count, fmt = wintypes.DWORD(0), wintypes.DWORD(0), 0x200 | 0x8000
            self.pdh.PdhGetFormattedCounterArrayW(self.c, fmt, ctypes.byref(size), ctypes.byref(count), None)
            if not size.value:
                return 0.0
            buf = ctypes.create_string_buffer(size.value)
            if self.pdh.PdhGetFormattedCounterArrayW(self.c, fmt, ctypes.byref(size), ctypes.byref(count), buf):
                return None
            items = ctypes.cast(buf, ctypes.POINTER(PDH_ITEM))
            return sum(items[i].v.value for i in range(count.value) if items[i].v.status == 0)


COUNTERS = {}


def counter(name, path):
    if name not in COUNTERS:
        try:
            COUNTERS[name] = Counter(path)
        except Exception:
            return None
    return COUNTERS[name].total()


_last_cpu = [0, 0]


def cpu_pct():
    idle, kern, user = ctypes.c_ulonglong(), ctypes.c_ulonglong(), ctypes.c_ulonglong()
    k32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kern), ctypes.byref(user))
    total = kern.value + user.value
    dt, di = total - _last_cpu[0], idle.value - _last_cpu[1]
    _last_cpu[:] = [total, idle.value]
    return round(100 * (1 - di / dt)) if dt else 0


def ram():
    m = MEMSTAT()
    m.length = ctypes.sizeof(m)
    k32.GlobalMemoryStatusEx(ctypes.byref(m))
    return {"used": m.total - m.avail, "total": m.total}


def disks():
    out = []
    for letter in string.ascii_uppercase:
        root = letter + ":\\"
        if k32.GetDriveTypeW(root) == 3:  # DRIVE_FIXED
            u = shutil.disk_usage(root)
            out.append({"name": letter + ":", "used": u.used, "total": u.total})
    return out


def windows():
    out = []

    def cb(hwnd, _):
        n = u32.GetWindowTextLengthW(hwnd)
        if n:
            pid, exe = wintypes.DWORD(), ""
            u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            h = k32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
            if h:
                path, size = ctypes.create_unicode_buffer(260), wintypes.DWORD(260)
                if k32.QueryFullProcessImageNameW(h, 0, path, ctypes.byref(size)):
                    exe = path.value.rsplit("\\", 1)[-1].lower()
                k32.CloseHandle(h)
            buf = ctypes.create_unicode_buffer(n + 1)
            u32.GetWindowTextW(hwnd, buf, n + 1)
            out.append((hwnd, buf.value, exe, bool(u32.IsWindowVisible(hwnd))))
        return True

    u32.EnumWindows(ENUM_PROC(cb), 0)
    return out


def spotify_titles():
    return [t for _, t, exe, _ in windows() if exe == "spotify.exe"]


CTRL, SHIFT = 0x11, 0x10
CALL_KEYS = {
    "discord": {"mute": (CTRL, SHIFT, 0x4D), "deafen": (CTRL, SHIFT, 0x44)},  # Ctrl+Shift+M / D
    "teams": {"mute": (CTRL, SHIFT, 0x4D), "camera": (CTRL, SHIFT, 0x4F)},    # Ctrl+Shift+M / O
    "meet": {"mute": (CTRL, 0x44), "camera": (CTRL, 0x45)},                    # Ctrl+D / E
}
BROWSERS = ("chrome.exe", "msedge.exe", "brave.exe", "firefox.exe", "opera.exe")


def call_windows(wins):
    found = {}
    for hwnd, title, exe, visible in wins:
        t = title.lower()
        if not visible:
            continue
        if exe == "discord.exe":
            found.setdefault("discord", hwnd)
        elif exe in ("ms-teams.exe", "teams.exe"):
            if "teams" not in found or "meeting" in t or "call" in t:
                found["teams"] = hwnd
        elif exe in BROWSERS and ("meet -" in t or "google meet" in t):
            found.setdefault("meet", hwnd)
    return found


def focus(hwnd):
    if u32.IsIconic(hwnd):
        u32.ShowWindow(hwnd, 9)  # SW_RESTORE
    fg = u32.GetForegroundWindow()
    me, them = k32.GetCurrentThreadId(), u32.GetWindowThreadProcessId(fg, None)
    u32.AttachThreadInput(me, them, True)
    u32.SetForegroundWindow(hwnd)
    u32.BringWindowToTop(hwnd)
    u32.AttachThreadInput(me, them, False)


def call_action(what):
    targets = [(app, hwnd) for app, hwnd in call_windows(windows()).items() if what in CALL_KEYS[app]]
    if not targets:
        raise RuntimeError("no Discord / Teams / Meet window open for " + what)
    prev = u32.GetForegroundWindow()
    for app, hwnd in targets:
        focus(hwnd)
        time.sleep(0.15)
        keys(*CALL_KEYS[app][what])()
        time.sleep(0.1)
    if prev:
        focus(prev)


def now_playing(titles):
    if not titles:
        return {"state": "off"}
    for t in titles:
        if " - " in t and not t.startswith("GDI+"):
            artist, title = t.split(" - ", 1)
            return {"state": "playing", "artist": artist, "title": title, "app": "Spotify"}
    return {"state": "paused", "app": "Spotify"}


# ---------- media session (album art, progress, seek) via Windows media controls ----------

MEDIA = {"state": "off"}
ART = [b"", 0]
LOOP = [None]


async def _session(mgr):
    for s in mgr.get_sessions():
        if "spotify" in s.source_app_user_model_id.lower():
            return s
    return mgr.get_current_session()


ERRORS = []


def log_once(where, e):
    msg = "%s: %s: %s" % (where, type(e).__name__, e)
    if msg not in ERRORS:
        ERRORS.append(msg)
        print("[media] " + msg, flush=True)


async def _read(ref):
    stream = await ref.open_read_async()
    buf = Buffer(stream.size)
    await stream.read_async(buf, buf.capacity, InputStreamOptions.READ_AHEAD)
    try:
        return bytes(buf)
    except TypeError:
        from winrt.windows.storage.streams import DataReader
        out = bytearray(buf.length)
        DataReader.from_buffer(buf).read_bytes(out)
        return bytes(out)


async def read_session(s, last):
    p = await s.try_get_media_properties_async()
    info = {"state": "paused", "title": p.title or "", "artist": p.artist or ""}
    try:
        pb = s.get_playback_info()
        info["state"] = "playing" if pb.playback_status == 4 else "paused"
        info["shuffle"] = bool(pb.is_shuffle_active)
        info["repeat"] = int(pb.auto_repeat_mode or 0)
    except Exception as e:
        log_once("playback", e)
    try:
        tl = s.get_timeline_properties()
        pos, dur = tl.position.total_seconds(), (tl.end_time - tl.start_time).total_seconds()
        if info["state"] == "playing":
            lag = (datetime.now(tl.last_updated_time.tzinfo) - tl.last_updated_time).total_seconds()
            pos += lag if 0 < lag < 3600 else 0
        info["pos"], info["dur"] = max(0, min(pos, dur)), dur
    except Exception as e:
        log_once("timeline", e)
    try:
        app = s.source_app_user_model_id.split("!")[-1].split("\\")[-1].replace(".exe", "")
        info["app"], info["aumid"] = app[:16], s.source_app_user_model_id
    except Exception as e:
        log_once("app", e)
    if (info["title"], info["artist"]) != last[0]:
        last[0] = (info["title"], info["artist"])
        try:
            ART[0] = await _read(p.thumbnail) if p.thumbnail else b""
        except Exception as e:
            ART[0] = b""
            log_once("cover", e)
        ART[1] += 1
    info["art"] = ART[1] if ART[0] else 0
    return info


async def media_loop():
    LOOP[0] = asyncio.get_running_loop()
    mgr, last = None, [None]
    while True:
        try:
            if mgr is None:
                mgr = await MediaManager.request_async()
            s = await _session(mgr)
            info = await read_session(s, last) if s else {"state": "off"}
            MEDIA.clear()
            MEDIA.update(info)
        except Exception as e:
            log_once("loop", e)
            mgr = None
        await asyncio.sleep(1)


def smtc(fn):
    async def go():
        return await fn(await _session(await MediaManager.request_async()))
    if not asyncio.run_coroutine_threadsafe(go(), LOOP[0]).result(5):
        raise RuntimeError("player refused")


def seek(seconds):
    smtc(lambda s: s.try_change_playback_position_async(int(max(0, seconds) * 10_000_000)))


def toggle_shuffle():
    smtc(lambda s: s.try_change_shuffle_active_async(not s.get_playback_info().is_shuffle_active))


def cycle_repeat():  # off -> all -> one -> off
    smtc(lambda s: s.try_change_auto_repeat_mode_async({0: 2, 2: 1, 1: 0}[s.get_playback_info().auto_repeat_mode or 0]))


def stats():
    out = {"cpu": cpu_pct(), "ram": ram(), "disks": disks(),
           "media": dict(MEDIA) if MediaManager else {"state": "off"}}
    if out["media"].get("state") == "off":
        try:
            out["media"] = now_playing(spotify_titles())
        except Exception:
            pass
    try:  # Note: sums all network adapters
        gpu = counter("gpu", r"\GPU Engine(*engtype_3D)\Utilization Percentage")
        out["gpu"] = None if gpu is None else round(min(100, gpu))
        out["net"] = {"down": counter("rx", r"\Network Interface(*)\Bytes Received/sec") or 0,
                      "up": counter("tx", r"\Network Interface(*)\Bytes Sent/sec") or 0}
    except Exception:
        pass
    if AudioUtilities:
        try:
            sp = audio()
            out["volume"], out["vol_muted"] = round(sp.GetMasterVolumeLevelScalar() * 100), bool(sp.GetMute())
            out["mic_muted"] = bool(audio(mic=True).GetMute())
        except Exception:
            pass
        try:
            out["player_volume"], out["player_muted"], _ = player_volume()
        except Exception:
            pass
    return out


# ---------- page ----------

SPEAKER = '<path d="M11 5L6 9H2v6h4l5 4z" fill="currentColor"/>'
MIC = '<rect x="9" y="2" width="6" height="12" rx="3"/><path d="M19 10v1a7 7 0 0 1-14 0v-1M12 18v4M8 22h8"/>'
HEADSET = '<path d="M3 18v-6a9 9 0 0 1 18 0v6"/><path d="M21 19a2 2 0 0 1-2 2h-1v-6h3zM3 19a2 2 0 0 0 2 2h1v-6H3z"/>'
MONITOR = '<rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/>'
SLASH = '<path d="M2 2l20 20"/>'
ICONS = {
    "vol": SPEAKER + '<path d="M15.5 8.5a5 5 0 0 1 0 7M19 5a10 10 0 0 1 0 14"/>',
    "vol-": SPEAKER + '<path d="M16 12h6"/>',
    "vol+": SPEAKER + '<path d="M16 12h6M19 9v6"/>',
    "mute": SPEAKER + '<path d="M23 9l-6 6M17 9l6 6"/>',
    "prev": '<path d="M19 20L8 12l11-8z" fill="currentColor"/><path d="M5 19V5" stroke-width="3"/>',
    "play": '<path d="M7 4.5l12.5 7.5L7 19.5z" fill="currentColor" stroke-width="1"/>',
    "pause": '<rect x="6" y="4" width="4" height="16" rx="1" fill="currentColor" stroke="none"/>'
             '<rect x="14" y="4" width="4" height="16" rx="1" fill="currentColor" stroke="none"/>',
    "next": '<path d="M5 4l11 8-11 8z" fill="currentColor"/><path d="M19 5v14" stroke-width="3"/>',
    "shuffle": '<path d="M16 3h5v5M4 20L21 3M21 16v5h-5M15 15l6 6M4 4l5 5"/>',
    "repeat": '<path d="M17 1l4 4-4 4"/><path d="M3 11V9a4 4 0 0 1 4-4h14M7 23l-4-4 4-4"/><path d="M21 13v2a4 4 0 0 1-4 4H3"/>',
    "expand": '<path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7"/>',
    "grid": '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/>'
            '<rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
    "code": '<path d="M16 18l6-6-6-6M8 6l-6 6 6 6"/>',
    "globe": '<circle cx="12" cy="12" r="10"/><path d="M2 12h20M12 2a15 15 0 0 1 0 20M12 2a15 15 0 0 0 0 20"/>',
    "folder": '<path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/>',
    "term": '<path d="M4 17l6-6-6-6M12 19h8"/>',
    "music": '<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>',
    "lock": '<rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/>',
    "chat": '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/><path d="M8 9h8M8 13h5"/>',
    "phone": '<path d="M22 16.9v3a2 2 0 0 1-2.2 2 19.8 19.8 0 0 1-8.6-3.1 19.5 19.5 0 0 1-6-6A19.8 19.8 0 0 1 2.1 '
             '4.2 2 2 0 0 1 4.1 2h3a2 2 0 0 1 2 1.7c.1.9.4 1.8.7 2.7a2 2 0 0 1-.5 2.1L8 9.8a16 16 0 0 0 6 6l1.3-1.3'
             'a2 2 0 0 1 2.1-.4c.9.3 1.8.6 2.7.7a2 2 0 0 1 1.7 2z"/>',
    "headset": HEADSET,
    "deafen": HEADSET + SLASH,
    "cal": '<rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/>',
    "pulse": '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>',
    "sliders": '<path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6"/>',
    "scissors": '<circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/>'
                '<path d="M20 4L8.1 15.9M14.5 14.5L20 20M8.1 8.1L12 12"/>',
    "monitor": MONITOR,
    "camera": '<path d="M23 7l-7 5 7 5z"/><rect x="1" y="5" width="15" height="14" rx="2"/>',
    "restore": '<rect x="3" y="7" width="14" height="14" rx="2"/><path d="M7 7V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2h-2"/>',
    "screenoff": MONITOR + SLASH,
    "mic": MIC,
    "micoff": MIC + SLASH,
    "radio": '<rect x="5" y="8" width="14" height="14" rx="2"/><path d="M8 3l8 5M9 17h6"/><circle cx="12" cy="13" r="1.5"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 1v3M12 20v3M4.2 4.2l2.1 2.1M17.7 17.7l2.1 2.1M1 12h3M20 12h3'
           'M4.2 19.8l2.1-2.1M17.7 6.3l2.1-2.1"/>',
    "sundim": '<circle cx="12" cy="12" r="4"/><path d="M12 5v1M12 18v1M5 12h1M18 12h1M7 7l.7.7M16.3 16.3l.7.7'
              'M7 17l.7-.7M16.3 7.7l.7-.7"/>',
    "speaker": '<rect x="4" y="2" width="16" height="20" rx="2"/><circle cx="12" cy="14" r="4"/><path d="M12 6h.01"/>',
    "moon": '<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>',
    "trash": '<path d="M3 6h18M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6'
             'M10 11v6M14 11v6"/>',
}
def rgb(hex_color):
    h = hex_color.lstrip("#")
    return "%d,%d,%d" % tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def svg(name, cls=""):
    return '<svg viewBox="0 0 24 24"%s>%s</svg>' % (' class="%s"' % cls if cls else "", ICONS[name])


def tiles(buttons, first):
    out = ""
    for n, b in enumerate(buttons):
        label, icon, color, action = b[:4]
        flags = b[4] if len(b) > 4 else ""
        attrs = ' data-i="%d"' % (first + n)
        attrs += ' data-h="1"' if isinstance(action, Hold) else ""
        attrs += ' data-c="1"' if flags == "c" else ""
        attrs += ' data-b="%s"' % flags[2:] if flags.startswith("b:") else ""
        out += '<button class="t k-%s"%s><i>%s</i><span>%s</span><em></em></button>' % (
            color, attrs, svg(icon), html.escape(label))
    return out


def build_page():
    with open(os.path.join(HERE, "deck.html"), encoding="utf-8") as f:
        page = f.read()
    media_index = {b[0]: len(APPS) + n for n, b in enumerate(MEDIA_BTNS)}
    tile_css = "".join(".t.k-%s{background-color:rgba(%s,.22);border-color:rgba(%s,.55)}.t.k-%s i{color:rgb(%s)}"
                       % ((name,) + (rgb(c),) * 2 + (name, rgb(c))) for name, c in COLORS.items())
    rail = "".join('<a data-p="%d">%s<span>%s</span></a>' % (n, svg(icon), label) for n, (icon, label) in
                   enumerate((("grid", "Apps"), ("music", "Media"), ("sliders", "Controls"), ("pulse", "System"))))
    fill = {"tile_css": tile_css, "rail": rail, "apps": tiles(APPS, 0),
            "controls": tiles(CONTROLS, len(APPS) + len(MEDIA_BTNS)), "accent": ACCENT, "accent_rgb": rgb(ACCENT)}

    def sub(m):
        key = m.group(1)
        if key.startswith("icon:"):
            return svg(*key[5:].split(":"))
        if key.startswith("i:"):
            return str(media_index[key[2:]])
        return fill[key]
    return re.sub(r"\{\{([^}]+)\}\}", sub, page)


APPS = load_apps()
BUTTONS = APPS + MEDIA_BTNS + CONTROLS
try:
    PAGE = build_page()
except FileNotFoundError:
    sys.exit("deck.html is missing. Keep it in the same folder as tabdeck.py.")

MANIFEST = '{"name":"Deck","short_name":"Deck","start_url":"/","display":"fullscreen",' \
           '"orientation":"landscape","background_color":"#04060c","theme_color":"#04060c"}'


def same(a, b):
    return hmac.compare_digest(a.encode(), b.encode())


class Handler(BaseHTTPRequestHandler):
    def host_ok(self):
        # Host must be an IP or localhost (blocks DNS rebinding)
        host = self.headers.get("Host", "").rsplit(":", 1)[0].strip("[]")
        if host == "localhost":
            return True
        try:
            ipaddress.ip_address(host)
            return True
        except ValueError:
            return False

    def allowed(self):
        if not self.host_ok():
            return False
        if not TOKEN:
            return True
        cookie = re.search(r"(?:^|;\s*)deck=([^;]*)", self.headers.get("Cookie", ""))
        return bool(cookie) and same(cookie.group(1), TOKEN)

    def reply(self, code, body=b"", ctype="text/plain", extra=()):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path, _, query = self.path.partition("?")
        extra = ()
        if TOKEN and path == "/" and self.host_ok() and same(query.replace("key=", "", 1), TOKEN):
            extra = (("Set-Cookie", "deck=%s; Max-Age=315360000; Path=/; HttpOnly; SameSite=Strict" % TOKEN),)
        elif path == "/manifest.json":
            return self.reply(200, MANIFEST.encode(), "application/manifest+json")
        elif not self.allowed():
            return self.reply(403, b"Forbidden. Open /?key=<DECK_TOKEN> once on this device.")
        try:
            if path == "/stats":
                body, ctype = json.dumps(stats()).encode(), "application/json"
            elif path == "/debug":
                body, ctype = json.dumps({"media": MEDIA, "errors": ERRORS, "extras_missing":
                                          {k: str(v) for k, v in MISSING.items()}}, indent=2).encode(), "application/json"
            elif path == "/art":
                body, ctype = ART[0], "image/jpeg"
            else:
                body, ctype = PAGE.encode(), "text/html; charset=utf-8"
        except Exception:
            return self.reply(500, b"error")
        self.reply(200, body, ctype, extra)

    def do_POST(self):
        # custom header: other websites can't send it without a CORS preflight, which this server never answers
        if self.headers.get("X-Deck") != "1" or not self.allowed():
            return self.reply(403)
        kind, _, arg = self.path[1:].partition("/")
        code = 404
        try:
            if kind == "seek":
                seek(float(arg))
                code = 204
            elif kind == "vol":
                set_player_volume(int(arg))
                code = 204
            elif kind in ("a", "d", "u") and arg.isdigit() and int(arg) < len(BUTTONS):
                action = BUTTONS[int(arg)][3]
                fn = action if kind == "a" else getattr(action, {"d": "down", "u": "up"}[kind], None)
                if callable(fn):
                    fn()
                    code = 204
        except Exception:
            code = 500
        self.send_response(code)
        self.end_headers()

    def log_message(self, *args):
        pass


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))  # no traffic sent, only picks the LAN interface
        return s.getsockname()[0]
    finally:
        s.close()


def firewall_rule_exists():
    for name in ("Tablet Deck", "tabdeck"):
        r = subprocess.run(["netsh", "advfirewall", "firewall", "show", "rule", "name=" + name],
                           capture_output=True, creationflags=CREATE_NO_WINDOW, timeout=10)
        if r.returncode == 0:
            return True
    return False


if __name__ == "__main__":
    assert now_playing([]) == {"state": "off"}
    assert now_playing(["Spotify Premium"])["state"] == "paused"
    assert now_playing(["GDI+ Window (Spotify.exe)", "Artist - Song - Live"])["title"] == "Song - Live"

    print("Tablet Deck")
    print("  %d app buttons from %s" % (len(APPS), "config.json" if CONFIG else "built-in defaults"))
    print("  extras: audio=%s media=%s" % (bool(AudioUtilities), bool(MediaManager)))
    for name, err in MISSING.items():
        print("    %s off: %s: %s" % (name, type(err).__name__, err))
    if MISSING:
        print('    fix: "%s" -m pip install -r "%s"' % (sys.executable, os.path.join(HERE, "requirements.txt")))
    try:
        server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    except OSError as e:
        if e.errno in (98, 48, 10048) or getattr(e, "winerror", None) == 10048:
            sys.exit("Port %d is already in use. Is the deck already running (pythonw.exe in Task Manager)?\n"
                     "Or pick another \"port\" in config.json." % PORT)
        raise
    try:
        if not firewall_rule_exists():
            print("  If the tablet can't connect, allow the port once in an admin PowerShell:")
            print('    netsh advfirewall firewall add rule name="Tablet Deck" dir=in action=allow protocol=TCP '
                  'localport=%d profile=private' % PORT)
            print("  (your Wi-Fi must be set to Private in Windows network settings)")
    except Exception:
        pass
    if MediaManager:
        threading.Thread(target=lambda: asyncio.run(media_loop()), daemon=True).start()

    url = "http://%s:%d/" % (lan_ip(), PORT)
    if TOKEN:
        print("  open on the tablet: %s?key=<your DECK_TOKEN>  (once, it is remembered)" % url)
    else:
        print("  open on the tablet: %s" % url)
        print("  no DECK_TOKEN set: anyone on this network can use the deck")
    print("  Ctrl+C to stop")
    server.serve_forever()
