"""Анализ исходных файлов через ffprobe и создание миниатюр."""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

from ai_video_editor.core.process import ToolError, run_capture, run_ffmpeg

VIDEO_EXTENSIONS = frozenset({".mp4", ".mov", ".mkv", ".avi", ".webm"})
AUDIO_EXTENSIONS = frozenset({".mp3", ".wav"})
IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg"})
SUPPORTED_EXTENSIONS = VIDEO_EXTENSIONS | AUDIO_EXTENSIONS | IMAGE_EXTENSIONS

# Фото в монтаже показываются как стоп-кадр этой длительности, пока пользователь не изменит её.
IMAGE_DEFAULT_DURATION = 5.0


class MediaError(RuntimeError):
    """Файл нельзя использовать: нет нужных дорожек, неподдерживаемый формат, повреждён."""


@dataclass(frozen=True)
class MediaInfo:
    path: str
    kind: str  # "video" | "audio" | "image"
    duration: float
    width: int = 0
    height: int = 0
    fps: float = 0.0
    has_audio: bool = False
    codec: str = ""

    @property
    def name(self) -> str:
        return Path(self.path).name


def media_kind(path: Path) -> str | None:
    suffix = path.suffix.lower()
    if suffix in VIDEO_EXTENSIONS:
        return "video"
    if suffix in AUDIO_EXTENSIONS:
        return "audio"
    if suffix in IMAGE_EXTENSIONS:
        return "image"
    return None


def _parse_rate(text: str | None) -> float:
    """ffprobe отдаёт частоту кадров дробью, например 30000/1001."""
    if not text:
        return 0.0
    num_text, _, den_text = text.partition("/")
    try:
        num = float(num_text)
        den = float(den_text) if den_text else 1.0
    except ValueError:
        return 0.0
    return num / den if den else 0.0


def _float_or_zero(value: object) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


def probe(path: Path, ffprobe: str) -> MediaInfo:
    """Читает параметры файла. Бросает MediaError, если файл не подходит."""
    kind = media_kind(path)
    if kind is None:
        raise MediaError(f"Неподдерживаемый формат: {path.name}")
    if not path.is_file():
        raise MediaError(f"Файл не найден: {path}")

    try:
        raw = run_capture(
            [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]
        )
        data = json.loads(raw)
    except (ToolError, json.JSONDecodeError) as exc:
        raise MediaError(f"Не удалось прочитать файл {path.name}: {exc}") from exc

    streams = data.get("streams", [])
    fmt = data.get("format", {})
    video = next(
        (
            s
            for s in streams
            if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
        ),
        None,
    )
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    format_duration = _float_or_zero(fmt.get("duration"))

    if kind == "audio":
        if audio is None:
            raise MediaError(f"В файле {path.name} нет аудиодорожки")
        return MediaInfo(
            path=str(path.resolve()),
            kind="audio",
            duration=format_duration,
            has_audio=True,
            codec=audio.get("codec_name", ""),
        )

    if video is None:
        raise MediaError(f"В файле {path.name} нет видеодорожки")

    width = int(video.get("width", 0) or 0)
    height = int(video.get("height", 0) or 0)
    codec = video.get("codec_name", "")

    if kind == "image":
        return MediaInfo(
            path=str(path.resolve()),
            kind="image",
            duration=IMAGE_DEFAULT_DURATION,
            width=width,
            height=height,
            codec=codec,
        )

    duration = format_duration or _float_or_zero(video.get("duration"))
    if duration <= 0:
        raise MediaError(f"Не удалось определить длительность {path.name}")
    return MediaInfo(
        path=str(path.resolve()),
        kind="video",
        duration=duration,
        width=width,
        height=height,
        fps=_parse_rate(video.get("avg_frame_rate") or video.get("r_frame_rate")),
        has_audio=audio is not None,
        codec=codec,
    )


def make_thumbnail(info: MediaInfo, ffmpeg: str, out_dir: Path) -> Path | None:
    """Миниатюра 320 px по ширине. Ошибка создания миниатюры не считается фатальной."""
    if info.kind == "audio":
        return None
    stat = os.stat(info.path)
    key = hashlib.sha1(f"{info.path}|{stat.st_mtime_ns}|{stat.st_size}".encode()).hexdigest()
    out = out_dir / f"{key}.jpg"
    if out.exists():
        return out

    seek = 0.0 if info.kind == "image" else min(1.0, info.duration / 3)
    args = ["-ss", f"{seek:.3f}", "-i", info.path, "-frames:v", "1", "-vf", "scale=320:-2", "-q:v", "4", str(out)]
    try:
        run_ffmpeg(ffmpeg, args)
    except ToolError:
        return None
    return out if out.exists() else None
