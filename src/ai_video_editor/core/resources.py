"""Управление ресурсами: число потоков, параллельные задачи, контроль CPU и RAM.

Два режима:
- ручной: пользователь задаёт потоки и число параллельных задач, система их не меняет;
- автоматический: при превышении порогов CPU или RAM (по 2 замерам подряд) нагрузка
  снижается — потоки делятся пополам, параллельно идёт одна задача. Возврат к норме
  происходит, когда оба показателя ниже порога минус гистерезис 15 пунктов на 3 замерах подряд.

Аппаратное ускорение (VideoToolbox, NVENC) этим модулем не отключается: выбор энкодера
остаётся в core.encoders. Ограничение потоков касается программных энкодеров и декодирования.
"""
from __future__ import annotations

import os
import threading
from dataclasses import asdict, dataclass
from typing import Callable

try:  # psutil есть в requirements.txt; без него будут нули и без автоснижения
    import psutil
except ImportError:  # pragma: no cover - зависит от окружения
    psutil = None

from ai_video_editor.core.process import Cancelled

HYSTERESIS = 15
HIGH_SAMPLES = 2
LOW_SAMPLES = 3


@dataclass(frozen=True)
class ResourceSettings:
    mode: str = "auto"  # "auto" | "manual"
    max_threads: int = 0  # 0 — определить автоматически: ядра минус одно
    max_parallel: int = 1  # одновременных задач ffmpeg/рендера
    cpu_threshold: int = 85  # %
    memory_threshold: int = 85  # %

    def __post_init__(self) -> None:
        if self.mode not in ("auto", "manual"):
            raise ValueError(f"Неизвестный режим: {self.mode}")
        if not 0 <= self.max_threads <= 64:
            raise ValueError("Потоков может быть от 0 (авто) до 64")
        if not 1 <= self.max_parallel <= 8:
            raise ValueError("Параллельных задач может быть от 1 до 8")
        if not 30 <= self.cpu_threshold <= 100 or not 30 <= self.memory_threshold <= 100:
            raise ValueError("Пороги задаются от 30 до 100 %")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict | None) -> "ResourceSettings":
        if not data:
            return cls()
        known = {k: data[k] for k in cls.__dataclass_fields__ if k in data}
        try:
            return cls(**known)
        except (TypeError, ValueError):
            return cls()


@dataclass(frozen=True)
class Snapshot:
    cpu_percent: float
    memory_percent: float
    reduced: bool
    threads: int
    parallel: int
    active_jobs: int
    waiting_jobs: int

    def describe(self) -> str:
        state = "снижена нагрузка" if self.reduced else "норма"
        return (f"CPU {self.cpu_percent:.0f}% · RAM {self.memory_percent:.0f}% · "
                f"потоки {self.threads} · задач {self.active_jobs}/{self.parallel}"
                f" · очередь {self.waiting_jobs} · {state}")


def cpu_cores() -> int:
    if psutil is not None:
        logical = psutil.cpu_count(logical=True)
        if logical:
            return logical
    return os.cpu_count() or 2


def effective_threads(settings: ResourceSettings, cores: int, reduced: bool) -> int:
    base = settings.max_threads or max(1, cores - 1)
    if reduced:
        base = max(1, base // 2)
    return max(1, min(base, cores))


def effective_parallel(settings: ResourceSettings, reduced: bool) -> int:
    return 1 if reduced else settings.max_parallel


class JobLimiter:
    """Ограничивает число одновременных задач. Ожидание прерывается отменой."""

    def __init__(self, limit: int = 1) -> None:
        self._cond = threading.Condition()
        self._limit = max(1, limit)
        self._active = 0
        self._waiting = 0

    @property
    def limit(self) -> int:
        return self._limit

    @property
    def active(self) -> int:
        return self._active

    @property
    def waiting(self) -> int:
        return self._waiting

    def set_limit(self, limit: int) -> None:
        with self._cond:
            self._limit = max(1, limit)
            self._cond.notify_all()

    def acquire(self, cancel: threading.Event | None = None, poll: float = 0.2) -> None:
        with self._cond:
            self._waiting += 1
            try:
                while self._active >= self._limit:
                    if cancel is not None and cancel.is_set():
                        raise Cancelled()
                    self._cond.wait(poll)
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                self._active += 1
            finally:
                self._waiting -= 1

    def release(self) -> None:
        with self._cond:
            self._active = max(0, self._active - 1)
            self._cond.notify_all()


class ResourceGovernor:
    """Хранит настройки, читает CPU и RAM, решает, нужно ли снизить нагрузку."""

    def __init__(
        self,
        settings: ResourceSettings | None = None,
        sampler: Callable[[], tuple[float, float]] | None = None,
        cores: int | None = None,
    ) -> None:
        self.settings = settings or ResourceSettings()
        self.cores = cores or cpu_cores()
        self._sampler = sampler or _default_sampler
        self.limiter = JobLimiter(effective_parallel(self.settings, False))
        self._reduced = False
        self._high_streak = 0
        self._low_streak = 0
        self._cpu = 0.0
        self._mem = 0.0
        self._lock = threading.Lock()

    def configure(self, settings: ResourceSettings) -> None:
        with self._lock:
            self.settings = settings
            if settings.mode == "manual":
                self._reduced = False
                self._high_streak = self._low_streak = 0
            self.limiter.set_limit(effective_parallel(settings, self._reduced))

    def sample(self) -> Snapshot:
        """Один замер. Вызывается по таймеру интерфейса или перед запуском задачи."""
        cpu, mem = self._sampler()
        with self._lock:
            self._cpu, self._mem = cpu, mem
            if self.settings.mode == "auto":
                self._update_state(cpu, mem)
            self.limiter.set_limit(effective_parallel(self.settings, self._reduced))
            return self._snapshot_locked()

    def _update_state(self, cpu: float, mem: float) -> None:
        s = self.settings
        high = cpu >= s.cpu_threshold or mem >= s.memory_threshold
        low = (cpu < s.cpu_threshold - HYSTERESIS and mem < s.memory_threshold - HYSTERESIS)
        if high:
            self._high_streak += 1
            self._low_streak = 0
            if not self._reduced and self._high_streak >= HIGH_SAMPLES:
                self._reduced = True
        elif low:
            self._low_streak += 1
            self._high_streak = 0
            if self._reduced and self._low_streak >= LOW_SAMPLES:
                self._reduced = False
        else:
            self._high_streak = 0
            self._low_streak = 0

    def _snapshot_locked(self) -> Snapshot:
        return Snapshot(
            cpu_percent=self._cpu,
            memory_percent=self._mem,
            reduced=self._reduced,
            threads=self.threads(),
            parallel=effective_parallel(self.settings, self._reduced),
            active_jobs=self.limiter.active,
            waiting_jobs=self.limiter.waiting,
        )

    def snapshot(self) -> Snapshot:
        with self._lock:
            return self._snapshot_locked()

    def threads(self) -> int:
        return effective_threads(self.settings, self.cores, self._reduced)


def _default_sampler() -> tuple[float, float]:
    if psutil is None:
        return 0.0, 0.0
    cpu = psutil.cpu_percent(interval=None)
    mem = psutil.virtual_memory().percent
    return float(cpu), float(mem)


def limited(governor: ResourceGovernor, func: Callable) -> Callable:
    """Оборачивает задачу TaskWorker: она ждёт свободный слот и освобождает его при любом исходе."""

    def wrapper(report, cancel):
        governor.limiter.acquire(cancel)
        try:
            return func(report, cancel)
        finally:
            governor.limiter.release()

    return wrapper


def run_limited(governor: ResourceGovernor, func: Callable[[], object], cancel=None):
    """Выполняет обычную функцию в очереди задач: ждёт свободный слот и освобождает его при любом исходе."""
    governor.limiter.acquire(cancel)
    try:
        return func()
    finally:
        governor.limiter.release()
