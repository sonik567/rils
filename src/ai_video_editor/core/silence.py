"""Удаление пауз: поиск речи по транскрипту или по тишине ffmpeg, затем фрагменты монтажа.

Паузы короче min_gap не трогаются, чтобы не резать фразы. Вокруг речи оставляется pad секунд.
Фрагменты монтажа идут подряд, поэтому временные метки субтитров и позиции пересчитываются
автоматически (см. timeline_subtitles.timeline_words).
"""
from __future__ import annotations

import re
import threading
from pathlib import Path
from typing import Sequence

import subprocess

from ai_video_editor.core.process import Cancelled, ToolError, _popen_kwargs
from ai_video_editor.core.timeline import MIN_SEGMENT, TimelineItem

SILENCE_START = re.compile(r"silence_start:\s*(-?[\d.]+)")
SILENCE_END = re.compile(r"silence_end:\s*(-?[\d.]+)")


def merge_intervals(intervals: Sequence[tuple[float, float]], join_gap: float = 0.0) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for start, end in sorted(intervals):
        if end <= start:
            continue
        if out and start - out[-1][1] <= join_gap:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def speech_from_words(words: Sequence[dict], min_gap: float = 0.6, pad: float = 0.12,
                      window: tuple[float, float] | None = None) -> list[tuple[float, float]]:
    """Интервалы речи по пословным меткам. Паузы короче min_gap остаются внутри фразы."""
    spans = sorted((float(w["start"]), float(w["end"])) for w in words if float(w["end"]) > float(w["start"]))
    if not spans:
        return []
    phrases: list[list[float]] = [[spans[0][0], spans[0][1]]]
    for start, end in spans[1:]:
        if start - phrases[-1][1] >= min_gap:
            phrases.append([start, end])
        else:
            phrases[-1][1] = max(phrases[-1][1], end)
    result = [(max(0.0, s - pad), e + pad) for s, e in phrases]
    if window is not None:
        lo, hi = window
        result = [(max(lo, s), min(hi, e)) for s, e in result if e > lo and s < hi]
    return merge_intervals(result)


def parse_silences(stderr: str) -> list[tuple[float, float]]:
    """Разбирает вывод silencedetect: пары silence_start / silence_end."""
    silences: list[tuple[float, float]] = []
    pending: float | None = None
    for line in stderr.splitlines():
        m = SILENCE_START.search(line)
        if m:
            pending = max(0.0, float(m.group(1)))
            continue
        m = SILENCE_END.search(line)
        if m and pending is not None:
            silences.append((pending, float(m.group(1))))
            pending = None
    return silences


def speech_from_silences(silences: Sequence[tuple[float, float]], duration: float,
                         pad: float = 0.12) -> list[tuple[float, float]]:
    """Речь — промежутки между тишиной, с отступами pad на каждой границе."""
    speech: list[tuple[float, float]] = []
    cursor = 0.0
    for s_start, s_end in sorted(silences):
        if s_start > cursor:
            speech.append((cursor, s_start))
        cursor = max(cursor, s_end)
    if cursor < duration:
        speech.append((cursor, duration))
    padded = [(max(0.0, s - pad), min(duration, e + pad)) for s, e in speech if e - s > 0.05]
    return merge_intervals(padded)


def detect_silences(ffmpeg: str, path: Path, noise_db: float = -35.0, min_silence: float = 0.6,
                    cancel: threading.Event | None = None) -> list[tuple[float, float]]:
    if cancel is not None and cancel.is_set():
        raise Cancelled()
    # silencedetect пишет результат в stderr, поэтому читаем именно его.
    cmd = [ffmpeg, "-hide_banner", "-nostats", "-i", str(path), "-vn",
           "-af", f"silencedetect=noise={noise_db}dB:d={min_silence}", "-f", "null", "-"]
    try:
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=3600, **_popen_kwargs())
    except subprocess.TimeoutExpired as exc:
        raise ToolError("Превышено время поиска пауз") from exc
    if cancel is not None and cancel.is_set():
        raise Cancelled()
    if proc.returncode != 0:
        raise ToolError(f"ffmpeg не смог прочитать звук: код {proc.returncode}")
    return parse_silences(proc.stderr)


def items_for_intervals(path: str, kind: str, intervals: Sequence[tuple[float, float]], *,
                        has_audio: bool, name: str, source_duration: float,
                        min_length: float = MIN_SEGMENT) -> list[TimelineItem]:
    return [
        TimelineItem(path=path, kind=kind, start=s, end=e, has_audio=has_audio, name=name,
                     source_duration=source_duration)
        for s, e in intervals
        if e - s >= min_length
    ]


def cut_items_for_item(item: TimelineItem, ffmpeg: str, cache_root: Path,
                       min_gap: float = 0.6, pad: float = 0.12,
                       cancel: threading.Event | None = None) -> tuple[list[TimelineItem], str]:
    """Фрагменты речи внутри item. Возвращает (фрагменты, источник: transcript | silencedetect)."""
    from ai_video_editor.core.analysis import load_analysis
    from ai_video_editor.core.subtitles import clip_words

    path = Path(item.path)
    data = load_analysis(path, cache_root)
    if data is not None:
        words = clip_words(data["segments"], item.start, item.end)
        intervals = speech_from_words(words, min_gap=min_gap, pad=pad, window=(item.start, item.end))
        source = "transcript"
    else:
        duration = item.source_duration or item.end
        silences = detect_silences(ffmpeg, path, cancel=cancel)
        speech = speech_from_silences(silences, duration=duration, pad=pad)
        intervals = [(max(item.start, s), min(item.end, e)) for s, e in speech if e > item.start and s < item.end]
        source = "silencedetect"
    items = items_for_intervals(item.path, item.kind, intervals, has_audio=item.has_audio, name=item.name,
                                source_duration=item.source_duration)
    return items, source
