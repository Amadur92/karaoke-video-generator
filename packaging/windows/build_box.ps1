param(
    [string]$Python = "py",
    [string]$FfmpegDir = ""
)

$ErrorActionPreference = "Stop"

$Root = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$Venv = Join-Path $Root ".packaging-venv-win"
$WorkerDir = Join-Path $Root "worker"
$BuildDir = Join-Path $Root "packaging\build\windows-worker"
$BoxDir = Join-Path $Root "packaging\dist\KaraokeGenerator-windows"

if (!(Test-Path $Venv)) {
    & $Python -m venv $Venv
}

$Py = Join-Path $Venv "Scripts\python.exe"
$PyInstaller = Join-Path $Venv "Scripts\pyinstaller.exe"

& $Py -m pip install --upgrade pip wheel "setuptools<82"
if ($LASTEXITCODE -ne 0) { throw "Could not prepare the packaging environment." }
# Install CUDA wheels even on a build runner with no NVIDIA hardware.
# The runtime also supports CPU inference on machines without a driver.
& $Py -m pip install --no-cache-dir "torch==2.8.0+cu128" "torchaudio==2.8.0+cu128" --index-url https://download.pytorch.org/whl/cu128
if ($LASTEXITCODE -ne 0) { throw "Installing CUDA-enabled PyTorch failed." }
& $Py -m pip install -r (Join-Path $WorkerDir "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Installing the worker dependencies failed." }
& $Py -c "import torch, torchaudio; assert torch.version.cuda == '12.8', torch.__version__"
if ($LASTEXITCODE -ne 0) { throw "Expected PyTorch built for CUDA 12.8." }

if (Test-Path $BuildDir) {
    Remove-Item $BuildDir -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $BuildDir | Out-Null

& $PyInstaller `
    --noconfirm `
    --clean `
    --onedir `
    --name karaoke_worker `
    --distpath (Join-Path $BuildDir "dist") `
    --workpath (Join-Path $BuildDir "build") `
    --specpath $BuildDir `
    --collect-all numpy `
    --collect-binaries torch `
    --collect-data whisper `
    --add-data "$Root\desktop_app\assets\Montserrat-Regular.ttf;." `
    --add-data "$Root\desktop_app\assets\Montserrat-Bold.ttf;." `
    --add-data "$Root\desktop_app\assets\Montserrat-Black.ttf;." `
    (Join-Path $WorkerDir "karaoke_worker.py")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed to build the worker." }

Push-Location (Join-Path $Root "desktop_app")
$metadata = cargo metadata --format-version 1 --no-deps | ConvertFrom-Json
$TargetDir = $metadata.target_directory
$AppVersion = $metadata.packages[0].version
$ReleaseDir = Join-Path $TargetDir "release"
Remove-Item (Join-Path $ReleaseDir "desktop_app.exe") -Force -ErrorAction SilentlyContinue
Remove-Item (Join-Path $ReleaseDir "karaoke_render.exe") -Force -ErrorAction SilentlyContinue
cargo build --release

$GuiExe = Join-Path $ReleaseDir "desktop_app.exe"
$ExeBytes = [System.IO.File]::ReadAllBytes($GuiExe)
$VersionBytes = [System.Text.Encoding]::UTF8.GetBytes($AppVersion)
$VersionFound = $false
for ($i = 0; $i -le $ExeBytes.Length - $VersionBytes.Length; $i++) {
    $matched = $true
    for ($j = 0; $j -lt $VersionBytes.Length; $j++) {
        if ($ExeBytes[$i + $j] -ne $VersionBytes[$j]) {
            $matched = $false
            break
        }
    }
    if ($matched) {
        $VersionFound = $true
        break
    }
}

if (-not $VersionFound) {
    throw "Built desktop_app.exe does not contain expected version '$AppVersion'."
}
Pop-Location

if (Test-Path $BoxDir) {
    Remove-Item $BoxDir -Recurse -Force
}
New-Item -ItemType Directory -Force -Path (Join-Path $BoxDir "worker") | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $BoxDir "bin") | Out-Null

Copy-Item (Join-Path $TargetDir "release\desktop_app.exe") (Join-Path $BoxDir "Karaoke Generator.exe")
Copy-Item (Join-Path $TargetDir "release\karaoke_render.exe") (Join-Path $BoxDir "worker\karaoke_render.exe")
Copy-Item (Join-Path $BuildDir "dist\karaoke_worker\*") (Join-Path $BoxDir "worker") -Recurse

if ($FfmpegDir -eq "") {
    $ffmpeg = Get-Command ffmpeg.exe -ErrorAction SilentlyContinue
    $ffprobe = Get-Command ffprobe.exe -ErrorAction SilentlyContinue
    if ($null -eq $ffmpeg -or $null -eq $ffprobe) {
        throw "Pass -FfmpegDir C:\path\to\ffmpeg\bin or add ffmpeg.exe and ffprobe.exe to PATH."
    }
    Copy-Item $ffmpeg.Source (Join-Path $BoxDir "bin\ffmpeg.exe")
    Copy-Item $ffprobe.Source (Join-Path $BoxDir "bin\ffprobe.exe")
} else {
    Copy-Item (Join-Path $FfmpegDir "ffmpeg.exe") (Join-Path $BoxDir "bin\ffmpeg.exe")
    Copy-Item (Join-Path $FfmpegDir "ffprobe.exe") (Join-Path $BoxDir "bin\ffprobe.exe")
}

$WorkerExe = Join-Path $BoxDir "worker\karaoke_worker.exe"
$Probe = & $WorkerExe --cli --check-hardware --model small
if ($LASTEXITCODE -ne 0) { throw "Packaged Whisper hardware check failed." }
$Hardware = ($Probe | Select-Object -Last 1) | ConvertFrom-Json
if ($Hardware.cuda_build -ne "12.8" -or $Hardware.device -notin @("cuda", "cpu")) {
    throw "Unexpected packaged Whisper runtime: $Probe"
}
Write-Host "Packaged PyTorch $($Hardware.torch), selected device: $($Hardware.device)"

@"
Karaoke Generator

Run:
  Karaoke Generator.exe

The first generation can take longer because the selected Whisper model is
downloaded into your user cache.
Whisper automatically uses NVIDIA CUDA when supported. If it is unavailable,
the same model runs on the CPU. CPU-only mode is available in Settings.
"@ | Set-Content -Encoding UTF8 (Join-Path $BoxDir "README.txt")

Write-Host "Box created: $BoxDir"
