"""AI Split Screen: два независимых источника превращаются в вертикальные ролики.

Основной источник (интервью, стрим, разговор) задаёт содержание: его фрагменты берутся из обычного
AI-анализа (core.analysis.analyze_media). Дополнительный источник (игра, паркур) анализируется
отдельно: для каждой секунды считается визуальная активность, и по ней подбираются окна.
Таймкоды двух источников никак не связаны, кроме длительности: длина ролика задаётся основным фрагментом.

Чистая логика (подбор окон и пар) не требует ffmpeg; профиль активности и сборка — требуют.
"""
from __future__ import annotations

import math
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Sequence

import numpy as np

from ai_video_editor.core.analysis import Candidate
from ai_video_editor.core.export import ExportSettings
from ai_video_editor.core.process import _popen_kwargs

LAYOUT = "top_bottom"
RATIO_CHOICES = {"50/50": 0.5, "45/55": 0.45, "40/60": 0.40}  # доля верхнего (основного) видео
MIN_WINDOW_SECONDS = 3  # короче не имеет смысла для нижнего ряда
STATIC_LEVEL = 1.0  # средняя разница яркости (0–255) между кадрами, ниже — «статичная» секунда
PROFILE_FPS = 4.0
PROFILE_SIZE = (64, 36)


class AiSplitError(ValueError):
    pass


@dataclass(frozen=True)
class Window:
    start: float
    end: float
    score: float

    @property
    def length(self) -> float:
        return self.end - self.start


@dataclass(frozen=True)
class Pair:
    main: Candidate  # фрагмент основного источника (задаёт длительность и текст)
    secondary: Window  # окно дополнительного источника
    loop: bool  # окно короче основного фрагмента и будет повторяться
    reused: bool  # окно уже использовалось в другом ролике (если других не осталось)

    @property
    def duration(self) -> float:
        return self.main.duration


# --- Профиль визуальной активности дополнительного источника

def motion_profile(media: Path, ffmpeg: str, duration: float, *, cancel: threading.Event | None = None) -> np.ndarray:
    """Средняя разница соседних кадров по секундам (0–255). Кадры маленькие и серые: это активность, не картинка.

    Возвращает массив длиной ceil(duration). Поток читается кусками, вся запись в память не грузится.
    """
    width, height = PROFILE_SIZE
    frame_bytes = width * height
    seconds = max(1, math.ceil(duration))
    sums = np.zeros(seconds, dtype=np.float64)
    counts = np.zeros(seconds, dtype=np.float64)
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-v", "error", "-i", str(media), "-an",
           "-vf", f"fps={PROFILE_FPS},scale={width}:{height},format=gray",
           "-f", "rawvideo", "-pix_fmt", "gray", "-"]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **_popen_kwargs())
    prev = None
    index = 0  # номер кадра в потоке
    chunk_frames = 256
    try:
        while True:
            if cancel is not None and cancel.is_set():
                raise AiSplitError("Анализ отменён")
            raw = proc.stdout.read(frame_bytes * chunk_frames)
            if not raw:
                break
            n = len(raw) // frame_bytes
            frames = np.frombuffer(raw[:n * frame_bytes], dtype=np.uint8).reshape(n, height, width)
            if prev is not None:
                block = np.concatenate([prev[None], frames], axis=0)
            else:
                block = frames
            if block.shape[0] > 1:
                diffs = np.abs(np.diff(block.astype(np.int16), axis=0)).mean(axis=(1, 2))
                # diffs[k] относится к кадру index + k (переход от предыдущего кадра к нему)
                first_index = index if prev is not None else index + 1
                times = np.arange(first_index, first_index + len(diffs)) / PROFILE_FPS
                bins = np.minimum(times.astype(int), seconds - 1)
                np.add.at(sums, bins, diffs)
                np.add.at(counts, bins, 1.0)
            prev = frames[-1]
            index += n
    finally:
        proc.stdout.close()
        proc.wait()
    activity = np.divide(sums, counts, out=np.zeros_like(sums), where=counts > 0)
    return activity


# --- Окна и пары

def _window_score(profile: np.ndarray, start: int, length: int) -> float:
    part = profile[start:start + length]
    if part.size == 0:
        return 0.0
    static_share = float(np.mean(part < STATIC_LEVEL))
    # Длинные статичные участки снижают оценку: нижний ряд должен всё время что-то показывать.
    return float(part.mean()) * (1.0 - 0.7 * static_share)


def best_windows(profile: np.ndarray, length: int, *, duration: float,
                 taken: Iterable[tuple[float, float]] = (), limit: int = 5) -> list[Window]:
    """Лучшие окна заданной длины, не пересекающиеся с занятыми. Возвращает по убыванию оценки."""
    length = int(round(length))
    if length < MIN_WINDOW_SECONDS or length > duration:
        return []
    taken = list(taken)
    scored = []
    for start in range(0, int(duration - length) + 1):
        end = start + length
        if any(not (end <= a or start >= b) for a, b in taken):
            continue
        scored.append(Window(float(start), float(end), _window_score(profile, start, length)))
    scored.sort(key=lambda w: (-w.score, w.start))
    chosen: list[Window] = []
    for window in scored:  # не берём соседние окна подряд: они почти одинаковые
        if all(window.end <= w.start or window.start >= w.end for w in chosen):
            chosen.append(window)
        if len(chosen) >= limit:
            break
    return chosen


def plan_pairs(candidates: Sequence[Candidate], profile: np.ndarray, *, secondary_duration: float,
               count: int, same_file: bool = False, main_range: tuple[float, float] | None = None) -> list[Pair]:
    """Пары «основной фрагмент + окно дополнительного» для каждого ролика.

    Окна подбираются по порядку оценки основных фрагментов и не пересекаются между собой.
    Если окна нужной длины нет, берётся лучшее окно максимальной длины и повторяется (loop).
    same_file=True — оба источника один файл: окно не должно пересекаться с основным фрагментом.
    """
    if count < 1:
        raise AiSplitError("Количество роликов должно быть не меньше 1")
    if secondary_duration < MIN_WINDOW_SECONDS:
        raise AiSplitError("Дополнительное видео слишком короткое")
    ordered = sorted(candidates, key=lambda c: -c.score)[:count]
    pairs: list[Pair] = []
    taken: list[tuple[float, float]] = []
    if same_file and main_range is not None:
        taken.append(main_range)
    for candidate in ordered:
        length = candidate.duration
        loop = length > secondary_duration + 1e-6
        want = min(length, secondary_duration)
        found = best_windows(profile, want, duration=secondary_duration, taken=taken, limit=1)
        reused = False
        if not found:
            found = best_windows(profile, want, duration=secondary_duration, taken=[], limit=1)
            reused = True
        if not found:
            # Короче минимума: берём всё дополнительное видео целиком
            found = [Window(0.0, float(secondary_duration), 0.0)]
        window = found[0]
        taken.append((window.start, window.end))
        pairs.append(Pair(main=candidate, secondary=window, loop=loop, reused=reused))
    return pairs


def ratio_for(choice: str) -> float:
    if choice in RATIO_CHOICES:
        return RATIO_CHOICES[choice]
    raise AiSplitError(f"Неизвестное соотношение: {choice}")


def settings_for_vertical(short_side: int = 1080, fps: int = 30, codec: str = "h264") -> ExportSettings:
    return ExportSettings(aspect="9:16", short_side=short_side, fps=fps, codec=codec)


def compose_pair_inputs(pair: Pair, main_path: Path, secondary_path: Path, *, main_has_audio: bool,
                        secondary_has_audio: bool, main_volume: float = 1.0):
    """Источники для split_screen: основной сверху со звуком, дополнительный снизу без звука по умолчанию."""
    from ai_video_editor.core.split_screen import SplitSource

    top = SplitSource(path=str(main_path), start=pair.main.start, end=pair.main.end,
                      has_audio=main_has_audio, focus="center", volume=main_volume)
    bottom = SplitSource(path=str(secondary_path), start=pair.secondary.start, end=pair.secondary.end,
                         has_audio=secondary_has_audio, focus="center", muted=True)
    return [top, bottom]


def render_pair(pair: Pair, main_path: Path, secondary_path: Path, out: Path, *, ratio: float,
                settings: ExportSettings, encoder, ffmpeg: str, main_has_audio: bool,
                secondary_has_audio: bool, subtitles=None, words: Sequence[dict] = (),
                ad_template=None, ffprobe: str = "ffprobe", text_dir: Path | None = None,
                on_progress: Callable[[float], None] | None = None,
                cancel: threading.Event | None = None) -> Path:
    """Собирает один ролик: композиция → субтитры по основному видео → рекламный шаблон поверх.

    Субтитры строятся по словам основного фрагмента; время слов сдвигается на начало фрагмента,
    поэтому они совпадают с верхним видео в композиции.
    """
    from ai_video_editor.core.split_screen import render_split

    out = Path(out)
    work = out.with_name(f"{out.stem}.work")
    work.mkdir(parents=True, exist_ok=True)
    try:
        composed = work / "composed.mp4"
        sources = compose_pair_inputs(pair, main_path, secondary_path, main_has_audio=main_has_audio,
                                      secondary_has_audio=secondary_has_audio)
        render_split(sources, LAYOUT, settings, encoder, composed, ffmpeg,
                     audio_index=0, on_progress=lambda f, _t="": on_progress(0.5 * f) if on_progress else None,
                     cancel=cancel, ratio=ratio, duration_mode="custom", custom_duration=pair.duration)
        current = composed
        if subtitles is not None and words:
            from ai_video_editor.core.clips import _engine_render
            from ai_video_editor.core.subtitles import build_clip_ass

            ass_text = build_clip_ass(list(words), pair.main.start, pair.main.end, subtitles)
            ass_path = work / "subs.ass"
            ass_path.write_text(ass_text or "", encoding="utf-8")
            subbed = work / "subbed.mp4"
            _engine_render(composed, 0.0, pair.duration, subbed, ass_path=ass_path, aspect="9:16",
                           mode="center", on_progress=lambda f: on_progress(0.5 + 0.3 * f) if on_progress else None,
                           cancel=cancel)
            current = subbed
        if ad_template is not None and not ad_template.is_empty:
            from ai_video_editor.core.overlay import apply_to_file

            apply_to_file(current, ad_template, out, ffmpeg, encoder, ffprobe, text_dir or work)
        else:
            current.replace(out)
        if on_progress is not None:
            on_progress(1.0)
        return out
    finally:
        for leftover in work.glob("*"):
            leftover.unlink(missing_ok=True)
        try:
            work.rmdir()
        except OSError:
            pass


def describe_pair(pair: Pair) -> str:
    """Короткая строка для списка вариантов в интерфейсе (по-русски)."""
    loop = ", повтор" if pair.loop else ""
    reuse = ", окно повторено" if pair.reused else ""
    return (f"{pair.main.title or 'Фрагмент'}: {pair.duration:.0f} с, "
            f"дополнительное {pair.secondary.start:.0f}–{pair.secondary.end:.0f} с{loop}{reuse}")


def replace_pair(pairs: Sequence[Pair], index: int, candidates: Sequence[Candidate], profile: np.ndarray, *,
                 secondary_duration: float, same_file: bool = False,
                 main_range: tuple[float, float] | None = None) -> list[Pair]:
    """Заменяет вариант index следующим неиспользованным основным фрагментом с новым окном.

    Остальные варианты не трогаются. Если свободных фрагментов нет, бросает AiSplitError.
    """
    if not 0 <= index < len(pairs):
        raise AiSplitError("Нет такого варианта")
    # Все текущие фрагменты заняты, в том числе заменяемый: замена должна дать другой фрагмент.
    used = {(round(p.main.start, 2), round(p.main.end, 2)) for p in pairs}
    free = [c for c in sorted(candidates, key=lambda c: -c.score)
            if (round(c.start, 2), round(c.end, 2)) not in used]
    if not free:
        raise AiSplitError("Других подходящих фрагментов не осталось")
    candidate = free[0]
    taken = [(p.secondary.start, p.secondary.end) for i, p in enumerate(pairs) if i != index]
    if same_file and main_range is not None:
        taken.append(main_range)
    want = min(candidate.duration, secondary_duration)
    found = best_windows(profile, want, duration=secondary_duration, taken=taken, limit=1)
    reused = not found
    if not found:
        found = best_windows(profile, want, duration=secondary_duration, taken=[], limit=1)
    if not found:
        found = [Window(0.0, float(secondary_duration), 0.0)]
    new = Pair(main=candidate, secondary=found[0], loop=candidate.duration > secondary_duration + 1e-6,
               reused=reused)
    result = list(pairs)
    result[index] = new
    return result


def words_in_range(segments: Iterable[dict], start: float, end: float) -> list[dict]:
    """Слова транскрипта внутри окна (секунды исходника). Для субтитров основного видео."""
    out: list[dict] = []
    for seg in segments:
        for word in seg.get("words") or []:
            try:
                w_start, w_end = float(word["start"]), float(word["end"])
            except (KeyError, TypeError, ValueError):
                continue
            if w_start >= start and w_end <= end + 0.05:
                out.append({"word": str(word.get("word", "")), "start": w_start, "end": w_end})
    out.sort(key=lambda w: w["start"])
    return out
