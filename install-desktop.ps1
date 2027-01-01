# CutVelo Local PC Installer & Updater (Windows 10/11)
# Runs CutVelo on your PC's own RAM & CPU (1080p/4K @ 60fps) — no git required.
$ErrorActionPreference = "Stop"

Write-Host ""
Write-Host "=== CutVelo Local PC Setup (Own RAM · 1080p/4K 60fps) ===" -ForegroundColor Green

$installDir = Join-Path $env:USERPROFILE "CutVelo-Desktop"
$zipPath    = Join-Path $env:TEMP "cutvelo-main.zip"
$extractDir = Join-Path $env:TEMP "cutvelo-extract"

# 1. Ensure uv is installed (manages Python & dependencies automatically)
$env:PATH = "$env:USERPROFILE\.local\bin;$env:USERPROFILE\.cargo\bin;$env:PATH"
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "[1/4] Installing uv (fast Python runner)..." -ForegroundColor Cyan
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    $env:PATH = "$env:USERPROFILE\.local\bin;$env:USERPROFILE\.cargo\bin;$env:PATH"
} else {
    Write-Host "[1/4] uv already installed." -ForegroundColor DarkGray
}

# 2. Ensure FFmpeg is installed
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    Write-Host "[2/4] Installing FFmpeg via winget..." -ForegroundColor Cyan
    try {
        winget install -e --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements --silent
    } catch {
        Write-Host "  (winget FFmpeg install returned a warning — checking PATH...)" -ForegroundColor Yellow
    }
    $machinePath = [System.Environment]::GetEnvironmentVariable("Path", "Machine")
    $userPath    = [System.Environment]::GetEnvironmentVariable("Path", "User")
    $env:PATH    = "$env:USERPROFILE\.local\bin;$userPath;$machinePath"
} else {
    Write-Host "[2/4] FFmpeg already installed." -ForegroundColor DarkGray
}

# 3. Download latest CutVelo code from GitHub (preserving existing data/ folder)
Write-Host "[3/4] Downloading latest CutVelo Desktop to $installDir ..." -ForegroundColor Cyan
if (Test-Path $zipPath)    { Remove-Item $zipPath -Force }
if (Test-Path $extractDir) { Remove-Item $extractDir -Recurse -Force }

Invoke-WebRequest -Uri "https://github.com/Wakssss/Relay-cloud/archive/refs/heads/main.zip" -OutFile $zipPath -UseBasicParsing
Expand-Archive -Path $zipPath -DestinationPath $extractDir -Force

$srcRoot = Join-Path $extractDir "Relay-cloud-main"
if (-not (Test-Path $installDir)) { New-Item -ItemType Directory -Path $installDir | Out-Null }

Get-ChildItem -Path $srcRoot -Force | Where-Object { $_.Name -ne "data" } | ForEach-Object {
    $dest = Join-Path $installDir $_.Name
    if ($_.PSIsContainer) {
        if (Test-Path $dest) { Remove-Item $dest -Recurse -Force }
        Copy-Item -Path $_.FullName -Destination $dest -Recurse -Force
    } else {
        Copy-Item -Path $_.FullName -Destination $dest -Force
    }
}

Remove-Item $zipPath -Force -ErrorAction SilentlyContinue
Remove-Item $extractDir -Recurse -Force -ErrorAction SilentlyContinue

# 4. Create Desktop Shortcut
Write-Host "[4/4] Creating Desktop shortcut 'CutVelo Local PC'..." -ForegroundColor Cyan
try {
    $desktop = [Environment]::GetFolderPath("Desktop")
    $lnkPath = Join-Path $desktop "CutVelo Local PC.lnk"
    $wsh = New-Object -ComObject WScript.Shell
    $sc = $wsh.CreateShortcut($lnkPath)
    $sc.TargetPath = Join-Path $installDir "start.cmd"
    $sc.WorkingDirectory = $installDir
    $sc.Description = "CutVelo Local PC (Own RAM · 4K 60fps HDR)"
    $icoPath = Join-Path $installDir "static\cutvelo.ico"
    if (Test-Path $icoPath) { $sc.IconLocation = $icoPath }
    $sc.Save()
} catch {
    Write-Host "  (Could not create Desktop shortcut automatically — you can run $installDir\start.cmd directly.)" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "Done! Starting CutVelo Local PC on http://127.0.0.1:8767 ..." -ForegroundColor Green
Write-Host "Look for 'Local PC · Own RAM' in the bottom-left corner." -ForegroundColor Green
Write-Host ""
Start-Process -FilePath (Join-Path $installDir "start.cmd") -WorkingDirectory $installDir
