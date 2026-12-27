"""Local Zero-AI Tier 1 Voice Command Engine for Xiaomi RC on Windows.

- Detects whether keyboard focus is currently inside an editable text box via
  Windows UI Automation (+ Win32 class/terminal fallback).
- Pre-opens a 16 kHz mono mic stream with a tiny pre-roll buffer so the first
  syllable is never clipped and mic open delay is 0 ms.
- Transcribes locally on CPU with sherpa-onnx (Moonshine Tiny INT8 or Parakeet TDT).
- Routes commands with exact + regex + rapidfuzz matching (<5 ms, 0 AI quota).
- Shows an optional non-activating Win32 pill toast (never steals focus).
"""

from __future__ import annotations

import collections
import ctypes
import ctypes.wintypes as wt
import gc
import json
import math
import os
import re
import subprocess
import threading
import time
import webbrowser
import winsound
from pathlib import Path
from typing import Callable

# Keep OpenBLAS/OMP single-threaded before numpy is imported (~355 MB commit RAM saved;
# ONNX Runtime manages its own num_threads pool for sherpa-onnx).
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")
os.environ.setdefault("NUMEXPR_NUM_THREADS", "1")

import numpy as np
import sounddevice as sd
from rapidfuzz import fuzz, process

_NON_ALNUM_RE = re.compile(r"[^a-z0-9\s']")
_MULTI_SPACE_RE = re.compile(r"\s+")
_VOL_CMD_RE = re.compile(r"volume (up|down)(?: by)? (\d+)(?: percent)?$")
_UIA_MOD = None
_UIA_FAILED = False
_PROC_CACHE: dict[int, str] = {}
_PROC_CACHE_MAX = 256


def _get_uia():
    global _UIA_MOD, _UIA_FAILED
    if _UIA_MOD is not None:
        return _UIA_MOD
    if _UIA_FAILED:
        return None
    try:
        import uiautomation as uia

        _UIA_MOD = uia
        return uia
    except Exception:
        _UIA_FAILED = True
        return None

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

BROWSER_PROCS = {
    "brave.exe",
    "chrome.exe",
    "msedge.exe",
    "firefox.exe",
    "opera.exe",
    "arc.exe",
    "zen.exe",
}
T3_PROCS = {"t3 code (beta).exe", "t3 code.exe"}
TERMINAL_PROCS = {
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "windowsterminal.exe",
    "mintty.exe",
}
TERMINAL_CLASSES = {
    "ConsoleWindowClass",
    "CASCADIA_HOSTING_WINDOW_CLASS",
    "VirtualConsoleClass",
}
IGNORED_APP_PROCS = {
    "textinputhost.exe",
    "wispr flow.exe",
    "applicationframehost.exe",
    "shellexperiencehost.exe",
    "searchhost.exe",
    "startmenuexperiencehost.exe",
    "systemsettings.exe",
    "nvidia overlay.exe",
    "lockapp.exe",
    "explorer.exe",
    "dwm.exe",
    "pythonw.exe",
    "python.exe",
    "autohotkey64.exe",
    "hotcorners.exe",
}
DWMWA_CLOAKED = 14


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wt.DWORD),
        ("dwMemoryLoad", wt.DWORD),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
dwmapi.DwmGetWindowAttribute.argtypes = [
    wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD
]
dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

FILLER_PREFIXES = (
    "hey ",
    "ok ",
    "okay ",
    "please ",
    "can you ",
    "could you ",
    "would you ",
    "just ",
    "now ",
    "make the video ",
    "make video ",
    "make it ",
    "go ahead and ",
    "turn on ",
)

SW_RESTORE = 9
HWND_TOPMOST = -1
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_NOACTIVATE = 0x08000000
LWA_ALPHA = 0x02
DT_LEFT = 0x00000000
DT_CENTER = 0x00000001
DT_VCENTER = 0x00000004
DT_SINGLELINE = 0x00000020
TRANSPARENT_BK = 1
SRCCOPY = 0x00CC0020
NULL_PEN = 8
WM_USER = 0x0400
WM_TOAST_SHOW = WM_USER + 77
WM_TOAST_HIDE = WM_USER + 78
WM_TOAST_WAVE = WM_USER + 79
WM_TIMER = 0x0113
TIMER_ID_HIDE = 1
WM_DESTROY = 0x0002
WM_PAINT = 0x000F
WM_QUIT = 0x0012
WM_ERASEBKGND = 0x0014
COLOR_WINDOW = 5
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

GOOGLE_APP_WINDOW_CLASS = "WGAWebviewWindowClass_Main"
GOOGLE_APP_PROCS = {"google.exe"}

QUESTION_STARTERS = frozenset({
    "who", "whos", "who's",
    "what", "whats", "what's",
    "when", "whens", "when's",
    "where", "wheres", "where's",
    "why", "whys", "why's",
    "how", "hows", "how's",
    "which", "whose", "whom",
    "is", "are", "was", "were",
    "do", "does", "did",
    "can", "could", "would", "should", "will", "shall",
    "have", "has", "may", "might",
    "explain", "define", "compare", "calculate", "convert", "translate",
    "weather", "temperature", "meaning", "difference",
})

QUERY_STRIP_PREFIXES = (
    "hey ",
    "ok ",
    "okay ",
    "please ",
    "tell me ",
)

WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wt.LONG),
        ("top", wt.LONG),
        ("right", wt.LONG),
        ("bottom", wt.LONG),
    ]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [
        ("hdc", wt.HDC),
        ("fErase", wt.BOOL),
        ("rcPaint", RECT),
        ("fRestore", wt.BOOL),
        ("fIncUpdate", wt.BOOL),
        ("rgbReserved", ctypes.c_ubyte * 32),
    ]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wt.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
    ]


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD),
        ("flags", wt.DWORD),
        ("hwndActive", wt.HWND),
        ("hwndFocus", wt.HWND),
        ("hwndCapture", wt.HWND),
        ("hwndMenuOwner", wt.HWND),
        ("hwndMoveSize", wt.HWND),
        ("hwndCaret", wt.HWND),
        ("rcCaret", RECT),
    ]


user32.EnumWindows.argtypes = [WNDENUMPROC, wt.LPARAM]
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.IsIconic.argtypes = [wt.HWND]
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetGUIThreadInfo.argtypes = [wt.DWORD, ctypes.POINTER(GUITHREADINFO)]
user32.GetSystemMetrics.argtypes = [ctypes.c_int]
user32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.CreateWindowExW.argtypes = [
    wt.DWORD,
    wt.LPCWSTR,
    wt.LPCWSTR,
    wt.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wt.HWND,
    wt.HMENU,
    wt.HINSTANCE,
    ctypes.c_void_p,
]
user32.CreateWindowExW.restype = wt.HWND
user32.SetLayeredWindowAttributes.argtypes = [wt.HWND, wt.COLORREF, ctypes.c_ubyte, wt.DWORD]
user32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT]
user32.InvalidateRect.argtypes = [wt.HWND, ctypes.c_void_p, wt.BOOL]
user32.GetClientRect.argtypes = [wt.HWND, ctypes.POINTER(RECT)]
user32.BeginPaint.argtypes = [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.BeginPaint.restype = wt.HDC
user32.EndPaint.argtypes = [wt.HWND, ctypes.POINTER(PAINTSTRUCT)]
user32.DrawTextW.argtypes = [wt.HDC, wt.LPCWSTR, ctypes.c_int, ctypes.POINTER(RECT), wt.UINT]
user32.FillRect.argtypes = [wt.HDC, ctypes.POINTER(RECT), wt.HBRUSH]
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.SetTimer.argtypes = [wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p]
user32.SetTimer.restype = ctypes.c_size_t
user32.KillTimer.argtypes = [wt.HWND, ctypes.c_size_t]
user32.KillTimer.restype = wt.BOOL
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.GetCursorPos.argtypes = [ctypes.POINTER(wt.POINT)]
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.mouse_event.argtypes = [wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, ctypes.c_size_t]
user32.GetForegroundWindow.restype = wt.HWND
user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
user32.FindWindowW.restype = wt.HWND
user32.OpenClipboard.argtypes = [wt.HWND]
user32.OpenClipboard.restype = wt.BOOL
user32.CloseClipboard.restype = wt.BOOL
user32.EmptyClipboard.restype = wt.BOOL
user32.GetClipboardData.argtypes = [wt.UINT]
user32.GetClipboardData.restype = wt.HANDLE
user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
user32.SetClipboardData.restype = wt.HANDLE
user32.IsClipboardFormatAvailable.argtypes = [wt.UINT]
user32.IsClipboardFormatAvailable.restype = wt.BOOL
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
kernel32.QueryFullProcessImageNameW.restype = wt.BOOL
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.GetModuleHandleW.restype = wt.HMODULE
kernel32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wt.HGLOBAL
kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
kernel32.GlobalUnlock.restype = wt.BOOL
kernel32.GlobalFree.argtypes = [wt.HGLOBAL]
kernel32.GlobalFree.restype = wt.HGLOBAL
kernel32.GlobalMemoryStatusEx.argtypes = [ctypes.POINTER(MEMORYSTATUSEX)]
kernel32.GlobalMemoryStatusEx.restype = wt.BOOL
kernel32.GetCurrentProcess.restype = wt.HANDLE
kernel32.SetProcessWorkingSetSize.argtypes = [wt.HANDLE, ctypes.c_size_t, ctypes.c_size_t]
kernel32.SetProcessWorkingSetSize.restype = wt.BOOL
gdi32.CreateSolidBrush.argtypes = [wt.COLORREF]
gdi32.CreateSolidBrush.restype = wt.HBRUSH
gdi32.CreateRoundRectRgn.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
gdi32.CreateRoundRectRgn.restype = wt.HRGN
user32.SetWindowRgn.argtypes = [wt.HWND, wt.HRGN, wt.BOOL]
gdi32.CreateFontW.argtypes = [
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.DWORD, wt.LPCWSTR,
]
gdi32.CreateFontW.restype = wt.HFONT
gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
gdi32.CreateCompatibleDC.restype = wt.HDC
gdi32.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = wt.HBITMAP
gdi32.BitBlt.argtypes = [
    wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wt.HDC, ctypes.c_int, ctypes.c_int, wt.DWORD,
]
gdi32.BitBlt.restype = wt.BOOL
gdi32.DeleteDC.argtypes = [wt.HDC]
gdi32.GetStockObject.argtypes = [ctypes.c_int]
gdi32.GetStockObject.restype = wt.HGDIOBJ
gdi32.RoundRect.argtypes = [
    wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
]
gdi32.RoundRect.restype = wt.BOOL
gdi32.Ellipse.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int]
gdi32.Ellipse.restype = wt.BOOL
gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
gdi32.SelectObject.restype = wt.HGDIOBJ
gdi32.SetBkMode.argtypes = [wt.HDC, ctypes.c_int]
gdi32.SetTextColor.argtypes = [wt.HDC, wt.COLORREF]
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]


class PillToast:
    """Tiny non-activating Win32 topmost pill overlay with live sound-wave meter.

    Never steals keyboard focus. Double-buffered GDI with cached fonts/brushes/backbuffer
    and native Win32 SetTimer auto-hide (zero threads spawned per toast).
    """

    NUM_BARS = 9

    def __init__(self) -> None:
        self._mode = "hidden"  # "hidden" | "text" | "listening"
        self._text = ""
        self._is_ready = False
        self._wave_active = False
        self._wave_levels: list[float] = [0.0] * self.NUM_BARS
        self._last_wave_post = 0.0
        self._hwnd: wt.HWND | None = None
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._wndproc = WNDPROC(self._proc)
        # Cached GDI objects (created/destroyed strictly on UI thread).
        self._font_listen = None
        self._font_text = None
        self._br_bg = None
        self._br_dot_ready = None
        self._br_dot_wait = None
        self._br_bar_wait = None
        self._br_bar_idle = None
        self._br_bar_active = None
        self._null_pen = None
        self._mem_dc = None
        self._mem_bmp = None
        self._mem_old_bmp = None
        self._mem_size = (0, 0)
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=1.5)

    def _init_gdi_cache(self) -> None:
        self._br_bg = gdi32.CreateSolidBrush(0x0024201C)
        self._br_dot_ready = gdi32.CreateSolidBrush(0x0099D334)
        self._br_dot_wait = gdi32.CreateSolidBrush(0x006BA8D9)
        self._br_bar_wait = gdi32.CreateSolidBrush(0x0050463F)
        self._br_bar_idle = gdi32.CreateSolidBrush(0x008B7464)
        self._br_bar_active = gdi32.CreateSolidBrush(0x0099D334)
        self._null_pen = gdi32.GetStockObject(NULL_PEN)
        self._font_listen = gdi32.CreateFontW(
            -17, 0, 0, 0, 600, 0, 0, 0, 0, 0, 0, 5, 0, "Segoe UI"
        )
        self._font_text = gdi32.CreateFontW(
            -18, 0, 0, 0, 600, 0, 0, 0, 0, 0, 0, 5, 0, "Segoe UI"
        )

    def _destroy_gdi_cache(self) -> None:
        if self._mem_dc and self._mem_old_bmp:
            gdi32.SelectObject(self._mem_dc, self._mem_old_bmp)
        if self._mem_bmp:
            gdi32.DeleteObject(self._mem_bmp)
        if self._mem_dc:
            gdi32.DeleteDC(self._mem_dc)
        self._mem_dc = None
        self._mem_bmp = None
        self._mem_old_bmp = None
        self._mem_size = (0, 0)
        for obj in (
            self._br_bg, self._br_dot_ready, self._br_dot_wait,
            self._br_bar_wait, self._br_bar_idle, self._br_bar_active,
            self._font_listen, self._font_text,
        ):
            if obj:
                gdi32.DeleteObject(obj)
        self._br_bg = self._br_dot_ready = self._br_dot_wait = None
        self._br_bar_wait = self._br_bar_idle = self._br_bar_active = None
        self._font_listen = self._font_text = None

    def _ensure_backbuffer(self, hdc, w: int, h: int):
        if self._mem_dc is None:
            self._mem_dc = gdi32.CreateCompatibleDC(hdc)
        if self._mem_size != (w, h):
            if self._mem_old_bmp:
                gdi32.SelectObject(self._mem_dc, self._mem_old_bmp)
            if self._mem_bmp:
                gdi32.DeleteObject(self._mem_bmp)
            self._mem_bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
            self._mem_old_bmp = gdi32.SelectObject(self._mem_dc, self._mem_bmp)
            self._mem_size = (w, h)
        return self._mem_dc

    def _paint_pill(self, hdc, w: int, h: int) -> None:
        with self._lock:
            mode = self._mode
            txt = self._text
            is_ready = self._is_ready
            wave_active = self._wave_active
            levels = self._wave_levels

        rc = RECT(0, 0, w, h)
        user32.FillRect(hdc, ctypes.byref(rc), self._br_bg)

        if mode == "listening":
            old_pen = gdi32.SelectObject(hdc, self._null_pen)
            dot_brush = self._br_dot_ready if is_ready else self._br_dot_wait
            old_brush = gdi32.SelectObject(hdc, dot_brush)
            cy = h // 2
            gdi32.Ellipse(hdc, 18, cy - 5, 29, cy + 6)

            old_font = gdi32.SelectObject(hdc, self._font_listen)
            gdi32.SetBkMode(hdc, TRANSPARENT_BK)
            gdi32.SetTextColor(hdc, 0x00F5F5F5 if is_ready else 0x00C8C8C8)
            trc = RECT(38, 0, 138, h)
            user32.DrawTextW(hdc, txt, -1, ctypes.byref(trc), DT_LEFT | DT_VCENTER | DT_SINGLELINE)
            gdi32.SelectObject(hdc, old_font)

            if not is_ready:
                bar_brush = self._br_bar_wait
            elif wave_active:
                bar_brush = self._br_bar_active
            else:
                bar_brush = self._br_bar_idle
            gdi32.SelectObject(hdc, bar_brush)
            bar_w = 5
            gap = 5
            x0 = 148
            max_bh = 28
            for i, lvl in enumerate(levels):
                bh = max(4, min(max_bh, int(round(lvl * max_bh))))
                x = x0 + i * (bar_w + gap)
                y1 = cy - (bh // 2)
                gdi32.RoundRect(hdc, x, y1, x + bar_w + 1, y1 + bh + 1, 4, 4)
            gdi32.SelectObject(hdc, old_brush)
            gdi32.SelectObject(hdc, old_pen)
        else:
            old_font = gdi32.SelectObject(hdc, self._font_text)
            gdi32.SetBkMode(hdc, TRANSPARENT_BK)
            gdi32.SetTextColor(hdc, 0x00F5F5F5)
            user32.DrawTextW(hdc, txt, -1, ctypes.byref(rc), DT_CENTER | DT_VCENTER | DT_SINGLELINE)
            gdi32.SelectObject(hdc, old_font)

    def _proc(self, hwnd, msg, wparam, lparam):
        if msg == WM_ERASEBKGND:
            return 1
        if msg == WM_PAINT:
            ps = PAINTSTRUCT()
            hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
            rc = RECT()
            user32.GetClientRect(hwnd, ctypes.byref(rc))
            w = max(1, rc.right - rc.left)
            h = max(1, rc.bottom - rc.top)
            mem_dc = self._ensure_backbuffer(hdc, w, h)
            self._paint_pill(mem_dc, w, h)
            gdi32.BitBlt(hdc, 0, 0, w, h, mem_dc, 0, 0, SRCCOPY)
            user32.EndPaint(hwnd, ctypes.byref(ps))
            return 0
        if msg == WM_TOAST_SHOW:
            duration_ms = int(lparam)
            user32.KillTimer(hwnd, TIMER_ID_HIDE)
            with self._lock:
                mode = self._mode
                txt = self._text
            sw = user32.GetSystemMetrics(0)
            sh = user32.GetSystemMetrics(1)
            if mode == "listening":
                w, h, rad = 252, 46, 23
            else:
                w = max(180, min(680, len(txt) * 10 + 56))
                h, rad = 42, 20
            x = (sw - w) // 2
            y = sh - 122
            rgn = gdi32.CreateRoundRectRgn(0, 0, w, h, rad, rad)
            user32.SetWindowRgn(hwnd, rgn, True)
            user32.SetWindowPos(
                hwnd,
                wt.HWND(HWND_TOPMOST),
                x,
                y,
                w,
                h,
                SWP_NOACTIVATE | SWP_SHOWWINDOW,
            )
            user32.InvalidateRect(hwnd, None, False)
            if duration_ms > 0:
                user32.SetTimer(hwnd, TIMER_ID_HIDE, duration_ms, None)
            return 0
        if msg == WM_TOAST_WAVE:
            with self._lock:
                active = self._mode == "listening"
            if active:
                user32.InvalidateRect(hwnd, None, False)
            return 0
        if msg == WM_TIMER and wparam == TIMER_ID_HIDE:
            user32.KillTimer(hwnd, TIMER_ID_HIDE)
            with self._lock:
                if self._mode == "listening":
                    return 0
                self._mode = "hidden"
            user32.ShowWindow(hwnd, 0)
            return 0
        if msg == WM_TOAST_HIDE:
            user32.KillTimer(hwnd, TIMER_ID_HIDE)
            user32.ShowWindow(hwnd, 0)
            return 0
        if msg == WM_DESTROY:
            user32.KillTimer(hwnd, TIMER_ID_HIDE)
            self._destroy_gdi_cache()
            user32.PostMessageW(hwnd, WM_QUIT, 0, 0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _run(self) -> None:
        hinst = kernel32.GetModuleHandleW(None)
        cls_name = f"XiaomiRCToast_{os.getpid()}"
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._wndproc
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        user32.RegisterClassW(ctypes.byref(wc))
        ex = WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE
        hwnd = user32.CreateWindowExW(
            ex, cls_name, "", WS_POPUP, 0, 0, 252, 46, None, None, hinst, None
        )
        self._init_gdi_cache()
        self._hwnd = hwnd
        if hwnd:
            user32.SetLayeredWindowAttributes(hwnd, 0, 230, LWA_ALPHA)
        self._ready.set()
        msg = wt.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def show_listening(self, label: str = "Ready", ready: bool = True) -> None:
        if not self._hwnd:
            return
        with self._lock:
            changed_mode = self._mode != "listening"
            self._mode = "listening"
            self._text = label
            self._is_ready = ready
            if not ready:
                self._wave_active = False
                self._wave_levels = [0.08] * self.NUM_BARS
        user32.PostMessageW(self._hwnd, WM_TOAST_SHOW if changed_mode else WM_TOAST_WAVE, 0, 0)

    def update_wave(self, levels: list[float], active: bool, ready_label: str = "Ready") -> None:
        if not self._hwnd:
            return
        with self._lock:
            if self._mode != "listening":
                return
            self._is_ready = True
            self._text = ready_label
            self._wave_active = active
            self._wave_levels = levels[-self.NUM_BARS :]
        user32.PostMessageW(self._hwnd, WM_TOAST_WAVE, 0, 0)

    def show(self, text: str, duration_ms: int = 1100) -> None:
        if not self._hwnd:
            return
        with self._lock:
            self._mode = "text"
            self._text = text
            self._is_ready = False
            self._wave_active = False
        user32.PostMessageW(self._hwnd, WM_TOAST_SHOW, 0, max(0, int(duration_ms)))

    def hide(self) -> None:
        if not self._hwnd:
            return
        with self._lock:
            self._mode = "hidden"
            self._is_ready = False
            self._wave_active = False
            self._wave_levels = [0.0] * self.NUM_BARS
        user32.PostMessageW(self._hwnd, WM_TOAST_HIDE, 0, 0)


def _beep_async(freq: int, dur_ms: int) -> None:
    threading.Thread(target=lambda: _safe_beep(freq, dur_ms), daemon=True).start()


def _safe_beep(freq: int, dur_ms: int) -> None:
    try:
        winsound.Beep(freq, dur_ms)
    except RuntimeError:
        pass


def _get_proc_name_cached(hwnd: int) -> str:
    bufs = getattr(_BUF_TLS, "proc", None)
    if bufs is None:
        pbuf = ctypes.create_unicode_buffer(512)
        pid = wt.DWORD(0)
        sz = wt.DWORD(512)
        bufs = (pbuf, pid, sz)
        _BUF_TLS.proc = bufs
    else:
        pbuf, pid, sz = bufs
    pid.value = 0
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    p = pid.value
    if not p:
        return ""
    cached = _PROC_CACHE.get(p)
    if cached is not None:
        return cached
    proc = ""
    hp = kernel32.OpenProcess(0x1000, False, p)
    if hp:
        try:
            sz.value = 512
            if kernel32.QueryFullProcessImageNameW(hp, 0, pbuf, ctypes.byref(sz)):
                proc = os.path.basename(pbuf.value).lower()
        finally:
            kernel32.CloseHandle(hp)
    if proc:
        if len(_PROC_CACHE) >= _PROC_CACHE_MAX:
            _PROC_CACHE.clear()
        _PROC_CACHE[p] = proc
    return proc


def get_system_load(heavy_processes: set[str] | None = None) -> tuple[int, int, str]:
    """Return (ram_percent, visible_user_app_count, matched_heavy_proc)."""
    ms = MEMORYSTATUSEX()
    ms.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    ram_pct = int(ms.dwMemoryLoad) if kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)) else 0

    apps: set[str] = set()
    heavy_hit = ""
    heavy_set = heavy_processes or set()
    cloaked = wt.DWORD(0)
    cloaked_size = ctypes.sizeof(cloaked)

    def _cb(hwnd, _lp):
        nonlocal heavy_hit
        if not user32.IsWindowVisible(hwnd):
            return True
        if user32.GetWindowTextLengthW(hwnd) == 0:
            return True
        cloaked.value = 0
        if (
            dwmapi.DwmGetWindowAttribute(
                hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), cloaked_size
            )
            == 0
            and cloaked.value == 1  # DWM_CLOAKED_APP only; keep apps open on other virtual desktops (2)
        ):
            return True
        proc = _get_proc_name_cached(hwnd)
        if not proc:
            return True
        if heavy_set and proc in heavy_set:
            heavy_hit = proc
        if proc not in IGNORED_APP_PROCS:
            apps.add(proc)
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return ram_pct, len(apps), heavy_hit


def trim_process_working_set() -> None:
    """Hint Windows to reclaim released model pages immediately."""
    try:
        gc.collect()
        size_t_max = ctypes.c_size_t(-1)
        kernel32.SetProcessWorkingSetSize(kernel32.GetCurrentProcess(), size_t_max, size_t_max)
    except Exception:
        pass


_BUF_TLS = threading.local()


def get_hwnd_process_and_title(hwnd: int) -> tuple[str, str]:
    if not hwnd:
        return "", ""
    tbuf = getattr(_BUF_TLS, "tbuf", None)
    if tbuf is None:
        tbuf = ctypes.create_unicode_buffer(512)
        _BUF_TLS.tbuf = tbuf
    if user32.GetWindowTextLengthW(hwnd) > 0:
        user32.GetWindowTextW(hwnd, tbuf, 512)
        title = tbuf.value.strip()
    else:
        title = ""
    return _get_proc_name_cached(hwnd), title


def get_foreground_info() -> tuple[int, str, str]:
    hwnd = int(user32.GetForegroundWindow() or 0)
    proc, title = get_hwnd_process_and_title(hwnd)
    return hwnd, proc, title


def bring_hwnd_to_front(hwnd: int) -> bool:
    if not hwnd:
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    fg = user32.GetForegroundWindow()
    if fg == hwnd:
        return True
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    tgt_tid = user32.GetWindowThreadProcessId(hwnd, None)
    cur_tid = kernel32.GetCurrentThreadId()
    attached_fg = False
    attached_tgt = False
    try:
        if fg_tid and fg_tid != cur_tid:
            attached_fg = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        if tgt_tid and tgt_tid != cur_tid:
            attached_tgt = bool(user32.AttachThreadInput(cur_tid, tgt_tid, True))
        return bool(user32.SetForegroundWindow(hwnd))
    finally:
        if attached_fg:
            user32.AttachThreadInput(cur_tid, fg_tid, False)
        if attached_tgt:
            user32.AttachThreadInput(cur_tid, tgt_tid, False)


def find_window(
    process_names: set[str] | None = None,
    title_keywords: list[str] | None = None,
) -> int:
    hits: list[int] = []
    kws = [k.lower() for k in (title_keywords or [])]

    def _cb(hwnd, _lp):
        if not user32.IsWindowVisible(hwnd):
            return True
        if user32.GetWindowTextLengthW(hwnd) == 0:
            return True
        proc = _get_proc_name_cached(hwnd)
        if process_names and proc not in process_names:
            return True
        if kws:
            tbuf = getattr(_BUF_TLS, "tbuf", None)
            if tbuf is None:
                tbuf = ctypes.create_unicode_buffer(512)
                _BUF_TLS.tbuf = tbuf
            user32.GetWindowTextW(hwnd, tbuf, 512)
            title_l = tbuf.value.strip().lower()
            if not any(kw in title_l for kw in kws):
                return True
        hits.append(int(hwnd))
        return False

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return hits[0] if hits else 0


def _click_rect_center(rect, restore_cursor: bool = True) -> None:
    cx = int((rect.left + rect.right) / 2)
    cy = int((rect.top + rect.bottom) / 2)
    old = wt.POINT()
    if restore_cursor:
        user32.GetCursorPos(ctypes.byref(old))
    user32.SetCursorPos(cx, cy)
    time.sleep(0.015)
    user32.mouse_event(0x0002, 0, 0, 0, 0)  # LEFTDOWN
    user32.mouse_event(0x0004, 0, 0, 0, 0)  # LEFTUP
    if restore_cursor:
        time.sleep(0.015)
        user32.SetCursorPos(old.x, old.y)


def is_in_text_box() -> tuple[bool, str]:
    """Return (is_editable, reason) for the currently focused Windows UI element."""
    hwnd, proc, _title = get_foreground_info()
    if not hwnd:
        return False, "no_fg"

    if proc in TERMINAL_PROCS:
        return True, f"terminal:{proc}"

    # Fast Win32 GUIThreadInfo check (class names & active caret).
    tid = user32.GetWindowThreadProcessId(hwnd, None)
    if tid:
        gti = GUITHREADINFO()
        gti.cbSize = ctypes.sizeof(GUITHREADINFO)
        if user32.GetGUIThreadInfo(tid, ctypes.byref(gti)):
            cls_buf = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, cls_buf, 128)
            if cls_buf.value in TERMINAL_CLASSES:
                return True, f"win32_term:{cls_buf.value}"
            focus_hwnd = gti.hwndFocus or hwnd
            fcls = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(focus_hwnd, fcls, 128)
            fcls_l = fcls.value.lower()
            if fcls_l in ("edit", "richedit", "richedit20w", "richedit50w", "scintilla"):
                return True, f"win32_edit:{fcls.value}"

    # Windows UI Automation check (handles T3 Code TipTap, Brave omnibox, web inputs).
    uia = _get_uia()
    if uia is None:
        return False, "uia_unavailable"
    try:
        with uia.UIAutomationInitializerInThread():
            el = uia.GetFocusedControl()
            if not el:
                return False, "uia_none"
            ctype = el.ControlTypeName
            if ctype == "EditControl":
                try:
                    vp = el.GetValuePattern()
                    if vp and vp.IsReadOnly:
                        return False, "uia_edit_readonly"
                except Exception:
                    pass
                return True, f"uia_edit:{el.ClassName[:24]}"
            if ctype == "ComboBoxControl":
                try:
                    vp = el.GetValuePattern()
                    if vp and not vp.IsReadOnly:
                        return True, "uia_combobox_editable"
                except Exception:
                    pass
            if ctype == "DocumentControl":
                if el.AutomationId == "RootWebArea":
                    return False, "uia_root_web"
                try:
                    vp = el.GetValuePattern()
                    if vp and not vp.IsReadOnly:
                        return True, "uia_doc_editable"
                except Exception:
                    pass
            return False, f"uia_other:{ctype}:{el.ClassName[:24]}"
    except Exception as exc:
        return False, f"uia_err:{type(exc).__name__}"


def focus_text_box_action(
    send_hotkey_fn: Callable[[list[str]], None],
    send_key_tap_fn: Callable[[str], None],
    search_only: bool = False,
) -> str:
    """Focus the relevant text/search box for the active window."""
    hwnd, proc, title = get_foreground_info()
    title_l = title.lower()

    if proc in BROWSER_PROCS:
        if "youtube" in title_l:
            send_key_tap_fn("/")
            return "YouTube search (/)"
        if "whatsapp" in title_l:
            if search_only:
                send_hotkey_fn(["ctrl", "alt", "/"])
                return "WhatsApp search"
            res = _find_and_focus_uia_edit(
                hwnd,
                label="WhatsApp message box",
                name_keywords=("type a message", "message", "write a message"),
                exclude_name_keywords=("address", "search bar", "search or start"),
            )
            if res:
                return res
            send_hotkey_fn(["ctrl", "alt", "/"])
            return "WhatsApp search fallback"
        if search_only:
            send_hotkey_fn(["ctrl", "l"])
            return "Browser address bar"
        res = _find_and_focus_uia_edit(
            hwnd,
            label="Browser text box",
            name_keywords=("message", "type", "prompt", "comment", "reply", "chat"),
            exclude_name_keywords=("address and search bar",),
            prefer_bottom=True,
        )
        if res:
            return res
        send_hotkey_fn(["ctrl", "l"])
        return "Address bar (Ctrl+L)"

    if proc in T3_PROCS:
        res = _find_and_focus_uia_edit(
            hwnd,
            label="T3 agent text box",
            class_keywords=("composer-tiptap", "prosemirror", "tiptap"),
            name_keywords=("message ",),
            prefer_bottom=True,
        )
        return res or "T3 text box not found"

    res = _find_and_focus_uia_edit(hwnd, label="Text box", prefer_bottom=True)
    return res or "No text box found"


def _find_uia_edit_raw(
    hwnd: int,
    class_keywords: tuple[str, ...] = (),
    name_keywords: tuple[str, ...] = (),
    exclude_name_keywords: tuple[str, ...] = (),
    prefer_bottom: bool = False,
):
    """Find best editable EditControl via native UIA TreeScope_Descendants (no depth cap)."""
    import uiautomation as uia

    client = uia.uiautomation._AutomationClient.instance().IUIAutomation
    root = client.ElementFromHandle(hwnd)
    if not root:
        return None
    cond = client.CreatePropertyCondition(
        uia.PropertyId.ControlTypeProperty, uia.ControlType.EditControl
    )
    arr = root.FindAll(4, cond)  # TreeScope_Descendants = 4
    if not arr or arr.Length == 0:
        return None

    candidates = []
    for i in range(arr.Length):
        raw_el = arr.GetElement(i)
        if not raw_el:
            continue
        ctrl = uia.Control.CreateControlFromElement(raw_el)
        if not ctrl:
            continue
        try:
            if not ctrl.IsEnabled:
                continue
            r = ctrl.BoundingRectangle
            if r.width() < 40 or r.height() < 12:
                continue
            name_l = (ctrl.Name or "").lower()
            cls_l = (ctrl.ClassName or "").lower()
            if exclude_name_keywords and any(k in name_l for k in exclude_name_keywords):
                continue
            try:
                vp = ctrl.GetValuePattern()
                if vp and vp.IsReadOnly:
                    continue
            except Exception:
                pass
            score = 0
            if class_keywords and any(k in cls_l for k in class_keywords):
                score += 100
            if name_keywords and any(k in name_l for k in name_keywords):
                score += 50
            if ctrl.IsKeyboardFocusable:
                score += 15
            if prefer_bottom:
                score += int(r.top / 100)
            score += int(r.width() / 200)
            candidates.append((score, ctrl, r))
        except Exception:
            continue

    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    return candidates[0][1], candidates[0][2]


def _find_and_focus_uia_edit(
    hwnd: int,
    label: str,
    class_keywords: tuple[str, ...] = (),
    name_keywords: tuple[str, ...] = (),
    exclude_name_keywords: tuple[str, ...] = (),
    prefer_bottom: bool = False,
) -> str | None:
    if not hwnd:
        return None
    uia = _get_uia()
    if uia is None:
        return None
    try:
        with uia.UIAutomationInitializerInThread():
            found = _find_uia_edit_raw(
                hwnd,
                class_keywords=class_keywords,
                name_keywords=name_keywords,
                exclude_name_keywords=exclude_name_keywords,
                prefer_bottom=prefer_bottom,
            )
            if found is None:
                return None
            ctrl, rect = found
            try:
                ctrl.SetFocus()
                time.sleep(0.025)
                focused = uia.GetFocusedControl()
                if focused and focused.ControlTypeName == "EditControl":
                    return label
            except Exception:
                pass
            _click_rect_center(rect, restore_cursor=True)
            return f"{label} (click)"
    except Exception:
        return None


def normalize_text(text: str) -> str:
    t = text.lower().strip()
    t = _NON_ALNUM_RE.sub(" ", t)
    t = _MULTI_SPACE_RE.sub(" ", t).strip()
    changed = True
    while changed:
        changed = False
        for pfx in FILLER_PREFIXES:
            if t.startswith(pfx):
                t = t[len(pfx) :].strip()
                changed = True
    return t


def is_question_text(raw_text: str) -> bool:
    """Return True if raw_text reads like a question or informational query."""
    cleaned = (raw_text or "").strip()
    if not cleaned:
        return False
    if "?" in cleaned:
        return True
    low = _NON_ALNUM_RE.sub(" ", cleaned.lower())
    low = _MULTI_SPACE_RE.sub(" ", low).strip()
    changed = True
    while changed:
        changed = False
        for pfx in QUERY_STRIP_PREFIXES:
            if low.startswith(pfx):
                low = low[len(pfx) :].strip()
                changed = True
    if not low:
        return False
    first = low.split(" ", 1)[0]
    return first in QUESTION_STARTERS


def _open_clipboard_with_retry(retries: int = 8, delay_sec: float = 0.02) -> bool:
    for _ in range(retries):
        if user32.OpenClipboard(None):
            return True
        time.sleep(delay_sec)
    return False


def get_clipboard_text() -> str | None:
    if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
        return None
    if not _open_clipboard_with_retry():
        return None
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr)
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def set_clipboard_text(text: str) -> bool:
    if not _open_clipboard_with_retry():
        return False
    try:
        user32.EmptyClipboard()
        encoded = (text + "\x00").encode("utf-16le")
        hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(encoded))
        if not hmem:
            return False
        ptr = kernel32.GlobalLock(hmem)
        if not ptr:
            kernel32.GlobalFree(hmem)
            return False
        try:
            ctypes.memmove(ptr, encoded, len(encoded))
        finally:
            kernel32.GlobalUnlock(hmem)
        if not user32.SetClipboardData(CF_UNICODETEXT, hmem):
            kernel32.GlobalFree(hmem)
            return False
        return True
    finally:
        user32.CloseClipboard()


class VoiceCommandEngine:
    """Self-contained zero-AI local STT + Tier 1 rule router."""

    def __init__(
        self,
        commands_path: Path,
        *,
        send_key_tap_fn: Callable[[str], None],
        send_hotkey_fn: Callable[[list[str]], None],
        adjust_volume_fn: Callable[[float], float | None],
        resolve_context_fn: Callable[[dict, str, str], dict],
        logger: Callable[[str], None],
    ) -> None:
        self.commands_path = commands_path
        self.send_key_tap = send_key_tap_fn
        self.send_hotkey = send_hotkey_fn
        self.adjust_volume = adjust_volume_fn
        self.resolve_context = resolve_context_fn
        self.log = logger

        self.cfg = self._load_commands()
        st = self.cfg.get("settings", {})
        self.sample_rate = int(st.get("sample_rate", 16000))
        self.hold_threshold = float(st.get("hold_threshold_sec", 0.30))
        self.silence_stop_sec = float(st.get("silence_stop_sec", 0.85))
        self.max_record_sec = float(st.get("max_record_sec", 4.5))
        self.max_hold_record_sec = float(st.get("max_hold_record_sec", 15.0))
        self.min_speech_sec = float(st.get("min_speech_sec", 0.20))
        self.speech_rms = float(st.get("speech_rms_threshold", 0.014))
        self.fuzzy_threshold = float(st.get("fuzzy_threshold", 78))
        self.sound_feedback = bool(st.get("sound_feedback", False))
        self.hibernate_mic = bool(st.get("hibernate_mic", True))
        self.brave_path = str(st.get("brave_path", ""))
        self.mic_device = st.get("mic_device", None)
        self.google_search_fallback = bool(st.get("google_search_fallback", True))
        self.google_app_path = str(
            st.get(
                "google_app_path",
                os.path.join(
                    os.environ.get("LOCALAPPDATA", ""),
                    "Google",
                    "Google",
                    "latest",
                    "google.exe",
                ),
            )
        )
        self.google_app_hotkey = str(st.get("google_app_hotkey", "f8"))
        self.google_search_submit = bool(st.get("google_search_submit", True))
        self.google_search_on_tap_questions = bool(
            st.get("google_search_on_tap_questions", True)
        )

        self.toast = PillToast() if st.get("show_toast", True) else None
        self._phrase_map: dict[str, dict] = {}
        self._phrases: list[str] = []
        self._build_phrase_index()

        # Hibernating mic state: mic stays completely closed when idle unless hibernate_mic=False.
        self._audio_lock = threading.Lock()
        self._pre_roll: collections.deque[np.ndarray] = collections.deque(maxlen=5)
        self._state = "idle"  # "idle" | "opening" | "recording"
        self._session_id = 0
        self._cancel_requested = False
        self._hold_mode = False
        self._record_started_at = 0.0
        self._speech_detected = False
        self._last_voice_at = 0.0
        self._chunks: list[np.ndarray] = []
        self._wave_levels: collections.deque[float] = collections.deque(
            [0.08] * PillToast.NUM_BARS, maxlen=PillToast.NUM_BARS
        )
        self._wave_smooth = 0.08
        self._last_wave_ui_at = 0.0
        self._stream: sd.InputStream | None = None
        self._busy = False
        self._model_lock = threading.Lock()
        self._model_loaded_evt = threading.Event()
        self._model_loading = False
        self._recognizer = None
        self._ready = False
        self._unloaded_for_load = False
        self._last_activity_at = time.monotonic()
        self._temp_wake_until = 0.0
        self._stop_evt = threading.Event()
        self._load_error: str | None = None
        self._apply_auto_unload_cfg(st)

        threading.Thread(target=self._init_async, daemon=True).start()

    def _apply_auto_unload_cfg(self, st: dict) -> None:
        au = st.get("auto_unload", {}) or {}
        self.auto_unload_enabled = bool(au.get("enabled", True))
        self.au_poll_sec = max(2.0, float(au.get("poll_sec", 5.0)))
        self.au_unload_ram = int(au.get("unload_ram_percent", 80))
        self.au_reload_ram = int(au.get("reload_ram_percent", 72))
        self.au_unload_apps = int(au.get("unload_app_count", 5))
        self.au_reload_apps = int(au.get("reload_app_count", 3))
        self.au_unload_grace = max(0.0, float(au.get("unload_grace_sec", 10.0)))
        self.au_reload_settle = max(0.0, float(au.get("reload_settle_sec", 12.0)))
        self.au_temp_wake_hold = max(0.0, float(au.get("temp_wake_hold_sec", 15.0)))
        self.au_heavy_procs = {str(p).lower() for p in au.get("heavy_processes", []) if str(p).strip()}

    def _load_commands(self) -> dict:
        with self.commands_path.open("r", encoding="utf-8") as f:
            return json.load(f)

    def _build_phrase_index(self) -> None:
        self._phrase_map.clear()
        for cmd in self.cfg.get("commands", []):
            for p in cmd.get("phrases", []):
                norm = normalize_text(p)
                if norm:
                    self._phrase_map[norm] = cmd
        self._phrases = list(self._phrase_map.keys())

    def reload_if_changed(self) -> None:
        try:
            mtime = self.commands_path.stat().st_mtime
            if getattr(self, "_cfg_mtime", None) != mtime:
                self._cfg_mtime = mtime
                self.cfg = self._load_commands()
                st = self.cfg.get("settings", {})
                self.sound_feedback = bool(st.get("sound_feedback", False))
                new_hib = bool(st.get("hibernate_mic", True))
                if new_hib != self.hibernate_mic:
                    self.hibernate_mic = new_hib
                    if new_hib:
                        self._close_mic_stream_safe()
                self.fuzzy_threshold = float(st.get("fuzzy_threshold", self.fuzzy_threshold))
                self._apply_auto_unload_cfg(st)
                self.max_hold_record_sec = float(
                    st.get("max_hold_record_sec", self.max_hold_record_sec)
                )
                self.google_search_fallback = bool(
                    st.get("google_search_fallback", self.google_search_fallback)
                )
                self.google_app_path = str(st.get("google_app_path", self.google_app_path))
                self.google_app_hotkey = str(st.get("google_app_hotkey", self.google_app_hotkey))
                self.google_search_submit = bool(
                    st.get("google_search_submit", self.google_search_submit)
                )
                self.google_search_on_tap_questions = bool(
                    st.get(
                        "google_search_on_tap_questions",
                        self.google_search_on_tap_questions,
                    )
                )
                self._build_phrase_index()
                self.log(f"  [VOICE] Reloaded {len(self._phrases)} phrases from {self.commands_path.name}")
        except OSError:
            pass

    def _load_model_sync(self, reason: str = "startup") -> bool:
        with self._model_lock:
            if self._recognizer is not None:
                self._model_loaded_evt.set()
                return True
            if self._model_loading:
                loading_elsewhere = True
            else:
                self._model_loading = True
                self._model_loaded_evt.clear()
                loading_elsewhere = False
        if loading_elsewhere:
            self._model_loaded_evt.wait(timeout=10.0)
            return self._recognizer is not None

        st = self.cfg.get("settings", {})
        model_dir = Path(os.path.expanduser(str(st.get("model_dir", ""))))
        num_threads = int(st.get("num_threads", 4))
        t0 = time.perf_counter()
        try:
            import sherpa_onnx

            if (model_dir / "preprocess.onnx").exists():
                rec = sherpa_onnx.OfflineRecognizer.from_moonshine(
                    preprocessor=str(model_dir / "preprocess.onnx"),
                    encoder=str(model_dir / "encode.int8.onnx"),
                    uncached_decoder=str(model_dir / "uncached_decode.int8.onnx"),
                    cached_decoder=str(model_dir / "cached_decode.int8.onnx"),
                    tokens=str(model_dir / "tokens.txt"),
                    num_threads=num_threads,
                    provider="cpu",
                )
            elif (model_dir / "encoder.int8.onnx").exists():
                rec = sherpa_onnx.OfflineRecognizer.from_transducer(
                    encoder=str(model_dir / "encoder.int8.onnx"),
                    decoder=str(model_dir / "decoder.int8.onnx"),
                    joiner=str(model_dir / "joiner.int8.onnx"),
                    tokens=str(model_dir / "tokens.txt"),
                    num_threads=num_threads,
                    model_type="nemo_transducer",
                    provider="cpu",
                )
            else:
                raise FileNotFoundError(f"No supported ONNX model found in {model_dir}")

            ms = int((time.perf_counter() - t0) * 1000)
            with self._model_lock:
                self._recognizer = rec
                self._model_loading = False
                self._unloaded_for_load = False
                self._load_error = None
                self._model_loaded_evt.set()
            mic_mode = "mic hibernated" if self.hibernate_mic else "mic always-on"
            if reason == "startup":
                self.log(
                    f"  [VOICE] Ready ({model_dir.name}, {len(self._phrases)} phrases, {mic_mode}, loaded in {ms}ms)"
                )
            else:
                self.log(f"  [VOICE] Model loaded ({reason}, {ms}ms)")
            return True
        except Exception as exc:
            with self._model_lock:
                self._model_loading = False
                self._load_error = str(exc)
                self._model_loaded_evt.set()
            self.log(f"  [VOICE ERROR] Failed to load local STT ({reason}): {exc}")
            return False

    def _unload_model(self, reason: str) -> bool:
        with self._audio_lock:
            if self._state != "idle" or self._busy:
                return False
        with self._model_lock:
            if self._recognizer is None or self._model_loading:
                return False
            self._recognizer = None
            self._model_loaded_evt.clear()
            self._unloaded_for_load = True
        trim_process_working_set()
        self.log(f"  [VOICE] Model unloaded ({reason}) — sleeping until light load")
        return True

    def _is_heavy_load(self, ram_pct: int, apps: int, heavy_hit: str) -> bool:
        return bool(heavy_hit) or ram_pct >= self.au_unload_ram or apps >= self.au_unload_apps

    def _is_light_load(self, ram_pct: int, apps: int, heavy_hit: str) -> bool:
        return (not heavy_hit) and ram_pct <= self.au_reload_ram and apps <= self.au_reload_apps

    def _monitor_resources(self) -> None:
        heavy_since: float | None = None
        light_since: float | None = None
        while not self._stop_evt.wait(self.au_poll_sec):
            if not self.auto_unload_enabled:
                heavy_since = None
                light_since = None
                continue
            ram_pct, apps, heavy_hit = get_system_load(self.au_heavy_procs)
            now = time.monotonic()
            tag = f"ram={ram_pct}% apps={apps}" + (f" heavy={heavy_hit}" if heavy_hit else "")

            with self._model_lock:
                loaded = self._recognizer is not None
                loading = self._model_loading

            if loaded and not loading:
                light_since = None
                if now < self._temp_wake_until:
                    heavy_since = None
                    continue
                if self._is_heavy_load(ram_pct, apps, heavy_hit):
                    if heavy_since is None:
                        heavy_since = now
                    elif (now - heavy_since) >= self.au_unload_grace:
                        if self._unload_model(tag):
                            heavy_since = None
                else:
                    heavy_since = None
            elif not loaded and not loading and self._unloaded_for_load:
                heavy_since = None
                if self._is_light_load(ram_pct, apps, heavy_hit):
                    if light_since is None:
                        light_since = now
                    elif (now - light_since) >= self.au_reload_settle:
                        if self._load_model_sync(reason=f"auto reload: {tag}"):
                            light_since = None
                else:
                    light_since = None

    def _init_async(self) -> None:
        try:
            self._cfg_mtime = self.commands_path.stat().st_mtime
        except OSError:
            self._cfg_mtime = None

        if not self.hibernate_mic:
            try:
                self._open_mic_stream(session_id=0)
            except Exception as exc:
                self.log(f"  [VOICE ERROR] Failed to open initial mic stream: {exc}")

        # Pre-warm uiautomation import so the first Assistant press has zero cold import stall.
        try:
            import uiautomation  # noqa: F401
        except Exception:
            pass

        if self.auto_unload_enabled:
            ram_pct, apps, heavy_hit = get_system_load(self.au_heavy_procs)
            if self._is_heavy_load(ram_pct, apps, heavy_hit):
                self._unloaded_for_load = True
                self._ready = True
                tag = f"ram={ram_pct}% apps={apps}" + (f" heavy={heavy_hit}" if heavy_hit else "")
                self.log(f"  [VOICE] Ready (started with model unloaded due to heavy load: {tag})")
            else:
                self._load_model_sync(reason="startup")
                self._ready = self._recognizer is not None
        else:
            self._load_model_sync(reason="startup")
            self._ready = self._recognizer is not None

        threading.Thread(target=self._monitor_resources, daemon=True).start()

    def _close_stream_obj(self, stream) -> None:
        if stream is None:
            return
        try:
            stream.stop()
        except Exception:
            pass
        try:
            stream.close()
        except Exception:
            pass

    def _close_mic_stream_safe(self) -> None:
        with self._audio_lock:
            if self._state != "idle":
                return
            stream = self._stream
            self._stream = None
        self._close_stream_obj(stream)

    def _open_mic_stream(self, session_id: int) -> sd.InputStream:
        def _cb(indata, _frames, _time_info, _status) -> None:
            self._audio_cb(indata, session_id)

        stream = sd.InputStream(
            samplerate=self.sample_rate,
            channels=1,
            dtype="float32",
            blocksize=512,
            device=self.mic_device,
            callback=_cb,
        )
        stream.start()
        return stream

    def _open_and_start_mic(self, session_id: int) -> None:
        t0 = time.perf_counter()
        stream = None
        try:
            stream = self._open_mic_stream(session_id)
            with self._audio_lock:
                if (
                    self._session_id != session_id
                    or self._cancel_requested
                    or self._state not in ("opening", "recording")
                ):
                    stale = True
                else:
                    stale = False
                    self._stream = stream
                    open_ms = int((time.perf_counter() - t0) * 1000)
            if stale:
                self._close_stream_obj(stream)
            else:
                self.log(f"  [VOICE] Mic awake in {open_ms}ms")
        except Exception as exc:
            self._close_stream_obj(stream)
            with self._audio_lock:
                if self._session_id == session_id:
                    self._state = "idle"
                    self._stream = None
            self.log(f"  [VOICE ERROR] Mic open failed: {exc}")
            self._notify("Mic error")

    def _audio_cb(self, indata, session_id: int) -> None:
        chunk = indata[:, 0].copy()
        rms = math.sqrt(float(np.dot(chunk, chunk)) / chunk.size) if chunk.size else 0.0
        # Map RMS onto [0.08, 1.0] so silence stays calm & normal speech bounces vividly.
        target_lvl = min(1.0, max(0.08, (max(0.0, rms - 0.002) / 0.075) ** 0.55))
        became_ready = False
        active = False
        levels_copy: list[float] | None = None

        with self._audio_lock:
            if not self.hibernate_mic and self._state == "idle":
                self._pre_roll.append(chunk)
                return
            if self.hibernate_mic and session_id != self._session_id:
                return
            if self._state == "idle":
                return

            now = time.monotonic()
            if self._state == "opening":
                self._state = "recording"
                self._record_started_at = now
                self._speech_detected = False
                self._last_voice_at = now
                became_ready = True

            self._chunks.append(chunk)
            elapsed = now - self._record_started_at
            # Ignore initial 140ms for silence auto-stop if start beep is enabled.
            if elapsed > (0.14 if self.sound_feedback else 0.05):
                if rms >= self.speech_rms:
                    self._speech_detected = True
                    self._last_voice_at = now
            active = rms >= self.speech_rms
            self._wave_smooth = 0.45 * self._wave_smooth + 0.55 * target_lvl
            self._wave_levels.append(self._wave_smooth)
            if self.toast and (became_ready or (now - self._last_wave_ui_at) >= 0.032):
                self._last_wave_ui_at = now
                levels_copy = list(self._wave_levels)

        if self.toast and levels_copy is not None:
            if became_ready:
                self.toast.show_listening("Ready", ready=True)
            self.toast.update_wave(levels_copy, active=active, ready_label="Ready")

    @property
    def is_recording(self) -> bool:
        with self._audio_lock:
            return self._state in ("opening", "recording")

    @property
    def is_ready(self) -> bool:
        return self._ready and self._load_error is None

    def start_recording(self) -> bool:
        if not self._ready or self._busy:
            if self._load_error:
                self._notify("Voice STT failed (check log)")
            return False
        self.reload_if_changed()
        need_open = False
        need_wake_model = False
        with self._model_lock:
            if self._recognizer is None:
                need_wake_model = True
        with self._audio_lock:
            if self._state != "idle":
                return False
            self._session_id += 1
            sid = self._session_id
            self._cancel_requested = False
            self._hold_mode = False
            now = time.monotonic()
            self._record_started_at = now
            self._last_activity_at = now
            if need_wake_model:
                self._temp_wake_until = now + self.au_temp_wake_hold
            self._speech_detected = False
            self._last_voice_at = now
            self._wave_smooth = 0.08
            self._wave_levels = collections.deque(
                [0.08] * PillToast.NUM_BARS, maxlen=PillToast.NUM_BARS
            )
            if self.hibernate_mic or self._stream is None:
                self._chunks = []
                self._state = "opening"
                need_open = True
            else:
                self._chunks = list(self._pre_roll)
                self._pre_roll.clear()
                self._state = "recording"
        if self.sound_feedback:
            _beep_async(920, 40)
        if self.toast:
            if need_wake_model:
                self.toast.show_listening("Waking...", ready=False)
            elif need_open:
                self.toast.show_listening("Starting...", ready=False)
            else:
                self.toast.show_listening("Ready", ready=True)
        if need_wake_model:
            threading.Thread(
                target=self._load_model_sync, args=("on-demand wake",), daemon=True
            ).start()
        if need_open:
            threading.Thread(target=self._open_and_start_mic, args=(sid,), daemon=True).start()
        return True

    def on_release(self, held_sec: float) -> None:
        with self._audio_lock:
            if self._state == "idle":
                return
            if held_sec >= self.hold_threshold:
                self._hold_mode = True
        if held_sec >= self.hold_threshold:
            self.finish_and_execute(was_hold=True)

    def poll(self, now: float, is_holding: bool = False) -> None:
        """Auto-stop tap-mode recordings after silence or max timeout."""
        should_finish = False
        was_hold = False
        with self._audio_lock:
            if self._state != "recording" or self._hold_mode:
                return
            elapsed = now - self._record_started_at
            if is_holding:
                if elapsed >= self.max_hold_record_sec:
                    should_finish = True
                    was_hold = True
            elif elapsed >= self.max_record_sec:
                should_finish = True
            elif (
                self._speech_detected
                and (now - self._record_started_at) >= self.min_speech_sec
                and (now - self._last_voice_at) >= self.silence_stop_sec
            ):
                should_finish = True
        if should_finish:
            self.finish_and_execute(was_hold=was_hold)

    def finish_and_execute(self, was_hold: bool = False) -> None:
        stream_to_close = None
        cancelled_opening = False
        with self._audio_lock:
            if self._state == "idle":
                return
            if self._state == "opening":
                self._cancel_requested = True
                self._state = "idle"
                self._session_id += 1
                self._chunks = []
                stream_to_close = self._stream
                self._stream = None
                cancelled_opening = True
            else:
                self._state = "idle"
                self._session_id += 1
                chunks = self._chunks
                self._chunks = []
                self._busy = True
                if self.hibernate_mic:
                    stream_to_close = self._stream
                    self._stream = None
        if cancelled_opening:
            if stream_to_close is not None:
                threading.Thread(
                    target=self._close_stream_obj, args=(stream_to_close,), daemon=True
                ).start()
            if self.toast:
                self.toast.hide()
            return
        if self.sound_feedback:
            _beep_async(620, 35)
        if self.toast:
            self.toast.show("Thinking...", duration_ms=1500)
        threading.Thread(
            target=self._process_audio, args=(chunks, was_hold, stream_to_close), daemon=True
        ).start()

    def _process_audio(
        self, chunks: list[np.ndarray], was_hold: bool = False, stream_to_close=None
    ) -> None:
        # Release the Windows microphone immediately so the taskbar mic icon turns off right away.
        if stream_to_close is not None:
            self._close_stream_obj(stream_to_close)
        t0 = time.perf_counter()
        try:
            with self._model_lock:
                rec = self._recognizer
            if rec is None:
                if self.toast:
                    self.toast.show("Loading...", duration_ms=5000)
                if not self._load_model_sync(reason="on-demand wait"):
                    self._notify("Voice model failed")
                    return
                with self._model_lock:
                    rec = self._recognizer
            if not chunks or rec is None:
                self._notify("No audio")
                return
            audio = np.concatenate(chunks)
            dur_s = audio.size / float(self.sample_rate)
            peak = float(np.max(np.abs(audio))) if audio.size else 0.0
            rms = math.sqrt(float(np.dot(audio, audio)) / audio.size) if audio.size else 0.0
            if audio.size < int(self.sample_rate * 0.15):
                self._notify("Too short")
                self.log(f"  [VOICE] too short (dur={dur_s:.2f}s peak={peak:.3f})")
                return

            stream = rec.create_stream()
            stream.accept_waveform(self.sample_rate, audio)
            rec.decode_stream(stream)
            raw_text = (stream.result.text or "").strip()
            norm = normalize_text(raw_text)
            stt_ms = int((time.perf_counter() - t0) * 1000)

            if not norm:
                self._notify(f"Didn't hear ({stt_ms}ms)")
                self.log(
                    f"  [VOICE] empty transcript (stt={stt_ms}ms dur={dur_s:.2f}s rms={rms:.4f} peak={peak:.3f})"
                )
                return

            label, ok, detail = self._match_and_run(norm, raw_text=raw_text, was_hold=was_hold)
            total_ms = int((time.perf_counter() - t0) * 1000)
            if ok:
                if self.sound_feedback:
                    _beep_async(1180, 45)
                self._notify(f"{label} ({total_ms}ms)")
                self.log(
                    f"  [VOICE] {raw_text!r} -> {label} ({detail}, hold={was_hold}, stt={stt_ms}ms, total={total_ms}ms, dur={dur_s:.2f}s)"
                )
            else:
                if self.sound_feedback:
                    _beep_async(330, 80)
                self._notify(f"? \"{raw_text}\" ({total_ms}ms)")
                self.log(
                    f"  [VOICE] unmatched {raw_text!r} (norm={norm!r}, hold={was_hold}, {detail}, stt={stt_ms}ms, dur={dur_s:.2f}s, peak={peak:.3f})"
                )
        except Exception as exc:
            self.log(f"  [VOICE ERROR] {exc}")
            self._notify("Voice error")
        finally:
            self._busy = False

    def _match_and_run(
        self, norm: str, raw_text: str = "", was_hold: bool = False
    ) -> tuple[str, bool, str]:
        query_text = (raw_text or norm).strip()
        is_q = is_question_text(query_text)

        # 1. Tiny dynamic regex commands (volume +/- N).
        m = _VOL_CMD_RE.match(norm)
        if m:
            sign = 1 if m.group(1) == "up" else -1
            delta = sign * int(m.group(2))
            vol = self.adjust_volume(delta)
            return (f"Volume {vol:g}%" if vol is not None else f"Volume {delta:+d}%"), True, "regex"

        # 2. Exact phrase match (<0.1 ms). Polite prefixes like "can you pause" still work.
        cmd = self._phrase_map.get(norm)
        detail = f"exact={norm!r}"

        # If it clearly reads like a question (and wasn't an exact shortcut), send to Google app
        # instead of risking a false-positive contains/fuzzy shortcut trigger.
        if cmd is None and is_q and self.google_search_fallback:
            if was_hold or self.google_search_on_tap_questions:
                return self._google_app_search(query_text), True, "google_question"

        # Short-circuit long phrases (>=6 words) to Google app search in hold mode.
        word_count = len(norm.split())
        if cmd is None and was_hold and word_count >= 6 and self.google_search_fallback:
            return self._google_app_search(query_text), True, "google_long_hold"

        # 3. Direct intent containment for core multi-word commands (only short phrases).
        if cmd is None and word_count <= 5:
            for key_phrase, fallback_norm in (
                ("exit full screen", "exit full screen"),
                ("exit fullscreen", "exit fullscreen"),
                ("leave full screen", "exit full screen"),
                ("full screen", "full screen"),
                ("fullscreen", "fullscreen"),
                ("text box", "text box"),
                ("textbox", "textbox"),
                ("text book", "text book"),
                ("textbook", "textbook"),
                ("new thread", "new thread"),
            ):
                if key_phrase in norm and fallback_norm in self._phrase_map:
                    cmd = self._phrase_map[fallback_norm]
                    detail = f"contains={key_phrase!r}"
                    break

        # 4. Whole-phrase fuzzy match with score_cutoff pruning (avoids WRatio partial-word false triggers).
        if cmd is None and word_count <= 5 and self._phrases:
            best_r = process.extractOne(
                norm, self._phrases, scorer=fuzz.ratio, score_cutoff=self.fuzzy_threshold
            )
            if best_r is not None and best_r[1] >= 95.0:
                best = best_r
            else:
                best_ts = process.extractOne(
                    norm, self._phrases, scorer=fuzz.token_sort_ratio, score_cutoff=self.fuzzy_threshold
                )
                cands = [c for c in (best_r, best_ts) if c is not None]
                best = max(cands, key=lambda x: x[1]) if cands else None
            if best:
                cmd = self._phrase_map[best[0]]
                detail = f"fuzzy={best[0]!r} score={best[1]:.1f}"
            else:
                miss = process.extractOne(norm, self._phrases, scorer=fuzz.token_sort_ratio)
                best_detail = f"best={miss[0]!r} score={miss[1]:.1f}" if miss else "no_candidates"
                if was_hold and self.google_search_fallback:
                    return self._google_app_search(query_text), True, f"google_fallback ({best_detail})"
                return "", False, best_detail

        if cmd is None:
            if was_hold and self.google_search_fallback:
                return self._google_app_search(query_text), True, "google_fallback"
            return "", False, "no_match"

        label = self._execute_command(cmd)
        return label, True, detail

    def _is_google_foreground(self) -> bool:
        hwnd = int(user32.GetForegroundWindow() or 0)
        if not hwnd or not user32.IsWindowVisible(hwnd):
            return False
        cls_buf = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(hwnd, cls_buf, 128)
        if cls_buf.value == GOOGLE_APP_WINDOW_CLASS:
            return True
        proc, _title = get_hwnd_process_and_title(hwnd)
        return proc in GOOGLE_APP_PROCS

    def _google_app_search(self, query: str) -> str:
        """Ensure the Google Windows app is running, open it via F8, paste query, and submit."""
        q = query.strip()
        if not q:
            return "Google (empty)"

        # 1. Ensure Google app process/window exists.
        if not user32.FindWindowW(GOOGLE_APP_WINDOW_CLASS, None):
            if not self.google_app_path or not Path(self.google_app_path).exists():
                self.log(f"  [GOOGLE] App not found at {self.google_app_path}")
                return "Google app missing"
            subprocess.Popen([self.google_app_path, "--start_hidden"], close_fds=True)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                if user32.FindWindowW(GOOGLE_APP_WINDOW_CLASS, None):
                    break
                time.sleep(0.08)
            else:
                self.log("  [GOOGLE] Timed out waiting for Google app to initialize")
                return "Google launch timeout"
            # Brief settle so RegisterHotKey(F8) is active.
            time.sleep(0.35)

        # 2. Show/focus Google app using its configured hotkey (F8).
        if not self._is_google_foreground():
            self.send_key_tap(self.google_app_hotkey)
            deadline = time.monotonic() + 2.5
            retried = False
            while time.monotonic() < deadline:
                if self._is_google_foreground():
                    break
                if not retried and time.monotonic() >= (deadline - 1.5):
                    retried = True
                    main_hwnd = int(user32.FindWindowW(GOOGLE_APP_WINDOW_CLASS, None) or 0)
                    if main_hwnd:
                        bring_hwnd_to_front(main_hwnd)
                    self.send_key_tap(self.google_app_hotkey)
                time.sleep(0.05)
            else:
                self.log("  [GOOGLE] Popup did not take focus; skipping paste")
                return "Google focus timeout"

        # Let WebView2 search input grab focus.
        time.sleep(0.16)

        # 3. Copy query to clipboard, select-all + paste, optionally submit, and restore clipboard.
        prev_clip = get_clipboard_text()
        if not set_clipboard_text(q):
            self.log("  [GOOGLE] Failed to write clipboard")
            return "Clipboard error"

        self.send_hotkey(["ctrl", "a"])
        time.sleep(0.025)
        self.send_hotkey(["ctrl", "v"])
        if self.google_search_submit:
            time.sleep(0.08)
            self.send_key_tap("enter")

        if prev_clip is not None:
            def _restore_clip() -> None:
                time.sleep(0.45)
                try:
                    if get_clipboard_text() == q:
                        set_clipboard_text(prev_clip)
                except Exception:
                    pass

            threading.Thread(target=_restore_clip, daemon=True).start()

        short = q if len(q) <= 36 else q[:33] + "..."
        return f"Google: {short}"

    def _execute_command(self, cmd: dict) -> str:
        action = str(cmd.get("action", "ignore")).lower()
        if action == "context_key":
            _hwnd, proc, title = get_foreground_info()
            chosen = self.resolve_context(cmd, proc, title.lower())
            key = str(chosen.get("key", ""))
            if key:
                self.send_key_tap(key)
            return str(chosen.get("name") or key or cmd.get("id", "action"))
        if action == "key":
            key = str(cmd.get("key", ""))
            if key:
                self.send_key_tap(key)
            return f"{cmd.get('id', key)} ({key})"
        if action == "hotkey":
            keys = list(cmd.get("keys", []))
            if keys:
                self.send_hotkey(keys)
            return f"{cmd.get('id', 'hotkey')} ({'+'.join(keys)})"
        if action == "volume_delta":
            delta = float(cmd.get("delta_percent", 10))
            vol = self.adjust_volume(delta)
            return f"Volume {vol:g}%" if vol is not None else f"Volume {delta:+g}%"
        if action == "focus_text_box":
            return focus_text_box_action(self.send_hotkey, self.send_key_tap, search_only=False)
        if action == "focus_search_box":
            return focus_text_box_action(self.send_hotkey, self.send_key_tap, search_only=True)
        if action == "new_thread":
            _hwnd, proc, _title = get_foreground_info()
            if proc not in T3_PROCS:
                t3_hwnd = find_window(process_names=T3_PROCS)
                if t3_hwnd:
                    bring_hwnd_to_front(t3_hwnd)
                    time.sleep(0.08)
            self.send_hotkey(["ctrl", "n"])
            return "New thread (Ctrl+N)"
        if action == "open_url_or_focus":
            titles = list(cmd.get("match_titles", []))
            url = str(cmd.get("url", ""))
            existing = find_window(process_names=BROWSER_PROCS, title_keywords=titles)
            if existing:
                bring_hwnd_to_front(existing)
                return f"Focused {titles[0] if titles else 'browser'}"
            if url:
                self._open_in_browser(url)
                return f"Opened {titles[0] if titles else url}"
            return "No URL"
        if action == "focus_app":
            procs = {str(p).lower() for p in cmd.get("process_names", [])}
            hwnd = find_window(process_names=procs)
            if hwnd:
                bring_hwnd_to_front(hwnd)
                return f"Focused {cmd.get('id', 'app')}"
            return "App not open"
        if action == "cancel":
            return "Cancelled"
        return f"Ignored ({action})"

    def _open_in_browser(self, url: str) -> None:
        if self.brave_path and Path(self.brave_path).exists():
            subprocess.Popen([self.brave_path, url], close_fds=True)
        else:
            webbrowser.open(url)

    def _notify(self, text: str) -> None:
        if self.toast:
            self.toast.show(text, duration_ms=1150)

    def close(self) -> None:
        self._stop_evt.set()
        with self._audio_lock:
            self._cancel_requested = True
            self._state = "idle"
            self._session_id += 1
            stream = self._stream
            self._stream = None
        self._close_stream_obj(stream)
        if self.toast:
            self.toast.hide()
