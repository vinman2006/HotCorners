# Xiaomi RC Mapper & Local Voice Engine for Windows

Zero-overhead raw HID button mapper, context-aware media/desktop controller, and local offline voice command engine for the **Xiaomi RC** Bluetooth LE remote (`VID 0x2717` / `PID 0x32B9` / `REV 0x0009`).

Hosted automatically by [XiaomiRC_Hotkeys.ahk](XiaomiRC_Hotkeys.ahk) inside `MiddleClickCopyPaste.ahk` (with system tray controls and 5-second keep-alive respawn).

---

## What Has Been Achieved

- **Direct Raw HID Pipeline:** Reads Xiaomi RC Consumer Control reports (`ReportID=1`, `UP=0x000C`) directly with Win32 `ctypes` — no third-party HID drivers, auto-detects Bluetooth connect/disconnect, and reconnects automatically.
- **Context-Aware Smart Buttons:** Uses on-demand Win32 foreground window & process inspection (`0%` background CPU) so buttons adapt between video players, chat/editor windows, and the desktop.
- **Dual-Action Power Button (Modern Standby Safe):** Supports single-press **Sleep** and double-press **Shutdown** on Windows 11 S0 Modern Standby laptops (where `SetSuspendState` fails silently).
- **Hybrid Assistant Button (`assistant_smart`):**
  - **Inside a text box:** Drives Wispr Flow dictation (tap `Ctrl+Win+Space` toggle, hold `Ctrl+Win` push-to-talk, double-tap `Esc` to exit the text box).
  - **Outside a text box:** Runs an offline CPU speech engine (`sherpa-onnx` Moonshine Tiny INT8, **186 command phrases**) with a live double-buffered Win32 sound-wave pill overlay, hibernating microphone, and RAM/app-aware model auto-unload.
- **Automatic Google App Search (No Wake Prefix):** Spoken questions (or any non-shortcut while holding the Assistant button outside a text box) automatically ensure the installed Windows **Google** app (`WGA`) is running, open it via `F8`, paste the punctuated transcript (preserving & restoring your clipboard), and submit it.
- **Performance Optimization Without Feature Cuts:** Reduced commit memory by **67% (`-353.5 MB`)**, cut thread count from **`28` → `11`**, sped up Core Audio volume control **35×**, and sped up resource monitoring **10.5×**.
- **Headless Rotating Diagnostics:** Logs events (`PRESS`, `RELEASE`, `held=<ms>`, `CONTEXT`, `POWER`, `VOICE`) to `xiaomi_rc.log` (capped at `256 KB`), since `pythonw.exe` has no console.

---

## Button Mappings (`xiaomi_rc_config.json`)

| Remote Button | HID Code | In Video / Streaming Tab | Outside Video Player |
| :--- | :--- | :--- | :--- |
| **D-Pad Up / Down** | `0x000C:0x0042` / `0x0043` | `Up` / `Down` arrow | `Up` / `Down` arrow |
| **D-Pad Left / Right** | `0x000C:0x0044` / `0x0045` | Single `Left` / `Right` tap (`repeat: false`, `220ms` cooldown) | Single `Left` / `Right` tap |
| **OK / Center** | `0x000C:0x0041` | `k` on YouTube; `Space` on Netflix, Prime Video, Hotstar, JioHotstar, Twitch, Vimeo, Coursera, Udemy, Bilibili, Disney+, Plex, VLC, MPV, PotPlayer, Media Player | `Enter` (send message / confirm) |
| **Netflix** | `0x000C:0x01B8` | `Shift + ,` (`<`, slower) | `Ctrl + Win + Left` (previous desktop) |
| **Prime Video** | `0x000C:0x006C` | `Shift + .` (`>`, faster) | `Ctrl + Win + Right` (next desktop) |
| **Apps** | `0x000C:0x01A2` | `Win` (Start menu, `repeat: false`) | `Win` (Start menu) |
| **Back** | `0x000C:0x0224` | `Alt + Left` (native `VK_BROWSER_BACK` suppressed) | `Alt + Left` |
| **Home** | `0x000C:0x0223` | Native passthrough (`VK_BROWSER_HOME`) | Native passthrough |
| **Volume + / −** | `0x000C:0x00E9` / `0x00EA` | Core Audio `±1%` (`220ms` cooldown, `0.55s` hold delay, `0.18s` repeat, native suppressed) | Core Audio `±1%` |
| **Power** | `0x000C:0x0030` | Single press: **Sleep** (after `0.55s` window) · Double press: **Shutdown** (`2s` delay, `shutdown /a` cancels) | Same |
| **Assistant** | `0x000C:0x00CF` | In text box: Wispr Flow (`tap` toggle, `hold` push-to-talk, `2× tap` `Esc`) | Local voice commands + automatic Google app (`F8`) search |

**Matched browser executables:** `brave.exe`, `chrome.exe`, `msedge.exe`, `firefox.exe`, `opera.exe`, `arc.exe`, `zen.exe`.  
**Matched media players:** `vlc.exe`, `mpv.exe`, `potplayermini64.exe`, `potplayermini.exe`, `wmplayer.exe`, `video.ui.exe`, `microsoft.media.player.exe`.

---

## Key Changes Implemented

### 1. Context-Aware Actions & Desktop Switching
- Added `get_foreground_context()`, `resolve_context_key()`, and `action: "context_key"` in [xiaomi_rc_mapper.py](xiaomi_rc_mapper.py).
- **Center (`0x000C:0x0041`)** sends `k` on YouTube, `Space` on other streaming/media players, and `Enter` everywhere else (chat/AI/T3 Code/desktop).
- **Netflix (`0x000C:0x01B8`)** and **Prime Video (`0x000C:0x006C`)** send `Shift+<` / `Shift+>` inside video players and switch virtual desktops (`Ctrl+Win+Left` / `Ctrl+Win+Right`) outside video players, with `150ms` bounce cooldown.

### 2. Power Button Double-Tap & S0 Modern Standby Sleep
- Added `DoubleTapTracker` (`0.55s` window, `150ms` bounce cooldown, `1.0s` lockout, cleared on disconnect/exit so stale timers never fire).
- Added `is_modern_standby()` (`GetPwrCapabilities` checking `AoAc` with no S1–S3) so `trigger_sleep()` sends `SendMessageTimeoutW(HWND_BROADCAST, WM_SYSCOMMAND, SC_MONITORPOWER, 2)` on S0 Modern Standby laptops and falls back to `SetSuspendState(0, 0, 0)` on classic S3 systems.
- Double-press triggers `shutdown /s /t 2 /c "Xiaomi RC double-press: shutting down"`.
- Added `suppress_native_power` (`VK_SLEEP`, `0x5F`) support to `NativeKeySuppressor`.

### 3. Left / Right Arrow Seek Verification
- Set `"tap": true`, `"repeat": false`, and `"cooldown_ms": 220` on `0x000C:0x0044` and `0x000C:0x0045` to eliminate delayed BLE release repeats.
- Verified with a temporary `WH_KEYBOARD_LL` trace (since removed) and an A/B `"ignore"` test that:
  - The remote emits strictly **one** `VK_LEFT` (`0x25`, scan `0x4B`) or `VK_RIGHT` (`0x27`, scan `0x4D`) down/up pair per press.
  - Windows/Brave does **not** natively translate Consumer `0x0044`/`0x0045` into duplicate seeks.
  - Any `±8s` / `±10s` jump in YouTube matches the laptop keyboard's own arrow keys (YouTube scales arrow seeks with playback speed, e.g., `5s` at `1×`, `~8s` at `1.5×`, `10s` at `2×`).

### 4. Local Voice Command Engine (`voice_command.py` & `voice_commands.json`)
- **Text-box detection (`is_in_text_box`):** Fast Win32 terminal / `GetGUIThreadInfo` class checks first, then Windows UI Automation (`EditControl`, editable `ComboBoxControl`, editable `DocumentControl`) for browser/Electron/TipTap editors.
- **Offline STT & command routing:** `sherpa-onnx` Moonshine Tiny INT8 (`num_threads: 1`), `186` phrases across fullscreen, playback, mute, volume (`±10%` and regex `volume up/down by N`), seek, speed, captions, theater mode, focus text/search box, T3 Code new thread, app/tab switching, scrolling, screenshot, and cancel.
- **Resource & privacy optimizations:**
  - `hibernate_mic: true` keeps the Windows microphone closed when idle and releases it immediately upon stopping so the taskbar mic indicator turns off right away.
  - `auto_unload` monitors RAM % and visible user app count (ignoring cloaked/background apps) to unload the ONNX model under heavy load and reload automatically once load settles — plus instant on-demand wake if triggered while unloaded.
  - Double-buffered Win32 `PillToast` with live 9-bar RMS waveform, cached GDI brushes/fonts/backbuffer, and native `SetTimer` auto-hide (no per-toast threads).

### 5. Natural Question & Hold Fallback → Windows Google App (`F8`)
- Added `is_question_text()` before substring/fuzzy shortcut matching so spoken questions (containing `?` or starting with `who`/`what`/`when`/`where`/`why`/`how`/`which`/`is`/`are`/`do`/`does`/`can`/`could`/`would`/`should`/`explain`/`define`/`weather`/etc.) never misfire as shortcuts like `fullscreen` or `focus_text_box`.
- Exact shortcuts (including polite prefixes like `"can you pause"`) and `"cancel"` still take priority.
- **Hold fallback:** Holding the Assistant button outside a text box and saying any other non-shortcut (or `>= 6` words) also routes to the Google app, while non-question accidental tap noise stays safely ignored.
- **`_google_app_search()`:**
  1. Checks `FindWindowW("WGAWebviewWindowClass_Main", None)`. If not running, starts `%LOCALAPPDATA%\Google\Google\latest\google.exe --start_hidden` and waits for initialization.
  2. Presses `F8` and waits until `google.exe` / `WGAWebviewWindowClass_Main` holds foreground focus (so it never pastes into the wrong app).
  3. Saves existing clipboard text → writes punctuated `raw_text` via Win32 `CF_UNICODETEXT` (zero extra dependencies) → sends `Ctrl+A`, `Ctrl+V`, `Enter` → restores the previous clipboard text after `450ms` if unchanged.
- Fixed hold-recording cutoff by passing `is_holding` into `voice_engine.poll()`, allowing up to `max_hold_record_sec: 15.0` while holding.

### 6. Performance Optimizations & Bug Fixes
- **Single-thread BLAS before `numpy` import:** Set `OPENBLAS_NUM_THREADS=1`, `OMP_NUM_THREADS=1`, `MKL_NUM_THREADS=1`, `NUMEXPR_NUM_THREADS=1` at module entry in both [xiaomi_rc_mapper.py](xiaomi_rc_mapper.py) and [voice_command.py](voice_command.py) — eliminates OpenBLAS's ~355 MB commit reservations and idle thread pool.
- **Single-thread ONNX Runtime (`num_threads: 1`):** Moonshine Tiny decode is faster and dramatically leaner on 1 thread than 4 (eliminating thread-pool sync overhead: `31.7 ms` wall / `31.2 ms` CPU vs. `97.1 ms` / `704.7 ms` CPU on a `1.5 s` clip).
- **Cached Core Audio COM endpoint (`_VOL_TLS`):** Per-thread cached `IAudioEndpointVolume` with automatic re-acquisition on output device change (no per-press `CoCreateInstance`/`Activate`).
- **Batched `SendInput` + scan-code cache:** `_SCAN_CACHE` and `_INPUT_SIZE` precomputed; `send_key_tap` sends down+up in 1 syscall; `send_hotkey`, `send_keys_down`, and `send_keys_up` batch arrays.
- **Adaptive HID event loop:** `WaitForSingleObject` sleeps up to `250ms` when idle (still waking in `<1ms` on HID input) and switches to tight deadline-based waits when timers, repeats, or voice recording are active.
- **Zero-allocation hot paths:** Reused `HidP_GetUsagesEx` buffers, skipped `sorted()` for single-key reports, short-circuited unchanged HID states, persistent buffered `EventLogger` handle, `np.dot` RMS without temp arrays, pre-compiled regexes, lazy-cached `uiautomation`, bounded `pid → exe_name` cache (`_PROC_CACHE`) + `GetWindowTextLengthW == 0` short-circuit, and `score_cutoff` + `ratio >= 95.0` pruning for `rapidfuzz`.
- **Suppression case-mismatch bug fix:** Standardized `usage_key()` to uppercase `0X...` and matched `code.upper()` in `execute_action()` so `mark_home()` / `mark_back()` / `mark_power()` always trigger properly.

### Verified Benchmarks (Live Process + Micro-Benchmarks)

| Metric | Before | After | Change |
| :--- | ---: | ---: | :--- |
| **Private / Commit RAM** (`pythonw.exe`) | `526.0 MB` | **`172.5 MB`** | **-353.5 MB (-67%)** |
| **Threads** (`pythonw.exe`) | `28` (initial) / `22` | **`11`** | **-50% to -61%** |
| **`adjust_master_volume`** | `3.82 ms` | **`0.11 ms`** | **35× faster** |
| **`get_system_load`** (every 5s) | `1.69 ms` | **`0.16 ms`** | **10.5× faster** |
| **`1.5 s` voice decode** (`num_threads` `4` → `1`) | `97.1 ms` / `704.7 ms` CPU | **`31.7 ms` / `31.2 ms` CPU** | **3.1× faster / 22.6× less CPU** |
| **Moonshine model load** | `1484 ms` | **`1196 ms`** | **-19%** |

---

## Files

| File | Purpose |
| :--- | :--- |
| `xiaomi_rc_mapper.py` | Raw HID listener, `WH_KEYBOARD_LL` native suppressor, cached Core Audio volume, batched `SendInput`, `context_key`, `double_tap`, `assistant_smart`, rotating `EventLogger` |
| `xiaomi_rc_config.json` | Button mappings, suppression toggles, cooldown/repeat tuning, Power double-tap settings |
| `voice_command.py` | Local `sherpa-onnx` STT engine, UIA text-box detector, hibernating mic, auto-unload monitor, `PillToast` waveform overlay, question detector, Google app (`F8`) launcher |
| `voice_commands.json` | `186` command phrases, STT/VAD settings, `auto_unload` thresholds, and Google app search settings |
| `XiaomiRC_Hotkeys.ahk` | AutoHotkey v2 tray host (`Edit Config`, `Restart Mapper`, `Pause Xiaomi RC`, 5s keep-alive) |
| `start_xiaomi_rc.bat` | Standalone launcher |

---

## Useful Commands

```powershell
# Check Bluetooth connection status (exit 0 = connected, 1 = disconnected)
python xiaomi_rc_mapper.py --status

# Inspect raw button HID usage codes without triggering actions
python xiaomi_rc_mapper.py --learn

# Watch live button/context/voice events
Get-Content xiaomi_rc.log -Wait -Tail 30

# Cancel a pending double-press shutdown during the 2-second grace window
shutdown /a
```

## Key Settings in `voice_commands.json`

| Key | Default | Description |
| :--- | :---: | :--- |
| `num_threads` | `1` | ONNX Runtime CPU threads for Moonshine Tiny (fastest & lowest CPU) |
| `hibernate_mic` | `true` | Keep microphone closed when idle |
| `auto_unload.enabled` | `true` | Unload STT model under heavy RAM/app load (`>=80%` RAM or `>=5` apps) |
| `max_record_sec` | `4.5` | Tap-mode max recording duration (seconds) |
| `max_hold_record_sec` | `15.0` | Hold-mode max recording duration (seconds) |
| `google_search_fallback` | `true` | Send questions & unmatched hold utterances to Google app |
| `google_search_submit` | `true` | Press `Enter` automatically after pasting into Google app (`false` = paste only) |
| `google_search_on_tap_questions` | `true` | Also trigger Google app search on detected questions in tap mode |
| `google_app_hotkey` | `"f8"` | Global shortcut configured in the installed Google app |
