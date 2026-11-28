"""Запуск приложения: создание контекста, проверка инструментов, главное окно."""
from __future__ import annotations

import platform
import sys

from PySide6.QtWidgets import QApplication, QMessageBox

from ai_video_editor import __version__
from ai_video_editor.app_platform.binaries import find_tool
from ai_video_editor.app_platform.paths import database_path, encoder_cache_path, thumbnails_dir
from ai_video_editor.core.resources import ResourceSettings
from ai_video_editor.storage.db import Database
from ai_video_editor.ui.context import AppContext
from ai_video_editor.ui.main_window import MainWindow
from ai_video_editor.ui.theme import STYLE


def build_context() -> AppContext:
    db = Database(database_path())
    ffmpeg = find_tool("ffmpeg", db.get_setting("ffmpeg_path"))
    ffprobe = find_tool("ffprobe", db.get_setting("ffprobe_path"))
    ctx = AppContext(
        db=db,
        ffmpeg=ffmpeg,
        ffprobe=ffprobe,
        thumbs_dir=thumbnails_dir(),
        encoder_cache=encoder_cache_path(),
    )
    ctx.governor.configure(ResourceSettings.from_dict(db.get_setting("resources")))
    return ctx


MISSING_TOOLS_TEXT = (
    "Не найден ffmpeg или ffprobe.\n\n"
    "Windows: положите ffmpeg.exe и ffprobe.exe в папку bin рядом с приложением "
    "или добавьте их в PATH.\n"
    "macOS: установите через Homebrew командой «brew install ffmpeg» "
    "или укажите путь в настройках.\n\n"
    "Без них импорт и экспорт работать не будут."
)


def native_arch_warning() -> str | None:
    """На Apple Silicon приложение должно работать как arm64. Если Python или терминал
    запущены через Rosetta, машина видит x86_64: кодирование через VideoToolbox в этом
    режиме не нужно и производительность ниже. Предупреждаем, но не блокируем запуск."""
    if sys.platform != "darwin":
        return None
    machine = platform.machine()
    if machine == "arm64":
        return None
    return (
        f"Приложение запущено как {machine}, а не arm64.\n\n"
        "Для Mac с Apple Silicon нужен Python для arm64. Если вы запускали его через "
        "терминал с Rosetta, отключите это: Terminal → Get Info → снимите «Open using Rosetta»."
    )


def run() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("AI Video Editor")
    app.setApplicationVersion(__version__)
    app.setStyleSheet(STYLE)

    ctx = build_context()
    window = MainWindow(ctx)
    window.show()
    arch_note = native_arch_warning()
    if arch_note:
        QMessageBox.warning(window, "Архитектура", arch_note)
    if not ctx.tools_ready:
        QMessageBox.warning(window, "Не найдены инструменты", MISSING_TOOLS_TEXT)
    code = app.exec()
    ctx.db.close()
    return code
