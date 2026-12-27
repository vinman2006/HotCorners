# ⚡ Linux-Style Middle-Click Copy-Paste for Windows 11 / 10

Replicates the beloved Linux X11 / Wayland primary selection copy-paste mechanism on Windows, with zero interference to native mouse behaviors.

---

## 🎯 How It Works

1. **Intelligent Text Box Recognition**:
   - Detects when the cursor is an **I-Beam** (`A_Cursor = "IBeam"`), which activates universally across Chrome, Edge, Firefox, VS Code, Discord, Slack, Word, Notepad, etc.
   - Also detects native Win32 controls (`Edit`, `RichEdit`, `Scintilla`, `TextBox`) and terminal consoles (`Windows Terminal`, `cmd`, `PowerShell`).
   - Uses AutoHotkey v2 `#HotIf` to **only** intercept middle-click when positioned over an editable text area.

2. **Zero False Positives & Native Function Preservation**:
   - **Browser Links**: Middle-clicking links still opens them in a new tab.
   - **Browser Tabs**: Middle-clicking tabs still closes them.
   - **Page Scrolling**: Middle-clicking blank web page background still activates smooth auto-scroll.
   - **3D / Games**: Middle-click panning/orbit in Blender, CAD, or games remains 100% untouched.

3. **Linux-Style Copying**:
   - **Drag-to-Copy**: Highlighting text by dragging the left mouse button automatically copies the selection to the clipboard upon release.
   - **Double-Click Word**: Double-clicking a word in an editable or selectable text area automatically copies the word.
   - **Shift + Middle-Click**: Instant fallback hotkey to force copy whatever is currently selected.

4. **Feedback & Settings**:
   - Displays a clean, non-intrusive tooltip (`📋 Pasted!`, `📋 Copied!`) for 600ms.
   - System Tray Icon menu lets you toggle features on the fly without restarting.
   - Settings are persisted in `config.ini`.

---

## 🚀 Quick Start

### 1-Click Install
Run `install.bat` (or right-click `install.ps1` -> *Run with PowerShell*).
- Adds the program to your Windows Startup folder (`shell:startup`).
- Starts the background daemon immediately.

### Manual Run
Double-click `MiddleClickCopyPaste.exe` (or run `MiddleClickCopyPaste.ahk` with AutoHotkey v2).

### Uninstall
Run `uninstall.bat` to stop the background process and remove the startup shortcut.

---

## ⚙️ Configuration (`config.ini`)

| Setting | Default | Description |
| :--- | :---: | :--- |
| `MiddleClickPaste` | `1` | Enable/Disable middle-click pasting into text boxes |
| `AutoCopyOnSelect` | `1` | Enable/Disable auto-copying when dragging mouse over text |
| `DoubleClickToCopy` | `1` | Enable/Disable auto-copying on word double-click |
| `ShowTooltips` | `1` | Enable/Disable unobtrusive `📋 Copied!` / `📋 Pasted!` tooltips |

---

## Xiaomi RC Companion (`xiaomi-rc/`)

`MiddleClickCopyPaste.ahk` also hosts the **Xiaomi RC Bluetooth remote mapper & local voice engine** (`#Include "xiaomi-rc\XiaomiRC_Hotkeys.ahk"`). See [xiaomi-rc/README.md](xiaomi-rc/README.md) for full documentation, button mappings, voice/Google app search behavior, configuration options, and measured performance benchmarks.
