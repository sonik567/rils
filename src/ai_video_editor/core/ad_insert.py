"""Реклама внутри ролика: баннер внизу и вставка в середину с остановкой кадра.

Порядок на каждом ролике, один проход кодирования:
1. Вставка в середину. Ролик делится на две части по середине. На время рекламы главное видео
   останавливается на последнем кадре, поверх него показывается реклама (картинка или видео).
   Звук главного видео на это время молчит; звук рекламы-видео, если он есть, играет.
2. Баннер: статичный (картинка) или динамический (GIF или видео, зациклен). Стоит у нижнего края
   на всю длину ролика, включая рекламу.
3. Субтитры накладываются последними. Если баннер занимает место под субтитрами, субтитры
   поднимаются над ним, поэтому не перекрываются. Слова, звучащие во время вставки, не показываются;
   слова после середины сдвигаются на длительность рекламы.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from ai_video_editor.core.clips import ClipRequest, clip_stem, render_separate_clips
from ai_video_editor.core.encoders import Encoder
from ai_video_editor.core.export import AUDIO_BITRATE, video_bitrate
from ai_video_editor.core.media import probe
from ai_video_editor.core.process import Cancelled, _popen_kwargs
from ai_video_editor.core.subtitles import SubtitleStyle, WordList, build_clip_ass

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
ANIMATED_EXTENSIONS = (".gif",)
VIDEO_EXTENSIONS = (".mp4", ".mov", ".m4v", ".webm", ".mkv")

BANNER_SHARE_RANGE = (0.05, 0.30)
MIDROLL_SHARE_RANGE = (0.20, 1.00)
MIDROLL_SECONDS_RANGE = (1.0, 30.0)
# Нижняя граница субтитров в координатах ASS (см. engine.subtitles._pos_tag) и зазор над баннером.
SUBTITLE_BASE_Y = 1580
SUBTITLE_GAP = 30
MIN_MIDROLL_CLIP = 4.0  # короче этого ролик не делится


class AdError(ValueError):
    pass


@dataclass(frozen=True)
class AdSettings:
    banner: str = ""  # картинка, GIF или видео: баннер внизу
    banner_share: float = 0.12  # высота баннера, доля высоты кадра
    midroll: str = ""  # картинка или видео: вставка в середину
    midroll_seconds: float = 5.0  # сколько показывать картинку-рекламу
    midroll_share: float = 0.8  # ширина рекламы, доля ширины кадра

    @property
    def enabled(self) -> bool:
        return bool(self.banner or self.midroll)

    def validate(self) -> None:
        if self.banner:
            _check_file(self.banner, IMAGE_EXTENSIONS + ANIMATED_EXTENSIONS + VIDEO_EXTENSIONS, "баннера")
        if self.midroll:
            _check_file(self.midroll, IMAGE_EXTENSIONS + VIDEO_EXTENSIONS, "вставки")
        low, high = BANNER_SHARE_RANGE
        if not low <= self.banner_share <= high:
            raise AdError("Высота баннера: от 5 % до 30 % высоты кадра")
        low, high = MIDROLL_SECONDS_RANGE
        if not low <= self.midroll_seconds <= high:
            raise AdError("Показ картинки-рекламы: от 1 до 30 секунд")
        low, high = MIDROLL_SHARE_RANGE
        if not low <= self.midroll_share <= high:
            raise AdError("Ширина рекламы: от 20 % до 100 % ширины кадра")

    def to_dict(self) -> dict[str, Any]:
        return {
            "banner": self.banner, "banner_share": self.banner_share, "midroll": self.midroll,
            "midroll_seconds": self.midroll_seconds, "midroll_share": self.midroll_share,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AdSettings":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


def _check_file(path: str, allowed: tuple[str, ...], what: str) -> None:
    file = Path(path)
    if not file.exists():
        raise AdError(f"Файл {what} не найден: {file.name}")
    if file.suffix.lower() not in allowed:
        raise AdError(f"Формат {file.suffix or '?'} не подходит для {what}")


def is_image(path: str) -> bool:
    return Path(path).suffix.lower() in IMAGE_EXTENSIONS


def _even(value: float) -> int:
    return max(2, int(round(value)) // 2 * 2)


def shift_words(words: Sequence[dict[str, Any]], clip_start: float, split: Optional[float],
                ad_len: float) -> WordList:
    """Слова в локальном времени ролика с учётом вставки.

    split — момент вставки (локальные секунды), None — вставки нет. Слова до вставки не меняются,
    слова после неё сдвигаются на длительность рекламы. Слово, которое звучит через момент вставки,
    пропускается: его нельзя честно разрезать.
    """
    result: WordList = []
    for word in words:
        start = float(word["start"]) - clip_start
        end = float(word["end"]) - clip_start
        if split is not None:
            if end <= split:
                pass
            elif start >= split:
                start += ad_len
                end += ad_len
            else:
                continue
        result.append({**word, "start": start, "end": end})
    return result


def subtitle_lift(style: SubtitleStyle, banner_px: int) -> SubtitleStyle:
    """Поднимает субтитры над баннером, если баннер заходит на место под ними."""
    from ai_video_editor.engine.subtitles import PLAY_H

    if style.position != "bottom" or banner_px <= 0:
        return style
    room_below = PLAY_H - SUBTITLE_BASE_Y
    lift = max(0, banner_px + SUBTITLE_GAP - room_below)
    return replace(style, offset=style.offset + lift)


def _esc_path(path: Path) -> str:
    text = str(path).replace("\\", "/")
    return text.replace(":", "\\:").replace("'", "\\'")


def finish_clip(
    src: Path,
    out: Path,
    *,
    words: Sequence[dict[str, Any]],
    clip_start: float,
    subtitles: Optional[SubtitleStyle],
    settings: AdSettings,
    ffmpeg: str,
    ffprobe: str,
    encoder: Encoder,
    work: Path,
) -> Path:
    """Накладывает рекламу и субтитры на готовый клип. src не меняется, результат пишется в out."""
    settings.validate()
    from ai_video_editor.core.ffmpeg_select import SubtitlesUnavailable, require_ass
    from ai_video_editor.engine import config as engine_config
    from ai_video_editor.engine import custom_fonts

    src = Path(src)
    info = probe(src, ffprobe)
    width, height = _even(info.width), _even(info.height)
    rate = int(round(info.fps or 30))
    duration = float(info.duration)
    midroll = bool(settings.midroll)
    if midroll and duration < MIN_MIDROLL_CLIP:
        raise AdError("Ролик слишком короткий для вставки в середину")
    split = duration / 2 if midroll else None
    ad_info = None
    ad_len = 0.0
    if midroll:
        if is_image(settings.midroll):
            ad_len = settings.midroll_seconds
        else:
            ad_info = probe(Path(settings.midroll), ffprobe)
            ad_len = float(ad_info.duration)
    total = duration + ad_len

    from ai_video_editor.engine.subtitles import PLAY_H

    banner_px = 0
    banner_h = 0
    if settings.banner:
        banner_h = _even(height * settings.banner_share)
        banner_px = int(round(PLAY_H * settings.banner_share))  # высота баннера в координатах субтитров

    # Субтитры рисуются той же сборкой ffmpeg, что и обычные субтитры приложения (с libass).
    # Общий ffmpeg приложения может её не иметь, поэтому выбираем явно.
    run_ffmpeg = ffmpeg
    ass_path: Optional[Path] = None
    if subtitles is not None and subtitles.enabled:
        local = shift_words(words, clip_start, split, ad_len)
        ass_text = build_clip_ass(local, 0.0, total, subtitle_lift(subtitles, banner_px))
        if ass_text:
            try:
                require_ass(engine_config.ffmpeg())
            except SubtitlesUnavailable as exc:
                raise AdError(str(exc)) from exc
            run_ffmpeg = engine_config.ffmpeg()
            work.mkdir(parents=True, exist_ok=True)
            ass_path = work / f"{src.stem}.ass"
            ass_path.write_text(ass_text, encoding="utf-8")

    inputs: list[str] = ["-i", str(src)]
    parts: list[str] = []
    ad_index = banner_index = None
    next_index = 1
    if midroll:
        if is_image(settings.midroll):
            inputs += ["-loop", "1", "-t", f"{ad_len:.3f}", "-i", settings.midroll]
        else:
            inputs += ["-i", settings.midroll]
        ad_index = next_index
        next_index += 1
    if settings.banner:
        if Path(settings.banner).suffix.lower() in IMAGE_EXTENSIONS:
            inputs += ["-loop", "1", "-t", f"{total:.3f}", "-i", settings.banner]
        else:
            inputs += ["-stream_loop", "-1", "-t", f"{total:.3f}", "-i", settings.banner]
        banner_index = next_index
        next_index += 1

    # Видео: до вставки, стоп-кадр с рекламой, после вставки — склейка.
    if midroll:
        assert split is not None
        ad_w = _even(width * settings.midroll_share)
        parts.append(f"[0:v]trim=0:{split:.3f},setpts=PTS-STARTPTS[va]")
        parts.append(f"[0:v]trim=start={split:.3f},setpts=PTS-STARTPTS[vb]")
        parts.append(
            f"[0:v]trim=start={split:.3f}:duration=0.04,setpts=PTS-STARTPTS,"
            f"loop=loop=-1:size=1:start=0,fps={rate},trim=duration={ad_len:.3f},setpts=PTS-STARTPTS[frz]"
        )
        parts.append(f"[{ad_index}:v]scale={ad_w}:-2,format=rgba,setpts=PTS-STARTPTS[adv]")
        parts.append("[frz][adv]overlay=(W-w)/2:(H-h)/2:shortest=1,format=yuv420p[mid]")
        parts.append("[va][mid][vb]concat=n=3:v=1:a=0[vcat]")
    else:
        parts.append("[0:v]null[vcat]")

    # Звук: при вставке главный звук молчит на время рекламы.
    if info.has_audio:
        if midroll:
            assert split is not None
            fmt = "aformat=sample_rates=48000:channel_layouts=stereo"
            parts.append(f"[0:a]atrim=0:{split:.3f},asetpts=PTS-STARTPTS,{fmt}[aa]")
            parts.append(f"[0:a]atrim=start={split:.3f},asetpts=PTS-STARTPTS,{fmt}[ab]")
            if ad_info is not None and ad_info.has_audio:
                parts.append(f"[{ad_index}:a]atrim=0:{ad_len:.3f},asetpts=PTS-STARTPTS,{fmt}[am]")
            else:
                parts.append(f"anullsrc=r=48000:cl=stereo,atrim=duration={ad_len:.3f},"
                             f"asetpts=PTS-STARTPTS[am]")
            parts.append("[aa][am][ab]concat=n=3:v=0:a=1[acat]")
        else:
            parts.append("[0:a]anull[acat]")

    last = "vcat"
    if banner_index is not None:
        parts.append(f"[{banner_index}:v]scale={width}:{banner_h}:force_original_aspect_ratio=increase,"
                     f"crop={width}:{banner_h},format=rgba[bn]")
        parts.append(f"[vcat][bn]overlay=0:H-h[vban]")
        last = "vban"
    if ass_path is not None:
        fonts_dir = custom_fonts.libass_dir()
        parts.append(f"[{last}]ass=filename='{_esc_path(ass_path)}':fontsdir='{_esc_path(fonts_dir)}':"
                     f"alpha=1,format=yuv420p[vout]")
    else:
        parts.append(f"[{last}]format=yuv420p[vout]")

    codec = "h265" if ("265" in encoder.name or "hevc" in encoder.name) else "h264"
    bitrate = video_bitrate(width, height, rate, codec)
    out = Path(out)
    partial = out.with_name(f"{out.stem}.partial{out.suffix}")
    args = [run_ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *inputs,
            "-filter_complex", ";".join(parts), "-map", "[vout]"]
    if info.has_audio:
        args += ["-map", "[acat]", "-c:a", "aac", "-b:a", str(AUDIO_BITRATE)]
    args += ["-c:v", encoder.name, "-b:v", str(bitrate), "-maxrate", str(int(bitrate * 1.5)),
             "-bufsize", str(bitrate * 2), *encoder.extra, "-pix_fmt", "yuv420p",
             "-movflags", "+faststart", str(partial)]
    try:
        done = subprocess.run(args, capture_output=True, timeout=3600, **_popen_kwargs())
    except (OSError, subprocess.TimeoutExpired) as exc:
        partial.unlink(missing_ok=True)
        raise AdError(f"Реклама не наложена: {exc}") from exc
    if done.returncode != 0 or not partial.exists():
        partial.unlink(missing_ok=True)
        tail = done.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["ошибка ffmpeg"]
        raise AdError(f"Реклама не наложена: {tail[0]}")
    partial.replace(out)
    return out


def _is_done(meta_path: Path, out: Path, source: Path, req: ClipRequest, aspect: str,
             settings: AdSettings) -> bool:
    if not out.exists() or not meta_path.exists():
        return False
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (meta.get("source") == str(source) and meta.get("aspect") == aspect
            and float(meta.get("start", -1)) == float(req.start) and float(meta.get("end", -1)) == float(req.end)
            and meta.get("ads") == settings.to_dict())


def render_clips_with_ads(
    source: Path,
    requests: Sequence[ClipRequest],
    out_dir: Path,
    *,
    aspect: str,
    mode: str = "blur",
    subtitles: Optional[SubtitleStyle],
    settings: AdSettings,
    ffmpeg: str,
    ffprobe: str,
    encoder: Encoder,
    cancel=None,
    on_progress: Optional[Callable[[float, str], None]] = None,
    extra_finish: Optional[Callable[[Path], Path]] = None,
) -> list[Path]:
    """Ролики с рекламой: сначала готовые клипы без субтитров, затем реклама и субтитры по каждому.

    Возвращает пути по порядку запроса. extra_finish — необязательный шаг после всего (например,
    слои из шаблона «Реклама»). Метаданные каждого ролика пишутся рядом, как у обычных роликов.
    """
    settings.validate()
    out_dir.mkdir(parents=True, exist_ok=True)
    base_dir = out_dir / "_base"
    bases = render_separate_clips(source, requests, base_dir, aspect=aspect, mode=mode, subtitles=None,
                                  on_progress=on_progress, cancel=cancel, resume=True)
    results: list[Path] = []
    total = len(requests)
    try:
        for index, (base, req) in enumerate(zip(bases, requests), start=1):
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            if on_progress is not None:
                on_progress((index - 1) / total, f"Реклама в ролике {index} из {total}")
            stem = clip_stem(index)
            out = out_dir / f"{stem}.mp4"
            if _is_done(out_dir / f"{stem}.json", out, source, req, aspect, settings):
                # Готовый ролик с теми же границами и настройками: пропускаем (продолжение после сбоя).
                results.append(out)
                continue
            finish_clip(base, out, words=req.words, clip_start=req.start, subtitles=subtitles,
                        settings=settings, ffmpeg=ffmpeg, ffprobe=ffprobe, encoder=encoder,
                        work=base_dir)
            if extra_finish is not None:
                out = extra_finish(out)
            meta_src = base_dir / f"{stem}.json"
            meta: dict[str, Any] = {}
            if meta_src.exists():
                meta = json.loads(meta_src.read_text(encoding="utf-8"))
            meta.update({"file": out.name, "ads": settings.to_dict(),
                         "subtitles": "on" if subtitles is not None and subtitles.enabled else "off",
                         "subtitle_file": None, "subtitle_backend": None})
            (out_dir / f"{stem}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2),
                                                  encoding="utf-8")
            results.append(out)
    finally:
        # Черновики остаются, если пакет прерван: при повторном запуске они пойдут в дело.
        if len(results) == total:
            shutil.rmtree(base_dir, ignore_errors=True)
    if on_progress is not None:
        on_progress(1.0, "Готово")
    return results
