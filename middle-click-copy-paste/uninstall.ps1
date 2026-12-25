<#
.SYNOPSIS
    Uninstaller for Middle-Click Copy-Paste
#>

[CmdletBinding()]
param()

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "   Stopping and Uninstalling Middle-Click Copy-Paste...   " -ForegroundColor Yellow
Write-Host "==========================================================" -ForegroundColor Cyan

# 1. Terminate running process
Get-Process -Name "MiddleClickCopyPaste" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 400

# 2. Remove Startup Shortcut
$startupFolder = [System.Environment]::GetFolderPath([System.Environment+SpecialFolder]::Startup)
$shortcutPath = Join-Path $startupFolder "MiddleClickCopyPaste.lnk"

if (Test-Path $shortcutPath) {
    Remove-Item $shortcutPath -Force
    Write-Host "[+] Removed Startup Shortcut: $shortcutPath" -ForegroundColor Green
}

# 3. Remove from Registry Run key
$runPath = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
if (Get-ItemProperty -Path $runPath -Name 'MiddleClickCopyPaste' -ErrorAction SilentlyContinue) {
    Remove-ItemProperty -Path $runPath -Name 'MiddleClickCopyPaste' -Force
    Write-Host "[+] Removed from Windows Registry Run key." -ForegroundColor Green
}

Write-Host ""
Write-Host "✅ Middle-Click Copy-Paste successfully uninstalled and stopped." -ForegroundColor Green
