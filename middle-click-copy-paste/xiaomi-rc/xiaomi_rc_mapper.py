"""Xiaomi RC (VID 0x2717 / PID 0x32B9) Button Mapper & Voice Probe for Windows.

Features:
  - Reads raw HID reports directly (zero third-party dependencies).
  - Supports true key hold/release & smooth auto-repeat for arrow keys.
  - Maps Apps -> Start (Win), Back -> Universal Back (Alt+Left), Home -> Desktop (Win+D),
    D-Pad -> Arrow keys, OK -> Enter, Volume +/- -> native passthrough, Power -> ignored.
  - Optional WH_KEYBOARD_LL suppression so native Windows VK_BROWSER_HOME / VK_BROWSER_BACK
    do not fire a second time when triggered from the Xiaomi RC.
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
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path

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
LLKHF_INJECTED = 0x00000010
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


def send_vk(vk: int, extended: bool, keyup: bool) -> None:
    flags = 0
    if extended:
        flags |= KEYEVENTF_EXTENDEDKEY
    if keyup:
        flags |= KEYEVENTF_KEYUP
    scan = user32.MapVirtualKeyW(vk, 0)
    inp = INPUT(
        type=INPUT_KEYBOARD,
        ki=KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0),
    )
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def send_key_tap(key_name: str) -> None:
    spec = VK_MAP.get(key_name.lower())
    if not spec:
        print(f"  [WARN] Unknown key name: {key_name}")
        return
    vk, ext = spec
    send_vk(vk, ext, False)
    send_vk(vk, ext, True)


def send_hotkey(keys: list[str]) -> None:
    specs: list[tuple[int, bool]] = []
    for k in keys:
        spec = VK_MAP.get(k.lower())
        if not spec:
            print(f"  [WARN] Unknown key name in hotkey: {k}")
            return
        specs.append(spec)
    for vk, ext in specs:
        send_vk(vk, ext, False)
    time.sleep(0.02)
    for vk, ext in reversed(specs):
        send_vk(vk, ext, True)


def send_keys_down(keys: list[str]) -> None:
    for k in keys:
        spec = VK_MAP.get(k.lower())
        if spec:
            send_vk(spec[0], spec[1], False)
        else:
            print(f"  [WARN] Unknown key name: {k}")


def send_keys_up(keys: list[str]) -> None:
    for k in reversed(keys):
        spec = VK_MAP.get(k.lower())
        if spec:
            send_vk(spec[0], spec[1], True)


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


def adjust_master_volume(delta_percent: float) -> float | None:
    """Adjust Windows master volume by delta_percent (e.g. +1 or -1) via Core Audio.

    Returns the new volume percentage (0..100), or None if fallback VK key was used.
    """
    try:
        ole32 = ctypes.OleDLL("ole32")
        ole32.CoInitialize(None)
        clsid_enum = _make_guid("BCDE0395-E52F-467C-8E3D-C4579291692E")
        iid_enum = _make_guid("A95664D2-9614-4F35-A746-DE8DB63617E6")
        iid_vol = _make_guid("5CDF2C82-841E-4546-9722-0CF74078229A")

        enum_ptr = ctypes.c_void_p()
        dev_ptr = ctypes.c_void_p()
        vol_ptr = ctypes.c_void_p()
        try:
            ole32.CoCreateInstance(
                ctypes.byref(clsid_enum), None, 23, ctypes.byref(iid_enum), ctypes.byref(enum_ptr)
            )
            # IMMDeviceEnumerator::GetDefaultAudioEndpoint (eRender=0, eConsole=0)
            hr = _vcall(
                enum_ptr, 4, ctypes.c_long, wt.DWORD, wt.DWORD, ctypes.POINTER(ctypes.c_void_p)
            )(0, 0, ctypes.byref(dev_ptr))
            if hr != 0:
                raise OSError(f"GetDefaultAudioEndpoint failed: {hr:#x}")
            # IMMDevice::Activate
            hr = _vcall(
                dev_ptr,
                3,
                ctypes.c_long,
                ctypes.POINTER(GUID),
                wt.DWORD,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
            )(ctypes.byref(iid_vol), 23, None, ctypes.byref(vol_ptr))
            if hr != 0:
                raise OSError(f"IMMDevice::Activate failed: {hr:#x}")
            level = ctypes.c_float()
            # IAudioEndpointVolume::GetMasterVolumeLevelScalar (index 9)
            hr = _vcall(vol_ptr, 9, ctypes.c_long, ctypes.POINTER(ctypes.c_float))(
                ctypes.byref(level)
            )
            if hr != 0:
                raise OSError(f"GetMasterVolumeLevelScalar failed: {hr:#x}")
            new_scalar = max(0.0, min(1.0, level.value + (delta_percent / 100.0)))
            # IAudioEndpointVolume::SetMasterVolumeLevelScalar (index 7)
            hr = _vcall(vol_ptr, 7, ctypes.c_long, ctypes.c_float, ctypes.c_void_p)(
                ctypes.c_float(new_scalar), None
            )
            if hr != 0:
                raise OSError(f"SetMasterVolumeLevelScalar failed: {hr:#x}")
            return round(new_scalar * 100.0, 1)
        finally:
            if vol_ptr.value:
                _vcall(vol_ptr, 2, wt.ULONG)()
            if dev_ptr.value:
                _vcall(dev_ptr, 2, wt.ULONG)()
            if enum_ptr.value:
                _vcall(enum_ptr, 2, wt.ULONG)()
    except Exception:
        vk = VK_VOLUME_UP if delta_percent >= 0 else VK_VOLUME_DOWN
        send_vk(vk, True, False)
        send_vk(vk, True, True)
        return None


class NativeKeySuppressor:
    """Suppresses native Browser Home/Back or Volume keys briefly after RC HID events."""

    def __init__(
        self, suppress_home: bool, suppress_back: bool, suppress_volume: bool = False
    ) -> None:
        self.suppress_home = suppress_home
        self.suppress_back = suppress_back
        self.suppress_volume = suppress_volume
        self.home_until = 0.0
        self.back_until = 0.0
        self.volume_until = 0.0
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
        if not (self.suppress_home or self.suppress_back or self.suppress_volume):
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
    return f"0x{usage_page:04X}:0x{usage:04X}"


def execute_action(
    entry: dict,
    suppressor: NativeKeySuppressor,
    code: str,
    vol_cfg: dict | None = None,
) -> float | None:
    action = entry.get("action", "ignore").lower()
    if code == "0x000C:0x0223" and action not in ("passthrough", "ignore"):
        suppressor.mark_home()
    elif code == "0x000C:0x0224" and action not in ("passthrough", "ignore"):
        suppressor.mark_back()
    elif action in ("volume_up", "volume_down"):
        suppressor.mark_volume(0.6)

    if action == "key":
        key = entry.get("key", "")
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
        print(f"  [WARN] Unknown action '{action}' for {code}")
    return None


def release_action(entry: dict) -> None:
    if entry.get("action", "").lower() == "key":
        key = entry.get("key", "")
        spec = VK_MAP.get(key.lower())
        if spec:
            send_vk(spec[0], spec[1], True)


def load_config(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def run_session(path: str, args: argparse.Namespace) -> tuple[bool, int, int]:
    """Run one active HID session until disconnect or KeyboardInterrupt.

    Returns (interrupted_by_user, voice_packets, voice_bytes).
    """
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
        print(f"[DISCONNECTED] Failed to open Xiaomi RC HID handle (Win32 error {err}).")
        return False, 0, 0

    event = kernel32.CreateEventW(None, True, False, None)
    ppd = ctypes.c_void_p()
    voice_file = None
    voice_packets = 0
    voice_bytes = 0
    held_keys: dict[str, tuple[dict, float]] = {}  # code -> (entry, next_repeat_time)
    last_volume_ts: dict[str, float] = {}
    dual_states: dict[str, dict] = {}
    interrupted = False

    try:
        if args.voice_probe:
            out_path = Path(__file__).with_name("voice_capture.bin")
            voice_file = out_path.open("wb")
            print(f"[VOICE PROBE] Saving vendor HID packets (ReportID 6/7/8) to {out_path}")

        if not hid.HidD_GetPreparsedData(h, ctypes.byref(ppd)):
            raise OSError("HidD_GetPreparsedData failed")
        caps = HIDP_CAPS()
        if hid.HidP_GetCaps(ppd, ctypes.byref(caps)) != HIDP_STATUS_SUCCESS:
            raise OSError("HidP_GetCaps failed")

        max_usages = max(32, int(hid.HidP_MaxUsageListLength(HIDP_INPUT, 0, ppd)))
        report_len = caps.InputReportByteLength
        buf = (ctypes.c_ubyte * report_len)()
        ov = OVERLAPPED()
        ov.hEvent = event
        bytes_read = wt.DWORD()
        prev_usages: dict[int, set[tuple[int, int]]] = {}
        pending = False

        mode = "LEARN" if args.learn else ("VOICE PROBE" if args.voice_probe else "MAPPER")
        print(f"[CONNECTED] Xiaomi RC {mode} active (Ctrl+C to stop)")
        if mode == "MAPPER":
            print(f"  Config: {args.config} ({len(mappings)} mappings)")
            print(
                f"  Volume: +/-{vol_step:g}% step, {int(vol_cooldown * 1000)}ms cooldown, "
                f"{vol_repeat_delay:.2f}s hold delay"
            )
        print("-" * 72)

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
                        print(f"\n[DISCONNECTED] ReadFile stopped (Win32 error {err}).")
                        break
                    pending = True
                    got_report = False
            else:
                got_report = False

            if pending:
                wait_res = kernel32.WaitForSingleObject(event, 20)
                if wait_res == WAIT_OBJECT_0:
                    if not kernel32.GetOverlappedResult(
                        h, ctypes.byref(ov), ctypes.byref(bytes_read), False
                    ):
                        err2 = ctypes.get_last_error()
                        print(f"\n[DISCONNECTED] Remote lost (Win32 error {err2}).")
                        break
                    pending = False
                    got_report = True
                elif wait_res != WAIT_TIMEOUT:
                    print(f"\n[DISCONNECTED] WaitForSingleObject failed (res={wait_res}).")
                    break

            # Check hold_or_tap buttons (e.g. Assistant -> Wispr Flow push-to-talk).
            if dual_states and not args.learn and not args.voice_probe:
                now = time.monotonic()
                for code, st in dual_states.items():
                    if (
                        st["down_at"] is not None
                        and not st["holding"]
                        and not st["ignore_release"]
                        and (now - st["down_at"]) >= st["threshold"]
                    ):
                        st["holding"] = True
                        send_keys_down(st["hold_keys"])
                        ts_h = datetime.now().strftime("%H:%M:%S.%f")[:-3]
                        print(f"[{ts_h}] [HOLD START] {code} -> holding {'+'.join(st['hold_keys'])}")

            # Smooth key-repeat for held keys and volume buttons.
            if held_keys and not args.learn and not args.voice_probe:
                now = time.monotonic()
                for code, (entry, next_ts) in list(held_keys.items()):
                    action = entry.get("action", "").lower()
                    if action in ("volume_up", "volume_down"):
                        suppressor.mark_volume(0.6)
                        if now >= next_ts:
                            new_vol = execute_action(entry, suppressor, code, vol_cfg)
                            last_volume_ts[code] = now
                            held_keys[code] = (entry, now + vol_repeat_interval)
                            if new_vol is not None:
                                print(f"  [HOLD] {action} -> {new_vol:g}%")
                    elif entry.get("repeat", True) and now >= next_ts:
                        key_name = entry.get("key", "")
                        spec = VK_MAP.get(key_name.lower())
                        if spec:
                            send_vk(spec[0], spec[1], False)
                        held_keys[code] = (entry, now + repeat_interval)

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
                    print(
                        f"[{ts}] VOICE/VENDOR ReportID={report_id} packets={voice_packets} "
                        f"payload_bytes={voice_bytes} sample=[{raw[:12].hex(' ')}]"
                    )
                continue

            usage_list = (USAGE_AND_PAGE * max_usages)()
            usage_len = wt.ULONG(max_usages)
            status = hid.HidP_GetUsagesEx(
                HIDP_INPUT, 0, usage_list, ctypes.byref(usage_len), ppd, buf, n
            )
            if status != HIDP_STATUS_SUCCESS:
                trimmed = raw.rstrip(b"\x00").hex(" ")
                print(f"[{ts}] RAW ReportID={report_id} [{trimmed}]")
                continue

            active = {
                (usage_list[i].UsagePage, usage_list[i].Usage) for i in range(usage_len.value)
            }
            previous = prev_usages.get(report_id, set())
            pressed = sorted(active - previous)
            released = sorted(previous - active)
            prev_usages[report_id] = active

            for up, u in pressed:
                code = usage_key(up, u).upper()
                entry = mappings.get(code)
                if args.learn or args.voice_probe:
                    name = entry.get("name", "UNMAPPED") if entry else "UNMAPPED"
                    trimmed = raw.rstrip(b"\x00").hex(" ")
                    print(f"[{ts}] PRESS   {code}  ReportID={report_id}  ({name})  raw=[{trimmed}]")
                elif entry:
                    action = entry.get("action", "ignore").lower()
                    name = entry.get("name", code)
                    if action == "hold_or_tap":
                        st = dual_states.setdefault(
                            code,
                            {
                                "down_at": None,
                                "holding": False,
                                "toggle_active": False,
                                "ignore_release": False,
                                "threshold": float(entry.get("hold_threshold_sec", 0.30)),
                                "hold_keys": list(entry.get("hold_keys", ["ctrl", "win"])),
                                "tap_keys": list(entry.get("tap_keys", ["ctrl", "win", "space"])),
                            },
                        )
                        if st["toggle_active"]:
                            send_hotkey(st["tap_keys"])
                            st["toggle_active"] = False
                            st["ignore_release"] = True
                            st["down_at"] = None
                            print(
                                f"[{ts}] [TOGGLE STOP] {code} -> {'+'.join(st['tap_keys'])}"
                            )
                        else:
                            st["down_at"] = time.monotonic()
                            st["holding"] = False
                            st["ignore_release"] = False
                    elif action in ("volume_up", "volume_down"):
                        suppressor.mark_volume(0.6)
                        now = time.monotonic()
                        if now - last_volume_ts.get(code, 0.0) < vol_cooldown:
                            continue
                        new_vol = execute_action(entry, suppressor, code, vol_cfg)
                        last_volume_ts[code] = now
                        held_keys[code] = (entry, now + vol_repeat_delay)
                        vol_text = f" ({new_vol:g}%)" if new_vol is not None else ""
                        print(f"[{ts}] {code}  {name} -> {action}{vol_text}")
                    else:
                        print(f"[{ts}] {code}  {name} -> {action}")
                        execute_action(entry, suppressor, code, vol_cfg)
                        if action == "key":
                            held_keys[code] = (entry, time.monotonic() + repeat_delay)
                else:
                    print(f"[{ts}] UNMAPPED {code}  ReportID={report_id}  (add to config JSON)")

            for up, u in released:
                code = usage_key(up, u).upper()
                if not args.learn and not args.voice_probe and code in dual_states:
                    st = dual_states[code]
                    if st["ignore_release"]:
                        st["ignore_release"] = False
                        st["down_at"] = None
                    elif st["holding"]:
                        send_keys_up(st["hold_keys"])
                        st["holding"] = False
                        st["down_at"] = None
                        print(f"[{ts}] [HOLD END] {code} -> released {'+'.join(st['hold_keys'])}")
                    elif st["down_at"] is not None:
                        send_hotkey(st["tap_keys"])
                        st["toggle_active"] = True
                        st["down_at"] = None
                        print(
                            f"[{ts}] [TOGGLE START] {code} -> {'+'.join(st['tap_keys'])}"
                        )
                    continue
                entry = held_keys.pop(code, (mappings.get(code), 0.0))[0]
                if not args.learn and not args.voice_probe and entry:
                    if entry.get("action", "").lower() in ("volume_up", "volume_down"):
                        suppressor.mark_volume(0.45)
                    release_action(entry)

    except KeyboardInterrupt:
        interrupted = True
        print("\nStopping mapper...")
    except OSError as exc:
        print(f"\n[DISCONNECTED] {exc}")
    finally:
        # Release any keys that were held when stopping or disconnecting.
        for st in dual_states.values():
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
    args = parser.parse_args()

    if args.status:
        path = find_xiaomi_rc_path()
        if path:
            print(f"CONNECTED: {path}")
            return 0
        print("DISCONNECTED: Xiaomi RC not detected.")
        return 1

    waiting_printed = False
    try:
        while True:
            path = find_xiaomi_rc_path()
            if not path:
                if args.once:
                    print(f"Xiaomi RC not found (VID=0x{VENDOR_ID:04X} PID=0x{PRODUCT_ID:04X}).")
                    print("Ensure Bluetooth is connected and wake the remote by pressing OK or Back.")
                    return 1
                if not waiting_printed:
                    print("[WAITING] Xiaomi RC not connected via Bluetooth. Checking automatically...")
                    waiting_printed = True
                time.sleep(max(0.5, args.poll_sec))
                continue

            waiting_printed = False
            interrupted, voice_packets, voice_bytes = run_session(path, args)
            if args.voice_probe:
                print(
                    f"Voice probe finished: {voice_packets} vendor packets, "
                    f"{voice_bytes} payload bytes."
                )
            if interrupted or args.once or args.voice_probe:
                return 0
            print("[WAITING] Remote disconnected. Will reactivate automatically when reconnected...")
            waiting_printed = True
            time.sleep(max(0.5, args.poll_sec))
    except KeyboardInterrupt:
        print("\nStopped.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
