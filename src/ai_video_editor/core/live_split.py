"""Live split: два живых источника в одном кадре по последним секундам записи.

Каждый источник пишет свой буфер (LiveRecorder). По запросу берётся общий участок
последних N секунд обоих буферов, он выгружается из каждого источника отдельным файлом,
а затем оба файла склеиваются через split_screen.render_split (как обычный сплит).

Ограничение: два потока начинаются в разное время, поэтому совмещение идёт по концу
буферов (по самому свежему моменту). Рассинхрон может достигать длины сегмента (около 10 с).
Об этом сказано в интерфейсе и в отчёте.
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Optional

from ai_video_editor.core.export import ExportSettings
from ai_video_editor.core.live import LiveError, LiveRecorder
from ai_video_editor.core.split_screen import SplitSource, render_split

MIN_WINDOW_SECONDS = 3.0


def common_window(first: LiveRecorder, second: LiveRecorder, seconds: float) -> tuple[float, float]:
    """Общий участок последних seconds секунд обоих буферов. Возвращает (начало, конец)."""
    segs_a = first.read_index()
    segs_b = second.read_index()
    if not segs_a or not segs_b:
        raise LiveError("Оба источника должны уже записать хотя бы один сегмент")
    end = min(segs_a[-1].end, segs_b[-1].end)
    start = max(end - seconds, segs_a[0].start, segs_b[0].start)
    if end - start < MIN_WINDOW_SECONDS:
        raise LiveError("Общего участка записи пока слишком мало. Подождите несколько секунд.")
    return start, end


def split_last(
    first: LiveRecorder,
    second: LiveRecorder,
    seconds: float,
    out: Path,
    settings: ExportSettings,
    encoder,
    ffmpeg: str,
    layout: str = "top_bottom",
    ratio: float = 0.5,
    work_dir: Optional[Path] = None,
    has_audio: tuple[bool, bool] = (True, True),
    on_progress=None,
    cancel: threading.Event | None = None,
) -> Path:
    """Сохраняет сплит-клип из последних seconds секунд двух живых источников."""
    start, end = common_window(first, second, seconds)
    work = Path(work_dir) if work_dir else Path(out).parent
    work.mkdir(parents=True, exist_ok=True)
    stem = Path(out).stem
    part_first = work / f"{stem}_src1.mp4"
    part_second = work / f"{stem}_src2.mp4"
    first.clip_range(start, end, part_first, settings, encoder, ffmpeg, cancel=cancel, has_audio=has_audio[0])
    second.clip_range(start, end, part_second, settings, encoder, ffmpeg, cancel=cancel,
                      has_audio=has_audio[1])
    length = end - start
    sources = [
        SplitSource(path=str(part_first), start=0.0, end=length, has_audio=has_audio[0]),
        SplitSource(path=str(part_second), start=0.0, end=length, has_audio=has_audio[1]),
    ]
    return render_split(sources, layout, settings, encoder, Path(out), ffmpeg, audio_index=0,
                        on_progress=on_progress, cancel=cancel, ratio=ratio, duration_mode="shortest")
