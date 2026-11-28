"""Одна публикация: загрузка, ожидание обработки и результат для истории.

Функция не трогает базу. Она возвращает результат, а страница записывает его в историю
в главном потоке. Отмена проверяется на каждом фрагменте загрузки.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ai_video_editor.core.process import Cancelled
from ai_video_editor.core.publish import (
    AppCredentials,
    PublishError,
    TikTokUploader,
    TokenSet,
    YouTubeUploader,
)

Report = Callable[[float, str], None]


@dataclass
class PublishResult:
    platform: str
    remote_id: str
    status: str  # published | processing
    tokens: TokenSet
    url: str = ""


def run_publish(
    platform: str,
    tokens: TokenSet,
    creds: AppCredentials | None,
    path: Path,
    title: str,
    description: str,
    privacy: str,
    report: Report,
    cancel: threading.Event,
) -> PublishResult:
    if not Path(path).exists():
        raise PublishError(f"Файл не найден: {path}")

    def progress(fraction: float) -> None:
        if cancel.is_set():
            raise Cancelled()
        report(fraction * 0.9, "Загрузка")

    if platform == "youtube":
        uploader = YouTubeUploader(tokens, creds)
        report(0.0, "YouTube: загрузка")
        video_id = uploader.upload(Path(path), title, description, privacy, progress=progress)
        report(1.0, "Готово")
        return PublishResult("youtube", video_id, "processing", uploader.tokens,
                             url=f"https://youtube.com/shorts/{video_id}" if video_id else "")

    if platform == "tiktok":
        uploader = TikTokUploader(tokens, creds)
        report(0.0, "TikTok: загрузка")
        publish_id = uploader.upload(Path(path), title, privacy, progress=progress)
        report(0.95, "TikTok: обработка")
        uploader.wait_until_done(publish_id, timeout=900, interval=5.0)
        report(1.0, "Готово")
        return PublishResult("tiktok", publish_id, "published", uploader.tokens)

    raise PublishError(f"Неизвестная платформа: {platform}")
