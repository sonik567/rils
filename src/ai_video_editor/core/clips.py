"""Отдельные видеофайлы из выбранных моментов.

Каждый момент рендерится в свой файл (clip_01.mp4, clip_02.mp4, …) с сохранением
исходных таймкодов в clip_01.json. Клипы не склеиваются в один ролик.

Если субтитры включены, для каждого клипа строится свой ASS-файл из пословных
таймкодов этого же окна (core.subtitles) и встраивается в видео фильтром libass.
Рендер делает движок ViralCut (engine.render.render_clip), второго механизма нет.
Отмена убивает текущий ffmpeg; незавершённый файл удаляется, готовые клипы остаются.
"""
from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Sequence

from ai_video_editor.core.ffmpeg_select import SubtitlesUnavailable, require_ass
from ai_video_editor.core.process import Cancelled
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


def _subtitle_file(out_dir: Path, stem: str, req: ClipRequest,
                   subtitles: Optional[SubtitleStyle]) -> tuple[Optional[Path], str]:
    """Пишет .ass рядом с роликом. Возвращает (путь или None, статус для метаданных)."""
    if subtitles is None or not subtitles.enabled:
        return None, "off"
    ass_text = build_clip_ass(list(req.words), req.start, req.end, subtitles, hook="")
    if ass_text is None:
        return None, "no_speech"
    ass_path = out_dir / f"{stem}.ass"
    ass_path.write_text(ass_text, encoding="utf-8")
    return ass_path, "on"


def _render(source: Path, req: ClipRequest, out: Path, *, end: float, aspect: str, mode: str,
            ass_path: Optional[Path], on_progress, cancel) -> None:
    """Один рендер через движок. Отмена и ошибки превращаются в понятные исключения."""
    from ai_video_editor.engine import config as engine_config
    from ai_video_editor.engine import render as engine_render
    from ai_video_editor.engine.utils import MediaError

    if ass_path is not None:
        # Проверка до запуска ffmpeg: иначе каждый ролик падал бы с непонятным «No such filter».
        require_ass(engine_config.ffmpeg())
    try:
        engine_render.render_clip(
            source, req.start, end, out,
            ass_path=ass_path, aspect=aspect, mode=mode,
            on_progress=on_progress, crf=21, preset="veryfast", cancel=cancel,
        )
    except engine_render.RenderCancelled:
        raise Cancelled() from None
    except MediaError as exc:
        if ass_path is not None and "'ass'" in str(exc):
            raise SubtitlesUnavailable(
                "ffmpeg не смог наложить субтитры: фильтр «ass» недоступен в этой сборке."
            ) from exc
        raise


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
) -> list[Path]:
    """Возвращает пути к созданным MP4 по порядку запроса."""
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
        ass_path, sub_status = _subtitle_file(out_dir, stem, req, subtitles)

        def clip_progress(fraction: float, _index: int = index) -> None:
            if on_progress is not None:
                done = (_index - 1 + max(0.0, min(1.0, fraction))) / total
                on_progress(done, f"Ролик {_index} из {total}")

        try:
            _render(source, req, partial, end=req.end, aspect=aspect, mode=mode,
                    ass_path=ass_path, on_progress=clip_progress, cancel=cancel)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
        partial.replace(out)

        meta = {
            "index": index, "file": out.name, "start": req.start, "end": req.end,
            "title": req.title, "score": req.score, "text": req.text,
            "source": str(source), "aspect": aspect, "mode": mode,
            "subtitles": sub_status,
        }
        if ass_path is not None:
            meta["subtitle_file"] = ass_path.name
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
    """Короткий предпросмотр оформления: тот же рендер, что и для клипа, но первые секунды момента.

    Файл пишется рядом с out_path и не попадает в папку роликов: вызывающий код выбирает
    каталог предпросмотра.
    """
    _validate([req], aspect, mode, subtitles)
    end = min(req.end, req.start + max(MIN_CLIP_SECONDS, seconds))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    partial = out_path.with_name(out_path.stem + ".partial.mp4")
    ass_path = None
    if subtitles.enabled:
        ass_text = build_clip_ass(list(req.words), req.start, end, subtitles)
        if ass_text is not None:
            ass_path = out_path.with_suffix(".ass")
            ass_path.write_text(ass_text, encoding="utf-8")
    try:
        _render(source, req, partial, end=end, aspect=aspect, mode=mode, ass_path=ass_path,
                on_progress=(lambda f: on_progress(f, "Предпросмотр")) if on_progress else None,
                cancel=cancel)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    partial.replace(out_path)
    return out_path
