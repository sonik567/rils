# PyInstaller spec: одна спецификация для Windows (.exe в папке) и macOS (.app).
#
# Переменные окружения:
#   FFMPEG_BIN_DIR        папка с ffmpeg и ffprobe, которые будут включены в сборку (необязательно)
#   TARGET_ARCH           для macOS: arm64 (по умолчанию) или universal2
#   MAC_CODESIGN_IDENTITY идентичность для подписи .app (пусто = без подписи, этап после получения Developer ID)

import os
import sys

from PyInstaller.utils.hooks import collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, ".."))  # noqa: F821 - SPECPATH задаёт PyInstaller
APP_NAME = "AIVideoEditor"
APP_VERSION = "0.1.0"
IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"

binaries = []
ffmpeg_dir = os.environ.get("FFMPEG_BIN_DIR")
if ffmpeg_dir:
    for tool in ("ffmpeg", "ffprobe"):
        exe = tool + (".exe" if IS_WINDOWS else "")
        src = os.path.join(ffmpeg_dir, exe)
        if not os.path.isfile(src):
            raise SystemExit(f"Не найден {src}")
        binaries.append((src, "bin"))  # в сборке окажется в папке bin, см. app_platform/paths.py

a = Analysis(  # noqa: F821
    [os.path.join(ROOT, "src", "ai_video_editor", "__main__.py")],
    pathex=[os.path.join(ROOT, "src")],
    binaries=binaries,
    # Шрифты субтитров и модель лиц YuNet нужны движку во время работы.
    datas=[(os.path.join(ROOT, "src", "ai_video_editor", "assets"), "ai_video_editor/assets")],
    hiddenimports=collect_submodules("yt_dlp") + ["psutil"],  # экстракторы yt-dlp и psutil подгружаются динамически
    # torch и openai-whisper не используются: распознавание идёт через faster-whisper (CTranslate2).
    excludes=["torch", "whisper", "tkinter"],
    noarchive=False,
)
pyz = PYZ(a.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    console=False,
    disable_windowed_traceback=False,
    target_arch=os.environ.get("TARGET_ARCH", "arm64") if IS_MAC else None,
    codesign_identity=os.environ.get("MAC_CODESIGN_IDENTITY") or None if IS_MAC else None,
    entitlements_file=None,
)

coll = COLLECT(  # noqa: F821
    exe,
    a.binaries,
    a.datas,
    name=APP_NAME,
)

if IS_MAC:
    app = BUNDLE(  # noqa: F821
        coll,
        name="AI Video Editor.app",
        bundle_identifier="ru.aivideoeditor.app",
        info_plist={
            "CFBundleShortVersionString": APP_VERSION,
            "CFBundleVersion": APP_VERSION,
            "LSMinimumSystemVersion": "13.0",
            "NSHighResolutionCapable": True,
        },
    )
