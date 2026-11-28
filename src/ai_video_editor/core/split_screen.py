"""Split Screen: два фрагмента в одном кадре, один над другим или рядом.

Каждый источник кадрируется до своей ячейки (масштаб с заполнением и обрезка по центру
или по выбранной стороне), затем ячейки склеиваются vstack или hstack. Звук берётся из
одного выбранного источника. Итог длится по самому короткому фрагменту.
Сборка идёт через ffmpeg, Python не держит видео в памяти.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from ai_video_editor.core.encoders import Encoder
from ai_video_editor.core.export import AUDIO_BITRATE, AUDIO_RATE, ExportSettings, frame_size, video_bitrate
from ai_video_editor.core.process import ProgressFn, run_ffmpeg

LAYOUTS = ("top_bottom", "left_right")
FOCUS = ("center", "left", "right", "top", "bottom")
MIN_CELL_SECONDS = 0.5


class SplitError(ValueError):
    pass


@dataclass(frozen=True)
class SplitSource:
    path: str
    start: float
    end: float
    has_audio: bool = False
    focus: str = "center"  # какая часть кадра остаётся при обрезке до ячейки

    @property
    def length(self) -> float:
        return self.end - self.start


def default_layout(aspect: str) -> str:
    """Для вертикального кадра ячейки идут друг над другом, для горизонтального — рядом."""
    return "top_bottom" if aspect in ("9:16", "4:5") else "left_right"


def _crop_expr(focus: str, layout: str) -> tuple[str, str]:
    """Положение обрезки после масштабирования с заполнением.

    Лишняя часть кадра обрезается по той оси, которая у ячейки «длиннее»:
    у узкой ячейки (left_right) — по горизонтали, у широкой (top_bottom) — по вертикали.
    """
    if layout == "left_right":
        if focus == "left":
            return "0", "(in_h-out_h)/2"
        if focus == "right":
            return "in_w-out_w", "(in_h-out_h)/2"
        return "(in_w-out_w)/2", "(in_h-out_h)/2"
    if focus == "top":
        return "(in_w-out_w)/2", "0"
    if focus == "bottom":
        return "(in_w-out_w)/2", "in_h-out_h"
    return "(in_w-out_w)/2", "(in_h-out_h)/2"


def cell_size(layout: str, width: int, height: int) -> tuple[int, int]:
    if layout == "top_bottom":
        return width, height // 2
    return width // 2, height


def validate(sources: Sequence[SplitSource], layout: str, audio_index: int) -> None:
    if layout not in LAYOUTS:
        raise SplitError(f"Неизвестная раскладка: {layout}")
    if len(sources) != 2:
        raise SplitError("Split Screen собирает ровно два фрагмента")
    if not 0 <= audio_index < len(sources):
        raise SplitError("Источник звука выбран неверно")
    for index, src in enumerate(sources, start=1):
        if src.focus not in FOCUS:
            raise SplitError(f"Неизвестная область кадра: {src.focus}")
        if src.start < 0 or src.length < MIN_CELL_SECONDS:
            raise SplitError(f"Фрагмент {index} короче {MIN_CELL_SECONDS} с или начинается раньше нуля")


def build_args(
    sources: Sequence[SplitSource],
    layout: str,
    settings: ExportSettings,
    encoder: Encoder,
    output: Path,
    audio_index: int = 0,
    threads: int | None = None,
) -> tuple[list[str], float]:
    """Возвращает аргументы ffmpeg и длительность результата."""
    validate(sources, layout, audio_index)
    width, height = frame_size(settings.aspect, settings.short_side)
    cw, ch = cell_size(layout, width, height)
    cw, ch = cw - cw % 2, ch - ch % 2
    duration = min(src.length for src in sources)
    fps = settings.fps

    args: list[str] = ["-hide_banner", "-y"]
    for src in sources:
        args += ["-ss", f"{src.start:.3f}", "-t", f"{src.length:.3f}", "-i", src.path]

    graph: list[str] = []
    for i, src in enumerate(sources):
        x, y = _crop_expr(src.focus, layout)
        graph.append(
            f"[{i}:v]scale={cw}:{ch}:force_original_aspect_ratio=increase,"
            f"crop={cw}:{ch}:{x}:{y},setsar=1,fps={fps},format=yuv420p[v{i}]"
        )
    stack = "vstack" if layout == "top_bottom" else "hstack"
    graph.append(f"[v0][v1]{stack}=inputs=2[vout]")

    chosen = sources[audio_index]
    if chosen.has_audio:
        graph.append(f"[{audio_index}:a]atrim=end={duration:.3f},asetpts=PTS-STARTPTS,"
                     f"aresample={AUDIO_RATE},aformat=channel_layouts=stereo[aout]")
    else:
        graph.append(f"anullsrc=r={AUDIO_RATE}:cl=stereo,atrim=end={duration:.3f},asetpts=PTS-STARTPTS[aout]")

    bitrate = video_bitrate(width, height, fps, settings.codec)
    args += [
        "-filter_complex", ";".join(graph),
        "-map", "[vout]", "-map", "[aout]",
        "-t", f"{duration:.3f}",
        "-c:v", encoder.name,
        "-b:v", str(bitrate),
        "-maxrate", str(int(bitrate * 1.5)),
        "-bufsize", str(bitrate * 2),
        *encoder.extra,
        "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", str(AUDIO_BITRATE), "-ar", str(AUDIO_RATE),
        "-movflags", "+faststart",
    ]  # fmt: skip
    if settings.codec == "h265":
        args += ["-tag:v", "hvc1"]
    if threads:
        args += ["-threads", str(int(threads))]
    args.append(str(output))
    return args, duration


def render_split(
    sources: Sequence[SplitSource],
    layout: str,
    settings: ExportSettings,
    encoder: Encoder,
    output: Path,
    ffmpeg: str,
    audio_index: int = 0,
    on_progress: ProgressFn | None = None,
    cancel: threading.Event | None = None,
    threads: int | None = None,
) -> Path:
    """Пишет во временный файл и переименовывает по завершении, как core.export."""
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_name(f"{output.stem}.partial{output.suffix}")
    args, duration = build_args(sources, layout, settings, encoder, partial, audio_index, threads)
    try:
        run_ffmpeg(ffmpeg, args, duration=duration, on_progress=on_progress, cancel=cancel)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    partial.replace(output)
    return output
