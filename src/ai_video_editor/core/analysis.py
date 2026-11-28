"""Этап 2: распознавание речи и автоматический выбор фрагментов.

Используется движок ViralCut (пакет engine): faster-whisper для речи, поиск
моментов по тексту, громкости, паузам, смехам и сменам сцен.

Результаты одного файла (транскрипт и найденные моменты) хранятся в одном
файле transcript.json рядом с файлом кэша. Страница «AI Монтаж» читает оба списка
только оттуда, поэтому вкладки «Моменты» и «Транскрипция» всегда согласованы.
Повторный анализ с другими параметрами не распознаёт речь заново, а заменяет моменты.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

ProgressFn = Callable[[float, str], None]

CACHE_VERSION = 1
# В этом файле лежат и транскрипт, и моменты. Имя и версия сохранены, чтобы уже
# распознанные видео не переделывались заново.
ANALYSIS_FILE = "transcript.json"


class AnalysisCancelled(Exception):
    """Анализ остановлен пользователем."""


@dataclass(frozen=True)
class Span:
    start: float
    end: float


@dataclass(frozen=True)
class Candidate:
    """Найденный фрагмент. start/end — секунды в исходном файле."""

    start: float
    end: float
    score: float
    title: str
    hook: str
    text: str
    parts: tuple[Span, ...] = field(default_factory=tuple)

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass(frozen=True)
class AnalysisParams:
    count: int = 10
    min_dur: float = 15.0
    max_dur: float = 60.0
    target_dur: float = 32.0
    language: Optional[str] = None  # None = авто

    def validate(self) -> None:
        if self.count < 1:
            raise ValueError("Количество клипов должно быть не меньше 1")
        if not 5 <= self.min_dur <= self.max_dur:
            raise ValueError("Некорректный диапазон длительности клипа")
        if not self.min_dur <= self.target_dur <= self.max_dur:
            raise ValueError("Целевая длительность должна быть внутри диапазона")


def _cache_key(media: Path, audio_track: Optional[int]) -> str:
    st = os.stat(media)
    raw = f"{media.resolve()}|{st.st_size}|{st.st_mtime_ns}|{audio_track}|{CACHE_VERSION}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def analysis_workdir(media: Path, cache_root: Path, audio_track: Optional[int] = None) -> Path:
    """Папка результатов одного файла (транскрипт, моменты, ручные правки слов)."""
    return cache_root / _cache_key(media, audio_track)


def transcript_file(media: Path, cache_root: Path, audio_track: Optional[int] = None) -> Path:
    """Файл с результатами анализа (тот же ключ, что у analyze_media)."""
    return analysis_workdir(media, cache_root, audio_track) / ANALYSIS_FILE


def load_transcript(media: Path, cache_root: Path, audio_track: Optional[int] = None) -> Optional[dict]:
    """Сохранённые результаты: language, segments, candidates. None, если анализа ещё не было."""
    path = transcript_file(media, cache_root, audio_track)
    return _load_transcript(path) if path.is_file() else None


def load_analysis(media: Path, cache_root: Path, audio_track: Optional[int] = None) -> Optional[dict]:
    """Единый источник для страницы: транскрипт и моменты из одного файла.

    None — транскрипта ещё нет. analyzed=False — речь распознана раньше, но моментов
    для этого файла не сохранено (старый кэш): нужен повторный запуск анализа,
    распознавание при этом не повторяется.
    """
    data = load_transcript(media, cache_root, audio_track)
    if data is None:
        return None
    raw = data.get("candidates")
    analyzed = isinstance(raw, list)
    return {
        "language": data.get("language", ""),
        "segments": list(data.get("segments", [])),
        "candidates": [_candidate_from_dict(item) for item in raw] if analyzed else [],
        "analyzed": analyzed,
    }


def _candidate_to_dict(cand: Candidate) -> dict:
    return {
        "start": cand.start, "end": cand.end, "score": cand.score, "title": cand.title,
        "hook": cand.hook, "text": cand.text,
        "parts": [{"start": p.start, "end": p.end} for p in cand.parts],
    }


def _candidate_from_dict(item: dict) -> Candidate:
    return Candidate(
        start=float(item["start"]),
        end=float(item["end"]),
        score=float(item.get("score", 0.0)),
        title=str(item.get("title", "")) or "Без названия",
        hook=str(item.get("hook", "")),
        text=str(item.get("text", "")),
        parts=tuple(Span(float(p["start"]), float(p["end"])) for p in item.get("parts", [])),
    )


def _load_transcript(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if data.get("version") == CACHE_VERSION else None


def _save_transcript(path: Path, transcript: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": CACHE_VERSION, **transcript}, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _check_cancel(cancel: Optional[threading.Event]) -> None:
    if cancel is not None and cancel.is_set():
        raise AnalysisCancelled()


def analyze_media(
    media: Path,
    cache_dir: Path,
    params: AnalysisParams,
    *,
    audio_track: Optional[int] = None,
    on_progress: Optional[ProgressFn] = None,
    cancel: Optional[threading.Event] = None,
) -> tuple[list[Candidate], str]:
    """Возвращает (кандидаты по убыванию оценки, язык речи).

    Бросает AnalysisCancelled при отмене. Ошибки движка пробрасываются как есть,
    их текст уже понятен пользователю.
    """
    params.validate()
    # Импорт здесь: движок тянет тяжёлые зависимости, а модуль должен грузиться всегда.
    from ai_video_editor.engine import analyze as engine_analyze
    from ai_video_editor.engine import transcribe as engine_transcribe

    # Своя папка на каждый файл: движок пишет промежуточное аудио с фиксированным именем,
    # и общая папка позволила бы одному файлу подменить данные другого.
    key = _cache_key(media, audio_track)
    workdir = cache_dir / key
    workdir.mkdir(parents=True, exist_ok=True)
    transcript_path = workdir / ANALYSIS_FILE

    def report(fraction: float, text: str) -> None:
        if on_progress is not None:
            on_progress(max(0.0, min(1.0, fraction)), text)

    _check_cancel(cancel)
    transcript = _load_transcript(transcript_path)
    if transcript is None or (params.language and transcript.get("language") != params.language):
        report(0.0, "Распознавание речи…")

        def asr_progress(fraction: float, text: str) -> None:
            _check_cancel(cancel)
            report(fraction * 0.8, text)

        result = engine_transcribe.transcribe(
            media,
            workdir,
            language=params.language,
            on_progress=asr_progress,
            audio_track=audio_track,
        )
        transcript = {"language": result.get("language", "ru"), "segments": result.get("segments", [])}
        _save_transcript(transcript_path, transcript)
    else:
        report(0.8, "Транскрипт из кэша")

    _check_cancel(cancel)
    report(0.82, "Поиск интересных моментов…")

    info_duration = _duration_of(media)
    raw = engine_analyze.find_segments(
        transcript["segments"],
        media,
        info_duration,
        count=params.count,
        min_dur=params.min_dur,
        max_dur=params.max_dur,
        target_dur=params.target_dur,
        audio_track=audio_track,
    )
    _check_cancel(cancel)
    report(1.0, "Готово")

    candidates = [_to_candidate(item) for item in raw]
    candidates.sort(key=lambda c: c.score, reverse=True)
    # Моменты сохраняем рядом с транскриптом: при следующем открытии они выводятся
    # из того же файла, а новый анализ полностью заменяет прежний список.
    _save_transcript(transcript_path, {
        "language": transcript.get("language", ""),
        "segments": transcript.get("segments", []),
        "candidates": [_candidate_to_dict(c) for c in candidates],
    })
    return candidates, transcript.get("language", "")


def _duration_of(media: Path) -> float:
    from ai_video_editor.engine import utils as engine_utils

    return float(engine_utils.media_duration(media))


def _to_candidate(item: dict) -> Candidate:
    parts = tuple(
        Span(float(p["start"]), float(p["end"])) for p in item.get("parts", []) if "start" in p and "end" in p
    )
    return Candidate(
        start=float(item["start"]),
        end=float(item["end"]),
        score=float(item.get("score", 0.0)),
        title=str(item.get("title", "")).strip() or "Без названия",
        hook=str(item.get("hook", "")).strip(),
        text=str(item.get("text", "")).strip(),
        parts=parts,
    )
