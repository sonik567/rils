"""Сбор файлов из выбранных путей: отдельные файлы и папки (рекурсивно)."""
from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence

from ai_video_editor.core.media import (
    SUPPORTED_EXTENSIONS,
    MediaError,
    MediaInfo,
    make_thumbnail,
    probe,
)
from ai_video_editor.core.process import Cancelled


def collect_media_files(paths: Iterable[str | Path]) -> tuple[list[Path], list[str]]:
    """Возвращает (файлы, сообщения о пропущенных путях).

    В папках неподдерживаемые файлы молча пропускаются.
    Явно выбранный неподдерживаемый файл попадает в список сообщений.
    """
    found: list[Path] = []
    seen: set[str] = set()
    skipped: list[str] = []

    def _add(file: Path) -> None:
        key = str(file.resolve())
        if key not in seen:
            seen.add(key)
            found.append(file)

    for raw in paths:
        path = Path(raw)
        if path.is_dir():
            for child in sorted(path.rglob("*")):
                if child.is_file() and child.suffix.lower() in SUPPORTED_EXTENSIONS:
                    _add(child)
        elif path.is_file():
            if path.suffix.lower() in SUPPORTED_EXTENSIONS:
                _add(path)
            else:
                skipped.append(f"{path.name}: формат не поддерживается")
        else:
            skipped.append(f"{path}: не найдено")
    return found, skipped


@dataclass(frozen=True)
class AnalyzedFile:
    info: MediaInfo
    thumb_path: str | None


def analyze_files(
    files: Sequence[Path],
    ffprobe: str,
    ffmpeg: str,
    thumbs_dir: Path,
    report: Callable[[float, str], None] | None = None,
    cancel: threading.Event | None = None,
) -> tuple[list[AnalyzedFile], list[str]]:
    """Читает параметры и делает миниатюры. Возвращает (успешные, сообщения об ошибках).

    Файлы, которые не удалось прочитать, не останавливают импорт остальных.
    """
    results: list[AnalyzedFile] = []
    errors: list[str] = []
    total = len(files)
    for index, path in enumerate(files):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        if report is not None:
            report(index / total if total else 1.0, f"Анализ: {path.name}")
        try:
            info = probe(path, ffprobe)
        except MediaError as exc:
            errors.append(str(exc))
            continue
        results.append(AnalyzedFile(info=info, thumb_path=_thumb_or_none(info, ffmpeg, thumbs_dir)))
    if report is not None:
        report(1.0, "Готово")
    return results, errors


def _thumb_or_none(info: MediaInfo, ffmpeg: str, thumbs_dir: Path) -> str | None:
    thumb = make_thumbnail(info, ffmpeg, thumbs_dir)
    return str(thumb) if thumb else None
