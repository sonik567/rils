"""Слои поверх видео: рекламные шаблоны и многослойный редактор.

Слой — видео, изображение, PNG с прозрачностью, логотип или текст. Положение — центр слоя
в долях кадра (x, y от 0 до 1), размер — ширина в долях ширины кадра, прозрачность 0..1,
поворот в градусах, время появления и исчезновения — секунды на выходной шкале (end пусто — до конца).

Два способа применения:
- build_plan(): слои добавляются в граф того же экспорта, один проход кодирования (экспорт, Split Screen).
- apply_to_file(): отдельный проход для готового файла (клипы из движка с субтитрами, Live).
Исходный файл не меняется: результат пишется в новый файл. Звук слоёв-видео не используется.
"""
from __future__ import annotations

import hashlib
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from ai_video_editor.core.encoders import Encoder
from ai_video_editor.core.export import AUDIO_BITRATE, video_bitrate
from ai_video_editor.core.media import probe
from ai_video_editor.core.process import _popen_kwargs

KINDS = ("video", "image", "png", "logo", "text")
IMAGE_KINDS = ("image", "png", "logo")
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
VIDEO_EXTENSIONS = (".mp4", ".mov", ".m4v", ".webm", ".mkv")
MAX_LAYERS = 12
HEX_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")
FONT_FILE = Path(__file__).resolve().parents[1] / "assets" / "fonts" / "GolosText-Bold.ttf"


class OverlayError(ValueError):
    pass


@dataclass(frozen=True)
class Layer:
    kind: str
    source: str = ""
    text: str = ""
    x: float = 0.5
    y: float = 0.5
    scale: float = 0.3
    opacity: float = 1.0
    rotation: float = 0.0
    start: float = 0.0
    end: float | None = None
    color: str = "#FFFFFF"
    background: str = ""
    font_size: float = 0.05  # высота шрифта, доля высоты кадра
    name: str = ""
    audio: bool = False  # брать звук видеослоя (только для вида «video»)
    volume: float = 1.0  # громкость звука слоя, 0–2

    def validate(self) -> None:
        if self.kind not in KINDS:
            raise OverlayError(f"Неизвестный вид слоя: {self.kind}")
        if self.audio and self.kind != "video":
            raise OverlayError("Звук можно брать только у видеослоя")
        if not 0.0 <= self.volume <= 2.0:
            raise OverlayError("Громкость звука слоя от 0 до 200 %")
        if self.kind == "text":
            if not self.text.strip():
                raise OverlayError("Текстовый слой пустой: введите текст")
            if not 0.01 <= self.font_size <= 0.3:
                raise OverlayError("Размер текста от 1 % до 30 % высоты кадра")
        else:
            if not self.source:
                raise OverlayError(f"Слою «{self.kind}» нужен файл")
            suffix = Path(self.source).suffix.lower()
            allowed = VIDEO_EXTENSIONS if self.kind == "video" else IMAGE_EXTENSIONS
            if suffix not in allowed:
                raise OverlayError(f"Формат {suffix or '?'} не подходит для слоя «{self.kind}»")
            if not 0.01 <= self.scale <= 2.0:
                raise OverlayError("Размер слоя от 1 % до 200 % ширины кадра")
        if not -0.5 <= self.x <= 1.5 or not -0.5 <= self.y <= 1.5:
            raise OverlayError("Положение слоя: координаты от -0.5 до 1.5 (доли кадра)")
        if not 0.0 <= self.opacity <= 1.0:
            raise OverlayError("Прозрачность от 0 до 100 %")
        if not -180 <= self.rotation <= 180:
            raise OverlayError("Поворот от -180 до 180 градусов")
        if self.start < 0:
            raise OverlayError("Слой не может начинаться раньше нуля")
        if self.end is not None and self.end <= self.start:
            raise OverlayError("Конец слоя должен быть позже его начала")
        for label, value in (("цвет текста", self.color), ("подложка", self.background)):
            if value and not HEX_COLOR.match(value):
                raise OverlayError(f"Неверный {label}: нужен вид #RRGGBB")

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind, "source": self.source, "text": self.text, "x": self.x, "y": self.y,
            "scale": self.scale, "opacity": self.opacity, "rotation": self.rotation, "start": self.start,
            "end": self.end, "color": self.color, "background": self.background,
            "font_size": self.font_size, "name": self.name, "audio": self.audio, "volume": self.volume,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Layer":
        known = {f for f in cls.__dataclass_fields__}
        layer = cls(**{k: v for k, v in data.items() if k in known})
        layer.validate()
        return layer


@dataclass(frozen=True)
class OverlayTemplate:
    name: str
    layers: tuple[Layer, ...] = field(default_factory=tuple)

    def validate(self) -> None:
        if not self.name.strip():
            raise OverlayError("У шаблона должно быть имя")
        if len(self.layers) > MAX_LAYERS:
            raise OverlayError(f"В шаблоне не больше {MAX_LAYERS} слоёв")
        for layer in self.layers:
            layer.validate()

    @property
    def is_empty(self) -> bool:
        return not self.layers

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "layers": [layer.to_dict() for layer in self.layers]}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "OverlayTemplate":
        template = cls(name=str(data.get("name", "")),
                       layers=tuple(Layer.from_dict(item) for item in data.get("layers", [])))
        template.validate()
        return template


def layers_fingerprint(layers: Sequence[Layer]) -> str:
    """Короткий отпечаток слоёв: нужен, чтобы не путать кэш текстовых слоёв при изменении текста."""
    raw = repr([layer.to_dict() for layer in layers]).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _even(value: float) -> int:
    return max(2, int(round(value)) // 2 * 2)


def _enable(layer: Layer) -> str:
    if layer.end is None:
        return f"enable='gte(t,{layer.start:.3f})'"
    return f"enable='between(t,{layer.start:.3f},{layer.end:.3f})'"


def render_text_png(layer: Layer, frame_height: int, out: Path) -> Path:
    """Текстовый слой рисуется Pillow в PNG с прозрачным фоном. Прозрачность задаётся позже в графе."""
    from PIL import Image, ImageColor, ImageDraw, ImageFont

    size = max(8, int(round(frame_height * layer.font_size)))
    try:
        font = ImageFont.truetype(str(FONT_FILE), size)
    except OSError:
        try:
            font = ImageFont.load_default(size=size)
        except TypeError:  # старый Pillow без размера у встроенного шрифта
            font = ImageFont.load_default()
    lines = layer.text.split("\n")
    pad = max(4, size // 4)
    probe_img = Image.new("RGBA", (1, 1))
    draw = ImageDraw.Draw(probe_img)
    widths = [draw.textbbox((0, 0), line, font=font)[2] for line in lines]
    line_h = int(size * 1.25)
    width = max(widths + [1]) + pad * 2
    height = line_h * len(lines) + pad * 2
    image = Image.new("RGBA", (width + width % 2, height + height % 2), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    if layer.background:
        rgb = ImageColor.getrgb(layer.background)
        draw.rectangle((0, 0, image.width - 1, image.height - 1), fill=(*rgb, 255))
    fill = (*ImageColor.getrgb(layer.color), 255)
    for index, line in enumerate(lines):
        draw.text((pad, pad + index * line_h), line, font=font, fill=fill)
    out.parent.mkdir(parents=True, exist_ok=True)
    image.save(out, "PNG")
    return out


@dataclass
class OverlayPlan:
    inputs: list[str]  # аргументы ffmpeg для входов слоёв
    filters: list[str]  # цепочки filter_complex
    out_label: str
    input_count: int
    audio_out: str | None = None  # метка смешанного звука; None — звук слоёв не используется


def _probe_has_audio(path: Path) -> bool:
    return probe(path, "ffprobe").has_audio


def build_plan(
    template: OverlayTemplate | Sequence[Layer],
    frame_width: int,
    frame_height: int,
    first_input: int,
    base_label: str,
    out_label: str,
    text_dir: Path,
    duration: float,
    audio_in: str | None = None,
    with_audio: bool = True,
    audio_out_label: str = "adout",
) -> OverlayPlan:
    """Граф наложения: base_label — выход основного видео, out_label — результат.

    first_input — номер первого входа слоя в ffmpeg (сразу после входов основного видео).
    duration — длительность основного видео. Картинки подаются на это время: бесконечный вход
    заставил бы overlay ждать конца, которого не будет.
    audio_in — метка звука основного видео (например «aout» или «0:a»); звук слоёв смешивается с ним.
    Основной звук не уменьшается: amix с normalize=0, его длина задаёт конец смеси.
    with_audio=False — звук слоёв не строится (для предпросмотра без аудиовыхода).
    audio_out_label — метка, под которой выходит смешанный звук.
    """
    if duration <= 0:
        raise OverlayError("Неизвестна длительность основного видео")
    layers = template.layers if isinstance(template, OverlayTemplate) else tuple(template)
    if not layers:
        raise OverlayError("Нет слоёв для наложения")
    inputs: list[str] = []
    filters: list[str] = []
    ad_audio: list[str] = []  # метки звука слоёв
    prev = base_label
    index_input = first_input
    for i, layer in enumerate(layers):
        layer.validate()
        label = f"lay{i}"
        if layer.kind == "text":
            png = render_text_png(layer, frame_height, Path(text_dir) / f"text_{i}_{layers_fingerprint([layer])}.png")
            inputs += ["-loop", "1", "-t", f"{duration:.3f}", "-i", str(png)]
            width = None  # размер текста уже в картинке
        elif layer.kind == "video":
            src = Path(layer.source)
            if not src.exists():
                raise OverlayError(f"Файл слоя не найден: {src}")
            inputs += ["-i", str(src)]
            width = _even(frame_width * layer.scale)
            if layer.audio and with_audio:
                if not _probe_has_audio(src):
                    raise OverlayError(f"В видео «{src.name}» нет звука. Снимите галочку «Звук слоя».")
                ad = _ad_audio_chain(layer, index_input, duration, f"ada{i}")
                if ad is not None:
                    filters.append(ad)
                    ad_audio.append(f"ada{i}")
        else:
            src = Path(layer.source)
            if not src.exists():
                raise OverlayError(f"Файл слоя не найден: {src}")
            inputs += ["-loop", "1", "-t", f"{duration:.3f}", "-i", str(src)]
            width = _even(frame_width * layer.scale)

        chain = [f"[{index_input}:v]"]
        if layer.kind == "video":
            chain.append(f"setpts=PTS-STARTPTS+{layer.start:.3f}/TB,")
        chain.append("format=rgba,")
        if width is not None:
            chain.append(f"scale={width}:-2,")
        if layer.rotation:
            rad = f"{layer.rotation}*PI/180"
            chain.append(f"rotate={rad}:c=none:ow=rotw({rad}):oh=roth({rad}),")
        chain.append(f"colorchannelmixer=aa={layer.opacity:.3f}[{label}]")
        filters.append("".join(chain))

        overlay_out = out_label if i == len(layers) - 1 else f"ov{i}"
        eof = ":eof_action=pass" if layer.kind == "video" else ""
        filters.append(
            f"[{prev}][{label}]overlay=x=W*{layer.x:.4f}-w/2:y=H*{layer.y:.4f}-h/2:"
            f"{_enable(layer)}{eof}:format=auto[{overlay_out}]"
        )
        prev = overlay_out
        index_input += 1

    audio_out = None
    if ad_audio:
        audio_out = audio_out_label
        sources = ([f"[{audio_in}]"] if audio_in else []) + [f"[{label}]" for label in ad_audio]
        if len(sources) == 1:
            filters.append(f"{sources[0]}anull[{audio_out}]")
        else:
            ending = "first" if audio_in else "longest"
            mixed = audio_out if audio_in else f"{audio_out}_raw"
            filters.append(
                f"{''.join(sources)}amix=inputs={len(sources)}:duration={ending}:"
                f"dropout_transition=0:normalize=0[{mixed}]"
            )
            if not audio_in:  # без основного звука смесь обрезаем по длине ролика
                filters.append(f"[{mixed}]atrim=end={duration:.3f},asetpts=PTS-STARTPTS[{audio_out}]")
    return OverlayPlan(inputs=inputs, filters=filters, out_label=out_label, input_count=index_input - first_input,
                       audio_out=audio_out)


def _ad_audio_chain(layer: Layer, input_index: int, duration: float, label: str) -> str | None:
    """Звук видеослоя: обрезка по времени показа, задержка до появления, громкость.

    Возвращает None, если слой начинается после конца основного видео (звука не будет).
    """
    stop = duration if layer.end is None else min(layer.end, duration)
    length = stop - layer.start
    if length <= 0:
        return None
    parts = [f"[{input_index}:a]atrim=0:{length:.3f}", "asetpts=PTS-STARTPTS"]
    delay_ms = int(round(layer.start * 1000))
    if delay_ms > 0:
        parts.append(f"adelay={delay_ms}:all=1")
    parts.append(f"volume={layer.volume:.3f}")
    return ",".join(parts) + f"[{label}]"


def apply_to_file(
    source: Path,
    template: OverlayTemplate,
    out: Path,
    ffmpeg: str,
    encoder: Encoder,
    ffprobe: str,
    text_dir: Path,
) -> Path:
    """Отдельный проход: слои на готовом файле. Звук основного файла копируется без изменений."""
    if template.is_empty:
        raise OverlayError("Шаблон без слоёв: нечего накладывать")
    template.validate()
    info = probe(Path(source), ffprobe)
    width, height = info.width - info.width % 2, info.height - info.height % 2
    rate = int(round(info.fps or 30))
    base_audio = "0:a" if info.has_audio else None
    plan = build_plan(template, width, height, 1, "base", "vfinal", text_dir, duration=float(info.duration),
                      audio_in=base_audio)
    graph = ["[0:v]setpts=PTS-STARTPTS,format=yuv420p[base]", *plan.filters]
    codec = "h265" if ("265" in encoder.name or "hevc" in encoder.name) else "h264"
    bitrate = video_bitrate(width, height, rate, codec)
    out = Path(out)
    partial = out.with_name(f"{out.stem}.partial{out.suffix}")
    args = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(source), *plan.inputs,
        "-filter_complex", ";".join(graph),
        "-map", "[vfinal]", "-map", (f"[{plan.audio_out}]" if plan.audio_out else "0:a?"),
        "-c:v", encoder.name, "-b:v", str(bitrate), "-maxrate", str(int(bitrate * 1.5)),
        "-bufsize", str(bitrate * 2), *encoder.extra, "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", str(AUDIO_BITRATE), "-movflags", "+faststart",
        str(partial),
    ]  # fmt: skip
    try:
        done = subprocess.run(args, capture_output=True, timeout=3600, **_popen_kwargs())
    except (OSError, subprocess.TimeoutExpired) as exc:
        partial.unlink(missing_ok=True)
        raise OverlayError(f"Слои не наложены: {exc}") from exc
    if done.returncode != 0 or not partial.exists():
        partial.unlink(missing_ok=True)
        tail = done.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["ошибка ffmpeg"]
        raise OverlayError(f"Слои не наложены: {tail[0]}")
    partial.replace(out)
    return out


def make_finisher(
    template: OverlayTemplate | None,
    ffmpeg: str,
    ffprobe: str,
    encoder: Encoder,
    text_dir: Path,
):
    """Шаг для клипов (render_separate_clips, render_subtitled): накладывает слои на готовый временный файл.

    Без шаблона возвращает None, и клип идёт дальше без изменений.
    """
    if template is None or template.is_empty:
        return None

    def finish(src: Path) -> Path:
        src = Path(src)
        out = src.with_name(f"{src.stem}.ad.mp4")
        apply_to_file(src, template, out, ffmpeg, encoder, ffprobe, text_dir)
        src.unlink(missing_ok=True)
        return out

    return finish


def render_template_preview(
    template: OverlayTemplate,
    out: Path,
    ffmpeg: str,
    text_dir: Path,
    at: float = 0.5,
    width: int = 540,
    height: int = 960,
) -> Path:
    """Один кадр шаблона на сером фоне: для страницы «Реклама», без исходного видео."""
    template.validate()
    if template.is_empty:
        raise OverlayError("Шаблон без слоёв: нечего показывать")
    duration = max(at + 1.0, max((layer.end or layer.start) for layer in template.layers) + 1.0)
    plan = build_plan(template, width, height, 1, "base", "vfinal", text_dir, duration=duration)
    graph = ["[0:v]format=rgba[base]", *plan.filters]
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    args = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-t", f"{duration:.3f}", "-i", f"color=c=0x6b7280:s={width}x{height}:r=25",
        *plan.inputs,
        "-filter_complex", ";".join(graph),
        "-map", "[vfinal]", "-ss", f"{at:.3f}", "-frames:v", "1", str(out),
    ]
    try:
        done = subprocess.run(args, capture_output=True, timeout=120, **_popen_kwargs())
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise OverlayError(f"Предпросмотр не построен: {exc}") from exc
    if done.returncode != 0 or not out.exists():
        tail = done.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["ошибка ffmpeg"]
        raise OverlayError(f"Предпросмотр не построен: {tail[0]}")
    return out
