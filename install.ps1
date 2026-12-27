<#
.SYNOPSIS
    Smart Hot Corners - 1-Click Installer for Windows 11 / 10
.DESCRIPTION
    Installs HotCorners to %APPDATA%\WindowsHotCorners, configures auto-start on boot,
    and immediately launches the hot corners daemon.
#>

[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "       ⚡ Smart Hot Corners for Windows 11 / 10           " -ForegroundColor Yellow
Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host ""

$sourceDir = $PSScriptRoot
$targetDir = "E:\Windows Configurations"

# 1. Create target directory
if (-not (Test-Path $targetDir)) {
    New-Item -ItemType Directory -Path $targetDir -Force | Out-Null
    Write-Host "[+] Created install directory: $targetDir" -ForegroundColor Green
}

# 2. Stop any existing instance
Get-Process -Name HotCorners -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 500

# 3. Check for or compile HotCorners.exe
$targetExe = Join-Path $targetDir "HotCorners.exe"
$targetVD = Join-Path $targetDir "VirtualDesktop.exe"
$targetCS = Join-Path $targetDir "HotCorners.cs"

# Copy VirtualDesktop.exe
$sourceVD = Join-Path $sourceDir "VirtualDesktop.exe"
if (Test-Path $sourceVD) {
    Copy-Item $sourceVD $targetVD -Force
    Write-Host "[+] Installed VirtualDesktop.exe" -ForegroundColor Green
} else {
    Write-Warning "VirtualDesktop.exe not found in installer directory."
}

# Copy or Compile HotCorners.exe
$sourceExe = Join-Path $sourceDir "HotCorners.exe"
$sourceCS = Join-Path $sourceDir "HotCorners.cs"
$sourceIco = Join-Path $sourceDir "HotCorners.ico"
$targetIco = Join-Path $targetDir "HotCorners.ico"
$sourceCfg = Join-Path $sourceDir "HotCorners.exe.config"
$targetCfg = Join-Path $targetDir "HotCorners.exe.config"

if (Test-Path $sourceCS) {
    Copy-Item $sourceCS $targetCS -Force
}
if (Test-Path $sourceIco) {
    Copy-Item $sourceIco $targetIco -Force
}
if (Test-Path $sourceCfg) {
    Copy-Item $sourceCfg $targetCfg -Force
}

if (Test-Path $sourceCS) {
    Write-Host "[*] Compiling HotCorners.cs (x64 optimized) using built-in Windows C# compiler..." -ForegroundColor Yellow
    $csc = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
    if (-not (Test-Path $csc)) {
        throw "64-bit .NET Framework 4.8 C# compiler not found at $csc."
    }
    $cscArgs = @("/nologo", "/target:winexe", "/platform:x64", "/optimize+", "/debug-")
    if (Test-Path $sourceIco) {
        $cscArgs += "/win32icon:$sourceIco"
    }
    $cscArgs += "/out:$targetExe"
    $cscArgs += $targetCS
    & $csc @cscArgs
    if ($LASTEXITCODE -ne 0) {
        throw "HotCorners.cs compilation failed with exit code $LASTEXITCODE."
    }
    Write-Host "[+] Compiled and installed x64 HotCorners.exe" -ForegroundColor Green
} elseif (Test-Path $sourceExe) {
    Copy-Item $sourceExe $targetExe -Force
    Write-Host "[+] Installed prebuilt HotCorners.exe" -ForegroundColor Green
} else {
    throw "Neither HotCorners.exe nor HotCorners.cs found in $sourceDir."
}

# 4. Register single auto-start entry in HKCU Run (avoids duplicate CLR launch & ~10s Startup folder delay)
$startupDir = [Environment]::GetFolderPath([Environment+SpecialFolder]::Startup)
$shortcutPath = Join-Path $startupDir "HotCorners.lnk"
if (Test-Path $shortcutPath) {
    Remove-Item $shortcutPath -Force -ErrorAction SilentlyContinue
    Write-Host "[+] Removed legacy duplicate Startup shortcut: $shortcutPath" -ForegroundColor Green
}

$runPath = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
Set-ItemProperty -Path $runPath -Name 'SmartHotCorners' -Value "`"$targetExe`""
Write-Host "[+] Registered single startup entry in HKCU Run key." -ForegroundColor Green

# 5. Keep HotCorners overlay on Power saving GPU (iGPU) when in Hybrid mode
$gpuPrefPath = 'HKCU:\Software\Microsoft\DirectX\UserGpuPreferences'
if (Test-Path $gpuPrefPath) {
    Set-ItemProperty -Path $gpuPrefPath -Name $targetExe -Value 'GpuPreference=1;' -ErrorAction SilentlyContinue
    Write-Host "[+] Set Power saving GPU preference for HotCorners.exe." -ForegroundColor Green
}

# 6. Launch the Hot Corners daemon immediately outside current job context
$res = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{CommandLine = "`"$targetExe`""}
if ($res.ReturnValue -eq 0) {
    Write-Host "[+] HotCorners launched successfully! (PID: $($res.ProcessId))" -ForegroundColor Green
} else {
    Start-Process -FilePath $targetExe -WorkingDirectory $targetDir
    Write-Host "[+] HotCorners launched via Start-Process." -ForegroundColor Green
}

Write-Host ""
Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "  🎉 Installation Complete! Hot Corners is now active!   " -ForegroundColor Green
Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host ""
Write-Host "Mappings:" -ForegroundColor White
Write-Host "  ↖️  Top-Left Corner       --> Task View (Win + Tab) + Scroll Desktops" -ForegroundColor Cyan
Write-Host "  🖐️  Explorer 2-Finger Swipe --> Back / Forward + Chrome-style indicator" -ForegroundColor Cyan
Write-Host "  ⌨️  F1 / F9 / F10         --> Alt+Tab / Desktop Left / Desktop Right" -ForegroundColor Cyan
Write-Host "  ⬇️  Bottom Corners        --> Untouched stock Windows native behavior" -ForegroundColor Cyan
Write-Host ""
Write-Host "It will automatically start on every reboot." -ForegroundColor Yellow
Write-Host ""

