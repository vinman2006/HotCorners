"""Xiaomi RC (VID 0x2717 / PID 0x32B9) Button Mapper & Voice Probe for Windows.

Features:
  - Reads raw HID reports directly (zero third-party dependencies).
  - Supports true key hold/release & smooth auto-repeat for arrow keys.
  - Maps Apps -> Start (Win), Back -> Universal Back (Alt+Left), Home -> native passthrough,
    D-Pad -> Arrow keys, OK -> YouTube Play/Pause (k), Volume +/- -> Core Audio +/-1%,
    Power -> single-press Sleep / double-press Shutdown.
  - Optional WH_KEYBOARD_LL suppression so native Windows VK_BROWSER_HOME / VK_BROWSER_BACK /
    VK_VOLUME_* / VK_SLEEP do not fire a second time when triggered from the Xiaomi RC.
  - Easy JSON config (xiaomi_rc_config.json) for remapping Netflix, Prime Video, etc.
  - --learn mode prints exact usage codes (e.g. "0x000C:0x006A") without firing actions.
  - --voice-probe records any vendor HID packets (ReportID 6/7/8) to voice_capture.bin
    to verify whether this remote revision streams microphone audio over HID.

Usage:
    python xiaomi_rc_mapper.py                 # run button mapper
    python xiaomi_rc_mapper.py --learn         # inspect exact button codes safely
    python xiaomi_rc_mapper.py --voice-probe   # test/capture vendor voice packets
    python xiaomi_rc_mapper.py --config path.json
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import os
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path

# Keep OpenBLAS/OMP single-threaded before numpy is imported (~355 MB commit RAM saved;
# ONNX Runtime manages its own num_threads pool for sherpa-onnx).
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")
os.environ.setdefault("NUMEXPR_NUM_THREADS", "1")

VENDOR_ID = 0x2717
PRODUCT_ID = 0x32B9

GENERIC_READ = 0x80000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
FILE_FLAG_OVERLAPPED = 0x40000000
DIGCF_PRESENT = 0x00000002
DIGCF_DEVICEINTERFACE = 0x00000010
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
ERROR_IO_PENDING = 997
WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
HIDP_INPUT = 0
HIDP_STATUS_SUCCESS = 0x00110000

INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002

WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012
WM_SYSCOMMAND = 0x0112
SC_MONITORPOWER = 0xF170
HWND_BROADCAST = 0xFFFF
SMTO_ABORTIFHUNG = 0x0002
LLKHF_INJECTED = 0x00000010
VK_SLEEP = 0x5F
VK_BROWSER_BACK = 0xA6
VK_BROWSER_HOME = 0xAC
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF

VK_MAP: dict[str, tuple[int, bool]] = {
    "up": (0x26, True),
    "down": (0x28, True),
    "left": (0x25, True),
    "right": (0x27, True),
    "home": (0x24, True),
    "end": (0x23, True),
    "pgup": (0x21, True),
    "pgdn": (0x22, True),
    "insert": (0x2D, True),
    "delete": (0x2E, True),
    "enter": (0x0D, False),
    "return": (0x0D, False),
    "esc": (0x1B, False),
    "escape": (0x1B, False),
    "space": (0x20, False),
    "tab": (0x09, False),
    "backspace": (0x08, False),
    "win": (0x5B, True),
    "lwin": (0x5B, True),
    "rwin": (0x5C, True),
    "ctrl": (0x11, False),
    "alt": (0x12, False),
    "shift": (0x10, False),
    "apps": (0x5D, True),
    "menu": (0x5D, True),
    "browser_back": (0xA6, True),
    "browser_forward": (0xA7, True),
    "browser_home": (0xAC, True),
    "volume_mute": (0xAD, True),
    "mute": (0xAD, True),
    "volume_down": (0xAE, True),
    "volume_up": (0xAF, True),
    "media_next": (0xB0, True),
    "media_prev": (0xB1, True),
    "media_stop": (0xB2, True),
    "play_pause": (0xB3, True),
    "f1": (0x70, False),
    "f2": (0x71, False),
    "f3": (0x72, False),
    "f4": (0x73, False),
    "f5": (0x74, False),
    "f6": (0x75, False),
    "f7": (0x76, False),
    "f8": (0x77, False),
    "f9": (0x78, False),
    "f10": (0x79, False),
    "f11": (0x7A, False),
    "f12": (0x7B, False),
    "comma": (0xBC, False),
    ",": (0xBC, False),
    "<": (0xBC, False),
    "period": (0xBE, False),
    ".": (0xBE, False),
    ">": (0xBE, False),
    "slash": (0xBF, False),
    "/": (0xBF, False),
}

# Add single alphanumeric keys a-z and 0-9.
for _ch in "abcdefghijklmnopqrstuvwxyz":
    VK_MAP[_ch] = (ord(_ch.upper()), False)
for _ch in "0123456789":
    VK_MAP[_ch] = (ord(_ch), False)

setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
hid = ctypes.WinDLL("hid", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
powrprof = ctypes.WinDLL("powrprof", use_last_error=True)


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wt.DWORD),
        ("Data2", wt.WORD),
        ("Data3", wt.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("InterfaceClassGuid", GUID),
        ("Flags", wt.DWORD),
        ("Reserved", ctypes.c_void_p),
    ]


class HIDD_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("Size", wt.ULONG),
        ("VendorID", wt.USHORT),
        ("ProductID", wt.USHORT),
        ("VersionNumber", wt.USHORT),
    ]


class HIDP_CAPS(ctypes.Structure):
    _fields_ = [
        ("Usage", wt.USHORT),
        ("UsagePage", wt.USHORT),
        ("InputReportByteLength", wt.USHORT),
        ("OutputReportByteLength", wt.USHORT),
        ("FeatureReportByteLength", wt.USHORT),
        ("Reserved", wt.USHORT * 17),
        ("NumberLinkCollectionNodes", wt.USHORT),
        ("NumberInputButtonCaps", wt.USHORT),
        ("NumberInputValueCaps", wt.USHORT),
        ("NumberInputDataIndices", wt.USHORT),
        ("NumberOutputButtonCaps", wt.USHORT),
        ("NumberOutputValueCaps", wt.USHORT),
        ("NumberOutputDataIndices", wt.USHORT),
        ("NumberFeatureButtonCaps", wt.USHORT),
        ("NumberFeatureValueCaps", wt.USHORT),
        ("NumberFeatureDataIndices", wt.USHORT),
    ]


class USAGE_AND_PAGE(ctypes.Structure):
    _fields_ = [("Usage", wt.USHORT), ("UsagePage", wt.USHORT)]


class OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_size_t),
        ("InternalHigh", ctypes.c_size_t),
        ("Offset", wt.DWORD),
        ("OffsetHigh", wt.DWORD),
        ("hEvent", wt.HANDLE),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wt.DWORD),
        ("wParamL", wt.WORD),
        ("wParamH", wt.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _INPUT_UNION)]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wt.DWORD),
        ("scanCode", wt.DWORD),
        ("flags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class SYSTEM_POWER_CAPABILITIES(ctypes.Structure):
    _fields_ = [
        ("PowerButtonPresent", ctypes.c_ubyte),
        ("SleepButtonPresent", ctypes.c_ubyte),
        ("LidPresent", ctypes.c_ubyte),
        ("SystemS1", ctypes.c_ubyte),
        ("SystemS2", ctypes.c_ubyte),
        ("SystemS3", ctypes.c_ubyte),
        ("SystemS4", ctypes.c_ubyte),
        ("SystemS5", ctypes.c_ubyte),
        ("HiberFilePresent", ctypes.c_ubyte),
        ("FullWake", ctypes.c_ubyte),
        ("VideoDimPresent", ctypes.c_ubyte),
        ("ApmPresent", ctypes.c_ubyte),
        ("UpsPresent", ctypes.c_ubyte),
        ("ThermalControl", ctypes.c_ubyte),
        ("ProcessorThrottle", ctypes.c_ubyte),
        ("ProcessorMinThrottle", ctypes.c_ubyte),
        ("ProcessorMaxThrottle", ctypes.c_ubyte),
        ("FastSystemS4", ctypes.c_ubyte),
        ("Hiberboot", ctypes.c_ubyte),
        ("WakeAlarmPresent", ctypes.c_ubyte),
        ("AoAc", ctypes.c_ubyte),
        ("DiskSpinDown", ctypes.c_ubyte),
        ("HiberFileType", ctypes.c_ubyte),
        ("AoAcConnectivitySupported", ctypes.c_ubyte),
        ("spare3", ctypes.c_ubyte * 6),
        ("SystemBatteriesPresent", ctypes.c_ubyte),
        ("BatteriesAreShortTerm", ctypes.c_ubyte),
        ("BatteryScale", ctypes.c_ubyte * 24),
        ("AcOnLineWake", ctypes.c_uint32),
        ("SoftLidWake", ctypes.c_uint32),
        ("RtcWake", ctypes.c_uint32),
        ("MinDeviceWakeState", ctypes.c_uint32),
        ("DefaultLowLatencyWake", ctypes.c_uint32),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM)

setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.POINTER(GUID),
    wt.DWORD,
    ctypes.POINTER(SP_DEVICE_INTERFACE_DATA),
]
setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
    ctypes.c_void_p,
    ctypes.POINTER(SP_DEVICE_INTERFACE_DATA),
    ctypes.c_void_p,
    wt.DWORD,
    ctypes.POINTER(wt.DWORD),
    ctypes.c_void_p,
]
setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]

kernel32.CreateFileW.restype = wt.HANDLE
kernel32.CreateFileW.argtypes = [
    wt.LPCWSTR, wt.DWORD, wt.DWORD, ctypes.c_void_p, wt.DWORD, wt.DWORD, wt.HANDLE
]
kernel32.CreateEventW.restype = wt.HANDLE
kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.BOOL, wt.LPCWSTR]
kernel32.ReadFile.argtypes = [
    wt.HANDLE, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD), ctypes.POINTER(OVERLAPPED)
]
kernel32.GetOverlappedResult.argtypes = [
    wt.HANDLE, ctypes.POINTER(OVERLAPPED), ctypes.POINTER(wt.DWORD), wt.BOOL
]
kernel32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
kernel32.CancelIo.argtypes = [wt.HANDLE]
kernel32.ResetEvent.argtypes = [wt.HANDLE]
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.GetCurrentThreadId.restype = wt.DWORD
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.QueryFullProcessImageNameW.argtypes = [
    wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)
]
kernel32.QueryFullProcessImageNameW.restype = wt.BOOL

hid.HidD_GetHidGuid.argtypes = [ctypes.POINTER(GUID)]
hid.HidD_GetAttributes.argtypes = [wt.HANDLE, ctypes.POINTER(HIDD_ATTRIBUTES)]
hid.HidD_GetPreparsedData.argtypes = [wt.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
hid.HidD_FreePreparsedData.argtypes = [ctypes.c_void_p]
hid.HidP_GetCaps.argtypes = [ctypes.c_void_p, ctypes.POINTER(HIDP_CAPS)]
hid.HidP_GetCaps.restype = wt.LONG
hid.HidP_MaxUsageListLength.argtypes = [ctypes.c_int, wt.USHORT, ctypes.c_void_p]
hid.HidP_MaxUsageListLength.restype = wt.ULONG
hid.HidP_GetUsagesEx.argtypes = [
    ctypes.c_int, wt.USHORT, ctypes.POINTER(USAGE_AND_PAGE), ctypes.POINTER(wt.ULONG),
    ctypes.c_void_p, ctypes.c_void_p, wt.ULONG,
]
hid.HidP_GetUsagesEx.restype = wt.LONG

user32.SendInput.argtypes = [wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wt.UINT
user32.MapVirtualKeyW.argtypes = [wt.UINT, wt.UINT]
user32.MapVirtualKeyW.restype = wt.UINT
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD]
user32.SetWindowsHookExW.restype = wt.HHOOK
user32.CallNextHookEx.argtypes = [wt.HHOOK, ctypes.c_int, wt.WPARAM, wt.LPARAM]
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.UnhookWindowsHookEx.argtypes = [wt.HHOOK]
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.SendMessageTimeoutW.argtypes = [
    wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM, wt.UINT, wt.UINT, ctypes.POINTER(ctypes.c_size_t)
]
user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t
user32.GetForegroundWindow.restype = wt.HWND
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowThreadProcessId.restype = wt.DWORD

powrprof.GetPwrCapabilities.argtypes = [ctypes.POINTER(SYSTEM_POWER_CAPABILITIES)]
powrprof.GetPwrCapabilities.restype = ctypes.c_ubyte
powrprof.SetSuspendState.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_ubyte]
powrprof.SetSuspendState.restype = ctypes.c_ubyte


_INPUT_SIZE = ctypes.sizeof(INPUT)
_SCAN_CACHE: dict[int, int] = {
    vk: int(user32.MapVirtualKeyW(vk, 0)) for vk, _ext in set(VK_MAP.values())
}


def _make_key_input(vk: int, extended: bool, keyup: bool) -> INPUT:
    flags = 0
    if extended:
        flags |= KEYEVENTF_EXTENDEDKEY
    if keyup:
        flags |= KEYEVENTF_KEYUP
    scan = _SCAN_CACHE.get(vk)
    if scan is None:
        scan = int(user32.MapVirtualKeyW(vk, 0))
        _SCAN_CACHE[vk] = scan
    return INPUT(
        type=INPUT_KEYBOARD,
        ki=KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0),
    )


def send_vk(vk: int, extended: bool, keyup: bool) -> None:
    inp = _make_key_input(vk, extended, keyup)
    user32.SendInput(1, ctypes.byref(inp), _INPUT_SIZE)


def send_key_tap(key_name: str) -> None:
    spec = VK_MAP.get(key_name.lower())
    if not spec:
        if sys.stdout is not None:
            print(f"  [WARN] Unknown key name: {key_name}")
        return
    vk, ext = spec
    pair = (INPUT * 2)(
        _make_key_input(vk, ext, False),
        _make_key_input(vk, ext, True),
    )
    user32.SendInput(2, pair, _INPUT_SIZE)


def send_hotkey(keys: list[str]) -> None:
    specs: list[tuple[int, bool]] = []
    for k in keys:
        spec = VK_MAP.get(k.lower())
        if not spec:
            if sys.stdout is not None:
                print(f"  [WARN] Unknown key name in hotkey: {k}")
            return
        specs.append(spec)
    n = len(specs)
    if n == 0:
        return
    downs = (INPUT * n)(*(_make_key_input(vk, ext, False) for vk, ext in specs))
    user32.SendInput(n, downs, _INPUT_SIZE)
    time.sleep(0.02)
    ups = (INPUT * n)(*(_make_key_input(vk, ext, True) for vk, ext in reversed(specs)))
    user32.SendInput(n, ups, _INPUT_SIZE)


def send_keys_down(keys: list[str]) -> None:
    inps = []
    for k in keys:
        spec = VK_MAP.get(k.lower())
        if spec:
            inps.append(_make_key_input(spec[0], spec[1], False))
        elif sys.stdout is not None:
            print(f"  [WARN] Unknown key name: {k}")
    if inps:
        arr = (INPUT * len(inps))(*inps)
        user32.SendInput(len(inps), arr, _INPUT_SIZE)


def send_keys_up(keys: list[str]) -> None:
    inps = []
    for k in reversed(keys):
        spec = VK_MAP.get(k.lower())
        if spec:
            inps.append(_make_key_input(spec[0], spec[1], True))
    if inps:
        arr = (INPUT * len(inps))(*inps)
        user32.SendInput(len(inps), arr, _INPUT_SIZE)


def _make_guid(guid_str: str) -> GUID:
    import uuid

    u = uuid.UUID(guid_str)
    return GUID(
        u.time_low,
        u.time_mid,
        u.time_hi_version,
        (ctypes.c_ubyte * 8)(*u.bytes[8:]),
    )


def _vcall(obj: ctypes.c_void_p, index: int, restype, *argtypes):
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[index])
    return lambda *args: fn(obj, *args)


_OLE32 = ctypes.OleDLL("ole32")
_CLSID_MMDEV_ENUM = _make_guid("BCDE0395-E52F-467C-8E3D-C4579291692E")
_IID_MMDEV_ENUM = _make_guid("A95664D2-9614-4F35-A746-DE8DB63617E6")
_IID_AUDIO_VOL = _make_guid("5CDF2C82-841E-4546-9722-0CF74078229A")
_VOL_TLS = threading.local()


def _release_volume_endpoint() -> None:
    cached = getattr(_VOL_TLS, "endpoint", None)
    if not cached:
        return
    _VOL_TLS.endpoint = None
    vol_ptr, dev_ptr, enum_ptr, _get_fn, _set_fn = cached
    for ptr in (vol_ptr, dev_ptr, enum_ptr):
        if ptr and ptr.value:
            try:
                _vcall(ptr, 2, wt.ULONG)()
            except Exception:
                pass


def _get_volume_endpoint():
    cached = getattr(_VOL_TLS, "endpoint", None)
    if cached is not None:
        return cached
    if not getattr(_VOL_TLS, "co_init", False):
        _OLE32.CoInitialize(None)
        _VOL_TLS.co_init = True
    enum_ptr = ctypes.c_void_p()
    dev_ptr = ctypes.c_void_p()
    vol_ptr = ctypes.c_void_p()
    try:
        _OLE32.CoCreateInstance(
            ctypes.byref(_CLSID_MMDEV_ENUM),
            None,
            23,
            ctypes.byref(_IID_MMDEV_ENUM),
            ctypes.byref(enum_ptr),
        )
        hr = _vcall(
            enum_ptr, 4, ctypes.c_long, wt.DWORD, wt.DWORD, ctypes.POINTER(ctypes.c_void_p)
        )(0, 0, ctypes.byref(dev_ptr))
        if hr != 0:
            raise OSError(f"GetDefaultAudioEndpoint failed: {hr:#x}")
        hr = _vcall(
            dev_ptr,
            3,
            ctypes.c_long,
            ctypes.POINTER(GUID),
            wt.DWORD,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        )(ctypes.byref(_IID_AUDIO_VOL), 23, None, ctypes.byref(vol_ptr))
        if hr != 0:
            raise OSError(f"IMMDevice::Activate failed: {hr:#x}")
        get_fn = _vcall(vol_ptr, 9, ctypes.c_long, ctypes.POINTER(ctypes.c_float))
        set_fn = _vcall(vol_ptr, 7, ctypes.c_long, ctypes.c_float, ctypes.c_void_p)
        cached = (vol_ptr, dev_ptr, enum_ptr, get_fn, set_fn)
        _VOL_TLS.endpoint = cached
        return cached
    except Exception:
        for ptr in (vol_ptr, dev_ptr, enum_ptr):
            if ptr and ptr.value:
                try:
                    _vcall(ptr, 2, wt.ULONG)()
                except Exception:
                    pass
        raise


def adjust_master_volume(delta_percent: float) -> float | None:
    """Adjust Windows master volume by delta_percent (e.g. +1 or -1) via cached Core Audio.

    Automatically re-acquires the default audio endpoint on device change/disconnect.
    """
    level = ctypes.c_float()
    for attempt in range(2):
        try:
            _vol_ptr, _dev_ptr, _enum_ptr, get_fn, set_fn = _get_volume_endpoint()
            hr = get_fn(ctypes.byref(level))
            if hr != 0:
                raise OSError(f"GetMasterVolumeLevelScalar failed: {hr:#x}")
            new_scalar = max(0.0, min(1.0, level.value + (delta_percent / 100.0)))
            hr = set_fn(ctypes.c_float(new_scalar), None)
            if hr != 0:
                raise OSError(f"SetMasterVolumeLevelScalar failed: {hr:#x}")
            return round(new_scalar * 100.0, 1)
        except Exception:
            _release_volume_endpoint()
            if attempt == 1:
                vk = VK_VOLUME_UP if delta_percent >= 0 else VK_VOLUME_DOWN
                send_vk(vk, True, False)
                send_vk(vk, True, True)
                return None
    return None


class EventLogger:
    """Small size-bounded event logger with a persistent buffered file handle."""

    def __init__(self, path: Path | None, max_bytes: int = 262144) -> None:
        self.path = path
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        self._fp = None
        self._approx_bytes = 0
        self._has_stdout = sys.stdout is not None
        if self.path:
            try:
                self._approx_bytes = self.path.stat().st_size if self.path.exists() else 0
                self._fp = self.path.open("ab")
            except OSError:
                self._fp = None

    def write(self, msg: str) -> None:
        if self._has_stdout:
            try:
                print(msg, flush=True)
            except OSError:
                pass
        if not self.path:
            return
        line = msg if msg.endswith("\n") else msg + "\n"
        encoded = line.encode("utf-8", "replace")
        with self._lock:
            try:
                if self._approx_bytes >= self.max_bytes:
                    if self._fp is not None:
                        try:
                            self._fp.close()
                        except OSError:
                            pass
                        self._fp = None
                    if self.path.exists():
                        data = self.path.read_bytes()
                        keep = data[-(self.max_bytes // 2) :]
                        nl = keep.find(b"\n")
                        if nl >= 0:
                            keep = keep[nl + 1 :]
                        self.path.write_bytes(keep)
                        self._approx_bytes = len(keep)
                    self._fp = self.path.open("ab")
                elif self._fp is None:
                    self._fp = self.path.open("ab")
                self._fp.write(encoded)
                self._fp.flush()
                self._approx_bytes += len(encoded)
            except OSError:
                pass

    def close(self) -> None:
        with self._lock:
            if self._fp is not None:
                try:
                    self._fp.close()
                except OSError:
                    pass
                self._fp = None


class DoubleTapTracker:
    """Distinguishes single press (after window) from double press (immediately)."""

    def __init__(
        self,
        window_sec: float = 0.55,
        cooldown_sec: float = 0.15,
        lockout_sec: float = 1.0,
    ) -> None:
        self.window_sec = max(0.15, float(window_sec))
        self.cooldown_sec = max(0.0, float(cooldown_sec))
        self.lockout_sec = max(0.0, float(lockout_sec))
        self.pending_at: float | None = None
        self.last_press_at: float = -1e9
        self.lockout_until: float = -1e9

    def on_press(self, now: float) -> str | None:
        """Register a press at monotonic time `now`. Returns 'double', 'ignored', or None."""
        if now < self.lockout_until:
            return "ignored"
        if self.cooldown_sec > 0.0 and (now - self.last_press_at) < self.cooldown_sec:
            return "ignored"
        self.last_press_at = now
        if self.pending_at is not None and (now - self.pending_at) <= self.window_sec:
            self.pending_at = None
            self.lockout_until = now + self.lockout_sec
            return "double"
        self.pending_at = now
        return None

    def poll(self, now: float) -> str | None:
        """Check whether a pending single press window has elapsed."""
        if self.pending_at is not None and (now - self.pending_at) >= self.window_sec:
            self.pending_at = None
            return "single"
        return None

    def reset(self) -> None:
        self.pending_at = None


def is_modern_standby() -> bool:
    caps = SYSTEM_POWER_CAPABILITIES()
    if not powrprof.GetPwrCapabilities(ctypes.byref(caps)):
        return False
    return bool(caps.AoAc) and not (caps.SystemS1 or caps.SystemS2 or caps.SystemS3)


def trigger_sleep() -> str:
    """Put Windows to sleep, supporting both S0 Modern Standby and classic S3."""
    if is_modern_standby():
        result = ctypes.c_size_t(0)
        user32.SendMessageTimeoutW(
            HWND_BROADCAST,
            WM_SYSCOMMAND,
            SC_MONITORPOWER,
            2,
            SMTO_ABORTIFHUNG,
            500,
            ctypes.byref(result),
        )
        return "sleep(modern_standby_display_off)"
    ok = powrprof.SetSuspendState(0, 0, 0)
    if not ok:
        err = ctypes.get_last_error()
        return f"sleep_failed(err={err})"
    return "sleep(s3)"


def trigger_shutdown(delay_sec: int = 2, message: str = "Xiaomi RC double-press: shutting down") -> str:
    delay = max(0, int(delay_sec))
    cmd = ["shutdown", "/s", "/t", str(delay)]
    if message:
        cmd.extend(["/c", message])
    subprocess.Popen(cmd, close_fds=True)
    return f"shutdown(delay={delay}s)"


class NativeKeySuppressor:
    """Suppresses native Browser Home/Back, Volume, or Sleep keys briefly after RC HID events."""

    def __init__(
        self,
        suppress_home: bool,
        suppress_back: bool,
        suppress_volume: bool = False,
        suppress_power: bool = False,
    ) -> None:
        self.suppress_home = suppress_home
        self.suppress_back = suppress_back
        self.suppress_volume = suppress_volume
        self.suppress_power = suppress_power
        self.home_until = 0.0
        self.back_until = 0.0
        self.volume_until = 0.0
        self.power_until = 0.0
        self._hook = None
        self._thread_id = 0
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._proc = HOOKPROC(self._callback)

    def mark_home(self, window_sec: float = 0.5) -> None:
        self.home_until = time.monotonic() + window_sec

    def mark_back(self, window_sec: float = 0.5) -> None:
        self.back_until = time.monotonic() + window_sec

    def mark_volume(self, window_sec: float = 0.5) -> None:
        self.volume_until = time.monotonic() + window_sec

    def mark_power(self, window_sec: float = 0.8) -> None:
        self.power_until = time.monotonic() + window_sec

    def _callback(self, n_code: int, w_param: int, l_param: int) -> int:
        if n_code >= 0 and w_param in (WM_KEYDOWN, WM_SYSKEYDOWN, WM_KEYUP, WM_SYSKEYUP):
            info = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            if not (info.flags & LLKHF_INJECTED):
                now = time.monotonic()
                if self.suppress_home and info.vkCode == VK_BROWSER_HOME and now <= self.home_until:
                    return 1
                if self.suppress_back and info.vkCode == VK_BROWSER_BACK and now <= self.back_until:
                    return 1
                if (
                    self.suppress_volume
                    and info.vkCode in (VK_VOLUME_UP, VK_VOLUME_DOWN)
                    and now <= self.volume_until
                ):
                    return 1
                if self.suppress_power and info.vkCode == VK_SLEEP and now <= self.power_until:
                    return 1
        return user32.CallNextHookEx(self._hook, n_code, w_param, l_param)

    def _run(self) -> None:
        self._thread_id = kernel32.GetCurrentThreadId()
        self._hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._proc, None, 0)
        self._ready.set()
        if not self._hook:
            return
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            pass
        user32.UnhookWindowsHookEx(self._hook)
        self._hook = None

    def start(self) -> None:
        if not (
            self.suppress_home
            or self.suppress_back
            or self.suppress_volume
            or self.suppress_power
        ):
            return
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)

    def stop(self) -> None:
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        if self._thread:
            self._thread.join(timeout=1.0)


def find_xiaomi_rc_path(vid: int = VENDOR_ID, pid: int = PRODUCT_ID) -> str | None:
    hid_guid = GUID()
    hid.HidD_GetHidGuid(ctypes.byref(hid_guid))
    hdev = setupapi.SetupDiGetClassDevsW(
        ctypes.byref(hid_guid), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE
    )
    if not hdev or hdev == INVALID_HANDLE_VALUE:
        raise OSError("SetupDiGetClassDevsW failed")
    try:
        ifdata = SP_DEVICE_INTERFACE_DATA()
        ifdata.cbSize = ctypes.sizeof(ifdata)
        idx = 0
        while setupapi.SetupDiEnumDeviceInterfaces(
            ctypes.c_void_p(hdev), None, ctypes.byref(hid_guid), idx, ctypes.byref(ifdata)
        ):
            idx += 1
            req = wt.DWORD()
            setupapi.SetupDiGetDeviceInterfaceDetailW(
                ctypes.c_void_p(hdev), ctypes.byref(ifdata), None, 0, ctypes.byref(req), None
            )
            buf = ctypes.create_string_buffer(req.value)
            cb_size = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 6
            ctypes.cast(buf, ctypes.POINTER(wt.DWORD))[0] = cb_size
            if not setupapi.SetupDiGetDeviceInterfaceDetailW(
                ctypes.c_void_p(hdev), ctypes.byref(ifdata), buf, req, None, None
            ):
                continue
            path = ctypes.wstring_at(ctypes.addressof(buf) + 4)
            h = kernel32.CreateFileW(
                path, 0, FILE_SHARE_READ | FILE_SHARE_WRITE, None, OPEN_EXISTING, 0, None
            )
            if not h or h == INVALID_HANDLE_VALUE:
                continue
            try:
                attrs = HIDD_ATTRIBUTES()
                attrs.Size = ctypes.sizeof(attrs)
                if hid.HidD_GetAttributes(h, ctypes.byref(attrs)):
                    if attrs.VendorID == vid and attrs.ProductID == pid:
                        return path
            finally:
                kernel32.CloseHandle(h)
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(ctypes.c_void_p(hdev))
    return None


def usage_key(usage_page: int, usage: int) -> str:
    return f"0X{usage_page:04X}:0X{usage:04X}"


def get_foreground_context() -> tuple[str, str]:
    """Return lowercase (process_exe_name, window_title) of the active foreground window."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return "", ""
    title_buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, title_buf, 512)
    title = title_buf.value.strip().lower()

    proc_name = ""
    pid = wt.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value:
        # PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        hproc = kernel32.OpenProcess(0x1000, False, pid.value)
        if hproc:
            try:
                size = wt.DWORD(512)
                path_buf = ctypes.create_unicode_buffer(512)
                if kernel32.QueryFullProcessImageNameW(hproc, 0, path_buf, ctypes.byref(size)):
                    proc_name = Path(path_buf.value).name.lower()
            finally:
                kernel32.CloseHandle(hproc)
    return proc_name, title


def resolve_context_key(entry: dict, proc_name: str, title: str) -> dict:
    """Pick the matching rule dict for (proc_name, title), or entry['default']."""
    proc_l = proc_name.lower()
    title_l = title.lower()
    for rule in entry.get("rules", []):
        procs = [str(p).lower() for p in rule.get("processes", [])]
        if procs and proc_l not in procs:
            continue
        keywords = [str(k).lower() for k in rule.get("title_keywords", [])]
        if keywords and not any(kw in title_l for kw in keywords):
            continue
        return rule
    return entry.get("default", {"action": "ignore"})


def execute_action(
    entry: dict,
    suppressor: NativeKeySuppressor,
    code: str,
    vol_cfg: dict | None = None,
    logger: EventLogger | None = None,
) -> float | None:
    def _log(msg: str) -> None:
        if logger:
            logger.write(msg)
        else:
            print(msg, flush=True)

    action = entry.get("action", "ignore").lower()
    code_u = code.upper()
    if code_u == "0X000C:0X0223" and action not in ("passthrough", "ignore"):
        suppressor.mark_home()
    elif code_u == "0X000C:0X0224" and action not in ("passthrough", "ignore"):
        suppressor.mark_back()
    elif code_u == "0X000C:0X0030" and action not in ("passthrough", "ignore"):
        suppressor.mark_power()
    elif action in ("volume_up", "volume_down"):
        suppressor.mark_volume(0.6)

    if action == "context_key":
        proc_name, title = get_foreground_context()
        chosen = resolve_context_key(entry, proc_name, title)
        chosen_action = str(chosen.get("action", "key" if "key" in chosen else "ignore")).lower()
        chosen_entry = {**chosen, "action": chosen_action}
        label = chosen.get("name") or chosen.get("key") or chosen_action
        _log(
            f"  [CONTEXT] proc={proc_name or '?'} title={title[:64]!r} -> {label}"
        )
        if chosen_action != "context_key":
            return execute_action(chosen_entry, suppressor, code, vol_cfg, logger)
        return None
    if action == "key":
        key = entry.get("key", "")
        if entry.get("tap", False):
            send_key_tap(key)
        else:
            spec = VK_MAP.get(key.lower())
            if spec:
                send_vk(spec[0], spec[1], False)
    elif action == "hotkey":
        keys = entry.get("keys", [])
        if keys:
            send_hotkey(keys)
    elif action in ("volume_up", "volume_down"):
        step = float(entry.get("step_percent", (vol_cfg or {}).get("step_percent", 1)))
        delta = step if action == "volume_up" else -step
        return adjust_master_volume(delta)
    elif action == "sleep":
        if entry.get("dry_run", False):
            _log(f"  [DRY RUN] {code} -> sleep")
        else:
            result = trigger_sleep()
            _log(f"  [POWER] {code} -> {result}")
    elif action == "shutdown":
        delay_sec = int(entry.get("delay_sec", 2))
        message = str(entry.get("message", "Xiaomi RC double-press: shutting down"))
        if entry.get("dry_run", False):
            _log(f"  [DRY RUN] {code} -> shutdown(delay={delay_sec}s)")
        else:
            result = trigger_shutdown(delay_sec=delay_sec, message=message)
            _log(f"  [POWER] {code} -> {result}")
    elif action == "url":
        target = entry.get("target", "")
        if target:
            webbrowser.open(target)
    elif action == "app":
        target = entry.get("target", "")
        args = entry.get("args", [])
        if target:
            subprocess.Popen([target, *args], close_fds=True)
    elif action == "cmd":
        target = entry.get("target", "")
        if target:
            subprocess.Popen(target, shell=True, close_fds=True)
    elif action in ("passthrough", "ignore"):
        pass
    else:
        _log(f"  [WARN] Unknown action '{action}' for {code}")
    return None


def release_action(entry: dict) -> None:
    if entry.get("action", "").lower() == "key" and not entry.get("tap", False):
        key = entry.get("key", "")
        spec = VK_MAP.get(key.lower())
        if spec:
            send_vk(spec[0], spec[1], True)


def load_config(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def run_session(
    path: str,
    args: argparse.Namespace,
    logger: EventLogger | None = None,
    voice_engine=None,
    is_in_text_box_fn=None,
) -> tuple[bool, int, int]:
    """Run one active HID session until disconnect or KeyboardInterrupt.

    Returns (interrupted_by_user, voice_packets, voice_bytes).
    """
    def _log(msg: str) -> None:
        if logger:
            logger.write(msg)
        else:
            print(msg, flush=True)

    cfg = load_config(args.config) if args.config.exists() else {"mappings": {}}
    mappings: dict[str, dict] = {k.upper(): v for k, v in cfg.get("mappings", {}).items()}
    repeat_delay = float(cfg.get("repeat_delay_sec", 0.40))
    repeat_interval = float(cfg.get("repeat_interval_sec", 0.06))
    vol_cfg: dict = cfg.get("volume_control", {})
    vol_step = float(vol_cfg.get("step_percent", 1))
    vol_cooldown = float(vol_cfg.get("cooldown_ms", 220)) / 1000.0
    vol_repeat_delay = float(vol_cfg.get("repeat_delay_sec", 0.55))
    vol_repeat_interval = float(vol_cfg.get("repeat_interval_sec", 0.18))

    suppressor = NativeKeySuppressor(
        suppress_home=bool(cfg.get("suppress_native_home", False)) and not (args.learn or args.voice_probe),
        suppress_back=bool(cfg.get("suppress_native_back", True)) and not (args.learn or args.voice_probe),
        suppress_volume=bool(cfg.get("suppress_native_volume", True)) and not (args.learn or args.voice_probe),
        suppress_power=bool(cfg.get("suppress_native_power", True)) and not (args.learn or args.voice_probe),
    )
    suppressor.start()

    h = kernel32.CreateFileW(
        path,
        GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE,
        None,
        OPEN_EXISTING,
        FILE_FLAG_OVERLAPPED,
        None,
    )
    if not h or h == INVALID_HANDLE_VALUE:
        err = ctypes.get_last_error()
        suppressor.stop()
        _log(f"[DISCONNECTED] Failed to open Xiaomi RC HID handle (Win32 error {err}).")
        return False, 0, 0

    event = kernel32.CreateEventW(None, True, False, None)
    ppd = ctypes.c_void_p()
    voice_file = None
    voice_packets = 0
    voice_bytes = 0
    held_keys: dict[str, tuple[dict, float]] = {}  # code -> (entry, next_repeat_time)
    last_volume_ts: dict[str, float] = {}
    last_key_ts: dict[str, float] = {}
    press_down_ts: dict[str, float] = {}
    dual_states: dict[str, dict] = {}
    double_tap_states: dict[str, tuple[DoubleTapTracker, dict]] = {}
    interrupted = False

    try:
        if args.voice_probe:
            out_path = Path(__file__).with_name("voice_capture.bin")
            voice_file = out_path.open("wb")
            _log(f"[VOICE PROBE] Saving vendor HID packets (ReportID 6/7/8) to {out_path}")

        if not hid.HidD_GetPreparsedData(h, ctypes.byref(ppd)):
            raise OSError("HidD_GetPreparsedData failed")
        caps = HIDP_CAPS()
        if hid.HidP_GetCaps(ppd, ctypes.byref(caps)) != HIDP_STATUS_SUCCESS:
            raise OSError("HidP_GetCaps failed")

        max_usages = max(32, int(hid.HidP_MaxUsageListLength(HIDP_INPUT, 0, ppd)))
        report_len = caps.InputReportByteLength
        buf = (ctypes.c_ubyte * report_len)()
        usage_list = (USAGE_AND_PAGE * max_usages)()
        usage_len = wt.ULONG(max_usages)
        ov = OVERLAPPED()
        ov.hEvent = event
        bytes_read = wt.DWORD()
        prev_usages: dict[int, set[tuple[int, int]]] = {}
        pending = False

        mode = "LEARN" if args.learn else ("VOICE PROBE" if args.voice_probe else "MAPPER")
        conn_ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        _log(f"[{conn_ts}] [CONNECTED] Xiaomi RC {mode} active (Ctrl+C to stop)")
        if mode == "MAPPER":
            _log(f"  Config: {args.config} ({len(mappings)} mappings)")
            _log(
                f"  Volume: +/-{vol_step:g}% step, {int(vol_cooldown * 1000)}ms cooldown, "
                f"{vol_repeat_delay:.2f}s hold delay"
            )
            _log(f"  Power mode: {'Modern Standby (S0)' if is_modern_standby() else 'Classic S3'}")
        _log("-" * 72)

        while True:
            if not pending:
                kernel32.ResetEvent(event)
                ok = kernel32.ReadFile(h, buf, report_len, ctypes.byref(bytes_read), ctypes.byref(ov))
                if ok:
                    pending = False
                    got_report = True
                else:
                    err = ctypes.get_last_error()
                    if err != ERROR_IO_PENDING:
                        _log(f"\n[DISCONNECTED] ReadFile stopped (Win32 error {err}).")
                        break
                    pending = True
                    got_report = False
            else:
                got_report = False

            if pending:
                # Adaptive wait: sleep up to 500ms when idle (HID interrupts wake instantly),
                # dropping to exact timer deadline / <=20ms while any button or voice timer runs.
                wait_ms = 500
                if not args.learn and not args.voice_probe:
                    now_w = time.monotonic()
                    next_due: float | None = None
                    for tracker, _entry in double_tap_states.values():
                        if tracker.pending_at is not None:
                            due = tracker.pending_at + tracker.window_sec
                            next_due = due if next_due is None else min(next_due, due)
                    for st in dual_states.values():
                        if st.get("pending_tap_deadline") is not None:
                            due = st["pending_tap_deadline"]
                            next_due = due if next_due is None else min(next_due, due)
                        if st.get("mode") == "voice":
                            wait_ms = min(wait_ms, 25)
                        elif (
                            st["down_at"] is not None
                            and not st["holding"]
                            and not st["ignore_release"]
                        ):
                            due = st["down_at"] + st["threshold"]
                            next_due = due if next_due is None else min(next_due, due)
                    for _entry, next_ts in held_keys.values():
                        next_due = next_ts if next_due is None else min(next_due, next_ts)
                    if next_due is not None:
                        rem_ms = int((next_due - now_w) * 1000) + 1
                        wait_ms = max(1, min(wait_ms, rem_ms))
                wait_res = kernel32.WaitForSingleObject(event, wait_ms)
                if wait_res == WAIT_OBJECT_0:
                    if not kernel32.GetOverlappedResult(
                        h, ctypes.byref(ov), ctypes.byref(bytes_read), False
                    ):
                        err2 = ctypes.get_last_error()
                        _log(f"\n[DISCONNECTED] Remote lost (Win32 error {err2}).")
                        break
                    pending = False
                    got_report = True
                elif wait_res != WAIT_TIMEOUT:
                    _log(f"\n[DISCONNECTED] WaitForSingleObject failed (res={wait_res}).")
                    break

            now = time.monotonic()

            # Check pending single-press timers for double_tap buttons (e.g. Power).
            if double_tap_states and not args.learn and not args.voice_probe:
                for code, (tracker, entry) in double_tap_states.items():
                    if tracker.poll(now) == "single":
                        single_entry = entry.get("single_action", {"action": "ignore"})
                        ts_s = datetime.now().strftime("%H:%M:%S.%f")[:-3]
                        _log(
                            f"[{ts_s}] [SINGLE TAP] {code} -> {single_entry.get('action', 'ignore')}"
                        )
                        execute_action(single_entry, suppressor, code, vol_cfg, logger)

            # Check hold_or_tap and assistant_smart buttons.
            if voice_engine is not None and not args.learn and not args.voice_probe:
                is_voice_holding = any(
                    st.get("mode") == "voice" and st.get("down_at") is not None
                    for st in dual_states.values()
                )
                voice_engine.poll(now, is_holding=is_voice_holding)
            if dual_states and not args.learn and not args.voice_probe:
                for code, st in dual_states.items():
                    if st.get("pending_tap_deadline") is not None and now >= st["pending_tap_deadline"]:
                        st["pending_tap_deadline"] = None
                        send_hotkey(st["tap_keys"])
                        st["toggle_active"] = True
                        st["mode"] = "idle"
                        ts_t = datetime.now().strftime("%H:%M:%S.%f")[:-3]
                        _log(
                            f"[{ts_t}] [TOGGLE START] {code} -> {'+'.join(st['tap_keys'])}"
                        )
                    if st.get("mode") == "voice":
                        if st["down_at"] is None and voice_engine is not None and not voice_engine.is_recording:
                            st["mode"] = "idle"
                        continue
                    if (
                        st["down_at"] is not None
                        and not st["holding"]
                        and not st["ignore_release"]
                        and (now - st["down_at"]) >= st["threshold"]
                    ):
                        st["holding"] = True
                        send_keys_down(st["hold_keys"])
                        ts_h = datetime.now().strftime("%H:%M:%S.%f")[:-3]
                        _log(f"[{ts_h}] [HOLD START] {code} -> holding {'+'.join(st['hold_keys'])}")

            # Smooth key-repeat for held keys and volume buttons.
            if held_keys and not args.learn and not args.voice_probe:
                for code, (entry, next_ts) in list(held_keys.items()):
                    action = entry.get("action", "").lower()
                    if action in ("volume_up", "volume_down"):
                        suppressor.mark_volume(0.6)
                        if now >= next_ts:
                            new_vol = execute_action(entry, suppressor, code, vol_cfg, logger)
                            last_volume_ts[code] = now
                            held_keys[code] = (entry, now + vol_repeat_interval)
                            if new_vol is not None:
                                _log(f"  [HOLD] {action} -> {new_vol:g}%")
                    elif entry.get("repeat", True) and now >= next_ts:
                        key_name = entry.get("key", "")
                        ts_r = datetime.now().strftime("%H:%M:%S.%f")[:-3]
                        _log(f"[{ts_r}] [REPEAT] {code} -> {key_name} (tap={entry.get('tap', False)})")
                        if entry.get("tap", False):
                            send_key_tap(key_name)
                        else:
                            spec = VK_MAP.get(key_name.lower())
                            if spec:
                                send_vk(spec[0], spec[1], False)
                        interval = float(entry.get("repeat_interval_sec", repeat_interval))
                        held_keys[code] = (entry, now + interval)

            if not got_report:
                continue

            n = bytes_read.value
            if n == 0:
                continue
            raw = bytes(buf[:n])
            report_id = raw[0]
            ts = datetime.now().strftime("%H:%M:%S.%f")[:-3]

            if report_id in (6, 7, 8):
                voice_packets += 1
                voice_bytes += n - 1
                if voice_file:
                    voice_file.write(raw[1:])
                    voice_file.flush()
                if voice_packets == 1 or voice_packets % 25 == 0:
                    _log(
                        f"[{ts}] VOICE/VENDOR ReportID={report_id} packets={voice_packets} "
                        f"payload_bytes={voice_bytes} sample=[{raw[:12].hex(' ')}]"
                    )
                continue

            usage_len.value = max_usages
            status = hid.HidP_GetUsagesEx(
                HIDP_INPUT, 0, usage_list, ctypes.byref(usage_len), ppd, buf, n
            )
            if status != HIDP_STATUS_SUCCESS:
                trimmed = raw.rstrip(b"\x00").hex(" ")
                _log(f"[{ts}] RAW ReportID={report_id} [{trimmed}]")
                continue

            active = {
                (usage_list[i].UsagePage, usage_list[i].Usage) for i in range(usage_len.value)
            }
            previous = prev_usages.get(report_id, set())
            if active == previous:
                continue
            prev_usages[report_id] = active
            diff_p = active - previous
            diff_r = previous - active
            pressed = sorted(diff_p) if len(diff_p) > 1 else list(diff_p)
            released = sorted(diff_r) if len(diff_r) > 1 else list(diff_r)

            for up, u in pressed:
                code = usage_key(up, u)
                press_now = time.monotonic()
                press_down_ts[code] = press_now
                entry = mappings.get(code)
                if args.learn or args.voice_probe:
                    name = entry.get("name", "UNMAPPED") if entry else "UNMAPPED"
                    trimmed = raw.rstrip(b"\x00").hex(" ")
                    _log(f"[{ts}] PRESS   {code}  ReportID={report_id}  ({name})  raw=[{trimmed}]")
                elif entry:
                    action = entry.get("action", "ignore").lower()
                    name = entry.get("name", code)
                    if action == "double_tap":
                        if code == "0X000C:0X0030":
                            win_s = float(entry.get("double_tap_window_sec", 0.55))
                            suppressor.mark_power(win_s + 0.5)
                        tracker = double_tap_states.get(code, (None, entry))[0]
                        if tracker is None:
                            tracker = DoubleTapTracker(
                                window_sec=float(entry.get("double_tap_window_sec", 0.55)),
                                cooldown_sec=float(entry.get("cooldown_ms", 150)) / 1000.0,
                                lockout_sec=float(entry.get("lockout_sec", 1.0)),
                            )
                            double_tap_states[code] = (tracker, entry)
                        event_kind = tracker.on_press(press_now)
                        if event_kind == "ignored":
                            _log(f"[{ts}] [COOLDOWN SKIP] {code} ReportID={report_id} ({name})")
                        elif event_kind == "double":
                            double_entry = entry.get("double_action", {"action": "ignore"})
                            _log(
                                f"[{ts}] [DOUBLE TAP] {code} ReportID={report_id} -> "
                                f"{double_entry.get('action', 'ignore')}"
                            )
                            execute_action(double_entry, suppressor, code, vol_cfg, logger)
                        else:
                            _log(
                                f"[{ts}] [WAIT] {code} ReportID={report_id} ({name}) "
                                f"window={tracker.window_sec:.2f}s"
                            )
                    elif action in ("hold_or_tap", "assistant_smart"):
                        st = dual_states.setdefault(
                            code,
                            {
                                "mode": "idle",
                                "down_at": None,
                                "holding": False,
                                "toggle_active": False,
                                "ignore_release": False,
                                "pending_tap_deadline": None,
                                "recent_stop_deadline": None,
                                "threshold": float(entry.get("hold_threshold_sec", 0.30)),
                                "double_tap_window": float(entry.get("double_tap_window_sec", 0.45)),
                                "double_tap_keys": list(entry.get("double_tap_keys", [])),
                                "hold_keys": list(entry.get("hold_keys", ["ctrl", "win"])),
                                "tap_keys": list(entry.get("tap_keys", ["ctrl", "win", "space"])),
                            },
                        )
                        has_dt = bool(st["double_tap_keys"])
                        dt_hit = has_dt and (
                            (
                                st["pending_tap_deadline"] is not None
                                and press_now <= st["pending_tap_deadline"]
                            )
                            or (
                                st["recent_stop_deadline"] is not None
                                and press_now <= st["recent_stop_deadline"]
                            )
                        )
                        if dt_hit:
                            st["pending_tap_deadline"] = None
                            st["recent_stop_deadline"] = None
                            st["toggle_active"] = False
                            st["holding"] = False
                            st["down_at"] = None
                            st["ignore_release"] = True
                            st["mode"] = "idle"
                            send_hotkey(st["double_tap_keys"])
                            if voice_engine is not None and voice_engine.toast is not None:
                                voice_engine.toast.show(
                                    f"Exit text box ({'+'.join(st['double_tap_keys']).title()})",
                                    duration_ms=700,
                                )
                            _log(
                                f"[{ts}] [DOUBLE TAP] {code} -> {'+'.join(st['double_tap_keys'])}"
                            )
                        elif st["toggle_active"]:
                            send_hotkey(st["tap_keys"])
                            st["toggle_active"] = False
                            st["ignore_release"] = True
                            st["down_at"] = None
                            st["mode"] = "idle"
                            if has_dt:
                                st["recent_stop_deadline"] = press_now + st["double_tap_window"]
                            _log(
                                f"[{ts}] [TOGGLE STOP] {code} -> {'+'.join(st['tap_keys'])}"
                            )
                        elif voice_engine is not None and voice_engine.is_recording:
                            voice_engine.finish_and_execute()
                            st["ignore_release"] = True
                            st["down_at"] = None
                            st["mode"] = "idle"
                            _log(f"[{ts}] [VOICE STOP] {code}")
                        elif action == "assistant_smart" and voice_engine is not None and is_in_text_box_fn is not None:
                            in_box, reason = is_in_text_box_fn()
                            if in_box:
                                st["mode"] = "wispr"
                                st["down_at"] = press_now
                                st["holding"] = False
                                st["ignore_release"] = False
                                _log(f"[{ts}] [ASSISTANT -> WISPR] {code} ({reason})")
                            elif voice_engine.start_recording():
                                st["mode"] = "voice"
                                st["down_at"] = press_now
                                st["holding"] = False
                                st["ignore_release"] = False
                                _log(f"[{ts}] [ASSISTANT -> VOICE] {code} ({reason})")
                            else:
                                st["mode"] = "idle"
                                st["down_at"] = None
                                st["ignore_release"] = True
                                _log(f"[{ts}] [ASSISTANT -> BUSY/NOT READY] {code} ({reason})")
                        else:
                            st["mode"] = "wispr"
                            st["down_at"] = press_now
                            st["holding"] = False
                            st["ignore_release"] = False
                    elif action in ("volume_up", "volume_down"):
                        suppressor.mark_volume(0.6)
                        if press_now - last_volume_ts.get(code, 0.0) < vol_cooldown:
                            _log(f"[{ts}] [COOLDOWN SKIP] {code} ReportID={report_id} -> {action}")
                            continue
                        new_vol = execute_action(entry, suppressor, code, vol_cfg, logger)
                        last_volume_ts[code] = press_now
                        held_keys[code] = (entry, press_now + vol_repeat_delay)
                        vol_text = f" ({new_vol:g}%)" if new_vol is not None else ""
                        _log(f"[{ts}] PRESS {code} ReportID={report_id} {name} -> {action}{vol_text}")
                    else:
                        cooldown_s = float(entry.get("cooldown_ms", 0)) / 1000.0
                        if cooldown_s > 0 and (press_now - last_key_ts.get(code, 0.0)) < cooldown_s:
                            _log(f"[{ts}] [COOLDOWN SKIP] {code} ReportID={report_id} -> {action}")
                            continue
                        last_key_ts[code] = press_now
                        _log(f"[{ts}] PRESS {code} ReportID={report_id} {name} -> {action}")
                        execute_action(entry, suppressor, code, vol_cfg, logger)
                        if action == "key" and entry.get("repeat", True):
                            delay_s = float(entry.get("repeat_delay_sec", repeat_delay))
                            held_keys[code] = (entry, press_now + delay_s)
                else:
                    _log(f"[{ts}] UNMAPPED {code}  ReportID={report_id}  (add to config JSON)")

            for up, u in released:
                code = usage_key(up, u)
                rel_now = time.monotonic()
                down_at = press_down_ts.pop(code, None)
                held_ms = f"{int((rel_now - down_at) * 1000)}ms" if down_at is not None else "?"
                if not args.learn and not args.voice_probe and code in dual_states:
                    st = dual_states[code]
                    if st["ignore_release"]:
                        st["ignore_release"] = False
                        st["down_at"] = None
                    elif st.get("mode") == "voice" and voice_engine is not None:
                        held_sec = (rel_now - st["down_at"]) if st["down_at"] is not None else 0.0
                        st["down_at"] = None
                        voice_engine.on_release(held_sec)
                        if held_sec >= st["threshold"]:
                            st["mode"] = "idle"
                            _log(f"[{ts}] [VOICE HOLD END] {code} held={held_ms}")
                        else:
                            _log(f"[{ts}] [VOICE LISTEN] {code} held={held_ms} (tap mode)")
                    elif st["holding"]:
                        send_keys_up(st["hold_keys"])
                        st["holding"] = False
                        st["down_at"] = None
                        st["mode"] = "idle"
                        _log(f"[{ts}] [HOLD END] {code} held={held_ms} -> released {'+'.join(st['hold_keys'])}")
                    elif st["down_at"] is not None:
                        down_at_ts = st["down_at"]
                        st["down_at"] = None
                        if st.get("double_tap_keys"):
                            st["pending_tap_deadline"] = max(
                                down_at_ts + st["double_tap_window"],
                                rel_now + 0.22,
                            )
                            _log(
                                f"[{ts}] [WAIT DOUBLE TAP] {code} held={held_ms}"
                            )
                        else:
                            send_hotkey(st["tap_keys"])
                            st["toggle_active"] = True
                            _log(
                                f"[{ts}] [TOGGLE START] {code} held={held_ms} -> {'+'.join(st['tap_keys'])}"
                            )
                    continue
                entry = held_keys.pop(code, (mappings.get(code), 0.0))[0]
                if not args.learn and not args.voice_probe and entry:
                    if entry.get("action", "").lower() in ("volume_up", "volume_down"):
                        suppressor.mark_volume(0.45)
                    _log(f"[{ts}] RELEASE {code} ReportID={report_id} held={held_ms}")
                    release_action(entry)
                else:
                    _log(f"[{ts}] RELEASE {code} ReportID={report_id} held={held_ms}")

    except KeyboardInterrupt:
        interrupted = True
        _log("\nStopping mapper...")
    except OSError as exc:
        _log(f"\n[DISCONNECTED] {exc}")
    finally:
        # Never fire a pending single-tap sleep on disconnect/shutdown.
        for tracker, _ in double_tap_states.values():
            tracker.reset()
        # Release any keys that were held when stopping or disconnecting.
        for st in dual_states.values():
            st["pending_tap_deadline"] = None
            st["recent_stop_deadline"] = None
            if st["holding"]:
                send_keys_up(st["hold_keys"])
                st["holding"] = False
        for entry, _ in held_keys.values():
            release_action(entry)
        kernel32.CancelIo(h)
        if voice_file:
            voice_file.close()
        if ppd:
            hid.HidD_FreePreparsedData(ppd)
        if event:
            kernel32.CloseHandle(event)
        kernel32.CloseHandle(h)
        suppressor.stop()

    return interrupted, voice_packets, voice_bytes


def main() -> int:
    default_cfg = Path(__file__).with_name("xiaomi_rc_config.json")
    parser = argparse.ArgumentParser(description="Xiaomi RC Windows button mapper")
    parser.add_argument("--config", type=Path, default=default_cfg, help="Path to JSON config")
    parser.add_argument("--learn", action="store_true", help="Print usage codes without firing actions")
    parser.add_argument(
        "--voice-probe",
        action="store_true",
        help="Capture vendor ReportID 6/7/8 packets to voice_capture.bin",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Check if Xiaomi RC is currently connected (exit 0 if yes, 1 if no)",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Do not wait/auto-reconnect when the remote is disconnected",
    )
    parser.add_argument(
        "--poll-sec",
        type=float,
        default=1.5,
        help="Seconds between Bluetooth connection checks while waiting (default: 1.5)",
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        default=None,
        help="Path to rotating event log (default: xiaomi_rc.log beside config)",
    )
    parser.add_argument(
        "--no-log",
        action="store_true",
        help="Disable writing the rotating event log file",
    )
    args = parser.parse_args()

    if args.status:
        path = find_xiaomi_rc_path()
        if path:
            print(f"CONNECTED: {path}")
            return 0
        print("DISCONNECTED: Xiaomi RC not detected.")
        return 1

    log_path = None if args.no_log else (args.log_file or args.config.with_name("xiaomi_rc.log"))
    logger = EventLogger(log_path)

    # Pre-load local Tier 1 voice engine once if any mapping uses assistant_smart.
    voice_engine = None
    is_in_text_box_fn = None
    if not (args.learn or args.voice_probe) and args.config.exists():
        try:
            init_cfg = load_config(args.config)
            for _code, _entry in init_cfg.get("mappings", {}).items():
                if str(_entry.get("action", "")).lower() == "assistant_smart":
                    from voice_command import VoiceCommandEngine, is_in_text_box

                    is_in_text_box_fn = is_in_text_box
                    cmd_file = Path(
                        _entry.get("voice_commands_file", "voice_commands.json")
                    )
                    if not cmd_file.is_absolute():
                        cmd_file = args.config.parent / cmd_file
                    voice_engine = VoiceCommandEngine(
                        cmd_file,
                        send_key_tap_fn=send_key_tap,
                        send_hotkey_fn=send_hotkey,
                        adjust_volume_fn=adjust_master_volume,
                        resolve_context_fn=resolve_context_key,
                        logger=logger.write,
                    )
                    break
        except Exception as exc:
            logger.write(f"[VOICE ERROR] Could not start VoiceCommandEngine: {exc}")

    waiting_printed = False
    try:
        while True:
            path = find_xiaomi_rc_path()
            if not path:
                if args.once:
                    logger.write(f"Xiaomi RC not found (VID=0x{VENDOR_ID:04X} PID=0x{PRODUCT_ID:04X}).")
                    logger.write("Ensure Bluetooth is connected and wake the remote by pressing OK or Back.")
                    return 1
                if not waiting_printed:
                    logger.write("[WAITING] Xiaomi RC not connected via Bluetooth. Checking automatically...")
                    waiting_printed = True
                time.sleep(max(0.5, args.poll_sec))
                continue

            waiting_printed = False
            interrupted, voice_packets, voice_bytes = run_session(
                path, args, logger, voice_engine, is_in_text_box_fn
            )
            if args.voice_probe:
                logger.write(
                    f"Voice probe finished: {voice_packets} vendor packets, "
                    f"{voice_bytes} payload bytes."
                )
            if interrupted or args.once or args.voice_probe:
                return 0
            logger.write("[WAITING] Remote disconnected. Will reactivate automatically when reconnected...")
            waiting_printed = True
            time.sleep(max(0.5, args.poll_sec))
    except KeyboardInterrupt:
        logger.write("\nStopped.")
        return 0
    finally:
        if voice_engine is not None:
            voice_engine.close()
        _release_volume_endpoint()
        logger.close()


if __name__ == "__main__":
    raise SystemExit(main())
