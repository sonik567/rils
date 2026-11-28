"""Определение доступных видеоэнкодеров.

Наличие энкодера в сборке FFmpeg ещё не значит, что он работает на этой машине
(нет драйвера, нет GPU, нет поддержки кодека). Поэтому каждый кандидат реально
кодирует короткий тестовый клип. Результат кэшируется по версии FFmpeg.
"""
from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

from ai_video_editor.core.process import run_capture


@dataclass(frozen=True)
class Encoder:
    codec: str  # "h264" | "h265"
    name: str  # имя энкодера в FFmpeg
    label: str  # название для пользователя
    kind: str  # "hardware" | "software"
    extra: tuple[str, ...] = ()


# Порядок важен: аппаратные энкодеры идут раньше программных, внутри — по приоритету.
# Для Windows (NVIDIA) первым стоит NVENC, для Apple Silicon — VideoToolbox.
ENCODERS: tuple[Encoder, ...] = (
    Encoder("h264", "h264_nvenc", "NVIDIA NVENC", "hardware", ("-preset", "p5", "-rc", "vbr")),
    Encoder("h264", "h264_videotoolbox", "Apple VideoToolbox", "hardware"),
    Encoder("h264", "h264_qsv", "Intel Quick Sync", "hardware", ("-preset", "medium")),
    Encoder("h264", "h264_amf", "AMD AMF", "hardware", ("-quality", "balanced")),
    Encoder("h264", "libx264", "x264 (процессор)", "software", ("-preset", "medium")),
    Encoder("h265", "hevc_nvenc", "NVIDIA NVENC", "hardware", ("-preset", "p5", "-rc", "vbr")),
    Encoder("h265", "hevc_videotoolbox", "Apple VideoToolbox", "hardware"),
    Encoder("h265", "hevc_qsv", "Intel Quick Sync", "hardware", ("-preset", "medium")),
    Encoder("h265", "hevc_amf", "AMD AMF", "hardware", ("-quality", "balanced")),
    Encoder("h265", "libx265", "x265 (процессор)", "software", ("-preset", "medium")),
)

ENCODER_BY_NAME = {enc.name: enc for enc in ENCODERS}


@dataclass(frozen=True)
class EncoderCheck:
    encoder: Encoder
    compiled_in: bool  # есть ли энкодер в сборке FFmpeg
    works: bool  # прошёл ли тестовый клип
    message: str = ""


class NoEncoderError(RuntimeError):
    """Ни один энкодер для запрошенного кодека не работает."""


def ffmpeg_version_line(ffmpeg: str) -> str:
    return run_capture([ffmpeg, "-hide_banner", "-version"]).splitlines()[0]


def compiled_encoder_names(ffmpeg: str) -> set[str]:
    out = run_capture([ffmpeg, "-hide_banner", "-encoders"])
    names: set[str] = set()
    for line in out.splitlines():
        parts = line.split()
        # Строки вида " V....D h264_nvenc  описание". Заголовки и легенду пропускаем.
        if len(parts) >= 2 and len(parts[0]) == 6 and parts[0][0] in "VAS":
            names.add(parts[1])
    return names


def try_encode(ffmpeg: str, encoder: Encoder, timeout: float = 60) -> tuple[bool, str]:
    """Кодирует 1 секунду тестового видео. Возвращает (успех, сообщение об ошибке)."""
    cmd = [
        ffmpeg, "-hide_banner", "-nostdin", "-v", "error",
        "-f", "lavfi", "-i", "testsrc=duration=1:size=640x360:rate=30",
        "-frames:v", "30", "-an",
        "-c:v", encoder.name, "-pix_fmt", "yuv420p", *encoder.extra,
        "-f", "null", "-",
    ]  # fmt: skip
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            **({"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {}),
        )
    except subprocess.TimeoutExpired:
        return False, "превышено время ожидания"
    if proc.returncode == 0:
        return True, ""
    lines = [line for line in proc.stderr.strip().splitlines() if line.strip()]
    return False, lines[-1] if lines else f"код {proc.returncode}"


def detect_encoders(ffmpeg: str) -> list[EncoderCheck]:
    """Проверяет все известные энкодеры. Энкодеры, которых нет в сборке, не тестируются."""
    compiled = compiled_encoder_names(ffmpeg)
    checks: list[EncoderCheck] = []
    for enc in ENCODERS:
        if enc.name not in compiled:
            checks.append(EncoderCheck(enc, compiled_in=False, works=False, message="нет в сборке FFmpeg"))
            continue
        ok, message = try_encode(ffmpeg, enc)
        checks.append(EncoderCheck(enc, compiled_in=True, works=ok, message=message))
    return checks


def load_or_detect(ffmpeg: str, cache_file: Path | None, force: bool = False) -> list[EncoderCheck]:
    """Использует кэш, если версия FFmpeg и путь к нему не изменились."""
    version = ffmpeg_version_line(ffmpeg)
    if cache_file is not None and cache_file.is_file() and not force:
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if cached.get("ffmpeg") == ffmpeg and cached.get("version") == version:
                return [
                    EncoderCheck(
                        encoder=ENCODER_BY_NAME[item["encoder"]["name"]],
                        compiled_in=item["compiled_in"],
                        works=item["works"],
                        message=item["message"],
                    )
                    for item in cached["checks"]
                    if item["encoder"]["name"] in ENCODER_BY_NAME
                ]
        except (json.JSONDecodeError, KeyError, OSError):
            pass  # повреждённый кэш просто перепроверяем

    checks = detect_encoders(ffmpeg)
    if cache_file is not None:
        payload = {
            "ffmpeg": ffmpeg,
            "version": version,
            "checks": [
                {
                    "encoder": asdict(c.encoder),
                    "compiled_in": c.compiled_in,
                    "works": c.works,
                    "message": c.message,
                }
                for c in checks
            ],
        }
        cache_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return checks


def choose_encoder(checks: list[EncoderCheck], codec: str, override: str | None = None) -> Encoder:
    """Выбирает энкодер для кодека.

    Ручной выбор пользователя учитывается, если энкодер работает. Иначе берётся
    первый работающий по приоритету. Программный энкодер — последний резерв.
    """
    working = [c.encoder for c in checks if c.works and c.encoder.codec == codec]
    if override:
        for enc in working:
            if enc.name == override:
                return enc
    if working:
        return working[0]
    raise NoEncoderError(f"Нет работающего энкодера для {codec}")
