"""Запуск ffmpeg и ffprobe: прогресс, отмена, сбор ошибок."""
from __future__ import annotations

import subprocess
import sys
import threading
from typing import Callable, Sequence

ProgressFn = Callable[[float], None]


class Cancelled(Exception):
    """Операция отменена пользователем."""


class ToolError(RuntimeError):
    """ffmpeg или ffprobe завершились с ошибкой."""


def _popen_kwargs() -> dict:
    # На Windows не показываем консольное окно для каждого вызова ffmpeg.
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def _short_error(stderr: str, code: int | None = None) -> str:
    lines = [line for line in stderr.strip().splitlines() if line.strip()]
    if lines:
        return "\n".join(lines[-8:])
    return f"Код возврата {code}"


def run_capture(cmd: Sequence[str], timeout: float = 60) -> str:
    """Выполняет команду и возвращает stdout. Используется для ffprobe и `-encoders`."""
    try:
        proc = subprocess.run(
            list(cmd),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            **_popen_kwargs(),
        )
    except subprocess.TimeoutExpired as exc:
        raise ToolError(f"Превышено время ожидания: {cmd[0]}") from exc
    if proc.returncode != 0:
        raise ToolError(_short_error(proc.stderr, proc.returncode))
    return proc.stdout


def run_ffmpeg(
    ffmpeg: str,
    args: Sequence[str],
    *,
    duration: float | None = None,
    on_progress: ProgressFn | None = None,
    cancel: threading.Event | None = None,
) -> None:
    """Запускает ffmpeg с `-progress pipe:1`.

    on_progress получает долю выполнения от 0.0 до 1.0.
    Если cancel установлен, процесс убивается и бросается Cancelled.
    """
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-nostats", "-progress", "pipe:1", *args]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        **_popen_kwargs(),
    )

    # stderr читаем в отдельном потоке, иначе переполненный буфер повесит процесс.
    stderr_parts: list[str] = []

    def _drain_stderr() -> None:
        assert proc.stderr is not None
        stderr_parts.append(proc.stderr.read())

    reader = threading.Thread(target=_drain_stderr, daemon=True)
    reader.start()

    finished = threading.Event()

    def _cancel_watch() -> None:
        # Отдельный поток: ffmpeg может долго молчать, и проверка только внутри цикла
        # чтения не успевала бы сработать.
        while not finished.is_set():
            if cancel is not None and cancel.is_set():
                proc.kill()
                return
            finished.wait(0.2)

    canceller = threading.Thread(target=_cancel_watch, daemon=True)
    canceller.start()

    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            if cancel is not None and cancel.is_set():
                raise Cancelled()
            key, _, value = line.strip().partition("=")
            if key == "out_time_us" and duration and on_progress and value.isdigit():
                done = int(value) / 1_000_000
                on_progress(min(max(done / duration, 0.0), 1.0))
            elif key == "progress" and value == "end" and on_progress:
                on_progress(1.0)
    finally:
        finished.set()
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        canceller.join(timeout=2)
        reader.join(timeout=5)
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()

    if cancel is not None and cancel.is_set():
        raise Cancelled()
    if proc.returncode != 0:
        raise ToolError(_short_error("".join(stderr_parts), proc.returncode))
