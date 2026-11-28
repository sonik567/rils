"""Слова для субтитров готового монтажа.

Речь берётся из транскрипта, который Rils уже сохраняет при AI-анализе каждого файла
(кэш в папке analysis). Если транскрипта нет и ensure=True, распознавание запускается
тем же движком. Слова переводятся на шкалу монтажа: фрагмент k начинается в starts[k].
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Callable

from ai_video_editor.core.analysis import AnalysisParams, analyze_media, load_analysis
from ai_video_editor.core.subtitles import clip_words
from ai_video_editor.core.timeline import Timeline

Report = Callable[[float, str], None]


def timeline_words(
    timeline: Timeline,
    cache_root: Path,
    *,
    ensure: bool = False,
    report: Report | None = None,
    cancel: threading.Event | None = None,
) -> tuple[list[dict], list[str]]:
    """Возвращает (слова на шкале монтажа, пути файлов без речи или без транскрипта)."""
    words: list[dict] = []
    missing: list[str] = []
    starts = timeline.starts()
    for index, item in enumerate(timeline.items):
        path = Path(item.path)
        if item.kind != "video":
            continue
        data = load_analysis(path, cache_root)
        if data is None and ensure:
            if report is not None:
                report(0.0, f"Распознавание речи: {path.name}")
            analyze_media(path, cache_root, AnalysisParams(), cancel=cancel)
            data = load_analysis(path, cache_root)
        if data is None:
            missing.append(item.path)
            continue
        offset = starts[index]
        window_end = offset + item.length
        for w in clip_words(data["segments"], item.start, item.end):
            start = offset + (w["start"] - item.start)
            end = offset + (w["end"] - item.start)
            start = max(offset, start)
            end = min(window_end, max(end, start + 0.05))
            if end > start:
                words.append({"word": w["word"], "start": start, "end": end})
    words.sort(key=lambda w: w["start"])
    return words, missing
