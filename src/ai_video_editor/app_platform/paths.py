"""Пути к данным, кэшу и встроенным утилитам для Windows и macOS."""
from __future__ import annotations

import os
import sys
from pathlib import Path

APP_DIR_NAME = "AIVideoEditor"


def is_frozen() -> bool:
    """True, если приложение собрано PyInstaller."""
    return bool(getattr(sys, "frozen", False))


def _base_data_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))


def _base_cache_dir() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches"
    return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))


def data_dir() -> Path:
    """Постоянные данные: база проектов, настройки."""
    path = _base_data_dir() / APP_DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def cache_dir() -> Path:
    """Кэш, который можно удалить без потерь: миниатюры, результаты проверки энкодеров."""
    path = _base_cache_dir() / APP_DIR_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def database_path() -> Path:
    return data_dir() / "projects.sqlite3"


def thumbnails_dir() -> Path:
    path = cache_dir() / "thumbs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def encoder_cache_path() -> Path:
    return cache_dir() / "encoders.json"


def bundled_bin_dir() -> Path | None:
    """Папка с ffmpeg/ffprobe внутри собранного приложения (None в режиме разработки)."""
    if not is_frozen():
        return None
    base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return base / "bin"
