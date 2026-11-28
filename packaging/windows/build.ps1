# Сборка Windows-версии: папка AIVideoEditor с AIVideoEditor.exe и zip-архив.
# Запускается на Windows 10/11 с Python 3.12 (x64).
# FFMPEG_BIN_DIR — папка со статическими ffmpeg.exe и ffprobe.exe (необязательно, но для портативной сборки нужна).
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..\..")

python -m pip install -r requirements-build.txt
python -m PyInstaller packaging\ai_video_editor.spec --noconfirm --clean

$version = "0.1.0"
$archive = "dist\AIVideoEditor-$version-windows-x64.zip"
if (Test-Path $archive) { Remove-Item $archive }
Compress-Archive -Path "dist\AIVideoEditor\*" -DestinationPath $archive
Write-Host "Готово: $archive"
