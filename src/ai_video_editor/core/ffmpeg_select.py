"""Выбор ffmpeg, который умеет рисовать ASS-субтитры (фильтр `ass`, сборка с libass).

Не все ffmpeg одинаковы: сборки без libass (часть Homebrew-вариантов, старые статические
сборки) не знают фильтр `ass` и падают с «No such filter: 'ass'». Поэтому приложение
проверяет `ffmpeg -filters` у каждого кандидата и берёт первый подходящий:
1. ffmpeg, поставленный вместе с приложением (папка bin в сборке);
2. ffmpeg из пакета imageio-ffmpeg (статическая сборка из зависимостей);
3. ffmpeg из PATH или Homebrew.
Если ни один не умеет ASS, приложение не делает вид, что субтитры есть, а говорит об этом.
"""
from __future__ import annotations

import os
import re
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

from ai_video_editor.core.process import ToolError, run_capture

_FILTER_LINE = re.compile(r"^\s*[TSC.]{3}\s+(\S+)\s")
_lock = threading.Lock()
_cache: dict[tuple[str, float], frozenset[str]] = {}


class SubtitlesUnavailable(RuntimeError):
    """Текущая сборка ffmpeg не умеет рисовать субтитры; ролики создать нельзя."""


@dataclass(frozen=True)
class FfmpegChoice:
    path: str
    has_ass: bool


def filters_of(ffmpeg: str) -> frozenset[str]:
    """Имена фильтров, которые знает ffmpeg. Результат кэшируется по пути и времени изменения."""
    try:
        stamp = os.stat(ffmpeg).st_mtime
    except OSError:
        return frozenset()
    key = (ffmpeg, stamp)
    with _lock:
        if key in _cache:
            return _cache[key]
    try:
        text = run_capture([ffmpeg, "-hide_banner", "-filters"], timeout=30)
    except (ToolError, OSError):
        names: frozenset[str] = frozenset()
    else:
        names = frozenset(m.group(1) for line in text.splitlines() if (m := _FILTER_LINE.match(line)))
    with _lock:
        _cache[key] = names
    return names


def supports_ass(ffmpeg: str) -> bool:
    return "ass" in filters_of(ffmpeg)


def system_candidates(name: str) -> list[str]:
    """Все копии утилиты из PATH и частых мест установки (Homebrew на Mac)."""
    from ai_video_editor.app_platform.binaries import _MACOS_EXTRA_DIRS

    paths: list[str] = []
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if folder:
            candidate = Path(folder) / name
            if candidate.is_file():
                paths.append(str(candidate))
    if sys.platform == "darwin":
        for folder in _MACOS_EXTRA_DIRS:
            candidate = Path(folder) / name
            if candidate.is_file():
                paths.append(str(candidate))
    return list(dict.fromkeys(paths))


def candidates(bundled_dir: Optional[Path] = None) -> list[str]:
    """Кандидаты в порядке предпочтения, без повторов и несуществующих файлов."""
    from ai_video_editor.app_platform.binaries import find_tool
    from ai_video_editor.app_platform.paths import bundled_bin_dir

    found: list[str] = []
    bundled = bundled_dir if bundled_dir is not None else bundled_bin_dir()
    if bundled is not None:
        exe = bundled / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
        if exe.is_file():
            found.append(str(exe))
    try:
        import imageio_ffmpeg

        found.append(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:  # noqa: BLE001 - пакет необязателен
        pass
    # Все установленные системные копии, а не одну: Homebrew на Apple Silicon лежит в
    # /opt/homebrew/bin и часто собран с libass, в отличие от первой найденной в PATH.
    system = find_tool("ffmpeg")
    if system:
        found.append(system)
    found.extend(system_candidates("ffmpeg"))
    seen: set[str] = set()
    unique: list[str] = []
    for item in found:
        if item and item not in seen and Path(item).is_file():
            seen.add(item)
            unique.append(item)
    return unique


def choose(
    options: Optional[Iterable[str]] = None,
    probe: Callable[[str], frozenset[str]] = filters_of,
) -> Optional[FfmpegChoice]:
    """Первый кандидат с фильтром ass; если таких нет — первый доступный без субтитров."""
    items = list(options) if options is not None else candidates()
    for path in items:
        if "ass" in probe(path):
            return FfmpegChoice(path, True)
    if items:
        return FfmpegChoice(items[0], False)
    return None


def require_ass(ffmpeg: str) -> None:
    """Бросает понятную ошибку, если ffmpeg не умеет ASS. Вызывается до рендера.

    В сообщении перечислены все найденные копии ffmpeg и есть ли в каждой libass,
    чтобы было видно, что установить или поставить первым.
    """
    if supports_ass(ffmpeg):
        return
    lines = []
    for path in dict.fromkeys([ffmpeg, *candidates()]):
        status = "libass есть" if supports_ass(path) else "libass нет"
        lines.append(f"  • {path} — {status}")
    raise SubtitlesUnavailable(
        "Субтитры не созданы: ни одна найденная сборка ffmpeg не умеет рисовать субтитры "
        "(нет фильтра «ass», libass).\nНайденные копии:\n" + "\n".join(lines)
        + "\nРешение: установите ffmpeg с libass (`brew install ffmpeg` на macOS) "
        "и перезапустите приложение."
    )
