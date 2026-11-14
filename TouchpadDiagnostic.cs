using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Forms;

namespace TouchpadDiagnostic
{
    internal static class Program
    {
        private static string _logPath = @"E:\Windows Configurations\touchpad_trace.log";
        private static IntPtr _mouseHookHandle = IntPtr.Zero;
        private static LowLevelMouseProc _mouseProc;
        private static Form _msgForm;

        private delegate IntPtr LowLevelMouseProc(int nCode, IntPtr wParam, IntPtr lParam);

        [StructLayout(LayoutKind.Sequential)]
        private struct POINT
        {
            public int X;
            public int Y;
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
        private struct RAWMOUSE
        {
            public ushort usFlags;
            public ushort usButtonFlags;
            public ushort usButtonData;
            public uint ulRawButtons;
            public int lLastX;
            public int lLastY;
            public uint ulExtraInformation;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct RAWINPUT_MOUSE
        {
            public RAWINPUTHEADER header;
            public RAWMOUSE mouse;
        }

        private const int WH_MOUSE_LL = 14;
        private const int WM_MOUSEWHEEL = 0x020A;
        private const int WM_MOUSEHWHEEL = 0x020E;
        private const int WM_INPUT = 0x00FF;

        private const uint RIDEV_INPUTSINK = 0x00000100;
        private const uint RID_INPUT = 0x10000003;
        private const uint RIM_TYPEMOUSE = 0;
        private const uint RIM_TYPEHID = 2;

        private const ushort RI_MOUSE_WHEEL = 0x0400;
        private const ushort RI_MOUSE_HWHEEL = 0x0800;

        private const uint GA_ROOT = 2;
        private const uint GA_ROOTOWNER = 3;

        [DllImport("user32.dll", SetLastError = true)]
        private static extern IntPtr SetWindowsHookEx(int idHook, LowLevelMouseProc lpfn, IntPtr hMod, uint dwThreadId);

        [DllImport("user32.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        private static extern bool UnhookWindowsHookEx(IntPtr hhk);

        [DllImport("user32.dll")]
        private static extern IntPtr CallNextHookEx(IntPtr hhk, int nCode, IntPtr wParam, IntPtr lParam);

        [DllImport("kernel32.dll", CharSet = CharSet.Auto, SetLastError = true)]
        private static extern IntPtr GetModuleHandle(string lpModuleName);

        [DllImport("user32.dll")]
        private static extern IntPtr WindowFromPoint(POINT Point);

        [DllImport("user32.dll")]
        private static extern IntPtr GetAncestor(IntPtr hwnd, uint gaFlags);

        [DllImport("user32.dll")]
        private static extern IntPtr GetForegroundWindow();

        [DllImport("user32.dll", SetLastError = true, CharSet = CharSet.Auto)]
        private static extern int GetClassName(IntPtr hWnd, StringBuilder lpClassName, int nMaxCount);

        [DllImport("user32.dll", SetLastError = true, CharSet = CharSet.Auto)]
        private static extern int GetWindowText(IntPtr hWnd, StringBuilder lpString, int nMaxCount);

        [DllImport("user32.dll", SetLastError = true)]
        [return: MarshalAs(UnmanagedType.Bool)]
        private static extern bool RegisterRawInputDevices(RAWINPUTDEVICE[] pRawInputDevices, uint uiNumDevices, uint cbSize);

        [DllImport("user32.dll")]
        private static extern uint GetRawInputData(IntPtr hRawInput, uint uiCommand, IntPtr pData, ref uint pcbSize, uint cbSizeHeader);

        private static void Log(string text)
        {
            string line = string.Format("[{0:HH:mm:ss.fff}] {1}", DateTime.Now, text);
            Console.WriteLine(line);
            try
            {
                File.AppendAllText(_logPath, line + "\r\n");
            }
            catch { }
        }

        private static string GetWinInfo(IntPtr hwnd)
        {
            if (hwnd == IntPtr.Zero) return "NULL";
            StringBuilder cls = new StringBuilder(128);
            StringBuilder title = new StringBuilder(128);
            GetClassName(hwnd, cls, cls.Capacity);
            GetWindowText(hwnd, title, title.Capacity);
            return string.Format("HWND=0x{0:X} Class='{1}' Title='{2}'", hwnd.ToInt64(), cls, title);
        }

        private static IntPtr MouseHookCallback(int nCode, IntPtr wParam, IntPtr lParam)
        {
            if (nCode >= 0)
            {
                int msg = wParam.ToInt32();
                if (msg == WM_MOUSEHWHEEL || msg == WM_MOUSEWHEEL)
                {
                    MSLLHOOKSTRUCT hs = (MSLLHOOKSTRUCT)Marshal.PtrToStructure(lParam, typeof(MSLLHOOKSTRUCT));
                    short delta = unchecked((short)((uint)hs.mouseData >> 16));
                    IntPtr underCursor = WindowFromPoint(hs.pt);
                    IntPtr root = GetAncestor(underCursor, GA_ROOT);
                    IntPtr fg = GetForegroundWindow();

                    Log(string.Format("HOOK {0}: delta={1} pt=({2},{3}) flags=0x{4:X} underCursor=[{5}] root=[{6}] fg=[{7}]",
                        msg == WM_MOUSEHWHEEL ? "WM_MOUSEHWHEEL" : "WM_MOUSEWHEEL",
                        delta, hs.pt.X, hs.pt.Y, hs.flags,
                        GetWinInfo(underCursor), GetWinInfo(root), GetWinInfo(fg)));
                }
            }
            return CallNextHookEx(_mouseHookHandle, nCode, wParam, lParam);
        }

        private class MessageWindow : Form
        {
            public MessageWindow()
            {
                this.ShowInTaskbar = false;
                this.WindowState = FormWindowState.Minimized;
            }

            protected override void WndProc(ref Message m)
            {
                if (m.Msg == WM_INPUT)
                {
                    uint size = 0;
                    GetRawInputData(m.LParam, RID_INPUT, IntPtr.Zero, ref size, (uint)Marshal.SizeOf(typeof(RAWINPUTHEADER)));
                    if (size > 0)
                    {
                        IntPtr buffer = Marshal.AllocHGlobal((int)size);
                        try
                        {
                            if (GetRawInputData(m.LParam, RID_INPUT, buffer, ref size, (uint)Marshal.SizeOf(typeof(RAWINPUTHEADER))) == size)
                            {
                                RAWINPUTHEADER header = (RAWINPUTHEADER)Marshal.PtrToStructure(buffer, typeof(RAWINPUTHEADER));
                                if (header.dwType == RIM_TYPEMOUSE)
                                {
                                    RAWINPUT_MOUSE rawMouse = (RAWINPUT_MOUSE)Marshal.PtrToStructure(buffer, typeof(RAWINPUT_MOUSE));
                                    ushort bf = rawMouse.mouse.usButtonFlags;
                                    if ((bf & RI_MOUSE_HWHEEL) != 0)
                                    {
                                        short delta = (short)rawMouse.mouse.usButtonData;
                                        Log(string.Format("RAWINPUT MOUSE HWHEEL: delta={0} lastX={1} lastY={2}", delta, rawMouse.mouse.lLastX, rawMouse.mouse.lLastY));
                                    }
                                    else if ((bf & RI_MOUSE_WHEEL) != 0)
                                    {
                                        short delta = (short)rawMouse.mouse.usButtonData;
                                        Log(string.Format("RAWINPUT MOUSE WHEEL: delta={0}", delta));
                                    }
                                }
                                else if (header.dwType == RIM_TYPEHID)
                                {
                                    Log(string.Format("RAWINPUT HID (Touchpad): size={0}", size));
                                }
                            }
                        }
                        finally
                        {
                            Marshal.FreeHGlobal(buffer);
                        }
                    }
                }
                base.WndProc(ref m);
            }
        }

        [STAThread]
        private static void Main(string[] args)
        {
            int durationSec = 25;
            if (args != null && args.Length > 0)
            {
                int.TryParse(args[0], out durationSec);
            }

            try
            {
                File.WriteAllText(_logPath, string.Format("=== Touchpad Diagnostic Started at {0} (Duration: {1}s) ===\r\n", DateTime.Now, durationSec));
            }
            catch { }

            Log(string.Format("Starting diagnostic for {0} seconds...", durationSec));

            // Set up hidden form to receive WM_INPUT
            _msgForm = new MessageWindow();
            IntPtr formHwnd = _msgForm.Handle;

            // Register RawInput for Touchpad (0x0D, 0x05) and Mouse (0x01, 0x02)
            RAWINPUTDEVICE[] rids = new RAWINPUTDEVICE[2];
            rids[0].usUsagePage = 0x0D; // Digitizer
            rids[0].usUsage = 0x05;     // Touch Pad
            rids[0].dwFlags = RIDEV_INPUTSINK;
            rids[0].hwndTarget = formHwnd;

            rids[1].usUsagePage = 0x01; // Generic Desktop
            rids[1].usUsage = 0x02;     // Mouse
            rids[1].dwFlags = RIDEV_INPUTSINK;
            rids[1].hwndTarget = formHwnd;

            bool registered = RegisterRawInputDevices(rids, (uint)rids.Length, (uint)Marshal.SizeOf(typeof(RAWINPUTDEVICE)));
            Log("RegisterRawInputDevices status: " + registered);

            // Install low-level mouse hook
            _mouseProc = MouseHookCallback;
            using (Process curProcess = Process.GetCurrentProcess())
            using (ProcessModule curModule = curProcess.MainModule)
            {
                _mouseHookHandle = SetWindowsHookEx(WH_MOUSE_LL, _mouseProc, GetModuleHandle(curModule.ModuleName), 0);
            }
            Log("WH_MOUSE_LL Hook Handle: 0x" + _mouseHookHandle.ToString("X"));

            System.Windows.Forms.Timer exitTimer = new System.Windows.Forms.Timer();
            exitTimer.Interval = durationSec * 1000;
            exitTimer.Tick += (s, e) =>
            {
                Log("Diagnostic window completed. Exiting.");
                Application.Exit();
            };
            exitTimer.Start();

            Application.Run(_msgForm);

            if (_mouseHookHandle != IntPtr.Zero)
            {
                UnhookWindowsHookEx(_mouseHookHandle);
            }
            Log("=== Diagnostic Finished ===");
        }
    }
}

