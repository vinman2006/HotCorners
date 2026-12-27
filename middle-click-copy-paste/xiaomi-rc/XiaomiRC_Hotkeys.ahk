#Requires AutoHotkey v2.0

; Xiaomi RC AutoHotkey v2 Integration
; ------------------------------------
; Automatically detects Bluetooth connection of Xiaomi RC (VID 0x2717 / PID 0x32B9)
; and runs xiaomi_rc_mapper.py silently in the background.
;
; Standalone: run this file directly (auto-calls XiaomiRC_Init()).
; Included:   #Include "xiaomi-rc\XiaomiRC_Hotkeys.ahk" and call XiaomiRC_Init()
;             after BuildTrayMenu() so tray menu items are preserved.

XiaomiRC_EnsureState() {
    global XiaomiRC_Dir, XiaomiRC_Script, XiaomiRC_Config
    global XiaomiRC_PID, XiaomiRC_Paused, XiaomiRC_Initialized
    if !IsSet(XiaomiRC_Dir) || (XiaomiRC_Dir = "") {
        SplitPath(A_LineFile, , &dir)
        XiaomiRC_Dir := dir
        XiaomiRC_Script := dir "\xiaomi_rc_mapper.py"
        XiaomiRC_Config := dir "\xiaomi_rc_config.json"
    }
    if !IsSet(XiaomiRC_PID)
        XiaomiRC_PID := 0
    if !IsSet(XiaomiRC_Paused)
        XiaomiRC_Paused := false
    if !IsSet(XiaomiRC_Initialized)
        XiaomiRC_Initialized := false
}

XiaomiRC_FindPythonW() {
    candidates := [
        EnvGet("LocalAppData") "\Programs\Python\Python312\pythonw.exe",
        "pythonw.exe",
        "python.exe"
    ]
    for _, path in candidates {
        if InStr(path, "\") && FileExist(path)
            return path
        if !InStr(path, "\")
            return path
    }
    return "pythonw.exe"
}

XiaomiRC_StartMapper(*) {
    global XiaomiRC_PID, XiaomiRC_Script, XiaomiRC_Config, XiaomiRC_Dir, XiaomiRC_Paused
    XiaomiRC_EnsureState()
    if XiaomiRC_Paused
        return
    if XiaomiRC_PID && ProcessExist(XiaomiRC_PID)
        return
    if !FileExist(XiaomiRC_Script)
        return
    py := XiaomiRC_FindPythonW()
    cmd := '"' py '" "' XiaomiRC_Script '" --poll-sec 0.5 --config "' XiaomiRC_Config '"'
    Run(cmd, XiaomiRC_Dir, "Hide", &pid)
    XiaomiRC_PID := pid
}

XiaomiRC_StopMapper(*) {
    global XiaomiRC_PID
    XiaomiRC_EnsureState()
    if XiaomiRC_PID && ProcessExist(XiaomiRC_PID) {
        ProcessClose(XiaomiRC_PID)
        ProcessWaitClose(XiaomiRC_PID, 2)
    }
    XiaomiRC_PID := 0
}

XiaomiRC_RestartMapper(*) {
    global XiaomiRC_Paused
    XiaomiRC_EnsureState()
    XiaomiRC_StopMapper()
    XiaomiRC_Paused := false
    try A_TrayMenu.Uncheck("Pause Xiaomi RC")
    XiaomiRC_StartMapper()
}

XiaomiRC_TogglePause(*) {
    global XiaomiRC_Paused
    XiaomiRC_EnsureState()
    XiaomiRC_Paused := !XiaomiRC_Paused
    if XiaomiRC_Paused {
        XiaomiRC_StopMapper()
        A_TrayMenu.Check("Pause Xiaomi RC")
    } else {
        A_TrayMenu.Uncheck("Pause Xiaomi RC")
        XiaomiRC_StartMapper()
    }
}

XiaomiRC_EditConfig(*) {
    global XiaomiRC_Config
    XiaomiRC_EnsureState()
    if FileExist(XiaomiRC_Config)
        Run('notepad.exe "' XiaomiRC_Config '"')
}

XiaomiRC_KeepAlive() {
    global XiaomiRC_PID, XiaomiRC_Paused
    XiaomiRC_EnsureState()
    if !XiaomiRC_Paused && (!XiaomiRC_PID || !ProcessExist(XiaomiRC_PID))
        XiaomiRC_StartMapper()
}

XiaomiRC_Init() {
    global XiaomiRC_Initialized
    XiaomiRC_EnsureState()
    if XiaomiRC_Initialized
        return
    XiaomiRC_Initialized := true

    A_TrayMenu.Add()
    A_TrayMenu.Add("Xiaomi RC: Edit Config", XiaomiRC_EditConfig)
    A_TrayMenu.Add("Xiaomi RC: Restart Mapper", XiaomiRC_RestartMapper)
    A_TrayMenu.Add("Pause Xiaomi RC", XiaomiRC_TogglePause)

    OnExit((*) => XiaomiRC_StopMapper())
    XiaomiRC_StartMapper()
    SetTimer(XiaomiRC_KeepAlive, 5000)
}

; Run automatically only when launched standalone (not #Included).
if (A_ScriptFullPath = A_LineFile) {
    A_IconTip := "Xiaomi RC: Auto-detect active"
    XiaomiRC_Init()
}
