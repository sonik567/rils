"""Автоматические клипы из live-записи.

Конвейер читает новые сегменты записи, измеряет громкость каждого сегмента (ffmpeg volumedetect)
и сравнивает её с медианой предыдущих сегментов. Громкий сегмент — событие (момент).
Для события клип берёт pre_roll секунд до и post_roll секунд после, поэтому он готовится,
когда запись дошла до конца окна. Клип проходит через необязательный хук обработки
(субтитры, рекламный шаблон), затем попадает в библиотеку через on_clip.

Ограничения: детектор работает по громкости, а не по содержанию; событие без звука пропускается;
при остановке записи незавершённые клипы собираются из того, что уже записано.
"""
from __future__ import annotations

import re
import statistics
import subprocess
import threading
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from ai_video_editor.core.encoders import Encoder
from ai_video_editor.core.export import ExportSettings
from ai_video_editor.core.live import LiveError, LiveRecorder, SegmentInfo
from ai_video_editor.core.process import _popen_kwargs

MEAN_VOLUME_RE = re.compile(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB")


def segment_level(path: Path, ffmpeg: str, timeout: float = 60.0) -> Optional[float]:
    """Средняя громкость сегмента в dB. None, если звука нет или ffmpeg не смог прочитать файл."""
    args = [ffmpeg, "-hide_banner", "-nostats", "-i", str(path), "-vn", "-af", "volumedetect",
            "-f", "null", "-"]
    try:
        done = subprocess.run(args, capture_output=True, timeout=timeout, **_popen_kwargs())
    except (OSError, subprocess.TimeoutExpired):
        return None
    text = done.stderr.decode("utf-8", "replace")
    match = MEAN_VOLUME_RE.search(text)
    if not match:
        return None
    return float(match.group(1))


@dataclass(frozen=True)
class DetectorConfig:
    threshold_db: float = 6.0  # на сколько громче медианы должен быть сегмент
    baseline_count: int = 8  # сколько предыдущих сегментов входят в медиану
    floor_db: float = -40.0  # тише этого сегменты не бывают событием
    cooldown: float = 30.0  # минимальный промежуток между событиями, с
    min_history: int = 2  # сколько сегментов нужно, чтобы считать медиану


@dataclass(frozen=True)
class Moment:
    start: float  # начало громкого сегмента в сквозном времени записи
    end: float
    level_db: float
    baseline_db: float


class MomentDetector:
    """Потоковый детектор: каждый новый сегмент подаётся через feed()."""

    def __init__(self, config: DetectorConfig | None = None) -> None:
        self.config = config or DetectorConfig()
        self._history: deque[float] = deque(maxlen=self.config.baseline_count)
        self._last_event: float | None = None

    def feed(self, start: float, end: float, level_db: float) -> Moment | None:
        cfg = self.config
        moment = None
        if len(self._history) >= cfg.min_history:
            baseline = statistics.median(self._history)
            loud_enough = level_db - baseline >= cfg.threshold_db and level_db >= cfg.floor_db
            spaced = self._last_event is None or start - self._last_event >= cfg.cooldown
            if loud_enough and spaced:
                moment = Moment(start=start, end=end, level_db=level_db, baseline_db=baseline)
                self._last_event = start
        self._history.append(level_db)
        return moment


@dataclass
class PendingClip:
    moment: Moment
    start: float  # начало окна клипа в сквозном времени
    end: float  # конец окна клипа


@dataclass
class PipelineState:
    paused: bool = False
    moments: int = 0
    clips_done: int = 0
    clips_failed: int = 0
    pending: int = 0
    rendering: bool = False
    last_message: str = ""
    clip_files: list[str] = field(default_factory=list)


class LivePipeline:
    """Фоновый цикл: анализ сегментов, постановка клипов в очередь и их сборка."""

    def __init__(
        self,
        recorder: LiveRecorder,
        clips_dir: Path,
        ffmpeg: str,
        encoder: Encoder,
        settings: ExportSettings,
        pre_roll: float = 15.0,
        post_roll: float = 10.0,
        detector: DetectorConfig | None = None,
        finish: Callable[[Path, Path], Path] | None = None,
        run_limited: Callable[[Callable[[], Path]], Path] | None = None,
        level_fn: Callable[[Path, str], Optional[float]] = segment_level,
        on_state: Callable[[PipelineState], None] | None = None,
        on_clip: Callable[[Path], None] | None = None,
        poll_seconds: float = 1.0,
    ) -> None:
        if pre_roll < 0 or post_roll < 0:
            raise LiveError("Окно клипа не может быть отрицательным")
        if recorder.buffer_seconds > 0:
            needed = pre_roll + post_roll + recorder.segment_seconds + 5
            if needed > recorder.buffer_seconds:
                raise LiveError(
                    f"Буфер {recorder.buffer_seconds} с мал для окна клипа ({needed:.0f} с). "
                    "Увеличьте буфер или уменьшите окно."
                )
        self.recorder = recorder
        self.clips_dir = Path(clips_dir)
        self.ffmpeg = ffmpeg
        self.encoder = encoder
        self.settings = settings
        self.pre_roll = pre_roll
        self.post_roll = post_roll
        self.detector = MomentDetector(detector)
        self.finish = finish
        self.run_limited = run_limited or (lambda fn: fn())
        self.level_fn = level_fn
        self.on_state = on_state
        self.on_clip = on_clip
        self.poll_seconds = poll_seconds

        self.state = PipelineState()
        self._pending: list[PendingClip] = []
        self._seen_until = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._counter = 0

    # Управление

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            raise LiveError("Конвейер уже работает")
        self.clips_dir.mkdir(parents=True, exist_ok=True)
        self._stop.clear()
        if not self.recorder.running:
            self.recorder.start()
        self._thread = threading.Thread(target=self._loop, name="live-pipeline", daemon=True)
        self._thread.start()

    def pause(self) -> None:
        """Пауза анализа: запись продолжается, новые события не ищутся. Очередь доделывается."""
        self._update(paused=True, last_message="Анализ на паузе, запись идёт")

    def resume(self) -> None:
        self._update(paused=False, last_message="Анализ возобновлён")

    def stop(self, timeout: float = 60.0) -> None:
        """Останавливает запись и анализ. Незавершённые клипы собираются из уже записанного."""
        self._stop.set()
        self.recorder.stop()
        if self._thread is not None:
            self._thread.join(timeout)
        self._flush_pending()
        self._update(last_message="Остановлено")

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # Цикл

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._ingest()
                self._render_ready(final=False)
            except Exception as exc:  # noqa: BLE001 - конвейер не должен падать из-за одного клипа
                self._update(last_message=f"Ошибка конвейера: {exc}")
            self._stop.wait(self.poll_seconds)

    def _ingest(self) -> None:
        for seg in self.recorder.read_index():
            if seg.end <= self._seen_until + 1e-6:
                continue
            self._seen_until = seg.end
            if self.state.paused:
                continue
            self._analyze(seg)

    def _analyze(self, seg: SegmentInfo) -> None:
        level = self.level_fn(seg.path, self.ffmpeg)
        if level is None:
            return
        moment = self.detector.feed(seg.start, seg.end, level)
        if moment is None:
            return
        clip = PendingClip(moment=moment, start=max(0.0, moment.start - self.pre_roll),
                           end=moment.end + self.post_roll)
        with self._lock:
            self._pending.append(clip)
        self._update(moments=self.state.moments + 1,
                     pending=len(self._pending),
                     last_message=f"Событие: громкость {moment.level_db:.1f} dB при фоне {moment.baseline_db:.1f} dB")

    def _render_ready(self, final: bool) -> None:
        available = self.recorder.available_end()
        with self._lock:
            ready = [c for c in self._pending if final or c.end <= available + 1e-6]
            self._pending = [c for c in self._pending if c not in ready]
        for clip in ready:
            if clip.start >= available:
                self._update(pending=len(self._pending), last_message="Событие пришло после конца записи")
                continue
            end = min(clip.end, available)
            self._build(clip.start, end)
            self._update(pending=len(self._pending))

    def _flush_pending(self) -> None:
        self._render_ready(final=True)

    def _build(self, start: float, end: float) -> None:
        self._counter += 1
        raw = self.clips_dir / f"moment_{self._counter:04d}_raw.mp4"
        final = self.clips_dir / f"moment_{self._counter:04d}.mp4"
        self._update(rendering=True, last_message=f"Сборка клипа {self._counter}")
        try:
            def render():
                return self.recorder.clip_range(start, end, raw, self.settings, self.encoder, self.ffmpeg,
                                                has_audio=True)

            produced = self.run_limited(render)
            result = Path(produced)
            if self.finish is not None:
                result = self.finish(result, final)
            self._update(clips_done=self.state.clips_done + 1,
                         clip_files=[*self.state.clip_files, str(result)],
                         last_message=f"Клип готов: {result.name}")
            if self.on_clip is not None:
                self.on_clip(result)
        except Exception as exc:  # noqa: BLE001 - один неудачный клип не должен останавливать конвейер
            self._update(clips_failed=self.state.clips_failed + 1, last_message=f"Клип не собран: {exc}")
        finally:
            self._update(rendering=False)

    def _update(self, **changes) -> None:
        with self._lock:
            for key, value in changes.items():
                setattr(self.state, key, value)
            snapshot = PipelineState(**{k: getattr(self.state, k) for k in PipelineState.__dataclass_fields__})
            snapshot.clip_files = list(self.state.clip_files)
        if self.on_state is not None:
            self.on_state(snapshot)
