"""Живой нарезчик моментов: смотрит эфир кусками и сразу выделяет лучшие фрагменты с субтитрами.

Как работает:
- LiveRecorder держит кольцевой буфер последних секунд эфира. Сам эфир не сохраняется.
- Каждые chunk_seconds секунд эфира (с перекрытием overlap_seconds) берётся кусок из буфера.
- Кусок анализируется тем же анализом, что и обычные видео (речь, оценка фрагментов).
- Лучшие фрагменты куска (не чаще per_chunk и не ниже min_score) вырезаются и получают субтитры
  из транскрипта куска. Готовые ролики уходят в on_clip.
- Временный кусок удаляется после обработки. При остановке удаляется и буфер.

Ограничения: анализ должен успевать за эфиром (иначе отставание растёт, а старые куски
могут выйти из буфера: такой кусок пропускается с сообщением). Совпадение моментов
с началом эфира идёт по абсолютному времени буфера.
"""
from __future__ import annotations

import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from ai_video_editor.core.ai_split import words_in_range
from ai_video_editor.core.analysis import AnalysisParams, Candidate, analyze_media, load_transcript
from ai_video_editor.core.ad_insert import AdSettings, render_clips_with_ads
from ai_video_editor.core.clips import ClipRequest, render_separate_clips
from ai_video_editor.core.encoders import Encoder
from ai_video_editor.core.export import ExportSettings
from ai_video_editor.core.live import LiveError, LiveRecorder
from ai_video_editor.core.subtitles import SubtitleStyle

# Поправка на перекрытие и запас: кусок (с перекрытием) должен целиком лежать в буфере.
BUFFER_MARGIN_SECONDS = 30.0


@dataclass(frozen=True)
class CutterConfig:
    chunk_seconds: float = 60.0  # длина куска для анализа
    overlap_seconds: float = 10.0  # перекрытие соседних кусков, чтобы момент на стыке не потерялся
    per_chunk: int = 1  # сколько лучших моментов брать из куска
    min_score: float = 0.0  # ниже этой оценки моменты не берутся
    target_seconds: float = 30.0  # целевая длительность ролика
    subtitles: bool = True

    def validate(self) -> None:
        if self.chunk_seconds < 20:
            raise LiveError("Кусок для анализа должен быть не короче 20 секунд")
        if not 0 <= self.overlap_seconds < self.chunk_seconds:
            raise LiveError("Перекрытие должно быть меньше длины куска")
        if self.per_chunk < 1:
            raise LiveError("Из куска нужно брать хотя бы один момент")
        if not 10 <= self.target_seconds <= 60:
            raise LiveError("Целевая длительность ролика — от 10 до 60 секунд")


AnalyzeFn = Callable[[Path, Path, threading.Event], tuple[list[Candidate], str]]


def default_analyze(config: CutterConfig) -> AnalyzeFn:
    """Анализ куска: тот же analyze_media, что и для обычных видео."""
    params = AnalysisParams(
        count=config.per_chunk,
        min_dur=max(5.0, round(config.target_seconds * 0.6, 1)),
        max_dur=min(60.0, round(config.target_seconds * 1.5, 1)),
        target_dur=config.target_seconds,
    )

    def run(chunk: Path, cache_root: Path, cancel: threading.Event):
        return analyze_media(chunk, cache_root, params, cancel=cancel)

    return run


class LiveMomentCutter:
    def __init__(
        self,
        recorder: LiveRecorder,
        clips_dir: Path,
        cache_root: Path,
        ffmpeg: str,
        encoder: Encoder,
        settings: ExportSettings,
        config: CutterConfig,
        subtitle_style: Optional[SubtitleStyle],
        on_clip: Callable[[Path], None],
        on_message: Callable[[str], None] | None = None,
        analyze: AnalyzeFn | None = None,
        poll_seconds: float = 1.0,
        ad: AdSettings | None = None,
        ffprobe: str = "ffprobe",
    ) -> None:
        config.validate()
        needed = config.chunk_seconds + config.overlap_seconds + BUFFER_MARGIN_SECONDS
        if recorder.buffer_seconds < needed:
            raise LiveError(f"Буфер {recorder.buffer_seconds} с мал для куска {config.chunk_seconds:.0f} с "
                            f"(нужно не меньше {needed:.0f} с)")
        self.recorder = recorder
        self.clips_dir = Path(clips_dir)
        self.cache_root = Path(cache_root)
        self.ffmpeg = ffmpeg
        self.encoder = encoder
        self.settings = settings
        self.config = config
        self.subtitle_style = subtitle_style if config.subtitles else None
        self.on_clip = on_clip
        self.on_message = on_message or (lambda _text: None)
        self.analyze = analyze or default_analyze(config)
        self.poll_seconds = poll_seconds
        self.ad = ad if ad is not None and ad.enabled else None
        self.ffprobe = ffprobe
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._cut_ranges: list[tuple[float, float]] = []
        self.clips_made = 0
        self.chunks_done = 0

    # Управление ------------------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            raise LiveError("Нарезка уже запущена")
        self.clips_dir.mkdir(parents=True, exist_ok=True)
        self._thread = threading.Thread(target=self._loop, name="live-cutter", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 120.0) -> None:
        """Останавливает запись и анализ, затем удаляет буфер эфира и временные куски.
        Готовые ролики остаются в clips_dir."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
        self.recorder.stop(timeout=10)
        shutil.rmtree(self.recorder.workdir, ignore_errors=True)
        self._thread = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # Цикл ------------------------------------------------------------------

    def _loop(self) -> None:
        cfg = self.config
        work = self.recorder.workdir / "chunks"
        work.mkdir(parents=True, exist_ok=True)
        next_end = cfg.chunk_seconds
        try:
            self.recorder.start()
            self.on_message("Эфир пишется в буфер, ждём первый кусок")
            while not self._stop.is_set():
                if self.recorder.available_end() < next_end:
                    time.sleep(self.poll_seconds)
                    continue
                chunk_start = max(0.0, next_end - cfg.chunk_seconds - cfg.overlap_seconds)
                self._process(chunk_start, next_end, work)
                self.chunks_done += 1
                next_end += cfg.chunk_seconds - cfg.overlap_seconds
        except LiveError as exc:
            self.on_message(f"Нарезка остановлена: {exc}")
        except Exception as exc:  # noqa: BLE001 — остановка через cancel не ошибка, остальное показываем
            if not self._stop.is_set():
                self.on_message(f"Нарезка остановлена из-за ошибки: {exc}")
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _process(self, start: float, end: float, work: Path) -> None:
        chunk = work / f"chunk_{int(start)}_{int(end)}.mp4"
        try:
            self.recorder.clip_range(start, end, chunk, self.settings, self.encoder, self.ffmpeg,
                                     cancel=self._stop, has_audio=True)
        except LiveError as exc:
            # Кусок мог выйти из буфера, если анализ отстал. Пропускаем его и идём дальше.
            self.on_message(f"Кусок {start:.0f}–{end:.0f} с пропущен: {exc}")
            return
        try:
            candidates, _lang = self.analyze(chunk, self.cache_root, self._stop)
            chosen = self._choose(candidates, start)
            if not chosen:
                self.on_message(f"В куске {start:.0f}–{end:.0f} с подходящих моментов нет")
                return
            transcript = load_transcript(chunk, self.cache_root) or {}
            segments = transcript.get("segments", [])
            requests = [self._request(cand, segments) for cand in chosen]
            # Своя папка на кусок: render_separate_clips называет файлы с нуля (clip_00…).
            out_dir = self.recorder.workdir / f"out_{int(start)}"
            try:
                if self.ad is not None:
                    # Реклама и субтитры: баннер и вставка в середину, субтитры поверх них.
                    files = render_clips_with_ads(
                        chunk, requests, out_dir, aspect=self.settings.aspect, subtitles=self.subtitle_style,
                        settings=self.ad, ffmpeg=self.ffmpeg, ffprobe=self.ffprobe, encoder=self.encoder,
                        cancel=self._stop,
                    )
                else:
                    files = render_separate_clips(
                        chunk, requests, out_dir, aspect=self.settings.aspect,
                        subtitles=self.subtitle_style, cancel=self._stop,
                    )
                for index, path in enumerate(files):
                    target = self.clips_dir / f"moment_{int(start + chosen[index].start)}_{index}.mp4"
                    shutil.move(str(path), target)
                    self.clips_made += 1
                    self.on_clip(target)
            finally:
                shutil.rmtree(out_dir, ignore_errors=True)
            self.on_message(f"Найдено моментов: {len(files)} (всего {self.clips_made})")
            for cand in chosen:
                self._cut_ranges.append((start + cand.start, start + cand.end))
        finally:
            chunk.unlink(missing_ok=True)

    def _choose(self, candidates: list[Candidate], chunk_start: float) -> list[Candidate]:
        """Лучшие моменты куска, которые не пересекаются с уже вырезанными."""
        chosen: list[Candidate] = []
        for cand in sorted(candidates, key=lambda c: c.score, reverse=True):
            if cand.score < self.config.min_score:
                continue
            a = chunk_start + cand.start
            b = chunk_start + cand.end
            if any(a < old_end and b > old_start for old_start, old_end in self._cut_ranges):
                continue
            chosen.append(cand)
            if len(chosen) >= self.config.per_chunk:
                break
        return chosen

    @staticmethod
    def _request(cand: Candidate, segments: list[dict]) -> ClipRequest:
        words = tuple(words_in_range(segments, cand.start, cand.end))
        return ClipRequest(start=cand.start, end=cand.end, title=cand.title, score=cand.score,
                           text=cand.text, words=words)
