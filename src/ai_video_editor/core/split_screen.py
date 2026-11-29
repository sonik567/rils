"""Split Screen: два фрагмента в одном кадре, один над другим или рядом.

Каждый источник кадрируется до своей ячейки: масштаб с заполнением, затем увеличение (zoom)
и положение в кадре (pan_x, pan_y от 0 до 1; 0.5 — центр). Ячейки делятся по соотношению
ratio (доля первой ячейки). Звук — из выбранного источника с громкостью, либо без звука.
Длительность: по короткому фрагменту, по длинному (короткий зацикливается) или заданная.
Сборка идёт через ffmpeg, Python не держит видео в памяти.
"""
from __future__ import annotations

import math
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from ai_video_editor.core.encoders import Encoder
from ai_video_editor.core.export import AUDIO_BITRATE, AUDIO_RATE, ExportSettings, frame_size, video_bitrate
from ai_video_editor.core.process import ProgressFn, run_ffmpeg

LAYOUTS = ("top_bottom", "left_right")
FOCUS = ("center", "left", "right", "top", "bottom")
DURATION_MODES = ("shortest", "longest", "custom")
RATIO_PRESETS = (0.5, 0.6, 0.7, 0.4, 0.3)  # 50/50, 60/40, 70/30 и зеркальные варианты
MIN_CELL_SECONDS = 0.5
MIN_RATIO, MAX_RATIO = 0.1, 0.9
MAX_ZOOM = 3.0


class SplitError(ValueError):
    pass


@dataclass(frozen=True)
class SplitSource:
    path: str
    start: float
    end: float
    has_audio: bool = False
    focus: str = "center"  # какая часть кадра остаётся при обрезке до ячейки (если pan не задан)
    zoom: float = 1.0  # 1.0 — без увеличения, до MAX_ZOOM
    pan_x: float | None = None  # 0..1, None — взять из focus
    pan_y: float | None = None
    volume: float = 1.0  # 0..2
    muted: bool = False

    @property
    def length(self) -> float:
        return self.end - self.start


def default_layout(aspect: str) -> str:
    """Для вертикального кадра ячейки идут друг над другом, для горизонтального — рядом."""
    return "top_bottom" if aspect in ("9:16", "4:5") else "left_right"


def _pan(src: SplitSource, layout: str) -> tuple[float, float]:
    """Положение окна обрезки как доли свободного места (0 — начало, 1 — конец)."""
    if src.pan_x is not None or src.pan_y is not None:
        return (src.pan_x if src.pan_x is not None else 0.5,
                src.pan_y if src.pan_y is not None else 0.5)
    if layout == "left_right":
        return {"left": 0.0, "right": 1.0}.get(src.focus, 0.5), 0.5
    return 0.5, {"top": 0.0, "bottom": 1.0}.get(src.focus, 0.5)


def shift_pan(value: float, delta: float) -> float:
    """Сдвиг положения окна обрезки при перетаскивании, в пределах 0..1."""
    return min(1.0, max(0.0, value + delta))


def _even(value: int) -> int:
    return max(2, value - value % 2)


def cell_sizes(layout: str, width: int, height: int, ratio: float) -> list[tuple[int, int]]:
    """Размеры двух ячеек. ratio — доля первой ячейки вдоль длинной оси."""
    if layout == "top_bottom":
        first = _even(round(height * ratio))
        return [(_even(width), first), (_even(width), _even(height - first))]
    first = _even(round(width * ratio))
    return [(first, _even(height)), (_even(width - first), _even(height))]


def validate(sources: Sequence[SplitSource], layout: str, audio_index: int, ratio: float = 0.5,
             duration_mode: str = "shortest", custom_duration: float | None = None) -> None:
    if layout not in LAYOUTS:
        raise SplitError(f"Неизвестная раскладка: {layout}")
    if len(sources) != 2:
        raise SplitError("Split Screen собирает ровно два фрагмента")
    if not 0 <= audio_index < len(sources):
        raise SplitError("Источник звука выбран неверно")
    if not MIN_RATIO <= ratio <= MAX_RATIO:
        raise SplitError("Соотношение ячеек должно быть от 10 % до 90 %")
    if duration_mode not in DURATION_MODES:
        raise SplitError(f"Неизвестный режим длительности: {duration_mode}")
    if duration_mode == "custom" and (custom_duration is None or custom_duration < MIN_CELL_SECONDS):
        raise SplitError(f"Длительность должна быть не меньше {MIN_CELL_SECONDS} с")
    for index, src in enumerate(sources, start=1):
        if src.focus not in FOCUS:
            raise SplitError(f"Неизвестная область кадра: {src.focus}")
        if src.start < 0 or src.length < MIN_CELL_SECONDS:
            raise SplitError(f"Фрагмент {index} короче {MIN_CELL_SECONDS} с или начинается раньше нуля")
        if not 1.0 <= src.zoom <= MAX_ZOOM:
            raise SplitError(f"Увеличение фрагмента {index} от 1 до {MAX_ZOOM:g}")
        for name, value in (("pan_x", src.pan_x), ("pan_y", src.pan_y)):
            if value is not None and not 0.0 <= value <= 1.0:
                raise SplitError(f"{name} фрагмента {index} должен быть от 0 до 1")
        if not 0.0 <= src.volume <= 2.0:
            raise SplitError(f"Громкость фрагмента {index} от 0 до 2")


def output_duration(sources: Sequence[SplitSource], duration_mode: str = "shortest",
                    custom_duration: float | None = None) -> float:
    lengths = [src.length for src in sources]
    if duration_mode == "longest":
        return max(lengths)
    if duration_mode == "custom" and custom_duration is not None:
        return custom_duration
    return min(lengths)


def filter_graph(
    sources: Sequence[SplitSource],
    layout: str,
    settings: ExportSettings,
    audio_index: int = 0,
    ratio: float = 0.5,
    duration_mode: str = "shortest",
    custom_duration: float | None = None,
    with_audio: bool = True,
    overlay=None,
    text_dir: Path | None = None,
) -> tuple[list[str], list[str], float]:
    """Входы ffmpeg, цепочки filter_complex и длительность. Общий граф для экспорта и предпросмотра.

    with_audio=False собирает только видео: несвязанный выход аудио ffmpeg не принимает.
    """
    validate(sources, layout, audio_index, ratio, duration_mode, custom_duration)
    width, height = frame_size(settings.aspect, settings.short_side)
    cells = cell_sizes(layout, width, height, ratio)
    duration = output_duration(sources, duration_mode, custom_duration)
    fps = settings.fps

    inputs: list[str] = []
    graph: list[str] = []
    input_index = 0
    chosen = sources[audio_index]
    for i, (src, (cw, ch)) in enumerate(zip(sources, cells)):
        # Короткий фрагмент в режимах «длинный» и «своя длительность» повторяется нужное число раз.
        reps = max(1, math.ceil(duration / src.length - 1e-9)) if src.length < duration - 1e-3 else 1
        indices = []
        for _ in range(reps):
            inputs += ["-ss", f"{src.start:.3f}", "-t", f"{src.length:.3f}", "-i", src.path]
            indices.append(input_index)
            input_index += 1
        if reps > 1:
            joined = "".join(f"[{k}:v]" for k in indices)
            graph.append(f"{joined}concat=n={reps}:v=1:a=0,setpts=PTS-STARTPTS[sv{i}]")
        else:
            graph.append(f"[{indices[0]}:v]setpts=PTS-STARTPTS[sv{i}]")
        px, py = _pan(src, layout)
        sw, sh = _even(round(cw * src.zoom)), _even(round(ch * src.zoom))
        graph.append(
            f"[sv{i}]scale={sw}:{sh}:force_original_aspect_ratio=increase,"
            f"crop={cw}:{ch}:(in_w-out_w)*{px:.4f}:(in_h-out_h)*{py:.4f},setsar=1,fps={fps},"
            f"format=yuv420p,trim=duration={duration:.3f},setpts=PTS-STARTPTS[v{i}]"
        )
        if with_audio and i == audio_index and src.has_audio and not src.muted:
            if reps > 1:
                joined = "".join(f"[{k}:a]" for k in indices)
                graph.append(f"{joined}concat=n={reps}:v=0:a=1[aa{i}]")
            else:
                graph.append(f"[{indices[0]}:a]anull[aa{i}]")

    stack = "vstack" if layout == "top_bottom" else "hstack"
    graph.append(f"[v0][v1]{stack}=inputs=2[vout]")
    # Звук основного источника идёт в aout_base, если рекламные слои берут звук: смесь получит имя aout.
    ad_audio_on = bool(with_audio and overlay is not None and not overlay.is_empty
                       and any(layer.kind == "video" and layer.audio for layer in overlay.layers))
    base_audio = "aout_base" if ad_audio_on else "aout"
    if overlay is not None and not overlay.is_empty:
        if text_dir is None:
            raise SplitError("Для наложения слоёв нужна папка для текстовых слоёв")
        from ai_video_editor.core.overlay import build_plan

        plan = build_plan(overlay, width, height, inputs.count("-i"), "vout", "vfinal", text_dir,
                          duration=duration, audio_in=base_audio, with_audio=with_audio, audio_out_label="aout")
        inputs = inputs + plan.inputs
        graph.extend(plan.filters)
    else:
        graph.append("[vout]null[vfinal]")

    if not with_audio:
        return inputs, graph, duration
    if chosen.has_audio and not chosen.muted:
        graph.append(
            f"[aa{audio_index}]volume={chosen.volume:.3f},atrim=end={duration:.3f},asetpts=PTS-STARTPTS,"
            f"aresample={AUDIO_RATE},aformat=channel_layouts=stereo[{base_audio}]"
        )
    else:
        graph.append(f"anullsrc=r={AUDIO_RATE}:cl=stereo,atrim=end={duration:.3f},asetpts=PTS-STARTPTS[{base_audio}]")
    if ad_audio_on and "[aout]" not in "".join(graph):
        graph.append(f"[{base_audio}]anull[aout]")  # рекламные звуковые слои не вышли: остаётся основной звук
    return inputs, graph, duration


def build_args(
    sources: Sequence[SplitSource],
    layout: str,
    settings: ExportSettings,
    encoder: Encoder,
    output: Path,
    audio_index: int = 0,
    threads: int | None = None,
    ratio: float = 0.5,
    duration_mode: str = "shortest",
    custom_duration: float | None = None,
    overlay=None,
    text_dir: Path | None = None,
) -> tuple[list[str], float]:
    """Возвращает аргументы ffmpeg и длительность результата."""
    inputs, graph, duration = filter_graph(sources, layout, settings, audio_index, ratio,
                                           duration_mode, custom_duration, overlay=overlay, text_dir=text_dir)
    width, height = frame_size(settings.aspect, settings.short_side)
    args: list[str] = ["-hide_banner", "-y", *inputs]
    bitrate = video_bitrate(width, height, settings.fps, settings.codec)
    args += [
        "-filter_complex", ";".join(graph),
        "-map", "[vfinal]", "-map", "[aout]",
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


def render_preview(
    sources: Sequence[SplitSource],
    layout: str,
    settings: ExportSettings,
    output: Path,
    ffmpeg: str,
    at: float = 0.0,
    ratio: float = 0.5,
    duration_mode: str = "shortest",
    custom_duration: float | None = None,
    audio_index: int = 0,
    overlay=None,
    text_dir: Path | None = None,
) -> Path:
    """Один кадр результата в PNG: тот же граф, что и при экспорте, без кодирования видео."""
    inputs, graph, duration = filter_graph(sources, layout, settings, audio_index, ratio,
                                           duration_mode, custom_duration, with_audio=False,
                                           overlay=overlay, text_dir=text_dir)
    at = min(max(0.0, at), max(0.0, duration - 0.04))
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    args = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *inputs,
        "-filter_complex", ";".join(graph),
        "-map", "[vfinal]", "-ss", f"{at:.3f}", "-frames:v", "1", str(output),
    ]
    try:
        completed = subprocess.run(args, capture_output=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SplitError(f"Предпросмотр не построен: {exc}") from exc
    if completed.returncode != 0 or not output.exists():
        tail = completed.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["ошибка ffmpeg"]
        raise SplitError(f"Предпросмотр не построен: {tail[0]}")
    return output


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
    ratio: float = 0.5,
    duration_mode: str = "shortest",
    custom_duration: float | None = None,
    overlay=None,
    text_dir: Path | None = None,
) -> Path:
    """Пишет во временный файл и переименовывает по завершении, как core.export."""
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_name(f"{output.stem}.partial{output.suffix}")
    args, duration = build_args(sources, layout, settings, encoder, partial, audio_index, threads,
                                ratio, duration_mode, custom_duration, overlay=overlay, text_dir=text_dir)
    try:
        run_ffmpeg(ffmpeg, args, duration=duration, on_progress=on_progress, cancel=cancel)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    partial.replace(output)
    return output
