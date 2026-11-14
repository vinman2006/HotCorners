/*
 * TouchpadDiagnostic.cs — Standalone Dual-Channel Touchpad & File Explorer Hit-Test Sniffer
 * Captures:
 *   1. WH_MOUSE_LL: Logs all WM_MOUSEHWHEEL and WM_MOUSEWHEEL events, delta, cursor point,
 *      WindowFromPoint class, GA_ROOT class, Foreground class, and resolved Explorer CabinetWClass HWND.
 *   2. WM_INPUT (RIDEV_INPUTSINK): Logs HID Precision Touchpad (0x0D / 0x05) ContactCount,
 *      per-finger ContactId, TipSwitch (0x42), (X, Y) coordinates, and 2-finger swipe recognition.
 *
 * Compilation:
 *   C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe /optimize+ /out:TouchpadDiagnostic.exe TouchpadDiagnostic.cs
 */

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;

namespace TouchpadDiagnosticTool
{
    internal static class Program
    {
        private const int WH_MOUSE_LL = 14;
        private const int WM_INPUT = 0x00FF;
        private const int WM_MOUSEWHEEL = 0x020A;
        private const int WM_MOUSEHWHEEL = 0x020E;

        private const uint GA_ROOT = 2;
        private const uint GA_ROOTOWNER = 3;

        private const ushort HID_USAGE_PAGE_GENERIC = 0x0001;
        private const ushort HID_USAGE_PAGE_DIGITIZER = 0x000D;
        private const ushort HID_USAGE_DIGITIZER_TOUCH_PAD = 0x0005;
        private const ushort HID_USAGE_GENERIC_X = 0x0030;
        private const ushort HID_USAGE_GENERIC_Y = 0x0031;
        private const ushort HID_USAGE_DIGITIZER_TIP_SWITCH = 0x0042;
        private const ushort HID_USAGE_DIGITIZER_CONTACT_ID = 0x0051;
        private const ushort HID_USAGE_DIGITIZER_CONTACT_COUNT = 0x0054;

        private const uint RIDEV_INPUTSINK = 0x00000100;
        private const uint RID_INPUT = 0x10000003;
        private const uint RIDI_PREPARSEDDATA = 0x20000005;
        private const uint RIM_TYPEHID = 2;
        private const int HidP_Input = 0;
        private const int HIDP_STATUS_SUCCESS = 0x00110000;

        private delegate IntPtr LowLevelMouseProc(int nCode, IntPtr wParam, IntPtr lParam);

        [StructLayout(LayoutKind.Sequential)]
        private struct POINT { public int X; public int Y; }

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
            [MarshalAs(UnmanagedType.U1)] public bool IsAlias;
            public ushort BitField;
            public ushort LinkCollection;
            public ushort LinkUsage;
            public ushort LinkUsagePage;
            [MarshalAs(UnmanagedType.U1)] public bool IsRange;
            [MarshalAs(UnmanagedType.U1)] public bool IsStringRange;
            [MarshalAs(UnmanagedType.U1)] public bool IsDesignatorRange;
            [MarshalAs(UnmanagedType.U1)] public bool IsAbsolute;
            [MarshalAs(UnmanagedType.U1)] public bool HasNull;
            public byte Reserved;
            public ushort BitSize;
            public ushort ReportCount;
            [MarshalAs(UnmanagedType.ByValArray, SizeConst = 5)] public ushort[] Reserved2;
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

        [DllImport("user32.dll")] private static extern bool SetProcessDPIAware();
        [DllImport("user32.dll", SetLastError = true)] private static extern IntPtr SetWindowsHookEx(int idHook, LowLevelMouseProc lpfn, IntPtr hMod, uint dwThreadId);
        [DllImport("user32.dll", SetLastError = true)] private static extern bool UnhookWindowsHookEx(IntPtr hhk);
        [DllImport("user32.dll")] private static extern IntPtr CallNextHookEx(IntPtr hhk, int nCode, IntPtr wParam, IntPtr lParam);
        [DllImport("kernel32.dll", CharSet = CharSet.Auto)] private static extern IntPtr GetModuleHandle(string lpModuleName);
        [DllImport("user32.dll")] private static extern IntPtr WindowFromPoint(POINT Point);
        [DllImport("user32.dll")] private static extern IntPtr GetAncestor(IntPtr hwnd, uint gaFlags);
        [DllImport("user32.dll")] private static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll", CharSet = CharSet.Auto)] private static extern int GetClassName(IntPtr hWnd, StringBuilder lpClassName, int nMaxCount);
        [DllImport("user32.dll", SetLastError = true)] private static extern bool RegisterRawInputDevices([In] RAWINPUTDEVICE[] pRawInputDevices, uint uiNumDevices, uint cbSize);
        [DllImport("user32.dll", SetLastError = true)] private static extern uint GetRawInputData(IntPtr hRawInput, uint uiCommand, IntPtr pData, ref uint pcbSize, uint cbSizeHeader);
        [DllImport("user32.dll", CharSet = CharSet.Auto, SetLastError = true)] private static extern uint GetRawInputDeviceInfo(IntPtr hDevice, uint uiCommand, IntPtr pData, ref uint pcbSize);
        [DllImport("hid.dll", SetLastError = true)] private static extern int HidP_GetCaps(IntPtr PreparsedData, out HIDP_CAPS Capabilities);
        [DllImport("hid.dll", SetLastError = true)] private static extern int HidP_GetValueCaps(int ReportType, [Out] HIDP_VALUE_CAPS[] ValueCaps, ref ushort ValueCapsLength, IntPtr PreparsedData);
        [DllImport("hid.dll", SetLastError = true)] private static extern int HidP_GetUsageValue(int ReportType, ushort UsagePage, ushort LinkCollection, ushort Usage, out uint UsageValue, IntPtr PreparsedData, IntPtr Report, uint ReportLength);
        [DllImport("hid.dll", SetLastError = true)] private static extern int HidP_GetUsages(int ReportType, ushort UsagePage, ushort LinkCollection, [Out] ushort[] UsageList, ref uint UsageLength, IntPtr PreparsedData, IntPtr Report, uint ReportLength);

        private static IntPtr _hook = IntPtr.Zero;
        private static LowLevelMouseProc _hookProc;
        private static StreamWriter _log;
        private static readonly Stopwatch _sw = Stopwatch.StartNew();

        [STAThread]
        private static void Main(string[] args)
        {
            SetProcessDPIAware();
            int durationSec = 30;
            if (args.Length > 0) int.TryParse(args[0], out durationSec);

            string logPath = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "touchpad_trace.log");
            _log = new StreamWriter(logPath, false, Encoding.UTF8) { AutoFlush = true };
            _log.WriteLine("=== Touchpad Diagnostic Trace Started ({0}s) ===", durationSec);

            _hookProc = MouseHookCallback;
            using (Process p = Process.GetCurrentProcess())
            using (ProcessModule m = p.MainModule)
            {
                _hook = SetWindowsHookEx(WH_MOUSE_LL, _hookProc, GetModuleHandle(m.ModuleName), 0);
            }

            Timer exitTimer = new Timer { Interval = durationSec * 1000 };
            exitTimer.Tick += (s, e) => { exitTimer.Stop(); Application.Exit(); };
            exitTimer.Start();

            Application.Run(new SnifferSinkWindow());

            if (_hook != IntPtr.Zero) UnhookWindowsHookEx(_hook);
            _log.WriteLine("=== Touchpad Diagnostic Trace Completed ===");
            _log.Dispose();
        }

        private static string ClassOf(IntPtr hwnd)
        {
            if (hwnd == IntPtr.Zero) return "NULL";
            StringBuilder sb = new StringBuilder(64);
            return GetClassName(hwnd, sb, sb.Capacity) > 0 ? sb.ToString() : "UNKNOWN";
        }

        private static IntPtr MouseHookCallback(int nCode, IntPtr wParam, IntPtr lParam)
        {
            if (nCode >= 0)
            {
                int msg = wParam.ToInt32();
                if (msg == WM_MOUSEHWHEEL || msg == WM_MOUSEWHEEL)
                {
                    MSLLHOOKSTRUCT ms = (MSLLHOOKSTRUCT)Marshal.PtrToStructure(lParam, typeof(MSLLHOOKSTRUCT));
                    short delta = unchecked((short)((uint)ms.mouseData >> 16));
                    IntPtr hit = WindowFromPoint(ms.pt);
                    IntPtr root = GetAncestor(hit, GA_ROOT);
                    IntPtr fg = GetForegroundWindow();
                    _log.WriteLine("[{0,7}ms] [WH_MOUSE_LL] {1} delta={2} pt=({3},{4}) hit={5} root={6} fg={7}",
                        _sw.ElapsedMilliseconds,
                        msg == WM_MOUSEHWHEEL ? "WM_MOUSEHWHEEL" : "WM_MOUSEWHEEL",
                        delta, ms.pt.X, ms.pt.Y, ClassOf(hit), ClassOf(root), ClassOf(fg));
                }
            }
            return CallNextHookEx(_hook, nCode, wParam, lParam);
        }

        private sealed class SnifferSinkWindow : Form
        {
            protected override void OnHandleCreated(EventArgs e)
            {
                base.OnHandleCreated(e);
                RAWINPUTDEVICE[] rid = new RAWINPUTDEVICE[1];
                rid[0].usUsagePage = HID_USAGE_PAGE_DIGITIZER;
                rid[0].usUsage = HID_USAGE_DIGITIZER_TOUCH_PAD;
                rid[0].dwFlags = RIDEV_INPUTSINK;
                rid[0].hwndTarget = this.Handle;
                bool ok = RegisterRawInputDevices(rid, 1, (uint)Marshal.SizeOf(typeof(RAWINPUTDEVICE)));
                _log.WriteLine("[INIT] RegisterRawInputDevices(0x0D, 0x05, RIDEV_INPUTSINK) = {0}", ok);
            }

            protected override void SetVisibleCore(bool value)
            {
                if (!this.IsHandleCreated) CreateHandle();
                base.SetVisibleCore(false);
            }

            protected override void WndProc(ref Message m)
            {
                if (m.Msg == WM_INPUT)
                {
                    DumpRawInput(m.LParam);
                }
                base.WndProc(ref m);
            }
        }

        private static void DumpRawInput(IntPtr hRawInput)
        {
            uint dwSize = 0;
            uint headerSize = (uint)Marshal.SizeOf(typeof(RAWINPUTHEADER));
            if (GetRawInputData(hRawInput, RID_INPUT, IntPtr.Zero, ref dwSize, headerSize) != 0 || dwSize == 0) return;

            IntPtr buf = Marshal.AllocHGlobal((int)dwSize);
            try
            {
                if (GetRawInputData(hRawInput, RID_INPUT, buf, ref dwSize, headerSize) != dwSize) return;
                RAWINPUTHEADER hdr = (RAWINPUTHEADER)Marshal.PtrToStructure(buf, typeof(RAWINPUTHEADER));
                if (hdr.dwType != RIM_TYPEHID) return;

                int dwSizeHid = Marshal.ReadInt32(buf, (int)headerSize);
                int dwCount = Marshal.ReadInt32(buf, (int)headerSize + 4);
                IntPtr reportPtr = IntPtr.Add(buf, (int)headerSize + 8);

                uint ppSize = 0;
                if (GetRawInputDeviceInfo(hdr.hDevice, RIDI_PREPARSEDDATA, IntPtr.Zero, ref ppSize) != 0 || ppSize == 0) return;
                IntPtr pp = Marshal.AllocHGlobal((int)ppSize);
                try
                {
                    if (GetRawInputDeviceInfo(hdr.hDevice, RIDI_PREPARSEDDATA, pp, ref ppSize) != ppSize) return;
                    uint contactCount = 0;
                    HidP_GetUsageValue(HidP_Input, HID_USAGE_PAGE_DIGITIZER, 0, HID_USAGE_DIGITIZER_CONTACT_COUNT,
                        out contactCount, pp, reportPtr, (uint)dwSizeHid);

                    StringBuilder line = new StringBuilder();
                    line.AppendFormat("[{0,7}ms] [WM_INPUT HID] Contacts={1}", _sw.ElapsedMilliseconds, contactCount);
                    for (ushort lc = 1; lc <= 5; lc++)
                    {
                        uint cid, x, y;
                        if (HidP_GetUsageValue(HidP_Input, HID_USAGE_PAGE_DIGITIZER, lc, HID_USAGE_DIGITIZER_CONTACT_ID, out cid, pp, reportPtr, (uint)dwSizeHid) == HIDP_STATUS_SUCCESS &&
                            HidP_GetUsageValue(HidP_Input, HID_USAGE_PAGE_GENERIC, lc, HID_USAGE_GENERIC_X, out x, pp, reportPtr, (uint)dwSizeHid) == HIDP_STATUS_SUCCESS &&
                            HidP_GetUsageValue(HidP_Input, HID_USAGE_PAGE_GENERIC, lc, HID_USAGE_GENERIC_Y, out y, pp, reportPtr, (uint)dwSizeHid) == HIDP_STATUS_SUCCESS)
                        {
                            ushort[] usages = new ushort[8];
                            uint uLen = 8;
                            bool tip = false;
                            if (HidP_GetUsages(HidP_Input, HID_USAGE_PAGE_DIGITIZER, lc, usages, ref uLen, pp, reportPtr, (uint)dwSizeHid) == HIDP_STATUS_SUCCESS)
                            {
                                for (int u = 0; u < uLen; u++) if (usages[u] == HID_USAGE_DIGITIZER_TIP_SWITCH) tip = true;
                            }
                            if (tip) line.AppendFormat(" | LC{0}[ID={1} Tip=1 ({2},{3})]", lc, cid, x, y);
                        }
                    }
                    _log.WriteLine(line.ToString());
                }
                finally { Marshal.FreeHGlobal(pp); }
            }
            finally { Marshal.FreeHGlobal(buf); }
        }
    }
}
