<#
.SYNOPSIS
    1-Click Installer for Linux-Style Middle-Click Copy-Paste on Windows
.DESCRIPTION
    Configures auto-start on Windows boot and immediately launches the background daemon.
#>

[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "   ⚡ Linux Middle-Click Copy-Paste for Windows 11/10     " -ForegroundColor Yellow
Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host ""

$scriptDir = $PSScriptRoot
$exePath = Join-Path $scriptDir "MiddleClickCopyPaste.exe"
$ahkPath = Join-Path $scriptDir "MiddleClickCopyPaste.ahk"
$startupFolder = [System.Environment]::GetFolderPath([System.Environment+SpecialFolder]::Startup)
$shortcutPath = Join-Path $startupFolder "MiddleClickCopyPaste.lnk"

# 1. Stop any currently running instance
Get-Process -Name "MiddleClickCopyPaste" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 400

# 2. Check if exe exists, or compile if needed
if (-not (Test-Path $exePath)) {
    Write-Host "[*] Compiling MiddleClickCopyPaste.ahk..." -ForegroundColor Yellow
    $ahk2exe = "C:\Program Files\AutoHotkey\Compiler\Ahk2Exe.exe"
    $baseExe = "C:\Program Files\AutoHotkey\v2\AutoHotkey64.exe"
    if ((Test-Path $ahk2exe) -and (Test-Path $baseExe)) {
        & $ahk2exe /in $ahkPath /out $exePath /base $baseExe
        Write-Host "[+] Compiled successfully: $exePath" -ForegroundColor Green
    } else {
        Write-Warning "Ahk2Exe compiler not found. Will use AutoHotkey launcher directly."
    }
}

# 3. Create Startup Shortcut
$wscript = New-Object -ComObject WScript.Shell
$shortcut = $wscript.CreateShortcut($shortcutPath)
if (Test-Path $exePath) {
    $shortcut.TargetPath = $exePath
    $shortcut.WorkingDirectory = $scriptDir
} else {
    $shortcut.TargetPath = "C:\Program Files\AutoHotkey\v2\AutoHotkey64.exe"
    $shortcut.Arguments = "`"$ahkPath`""
    $shortcut.WorkingDirectory = $scriptDir
}
$shortcut.Description = "Linux Middle-Click Copy Paste for Windows"
$shortcut.Save()
Write-Host "[+] Created Startup Shortcut: $shortcutPath" -ForegroundColor Green

# 4. Register in HKCU Run Key (redundant backup to startup folder)
$runPath = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
Set-ItemProperty -Path $runPath -Name 'MiddleClickCopyPaste' -Value "`"$exePath`""
Write-Host "[+] Registered in Windows Registry Run key." -ForegroundColor Green

# 5. Launch daemon detached using Task Scheduler
$taskName = "LaunchMiddleClickCopyPaste"
schtasks /create /tn $taskName /tr "`"$exePath`"" /sc ONCE /st 23:59 /f | Out-Null
schtasks /run /tn $taskName | Out-Null
Start-Sleep -Milliseconds 500
schtasks /delete /tn $taskName /f | Out-Null

Start-Sleep -Milliseconds 600
$running = Get-Process -Name "MiddleClickCopyPaste" -ErrorAction SilentlyContinue

if ($running) {
    Write-Host "[+] Daemon is actively running! (PID: $($running.Id))" -ForegroundColor Green
} else {
    Start-Process -FilePath $exePath -WorkingDirectory $scriptDir
    Write-Host "[+] Daemon launched via Start-Process." -ForegroundColor Green
}

Write-Host ""
Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "  🎉 Installation Complete! Middle-Click Paste is ACTIVE! " -ForegroundColor Green
Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "How to use:" -ForegroundColor White
Write-Host "  • Hover over any text box / input / terminal -> Middle-Click to PASTE" -ForegroundColor Cyan
Write-Host "  • Drag mouse over text or double-click -> Automatically COPIES" -ForegroundColor Cyan
Write-Host "  • Shift + Middle-Click -> Quick copy anywhere" -ForegroundColor Cyan
Write-Host "  • Everywhere else (tabs, links, autoscroll) -> Native middle-click works untouched" -ForegroundColor Cyan
Write-Host ""
