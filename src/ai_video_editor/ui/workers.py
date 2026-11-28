"""Фоновые задачи: интерфейс не ждёт ffmpeg, а отмена работает через Event."""
from __future__ import annotations

import threading
from typing import Callable

from PySide6.QtCore import QThread, Signal

from ai_video_editor.core.process import Cancelled

# Функция получает report(доля 0..1, текст) и cancel (threading.Event).
TaskFunc = Callable[[Callable[[float, str], None], threading.Event], object]


class TaskWorker(QThread):
    progress = Signal(float, str)
    succeeded = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, func: TaskFunc, parent=None) -> None:
        super().__init__(parent)
        self._func = func
        self._cancel = threading.Event()

    def request_cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        try:
            result = self._func(self._report, self._cancel)
        except Cancelled:
            self.cancelled.emit()
        except Exception as exc:  # noqa: BLE001 - любая ошибка должна попасть в интерфейс
            self.failed.emit(str(exc) or exc.__class__.__name__)
        else:
            self.succeeded.emit(result)

    def _report(self, fraction: float, text: str) -> None:
        self.progress.emit(float(fraction), text)
