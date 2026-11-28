"""Настройка окружения до импорта движка.

Движок ViralCut читает папку данных и путь к ffmpeg при импорте (config.py),
поэтому переменные окружения задаются здесь, раньше любых импортов из engine.
"""
from __future__ import annotations

import os

from ai_video_editor.app_platform.paths import data_dir


def configure_environment() -> None:
    # Данные движка (модели Whisper, кэш транскриптов) — отдельно от базы проектов.
    os.environ.setdefault("VIRALCUT_DATA", str(data_dir() / "engine"))
    # Берём первый ffmpeg с фильтром ass (libass), а не первый попавшийся в PATH:
    # без libass субтитры не работают (см. core/ffmpeg_select.py).
    from ai_video_editor.core.ffmpeg_select import choose

    choice = choose()
    if choice is not None:
        os.environ["VIRALCUT_FFMPEG"] = choice.path
