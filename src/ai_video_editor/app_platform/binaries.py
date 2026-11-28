"""Поиск ffmpeg и ffprobe: своя копия в сборке, настройка пользователя, системный PATH."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

from ai_video_editor.app_platform.paths import bundled_bin_dir

# GUI-приложение на macOS, запущенное из Finder, не видит PATH из shell,
# поэтому частые места установки Homebrew проверяем явно.
_MACOS_EXTRA_DIRS = ("/opt/homebrew/bin", "/usr/local/bin")


def _exe_name(name: str) -> str:
    return f"{name}.exe" if sys.platform == "win32" else name


def find_tool(name: str, override: str | None = None) -> str | None:
    """Возвращает путь к утилите или None, если её нет."""
    if override and Path(override).is_file():
        return override

    bundled = bundled_bin_dir()
    if bundled is not None and (bundled / _exe_name(name)).is_file():
        return str(bundled / _exe_name(name))

    found = shutil.which(name)
    if found:
        return found

    if sys.platform == "darwin":
        for folder in _MACOS_EXTRA_DIRS:
            candidate = Path(folder) / name
            if candidate.is_file():
                return str(candidate)
    return None
