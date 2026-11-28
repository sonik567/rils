"""Отдельные видеофайлы из выбранных моментов.

Каждый момент рендерится в свой файл (clip_01.mp4, clip_02.mp4, …) с сохранением
исходных таймкодов в clip_01.json. Клипы не склеиваются в один ролик.

Рендер делает движок ViralCut (engine.render.render_clip), чтобы не держать второй
механизм кодирования. Отмена убивает текущий ffmpeg сразу; незавершённый файл
удаляется, уже готовые клипы остаются нетронутыми.
"""
from __future__ import annotations

import json
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Optional, Sequence

from ai_video_editor.core.process import Cancelled

ProgressFn = Callable[[float, str], None]

ASPECTS: tuple[str, ...] = ("9:16", "16:9", "1:1", "4:5")
# blur — весь исходный кадр с размытым фоном (ничего не теряется); crop — центральный кроп.
MODES: tuple[str, ...] = ("blur", "crop")
MIN_CLIP_SECONDS = 1.0


@dataclass(frozen=True)
class ClipRequest:
    start: float
    end: float
    title: str = ""
    score: float = 0.0
    text: str = ""


def clip_stem(index: int) -> str:
    return f"clip_{index:02d}"


def render_separate_clips(
    source: Path,
    requests: Sequence[ClipRequest],
    out_dir: Path,
    *,
    aspect: str = "9:16",
    mode: str = "blur",
    on_progress: Optional[ProgressFn] = None,
    cancel: Optional[threading.Event] = None,
) -> list[Path]:
    """Возвращает пути к созданным MP4 по порядку запроса."""
    if not requests:
        raise ValueError("Не выбран ни один момент")
    if aspect not in ASPECTS:
        raise ValueError(f"Неизвестный формат: {aspect}")
    if mode not in MODES:
        raise ValueError(f"Неизвестный режим кадрирования: {mode}")
    for req in requests:
        if req.end - req.start < MIN_CLIP_SECONDS:
            raise ValueError(f"Фрагмент короче {MIN_CLIP_SECONDS:.0f} с: {req.title or req.start}")

    # Импорт здесь: движку нужна настроенная среда (см. bootstrap).
    from ai_video_editor.engine import render as engine_render

    out_dir.mkdir(parents=True, exist_ok=True)
    total = len(requests)
    results: list[Path] = []

    for index, req in enumerate(requests, start=1):
        if cancel is not None and cancel.is_set():
            raise Cancelled()

        stem = clip_stem(index)
        out = out_dir / f"{stem}.mp4"
        partial = out_dir / f"{stem}.partial.mp4"

        def clip_progress(fraction: float, _index: int = index) -> None:
            if on_progress is not None:
                done = (_index - 1 + max(0.0, min(1.0, fraction))) / total
                on_progress(done, f"Ролик {_index} из {total}")

        try:
            engine_render.render_clip(
                source,
                req.start,
                req.end,
                partial,
                aspect=aspect,
                mode=mode,
                on_progress=clip_progress,
                crf=21,
                preset="veryfast",
                cancel=cancel,
            )
        except engine_render.RenderCancelled:
            partial.unlink(missing_ok=True)
            raise Cancelled() from None
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
        partial.replace(out)

        meta = {"index": index, "file": out.name, **asdict(req), "source": str(source), "aspect": aspect, "mode": mode}
        (out_dir / f"{stem}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        results.append(out)

    if on_progress is not None:
        on_progress(1.0, "Готово")
    return results
