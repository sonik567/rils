"""Отдельные видеофайлы из выбранных моментов.

Каждый момент рендерится в свой файл (clip_01.mp4, clip_02.mp4, …) с сохранением
исходных таймкодов в clip_01.json. Клипы не склеиваются в один ролик.

Субтитры накладываются одним из двух способов, по возможностям ffmpeg на машине:
- ASS через фильтр libass (`ass`), если сборка его поддерживает;
- кадры Pillow + наложение ffmpeg (core.subtitle_overlay), если libass нет.
Оба способа используют одни и те же слова, тайминги и оформление, а предпросмотр
идёт тем же путём, что и ролик. Рендер видео делает движок ViralCut.
Отмена убивает текущий ffmpeg; незавершённый файл удаляется, готовые клипы остаются.
"""
from __future__ import annotations

import json
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence

from ai_video_editor.core.process import Cancelled, run_ffmpeg
from ai_video_editor.core.subtitles import SubtitleStyle, build_clip_ass

ProgressFn = Callable[[float, str], None]

ASPECTS: tuple[str, ...] = ("9:16", "16:9", "1:1", "4:5")
# blur — весь исходный кадр с размытым фоном (ничего не теряется); crop — центральный кроп.
MODES: tuple[str, ...] = ("blur", "crop")
MIN_CLIP_SECONDS = 1.0
PREVIEW_SECONDS = 6.0


@dataclass(frozen=True)
class ClipRequest:
    start: float
    end: float
    title: str = ""
    score: float = 0.0
    text: str = ""
    # Пословные тайминги окна (абсолютные секунды исходника). Не пишутся в JSON целиком.
    words: tuple[Dict[str, Any], ...] = field(default=(), compare=False)


def clip_stem(index: int) -> str:
    return f"clip_{index:02d}"


def _validate(requests: Sequence[ClipRequest], aspect: str, mode: str,
              subtitles: Optional[SubtitleStyle]) -> None:
    if not requests:
        raise ValueError("Не выбран ни один момент")
    if aspect not in ASPECTS:
        raise ValueError(f"Неизвестный формат: {aspect}")
    if mode not in MODES:
        raise ValueError(f"Неизвестный режим кадрирования: {mode}")
    for req in requests:
        if req.end - req.start < MIN_CLIP_SECONDS:
            raise ValueError(f"Фрагмент короче {MIN_CLIP_SECONDS:.0f} с: {req.title or req.start}")
    if subtitles is not None:
        subtitles.validate()


def subtitle_plan(req: ClipRequest, end: float, subtitles: Optional[SubtitleStyle]) -> str:
    """Как накладывать субтитры: off | no_speech | ass | overlay."""
    from ai_video_editor.core.ffmpeg_select import supports_ass
    from ai_video_editor.engine import config as engine_config

    if subtitles is None or not subtitles.enabled:
        return "off"
    if build_clip_ass(list(req.words), req.start, end, subtitles) is None:
        return "no_speech"
    return "ass" if supports_ass(engine_config.ffmpeg()) else "overlay"


def _engine_render(source: Path, start: float, end: float, out: Path, *, ass_path: Optional[Path],
                   aspect: str, mode: str, on_progress, cancel) -> None:
    from ai_video_editor.engine import render as engine_render
    from ai_video_editor.engine.utils import MediaError

    try:
        engine_render.render_clip(
            source, start, end, out,
            ass_path=ass_path, aspect=aspect, mode=mode,
            on_progress=on_progress, crf=21, preset="veryfast", cancel=cancel,
        )
    except engine_render.RenderCancelled:
        raise Cancelled() from None
    except MediaError as exc:
        if ass_path is not None and "'ass'" in str(exc):
            # Сборка без libass выбирается заранее (subtitle_plan); сюда попадаем, только если
            # ffmpeg «соврал» в проверке. Тогда остаётся путь через кадры Pillow.
            raise RuntimeError("фильтр ass недоступен в этой сборке ffmpeg") from exc
        raise


def _render_clip_file(source: Path, req: ClipRequest, out: Path, *, end: float, aspect: str,
                      mode: str, plan: str, subtitles: Optional[SubtitleStyle], stem: str,
                      out_dir: Path, on_progress, cancel) -> None:
    """Рендер одного ролика по выбранному способу. Пишет в out (это уже временный .partial)."""
    from ai_video_editor.core import subtitle_overlay
    from ai_video_editor.core.media import probe
    from ai_video_editor.engine import config as engine_config

    def progress(fraction: float) -> None:
        if on_progress is not None:
            on_progress(fraction, "")

    clip_len = end - req.start
    if plan == "ass":
        ass_text = build_clip_ass(list(req.words), req.start, end, subtitles)
        ass_path = out_dir / f"{stem}.ass"
        ass_path.write_text(ass_text or "", encoding="utf-8")
        _engine_render(source, req.start, end, out, ass_path=ass_path, aspect=aspect, mode=mode,
                       on_progress=lambda f: progress(f), cancel=cancel)
        return

    if plan == "overlay":
        with tempfile.TemporaryDirectory(prefix=f".{stem}-overlay-", dir=out.parent) as work_name:
            work = Path(work_name)
            base = work / "base.mp4"
            _engine_render(source, req.start, end, base, ass_path=None, aspect=aspect, mode=mode,
                           on_progress=lambda f: progress(0.7 * f), cancel=cancel)
            frames = work / "frames"
            states = subtitle_overlay.build_states(list(req.words), req.start, end, subtitles, frames)
            listing = subtitle_overlay.write_concat_list(states, frames, clip_len)
            info = probe(source, engine_config.ffprobe() or "ffprobe")
            args = subtitle_overlay.overlay_args(base, listing, out, has_audio=bool(info.has_audio))
            run_ffmpeg(engine_config.ffmpeg(), args, duration=clip_len,
                       on_progress=lambda f: progress(0.7 + 0.3 * f), cancel=cancel)
        return

    _engine_render(source, req.start, end, out, ass_path=None, aspect=aspect, mode=mode,
                   on_progress=lambda f: progress(f), cancel=cancel)


def _is_finished(out_dir: Path, index: int, source: Path, req: ClipRequest, aspect: str, mode: str) -> bool:
    stem = clip_stem(index)
    out = out_dir / f"{stem}.mp4"
    meta_path = out_dir / f"{stem}.json"
    if not out.exists() or out.stat().st_size == 0 or not meta_path.exists():
        return False
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (
        meta.get("source") == str(source)
        and abs(float(meta.get("start", -1)) - req.start) < 1e-6
        and abs(float(meta.get("end", -1)) - req.end) < 1e-6
        and meta.get("aspect") == aspect
        and meta.get("mode") == mode
    )


def render_separate_clips(
    source: Path,
    requests: Sequence[ClipRequest],
    out_dir: Path,
    *,
    aspect: str = "9:16",
    mode: str = "blur",
    subtitles: Optional[SubtitleStyle] = None,
    on_progress: Optional[ProgressFn] = None,
    cancel: Optional[threading.Event] = None,
    resume: bool = False,
    finish: Optional[Callable[[Path], Path]] = None,
) -> list[Path]:
    """Возвращает пути к созданным MP4 по порядку запроса.

    finish — шаг после рендера готового клипа (например, наложение рекламных слоёв).
    Получает временный файл и возвращает файл для переименования в итоговый.

    resume=True пропускает ролики, которые уже готовы и совпадают по источнику, границам
    и формату (по clip_NN.json). Так пакет можно продолжить после сбоя или отмены без пересоздания.
    """
    _validate(requests, aspect, mode, subtitles)
    out_dir.mkdir(parents=True, exist_ok=True)
    total = len(requests)
    results: list[Path] = []

    for index, req in enumerate(requests, start=1):
        if cancel is not None and cancel.is_set():
            raise Cancelled()

        stem = clip_stem(index)
        out = out_dir / f"{stem}.mp4"
        partial = out_dir / f"{stem}.partial.mp4"
        plan = subtitle_plan(req, req.end, subtitles)

        if resume and _is_finished(out_dir, index, source, req, aspect, mode):
            results.append(out)
            if on_progress is not None:
                on_progress(index / total, f"Ролик {index} из {total}: уже готов")
            continue

        def clip_progress(fraction: float, _text: str = "", _index: int = index) -> None:
            if on_progress is not None:
                done = (_index - 1 + max(0.0, min(1.0, fraction))) / total
                on_progress(done, f"Ролик {_index} из {total}")

        try:
            _render_clip_file(source, req, partial, end=req.end, aspect=aspect, mode=mode, plan=plan,
                              subtitles=subtitles, stem=stem, out_dir=out_dir,
                              on_progress=clip_progress, cancel=cancel)
            ready = finish(partial) if finish is not None else partial
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
        ready.replace(out)

        meta = {
            "index": index, "file": out.name, "start": req.start, "end": req.end,
            "title": req.title, "score": req.score, "text": req.text,
            "source": str(source), "aspect": aspect, "mode": mode,
            "subtitles": "on" if plan in ("ass", "overlay") else plan,
            "subtitle_backend": plan if plan in ("ass", "overlay") else None,
        }
        if plan == "ass":
            meta["subtitle_file"] = f"{stem}.ass"
        (out_dir / f"{stem}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        results.append(out)

    if on_progress is not None:
        on_progress(1.0, "Готово")
    return results


def render_subtitle_preview(
    source: Path,
    req: ClipRequest,
    out_path: Path,
    *,
    aspect: str = "9:16",
    mode: str = "blur",
    subtitles: SubtitleStyle,
    seconds: float = PREVIEW_SECONDS,
    on_progress: Optional[ProgressFn] = None,
    cancel: Optional[threading.Event] = None,
) -> Path:
    """Короткий предпросмотр оформления тем же путём, что и ролик: первые секунды момента."""
    _validate([req], aspect, mode, subtitles)
    end = min(req.end, req.start + max(MIN_CLIP_SECONDS, seconds))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    partial = out_path.with_name(out_path.stem + ".partial.mp4")
    plan = subtitle_plan(req, end, subtitles)
    try:
        _render_clip_file(source, req, partial, end=end, aspect=aspect, mode=mode, plan=plan,
                          subtitles=subtitles, stem=out_path.stem, out_dir=out_path.parent,
                          on_progress=(lambda f, _t: on_progress(f, "Предпросмотр")) if on_progress else None,
                          cancel=cancel)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    partial.replace(out_path)
    return out_path


def render_subtitled(
    source: Path,
    duration: float,
    words: Sequence[dict],
    out: Path,
    *,
    aspect: str,
    subtitles: SubtitleStyle,
    on_progress: Optional[ProgressFn] = None,
    cancel: Optional[threading.Event] = None,
    finish: Optional[Callable[[Path], Path]] = None,
) -> Path:
    """Вшивает субтитры в готовый файл. words — слова на шкале этого файла (секунды от нуля).

    Тот же путь, что у роликов: ASS, если сборка ffmpeg его поддерживает, иначе наложение Pillow.
    """
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    _validate([ClipRequest(0.0, duration)], aspect, "blur", subtitles)
    req = ClipRequest(0.0, duration, words=tuple(words))
    plan = subtitle_plan(req, duration, subtitles)
    partial = out.with_name(f"{out.stem}.partial{out.suffix}")
    try:
        _render_clip_file(source, req, partial, end=duration, aspect=aspect, mode="blur", plan=plan,
                          subtitles=subtitles, stem=out.stem, out_dir=out.parent,
                          on_progress=on_progress, cancel=cancel)
        ready = finish(partial) if finish is not None else partial
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    ready.replace(out)
    return out
