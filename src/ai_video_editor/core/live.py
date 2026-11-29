"""Live-запись: непрерывная запись потока в сегменты, кольцевой буфер и клип из последних секунд.

- Источник: прямая ссылка на HLS/HTTP-поток, локальный m3u8 или страница (Twitch и другие
  сайты) через yt-dlp. Для страниц yt-dlp выдаёт прямой адрес потока.
- Запись: ffmpeg копирует поток (-c copy) и режет на сегменты по N секунд. Индекс сегментов
  ведётся в CSV (имя, начало, конец), поэтому клип собирается без перекодирования всего потока.
- Переподключение: при обрыве ffmpeg перезапускается с той же нумерацией сегментов,
  до max_reconnects попыток с паузой. Время сегментов от каждой попытки сдвигается на конец
  предыдущей, а сквозной индекс ведётся в timeline.csv: ffmpeg перезаписывает свой index.csv.
- Кольцевой буфер: старые сегменты удаляются, когда их суммарная длительность превышает buffer_seconds.
  buffer_seconds=0 — хранить всё.
- Ограничение: клип начинается с ближайшей границы сегмента с ключевым кадром, поэтому точность
  начала около одного сегмента при копировании потока.
"""
from __future__ import annotations

import csv
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ai_video_editor.core.export import ExportSettings, Segment, export
from ai_video_editor.core.encoders import Encoder
from ai_video_editor.core.process import Cancelled, _popen_kwargs

INDEX_NAME = "index.csv"  # индекс ffmpeg текущей попытки (локальные времена)
TIMELINE_NAME = "timeline.csv"  # сквозной индекс приложения: имя, начало, конец
SEGMENT_PATTERN = "seg_%06d.ts"


class LiveError(RuntimeError):
    pass


def resolve_stream(url: str) -> str:
    """Возвращает прямой адрес потока. Прямые HLS/HTTP-ссылки и локальные файлы не меняются."""
    if url.startswith(("file:", "/")) or url.lower().split("?")[0].endswith(".m3u8"):
        return url
    try:
        import yt_dlp  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - зависит от окружения
        raise LiveError("Для ссылок на сайты нужен yt-dlp (pip install yt-dlp)") from exc
    options = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True}
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:  # noqa: BLE001 - yt-dlp бросает разные типы ошибок
        raise LiveError(f"Не удалось получить поток: {exc}") from exc
    if not info:
        raise LiveError("Поток не найден")
    if not info.get("is_live", True) and info.get("live_status") not in (None, "is_live", "post_live"):
        raise LiveError("Трансляция сейчас не идёт (offline)")
    direct = info.get("url")
    if not direct:
        formats = [f for f in info.get("formats") or [] if f.get("url")]
        if not formats:
            raise LiveError("Прямой адрес потока не найден")
        direct = formats[-1]["url"]
    return direct


def _is_remote(url: str) -> bool:
    return url.startswith(("http://", "https://"))


@dataclass
class SegmentInfo:
    path: Path
    start: float
    end: float

    @property
    def length(self) -> float:
        return self.end - self.start


@dataclass
class LiveState:
    status: str = "idle"  # idle | recording | reconnecting | stopped | failed
    message: str = ""
    elapsed: float = 0.0
    buffered: float = 0.0
    segments: int = 0
    reconnects: int = 0
    extra: dict = field(default_factory=dict)


class LiveRecorder:
    def __init__(
        self,
        url: str,
        workdir: Path,
        ffmpeg: str,
        segment_seconds: int = 10,
        buffer_seconds: int = 600,
        max_reconnects: int = 10,
        reconnect_delay: float = 3.0,
        on_state: Callable[[LiveState], None] | None = None,
    ) -> None:
        if segment_seconds < 2:
            raise LiveError("Сегмент должен быть не короче 2 секунд")
        self.url = url
        self.workdir = Path(workdir)
        self.ffmpeg = ffmpeg
        self.segment_seconds = segment_seconds
        self.buffer_seconds = buffer_seconds
        self.max_reconnects = max_reconnects
        self.reconnect_delay = reconnect_delay
        self.on_state = on_state
        self.state = LiveState()
        self._stop = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self._started_at = 0.0
        self._next_index = 0
        self._lock = threading.Lock()
        self._known: dict[str, SegmentInfo] = {}  # сквозной индекс: имя файла -> сегмент
        self._attempt_offset = 0.0  # сдвиг времени текущей попытки ffmpeg

    # Управление

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            raise LiveError("Запись уже идёт")
        self.workdir.mkdir(parents=True, exist_ok=True)
        self._stop.clear()
        self._started_at = time.monotonic()
        self._thread = threading.Thread(target=self._supervise, name="live-recorder", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 15.0) -> None:
        self._stop.set()
        proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        if self._thread is not None:
            self._thread.join(timeout)
        self._set_state(status="stopped", message="Запись остановлена")

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # Работа

    def _ffmpeg_args(self, start_number: int) -> list[str]:
        args = [self.ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin"]
        if _is_remote(self.url):
            args += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_at_eof", "1",
                     "-reconnect_delay_max", "5"]
        args += [
            "-i", self.url,
            "-map", "0", "-c", "copy",
            "-f", "segment",
            "-segment_time", str(self.segment_seconds),
            "-segment_start_number", str(start_number),
            "-segment_format", "mpegts",
            "-reset_timestamps", "1",
            "-segment_list", str(self.workdir / INDEX_NAME),
            "-segment_list_type", "csv",
            "-segment_list_flags", "cache",
            str(self.workdir / SEGMENT_PATTERN),
        ]
        return args

    def _supervise(self) -> None:
        attempts = 0
        while not self._stop.is_set():
            start_number = self._next_index
            self._attempt_offset = self._timeline_end()
            try:
                self._proc = subprocess.Popen(
                    self._ffmpeg_args(start_number),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    stdin=subprocess.DEVNULL,
                    **_popen_kwargs(),
                )
            except OSError as exc:
                self._set_state(status="failed", message=f"Не удалось запустить ffmpeg: {exc}")
                return
            self._set_state(status="recording", message="Идёт запись")
            produced_before = len(self.read_index())  # сегменты до запуска этой попытки
            while self._proc.poll() is None and not self._stop.is_set():
                self._refresh()
                self._trim_buffer()
                time.sleep(0.5)
            if self._stop.is_set():
                self._kill_proc()
                self._refresh()
                return
            err = self._read_stderr(self._proc)
            self._refresh()
            produced_after = len(self.read_index())
            if produced_after > produced_before:
                attempts = 0  # поток работал, значит обрыв был временным
            attempts += 1
            if attempts > self.max_reconnects:
                self._set_state(status="failed", message=f"Поток оборвался, попытки исчерпаны. {err[-200:]}")
                return
            self._set_state(status="reconnecting",
                            message=f"Обрыв, переподключение {attempts} из {self.max_reconnects}",
                            reconnects=self.state.reconnects + 1)
            if self._stop.wait(self.reconnect_delay):
                return
        self._refresh()

    def _kill_proc(self) -> None:
        proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        if proc is not None:
            self._read_stderr(proc)

    @staticmethod
    def _read_stderr(proc: subprocess.Popen) -> str:
        """Читает хвост ошибок и закрывает поток, иначе остаётся незакрытый файловый дескриптор."""
        if proc.stderr is None:
            return ""
        try:
            data = proc.stderr.read() or b""
        finally:
            proc.stderr.close()
        return data.decode("utf-8", "replace").strip()

    def _ingest_ffmpeg_index(self) -> None:
        """Переносит новые строки индекса ffmpeg в сквозной индекс, сдвигая время текущей попытки."""
        path = self.workdir / INDEX_NAME
        if not path.exists():
            return
        try:
            with path.open(encoding="utf-8", newline="") as fh:
                rows = list(csv.reader(fh))
        except OSError:
            return
        with self._lock:
            for row in rows:
                if len(row) < 3:
                    continue
                name = row[0]
                if name in self._known:
                    continue
                try:
                    local_start, local_end = float(row[1]), float(row[2])
                except ValueError:
                    continue
                seg = SegmentInfo(self.workdir / name, self._attempt_offset + local_start,
                                  self._attempt_offset + local_end)
                self._known[name] = seg
                self._append_timeline(name, seg)

    def _append_timeline(self, name: str, seg: SegmentInfo) -> None:
        with (self.workdir / TIMELINE_NAME).open("a", encoding="utf-8", newline="") as fh:
            csv.writer(fh).writerow([name, f"{seg.start:.3f}", f"{seg.end:.3f}"])

    def _timeline_end(self) -> float:
        with self._lock:
            return max((seg.end for seg in self._known.values()), default=0.0)

    def read_index(self) -> list[SegmentInfo]:
        """Сегменты в сквозном времени, которые ещё есть на диске."""
        with self._lock:
            segs = [seg for seg in self._known.values() if seg.path.exists()]
        segs.sort(key=lambda seg: seg.start)
        return segs

    def _refresh(self) -> None:
        self._ingest_ffmpeg_index()
        segs = self.read_index()
        if segs:
            self._next_index = max(self._next_index, int(segs[-1].path.stem.split("_")[-1]) + 1)
        total = sum(s.length for s in segs)
        self._set_state(elapsed=time.monotonic() - self._started_at if self.running else self.state.elapsed,
                        buffered=total, segments=len(segs))

    def _trim_buffer(self) -> None:
        if self.buffer_seconds <= 0:
            return
        segs = self.read_index()
        if not segs:
            return
        total = segs[-1].end
        for seg in segs:
            if total - seg.end <= self.buffer_seconds:
                break
            seg.path.unlink(missing_ok=True)

    def _set_state(self, **changes) -> None:
        with self._lock:
            for key, value in changes.items():
                setattr(self.state, key, value)
            snapshot = LiveState(**{k: getattr(self.state, k) for k in LiveState.__dataclass_fields__})
        if self.on_state is not None:
            self.on_state(snapshot)

    # Клипы

    def available_end(self) -> float:
        """Конец записанного в буфер материала в сквозном времени (0, если ничего нет)."""
        segs = self.read_index()
        return segs[-1].end if segs else 0.0

    def clip_last(
        self,
        seconds: float,
        out: Path,
        settings: ExportSettings,
        encoder: Encoder,
        ffmpeg: str,
        cancel: threading.Event | None = None,
        has_audio: bool = True,
    ) -> Path:
        """Клип из последних seconds секунд записи. Пишет через core.export."""
        end_time = self.available_end()
        if end_time <= 0:
            raise LiveError("В буфере пока нет записанных сегментов")
        start_time = max(0.0, end_time - seconds)
        return self.clip_range(start_time, end_time, out, settings, encoder, ffmpeg, cancel=cancel,
                               has_audio=has_audio)

    def clip_range(
        self,
        start_time: float,
        end_time: float,
        out: Path,
        settings: ExportSettings,
        encoder: Encoder,
        ffmpeg: str,
        cancel: threading.Event | None = None,
        has_audio: bool = True,
    ) -> Path:
        """Клип с start_time по end_time в сквозном времени записи. Сегменты, которых уже нет, пропускаются."""
        segs = self.read_index()
        if not segs:
            raise LiveError("В буфере пока нет записанных сегментов")
        if end_time <= start_time:
            raise LiveError("Конец клипа должен быть позже начала")
        selected: list[Segment] = []
        for seg in segs:
            if seg.end <= start_time or seg.start >= end_time:
                continue
            local_start = max(0.0, start_time - seg.start)
            local_end = min(seg.length, end_time - seg.start)
            if local_end - local_start < 0.05:
                continue
            selected.append(Segment(path=str(seg.path), kind="video", start=local_start, end=local_end,
                                    has_audio=has_audio))
        if not selected:
            raise LiveError("Нет сегментов в выбранном промежутке")
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        return export(selected, settings, encoder, out, ffmpeg, cancel=cancel)
