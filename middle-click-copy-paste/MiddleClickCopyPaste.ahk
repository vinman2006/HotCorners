; ==============================================================================
;  MiddleClickCopyPaste.ahk - Linux-Style Middle Click Copy & Paste for Windows
;  Intelligently detects text boxes / input fields and pastes clipboard with Middle Click.
;  Preserves native middle-click (tabs, links, autoscroll) everywhere else.
;  Includes Linux-style auto-copy on text selection and double-click.
; ==============================================================================

#Requires AutoHotkey v2.0
#SingleInstance Force
Persistent(true)

; --- Configuration File & Defaults ---
iniFile := A_ScriptDir . "\config.ini"

cfg_MiddleClickPaste  := Integer(IniRead(iniFile, "Settings", "MiddleClickPaste", "1"))
cfg_AutoCopyOnSelect  := Integer(IniRead(iniFile, "Settings", "AutoCopyOnSelect", "1"))
cfg_DoubleClickToCopy := Integer(IniRead(iniFile, "Settings", "DoubleClickToCopy", "1"))
cfg_ShowTooltips      := Integer(IniRead(iniFile, "Settings", "ShowTooltips", "1"))

; Global state trackers for mouse drag selection
global g_downX := 0
global g_downY := 0
global g_isDragging := false
global g_wasIBeamDown := false

; --- Setup System Tray Menu ---
BuildTrayMenu()
XiaomiRC_Init()

; --- Detection Helpers ---

; Precomputed O(1) lookup maps & prefix list (replaces per-click RegExMatch calls)
global g_TerminalClasses := Map()
g_TerminalClasses.CaseSense := "Off"
g_TerminalClasses.Set("ConsoleWindowClass", 1, "CASCADIA_HOSTING_WINDOW_CLASS", 1, "VirtualConsoleClass", 1)

global g_TerminalProcs := Map()
g_TerminalProcs.CaseSense := "Off"
g_TerminalProcs.Set("cmd.exe", 1, "powershell.exe", 1, "pwsh.exe", 1, "windowsterminal.exe", 1, "mintty.exe", 1)

global g_EditCtrlPrefixes := ["Edit", "RichEdit", "Scintilla", "TextBox", "Windows.UI.Core.CoreWindow"]

IsEditControlClass(ctrlClass) {
    global g_EditCtrlPrefixes
    ctrlLen := StrLen(ctrlClass)
    for _, prefix in g_EditCtrlPrefixes {
        pLen := StrLen(prefix)
        if (ctrlLen >= pLen && SubStr(ctrlClass, 1, pLen) = prefix)
            return true
    }
    return false
}

; Determines if mouse cursor or control is an editable text box / area
IsOverTextBox() {
    global g_TerminalClasses, g_TerminalProcs
    ; Check 1: Cursor is IBeam (universal indicator across Chrome, Edge, VS Code, Discord, Word, Notepad, etc.)
    if (A_Cursor = "IBeam")
        return true

    ; Check 2: Control class under cursor (Win32 Edit, RichEdit, Scintilla, etc. — ClassNN prefix match)
    try {
        MouseGetPos ,, &targetHwnd, &ctrlClass
        if (ctrlClass != "" && IsEditControlClass(ctrlClass))
            return true

        ; Check 3: Terminal / Console windows & processes (O(1) case-insensitive Map lookups)
        if g_TerminalClasses.Has(WinGetClass("ahk_id " . targetHwnd))
            return true

        if g_TerminalProcs.Has(WinGetProcessName("ahk_id " . targetHwnd))
            return true
    } catch {
        ; Ignore any COM/Win32 errors during rapid movement
    }
    
    ; Check 4: If an active text caret exists at or near the mouse
    try {
        if CaretGetPos(&cx, &cy)
            return true
    } catch {
    }

    return false
}

; Check if Middle-Click Paste is enabled in settings
IsMiddleClickActive() {
    global cfg_MiddleClickPaste
    return (cfg_MiddleClickPaste == 1)
}

; Check if Auto-Copy on select is enabled in settings
IsAutoCopyActive() {
    global cfg_AutoCopyOnSelect
    return (cfg_AutoCopyOnSelect == 1)
}

; Show non-intrusive notification tooltip near cursor
ShowFeedback(text, durationMs := 700) {
    global cfg_ShowTooltips
    if (!cfg_ShowTooltips)
        return
    
    ToolTip(text)
    SetTimer(() => ToolTip(), -durationMs)
}

; --- Direct Middle-Click Hook ($MButton) ---
; Handles middle-click deterministically:
; If over a text box -> Sets caret & pastes clipboard
; If over links/tabs/background -> Passes native middle-click through cleanly

$MButton::
{
    global cfg_MiddleClickPaste

    ; If feature is enabled and cursor/target is a text box:
    if (IsMiddleClickActive() && IsOverTextBox()) {
        ; Wait for physical button release so MButton isn't held when clicking & pasting
        KeyWait "MButton"

        ; Left-click to focus the text box and position the caret at the clicked point
        Click
        Sleep 20

        ; Check if clipboard has content
        if (A_Clipboard = "") {
            ShowFeedback("⚠️ Clipboard is empty!", 900)
            return
        }

        ; Determine if destination is a legacy console window (needs Shift+Insert)
        try {
            MouseGetPos ,, &targetHwnd
            targetClass := WinGetClass("ahk_id " . targetHwnd)
            if (targetClass = "ConsoleWindowClass") {
                Send "+{Insert}"
            } else {
                Send "^v"
            }
        } catch {
            Send "^v"
        }

        ShowFeedback("📋 Pasted!")
        return
    }

    ; Otherwise, pass native Middle-Click through completely untouched:
    ; (Opens links in new tabs, closes browser tabs, activates auto-scroll, etc.)
    Click "Middle Down"
    KeyWait "MButton"
    Click "Middle Up"
}

; --- Shift + Middle-Click to Force Copy Anywhere ---
+MButton::
{
    Send "^c"
    ShowFeedback("📋 Copied!")
}

; --- Linux-Style Auto-Copy on Selection (Left Mouse Drag) ---

~LButton::
{
    global g_downX, g_downY, g_isDragging, g_wasIBeamDown
    MouseGetPos(&g_downX, &g_downY)
    g_wasIBeamDown := (A_Cursor = "IBeam")
    g_isDragging := true
}

~LButton Up::
{
    global g_downX, g_downY, g_isDragging, g_wasIBeamDown, cfg_DoubleClickToCopy
    
    if (!IsAutoCopyActive() || !g_isDragging) {
        g_isDragging := false
        return
    }
    g_isDragging := false

    MouseGetPos(&upX, &upY)
    distX := Abs(upX - g_downX)
    distY := Abs(upY - g_downY)

    ; 1. Drag Selection: If mouse dragged > 6px horizontally or vertically while over text
    if ((distX > 6 || distY > 6) && g_wasIBeamDown) {
        Sleep 25
        Send "^c"
        ShowFeedback("📋 Copied!")
        return
    }

    ; 2. Double-Click Selection: If user double-clicked word on text area
    if (cfg_DoubleClickToCopy && A_PriorHotkey = "~LButton Up" && A_TimeSincePriorHotkey < 380 && A_Cursor = "IBeam") {
        Sleep 25
        Send "^c"
        ShowFeedback("📋 Copied Word!")
        return
    }
}

; --- Tray Menu & Settings Management ---

BuildTrayMenu() {
    global cfg_MiddleClickPaste, cfg_AutoCopyOnSelect, cfg_DoubleClickToCopy, cfg_ShowTooltips
    
    A_TrayMenu.Delete()
    A_TrayMenu.Add("⚡ Middle-Click Copy-Paste", (*) => ShowInfo())
    A_TrayMenu.Disable("⚡ Middle-Click Copy-Paste")
    A_TrayMenu.Add() ; separator

    A_TrayMenu.Add("Middle-Click Paste in Text Boxes", ToggleMiddleClick)
    if (cfg_MiddleClickPaste)
        A_TrayMenu.Check("Middle-Click Paste in Text Boxes")

    A_TrayMenu.Add("Auto-Copy on Mouse Selection", ToggleAutoCopy)
    if (cfg_AutoCopyOnSelect)
        A_TrayMenu.Check("Auto-Copy on Mouse Selection")

    A_TrayMenu.Add("Auto-Copy on Double-Click Word", ToggleDoubleClick)
    if (cfg_DoubleClickToCopy)
        A_TrayMenu.Check("Auto-Copy on Double-Click Word")

    A_TrayMenu.Add("Show Notification Tooltips", ToggleTooltips)
    if (cfg_ShowTooltips)
        A_TrayMenu.Check("Show Notification Tooltips")

    A_TrayMenu.Add() ; separator
    
    A_TrayMenu.Add("Start with Windows", ToggleStartup)
    if (IsRunAtStartup())
        A_TrayMenu.Check("Start with Windows")

    A_TrayMenu.Add("Open Settings File (config.ini)", (*) => Run(iniFile))
    A_TrayMenu.Add() ; separator
    
    A_TrayMenu.Add("Suspend Hotkeys", (*) => Suspend(-1))
    A_TrayMenu.Add("Exit", (*) => ExitApp())
    
    A_TrayMenu.ClickCount := 1
}

ToggleMiddleClick(*) {
    global cfg_MiddleClickPaste, iniFile
    cfg_MiddleClickPaste := !cfg_MiddleClickPaste
    IniWrite(String(cfg_MiddleClickPaste), iniFile, "Settings", "MiddleClickPaste")
    A_TrayMenu.ToggleCheck("Middle-Click Paste in Text Boxes")
    ShowFeedback(cfg_MiddleClickPaste ? "Middle-Click Paste: Enabled" : "Middle-Click Paste: Disabled")
}

ToggleAutoCopy(*) {
    global cfg_AutoCopyOnSelect, iniFile
    cfg_AutoCopyOnSelect := !cfg_AutoCopyOnSelect
    IniWrite(String(cfg_AutoCopyOnSelect), iniFile, "Settings", "AutoCopyOnSelect")
    A_TrayMenu.ToggleCheck("Auto-Copy on Mouse Selection")
    ShowFeedback(cfg_AutoCopyOnSelect ? "Auto-Copy on Select: Enabled" : "Auto-Copy on Select: Disabled")
}

ToggleDoubleClick(*) {
    global cfg_DoubleClickToCopy, iniFile
    cfg_DoubleClickToCopy := !cfg_DoubleClickToCopy
    IniWrite(String(cfg_DoubleClickToCopy), iniFile, "Settings", "DoubleClickToCopy")
    A_TrayMenu.ToggleCheck("Auto-Copy on Double-Click Word")
    ShowFeedback(cfg_DoubleClickToCopy ? "Double-Click Copy: Enabled" : "Double-Click Copy: Disabled")
}

ToggleTooltips(*) {
    global cfg_ShowTooltips, iniFile
    cfg_ShowTooltips := !cfg_ShowTooltips
    IniWrite(String(cfg_ShowTooltips), iniFile, "Settings", "ShowTooltips")
    A_TrayMenu.ToggleCheck("Show Notification Tooltips")
    ShowFeedback(cfg_ShowTooltips ? "Tooltips: Enabled" : "Tooltips: Disabled")
}

GetStartupShortcutPath() {
    return A_Startup . "\MiddleClickCopyPaste.lnk"
}

IsRunAtStartup() {
    return FileExist(GetStartupShortcutPath()) != ""
}

ToggleStartup(*) {
    shortcutPath := GetStartupShortcutPath()
    targetExe := A_IsCompiled ? A_ScriptFullPath : A_AhkPath
    targetArgs := A_IsCompiled ? "" : ' "' . A_ScriptFullPath . '"'

    if (IsRunAtStartup()) {
        try FileDelete(shortcutPath)
        A_TrayMenu.Uncheck("Start with Windows")
        ShowFeedback("Startup: Removed from Windows boot")
    } else {
        try {
            FileCreateShortcut(targetExe, shortcutPath, A_ScriptDir, targetArgs, "Linux Middle-Click Copy Paste", , , )
            A_TrayMenu.Check("Start with Windows")
            ShowFeedback("Startup: Configured to run on boot")
        } catch as err {
            MsgBox("Failed to create startup shortcut: " . err.Message, "Error", 16)
        }
    }
}

ShowInfo(*) {
    MsgBox(
        "⚡ Middle-Click Copy-Paste (Linux Style for Windows)`n`n" .
        "• Middle-Click over any text box -> Focuses and pastes clipboard.`n" .
        "• Drag mouse or double-click text -> Automatically copies to clipboard.`n" .
        "• Shift + Middle-Click -> Quick copy anywhere.`n" .
        "• Native Middle-Click preserved everywhere else (tabs, links, autoscroll).`n`n" .
        "Configured via tray icon or config.ini.",
        "Middle-Click Copy-Paste",
        64
    )
}

; --- Xiaomi RC Bluetooth Remote Mapper ---
#Include "xiaomi-rc\XiaomiRC_Hotkeys.ahk"
