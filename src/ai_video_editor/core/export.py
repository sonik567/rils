"""Сборка итогового ролика из фрагментов через ffmpeg filter_complex.

Каждый фрагмент приводится к одному размеру, частоте кадров и аудиоформату,
затем все фрагменты склеиваются. Размер кадра: короткая сторона = выбранное
разрешение (для 9:16 и 4:5 это ширина, для 16:9 — высота).
"""
from __future__ import annotations

import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Sequence

from ai_video_editor.core.encoders import Encoder
from ai_video_editor.core.process import ProgressFn, run_ffmpeg

ASPECTS: dict[str, tuple[int, int]] = {"9:16": (9, 16), "16:9": (16, 9), "1:1": (1, 1), "4:5": (4, 5)}
SHORT_SIDES: tuple[int, ...] = (720, 1080, 1440, 2160)
FPS_OPTIONS: tuple[int, ...] = (30, 60)
CODECS: tuple[str, ...] = ("h264", "h265")
# Бит на пиксель за кадр — грубая база для целевого битрейта. Для H.265 при том же качестве нужно меньше.
BITS_PER_PIXEL = {"h264": 0.10, "h265": 0.06}
AUDIO_BITRATE = 192_000
AUDIO_RATE = 48_000


@dataclass(frozen=True)
class ExportSettings:
    aspect: str = "9:16"
    short_side: int = 1080
    fps: int = 30
    codec: str = "h264"

    def __post_init__(self) -> None:
        if self.aspect not in ASPECTS:
            raise ValueError(f"Неизвестный формат: {self.aspect}")
        if self.short_side not in SHORT_SIDES:
            raise ValueError(f"Неизвестное разрешение: {self.short_side}")
        if self.fps not in FPS_OPTIONS:
            raise ValueError(f"Неподдерживаемая частота кадров: {self.fps}")
        if self.codec not in CODECS:
            raise ValueError(f"Неподдерживаемый кодек: {self.codec}")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "ExportSettings":
        known = {k: data[k] for k in ("aspect", "short_side", "fps", "codec") if k in data}
        return cls(**known)


@dataclass(frozen=True)
class Segment:
    """Фрагмент ролика: файл и отрезок в его пределах (секунды)."""

    path: str
    kind: str  # "video" | "image"
    start: float
    end: float
    has_audio: bool = False
    # Положение кадра при обрезке до формата: center, left, right, top, bottom.
    focus: str = "center"
    # Кривая отслеживания лица (engine.reframe.build_crop_path). Если задана, имеет приоритет над focus.
    crop_path: dict | None = field(default=None, compare=False)

    @property
    def length(self) -> float:
        return self.end - self.start


def frame_size(aspect: str, short_side: int) -> tuple[int, int]:
    """Размер кадра в пикселях. Ширина и высота всегда чётные (требование yuv420p)."""
    a, b = ASPECTS[aspect]
    if a == b:
        width = height = short_side
    elif a < b:  # вертикальный
        width = short_side
        height = round(short_side * b / a)
    else:  # горизонтальный
        height = short_side
        width = round(short_side * a / b)
    return width - width % 2, height - height % 2


def video_bitrate(width: int, height: int, fps: int, codec: str) -> int:
    return int(width * height * fps * BITS_PER_PIXEL[codec])


def estimate_size_bytes(duration: float, settings: ExportSettings) -> int:
    """Примерный размер файла. Реальный размер зависит от содержимого кадров."""
    width, height = frame_size(settings.aspect, settings.short_side)
    total_bps = video_bitrate(width, height, settings.fps, settings.codec) + AUDIO_BITRATE
    return int(total_bps * duration / 8)


FOCUS_OPTIONS = ("center", "left", "right", "top", "bottom")


def _focus_crop(focus: str) -> tuple[str, str]:
    """Положение обрезки. Лишняя часть кадра отрезается по той оси, где она есть."""
    if focus == "left":
        return "0", "(in_h-out_h)/2"
    if focus == "right":
        return "in_w-out_w", "(in_h-out_h)/2"
    if focus == "top":
        return "(in_w-out_w)/2", "0"
    if focus == "bottom":
        return "(in_w-out_w)/2", "in_h-out_h"
    return "(in_w-out_w)/2", "(in_h-out_h)/2"


def build_args(
    segments: Sequence[Segment],
    settings: ExportSettings,
    encoder: Encoder,
    output: Path,
    overlay: "OverlayTemplate | None" = None,
    text_dir: Path | None = None,
) -> list[str]:
    if not segments:
        raise ValueError("Нет фрагментов для экспорта")

    width, height = frame_size(settings.aspect, settings.short_side)
    bitrate = video_bitrate(width, height, settings.fps, settings.codec)
    args: list[str] = []
    graph: list[str] = []
    labels: list[str] = []

    for i, seg in enumerate(segments):
        length = seg.length
        if length <= 0:
            raise ValueError(f"Пустой фрагмент: {seg.path}")
        if seg.kind == "image":
            args += ["-loop", "1", "-t", f"{length:.3f}", "-framerate", str(settings.fps), "-i", seg.path]
        else:
            args += ["-ss", f"{seg.start:.3f}", "-t", f"{length:.3f}", "-i", seg.path]

        if seg.kind == "video" and seg.crop_path:
            from ai_video_editor.engine.reframe import crop_expressions

            x_expr, y_expr = crop_expressions(seg.crop_path)
            graph.append(
                f"[{i}:v]setpts=PTS-STARTPTS,"
                f"crop={int(seg.crop_path['crop_w'])}:{int(seg.crop_path['crop_h'])}:'{x_expr}':'{y_expr}',"
                f"scale={width}:{height},setsar=1,fps={settings.fps},format=yuv420p[v{i}]"
            )
        elif seg.focus != "center" and seg.kind == "video":
            x_expr, y_expr = _focus_crop(seg.focus)
            graph.append(
                f"[{i}:v]setpts=PTS-STARTPTS,"
                f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height}:{x_expr}:{y_expr},setsar=1,fps={settings.fps},format=yuv420p[v{i}]"
            )
        else:
            graph.append(
                f"[{i}:v]setpts=PTS-STARTPTS,"
                f"scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},setsar=1,fps={settings.fps},format=yuv420p[v{i}]"
            )
        if seg.kind == "video" and seg.has_audio:
            graph.append(
                f"[{i}:a]asetpts=PTS-STARTPTS,aresample={AUDIO_RATE},"
                f"aformat=channel_layouts=stereo[a{i}]"
            )
        else:
            # Тишина нужной длины: у фото и видео без звука аудиодорожки нет.
            graph.append(
                f"anullsrc=r={AUDIO_RATE}:cl=stereo,atrim=end={length:.3f},asetpts=PTS-STARTPTS[a{i}]"
            )
        labels.append(f"[v{i}][a{i}]")

    graph.append(f"{''.join(labels)}concat=n={len(segments)}:v=1:a=1[vout][aout]")
    if overlay is not None and not overlay.is_empty:
        if text_dir is None:
            raise ValueError("Для наложения слоёв нужна папка для текстовых слоёв")
        from ai_video_editor.core.overlay import build_plan

        plan = build_plan(overlay, width, height, len(segments), "vout", "vfinal", text_dir,
                          duration=sum(seg.length for seg in segments), audio_in="aout")
        args += plan.inputs  # входы слоёв идут после входов фрагментов
        graph.extend(plan.filters)
        audio_label = plan.audio_out or "aout"
    else:
        graph.append("[vout]null[vfinal]")
        audio_label = "aout"

    args += [
        "-filter_complex", ";".join(graph),
        "-map", "[vfinal]", "-map", f"[{audio_label}]",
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
        args += ["-tag:v", "hvc1"]  # без этого QuickTime и Safari не открывают HEVC в MP4
    args.append(str(output))
    return args


def export(
    segments: Sequence[Segment],
    settings: ExportSettings,
    encoder: Encoder,
    output: Path,
    ffmpeg: str,
    on_progress: ProgressFn | None = None,
    cancel: threading.Event | None = None,
    threads: int | None = None,
    overlay: "OverlayTemplate | None" = None,
    text_dir: Path | None = None,
) -> Path:
    """Экспортирует ролик. overlay — слои поверх готового кадра (тот же проход кодирования).

    threads ограничивает число потоков программного кодирования и декодирования.
    Аппаратные энкодеры (VideoToolbox, NVENC) этим параметром не управляются. Пишет во временный файл и переименовывает по завершении.

    При ошибке или отмене временный файл удаляется, поэтому в папке не остаётся
    обрезков с похожим на готовый именем.
    """
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_name(f"{output.stem}.partial{output.suffix}")
    total = sum(seg.length for seg in segments)

    args = build_args(segments, settings, encoder, partial, overlay=overlay, text_dir=text_dir)
    if threads:
        # Выходная опция идёт перед путём к файлу, который всегда последний.
        args = args[:-1] + ["-threads", str(int(threads))] + args[-1:]
    try:
        run_ffmpeg(ffmpeg, args, duration=total, on_progress=on_progress, cancel=cancel)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    partial.replace(output)
    return output
