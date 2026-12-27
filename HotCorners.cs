/*
 * HotCorners.cs — Native Win32 Hot Corners, Precision Touchpad Explorer Navigation & Shortcuts Daemon
 * Configuration:
 *   1. Upper-Left Corner (Strict 0..4px Touch) -> Windows Task View (Win + Tab) [On/Off & Mode Toggleable].
 *   2. GNOME / Linux-Style Scroll-to-Switch-Desktops inside Task View [On/Off Toggleable]:
 *      While Task View (Win + Tab) is open, Mouse Wheel / Precision Touchpad scroll switches Virtual Desktops
 *      seamlessly while keeping Task View visible.
 *   3. File Explorer 2-Finger Swipe History Navigation (Back / Forward) [On/Off Toggleable]:
 *      - Dual-Engine Architecture (Raw Input HID Precision Touchpad Sink + WH_MOUSE_LL Fallback):
 *        * Engine 1 (Primary): Intercepts raw HID Digitizer Touchpad frames (UsagePage 0x0D, Usage 0x05)
 *          via WM_INPUT (RIDEV_INPUTSINK), completely bypassing Windows 11 WinUI 3 DirectManipulation
 *          suppression of WM_MOUSEHWHEEL inside File Explorer (CabinetWClass / DesktopChildSiteBridge).
 *        * Engine 2 (Fallback): Intercepts WM_MOUSEHWHEEL with sub-delta accumulation (threshold = 36)
 *          and XAML-Island-aware hit-testing for external horizontal scroll wheels.
 *      - Swipe Left-to-Right (Swipe Right, dX > 0) -> Navigate Back (APPCOMMAND_BROWSER_BACKWARD).
 *      - Swipe Right-to-Left (Swipe Left, dX < 0)  -> Navigate Forward (APPCOMMAND_BROWSER_FORWARD).
 *      - Chrome-Style Floating Visual Swipe Indicator (Circular Blue Badge + Chevron Pop/Fade Animation).
 *   4. Independent Keyboard Shortcuts (Each individually On/Off toggleable & persisted in HKCU):
 *      - F1 -> Alt + Tab (atomic press & release quick switch)
 *      - F9 / F10 -> Virtual Desktop Left / Right (Ctrl + Win + Left / Right)
 *      - Volume Up / Down -> Right / Left Arrow
 *   5. Zero-CPU SetWinEventHook Self-Healing Guard for Windows 11 'Task Switching' (Alt+Tab) Popup.
 *   6. Bottom corners & bottom edge remain 100% untouched stock Windows native behavior.
 *
 * Compilation (.NET Framework 4.8 Built-in Compiler):
 *   C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe /target:winexe /platform:x64 /optimize+ /debug- /win32icon:HotCorners.ico /out:HotCorners.exe HotCorners.cs
 */

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

namespace HotCornersDaemon
{
    public enum CornerAction
    {
        TaskView = 0,       // Native 'Task View' (Win + Tab via pre-built SendInput) [DEFAULT]
        WindowSwitcher = 1  // Native Alt+Tab 'Task Switching' popup (Ctrl + Alt + Tab)
    }

    internal static class Program
    {
        // ============================================================
        // 1. CONFIGURATION & DEFAULTS (Persisted in HKCU\Software\WindowsHotCorners)
        // ============================================================
        private const string REG_KEY_PATH = @"Software\WindowsHotCorners";
        private const string REG_VAL_ACTION = "TopLeftMode";
        private const string REG_VAL_TOPLEFT_ON = "TopLeftEnabled";
        private const string REG_VAL_SCROLL_ON = "TaskViewScrollEnabled";
        private const string REG_VAL_EXPLORER_SWIPE_ON = "ExplorerSwipeNavEnabled";
        private const string REG_VAL_EXPLORER_SWIPE_ANIM = "ExplorerSwipeAnimEnabled";
        private const string REG_VAL_F1_ALTTAB = "ShortcutF1AltTab";
        private const string REG_VAL_F9F10_VD = "ShortcutF9F10Desktop";
        private const string REG_VAL_VOL_ARROWS = "ShortcutVolArrows";

        private static CornerAction _topLeftAction = CornerAction.TaskView;
        private static bool _enableTopLeft = true;
        private static bool _enableTaskViewScroll = true;
        private static bool _enableExplorerSwipe = true;
        private static bool _enableExplorerSwipeAnim = true;
        private static bool _enableF1AltTab = true;
        private static bool _enableF9F10Desktop = true;
        private static bool _enableVolArrows = false;

        private const int CORNER_W = 4;                     // Strict corner-touch hitbox width (0..4 px)
        private const int CORNER_H = 4;                     // Strict corner-touch hitbox height (0..4 px)
        private const int RESET_HYSTERESIS_PX = 80;         // Distance out of corner to re-arm (px)
        private const long TRIGGER_COOLDOWN_MS = 400;       // Cooldown between consecutive corner toggles (ms)

        private const int WHEEL_THRESHOLD = 120;            // 1 standard wheel notch (accumulates touchpad deltas)
        private const long SCROLL_SWITCH_COOLDOWN_MS = 150; // Cooldown between desktop steps while scrolling (ms)
        private const long SCROLL_ACCUM_RESET_MS = 350;     // Reset partial touchpad accumulation after idle pause

        // File Explorer 2-Finger Swipe Navigation Constants
        private const int EXPLORER_HWHEEL_THRESHOLD = 36;   // Sub-120 touchpad/tilt-wheel accumulation threshold
        private const long EXPLORER_SWIPE_RESET_MS = 350;   // Reset partial wheel delta accumulation after pause
        private const long EXPLORER_NAV_COOLDOWN_MS = 250;  // Minimum cooldown between Explorer Back/Forward steps
        private const long TOUCH_SESSION_TIMEOUT_MS = 140;  // Max gap between WM_INPUT packets before contact reset

        // ============================================================
        // 2. WIN32 API & HID DECLARATIONS
        // ============================================================
        private const int WH_KEYBOARD_LL = 13;
        private const int WH_MOUSE_LL = 14;

        private const int WM_INPUT = 0x00FF;
        private const int WM_KEYDOWN = 0x0100;
        private const int WM_KEYUP = 0x0101;
        private const int WM_SYSKEYDOWN = 0x0104;
        private const int WM_SYSKEYUP = 0x0105;

        private const int WM_MOUSEMOVE = 0x0200;
        private const int WM_MOUSEWHEEL = 0x020A;
        private const int WM_MOUSEHWHEEL = 0x020E;
        private const int WM_APPCOMMAND = 0x0319;
        private const int WM_INPUTLANGCHANGE = 0x0051;
        private const int WM_DISPLAYCHANGE = 0x007E;
        private const int WM_SETTINGCHANGE = 0x001A;
        private const int WM_DPICHANGED = 0x02E0;

        private const int APPCOMMAND_BROWSER_BACKWARD = 1;
        private const int APPCOMMAND_BROWSER_FORWARD = 2;

        private const uint GA_PARENT = 1;
        private const uint GA_ROOT = 2;
        private const uint GA_ROOTOWNER = 3;

        private const uint LLMHF_INJECTED = 0x00000001;
        private const uint LLKHF_INJECTED = 0x00000010;

        private const int SM_CXSCREEN = 0;
        private const int SM_CYSCREEN = 1;

        private const ushort VK_TAB = 0x09;
        private const ushort VK_SHIFT = 0x10;
        private const ushort VK_CONTROL = 0x11;
        private const ushort VK_MENU = 0x12;
        private const ushort VK_LEFT = 0x25;
        private const ushort VK_RIGHT = 0x27;
        private const ushort VK_LWIN = 0x5B;
        private const ushort VK_RWIN = 0x5C;
        private const ushort VK_F1 = 0x70;
        private const ushort VK_F9 = 0x78;
        private const ushort VK_F10 = 0x79;
        private const ushort VK_LSHIFT = 0xA0;
        private const ushort VK_RSHIFT = 0xA1;
        private const ushort VK_LCONTROL = 0xA2;
        private const ushort VK_RCONTROL = 0xA3;
        private const ushort VK_LMENU = 0xA4;
        private const ushort VK_RMENU = 0xA5;
        private const ushort VK_VOLUME_DOWN = 0xAE;
        private const ushort VK_VOLUME_UP = 0xAF;

        private const uint KEYEVENTF_EXTENDEDKEY = 0x0001;
        private const uint KEYEVENTF_KEYUP = 0x0002;
        private const uint INPUT_KEYBOARD = 1;

        private const uint EVENT_SYSTEM_FOREGROUND = 0x0003;
        private const uint EVENT_SYSTEM_MINIMIZESTART = 0x0016;
        private const uint EVENT_OBJECT_SHOW = 0x8002;
        private const uint EVENT_OBJECT_HIDE = 0x8003;
        private const uint EVENT_OBJECT_CLOAKED = 0x8017;
        private const uint EVENT_OBJECT_UNCLOAKED = 0x8018;
        private const uint WINEVENT_OUTOFCONTEXT = 0x0000;

        private const int ProcessPowerThrottling = 4;
        private const uint PROCESS_POWER_THROTTLING_CURRENT_VERSION = 1;
        private const uint PROCESS_POWER_THROTTLING_EXECUTION_SPEED = 0x1;
        private const uint PROCESS_POWER_THROTTLING_IGNORE_TIMER_RESOLUTION = 0x4;

        private const uint BI_RGB = 0;
        private const uint DIB_RGB_COLORS = 0;

        private const int SW_HIDE = 0;
        private const int SW_SHOWNOACTIVATE = 4;
        private const int DWMWA_CLOAK = 14;

        private const int QUNS_RUNNING_D3D_FULL_SCREEN = 3;
        private static readonly IntPtr DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = new IntPtr(-4);

        // Layered Window & GDI Constants for Chrome Swipe Indicator
        private const int WS_EX_LAYERED = 0x00080000;
        private const int WS_EX_TRANSPARENT = 0x00000020;
        private const int WS_EX_TOOLWINDOW = 0x00000080;
        private const int WS_EX_NOACTIVATE = 0x08000000;

        private const byte AC_SRC_OVER = 0x00;
        private const byte AC_SRC_ALPHA = 0x01;
        private const uint ULW_ALPHA = 0x02;

        // Raw Input & HID Precision Touchpad Constants
        private const ushort HID_USAGE_PAGE_GENERIC = 0x0001;
        private const ushort HID_USAGE_PAGE_DIGITIZER = 0x000D;
        private const ushort HID_USAGE_DIGITIZER_TOUCH_PAD = 0x0005;
        private const ushort HID_USAGE_GENERIC_X = 0x0030;
        private const ushort HID_USAGE_GENERIC_Y = 0x0031;
        private const ushort HID_USAGE_DIGITIZER_TIP_SWITCH = 0x0042;
        private const ushort HID_USAGE_DIGITIZER_CONFIDENCE = 0x0047;
        private const ushort HID_USAGE_DIGITIZER_CONTACT_ID = 0x0051;
        private const ushort HID_USAGE_DIGITIZER_CONTACT_COUNT = 0x0054;

        private const uint RIDEV_INPUTSINK = 0x00000100;
        private const uint RID_INPUT = 0x10000003;
        private const uint RIDI_PREPARSEDDATA = 0x20000005;
        private const uint RIM_TYPEHID = 2;
        private const int HidP_Input = 0;
        private const int HIDP_STATUS_SUCCESS = 0x00110000;

        private delegate IntPtr LowLevelHookProc(int nCode, IntPtr wParam, IntPtr lParam);
        private delegate void WinEventDelegate(
            IntPtr hWinEventHook, uint eventType, IntPtr hwnd, int idObject, int idChild, uint dwEventThread, uint dwmsEventTime);

        [StructLayout(LayoutKind.Sequential)]
        private struct POINT
        {
            public int X;
            public int Y;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct SIZE
        {
            public int cx;
            public int cy;
            public SIZE(int w, int h) { cx = w; cy = h; }
        }

        [StructLayout(LayoutKind.Sequential, Pack = 1)]
        private struct BLENDFUNCTION
        {
            public byte BlendOp;
            public byte BlendFlags;
            public byte SourceConstantAlpha;
            public byte AlphaFormat;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct RECT
        {
            public int Left;
            public int Top;
            public int Right;
            public int Bottom;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct PROCESS_POWER_THROTTLING_STATE
        {
            public uint Version;
            public uint ControlMask;
            public uint StateMask;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct BITMAPINFOHEADER
        {
            public uint biSize;
            public int biWidth;
            public int biHeight;
            public ushort biPlanes;
            public ushort biBitCount;
            public uint biCompression;
            public uint biSizeImage;
            public int biXPelsPerMeter;
            public int biYPelsPerMeter;
            public uint biClrUsed;
            public uint biClrImportant;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct BITMAPINFO
        {
            public BITMAPINFOHEADER bmiHeader;
            public uint bmiColors;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct WINDOWPLACEMENT
        {
            public int length;
            public int flags;
            public int showCmd;
            public POINT ptMinPosition;
            public POINT ptMaxPosition;
            public RECT rcNormalPosition;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct MSLLHOOKSTRUCT
        {
            public POINT pt;
            public uint mouseData;
            public uint flags;
            public uint time;
            public IntPtr dwExtraInfo;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct KBDLLHOOKSTRUCT
        {
            public uint vkCode;
            public uint scanCode;
            public uint flags;
            public uint time;
            public IntPtr dwExtraInfo;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct INPUT
        {
            public uint type;
            public INPUTUNION u;
        }

        [StructLayout(LayoutKind.Explicit)]
        private struct INPUTUNION
        {
            [FieldOffset(0)] public MOUSEINPUT mi;
            [FieldOffset(0)] public KEYBDINPUT ki;
            [FieldOffset(0)] public HARDWAREINPUT hi;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct MOUSEINPUT
        {
            public int dx;
            public int dy;
            public uint mouseData;
            public uint dwFlags;
            public uint time;
            public IntPtr dwExtraInfo;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct KEYBDINPUT
        {
            public ushort wVk;
            public ushort wScan;
            public uint dwFlags;
            public uint time;
            public IntPtr dwExtraInfo;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct HARDWAREINPUT
        {
            public uint uMsg;
            public ushort wParamL;
            public ushort wParamH;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct RAWINPUTDEVICE
        {
            public ushort usUsagePage;
            public ushort usUsage;
            public uint dwFlags;
            public IntPtr hwndTarget;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct RAWINPUTHEADER
        {
            public uint dwType;
            public uint dwSize;
            public IntPtr hDevice;
            public IntPtr wParam;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct HIDP_CAPS
        {
            public ushort Usage;
            public ushort UsagePage;
            public ushort InputReportByteLength;
            public ushort OutputReportByteLength;
            public ushort FeatureReportByteLength;
            [MarshalAs(UnmanagedType.ByValArray, SizeConst = 17)]
            public ushort[] Reserved;
            public ushort NumberLinkCollectionNodes;
            public ushort NumberInputButtonCaps;
            public ushort NumberInputValueCaps;
            public ushort NumberInputDataIndices;
            public ushort NumberOutputButtonCaps;
            public ushort NumberOutputValueCaps;
            public ushort NumberOutputDataIndices;
            public ushort NumberFeatureButtonCaps;
            public ushort NumberFeatureValueCaps;
            public ushort NumberFeatureDataIndices;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct HIDP_VALUE_CAPS
        {
            public ushort UsagePage;
            public byte ReportID;
            [MarshalAs(UnmanagedType.U1)]
            public bool IsAlias;
            public ushort BitField;
            public ushort LinkCollection;
            public ushort LinkUsage;
            public ushort LinkUsagePage;
            [MarshalAs(UnmanagedType.U1)]
            public bool IsRange;
            [MarshalAs(UnmanagedType.U1)]
            public bool IsStringRange;
            [MarshalAs(UnmanagedType.U1)]
            public bool IsDesignatorRange;
            [MarshalAs(UnmanagedType.U1)]
            public bool IsAbsolute;
            [MarshalAs(UnmanagedType.U1)]
            public bool HasNull;
            public byte Reserved;
            public ushort BitSize;
            public ushort ReportCount;
            [MarshalAs(UnmanagedType.ByValArray, SizeConst = 5)]
            public ushort[] Reserved2;
            public uint UnitsExp;
            public uint Units;
            public int LogicalMin;
            public int LogicalMax;
            public int PhysicalMin;
            public int PhysicalMax;
            public ushort UsageMin;
            public ushort UsageMax;
            public ushort StringMin;
            public ushort StringMax;
            public ushort DesignatorMin;
            public ushort DesignatorMax;
            public ushort DataIndexMin;
            public ushort DataIndexMax;
        }

        [DllImport("user32.dll", SetLastError = true)]
        private static extern bool SetProcessDpiAwarenessContext(IntPtr dpiFlag);

        [DllImport("user32.dll", SetLastError = true)]
        private static extern bool SetProcessDPIAware();

        [DllImport("user32.dll", CharSet = CharSet.Auto, SetLastError = true)]
        private static extern IntPtr SetWindowsHookEx(int idHook, LowLevelHookProc lpfn, IntPtr hMod, uint dwThreadId);

        [DllImport("user32.dll", CharSet = CharSet.Auto, SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        private static extern bool UnhookWindowsHookEx(IntPtr hhk);

        [DllImport("user32.dll", CharSet = CharSet.Auto, SetLastError = true)]
        private static extern IntPtr CallNextHookEx(IntPtr hhk, int nCode, IntPtr wParam, IntPtr lParam);

        [DllImport("user32.dll")]
        private static extern IntPtr SetWinEventHook(
            uint eventMin, uint eventMax, IntPtr hmodWinEventProc, WinEventDelegate lpfnWinEventProc,
            uint idProcess, uint idThread, uint dwFlags);

        [DllImport("user32.dll")]
        private static extern bool UnhookWinEvent(IntPtr hWinEventHook);

        [DllImport("kernel32.dll", CharSet = CharSet.Auto, SetLastError = true)]
        private static extern IntPtr GetModuleHandle(string lpModuleName);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool AttachConsole(int dwProcessId);

        [DllImport("kernel32.dll")]
        private static extern IntPtr GetCurrentProcess();

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool SetProcessInformation(
            IntPtr hProcess, int ProcessInformationClass,
            ref PROCESS_POWER_THROTTLING_STATE ProcessInformation, int ProcessInformationSize);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool SetProcessWorkingSetSize(
            IntPtr hProcess, IntPtr dwMinimumWorkingSetSize, IntPtr dwMaximumWorkingSetSize);

        [DllImport("user32.dll")]
        private static extern uint GetDpiForWindow(IntPtr hwnd);

        [DllImport("winmm.dll")]
        private static extern uint timeBeginPeriod(uint uPeriod);

        [DllImport("winmm.dll")]
        private static extern uint timeEndPeriod(uint uPeriod);

        [DllImport("user32.dll")]
        private static extern int GetSystemMetrics(int nIndex);

        [DllImport("user32.dll", SetLastError = true)]
        private static extern uint SendInput(uint nInputs, INPUT[] pInputs, int cbSize);

        [DllImport("user32.dll")]
        private static extern uint MapVirtualKey(uint uCode, uint uMapType);

        [DllImport("user32.dll")]
        private static extern short GetAsyncKeyState(int vKey);

        [DllImport("user32.dll")]
        private static extern bool GetCursorPos(out POINT lpPoint);

        [DllImport("user32.dll")]
        private static extern IntPtr WindowFromPoint(POINT Point);

        [DllImport("user32.dll")]
        private static extern IntPtr GetAncestor(IntPtr hwnd, uint gaFlags);

        [DllImport("user32.dll")]
        private static extern IntPtr GetParent(IntPtr hWnd);

        [DllImport("user32.dll", CharSet = CharSet.Auto)]
        private static extern IntPtr FindWindow(string lpClassName, string lpWindowName);

        [DllImport("user32.dll", CharSet = CharSet.Auto)]
        private static extern IntPtr FindWindowEx(IntPtr hwndParent, IntPtr hwndChildAfter, string lpszClass, string lpszWindow);

        [DllImport("user32.dll")]
        private static extern IntPtr GetForegroundWindow();

        [DllImport("user32.dll", CharSet = CharSet.Auto)]
        private static extern int GetClassName(IntPtr hWnd, StringBuilder lpClassName, int nMaxCount);

        [DllImport("user32.dll", CharSet = CharSet.Auto)]
        private static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);

        [DllImport("user32.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        private static extern bool PostMessage(IntPtr hWnd, uint Msg, IntPtr wParam, IntPtr lParam);

        [DllImport("user32.dll")]
        private static extern bool IsIconic(IntPtr hWnd);

        [DllImport("user32.dll")]
        private static extern bool IsWindowVisible(IntPtr hWnd);

        [DllImport("user32.dll")]
        private static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

        [DllImport("user32.dll")]
        private static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);

        [DllImport("user32.dll")]
        private static extern bool GetWindowPlacement(IntPtr hWnd, ref WINDOWPLACEMENT lpwndpl);

        [DllImport("user32.dll", SetLastError = true)]
        private static extern bool RegisterRawInputDevices(
            [In] RAWINPUTDEVICE[] pRawInputDevices, uint uiNumDevices, uint cbSize);

        [DllImport("user32.dll", SetLastError = true)]
        private static extern uint GetRawInputData(
            IntPtr hRawInput, uint uiCommand, IntPtr pData, ref uint pcbSize, uint cbSizeHeader);

        [DllImport("user32.dll", CharSet = CharSet.Auto, SetLastError = true)]
        private static extern uint GetRawInputDeviceInfo(
            IntPtr hDevice, uint uiCommand, IntPtr pData, ref uint pcbSize);

        [DllImport("user32.dll", ExactSpelling = true, SetLastError = true)]
        private static extern bool UpdateLayeredWindow(
            IntPtr hwnd, IntPtr hdcDst, ref POINT pptDst, ref SIZE psize,
            IntPtr hdcSrc, ref POINT pptSrc, uint crKey,
            [In] ref BLENDFUNCTION pblend, uint dwFlags);

        [DllImport("user32.dll")]
        private static extern IntPtr GetDC(IntPtr hWnd);

        [DllImport("user32.dll")]
        private static extern int ReleaseDC(IntPtr hWnd, IntPtr hDC);

        [DllImport("gdi32.dll")]
        private static extern IntPtr CreateCompatibleDC(IntPtr hDC);

        [DllImport("gdi32.dll")]
        private static extern bool DeleteDC(IntPtr hdc);

        [DllImport("gdi32.dll")]
        private static extern IntPtr SelectObject(IntPtr hDC, IntPtr hObject);

        [DllImport("gdi32.dll", SetLastError = true)]
        private static extern IntPtr CreateDIBSection(
            IntPtr hdc, [In] ref BITMAPINFO pbmi, uint usage, out IntPtr ppvBits, IntPtr hSection, uint offset);

        [DllImport("gdi32.dll")]
        private static extern bool DeleteObject(IntPtr hObject);

        [DllImport("hid.dll", SetLastError = true)]
        private static extern int HidP_GetCaps(IntPtr PreparsedData, out HIDP_CAPS Capabilities);

        [DllImport("hid.dll", SetLastError = true)]
        private static extern int HidP_GetValueCaps(
            int ReportType, [Out] HIDP_VALUE_CAPS[] ValueCaps, ref ushort ValueCapsLength, IntPtr PreparsedData);

        [DllImport("hid.dll", SetLastError = true)]
        private static extern int HidP_GetUsageValue(
            int ReportType, ushort UsagePage, ushort LinkCollection, ushort Usage,
            out uint UsageValue, IntPtr PreparsedData, IntPtr Report, uint ReportLength);

        [DllImport("hid.dll", SetLastError = true)]
        private static extern int HidP_GetUsages(
            int ReportType, ushort UsagePage, ushort LinkCollection,
            [Out] ushort[] UsageList, ref uint UsageLength,
            IntPtr PreparsedData, IntPtr Report, uint ReportLength);

        [DllImport("dwmapi.dll")]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int dwAttribute, ref int pvAttribute, int cbAttribute);

        [DllImport("dwmapi.dll")]
        private static extern int DwmGetWindowAttribute(IntPtr hwnd, int dwAttribute, out int pvAttribute, int cbAttribute);

        [DllImport("shell32.dll")]
        private static extern int SHQueryUserNotificationState(out int pquns);

        [DllImport("shell32.dll", CharSet = CharSet.Auto)]
        private static extern uint ExtractIconEx(string lpszFile, int nIconIndex, IntPtr[] phiconLarge, IntPtr[] phiconSmall, uint nIcons);

        [DllImport("user32.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        private static extern bool DestroyIcon(IntPtr hIcon);

        // ============================================================
        // 3. DAEMON STATE
        // ============================================================
        [DllImport("user32.dll")]
        private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);

        [DllImport("user32.dll", CharSet = CharSet.Auto)]
        private static extern uint RegisterWindowMessage(string lpString);

        private static readonly uint WM_TASKBARCREATED = RegisterWindowMessage("TaskbarCreated");

        // Task View lives in explorer.exe, so only listen to that process for show/hide/cloak events.
        private static void HookTaskViewEvents()
        {
            if (_showHideHook != IntPtr.Zero) UnhookWinEvent(_showHideHook);
            if (_cloakHook != IntPtr.Zero) UnhookWinEvent(_cloakHook);

            uint pid = 0; // 0 = all processes (fallback if the taskbar is not found)
            IntPtr tray = FindWindow("Shell_TrayWnd", null);
            if (tray != IntPtr.Zero) GetWindowThreadProcessId(tray, out pid);

            _showHideHook = SetWinEventHook(EVENT_OBJECT_SHOW, EVENT_OBJECT_HIDE,
                IntPtr.Zero, _winEventDelegate, pid, 0, WINEVENT_OUTOFCONTEXT);
            _cloakHook = SetWinEventHook(EVENT_OBJECT_CLOAKED, EVENT_OBJECT_UNCLOAKED,
                IntPtr.Zero, _winEventDelegate, pid, 0, WINEVENT_OUTOFCONTEXT);
        }

        private static readonly int INPUT_SIZE = Marshal.SizeOf(typeof(INPUT));
        private static readonly uint RAWINPUTHEADER_SIZE = (uint)Marshal.SizeOf(typeof(RAWINPUTHEADER));
        private static readonly uint RAWINPUTDEVICE_SIZE = (uint)Marshal.SizeOf(typeof(RAWINPUTDEVICE));
        private static readonly int WINDOWPLACEMENT_SIZE = Marshal.SizeOf(typeof(WINDOWPLACEMENT));

        private static readonly StringBuilder _classBuf = new StringBuilder(64);
        private static readonly StringBuilder _titleBuf = new StringBuilder(64);

        private static IntPtr _mouseHookHandle = IntPtr.Zero;
        private static LowLevelHookProc _mouseHookDelegate;

        private static IntPtr _keyboardHookHandle = IntPtr.Zero;
        private static LowLevelHookProc _keyboardHookDelegate;

        private static IntPtr _minimizeHook = IntPtr.Zero;
        private static IntPtr _foregroundHook = IntPtr.Zero;
        private static IntPtr _showHideHook = IntPtr.Zero;
        private static IntPtr _cloakHook = IntPtr.Zero;
        private static WinEventDelegate _winEventDelegate;

        private static IntPtr _taskViewHwnd = IntPtr.Zero;
        private static bool _isTaskViewOpen = false;
        private static IntPtr _foregroundRoot = IntPtr.Zero;
        private static bool _foregroundIsExplorer = false;

        private static int _screenW;
        private static int _screenH;

        private static bool _topLeftArmed = true;
        private static long _lastTriggerTick = 0;

        private static int _scrollAccum = 0;
        private static long _lastWheelTick = 0;
        private static long _lastScrollSwitchTick = 0;

        // File Explorer Swipe State (Shared Cooldown + Dual-Engine Tracking)
        private static int _explorerSwipeAccum = 0;
        private static long _lastExplorerWheelTick = 0;
        private static long _lastExplorerNavTick = 0;
        private static long _lastRawTouchpadTick = 0;
        private static bool _rawTouchpadRegistered = false;

        private static bool _f1Down = false;
        private static bool _f9Down = false;
        private static bool _f10Down = false;

        private static readonly Stopwatch _Clock = Stopwatch.StartNew();

        // Pre-built static INPUT[] sequences & cached delegates (zero per-trigger allocations)
        private static INPUT[] _inpAltTab;
        private static INPUT[] _inpDesktopLeft;
        private static INPUT[] _inpDesktopRight;
        private static INPUT[] _inpTaskView;
        private static INPUT[] _inpWindowSwitcher;
        private static INPUT[] _inpVolLeftDown;
        private static INPUT[] _inpVolLeftUp;
        private static INPUT[] _inpVolRightDown;
        private static INPUT[] _inpVolRightUp;
        private static INPUT[] _inpReleaseModifiers;

        private static readonly Action _actionAltTab = TriggerQuickAltTabAsync;
        private static readonly Action _actionDesktopLeft = TriggerDesktopLeftAsync;
        private static readonly Action _actionDesktopRight = TriggerDesktopRightAsync;

        private static readonly WaitCallback _wcAltTab = SendAltTabWork;
        private static readonly WaitCallback _wcDesktopLeft = SendDesktopLeftWork;
        private static readonly WaitCallback _wcDesktopRight = SendDesktopRightWork;
        private static readonly WaitCallback _wcTaskView = SendTaskViewWork;
        private static readonly WaitCallback _wcWindowSwitcher = SendWindowSwitcherWork;

        private static NotifyIcon _TrayIcon;
        private static IntPtr _customTrayIconHandle = IntPtr.Zero;
        private static MenuItem _menuTopLeftEnabled;
        private static MenuItem _menuTaskView;
        private static MenuItem _menuAltTabPopup;
        private static MenuItem _menuScrollDesktops;
        private static MenuItem _menuExplorerSwipe;
        private static MenuItem _menuExplorerSwipeAnim;
        private static MenuItem _menuF1AltTab;
        private static MenuItem _menuF9F10Desktop;
        private static MenuItem _menuVolArrows;

        private static SystemEventListenerWindow _listenerWindow;

        // ============================================================
        // 4. PRECISION TOUCHPAD RAW INPUT ENGINE STATE (ZERO-ALLOC)
        // ============================================================
        private sealed class TouchpadDeviceCache
        {
            public IntPtr PreparsedData;
            public ushort[] LinkCollections;
            public bool HasButtonCaps;
            public bool HasContactCount;
            public int SwipeThresholdX;
            public int SwipeResetReverseX;
        }

        private struct TrackedFinger
        {
            public bool Active;
            public int ContactId;
            public int StartX;
            public int StartY;
            public int CurX;
            public int CurY;
            public long LastSeenMs;
        }

        private static readonly Dictionary<IntPtr, TouchpadDeviceCache> _DeviceCache =
            new Dictionary<IntPtr, TouchpadDeviceCache>();
        private static IntPtr _rawInputBuffer = IntPtr.Zero;
        private static uint _rawInputBufferSize = 0;
        private static readonly ushort[] _usageScratch = new ushort[16];

        private const int MAX_TRACKED_FINGERS = 6;
        private static readonly TrackedFinger[] _fingers = new TrackedFinger[MAX_TRACKED_FINGERS];
        private static int _activeFingerCount = 0;
        private static IntPtr _sessionExplorerHwnd = IntPtr.Zero;
        private static bool _twoFingerLocked = false;
        private static bool _gestureDisqualified = false;
        private static bool _gestureFiredInSession = false;
        private static int _firedDirection = 0; // +1 = Right (Back), -1 = Left (Forward)

        // ============================================================
        // 5. ENTRY POINT & PERSISTENCE
        // ============================================================
        [STAThread]
        private static void Main(string[] args)
        {
            EnablePhysicalDpiAwareness();
            UpdateScreenMetrics();
            RebuildStaticInputs();
            LoadPreferences();

            if (args != null && args.Length > 0 &&
                (string.Equals(args[0], "--verify", StringComparison.OrdinalIgnoreCase) ||
                 string.Equals(args[0], "/verify", StringComparison.OrdinalIgnoreCase)))
            {
                RefreshWindowStateCaches();
                RunVerificationDiagnostics();
                return;
            }

            bool createdNew;
            using (Mutex singleInstanceMutex = new Mutex(true, @"Local\Win11HotCornersDaemon_TopLeftOnly", out createdNew))
            {
                if (!createdNew)
                {
                    return;
                }

                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);

                Process.GetCurrentProcess().PriorityClass = ProcessPriorityClass.AboveNormal;
                Thread.CurrentThread.Priority = ThreadPriority.Highest;
                DisableProcessPowerThrottling();

                // Ensure any previously trapped modifier keys & minimized Task Switching window are healed on startup
                ReleaseStuckModifiers();
                RepairTaskSwitchingIfMinimized(false);

                // Install Low-Level Mouse Hook (Corner Touch + Task View Scroll + Explorer HWheel Fallback)
                _mouseHookDelegate = MouseHookCallback;
                _keyboardHookDelegate = KeyboardHookCallback;
                using (Process curProcess = Process.GetCurrentProcess())
                using (ProcessModule curModule = curProcess.MainModule)
                {
                    IntPtr hMod = GetModuleHandle(curModule.ModuleName);
                    _mouseHookHandle = SetWindowsHookEx(WH_MOUSE_LL, _mouseHookDelegate, hMod, 0);
                }

                // Install Keyboard Hook if any keyboard shortcut toggle is active
                SyncKeyboardHook();

                // Install Zero-CPU WinEvent guards (Task Switching guard + cached Task View / Explorer foreground state)
                _winEventDelegate = OnWinEvent;
                _minimizeHook = SetWinEventHook(EVENT_SYSTEM_MINIMIZESTART, EVENT_SYSTEM_MINIMIZESTART,
                    IntPtr.Zero, _winEventDelegate, 0, 0, WINEVENT_OUTOFCONTEXT);
                _foregroundHook = SetWinEventHook(EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND,
                    IntPtr.Zero, _winEventDelegate, 0, 0, WINEVENT_OUTOFCONTEXT);
                HookTaskViewEvents();

                RefreshWindowStateCaches();
                InitializeTrayIcon();

                SystemEventListenerWindow listener = new SystemEventListenerWindow();
                IntPtr ensureHandle = listener.Handle;

                Application.ApplicationExit += OnApplicationExit;
                Application.Run(listener);
            }
        }

        private static void EnablePhysicalDpiAwareness()
        {
            try
            {
                if (!SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2))
                {
                    SetProcessDPIAware();
                }
            }
            catch
            {
                SetProcessDPIAware();
            }
        }

        private static void DisableProcessPowerThrottling()
        {
            try
            {
                PROCESS_POWER_THROTTLING_STATE state = new PROCESS_POWER_THROTTLING_STATE
                {
                    Version = PROCESS_POWER_THROTTLING_CURRENT_VERSION,
                    ControlMask = PROCESS_POWER_THROTTLING_EXECUTION_SPEED | PROCESS_POWER_THROTTLING_IGNORE_TIMER_RESOLUTION,
                    StateMask = 0
                };
                SetProcessInformation(GetCurrentProcess(), ProcessPowerThrottling, ref state, Marshal.SizeOf(typeof(PROCESS_POWER_THROTTLING_STATE)));
            }
            catch
            {
            }
        }

        private static void TrimIdleWorkingSet()
        {
            try
            {
                SetProcessWorkingSetSize(GetCurrentProcess(), (IntPtr)(-1), (IntPtr)(-1));
            }
            catch
            {
            }
        }

        internal static void UpdateScreenMetrics()
        {
            _screenW = GetSystemMetrics(SM_CXSCREEN);
            _screenH = GetSystemMetrics(SM_CYSCREEN);
        }

        private static bool ReadBoolPref(RegistryKey key, string name, bool defaultVal)
        {
            object val = key.GetValue(name);
            return (val is int) ? ((int)val != 0) : defaultVal;
        }

        private static void LoadPreferences()
        {
            try
            {
                using (RegistryKey key = Registry.CurrentUser.OpenSubKey(REG_KEY_PATH))
                {
                    if (key == null) return;

                    object actionVal = key.GetValue(REG_VAL_ACTION);
                    if (actionVal is int && Enum.IsDefined(typeof(CornerAction), (int)actionVal))
                    {
                        _topLeftAction = (CornerAction)(int)actionVal;
                    }

                    _enableTopLeft = ReadBoolPref(key, REG_VAL_TOPLEFT_ON, true);
                    _enableTaskViewScroll = ReadBoolPref(key, REG_VAL_SCROLL_ON, true);
                    _enableExplorerSwipe = ReadBoolPref(key, REG_VAL_EXPLORER_SWIPE_ON, true);
                    _enableExplorerSwipeAnim = ReadBoolPref(key, REG_VAL_EXPLORER_SWIPE_ANIM, true);
                    _enableF1AltTab = ReadBoolPref(key, REG_VAL_F1_ALTTAB, true);
                    _enableF9F10Desktop = ReadBoolPref(key, REG_VAL_F9F10_VD, true);
                    _enableVolArrows = ReadBoolPref(key, REG_VAL_VOL_ARROWS, false);
                }
            }
            catch
            {
            }
        }

        private static void SaveIntPref(string name, int value)
        {
            try
            {
                using (RegistryKey key = Registry.CurrentUser.CreateSubKey(REG_KEY_PATH))
                {
                    if (key != null)
                    {
                        key.SetValue(name, value, RegistryValueKind.DWord);
                    }
                }
            }
            catch
            {
            }
        }

        private static void SyncKeyboardHook()
        {
            bool needHook = _enableF1AltTab || _enableF9F10Desktop || _enableVolArrows;
            if (needHook && _keyboardHookHandle == IntPtr.Zero)
            {
                using (Process curProcess = Process.GetCurrentProcess())
                using (ProcessModule curModule = curProcess.MainModule)
                {
                    _keyboardHookHandle = SetWindowsHookEx(
                        WH_KEYBOARD_LL, _keyboardHookDelegate, GetModuleHandle(curModule.ModuleName), 0);
                }
            }
            else if (!needHook && _keyboardHookHandle != IntPtr.Zero)
            {
                UnhookWindowsHookEx(_keyboardHookHandle);
                _keyboardHookHandle = IntPtr.Zero;
                _f1Down = false;
                _f9Down = false;
                _f10Down = false;
            }
        }

        // ============================================================
        // 6. SELF-HEALING 'TASK SWITCHING' GUARD & CACHED WINDOW STATE
        // ============================================================
        private static bool SbEquals(StringBuilder sb, string expected)
        {
            int len = expected.Length;
            if (sb.Length != len) return false;
            for (int i = 0; i < len; i++)
            {
                if (sb[i] != expected[i]) return false;
            }
            return true;
        }

        private static bool IsWindowCloaked(IntPtr hwnd)
        {
            int cloaked = 0;
            return DwmGetWindowAttribute(hwnd, DWMWA_CLOAK, out cloaked, sizeof(int)) == 0 && cloaked != 0;
        }

        private static void RefreshWindowStateCaches()
        {
            IntPtr hTV = FindWindow("XamlExplorerHostIslandWindow", "Task View");
            _taskViewHwnd = hTV;
            _isTaskViewOpen = (hTV != IntPtr.Zero && IsWindowVisible(hTV) && !IsWindowCloaked(hTV));

            UpdateForegroundCache(GetForegroundWindow());
        }

        private static void UpdateForegroundCache(IntPtr fg)
        {
            if (fg == IntPtr.Zero)
            {
                _foregroundRoot = IntPtr.Zero;
                _foregroundIsExplorer = false;
                return;
            }

            IntPtr fgRoot = GetAncestor(fg, GA_ROOT);
            if (fgRoot == IntPtr.Zero) fgRoot = fg;
            _foregroundRoot = fgRoot;
            _foregroundIsExplorer = IsExplorerCabinetWindow(fgRoot) ||
                FindWindowEx(fgRoot, IntPtr.Zero, "ShellTabWindowClass", null) != IntPtr.Zero;
        }

        private static void RefreshTaskViewState()
        {
            if (_taskViewHwnd != IntPtr.Zero)
            {
                _isTaskViewOpen = IsWindowVisible(_taskViewHwnd) && !IsWindowCloaked(_taskViewHwnd);
            }
            else
            {
                _isTaskViewOpen = false;
            }
        }

        private static void OnWinEvent(
            IntPtr hWinEventHook, uint eventType, IntPtr hwnd, int idObject, int idChild, uint dwEventThread, uint dwmsEventTime)
        {
            if (hwnd == IntPtr.Zero || idObject != 0 || idChild != 0)
            {
                return;
            }

            if (eventType == EVENT_SYSTEM_FOREGROUND)
            {
                if (IsIslandWindowWithTitle(hwnd, "Task Switching") && IsIconic(hwnd))
                {
                    RepairTaskSwitchingHwnd(hwnd, true);
                }

                UpdateForegroundCache(hwnd);

                if (IsIslandWindowWithTitle(hwnd, "Task View"))
                {
                    _taskViewHwnd = hwnd;
                    _isTaskViewOpen = true;
                }
                else if (_isTaskViewOpen)
                {
                    RefreshTaskViewState();
                }
                return;
            }

            if (eventType == EVENT_SYSTEM_MINIMIZESTART)
            {
                if (IsIslandWindowWithTitle(hwnd, "Task Switching") && IsIconic(hwnd))
                {
                    RepairTaskSwitchingHwnd(hwnd, false);
                }
                return;
            }

            if (eventType == EVENT_OBJECT_HIDE || eventType == EVENT_OBJECT_CLOAKED)
            {
                if (hwnd == _taskViewHwnd)
                {
                    _isTaskViewOpen = false;
                }
                return;
            }

            if (eventType == EVENT_OBJECT_SHOW || eventType == EVENT_OBJECT_UNCLOAKED)
            {
                if (hwnd == _taskViewHwnd)
                {
                    _isTaskViewOpen = IsWindowVisible(hwnd) && !IsWindowCloaked(hwnd);
                }
                else if (IsIslandWindowWithTitle(hwnd, "Task View"))
                {
                    _taskViewHwnd = hwnd;
                    _isTaskViewOpen = IsWindowVisible(hwnd) && !IsWindowCloaked(hwnd);
                }
            }
        }

        private static bool IsIslandWindowWithTitle(IntPtr hwnd, string expectedTitle)
        {
            _classBuf.Clear();
            if (GetClassName(hwnd, _classBuf, _classBuf.Capacity) != 28 ||
                !SbEquals(_classBuf, "XamlExplorerHostIslandWindow"))
            {
                return false;
            }

            _titleBuf.Clear();
            GetWindowText(hwnd, _titleBuf, _titleBuf.Capacity);
            return SbEquals(_titleBuf, expectedTitle);
        }

        internal static void RepairTaskSwitchingIfMinimized(bool keepVisible)
        {
            IntPtr hTaskSwitching = FindWindow("XamlExplorerHostIslandWindow", "Task Switching");
            if (hTaskSwitching != IntPtr.Zero && IsIconic(hTaskSwitching))
            {
                RepairTaskSwitchingHwnd(hTaskSwitching, keepVisible);
            }
        }

        private static void RepairTaskSwitchingHwnd(IntPtr hTaskSwitching, bool keepVisible)
        {
            try
            {
                if (!keepVisible)
                {
                    int cloak = 1;
                    DwmSetWindowAttribute(hTaskSwitching, DWMWA_CLOAK, ref cloak, sizeof(int));
                    ShowWindow(hTaskSwitching, SW_SHOWNOACTIVATE);
                    ShowWindow(hTaskSwitching, SW_HIDE);
                }
                else
                {
                    ShowWindow(hTaskSwitching, SW_SHOWNOACTIVATE);
                }
            }
            catch
            {
            }
        }

        // ============================================================
        // 7. FILE EXPLORER TARGET RESOLUTION (XAML-ISLAND AWARE) & DISPATCH
        // ============================================================
        private static bool IsExplorerCabinetWindow(IntPtr hwnd)
        {
            if (hwnd == IntPtr.Zero) return false;

            _classBuf.Clear();
            if (GetClassName(hwnd, _classBuf, _classBuf.Capacity) != 13) return false;

            return SbEquals(_classBuf, "CabinetWClass") ||
                   SbEquals(_classBuf, "ExploreWClass");
        }

        private static IntPtr GetExplorerWindowTarget(POINT pt)
        {
            // Fast path: cursor is directly over the cached foreground Explorer root window
            // (immune to taskbar/popup overlap because GA_ROOT must match _foregroundRoot).
            IntPtr hwndHit = WindowFromPoint(pt);
            if (hwndHit != IntPtr.Zero)
            {
                IntPtr root = GetAncestor(hwndHit, GA_ROOT);
                if (_foregroundIsExplorer && root != IntPtr.Zero && root == _foregroundRoot)
                {
                    return root;
                }

                if (IsExplorerCabinetWindow(root)) return root;

                // Never trigger Explorer navigation if cursor is directly over the Taskbar or Task View
                if (root != IntPtr.Zero)
                {
                    _classBuf.Clear();
                    if (GetClassName(root, _classBuf, _classBuf.Capacity) > 0)
                    {
                        if (SbEquals(_classBuf, "Shell_TrayWnd") ||
                            SbEquals(_classBuf, "Shell_SecondaryTrayWnd") ||
                            SbEquals(_classBuf, "XamlExplorerHostIslandWindow"))
                        {
                            return IntPtr.Zero;
                        }
                    }
                }

                IntPtr rootOwner = GetAncestor(hwndHit, GA_ROOTOWNER);
                if (IsExplorerCabinetWindow(rootOwner)) return rootOwner;

                IntPtr curr = hwndHit;
                for (int i = 0; i < 14 && curr != IntPtr.Zero; i++)
                {
                    if (IsExplorerCabinetWindow(curr)) return curr;
                    curr = GetParent(curr);
                }

                if (root != IntPtr.Zero && FindWindowEx(root, IntPtr.Zero, "ShellTabWindowClass", null) != IntPtr.Zero)
                {
                    return root;
                }
            }

            // Fallback: check cached foreground Explorer bounding rectangle (handles XAML Island hit-test gaps).
            if (_foregroundIsExplorer && _foregroundRoot != IntPtr.Zero)
            {
                RECT r;
                if (GetWindowRect(_foregroundRoot, out r) &&
                    pt.X >= r.Left && pt.X <= r.Right &&
                    pt.Y >= r.Top && pt.Y <= r.Bottom)
                {
                    return _foregroundRoot;
                }
            }

            return IntPtr.Zero;
        }

        private static void NavigateExplorerHistoryAsync(IntPtr targetHwnd, bool goForward, long nowMs)
        {
            if (targetHwnd == IntPtr.Zero) return;
            if ((nowMs - _lastExplorerNavTick) < EXPLORER_NAV_COOLDOWN_MS) return;

            _lastExplorerNavTick = nowMs;
            int cmd = goForward ? APPCOMMAND_BROWSER_FORWARD : APPCOMMAND_BROWSER_BACKWARD;
            PostMessage(targetHwnd, (uint)WM_APPCOMMAND, targetHwnd, (IntPtr)(cmd << 16));

            // Trigger Chrome-style visual swipe indicator
            if (_enableExplorerSwipeAnim)
            {
                SwipeIndicatorOverlay.Show(targetHwnd, goForward);
            }
        }

        // ============================================================
        // 8. CHROME-STYLE FLOATING VISUAL SWIPE INDICATOR (CACHED DIB OVERLAY)
        // ============================================================
        private sealed class SwipeIndicatorForm : Form
        {
            public SwipeIndicatorForm()
            {
                FormBorderStyle = FormBorderStyle.None;
                ShowInTaskbar = false;
                StartPosition = FormStartPosition.Manual;
                TopMost = true;
                Size = new Size(80, 80);
            }

            protected override CreateParams CreateParams
            {
                get
                {
                    CreateParams cp = base.CreateParams;
                    cp.ExStyle |= (WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE);
                    return cp;
                }
            }

            protected override bool ShowWithoutActivation
            {
                get { return true; }
            }
        }

        private static class SwipeIndicatorOverlay
        {
            private sealed class DibSurface : IDisposable
            {
                public readonly int Size;
                public readonly IntPtr MemDC;
                private IntPtr _hBmp;
                private IntPtr _oldBmp;
                public readonly Bitmap Bitmap;
                public readonly Graphics Graphics;

                public DibSurface(int size)
                {
                    Size = size;
                    MemDC = CreateCompatibleDC(IntPtr.Zero);

                    BITMAPINFO bmi = new BITMAPINFO();
                    bmi.bmiHeader.biSize = (uint)Marshal.SizeOf(typeof(BITMAPINFOHEADER));
                    bmi.bmiHeader.biWidth = size;
                    bmi.bmiHeader.biHeight = -size; // Top-down DIB matches GDI+ scanline order
                    bmi.bmiHeader.biPlanes = 1;
                    bmi.bmiHeader.biBitCount = 32;
                    bmi.bmiHeader.biCompression = BI_RGB;

                    IntPtr bits;
                    _hBmp = CreateDIBSection(MemDC, ref bmi, DIB_RGB_COLORS, out bits, IntPtr.Zero, 0);
                    _oldBmp = SelectObject(MemDC, _hBmp);

                    Bitmap = new Bitmap(size, size, size * 4, PixelFormat.Format32bppPArgb, bits);
                    Graphics = Graphics.FromImage(Bitmap);
                    Graphics.SmoothingMode = SmoothingMode.AntiAlias;
                    Graphics.PixelOffsetMode = PixelOffsetMode.HighQuality;
                }

                public void Dispose()
                {
                    Graphics.Dispose();
                    Bitmap.Dispose();
                    if (MemDC != IntPtr.Zero)
                    {
                        if (_oldBmp != IntPtr.Zero)
                        {
                            SelectObject(MemDC, _oldBmp);
                            _oldBmp = IntPtr.Zero;
                        }
                        if (_hBmp != IntPtr.Zero)
                        {
                            DeleteObject(_hBmp);
                            _hBmp = IntPtr.Zero;
                        }
                        DeleteDC(MemDC);
                    }
                }
            }

            private static SwipeIndicatorForm _form;
            private static System.Windows.Forms.Timer _timer;
            private static readonly Stopwatch _animStopwatch = new Stopwatch();

            private static DibSurface _backStatic;
            private static DibSurface _fwdStatic;
            private static DibSurface _animScratch;

            private static readonly SolidBrush _outerBrush = new SolidBrush(Color.FromArgb(110, 15, 29, 56));
            private static readonly SolidBrush _innerBrush = new SolidBrush(Color.FromArgb(255, 26, 115, 232));
            private static readonly Pen _arrowPen = CreateArrowPen();
            private static readonly PointF[] _arrowPts = new PointF[3];

            private static bool _goForward;
            private static int _startX;
            private static int _endX;
            private static int _targetY;
            private static int _badgeSize = 80;
            private static int _currentDpi = 96;
            private static bool _timerPeriodRaised = false;
            private static IntPtr _pendingTargetHwnd = IntPtr.Zero;
            private static bool _pendingGoForward = false;
            private static readonly Action _triggerPendingDelegate = TriggerPendingAnimation;

            private const int BASE_BADGE_DIP = 80;
            private const float TOTAL_ANIM_MS = 320f;

            public static int BadgeSize { get { return _badgeSize; } }
            public static int CurrentDpi { get { return _currentDpi; } }

            private static Pen CreateArrowPen()
            {
                Pen pen = new Pen(Color.White, 2.8f);
                pen.StartCap = LineCap.Round;
                pen.EndCap = LineCap.Round;
                pen.LineJoin = LineJoin.Round;
                return pen;
            }

            private static int QueryDpi(IntPtr hwnd)
            {
                try
                {
                    if (hwnd != IntPtr.Zero)
                    {
                        uint dpi = GetDpiForWindow(hwnd);
                        if (dpi >= 72 && dpi <= 480) return (int)dpi;
                    }
                }
                catch
                {
                }
                return 96;
            }

            public static void Initialize()
            {
                try
                {
                    if (_form == null)
                    {
                        _form = new SwipeIndicatorForm();
                        IntPtr handle = _form.Handle; // Ensure window handle is created
                        ShowWindow(handle, SW_HIDE);

                        _timer = new System.Windows.Forms.Timer { Interval = 7 }; // ~144 Hz while active
                        _timer.Tick += OnTimerTick;
                    }
                    RefreshDpiResources();
                }
                catch
                {
                }
            }

            public static void RefreshDpiResources()
            {
                if (_form == null || _form.IsDisposed) return;

                int dpi = QueryDpi(_form.Handle);
                int newSize = (BASE_BADGE_DIP * dpi + 48) / 96;
                if (newSize < 48) newSize = 48;

                if (_backStatic != null && _currentDpi == dpi && _badgeSize == newSize)
                {
                    return;
                }

                DisposeSurfaces();
                _currentDpi = dpi;
                _badgeSize = newSize;
                _form.Size = new Size(newSize, newSize);

                _backStatic = new DibSurface(newSize);
                DrawBadge(_backStatic.Graphics, newSize, 1.0f, false);

                _fwdStatic = new DibSurface(newSize);
                DrawBadge(_fwdStatic.Graphics, newSize, 1.0f, true);

                _animScratch = new DibSurface(newSize);
            }

            private static void DisposeSurfaces()
            {
                if (_backStatic != null) { _backStatic.Dispose(); _backStatic = null; }
                if (_fwdStatic != null) { _fwdStatic.Dispose(); _fwdStatic = null; }
                if (_animScratch != null) { _animScratch.Dispose(); _animScratch = null; }
            }

            private static void SetHighResTimer(bool enable)
            {
                if (enable && !_timerPeriodRaised)
                {
                    timeBeginPeriod(1);
                    _timerPeriodRaised = true;
                }
                else if (!enable && _timerPeriodRaised)
                {
                    timeEndPeriod(1);
                    _timerPeriodRaised = false;
                }
            }

            public static void Show(IntPtr targetHwnd, bool goForward)
            {
                if (_listenerWindow == null || !_listenerWindow.IsHandleCreated || _form == null)
                {
                    return;
                }

                try
                {
                    if (!_listenerWindow.InvokeRequired)
                    {
                        TriggerAnimation(targetHwnd, goForward);
                    }
                    else
                    {
                        _pendingTargetHwnd = targetHwnd;
                        _pendingGoForward = goForward;
                        _listenerWindow.BeginInvoke(_triggerPendingDelegate);
                    }
                }
                catch
                {
                }
            }

            private static void TriggerPendingAnimation()
            {
                TriggerAnimation(_pendingTargetHwnd, _pendingGoForward);
            }

            private static void TriggerAnimation(IntPtr targetHwnd, bool goForward)
            {
                if (_form == null || _form.IsDisposed || _backStatic == null || _fwdStatic == null || _animScratch == null)
                {
                    return;
                }

                int targetDpi = QueryDpi(targetHwnd);
                if (targetDpi != _currentDpi)
                {
                    int newSize = (BASE_BADGE_DIP * targetDpi + 48) / 96;
                    if (newSize < 48) newSize = 48;
                    if (newSize != _badgeSize)
                    {
                        DisposeSurfaces();
                        _currentDpi = targetDpi;
                        _badgeSize = newSize;
                        _form.Size = new Size(newSize, newSize);
                        _backStatic = new DibSurface(newSize);
                        DrawBadge(_backStatic.Graphics, newSize, 1.0f, false);
                        _fwdStatic = new DibSurface(newSize);
                        DrawBadge(_fwdStatic.Graphics, newSize, 1.0f, true);
                        _animScratch = new DibSurface(newSize);
                    }
                }

                RECT r;
                if (!GetWindowRect(targetHwnd, out r) || (r.Right - r.Left) < 100 || (r.Bottom - r.Top) < 100)
                {
                    r = new RECT { Left = 0, Top = 0, Right = _screenW, Bottom = _screenH };
                }

                _goForward = goForward;
                int size = _badgeSize;
                int marginY = (70 * _currentDpi + 48) / 96;
                int offsetStart = (10 * _currentDpi + 48) / 96;
                int offsetEnd = (32 * _currentDpi + 48) / 96;

                POINT cursor;
                if (GetCursorPos(out cursor) && cursor.Y >= r.Top && cursor.Y <= r.Bottom)
                {
                    _targetY = Math.Max(r.Top + marginY, Math.Min(r.Bottom - marginY - size, cursor.Y - size / 2));
                }
                else
                {
                    _targetY = (r.Top + r.Bottom) / 2 - size / 2;
                }

                if (!goForward)
                {
                    _startX = r.Left + offsetStart;
                    _endX = r.Left + offsetEnd;
                }
                else
                {
                    _startX = r.Right - offsetStart - size;
                    _endX = r.Right - offsetEnd - size;
                }

                _animStopwatch.Reset();
                _animStopwatch.Start();

                ShowWindow(_form.Handle, SW_SHOWNOACTIVATE);
                _timer.Stop();
                _timer.Start();

                // Render immediate first frame
                OnTimerTick(null, null);
            }

            private static void OnTimerTick(object sender, EventArgs e)
            {
                if (_form == null || _form.IsDisposed) return;

                double elapsedMs = (_animStopwatch.ElapsedTicks * 1000.0) / Stopwatch.Frequency;
                float t = (float)(elapsedMs / TOTAL_ANIM_MS);

                if (t >= 1.0f)
                {
                    _timer.Stop();
                    _animStopwatch.Stop();
                    SetHighResTimer(false);
                    ShowWindow(_form.Handle, SW_HIDE);
                    return;
                }

                float alpha;
                float curX;
                DibSurface surface;

                // Phase 1: Snappy Pop In & Expand (0..105ms) — draw into persistent scratch DIBSection
                if (t <= 0.33f)
                {
                    float p = t / 0.33f;
                    float ease = (float)Math.Sin(p * (Math.PI / 2.0));
                    float scale = 0.5f + 0.55f * ease; // 0.5 -> 1.05
                    alpha = ease;
                    curX = _startX + (_endX - _startX) * ease;

                    DrawBadge(_animScratch.Graphics, _badgeSize, scale, _goForward);
                    surface = _animScratch;
                }
                // Phase 2: Settle & Confirmation Hold (105..185ms) — zero pixel drawing, reuse static badge
                else if (t <= 0.58f)
                {
                    alpha = 1.0f;
                    curX = _endX;
                    surface = _goForward ? _fwdStatic : _backStatic;
                }
                // Phase 3: Fade Out & Gentle Drift (185..320ms) — zero pixel drawing, hardware alpha blend
                else
                {
                    float p = (t - 0.58f) / 0.42f;
                    float driftPx = (10f * _currentDpi) / 96f;
                    alpha = 1.0f - p;
                    curX = _endX + (_goForward ? -driftPx : driftPx) * p;
                    surface = _goForward ? _fwdStatic : _backStatic;
                }

                int constAlpha = (int)(255f * alpha + 0.5f);
                if (constAlpha <= 2)
                {
                    return;
                }
                if (constAlpha > 255) constAlpha = 255;

                POINT ptDst = new POINT { X = (int)curX, Y = _targetY };
                SIZE sz = new SIZE(_badgeSize, _badgeSize);
                POINT ptSrc = new POINT { X = 0, Y = 0 };
                BLENDFUNCTION blend = new BLENDFUNCTION
                {
                    BlendOp = AC_SRC_OVER,
                    BlendFlags = 0,
                    SourceConstantAlpha = (byte)constAlpha,
                    AlphaFormat = AC_SRC_ALPHA
                };

                UpdateLayeredWindow(_form.Handle, IntPtr.Zero, ref ptDst, ref sz, surface.MemDC, ref ptSrc, 0, ref blend, ULW_ALPHA);
            }

            private static void DrawBadge(Graphics g, int size, float scale, bool goForward)
            {
                g.Clear(Color.Transparent);

                float dpiScale = size / (float)BASE_BADGE_DIP;
                float s = scale * dpiScale;
                float cx = size * 0.5f;
                float cy = size * 0.5f;

                // 1. Outer subtle dark translucent halo
                float outerRadius = 31f * s;
                g.FillEllipse(_outerBrush, cx - outerRadius, cy - outerRadius, outerRadius * 2f, outerRadius * 2f);

                // 2. Inner vibrant Chrome blue circle (#1A73E8)
                float innerRadius = 21f * s;
                g.FillEllipse(_innerBrush, cx - innerRadius, cy - innerRadius, innerRadius * 2f, innerRadius * 2f);

                // 3. Crisp white chevron arrow (< for Back, > for Forward)
                _arrowPen.Width = 2.8f * s;
                float arrowOffset = 3.2f * s;
                float arrowHeight = 6.8f * s;

                if (!goForward) // Back: <
                {
                    _arrowPts[0] = new PointF(cx + arrowOffset * 0.7f, cy - arrowHeight);
                    _arrowPts[1] = new PointF(cx - arrowOffset, cy);
                    _arrowPts[2] = new PointF(cx + arrowOffset * 0.7f, cy + arrowHeight);
                }
                else // Forward: >
                {
                    _arrowPts[0] = new PointF(cx - arrowOffset * 0.7f, cy - arrowHeight);
                    _arrowPts[1] = new PointF(cx + arrowOffset, cy);
                    _arrowPts[2] = new PointF(cx - arrowOffset * 0.7f, cy + arrowHeight);
                }
                g.DrawLines(_arrowPen, _arrowPts);
            }

            public static void Dispose()
            {
                try
                {
                    SetHighResTimer(false);
                    if (_timer != null)
                    {
                        _timer.Stop();
                        _timer.Dispose();
                        _timer = null;
                    }
                    DisposeSurfaces();
                    if (_form != null)
                    {
                        _form.Dispose();
                        _form = null;
                    }
                }
                catch
                {
                }
            }
        }

        // ============================================================
        // 9. ENGINE 1: RAW INPUT HID PRECISION TOUCHPAD SINK (WM_INPUT)
        // ============================================================
        internal static bool RegisterTouchpadRawInput(IntPtr hwndTarget)
        {
            try
            {
                RAWINPUTDEVICE[] rid = new RAWINPUTDEVICE[1];
                rid[0].usUsagePage = HID_USAGE_PAGE_DIGITIZER;
                rid[0].usUsage = HID_USAGE_DIGITIZER_TOUCH_PAD;
                rid[0].dwFlags = RIDEV_INPUTSINK;
                rid[0].hwndTarget = hwndTarget;

                _rawTouchpadRegistered = RegisterRawInputDevices(
                    rid, 1, RAWINPUTDEVICE_SIZE);
                return _rawTouchpadRegistered;
            }
            catch
            {
                _rawTouchpadRegistered = false;
                return false;
            }
        }

        private static TouchpadDeviceCache GetOrBuildDeviceCache(IntPtr hDevice)
        {
            TouchpadDeviceCache cache;
            if (_DeviceCache.TryGetValue(hDevice, out cache))
            {
                return cache;
            }

            uint preparsedSize = 0;
            if (GetRawInputDeviceInfo(hDevice, RIDI_PREPARSEDDATA, IntPtr.Zero, ref preparsedSize) != 0 ||
                preparsedSize == 0)
            {
                return null;
            }

            IntPtr preparsedPtr = Marshal.AllocHGlobal((int)preparsedSize);
            if (GetRawInputDeviceInfo(hDevice, RIDI_PREPARSEDDATA, preparsedPtr, ref preparsedSize) != preparsedSize)
            {
                Marshal.FreeHGlobal(preparsedPtr);
                return null;
            }

            HIDP_CAPS caps;
            if (HidP_GetCaps(preparsedPtr, out caps) != HIDP_STATUS_SUCCESS)
            {
                Marshal.FreeHGlobal(preparsedPtr);
                return null;
            }

            int logicalRangeX = 0;
            bool hasContactCount = false;
            List<ushort> collections = new List<ushort>();

            ushort numValCaps = caps.NumberInputValueCaps;
            if (numValCaps > 0)
            {
                HIDP_VALUE_CAPS[] valCaps = new HIDP_VALUE_CAPS[numValCaps];
                if (HidP_GetValueCaps(HidP_Input, valCaps, ref numValCaps, preparsedPtr) == HIDP_STATUS_SUCCESS)
                {
                    for (int i = 0; i < numValCaps; i++)
                    {
                        ushort lc = valCaps[i].LinkCollection;
                        if (lc != 0 && !collections.Contains(lc))
                        {
                            collections.Add(lc);
                        }

                        ushort uMin = valCaps[i].UsageMin;
                        ushort uMax = valCaps[i].IsRange ? valCaps[i].UsageMax : uMin;
                        if (lc == 0 &&
                            valCaps[i].UsagePage == HID_USAGE_PAGE_DIGITIZER &&
                            uMin <= HID_USAGE_DIGITIZER_CONTACT_COUNT &&
                            uMax >= HID_USAGE_DIGITIZER_CONTACT_COUNT)
                        {
                            hasContactCount = true;
                        }

                        if (valCaps[i].UsagePage == HID_USAGE_PAGE_GENERIC &&
                            uMin == HID_USAGE_GENERIC_X &&
                            valCaps[i].LogicalMax > valCaps[i].LogicalMin)
                        {
                            logicalRangeX = valCaps[i].LogicalMax - valCaps[i].LogicalMin;
                        }
                    }
                }
            }

            collections.Sort();

            // Dynamic swipe threshold: ~6% of physical touchpad width (typically ~140-210 raw units on ASUS PTP)
            int thresholdX = (logicalRangeX > 200) ? (logicalRangeX * 6) / 100 : 140;
            if (thresholdX < 75) thresholdX = 75;
            if (thresholdX > 260) thresholdX = 260;

            cache = new TouchpadDeviceCache
            {
                PreparsedData = preparsedPtr,
                LinkCollections = collections.ToArray(),
                HasButtonCaps = (caps.NumberInputButtonCaps > 0),
                HasContactCount = hasContactCount,
                SwipeThresholdX = thresholdX,
                SwipeResetReverseX = thresholdX / 2
            };

            _DeviceCache[hDevice] = cache;
            return cache;
        }

        internal static void ProcessRawTouchpadInput(IntPtr hRawInput)
        {
            if (!_enableExplorerSwipe)
            {
                return;
            }

            uint dwSize = 0;
            uint headerSize = RAWINPUTHEADER_SIZE;
            if (GetRawInputData(hRawInput, RID_INPUT, IntPtr.Zero, ref dwSize, headerSize) != 0 || dwSize == 0)
            {
                return;
            }

            if (dwSize > _rawInputBufferSize)
            {
                if (_rawInputBuffer != IntPtr.Zero)
                {
                    Marshal.FreeHGlobal(_rawInputBuffer);
                }
                _rawInputBuffer = Marshal.AllocHGlobal((int)dwSize);
                _rawInputBufferSize = dwSize;
            }

            if (GetRawInputData(hRawInput, RID_INPUT, _rawInputBuffer, ref dwSize, headerSize) != dwSize)
            {
                return;
            }

            // Zero-alloc RAWINPUTHEADER read (dwType=0, dwSize=4, hDevice=8)
            uint dwType = unchecked((uint)Marshal.ReadInt32(_rawInputBuffer, 0));
            if (dwType != RIM_TYPEHID)
            {
                return;
            }

            IntPtr hDevice = Marshal.ReadIntPtr(_rawInputBuffer, 8);

            int hidSizeOffset = (int)headerSize;
            int dwSizeHid = Marshal.ReadInt32(_rawInputBuffer, hidSizeOffset);
            int dwCount = Marshal.ReadInt32(_rawInputBuffer, hidSizeOffset + 4);
            int rawDataOffset = hidSizeOffset + 8;

            if (dwSizeHid <= 0 || dwCount <= 0 || (rawDataOffset + (dwSizeHid * dwCount)) > (int)dwSize)
            {
                return;
            }

            TouchpadDeviceCache cache = GetOrBuildDeviceCache(hDevice);
            if (cache == null || cache.LinkCollections.Length == 0)
            {
                return;
            }

            long nowMs = (_Clock.ElapsedTicks * 1000L) / Stopwatch.Frequency;
            if ((nowMs - _lastRawTouchpadTick) > TOUCH_SESSION_TIMEOUT_MS)
            {
                ResetTrackedTouchSession();
            }
            _lastRawTouchpadTick = nowMs;

            for (int r = 0; r < dwCount; r++)
            {
                IntPtr reportPtr = IntPtr.Add(_rawInputBuffer, rawDataOffset + (r * dwSizeHid));
                ParseSingleHidTouchpadReport(cache, reportPtr, (uint)dwSizeHid, nowMs);
            }
        }

        private static void ParseSingleHidTouchpadReport(
            TouchpadDeviceCache cache, IntPtr reportPtr, uint reportLen, long nowMs)
        {
            uint contactCount = 0;
            int ccStatus = HidP_GetUsageValue(
                HidP_Input, HID_USAGE_PAGE_DIGITIZER, 0, HID_USAGE_DIGITIZER_CONTACT_COUNT,
                out contactCount, cache.PreparsedData, reportPtr, reportLen);

            // Fast short-circuits for parallel-mode precision touchpads (2+ link collections)
            bool parallelTrusted = cache.HasContactCount && cache.LinkCollections.Length >= 2 && ccStatus == HIDP_STATUS_SUCCESS;
            if (parallelTrusted)
            {
                if (contactCount == 0)
                {
                    if (_activeFingerCount > 0 || _twoFingerLocked || _gestureDisqualified || _gestureFiredInSession)
                    {
                        ResetTrackedTouchSession();
                    }
                    return;
                }

                if (contactCount >= 3)
                {
                    _gestureDisqualified = true;
                    return;
                }

                if (_gestureDisqualified)
                {
                    return;
                }

                if (contactCount == 1 && !_twoFingerLocked && _activeFingerCount == 0)
                {
                    return;
                }
            }
            else if (contactCount >= 3)
            {
                _gestureDisqualified = true;
            }

            ushort[] linkCollections = cache.LinkCollections;
            for (int i = 0; i < linkCollections.Length; i++)
            {
                ushort lc = linkCollections[i];

                // Determine Tip Switch (0x42) state for this contact slot
                bool tipDown = false;
                if (cache.HasButtonCaps)
                {
                    uint usageLen = (uint)_usageScratch.Length;
                    int status = HidP_GetUsages(
                        HidP_Input, HID_USAGE_PAGE_DIGITIZER, lc,
                        _usageScratch, ref usageLen, cache.PreparsedData, reportPtr, reportLen);

                    if (status == HIDP_STATUS_SUCCESS)
                    {
                        for (int u = 0; u < (int)usageLen; u++)
                        {
                            if (_usageScratch[u] == HID_USAGE_DIGITIZER_TIP_SWITCH)
                            {
                                tipDown = true;
                                break;
                            }
                        }
                    }
                }
                else
                {
                    tipDown = (i < (int)contactCount);
                }

                uint rawCid;
                if (HidP_GetUsageValue(
                    HidP_Input, HID_USAGE_PAGE_DIGITIZER, lc, HID_USAGE_DIGITIZER_CONTACT_ID,
                    out rawCid, cache.PreparsedData, reportPtr, reportLen) != HIDP_STATUS_SUCCESS)
                {
                    continue;
                }

                uint rawX, rawY;
                bool hasX = HidP_GetUsageValue(
                    HidP_Input, HID_USAGE_PAGE_GENERIC, lc, HID_USAGE_GENERIC_X,
                    out rawX, cache.PreparsedData, reportPtr, reportLen) == HIDP_STATUS_SUCCESS;
                bool hasY = HidP_GetUsageValue(
                    HidP_Input, HID_USAGE_PAGE_GENERIC, lc, HID_USAGE_GENERIC_Y,
                    out rawY, cache.PreparsedData, reportPtr, reportLen) == HIDP_STATUS_SUCCESS;

                if (!hasX || !hasY)
                {
                    continue;
                }

                int cid = (int)rawCid;
                if (!tipDown)
                {
                    RemoveTrackedFinger(cid);
                }
                else
                {
                    UpdateOrAddTrackedFinger(cid, (int)rawX, (int)rawY, nowMs);
                }
            }

            // Expire any stale finger slot that missed its lift packet (> 110ms old)
            int activeCount = 0;
            int idx0 = -1;
            int idx1 = -1;
            for (int s = 0; s < MAX_TRACKED_FINGERS; s++)
            {
                if (_fingers[s].Active)
                {
                    if ((nowMs - _fingers[s].LastSeenMs) > 110)
                    {
                        _fingers[s].Active = false;
                        _activeFingerCount--;
                    }
                    else
                    {
                        if (idx0 == -1) idx0 = s;
                        else if (idx1 == -1) idx1 = s;
                        activeCount++;
                    }
                }
            }
            _activeFingerCount = activeCount;

            if (activeCount == 0)
            {
                ResetTrackedTouchSession();
                return;
            }

            if (activeCount >= 3)
            {
                _gestureDisqualified = true;
                return;
            }

            if (activeCount == 2 && idx0 >= 0 && idx1 >= 0)
            {
                // Lock clean start anchors at the exact instant 2 fingers are concurrently active
                if (!_twoFingerLocked)
                {
                    POINT cursorPt;
                    if (!GetCursorPos(out cursorPt))
                    {
                        _gestureDisqualified = true;
                        return;
                    }

                    IntPtr explorerHwnd = GetExplorerWindowTarget(cursorPt);
                    if (explorerHwnd == IntPtr.Zero)
                    {
                        // Non-Explorer 2-finger gesture (e.g. browser/editor scroll): skip parsing until lift
                        _gestureDisqualified = true;
                        return;
                    }

                    _sessionExplorerHwnd = explorerHwnd;
                    _twoFingerLocked = true;
                    _fingers[idx0].StartX = _fingers[idx0].CurX;
                    _fingers[idx0].StartY = _fingers[idx0].CurY;
                    _fingers[idx1].StartX = _fingers[idx1].CurX;
                    _fingers[idx1].StartY = _fingers[idx1].CurY;
                    return;
                }

                if (_gestureDisqualified)
                {
                    return;
                }

                int dx0 = _fingers[idx0].CurX - _fingers[idx0].StartX;
                int dy0 = _fingers[idx0].CurY - _fingers[idx0].StartY;
                int dx1 = _fingers[idx1].CurX - _fingers[idx1].StartX;
                int dy1 = _fingers[idx1].CurY - _fingers[idx1].StartY;

                int avgDx = (dx0 + dx1) / 2;
                int avgDy = (dy0 + dy1) / 2;
                int absDx = Math.Abs(avgDx);
                int absDy = Math.Abs(avgDy);

                // If already fired in this 2-finger stroke, allow re-arming only if user reverses direction
                if (_gestureFiredInSession)
                {
                    if ((_firedDirection > 0 && avgDx < -cache.SwipeResetReverseX) ||
                        (_firedDirection < 0 && avgDx > cache.SwipeResetReverseX))
                    {
                        _gestureFiredInSession = false;
                        _firedDirection = 0;
                        _fingers[idx0].StartX = _fingers[idx0].CurX;
                        _fingers[idx0].StartY = _fingers[idx0].CurY;
                        _fingers[idx1].StartX = _fingers[idx1].CurX;
                        _fingers[idx1].StartY = _fingers[idx1].CurY;
                    }
                    return;
                }

                // Disqualify vertical 2-finger scroll strokes early so diagonal drift at end never triggers
                if (absDy > cache.SwipeThresholdX && absDy > (absDx * 13) / 10)
                {
                    _gestureDisqualified = true;
                    return;
                }

                // Require collinear horizontal motion (reject pinch-to-zoom where dx0 and dx1 oppose)
                bool collinearX = (dx0 * dx1) >= 0;

                if (collinearX && absDx >= cache.SwipeThresholdX && absDx > (absDy * 15) / 10)
                {
                    _gestureFiredInSession = true;
                    _firedDirection = (avgDx > 0) ? 1 : -1;

                    // Re-anchor to current position in case user reverses later in same contact session
                    _fingers[idx0].StartX = _fingers[idx0].CurX;
                    _fingers[idx0].StartY = _fingers[idx0].CurY;
                    _fingers[idx1].StartX = _fingers[idx1].CurX;
                    _fingers[idx1].StartY = _fingers[idx1].CurY;

                    // Swipe Left-to-Right (avgDx > 0) -> Back (goForward = false)
                    // Swipe Right-to-Left (avgDx < 0) -> Forward (goForward = true)
                    bool goForward = (avgDx < 0);

                    IntPtr explorerHwnd = _sessionExplorerHwnd;
                    if (explorerHwnd != IntPtr.Zero)
                    {
                        NavigateExplorerHistoryAsync(explorerHwnd, goForward, nowMs);
                    }
                }
            }
            else if (activeCount == 1)
            {
                _twoFingerLocked = false;
            }
        }

        private static void UpdateOrAddTrackedFinger(int contactId, int x, int y, long nowMs)
        {
            int freeSlot = -1;
            for (int i = 0; i < MAX_TRACKED_FINGERS; i++)
            {
                if (_fingers[i].Active && _fingers[i].ContactId == contactId)
                {
                    _fingers[i].CurX = x;
                    _fingers[i].CurY = y;
                    _fingers[i].LastSeenMs = nowMs;
                    return;
                }
                if (!_fingers[i].Active && freeSlot == -1)
                {
                    freeSlot = i;
                }
            }

            if (freeSlot != -1)
            {
                _fingers[freeSlot].Active = true;
                _fingers[freeSlot].ContactId = contactId;
                _fingers[freeSlot].StartX = x;
                _fingers[freeSlot].StartY = y;
                _fingers[freeSlot].CurX = x;
                _fingers[freeSlot].CurY = y;
                _fingers[freeSlot].LastSeenMs = nowMs;
                _activeFingerCount++;
            }
        }

        private static void RemoveTrackedFinger(int contactId)
        {
            for (int i = 0; i < MAX_TRACKED_FINGERS; i++)
            {
                if (_fingers[i].Active && _fingers[i].ContactId == contactId)
                {
                    _fingers[i].Active = false;
                    if (_activeFingerCount > 0) _activeFingerCount--;
                    return;
                }
            }
        }

        private static void ResetTrackedTouchSession()
        {
            for (int i = 0; i < MAX_TRACKED_FINGERS; i++)
            {
                _fingers[i].Active = false;
            }
            _activeFingerCount = 0;
            _sessionExplorerHwnd = IntPtr.Zero;
            _twoFingerLocked = false;
            _gestureDisqualified = false;
            _gestureFiredInSession = false;
            _firedDirection = 0;
        }

        // ============================================================
        // 10. LOW-LEVEL MOUSE HOOK (Corner Touch + Task View Scroll + Engine 2 HWheel)
        // ============================================================
        private static IntPtr MouseHookCallback(int nCode, IntPtr wParam, IntPtr lParam)
        {
            if (nCode >= 0)
            {
                int msg = wParam.ToInt32();

                if (msg == WM_MOUSEMOVE && _enableTopLeft)
                {
                    // Zero-alloc MSLLHOOKSTRUCT read (pt.X=0, pt.Y=4, flags=12)
                    uint flags = unchecked((uint)Marshal.ReadInt32(lParam, 12));
                    if ((flags & LLMHF_INJECTED) != 0)
                    {
                        return CallNextHookEx(_mouseHookHandle, nCode, wParam, lParam);
                    }

                    int rawX = Marshal.ReadInt32(lParam, 0);
                    int rawY = Marshal.ReadInt32(lParam, 4);

                    int x = rawX < 0 ? 0 : (rawX >= _screenW ? _screenW - 1 : rawX);
                    int y = rawY < 0 ? 0 : (rawY >= _screenH ? _screenH - 1 : rawY);

                    if (!_topLeftArmed && (x > CORNER_W + RESET_HYSTERESIS_PX || y > CORNER_H + RESET_HYSTERESIS_PX))
                    {
                        _topLeftArmed = true;
                    }

                    // Strict Corner-Touch Trigger (X <= 4, Y <= 4)
                    if (x <= CORNER_W && y <= CORNER_H)
                    {
                        long nowMs = (_Clock.ElapsedTicks * 1000L) / Stopwatch.Frequency;
                        if (_topLeftArmed && (nowMs - _lastTriggerTick) >= TRIGGER_COOLDOWN_MS)
                        {
                            _topLeftArmed = false;
                            _lastTriggerTick = nowMs;
                            TriggerTopLeftAsync();
                        }
                    }
                }
                else if (msg == WM_MOUSEWHEEL || msg == WM_MOUSEHWHEEL)
                {
                    uint flags = unchecked((uint)Marshal.ReadInt32(lParam, 12));
                    if ((flags & LLMHF_INJECTED) == 0)
                    {
                        uint mouseData = unchecked((uint)Marshal.ReadInt32(lParam, 8));
                        short rawDelta = unchecked((short)(mouseData >> 16));
                        long nowMs = (_Clock.ElapsedTicks * 1000L) / Stopwatch.Frequency;

                        // Priority A: Task View Open -> Scroll switches Virtual Desktops (cached bool, zero syscalls)
                        if (_enableTaskViewScroll && _isTaskViewOpen)
                        {
                            if (rawDelta != 0)
                            {
                                int stepDelta = (msg == WM_MOUSEWHEEL) ? -rawDelta : rawDelta;

                                if ((nowMs - _lastWheelTick) > SCROLL_ACCUM_RESET_MS ||
                                    (_scrollAccum != 0 && Math.Sign(_scrollAccum) != Math.Sign(stepDelta)))
                                {
                                    _scrollAccum = 0;
                                }

                                _lastWheelTick = nowMs;
                                _scrollAccum += stepDelta;

                                if (Math.Abs(_scrollAccum) >= WHEEL_THRESHOLD)
                                {
                                    bool goRight = (_scrollAccum > 0);
                                    _scrollAccum = 0;

                                    if ((nowMs - _lastScrollSwitchTick) >= SCROLL_SWITCH_COOLDOWN_MS)
                                    {
                                        _lastScrollSwitchTick = nowMs;
                                        SwitchVirtualDesktopAsync(goRight);
                                    }
                                }
                            }

                            return (IntPtr)1;
                        }

                        // Priority B (Engine 2 Fallback): Horizontal Wheel in File Explorer
                        // Only runs if Raw Input Touchpad Sink didn't just handle an active touchpad stroke
                        if (msg == WM_MOUSEHWHEEL && _enableExplorerSwipe && rawDelta != 0 &&
                            (nowMs - _lastRawTouchpadTick) > 200)
                        {
                            POINT pt = new POINT { X = Marshal.ReadInt32(lParam, 0), Y = Marshal.ReadInt32(lParam, 4) };
                            IntPtr explorerHwnd = GetExplorerWindowTarget(pt);
                            if (explorerHwnd != IntPtr.Zero)
                            {
                                if ((nowMs - _lastExplorerWheelTick) > EXPLORER_SWIPE_RESET_MS ||
                                    (_explorerSwipeAccum != 0 && Math.Sign(_explorerSwipeAccum) != Math.Sign(rawDelta)))
                                {
                                    _explorerSwipeAccum = 0;
                                }

                                _lastExplorerWheelTick = nowMs;
                                _explorerSwipeAccum += rawDelta;

                                if (Math.Abs(_explorerSwipeAccum) >= EXPLORER_HWHEEL_THRESHOLD)
                                {
                                    // On Windows Precision Touchpad natural h-scroll:
                                    // Swipe Right (Left-to-Right) emits negative WM_MOUSEHWHEEL -> Back
                                    // Swipe Left (Right-to-Left) emits positive WM_MOUSEHWHEEL -> Forward
                                    bool goForward = (_explorerSwipeAccum > 0);
                                    _explorerSwipeAccum = 0;
                                    NavigateExplorerHistoryAsync(explorerHwnd, goForward, nowMs);
                                }
                            }
                        }
                    }
                }
            }

            return CallNextHookEx(_mouseHookHandle, nCode, wParam, lParam);
        }

        // ============================================================
        // 11. LOW-LEVEL KEYBOARD HOOK (F1->Alt+Tab, F9/F10->Desktop, Vol->Arrows)
        // ============================================================
        private static bool IsKeyDown(ushort vk)
        {
            return (GetAsyncKeyState(vk) & 0x8000) != 0;
        }

        private static bool IsAnyModifierDown()
        {
            return IsKeyDown(VK_CONTROL) || IsKeyDown(VK_LCONTROL) || IsKeyDown(VK_RCONTROL) ||
                   IsKeyDown(VK_MENU) || IsKeyDown(VK_LMENU) || IsKeyDown(VK_RMENU) ||
                   IsKeyDown(VK_SHIFT) || IsKeyDown(VK_LSHIFT) || IsKeyDown(VK_RSHIFT) ||
                   IsKeyDown(VK_LWIN) || IsKeyDown(VK_RWIN);
        }

        private static bool HandleTriggerOnceKey(bool isKeyDown, bool isKeyUp, ref bool isDownFlag, Action onTrigger)
        {
            if (isKeyDown)
            {
                if (!isDownFlag)
                {
                    if (IsAnyModifierDown()) return false;
                    isDownFlag = true;
                    onTrigger();
                }
                return true;
            }
            if (isKeyUp && isDownFlag)
            {
                isDownFlag = false;
                return true;
            }
            return false;
        }

        private static IntPtr KeyboardHookCallback(int nCode, IntPtr wParam, IntPtr lParam)
        {
            if (nCode >= 0)
            {
                // Zero-alloc KBDLLHOOKSTRUCT read (vkCode=0, flags=8)
                uint flags = unchecked((uint)Marshal.ReadInt32(lParam, 8));
                if ((flags & LLKHF_INJECTED) != 0)
                {
                    return CallNextHookEx(_keyboardHookHandle, nCode, wParam, lParam);
                }

                int msg = wParam.ToInt32();
                bool isKeyDown = (msg == WM_KEYDOWN || msg == WM_SYSKEYDOWN);
                bool isKeyUp = (msg == WM_KEYUP || msg == WM_SYSKEYUP);
                uint vk = unchecked((uint)Marshal.ReadInt32(lParam, 0));

                // 1. F1 -> Quick Alt+Tab + Release
                if (_enableF1AltTab && vk == VK_F1)
                {
                    if (HandleTriggerOnceKey(isKeyDown, isKeyUp, ref _f1Down, _actionAltTab))
                    {
                        return (IntPtr)1;
                    }
                }

                // 2. F9 / F10 -> Previous / Next Virtual Desktop
                if (_enableF9F10Desktop && vk == VK_F9)
                {
                    if (HandleTriggerOnceKey(isKeyDown, isKeyUp, ref _f9Down, _actionDesktopLeft))
                    {
                        return (IntPtr)1;
                    }
                }
                if (_enableF9F10Desktop && vk == VK_F10)
                {
                    if (HandleTriggerOnceKey(isKeyDown, isKeyUp, ref _f10Down, _actionDesktopRight))
                    {
                        return (IntPtr)1;
                    }
                }

                // 3. Volume Down / Volume Up -> Left / Right Arrow (supports hold & repeat)
                if (_enableVolArrows && (vk == VK_VOLUME_DOWN || vk == VK_VOLUME_UP))
                {
                    if (isKeyDown || isKeyUp)
                    {
                        INPUT[] inp = (vk == VK_VOLUME_UP)
                            ? (isKeyDown ? _inpVolRightDown : _inpVolRightUp)
                            : (isKeyDown ? _inpVolLeftDown : _inpVolLeftUp);
                        SendInput(1, inp, INPUT_SIZE);
                        return (IntPtr)1;
                    }
                }
            }

            return CallNextHookEx(_keyboardHookHandle, nCode, wParam, lParam);
        }

        // ============================================================
        // 12. ASYNC ACTION & DESKTOP SWITCH DISPATCH
        // ============================================================
        private static bool IsMouseButtonPressed()
        {
            return IsKeyDown(0x01) || IsKeyDown(0x02);
        }

        private static bool IsExclusiveFullscreenActive()
        {
            int state;
            if (SHQueryUserNotificationState(out state) == 0)
            {
                return state == QUNS_RUNNING_D3D_FULL_SCREEN;
            }
            return false;
        }

        private static INPUT MakeKeyInput(ushort vk, bool isDown, bool isExtended = false)
        {
            uint flags = (isDown ? 0u : KEYEVENTF_KEYUP) | (isExtended ? KEYEVENTF_EXTENDEDKEY : 0u);
            return new INPUT
            {
                type = INPUT_KEYBOARD,
                u = new INPUTUNION
                {
                    ki = new KEYBDINPUT
                    {
                        wVk = vk,
                        wScan = (ushort)MapVirtualKey(vk, 0),
                        dwFlags = flags,
                        time = 0,
                        dwExtraInfo = IntPtr.Zero
                    }
                }
            };
        }

        internal static void RebuildStaticInputs()
        {
            _inpAltTab = new INPUT[]
            {
                MakeKeyInput(VK_LMENU, true, false),
                MakeKeyInput(VK_TAB, true, false),
                MakeKeyInput(VK_TAB, false, false),
                MakeKeyInput(VK_LMENU, false, false)
            };

            _inpDesktopLeft = new INPUT[]
            {
                MakeKeyInput(VK_LCONTROL, true, false),
                MakeKeyInput(VK_LWIN, true, false),
                MakeKeyInput(VK_LEFT, true, true),
                MakeKeyInput(VK_LEFT, false, true),
                MakeKeyInput(VK_LWIN, false, false),
                MakeKeyInput(VK_LCONTROL, false, false)
            };

            _inpDesktopRight = new INPUT[]
            {
                MakeKeyInput(VK_LCONTROL, true, false),
                MakeKeyInput(VK_LWIN, true, false),
                MakeKeyInput(VK_RIGHT, true, true),
                MakeKeyInput(VK_RIGHT, false, true),
                MakeKeyInput(VK_LWIN, false, false),
                MakeKeyInput(VK_LCONTROL, false, false)
            };

            _inpTaskView = new INPUT[]
            {
                MakeKeyInput(VK_LWIN, true, false),
                MakeKeyInput(VK_TAB, true, false),
                MakeKeyInput(VK_TAB, false, false),
                MakeKeyInput(VK_LWIN, false, false)
            };

            _inpWindowSwitcher = new INPUT[]
            {
                MakeKeyInput(VK_LCONTROL, true, false),
                MakeKeyInput(VK_LMENU, true, false),
                MakeKeyInput(VK_TAB, true, false),
                MakeKeyInput(VK_TAB, false, false),
                MakeKeyInput(VK_LMENU, false, false),
                MakeKeyInput(VK_LCONTROL, false, false)
            };

            _inpVolLeftDown = new INPUT[] { MakeKeyInput(VK_LEFT, true, true) };
            _inpVolLeftUp = new INPUT[] { MakeKeyInput(VK_LEFT, false, true) };
            _inpVolRightDown = new INPUT[] { MakeKeyInput(VK_RIGHT, true, true) };
            _inpVolRightUp = new INPUT[] { MakeKeyInput(VK_RIGHT, false, true) };

            _inpReleaseModifiers = new INPUT[]
            {
                MakeKeyInput(VK_MENU, false),
                MakeKeyInput(VK_LMENU, false),
                MakeKeyInput(VK_RMENU, false),
                MakeKeyInput(VK_LWIN, false),
                MakeKeyInput(VK_RWIN, false),
                MakeKeyInput(VK_CONTROL, false),
                MakeKeyInput(VK_LCONTROL, false),
                MakeKeyInput(VK_RCONTROL, false),
                MakeKeyInput(VK_SHIFT, false),
                MakeKeyInput(VK_LSHIFT, false),
                MakeKeyInput(VK_RSHIFT, false),
                MakeKeyInput(VK_TAB, false)
            };
        }

        private static void SendInputSafe(INPUT[] seq)
        {
            try
            {
                SendInput((uint)seq.Length, seq, INPUT_SIZE);
            }
            catch
            {
                ReleaseStuckModifiers();
            }
        }

        private static void SendAltTabWork(object state) { SendInputSafe(_inpAltTab); }
        private static void SendDesktopLeftWork(object state) { SendInputSafe(_inpDesktopLeft); }
        private static void SendDesktopRightWork(object state) { SendInputSafe(_inpDesktopRight); }
        private static void SendTaskViewWork(object state) { SendInputSafe(_inpTaskView); }

        private static void SendWindowSwitcherWork(object state)
        {
            try
            {
                RepairTaskSwitchingIfMinimized(false);
                SendInput((uint)_inpWindowSwitcher.Length, _inpWindowSwitcher, INPUT_SIZE);
            }
            catch
            {
                ReleaseStuckModifiers();
            }
        }

        private static void TriggerQuickAltTabAsync()
        {
            ThreadPool.QueueUserWorkItem(_wcAltTab);
        }

        private static void TriggerDesktopLeftAsync()
        {
            ThreadPool.QueueUserWorkItem(_wcDesktopLeft);
        }

        private static void TriggerDesktopRightAsync()
        {
            ThreadPool.QueueUserWorkItem(_wcDesktopRight);
        }

        private static void SwitchVirtualDesktopAsync(bool goRight)
        {
            ThreadPool.QueueUserWorkItem(goRight ? _wcDesktopRight : _wcDesktopLeft);
        }

        private static void TriggerTopLeftAsync()
        {
            if (IsMouseButtonPressed() || IsExclusiveFullscreenActive())
            {
                return;
            }

            ThreadPool.QueueUserWorkItem(_topLeftAction == CornerAction.TaskView ? _wcTaskView : _wcWindowSwitcher);
        }

        internal static void ReleaseStuckModifiers()
        {
            try
            {
                INPUT[] upSeq = _inpReleaseModifiers;
                if (upSeq != null)
                {
                    SendInput((uint)upSeq.Length, upSeq, INPUT_SIZE);
                }
            }
            catch
            {
            }
        }

        // ============================================================
        // 13. SYSTEM TRAY ICON & INDEPENDENT ON/OFF MENU CONTROLS
        // ============================================================
        private static void InitializeTrayIcon()
        {
            ContextMenu trayMenu = new ContextMenu();

            // Section 1: Hot Corners, Task View Scroll & Explorer Touchpad Swipe
            _menuTopLeftEnabled = new MenuItem("Hot Corner: Upper-Left Enabled", (s, e) =>
            {
                _enableTopLeft = !_enableTopLeft;
                SaveIntPref(REG_VAL_TOPLEFT_ON, _enableTopLeft ? 1 : 0);
                UpdateTrayMenu();
            });

            _menuTaskView = new MenuItem("   Upper-Left: Task View (Win + Tab) + Scroll Desktops", (s, e) =>
            {
                _topLeftAction = CornerAction.TaskView;
                _enableTopLeft = true;
                SaveIntPref(REG_VAL_ACTION, (int)_topLeftAction);
                SaveIntPref(REG_VAL_TOPLEFT_ON, 1);
                UpdateTrayMenu();
            });

            _menuAltTabPopup = new MenuItem("   Upper-Left: Window Switcher (Alt + Tab Popup)", (s, e) =>
            {
                _topLeftAction = CornerAction.WindowSwitcher;
                _enableTopLeft = true;
                SaveIntPref(REG_VAL_ACTION, (int)_topLeftAction);
                SaveIntPref(REG_VAL_TOPLEFT_ON, 1);
                UpdateTrayMenu();
            });

            _menuScrollDesktops = new MenuItem("Task View: Scroll Wheel Switches Desktops", (s, e) =>
            {
                _enableTaskViewScroll = !_enableTaskViewScroll;
                SaveIntPref(REG_VAL_SCROLL_ON, _enableTaskViewScroll ? 1 : 0);
                UpdateTrayMenu();
            });

            _menuExplorerSwipe = new MenuItem("File Explorer: 2-Finger Swipe Back / Forward", (s, e) =>
            {
                _enableExplorerSwipe = !_enableExplorerSwipe;
                SaveIntPref(REG_VAL_EXPLORER_SWIPE_ON, _enableExplorerSwipe ? 1 : 0);
                ResetTrackedTouchSession();
                UpdateTrayMenu();
            });

            _menuExplorerSwipeAnim = new MenuItem("   Show Chrome-Style Swipe Indicator", (s, e) =>
            {
                _enableExplorerSwipeAnim = !_enableExplorerSwipeAnim;
                SaveIntPref(REG_VAL_EXPLORER_SWIPE_ANIM, _enableExplorerSwipeAnim ? 1 : 0);
                UpdateTrayMenu();
            });

            // Section 2: Separate Independent Keyboard Shortcuts (On/Off)
            _menuF1AltTab = new MenuItem("Shortcut: F1 -> Alt + Tab (Switch && Release)", (s, e) =>
            {
                _enableF1AltTab = !_enableF1AltTab;
                SaveIntPref(REG_VAL_F1_ALTTAB, _enableF1AltTab ? 1 : 0);
                SyncKeyboardHook();
                UpdateTrayMenu();
            });

            _menuF9F10Desktop = new MenuItem("Shortcut: F9 / F10 -> Switch Desktop (Left / Right)", (s, e) =>
            {
                _enableF9F10Desktop = !_enableF9F10Desktop;
                SaveIntPref(REG_VAL_F9F10_VD, _enableF9F10Desktop ? 1 : 0);
                SyncKeyboardHook();
                UpdateTrayMenu();
            });

            _menuVolArrows = new MenuItem("Shortcut: Volume Up / Down -> Right / Left Arrow", (s, e) =>
            {
                _enableVolArrows = !_enableVolArrows;
                SaveIntPref(REG_VAL_VOL_ARROWS, _enableVolArrows ? 1 : 0);
                SyncKeyboardHook();
                UpdateTrayMenu();
            });

            trayMenu.MenuItems.Add(_menuTopLeftEnabled);
            trayMenu.MenuItems.Add(_menuTaskView);
            trayMenu.MenuItems.Add(_menuAltTabPopup);
            trayMenu.MenuItems.Add(_menuScrollDesktops);
            trayMenu.MenuItems.Add(_menuExplorerSwipe);
            trayMenu.MenuItems.Add(_menuExplorerSwipeAnim);
            trayMenu.MenuItems.Add("-");
            trayMenu.MenuItems.Add(_menuF1AltTab);
            trayMenu.MenuItems.Add(_menuF9F10Desktop);
            trayMenu.MenuItems.Add(_menuVolArrows);
            trayMenu.MenuItems.Add("-");
            trayMenu.MenuItems.Add("Repair Alt+Tab Popup && Release Stuck Keys", (s, e) =>
            {
                ReleaseStuckModifiers();
                RepairTaskSwitchingIfMinimized(false);
                MessageBox.Show("Alt+Tab 'Task Switching' state verified/repaired and modifier keys released.",
                    "Hot Corners", MessageBoxButtons.OK, MessageBoxIcon.Information);
            });
            trayMenu.MenuItems.Add("-");
            trayMenu.MenuItems.Add("Exit Hot Corners", (s, e) => Application.Exit());

            _TrayIcon = new NotifyIcon
            {
                Icon = LoadAppTrayIcon(),
                ContextMenu = trayMenu,
                Visible = true
            };

            UpdateTrayMenu();
        }

        private static Icon LoadAppTrayIcon()
        {
            try
            {
                string exePath = Application.ExecutablePath;
                IntPtr[] smallIcons = new IntPtr[1];
                uint count = ExtractIconEx(exePath, 0, null, smallIcons, 1);
                if (count > 0 && smallIcons[0] != IntPtr.Zero)
                {
                    _customTrayIconHandle = smallIcons[0];
                    return Icon.FromHandle(_customTrayIconHandle);
                }

                Icon assoc = Icon.ExtractAssociatedIcon(exePath);
                if (assoc != null)
                {
                    return assoc;
                }
            }
            catch
            {
            }
            return SystemIcons.Application;
        }

        private static void UpdateTrayMenu()
        {
            if (_menuTopLeftEnabled != null) _menuTopLeftEnabled.Checked = _enableTopLeft;
            if (_menuTaskView != null)
            {
                _menuTaskView.Enabled = _enableTopLeft;
                _menuTaskView.Checked = _enableTopLeft && (_topLeftAction == CornerAction.TaskView);
            }
            if (_menuAltTabPopup != null)
            {
                _menuAltTabPopup.Enabled = _enableTopLeft;
                _menuAltTabPopup.Checked = _enableTopLeft && (_topLeftAction == CornerAction.WindowSwitcher);
            }
            if (_menuScrollDesktops != null) _menuScrollDesktops.Checked = _enableTaskViewScroll;
            if (_menuExplorerSwipe != null) _menuExplorerSwipe.Checked = _enableExplorerSwipe;
            if (_menuExplorerSwipeAnim != null)
            {
                _menuExplorerSwipeAnim.Enabled = _enableExplorerSwipe;
                _menuExplorerSwipeAnim.Checked = _enableExplorerSwipe && _enableExplorerSwipeAnim;
            }
            if (_menuF1AltTab != null) _menuF1AltTab.Checked = _enableF1AltTab;
            if (_menuF9F10Desktop != null) _menuF9F10Desktop.Checked = _enableF9F10Desktop;
            if (_menuVolArrows != null) _menuVolArrows.Checked = _enableVolArrows;

            if (_TrayIcon != null)
            {
                if (!_enableTopLeft)
                {
                    _TrayIcon.Text = "Hot Corners (Corner Off | Shortcuts Active)";
                }
                else
                {
                    _TrayIcon.Text = _topLeftAction == CornerAction.TaskView
                        ? "Hot Corners (Top-Left: Task View + Explorer Swipe)"
                        : "Hot Corners (Top-Left: Alt+Tab + Explorer Swipe)";
                }
            }
        }

        private sealed class SystemEventListenerWindow : Form
        {
            public SystemEventListenerWindow()
            {
                _listenerWindow = this;
                ShowInTaskbar = false;
                FormBorderStyle = FormBorderStyle.None;
                WindowState = FormWindowState.Minimized;
                Opacity = 0;
            }

            protected override void OnHandleCreated(EventArgs e)
            {
                base.OnHandleCreated(e);
                RegisterTouchpadRawInput(this.Handle);
                SwipeIndicatorOverlay.Initialize();
            }

            protected override void SetVisibleCore(bool value)
            {
                if (!this.IsHandleCreated)
                {
                    CreateHandle();
                }
                base.SetVisibleCore(false);
            }

            protected override void WndProc(ref Message m)
            {
                if (m.Msg == WM_INPUT)
                {
                    ProcessRawTouchpadInput(m.LParam);
                }
                else if (m.Msg == (int)WM_TASKBARCREATED)
                {
                    HookTaskViewEvents();
                    RefreshWindowStateCaches();
                }
                else if (m.Msg == WM_INPUTLANGCHANGE)
                {
                    RebuildStaticInputs();
                }
                else if (m.Msg == WM_DISPLAYCHANGE || m.Msg == WM_SETTINGCHANGE || m.Msg == WM_DPICHANGED)
                {
                    UpdateScreenMetrics();
                    SwipeIndicatorOverlay.RefreshDpiResources();
                    RepairTaskSwitchingIfMinimized(false);
                    RegisterTouchpadRawInput(this.Handle);
                }
                base.WndProc(ref m);
            }
        }

        private static void OnApplicationExit(object sender, EventArgs e)
        {
            ReleaseStuckModifiers();

            if (_showHideHook != IntPtr.Zero)
            {
                UnhookWinEvent(_showHideHook);
                _showHideHook = IntPtr.Zero;
            }
            if (_cloakHook != IntPtr.Zero)
            {
                UnhookWinEvent(_cloakHook);
                _cloakHook = IntPtr.Zero;
            }
            if (_minimizeHook != IntPtr.Zero)
            {
                UnhookWinEvent(_minimizeHook);
                _minimizeHook = IntPtr.Zero;
            }
            if (_foregroundHook != IntPtr.Zero)
            {
                UnhookWinEvent(_foregroundHook);
                _foregroundHook = IntPtr.Zero;
            }
            if (_keyboardHookHandle != IntPtr.Zero)
            {
                UnhookWindowsHookEx(_keyboardHookHandle);
                _keyboardHookHandle = IntPtr.Zero;
            }
            if (_mouseHookHandle != IntPtr.Zero)
            {
                UnhookWindowsHookEx(_mouseHookHandle);
                _mouseHookHandle = IntPtr.Zero;
            }

            SwipeIndicatorOverlay.Dispose();

            foreach (KeyValuePair<IntPtr, TouchpadDeviceCache> kvp in _DeviceCache)
            {
                if (kvp.Value.PreparsedData != IntPtr.Zero)
                {
                    Marshal.FreeHGlobal(kvp.Value.PreparsedData);
                }
            }
            _DeviceCache.Clear();

            if (_rawInputBuffer != IntPtr.Zero)
            {
                Marshal.FreeHGlobal(_rawInputBuffer);
                _rawInputBuffer = IntPtr.Zero;
                _rawInputBufferSize = 0;
            }

            if (_TrayIcon != null)
            {
                _TrayIcon.Visible = false;
                _TrayIcon.Dispose();
            }

            if (_customTrayIconHandle != IntPtr.Zero)
            {
                DestroyIcon(_customTrayIconHandle);
                _customTrayIconHandle = IntPtr.Zero;
            }
        }

        // ============================================================
        // 14. BUILT-IN DIAGNOSTICS (HotCorners.exe --verify)
        // ============================================================
        private static void RunVerificationDiagnostics()
        {
            StringBuilder sb = new StringBuilder();
            sb.AppendLine("=== Windows Hot Corners Verification Report ===");
            sb.AppendFormat("Upper-Left Hot Corner  : {0} ({1})\r\n",
                _enableTopLeft ? "ON" : "OFF",
                _topLeftAction == CornerAction.TaskView ? "Task View / Win+Tab" : "Window Switcher / Ctrl+Alt+Tab");
            sb.AppendFormat("Task View Scroll Switch : {0}\r\n", _enableTaskViewScroll ? "ON" : "OFF");
            sb.AppendFormat("Explorer 2-Finger Swipe : {0} (RawInput HID 0x0D/0x05 + HWheel Fallback, Indicator: {1})\r\n",
                _enableExplorerSwipe ? "ON" : "OFF",
                _enableExplorerSwipeAnim ? "ON" : "OFF");
            sb.AppendFormat("Shortcut F1 -> Alt+Tab  : {0}\r\n", _enableF1AltTab ? "ON" : "OFF");
            sb.AppendFormat("Shortcut F9/F10 -> Desk : {0}\r\n", _enableF9F10Desktop ? "ON" : "OFF");
            sb.AppendFormat("Shortcut Vol -> Arrows  : {0}\r\n", _enableVolArrows ? "ON" : "OFF");
            sb.AppendFormat("Architecture / Process  : {0}-bit | Priority: {1}\r\n",
                IntPtr.Size * 8, Process.GetCurrentProcess().PriorityClass);
            sb.AppendFormat("Physical Screen Metrics : {0} x {1} (DPI: {2} | CachedBadge: {3}px)\r\n",
                _screenW, _screenH, SwipeIndicatorOverlay.CurrentDpi, (80 * Math.Max(96, SwipeIndicatorOverlay.CurrentDpi) + 48) / 96);
            sb.AppendFormat("Cached Window State     : TaskViewOpen={0} | FgIsExplorer={1}\r\n",
                _isTaskViewOpen, _foregroundIsExplorer);
            sb.AppendFormat("Top-Left Hitbox         : {0} x {1} px (Hysteresis: {2}px, Cooldown: {3}ms)\r\n",
                CORNER_W, CORNER_H, RESET_HYSTERESIS_PX, TRIGGER_COOLDOWN_MS);
            sb.AppendFormat("Bottom Corners          : DISABLED (100% Stock Windows Native)\r\n");

            IntPtr hTS = FindWindow("XamlExplorerHostIslandWindow", "Task Switching");
            if (hTS != IntPtr.Zero)
            {
                RECT r; GetWindowRect(hTS, out r);
                WINDOWPLACEMENT wp = new WINDOWPLACEMENT { length = WINDOWPLACEMENT_SIZE };
                GetWindowPlacement(hTS, ref wp);
                sb.AppendFormat("Task Switching HWND    : 0x{0:X} | Rect=({1},{2},{3},{4}) | showCmd={5} | IsIconic={6}\r\n",
                    hTS.ToInt64(), r.Left, r.Top, r.Right, r.Bottom, wp.showCmd, IsIconic(hTS));
            }

            AttachConsole(-1);
            Console.WriteLine("\r\n" + sb.ToString());
            if (Environment.UserInteractive)
            {
                MessageBox.Show(sb.ToString(), "Windows Hot Corners Verification", MessageBoxButtons.OK, MessageBoxIcon.Information);
            }
        }
    }
}
